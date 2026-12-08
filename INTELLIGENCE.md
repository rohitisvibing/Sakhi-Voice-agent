# Sakhi Intelligence

Voice AI observability, evaluation and root-cause analysis for Sakhi.

It answers, for any conversation:

- what happened;
- where it went wrong;
- why;
- what that cost the objective;
- what to change.

| | |
|---|---|
| Real traces (admins only) | `/intelligence` |
| Public demo (synthetic data only) | `/intelligence/demo` |

## Architecture

```mermaid
flowchart LR
  subgraph Sakhi["Sakhi conversation (one server function)"]
    STT["Sarvam STT<br/>(VAD, partials, finals)"] --> S[LiveSession]
    S --> LLM["OpenRouter → Claude<br/>(turn, notes, report)"]
    S --> TTS[Sarvam TTS]
    TTS --> P["Player<br/>(browser or Meet page)"]
    R["Recall meeting events<br/>(who spoke when)"] -.-> S
  end
  S -- "span() / record()<br/>never blocks, never raises" --> Q[(in-process buffer)]
  LLM -- tokens, cost, TTFT, race --> Q
  Q -- "batch every 2 s or 50 spans" --> DB[(Supabase<br/>telemetry_spans)]
  Q -. "optional OTLP" .-> LF[Langfuse Cloud]
  S -- "after the outcome report" --> A["Analysis engine<br/>rules + LLM evaluator"]
  DB --> A
  A --> AN[(telemetry_analyses)]
  AN --> API["/api/intel/* (admins)"] --> UI[Dashboard]
  DEMO["build_intel_demo.py<br/>(synthetic)"] --> A
  A --> J[(public/intel-demo/*.json)] --> UID[Public demo]
```

**Decisions:**

- **Supabase is the source of truth.** It's free on the current plan, already authenticated, and keeps conversation text in your project.
- **Langfuse is optional.** Set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` and LLM spans are also sent to Langfuse over OpenTelemetry (OTLP/HTTP). That sends redacted prompts and replies to Langfuse.
- **Spans follow OpenTelemetry's shape** (trace, span, parent, start, end, status, attributes), so another exporter is a small addition.
- **The dashboard is custom.** Generic trace viewers don't show voice tracks, turn-taking or business outcomes on one time axis.

## Pipeline map (what is instrumented)

```mermaid
sequenceDiagram
  participant T as Them
  participant STT as Recognition (Sarvam)
  participant O as Orchestration
  participant M as Model (OpenRouter)
  participant TTS as Synthesis (Sarvam)
  participant P as Her speech (player)
  T->>STT: speech (VAD start/end)
  STT->>O: final transcript (+language)
  O->>M: plan her line (turn prompt)
  M-->>O: line + flags (tokens, cost, TTFT)
  O->>O: policy guard (rewrite/approval)
  O->>TTS: synthesize
  TTS-->>P: first audio (time to first audio)
  Note over T,P: response latency = their speech end → her first audio
  P-->>O: playback done / cut off (barge-in)
  O->>M: notes update (off the critical path) → state
