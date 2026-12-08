"""In-memory repository for tests and zero-setup runs."""

from app.models.billing import Subscription
from app.models.common import utcnow
from app.models.conversation import (
    Approval,
    Conversation,
    ConversationMode,
    MeetStatus,
    meet_forward,
)
from app.models.mission import AgentTemplate, Mission
from app.models.principal import PrincipalProfile
from app.models.report import OutcomeReport
from app.models.transcript import TranscriptEvent

from .base import Repository
from .seed import DEFAULT_TEMPLATES, sample_profile


class MemoryRepository(Repository):
    name = "memory"

    def __init__(self, seed_principal_id: str | None = None) -> None:
        self.profiles: dict[str, PrincipalProfile] = {}
        if seed_principal_id:
            self.profiles[seed_principal_id] = sample_profile(seed_principal_id)
        self.missions: dict[str, Mission] = {}
        self.conversations: dict[str, Conversation] = {}
        self.events: dict[str, list[TranscriptEvent]] = {}
        self.approvals: dict[str, dict[str, Approval]] = {}
        self.reports: dict[str, OutcomeReport] = {}
        self.templates = list(DEFAULT_TEMPLATES)
        self.trials: dict[str, str] = {}
        self.subscriptions: dict[str, Subscription] = {}
        self.call_commands: dict[str, list[dict]] = {}
        self.meet_events: list[dict] = []
        self.spans: dict[str, list[dict]] = {}
        self.analyses: dict[str, dict] = {}
        self.reviews: list[dict] = []
        self.references: list[dict] = []

    async def get_profile(self, principal_id):
        p = self.profiles.get(principal_id)
        return p.model_copy(deep=True) if p else None

    async def save_profile(self, profile):
        self.profiles[profile.id] = profile.model_copy(deep=True)
        return profile

    async def list_templates(self) -> list[AgentTemplate]:
        return self.templates

    async def save_mission(self, mission):
        self.missions[mission.id] = mission.model_copy(deep=True)
        return mission

    async def get_mission(self, mission_id):
        m = self.missions.get(mission_id)
        return m.model_copy(deep=True) if m else None

    async def list_missions(self, principal_id):
        return sorted((m for m in self.missions.values() if m.principal_id == principal_id),
                      key=lambda m: m.updated_at, reverse=True)

    async def delete_mission(self, mission_id):
        self.missions.pop(mission_id, None)

    async def count_created_today(self, principal_id, kind):
        day = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        mine = {m.id for m in self.missions.values() if m.principal_id == principal_id}
        if kind == "missions":
            return sum(1 for m in self.missions.values() if m.id in mine and m.created_at >= day)
        return sum(1 for c in self.conversations.values()
                   if c.mission_id in mine and c.created_at >= day)

    async def save_conversation(self, conv):
        old = self.conversations.get(conv.id)
        new = conv.model_copy(deep=True)
        if old is not None and conv.mode == ConversationMode.meet:
            if old.meet_epoch != conv.meet_epoch:
                return conv  # another server holds this meeting now
            new.meet_status, new.meet_bot_id = old.meet_status, old.meet_bot_id
        self.conversations[conv.id] = new
        return conv

    async def get_conversation(self, conversation_id):
        c = self.conversations.get(conversation_id)
        return c.model_copy(deep=True) if c else None

    async def list_conversations(self, mission_ids):
        ids = set(mission_ids)
        return [c for c in self.conversations.values() if c.mission_id in ids]

    async def add_event(self, event):
        self.events.setdefault(event.conversation_id, []).append(event)

    async def update_event_meta(self, event_id, meta):
        for events in self.events.values():
            for e in events:
                if e.id == event_id:
                    e.meta = dict(meta)
                    return

    async def list_events(self, conversation_id):
        return list(self.events.get(conversation_id, []))

    async def list_events_since(self, conversation_id, since):
        return [e for e in self.events.get(conversation_id, []) if since is None or e.ts > since]

    async def claim_join(self, conversation_id):
        c = self.conversations.get(conversation_id)
        if c is None or c.meet_status != "preparing":
            return False
        c.meet_status = "joining"
        return True

    async def claim_meeting(self, conversation_id):
        c = self.conversations.get(conversation_id)
        if c is None or c.state in ("completed", "failed"):
            return None
        c.meet_epoch += 1
        return c.meet_epoch

    async def claim_report(self, conversation_id, idle_s):
        c = self.conversations.get(conversation_id)
        if c is None or c.state != "completed" \
                or (utcnow() - c.updated_at).total_seconds() < idle_s:
            return False
        c.meet_epoch += 1
        c.updated_at = utcnow()
        return True

    async def update_meet(self, conversation_id, **fields):
        c = self.conversations.get(conversation_id)
        if c is not None:
            for k, v in fields.items():
                setattr(c, k, v)

    async def set_meet_status(self, conversation_id, status):
        c = self.conversations.get(conversation_id)
        if c is None or not meet_forward(c.meet_status, MeetStatus(status)):
            return False
        c.meet_status = status
        return True

    async def add_meet_event(self, event):
        if all(e["id"] != event["id"] for e in self.meet_events):
            self.meet_events.append({**event, "seq": len(self.meet_events) + 1})

    async def meet_events_since(self, conversation_id, seq):
        return [e for e in self.meet_events
                if e["conversation_id"] == conversation_id and e["seq"] > seq]

    async def add_call_command(self, conversation_id, type, payload):
        self.call_commands.setdefault(conversation_id, []).append(
            {"type": type, "payload": payload})

    async def take_call_commands(self, conversation_id):
        return self.call_commands.pop(conversation_id, [])

    async def save_approval(self, approval):
        self.approvals.setdefault(approval.conversation_id, {})[approval.id] = approval

    async def list_approvals(self, conversation_id):
        return list(self.approvals.get(conversation_id, {}).values())

    async def save_report(self, report):
        self.reports[report.conversation_id] = report

    async def get_report(self, conversation_id):
        return self.reports.get(conversation_id)

    async def get_trial_mission(self, principal_id):
        return self.trials.get(principal_id)

    async def set_trial_mission(self, principal_id, mission_id):
        self.trials[principal_id] = mission_id

    async def get_subscription(self, principal_id):
        s = self.subscriptions.get(principal_id)
        return s.model_copy() if s else None

    async def find_subscription(self, razorpay_subscription_id):
        return next((s.model_copy() for s in self.subscriptions.values()
                     if s.razorpay_subscription_id == razorpay_subscription_id), None)

    async def save_subscription(self, sub):
        self.subscriptions[sub.principal_id] = sub.model_copy()

    async def talk_seconds(self, principal_id, *, since=None, mission_id=None):
        mine = {m.id for m in self.missions.values() if m.principal_id == principal_id}
        return sum(c.talk_seconds for c in self.conversations.values()
                   if c.mission_id in mine and (mission_id is None or c.mission_id == mission_id)
                   and (since is None or c.created_at >= since))

    # sakhi intelligence ----------------------------------------------------------------
    async def add_spans(self, rows):
        for r in rows:
            self.spans.setdefault(r["trace_id"], []).append(dict(r))

    async def list_spans(self, trace_id):
        return sorted((dict(r) for r in self.spans.get(trace_id, [])), key=lambda r: r["start"])

    async def prune_spans(self, before):
        cut = before.timestamp() * 1000
        for k in list(self.spans):
            self.spans[k] = [r for r in self.spans[k] if r["start"] >= cut]

    async def save_analysis(self, trace_id, analysis):
        self.analyses[trace_id] = dict(analysis)

    async def get_analysis(self, trace_id):
        a = self.analyses.get(trace_id)
        return dict(a) if a else None

    async def list_analyses(self, limit=500):
        rows = sorted(self.analyses.values(), key=lambda a: a["summary"].get("started_at") or "",
                      reverse=True)
        return [dict(a) for a in rows[:limit]]

    async def add_review(self, row):
        self.reviews.append(dict(row))

    async def list_reviews(self, trace_id):
        return [dict(r) for r in self.reviews if r["trace_id"] == trace_id]

    async def add_reference(self, row):
        self.references.append(dict(row))

    async def list_references(self, trace_id):
        return [dict(r) for r in self.references if r["trace_id"] == trace_id]

    async def list_recent_conversations(self, limit=200):
        return sorted(self.conversations.values(), key=lambda c: c.created_at,
                      reverse=True)[:limit]
