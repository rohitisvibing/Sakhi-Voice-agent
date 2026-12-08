"""Loads a conversation's data, runs the analysis, stores it, and shapes what the dashboard needs.

Analysis runs after the outcome report, and again lazily when a conversation is opened and its
stored analysis is missing or from an older evaluator version. The same functions build the
public demo from synthetic data, so the demo shows genuine engine output.
"""

import logging
from datetime import UTC, datetime

from app.core.deps import Container
from app.models.conversation import Conversation

from . import recorder as telemetry
from .analysis import RULES_VERSION, SCORE_RULE, TraceData, _turn_llm, _turn_of_line, analyze
from .analysis import percentile as _pct
from .evaluator import LLM_EVAL_VERSION, evaluate
from .schema import Span

log = logging.getLogger(__name__)
VERSION = f"{RULES_VERSION}+{LLM_EVAL_VERSION}"


async def load(c: Container, conv: Conversation) -> TraceData | None:
    mission = await c.repo.get_mission(conv.mission_id)
    if mission is None:
        return None
    spans = [Span.model_validate(r) for r in await c.repo.list_spans(conv.id)]
    meet = await c.repo.meet_events_since(conv.id, 0) if conv.mode.value == "meet" else []
    return TraceData(
        conversation=conv.model_dump(mode="json"), spec=mission.spec,
        events=await c.repo.list_events(conv.id), spans=spans,
        report=await c.repo.get_report(conv.id), meet_events=meet,
        approvals=await c.repo.list_approvals(conv.id),
        references=await c.repo.list_references(conv.id),
        title=mission.spec.title, agent_type=mission.agent_type)


async def run(d: TraceData, llm=None, *, llm_eval: bool = True) -> dict:
    """Rules, then (optionally) the LLM evaluator. Returns the stored shape."""
    a = analyze(d)
    findings, evals = a["findings"], a["evaluations"]
    llm_note = None
    if llm is not None and llm_eval and d.events and not getattr(llm, "is_demo", False):
        try:
            line_turn = _turn_of_line(a["spans"])
            e2, f2 = await evaluate(llm, d, line_turn, lambda t: _turn_llm(a["spans"], t))
            evals += e2
            findings += f2
        except Exception as e:  # noqa: BLE001 - rules still stand without the evaluator
            llm_note = f"LLM evaluator unavailable: {e}"
            log.warning("llm evaluation failed for %s: %s", d.conversation["id"], e)
    from .analysis import score, summarize
    summary = summarize(d, a["spans"], findings, evals)
    summary["score"] = score(evals)
    summary["llm_eval"] = llm_note or ("done" if any(e.evaluator == "llm" for e in evals)
                                       else "off")
    return {"trace_id": d.conversation["id"], "summary": summary,
            "findings": [f.model_dump(mode="json") for f in findings],
            "evaluations": [e.model_dump(mode="json") for e in evals],
            "evaluator_version": VERSION, "analysed_at": datetime.now(UTC).isoformat(),
            "availability": a["availability"]}


async def analyse_and_store(c: Container, conv: Conversation) -> dict | None:
    await telemetry.get().drain()
    d = await load(c, conv)
    if d is None:
        return None
    out = await run(d, c.llm, llm_eval=c.settings.telemetry_llm_eval)
    try:
        await c.repo.save_analysis(conv.id, out)
    except Exception as e:  # noqa: BLE001 - e.g. the migration hasn't run yet
        log.warning("analysis not stored for %s: %s", conv.id, e)
    return out


def view(d: TraceData, stored: dict, reviews: list[dict]) -> dict:
    """Everything the debugger shows for one conversation."""
    a = analyze(d)  # spans incl. derived ones; cheap
    speech = []
    for e in d.events:
        speech.append({"id": e.id, "kind": e.kind.value, "speaker": e.speaker.value,
                       "name": e.meta.get("speaker_name"), "text": e.text,
                       "en": e.meta.get("en"), "language": e.language,
                       "ts": e.ts.timestamp() * 1000, "interrupted": bool(e.meta.get("interrupted")),
                       "rehearsal": bool(e.meta.get("rehearsal"))})
    spans = [s.model_dump(mode="json") for s in a["spans"]]
    turns: dict[str, dict] = {}
    for s in a["spans"]:
        if s.turn_id:
            t = turns.setdefault(s.turn_id, {"id": s.turn_id, "start": s.start,
                                             "end": s.end or s.start})
            t["start"] = min(t["start"], s.start)
            t["end"] = max(t["end"], s.end or s.start)
    return {"summary": stored["summary"], "findings": stored["findings"],
            "evaluations": stored["evaluations"], "reviews": reviews,
            "references": d.references, "availability": stored.get("availability")
            or a["availability"], "spans": spans, "transcript": speech,
            "turns": sorted(turns.values(), key=lambda t: t["start"]),
            "objective": d.spec.objective, "title": d.spec.title,
            "targets": [q.model_dump(mode="json") for q in d.spec.targets],
            "limits": [q.model_dump(mode="json") for q in d.spec.hard_limits],
            "report": d.report.model_dump(mode="json") if d.report else None,
            "evaluator_version": stored.get("evaluator_version"),
            "score_rule": SCORE_RULE}


