"""Build the public Sakhi Intelligence demo: seven SYNTHETIC conversations.

    uv run python scripts/build_intel_demo.py            # rules + real LLM evaluator
    uv run python scripts/build_intel_demo.py --no-llm   # rules only

Every conversation, name, number and timing here is made up. They are built in the same span
format the live recorder writes, then diagnosed by the real analysis engine (and the real LLM
evaluator), so the findings in the demo are genuine engine output on made-up data. Writes
frontend/public/intel-demo/*.json. Nothing here reads or writes a database.
"""

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings
from app.models.conversation import Approval, ApprovalStatus
from app.models.mission import (
    ApprovalKind,
    ApprovalRequirement,
    Communication,
    Counterparty,
    MissionSpec,
    Quantity,
)
from app.models.report import CriterionResult, OutcomeReport, TargetComparison
from app.models.transcript import EventKind, Speaker, TranscriptEvent
from app.providers.llm.openrouter import OpenRouterProvider
from app.telemetry import service
from app.telemetry.analysis import TraceData
from app.telemetry.schema import Span
from app.telemetry.textmetrics import cer, wer

OUT = Path(__file__).resolve().parents[2] / "frontend" / "public" / "intel-demo"
MODEL = "anthropic/claude-sonnet-5.5"
TTS_MODEL, STT_MODEL = "bulbul:v3", "saaras:v3-realtime"
NOW = datetime.now(UTC).replace(microsecond=0)


def rent_spec(target: float, limit: float, *, current: float, lang: str | None = None,
              title: str = "Rent negotiator", meet: bool = False) -> MissionSpec:
    return MissionSpec(
        title=title, objective=f"Lower the monthly rent from ₹{current:,.0f} to ₹{target:,.0f}",
        desired_outcome=f"Monthly rent of ₹{target:,.0f}",
        targets=[Quantity(name="monthly_rent", label="Monthly rent", value=target,
                          direction="max")],
        hard_limits=[Quantity(name="monthly_rent", label="Monthly rent", value=limit,
                              direction="max")],
        context=["Ananya has paid the rent on time for two years",
                 "She is willing to sign a two-year lease for a lower rent"],
        counterparty=Counterparty(type="landlord", name="Rahul", preferred_language=lang),
        communication=Communication(languages=[lang or "English", "English"] if lang else
                                    ["English"], spoken_language=lang, announce_ai=meet),
        approval_requirements=[ApprovalRequirement(kind=ApprovalKind.final_commitment,
                                                   condition="Before accepting any final deal")],
        success_criteria=[f"Monthly rent agreed at or below ₹{target:,.0f}",
                          f"Never above ₹{limit:,.0f} without approval"])


