-- Sakhi Intelligence: conversation traces, analyses, reviews and reference transcripts.
-- Service role only (row-level security on, no policies). Nothing existing is changed.

create table if not exists telemetry_spans (
  span_id text primary key,
  trace_id text not null,          -- the conversation id
  track text not null,
  start_ms double precision not null,
  data jsonb not null,             -- the whole span (see backend/app/telemetry/schema.py)
  created_at timestamptz not null default now()
);
create index if not exists telemetry_spans_trace_idx on telemetry_spans (trace_id, start_ms);
create index if not exists telemetry_spans_start_idx on telemetry_spans (start_ms);
alter table telemetry_spans enable row level security;

-- One row per analysed conversation: summary metrics, findings and evaluations, versioned.
create table if not exists telemetry_analyses (
  trace_id text primary key,
  summary jsonb not null,
  findings jsonb not null default '[]',
  evaluations jsonb not null default '[]',
  evaluator_version text not null,
  analysed_at timestamptz not null default now()
);
create index if not exists telemetry_analyses_at_idx on telemetry_analyses (analysed_at desc);
alter table telemetry_analyses enable row level security;

-- People's corrections. Automated results are never overwritten.
create table if not exists telemetry_reviews (
  id text primary key,
  trace_id text not null,
  target_id text not null,
  target_type text not null check (target_type in ('finding', 'evaluation')),
  verdict text not null check (verdict in ('confirm', 'reject', 'rescore')),
  result text,
  note text,
  reviewer text not null,
  created_at timestamptz not null default now()
);
create index if not exists telemetry_reviews_trace_idx on telemetry_reviews (trace_id);
alter table telemetry_reviews enable row level security;

-- Human-verified transcripts of single utterances, with word and character error rates.
create table if not exists telemetry_references (
  id text primary key,
  trace_id text not null,
  event_id text not null,
  text text not null,
  wer double precision not null,
  cer double precision not null,
  reviewer text not null,
  created_at timestamptz not null default now()
);
create index if not exists telemetry_references_trace_idx on telemetry_references (trace_id);
alter table telemetry_references enable row level security;
