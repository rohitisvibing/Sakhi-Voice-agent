"""Persistence interface. Services depend on this, not on Supabase directly."""

from abc import ABC, abstractmethod
from datetime import datetime

from app.models.billing import Subscription
from app.models.conversation import Approval, Conversation
from app.models.mission import AgentTemplate, Mission
from app.models.principal import PrincipalProfile
from app.models.report import OutcomeReport
from app.models.transcript import TranscriptEvent


class Repository(ABC):
    name = "repo"

    @abstractmethod
    async def get_profile(self, principal_id: str) -> PrincipalProfile | None: ...
    @abstractmethod
    async def save_profile(self, profile: PrincipalProfile) -> PrincipalProfile: ...

    @abstractmethod
    async def list_templates(self) -> list[AgentTemplate]: ...

    @abstractmethod
    async def save_mission(self, mission: Mission) -> Mission: ...
    @abstractmethod
    async def get_mission(self, mission_id: str) -> Mission | None: ...
    @abstractmethod
    async def list_missions(self, principal_id: str) -> list[Mission]: ...
    @abstractmethod
    async def delete_mission(self, mission_id: str) -> None: ...
    @abstractmethod
    async def count_created_today(self, principal_id: str, kind: str) -> int:
        """Missions ("missions") or conversations ("conversations") this principal created
        since midnight UTC."""

    @abstractmethod
    async def save_conversation(self, conv: Conversation) -> Conversation:
        """For a meeting whose lease moved to another server, this writes nothing."""
    @abstractmethod
    async def get_conversation(self, conversation_id: str) -> Conversation | None: ...
    @abstractmethod
    async def list_conversations(self, mission_ids: list[str]) -> list[Conversation]: ...

    @abstractmethod
    async def add_event(self, event: TranscriptEvent) -> None: ...
    @abstractmethod
    async def list_events(self, conversation_id: str) -> list[TranscriptEvent]: ...
    @abstractmethod
    async def update_event_meta(self, event_id: str, meta: dict) -> None: ...
    @abstractmethod
    async def list_events_since(self, conversation_id: str, since: datetime | None
                                ) -> list[TranscriptEvent]:
        """Events after `since` (all when None), oldest first."""

    # google meet -----------------------------------------------------------------------
    @abstractmethod
    async def claim_join(self, conversation_id: str) -> bool:
        """Reserve the one bot this conversation may have. Only one caller wins."""
    @abstractmethod
    async def claim_meeting(self, conversation_id: str) -> int | None:
        """Take the lease: returns the new epoch; servers with an older one can't save."""
    @abstractmethod
    async def claim_report(self, conversation_id: str, idle_s: float) -> bool:
        """Take on a finished meeting nobody has touched for idle_s; one caller at a time wins."""
    @abstractmethod
    async def update_meet(self, conversation_id: str, **fields) -> None:
        """Write single fields without touching the rest of the row."""
    @abstractmethod
    async def set_meet_status(self, conversation_id: str, status: str) -> bool:
        """Move the status forward (never backward). False when nothing changed."""
    @abstractmethod
    async def add_meet_event(self, event: dict) -> None:
        """Store a participant event once; a repeated id is ignored."""
    @abstractmethod
    async def meet_events_since(self, conversation_id: str, seq: int) -> list[dict]: ...
    @abstractmethod
    async def add_call_command(self, conversation_id: str, type: str, payload: dict) -> None: ...
    @abstractmethod
    async def take_call_commands(self, conversation_id: str) -> list[dict]:
        """Pending commands for a call, oldest first; each is returned once."""

    @abstractmethod
    async def save_approval(self, approval: Approval) -> None: ...
    @abstractmethod
    async def list_approvals(self, conversation_id: str) -> list[Approval]: ...

    @abstractmethod
    async def save_report(self, report: OutcomeReport) -> None: ...
    @abstractmethod
    async def get_report(self, conversation_id: str) -> OutcomeReport | None: ...

    # billing -------------------------------------------------------------------------
    @abstractmethod
    async def get_trial_mission(self, principal_id: str) -> str | None: ...
    @abstractmethod
    async def set_trial_mission(self, principal_id: str, mission_id: str) -> None: ...
    @abstractmethod
    async def get_subscription(self, principal_id: str) -> Subscription | None: ...
    @abstractmethod
    async def find_subscription(self, razorpay_subscription_id: str) -> Subscription | None: ...
    @abstractmethod
    async def save_subscription(self, sub: Subscription) -> None: ...
    @abstractmethod
    async def talk_seconds(self, principal_id: str, *, since: datetime | None = None,
                           mission_id: str | None = None) -> int:
        """Talk time across the principal's conversations created since `since`, or on one
        mission."""

    # sakhi intelligence ----------------------------------------------------------------
    @abstractmethod
    async def add_spans(self, rows: list[dict]) -> None: ...
    @abstractmethod
    async def list_spans(self, trace_id: str) -> list[dict]: ...
    @abstractmethod
    async def prune_spans(self, before: datetime) -> None: ...
    @abstractmethod
    async def save_analysis(self, trace_id: str, analysis: dict) -> None:
        """Replace a conversation's findings, evaluations and summary (one row)."""
    @abstractmethod
    async def get_analysis(self, trace_id: str) -> dict | None: ...
    @abstractmethod
    async def list_analyses(self, limit: int = 500) -> list[dict]: ...
    @abstractmethod
    async def add_review(self, row: dict) -> None: ...
    @abstractmethod
    async def list_reviews(self, trace_id: str) -> list[dict]: ...
    @abstractmethod
    async def add_reference(self, row: dict) -> None: ...
    @abstractmethod
    async def list_references(self, trace_id: str) -> list[dict]: ...
    @abstractmethod
    async def list_recent_conversations(self, limit: int = 200) -> list[Conversation]: ...