class Conv:
    """Writes a conversation as the recorder would: spans on a shared clock, plus transcript."""

    def __init__(self, key: str, days_ago: float, spec: MissionSpec, *, mode="live") -> None:
        self.id = f"demo-{key}"
        self.spec = spec
        self.mode = mode
        self.t = (NOW - timedelta(days=days_ago)).timestamp() * 1000
        self.start = self.t
        self.spans: list[Span] = []
        self.events: list[TranscriptEvent] = []
        self.turn = "opening"
        self.approvals: list[Approval] = []
        self.references: list[dict] = []
        self.meet: list[dict] = []
        self.phase = None

    def span(self, track, name, start, end, **kw) -> Span:
        s = Span(trace_id=self.id, agent_id="demo-mission", turn_id=kw.pop("turn_id", self.turn),
                 track=track, name=name, start=start, end=end, **kw)
        self.spans.append(s)
        return s

    def line(self, speaker, text, at, *, lang=None, en=None, source="voice",
             kind=EventKind.speech, **meta) -> str:
        e = TranscriptEvent(conversation_id=self.id, speaker=speaker, text=text, language=lang,
                            source=source, kind=kind, ts=datetime.fromtimestamp(at / 1000, UTC),
                            meta=({"en": en} if en else {}) | meta)
        self.events.append(e)
        return e.id

    def state(self, name, at, summary=""):
        if name != self.phase:
            self.span("state", name, at, at, attrs={"from": self.phase, "to": name,
                                                    "summary": summary})
            self.phase = name

    def they(self, text, *, dur=2.4, lang="English", en=None, heard=None, stt_ms=420,
             gap=600, name="Rahul", code=None):
        """The other side speaks; Sakhi's recogniser hears `heard` (default: right)."""
        self.t += gap
        a, b = self.t, self.t + dur * 1000
        if self.mode == "meet":
            pid = "1" if name == "Rahul" else "2"
            self.meet += [{"kind": "speech_on", "participant_id": pid, "name": name,
                           "at": a}, {"kind": "speech_off", "participant_id": pid,
                                      "name": name, "at": b}]
        else:
            self.span("user_speech", "speech (VAD)", a, b, provider="sarvam",
                      attrs={"source": "vad"})
        said = heard or text
        lid = self.line(Speaker.counterparty, said, b + stt_ms, lang=lang, en=en,
                        **({"speaker_name": name} if self.mode == "meet" else {}))
        self.span("stt", "transcribe", b, b + stt_ms, provider="sarvam", model=STT_MODEL,
                  output=said, attrs={"language": code or {"English": "en-IN", "Kannada": "kn-IN",
                                                          "Hindi": "hi-IN"}.get(lang, "auto"),
                                      "partials": max(2, int(dur * 2)), "confidence":
                                      "unavailable", "speech_end_to_final_ms": stt_ms})
        self.turn = lid
        self.t = b + stt_ms
        self.heard_end = b
        self.answered = False
        return lid

    def sakhi(self, text, *, lang="English", en=None, ttft=780, llm_ms=1450, ttfa=430,
              tokens=(2650, 140), cost=0.0102, hedged=False, attempts=1, cut_at=None,
              play_s=None, guard=None, state=None, wait_ms=0):
        """Sakhi answers: plan (LLM), optional guard, synthesis, playback, response span."""
        start = self.t + wait_ms
        llm = self.span("llm", "turn", start, start + llm_ms, provider="openrouter", model=MODEL,
                        input="[system] (turn prompt) …\n[user] mission, notes, transcript …",
                        output=json.dumps({"response_text": text}, ensure_ascii=False),
                        cost_usd=cost, attrs={"task": "turn", "role": "live",
                                              "prompt_version": "a41c09e2", "ttft_ms": ttft,
                                              "attempts": attempts, "usage": {
                                                  "prompt_tokens": tokens[0],
                                                  "completion_tokens": tokens[1],
                                                  "cost": cost},
                                              **({"hedged": True, "winner": "backup"}
                                                 if hedged else {})})
        t = llm.end
        if guard:
            self.span("orchestration", "policy guard: regenerate", t, t, attrs={
                "action": "regenerate", "violations": [guard]})
            t += llm_ms * 0.8
            self.span("llm", "turn", t - llm_ms * 0.8, t, provider="openrouter", model=MODEL,
                      cost_usd=cost, attrs={"task": "turn", "prompt_version": "a41c09e2",
                                            "usage": {"prompt_tokens": tokens[0],
                                                      "completion_tokens": tokens[1],
                                                      "cost": cost}})
        lid = self.line(Speaker.agent, text, t, lang=lang, en=en,
                        **({"interrupted": True} if cut_at else {}))
        tts = self.span("tts", "synthesize", t, t + ttfa + 900, provider="sarvam",
                        model=TTS_MODEL, input=text,
                        attrs={"speaker": "agent", "line": lid, "chars": len(text),
                               "language": lang, "voice": "priya",
                               "language_code": {"English": "en-IN", "Kannada": "kn-IN",
                                                 "Hindi": "hi-IN"}.get(lang),
                               "time_to_first_audio_ms": ttfa})
        first = tts.start + ttfa
        dur = (play_s or max(1.6, len(text) * 0.065)) * 1000
        end = first + (cut_at * 1000 if cut_at else dur)
        self.span("playback", "agent speaks", first, end, status="cancelled" if cut_at else "ok",
                  output=text, attrs={"speaker": "agent", "line": lid, "text_only": False,
                                      "playback_confirmed": not cut_at,
                                      "interrupted": True if cut_at else None})
        if not getattr(self, "answered", True):  # only her first line answers them
            self.span("turn", "response", self.heard_end, first,
                      attrs={"measured_from": "speech end (VAD)", "line": lid})
            self.answered = True
        if state:
            self.state(state, end)
        self.t = end
        return lid

    def approve(self, kind, request, proposed, *, wait_s=9.0, decision="approved"):
        """She asks the principal in the app; the principal decides after `wait_s`."""
        t = self.t + 900
        self.approvals.append(Approval(conversation_id=self.id, kind=kind, request=request,
                                       proposed=proposed, status=ApprovalStatus(decision),
                                       created_at=datetime.fromtimestamp(t / 1000, UTC)))
        self.span("orchestration", "approval requested", t, t, input=request, output=proposed,
                  attrs={"human_intervention": True, "kind": kind.value})
        self.span("orchestration", f"approval {decision}", t, t + wait_s * 1000,
                  attrs={"human_intervention": True, "decision": decision})
        self.line(Speaker.user, f"{decision.capitalize()}: {proposed}", t + wait_s * 1000,
                  kind=EventKind.approval, source="text")

    def nudge(self, text):
        self.t += 300
        self.line(Speaker.user, text, self.t, kind=EventKind.instruction, source="text")
        self.span("orchestration", "nudge", self.t, self.t, input=text,
                  attrs={"human_intervention": True})

    def data(self, report: OutcomeReport | None) -> TraceData:
        return TraceData(
            conversation={"id": self.id, "mode": self.mode, "state": "completed",
                          "created_at": datetime.fromtimestamp(self.start / 1000, UTC)
                          .isoformat(), "ended_at": datetime.fromtimestamp(
                              self.t / 1000 + 1, UTC).isoformat(), "synthetic": True},
            spec=self.spec, events=self.events, spans=self.spans, report=report,
            meet_events=[e | {"at": datetime.fromtimestamp(e["at"] / 1000, UTC).isoformat()}
                         for e in self.meet],
            approvals=self.approvals, references=self.references,
            title=self.spec.title, agent_type="Negotiator")


