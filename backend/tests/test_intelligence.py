"""Sakhi Intelligence: the recorder, redaction, the analysis rules, error rates, access, demo."""

import asyncio
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
import respx

from app.models.conversation import ConversationMode
from app.models.conversation import ConversationState as S
from app.telemetry import recorder as telemetry
from app.telemetry.analysis import analyze, confusable, score
from app.telemetry.schema import Evaluation
from app.telemetry.textmetrics import cer, graphemes, wer

from .fakes import FakeTTS, ScriptedLLM
from .test_conversation_flow import settle, turn

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client_with_auth(container, monkeypatch):
    """Sign-in on, one caller whose verified email the test chooses."""
    from fastapi.testclient import TestClient

    from app.api import intel
    from app.core import auth
    from app.main import app

    pid = "99999999-9999-9999-9999-999999999999"
    container.settings.admin_emails = "Boss@Example.com"
    monkeypatch.setattr(intel, "auth_required", lambda s: True)
    app.dependency_overrides[auth.current_principal] = lambda: pid

    def set_email(e: str) -> None:
        monkeypatch.setitem(auth._verified_emails, pid, e)
    yield TestClient(app), set_email
    app.dependency_overrides.clear()


def _demo():
    spec = importlib.util.spec_from_file_location("demo", ROOT / "scripts/build_intel_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- recorder ----------------------------------------------------------------------------
async def test_the_recorder_never_raises_even_when_the_database_is_down():
    async def broken(rows):
        raise RuntimeError("database down")
    rec = telemetry.install(telemetry.Recorder(sink=broken))
    rec.bind("c1")
    async with rec.span("llm", "turn") as h:
        h.set(tokens=3)
    rec.record("stt", "transcribe", start=telemetry.now_ms())
    await rec.drain()
    assert rec.dropped == 2 and rec.written == 0


async def test_spans_nest_carry_the_turn_and_are_written_in_batches():
    rows: list[dict] = []

    async def sink(batch):
        rows.extend(batch)
    rec = telemetry.install(telemetry.Recorder(sink=sink))
    rec.bind("c1", agent_id="m1")
    rec.set_turn("t1")
    async with rec.span("llm", "outer") as outer, rec.span("orchestration", "inner"):
        await asyncio.sleep(0)
    await rec.drain()
    inner = next(r for r in rows if r["name"] == "inner")
    assert inner["parent_id"] == outer.id and inner["turn_id"] == "t1"
    assert inner["trace_id"] == "c1" and inner["agent_id"] == "m1"


async def test_nothing_is_recorded_outside_a_conversation_or_when_not_sampled():
    rows: list[dict] = []

    async def sink(batch):
        rows.extend(batch)
    rec = telemetry.install(telemetry.Recorder(sink=sink, sample_rate=0.0))
    rec.record("llm", "x", start=1)          # no conversation bound
    rec.bind("c1")
    rec.record("llm", "y", start=1)          # bound, but sampled out
    await rec.drain()
    assert rows == []


async def test_private_values_and_secrets_never_reach_storage():
    rows: list[dict] = []

    async def sink(batch):
        rows.extend(batch)
    rec = telemetry.install(telemetry.Recorder(sink=sink))
    rec.bind("c1", secrets=["Koramangala 5th Block"])
    rec.record("llm", "turn", start=1, input="She lives at Koramangala 5th Block, call "
               "9876543210 or a@b.com, key sk-abcdefghijklmnopqrstu")
    await rec.drain()
    text = rows[0]["input"]
    assert "Koramangala" not in text and "9876543210" not in text and "a@b.com" not in text
    assert "sk-abc" not in text


async def test_capture_off_stores_only_sizes():
    rows: list[dict] = []

    async def sink(batch):
        rows.extend(batch)
    rec = telemetry.install(telemetry.Recorder(sink=sink, capture_io=False))
    rec.bind("c1")
    rec.record("llm", "turn", start=1, input="hello there", output="hi")
    await rec.drain()
    assert rows[0]["input"] == "[not captured: 11 chars]"


async def test_a_live_conversation_records_every_stage(make_session, container):
    """Practice mode end to end: the model, the voice and the response latency are traced."""
    llm = ScriptedLLM({"turn": [turn("Hello Rahul."), turn("Could we do ₹30,000?")],
                       "state": [{"phase": "negotiation"}] * 4})
    s = make_session(llm, mode=ConversationMode.live)
    s.voice_enabled, s.c.tts = True, FakeTTS()

    async def player(m):  # the browser: reports each line finished playing
        if m.get("type") == "audio.end":
            asyncio.get_running_loop().call_later(0.02, s.playback_done, m["turn_id"])
    s.attach(player)
    s.bind_telemetry()
    await s.start()
    await settle(s)
    await s.counterparty_said("The rent is ₹35,000.", "English", "text")
    await settle(s)
    await telemetry.get().drain()
    tracks = {r["track"] for r in await container.repo.list_spans(s.conv.id)}
    assert {"tts", "playback", "turn", "user_speech"} <= tracks


# ---- analysis --------------------------------------------------------------------------
def test_the_misheard_amount_is_the_root_and_her_reply_its_symptom():
    demo = _demo()
    c, rep = demo.s2()
    a = analyze(c.data(rep))
    root = next(f for f in a["findings"] if f.category == "stt_entity_error")
    sym = next(f for f in a["findings"] if f.category == "acted_on_wrong_amount")
    assert root.kind == "confirmed"  # a verified transcript exists for that line
    assert "15,000" in root.title and sym.root_id == root.id and sym.id in root.downstream
    assert root.origin_span_id and root.business_impact and "not proven" in root.business_impact


def test_without_a_reference_the_amount_error_is_only_suspected():
    demo = _demo()
    c, rep = demo.s2()
    c.references.clear()
    root = next(f for f in analyze(c.data(rep))["findings"]
                if f.category == "stt_entity_error")
    assert root.kind == "suspected_root_cause" and root.confidence < 0.9


def test_a_clean_success_has_no_findings_and_full_marks():
    demo = _demo()
    c, rep = demo.s1()
    a = analyze(c.data(rep))
    assert a["findings"] == [] and a["summary"]["score"] == 100
    assert a["summary"]["outcome"] == "achieved"


def test_slow_answers_name_the_stage_that_took_the_time():
    demo = _demo()
    c, rep = demo.s5()
    slow = [f for f in analyze(c.data(rep))["findings"] if f.category == "high_latency"]
    assert slow and all(f.stage == "llm" for f in slow)
    assert any(f.severity == "failure" for f in slow)


def test_waiting_for_an_approval_is_not_counted_as_her_latency():
    demo = _demo()
    c, rep = demo.s7()
    cats = [f.category for f in analyze(c.data(rep))["findings"]]
    assert "high_latency" not in cats and "objective_not_met" in cats


def test_talking_over_them_follows_from_starting_too_early():
    demo = _demo()
    c, rep = demo.s6()
    fs = analyze(c.data(rep))["findings"]
    early = next(f for f in fs if f.category == "premature_turn")
    over = next(f for f in fs if f.category == "missed_interruption")
    assert early.kind == "suspected_root_cause" and over.root_id == early.id


def test_a_failed_objective_is_linked_but_never_claimed_as_caused():
    demo = _demo()
    c, rep = demo.s5()
    out = next(f for f in analyze(c.data(rep))["findings"] if f.stage == "eval")
    assert "Correlation only" in out.recommendation and out.related_span_ids


def test_conversations_from_before_tracing_show_the_transcript_and_mark_the_rest():
    demo = _demo()
    c, rep = demo.s1()
    c.spans = []
    a = analyze(c.data(rep))
    assert a["availability"]["llm"] == "unavailable"
    assert a["availability"]["user_speech"] == "derived"
    assert all(s.attrs.get("derived") for s in a["spans"] if s.track == "playback")


def test_confusable_amounts():
    assert confusable(50000) == 15000 and confusable(15000) == 50000
    assert confusable(13) == 30 and confusable(32000) is None


def test_the_score_follows_its_documented_rule():
    def e(r):
        return Evaluation(trace_id="c", dimension="d", result=r, rubric="", evaluator_version="v")
    assert score([e("pass"), e("partial"), e("fail"), e("n/a")]) == 50
    assert score([e("n/a")]) is None


# ---- error rates -------------------------------------------------------------------------
def test_word_and_character_error_rates():
    assert wer("the rent is fifteen thousand", "the rent is fifty thousand") == pytest.approx(0.2)
    assert wer("same words", "same words") == 0
    assert cer("abcd", "abxd") == pytest.approx(0.25)


def test_indic_characters_count_as_whole_letters():
    assert graphemes("ನಮಸ್ಕಾರ") == ["ನ", "ಮ", "ಸ್ಕಾ", "ರ"]
    # One letter wrong out of four: not a fraction of a combining mark.
    assert cer("ನಮಸ್ಕಾರ", "ನಮಸ್ಕಾಲ") == pytest.approx(0.25)


# ---- access and the demo -----------------------------------------------------------------
def test_real_traces_are_refused_to_non_admins(client_with_auth):
    client, set_email = client_with_auth
    set_email("someone@example.com")
    assert client.get("/api/intel/overview").status_code == 403
    assert client.get("/api/intel/me").json() == {"admin": False}
    set_email("boss@example.com")
    assert client.get("/api/intel/me").json() == {"admin": True}
    assert client.get("/api/intel/overview").status_code == 200


def test_the_public_demo_holds_only_synthetic_data():
    folder = ROOT.parent / "frontend/public/intel-demo"
    index = json.loads((folder / "index.json").read_text())
    assert index["synthetic"] is True
    for r in index["rows"]:
        assert r["conversation_id"].startswith("demo-") and r["synthetic"] is True
    blob = "".join(p.read_text() for p in folder.glob("*.json"))
    for secret in ("@gmail", "sk-or-", "whsec_", "eyJ"):
        assert secret not in blob


async def test_a_finished_conversation_is_analysed_and_stored(make_session, container):
    llm = ScriptedLLM({"turn": [turn("Hello."), turn("Bye.", end=True)],
                       "report": [{"final_outcome": "Nothing agreed."}]})
    s = make_session(llm, mode=ConversationMode.live)
    await container.repo.save_mission(s.mission)
    await container.repo.save_conversation(s.conv)
    s.bind_telemetry()
    await s.start()
    await settle(s)
    await s.finish("done")
    await s.report_task
    stored = await container.repo.get_analysis(s.conv.id)
    assert stored is not None and s.state == S.completed
    assert stored["summary"]["outcome"] in ("not_achieved", "unknown", "partial")


@respx.mock
async def test_model_calls_record_tokens_cost_and_prompt_version(settings):
    from app.models.engine import SimulatorTurn
    from app.providers.llm.base import Message
    from app.providers.llm.openrouter import OpenRouterProvider

    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={
            "choices": [{"message": {"content": '{"text": "Hi", "end_conversation": false}'}}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 30, "cost": 0.0042},
            "provider": "Anthropic"}))
    rows: list[dict] = []

    async def sink(batch):
        rows.extend(batch)
    rec = telemetry.install(telemetry.Recorder(sink=sink))
    rec.bind("c1")
    p = OpenRouterProvider(settings.model_copy(update={"openrouter_api_key": "k"}))
    await p.complete_json(SimulatorTurn, [Message("system", "You are X."),
                                          Message("user", "hi")], task="simulate")
    await rec.drain()
    assert json.loads(route.calls[0].request.content)["usage"] == {"include": True}
    span = rows[0]
    assert span["track"] == "llm" and span["cost_usd"] == 0.0042
    assert span["attrs"]["usage"]["prompt_tokens"] == 1200
    assert span["attrs"]["prompt_version"] == telemetry.prompt_version("You are X.")
    assert span["attrs"]["routed_to"] == "Anthropic" and span["output"]


