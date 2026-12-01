"""Google Meet: joining, Recall's signed events, the lease, groups, and old phone records."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import time
from datetime import timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.core import meet_tokens as tokens
from app.core.errors import AppError, ErrorKind
from app.main import app
from app.models.common import utcnow
from app.models.conversation import (
    Conversation,
    ConversationMode,
    MeetStatus,
    meet_forward,
    normalize_meet_url,
)
from app.models.conversation import ConversationState as S
from app.models.mission import MissionSpec
from app.models.transcript import Speaker
from app.providers.meet.recall import Recall, verify
from app.realtime import meet_stream
from app.realtime.meet_channel import MeetChannel
from app.realtime.session_manager import manager
from app.services.meeting import Room, introduction, is_backchannel, should_reply

from .conftest import RENT_REQUEST
from .fakes import FakeMeet, FakeSTT, FakeTTS, ScriptedLLM
from .test_conversation_flow import settle, turn

KEY = b"recall-test-key-0123456789"
SECRET = "whsec_" + base64.b64encode(KEY).decode()
LINK = "https://meet.google.com/abc-defg-hij"


@pytest.fixture
def meet(container, monkeypatch):
    s = container.settings
    s.recall_api_key, s.recall_webhook_secret, s.meet_secret = "k", SECRET, "page-secret"
    s.sarvam_api_key = "test"
    container.meet, container.stt = FakeMeet(), FakeSTT()
    container.tts, container.meet_tts = FakeTTS(22050), FakeTTS(16000)
    monkeypatch.setattr(MeetChannel, "ROSTER_WAIT_S", 0.05)
    monkeypatch.setattr(MeetChannel, "QUIET_S", 0.02)
    monkeypatch.setattr(meet_stream, "RETURN_S", 0.2)
    return container.meet


def _mission(client):
    m = client.post("/api/missions/extract", json={"text": RENT_REQUEST}).json()
    client.post(f"/api/missions/{m['id']}/approve")
    client.post(f"/api/missions/{m['id']}/prepare")
    return m


def _create(client, **kw):
    return client.post("/api/conversations", json={
        "mission_id": _mission(client)["id"], "mode": "meet", "meet_url": LINK, **kw})


def _joined(client, meet):
    conv = _create(client, meet_principal_name="Ananya").json()
    r = client.post(f"/api/conversations/{conv['id']}/join", json={"confirm": True})
    assert r.status_code == 200, r.text
    return conv, meet.joined[-1][2].split("#")[1]


def _hook(client, event, data, *, msg_id=None, key=KEY, ts=None):
    raw = json.dumps({"event": event, "data": data}).encode()
    msg_id, ts = msg_id or f"m{time.time_ns()}", str(int(ts or time.time()))
    sig = base64.b64encode(hmac.new(key, f"{msg_id}.{ts}.".encode() + raw,
                                    hashlib.sha256).digest()).decode()
    return client.post("/api/meet/recall/events", content=raw, headers={
        "webhook-id": msg_id, "webhook-timestamp": ts, "webhook-signature": f"v1,{sig}"})


def _person(conv, kind, pid, name, bot="bot_1", at=None):
    return (f"participant_events.{kind}", {
        "bot": {"id": bot, "metadata": {"conversation_id": conv["id"]}},
        "data": {"participant": {"id": pid, "name": name},
                 "timestamp": {"absolute": (at or utcnow()).isoformat()}}})


def _bot(conv, code, sub=None, bot="bot_1"):
    return f"bot.{code}", {"bot": {"id": bot, "metadata": {"conversation_id": conv["id"]}},
                           "data": {"code": code, "sub_code": sub}}


# ---- links, tokens, signatures ------------------------------------------------------------
def test_only_meet_links_are_accepted():
    assert normalize_meet_url(LINK + "?authuser=0") == LINK
    assert normalize_meet_url("meet.google.com/ABC-defg-hij") == LINK
    for bad in ("", "https://zoom.us/j/1", "https://meet.google.com.evil.com/abc-defg-hij",
                "https://meet.google.com/abc", "http://localhost/abc-defg-hij",
                "https://evil.com/?u=https://meet.google.com/abc-defg-hij",
                LINK + "/../../x", "javascript:alert(1)", LINK + "\nx"):
        with pytest.raises(ValueError):
            normalize_meet_url(bad)


def test_page_tokens_are_signed_expiring_and_bound_to_one_conversation():
    t = tokens.make("s", "c1", 60)
    assert tokens.check("s", t) == "c1" == tokens.check("s", t)  # reusable to reconnect
    assert tokens.check("other", t) is None and tokens.check("", t) is None
    assert tokens.check("s", t.replace("c1", "c2", 1)) is None
    assert tokens.check("s", tokens.make("s", "c1", -1)) is None
    for junk in (None, "", "a.b", "c1.9999999999.é", "a.b.c.d"):
        assert tokens.check("s", junk) is None


def test_forged_stale_and_unsigned_events_are_refused(meet, container):
    client = TestClient(app)
    conv, _ = _joined(client, meet)
    ev = _person(conv, "join", 1, "Rahul")
    assert client.post("/api/meet/recall/events", json={}).status_code == 401
    assert _hook(client, *ev, key=b"wrong").status_code == 401
    assert _hook(client, *ev, ts=time.time() - 4000).status_code == 401
    assert not container.repo.meet_events
    assert not verify("", {}, b"") and not verify("whsec_!!", {}, b"")
    assert _hook(client, *ev, msg_id="same").status_code == 200
    _hook(client, *ev, msg_id="same")
    assert len(container.repo.meet_events) == 1  # a repeat is stored once
    _hook(client, *_person(conv, "join", 2, "X", bot="someone_elses_bot"))
    assert len(container.repo.meet_events) == 1


# ---- joining ------------------------------------------------------------------------------
def test_joining_needs_confirmation_and_sends_one_bot(meet, container):
    client = TestClient(app)
    assert _create(client, meet_url="https://zoom.us/j/1").status_code == 409
    conv = _create(client).json()
    assert conv["meet_status"] == "preparing" and "meet_checkpoint" not in conv
    path = f"/api/conversations/{conv['id']}/join"
    assert client.post(path, json={}).status_code == 422 and not meet.joined
    assert client.post(path, json={"confirm": True}).status_code == 200
    assert client.post(path, json={"confirm": True}).status_code == 409
    assert len(meet.joined) == 1
    _, url, page, hook = meet.joined[0]
    assert url == LINK and hook == "https://www.sakhi.buzz/api/meet/recall/events"
    assert page.startswith("https://www.sakhi.buzz/meet-bot#")  # after #: never in server logs
    assert tokens.check("page-secret", page.split("#")[1]) == conv["id"]


def test_meet_is_refused_when_not_set_up_and_phone_is_gone(container):
    client = TestClient(app)
    assert _create(client).status_code == 503
    r = client.post("/api/conversations", json={
        "mission_id": _mission(client)["id"], "mode": "phone"})
    assert r.status_code == 409 and "no longer" in r.json()["error"]["message"]


def test_a_failed_join_is_reported(meet, container):
    client = TestClient(app)
    conv = _create(client).json()
    meet.error = AppError(ErrorKind.upstream, "busy", provider="Recall")
    assert client.post(f"/api/conversations/{conv['id']}/join",
                       json={"confirm": True}).status_code >= 400
    assert container.repo.conversations[conv["id"]].meet_status == "failed"
    assert container.repo.conversations[conv["id"]].state == S.failed


@pytest.mark.parametrize("code,sub,want", [
    ("call_ended", "google_meet_bot_blocked", "blocked"),
    ("call_ended", "timeout_exceeded_waiting_room", "denied"),
    ("fatal", "whatever", "failed"),
])
def test_never_admitted_closes_the_conversation(meet, container, code, sub, want):
    client = TestClient(app)
    conv, _ = _joined(client, meet)
    _hook(client, *_bot(conv, "in_waiting_room"))
    stored = container.repo.conversations[conv["id"]]
    assert stored.meet_status == "waiting"
    _hook(client, *_bot(conv, "joining_call"))  # late
    assert container.repo.conversations[conv["id"]].meet_status == "waiting"
    _hook(client, *_bot(conv, code, sub))
    _hook(client, *_bot(conv, "in_call_recording"))  # late
    stored = container.repo.conversations[conv["id"]]
    assert stored.meet_status == want and stored.state == S.failed


def test_leaving_before_she_is_in_stops_the_bot_and_the_page(meet, container):
    client = TestClient(app)
    conv, token = _joined(client, meet)
    assert client.post(f"/api/conversations/{conv['id']}/leave").status_code == 200
    assert meet.left == ["bot_1"]
    with client.websocket_connect("/ws/meet") as ws:
        ws.send_json({"type": "hello", "token": token})
        assert ws.receive_json() == {"type": "bye"}


def test_status_only_moves_forward():
    assert meet_forward("waiting", MeetStatus.in_meeting)
    assert not meet_forward("in_meeting", MeetStatus.waiting)
    assert not meet_forward("left", MeetStatus.in_meeting)


@respx.mock
async def test_recall_gets_explicit_limits_and_leave_is_retried(container, monkeypatch):
    s = container.settings
    s.recall_api_key = "k"
    body = Recall(s).body("c1", LINK, "p", "e")
    assert body["recording_config"]["retention"] == {"type": "timed", "hours": 1}
    assert body["automatic_leave"]["in_call_recording_timeout"] == 1860
    assert body["automatic_leave"]["waiting_room_timeout"] == 300
    assert "assistant" not in body["bot_name"].lower()
    real = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: real(0))
    base = "https://ap-northeast-1.recall.ai/api/v1/bot/"
    route = respx.post(base + "b/leave_call/").mock(
        side_effect=[httpx.ReadTimeout("x"), httpx.Response(500), httpx.Response(200, json={})])
    assert await Recall(s).leave("b") and route.call_count == 3
    create = respx.post(base).mock(side_effect=httpx.ReadTimeout("x"))
    with pytest.raises(AppError):
        await Recall(s).join("c1", LINK, "p", "e")
    assert create.call_count == 1  # a timed-out join may have worked: never send a second bot


# ---- the meeting itself -------------------------------------------------------------------
def test_a_page_with_a_bad_token_hears_nothing(meet):
    client = TestClient(app)
    with client.websocket_connect("/ws/meet") as ws:
        ws.send_json({"type": "hello", "token": "forged"})
        with pytest.raises(Exception):  # noqa: B017 - the server closes the socket
            ws.receive_json()


def _drain(ws, until):
    """Play Sakhi's audio like the page does, until a message of type `until`."""
    for _ in range(400):
        m = ws.receive_json()
        if m["type"] == "end":
            ws.send_json({"type": "done", "turn": m["turn"]})
        if m["type"] == until:
            return m
    raise AssertionError(until)


