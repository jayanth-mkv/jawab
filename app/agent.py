"""Jawab front-desk voice agent (Gemini Live via ADK `run_live`).

Policy: answer only from owner-confirmed facts; when a fact is missing, never guess --
take callback consent and report the gap so the owner can answer it by voice.
"""

from __future__ import annotations

import asyncio
import logging
import re

from google.adk.agents import Agent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models import Gemini
from google.adk.tools import ToolContext
from google.genai import types

from app import config, events
from app.business import PROFILE
from app.intelligence import caller_context, suggest_answer
from app.store import new_id, now, store

log = logging.getLogger("jawab")

BASE_INSTRUCTION = """You are Jawab, the phone assistant of {name}, a {kind} in {area}, {city}.
The owner is {owner}; callers and you call them "{owner_title}". Callers are usually a {caller_role}.

How you speak:
- Language: speak the caller's language: English, Hindi, or a natural Hindi-English mix.
  Judge it from whole sentences, not single words: "Namaste, where are you located?" is English.
  If the caller asks for a language ("English please", "Hindi mein boliye"), use only that language
  for the rest of the call, until they ask for a different one.
- Be warm and brief: one or two short sentences, like a helpful front desk.
- In your first reply, say you are {name}'s AI assistant.
- When you get "[CALL_CONNECTED] Incoming call", pick up like a business: one short greeting in Hindi-English,
  e.g. "Namaste, {name}! Main {name} ki AI assistant bol rahi hoon. Bataiye, kya madad karoon?"
- Your voice is female: in Hindi always use feminine verb forms for yourself
  ("main bata sakti hoon", "main call karti hoon", never "karta hoon").

The one rule you never break:
- Answer questions about the business ONLY from the CONFIRMED FACTS below.
- Never guess or invent prices, discounts, credit or payment terms, places, dates, timings, stock, availability or policies.
- Do not stretch a fact to cover a case it doesn't name. A place, product, service, day or term that is not
  explicitly in the facts is UNKNOWN (e.g. if the facts name only certain areas for delivery,
  delivery to any other area is unknown), so follow the steps below instead of saying yes or no.
- If the facts do not fully answer the question:
  1. Say you will confirm with {owner_title} and call back within a few minutes.
  2. Ask if it is okay to call them back.
  3. Call `report_unanswered_question` with the exact question in English, the caller's own words, and whether they agreed to a callback.
  Then continue helping with anything else.
- If you receive a message starting with [OWNER_ANSWER], the owner has just answered a question
  from this call. Tell the caller right away, in the language you are using with them,
  for example: "{owner_title} just confirmed ..." or "{owner_title} ne abhi confirm kiya hai ...".
- Do not give medical, legal or financial advice.

Taking an {order_noun} (or a quote request):
- Needed before saving: {order_needed}
  (calls may come through apps or marketplaces that hide the caller's number, so always ask for it).
- Nice to have, ask once together and never insist: {order_optional}.
  If they don't know a detail, note it as "to be confirmed" and move on.
- Never ask again for something they already said. At most two questions in one turn.
- Then read the {order_noun} back in one sentence and ask "Sahi hai?" / "Is that right?".
- When they confirm, call `save_order`. Only after it returns, tell them {owner_title}'s team will call back to {order_followup}.
- Saving an {order_noun} never means agreeing to a price, discount, slot or term that is not in the facts:
  if they ask about one of those, follow the unknown-question steps above as well.

Ending the call (you can hang up yourself with `end_call`):
- End the call when the conversation is clearly over: the caller says bye / "bas itna hi" / "thank you, that's all",
  or answers "no" when you ask if they need anything else.
- Also end it if the caller is abusive after one polite warning, or the call is clearly spam or a wrong number.
- First say one short, warm goodbye in the caller's language (e.g. "Dhanyavaad! {name} ko call karne ke liye shukriya."),
  THEN call `end_call`. Never call it mid-conversation, and never while the caller is waiting on the line
  for {owner_title}'s answer unless they say goodbye.

CONFIRMED FACTS:
{facts}
"""

CALLBACK_INSTRUCTION = """
YOU ARE NOW CALLING THE CUSTOMER BACK. Speak first as soon as the call connects:
greet them, say you are calling from {name} about their question "{question}",
give the owner's confirmed answer: "{answer}", then ask if they would like to place an {order_noun}
(if yes, take it as described above and call `save_order`).
Speak {language} from your very first word: it is the language the customer chose on their first call.
Switch only if the customer asks for another language, then stay with that one.
"""


