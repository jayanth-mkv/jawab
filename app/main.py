"""Jawab service: live voice calls, the owner's voice-answer loop, the public site and verification."""

from __future__ import annotations

import asyncio
import audioop  # stdlib through 3.12 (the image); resamples Gemini's 24 kHz voice for the phone
import base64
import html
import json
import logging
import re
import statistics
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from google.adk.agents import LiveRequestQueue
from google.adk.agents.run_config import RunConfig, StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel

from app import business, config, events
from app.agent import PromiseWatch, format_facts, in_background, resuggest_open, root_agent
from app.announce import announcement
from app.business import PROFILE, seed
from app.intelligence import extract_fact, probe_ai_answer, to_hindi
from app.store import advance, new_id, now, store

log = logging.getLogger("jawab")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

WEB = Path(__file__).resolve().parent.parent / "web"
APP_NAME = "jawab"
session_service = InMemorySessionService()
runner = Runner(app_name=APP_NAME, agent=root_agent, session_service=session_service)

app = FastAPI(title="Jawab")

# Pages and their CSS/JS change with every deploy. Without this, browsers reuse a cached copy for hours
# (the /try iframes especially), so a fix can be live yet unseen. Unchanged files still come back as a cheap 304.
REVALIDATE = {"Cache-Control": "no-cache"}


class RevalidatedStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: Any) -> Any:
        response = await super().get_response(path, scope)
        response.headers.update(REVALIDATE)
        return response


app.mount("/static", RevalidatedStaticFiles(directory=WEB / "static"), name="static")


@app.on_event("startup")
async def _startup() -> None:
    await business.load()  # the active business's profile, from the store (seeded the first time)


def check_code(code: str | None) -> None:
    if config.ACCESS_CODE and code != config.ACCESS_CODE:
        raise HTTPException(status_code=401, detail="access code required")


def code_of(request: Request) -> str | None:
    return request.headers.get("x-access-code") or request.query_params.get("code")


# ---------------------------------------------------------------- pages

for _page in ("try", "call", "owner", "dashboard", "demo", "box", "stage"):
    def _make(page: str):
        async def _serve() -> FileResponse:
            return FileResponse(WEB / f"{page}.html", headers=REVALIDATE)
        return _serve
    app.get(f"/{_page}", include_in_schema=False)(_make(_page))


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(WEB / "index.html", headers=REVALIDATE)


@app.get("/health", include_in_schema=False)
async def healthz() -> dict:
    return {"ok": True}


def faq_jsonld(facts: list[dict]) -> dict:
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": f["question"],
             "acceptedAnswer": {"@type": "Answer", "text": f["answer"]}}
            for f in facts
        ],
    }


def pretty_number(number: str) -> str:
    digits = re.sub(r"\D", "", number)
    if len(digits) == 12 and digits.startswith("91"):
        return f"+91 {digits[2:4]} {digits[4:8]} {digits[8:]}"
    return number


def dial_form(number: str) -> str:
    """How an Indian phone dials the number: 0 + area code + number, no "+91". Some phones add their own
    prefix (seen: "835") to a "+91" number opened from a QR code; the national form avoids that."""
    digits = re.sub(r"\D", "", number)
    if len(digits) == 12 and digits.startswith("91"):
        return "0" + digits[2:]
    return re.sub(r"[^\d+]", "", number)


