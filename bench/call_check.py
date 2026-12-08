"""Live call check: does every question Jawab can't answer still reach the owner?

Places scripted calls over /ws/call (real Gemini Live) in English and Hindi, both politely
(waiting for each reply) and talking over the bakery, and counts how often
`report_unanswered_question` fires. For each reported question it then checks the gap got the
caller's language (the callback uses it) and a one-line context for the owner.
With --ui it also drives /try in Edge with Playwright: call, type, the owner answers, the caller hears it.

    # local, in-memory store: nothing touches production
    STORE=memory uv run uvicorn app.main:app --port 8090
    uv run python bench/call_check.py --base http://127.0.0.1:8090
    uv run --with playwright python bench/call_check.py --base http://127.0.0.1:8090 --ui

A local server is reset to its starting facts first, so runs don't affect each other. Against the
deployed service add --code (and --reset to wipe it first); it creates real questions there.
Exits 1 if any call failed to report its question or the question lacks its language or context.
Known weak spot (in the original code too): a caller who talks over the bakery in Hindi sometimes
gets "main Ritu ji se pooch kar call back karti hoon" without the question being reported.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
import wave
from pathlib import Path
from urllib.parse import quote

import httpx
import websockets

# Each script asks something the seed facts don't answer, then agrees to a callback.
SCRIPTS = {
    "en": ["Hi, can we talk in English please?",
           "Do you have pasta? I need it for my son's birthday party tonight, about 15 kids.",
           "Yes, please call me back."],
    "hi": ["Sunday ko Palasia mein delivery karte ho?", "Haan, call back kar dena."],
}
REPORT = "report_unanswered_question"


async def turn(ws, out: dict, timeout: float = 30.0) -> None:
    """Read until the agent's turn completes, plus a short grace for a late tool call."""
    end, done_at = time.time() + timeout, None
    while time.time() < end:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
        except TimeoutError:
            if done_at and time.time() - done_at > 2.5:
                return
            continue
        if isinstance(raw, bytes):
            continue
        m = json.loads(raw)
        if m["type"] == "session":
            out["call_id"] = m["call_id"]
        elif m["type"] == "agent_text" and m.get("final"):
            out["said"].append(m["text"])
        elif m["type"] == "tool":
            out["tools"].append(m)
        elif m["type"] == "nudge":  # the server caught a callback promise without a report
            out["nudged"] = True
            done_at = None  # the agent's reaction (the report) is still to come
        elif m["type"] == "turn_complete":
            done_at = time.time()


async def until_agent_speaks(ws, out: dict, timeout: float = 20.0) -> None:
    """Return as soon as the agent starts replying (its first audio or transcript)."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
        except TimeoutError:
            continue
        if isinstance(raw, bytes):
            return
        m = json.loads(raw)
        if m["type"] == "tool":
            out["tools"].append(m)
        if m["type"] == "agent_text":
            return


async def place_call(base: str, code: str, lang: str, talk_over: bool) -> dict:
    out: dict = {"lang": lang, "talk_over": talk_over, "said": [], "tools": [], "call_id": ""}
    url = f"{base.replace('http', 'ws', 1)}/ws/call?mode=inbound&code={quote(code)}"
    try:
        async with websockets.connect(url, max_size=None) as ws:
            await turn(ws, out)  # the greeting
            script = SCRIPTS[lang]
            for i, text in enumerate(script):
                if any(t["name"] == REPORT for t in out["tools"]):
                    break
                await ws.send(json.dumps({"type": "text", "text": text}))
                if talk_over and i < len(script) - 1:
                    await until_agent_speaks(ws, out)  # then cut in about a second later
                    await asyncio.sleep(1.0)
                else:
                    await turn(ws, out)
            if talk_over:
                await turn(ws, out, timeout=12)
            await ws.send(json.dumps({"type": "hangup"}))
    except Exception as exc:  # noqa: BLE001 -- report it as a failed call
        out["error"] = repr(exc)[:200]
    out["reported"] = any(t["name"] == REPORT for t in out["tools"])
    return out


async def gap_of(http: httpx.AsyncClient, call_id: str, wait: float = 12.0) -> dict | None:
    """The call's gap once its language and context have been added (they arrive a moment later)."""
    end, gap = time.time() + wait, None
    while time.time() < end:
        gaps = (await http.get("/api/state")).json()["gaps"]
        gap = next((g for g in gaps if g.get("call_id") == call_id), None)
        if gap and gap.get("caller_language"):
            return gap
        await asyncio.sleep(1)
    return gap