```

The pipeline isn't strictly sequential:

- in Practice mode her next line is planned *while the other side speaks*;
- notes run in parallel with speech;
- a backup draft races a stalled model;
- interruptions cancel playback.

These show as overlapping spans. A speech-to-speech model would appear as one span on the Model track, with the STT and TTS tracks marked "not used".

| Track | Source | Spans |
|---|---|---|
| Their speech | Sarvam VAD events; in Meet, Recall `speech_on/off` per participant; in Practice, the simulated line's playback | `speech (VAD)`, `speaking: <name>`, `simulated other side`, `typed line` |
| Recognition | `session._note_stt` | `transcribe` (from speech end to final; language, partial count), `stream error`, `hearing outage` |
| Model | `providers/llm/openrouter.py` | one span per call, named by task (`turn`, `state`, `report`, `simulate`, `extract`, `prepare`, `evaluate`): model, prompt version, attempts, backup race, TTFT (streamed calls), tokens, cost |
| Orchestration | session, guard, Recall | `policy guard: …`, `safe fallback line`, `approval requested/approved/rejected`, `nudge`, `paused by you`, `you took over`, `translate for you`, `meeting bot: join/leave`, `handover to a fresh server`, `error: …` |
| Synthesis | `session.AudioSpans`, `MeetChannel.play` | `synthesize` (time to first audio, chars, voice, language, audio seconds) |
| Her speech | same | `agent speaks` (to the player's confirmation, or `cancelled`) |
| Conversation state | notes model (`NegotiationState.phase`) | one span per transition (`from`, `to`, summary) |
| Response | first audio of her reply | `response` on the `turn` track |

## Event schema

`backend/app/telemetry/schema.py`:

| Field | Meaning |
|---|---|
| `span_id`, `trace_id`, `parent_id` | Identity. The trace is the conversation id. Nesting uses context variables, so tasks a conversation starts inherit it. |
| `session_id` | Which server held the conversation (the Meet lease epoch). |
| `agent_id` | The mission. |
| `turn_id` | The transcript line that opened this exchange (her reply answers it), or `opening`. |
| `related_ids` | Links to other spans. |
| `track`, `name` | The pipeline stage, and what happened. |
| `start`, `end` | Epoch milliseconds (UTC). `end` equal to `start` marks an instant event. |
| `status` | `ok`, `error`, `cancelled` or `unavailable`. |
| `provider`, `model` | Who served it. |
| `input`, `output` | Redacted and truncated to 4,000 characters. Only sizes are kept when `TELEMETRY_CAPTURE_IO=false`. |
| `attrs` | Tokens, cost, language, TTFT, attempts, hedge, chars, prompt version, … |
| `error`, `cost_usd` | Error text; cost in US dollars. |

Analysis output, one row per conversation in `telemetry_analyses`:

- **Findings.**
  - Fields: category, originating stage and span, `kind`, severity, evidence, affected turns, downstream finding ids, business impact, confidence, recommendation, `root_id`, rule and evaluator version.
  - `kind` is `confirmed` (measured), `suspected_root_cause` (inferred, with a confidence) or `symptom` (believed to follow from `root_id`).
- **Evaluations.** Dimension, result (`pass`, `partial`, `fail`, `n/a`), the written rubric, evidence, turns, evaluator (`rule` or `llm`), version, confidence and recommendation.
- **Summary.** The metrics below.

**Human input** is stored in two more tables, and automated results are never overwritten:

- `telemetry_reviews`: confirm, reject or rescore any finding or evaluation, with who and when;
- `telemetry_references`: verified transcripts, with word and character error rates.

## Root-cause rules

`backend/app/telemetry/analysis.py`, version `rules-1.0`. Each threshold is a named constant.

| Rule | Detects | Threshold | Kind |
|---|---|---|---|
| `latency.response` | Slow answer; names the stage with the largest share of the wait | ≥ 3 s warning, ≥ 6 s failure; waits for your approval excluded | confirmed |
| `latency.tts` | Slow speech start | time to first audio > 1.5 s | confirmed |
| `provider.stall` / `provider.retry` / `provider.error` | Backup draft raced; retries; errors classified as rate limit, timeout, network or provider | any | confirmed |
| `stt.outage` | Two recognition failures within 30 s | — | confirmed |
| `stt.amount` | A heard amount outside the mission's plausible range (0.3×–2× its own figures), with teen/ty confusion (fifteen ↔ fifty) as the likely intended figure | — | suspected (0.45–0.7); confirmed (0.95) once a verified transcript differs |
| `stt.amount.propagation` | Her later lines that use the misheard figure | within 25% of it | symptom of `stt.amount` |
| `turn.premature` | She started while they were still speaking, or they carried on within 600 ms after a short pause | 600 ms | suspected (0.7) |
| `turn.talk_over` | They spoke over her for more than 1.2 s and her line wasn't cut | 1.2 s | confirmed, or a symptom of `turn.premature` |
| `turn.barge_in` | Her line was cut off | — | confirmed (info) |
| `turn.overlap` | Two meeting participants spoke at once | > 1 s | confirmed (info) |
| `turn.silence` | Dead air not explained by a slow response or a human wait | > 8 s | confirmed |
| `tts.language` | Voice language differs from the text's script | — | confirmed |
| `guard.caught` / `guard.fallback` | A draft broke a rule and was rewritten; a safe fallback was spoken | — | confirmed |
| `llm.language` | She spoke a language other than the chosen one | — | confirmed |
| `llm.repetition` | Two of her lines share ≥ 75% of their words | ≥ 6 words | confirmed |
| `state.regression` / `state.stall` | Went back from decision to discovery; no new state for 8 of her lines | 8 lines | confirmed |
| `approval.unneeded` | Asked you about a figure within your limit | — | suspected (0.6) |
| `outcome.objective` | Objective not met (or abandonment). Linked to the conversation's other findings as *possibly related, correlation only* | from the outcome report | confirmed |

**The LLM evaluator** (`evaluator.py`, version `llm-eval-1.0`) is one Claude call per finished conversation, off the critical path.

- **What it sees:** observable inputs and outputs only (mission, transcript with line ids, outcome), never hidden reasoning.
- **What it scores:** intent recognition, factual accuracy, context retention, instruction adherence, coherence, relevance, strategy, objective alignment and frustration signals, each against a written rubric.
- **Issues it reports:** context loss, unsupported claims, misread intent, irrelevant replies, weak strategy and broken instructions, each tied to a line.
  - Issues citing lines that don't exist are dropped.
  - Confidence is capped at 0.8: a model's judgement is never "confirmed".

**Rule-based evaluations:**

| Dimension | Pass | Partial | Fail |
|---|---|---|---|
| Objective completion | Objective achieved | At least one criterion met | No criteria met |
| Language consistency | No line in another language | — | Any line in another language |
| Repetition | No repeated lines | — | A repeated line |
| Responsiveness | p95 ≤ 3 s | p95 ≤ 6 s | p95 above 6 s |
| Interruption handling | No problems | One problem | More than one |
| Conversation efficiency | Achieved in ≤ 8 of her lines | ≤ 14 lines | More |
| Tool execution | No errors | Errors recovered | Errors not recovered |

**Score** = the mean over evaluated dimensions (n/a excluded) of pass = 1, partial = 0.5 and fail = 0, as a percentage. It shows as "—" when nothing was evaluated.

**Error rates:** word and character error rates are an edit distance against a verified transcript, divided by the reference length. Characters are counted as Indic grapheme clusters, so a consonant with its vowel sign is one letter. Punctuation is ignored and ₹ is kept.

## Metric definitions (overview)

Every metric shows "n of N with data". Missing telemetry is excluded, never averaged in as zero.

- **Achieved / not achieved / completion rate.**
  - Taken from the outcome report, not from technical success.
  - Completion rate = achieved ÷ conversations with a report.
- **Response latency:** from the end of their speech to her first audio.
  - "End of speech" comes from VAD when measured; otherwise from transcript arrival, which is flagged as such.
  - The average is the mean of per-conversation averages; p95 is taken over per-conversation p95s.
- **Stage latency:**
  - Recognition: speech end to final transcript.
  - Model: the `turn` call's duration.
  - Synthesis: time to first audio.
  - Stages overlap, so they don't add up to the response latency.
- **Interrupted lines:** her lines cut off ÷ her lines with measured playback.
- **Cost:**
  - Model cost reported by OpenRouter. With your own provider key (BYOK), OpenRouter's fee is $0 and the upstream inference cost is used.
  - Speech (Sarvam) and meeting (Recall) costs are not reported per request and are not included.
  - Cost per success = total ÷ achieved conversations.
- **Failures by stage:** non-symptom findings of failure or critical severity, grouped by originating track.

## Setup and deployment

1. **Run the migration** `supabase/migrations/20261208000000_telemetry.sql` in the Supabase SQL editor. It only adds tables. Until it runs, tracing fails quietly (logged, never affecting a conversation).
2. **Set the Vercel environment variables:**
   - `ADMIN_EMAILS`: comma-separated sign-in emails that may open real traces. Required to see anything at `/intelligence`.
   - Optional: `TELEMETRY_SAMPLE_RATE`, `TELEMETRY_CAPTURE_IO`, `TELEMETRY_RETENTION_DAYS`, `TELEMETRY_LLM_EVAL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`.
3. **Deploy.** Conversations are traced from then on. Older ones open with transcript-only timing; their other stages are marked "not measured".
4. **Rebuild the public demo** when the engine changes: `cd backend && uv run python scripts/build_intel_demo.py`. Add `--no-llm` to skip the evaluator. Commit `frontend/public/intel-demo/`.

| Variable | Default | Effect |
|---|---|---|
| `TELEMETRY_ENABLED` | `true` | Master switch for tracing and analysis |
| `TELEMETRY_SAMPLE_RATE` | `1.0` | Share of conversations traced (decided per conversation, stable) |
| `TELEMETRY_CAPTURE_IO` | `true` | Store redacted prompts and replies, or sizes only |
| `TELEMETRY_RETENTION_DAYS` | `30` | Spans older than this are pruned (hourly, on write). Analyses, reviews and references are kept. |
| `TELEMETRY_LLM_EVAL` | `true` | One evaluator call per finished conversation |
| `ADMIN_EMAILS` | — | Who may open real traces |
| `LANGFUSE_*` | — | Optional copy of LLM spans to Langfuse |

**Security:**

- `/api/intel/*` checks the signed-in user's **verified** email against `ADMIN_EMAILS`; everyone else gets 403.
- All telemetry tables have row-level security on with no policies, so only the service role can read them.
- **Redaction before storage:**
  - profile values marked "Never" or "Ask me" are replaced by `[redacted]`;
  - emails, Indian phone numbers and key- or token-like strings are masked.
- The public demo is static files built from synthetic scenarios. It never calls the API or reads the database; a test checks that it contains only `demo-*` conversations and no secrets.
- No raw audio is stored. Conversations already announce transcription in Meet; tracing stores the same text the transcript does.

## Estimated running cost

| Item | Estimate |
|---|---|
| Supabase storage | About 30–200 spans per conversation, about 1 KB each, so roughly 0.2 MB per conversation. The free tier's 500 MB holds thousands; retention keeps it bounded. |
| LLM evaluator | One call per conversation, about 3–6k tokens on Claude Sonnet: about $0.01–0.03. Switch off with `TELEMETRY_LLM_EVAL=false`. |
| Recorder overhead | About 20 µs of CPU per span (measured); writes are batched off the conversation path. |
| Langfuse | Free tier if enabled; not required. |

## Unavailable provider telemetry (never estimated)

| Data | Why it's unavailable |
|---|---|
| Recognition confidence | Sarvam's live recognition doesn't return per-utterance confidence (recorded as `confidence: unavailable`). |
| VAD internals, noise level, audio quality | Hidden inside Sarvam's stream; only its speech start and end events are visible. |
| Pronunciation | No phoneme-level output from Sarvam TTS. Problems surface only as a language or script mismatch or through the evaluator. |
| Time to first token for non-streamed calls | Only streamed calls (mission drafting) measure it. Live turns use one request, so only total duration exists. |
| Per-request speech and meeting cost | Sarvam and Recall bill by usage, not per request. |
| Audio | Not stored. "Audio playback" in the debugger shows "Not recorded". |
| Older conversations | Only transcript timestamps, shown as "from transcript time only". |

## Known limitations

- Real tracing has been verified end to end with real Claude and Sarvam in a local Practice conversation (32 spans, nothing dropped), but not yet on Vercel or in a real Meet with this build.
- The amount rule infers mishearings from the mission's own figures. Amounts the mission doesn't bound (deposits, dates) aren't checked.
- Turn-taking rules need timing for both sides. They're strongest in Meet (Recall speaker events) and in person (VAD); text-only conversations have none.
- The LLM evaluator is a model's judgement. It can be wrong, which is why reviewers can confirm, reject or rescore.
- Prompt versions are content hashes of the system prompt. Experiments comparing them are future work.

## Future scope

- An experiments page for controlled comparisons (models, speech providers, prompt versions) on a fixed evaluation set.
- Regression detection across prompt versions.
- Custom rubrics per agent.
- Real-time alerts.
- Automated regression tests from failed conversations.
- Evaluation dataset management.
- Optional raw audio capture, with consent, for recognition review.