def qr_svg(data: str) -> Response:
    import qrcode
    import qrcode.image.svg

    q = qrcode.QRCode(border=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
    q.add_data(data)
    q.make(fit=True)
    buf = qrcode.image.svg.SvgPathImage  # no Pillow needed
    out = q.make_image(image_factory=buf).to_string()
    return Response(out, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@app.get("/pitch")
async def pitch() -> HTMLResponse:
    """The finale deck. The call-in number and the demo code come from the server's settings, not the repo."""
    page = (WEB / "pitch.html").read_text(encoding="utf-8")
    page = page.replace("{{PHONE}}", html.escape(pretty_number(config.PLIVO_NUMBER) or "the Jawab number"))
    page = page.replace("{{CODE}}", quote(config.ACCESS_CODE))
    return HTMLResponse(page, headers=REVALIDATE)


@app.get("/pitch/qr-call.svg")
async def pitch_qr_call() -> Response:
    if not config.PLIVO_NUMBER:
        raise HTTPException(404, "no phone line configured")
    return qr_svg("tel:" + dial_form(config.PLIVO_NUMBER))


@app.get("/pitch/qr-try.svg")
async def pitch_qr_try() -> Response:
    return qr_svg(f"{config.PUBLIC_BASE_URL}/try?code={quote(config.ACCESS_CODE)}")


@app.get("/site", response_class=HTMLResponse, include_in_schema=False)
async def site() -> HTMLResponse:
    """The business's public page. Published facts become visible FAQ + FAQPage JSON-LD."""
    facts = [f for f in await store.list_facts() if f["status"] == "confirmed" and f.get("published")]
    business_ld = {
        "@context": "https://schema.org", "@type": PROFILE.get("schema_type", "LocalBusiness"), "name": PROFILE["name"],
        "address": PROFILE["address"], "telephone": PROFILE["phone"], "openingHours": PROFILE["hours"],
        "url": f"{config.PUBLIC_BASE_URL}/site",
    }
    items = []
    for f in facts:
        hi = f'<p class="hi" lang="hi">{html.escape(f["answer_hi"])}</p>' if f.get("answer_hi") else ""
        badge = '<span class="new">Answered by the owner</span>' if f.get("gap_id") else ""
        items.append(
            f'<details id="fact-{f["id"]}" open><summary>{html.escape(f["question"])} {badge}</summary>'
            f'<p>{html.escape(f["answer"])}</p>{hi}</details>'
        )
    page = (WEB / "site.html").read_text(encoding="utf-8")
    page = (page.replace("{{NAME}}", html.escape(PROFILE["name"]))
                .replace("{{EMOJI}}", PROFILE.get("emoji", ""))
                .replace("{{PLACE}}", html.escape(f'{PROFILE["area"]}, {PROFILE["city"]}'))
                .replace("{{ABOUT}}", html.escape(PROFILE["about"]))
                .replace("{{ADDRESS}}", html.escape(PROFILE["address"]))
                .replace("{{HOURS}}", html.escape(PROFILE["hours"]))
                .replace("{{PHONE}}", html.escape(PROFILE["phone"]))
                .replace("{{FAQ}}", "\n".join(items))
                .replace("{{JSONLD}}", json.dumps([business_ld, faq_jsonld(facts)], ensure_ascii=False).replace("</", "<\\/")))
    return HTMLResponse(page)


# ---------------------------------------------------------------- state and events

def metrics(gaps: list[dict]) -> dict:
    def durations(a: str, b: str) -> list[float]:
        return [g["times"][b] - g["times"][a] for g in gaps if a in g.get("times", {}) and b in g.get("times", {})]
    def med(xs: list[float]) -> float | None:
        return round(statistics.median(xs), 1) if xs else None
    count = lambda s: sum(1 for g in gaps if s in g.get("times", {}))  # noqa: E731
    return {
        "gaps": len(gaps), "answered": count("answered"), "called_back": count("called_back"),
        "published": count("published"), "verified": count("verified"),
        "median_seconds_to_owner_answer": med(durations("open", "answered")),
        "median_seconds_to_callback": med(durations("open", "called_back")),
        "median_seconds_to_verified": med(durations("open", "verified")),
    }


@app.get("/api/state")
async def state(request: Request) -> dict:
    check_code(code_of(request))
    gaps = await store.list_gaps()
    return {"profile": PROFILE, "facts": await store.list_facts(), "gaps": gaps, "orders": await store.list_orders(),
            "metrics": metrics(gaps), "phone_line": config.PLIVO_NUMBER}


STREAM_SECONDS = 120


@app.get("/api/events")
async def sse(request: Request) -> StreamingResponse:
    check_code(code_of(request))
    q = events.subscribe()

    async def stream():
        # Cloud Run can keep the server side of a closed tab's stream open for up to an hour, and every
        # open stream counts toward the instance's concurrency limit ("Rate exceeded"). So each stream
        # ends itself after STREAM_SECONDS; the page opens a new one first (the "reconnect" message).
        ends = time.monotonic() + STREAM_SECONDS
        try:
            yield "retry: 1000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                if time.monotonic() >= ends:
                    yield 'data: {"type": "reconnect"}\n\n'
                    await asyncio.sleep(5)  # the page's new stream is open by now
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {msg}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            events.unsubscribe(q)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/reset")
async def reset(request: Request) -> dict:
    check_code(code_of(request))
    await seed()
    events.publish("reset")
    return {"ok": True}


@app.get("/api/orders/{order_id}/announce")
async def announce_order(order_id: str, request: Request, voice: int = 0) -> Response:
    """The Jawab Box sound for an order: chime, then "Naya order aaya hai! ..." (WAV); ?voice=1 for the voice
    alone (pages play the chime at once and this when it is ready). <audio> sends ?code=."""
    check_code(code_of(request))
    order = next((o for o in await store.list_orders() if o["id"] == order_id), None)
    if not order:
        raise HTTPException(404, "order not found")
    try:
        audio, text = await announcement(order, chime=not voice)
    except RuntimeError:
        raise HTTPException(503, "voice unavailable") from None
    return Response(audio, media_type="audio/wav",
                    headers={"Cache-Control": "private, max-age=3600", "X-Announce-Text": quote(text)})


@app.get("/api/businesses")
async def businesses(request: Request) -> dict:
    check_code(code_of(request))
    return {"active": PROFILE["id"], "businesses": business.business_list()}


@app.post("/api/business/{business_id}")
async def use_business(business_id: str, request: Request) -> dict:
    """Switch the demo line to another business (its own profile, facts, questions and orders)."""
    check_code(code_of(request))
    try:
        profile = await business.switch(business_id)
    except KeyError:
        raise HTTPException(404, "unknown business") from None
    events.publish("reset")
    return {"ok": True, "profile": profile}


# ---------------------------------------------------------------- owner loop

@app.post("/api/gaps/{gap_id}/voice")
async def owner_voice(gap_id: str, request: Request, audio: UploadFile = File(...)) -> dict:
    """Owner's voice note -> draft fact (not yet confirmed)."""
    check_code(code_of(request))
    gap = await store.get_gap(gap_id)
    if not gap:
        raise HTTPException(404, "gap not found")
    data = await audio.read()
    if len(data) > 8_000_000:
        raise HTTPException(413, "voice note too long")
    mime = (audio.content_type or "audio/webm").split(";")[0]
    fact, seconds = await extract_fact(data, mime, gap["question"], gap.get("caller_words", ""), draft_en=open_blanks(gap))
    gap = await store.get_gap(gap_id) or gap  # re-read: the caller context may have landed meanwhile
    gap["draft"] = {**fact.model_dump(), "extract_seconds": round(seconds, 2)}
    await store.put_gap(gap)
    events.publish("gap", gap=gap)
    return gap["draft"]


class TextAnswer(BaseModel):
    text: str


@app.post("/api/gaps/{gap_id}/text")
async def owner_text(gap_id: str, body: TextAnswer, request: Request) -> dict:
    """Typed alternative to the voice note (noisy room, no microphone, or a judge who doesn't speak Hindi)."""
    check_code(code_of(request))
    gap = await store.get_gap(gap_id)
    if not gap:
        raise HTTPException(404, "gap not found")
    text = body.text.strip()[:1000]
    if not text:
        raise HTTPException(400, "answer is empty")
    fact, seconds = await extract_fact(None, "", gap["question"], gap.get("caller_words", ""), text=text,
                                       draft_en=open_blanks(gap))
    fact.transcript = text  # what the owner typed, word for word (the model sometimes echoes its prompt)
    if not fact.answer_en.strip():
        fact.answer_en, fact.answers_question = text, False
    gap = await store.get_gap(gap_id) or gap  # re-read: the caller context may have landed meanwhile
    gap["draft"] = {**fact.model_dump(), "extract_seconds": round(seconds, 2), "typed": True}
    await store.put_gap(gap)
    events.publish("gap", gap=gap)
    return gap["draft"]


BLANK = re.compile(r"\[[^\]]{1,60}\]")  # a [blank] the owner has not filled in yet


def open_blanks(gap: dict) -> str:
    """The English draft or suggestion the owner is filling in, if it still has [blanks]; else ''."""
    for d in (gap.get("draft") or {}, gap.get("suggestion") or {}):
        if BLANK.search(d.get("answer_en", "")):
            return d["answer_en"]
    return ""


class SuggestionBody(BaseModel):
    send: bool = True  # True: confirm it now (one tap). False: put it in the draft to edit first.


@app.post("/api/gaps/{gap_id}/suggestion")
async def owner_use_suggestion(gap_id: str, body: SuggestionBody, request: Request) -> dict:
    """The owner approves the answer Jawab suggested from their own confirmed facts.

    The text comes from the stored suggestion, never from the client, and only while every fact it
    was built from is still confirmed."""
    check_code(code_of(request))
    gap = await store.get_gap(gap_id)
    if not gap:
        raise HTTPException(404, "gap not found")
    sug = gap.get("suggestion")
    if not sug:
        raise HTTPException(409, "no suggestion for this question")
    for fid in sug.get("fact_ids", []):
        if await store.get_fact(fid) is None:
            raise HTTPException(409, "a fact behind this suggestion has changed; answer it yourself")
    if body.send and (sug["coverage"] == "starter" or BLANK.search(sug["answer_en"])):
        raise HTTPException(409, "fill in the blanks first")
    if body.send:
        return await owner_confirm(gap_id, ConfirmBody(faq_question=sug["faq_question"], answer_en=sug["answer_en"],
                                                       answer_hi=sug.get("answer_hi", ""), suggested=True), request)
    said = {"general": "Suggested (general knowledge)", "starter": "Fill-in answer: replace the [blanks]"}
    gap["draft"] = {"transcript": said.get(sug["coverage"], "Suggested from your confirmed facts"),
                    "answers_question": sug["coverage"] in ("full", "general", "starter"),
                    "answer_en": sug["answer_en"], "answer_hi": sug.get("answer_hi", ""),
                    "faq_question": sug["faq_question"], "details_missing": sug.get("missing", ""),
                    "extract_seconds": 0, "suggested": True}
    await store.put_gap(gap)
    events.publish("gap", gap=gap)
    return gap["draft"]


class ConfirmBody(BaseModel):
    faq_question: str
    answer_en: str
    answer_hi: str = ""
    suggested: bool = False


@app.post("/api/gaps/{gap_id}/confirm")
async def owner_confirm(gap_id: str, body: ConfirmBody, request: Request) -> dict:
    """Owner confirms the drafted fact. It becomes speakable immediately; the waiting caller hears it."""
    check_code(code_of(request))
    gap = await store.get_gap(gap_id)
    if not gap:
        raise HTTPException(404, "gap not found")
    if BLANK.search(body.answer_en):
        raise HTTPException(400, "Fill in the [blanks] before sending.")
    draft_en = ((gap.get("draft") or {}).get("answer_en") or "").strip()
    if body.answer_en.strip() and (BLANK.search(body.answer_hi) or not body.answer_hi.strip()
                                   or (draft_en and body.answer_en.strip() != draft_en)):
        try:  # the owner filled in or changed the English: the Hindi follows it
            body.answer_hi = await to_hindi(body.answer_en.strip())
        except Exception as exc:
            log.warning("gap %s: no Hindi: %r", gap_id, exc)
            body.answer_hi = "" if BLANK.search(body.answer_hi) else body.answer_hi
    fact = {
        "id": new_id(), "question": body.faq_question.strip(), "answer": body.answer_en.strip(),
        "answer_hi": body.answer_hi.strip(),
        "source": ("owner (approved suggestion)" if body.suggested or (gap.get("draft") or {}).get("suggested")
                   else "owner (typed)" if (gap.get("draft") or {}).get("typed") else "owner voice note"),
        "status": "confirmed",
        "published": False, "gap_id": gap_id, "created_at": now(),
        "transcript": (gap.get("draft") or {}).get("transcript", ""),
    }
    await store.put_fact(fact)
    gap["fact_id"] = fact["id"]
    advance(gap, "answered")
    delivered = events.deliver_to_call(gap.get("call_id", ""), {"gap_id": gap_id, "fact": fact})
    if delivered:
        gap["callback_channel"] = "same call"
        advance(gap, "called_back")
    await store.put_gap(gap)
    events.publish("gap", gap=gap)
    events.publish("fact", fact=fact)
    in_background(resuggest_open(gap_id))  # a similar waiting question can now use this answer
    if not delivered and gap.get("callback_consent", True):
        events.publish("callback_ready", gap_id=gap_id, call_id=gap.get("call_id", ""))
        if gap.get("caller_number") and plivo_ready():
            asyncio.create_task(dial_back(gap_id))
    return {"fact": fact, "delivered_in_call": delivered}


def plivo_ready() -> bool:
    return bool(config.PLIVO_AUTH_ID and config.PLIVO_AUTH_TOKEN and config.PLIVO_NUMBER)


async def dial_back(gap_id: str) -> None:
    """The caller hung up before the owner answered: phone them back from the business number."""
    gap = await store.get_gap(gap_id)
    if not gap:
        return
    digits = lambda n: re.sub(r"\D", "", n)  # noqa: E731
    answer_url = f"{config.PUBLIC_BASE_URL}/plivo/answer?" + urlencode(
        {"code": config.ACCESS_CODE, "mode": "callback", "gap": gap_id})
    try:
        async with httpx.AsyncClient(timeout=15) as http:
            r = await http.post(f"https://api.plivo.com/v1/Account/{config.PLIVO_AUTH_ID}/Call/",
                                auth=(config.PLIVO_AUTH_ID, config.PLIVO_AUTH_TOKEN),
                                json={"from": digits(config.PLIVO_NUMBER), "to": digits(gap["caller_number"]),
                                      "answer_url": answer_url, "answer_method": "POST"})
        dial = {"status": "dialing" if r.status_code < 300 else "failed", "http_status": r.status_code,
                "detail": r.text[:200] if r.status_code >= 300 else ""}
    except httpx.HTTPError as e:
        dial = {"status": "failed", "detail": repr(e)[:200]}
    log.info("callback for gap %s: %s", gap_id, dial)
    gap = await store.get_gap(gap_id) or gap
    gap["callback_dial"] = {**dial, "at": now()}
    await store.put_gap(gap)
    events.publish("gap", gap=gap)


async def verify_published(gap_id: str, fact_id: str) -> None:
    """Re-fetch the live public page and check the fact is visible and in FAQPage JSON-LD."""
    gap, fact = await store.get_gap(gap_id), await store.get_fact(fact_id)
    if not gap or not fact:
        return
    url = f"{config.PUBLIC_BASE_URL}/site"
    result: dict[str, Any] = {"url": url, "checked_at": now()}
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as http:
            t0 = time.perf_counter()
            r = await http.get(url, headers={"Cache-Control": "no-cache"})
            result["http_status"] = r.status_code
            result["fetch_ms"] = round((time.perf_counter() - t0) * 1000)
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', r.text, re.S)
        faq_ok = False
        for b in blocks:
            for node in json.loads(b.replace("<\\/", "</")) if b.strip().startswith("[") else [json.loads(b)]:
                if node.get("@type") == "FAQPage":
                    faq_ok = any(q.get("name") == fact["question"] and q["acceptedAnswer"]["text"] == fact["answer"]
                                 for q in node.get("mainEntity", []))
        result.update(visible=html.escape(fact["answer"]) in r.text, structured_data=faq_ok)
        result["ok"] = r.status_code == 200 and result["visible"] and faq_ok
    except Exception as exc:  # noqa: BLE001 -- verification must report, never crash
        result.update(ok=False, error=str(exc)[:200])
    gap["verification"] = result
    if result.get("ok"):
        advance(gap, "verified")
    await store.put_gap(gap)
    events.publish("gap", gap=gap)
    asyncio.create_task(run_probe(gap_id))


async def run_probe(gap_id: str) -> None:
    gap = await store.get_gap(gap_id)
    fact = gap and gap.get("fact_id") and await store.get_fact(gap["fact_id"])
    if not gap or not fact:
        return
    try:
        res = await probe_ai_answer(fact["question"], config.PUBLIC_BASE_URL)
        gap["ai_probe"] = {**res.model_dump(), "checked_at": now()}
    except Exception as exc:  # noqa: BLE001
        gap["ai_probe"] = {"error": str(exc)[:200], "checked_at": now()}
    await store.put_gap(gap)
    events.publish("gap", gap=gap)


@app.post("/api/facts/{fact_id}/publish")
async def publish_fact(fact_id: str, request: Request) -> dict:
    """Owner approves publishing the answer on the public site; verification follows."""
    check_code(code_of(request))
    fact = await store.get_fact(fact_id)
    if not fact:
        raise HTTPException(404, "fact not found")
    fact["published"] = True
    fact["published_at"] = now()
    await store.put_fact(fact)
    if fact.get("gap_id") and (gap := await store.get_gap(fact["gap_id"])):
        advance(gap, "published")
        await store.put_gap(gap)
        events.publish("gap", gap=gap)
        asyncio.create_task(verify_published(gap["id"], fact_id))
    events.publish("fact", fact=fact)
    return {"ok": True}


@app.post("/api/gaps/{gap_id}/probe")
async def probe(gap_id: str, request: Request) -> dict:
    check_code(code_of(request))
    await run_probe(gap_id)
    return (await store.get_gap(gap_id) or {}).get("ai_probe", {})


# ---------------------------------------------------------------- live voice

# Transcription placeholders, not words anyone said.
NOT_SPEECH = {"<no speech detected>", "...", "…"}


def callback_state(gap: dict, fact: dict | None) -> dict:
    """What the agent needs to call a customer back, in the language they chose on the first call."""
    return {
        "callback_question": gap.get("caller_words") or gap["question"],
        "callback_answer": fact["answer"] if fact else "",
        # The business's language, unless the caller asked for another one on the first call.
        "callback_language": gap.get("asked_language") or PROFILE.get("language", "Hindi"),
    }


class BrowserLine:
    """The /call page: binary frames are PCM16 audio (16 kHz up, 24 kHz down), text frames JSON control/events."""

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws

    async def receive(self) -> bytes | dict | None:
        msg = await self.ws.receive()
        if msg.get("type") == "websocket.disconnect":
            return None
        if (data := msg.get("bytes")) is not None:
            return data
        return json.loads(msg.get("text") or "{}")

    async def send_audio(self, pcm24: bytes) -> None:
        await self.ws.send_bytes(pcm24)

    async def send(self, msg: dict) -> None:
        await self.ws.send_text(json.dumps(msg))


class PlivoLine:
    """A real phone call: Plivo bidirectional audio stream, linear PCM 16 kHz both ways.

    Closing the WebSocket ends the stream, and with no XML after <Stream> Plivo hangs up the call.
    """

    def __init__(self, ws: WebSocket) -> None:
        self.ws, self.stream_id, self.resample = ws, "", None
        self.played = asyncio.Event()

    async def start(self) -> dict:
        while True:
            msg = await self.ws.receive()
            if msg.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect()
            d = json.loads(msg.get("text") or "{}")
            if d.get("event") == "start":
                self.stream_id = d["start"].get("streamId", "")
                return d["start"]

    async def receive(self) -> bytes | dict | None:
        while True:
            msg = await self.ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return None
            d = json.loads(msg.get("text") or "{}")
            ev = d.get("event")
            if ev == "media":
                return base64.b64decode(d["media"]["payload"])
            if ev == "playedStream":
                self.played.set()
            if ev == "stop":
                return None

    async def send_audio(self, pcm24: bytes) -> None:
        pcm16, self.resample = audioop.ratecv(pcm24, 2, 1, 24000, 16000, self.resample)
        for i in range(0, len(pcm16), 8000):  # ~0.25 s per message, well under Plivo's 64 KB limit
            await self.ws.send_text(json.dumps({"event": "playAudio", "media": {
                "contentType": "audio/x-l16", "sampleRate": 16000,
                "payload": base64.b64encode(pcm16[i:i + 8000]).decode()}}))

    async def send(self, msg: dict) -> None:
        if msg["type"] == "interrupted":  # the caller talked over Jawab: drop what is queued
            self.resample = None
            await self.ws.send_text(json.dumps({"event": "clearAudio", "streamId": self.stream_id}))
        elif msg["type"] == "agent_hangup":  # let the goodbye finish playing, then hang up
            self.played.clear()
            await self.ws.send_text(json.dumps({"event": "checkpoint", "streamId": self.stream_id, "name": "bye"}))
            try:
                await asyncio.wait_for(self.played.wait(), timeout=15)
            except TimeoutError:
                pass


@app.websocket("/ws/call")
async def call(ws: WebSocket) -> None:
    """Browser <-> Gemini Live bridge."""
    params = ws.query_params
    # Accept first so the browser receives the 4401 close code (a pre-accept close is just a 403 to the client).
    await ws.accept()
    if config.ACCESS_CODE and params.get("code") != config.ACCESS_CODE:
        await ws.close(code=4401, reason="access code required")
        return
    await run_call(BrowserLine(ws), ws, params.get("call_id") or new_id(), params.get("mode", "inbound"), params.get("gap", ""),
                   caller_key="web-" + re.sub(r"[^a-zA-Z0-9-]", "", params.get("caller", ""))[:40] if params.get("caller") else "")


@app.api_route("/plivo/answer", methods=["GET", "POST"])
async def plivo_answer(request: Request) -> Response:
    """Plivo answer_url: stream the call's audio to /ws/plivo. Configure it as .../plivo/answer?code=ACCESS_CODE."""
    check_code(request.query_params.get("code"))
    form = dict(await request.form()) if request.method == "POST" else dict(request.query_params)
    base = (config.PUBLIC_BASE_URL or str(request.base_url)).rstrip("/")
    mode = "callback" if request.query_params.get("mode") == "callback" else "inbound"
    # On a callback we dialled the customer, so their number is "To".
    caller = str(form.get("To" if mode == "callback" else "From", ""))
    ws_url = base.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/ws/plivo?" + urlencode(
        {"code": config.ACCESS_CODE, "from": caller, "call": str(form.get("CallUUID", "")),
         "mode": mode, "gap": request.query_params.get("gap", "")})
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
           '  <Stream bidirectional="true" keepCallAlive="true" noiseCancellation="true" noiseCancellationLevel="80" contentType="audio/x-l16;rate=16000">'
           f"{html.escape(ws_url)}</Stream>\n</Response>")
    return Response(xml, media_type="application/xml")