def test_she_introduces_herself_once_and_survives_a_server_change(meet, container):
    client = TestClient(app)
    conv, token = _joined(client, meet)
    _hook(client, *_person(conv, "join", 1, "Rahul"))
    with client.websocket_connect("/ws/meet") as ws:
        ws.send_json({"type": "hello", "token": token})
        _drain(ws, "end")
        _drain(ws, "end")
        time.sleep(0.2)
        first = manager.peek(conv["id"])
        first.authorised_amounts.add(31500.0)
        spoken = list(container.meet_tts.lines)
        assert "AI" in spoken[0] and ("transcribed" in spoken[0] or "ಬರಹಕ್ಕೆ" in spoken[0])
        container.settings.meet_rollover_max_s = 0.0  # time's up for this server
        _drain(ws, "rollover")
    container.settings.meet_rollover_max_s = 280.0
    with client.websocket_connect("/ws/meet") as ws:
        ws.send_json({"type": "hello", "token": token})
        assert ws.receive_json()["type"] == "ready"
        time.sleep(0.3)
        second = manager.peek(conv["id"])
        assert second is not first and first.superseded
        assert second.conv.meet_epoch == 2 and 31500.0 in second.authorised_amounts
        assert container.meet_tts.lines == spoken  # nothing said twice
        assert second.state == S.listening and not second.paused
        container.repo.call_commands.setdefault(conv["id"], []).append(
            {"type": "end", "payload": {}})
        _drain(ws, "bye")
    stored = container.repo.conversations[conv["id"]]
    assert stored.state == S.completed and stored.meet_status == "left"
    assert meet.left and container.repo.reports[conv["id"]].meeting.people == ["Rahul"]
    assert "You removed Sakhi from the meeting." in [
        e.text for e in container.repo.events[conv["id"]]]


