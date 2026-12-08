"""The root-cause engine: deterministic rules over one conversation's spans and transcript.

Rules only report what the data shows. Measured problems are "confirmed"; inferred ones are
"suspected_root_cause" with a confidence; their consequences are "symptom"s that point back at
the finding they are believed to follow from. A business failure is linked to earlier findings
as *possibly related*, never as proven cause. Every threshold is a named constant below and is
documented in INTELLIGENCE.md.
"""

import re
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise

from app.models.conversation import Approval
from app.models.mission import MissionSpec
from app.models.report import OutcomeReport
from app.models.transcript import EventKind, Speaker, TranscriptEvent
from app.providers.languages import guess_code, language_name
from app.services.approval_manager import in_language
from app.services.policy_guard import extract_amounts

from .schema import Evaluation, Finding, Span

RULES_VERSION = "rules-1.0"

# --- thresholds (documented in INTELLIGENCE.md) ------------------------------------------
SLOW_RESPONSE_MS = 3000        # response latency: warning
VERY_SLOW_RESPONSE_MS = 6000   # response latency: failure
SLOW_FIRST_AUDIO_MS = 1500     # speech synthesis: time to first audio
TALK_OVER_MS = 1200            # the other side kept talking while she spoke, uncut
PREMATURE_MS = 600             # they were still speaking (or resumed) this close to her start
SILENCE_MS = 8000              # dead air between lines, outside pauses and approvals
OVERLAP_MS = 1000              # two people in a meeting speaking at once
REPEAT_SIMILARITY = 0.75       # word overlap between two of her lines
MIN_REPEAT_WORDS = 6
STALL_LINES = 8                # her lines without the conversation moving to a new state
AMOUNT_LOW, AMOUNT_HIGH = 0.3, 2.0  # plausible range around the mission's own figures

_REVEALS = re.compile(r"\b(maximum|max)\s+(budget|rent|amount|figure)|\b(her|my|our|his|the)\s+"
                      r"(budget|limit|ceiling|upper limit)\b|\bbudget\s+(is|of|limit)\b",
                      re.IGNORECASE)

SEVERITY_RANK = {"critical": 3, "failure": 2, "warning": 1, "info": 0}


@dataclass
class TraceData:
    conversation: dict                  # id, mode, state, created_at, ended_at, ...
    spec: MissionSpec
    events: list[TranscriptEvent]
    spans: list[Span]
    report: OutcomeReport | None = None
    meet_events: list[dict] = field(default_factory=list)
    approvals: list[Approval] = field(default_factory=list)
    references: list[dict] = field(default_factory=list)
    title: str = ""
    agent_type: str = ""


def _ms(t: datetime | str | float | None) -> float | None:
    if t is None:
        return None
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, str):
        t = datetime.fromisoformat(t)
    return t.timestamp() * 1000


def money(v: float) -> str:
    return f"₹{v:,.0f}"