@app.websocket("/ws/plivo")
async def plivo_call(ws: WebSocket) -> None:
    """Plivo <-> Gemini Live bridge for a real phone call."""
    params = ws.query_params
    await ws.accept()
    if config.ACCESS_CODE and params.get("code") != config.ACCESS_CODE:
        await ws.close(code=1008)
        return
    line = PlivoLine(ws)
    try:
        start = await line.start()
    except WebSocketDisconnect:
        return
    call_id = "ph-" + (params.get("call") or start.get("callId") or new_id())[:12]
    mode = "callback" if params.get("mode") == "callback" else "inbound"
    await run_call(line, ws, call_id, mode, params.get("gap", ""), caller_number=params.get("from", ""))


class Silence:
    """How long the line has been quiet (no caller speech, no agent audio), and what to tell the agent.

    Normal call: ask once if they are there, then say goodbye. Caller holding for the owner's answer: say
    you will call back with it and ask if they need anything else, check up to three times in all, then
    say you heard nothing, promise the callback and hang up."""

    ASK, END = 15, 12                            # seconds
    HOLD_FIRST, HOLD_GAP, HOLD_ASKS = 20, 12, 3  # while the caller holds for the owner's answer
    GOODBYE = "[SILENCE] Still no answer."

    def __init__(self) -> None:
        self.last, self.asks, self.waiting = time.monotonic(), 0, False

    @property
    def asked(self) -> bool:
        return self.asks > 0

    def heard(self) -> None:
        self.last, self.asks = time.monotonic(), 0

    def spoke(self) -> None:
        self.last = time.monotonic()

    def _ask(self, msg: str) -> str:
        self.asks, self.last = self.asks + 1, time.monotonic()
        return msg

    def _goodbye(self, msg: str) -> str:
        self.last = time.monotonic() + 3600  # once
        return self.GOODBYE + " " + msg

    def check(self) -> str:
        """'' (nothing to do) or a [SILENCE] message for the agent; the GOODBYE one ends the call."""
        quiet = time.monotonic() - self.last
        if self.waiting:
            if self.asks == 0 and quiet >= self.HOLD_FIRST:
                return self._ask("[SILENCE] The caller is holding for the owner's answer and has gone quiet. In one or "
                                 "two short sentences say you are still checking with the owner and will call them back "
                                 "as soon as you have the answer, and ask if they need anything else meanwhile.")
            if 0 < self.asks < self.HOLD_ASKS and quiet >= self.HOLD_GAP:
                return self._ask("[SILENCE] Still no reply from the caller. Ask once, very briefly, if they are still there.")
            if self.asks >= self.HOLD_ASKS and quiet >= self.HOLD_GAP:
                return self._goodbye("In one short sentence say you did not hear anything, that you will call them back "
                                     "with the owner's answer, say goodbye in their language, then call end_call.")
            return ""
        if self.asks == 0 and quiet >= self.ASK:
            return self._ask("[SILENCE] The caller has said nothing for a while. Ask once, very briefly, if they are still there.")
        if self.asks and quiet >= self.END:
            return self._goodbye("In one short sentence say you could not hear them and they can call again any time, "
                                 "say goodbye in their language, then call end_call. Do not promise a callback.")
        return ""