async def run_calls(base: str, code: str, runs: int, parallel: int) -> bool:
    plan = [(lang, talk) for talk in (False, True) for lang in SCRIPTS for _ in range(runs)]
    sem = asyncio.Semaphore(parallel)

    async def one(lang: str, talk: bool) -> dict:
        async with sem:
            return await place_call(base, code, lang, talk)

    results = await asyncio.gather(*(one(lang, talk) for lang, talk in plan))
    ok = True
    async with httpx.AsyncClient(base_url=base, headers={"x-access-code": code}, timeout=15) as http:
        for r in results:
            gap = await gap_of(http, r["call_id"]) if r["reported"] and r["call_id"] else None
            lang = (gap or {}).get("caller_language", "")
            lang_ok = bool(lang) and ((lang == "English") == (r["lang"] == "en"))
            ctx_ok = bool((gap or {}).get("context"))
            good = r["reported"] and lang_ok and ctx_ok
            ok &= good
            how = "talk-over" if r["talk_over"] else "polite   "
            detail = (f"lang={lang!r} context={(gap or {}).get('context', '')[:60]!r}" if r["reported"]
                      else f"NOT REPORTED, last line: {(r['said'] or [''])[-1][:90]!r}")
            nudged = "  (after the server's reminder)" if r.get("nudged") else ""
            print(f"{'PASS' if good else 'FAIL'}  {r['lang']} {how}  {detail}{nudged}{'  ' + r['error'] if r.get('error') else ''}")
    for talk in (False, True):
        for lang in SCRIPTS:
            rs = [r for r in results if r["lang"] == lang and r["talk_over"] == talk]
            print(f"  {lang} {'talk-over' if talk else 'polite'}: reported {sum(r['reported'] for r in rs)}/{len(rs)}"
                  f", reminder needed in {sum(bool(r.get('nudged')) for r in rs)}")
    return ok