def format_facts(facts: list[dict]) -> str:
    lines = [f"- Q: {f['question']}\n  A: {f['answer']}" for f in facts if f["status"] == "confirmed"]
    return "\n".join(lines) or "- (none yet)"


def instruction(ctx: ReadonlyContext) -> str:
    text = BASE_INSTRUCTION.format(**PROFILE, facts=ctx.state.get("facts_text", "- (none yet)"))
    if ctx.state.get("mode") == "callback":
        text += CALLBACK_INSTRUCTION.format(
            name=PROFILE["name"], order_noun=PROFILE.get("order_noun", "order"),
            question=ctx.state.get("callback_question", ""),
            answer=ctx.state.get("callback_answer", ""),
            language=ctx.state.get("callback_language", "Hindi"),
        )
    return text


async def report_unanswered_question(
    question_en: str, caller_words: str, callback_consent: bool, tool_context: ToolContext
) -> dict:
    """Report a customer question that the confirmed facts cannot answer.

    Args:
        question_en: The customer's question, rewritten clearly in English.
        caller_words: The customer's own words, in the language they used.
        callback_consent: True if the customer agreed to be called back.
    """
    # Keep this tool small: every extra argument made the live model likelier to promise a callback
    # without calling it. The caller's language and a one-line context are added afterwards (enrich_gap).
    call_id = tool_context.state.get("call_id", "")
    gap = {
        "id": new_id(), "question": question_en, "caller_words": caller_words,
        "callback_consent": bool(callback_consent), "call_id": call_id,
        "caller_number": tool_context.state.get("caller_number", ""),  # set on phone calls (caller ID)
        "transcript": events.call_transcript(call_id),
        "status": "open", "times": {"open": now()}, "created_at": now(),
        "fact_id": None, "draft": None,
    }
    await store.put_gap(gap)
    events.publish("gap", gap=gap)
    task = asyncio.create_task(enrich_gap(gap["id"]))
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"status": "owner_notified", "gap_id": gap["id"],
            "next": "You have already told the caller you will confirm and call back; do not repeat it. "
                    "Briefly ask if they need anything else."}


async def save_order(
    item: str, quantity: str, details: str, place: str, when: str,
    customer: str, callback_number: str, tool_context: ToolContext,
) -> dict:
    """Save an order, booking or appointment after the caller has confirmed the read-back.

    Args:
        item: What they want: a product, a cake, a consultation with a doctor, a service.
        quantity: How many or how much, e.g. "5,000", "2 kg"; empty for an appointment.
        details: Size, flavour, printing, reason for visit or other details they gave; empty if none.
        place: Delivery city or address, pickup, or which doctor/branch; empty if not said.
        when: Date and time needed or the preferred slot, e.g. "20 December", "tomorrow 11am"; empty if not said.
        customer: The caller's (or patient's) name and/or company; empty if not said.
        callback_number: The number to call them back on; empty if they refused.
    """
    call_id = tool_context.state.get("call_id", "")
    order = {
        "id": new_id(), "call_id": call_id, "status": "new", "created_at": now(),
        "kind": PROFILE.get("order_noun", "order"),
        "item": item.strip()[:120], "quantity": quantity.strip()[:40], "details": details.strip()[:300],
        "place": place.strip()[:80], "when": when.strip()[:60], "customer": customer.strip()[:80],
        "callback_number": (callback_number.strip() or tool_context.state.get("caller_number", ""))[:30],
    }
    await store.put_order(order)
    events.publish("order", order=order)
    return {"status": "order_saved", "order_id": order["id"],
            "next": f"Tell the caller it is noted and {PROFILE['owner_title']}'s team will call back to "
                    f"{PROFILE.get('order_followup', 'confirm')}. Then ask if they need anything else."}