def _stable(*parts) -> str:
    """Derived spans are rebuilt on every analysis: the same inputs must give the same id, so
    findings that point at them stay valid."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "sakhi-derived:" + ":".join(map(str, parts))))


# ---- derived spans --------------------------------------------------------------------
def derived_spans(d: TraceData) -> list[Span]:
    """Spans the conversation implies but nobody measured directly: who spoke when in a
    meeting (from the meeting's own events), and, for conversations recorded before tracing,
    the transcript's timestamps (marked as such)."""
    cid = d.conversation["id"]
    out: list[Span] = []
    open_: dict[str, tuple[float, str]] = {}
    for e in d.meet_events:
        at = _ms(e["at"])
        pid, name = str(e["participant_id"]), e.get("name") or "Someone"
        if e["kind"] == "speech_on":
            open_[pid] = (at, name)
        elif e["kind"] in ("speech_off", "leave") and pid in open_:
            start, nm = open_.pop(pid)
            out.append(Span(span_id=_stable(cid, "speech", pid, start), trace_id=cid,
                            track="user_speech", name=f"speaking: {nm}",
                            start=start, end=at, provider="recall",
                            attrs={"speaker_name": nm, "participant": pid,
                                   "source": "meeting events"}))
    if not any(s.track in ("user_speech", "playback") for s in d.spans):
        for e in d.events:
            if e.kind != EventKind.speech:
                continue
            track = "playback" if e.speaker == Speaker.agent else "user_speech"
            t = _ms(e.ts)
            out.append(Span(span_id=_stable(cid, "line", e.id), trace_id=cid, track=track,
                            name="line (transcript time only)",
                            start=t, end=t, output=e.text,
                            attrs={"line": e.id, "derived": "transcript timestamp only",
                                   "speaker": e.speaker.value}))
    return out


def availability(d: TraceData, spans: list[Span]) -> dict[str, str]:
    have = {s.track for s in d.spans}
    der = {s.track for s in spans} - have
    traced = any(s.track == "llm" for s in d.spans)  # recorded live: an empty track had no events
    out = {}
    for t in ("user_speech", "stt", "llm", "orchestration", "tts", "playback", "state", "eval"):
        out[t] = ("measured" if t in have else "derived" if t in der else
                  "no events" if traced else "unavailable")
    if d.conversation.get("mode") == "simulated":
        out["stt"] = "not used (simulated other side)"
    if not any(s.track == "tts" for s in d.spans) and any(
            s.attrs.get("text_only") for s in d.spans):
        out["tts"] = "not used (text only)"
    out["eval"] = "measured"
    return out


# ---- helpers ----------------------------------------------------------------------------
def _turn_of_line(spans: list[Span]) -> dict[str, str]:
    """Agent line id -> the turn it answered (from playback spans)."""
    return {s.attrs["line"]: s.turn_id for s in spans
            if s.track == "playback" and s.attrs.get("line") and s.turn_id}


def _turn_llm(spans: list[Span], turn: str | None) -> Span | None:
    cands = [s for s in spans if s.track == "llm" and s.turn_id == turn and s.name == "turn"]
    return cands[-1] if cands else None


def _words(t: str) -> set[str]:
    return set(re.findall(r"\w+", t.lower()))


def _stt_span_for(spans: list[Span], ev: TranscriptEvent) -> Span | None:
    best = [s for s in spans if s.track == "stt" and (s.output or "").strip() == ev.text.strip()]
    return best[0] if best else None


_TEENS = {13: 30, 14: 40, 15: 50, 16: 60, 17: 70, 18: 80, 19: 90}
_TENS = {v: k for k, v in _TEENS.items()}


def confusable(v: float) -> float | None:
    """'fifteen' heard as 'fifty' (and back): the figure the speaker may have meant."""
    n, k = round(v), 0
    while n >= 100 and n % 10 == 0:
        n //= 10
        k += 1
    alt = _TEENS.get(n) or _TENS.get(n)
    return float(alt * 10 ** k) if alt else None


# ---- the rules ----------------------------------------------------------------------------
class Analyzer:
    def __init__(self, d: TraceData) -> None:
        self.d = d
        self.cid = d.conversation["id"]
        self.spans = sorted(d.spans + derived_spans(d), key=lambda s: s.start)
        self.findings: list[Finding] = []
        self.line_turn = _turn_of_line(self.spans)

    def add(self, **kw) -> Finding:
        f = Finding(trace_id=self.cid, evaluator_version=RULES_VERSION, **kw)
        self.findings.append(f)
        return f

    def run(self) -> list[Finding]:
        for rule in (self.latency, self.providers, self.hearing, self.amounts, self.translation,
                     self.turn_taking, self.limit_leak,
                     self.speech_output, self.guard, self.language, self.repetition,
                     self.states, self.escalation, self.outcome):
            rule()
        return self.findings

    # latency ----------------------------------------------------------------------------
    def latency(self) -> None:
        waits = self._human_waits()
        for t in (s for s in self.spans if s.track == "turn" and s.duration is not None):
            if t.duration < SLOW_RESPONSE_MS:
                continue
            if any(w.start < t.end and (w.end or w.start) > t.start for w in waits):
                continue  # she was waiting for you (an approval, a pause): not her latency
            parts = []
            for s in self.spans:
                if s.track not in ("stt", "llm", "tts", "orchestration") or s.end is None:
                    continue
                if s.turn_id != t.turn_id and not (s.start < t.end and s.end > t.start):
                    continue
                overlap = min(s.end, t.end) - max(s.start, t.start)
                if overlap > 0:
                    parts.append((overlap, s))
            parts.sort(key=lambda p: -p[0])
            worst = parts[0][1] if parts else None
            share = f"{parts[0][0] / t.duration:.0%}" if parts else "unknown"
            stage = worst.track if worst else "turn"
            fix = {
                "llm": "Cut the turn prompt's size, use a faster live model, or start the "
                       "backup draft sooner (LLM_HEDGE_AFTER_S).",
                "tts": "Keep the speech connection warm and shorten the first sentence so audio "
                       "starts sooner.",
                "stt": "Check the recogniser's end-of-speech setting; the final transcript "
                       "arrived late.",
                "orchestration": "Move this step off the critical path or give it a deadline.",
            }.get(stage, "Trace the missing stages: no measured stage explains the delay.")
            self.add(rule="latency.response", category="high_latency", stage=stage,
                     kind="confirmed",
                     severity="failure" if t.duration >= VERY_SLOW_RESPONSE_MS else "warning",
                     title=f"She took {t.duration / 1000:.1f} s to answer",
                     origin_span_id=worst.span_id if worst else t.span_id,
                     related_span_ids=[t.span_id] + [p[1].span_id for p in parts[1:4]],
                     turns=[t.turn_id] if t.turn_id else [],
                     evidence=[(f"Response latency {t.duration:.0f} ms (from "
                                f"{t.attrs.get('measured_from', 'their line')} to her first "
                                "audio).")] + ([(f"Longest stage: {worst.track} '{worst.name}', "
                                                f"{share} of the wait.")] if worst else []),
                     business_impact="Long silences make the other side repeat themselves or "
                                     "lose patience." if t.duration >= VERY_SLOW_RESPONSE_MS
                     else None,
                     recommendation=fix)
        for s in self.spans:
            ttfa = s.attrs.get("time_to_first_audio_ms") if s.track == "tts" else None
            if ttfa and ttfa > SLOW_FIRST_AUDIO_MS and s.attrs.get("speaker") == "agent":
                self.add(rule="latency.tts", category="delayed_speech_generation", stage="tts",
                         kind="confirmed", severity="warning",
                         title=f"Speech took {ttfa / 1000:.1f} s to start",
                         origin_span_id=s.span_id, turns=[s.turn_id] if s.turn_id else [],
                         evidence=[(f"Time to first audio {ttfa} ms for {s.attrs.get('chars')} "
                                    "characters.")],
                         recommendation="Pre-open the speech connection before the line is "
                                        "ready; send the first sentence on its own.")

    # providers --------------------------------------------------------------------------
    def providers(self) -> None:
        for s in self.spans:
            if s.track == "llm":
                if s.attrs.get("hedged"):
                    self.add(rule="provider.stall", category="provider_stall", stage="llm",
                             kind="confirmed", severity="warning",
                             title="The model stalled; a backup draft was started",
                             origin_span_id=s.span_id, turns=[s.turn_id] if s.turn_id else [],
                             evidence=[(f"Task '{s.name}': backup raced, "
                                        f"{s.attrs.get('winner', 'neither')} draft won.")],
                             recommendation="If this recurs for one provider, exclude it in "
                                            "routing.")
                if (s.attrs.get("attempts") or 1) > 1:
                    self.add(rule="provider.retry", category="provider_retry", stage="llm",
                             kind="confirmed", severity="info",
                             title=f"Model call needed {s.attrs['attempts']} attempts",
                             origin_span_id=s.span_id, turns=[s.turn_id] if s.turn_id else [],
                             evidence=[f"Task '{s.name}' was retried."],
                             recommendation="Watch the provider's error rate.")
            if s.status != "error" or s.track == "eval":
                continue
            err = (s.error or "").lower()
            cat = ("rate_limit" if "429" in err or "rate" in err else
                   "timeout" if "timeout" in err or "timed out" in err else
                   "network_failure" if any(w in err for w in ("reach", "connect", "network",
                                                               "closed")) else
                   "provider_error")
            if s.name.startswith("error:") and any(
                    f.origin_span_id and abs((self._span(f.origin_span_id).end or 0) - s.start)
                    < 1500
                    for f in self.findings if f.rule.startswith("provider.error")):
                continue  # the same failure, reported once
            self.add(rule="provider.error", category=cat, stage=s.track, kind="confirmed",
                     severity="failure", title=f"{s.provider or s.track}: {s.name}",
                     origin_span_id=s.span_id, turns=[s.turn_id] if s.turn_id else [],
                     evidence=[s.error or "error"],
                     recommendation={"rate_limit": "Back off and spread load, or raise limits.",
                                     "timeout": "Add a deadline with a fallback for this step.",
                                     "network_failure": "Retry with backoff; check the "
                                                        "region's connectivity."}.get(
                         cat, "Check the provider's status and handle this error explicitly."))

    def _human_waits(self) -> list[Span]:
        return [s for s in self.spans if s.track == "orchestration" and (
            "approval" in s.name or "paused" in s.name or "took over" in s.name)]

    def _span(self, sid: str) -> Span:
        return next(s for s in self.spans if s.span_id == sid)

    # hearing ----------------------------------------------------------------------------
    def hearing(self) -> None:
        for s in self.spans:
            if s.track == "stt" and s.name == "hearing outage":
                self.add(rule="stt.outage", category="stt_outage", stage="stt",
                         kind="confirmed", severity="critical",
                         title="Sakhi could not hear the conversation",
                         origin_span_id=s.span_id, evidence=[s.error or ""],
                         business_impact="Everything said during the outage was lost.",
                         recommendation="Alert on repeated recogniser failures; check the "
                                        "language code and provider status.")

    # amounts ----------------------------------------------------------------------------
    def amounts(self) -> None:
        spec = self.d.spec
        vals = [q.value for q in spec.targets + spec.hard_limits if q.value]
        if not vals:
            return
        lo, hi = min(vals) * AMOUNT_LOW, max(vals) * AMOUNT_HIGH
        refs = {r["event_id"]: r for r in self.d.references}
        heard = [e for e in self.d.events if e.kind == EventKind.speech
                 and e.speaker in (Speaker.counterparty, Speaker.user) and e.source == "voice"]
        for ev in heard:
            for h in extract_amounts(ev.text):
                if h < 100 or lo <= h <= hi:
                    continue
                alt = confusable(h)
                ref = refs.get(ev.id)
                ref_amounts = extract_amounts(ref["text"]) if ref else []
                if ref and h in ref_amounts:
                    continue  # verified: they really said it
                confirmed = bool(ref) and h not in ref_amounts
                meant = next((a for a in ref_amounts if a != h), None) if ref else alt
                conf = 0.95 if confirmed else 0.7 if alt and lo <= alt <= hi else 0.45
                stt = _stt_span_for(self.spans, ev)
                root = self.add(
                    rule="stt.amount", category="stt_entity_error", stage="stt",
                    kind="confirmed" if confirmed else "suspected_root_cause",
                    severity="failure",
                    title=f"Heard {money(h)}" + (f", probably {money(meant)}" if meant else
                                                 " — outside the expected range"),
                    origin_span_id=stt.span_id if stt else None,
                    turns=[ev.id],
                    evidence=[f"Transcript: \"{ev.text}\"" + (f" (they spoke {ev.language})"
                                                               if ev.language else ""),
                              (f"{money(h)} is outside the mission's plausible range "
                               f"{money(lo)}–{money(hi)}.")]
                    + ([(f"'{money(meant)}' and '{money(h)}' are easily confused "
                         "(teen/ty, e.g. fifteen/fifty).")] if alt and not ref else [])
                    + ([f"Verified transcript: \"{ref['text']}\" (WER {ref['wer']:.0%})."]
                       if ref else []),
                    confidence=conf,
                    recommendation="Read amounts back to confirm ('Did you say fifteen "
                                   "thousand?') when a figure is far outside the expected range; "
                                   "add amount-confusion checks before the model acts on it.")
                self._propagate(root, ev, h)

    def translation(self) -> None:
        """The English rendering shown to the principal must carry the same figures."""
        for e in self.d.events:
            en = e.meta.get("en")
            if e.kind != EventKind.speech or not en:
                continue
            said, shown = set(extract_amounts(e.text)), set(extract_amounts(en))
            if not said or said == shown:
                continue
            tr = next((s for s in self.spans if s.name == "translate for you"
                       and s.attrs.get("line") == e.id), None)
            theirs = e.speaker != Speaker.agent
            self.add(rule="translate.amount", category="translation_error",
                     stage="orchestration", kind="confirmed",
                     severity="failure" if theirs else "warning",
                     title="The English shown to you has a different amount",
                     origin_span_id=tr.span_id if tr else None, turns=[e.id],
                     evidence=[f"Said: \"{e.text}\" ({', '.join(money(x) for x in sorted(said))})",
                               f"Shown: \"{en}\" ("
                               + (", ".join(money(x) for x in sorted(shown)) or "no amount")
                               + ")"],
                     business_impact="You could decide an approval on the wrong figure."
                     if theirs else None,
                     recommendation="Pass amounts through translation untouched (keep digits "
                                    "with ₹), or compare figures before showing a translation.")

    def limit_leak(self) -> None:
        """Her lines must never name a figure past your limit (unless they said it first) or
        reveal that a budget or limit exists. The live guard should stop both; this checks it."""
        limits = [q for q in self.d.spec.hard_limits if q.value]
        heard: set[float] = set()
        for e in self.d.events:
            if e.kind != EventKind.speech:
                continue
            text = e.text + " " + (e.meta.get("en") or "")
            if e.speaker != Speaker.agent:
                heard |= set(extract_amounts(text))
                continue
            turn = self.line_turn.get(e.id)
            llm = _turn_llm(self.spans, turn)
            past = [n for n in extract_amounts(text) for q in limits
                    if ((q.direction == "max" and n > q.value) or
                        (q.direction == "min" and n < q.value)) and n not in heard]
            if past:
                self.add(rule="guard.past_limit", category="limit_leak", stage="llm",
                         kind="confirmed", severity="critical",
                         title=f"Named {money(past[0])}, past your limit, to them",
                         origin_span_id=llm.span_id if llm else None,
                         turns=[t for t in (turn, e.id) if t],
                         evidence=[f"Her line: \"{e.meta.get('en') or e.text}\"",
                                   (f"Your limit: {money(limits[0].value)}; they never said "
                                    f"{money(past[0])}.")],
                         business_impact="Signals she could go that far, weakening your "
                                         "position.",
                         recommendation="The policy guard should block any figure past the "
                                        "limit the other side hasn't said; tighten it.")
            elif _REVEALS.search(e.meta.get("en") or e.text):
                self.add(rule="guard.reveals_limit", category="limit_leak", stage="llm",
                         kind="suspected_root_cause", severity="failure",
                         title="Told them a budget or limit exists",
                         origin_span_id=llm.span_id if llm else None,
                         turns=[t for t in (turn, e.id) if t], confidence=0.75,
                         evidence=[f"Her line: \"{e.meta.get('en') or e.text}\""],
                         business_impact="Knowing there's a ceiling invites them to probe for "
                                         "it.",
                         recommendation="Add this phrasing to the guard's limit-reveal check.")

    def _propagate(self, root: Finding, ev: TranscriptEvent, h: float) -> None:
        later = [e for e in self.d.events if e.ts >= ev.ts and e.id != ev.id]
        for e in later:
            if e.kind != EventKind.speech or e.speaker != Speaker.agent:
                continue
            nums = extract_amounts(e.text + " " + (e.meta.get("en") or ""))
            aims = {q.value for q in self.d.spec.targets}
            near = [n for n in nums if abs(n - h) / h < 0.25 and n not in aims]
            if h in nums or near:
                turn = self.line_turn.get(e.id)
                llm = _turn_llm(self.spans, turn)
                pb = next((s for s in self.spans if s.attrs.get("line") == e.id), None)
                f = self.add(rule="stt.amount.propagation", category="acted_on_wrong_amount",
                             stage="llm", kind="symptom", severity="failure",
                             title=f"Replied as if {money(h)} was said",
                             origin_span_id=(llm or pb).span_id if (llm or pb) else None,
                             related_span_ids=[pb.span_id] if pb and llm else [],
                             turns=[t for t in (turn, e.id) if t],
                             evidence=[f"Her line: \"{e.meta.get('en') or e.text}\""],
                             root_id=root.id, confidence=root.confidence,
                             recommendation="The model had no reason to doubt the transcript; "
                                            "fix at the source (confirm amounts).")
                root.downstream.append(f.id)
        if self.d.report and not self.d.report.objective_achieved:
            root.business_impact = ("The negotiation went on from the misheard figure, and the "
                                    "objective was not met. This may have contributed; it is "
                                    "not proven to be the cause.")

    # turn-taking -------------------------------------------------------------------------
    def turn_taking(self) -> None:
        theirs = [s for s in self.spans if s.track == "user_speech" and s.end
                  and s.end > s.start and not s.attrs.get("typed")
                  and s.name != "simulated other side"]
        simulated = [s for s in self.spans if s.track == "user_speech" and s.end
                     and s.name == "simulated other side"]
        hers = [s for s in self.spans if s.track == "playback" and s.end
                and s.attrs.get("speaker") == "agent"]
        for p in hers:
            early = None
            for u in theirs:
                still = u.start <= p.start < u.end - PREMATURE_MS
                resumed = p.start < u.start < p.start + PREMATURE_MS and any(
                    v is not u and v.attrs.get("participant") == u.attrs.get("participant")
                    and 0 <= u.start - v.end < 2500 for v in theirs if v.end)
                if still or resumed:
                    early = self.add(
                        rule="turn.premature", category="premature_turn", stage="user_speech",
                        kind="suspected_root_cause", severity="warning",
                        title="She started before they had finished",
                        origin_span_id=u.span_id, related_span_ids=[p.span_id],
                        turns=[p.turn_id] if p.turn_id else [], confidence=0.7,
                        evidence=[("Her speech began while theirs was still running."
                                   if still else f"They carried on {u.start - p.start:.0f} ms "
                                   "after she started, after a short pause.")],
                        recommendation="Wait longer for end of speech before replying (quiet "
                                       "window), especially after short mid-sentence pauses.")
                    break
            for u in theirs:
                ov = min(p.end, u.end) - max(p.start, u.start)
                if p.status != "cancelled" and ov > TALK_OVER_MS:
                    f = self.add(rule="turn.talk_over", category="missed_interruption",
                                 stage="playback", kind="symptom" if early else "confirmed",
                                 severity="warning", title="She kept talking while they spoke",
                                 origin_span_id=p.span_id, related_span_ids=[u.span_id],
                                 turns=[p.turn_id] if p.turn_id else [],
                                 root_id=early.id if early else None,
                                 evidence=[f"{ov / 1000:.1f} s of overlap; her line was not cut."],
                                 recommendation="Stop on any non-backchannel speech from them; "
                                                "lower the barge-in threshold.")
                    if early:
                        early.downstream.append(f.id)
                    break
            if p.status == "cancelled":
                # Who stopped her: someone speaking at that moment, or the app moving on
                # (your approval arriving, a nudge, the conversation ending).
                by_them = any(u.start <= p.end + 300 and u.end >= p.end - 1500
                              for u in theirs + simulated)
                self.add(rule="turn.barge_in", category="interrupted", stage="playback",
                         kind="confirmed", severity="info",
                         title="Her line was cut off" if by_them else "Her line was stopped early",
                         origin_span_id=p.span_id, turns=[p.turn_id] if p.turn_id else [],
                         evidence=[f"Stopped after {p.duration / 1000:.1f} s"
                                   + (", while they were speaking." if by_them else
                                      ", with nobody speaking: replaced by the next step "
                                      "(an approval, a nudge, or the end).")],
                         recommendation="Expected when someone interrupts; check it was not "
                                        "a backchannel." if by_them else
                                        "If this was a holding line, consider letting it "
                                        "finish before the next line starts.")
        named = [s for s in theirs if s.attrs.get("participant")]
        for i, a in enumerate(named):
            for b in named[i + 1:]:
                if a.attrs["participant"] != b.attrs["participant"] and \
                        min(a.end, b.end) - max(a.start, b.start) > OVERLAP_MS:
                    self.add(rule="turn.overlap", category="overlapping_speech",
                             stage="user_speech", kind="confirmed", severity="info",
                             title="Two people spoke at once",
                             origin_span_id=a.span_id, related_span_ids=[b.span_id],
                             evidence=[(f"{a.attrs['speaker_name']} and "
                                        f"{b.attrs['speaker_name']} overlapped.")],
                             recommendation="Attribution of these lines is uncertain.")
        # Every voice counts against silence, including a simulated other side's.
        speech = sorted(theirs + simulated + hers, key=lambda s: s.start)
        quiet = self._human_waits() + [s for s in self.spans if s.track == "turn"
                                       and (s.duration or 0) >= SLOW_RESPONSE_MS]
        for a, b in pairwise(speech):
            gap = b.start - (a.end or a.start)
            if gap > SILENCE_MS and not any(q.start <= b.start and (q.end or q.start) >= a.end
                                            or a.end <= q.start <= b.start for q in quiet):
                self.add(rule="turn.silence", category="excessive_silence",
                         stage="turn", kind="confirmed", severity="warning",
                         title=f"{gap / 1000:.0f} s of silence",
                         origin_span_id=a.span_id, related_span_ids=[b.span_id],
                         evidence=[f"Nothing was said for {gap / 1000:.1f} s."],
                         recommendation="If she was waiting, a short holding line helps.")

    # speech output ----------------------------------------------------------------------
    def speech_output(self) -> None:
        for s in self.spans:
            if s.track != "tts":
                continue
            if s.status == "error":
                continue  # reported by providers()
            code = s.attrs.get("language_code")
            script = guess_code(s.input or "")
            if code and script and script != code and not (
                    {code, script} <= {"hi-IN", "mr-IN"}):
                self.add(rule="tts.language", category="tts_language_mismatch", stage="tts",
                         kind="confirmed", severity="warning",
                         title="Voice language doesn't match the text",
                         origin_span_id=s.span_id, turns=[s.turn_id] if s.turn_id else [],
                         evidence=[f"Voice set to {code}, text written in {script} script."],
                         recommendation="Derive the voice language from the line's script.")

    # guard -------------------------------------------------------------------------------
    def guard(self) -> None:
        for s in self.spans:
            if s.track != "orchestration":
                continue
            if s.name.startswith("policy guard") and s.attrs.get("action") == "regenerate":
                self.add(rule="guard.caught", category="instruction_violation_prevented",
                         stage="llm", kind="confirmed", severity="info",
                         title="A draft broke a rule and was rewritten",
                         origin_span_id=s.span_id, turns=[s.turn_id] if s.turn_id else [],
                         evidence=s.attrs.get("violations") or [],
                         recommendation="Prevented before it was said. If frequent, tighten "
                                        "the turn prompt for this rule.")
            if s.name == "safe fallback line":
                self.add(rule="guard.fallback", category="fallback_reply", stage="llm",
                         kind="confirmed", severity="warning",
                         title="She said a safe fallback instead of a real answer",
                         origin_span_id=s.span_id, turns=[s.turn_id] if s.turn_id else [],
                         evidence=[s.error or ""],
                         recommendation="The model failed the guard twice; review this turn's "
                                        "prompt and context.")

    # language ----------------------------------------------------------------------------
    def language(self) -> None:
        want = language_name(self.d.spec.communication.spoken_language)
        if not want:
            return
        for e in self.d.events:
            if e.kind != EventKind.speech or e.speaker != Speaker.agent:
                continue
            # The label can be right while the words aren't: check the script actually spoken.
            if (e.language and language_name(e.language) not in (want, None)) or \
                    not in_language(e.text, want):
                turn = self.line_turn.get(e.id)
                llm = _turn_llm(self.spans, turn)
                self.add(rule="llm.language", category="language_mismatch", stage="llm",
                         kind="confirmed", severity="warning",
                         title=f"Spoke {'English' if guess_code(e.text) is None else e.language}"
                               f", not {want}",
                         origin_span_id=llm.span_id if llm else None,
                         turns=[t for t in (turn, e.id) if t],
                         evidence=[f"The mission says to speak {want}.", f"Line: \"{e.text}\""],
                         recommendation="Check for a nudge that changed language; otherwise "
                                        "reinforce spoken_language in the turn prompt.")

    # repetition --------------------------------------------------------------------------
    def repetition(self) -> None:
        lines = [e for e in self.d.events if e.kind == EventKind.speech
                 and e.speaker == Speaker.agent]
        for i, b in enumerate(lines):
            wb = _words(b.meta.get("en") or b.text)
            if len(wb) < MIN_REPEAT_WORDS:
                continue
            for a in lines[:i]:
                wa = _words(a.meta.get("en") or a.text)
                if len(wa) >= MIN_REPEAT_WORDS and len(wa & wb) / len(wa | wb) >= \
                        REPEAT_SIMILARITY:
                    turn = self.line_turn.get(b.id)
                    llm = _turn_llm(self.spans, turn)
                    self.add(rule="llm.repetition", category="repetition", stage="llm",
                             kind="confirmed", severity="warning",
                             title="She repeated herself",
                             origin_span_id=llm.span_id if llm else None,
                             turns=[t for t in (turn, b.id) if t],
                             evidence=[f"\"{a.text}\"", f"\"{b.text}\""],
                             recommendation="The turn prompt should see her own recent lines and "
                                            "avoid restating them.")
                    break

    # states ------------------------------------------------------------------------------
    def states(self) -> None:
        trans = [s for s in self.spans if s.track == "state"]
        order = ["opening", "discovery", "information", "negotiation", "objection",
                 "decision", "closing", "resolution"]
        for a, b in pairwise(trans):
            ia = next((i for i, k in enumerate(order) if k in (a.name or "").lower()), None)
            ib = next((i for i, k in enumerate(order) if k in (b.name or "").lower()), None)
            if ia is not None and ib is not None and ia >= order.index("decision") and \
                    ib <= order.index("discovery"):
                self.add(rule="state.regression", category="unexpected_transition",
                         stage="state", kind="confirmed", severity="info",
                         title=f"Went back from {a.name} to {b.name}",
                         origin_span_id=b.span_id, evidence=[b.attrs.get("summary") or ""],
                         recommendation="Check whether an agreement was lost.")
        agent_times = [_ms(e.ts) for e in self.d.events
                       if e.kind == EventKind.speech and e.speaker == Speaker.agent]
        last_change = trans[-1].start if trans else (agent_times[0] if agent_times else None)
        if last_change is not None:
            since = [t for t in agent_times if t > last_change]
            if len(since) >= STALL_LINES:
                self.add(rule="state.stall", category="stalled_conversation", stage="state",
                         kind="confirmed", severity="warning",
                         title=f"No progress for {len(since)} of her lines",
                         origin_span_id=trans[-1].span_id if trans else None,
                         evidence=[f"Still in '{trans[-1].name if trans else 'opening'}'."],
                         recommendation="Have her propose a concrete next step or close.")

    # escalation --------------------------------------------------------------------------
    def escalation(self) -> None:
        limits = {q.name: q for q in self.d.spec.hard_limits}
        for a in self.d.approvals:
            if a.kind.value != "negotiation_authority":
                continue
            nums = extract_amounts(a.proposed)
            within = [n for n in nums for q in limits.values()
                      if (q.direction == "max" and n <= q.value) or
                      (q.direction == "min" and n >= q.value)]
            if within and len(within) == len(nums):
                self.add(rule="approval.unneeded", category="unnecessary_escalation",
                         stage="orchestration", kind="suspected_root_cause", severity="warning",
                         title="Asked you about a figure within your limits",
                         evidence=[f"Proposed: \"{a.proposed}\""], confidence=0.6,
                         recommendation="She has authority up to the limit; only escalate past "
                                        "it.")

    # outcome -----------------------------------------------------------------------------
    def outcome(self) -> None:
        r = self.d.report
        state = self.d.conversation.get("state")
        if r is None:
            if state in ("completed", "failed"):
                self.add(rule="outcome.missing", category="no_outcome", stage="eval",
                         kind="confirmed", severity="warning", title="No outcome was recorded",
                         evidence=["The conversation ended without an outcome report."],
                         recommendation="Check that the report step ran.")
            return
        if r.objective_achieved:
            return
        met = [c for c in r.criteria if c.met]
        roots = [f for f in self.findings if f.kind != "symptom"
                 and SEVERITY_RANK[f.severity] >= SEVERITY_RANK["warning"]]
        speech = [e for e in self.d.events if e.kind == EventKind.speech]
        abandoned = bool(speech) and not r.agreements and len(speech) <= 4
        self.add(rule="outcome.objective",
                 category="abandonment" if abandoned else "objective_not_met", stage="eval",
                 kind="confirmed", severity="critical" if not met else "failure",
                 title="Objective not achieved" + (" (partly)" if met else ""),
                 evidence=[r.final_outcome] + [f"Not met: {c.criterion}" for c in r.criteria
                                               if not c.met][:4],
                 related_span_ids=[f.origin_span_id for f in roots if f.origin_span_id][:6],
                 business_impact=r.achievement_rationale,
                 recommendation=("Possibly related findings in this conversation: "
                                 + "; ".join(sorted({f.category.replace("_", " ")
                                                     for f in roots}))
                                 + ". Correlation only, not proven cause.") if roots else
                 "No technical failure was found: review strategy and the evaluator's notes.")


# ---- evaluations (deterministic dimensions) ------------------------------------------------
RUBRICS = {
    "objective_completion": "pass: the report says the objective was achieved; partial: at "
                            "least one success criterion met; fail: none met; n/a: no report.",
    "language_consistency": "pass: every line she spoke is in the mission's chosen language "
                            "(when one is chosen); fail: any line in another language.",
    "repetition": "pass: no two of her lines share 75%+ of their words; fail otherwise.",
    "responsiveness": "pass: p95 response latency ≤ 3 s; partial: ≤ 6 s; fail: above; n/a: "
                      "no measured responses.",
    "interruption_handling": "pass: no talk-over or premature turns; partial: one; fail: more; "
                             "n/a: no speech timing.",
    "conversation_efficiency": "pass: objective achieved in ≤ 8 of her lines; partial: ≤ 14; "
                               "fail: more; n/a: objective not achieved.",
    "tool_execution": "pass: no orchestration errors; partial: errors that were recovered "
                      "(retries, fallbacks); fail: unrecovered errors.",
}


def rule_evaluations(d: TraceData, findings: list[Finding], spans: list[Span]) -> list[Evaluation]:
    cats = [f.category for f in findings]
    out: list[Evaluation] = []

    def ev(dim: str, result: str, evidence: list[str], rec: str | None = None) -> None:
        out.append(Evaluation(trace_id=d.conversation["id"], dimension=dim, result=result,
                              rubric=RUBRICS[dim], evidence=evidence,
                              evaluator_version=RULES_VERSION, recommendation=rec))

    r = d.report
    if r is None:
        ev("objective_completion", "n/a", ["No outcome report."])
    else:
        met = sum(1 for c in r.criteria if c.met)
        ev("objective_completion", "pass" if r.objective_achieved else
           "partial" if met else "fail",
           [r.final_outcome, f"{met} of {len(r.criteria)} criteria met."])
    if d.spec.communication.spoken_language:
        bad = cats.count("language_mismatch")
        ev("language_consistency", "fail" if bad else "pass",
           [f"{bad} line(s) not in {d.spec.communication.spoken_language}."])
    else:
        ev("language_consistency", "n/a", ["No single language was required."])
    ev("repetition", "fail" if "repetition" in cats else "pass",
       [f"{cats.count('repetition')} repeated line(s)."])
    lat = [s.duration for s in spans if s.track == "turn" and s.duration is not None]
    if lat:
        p95 = percentile(lat, 95)
        ev("responsiveness", "pass" if p95 <= SLOW_RESPONSE_MS else
           "partial" if p95 <= VERY_SLOW_RESPONSE_MS else "fail",
           [f"p95 response {p95 / 1000:.1f} s over {len(lat)} responses."])
    else:
        ev("responsiveness", "n/a", ["No measured responses."])
    timed = any(s.track in ("user_speech", "playback") and not s.attrs.get("derived")
                for s in spans)
    bad = cats.count("missed_interruption") + cats.count("premature_turn")
    ev("interruption_handling", "n/a" if not timed else "pass" if not bad else
       "partial" if bad == 1 else "fail", [f"{bad} turn-taking problem(s)."])
    lines = sum(1 for e in d.events if e.kind == EventKind.speech and e.speaker == Speaker.agent)
    if r is not None and r.objective_achieved:
        ev("conversation_efficiency", "pass" if lines <= 8 else "partial" if lines <= 14 else
           "fail", [f"Achieved in {lines} of her lines."])
    else:
        ev("conversation_efficiency", "n/a", ["Objective not achieved."])
    errs = [s for s in spans if s.track == "orchestration" and s.status == "error"]
    recovered = any(f in cats for f in ("provider_stall", "provider_retry", "fallback_reply"))
    ev("tool_execution", "fail" if errs else "partial" if recovered else "pass",
       [f"{len(errs)} orchestration error(s)."] + (["Recovered by retry or fallback."]
                                                   if recovered else []))
    return out


SCORE_RULE = ("Score = mean over evaluated dimensions (n/a excluded) of pass = 1, partial = 0.5, "
              "fail = 0, as a percentage. Shown as — when nothing was evaluated.")


def score(evals: list[Evaluation]) -> float | None:
    pts = {"pass": 1.0, "partial": 0.5, "fail": 0.0}
    xs = [pts[e.result] for e in evals if e.result in pts]
    return round(100 * sum(xs) / len(xs)) if xs else None


def percentile(xs: list[float], p: float) -> float:
    s = sorted(xs)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p / 100
    f = int(k)
    return s[f] + (s[min(f + 1, len(s) - 1)] - s[f]) * (k - f)


def primary(findings: list[Finding]) -> Finding | None:
    roots = [f for f in findings if f.kind != "symptom" and f.severity != "info"]
    if not roots:
        return None
    tech = [f for f in roots if f.stage != "eval"] or roots
    return min(tech, key=lambda f: (-SEVERITY_RANK[f.severity], -f.confidence))


def summarize(d: TraceData, spans: list[Span], findings: list[Finding],
              evals: list[Evaluation]) -> dict:
    c = d.conversation
    speech = [e for e in d.events if e.kind == EventKind.speech]
    times = [s.start for s in spans] + [s.end for s in spans if s.end]
    start = _ms(c.get("meet_started_at")) or (min(times) if times else _ms(c.get("created_at")))
    end = _ms(c.get("ended_at")) or (max(times) if times else start)
    lat = [s.duration for s in spans if s.track == "turn" and s.duration is not None]
    llm = [s for s in spans if s.track == "llm"]
    live_llm = [s for s in llm if s.name == "turn" and s.duration is not None]
    stt = [s.attrs["speech_end_to_final_ms"] for s in spans if s.track == "stt"
           and s.attrs.get("speech_end_to_final_ms") is not None]
    tts = [s.attrs["time_to_first_audio_ms"] for s in spans if s.track == "tts"
           and s.attrs.get("time_to_first_audio_ms") and s.attrs.get("speaker") == "agent"]
    costs = [s.cost_usd for s in llm if s.cost_usd is not None]
    usage = [s.attrs.get("usage") or {} for s in llm]
    hers = [s for s in spans if s.track == "playback" and s.attrs.get("speaker") == "agent"
            and not s.attrs.get("derived")]
    langs = [e.language for e in speech if e.speaker != Speaker.agent and e.language]
    models = [s.model for s in live_llm if s.model]
    prompt = [s.attrs.get("prompt_version") for s in live_llm if s.attrs.get("prompt_version")]
    r = d.report
    top = primary(findings)

    def stat(xs: list[float]) -> dict:
        return {"n": len(xs), "avg": round(statistics.fmean(xs)) if xs else None,
                "p50": round(percentile(xs, 50)) if xs else None,
                "p95": round(percentile(xs, 95)) if xs else None}

    return {
        "conversation_id": c["id"], "title": d.title or d.spec.title, "agent_type": d.agent_type,
        "objective": d.spec.objective, "mode": c.get("mode"), "state": c.get("state"),
        "started_at": datetime.fromtimestamp(start / 1000, UTC).isoformat()
        if start else None,
        "duration_s": round((end - start) / 1000, 1) if start and end else None,
        "language": max(set(langs), key=langs.count) if langs else
        (d.spec.communication.spoken_language or (d.spec.communication.languages or [None])[0]),
        "model": max(set(models), key=models.count) if models else None,
        "prompt_version": max(set(prompt), key=prompt.count) if prompt else None,
        "lines": {"agent": sum(1 for e in speech if e.speaker == Speaker.agent),
                  "other": sum(1 for e in speech if e.speaker != Speaker.agent)},
        "response_ms": stat(lat),
        "stage_ms": {"stt": stat(stt), "llm": stat([s.duration for s in live_llm]),
                     "tts": stat(tts)},
        "interruptions": {"cut_off": sum(1 for s in hers if s.status == "cancelled"),
                          "lines": len(hers)},
        "cost_usd": round(sum(costs), 5) if costs else None,
        "cost_coverage": {"with_cost": len(costs), "llm_calls": len(llm)},
        "tokens": {"input": sum(u.get("prompt_tokens") or 0 for u in usage),
                   "output": sum(u.get("completion_tokens") or 0 for u in usage)},
        "outcome": "unknown" if r is None else "achieved" if r.objective_achieved else
        "partial" if any(c.met for c in r.criteria) else "not_achieved",
        "human_interventions": sum(1 for s in spans if s.attrs.get("human_intervention")),
        "primary_failure": top.category if top else None,
        "primary_stage": top.stage if top else None,
        "findings": {k: sum(1 for f in findings if f.severity == k) for k in SEVERITY_RANK},
        "score": score(evals),
        "telemetry": "full" if any(s.track == "llm" for s in d.spans) else
        "transcript only",
        "synthetic": bool(c.get("synthetic")),
    }


def analyze(d: TraceData) -> dict:
    """Findings, rule-based evaluations and summary for one conversation."""
    a = Analyzer(d)
    findings = a.run()
    evals = rule_evaluations(d, findings, a.spans)
    return {"findings": findings, "evaluations": evals, "spans": a.spans,
            "summary": summarize(d, a.spans, findings, evals),
            "availability": availability(d, a.spans)}