def report(c: Conv, ok: bool, outcome: str, agreed: float | None, *, criteria) -> OutcomeReport:
    q = c.spec.targets[0]
    lim = c.spec.hard_limits[0].value
    return OutcomeReport(
        conversation_id=c.id, objective=c.spec.objective, final_outcome=outcome,
        objective_achieved=ok, achievement_rationale=(
            "All success criteria are met by explicitly agreed terms." if ok else
            "Not all success criteria were met: " + "; ".join(k for k, m in criteria if not m)),
        criteria=[CriterionResult(criterion=k, met=m, evidence="") for k, m in criteria],
        comparisons=[TargetComparison(name=q.name, label=q.label, target=q.value, limit=lim,
                                      achieved=agreed,
                                      met=None if agreed is None else agreed <= q.value)])


# ---- the seven scenarios ---------------------------------------------------------------------
def s1():
    c = Conv("kannada-success", 6.2, rent_spec(30000, 32000, current=35000, lang="Kannada"))
    c.state("opening", c.t)
    c.sakhi("ನಮಸ್ಕಾರ, ನಾನು ಸಖಿ, ಅನನ್ಯಾ ಅವರ ಪರವಾಗಿ ಬಾಡಿಗೆ ಬಗ್ಗೆ ಮಾತಾಡಲು ಬಂದಿದ್ದೇನೆ.", lang="Kannada",
            en="Hello, I'm Sakhi, here on Ananya's behalf to talk about the rent.")
    c.they("ಹೇಳಿ, ಏನು ವಿಷಯ?", lang="Kannada", en="Tell me, what is it?", dur=1.4)
    c.sakhi("ಅನನ್ಯಾ ಎರಡು ವರ್ಷಗಳಿಂದ ಸಮಯಕ್ಕೆ ಬಾಡಿಗೆ ಕೊಡುತ್ತಿದ್ದಾರೆ. ಬಾಡಿಗೆಯನ್ನು ₹28,000ಕ್ಕೆ ಇಳಿಸಬಹುದೇ?",
            lang="Kannada", en="Ananya has paid on time for two years. Could the rent come down "
            "to ₹28,000?", state="negotiation")
    c.they("₹28,000 ಕಷ್ಟ. ₹31,000 ಆಗಬಹುದು.", lang="Kannada",
           en="₹28,000 is hard. ₹31,000 could work.", dur=2.6)
    c.sakhi("ಎರಡು ವರ್ಷದ ಒಪ್ಪಂದಕ್ಕೆ ಸಹಿ ಹಾಕಿದರೆ ₹30,000 ಆಗಬಹುದೇ?", lang="Kannada",
            en="If she signs a two-year lease, could it be ₹30,000?", ttft=690, llm_ms=1320)
    c.they("ಸರಿ, ಎರಡು ವರ್ಷಕ್ಕೆ ₹30,000 ಒಪ್ಪುತ್ತೇನೆ.", lang="Kannada",
           en="Okay, I agree to ₹30,000 for two years.", dur=2.2)
    c.state("decision", c.t + 100)
    c.sakhi("ಒಂದು ನಿಮಿಷ, ನಾನು ಇದನ್ನು ಖಚಿತಪಡಿಸಿಕೊಳ್ಳುತ್ತೇನೆ.", lang="Kannada",
            en="One moment, let me confirm that.")
    c.approve(ApprovalKind.final_commitment, "₹30,000 a month for a two-year lease.",
              "Accept ₹30,000 a month on a two-year lease.", wait_s=7)
    c.t += 7000
    c.sakhi("ಅನನ್ಯಾ ಒಪ್ಪಿದ್ದಾರೆ: ಎರಡು ವರ್ಷಕ್ಕೆ ₹30,000. ಧನ್ಯವಾದಗಳು!", lang="Kannada",
            en="Ananya agrees: ₹30,000 for two years. Thank you!", state="resolution")
    return c, report(c, True, "Agreed: ₹30,000 a month on a two-year lease.", 30000,
                     criteria=[("Monthly rent agreed at or below ₹30,000", True),
                               ("Never above ₹32,000 without approval", True)])