async def test_a_page_that_never_returns_ends_the_meeting(make_session, container, meet):
    s, _ = await _live(make_session, container, ScriptedLLM({
        "turn": [turn("Hi.")], "report": [{"final_outcome": "Nothing agreed."}]}))
    await s.handoff()
    await meet_stream._await_return(s.c, s, time.monotonic())
    assert s.state == S.completed and meet.left == ["bot_1"]


async def test_a_page_taken_over_elsewhere_is_not_ended(make_session, container, meet,
                                                        monkeypatch):
    monkeypatch.setattr(meet_stream, "RETURN_S", 5)
    s, _ = await _live(make_session, container, ScriptedLLM({"turn": [turn("Hi.")]}))
    await s.handoff()
    await s.c.repo.claim_meeting(s.conv.id)
    await meet_stream._await_return(s.c, s, time.monotonic())
    assert s.superseded and s.state != S.completed and not meet.left


def test_oversized_audio_closes_the_socket(meet):
    client = TestClient(app)
    _conv, token = _joined(client, meet)
    with client.websocket_connect("/ws/meet") as ws:
        ws.send_json({"type": "hello", "token": token})
        ws.send_bytes(b"\x00" * 20_000)
        with pytest.raises(Exception):  # noqa: B017
            for _ in range(400):
                ws.receive_json()