async def caller_history(caller_key: str) -> str:
    """What this caller talked about before (their last calls, questions and answers), for the agent."""
    if not caller_key:
        return ""
    out = []
    for c in await store.calls_of(caller_key, limit=3):
        when = time.strftime("%d %b %H:%M", time.gmtime(c["created_at"] + 19800))  # IST
        lines = "\n".join(f"    {'Caller' if ln['who'] == 'caller' else 'You'}: {ln['text']}" for ln in c.get("lines", [])[-14:])
        out.append(f"- Call on {when} IST:\n{lines}")
    for o in [o for o in await store.list_orders() if o.get("caller_key") == caller_key][:3]:
        bits = [o.get("quantity"), o.get("item"), o.get("place") and f"for {o['place']}", o.get("when") and f"by {o['when']}"]
        who = [o.get("customer") and f"name: {o['customer']}",
               any(ch.isdigit() for ch in o.get("callback_number", "")) and f"callback number: {o['callback_number']}"]
        out.append(f"- Their {o.get('kind', 'order')}: " + " ".join(b for b in bits if b)
                   + (f" ({', '.join(w for w in who if w)})" if any(who) else ""))
    for g in [g for g in await store.list_gaps() if g.get("caller_key") == caller_key][:5]:
        f = await store.get_fact(g["fact_id"]) if g.get("fact_id") else None
        out.append(f"- They asked: {g['question']} -> " + (f"answered by the owner: {f['answer']}" if f else "owner has not answered yet"))
    return "\n".join(out)