async def run_ui(base: str, code: str, out_dir: Path) -> bool:
    """Drive /try like a person, in English: both panes, a silent fake microphone."""
    from playwright.async_api import async_playwright

    silence = Path(tempfile.gettempdir()) / "jawab-silence.wav"
    with wave.open(str(silence), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000 * 5)
    t0 = time.time()

    def log(*a: object) -> None:
        print(f"  [{time.time() - t0:5.1f}s]", *a, flush=True)

    checks: dict[str, bool] = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="msedge", headless=True, args=[
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            f"--use-file-for-fake-audio-capture={silence}", "--autoplay-policy=no-user-gesture-required"])
        ctx = await browser.new_context(viewport={"width": 1440, "height": 900}, permissions=["microphone"])
        page = await ctx.new_page()
        page.on("pageerror", lambda e: log("PAGE ERROR", str(e)[:200]))

        def on_ws(ws) -> None:
            def frame(payload: object) -> None:
                if isinstance(payload, str):
                    m = json.loads(payload)
                    if (m["type"] == "agent_text" and m.get("final")) or m["type"] in ("tool", "nudge", "owner_answer"):
                        log("call:", m["type"], str(m.get("text") or m.get("name") or m.get("reason") or "")[:120])
            ws.on("framereceived", frame)
        page.on("websocket", on_ws)
        await page.goto(f"{base}/try?code={quote(code)}", wait_until="domcontentloaded")
        call, owner = page.frame_locator("#callFrame"), page.frame_locator("#ownerFrame")
        await call.locator("#callBtn").wait_for()
        cf = page.frame(url=lambda u: "/call" in u)
        await cf.wait_for_function("typeof say === 'function'")
        bubbles = "document.querySelectorAll('#feed .bub.agent').length"

        log("call the bakery")
        await call.locator("#callBtn").click()
        await cf.wait_for_function(f"{bubbles} >= 1", timeout=30000)
        for text in SCRIPTS["en"]:
            if await call.locator(".bub.sys").count():
                break
            n = await cf.evaluate(bubbles)
            log("type:", text)
            await call.locator("#typeIn").fill(text)
            await call.locator("#typeIn").press("Enter")
            await cf.wait_for_function(f"{bubbles} > {n}", timeout=45000)
            await page.wait_for_timeout(4000)  # let the reply finish before the next line
        try:
            await call.locator(".bub.sys").first.wait_for(timeout=20000)
            checks["question reported"] = True
        except Exception:  # noqa: BLE001
            checks["question reported"] = False
        log("reported:", checks["question reported"])
        checks["input bar visible"] = await cf.evaluate(
            "document.querySelector('.dock').getBoundingClientRect().bottom <= innerHeight")

        if checks["question reported"]:
            card = owner.locator(".gap").first
            await card.wait_for(timeout=15000)
            await owner.locator(".gap .gap-ctx").first.wait_for(timeout=15000)  # arrives a moment later
            checks["owner sees language"] = "Speaks English" in await card.locator(".gap-head").inner_text()
            checks["owner sees context"] = await card.locator(".gap-ctx").count() == 1
            checks["owner sees conversation"] = await card.locator(".convo .ln").count() >= 2
            log("owner types an answer")
            await card.locator("input[name=t]").fill("No, we don't make pasta. We only bake cakes, pastries and cookies.")
            await card.locator("input[name=t]").press("Enter")
            await owner.locator("[data-confirm]").first.wait_for(timeout=45000)
            n = await cf.evaluate(bubbles)
            # Untick "also put this on my website" and confirm in one step: the owner page re-renders on
            # every event, which would reset a separately unticked box.
            of = page.frame(url=lambda u: "/owner" in u)
            await of.evaluate("""() => { const b = document.querySelector('[data-confirm]');
                document.getElementById('pub-' + b.dataset.confirm).checked = false; b.click(); }""")
            try:
                await call.locator(".bub.sys.ok").wait_for(timeout=20000)
                await cf.wait_for_function(f"{bubbles} > {n}", timeout=30000)
                await page.wait_for_timeout(5000)
                log("bakery tells the caller:", (await call.locator(".bub.agent").last.inner_text())[:140])
                checks["caller hears the answer"] = True
            except Exception:  # noqa: BLE001
                checks["caller hears the answer"] = False
        await page.screenshot(path=str(out_dir / "call_check_ui.png"))
        await call.locator("#endBtn").click()
        await browser.close()
    for name, good in checks.items():
        print(f"{'PASS' if good else 'FAIL'}  ui: {name}")
    return all(checks.values())


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://127.0.0.1:8090")
    ap.add_argument("--code", default="")
    ap.add_argument("--runs", type=int, default=3, help="calls per language and style (4 combinations)")
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--ui", action="store_true", help="also drive /try in Edge (needs playwright)")
    ap.add_argument("--no-calls", action="store_true", help="skip the scripted calls")
    ap.add_argument("--reset", action="store_true",
                    help="reset the demo first (always done for a local server; on the deployed one it wipes its questions)")
    ap.add_argument("--out", default=str(Path(__file__).parent / "out"))
    a = ap.parse_args()
    base = a.base.rstrip("/")
    local = "://127.0.0.1" in base or "://localhost" in base
    if local or a.reset:
        # A previous run's owner answer ("we don't make pasta") would make the scripted questions known.
        httpx.post(f"{base}/api/reset", headers={"x-access-code": a.code}, timeout=15).raise_for_status()
        print("Reset the demo to its starting facts")
    ok = True
    if not a.no_calls:
        print(f"Scripted calls against {base}")
        ok &= await run_calls(base, a.code, a.runs, a.parallel)
    if a.ui:
        print(f"Browser run of /try against {base}")
        Path(a.out).mkdir(parents=True, exist_ok=True)
        ok &= await run_ui(base, a.code, Path(a.out))
    print("ALL PASS" if ok else "SOME CHECKS FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    asyncio.run(main())
