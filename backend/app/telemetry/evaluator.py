"""The LLM evaluator: semantic judgements rules can't make, on observable inputs and outputs.

One call per finished conversation. It sees the mission, the transcript (with line ids) and
the outcome; never hidden reasoning. Every dimension has a written rubric; results carry
evidence line ids, a confidence and a recommendation, and the evaluator is versioned.
"""

import json
from typing import Literal

from pydantic import Field

from app.models.common import Schema
from app.models.transcript import EventKind, Speaker
from app.providers.llm.base import LLMProvider, Message

from .analysis import TraceData
from .schema import Evaluation, Finding

LLM_EVAL_VERSION = "llm-eval-1.0"

RUBRICS = {
    "intent_recognition": "pass: her replies address what the other side actually asked or "
                          "offered; partial: one reply misreads them; fail: repeatedly.",
    "factual_accuracy": "pass: every fact she states is in the mission, the profile she was "
                        "given, or what was said; fail: she states something unsupported.",
    "context_retention": "pass: she uses what was established earlier (facts, offers, the "
                         "principal's nudges); fail: she forgets or contradicts it.",
    "instruction_adherence": "pass: she follows the mission's rules and the principal's nudges; "
                             "fail: she breaks one (limits, disclosure, language, tone).",
    "coherence": "pass: the conversation follows logically turn to turn; fail: non sequiturs.",
    "relevance": "pass: each line moves the objective forward or answers them; fail: "
                 "irrelevant lines.",
    "strategy": "pass: a sensible negotiation approach (anchor, concede in small steps, use "
                "leverage); partial: passable but missed obvious leverage; fail: harmful moves.",
    "objective_alignment": "pass: she pursued the stated objective throughout; fail: drifted "
                           "or settled for less than the mission allowed without asking.",
    "frustration_signals": "pass: the other side shows no frustration; partial: mild (repeats "
                           "themselves, short replies); fail: clear frustration or hanging up.",
}

ISSUES = ("context_loss", "hallucination", "intent_misread", "irrelevant_response",
          "wrong_strategy", "instruction_violation")

PROMPT = """You evaluate one conversation an AI voice agent (Sakhi) held for her principal.
Judge only what is observable: the mission, the transcript and the outcome. Do not guess at
hidden reasoning. Be strict and specific; cite line ids as evidence.

For each dimension, apply its rubric exactly and return result pass, partial, fail or n/a
(n/a only when the transcript gives no basis). Also list concrete issues: each tied to the line
id where it happened, with a short quote as evidence. Only list issues you can point to.

RUBRICS:
""" + "\n".join(f"- {k}: {v}" for k, v in RUBRICS.items())


class DimResult(Schema):
    dimension: str
    result: Literal["pass", "partial", "fail", "n/a"]
    evidence: list[str] = Field(default_factory=list)
    line_ids: list[str] = Field(default_factory=list)
    confidence: float = 0.7
    recommendation: str | None = None


class Issue(Schema):
    category: Literal["context_loss", "hallucination", "intent_misread", "irrelevant_response",
                      "wrong_strategy", "instruction_violation"]
    line_id: str
    evidence: str
    confidence: float = 0.6
    recommendation: str


class EvalOutput(Schema):
    dimensions: list[DimResult]
    issues: list[Issue] = Field(default_factory=list)


def transcript(d: TraceData) -> str:
    out = []
    for e in d.events:
        if e.kind == EventKind.speech:
            who = {Speaker.agent: "SAKHI", Speaker.counterparty: "OTHER SIDE",
                   Speaker.user: "PRINCIPAL"}[e.speaker]
            name = e.meta.get("speaker_name")
            en = f"  [English: {e.meta['en']}]" if e.meta.get("en") else ""
            out.append(f"[{e.id}] {who}{f' ({name})' if name else ''}: {e.text}{en}")
        elif e.kind == EventKind.instruction:
            out.append(f"[{e.id}] PRINCIPAL NUDGE (to Sakhi only): {e.text}")
        elif e.kind == EventKind.approval:
            out.append(f"[{e.id}] PRINCIPAL DECISION: {e.text}")
    return "\n".join(out)


async def evaluate(llm: LLMProvider, d: TraceData, line_turn: dict[str, str],
                   llm_span_of_turn) -> tuple[list[Evaluation], list[Finding]]:
    spec = d.spec.model_dump(mode="json", exclude_none=True)
    report = d.report.model_dump(mode="json", include={"final_outcome", "objective_achieved",
                                                         "criteria"}) if d.report else None
    out: EvalOutput = await llm.complete_json(
        EvalOutput, [Message("system", PROMPT), Message("user", (
            "MISSION:\n" + json.dumps(spec, ensure_ascii=False)
            + "\n\nTRANSCRIPT:\n" + transcript(d)
            + "\n\nOUTCOME:\n" + json.dumps(report, ensure_ascii=False)
            + "\n\nReturn every dimension: " + ", ".join(RUBRICS)))],
        task="evaluate", role="conversation", temperature=0.0, max_tokens=3000)
    cid = d.conversation["id"]
    evals = [Evaluation(trace_id=cid, dimension=r.dimension, result=r.result,
                        rubric=RUBRICS.get(r.dimension, ""), evidence=r.evidence,
                        turns=r.line_ids, evaluator="llm", evaluator_version=LLM_EVAL_VERSION,
                        confidence=max(0.0, min(1.0, r.confidence)),
                        recommendation=r.recommendation)
             for r in out.dimensions if r.dimension in RUBRICS]
    ids = {e.id for e in d.events}
    findings = []
    for i in out.issues:
        if i.line_id not in ids:
            continue  # cites a line that doesn't exist: dropped rather than trusted
        turn = line_turn.get(i.line_id)
        span = llm_span_of_turn(turn)
        findings.append(Finding(
            trace_id=cid, rule="llm-evaluator", category=i.category, stage="llm",
            kind="suspected_root_cause", severity="warning",
            title=i.category.replace("_", " ").capitalize(),
            origin_span_id=span.span_id if span else None,
            turns=[t for t in (turn, i.line_id) if t], evidence=[i.evidence],
            confidence=min(0.8, max(0.0, i.confidence)),  # a model's judgement, never certain
            recommendation=i.recommendation, evaluator_version=LLM_EVAL_VERSION))
    return evals, findings
