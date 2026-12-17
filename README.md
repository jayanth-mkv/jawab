# Jawab: the all-in-one AI front office for small businesses

One business number, and Jawab runs the whole front office:
- **Calls:** answers every call at once, in Hindi and English, in under a second, on a real phone number.
- **Orders and bookings:** takes them on the call, checks the slot, and announces each one out loud on the Jawab Box.
- **Knowledge:** answers only from facts the owner confirmed. Anything new goes to the owner, and the answer comes back on the same call.
- **Website, SEO and AEO:** every confirmed answer is published on the business website as structured FAQ data and checked live, so Google and AI search can find it.
- **Customer memory:** remembers every caller, their orders and their questions.
- **Owner app:** questions, suggested answers, orders and callbacks in one place, answered by voice or text.
- **Callbacks:** if a caller hangs up, Jawab calls them back from the business number with the answer.

**Build 2036 · Frontier 06: The Rise of New India (MSME digitization)**

[![Watch the 2-minute demo](docs/demo-poster.jpg)](https://jawab-uwp55gclza-uc.a.run.app/demo)

**▶ [Watch the demo](https://jawab-uwp55gclza-uc.a.run.app/demo)** (2 min 49 s, plays in the browser) ·
[download the MP4](bench/out/demo/jawab-demo.mp4). Everything in it is real: a Gemini Live call in Hindi, the owner's
voice note, the answer told mid-call, publishing and verification, recorded against the live service.

Jawab answers customer calls for small businesses in **Hindi and English** using **Gemini 3.8 Live**. It speaks
only from facts the owner has confirmed. When a caller asks something it doesn't know, it **does not guess**:

1. **Gap detected** — it takes callback consent and files the question.
2. **Owner speaks** — the owner answers with a ~10-second Hindi voice note; Gemini turns it into a structured, bilingual fact.
3. **Customer told** — if the caller is still on the line, Jawab tells them mid-call ("Ritu ji ne abhi confirm kiya hai…");
   if they hung up, their phone rings with a callback.
4. **Next caller answered instantly** — the fact is now part of what Jawab knows.
5. **Published** — after one tap, the answer goes on the business website as FAQ + `FAQPage` structured data.
6. **Verified** — Jawab re-fetches the live page to confirm it's visible and machine-readable, then probes
   Gemini with Google Search grounding to track when AI answers start citing it.

We call this the **Missed-Answer Loop**: one spoken answer from the owner fixes the phone line, the website and
AI search at once.

## Try it in 2 minutes

> **▶ Try it now (one click, code included):** https://jawab-uwp55gclza-uc.a.run.app/try?code=cbnav1efhd
>
> **Demo access code: `cbnav1efhd`**. The link above fills it in for you. If a page ever asks, type this code.

Use headphones so the agent doesn't hear itself.

The **Try it live** page (`/try`) puts the customer's phone and the owner app side by side on one screen (tabs on a
phone), with a 4-step guide that moves forward on its own as you go:

| Step | You do | What happens |
| --- | --- | --- |
| 1 · Call and ask something new | Tap 📞, then tap the ✨ **Sunday delivery to Palasia?** chip (or just say it) | Jawab answers known questions from confirmed facts. For this one it **doesn't guess**: it asks consent to call back and files a gap. |
| 2 · Answer as the owner | The question pops up in the owner app. Tap 🎙️ and speak, or **type** the answer | Gemini turns it into an English + Hindi FAQ draft in about 3 s. |
| 3 · Confirm | Check the draft, keep **"Also put this answer on my website"** ticked, tap Confirm | The waiting caller hears *"Ritu ji ne abhi confirm kiya hai…"* about a second later. |
| 4 · It's on the web | Nothing: it happens on its own | The FAQ is published with `FAQPage` JSON-LD and the live page is re-checked. A banner shows the total loop time and links to the bakery site and dashboard. |

Then call again and ask the same question: Jawab answers instantly. **↺ Start over** resets the demo.

### Every page

| Page | For | Notes |
| --- | --- | --- |
| `/` | Overview | The loop in six steps, a link to the guided demo and the video. |
| `/try` | **Judges and first-time visitors** | Guided, one-screen demo (both panes are the real `/call` and `/owner` pages in embed mode). |
| `/call` | The customer | Phone UI with live transcripts. **Suggested-question chips** work without a microphone (they start the call if needed). If the customer hangs up before the owner answers, the phone **rings back**. When the caller is done, the agent says goodbye and **hangs up by itself**. |
| `/owner` | The business owner | Open questions, a 🎙️ voice note **or typed answer** (for a noisy shop, or anyone who doesn't speak Hindi), editable EN/HI draft, one-tap confirm + publish. |
| `/dashboard` | Proof | Every gap with its five timed steps, page verification results and the AI-search probe. |
| `/site` | The public | The bakery's own website: FAQ + `FAQPage` structured data that Google and AI assistants read. |
| `/demo` | Anyone | The 2:49 recorded walkthrough (the video at the top of this README). |

### Design

The app keeps the Build 2036 identity (white canvas, ink type, one **red (`#d7191f`) accent** warmed with amber) in a
minimalist, modern UI. The customer phone is a dark voice screen with a glowing particle orb that reacts to the live
audio (warm red when the bakery speaks, cooler white when you do). The owner app is a white sheet with a pill answer bar
whose mic turns into live, stretching voice bars while recording (`web/static/voice.js`). `/try` fits everything on one
screen: a step rail plus both devices side by side on desktop, and a Customer / Owner tab switcher on phones that follows
the loop by itself. The bakery's public site (`/site`) keeps its own warm bakery style on purpose, because it stands
for the business's website, not Jawab's. All tokens live in `web/static/style.css`.

### Access code

The public demo is protected by an access code (Secret Manager → Cloud Run env). Each page checks it as soon as it
loads and prompts if it is missing or wrong; `?code=…` on any link stores it. A call without a valid code is accepted
and then closed with WebSocket code `4401`, so the page can ask for the code instead of failing silently.

## Measured on the deployed service

| Metric (Cloud Run, us-central1, measured from India) | Result |
| --- | --- |
| Full loop: call → owner voice note → caller told → published → verified | **3/3 verified**, median **38 s** |
| Callers told the owner's answer on the same call | **3/3** |
| Owner voice note → structured bilingual fact (Gemini 3.5 Flash-Lite) | median **2.8 s** |
| Owner confirms → waiting caller starts hearing the answer | median **1.0 s** |
| Publish → live page verified (visible + FAQPage JSON-LD) | median **1.1 s** |
| Known questions (owner-confirmed) answered correctly | **10/10**, 0 false gaps |
| Unknown questions not guessed / gap filed | **10/10** / **10/10** |
| Time to first audio on a live call | median **0.95 s**, p90 **1.04 s** |

Reproduce with `bench/e2e.py` and `bench/grounding.py` (real Gemini Live calls through the public service); raw results in `bench/out/`.
Before a deploy, `bench/call_check.py` places scripted calls (English and Hindi, polite and talking over the bakery) and, with `--ui`, drives `/try` in Edge, checking that every unanswered question reaches the owner with its language and context.

## Architecture

```
Browser (customer phone / owner app / dashboard)
   │  WebSocket: PCM16 16 kHz up, 24 kHz down        SSE: live events
   ▼
Cloud Run (FastAPI, single instance, non-root container)
   ├── ADK Runner.run_live ──► Gemini 3.8 Live (Vertex AI, us-central1)
   │      tools: report_unanswered_question, end_call  ·  [OWNER_ANSWER] injection mid-call
   ├── Owner voice note ──► Gemini 3.5 Flash-Lite (structured output: transcript, EN/HI answer, FAQ question)
   ├── /site: public page with FAQ + FAQPage JSON-LD
   ├── Verifier: re-fetch live page · Gemini + Google Search grounding probe
   └── Firestore: facts ledger + gap timeline     Secret Manager: demo access code
```

Infrastructure is fully in Terraform (`infra/`): a dedicated project, only the needed APIs, a least-privilege runtime
service account (`aiplatform.user`, `datastore.user`, `logging.logWriter`, one secret accessor), Firestore,
Artifact Registry with a keep-last-5 cleanup policy, Cloud Run capped at one instance with a 6-minute per-call limit,
and an INR billing budget with alerts at 25/50/90/100%.

## Run it

```bash
uv sync
STORE=memory GOOGLE_CLOUD_PROJECT=<project> uv run uvicorn app.main:app --port 8080   # local, needs ADC with Vertex AI
uv run pytest                                                                          # offline tests

# Google Cloud
cd infra && cp ../infra/terraform.tfvars.example terraform.tfvars   # set billing_account
terraform init && terraform apply
terraform output -raw access_code                                  # demo access code
```

**Deploys are automatic:** every push to `main` that passes CI (ruff, pytest, terraform validate) is built and rolled
out to Cloud Run by the `deploy` job in `.github/workflows/ci.yml`. GitHub signs in to Google Cloud with Workload
Identity Federation (no stored keys); only pushes to `main` of this repository are trusted, and the deployer service
account can only push images and update this one service. To ship the working tree by hand instead:
`CLOUDSDK_ACTIVE_CONFIG_NAME=jawab scripts/deploy.sh` (Cloud Build, then `gcloud run services update --image`).

Open `/try` (or `/call` and `/owner` side by side; demo access code `cbnav1efhd`). Ask the bakery *"Sunday ko Palasia delivery karte ho?"*, answer it from the
owner app with a voice note, and watch `/dashboard` and `/site`.

## Built with

Gemini 3.8 Live · Gemini 3.5 Flash-Lite · Google ADK 2.15 (`run_live`, bidi streaming) · Vertex AI (Gemini Enterprise
Agent Platform) · Cloud Run · Firestore · Secret Manager · Artifact Registry · Cloud Build · Terraform · FastAPI · uv ·
AudioWorklet. Patterns adapted from Google's [adk-samples voice agent](https://github.com/google/adk-samples).

## Guardrails

- Speaks only from owner-confirmed facts; never invents prices, timings, areas or policies.
- Introduces itself as an AI assistant; asks consent before calling back.
- Ends calls itself (`end_call`) only after a goodbye: when the caller is done, or after one warning to an abusive caller;
  never while a caller is waiting for the owner's answer. The goodbye finishes playing before the line drops.
- Owner confirms every fact and approves every published answer; confirmed ≠ published.
- Public demo protected by an access code, single-instance cap, per-call time limit and a billing budget.

Apache-2.0

### Recording the demo video

`bench/record_demo.py` records three browser contexts independently (the customer phone and the owner app, each with
a scripted Hindi microphone, plus a desktop browser), drives them with a visible cursor like a person would, and edits
the 1920x1080 video: both devices side by side, with each key moment expanded to full screen and zoomed in. Styling
follows `DESIGN.md`.

```
uv run --with playwright --with opencv-python --with numpy python -m bench.record_demo record --base https://... --code XXXX
uv run --with opencv-python --with numpy --with pillow python -m bench.record_demo compose
```

## Phone calls (Plivo)

Real phone calls use the same bridge as the browser call: Plivo streams the call's audio (linear PCM,
16 kHz, both ways) to `/ws/plivo`, and each call gets its own Gemini Live session, so several calls are
answered at once.

1. In the Plivo console, create an Application with **Answer URL**
   `https://<service-url>/plivo/answer?code=<ACCESS_CODE>` (method POST).
2. Attach a phone number to that Application.
3. Call the number. The caller's number (caller ID) is used as the callback number for orders.

When Jawab says goodbye it waits for the audio to finish playing, then closes the stream, which hangs up.
For a live demo, keep one instance warm so the first call doesn't wait for a cold start:
`gcloud run services update jawab --region us-central1 --min-instances 1` (set it back to 0 afterwards).