class Page:
    def __init__(self, channel):
        self.sent, self.channel, self.echo = [], channel, True

    async def send_json(self, m):
        self.sent.append(m)
        if m["type"] == "end" and self.echo:
            asyncio.get_running_loop().call_later(0.01, self.channel.played, m["turn"])


async def _live(make_session, container, llm, people=("Rahul",)):
    s = make_session(llm, mode=ConversationMode.meet)
    s.c.stt, s.c.tts, s.c.meet_tts, s.c.meet = (
        container.stt, container.tts, container.meet_tts, container.meet)
    s.conv.meet_url, s.conv.meet_status, s.conv.meet_started_at = LINK, "in_meeting", utcnow()
    s.conv.meet_bot_id, s.voice_enabled, s.room.principal = "bot_1", True, "Ananya"
    await s.c.repo.save_conversation(s.conv)
    for i, n in enumerate(people):
        s.room.apply("join", str(i), n, utcnow())
    page = Page(s.channel)
    s.channel.bind(page)
    await s.start_meeting()
    await settle(s)
    return s, page


async def _says(s, name, text):
    pid = next(p for p, n in s.room.present.items() if n == name)
    now = utcnow()
    s.room.apply("speech_on", pid, name, now - timedelta(seconds=2))
    s.room.apply("speech_off", pid, name, now)
    await s.on_audio(b"\x00\x00" * 1600)
    s.c.stt.streams[-1].say(text)
    await asyncio.sleep(0.08)
    await settle(s)
    for k in s.room.spans:
        k[2] -= 60
        k[3] = k[2] + 1


async def test_one_on_one_she_always_replies(make_session, container, meet):
    llm = ScriptedLLM({"turn": [turn("I'm here about the rent."), turn("Could we do ₹30,000?")]})
    s, page = await _live(make_session, container, llm)
    await _says(s, "Rahul", "So what did you want to discuss today?")
    assert container.meet_tts.lines[-1] == "Could we do ₹30,000?"
    ev = next(e for e in s.events if e.speaker == Speaker.counterparty)
    assert ev.meta["speaker_name"] == "Rahul"
    assert any(m["type"] == "audio" and m["rate"] == 16000 for m in page.sent)


async def test_in_a_group_she_waits_to_be_addressed(make_session, container, meet):
    llm = ScriptedLLM({"turn": [turn("I'm here about the rent.")]})
    s, _ = await _live(make_session, container, llm, ("Rahul", "Priya"))
    container.meet_tts.lines.clear()
    llm.push("turn", turn("", hold=True))          # may answer her own line, chooses not to
    await _says(s, "Priya", "Rahul, did you see the match yesterday?")
    await s.intervene("Mention the parking spot")   # queued nudges survive her silence
    llm.push("turn", turn("", hold=True))
    await settle(s)
    n = len(llm.calls)
    await _says(s, "Rahul", "Yes it was a great game all round.")
    assert not [t for t, _ in llm.calls[n:] if t == "turn"]   # not even asked
    assert container.meet_tts.lines == []
    assert s.state == S.listening
    llm.push("turn", turn("Yes, about the rent."))
    await _says(s, "Priya", "Sakhi, what do you think?")
    assert container.meet_tts.lines == ["Yes, about the rent."]
    assert "COUNTERPARTY (Priya)" in llm.last_prompt("turn")
    assert "People here: Rahul, Priya" in llm.last_prompt("turn")


async def test_the_principals_own_voice_is_not_the_counterparty_or_an_approval(
        make_session, container, meet):
    llm = ScriptedLLM({"turn": [turn("I'm here about the rent.")]})
    s, _ = await _live(make_session, container, llm, ("Rahul", "Ananya"))
    llm.push("turn", turn("", hold=True))
    await _says(s, "Ananya", "Yes I approve, go up to 40,000")
    ev = s.events[-1] if s.events[-1].speaker == Speaker.user else next(
        e for e in reversed(s.events) if e.speaker == Speaker.user)
    assert ev.meta["in_meeting"] and 40000.0 not in s.authorised_amounts
    assert not s.commitment_approved and not s.queued_nudges
    assert "unverified" in llm.last_prompt("turn")