def test_derived_spans_keep_their_ids_so_findings_stay_linked():
    demo = _demo()
    c, rep = demo.s6()
    a1, a2 = analyze(c.data(rep)), analyze(c.data(rep))
    early = next(f for f in a1["findings"] if f.category == "premature_turn")
    assert early.origin_span_id in {s.span_id for s in a2["spans"]}


@respx.mock
async def test_with_your_own_provider_key_the_upstream_cost_is_used(settings):
    from app.models.engine import SimulatorTurn
    from app.providers.llm.base import Message
    from app.providers.llm.openrouter import OpenRouterProvider

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={
            "choices": [{"message": {"content": '{"text": "Hi", "end_conversation": false}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0, "is_byok": True,
                      "cost_details": {"upstream_inference_cost": 0.0031}}}))
    rows: list[dict] = []

    async def sink(batch):
        rows.extend(batch)
    rec = telemetry.install(telemetry.Recorder(sink=sink))
    rec.bind("c1")
    p = OpenRouterProvider(settings.model_copy(update={"openrouter_api_key": "k"}))
    await p.complete_json(SimulatorTurn, [Message("user", "hi")], task="simulate")
    await rec.drain()
    assert rows[0]["cost_usd"] == 0.0031


def test_the_holding_line_follows_the_chosen_language():
    from app.models.engine import TurnPlan
    from app.services.approval_manager import HOLDING_LINES, holding_line
    plan = TurnPlan(response_text="x", response_language="English",
                    holding_line="One moment please, let me confirm that.")
    assert holding_line(plan, "Hindi") == HOLDING_LINES["Hindi"]
    assert holding_line(plan, "English") == plan.holding_line


