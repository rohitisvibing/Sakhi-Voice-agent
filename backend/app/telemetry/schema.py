"""The span and finding shapes shared by the recorder, the analysis engine, the API and the demo.

A span is one thing that happened over time on one track: a user utterance, a speech
recognition pass, an LLM call, a synthesis, a playback, an orchestration step. Spans may nest
(`parent_id`) and overlap; nothing assumes a sequential STT -> LLM -> TTS pipeline. Stages a
provider doesn't expose are never estimated: they are absent, or recorded with status
"unavailable".
"""

from typing import Literal

from pydantic import Field

from app.models.common import Schema, new_id

Track = Literal["user_speech", "stt", "llm", "orchestration", "tts", "playback", "state",
                "eval", "turn"]
TRACKS: tuple[str, ...] = ("user_speech", "stt", "llm", "orchestration", "tts", "playback",
                           "state", "eval")
Status = Literal["ok", "error", "cancelled", "unavailable"]


class Span(Schema):
    span_id: str = Field(default_factory=new_id)
    trace_id: str                       # the conversation
    parent_id: str | None = None
    session_id: str | None = None       # which server held the conversation (lease epoch)
    agent_id: str | None = None         # the mission
    turn_id: str | None = None          # the exchange this belongs to
    related_ids: list[str] = Field(default_factory=list)
    track: Track
    name: str
    start: float                        # epoch milliseconds (UTC)
    end: float | None = None
    status: Status = "ok"
    provider: str | None = None
    model: str | None = None
    input: str | None = None            # redacted and truncated before storage
    output: str | None = None
    attrs: dict = Field(default_factory=dict)
    error: str | None = None
    cost_usd: float | None = None

    @property
    def duration(self) -> float | None:
        return None if self.end is None else max(0.0, self.end - self.start)


Kind = Literal["confirmed", "suspected_root_cause", "symptom"]
Severity = Literal["info", "warning", "failure", "critical"]


class Finding(Schema):
    """One diagnosed problem. A symptom points at the root it is believed to follow from."""

    id: str = Field(default_factory=new_id)
    trace_id: str
    rule: str                           # which rule or evaluator produced it
    category: str                       # e.g. stt_entity_error, high_latency, objective_not_met
    stage: str                          # the track where it originates
    kind: Kind
    severity: Severity
    title: str
    origin_span_id: str | None = None
    related_span_ids: list[str] = Field(default_factory=list)
    turns: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    downstream: list[str] = Field(default_factory=list)
    business_impact: str | None = None
    confidence: float = 1.0
    recommendation: str | None = None
    root_id: str | None = None          # for a symptom: the finding it is believed to follow
    evaluator_version: str


EvalResult = Literal["pass", "partial", "fail", "n/a"]


class Evaluation(Schema):
    id: str = Field(default_factory=new_id)
    trace_id: str
    dimension: str
    level: Literal["turn", "conversation"] = "conversation"
    result: EvalResult
    rubric: str
    evidence: list[str] = Field(default_factory=list)
    turns: list[str] = Field(default_factory=list)
    evaluator: Literal["rule", "llm"] = "rule"
    evaluator_version: str
    confidence: float | None = None
    recommendation: str | None = None


class Review(Schema):
    """A person's correction. The automated result it corrects is kept unchanged."""

    id: str = Field(default_factory=new_id)
    trace_id: str
    target_id: str                      # a finding or evaluation id
    target_type: Literal["finding", "evaluation"]
    verdict: Literal["confirm", "reject", "rescore"]
    result: EvalResult | None = None    # the corrected result, for a rescore
    note: str | None = None
    reviewer: str
    created_at: str


class Reference(Schema):
    """A human-verified transcript of one utterance, and how far recognition was from it."""

    id: str = Field(default_factory=new_id)
    trace_id: str
    event_id: str                       # the transcript line it verifies
    text: str
    wer: float
    cer: float
    reviewer: str
    created_at: str