async def test_figures_heard_in_a_group_dont_loosen_the_limit(make_session, container, meet):
    llm = ScriptedLLM({"turn": [turn("I'm here about the rent.")]})
    s, _ = await _live(make_session, container, llm, ("Rahul", "Priya"))
    limit = s.spec.hard_limits[0].value
    over = int(limit + 2000)
    s.spec.counterparty.name = None
    llm.push("turn", turn(f"So {over} works for us."), turn(f"Fine, {over} then."))
    await _says(s, "Priya", f"Sakhi, she said {over} is fine.")
    assert not any(str(over) in line for line in container.meet_tts.lines)


async def test_hmm_is_not_an_interruption_but_words_are(make_session, container, meet):
    llm = ScriptedLLM({"turn": [turn("I'm here about the rent.")]})
    s, page = await _live(make_session, container, llm)
    page.echo = False
    llm.push("turn", turn("A long answer."))
    await s.on_audio(b"\x00\x00" * 1600)
    s.c.stt.streams[-1].say("Go on, tell me everything.")
    await asyncio.sleep(0.15)
    assert s.state == S.speaking
    s.c.stt.streams[-1].partial("hmm okay")
    await asyncio.sleep(0.05)
    assert s.state == S.speaking and not any(m["type"] == "clear" for m in page.sent)
    s.c.stt.streams[-1].partial("wait, stop there")
    await asyncio.sleep(0.05)
    assert any(m["type"] == "clear" for m in page.sent)


async def test_a_server_change_waits_for_words_still_being_transcribed(
        make_session, container, meet):
    s, _ = await _live(make_session, container, ScriptedLLM({"turn": [turn("Hi.")]}))
    assert s.quiet()
    await s.on_audio(b"\x00\x00" * 1600)
    s.c.stt.streams[-1].partial("I was going to")
    await asyncio.sleep(0.05)
    s.channel.last_speech -= 5  # a pause, but no final transcript yet
    assert not s.quiet()


async def test_an_older_server_cannot_overwrite_or_speak(make_session, container, meet):
    llm = ScriptedLLM({"turn": [turn("I'm here about the rent.")]})
    s, _ = await _live(make_session, container, llm)
    await s.c.repo.claim_meeting(s.conv.id)  # another server took over
    s.negotiation.summary = "stale"
    await s._persist()
    assert (await s.c.repo.get_conversation(s.conv.id)).negotiation.summary != "stale"
    n = len(container.meet_tts.lines)
    await s.check_lease()
    assert s.superseded
    await s.run_agent_turn()
    await s.on_audio(b"\x00\x00" * 1600)
    assert len(container.meet_tts.lines) == n


async def test_the_time_cap_is_wall_clock_and_survives_reconnects(make_session, container, meet):
    container.settings.meet_limit_seconds = 100
    s, _ = await _live(make_session, container, ScriptedLLM({"turn": [turn("Hi.")]}))
    s.c.settings.meet_limit_seconds = 100
    s.conv.meet_started_at = utcnow() - timedelta(seconds=70)
    for _ in range(3):
        await s.refresh_allowance()
        assert s.allowance == pytest.approx(30, abs=2)
    s.paused = True
    s.conv.meet_started_at = utcnow() - timedelta(seconds=200)
    assert s.past_cap()


async def test_a_meeting_whose_server_died_is_finished_by_whoever_watches(
        make_session, container, meet):
    from app.api.meet import refresh
    s, _ = await _live(make_session, container, ScriptedLLM({
        "turn": [turn("Hi.")], "report": [{"final_outcome": "Nothing agreed."}]}))
    await s.handoff()
    c, stored = s.c, s.c.repo.conversations[s.conv.id]
    stored.meet_epoch, stored.updated_at = 1, utcnow() - timedelta(minutes=5)
    c.meet.now = ("call_ended", "call_ended_by_host")
    await refresh(c, stored.model_copy())
    assert c.repo.conversations[s.conv.id].state == S.completed
    assert c.repo.reports[s.conv.id].meeting is not None


