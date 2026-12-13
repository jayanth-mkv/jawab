"""Offline tests for the Missed-Answer Loop (no Google Cloud calls)."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from app import events
from app.agent import format_facts
from app.main import app, faq_jsonld
from app.store import GAP_FLOW, advance, new_id, now, store


@pytest.fixture()
def client():
    with TestClient(app) as c:
        c.post("/api/reset")
        yield c


def make_gap(**kw):
    g = {"id": new_id(), "question": "Do you deliver on Sunday?", "caller_words": "Sunday delivery?",
         "callback_consent": True, "call_id": "call-1", "status": "open", "times": {"open": now()},
         "created_at": now(), "fact_id": None, "draft": None}
    g.update(kw)
    return g


def test_gap_status_only_moves_forward():
    g = make_gap()
    advance(g, "published")
    advance(g, "answered")  # late event must not move it backward
    assert g["status"] == "published"
    assert set(g["times"]) == {"open", "published", "answered"}
    assert GAP_FLOW[0] == "open" and GAP_FLOW[-1] == "verified"


def test_only_confirmed_facts_reach_the_agent():
    facts = [{"question": "A?", "answer": "yes", "status": "confirmed"},
             {"question": "B?", "answer": "draft", "status": "draft"}]
    text = format_facts(facts)
    assert "A?" in text and "B?" not in text


def test_faq_jsonld_shape():
    ld = faq_jsonld([{"question": "Q1", "answer": "A1"}])
    assert ld["@type"] == "FAQPage"
    assert ld["mainEntity"][0]["acceptedAnswer"]["text"] == "A1"


def test_site_publishes_structured_data(client):
    page = client.get("/site").text
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)
    nodes = json.loads(blocks[0].replace("<\\/", "</"))
    assert {n["@type"] for n in nodes} == {"LocalBusiness", "FAQPage"}


@pytest.mark.anyio
async def test_confirm_reaches_live_call_and_is_unpublished_until_approved(client):
    gap = make_gap(call_id="live-call")
    await store.put_gap(gap)
    inbox = events.open_call_inbox("live-call")
    try:
        r = client.post(f"/api/gaps/{gap['id']}/confirm",
                        json={"faq_question": "Do you deliver on Sunday?", "answer_en": "Yes, 11am to 5pm."})
        body = r.json()
        assert body["delivered_in_call"] is True
        assert inbox.get_nowait()["fact"]["answer"] == "Yes, 11am to 5pm."
        saved = await store.get_gap(gap["id"])
        assert saved["status"] == "called_back" and saved["callback_channel"] == "same call"
        # Confirmed facts are speakable at once, but stay off the website until the owner approves.
        assert "11am to 5pm" not in client.get("/site").text
    finally:
        events.close_call_inbox("live-call")


@pytest.mark.anyio
async def test_callback_offered_when_caller_hung_up(client):
    gap = make_gap(call_id="ended-call")
    await store.put_gap(gap)
    q = events.subscribe()
    try:
        client.post(f"/api/gaps/{gap['id']}/confirm", json={"faq_question": "Q?", "answer_en": "A."})
        kinds = []
        while not q.empty():
            kinds.append(json.loads(q.get_nowait())["type"])
        assert "callback_ready" in kinds
        assert (await store.get_gap(gap["id"]))["status"] == "answered"
    finally:
        events.unsubscribe(q)


@pytest.mark.anyio
async def test_callback_speaks_the_language_the_caller_chose(client):
    from types import SimpleNamespace

    from app import agent
    from app.agent import instruction, report_unanswered_question
    from app.intelligence import CallerContext
    from app.main import callback_state

    async def fake_context(*_):
        return CallerContext(caller_language="English", asked_language="English", context="Birthday party tonight.")
    agent.caller_context = fake_context  # the enrichment's text-model calls, offline

    async def no_suggestion(*_):
        raise RuntimeError("offline")
    agent.suggest_answer = no_suggestion
    ctx = SimpleNamespace(state={"call_id": "call-en"})
    res = await report_unanswered_question("Do you sell pasta?", "Do you have pasta?", True, ctx)
    await agent.enrich_gap(res["gap_id"])
    gap = await store.get_gap(res["gap_id"])
    assert gap["context"] == "Birthday party tonight."
    assert gap["caller_language"] == "English"
    state = callback_state(gap, {"answer": "No, we don't sell pasta."})
    assert state["callback_language"] == "English"
    text = instruction(SimpleNamespace(state={"mode": "callback", **state}))
    assert "Speak English from your very first word" in text
    # Speaking some English is not asking for it: the business's language (Hindi) stays the default.
    assert callback_state(make_gap(caller_language="English"), None)["callback_language"] == "Hindi"
    assert "speak Hindi for the whole call" in instruction(SimpleNamespace(state={"facts_text": "-"}))


def test_transcript_merges_streamed_chunks_into_lines():
    t = events.Transcript()
    t.add("caller", "Do you have ", False)
    t.add("caller", "pasta?", False)
    t.add("caller", "Do you have pasta?", True)       # the final repeats the whole utterance
    t.add("agent", "I'll check with ", False)
    t.add("agent", "Ritu ji.", False)
    t.end_turn()                                       # turn ends without a final: keep the chunks
    t.add("agent", "I'll check with Ritu ji.", True)   # a late duplicate final is dropped
    t.said("caller", "Okay, thanks")
    assert t.recent() == [{"who": "caller", "text": "Do you have pasta?"},
                          {"who": "agent", "text": "I'll check with Ritu ji."},
                          {"who": "caller", "text": "Okay, thanks"}]
    assert len(t.recent(2)) == 2


@pytest.mark.anyio
async def test_gap_carries_context_and_the_call_so_far(client):
    from types import SimpleNamespace

    from app.agent import report_unanswered_question

    t = events.open_call_transcript("call-ctx")
    try:
        t.said("caller", "I need pasta for my son's birthday tonight.")
        ctx = SimpleNamespace(state={"call_id": "call-ctx"})
        res = await report_unanswered_question("Do you sell pasta?", "Do you have pasta?", True, ctx)
        gap = await store.get_gap(res["gap_id"])
        assert gap["transcript"] == [{"who": "caller", "text": "I need pasta for my son's birthday tonight."}]
        assert client.get("/api/state").json()["gaps"][0]["transcript"] == gap["transcript"]
    finally:
        events.close_call_transcript("call-ctx")
    assert events.call_transcript("call-ctx") == []


@pytest.mark.anyio
async def test_save_order_lands_with_the_owner_and_reset_clears_it(client):
    from types import SimpleNamespace

    from app.agent import save_order

    q = events.subscribe()
    try:
        res = await save_order("printed 3-ply boxes", "5,000", "two-colour print", "Raipur", "20 December",
                               "Agarwal Namkeen", "98260 12345", SimpleNamespace(state={"call_id": "call-ord"}))
        assert res["status"] == "order_saved"
        orders = client.get("/api/state").json()["orders"]
        assert len(orders) == 1 and orders[0]["place"] == "Raipur" and orders[0]["call_id"] == "call-ord"
        assert json.loads(q.get_nowait())["type"] == "order"
    finally:
        events.unsubscribe(q)
    client.post("/api/reset")
    assert client.get("/api/state").json()["orders"] == []


def test_saving_an_order_is_not_an_unreported_promise():
    from app.agent import PromiseWatch

    w = PromiseWatch()
    w.agent_said("5,000 printed boxes, Raipur, by 20 December. Sahi hai? Ritu ji aapko call back karengi.")
    assert not w.turn_complete()
    w.report()  # save_order, reported like a gap
    w.agent_said("Order note kar liya. Ritu ji aapko call back karengi.")
    assert not w.turn_complete()


def test_pages_and_assets_are_revalidated(client):
    # A deploy must reach browsers at once: no stale stylesheet inside the /try iframes.
    for path in ("/try", "/call?embed=1", "/static/style.css"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
    etag = client.get("/static/style.css").headers["etag"]
    assert client.get("/static/style.css", headers={"if-none-match": etag}).status_code == 304


def test_promise_without_report_is_caught():
    from app.agent import PromiseWatch

    def turns(*said, report_at=None, owner_at=None):
        w, nudges = PromiseWatch(), []
        for i, text in enumerate(said):
            w.agent_said(text)
            if i == report_at:
                w.report()
            if i == owner_at:
                w.owner_answer()
            nudges.append(w.turn_complete())
        return nudges

    # Lines from real calls where the caller talked over the consent question and nothing was reported.
    assert turns("Main Ritu ji se confirm karke aapko kuch hi der mein call karti hoon. Kya theek hai?",
                 "Theek hai, main Ritu ji se pooch kar aapko jald hi call back karti hoon.") == [False, True]
    assert turns("I'll need to check with Ritu ji about pasta and call you back. Is that okay?",
                 "Thank you. I've noted down your request, and Ritu ji will call you back shortly.") == [False, True]
    assert turns("I am not sure if we have pasta. Let me quickly confirm with Ritu ji and call you back.",
                 "Thank you, I will do that. Is there anything else I can help you with?") == [False, True]
    # The normal flow: promise, consent, report; then a recap of the promise is not a new one.
    assert turns("I'll check with Ritu ji and call you back. Is that okay?", "Thank you! Anything else?",
                 "Ritu ji will call you back shortly.", "Our cakes start at 450 rupees.", report_at=1) == [False] * 4
    # If the reply to the nudge still has no report, nudge once more, then stop.
    assert turns("Main Ritu ji se pooch kar call back karti hoon.", "Theek hai.", "Theek hai, call karti hoon.",
                 "Ji.", "Ji.") == [False, True, True, False, False]
    assert turns("Main Ritu ji se pooch kar call back karti hoon.", "Theek hai.", "Theek hai.", report_at=2) \
        == [False, True, False]
    # A turn with no speech (an interruption) doesn't count as the reply to a promise.
    assert turns("Main Ritu ji se pooch kar call back karti hoon. Theek hai?", "", "Ji, theek hai.") == [False, False, True]
    # Telling the caller the owner's answer, or a callback greeting, is not a promise.
    assert turns("Ritu ji just confirmed we deliver to Palasia on Sunday.", "Ritu ji ne abhi confirm kiya hai.",
                 owner_at=0) == [False, False]
    assert turns("Hello, I'm calling you back from Sweet Crumbs Bakery about your question.", "Anything else?") == [False, False]


def test_access_code_gates_api(monkeypatch, client):
    from app import config
    monkeypatch.setattr(config, "ACCESS_CODE", "secret")
    assert client.get("/api/state").status_code == 401
    assert client.get("/api/state", headers={"x-access-code": "secret"}).status_code == 200
    assert client.get("/site").status_code == 200  # the public website stays open


def test_plivo_answer_streams_the_call_to_our_websocket(client):
    r = client.post("/plivo/answer", data={"From": "919826012345", "CallUUID": "abc-123", "To": "917314001234"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml")
    assert 'bidirectional="true"' in r.text and 'contentType="audio/x-l16;rate=16000"' in r.text
    assert "/ws/plivo?" in r.text and "from=919826012345&amp;call=abc-123" in r.text


@pytest.mark.anyio
async def test_plivo_line_sends_16k_audio_and_clears_on_interrupt():
    import base64

    from app.main import PlivoLine

    sent = []

    class FakeWS:
        async def send_text(self, t):
            sent.append(json.loads(t))

    line = PlivoLine(FakeWS())
    line.stream_id = "s1"
    await line.send_audio(b"\x00\x01" * 2400)  # 0.1 s at 24 kHz
    assert sent[0]["event"] == "playAudio" and sent[0]["media"]["sampleRate"] == 16000
    assert abs(len(base64.b64decode(sent[0]["media"]["payload"])) - 3200) <= 4  # 0.1 s at 16 kHz
    await line.send({"type": "interrupted"})
    assert sent[-1] == {"event": "clearAudio", "streamId": "s1"}


@pytest.mark.anyio
async def test_phone_caller_who_hung_up_is_dialled_back(client, monkeypatch):
    import httpx

    from app import config
    from app import main as m

    monkeypatch.setattr(config, "PLIVO_AUTH_ID", "MAID")
    monkeypatch.setattr(config, "PLIVO_AUTH_TOKEN", "tok")
    monkeypatch.setattr(config, "PLIVO_NUMBER", "+91 80 0000 0002")
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["body"] = str(req.url), json.loads(req.content)
        return httpx.Response(201, json={"message": "call fired"})
    real = httpx.AsyncClient
    monkeypatch.setattr(m.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    gap = make_gap(call_id="ph-gone", caller_number="+919826012345")
    await store.put_gap(gap)
    await m.dial_back(gap["id"])
    assert seen["url"] == "https://api.plivo.com/v1/Account/MAID/Call/"
    assert seen["body"]["from"] == "918000000002" and seen["body"]["to"] == "919826012345"
    assert "mode=callback" in seen["body"]["answer_url"] and f"gap={gap['id']}" in seen["body"]["answer_url"]
    assert (await store.get_gap(gap["id"]))["callback_dial"]["status"] == "dialing"
    # Plivo then asks for the call's XML: the customer is "To", and the stream runs in callback mode.
    r = client.post(f"/plivo/answer?mode=callback&gap={gap['id']}", data={"From": "918000000002", "To": "919826012345"})
    assert "from=919826012345" in r.text and "mode=callback" in r.text


@pytest.mark.anyio
async def test_owner_sends_a_suggested_answer_in_one_tap(client):
    facts = await store.list_facts()
    price = next(f for f in facts if "3-ply" in f["question"])
    gap = make_gap(question="What is your price list?", suggestion={
        "coverage": "partial", "answer_en": "A 3-ply box is about 18 to 22 rupees.", "answer_hi": "",
        "faq_question": "What is your price list?", "missing": "laminated boxes",
        "fact_ids": [price["id"]], "based_on": [price["question"]]})
    gap["call_id"] = "call-gone"  # the caller has hung up
    await store.put_gap(gap)
    r = client.post(f"/api/gaps/{gap['id']}/suggestion", json={"send": True})
    assert r.status_code == 200 and r.json()["fact"]["answer"] == "A 3-ply box is about 18 to 22 rupees."
    assert r.json()["fact"]["source"] == "owner (approved suggestion)"
    assert (await store.get_gap(gap["id"]))["status"] == "answered"


def test_suggestion_is_refused_once_its_facts_are_gone(client):
    import asyncio

    gap = make_gap(suggestion={"coverage": "full", "answer_en": "x", "faq_question": "q",
                               "fact_ids": ["deleted-fact"], "based_on": ["?"]})
    asyncio.run(store.put_gap(gap))
    assert client.post(f"/api/gaps/{gap['id']}/suggestion", json={"send": True}).status_code == 409


def test_each_business_gets_its_own_prompt_facts_and_data(client):
    from types import SimpleNamespace

    from app.agent import instruction

    def prompt():
        facts = "\n".join(f["question"] for f in client.get("/api/state").json()["facts"])
        return instruction(SimpleNamespace(state={"facts_text": facts})), facts

    text, facts = prompt()
    assert "Sharma Packaging" in text and "Ritu ji" in text and "3-ply" in facts
    assert client.post("/api/business/city-care-clinic-indore").status_code == 200
    try:
        text, facts = prompt()
        assert "City Care Clinic" in text and "Dr. Mehta" in text and "appointment" in text
        assert "Sharma" not in text and "Ritu" not in text and "consultation fee" in facts.lower()
        assert client.get("/api/state").json()["profile"]["schema_type"] == "MedicalClinic"
        assert "City Care Clinic" in client.get("/site").text
        assert client.post("/api/business/nope").status_code == 404
    finally:
        client.post("/api/business/sharma-packaging-indore")
    assert client.get("/api/state").json()["profile"]["name"] == "Sharma Packaging"


def test_this_number_means_the_callers_own_line():
    from app.agent import own_number

    assert own_number("isi number pe", "+919800000001") == "+919800000001"
    assert own_number("this number", "") == "this line"
    assert own_number("98260 12345", "+919800000001") == "98260 12345"


def test_silence_asks_then_says_goodbye_but_waits_longer_on_hold(monkeypatch):
    from app import main as m

    clock = [1000.0]
    monkeypatch.setattr(m.time, "monotonic", lambda: clock[0])
    q = m.Silence()
    clock[0] += 14
    assert q.check() == ""
    clock[0] += 2
    assert "still there" in q.check()
    clock[0] += 13
    assert q.check().startswith(m.Silence.GOODBYE)
    hold = m.Silence()
    hold.waiting = True
    clock[0] += 19
    assert hold.check() == ""  # holding for the owner: not yet
    clock[0] += 2
    first = hold.check()
    assert "call them back" in first and "anything else" in first
    for _ in range(2):  # two more checks
        clock[0] += 11
        assert hold.check() == ""
        clock[0] += 2
        assert "still there" in hold.check()
    clock[0] += 13
    bye = hold.check()
    assert bye.startswith(m.Silence.GOODBYE) and "did not hear anything" in bye and "end_call" in bye
    clock[0] += 100
    assert hold.check() == ""  # only once
    hold2 = m.Silence()
    hold2.waiting = True
    clock[0] += 21
    hold2.check()
    hold2.heard()  # the caller spoke: start over
    clock[0] += 13
    assert hold2.check() == ""


@pytest.mark.anyio
async def test_a_returning_caller_is_remembered(client):
    from app.main import caller_history

    await store.put_call({"id": "c1", "caller_key": "9800000001", "created_at": now() - 3600,
                          "lines": [{"who": "caller", "text": "Do you have 5-ply boxes?"},
                                    {"who": "agent", "text": "Yes, 45 to 55 rupees."}]})
    await store.put_gap(make_gap(caller_key="9800000001", question="Is 30 days' credit possible?"))
    await store.put_order({"id": "o1", "caller_key": "9800000001", "created_at": now(), "kind": "order",
                           "item": "3-ply boxes", "quantity": "2,000", "place": "Bhopal", "when": "",
                           "customer": "Test Buyer", "callback_number": "98000 00009"})
    h = await caller_history("9800000001")
    assert "Test Buyer" in h and "2,000 3-ply boxes for Bhopal" in h and "98000 00009" in h
    from app.main import known_name
    assert await known_name("9800000001") == "Test Buyer" and await known_name("someone-else") == ""
    assert "Do you have 5-ply boxes?" in h and "Is 30 days' credit possible?" in h and "not answered yet" in h
    assert await caller_history("someone-else") == ""


def test_prompt_is_friendly_and_never_presses_for_details():
    from types import SimpleNamespace

    from app.agent import instruction

    first = instruction(SimpleNamespace(state={"facts_text": "-"}))
    assert "Value first" in first and "Never press for details" in first
    assert "RETURNING CALLER" not in first and "Never ask for a phone number" in first  # web line, new caller
    back = instruction(SimpleNamespace(state={"facts_text": "-", "caller_number": "+919800000001",
                                              "history_text": "- Their order: 2,000 3-ply boxes (name: Test Buyer)"}))
    assert "RETURNING CALLER" in back and "Test Buyer" in back and "Never ask again for what you already know" in back
    assert "+919800000001" in back and "Ask for a number only if they say they want a different one" in back


def test_box_says_the_order_in_the_business_language():
    from app.announce import line_for, parts
    from app.business import PROFILE

    lang, text = line_for({"kind": "order", "quantity": "5,000", "item": "printed 3-ply boxes", "place": "Raipur"})
    assert lang == "hi-IN" and text == "नया ऑर्डर आया है! 5,000 printed 3-ply boxes, Raipur के लिए!"
    assert parts({"kind": "order", "item": "boxes"})[2] == "boxes!" and parts({"kind": "order"})[2] == ""
    lang, text = line_for({"kind": "appointment", "item": "Dr. Mehta", "when": "Monday 11am", "customer": "Demo"})
    assert text.startswith("नया अपॉइंटमेंट बुक हुआ है!") and "Monday 11am" in text
    old = PROFILE.get("language")
    PROFILE["language"] = "English"
    try:
        assert line_for({"kind": "order", "quantity": "2 kg", "item": "cake"})[1] == "New order received! 2 kg cake!"
    finally:
        PROFILE["language"] = old


@pytest.mark.anyio
async def test_box_sound_is_chime_then_voice_and_never_fails(client, monkeypatch):
    import io
    import wave

    from app import announce

    await store.put_order({"id": "o-box", "kind": "order", "item": "3-ply boxes", "quantity": "500", "created_at": now()})

    async def voice(lang, text):
        return b"\x10\x00" * 24000  # 1 s of "voice"
    monkeypatch.setattr(announce, "_speak", voice)
    announce._voices.clear()
    r = client.get("/api/orders/o-box/announce")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    with wave.open(io.BytesIO(r.content)) as w:
        assert w.getframerate() == 24000 and w.getnframes() / 24000 > 3.5  # chime, headline, details
    with wave.open(io.BytesIO(client.get("/api/orders/o-box/announce?voice=1").content)) as w:
        assert w.getnframes() == 24000  # the details alone

    async def no_voice(lang, text):
        raise RuntimeError("tts down")
    monkeypatch.setattr(announce, "_speak", no_voice)
    announce._voices.clear()
    r = client.get("/api/orders/o-box/announce")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"  # chime and headline still play
    assert client.get("/api/orders/o-box/announce?voice=1").status_code == 503
    assert client.get("/api/orders/nope/announce").status_code == 404
    assert client.get("/box").status_code == 200


def test_pitch_businesses_are_ready(client):
    from app.agent import PromiseWatch

    data = client.get("/api/businesses").json()
    ids = [b["id"] for b in (data["businesses"] if isinstance(data, dict) else data)]
    assert ids[:3] == ["sharma-packaging-indore", "smile-dental-indore", "style-cut-salon-indore"]
    for bid, title in (("smile-dental-indore", "Dr. Kapoor"), ("style-cut-salon-indore", "Imran bhai")):
        assert client.post(f"/api/business/{bid}").status_code == 200
        st = client.get("/api/state").json()
        assert st["profile"]["owner_title"] == title and st["profile"]["order_noun"] == "appointment" and st["facts"]
        assert "phone_line" in st
    client.post("/api/business/sharma-packaging-indore")
    assert client.get("/stage").status_code == 200
    assert PromiseWatch.PROMISE.search("main Imran bhai se pooch ke batata hoon")


def test_pitch_page_fills_number_and_code_from_settings(client, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "PLIVO_NUMBER", "+919800000001")
    monkeypatch.setattr(config, "ACCESS_CODE", "test-code")
    page = client.get("/pitch").text
    assert "{{" not in page and "+91 98 0000 0001" in page and "/stage?code=test-code" in page
    assert client.get("/pitch/qr-call.svg").headers["content-type"].startswith("image/svg")
    from app.main import dial_form
    assert dial_form("+91 98000 00001") == "09800000001" and dial_form("+14155550100") == "+14155550100"
    assert client.get("/pitch/qr-try.svg").status_code == 200
    assert client.get("/static/pitch/story/story_dentist.jpg").status_code == 200
    monkeypatch.setattr(config, "PLIVO_NUMBER", "")
    assert client.get("/pitch/qr-call.svg").status_code == 404


def test_fill_in_suggestion_cannot_be_sent_with_blanks(client, monkeypatch):
    import asyncio

    from app import main as m
    from app.intelligence import ExtractedFact

    seen = {}

    async def fake_extract(audio, mime, question, caller_words, text="", draft_en=""):
        seen["draft_en"] = draft_en
        return ExtractedFact(transcript=text, answers_question=True, answer_en=draft_en.replace("[sizes]", text),
                             answer_hi="साइज़: " + text, faq_question=question, details_missing=""), 0.1

    async def fake_hindi(en):
        return "हिंदी: " + en

    monkeypatch.setattr(m, "extract_fact", fake_extract)
    monkeypatch.setattr(m, "to_hindi", fake_hindi)
    gap = make_gap()
    gap["suggestion"] = {"coverage": "starter", "answer_en": "Yes, we make plywood boxes. Sizes: [sizes].",
                         "answer_hi": "हाँ। साइज़: [साइज़]।", "faq_question": "Do you make plywood boxes?", "missing": "",
                         "fact_ids": [], "based_on": []}
    asyncio.run(store.put_gap(gap))
    assert client.post(f"/api/gaps/{gap['id']}/suggestion", json={"send": True}).status_code == 409
    draft = client.post(f"/api/gaps/{gap['id']}/suggestion", json={"send": False}).json()
    assert "[sizes]" in draft["answer_en"] and draft["suggested"]
    r = client.post(f"/api/gaps/{gap['id']}/confirm", json={"faq_question": "Q", "answer_en": draft["answer_en"], "answer_hi": ""})
    assert r.status_code == 400
    # Owner types just the missing bit in the answer bar: it fills the blank of the draft.
    typed = client.post(f"/api/gaps/{gap['id']}/text", json={"text": "12x12 and 18x18 inches"}).json()
    assert seen["draft_en"] == "Yes, we make plywood boxes. Sizes: [sizes]."
    assert typed["answer_en"] == "Yes, we make plywood boxes. Sizes: 12x12 and 18x18 inches."
    # English filled in by hand, Hindi still has its blank: the Hindi is made from the English.
    gap2 = make_gap()
    gap2["suggestion"] = dict(gap["suggestion"])
    asyncio.run(store.put_gap(gap2))
    client.post(f"/api/gaps/{gap2['id']}/suggestion", json={"send": False})
    r = client.post(f"/api/gaps/{gap2['id']}/confirm", json={"faq_question": "Q", "answer_en": "Yes. Sizes: 12x12 inches.",
                                                            "answer_hi": "हाँ। साइज़: [साइज़]।"})
    assert r.status_code == 200 and r.json()["fact"]["answer_hi"] == "हिंदी: Yes. Sizes: 12x12 inches."


def test_confirming_an_answer_resuggests_similar_waiting_questions(client, monkeypatch):
    import asyncio

    from app import agent
    from app.intelligence import Suggestion

    async def fake_suggest(question, caller_words, context, facts):
        hit = [i for i, f in enumerate(facts, 1) if "50 rupees in indore" in f["answer"].lower()]
        if hit:
            return Suggestion(coverage="full", answer_en="The courier charge is 50 rupees.", answer_hi="",
                              faq_question=question, used=hit, missing="")
        return Suggestion(coverage="starter", answer_en="The courier charge is [amount].", answer_hi="",
                          faq_question=question, used=[], missing="amount")

    monkeypatch.setattr(agent, "suggest_answer", fake_suggest)
    first, second, started = make_gap(question="Courier charge in Indore?"), make_gap(question="How much to courier a sample?"), make_gap(question="Courier to Bhopal?")
    started["draft"] = {"answer_en": "owner is typing", "suggested": False}
    for g in (first, second, started):
        g["suggestion"] = {"coverage": "starter", "answer_en": "The courier charge is [amount].", "answer_hi": "",
                           "faq_question": g["question"], "missing": "", "fact_ids": [], "based_on": []}
        asyncio.run(store.put_gap(g))
    r = client.post(f"/api/gaps/{first['id']}/confirm", json={"faq_question": "Courier charge in Indore?",
                                                             "answer_en": "The courier charge is 50 rupees in Indore.", "answer_hi": "x"})
    assert r.status_code == 200
    asyncio.run(agent.resuggest_open(first["id"]))  # what the confirm schedules in the background
    s2 = asyncio.run(store.get_gap(second["id"]))["suggestion"]
    assert s2["coverage"] == "full" and s2["based_on"] == ["Courier charge in Indore?"]
    assert asyncio.run(store.get_gap(started["id"]))["suggestion"]["coverage"] == "starter"  # owner had started: left alone
    assert client.post(f"/api/gaps/{second['id']}/suggestion", json={"send": True}).status_code == 200  # one tap now


def test_same_question_twice_on_one_call_makes_one_card():
    import asyncio
    from types import SimpleNamespace

    from app.agent import report_unanswered_question

    ctx = SimpleNamespace(state={"call_id": "call-dup", "caller_number": "", "caller_key": "9800000001"})
    r1 = asyncio.run(report_unanswered_question("How much is courier in Indore?", "Courier kitna?", True, ctx))
    r2 = asyncio.run(report_unanswered_question("How much is courier in Indore?", "Courier kitna?", True, ctx))
    r3 = asyncio.run(report_unanswered_question("Do you deliver on Sunday?", "Sunday delivery?", True, ctx))
    assert r2["status"] == "already_reported" and r2["gap_id"] == r1["gap_id"] and r3["status"] == "owner_notified"
    assert len([g for g in asyncio.run(store.list_gaps()) if g["call_id"] == "call-dup"]) == 2
    g = asyncio.run(store.get_gap(r1["gap_id"]))
    g["status"] = "called_back"
    asyncio.run(store.put_gap(g))
    r4 = asyncio.run(report_unanswered_question("How much is courier in Indore?", "Courier kitna?", True, ctx))
    assert r4["status"] == "already_answered"  # answered already: still no second card


def test_live_update_stream_ends_itself(client, monkeypatch):
    """Cloud Run keeps a closed tab's stream open; each stream must end on its own and say reconnect."""
    from app import main as m

    monkeypatch.setattr(m, "STREAM_SECONDS", 0)
    real_sleep = m.asyncio.sleep
    monkeypatch.setattr(m.asyncio, "sleep", lambda s: real_sleep(0))
    with client.stream("GET", "/api/events") as r:
        body = "".join(r.iter_text())
    assert '"type": "reconnect"' in body