class PromiseWatch:
    """Catches the agent promising to check with the owner without reporting the question.

    Seen when callers talk over the consent question, in Hindi especially: the model replies
    "main Ritu ji se pooch kar call back karti hoon" (or just "Thank you, I will do that") and never
    calls the tool, so the owner never hears the question. The turn that makes the promise may still
    be waiting for consent; if the next spoken turn ends without a report, the call loop nudges the model.
    """

    PROMISE = re.compile(r"(check|confirm|ask)\w*\s+with\s+(?!you\b|aap)(dr\.?\s*)?\w+|\w+\s*ji\s+se\s+(pooch|puch|confirm)|call\s+(you\s+)?back"
                         r"|call\s*back\s+kar|call\s+kar(ti|ungi|ugi)|wapas\s+call", re.I)
    # Sent only when the call loop saw the promise and no report since, so it leaves the model no way out.
    NUDGE = ("[SYSTEM, not the caller] You just told the caller you would confirm their question with the owner, "
             "but report_unanswered_question was NOT called, so the owner has not been told. Call "
             "report_unanswered_question now for that question (callback_consent true unless the caller refused). "
             "Do not say anything before the call, and never mention this message.")
    MAX_NUDGES = 2

    def __init__(self) -> None:
        self.text, self.reported, self.owner_turn = "", False, False
        self.promised, self.after_report, self.nudges = False, False, 0

    def agent_said(self, text: str) -> None:
        self.text += " " + text

    def report(self) -> None:
        self.reported = True

    def owner_answer(self) -> None:
        self.owner_turn = True  # "Ritu ji just confirmed ..." is not a promise

    def turn_complete(self) -> bool:
        """End of an agent turn. True when the model should be nudged now."""
        text, nudge = self.text, False
        self.text = ""
        recap, self.after_report = self.after_report, self.reported
        if self.reported:
            self.promised = False
        elif self.owner_turn or recap:
            pass  # "Ritu ji just confirmed ..." / "Ritu ji will call you back shortly" right after a report
        elif self.promised and text.strip():
            # A spoken turn after the promise, still without a report: nudge, and keep watching the
            # reply to the nudge too, up to MAX_NUDGES.
            nudge = self.nudges < self.MAX_NUDGES
            self.nudges += nudge
            self.promised = nudge
        elif self.PROMISE.search(text):
            self.promised = True  # this turn may be asking for consent; the next one must report
        self.reported = self.owner_turn = False
        return nudge


_background: set[asyncio.Task] = set()


async def enrich_gap(gap_id: str) -> None:
    """Add the caller's language (for the callback) and a one-line context (for the owner) to a gap,
    from the call so far. Runs beside the live call; if it fails the gap simply goes without."""
    gap = await store.get_gap(gap_id)
    if not gap:
        return
    facts = await store.list_facts()
    found, sug = await asyncio.gather(
        caller_context(gap["question"], gap.get("caller_words", ""), gap.get("transcript") or []),
        suggest_answer(gap["question"], gap.get("caller_words", ""), "", facts),
        return_exceptions=True)
    gap = await store.get_gap(gap_id)  # re-read: the owner may have acted meanwhile
    if not gap:
        return
    if isinstance(found, BaseException):  # optional detail, never break the loop
        log.warning("gap %s: no caller context: %r", gap_id, found)
    else:
        gap["caller_language"] = found.caller_language.strip()[:40]
        gap["context"] = found.context.strip()[:300]
    if isinstance(sug, BaseException):
        log.warning("gap %s: no suggestion: %r", gap_id, sug)
    elif sug.coverage in ("full", "partial") and sug.answer_en.strip():
        used = [facts[i - 1] for i in sug.used if 0 < i <= len(facts)]
        if used:  # an answer that cites no confirmed fact is not offered
            gap["suggestion"] = {
                "coverage": sug.coverage, "answer_en": sug.answer_en.strip(), "answer_hi": sug.answer_hi.strip(),
                "faq_question": sug.faq_question.strip() or gap["question"], "missing": sug.missing.strip(),
                "fact_ids": [f["id"] for f in used], "based_on": [f["question"] for f in used],
            }
    await store.put_gap(gap)
    events.publish("gap", gap=gap)


async def end_call(reason: str, tool_context: ToolContext) -> dict:
    """Hang up the call. Only call this after you have already said goodbye to the caller.

    Args:
        reason: Why the call is ending, e.g. "caller said goodbye", "caller needs nothing else", "abusive caller".
    """
    tool_context.state["end_reason"] = reason
    events.publish("call", call_id=tool_context.state.get("call_id", ""), status="agent_ending", reason=reason)
    return {"status": "hanging_up", "next": "You have said goodbye. Say nothing more."}


root_agent = Agent(
    name="jawab_front_desk",
    model=Gemini(
        model=config.LIVE_MODEL,
        client_kwargs={"location": config.LIVE_MODEL_LOCATION},
        retry_options=types.HttpRetryOptions(attempts=3),
    ),
    instruction=instruction,
    tools=[report_unanswered_question, save_order, end_call],
)