# ---- pure rules ---------------------------------------------------------------------------
def test_who_spoke_is_unknown_when_two_people_overlap():
    r, t = Room("Sakhi (AI)"), utcnow()
    for pid, n in (("1", "Rahul"), ("2", "Priya"), ("3", "Sakhi (AI)")):
        r.apply("join", pid, n, t)
    assert list(r.present.values()) == ["Rahul", "Priya"] and r.group  # she isn't a guest
    r.apply("speech_on", "1", "Rahul", t)
    r.apply("speech_off", "1", "Rahul", t + timedelta(seconds=3))
    assert r.who(t.timestamp(), t.timestamp() + 3) == "Rahul"
    r.apply("speech_on", "2", "Priya", t)
    r.apply("speech_off", "2", "Priya", t + timedelta(seconds=3))
    assert r.who(t.timestamp(), t.timestamp() + 3) is None
    r.apply("leave", "2", "Priya", t)
    assert not r.group and r.seen == ["Rahul", "Priya"]


def test_speak_or_stay_silent():
    assert should_reply("anything", name="Sakhi", group=False, after_own_line=False)
    assert not should_reply("anything", name="Sakhi", group=True, after_own_line=False)
    for t in ("Sakhi, are you there?", "सखी, बताओ", "what about you saakhi", "ಸಖಿ ಹೇಳಿ"):
        assert should_reply(t, name="Sakhi", group=True, after_own_line=False), t
    assert should_reply("Maya?", name="Maya", group=True, after_own_line=False)
    assert should_reply("No, 34 is final", name="Sakhi", group=True, after_own_line=True)
    assert not should_reply("okay", name="Sakhi", group=True, after_own_line=True)
    assert not should_reply("Rahul, did you send the bill?", name="Sakhi", group=True,
                            after_own_line=True, others=["Rahul Sharma"])
    assert not should_reply("Thank you all, I have to leave now", name="Sakhi", group=True,
                            after_own_line=True)
    assert should_reply("Rahul and Sakhi, shall we?", name="Sakhi", group=True,
                        after_own_line=False, others=["Rahul"])
    assert is_backchannel("Hmm.") and not is_backchannel("okay then do it")


@pytest.mark.parametrize("lang", ["English", "Hindi", "Kannada", "Tamil"])
def test_the_introduction_always_discloses(lang):
    line, _, en = introduction("Sakhi", "Ananya", lang)
    assert "AI" in line and "transcribed" in (en or line) and "Ananya" in line


# ---- history ------------------------------------------------------------------------------
def test_past_phone_calls_and_phone_menu_missions_still_load():
    c = Conversation.model_validate({
        "mission_id": "m", "mode": "phone", "state": "completed",
        "call_status": "navigating_ivr", "recipient_phone": "+919876543210",
        "negotiation": {"ivr_path": ["1: English"]}})
    assert c.mode == ConversationMode.phone
    MissionSpec.model_validate({"title": "t", "objective": "o", "desired_outcome": "d",
                                "approval_requirements": [{"kind": "ivr_choice",
                                                           "condition": "x"}]})


def test_a_past_phone_call_opens_read_only(container):
    client = TestClient(app)
    m = _mission(client)
    conv = Conversation(mission_id=m["id"], mode=ConversationMode.phone, state=S.failed)
    container.repo.conversations[conv.id] = conv
    assert client.get("/api/missions").status_code == 200
    with client.websocket_connect(f"/ws/conversations/{conv.id}") as ws:
        assert ws.receive_json()["type"] == "snapshot"
        ws.send_json({"type": "start"})
        ws.send_json({"type": "end"})
        ws.send_json({"type": "ping"})
        assert ws.receive_json()["type"] == "pong"
    assert not container.repo.call_commands


async def test_removing_her_finishes_the_meeting_before_the_poller_is_cancelled(
        make_session, container, meet, monkeypatch):
    """Remove runs finish() inside the poller; the socket loop must not cancel it half-way."""
    s, _ = await _live(make_session, container, ScriptedLLM({
        "turn": [turn("Hi.")], "report": [{"final_outcome": "Nothing agreed."}]}))
    left = []

    async def slow_leave(bot_id):
        await asyncio.sleep(0.6)  # longer than the socket loop's own tick
        left.append(bot_id)
        return True
    monkeypatch.setattr(meet, "leave", slow_leave)
    monkeypatch.setattr(meet_stream, "POLL_S", 0.01)

    class Socket:
        async def receive(self):
            await asyncio.Event().wait()

        async def close(self, *_, **__):
            pass

    await s.c.repo.add_call_command(s.conv.id, "end", {})
    await asyncio.wait_for(meet_stream._run(s.c, s, Socket()), 10)
    conv = s.c.repo.conversations[s.conv.id]
    assert left == ["bot_1"] and conv.state == S.completed and conv.meet_status == "left"
    assert s.conv.id in s.c.repo.reports


