-- Google Meet: Sakhi joins a meeting through a bot. Run before deploying the code.
-- 'phone' stays allowed so past phone conversations still load; nothing is deleted.
alter table conversations drop constraint if exists conversations_mode_check;
alter table conversations add constraint conversations_mode_check
  check (mode in ('simulated', 'live', 'phone', 'meet'));

alter table conversations add column if not exists meet_url text;
alter table conversations add column if not exists meet_bot_id text;
alter table conversations add column if not exists meet_status text;
alter table conversations add column if not exists meet_principal_name text;
alter table conversations add column if not exists meet_started_at timestamptz;
-- The lease: each server that takes the meeting over raises it; older ones can no longer write.
alter table conversations add column if not exists meet_epoch integer not null default 0;
alter table conversations add column if not exists meet_checkpoint jsonb;

-- Who joined, left and spoke, from the meeting bot's signed webhooks.
create table if not exists meet_events (
  id text primary key,
  conversation_id uuid not null references conversations (id) on delete cascade,
  kind text not null,
  participant_id text not null,
  name text,
  at timestamptz not null,
  seq bigint generated always as identity
);
create index if not exists meet_events_conversation_idx on meet_events (conversation_id, seq);
alter table meet_events enable row level security;  -- service role only

-- Phone calls that never finished can't be finished any more.
update conversations set state = 'failed', ended_at = coalesce(ended_at, now())
  where mode = 'phone' and state not in ('completed', 'failed');