# ---- aggregates ---------------------------------------------------------------------------
def overview(rows: list[dict]) -> dict:
    """Totals across analysed conversations. Each metric reports how many conversations had
    the data it needs, so missing telemetry never silently drags an average."""
    sums = [r["summary"] for r in rows]
    n = len(sums)
    known = [s for s in sums if s["outcome"] != "unknown"]
    ok = [s for s in known if s["outcome"] == "achieved"]
    lat_avg = [s["response_ms"]["avg"] for s in sums if s["response_ms"]["avg"] is not None]
    lat_p95 = [s["response_ms"]["p95"] for s in sums if s["response_ms"]["p95"] is not None]
    costs = [s["cost_usd"] for s in sums if s["cost_usd"] is not None]
    durs = [s["duration_s"] for s in sums if s["duration_s"] is not None]
    lines = sum(s["interruptions"]["lines"] for s in sums)
    cut = sum(s["interruptions"]["cut_off"] for s in sums)

    def stage(k: str) -> dict:
        xs = [s["stage_ms"][k]["avg"] for s in sums if s["stage_ms"][k]["avg"] is not None]
        return {"avg": round(sum(xs) / len(xs)) if xs else None, "n": len(xs)}

    by_stage: dict[str, int] = {}
    by_day: dict[str, dict] = {}
    for r in rows:
        s = r["summary"]
        for f in r.get("findings") or []:
            if f["kind"] != "symptom" and f["severity"] in ("failure", "critical"):
                by_stage[f["stage"]] = by_stage.get(f["stage"], 0) + 1
        day = (s.get("started_at") or "")[:10]
        if day:
            d = by_day.setdefault(day, {"day": day, "conversations": 0, "achieved": 0,
                                        "known": 0, "latency": []})
            d["conversations"] += 1
            if s["outcome"] != "unknown":
                d["known"] += 1
                d["achieved"] += s["outcome"] == "achieved"
            if s["response_ms"]["avg"] is not None:
                d["latency"].append(s["response_ms"]["avg"])
    trend = []
    for d in sorted(by_day.values(), key=lambda x: x["day"]):
        trend.append({"day": d["day"], "conversations": d["conversations"],
                      "completion": d["achieved"] / d["known"] if d["known"] else None,
                      "latency": round(sum(d["latency"]) / len(d["latency"]))
                      if d["latency"] else None})
    return {
        "conversations": n,
        "successful": len(ok), "failed": len(known) - len(ok), "unknown": n - len(known),
        "completion_rate": len(ok) / len(known) if known else None,
        "response_ms": {"avg": round(sum(lat_avg) / len(lat_avg)) if lat_avg else None,
                        "p95": round(_pct(lat_p95, 95)) if lat_p95 else None,
                        "n": len(lat_avg)},
        "stage_ms": {k: stage(k) for k in ("stt", "llm", "tts")},
        "duration_s": {"avg": round(sum(durs) / len(durs), 1) if durs else None, "n": len(durs)},
        "interruption_rate": {"value": cut / lines if lines else None, "lines": lines},
        "cost_usd": {"per_conversation": sum(costs) / len(costs) if costs else None,
                     "per_success": (sum(costs) / len(ok)) if costs and ok else None,
                     "n": len(costs)},
        "failures_by_stage": dict(sorted(by_stage.items(), key=lambda kv: -kv[1])),
        "trend": trend,
    }


def failures(rows: list[dict]) -> dict:
    """Recurring problems across conversations, ranked by how often and how badly they hurt."""
    groups: dict[str, dict] = {}
    for r in rows:
        s = r["summary"]
        failed = s["outcome"] in ("not_achieved", "partial")
        for f in r.get("findings") or []:
            if f["kind"] == "symptom":
                continue
            g = groups.setdefault(f["category"], {
                "category": f["category"], "stage": f["stage"], "count": 0,
                "conversations": [], "failed_outcomes": 0, "severity": f["severity"],
                "languages": {}, "models": {}, "prompts": {}, "example": f["title"],
                "recommendation": f.get("recommendation")})
            if f.get("rule") == "llm-evaluator" and g["example"] == f["title"] and f["evidence"]:
                g["example"] = f["evidence"][0][:160]
            g["count"] += 1
            if s["conversation_id"] not in g["conversations"]:
                g["conversations"].append(s["conversation_id"])
                g["failed_outcomes"] += failed
                for k, v in (("languages", s.get("language")), ("models", s.get("model")),
                             ("prompts", s.get("prompt_version"))):
                    if v:
                        g[k][v] = g[k].get(v, 0) + 1
            rank = {"info": 0, "warning": 1, "failure": 2, "critical": 3}
            if rank[f["severity"]] > rank[g["severity"]]:
                g["severity"] = f["severity"]
    rank = {"info": 0, "warning": 1, "failure": 2, "critical": 3}
    out = sorted(groups.values(), key=lambda g: (-g["failed_outcomes"], -rank[g["severity"]],
                                                 -g["count"]))
    return {"total": len(rows), "groups": out}


def row(r: dict) -> dict:
    s = r["summary"]
    return {k: s.get(k) for k in ("conversation_id", "title", "agent_type", "objective", "mode",
                                  "started_at", "duration_s", "language", "model", "outcome",
                                  "score", "primary_failure", "primary_stage", "cost_usd",
                                  "prompt_version", "telemetry", "synthetic")} | {
        "response_ms": s["response_ms"]["avg"], "response_p95": s["response_ms"]["p95"],
        "findings": s["findings"]}

