"""Gemini text/audio calls outside the live conversation.

* `extract_fact`: owner's voice note -> structured, bilingual fact (structured output).
* `probe_ai_answer`: ask Gemini with Google Search grounding whether the public web
  now answers the question, and whether our page is among the cited sources.
"""

from __future__ import annotations

import json
import time

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app import config
from app.business import PROFILE

_client: genai.Client | None = None


def client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client()
    return _client


class ExtractedFact(BaseModel):
    transcript: str = Field(description="Verbatim transcript of the owner's voice note, in its original language.")
    answers_question: bool = Field(description="True only if the note actually answers the customer's question.")
    answer_en: str = Field(description="The owner's answer as one or two clear customer-facing sentences in English. Only what the owner said.")
    answer_hi: str = Field(description="The same answer in natural Hindi (Devanagari).")
    faq_question: str = Field(description="The customer's question, rewritten as a clean FAQ question in English.")
    details_missing: str = Field(description="Anything a customer would still need that the owner did not say, or empty.")


EXTRACT_PROMPT = """A customer of {name} ({city}) asked: "{question}"
The customer's own words were: "{caller_words}"

The attached audio (or typed text) is the owner's reply to that question. It may be in Hindi,
English or a mix, short, casual or misspelled (e.g. "any ur wish" means "anything you wish").
Transcribe it, then turn ONLY what the owner said into a customer-facing answer.
Do not add prices, times, areas or conditions the owner did not say.
Always fill answer_en and answer_hi when the owner said anything at all: phrase their reply as a full,
polite sentence that fits the question (e.g. "You can pack any items you wish in it."). Leave them empty
only if the recording is silent or unintelligible."""


FILL_PROMPT = """
The owner already has this draft answer with [blanks] for what only they know:
  English: "{draft_en}"
Their reply above fills in the blanks (it may be just a value, like "50 rupees"). Return the draft with the
blanks replaced by what they said, keeping the rest of its wording, in both English and Hindi. If their
reply is a whole new answer instead, use their answer. Never leave square brackets in the answer."""


async def extract_fact(audio: bytes | None, mime_type: str, question: str, caller_words: str,
                       text: str = "", draft_en: str = "") -> tuple[ExtractedFact, float]:
    """Owner's answer (a voice note, or typed text) -> structured bilingual fact.

    With draft_en (a suggested answer with [blanks]), the owner's words fill in the blanks."""
    t0 = time.perf_counter()
    answer_part = (types.Part.from_bytes(data=audio, mime_type=mime_type) if audio
                   else f"The owner typed this answer instead of recording a voice note (use it as the transcript): {text}")
    prompt = EXTRACT_PROMPT.format(**PROFILE, question=question, caller_words=caller_words)
    if draft_en:
        prompt += FILL_PROMPT.format(draft_en=draft_en)
    resp = await client().aio.models.generate_content(
        model=config.TEXT_MODEL,
        contents=[answer_part, prompt],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=ExtractedFact,
            temperature=0,
        ),
    )
    fact = resp.parsed if isinstance(resp.parsed, ExtractedFact) else ExtractedFact(**json.loads(resp.text))
    return fact, time.perf_counter() - t0


class CallerContext(BaseModel):
    caller_language: str = Field(description='The language the customer wants to be spoken to in: "English", "Hindi" '
                                             'or "Hindi-English mix". If they asked for a language, that one; otherwise '
                                             "the language of the customer's own lines (not the assistant's).")
    asked_language: str = Field(description='The language the customer explicitly asked Jawab to speak ("English please" '
                                            '-> "English"), or empty if they never asked.')
    context: str = Field(description="One short English sentence for the owner on what the customer is trying to do, "
                                     "e.g. \"Namkeen brand in Raipur; wants 5,000 printed boxes by 20 December.\" "
                                     "Only what the customer said. Empty if the question is all there is.")


CONTEXT_PROMPT = """A customer phoned {name} ({city}). The business's AI phone assistant could not answer
this question and passed it to the owner: "{question}"
The customer's own words were: "{caller_words}"

The call so far (the assistant always greets in Hindi-English, whatever the customer speaks):
{lines}"""


async def caller_context(question: str, caller_words: str, transcript: list[dict]) -> CallerContext:
    """The call so far -> the caller's language (for the callback) and a one-line context (for the owner)."""
    lines = "\n".join(f"{'Customer' if t.get('who') == 'caller' else 'Assistant'}: {t.get('text', '')}"
                      for t in transcript) or "(no transcript)"
    resp = await client().aio.models.generate_content(
        model=config.TEXT_MODEL,
        contents=CONTEXT_PROMPT.format(**PROFILE, question=question, caller_words=caller_words, lines=lines),
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=CallerContext,
            temperature=0,
        ),
    )
    return resp.parsed if isinstance(resp.parsed, CallerContext) else CallerContext(**json.loads(resp.text))


class Suggestion(BaseModel):
    coverage: str = Field(description='"full" if the confirmed facts fully answer the question, "partial" if they '
                                      'answer part of it, "general" if the facts do not help but the question is '
                                      'general know-how any expert in this trade could answer (see rules), '
                                      '"starter" otherwise (a fill-in answer for the owner).')
    answer_en: str = Field(description="A one or two sentence customer-facing answer in English. For "
                                       "\"starter\", blanks in square brackets for what only the owner knows.")
    answer_hi: str = Field(description="The same answer in natural Hindi (Devanagari), with the same [blanks].")
    faq_question: str = Field(description="The customer's question as a clean FAQ question in English.")
    used: list[int] = Field(description="The numbers of the facts the answer uses.")
    missing: str = Field(description="What the facts do not cover that the customer asked for, in a few words; "
                                     "empty if coverage is full.")


