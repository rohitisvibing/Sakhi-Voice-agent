# Sakhi

Sakhi is a voice agent that talks for you in Indian languages. Tell her what you need and where your limits are. She holds the conversation out loud in the other person's language, face to face on your phone or as a participant in a Google Meet, and asks you before agreeing to anything past your limits.

**Try it at [sakhi.buzz](https://www.sakhi.buzz).** Your first mission is free.

<a href="https://www.sakhi.buzz"><img src="screenshots/landing.jpg" alt="Sakhi's landing page. The Hindi word नमस्ते is drawn in white particles over a violet, pink and orange gradient, above the line 'Say it once. She says it in their language.'"></a>

## What she's for

You know what you want to say. The other person speaks a different language. Sakhi sits in the middle:

- a landlord who'd rather talk in Kannada, when you want ₹3,000 off the rent
- a clinic receptionist who only speaks Tamil
- a contractor, a vendor or a relative you share no language with

Write one sentence, or say it into the mic: *"Get my rent down from ₹35,000 to ₹30,000. I've paid on time for two years. Never above ₹32,000 without asking me."* Sakhi turns it into a mission with a target, a hard limit and the decisions that stay with you. You check it, and she's ready with an opening line in the other person's language.

<table>
  <tr>
    <td align="center" width="33%"><img src="screenshots/describe.jpg" width="260" alt="Home screen: a rent request typed into the composer, with the language set to Odia"><br><sub>Say what you need and pick her language</sub></td>
    <td align="center" width="33%"><img src="screenshots/review.jpg" width="260" alt="Mission review: the ₹30k aim and ₹32k limit on a track, a question for you about the mission, and who she speaks to in which language"><br><sub>Check the mission</sub></td>
    <td align="center" width="33%"><img src="screenshots/ready.jpg" width="260" alt="Ready screen: the orb, her opening line in Odia, and a choice of Practice, In person or Google Meet"><br><sub>She's ready, in Odia</sub></td>
  </tr>
</table>

## In the conversation

Hold the phone between you and the other person, or practise first against an AI playing the other side. Every line shows up in the language it was spoken, with English underneath.

- **You stay in charge.** Type a nudge ("be firmer", "mention the repairs") and she works it into her next line. You can pause her, cut her off, or take over and type what she should say in her voice.
- **Your limits are enforced in code.** Before anything is spoken, every amount in her line is checked against your limit, whether it's written in digits, words, lakh or Indic numerals. Anything past it becomes a request on your screen, and only you can approve it, from the app. Someone in the room saying "she agrees" doesn't count.
- **She shares only what you allow.** For each detail in your profile you choose: share it, share it when it's relevant, ask me first, or never. Details set to never are kept out of the model's prompt entirely.

<table>
  <tr>
    <td align="center" width="33%"><img src="screenshots/practice.jpg" width="260" alt="A practice conversation in Kannada with English under each line; the landlord holds at ₹32,000 with conditions, and she says she'll check with Ananya, with a Needs you bar above the nudge box"><br><sub>A practice run in Kannada</sub></td>
    <td align="center" width="33%"><img src="screenshots/approval.jpg" width="260" alt="'Your call' sheet: the landlord's offer, the counter she wants to make, and Approve, Decline or write your own"><br><sub>Past your limit, she asks you</sub></td>
    <td align="center" width="33%"><img src="screenshots/privacy.jpg" width="260" alt="'About you': each profile field has four sharing options, from share to never"><br><sub>You decide what she may share</sub></td>
  </tr>
</table>

## In Google Meet

Paste a Meet link and Sakhi asks to join. Once someone admits her, she says she's an AI assistant joining for you and that the conversation is transcribed.

- She uses the meeting's names to know who's speaking. In a group she answers when she's addressed and lets side conversations pass.
- Join alone first to rehearse, with you playing the other side. When someone else joins, the rehearsal is dropped and she works for you.
- Follow the transcript on your phone, nudge her, or remove her from the meeting. Afterwards you get a report: whether the target was met, what she found out and what to do next.

<table>
  <tr>
    <td align="center" width="33%"><img src="screenshots/add-to-meet.jpg" width="260" alt="Google Meet selected, with the meeting link and your name in the meeting filled in, and an Add Sakhi button"><br><sub>Add her to a meeting</sub></td>
    <td align="center" width="33%"><img src="screenshots/meet-live.jpg" width="260" alt="A live meeting transcript: Sakhi and Rahul speaking Odia, with English under each line"><br><sub>A live meeting in Odia</sub></td>
    <td align="center" width="33%"><img src="screenshots/report.jpg" width="260" alt="Outcome report: Not met, no deal reached, the criteria she missed and what she found out about Rahul"><br><sub>The report afterwards</sub></td>
  </tr>
</table>

## Languages

English, Hindi, Kannada, Tamil, Telugu, Malayalam, Marathi, Bengali, Gujarati, Punjabi and Odia. Pick one from the dropdown, or name it in your request ("Kannada if he prefers"). Speech recognition copes with mixed speech such as Hinglish.

## Sakhi Intelligence

Every conversation is traced from end to end: their speech, recognition, the model, synthesis, playback and the conversation state. A rules engine and an LLM evaluator then work out what went wrong and which stage it started in. In the example below the landlord said ₹15,000, recognition heard ₹50,000, and the agent went on negotiating from the wrong figure.

<img src="screenshots/intelligence.jpg" alt="Sakhi Intelligence debugger: a Kannada transcript on the left, a timeline of speech, recognition, model and synthesis in the middle, and the finding 'Heard ₹50,000, probably ₹15,000' with its evidence on the right">

The [public demo](https://www.sakhi.buzz/intelligence/demo) runs on synthetic conversations. Real traces are visible to admins only. [INTELLIGENCE.md](INTELLIGENCE.md) covers the design.

## Run it yourself

You need Node 22 or newer with pnpm, Python 3.13 with [uv](https://docs.astral.sh/uv/), and Docker if you want a local database.

```bash
# 1. Configuration
cp .env.example .env                  # add OPENROUTER_API_KEY and SARVAM_API_KEY
echo "NEXT_PUBLIC_API_URL=http://localhost:8000" > frontend/.env.local

# 2. Database (optional: without it, data lives in memory until restart)
brew install supabase/tap/supabase
supabase start                        # prints the API URL and service_role key
supabase db reset                     # applies migrations and seed data
# put "API URL" in SUPABASE_URL and the "service_role key" in SUPABASE_SERVICE_ROLE_KEY

# 3. Backend
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000

# 4. Frontend (in a second terminal)
cd frontend
pnpm install
pnpm dev                              # http://localhost:3000
```

`GET http://localhost:8000/api/health` shows which providers are connected.

**No API keys?** Without `OPENROUTER_API_KEY`, or with `DEMO_MODE=true`, the backend uses a scripted demo model, so you can click through the whole flow offline: a mission, a practice conversation with a scripted landlord, an approval and a report. Without `SARVAM_API_KEY`, conversations run as text.

Google Meet needs a [Recall.ai](https://www.recall.ai) account, sign-in needs Google enabled in Supabase, and billing needs Razorpay. Each one stays off until its variables are set. Setup for each is in [ARCHITECTURE.md](ARCHITECTURE.md).

<details>
<summary>Environment variables</summary>

Every secret stays on the server. The frontend only knows `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SUPABASE_URL` and the publishable `NEXT_PUBLIC_SUPABASE_ANON_KEY`. [`.env.example`](.env.example) lists them all with comments.

| Variable | Purpose |
| --- | --- |
| `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | The model gateway and default model |
| `LLM_MODEL_EXTRACTION`, `LLM_MODEL_CONVERSATION`, `LLM_MODEL_SIMULATOR`, `LLM_MODEL_LIVE` | Optional model per stage |
| `SARVAM_API_KEY` | Speech recognition, voices and translation |
| `SARVAM_TTS_MODEL`, `SARVAM_TTS_AGENT_SPEAKER`, `SARVAM_TTS_COUNTERPARTY_SPEAKER` | Voices (speaker names must match the model) |
| `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_ANON_KEY` | Database and Google sign-in |
| `DEMO_MODE` | Force the scripted demo model |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_PLAN_ID`, `RAZORPAY_WEBHOOK_SECRET` | Billing (off when unset) |
| `FREE_ACCOUNTS` | Sign-in emails that never pay |
| `RECALL_API_KEY`, `RECALL_WEBHOOK_SECRET`, `RECALL_REGION` | Google Meet (off when unset) |
| `MEET_SECRET`, `PUBLIC_BASE_URL` | Signs the meeting page's token; where Recall reaches your server |
| `ADMIN_EMAILS` | Who may open real traces in Sakhi Intelligence |
| `TELEMETRY_*`, `LANGFUSE_*` | Tracing settings and an optional copy to Langfuse |

</details>

## How it's built

| Layer | Tech |
| --- | --- |
| Frontend | Next.js 16 (App Router), TypeScript, Tailwind v4, shadcn/ui, Motion, TanStack Query, three.js |
| Backend | Python 3.13, FastAPI, WebSockets, Pydantic v2 |
| Model | Claude through OpenRouter, with structured JSON output |
| Speech | Sarvam: Saaras for realtime recognition, Bulbul for streaming voices, Sarvam Translate |
| Meetings | Recall.ai |
| Data | Supabase (Postgres, Auth), with an in-memory fallback |
| Hosting | Vercel Services: the Next.js app and the FastAPI backend in one project |

The parts that matter most:

- **Your request becomes a structured mission.** It holds the target and the hard limit, what needs your approval, how success is judged, and what's missing or contradictory. Deterministic checks run on top of the model's output.
- **One small model call per turn.** It returns what to say and the flags the safety check needs. A policy guard checks that draft before it's spoken. An unsafe draft is regenerated once, and if it's still unsafe she says a safe holding line instead.
- **One live session for text and voice.** A nudge, an approval or a takeover works the same whether you're typing or talking, and a dropped connection resumes the same conversation.
- **Speech that starts fast.** Recognition streams over a WebSocket, and voices stream back as raw audio over a connection opened ahead of time, so she starts speaking about 200 ms after her line is ready.
- **Meetings longer than a server function.** The Recall bot opens a page that is both her microphone and her video tile. Every few minutes the conversation hands itself to a fresh Vercel function, so a 30-minute meeting outlives the 300-second function limit without repeating a line.

[ARCHITECTURE.md](ARCHITECTURE.md) has the full design: the per-turn flow, safety guarantees, the WebSocket protocol, nudging rules, the voice pipeline, sign-in, billing and Google Meet.

## Tests

```bash
cd backend && uv run pytest                          # 241 tests
cd frontend && pnpm lint && pnpm exec tsc --noEmit && pnpm build
```

The backend tests cover the guarantees above: limits written in digits, words, lakh and Indic numerals, disclosure rules, approvals, takeover, provider failures, billing, per-user isolation, Google Meet and a full end-to-end run in demo mode.

## Limits

- Meetings are capped at 30 minutes.
- Phone calls are on hold. The original plan was for Sakhi to dial a number, get through the IVR menu and reach a person. It worked in simulation, but Indian telephony providers require KYC before outbound calls, so it was taken out until that's done.
- No inbound calls, WhatsApp or native apps yet.

The story of how Sakhi was built, including the phone-call detour, is on [rohit.today](https://rohit.today/projects/sakhi-buzz).