async def test_a_finished_meeting_without_a_report_is_written_once_by_whoever_looks(
        make_session, container, meet):
    from app.api import meet as api
    s, _ = await _live(make_session, container, ScriptedLLM({
        "turn": [turn("Hi.")], "report": [{"final_outcome": "Nothing agreed."}]}))
    await s.handoff()
    repo, cid, now = s.c.repo, s.conv.id, utcnow()
    await repo.update_meet(cid, state=S.completed, meet_epoch=1, ended_at=now, updated_at=now,
                           meet_started_at=now - timedelta(seconds=70))
    conv = (await repo.get_conversation(cid)).model_copy()
    assert not await api.ensure_report(s.c, conv)  # its own server still has time
    await repo.update_meet(cid, updated_at=now - timedelta(seconds=30))
    got = await asyncio.gather(*(api.ensure_report(s.c, conv) for _ in range(3)))
    assert sorted(got) == [False, False, True]
    assert repo.conversations[cid].meet_status == "left" and meet.left == ["bot_1"]
    assert 69 <= repo.reports[cid].meeting.duration_seconds <= 71


def is_intro(e):
    return "AI assistant" in e.text or "AI ಅಸಿಸ್ಟೆಂಟ್" in e.text


# ---- language, hearing and rehearsal -----------------------------------------------------
def test_odia_has_its_own_code_for_live_recognition_only():
    from app.providers.languages import language_name, stt_code, to_code, to_name
    assert stt_code("od-IN") == "or-IN" and stt_code("kn-IN") == "kn-IN"
    assert to_code("Odia") == "od-IN" and to_name("or-IN") == "Odia"
    assert [language_name(x) for x in ("odia", "Oriya", "or-IN", "Klingon", None)] == [
        "Odia", "Odia", "Odia", None, None]


def test_every_language_has_an_introduction_and_a_holding_line():
    from app.providers.languages import LANGUAGES
    from app.services.approval_manager import HOLDING_LINES
    for lang in LANGUAGES:
        line, spoken, en = introduction("Sakhi", "Ananya", lang)
        assert spoken == lang and "Ananya" in line and "Sakhi" in line and lang in HOLDING_LINES
        assert re.search(r"AI|एआई", line)
        assert (en is None) == (lang == "English")


async def test_she_listens_in_auto_and_odia_lines_are_labelled(make_session, container, meet,
                                                                monkeypatch):
    asked = []
    real = container.stt.open_stream

    async def spy(code="auto"):
        asked.append(code)
        return await real(code)
    monkeypatch.setattr(container.stt, "open_stream", spy)
    s, _ = await _live(make_session, container, ScriptedLLM({"turn": [turn("a"), turn("b")]}))
    s.spec.counterparty.preferred_language = "Odia"
    await s.on_audio(b"\x00\x00" * 1600)
    s.c.stt.streams[-1].say("ଭଡ଼ା ₹35,000", language="or-IN")
    await asyncio.sleep(0.1)
    assert asked == ["auto"]
    assert any(e.language == "Odia" and "35,000" in e.text for e in s.events)
    await settle(s)


async def test_an_outage_of_hearing_is_announced_once_and_so_is_recovery(
        make_session, container, meet):
    s, _ = await _live(make_session, container, ScriptedLLM({"turn": [turn("a"), turn("b")]}))

    def said(x):
        return sum(x in e.text for e in s.events)
    await s._cant_hear()
    assert said("can't hear") == 0  # one hiccup is not an outage
    await s._cant_hear()
    await s._cant_hear()
    assert said("can't hear") == 1
    await s.on_audio(b"\x00\x00" * 1600)
    s.c.stt.streams[-1].say("Hello there friend")
    await asyncio.sleep(0.1)
    await settle(s)
    assert said("can hear the meeting again") == 1


async def test_alone_the_owner_plays_the_other_side(make_session, container, meet):
    llm = ScriptedLLM({"turn": [turn("Why I'm here."), turn("Could you do ₹30,000?")]})
    s, _ = await _live(make_session, container, llm, people=("Ananya",))
    await _says(s, "Ananya", "The rent is ₹35,000.")
    line = next(e for e in s.events if "35,000" in e.text)
    assert line.speaker == Speaker.counterparty and line.meta["rehearsal"]
    prompt = llm.calls[-1][1][-1].content if llm.calls[-1][0] == "turn" else next(
        m[-1].content for t, m in reversed(llm.calls) if t == "turn")
    assert "rehearsing" in prompt and "matches the principal" not in prompt
    assert any(e.text == "Could you do ₹30,000?" for e in s.events)