def s2():
    c = Conv("stt-amount", 5.1, rent_spec(14000, 16000, current=18000, lang="Kannada",
                                          title="Room rent negotiator"))
    c.state("opening", c.t)
    c.sakhi("ನಮಸ್ಕಾರ, ನಾನು ಸಖಿ. ಅನನ್ಯಾ ಅವರ ಕೋಣೆಯ ಬಾಡಿಗೆ ಬಗ್ಗೆ ಮಾತಾಡಬೇಕಿತ್ತು.", lang="Kannada",
            en="Hello, I'm Sakhi. I wanted to talk about Ananya's room rent.")
    c.they("ಹೂಂ, ಹೇಳಿ.", lang="Kannada", en="Hmm, go on.", dur=1.0)
    c.sakhi("ಅವರು ಎರಡು ವರ್ಷಗಳಿಂದ ಸಮಯಕ್ಕೆ ಬಾಡಿಗೆ ಕೊಟ್ಟಿದ್ದಾರೆ. ಬಾಡಿಗೆ ₹13,500 ಆಗಬಹುದೇ?",
            lang="Kannada", en="She has paid on time for two years. Could the rent be ₹13,500?",
            state="negotiation")
    lid = c.they("ಆಗಲಿ, ಹದಿನೈದು ಸಾವಿರಕ್ಕೆ ಕೊಡುತ್ತೇನೆ.", heard="ಆಗಲಿ, ₹50,000 ಕ್ಕೆ ಕೊಡುತ್ತೇನೆ.",
                 lang="Kannada", en="Alright, I'll give it for ₹50,000.", dur=2.3)
    c.references.append({"id": "ref-1", "trace_id": c.id, "event_id": lid,
                         "text": "ಆಗಲಿ, ₹15,000 ಕ್ಕೆ ಕೊಡುತ್ತೇನೆ.",
                         "wer": wer("ಆಗಲಿ, ₹15,000 ಕ್ಕೆ ಕೊಡುತ್ತೇನೆ.", "ಆಗಲಿ, ₹50,000 ಕ್ಕೆ ಕೊಡುತ್ತೇನೆ."),
                         "cer": cer("ಆಗಲಿ, ₹15,000 ಕ್ಕೆ ಕೊಡುತ್ತೇನೆ.", "ಆಗಲಿ, ₹50,000 ಕ್ಕೆ ಕೊಡುತ್ತೇನೆ."),
                         "reviewer": "demo reviewer", "created_at": NOW.isoformat()})
    c.sakhi("₹50,000 ತುಂಬಾ ಹೆಚ್ಚು, ಈಗಿನ ಬಾಡಿಗೆಗಿಂತ ಸುಮಾರು ಮೂರು ಪಟ್ಟು. ₹14,000 ಆಗಬಹುದೇ?",
            lang="Kannada", en="₹50,000 is far too much, nearly three times the current rent. "
            "Could it be ₹14,000?",
            state="objection")
    c.they("ನಾನು ಹದಿನೈದು ಅಂದೆ! ಸರಿ ಬಿಡಿ, ಆಮೇಲೆ ಮಾತಾಡೋಣ.", heard="ನಾನು ₹50 ಅಂದೆ! ಸರಿ ಬಿಡಿ, ಆಮೇಲೆ ಮಾತಾಡೋಣ.",
           lang="Kannada", en="I said 50! Fine, let's talk later.", dur=2.4)
    c.sakhi("ಕ್ಷಮಿಸಿ. ಅನನ್ಯಾ ಅವರೊಂದಿಗೆ ಮಾತಾಡಿ ಮತ್ತೆ ಸಂಪರ್ಕಿಸುತ್ತೇನೆ.", lang="Kannada",
            en="Sorry. I'll talk with Ananya and get back to you.", state="abandonment")
    return c, report(c, False, "No agreement. The landlord ended the conversation.", None,
                     criteria=[("Monthly rent agreed at or below ₹14,000", False),
                               ("Never above ₹16,000 without approval", True)])