def test_impossible_slot_is_not_booked_until_the_caller_chooses_again(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from app import agent
    from app.intelligence import SlotCheck

    async def fake_check(when, what, facts, now):
        if "12 am" in when:
            return SlotCheck(ok=False, problem="12 am is midnight; open 10am to 2pm and 5pm to 9pm.", resolved="")
        return SlotCheck(ok=True, problem="", resolved="Monday 14 December, 12 noon")

    monkeypatch.setattr(agent, "check_slot", fake_check)
    monkeypatch.setattr(agent.announce, "prepare", lambda order: None)
    ctx = SimpleNamespace(state={"call_id": "call-slot", "caller_number": "", "caller_key": "", "facts_text": "- hours"})
    book = lambda when: asyncio.run(agent.save_order("Check-up", "", "tooth pain", "", when, "Rahul", "9800000001", ctx))  # noqa: E731
    r = book("Monday 12 am")
    assert r["status"] == "not_saved" and "midnight" in r["problem"]
    r = book("Monday 12 pm")
    assert r["status"] == "order_saved"
    saved = [o for o in asyncio.run(store.list_orders()) if o["call_id"] == "call-slot"]
    assert len(saved) == 1 and saved[0]["when"] == "Monday 14 December, 12 noon"


def test_agent_knows_the_date():
    from app.agent import now_ist

    assert any(d in now_ist() for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"))