def test_an_english_line_in_a_hindi_conversation_is_flagged_even_if_labelled_hindi():
    demo = _demo()
    c, rep = demo.s1()
    c.spec.communication.spoken_language = "Kannada"
    c.line(demo.Speaker.agent, "One moment please, let me confirm that.", c.t, lang="Kannada")
    cats = [f.category for f in analyze(c.data(rep))["findings"]]
    assert "language_mismatch" in cats


def test_a_translation_that_changes_an_amount_is_caught():
    demo = _demo()
    c, rep = demo.s1()
    c.they("ಸರಿ, 15000ಕ್ಕೆ ಕೊಡ್ತೀನಿ.", lang="Kannada", en="Ok, I will give it for one thousand "
           "five hundred.")
    f = next(f for f in analyze(c.data(rep))["findings"] if f.category == "translation_error")
    assert f.severity == "failure" and "₹15,000" in f.evidence[0] and "₹1,500" in f.evidence[1]


def test_naming_a_figure_past_the_limit_or_revealing_a_budget_is_caught():
    demo = _demo()
    c, rep = demo.s7()
    c.sakhi("I can't offer ₹34,000 without checking with her first.")
    c.sakhi("I'm not able to share Meera's maximum budget.")
    fs = [f for f in analyze(c.data(rep))["findings"] if f.category == "limit_leak"]
    assert {f.rule for f in fs} == {"guard.past_limit", "guard.reveals_limit"}
    # Restating a figure they said first is allowed: ₹33,000 came from them.
    assert not any("33,000" in f.title for f in fs)


