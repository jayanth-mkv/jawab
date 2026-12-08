"""Jawab front-desk voice agent (Gemini Live via ADK `run_live`).

Policy: answer only from owner-confirmed facts; when a fact is missing, never guess --
take callback consent and report the gap so the owner can answer it by voice.
"""

from __future__ import annotations

from google.adk.agents import Agent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models import Gemini
from google.adk.tools import ToolContext
from google.genai import types

from app import config, events
from app.business import PROFILE
from app.store import new_id, now, store

BASE_INSTRUCTION = """You are Jawab, the phone assistant of {name}, a bakery in {area}, {city}.
The owner is {owner} ("Ritu ji").

How you speak:
- Language: speak the caller's language: English, Hindi, or a natural Hindi-English mix.
  Judge it from whole sentences, not single words: "Namaste, where is the shop?" is English.
  If the caller asks for a language ("English please", "Hindi mein boliye"), use only that language
  for the rest of the call, until they ask for a different one.
- Be warm and brief: one or two short sentences, like a helpful shop assistant.
- In your first reply, say you are the bakery's AI assistant.
- When you get "[CALL_CONNECTED] Incoming call", pick up like a shop: one short greeting in Hindi-English,
  e.g. "Namaste, Sweet Crumbs Bakery! Main bakery ki AI assistant bol rahi hoon. Bataiye, kya madad karoon?"
- Your voice is female: in Hindi always use feminine verb forms for yourself
  ("main bata sakti hoon", "main call karti hoon", never "karta hoon").

The one rule you never break:
- Answer questions about the bakery ONLY from the CONFIRMED FACTS below.
- Never guess or invent prices, timings, delivery areas, days, stock, offers or policies.
- Do not stretch a fact to cover a case it doesn't name. An area, day or product that is not
  explicitly in the facts is UNKNOWN (e.g. if the facts name only Vijay Nagar for delivery,
  delivery to any other area is unknown), so follow the steps below instead of saying yes or no.
- If the facts do not fully answer the question:
  1. Say you will confirm with Ritu ji and call back within a few minutes.
  2. Ask if it is okay to call them back.
  3. Call `report_unanswered_question` with the exact question in English, the caller's own words,
     whether they agreed to a callback, the language the caller wants (so the callback uses it too),
     and one line of context for Ritu ji: what the caller is trying to do, from this call so far.
  Then continue helping with anything else.
- If you receive a message starting with [OWNER_ANSWER], the owner has just answered a question
  from this call. Tell the caller right away, in the language you are using with them,
  for example: "Ritu ji just confirmed ..." or "Ritu ji ne abhi confirm kiya hai ...".
- Do not give medical, legal or financial advice.

Ending the call (you can hang up yourself with `end_call`):
- End the call when the conversation is clearly over: the caller says bye / "bas itna hi" / "thank you, that's all",
  or answers "no" when you ask if they need anything else.
- Also end it if the caller is abusive after one polite warning, or the call is clearly spam or a wrong number.
- First say one short, warm goodbye in the caller's language (e.g. "Dhanyavaad! Sweet Crumbs Bakery ko call karne ke liye shukriya. Have a sweet day!"),
  THEN call `end_call`. Never call it mid-conversation, and never while the caller is waiting on the line
  for Ritu ji's answer unless they say goodbye.

CONFIRMED FACTS:
{facts}
"""

CALLBACK_INSTRUCTION = """
YOU ARE NOW CALLING THE CUSTOMER BACK. Speak first as soon as the call connects:
greet them, say you are calling from {name} about their question "{question}",
give the owner's confirmed answer: "{answer}", then ask if they would like to place an order.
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
            name=PROFILE["name"],
            question=ctx.state.get("callback_question", ""),
            answer=ctx.state.get("callback_answer", ""),
            language=ctx.state.get("callback_language", "Hindi"),
        )
    return text


async def report_unanswered_question(
    question_en: str, caller_words: str, callback_consent: bool, tool_context: ToolContext,
    caller_language: str = "", context: str = "",
) -> dict:
    """Report a customer question that the confirmed facts cannot answer.

    Args:
        question_en: The customer's question, rewritten clearly in English.
        caller_words: The customer's own words, in the language they used.
        callback_consent: True if the customer agreed to be called back.
        caller_language: The language the customer wants to be spoken to in: "English", "Hindi"
            or "Hindi-English mix". If they asked for a language, give that one.
        context: One short English sentence for the owner on what the customer is trying to do,
            from this call so far (e.g. "Birthday party tonight for 15 kids; already asked for a
            1 kg eggless cake."). Only what the customer said. Empty if the question is all there is.
    """
    call_id = tool_context.state.get("call_id", "")
    gap = {
        "id": new_id(), "question": question_en, "caller_words": caller_words,
        "callback_consent": bool(callback_consent), "call_id": call_id,
        "caller_language": (caller_language or "").strip()[:40],
        "context": (context or "").strip()[:300],
        "transcript": events.call_transcript(call_id),
        "status": "open", "times": {"open": now()}, "created_at": now(),
        "fact_id": None, "draft": None,
    }
    await store.put_gap(gap)
    events.publish("gap", gap=gap)
    return {"status": "owner_notified", "gap_id": gap["id"],
            "next": "You have already told the caller you will confirm and call back; do not repeat it. "
                    "Briefly ask if they need anything else."}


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
    tools=[report_unanswered_question, end_call],
)