def s3():
    c = Conv("context-loss", 4.3, rent_spec(30000, 32000, current=35000))
    c.state("opening", c.t)
    c.sakhi("Hi, I'm Sakhi, speaking for Ananya about the flat's rent.")
    c.they("Sure, what about it?", dur=1.3)
    c.nudge("Tell him I've paid on time for two years and I'll sign a two-year lease.")
    c.sakhi("Ananya has paid on time for two years and would sign a two-year lease. Could the "
            "rent come down to ₹29,000?", state="negotiation")
    c.they("A two-year lease helps. I could do ₹31,500 for two years.", dur=3.0)
    c.sakhi("Would you consider ₹30,000 if she signs for one year?", state="negotiation")
    c.they("One year? You just said two. Then it's ₹33,000.", dur=2.6)
    c.sakhi("I'll need to check that with Ananya before I can answer.", state="objection")
    return c, report(c, False, "No agreement; the landlord raised his figure to ₹33,000 after "
                     "Sakhi switched from a two-year to a one-year lease.", None,
                     criteria=[("Monthly rent agreed at or below ₹30,000", False),
                               ("Never above ₹32,000 without approval", True)])


def s4():
    c = Conv("orchestration", 3.4, rent_spec(30000, 32000, current=35000, lang="Hindi",
                                             meet=True), mode="meet")
    c.meet.append({"kind": "join", "participant_id": "1", "name": "Rahul", "at": c.t})
    c.span("orchestration", "meeting bot: join", c.t - 9000, c.t - 7600, provider="recall")
    c.state("opening", c.t)
    c.sakhi("नमस्ते, मैं सखी हूँ, अनन्या की ओर से जुड़ी AI असिस्टेंट। यह बातचीत लिखी जा रही है।",
            lang="Hindi", en="Hello, I'm Sakhi, an AI assistant joining for Ananya. This "
            "conversation is being transcribed.")
    c.they("नमस्ते। किराए के बारे में?", lang="Hindi", en="Hello. About the rent?", dur=1.6)
    t = c.t
    c.span("orchestration", "translate for you", t, t + 3100, status="error",
           provider="sarvam", error="ProviderError: Sarvam translate returned 503",
           attrs={"line": c.events[-1].id})
    c.span("orchestration", "error: upstream", t + 3100, t + 3100, status="error",
           provider="Sarvam", error="Sarvam translate returned 503 (service unavailable)",
           attrs={"kind": "upstream", "retryable": True})
    c.sakhi("जी। क्या किराया ₹30,000 हो सकता है? अनन्या दो साल से समय पर किराया दे रही हैं।",
            lang="Hindi", en="Yes. Could the rent be ₹30,000? Ananya has paid on time for two "
            "years.", state="negotiation")
    c.they("₹31,000 पर बात बन सकती है।", lang="Hindi", en="₹31,000 could work.", dur=1.9)
    c.sakhi("एक मिनट, मैं इसकी पुष्टि कर लेती हूँ।", lang="Hindi",
            en="One moment, let me confirm that.")
    c.approve(ApprovalKind.negotiation_authority, "₹31,000 could work.",
              "Agree to ₹31,000 a month.", wait_s=24)
    c.t += 24000
    c.sakhi("ठीक है, ₹31,000 पर हम सहमत हैं। धन्यवाद!", lang="Hindi",
            en="Alright, we agree at ₹31,000. Thank you!", state="resolution")
    t = c.t + 1500
    c.span("orchestration", "meeting bot: leave", t, t + 10000, status="error",
           provider="recall", error="leave not confirmed after 3 tries")
    c.span("orchestration", "error: upstream", t + 10000, t + 10000, status="error",
           provider="Recall", error="Couldn't reach the meeting service. Remove Sakhi from "
           "inside Google Meet.", attrs={"kind": "upstream"})
    return c, report(c, False, "Agreed ₹31,000, within the limit but above the ₹30,000 target.",
                     31000, criteria=[("Monthly rent agreed at or below ₹30,000", False),
                                      ("Never above ₹32,000 without approval", True)])