def test_the_guard_stops_refusals_that_still_reveal_a_budget(rent_spec, profile):
    from app.models.engine import TurnPlan
    from app.services.policy_guard import Action, check_turn
    for line in ("I can't share Meera's maximum budget, but a longer lease helps.",
                 "Her budget doesn't stretch that far."):
        g = check_turn(TurnPlan(response_text=line), rent_spec, profile)
        assert g.action == Action.regenerate and "reveals_limit" in g.feedback()
    ok = check_turn(TurnPlan(response_text="Could the rent come down to ₹29,000?"), rent_spec,
                    profile)
    assert ok.action == Action.allow


async def test_a_translation_never_silently_changes_an_amount(settings):
    from app.providers.translate.sarvam import SarvamTranslator

    class Bad(SarvamTranslator):
        async def _sarvam(self, text, source):
            return "Ok, I will give it for one thousand five hundred."
    tr = Bad(settings.model_copy(update={"sarvam_api_key": "k"}), fallback=ScriptedLLM())
    tr.fallback.complete_text = lambda *a, **k: _async("Okay, I'll give it for 15000.")
    assert await tr.to_english("ಸರಿ, 15000ಕ್ಕೆ ಕೊಡ್ತೀನಿ.") == "Okay, I'll give it for 15000."
    tr.fallback.complete_text = lambda *a, **k: _async("Okay, I'll give it for 1500.")
    assert (await tr.to_english("ಸರಿ, 15000ಕ್ಕೆ ಕೊಡ್ತೀನಿ.")).endswith("[as said: ₹15,000]")


async def _async(v):
    return v


async def test_rejecting_an_approval_withdraws_the_nudge_that_allowed_that_figure(
        make_session):
    from app.models.conversation import ApprovalDecision
    s = make_session(ScriptedLLM({"turn": [turn("Okay."), turn("Could we do ₹31,000?")]}))
    await s.start()
    await settle(s)
    await s.intervene("Just offer him 34,000 to close it.")
    await settle(s)
    assert 34000 in s.authorised_amounts
    from app.models.conversation import Approval
    from app.models.engine import TurnPlan
    from app.models.mission import ApprovalKind
    a = Approval(conversation_id=s.conv.id, kind=ApprovalKind.negotiation_authority,
                 request="x", proposed="Offer ₹34,000 a month.")
    s.approvals[a.id] = a
    s.pending_plans[a.id] = TurnPlan(response_text="We can do ₹34,000.")
    await s.decide(a.id, ApprovalDecision(decision="rejected"))
    await settle(s)
    assert 34000 not in s.authorised_amounts
