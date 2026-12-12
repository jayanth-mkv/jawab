"""The Jawab Box announcement: "Naya order aaya hai!" in an excited shop-speaker voice, after our chime.

One WAV per order (chime + voice), made with Gemini TTS through Cloud Text-to-Speech and cached, so the
owner app and the Box page (and a real Box later) all play exactly the same sound.
"""

from __future__ import annotations

import asyncio
import audioop  # stdlib through 3.12 (the image)
import base64
import io
import logging
import wave
from pathlib import Path
from typing import Any

import httpx

from app import config
from app.business import PROFILE

log = logging.getLogger("jawab")

SR = 24000
CHIME = Path(__file__).resolve().parent.parent / "web" / "static" / "box" / "chime.wav"
TTS_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
TTS_MODEL, VOICE = "gemini-2.5-pro-tts", "Zephyr"
STYLE = ("You are a shop counter speaker announcing good news. Say it LOUD, bright and excited, with a big happy smile, "
         "energetic and celebratory, like a cheerful announcer at a busy Indian market. Clear and punchy, not rushed.")

_creds = None


HEADLINES = {  # recorded once (web/static/box/<lang>-<kind>.wav) so the Box can say them the moment an order lands
    ("hi", "order"): "नया ऑर्डर आया है!", ("hi", "appointment"): "नया अपॉइंटमेंट बुक हुआ है!",
    ("en", "order"): "New order received!", ("en", "appointment"): "New appointment booked!",
}


def parts(order: dict[str, Any]) -> tuple[str, str, str]:
    """(language code, headline, details) for an order or appointment, in the business's language."""
    hindi = PROFILE.get("language", "Hindi").lower().startswith("hi")
    kind = "appointment" if order.get("kind") == "appointment" else "order"
    qty, item = order.get("quantity", "").strip(), order.get("item", "").strip()
    place, when, who = order.get("place", "").strip(), order.get("when", "").strip(), order.get("customer", "").strip()
    if kind == "appointment":
        details = ", ".join(x for x in (who, item, when) if x)
    else:
        details = " ".join(x for x in (qty, item) if x)
        if place:
            details += f", {place} के लिए" if hindi else f", for {place}"
    lang = "hi" if hindi else "en"
    return f"{lang}-IN", HEADLINES[(lang, kind)], (details.strip(", ") + "!") if details.strip(", ") else ""


def headline_file(order: dict[str, Any]) -> Path:
    lang, headline, _ = parts(order)
    kind = next(k for (lg, k), h in HEADLINES.items() if h == headline and lg == lang[:2])
    return CHIME.with_name(f"{lang[:2]}-{kind}.wav")


def line_for(order: dict[str, Any]) -> tuple[str, str]:
    """(language code, everything the Box says)."""
    lang, headline, details = parts(order)
    return lang, f"{headline} {details}".strip()


async def _token() -> str:
    global _creds
    import google.auth
    import google.auth.transport.requests

    if _creds is None:
        _creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if not _creds.valid:
        await asyncio.to_thread(_creds.refresh, google.auth.transport.requests.Request())
    return _creds.token


async def _speak(lang: str, text: str) -> bytes:
    """Raw 24 kHz mono PCM16 of the voice."""
    body = {"input": {"prompt": STYLE, "text": text},
            "voice": {"languageCode": lang, "name": VOICE, "modelName": TTS_MODEL},
            "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": SR}}
    headers = {"Authorization": f"Bearer {await _token()}"}
    if config.PROJECT:
        headers["x-goog-user-project"] = config.PROJECT
    async with httpx.AsyncClient(timeout=30) as http:
        r = await http.post(TTS_URL, json=body, headers=headers)
    r.raise_for_status()
    wav = base64.b64decode(r.json()["audioContent"])
    with wave.open(io.BytesIO(wav)) as w:
        return w.readframes(w.getnframes())


def _pcm(path: Path) -> bytes:
    with wave.open(str(path)) as w:
        return w.readframes(w.getnframes())


def _loud(pcm: bytes) -> bytes:
    """Bring the voice up to about -1 dBFS peak, like a counter speaker."""
    peak = audioop.max(pcm, 2) or 1
    return audioop.mul(pcm, 2, min(4.0, 29000 / peak))


def _wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)
    return buf.getvalue()


_voices: dict[str, asyncio.Task] = {}


async def _make_voice(lang: str, text: str, order_id: str) -> bytes | None:
    if not text:
        return b""
    try:
        return _loud(await _speak(lang, text))
    except Exception as exc:  # noqa: BLE001 -- the chime and headline still tell the owner
        log.warning("announcement for %s: no voice: %r", order_id, exc)
        _voices.pop(order_id, None)  # let a later request try again
        return None


def prepare(order: dict[str, Any]) -> asyncio.Task:
    """Start voicing the details as soon as the order is saved; later requests share this one job."""
    if order["id"] not in _voices:
        if len(_voices) > 100:
            _voices.clear()
        lang, _, details = parts(order)
        _voices[order["id"]] = asyncio.create_task(_make_voice(lang, details, order["id"]))
    return _voices[order["id"]]


async def announcement(order: dict[str, Any], chime: bool = True) -> tuple[bytes, str]:
    """(WAV bytes, text). chime=True: chime, headline, details (for a real Box). chime=False: the details alone;
    pages play the chime and the recorded headline themselves while these are made."""
    text = line_for(order)[1]
    details = await asyncio.shield(prepare(order))
    if not chime:
        if details is None:
            raise RuntimeError("no voice")
        return _wav(details), text
    gap = b"\x00\x00" * int(SR * 0.12)
    out = _pcm(CHIME)[: int(SR * 1.1) * 2] + gap + _pcm(headline_file(order))
    if details:
        out += gap + details
    return _wav(out), text