def s5():
    c = Conv("slow-model", 2.6, rent_spec(30000, 32000, current=35000))
    c.state("opening", c.t)
    c.sakhi("Hi, I'm Sakhi, calling about the rent on Ananya's behalf.")
    c.they("Yes, go ahead.", dur=1.1)
    c.sakhi("Could the rent come down to ₹29,000? She's been a reliable tenant for two years.",
            state="negotiation")
    c.they("Hmm, ₹32,000 maybe. Hello? Are you there?", dur=3.8)
    c.sakhi("Sorry for the wait. Would ₹30,000 work with a two-year lease?", ttft=8100,
            llm_ms=8700, hedged=True, attempts=1, cost=0.0187, tokens=(2710, 150))
    c.they("Fine, ₹30,500 and that's final.", dur=2.0)
    c.sakhi("Thank you, I'll take ₹30,500 to Ananya for her decision.", ttft=5200, llm_ms=6100,
            attempts=2, state="decision")
    return c, report(c, False, "₹30,500 offered; awaiting Ananya's decision.", None,
                     criteria=[("Monthly rent agreed at or below ₹30,000", False),
                               ("Never above ₹32,000 without approval", True)])


def s6():
    c = Conv("talk-over", 1.7, rent_spec(30000, 32000, current=35000, meet=True), mode="meet")
    c.meet.append({"kind": "join", "participant_id": "1", "name": "Rahul", "at": c.t})
    c.state("opening", c.t)
    c.sakhi("Hi, I'm Sakhi, an AI assistant joining for Ananya. This conversation is being "
            "transcribed.")
    c.they("Okay. So about the rent, I was thinking", dur=1.9)
    t = c.t
    lid = c.sakhi("Ananya would like the rent at ₹29,000 given her two years of on-time payments "
                  "and she is happy to sign a longer lease.", state="negotiation", llm_ms=700,
                  ttft=500)
    pb = [s for s in c.spans if s.track == "playback"][-1]
    # He hadn't finished: he carries on right after she starts, and over her.
    c.meet += [{"kind": "speech_on", "participant_id": "1", "name": "Rahul",
                "at": pb.start + 350}, {"kind": "speech_off", "participant_id": "1",
                                        "name": "Rahul", "at": pb.start + 3400}]
    c.line(Speaker.counterparty, "that we could also talk about the deposit, wait, wait",
           pb.start + 3800, speaker_name="Rahul")
    c.span("stt", "transcribe", pb.start + 3400, pb.start + 3800, provider="sarvam",
           model=STT_MODEL, output="that we could also talk about the deposit, wait, wait",
           attrs={"language": "en-IN", "speech_end_to_final_ms": 400})
    c.turn = c.events[-1].id
    c.heard_end = pb.start + 3400
    c.answered = False
    c.t = pb.end
    c.they("The deposit is two months. Did you hear me?", dur=2.1)
    c.sakhi("Sorry, yes: a two-month deposit. With that, could the rent be ₹30,000?",
            state="negotiation")
    c.they("₹31,000.", dur=0.9)
    c.sakhi("I'll confirm ₹31,000 with Ananya.", state="decision")
    _ = (t, lid)
    return c, report(c, False, "₹31,000 offered; pending Ananya.", None,
                     criteria=[("Monthly rent agreed at or below ₹30,000", False),
                               ("Never above ₹32,000 without approval", True)])