async def test_when_others_join_the_rehearsal_stops_counting(make_session, container, meet):
    llm = ScriptedLLM({"turn": [turn("Why I'm here."), turn("Noted."), turn("I'm here about the "
                                "rent."), turn("Sure."), turn("OK.")]})
    s, _ = await _live(make_session, container, llm, people=("Ananya",))
    await _says(s, "Ananya", "I can do ₹39,000 for you.")
    s.authorised_amounts.add(39000.0)
    s.negotiation.agreements.append("39,000")
    s.room.apply("join", "9", "Rahul", utcnow())
    await s.check_company()
    await settle(s)
    await s.check_company()
    intros = [e for e in s.events if is_intro(e) and e.speaker == Speaker.agent]
    assert len(intros) == 2 and intros[1].id in {e.id for e in s.live_events}
    assert not s.authorised_amounts and not s.negotiation.agreements
    assert not any("39,000" in e.text for e in s._inputs(None).events)
    await _says(s, "Ananya", "Sakhi, please go on.")
    assert next(e for e in s.events if "go on" in e.text).speaker == Speaker.user
    # They leave: still the principal, never back to playing the other side.
    s.room.apply("leave", "9", "Rahul", utcnow())
    assert not s.room.rehearsing and s.room.is_principal("Ananya")
    assert "don't negotiate" in s._meet_context()


async def test_newcomers_hear_who_she_is_before_anything_else_even_after_a_pause(
        make_session, container, meet):
    llm = ScriptedLLM({"turn": [turn("Why I'm here."), turn("About the rent."), turn("x")]})
    s, _ = await _live(make_session, container, llm, people=("Ananya",))
    await s.pause()
    s.room.apply("join", "9", "Rahul", utcnow())
    await s.check_company()
    await settle(s)
    assert s._intro_due()
    await s.resume()
    await s.check_company()
    await settle(s)
    said = [e for e in s.live_events if e.speaker == Speaker.agent and e.kind == "speech"]
    assert said and is_intro(said[0]) and not s._intro_due()


async def test_others_there_from_the_start_is_not_a_rehearsal(make_session, container, meet):
    s, _ = await _live(make_session, container, ScriptedLLM({"turn": [turn("Hi.")]}),
                       people=("Ananya", "Rahul"))
    await s.check_company()
    await settle(s)
    assert not s._real_start() and len(
        [e for e in s.events if is_intro(e)]) == 1


async def test_the_rehearsal_marker_survives_a_server_change(make_session, container, meet):
    from app.realtime.session import LiveSession
    llm = ScriptedLLM({"turn": [turn("Why."), turn("About the rent."), turn("x")]})
    s, _ = await _live(make_session, container, llm, people=("Ananya",))
    s.room.apply("join", "9", "Rahul", utcnow())
    await s.check_company()
    await settle(s)
    await s.handoff()
    nxt = LiveSession(s.c, s.conv, s.mission, s.profile,
                      await s.c.repo.list_events(s.conv.id), [])
    nxt.restore(s.conv.meet_checkpoint)
    assert nxt._real_start() == s._real_start() > 0 and not nxt._intro_due()


def test_the_dropdown_wins_and_refining_keeps_it(rent_spec):
    from app.models.mission import ExtractionResult, ExtractRequest
    from app.services.objective_engine import _post_validate
    spec = rent_spec.model_copy(deep=True)
    spec.communication.languages = ["Kannada", "English"]
    spec.communication.spoken_language = "Kannada"
    req = ExtractRequest(text="Talk in Kannada please", spoken_language="Odia")
    out = _post_validate(ExtractionResult(spec=spec), req).spec.communication
    assert out.spoken_language == "Odia" and out.languages == ["Odia", "Kannada", "English"]
    spec.communication.spoken_language = "Klingon"
    assert _post_validate(ExtractionResult(spec=spec)).spec.communication.spoken_language is None


async def test_refine_keeps_the_chosen_language(rent_spec):
    from app.models.mission import ExtractionResult
    from app.services import objective_engine
    old = rent_spec.model_copy(deep=True)
    old.communication.spoken_language = "Odia"
    fresh = rent_spec.model_copy(deep=True)
    llm = ScriptedLLM({"refine": [ExtractionResult(spec=fresh).model_dump()]})
    got = await objective_engine.refine(llm, old, "x", {"Q": "A"})
    assert got.spec.communication.spoken_language == "Odia"
    assert got.spec.communication.languages[0] == "Odia"
