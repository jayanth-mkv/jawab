"""In-process event bus.

* Dashboard/owner/customer pages subscribe over Server-Sent Events.
* Live call sessions register an inbox so an owner's answer can be spoken mid-call.

The Cloud Run service runs a single instance (max_instance_count = 1), so in-process
delivery is consistent; durable state lives in the store.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

_subscribers: set[asyncio.Queue[str]] = set()
_call_inboxes: dict[str, asyncio.Queue[dict[str, Any]]] = {}
_call_transcripts: dict[str, Transcript] = {}


class Transcript:
    """A live call as the owner reads it: one line per turn, with streamed partial transcripts merged.

    Mirrors the phone screen: chunks build up a line, and the final event repeats the whole
    utterance, so it replaces the line instead of being appended.
    """

    MAX_LINES = 60

    def __init__(self) -> None:
        self.lines: list[dict[str, str]] = []
        self._open: dict[str, dict[str, str] | None] = {}

    def add(self, who: str, text: str, final: bool) -> None:
        line = self._open.get(who)
        if line is None and final:
            # A final with no open line: skip it if it repeats this speaker's last line.
            prev = next((ln for ln in reversed(self.lines) if ln["who"] == who), None)
            if prev and prev["text"].strip() == text.strip():
                return
        if line is None:
            line = {"who": who, "text": ""}
            self.lines.append(line)
            self._open[who] = line
        line["text"] = text if final else line["text"] + text
        if final:
            self._open[who] = None
        del self.lines[:-self.MAX_LINES]

    def said(self, who: str, text: str) -> None:
        """A whole line at once (the caller typed it or tapped a suggestion)."""
        self._open[who] = None
        self.add(who, text, final=False)
        self._open[who] = None

    def end_turn(self) -> None:
        self._open = {}

    def recent(self, n: int = 10) -> list[dict[str, str]]:
        return [{"who": ln["who"], "text": ln["text"].strip()[:400]} for ln in self.lines if ln["text"].strip()][-n:]


def open_call_transcript(call_id: str) -> Transcript:
    t = _call_transcripts[call_id] = Transcript()
    return t


def call_transcript(call_id: str, n: int = 10) -> list[dict[str, str]]:
    """The last lines of a live call, or [] if the call isn't live here."""
    t = _call_transcripts.get(call_id)
    return t.recent(n) if t else []


def close_call_transcript(call_id: str) -> None:
    _call_transcripts.pop(call_id, None)


def publish(kind: str, **data: Any) -> None:
    msg = json.dumps({"type": kind, **data})
    for q in list(_subscribers):
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            pass


def subscribe() -> asyncio.Queue[str]:
    q: asyncio.Queue[str] = asyncio.Queue(maxsize=200)
    _subscribers.add(q)
    return q


def unsubscribe(q: asyncio.Queue[str]) -> None:
    _subscribers.discard(q)


def open_call_inbox(session_id: str) -> asyncio.Queue[dict[str, Any]]:
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    _call_inboxes[session_id] = q
    return q


def close_call_inbox(session_id: str) -> None:
    _call_inboxes.pop(session_id, None)


def deliver_to_call(session_id: str, message: dict[str, Any]) -> bool:
    """Push a message into a live call. Returns False if that call has ended."""
    q = _call_inboxes.get(session_id)
    if q is None:
        return False
    q.put_nowait(message)
    return True