async def known_name(caller_key: str) -> str:
    """The name a returning caller gave on an earlier order, if any."""
    if not caller_key:
        return ""
    return next((o["customer"] for o in await store.list_orders()
                 if o.get("caller_key") == caller_key and o.get("customer")), "")


async def run_call(line: BrowserLine | PlivoLine, ws: WebSocket, call_id: str, mode: str, gap_id: str,
                   caller_number: str = "", caller_key: str = "") -> None:
    """One caller <-> one Gemini Live session. Every call gets its own session, so calls run side by side."""
    channel = "phone" if isinstance(line, PlivoLine) else "web"
    caller_key = caller_key or (re.sub(r"\D", "", caller_number)[-10:] if caller_number else "")
    facts = await store.list_facts()
    state: dict[str, Any] = {"call_id": call_id, "mode": mode, "facts_text": format_facts(facts),
                             "caller_number": caller_number, "caller_key": caller_key,
                             "history_text": await caller_history(caller_key)}
    callback_gap = None
    if mode == "callback" and (callback_gap := await store.get_gap(gap_id)):
        state.update(callback_state(callback_gap, await store.get_fact(callback_gap.get("fact_id") or "")))
    session = await session_service.create_session(app_name=APP_NAME, user_id=f"caller-{call_id}", state=state)

    lrq = LiveRequestQueue()
    run_config = RunConfig(
        streaming_mode=StreamingMode.BIDI,
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=config.VOICE_NAME))
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        # Noise: start a caller turn only on clear speech, and let short pauses pass without cutting them off.
        realtime_input_config=types.RealtimeInputConfig(automatic_activity_detection=types.AutomaticActivityDetection(
            start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_LOW,
            end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
            prefix_padding_ms=200, silence_duration_ms=700)),
        # Reliability: reconnect a dropped model connection inside the same call, and keep long calls in context.
        session_resumption=types.SessionResumptionConfig(),
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
    )
    inbox = events.open_call_inbox(call_id)
    transcript = events.open_call_transcript(call_id)  # attached to any gap reported on this call
    started = time.perf_counter()
    first_audio_ms: list[float] = []
    await line.send({"type": "session", "call_id": call_id, "mode": mode})
    events.publish("call", call_id=call_id, status="started", mode=mode, channel=channel)

    if callback_gap:
        advance(callback_gap, "called_back")
        callback_gap["callback_channel"] = "outbound callback"
        await store.put_gap(callback_gap)
        events.publish("gap", gap=callback_gap)
        lrq.send_content(types.Content(role="user", parts=[types.Part(text="[CALL_CONNECTED] The customer picked up. Speak now.")]))
    else:
        # The business picks up with a greeting, so the caller never hears dead air.
        name = await known_name(caller_key)
        who = (f" It is a returning caller, {name}: greet them warmly by name in your first sentence, like a regular."
               if name else " It is a returning caller: greet them warmly, like a regular." if state["history_text"] else "")
        lrq.send_content(types.Content(role="user", parts=[types.Part(
            text=f"[CALL_CONNECTED] Incoming call. Answer the phone now.{who}")]))

    async def upstream() -> None:
        while True:
            item = await line.receive()
            if item is None:
                raise WebSocketDisconnect()
            if isinstance(item, bytes):
                lrq.send_realtime(types.Blob(data=item, mime_type="audio/pcm;rate=16000"))
            elif item.get("type") == "hangup":
                return
            elif item.get("type") == "text":
                quiet.heard()
                transcript.said("caller", item["text"])
                lrq.send_content(types.Content(role="user", parts=[types.Part(text=item["text"])]))

    ending = asyncio.Event()  # set when the agent calls end_call
    quiet = Silence()

    async def hang_up_for_agent(reason: str) -> None:
        await line.send({"type": "agent_hangup", "reason": reason})

    promises = PromiseWatch()  # a promise to check with Ritu ji must come with a reported question

    async def downstream() -> None:
        user_turn_at: float | None = None
        end_reason = ""
        async for event in runner.run_live(user_id=session.user_id, session_id=session.id,
                                           live_request_queue=lrq, run_config=run_config):
            for tr in (event.input_transcription, event.output_transcription):
                if tr and tr.text and tr.text.strip() in NOT_SPEECH:
                    tr.text = ""  # e.g. the silent turn after a tool call: not a line for the screen
            if event.input_transcription and event.input_transcription.text:
                user_turn_at = user_turn_at or time.perf_counter()
                quiet.heard()
                transcript.add("caller", event.input_transcription.text, bool(event.input_transcription.finished))
                await line.send({"type": "caller_text", "text": event.input_transcription.text,
                                 "final": bool(event.input_transcription.finished)})
            if event.output_transcription and event.output_transcription.text:
                transcript.add("agent", event.output_transcription.text, bool(event.output_transcription.finished))
                promises.agent_said(event.output_transcription.text)
                await line.send({"type": "agent_text", "text": event.output_transcription.text,
                                 "final": bool(event.output_transcription.finished)})
            if event.content and event.content.parts:
                for part in event.content.parts:
                    if part.inline_data and part.inline_data.data and (part.inline_data.mime_type or "").startswith("audio/"):
                        if user_turn_at is not None:
                            first_audio_ms.append((time.perf_counter() - user_turn_at) * 1000)
                            await line.send({"type": "latency", "ms": round(first_audio_ms[-1])})
                            user_turn_at = None
                        quiet.spoke()
                        await line.send_audio(part.inline_data.data)
            for fc in event.get_function_calls() or []:
                await line.send({"type": "tool", "name": fc.name, "args": fc.args})
                if fc.name in ("report_unanswered_question", "save_order"):
                    promises.report()  # "Ritu ji will call you back" is expected after either one
                if fc.name == "report_unanswered_question":
                    quiet.waiting = True  # the caller may hold the line for the owner's answer
                if fc.name == "end_call":
                    end_reason = (fc.args or {}).get("reason", "")
                    ending.set()
            if event.interrupted:
                transcript.end_turn()
                await line.send({"type": "interrupted"})
            if event.turn_complete:
                transcript.end_turn()
                user_turn_at = None
                await line.send({"type": "turn_complete"})
                if ending.is_set():  # goodbye has been fully generated: hang up
                    await hang_up_for_agent(end_reason)
                    return
                if promises.turn_complete():
                    log.info("call %s: callback promised without a report; nudging the agent", call_id)
                    lrq.send_content(types.Content(role="user", parts=[types.Part(text=PromiseWatch.NUDGE)]))
                    await line.send({"type": "nudge", "reason": "promise_without_report"})

    async def owner_answers() -> None:
        while True:
            item = await inbox.get()
            f = item["fact"]
            promises.owner_answer()
            quiet.waiting = False
            quiet.spoke()
            lrq.send_content(types.Content(role="user", parts=[types.Part(
                text=f"[OWNER_ANSWER] Question: {f['question']} Answer from {PROFILE['owner_title']}: {f['answer']} "
                     "Tell the caller now, in the language you are using with them.")]))
            await line.send({"type": "owner_answer", "fact": f})

    async def end_watchdog() -> None:
        # If the model never sends turn_complete after end_call, hang up anyway.
        await ending.wait()
        await asyncio.sleep(8)
        await hang_up_for_agent("timeout after end_call")

    async def silence_watch() -> None:
        # Nobody talking: ask once if they are there, then say goodbye and hang up. Holding for the owner's
        # answer is not silence to end on, so that wait is much longer.
        while not ending.is_set():
            await asyncio.sleep(1)
            msg = quiet.check()
            if not msg:
                continue
            log.info("call %s: %s", call_id, msg)
            lrq.send_content(types.Content(role="user", parts=[types.Part(text=msg)]))
            if msg.startswith(Silence.GOODBYE):
                await asyncio.sleep(12)  # time for the goodbye; end_call normally ends the call first
                if not ending.is_set():
                    await hang_up_for_agent("caller silent")
                return

    async def timer() -> None:
        await asyncio.sleep(config.MAX_CALL_SECONDS)
        await line.send({"type": "time_limit"})

    tasks = [asyncio.create_task(c) for c in (upstream(), downstream(), owner_answers(), end_watchdog(), silence_watch(), timer())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t.exception() and not isinstance(t.exception(), WebSocketDisconnect):
                log.error("call %s ended with error: %r", call_id, t.exception())
    finally:
        for t in tasks:
            t.cancel()
        lrq.close()
        events.close_call_inbox(call_id)
        lines = events.call_transcript(call_id, 40)
        events.close_call_transcript(call_id)
        if caller_key and lines:  # remembered for this caller's next call
            try:
                await store.put_call({"id": call_id, "caller_key": caller_key, "channel": channel, "mode": mode,
                                      "created_at": now() - (time.perf_counter() - started), "lines": lines[-40:]})
            except Exception as exc:  # noqa: BLE001 -- memory is a bonus, never fail the hang-up
                log.warning("call %s: not saved: %r", call_id, exc)
        events.publish("call", call_id=call_id, status="ended", channel=channel,
                       seconds=round(time.perf_counter() - started),
                       median_first_audio_ms=round(statistics.median(first_audio_ms)) if first_audio_ms else None)
        try:
            await ws.close()
        except (RuntimeError, WebSocketDisconnect):
            pass


@app.exception_handler(HTTPException)
async def _http_exc(_: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