SUGGEST_PROMPT = """A customer of {name} ({city}) asked a question the phone assistant passed to the owner:
"{question}"  (customer's words: "{caller_words}")
{context}
These are the ONLY facts the owner has confirmed:
{facts}

Draft an answer the owner could send with one tap.
- Prefer the numbered facts. Never add a price, date, place, term, stock, availability or promise of this
  business that is not written there. If the facts cover only part of the question, answer that part and
  name the rest in "missing".
- If the facts don't help, but the question is general trade know-how that does not depend on this
  business's own prices, terms, stock, dates or policies (e.g. "what can I pack in a 3-ply box?",
  "is a 5-ply box stronger?"), write a short, cautious, generally true answer with coverage "general" and
  no fact numbers. The owner will check it before sending.
- Otherwise coverage is "starter": a short answer in the owner's voice with a blank in square brackets for
  everything only the owner knows, e.g. "Yes, we make plywood boxes in bulk. Sizes: [sizes]. Minimum
  order: [quantity]." or "We [do / do not] deliver on Sundays." Never fill a blank yourself, and keep any
  fact you do know from the list. The owner fills it in before it is sent."""


async def suggest_answer(question: str, caller_words: str, context: str, facts: list[dict]) -> Suggestion:
    """A suggested owner answer, built only from confirmed facts (the owner still approves it)."""
    numbered = "\n".join(f"{i}. Q: {f['question']} A: {f['answer']}" for i, f in enumerate(facts, 1)) or "(none)"
    resp = await client().aio.models.generate_content(
        model=config.TEXT_MODEL,
        contents=SUGGEST_PROMPT.format(**PROFILE, question=question, caller_words=caller_words, facts=numbered,
                                       context=f"What they're planning: {context}\n" if context else ""),
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=Suggestion,
            temperature=0,
        ),
    )
    return resp.parsed if isinstance(resp.parsed, Suggestion) else Suggestion(**json.loads(resp.text))


class ProbeResult(BaseModel):
    answered: bool
    answer: str
    cited_our_page: bool
    sources: list[str]


async def probe_ai_answer(question: str, our_url: str) -> ProbeResult:
    """Ask a grounded Gemini the customer's question as a stranger would."""
    q = f"{question} ({PROFILE['name']}, {PROFILE['area']}, {PROFILE['city']})"
    resp = await client().aio.models.generate_content(
        model=config.TEXT_MODEL,
        contents=q,
        config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())], temperature=0),
    )
    sources: list[str] = []
    try:
        gm = resp.candidates[0].grounding_metadata
        for ch in (gm.grounding_chunks or []):
            if ch.web and ch.web.uri:
                sources.append(ch.web.title or ch.web.uri)
    except (AttributeError, IndexError, TypeError):
        pass
    host = our_url.split("//")[-1].split("/")[0]
    text = resp.text or ""
    return ProbeResult(
        answered=bool(text.strip()),
        answer=text[:600],
        cited_our_page=any(host in s for s in sources),
        sources=sources[:8],
    )


async def to_hindi(answer_en: str) -> str:
    """The owner's English answer in natural Hindi (Devanagari), for callers who speak Hindi."""
    resp = await client().aio.models.generate_content(
        model=config.TEXT_MODEL,
        contents=f"Translate this answer a shop owner gives a customer into natural, polite Hindi (Devanagari). "
                 f"Keep numbers, prices and English product words as they are. Reply with the Hindi only.\n\n{answer_en}",
        config=types.GenerateContentConfig(temperature=0),
    )
    return (resp.text or "").strip()


class SlotCheck(BaseModel):
    ok: bool = Field(description="False only if the slot is clearly impossible: a closed day, outside the hours "
                                 "in the facts, already past, or midnight (12 am) at a business closed then. "
                                 "True if fine, or if the facts give no hours to check against.")
    problem: str = Field(description="If not ok: the problem in one short English sentence, with the right hours "
                                     "and the nearest slot that works (e.g. \"12 am is midnight; the clinic is "
                                     "open 10am to 2pm and 5pm to 9pm, so 12 noon Monday works\"). Else empty.")
    resolved: str = Field(description='The slot as an exact day, date and time, e.g. "Monday 14 December, 12 noon"; '
                                      "for a date only, just the day and date. Empty if it can't be worked out.")


async def check_slot(when: str, what: str, facts_text: str, now: str) -> SlotCheck:
    """Is this booking or delivery slot one the business can keep? (Hours come from the confirmed facts.)"""
    resp = await client().aio.models.generate_content(
        model=config.TEXT_MODEL,
        contents=f"""A caller of {PROFILE["name"]} ({PROFILE.get("kind", "business")}) wants: {what}
Requested time: "{when}"
Right now (India time): {now}
The business's confirmed facts (hours and days are here):
{facts_text}
Check the requested time against the hours and days. Only flag what is clearly impossible.""",
        config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=SlotCheck,
                                           temperature=0),
    )
    return resp.parsed if isinstance(resp.parsed, SlotCheck) else SlotCheck(**json.loads(resp.text))