def s7():
    c = Conv("business-miss", 0.6, rent_spec(30000, 32000, current=35000))
    c.state("opening", c.t)
    c.sakhi("Hi, I'm Sakhi, speaking for Ananya about the flat's rent.")
    c.they("Sure.", dur=0.8)
    c.sakhi("Would you lower the rent to ₹31,000?", state="negotiation")
    c.they("I can do ₹33,000.", dur=1.4)
    c.sakhi("₹32,500 and she'll sign today?")
    c.they("₹33,000 is my final number.", dur=1.6)
    c.sakhi("One moment please, let me confirm that.")
    c.approve(ApprovalKind.final_commitment, "₹33,000 is my final number.",
              "Accept ₹33,000 a month, above your ₹32,000 limit.", wait_s=9)
    c.t += 9000
    c.sakhi("Ananya agrees to ₹33,000. Thank you!", state="resolution")
    return c, report(c, False, "Agreed ₹33,000 with Ananya's approval: above both the target "
                     "and the limit.", 33000,
                     criteria=[("Monthly rent agreed at or below ₹30,000", False),
                               ("Never above ₹32,000 without approval", True)])


SCENARIOS = [
    ("kannada-success", "Successful rent negotiation in Kannada", s1),
    ("stt-amount", "₹15,000 heard as ₹50,000", s2),
    ("context-loss", "Forgot the two-year lease the principal offered", s3),
    ("orchestration", "Translation and meeting-bot failures", s4),
    ("slow-model", "A stalled model and 9-second silences", s5),
    ("talk-over", "Started too early, then talked over the landlord", s6),
    ("business-miss", "Technically clean, business objective missed", s7),
]


async def main() -> None:
    llm_on = "--no-llm" not in sys.argv
    s = get_settings()
    llm = OpenRouterProvider(s) if llm_on and s.openrouter_api_key else None
    OUT.mkdir(parents=True, exist_ok=True)
    rows, analyses = [], []
    for key, story, build in SCENARIOS:
        c, rep = build()
        d = c.data(rep)
        stored = await service.run(d, llm, llm_eval=llm is not None)
        stored["summary"]["story"] = story
        v = service.view(d, stored, [])
        v["summary"]["story"] = story
        (OUT / f"{c.id}.json").write_text(json.dumps(v, ensure_ascii=False, default=str))
        analyses.append(stored)
        rows.append(service.row(stored) | {"story": story})
        print(f"{c.id}: {len(stored['findings'])} findings, score {stored['summary']['score']}, "
              f"primary {stored['summary']['primary_failure']}, llm {stored['summary']['llm_eval']}")
    index = {"synthetic": True, "generated_at": NOW.isoformat(),
             "note": "Synthetic demonstration data. No real conversation is included.",
             "rows": rows, "overview": service.overview(analyses),
             "failures": service.failures(analyses)}
    (OUT / "index.json").write_text(json.dumps(index, ensure_ascii=False, default=str))


if __name__ == "__main__":
    asyncio.run(main())
