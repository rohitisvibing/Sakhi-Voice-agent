"""Conversation state machine and the structured negotiation state the engine maintains."""

import re
from datetime import datetime
from enum import StrEnum

from pydantic import Field

from .common import Schema, new_id, utcnow
from .mission import ApprovalKind


class ConversationState(StrEnum):
    idle = "idle"
    preparing = "preparing"
    ready = "ready"
    connecting = "connecting"
    listening = "listening"
    thinking = "thinking"
    speaking = "speaking"
    interrupted = "interrupted"
    paused = "paused"
    awaiting_approval = "awaiting_approval"
    completed = "completed"
    failed = "failed"


S = ConversationState
_LIVE = {S.listening, S.thinking, S.speaking, S.interrupted}

TRANSITIONS: dict[ConversationState, set[ConversationState]] = {
    S.idle: {S.preparing, S.ready, S.failed},
    S.preparing: {S.ready, S.failed},
    S.ready: {S.connecting, S.failed, S.completed},
    S.connecting: {S.speaking, S.thinking, S.listening, S.failed, S.completed},
    S.listening: {S.thinking, S.speaking, S.interrupted, S.paused, S.awaiting_approval,
                  S.completed, S.failed},
    S.thinking: {S.speaking, S.listening, S.paused, S.awaiting_approval, S.completed, S.failed},
    S.speaking: {S.listening, S.thinking, S.interrupted, S.paused, S.awaiting_approval,
                 S.completed, S.failed},
    S.interrupted: {S.listening, S.thinking, S.paused, S.completed, S.failed},
    S.paused: {S.listening, S.thinking, S.speaking, S.awaiting_approval, S.completed, S.failed},
    S.awaiting_approval: {S.thinking, S.speaking, S.listening, S.paused, S.completed, S.failed},
    S.completed: set(),
    S.failed: {S.connecting},
}


class InvalidTransition(Exception):
    pass


def can_transition(src: ConversationState, dst: ConversationState) -> bool:
    return src == dst or dst in TRANSITIONS[src]


def is_live(state: ConversationState) -> bool:
    return state in _LIVE


class ConversationMode(StrEnum):
    simulated = "simulated"   # LLM role-plays the counterparty
    live = "live"             # a real person speaks through the browser microphone
    meet = "meet"             # Sakhi joins a Google Meet
    phone = "phone"           # retired: past phone calls stay readable, none can be created


class MeetStatus(StrEnum):
    """Where Sakhi is, as the principal sees it."""

    preparing = "preparing"
    joining = "joining"
    waiting = "waiting"        # in the waiting room: someone has to admit her
    in_meeting = "in_meeting"
    left = "left"
    denied = "denied"
    blocked = "blocked"        # Google refused the bot
    failed = "failed"


MEET_ENDED = {MeetStatus.left, MeetStatus.denied, MeetStatus.blocked, MeetStatus.failed}
MEET_RANK = {MeetStatus.preparing: 0, MeetStatus.joining: 1, MeetStatus.waiting: 2,
             MeetStatus.in_meeting: 3}


def meet_forward(current: str | None, new: MeetStatus) -> bool:
    """Status only moves forward; an ended meeting stays ended."""
    if current in set(MEET_ENDED):
        return False
    if new in MEET_ENDED:
        return True
    return MEET_RANK[new] > MEET_RANK.get(MeetStatus(current), 0) if current else True


def normalize_meet_url(raw: str | None) -> str:
    m = re.fullmatch(r"(?:https://)?meet\.google\.com/([a-z]{3}-[a-z]{4}-[a-z]{3})/?(?:\?[^#]*)?",
                     (raw or "").strip(), re.IGNORECASE)
    if not m:
        raise ValueError("Paste a Google Meet link, like https://meet.google.com/abc-defg-hij.")
    return f"https://meet.google.com/{m.group(1).lower()}"


class Offer(Schema):
    by: str = Field(description="agent or counterparty")
    amount: float | None = None
    quantity_name: str | None = Field(default=None, description="Which target/limit it refers to")
    terms: str
    turn: int = 0


class NegotiationState(Schema):
    phase: str = "opening"
    established_facts: list[str] = Field(default_factory=list)
    counterparty_positions: list[str] = Field(default_factory=list)
    objections: list[str] = Field(default_factory=list)
    offers_received: list[Offer] = Field(default_factory=list)
    offers_made: list[Offer] = Field(default_factory=list)
    agreements: list[str] = Field(default_factory=list)
    commitments: list[str] = Field(default_factory=list)
    remaining_objectives: list[str] = Field(default_factory=list)
    next_action: str | None = None
    approval_required: bool = False
    objective_met: bool = False
    summary: str = ""


class ApprovalStatus(StrEnum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    alternative = "alternative"


class Approval(Schema):
    id: str = Field(default_factory=new_id)
    conversation_id: str
    kind: ApprovalKind
    request: str = Field(description="What the counterparty asked for / situation")
    proposed: str = Field(description="What the agent proposes to say or commit to")
    reason: str = ""
    disclosure_key: str | None = None
    status: ApprovalStatus = ApprovalStatus.pending
    alternative_text: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    resolved_at: datetime | None = None
    # English renderings for the principal; not stored in the approvals table.
    request_en: str | None = None
    proposed_en: str | None = None


class ApprovalDecision(Schema):
    decision: ApprovalStatus
    alternative_text: str | None = None


class Conversation(Schema):
    id: str = Field(default_factory=new_id)
    mission_id: str
    mode: ConversationMode = ConversationMode.simulated
    state: ConversationState = ConversationState.ready
    negotiation: NegotiationState = Field(default_factory=NegotiationState)
    voice_enabled: bool = True
    talk_seconds: int = 0  # metered while the call is live (billing)
    # Past phone calls (retired); read, never written.
    recipient_name: str | None = None
    recipient_phone: str | None = None
    call_sid: str | None = None
    call_status: str | None = None
    # Google Meet.
    meet_url: str | None = None
    meet_bot_id: str | None = None
    meet_status: str | None = None
    meet_principal_name: str | None = None
    meet_started_at: datetime | None = None
    meet_epoch: int = 0
    meet_checkpoint: dict | None = Field(default=None, exclude=True)  # never sent to a browser
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None


class CreateConversation(Schema):
    mission_id: str
    mode: ConversationMode = ConversationMode.simulated
    voice_enabled: bool = True
    meet_url: str | None = None  # required for meet mode
    meet_principal_name: str | None = Field(default=None, max_length=80)
