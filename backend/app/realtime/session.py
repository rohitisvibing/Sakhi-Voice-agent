"""LiveSession: one conversation's runtime state, shared by text and voice.

Everything a client can do (speak, type an instruction, approve, pause, take over) goes
through this object, so there is exactly one context per conversation: one transcript,
one negotiation state, one approval queue and one state machine.
"""

import asyncio
import base64
import contextlib
import logging
import re
import time
from collections.abc import Awaitable, Callable, Coroutine
from datetime import datetime
from typing import Any

from app.core.deps import Container
from app.core.errors import AppError, ErrorKind
from app.models.common import utcnow
from app.models.conversation import (
    Approval,
    ApprovalDecision,
    ApprovalStatus,
    Conversation,
    ConversationMode,
    ConversationState,
    NegotiationState,
    can_transition,
)
from app.models.engine import TurnPlan
from app.models.mission import (
    DEFAULT_AGENT_NAME,
    Mission,
    MissionStatus,
    agent_name,
)
from app.models.principal import PrincipalProfile
from app.models.report import MeetingSummary
from app.models.transcript import EventKind, Speaker, TranscriptEvent
from app.providers.languages import to_code, to_name
from app.providers.meet.recall import BOT_NAME
from app.providers.stt.base import STTStream
from app.providers.tts.base import Voice
from app.services import approval_manager, billing, outcome_analyzer, simulator
from app.services.conversation_manager import (
    TurnInputs,
    merge_delta,
    plan_turn,
    update_state,
)
from app.services.meeting import Room, introduction, is_backchannel, is_named, should_reply
from app.services.policy_guard import extract_amounts
from app.telemetry import recorder as telemetry

from .audio_buffer import AudioBuffer
from .counterparty import BrowserMicChannel, CounterpartyChannel, SimulatedChannel
from .meet_channel import MeetChannel

log = logging.getLogger(__name__)
S = ConversationState
Sink = Callable[[dict], Awaitable[None]]

NUDGE_DIRECTIVE = (
    "The principal just sent a new instruction (see NEW FROM THE PRINCIPAL). If it asks you to "
    "say or ask something, do it now in one natural line without mentioning the instruction. "
    "If it is only guidance and there is nothing worth saying right now, holding is allowed: "
    "set hold=true and leave response_text empty.")
GROUP_DIRECTIVE = (
    "Several people are here and the last line did not use your name. Decide who it was for.\n"
    "ANSWER IT if it responds to what you said (accepting, rejecting, countering, asking what "
    "you want or mean), or if it is about your mission and comes from the person you came to "
    "talk to: they expect a reply from you.\n"
    "Otherwise (people talking to each other, another topic, a goodbye to the room) set "
    "hold=true and response_text=\"\", and never comment on that conversation.")
NEWCOMER_DIRECTIVE = (
    "Someone new has joined and you have just introduced yourself and said the conversation is "
    "transcribed. Don't repeat that or mention the rehearsal. Say in one or two sentences why "
    "you're here, then let them speak.")
TAKEOVER_RE = re.compile(r"\b(take over|let me (talk|speak|handle))\b", re.IGNORECASE)
# Only a bare command pauses ("pause", "stop now", "wait a moment"); "Stop, don't mention X"
# is a nudge.
PAUSE_RE = re.compile(
    r"^\s*(pause|stop|hold on|wait)(\s+(please|now|a (sec|second|moment|minute)|"
    r"for a (sec|second|moment|minute)))?\s*[.!]*\s*$", re.IGNORECASE)
MAX_INSTRUCTIONS = 8
# Talk time is metered only while the call is live (not paused, not awaiting you).
_METERED = {ConversationState.connecting, ConversationState.listening,
            ConversationState.thinking, ConversationState.speaking,
            ConversationState.interrupted}
_METER_TICK_S = 5.0
# Out of talk time: let the goodbye land, then hang up regardless. Short allowances (the trial)
# get a proportionally short grace, so it never becomes free extra minutes.
_OVERRUN_GRACE_S = 45.0
_OVERRUN_GRACE_MIN_S = 15.0
_OVERRUN_GRACE_SHARE = 0.15


def overrun_grace(allowance: float) -> float:
    return max(_OVERRUN_GRACE_MIN_S, min(_OVERRUN_GRACE_S, allowance * _OVERRUN_GRACE_SHARE))
WRAP_UP_DIRECTIVE = (
    "Talk time is up. Close the conversation now, politely and briefly: say you need to stop here "
    "and that the principal will follow up. Make no new offers. Set end_conversation=true.")
_SAYS_AI = re.compile(r"\b(ai|a\.i\.|artificial intelligence)\b|ಎಐ|एआई|ஏஐ|ఏఐ", re.IGNORECASE)
# Sakhi as written in the scripts an opening may use.
_SAKHI_SCRIPTS = ("सखी", "सखि", "ಸಖಿ", "சகி", "సఖి", "সখী", "ସଖୀ", "ସାଖୀ", "ସାଖି", "സഖി", "સખી", "ਸਖੀ")


def _names_agent(opening: str, name: str) -> bool:
    if name.casefold() in opening.casefold():
        return True
    return name == DEFAULT_AGENT_NAME and any(s in opening for s in _SAKHI_SCRIPTS)


class LiveSession:
    def __init__(self, c: Container, conv: Conversation, mission: Mission,
                 profile: PrincipalProfile, events: list[TranscriptEvent],
                 approvals: list[Approval]) -> None:
        self.c = c
        self.llm = c.llm
        self.conv = conv
        self.mission = mission
        self.profile = profile
        self.events = events
        self.approvals: dict[str, Approval] = {a.id: a for a in approvals}
        self.pending_plans: dict[str, TurnPlan] = {}
        self.negotiation = conv.negotiation
        self.state: ConversationState = conv.state
        self.channel: CounterpartyChannel = (
            SimulatedChannel() if conv.mode == ConversationMode.simulated
            else MeetChannel() if conv.mode == ConversationMode.meet
            else BrowserMicChannel())
        self.meet = conv.mode == ConversationMode.meet
        self.room = Room(BOT_NAME, conv.meet_principal_name)
        self._room_seq = 0
        self.superseded = False   # another server holds this meeting now
        self.handed_off = False   # state saved; the page was told to reconnect
        self._needs_reply = False
        self._utt_start: dict[str, float] = {}
        self.call_capped = False  # the meeting limit, not the plan, is what ran out
        # (event id or None, text). Nudges stay "queued" until a spoken line has used them.
        self.instructions: list[tuple[str | None, str]] = [
            (e.id, e.text) for e in events if e.kind == EventKind.instruction]
        self.queued_nudges: list[str] = [
            e.id for e in events
            if e.kind == EventKind.instruction and e.meta.get("status") == "queued"]
        self._turn_args: tuple[str | None, bool] = (None, False)
        self.approved_disclosures: dict[str, str] = {}
        self.authorised_amounts: set[float] = set()
        self.commitment_approved = bool(self.negotiation.commitments)
        self.turn_no = sum(1 for e in events if e.speaker == Speaker.agent)
        self.paused = conv.state == S.paused
        self.takeover_active = False
        self.muted = False
        # After the current line finishes: None, "nudge" (may hold) or "reply" (must answer).
        self.respond_after_speech: str | None = None
        self.sinks: set[Sink] = set()
        self.task: asyncio.Task | None = None
        self.task_kind: str | None = None
        self.playback: dict[str, asyncio.Event] = {}
        self.stt: STTStream | None = None
        self.stt_task: asyncio.Task | None = None
        self.stt_retry_at = 0.0
        self.deaf = False
        self._hearing_failed_at: float | None = None
        # Telemetry: when the other side stopped speaking (epoch ms), for response latency.
        self._turn_from: tuple[float, str] | None = None
        self._vad: dict[Any, dict] = {}   # Sarvam utterance -> VAD and partial timings
        self._vad_end: dict[str, float] = {}  # our utterance id -> when its speech ended
        self.speaking_turn: str | None = None
        self.report_task: asyncio.Task | None = None
        self.finish_done = False
        self._persist_lock = asyncio.Lock()
        self._bg: set[asyncio.Task] = set()
        self.voice_enabled = conv.voice_enabled and c.voice_available
        # Billing: seconds this call may still use (None = unmetered), set by refresh_allowance.
        self.allowance: float | None = None
        self._talk = float(conv.talk_seconds)
        self._talk_base = self._talk
        self._live_since: float | None = None
        self._meter_task: asyncio.Task | None = None
        self.out_of_time = False
        self._wrapping = False  # the goodbye line is being said
        self._grace = _OVERRUN_GRACE_S
        self.pace_text = c.settings.text_pacing  # in text-only mode, pause roughly as long as reading takes
        # Negotiation notes are updated off the critical path, while a line is being spoken.
        self._state_task: asyncio.Task | None = None
        # Practice mode: the other side's next line (and the agent's answer to it) are worked
        # out while the current line plays. Anything that changes the conversation drops them.
        self.speculate = c.settings.speculate and conv.mode == ConversationMode.simulated
        self._spec_sim: asyncio.Task | None = None
        self._spec_agent: asyncio.Task | None = None
        self._prerender: AudioBuffer | None = None
        self._heard_at: float | None = None  # when the latest line finished playing

    # ---- rehearsal (meetings): alone with her, the principal plays the other side ---------
    def _real_start(self) -> int:
        """Index of the line where others joined and the real conversation began (or 0)."""
        return next((i + 1 for i in range(len(self.events) - 1, -1, -1)
                     if self.events[i].meta.get("real_start")), 0) if self.meet else 0

    @property
    def live_events(self) -> list[TranscriptEvent]:
        """What counts: everything, or what followed a rehearsal."""
        return self.events[self._real_start():]

    async def check_company(self) -> None:
        """Someone else has joined a rehearsal: start afresh, and tell them who she is."""
        if self.handed_off or self.superseded or self.state in (S.completed, S.failed):
            return
        if not self._real_start() and self.room.met_others and any(
                e.meta.get("rehearsal") for e in self.events):
            await self._cancel_task()
            self._drop_speculation()
            if self._state_task:
                self._state_task.cancel()
                self._state_task = None
            for a in self.approvals.values():
                if a.status == ApprovalStatus.pending:
                    a.status = ApprovalStatus.rejected
                    self._bg_task(self._save_approval(a))
                    await self.emit({"type": "approval.resolved",
                                     "approval": a.model_dump(mode="json")})
            # Nothing said or granted while rehearsing carries over, only your typed guidance.
            self.pending_plans.clear()
            self.approved_disclosures.clear()
            self.authorised_amounts.clear()
            self.instructions = [(i, t) for i, t in self.instructions if i is not None]
            self.commitment_approved = False
            self.negotiation = NegotiationState()
            self._needs_reply, self.respond_after_speech = False, None
            await self.system("Others joined. What came before was a rehearsal and doesn't count.",
                              real_start=True)
            await self.emit_negotiation()
            await self._persist()
        if self._intro_due() and not (self.paused or self.takeover_active) and not (
                self.task and not self.task.done()):
            self.schedule(self._introduce(NEWCOMER_DIRECTIVE), kind="agent")

    def _intro_due(self) -> bool:
        """After a rehearsal, the people who joined haven't been told who she is yet."""
        return bool(self._real_start()) and not any(
            e.kind == EventKind.speech and e.speaker == Speaker.agent for e in self.live_events)

    # ---- plumbing ------------------------------------------------------------------------
    @property
    def spec(self):
        return self.mission.spec

    def attach(self, sink: Sink) -> None:
        self.sinks.add(sink)

    def detach(self, sink: Sink) -> None:
        self.sinks.discard(sink)

    async def emit(self, msg: dict) -> None:
        dead = []
        for sink in list(self.sinks):
            try:
                await sink(msg)
            except Exception:  # noqa: BLE001 - a broken socket must not break the session
                dead.append(sink)
        for d in dead:
            self.sinks.discard(d)

    def _bg_task(self, coro: Coroutine) -> None:
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    async def _persist(self) -> None:
        if self.superseded:
            return
        async with self._persist_lock:
            if self.meet:
                self.conv.meet_checkpoint = self.checkpoint()
            self.conv.state = self.state
            self.conv.negotiation = self.negotiation
            self.conv.updated_at = utcnow()
            try:
                await self.c.repo.save_conversation(self.conv)
            except Exception as e:  # noqa: BLE001
                log.warning("persist conversation failed: %s", e)

    # ---- talk-time meter --------------------------------------------------------------
    def talk_used(self) -> float:
        live = time.monotonic() - self._live_since if self._live_since is not None else 0.0
        return self._talk + live

    def _meter(self, new: ConversationState) -> None:
        now = time.monotonic()
        if self._live_since is not None and new not in _METERED:
            self._talk += now - self._live_since
            self._live_since = None
        elif self._live_since is None and new in _METERED:
            self._live_since = now
            if self.allowance is not None and (self._meter_task is None
                                               or self._meter_task.done()):
                self._meter_task = asyncio.create_task(self._watch_meter())
        self.conv.talk_seconds = int(self.talk_used())

    def time_left(self) -> float | None:
        if self.allowance is None:
            return None
        return self.allowance - (self.talk_used() - self._talk_base)

    async def refresh_allowance(self) -> None:
        """Re-read what this call may use (after subscribing, or a new period)."""
        self.conv.talk_seconds = int(self.talk_used())
        await self._persist()
        self.allowance = await billing.remaining_seconds(self.c, self.mission)
        if self.meet:
            # Wall clock since she joined, so a reconnect or a pause never extends it.
            cap = float(self.c.settings.meet_limit_seconds) - self._meeting_age()
            self.call_capped = self.allowance is None or cap < self.allowance
            self.allowance = cap if self.allowance is None else min(self.allowance, cap)
        self._grace = overrun_grace(self.allowance or 0.0)
        self._talk_base = self.talk_used()
        self.out_of_time = self.allowance is not None and self.allowance <= 0

    async def _watch_meter(self) -> None:
        ticks = 0
        while self._live_since is not None and self.state not in (S.completed, S.failed):
            await asyncio.sleep(_METER_TICK_S)
            ticks += 1
            self.conv.talk_seconds = int(self.talk_used())
            if ticks % 6 == 0:
                self._bg_task(self._persist())
            left = self.time_left()
            if left is None or left > 0:
                continue
            if not self.out_of_time:
                self.out_of_time = True
                log.info("talk time used up in %s", self.conv.id)
                if self.state == S.listening and self.task_kind != "agent":
                    self.schedule(self.run_agent_turn(directive=WRAP_UP_DIRECTIVE), kind="agent")
            elif left < -self._grace:
                await self.end_out_of_time()
                return

    async def set_state(self, new: ConversationState) -> None:
        if new == self.state:
            return
        if not can_transition(self.state, new):
            log.warning("unexpected transition %s -> %s", self.state, new)
        self._meter(new)
        self.state = new
        await self.emit(self.state_msg())
        self._bg_task(self._persist())

    async def set_state_listening(self) -> None:
        if self.takeover_active or self.paused:
            await self.set_state(S.paused)
        else:
            await self.set_state(S.listening)

    def state_msg(self) -> dict:
        msg = {"type": "state", "state": self.state.value, "paused": self.paused,
               "takeover": self.takeover_active, "muted": self.muted,
               "voice": self.voice_enabled, "demo": self.c.demo}
        if self.meet:
            msg["meet_status"] = self.conv.meet_status
            msg["people"] = list(self.room.present.values())
        return msg

    async def add_event(self, event: TranscriptEvent) -> TranscriptEvent:
        self.events.append(event)
        await self.emit({"type": "transcript.final", "event": event.model_dump(mode="json")})
        self._bg_task(self._save_event(event))
        return event

    async def _save_event(self, event: TranscriptEvent) -> None:
        try:
            await self.c.repo.add_event(event)
        except Exception as e:  # noqa: BLE001
            log.warning("persist event failed: %s", e)

    async def _save_event_meta(self, event: TranscriptEvent) -> None:
        """Best effort: event rows are append-only; re-insert is skipped on conflict."""
        save = getattr(self.c.repo, "update_event_meta", None)
        if save:
            try:
                await save(event.id, event.meta)
            except Exception as e:  # noqa: BLE001
                log.warning("persist event meta failed: %s", e)

    async def _nudge_status(self, ids: list[str], status: str, applied_in: str | None = None
                            ) -> None:
        for e in self.events:
            if e.id in ids:
                e.meta["status"] = status
                if applied_in:
                    e.meta["applied_in"] = applied_in
                await self.emit({"type": "instruction.status", "id": e.id, "status": status,
                                 "applied_in": applied_in})
                self._bg_task(self._save_event_meta(e))
        self.queued_nudges = [i for i in self.queued_nudges if i not in ids]

    async def system(self, text: str, **meta) -> None:
        await self.add_event(TranscriptEvent(conversation_id=self.conv.id, speaker=Speaker.system,
                                             kind=EventKind.event, text=text, meta=meta))

    async def emit_negotiation(self) -> None:
        await self.emit({"type": "negotiation_state",
                         "negotiation": self.negotiation.model_dump(mode="json")})
        self._bg_task(self._persist())

    async def error(self, err: AppError | str, *, fatal: bool = False) -> None:
        payload = err.to_dict() if isinstance(err, AppError) else {
            "kind": "upstream", "message": err, "retryable": False}
        payload["fatal"] = fatal
        telemetry.get().record(
            "orchestration", f"error: {payload.get('kind')}", start=telemetry.now_ms(),
            status="error", provider=(payload.get("provider") or None),
            error=str(payload.get("message") or ""),
            attrs={"kind": payload.get("kind"), "retryable": payload.get("retryable"),
                   "fatal": fatal})
        await self.emit({"type": "error", "error": payload})

    def schedule(self, coro: Coroutine, kind: str) -> None:
        current = asyncio.current_task()
        if self.task and not self.task.done() and self.task is not current:
            self.task.cancel()
        self.task_kind = kind
        self.task = asyncio.create_task(self._run_guarded(coro, kind))

    async def _run_guarded(self, coro: Coroutine, kind: str) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except AppError as e:
            log.warning("%s task failed: %s", kind, e.message)
            await self.error(e)
            await self.system(f"{e.message}", error=e.kind.value)
            if self.state not in (S.completed, S.failed):
                if e.kind in (ErrorKind.missing_key, ErrorKind.auth_failed,
                              ErrorKind.quota_exhausted):
                    self.paused = True
                    await self.set_state(S.paused)
                else:
                    await self.set_state_listening()
        except Exception as e:
            log.exception("%s task crashed", kind)
            await self.error(f"Unexpected error: {e}")
            if self.state not in (S.completed, S.failed):
                self.paused = True
                await self.set_state(S.paused)

    async def _cancel_task(self) -> None:
        if self.task and not self.task.done() and self.task is not asyncio.current_task():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.task
        self.task = None

    def snapshot(self) -> dict:
        return {
            "type": "snapshot",
            "conversation": self.conv.model_dump(mode="json")
            | {"state": self.state.value, "negotiation": self.negotiation.model_dump(mode="json")},
            "mission": {"id": self.mission.id, "title": self.spec.title,
                        "spec": self.spec.model_dump(mode="json")},
            "events": [e.model_dump(mode="json") for e in self.events],
            "approvals": [a.model_dump(mode="json") for a in self.approvals.values()],
            **{k: v for k, v in self.state_msg().items() if k != "type"},
            "state": self.state.value,
        }

    # ---- speech output -------------------------------------------------------------------
    def _voice_for(self, speaker: Speaker, language: str | None) -> Voice:
        s = self.c.settings
        name = (s.sarvam_tts_counterparty_speaker if speaker == Speaker.counterparty
                else s.sarvam_tts_agent_speaker)
        return Voice(speaker=name, language_code=to_code(language))

    async def speak(self, speaker: Speaker, text: str, language: str | None, *,
                    event: TranscriptEvent | None = None, audio: AudioBuffer | None = None,
                    en: str | None = None,
                    on_added: Callable[[], None] | None = None) -> TranscriptEvent:
        """Say a line: add it to the transcript, then play it (or pre-rendered `audio`)."""
        if event is None:
            event = TranscriptEvent(conversation_id=self.conv.id, speaker=speaker, text=text,
                                    language=language, source="voice" if self.voice_enabled
                                    else "text")
        if speaker == Speaker.counterparty:
            telemetry.get().set_turn(event.id)  # the simulated other side's line opens a turn
        if en and en.strip() and en.strip() != event.text.strip():
            event.meta["en"] = en.strip()
        await self.add_event(event)
        if event.kind == EventKind.speech and self._needs_english(event):
            self._bg_task(self._translate(event))
        if on_added:
            on_added()
        await self.set_state(S.speaking if speaker in (Speaker.agent, Speaker.user)
                             else S.listening)
        self.speaking_turn = event.id
        try:
            await self._play(event, speaker, audio)
        except asyncio.CancelledError:
            event.meta["interrupted"] = True
            await self.emit({"type": "audio.stop", "turn_id": event.id})
            await self.emit({"type": "transcript.update", "id": event.id, "meta": event.meta})
            self._bg_task(self._save_event_meta(event))
            raise
        finally:
            self.speaking_turn = None
            self.playback.pop(event.id, None)
        return event

    async def _play(self, event: TranscriptEvent, speaker: Speaker,
                    audio: AudioBuffer | None = None) -> None:
        reading_time = min(6.0, max(1.2, len(event.text) * 0.045)) if self.pace_text else 0
        if self.channel.handles_audio:
            try:
                await self.channel.play(self, event, self._voice_for(speaker, event.language))
            except AppError as e:
                await self.error(e)
                if e.kind == ErrorKind.unsupported_language:
                    await self.system(f"{e.message} Showing text only for this line.")
            return
        if not (self.voice_enabled and self.sinks):
            # Text only: the line is "heard" as it appears; no speech stages exist.
            pb = self.audio_spans(event, speaker, text_only=True)
            pb.first_audio()
            try:
                await asyncio.sleep(reading_time if self.sinks else 0)
            except asyncio.CancelledError:
                pb.done(cancelled=True)
                raise
            pb.done()
            return
        voice = self._voice_for(speaker, event.language)
        tts = self.c.tts
        done = asyncio.Event()
        self.playback[event.id] = done
        total, seq, first_at = 0, 0, None
        started = time.monotonic()
        pb = self.audio_spans(event, speaker, voice=voice, provider=self.c.tts.name,
                              prerendered=audio is not None)

        async def chunks():
            if audio is not None:
                try:
                    async for pcm in audio:
                        yield pcm
                    return
                except Exception as e:  # noqa: BLE001 - render it live instead
                    log.warning("pre-rendered audio unusable (%s); rendering now", e)
            async for pcm in tts.synthesize(event.text, voice):
                yield pcm

        try:
            async for pcm in chunks():
                if first_at is None:
                    first_at = time.monotonic()
                    self._log_gap(speaker, (first_at - started) * 1000,
                                  prerendered=audio is not None)
                    pb.first_audio()
                total += len(pcm)
                await self.emit({"type": "audio", "turn_id": event.id, "speaker": speaker.value,
                                 "seq": seq, "sample_rate": tts.sample_rate,
                                 "data": base64.b64encode(pcm).decode()})
                seq += 1
        except AppError as e:
            pb.synth_done(error=e.message)
            await self.error(e)
            if e.kind == ErrorKind.unsupported_language:
                await self.system(f"{e.message} Showing text only for this line.")
            await asyncio.sleep(reading_time)
            return
        except asyncio.CancelledError:
            pb.synth_done(cancelled=True, audio_s=total / 2 / tts.sample_rate)
            pb.done(cancelled=True)
            raise
        await self.emit({"type": "audio.end", "turn_id": event.id})
        duration = total / 2 / tts.sample_rate
        pb.synth_done(audio_s=duration)
        elapsed = time.monotonic() - (first_at or time.monotonic())
        try:
            await asyncio.wait_for(done.wait(), timeout=max(0.5, duration - elapsed) + 4)
            pb.done(confirmed=True)
        except TimeoutError:
            pb.done(confirmed=False)
        except asyncio.CancelledError:
            pb.done(cancelled=True)
            raise

    def bind_telemetry(self) -> None:
        """Spans recorded from this task on belong to this conversation. Private profile
        values (never share / ask me first) are scrubbed from anything stored."""
        from app.models.principal import Disclosure
        secrets = [f.value for f in self.profile.fields
                   if f.value and f.disclosure in (Disclosure.never, Disclosure.approval)]
        telemetry.get().bind(self.conv.id, agent_id=self.mission.id,
                             session_id=str(self.conv.meet_epoch) if self.meet else None,
                             secrets=secrets)

    def audio_spans(self, event: TranscriptEvent, speaker: Speaker, **kw) -> "AudioSpans":
        return AudioSpans(self, event, speaker, **kw)

    def _log_gap(self, speaker: Speaker, tts_ms: float, *, prerendered: bool) -> None:
        """Latency: time to first audio, and the silence since the previous line ended."""
        gap = (time.monotonic() - self._heard_at) * 1000 if self._heard_at else None
        log.info("latency %s: tts_first_audio=%.0fms%s%s", speaker.value, tts_ms,
                 " (pre-rendered)" if prerendered else "",
                 f" gap_since_previous_line={gap:.0f}ms" if gap is not None else "")

    def playback_done(self, turn_id: str) -> None:
        self._heard_at = time.monotonic()
        ev = self.playback.get(turn_id)
        if ev:
            ev.set()

    # ---- lifecycle -----------------------------------------------------------------------
    async def end_out_of_time(self) -> None:
        """Hang up because talk time ran out. On the free trial, ask them to subscribe now."""
        if self.call_capped:
            await self.finish("Reached the 30-minute meeting limit.")
            return
        await self.finish("Talk time used up.")
        if billing.enabled(self.c) and not await billing.active_subscription(
                self.c, self.mission.principal_id):
            await self.error(billing.needs_subscription())

    async def _has_time(self) -> bool:
        """Before (re)starting a metered call: is there talk time left?"""
        await self.refresh_allowance()
        if not self.out_of_time:
            return True
        try:
            await billing.check_can_start_call(self.c, self.mission)
        except AppError as e:
            await self.error(e)
        return False

    async def start(self) -> None:
        if self.state in (S.completed,):
            return
        if not await self._has_time():
            return
        if self.events:  # already started: treat as resume
            await self.resume()
            return
        await self.set_state(S.connecting)
        self.schedule(self._open(), kind="agent")

    # ---- google meet ---------------------------------------------------------------------
    def _meeting_age(self) -> float:
        at = self.conv.meet_started_at
        return ((self.conv.ended_at or utcnow()) - at).total_seconds() if at else 0.0

    def past_cap(self) -> bool:
        """A hard stop that also counts pauses: a bot in a meeting costs money."""
        return self._meeting_age() > self.c.settings.meet_limit_seconds + 45

    def checkpoint(self) -> dict:
        """What another server needs to carry on (beyond the saved row, events, approvals)."""
        return {
            "plans": {k: p.model_dump(mode="json") for k, p in self.pending_plans.items()},
            "disclosures": dict(self.approved_disclosures),
            "amounts": sorted(self.authorised_amounts),
            "instructions": [t for i, t in self.instructions if i is None],
            "takeover": self.takeover_active, "muted": self.muted, "paused": self.paused,
            "respond": self.respond_after_speech, "needs_reply": self._needs_reply,
            "talk": self.talk_used(),
        }

    def restore(self, data: dict | None) -> None:
        d = data or {}
        self.pending_plans = {k: TurnPlan.model_validate(v)
                              for k, v in (d.get("plans") or {}).items()}
        self.approved_disclosures = dict(d.get("disclosures") or {})
        self.authorised_amounts = set(d.get("amounts") or [])
        self.instructions += [(None, t) for t in d.get("instructions") or []]
        self.takeover_active = bool(d.get("takeover"))
        self.muted = bool(d.get("muted"))
        self.paused = bool(d.get("paused"))
        self.respond_after_speech = d.get("respond")
        self._needs_reply = bool(d.get("needs_reply"))
        self._talk = max(self._talk, float(d.get("talk") or 0.0))
        self._talk_base = self._talk

    async def start_meeting(self) -> None:
        """The page is connected: open the meeting, or carry on from another server."""
        if self.state in (S.completed, S.failed):
            return
        if not await self._has_time():
            await self.finish("No talk time left for this meeting.")
            return
        speech = [e for e in self.events if e.kind == EventKind.speech]
        if not any(e.speaker == Speaker.agent for e in speech):
            await self.set_state(S.connecting)
            self.schedule(self._open_meeting(), kind="agent")
            return
        # Resumed: no second opening, no repeated line. The meter restarts with the new state.
        if any(a.status == ApprovalStatus.pending for a in self.approvals.values()):
            self.state = S.awaiting_approval
        elif self.paused or self.takeover_active:
            self.state = S.paused
        else:
            self.state = S.listening
            self._meter(S.listening)
            follow, self.respond_after_speech = self.respond_after_speech, None
            if self._needs_reply or follow == "reply":
                self.schedule(self.handle_counterparty_turn(), kind="agent")
            elif self.queued_nudges:
                self.schedule(self.run_agent_turn(directive=NUDGE_DIRECTIVE, allow_hold=True),
                              kind="agent")
        await self.emit(self.state_msg())
        await self._persist()

    async def _open_meeting(self) -> None:
        self.c.tts.warm()
        await self.channel.prepare(self)
        self.mission.status = MissionStatus.active
        self._bg_task(self._save_mission())
        await self.system("Sakhi joined the meeting", **(
            {"rehearsal": True} if self.room.rehearsing else {}))
        await self._introduce(
            "You have just introduced yourself and said the conversation is "
            "transcribed. Don't repeat that. In one or two sentences say why you're "
            "here, then let them speak. You joined a meeting: don't say you are "
            "calling or thank them for the call.")

    async def _introduce(self, then: str) -> None:
        field = next((f for f in (self.profile.field(k) for k in ("preferred_name", "full_name"))
                      if f and f.value and f.disclosure.value in ("always", "relevant")), None)
        who = field.value if field and field.value else None
        langs = self.spec.communication.languages
        lang = (self.spec.communication.spoken_language
                or self.spec.counterparty.preferred_language
                or (langs[0] if langs else "English"))
        line, spoken, en = introduction(agent_name(self.spec), who, lang)
        self.turn_no += 1
        await self.speak(Speaker.agent, line, spoken, en=en)
        await self.run_agent_turn(directive=then)

    def _meet_context(self) -> str | None:
        if not self.meet:
            return None
        if self.room.rehearsing:
            return (f"People here: {self.room.principal}, alone with you. The principal is "
                    "rehearsing and plays the other side: talk to them exactly as you would to "
                    "the person you came for. Treat what they say as that person's words, and "
                    "never say you are waiting for someone else.")
        people = [f"{n} (matches the principal's name)" if self.room.is_principal(n) else n
                  for n in self.room.present.values()]
        return ("People here: " + (", ".join(people) or "unknown") + ". " + (
            "Several people: speak only when it's for you, and keep it short."
            if self.room.group else "One other person: "
            + ("the principal; the others have left. Answer them briefly and don't negotiate "
               "with them." if people and self.room.is_principal(
                   next(iter(self.room.present.values())))
               else "an ordinary conversation.")))

    async def poll_room(self) -> None:
        before = list(self.room.present.values())
        for e in await self.c.repo.meet_events_since(self.conv.id, self._room_seq):
            self._room_seq = e["seq"]
            at = e["at"] if isinstance(e["at"], datetime) else datetime.fromisoformat(e["at"])
            self.room.apply(e["kind"], e["participant_id"], e.get("name"), at)
        if list(self.room.present.values()) != before:
            await self.emit(self.state_msg())

    async def _attribute(self, uid: str | None) -> tuple[Speaker, dict]:
        """Who said the line that just ended. The sound reaches us about 0.3 s late."""
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.poll_room(), 1.0)
        now = time.time()
        start = self._utt_start.pop(uid, now - 2.0) if uid else now - 2.0
        name = self.room.who(start - 1.3, now - 0.3)
        meta = {"speaker_name": name or "Someone", "group": self.room.group}
        if self.room.is_principal(name):
            return Speaker.user, meta | {"in_meeting": True}
        if self.room.rehearsing:
            meta["rehearsal"] = True
        return Speaker.counterparty, meta

    async def _meeting_line(self, event: TranscriptEvent, after_own: bool) -> None:
        name = agent_name(self.spec)
        speaking = self.task_kind == "agent" and self.task and not self.task.done() \
            and self.state == S.speaking
        if speaking and is_backchannel(event.text):
            return
        if not should_reply(event.text, name=name, group=self.room.group,
                            after_own_line=after_own,
                            others=[n for n in self.room.present.values()
                                    if n != event.meta.get("speaker_name")]):
            if not self.paused and (self._state_task is None or self._state_task.done()):
                self._start_state_update()  # not for her: listen and take notes
            return
        self._needs_reply = True
        if speaking:
            self.respond_after_speech = "reply"
            return
        self.schedule(self._settle_and_reply(is_named(event.text, name)), kind="agent")

    async def _settle_and_reply(self, named: bool) -> None:
        assert isinstance(self.channel, MeetChannel)
        await self.channel.settle()
        if named and not (self.paused or self.takeover_active
                          or self.state == S.awaiting_approval):
            await self.run_agent_turn()  # called by name: she answers
        else:
            await self.handle_counterparty_turn()

    def quiet(self) -> bool:
        """A moment when moving to another server goes unnoticed."""
        assert isinstance(self.channel, MeetChannel)
        busy = self.task is not None and not self.task.done()
        # Someone's words may still be on their way back from the recogniser.
        unfinished = any(time.time() - t < 10 for t in self._utt_start.values())
        return not busy and not unfinished \
            and time.monotonic() - self.channel.last_speech > 1.2 \
            and self.state in (S.listening, S.paused, S.awaiting_approval)

    async def check_lease(self) -> None:
        fresh = await self.c.repo.get_conversation(self.conv.id)
        if fresh is None or fresh.meet_epoch != self.conv.meet_epoch:
            await self.abandon()
            return
        self.conv.meet_bot_id = fresh.meet_bot_id
        if fresh.meet_status != self.conv.meet_status:
            self.conv.meet_status = fresh.meet_status
            await self.emit(self.state_msg())

    async def _stop_work(self) -> None:
        self.handed_off = True
        await self._cancel_task()
        if self._meter_task:
            self._meter_task.cancel()
        with contextlib.suppress(Exception):
            await self._close_stt()

    async def handoff(self) -> None:
        """Stop here and save everything the next server needs, before the page reconnects."""
        await self._stop_work()
        if self._bg:
            await asyncio.wait(set(self._bg), timeout=3)
        self._meter(S.paused)
        await self._persist()

    async def abandon(self) -> None:
        """Another server took this meeting over: go quiet and write nothing more."""
        self.superseded = True
        await self._stop_work()

    async def _open(self) -> None:
        if self.voice_enabled:
            self.c.tts.warm()
        await self.channel.prepare(self)
        self.mission.status = MissionStatus.active
        self._bg_task(self._save_mission())
        await self.system("Session started" + (" with a simulated counterparty"
                                              if self.conv.mode == ConversationMode.simulated
                                              else ". Listening through your microphone"))
        brief = self.mission.brief
        # Openings prepared before AI announcements became optional still say it, and ones
        # prepared before the agent had a name don't give it: re-open live in both cases.
        stale = brief is not None and (
            (not self.spec.communication.announce_ai
             and _SAYS_AI.search(brief.opening_statement) is not None)
            or not _names_agent(brief.opening_statement, agent_name(self.spec)))
        if brief and not stale:
            plan = TurnPlan(response_text=brief.opening_statement,
                            response_language=brief.opening_language)
            self.turn_no += 1
            await self.speak_agent_plan(plan)
        else:
            await self.run_agent_turn(
                directive="Open the conversation: introduce yourself by your name as speaking on "
                          "the principal's behalf, then state the purpose.",
                is_opening=True)

    async def _save_mission(self) -> None:
        with contextlib.suppress(Exception):
            self.mission.updated_at = utcnow()
            await self.c.repo.save_mission(self.mission)

    async def finish(self, reason: str, *, failed: bool = False) -> None:
        if self.state in (S.completed, S.failed):
            return
        self._drop_speculation()
        await self._cancel_task()
        await self._close_stt()
        self.paused = False
        self.conv.ended_at = utcnow()
        await self.set_state(S.failed if failed else S.completed)
        await self.channel.close(self)
        await self.system(reason)
        await self._persist()
        self.mission.status = MissionStatus.failed if failed else MissionStatus.completed
        await self._save_mission()
        self.report_task = asyncio.create_task(self._generate_report())
        self.finish_done = True

    async def _generate_report(self) -> None:
        await self.emit({"type": "report.pending"})
        try:
            report = await outcome_analyzer.analyze(self.llm, self.conv.id, self.spec,
                                                    self.negotiation, self.live_events)
            if self.meet:
                report.meeting = MeetingSummary(people=list(self.room.seen),
                                                duration_seconds=int(self._meeting_age()))
            await self.c.repo.save_report(report)
            await self.emit({"type": "report.ready", "report": report.model_dump(mode="json")})
            await self._analyse()
        except AppError as e:
            await self.error(e)
        except Exception as e:
            log.exception("report failed")
            await self.error(f"Could not generate the outcome report: {e}")

    async def _analyse(self) -> None:
        """Diagnose the finished conversation for Sakhi Intelligence (never fails the report)."""
        if not self.c.settings.telemetry_enabled:
            return
        from app.telemetry import service
        try:
            await asyncio.wait_for(service.analyse_and_store(self.c, self.conv), 60)
        except Exception as e:  # noqa: BLE001
            log.warning("conversation analysis failed: %s", e)

    # ---- agent turns ---------------------------------------------------------------------
    def _inputs(self, directive: str | None, is_opening: bool = False,
                allow_hold: bool = False) -> TurnInputs:
        return TurnInputs(spec=self.spec, brief=self.mission.brief, profile=self.profile,
                          negotiation=self.negotiation, events=self.live_events,
                          new_instructions=[t for i, t in self.instructions
                                            if i in self.queued_nudges],
                          standing_instructions=[t for i, t in self.instructions
                                                 if i not in self.queued_nudges
                                                 ][-MAX_INSTRUCTIONS:],
                          approved_disclosures=dict(self.approved_disclosures),
                          authorised_amounts=set(self.authorised_amounts), directive=directive,
                          is_opening=is_opening, commitment_approved=self.commitment_approved,
                          allow_hold=allow_hold, meet=self._meet_context())

    # ---- off the critical path: notes, speculation, translation ---------------------------
    def _start_state_update(self, agent_line: str | None = None,
                            language: str | None = None) -> None:
        """Update the negotiation notes for the latest exchange while the line is spoken."""
        events = list(self.live_events)
        if agent_line:
            events.append(TranscriptEvent(conversation_id=self.conv.id, speaker=Speaker.agent,
                                          text=agent_line, language=language))
        turn, prev = self.turn_no, self._state_task

        async def run() -> None:
            if prev and not prev.done():
                await asyncio.wait({prev})
            t0 = time.monotonic()
            try:
                delta = await update_state(self.llm, self.spec, self.negotiation, events)
            except Exception as e:  # noqa: BLE001 - notes are best effort
                log.warning("state update failed: %s", e)
                return
            log.info("latency state_update=%.0fms", (time.monotonic() - t0) * 1000)
            before = self.negotiation.phase
            self.negotiation = merge_delta(self.negotiation, delta, turn)
            if self.negotiation.phase != before:
                telemetry.get().record(
                    "state", self.negotiation.phase, start=telemetry.now_ms(),
                    attrs={"from": before, "to": self.negotiation.phase,
                           "objective_met": self.negotiation.objective_met,
                           "summary": self.negotiation.summary[:300]})
            await self.emit_negotiation()

        self._state_task = asyncio.create_task(run())

    async def _state_ready(self, timeout: float = 12.0) -> None:
        """The next line is planned on up-to-date notes: wait for a pending update."""
        t = self._state_task
        if t and not t.done():
            await asyncio.wait({t}, timeout=timeout)

    def _drop_speculation(self, *, agent_only: bool = False) -> None:
        for name in ("_spec_agent",) if agent_only else ("_spec_agent", "_spec_sim"):
            t = getattr(self, name)
            if t and not t.done():
                t.cancel()
            setattr(self, name, None)
        if not agent_only and self._prerender is not None:
            self._prerender.cancel()
            self._prerender = None

    async def _take(self, name: str) -> Any | None:
        """Claim a speculative result, if one is still valid."""
        t = getattr(self, name)
        setattr(self, name, None)
        if t is None:
            return None
        await asyncio.wait({t})
        if t.cancelled():
            return None
        if t.exception() is not None:
            log.warning("speculative %s failed: %s", name, t.exception())
            return None
        return t.result()

    def _speculate_sim(self) -> None:
        """The agent's line is in the transcript: start the other side's reply right away."""
        channel = self.channel
        if not (self.speculate and isinstance(channel, SimulatedChannel) and channel.persona):
            return
        self._drop_speculation()
        self._spec_sim = asyncio.create_task(
            self._precompute_sim(channel.persona, list(self.events)))

    async def _precompute_sim(self, persona, events: list[TranscriptEvent]):
        t0 = time.monotonic()
        turn = await simulator.next_turn(self.llm, persona, events)
        log.info("latency simulate=%.0fms (while the agent speaks)",
                 (time.monotonic() - t0) * 1000)
        event = TranscriptEvent(conversation_id=self.conv.id, speaker=Speaker.counterparty,
                                text=turn.text, language=turn.language,
                                source="voice" if self.voice_enabled else "text")
        audio: AudioBuffer | None = None
        if self.voice_enabled and self.sinks:
            # Rendering starts now and playback can begin before it finishes.
            voice = self._voice_for(Speaker.counterparty, turn.language)
            audio = AudioBuffer(self.c.tts.synthesize(turn.text, voice))
            self._prerender = audio
        if not turn.end_conversation:
            # And the agent's answer to it, so it can speak as soon as they finish.
            if self._spec_agent and not self._spec_agent.done():
                self._spec_agent.cancel()
            self._spec_agent = asyncio.create_task(self._precompute_agent(events + [event]))
        return turn, event, audio

    async def _precompute_agent(self, events: list[TranscriptEvent]):
        await self._state_ready()
        inputs = self._inputs(None)
        inputs.events = events
        nudges = list(self.queued_nudges)
        t0 = time.monotonic()
        decision = await plan_turn(self.llm, inputs)
        log.info("latency say=%.0fms (while they speak)", (time.monotonic() - t0) * 1000)
        return decision, nudges, [e.id for e in events]

    @staticmethod
    def _needs_english(event: TranscriptEvent) -> bool:
        if event.meta.get("en"):
            return False
        lang = (event.language or "").strip().lower()
        if lang:
            return not lang.startswith("en")
        return any(ord(ch) > 0x2FF and ch.isalpha() for ch in event.text)

    async def _translate(self, event: TranscriptEvent) -> None:
        """Give the principal an English rendering of a line (never blocks the call)."""
        translator = self.c.translator
        if translator is None:
            return
        try:
            async with telemetry.get().span("orchestration", "translate for you",
                                            provider=getattr(translator, "name", None),
                                            input=event.text,
                                            attrs={"line": event.id}) as sp:
                en = await translator.to_english(event.text, to_code(event.language, "auto")
                                                 if event.language else "auto")
                if sp.span is not None:
                    sp.span.output = en
        except Exception as e:  # noqa: BLE001 - a missing translation must not stop the call
            log.warning("translation failed: %s", e)
            return
        if not en or en.strip() == event.text.strip():
            return
        event.meta["en"] = en.strip()
        await self.emit({"type": "transcript.update", "id": event.id, "meta": event.meta})
        self._bg_task(self._save_event_meta(event))

    async def run_agent_turn(self, directive: str | None = None, is_opening: bool = False,
                             allow_hold: bool = False) -> None:
        if self.handed_off or self.superseded:
            return
        if self.out_of_time and not is_opening:
            directive, allow_hold = WRAP_UP_DIRECTIVE, False
            self._wrapping = True
        if self._intro_due():  # never a word to newcomers before they know who she is
            await self._introduce(NEWCOMER_DIRECTIVE)
            return
        self.respond_after_speech = None
        self._turn_args = (directive, allow_hold)
        plain = directive is None and not is_opening and not allow_hold
        pre = await self._take("_spec_agent") if plain else None
        if pre and pre[2] == [e.id for e in self.events] and pre[1] == list(self.queued_nudges):
            decision, nudges = pre[0], pre[1]
            await self.set_state(S.thinking)
        else:
            nudges = list(self.queued_nudges)
            await self.set_state(S.thinking)
            await self._state_ready()
            t0 = time.monotonic()
            decision = await plan_turn(self.llm, self._inputs(directive, is_opening, allow_hold))
            log.info("latency say=%.0fms", (time.monotonic() - t0) * 1000)
        plan = decision.plan
        self._needs_reply = False
        if plan.hold:
            self.negotiation = merge_delta(self.negotiation, plan.state_delta, self.turn_no)
            await self.emit_negotiation()
            if self.meet and directive == GROUP_DIRECTIVE:
                self._start_state_update()  # staying quiet, still taking notes
            else:
                await self._nudge_status(nudges, "noted")
            if self.paused or self.takeover_active:
                await self.set_state(S.paused)
            else:
                await self.channel.after_agent_turn(self)
            return
        self.turn_no += 1
        self.negotiation = merge_delta(self.negotiation, plan.state_delta, self.turn_no)
        self.approved_disclosures.clear()  # disclosures are approved for a single turn
        await self.emit_negotiation()
        if decision.approval:
            approval = approval_manager.create(self.conv.id, decision.approval,
                                               decision.disclosure_key)
            self.approvals[approval.id] = approval
            self.pending_plans[approval.id] = plan
            telemetry.get().record(
                "orchestration", "approval requested", start=telemetry.now_ms(),
                input=approval.request, output=approval.proposed,
                attrs={"approval_id": approval.id, "kind": approval.kind.value,
                       "reason": approval.reason, "human_intervention": True})
            self.negotiation.approval_required = True
            if approval.proposed_en is None and approval.proposed == plan.response_text:
                approval.proposed_en = plan.response_text_en
            if approval.request_en is None:
                last_cp = next((e for e in reversed(self.events)
                                if e.speaker == Speaker.counterparty), None)
                if last_cp and last_cp.text == approval.request:
                    approval.request_en = last_cp.meta.get("en")
            self._bg_task(self._save_approval(approval))
            self._drop_speculation()
            hold_lang = self.spec.communication.spoken_language or plan.response_language
            hold_line = approval_manager.holding_line(plan, hold_lang)
            self._start_state_update(hold_line, hold_lang)
            await self.speak(Speaker.agent, hold_line, hold_lang,
                             en=None if hold_lang == "English"
                             else approval_manager.HOLDING_LINES["English"])
            await self.add_event(TranscriptEvent(
                conversation_id=self.conv.id, speaker=Speaker.system, kind=EventKind.approval,
                text=decision.approval.reason or "Your approval is needed.",
                meta={"approval_id": approval.id}))
            await self.set_state(S.awaiting_approval)
            await self.emit({"type": "approval.request",
                             "approval": approval.model_dump(mode="json")})
            await self.emit_negotiation()
            return
        if not is_opening:
            self._start_state_update(plan.response_text, plan.response_language)
        await self.speak_agent_plan(plan, nudges)

    async def speak_agent_plan(self, plan: TurnPlan, nudges: list[str] | None = None) -> None:
        for offer in plan.offers_made:
            offer.by, offer.turn = "agent", self.turn_no
            self.negotiation.offers_made.append(offer)
        if plan.objective_met:
            self.negotiation.objective_met = True
        await self.emit_negotiation()
        spoken = await self.speak(
            Speaker.agent, plan.response_text, plan.response_language, en=plan.response_text_en,
            on_added=None if plan.end_conversation else self._speculate_sim)
        if nudges:
            spoken.meta["nudges"] = nudges
            await self.emit({"type": "transcript.update", "id": spoken.id, "meta": spoken.meta})
            await self._nudge_status(nudges, "applied", applied_in=spoken.id)
        if plan.end_conversation:
            if self.out_of_time:
                await self.end_out_of_time()
            else:
                await self.finish("The agent closed the conversation.")
            return
        if self.out_of_time:
            if self._wrapping:
                await self.end_out_of_time()
            else:  # ran out during an ordinary line: say goodbye, then hang up
                await self.run_agent_turn()
            return
        if self._counterparty_left():
            await self.finish("The counterparty ended the conversation.")
            return
        follow_up = self.respond_after_speech
        if follow_up and not (self.paused or self.takeover_active):
            if follow_up == "reply":
                await self.run_agent_turn()
            else:
                await self.run_agent_turn(directive=NUDGE_DIRECTIVE, allow_hold=True)
            return
        if self.paused or self.takeover_active:
            await self.set_state(S.paused)
            return
        await self.channel.after_agent_turn(self)

    def _counterparty_left(self) -> bool:
        last = next((e for e in reversed(self.events) if e.speaker == Speaker.counterparty), None)
        return bool(last and last.meta.get("end_conversation"))

    async def _save_approval(self, approval: Approval) -> None:
        try:
            await self.c.repo.save_approval(approval)
        except Exception as e:  # noqa: BLE001
            log.warning("persist approval failed: %s", e)

    # ---- counterparty input --------------------------------------------------------------
    async def run_simulator_turn(self) -> None:
        channel = self.channel
        assert isinstance(channel, SimulatedChannel)
        pre = await self._take("_spec_sim")
        await channel.prepare(self)
        await self.set_state(S.listening)
        event, audio = None, None
        if pre:
            turn, event, audio = pre
            self._prerender = None  # now it's the line being played, not a guess
        else:
            t0 = time.monotonic()
            turn = await simulator.next_turn(self.llm, channel.persona, self.events)  # type: ignore[arg-type]
            log.info("latency simulate=%.0fms", (time.monotonic() - t0) * 1000)
        event = await self.speak(Speaker.counterparty, turn.text, turn.language, event=event,
                                 audio=audio, en=turn.text_en)
        if turn.end_conversation:
            event.meta["end_conversation"] = True
        await self.handle_counterparty_turn(
            directive="The counterparty is ending the conversation. Close politely and set "
                      "end_conversation=true." if turn.end_conversation else None)

    async def handle_counterparty_turn(self, directive: str | None = None) -> None:
        """The counterparty finished an utterance; respond unless something holds the agent."""
        if self.paused or self.takeover_active:
            await self.set_state(S.paused)
            return
        if self.state == S.awaiting_approval or any(
                a.status == ApprovalStatus.pending for a in self.approvals.values()):
            await self.set_state(S.awaiting_approval)
            return
        if self.meet and self.room.group and directive is None:
            # The line may not have been meant for her.
            await self.run_agent_turn(directive=GROUP_DIRECTIVE, allow_hold=True)
            return
        await self.run_agent_turn(directive=directive)

    async def counterparty_said(self, text: str, language: str | None, source: str,
                                utterance_id: str | None = None) -> None:
        """Live mode: a final transcript (voice) or typed counterparty line arrived."""
        if self.state in (S.completed, S.failed) or not text.strip():
            return
        self._heard_at = time.monotonic()
        self._drop_speculation()
        speaker, meta = Speaker.counterparty, {"utterance_id": utterance_id} if utterance_id else {}
        after_own = False
        if self.meet:
            last = next((e for e in reversed(self.events) if e.kind == EventKind.speech), None)
            after_own = last is not None and last.speaker == Speaker.agent
            speaker, extra = await self._attribute(utterance_id)
            meta |= extra
        event = await self.add_event(TranscriptEvent(
            conversation_id=self.conv.id, speaker=speaker, text=text.strip(),
            language=language, source=source, meta=meta))
        rec = telemetry.get()
        rec.set_turn(event.id)  # what she says next answers this line
        heard_end = self._vad_end.pop(utterance_id, None) if utterance_id else None
        self._turn_from = (heard_end or telemetry.now_ms(),
                           "speech end (VAD)" if heard_end else "transcript arrived")
        if source != "voice":
            rec.record("user_speech", "typed line", start=telemetry.now_ms(),
                       attrs={"typed": True, "speaker": speaker.value}, output=event.text)
        if self._needs_english(event):
            self._bg_task(self._translate(event))
        self.channel.heard_speech(self, final=True)
        if self.state == S.connecting:
            return  # said while she was joining: the opening answers it
        if self.meet:
            await self._meeting_line(event, after_own)
            return
        if self.task_kind == "agent" and self.task and not self.task.done() \
                and self.state == S.speaking:
            self.respond_after_speech = "reply"  # answer once the current line finishes
            return
        self.schedule(self.handle_counterparty_turn(), kind="agent")

    # ---- principal controls --------------------------------------------------------------
    async def intervene(self, text: str, urgent: bool = False) -> None:
        """A typed nudge from the principal while the conversation runs.

        Normal nudges never cut anyone off: they apply to the agent's next line (and the
        agent may act on them straight away if it is idle). Urgent nudges stop whatever is
        being said or composed and make the agent act now.
        """
        text = text.strip()
        if not text or self.state in (S.completed, S.failed):
            return
        self._drop_speculation(agent_only=not urgent)
        event = await self.add_event(TranscriptEvent(
            conversation_id=self.conv.id, speaker=Speaker.user, kind=EventKind.instruction,
            text=text, meta={"status": "queued", "urgent": urgent}))
        if TAKEOVER_RE.search(text):
            await self._nudge_status([event.id], "noted")
            await self.take_over()
            return
        if PAUSE_RE.search(text):
            await self._nudge_status([event.id], "noted")
            await self.pause()
            return
        telemetry.get().record("orchestration", "nudge", start=telemetry.now_ms(), input=text,
                               attrs={"urgent": urgent, "human_intervention": True,
                                      "line": event.id})
        self.instructions.append((event.id, text))
        self.queued_nudges.append(event.id)
        self.authorised_amounts |= set(extract_amounts(text))
        await self.emit({"type": "instruction.status", "id": event.id, "status": "queued",
                         "applied_in": None})
        if self.paused or self.takeover_active or self.state == S.awaiting_approval:
            return  # applied on the first turn after resuming / deciding
        running = self.task is not None and not self.task.done()
        if urgent:
            await self._cancel_task()
            self.schedule(self.run_agent_turn(directive=NUDGE_DIRECTIVE, allow_hold=True),
                          kind="agent")
            return
        if self.state == S.thinking and self.task_kind == "agent" and running:
            directive, allow_hold = self._turn_args
            self.schedule(self.run_agent_turn(directive=directive, allow_hold=allow_hold),
                          kind="agent")  # replan so the line about to be said includes it
            return
        if self.task_kind == "simulator" and running:
            return  # the agent's reply to the other side will apply it
        if self.state in (S.speaking, S.connecting) and running:
            self.respond_after_speech = self.respond_after_speech or "nudge"
            return
        self.schedule(self.run_agent_turn(directive=NUDGE_DIRECTIVE, allow_hold=True),
                      kind="agent")

    async def pause(self) -> None:
        if self.paused or self.state in (S.completed, S.failed, S.ready, S.connecting):
            return
        self.paused = True
        self._drop_speculation()
        if self.state != S.awaiting_approval:
            await self._cancel_task()
        await self.set_state(S.paused)
        await self.system("Agent paused")
        telemetry.get().record("orchestration", "paused by you", start=telemetry.now_ms(),
                               attrs={"human_intervention": True})

    async def resume(self) -> None:
        if self.state in (S.completed, S.failed):
            return
        if self.allowance is not None and not await self._has_time():
            return
        was_paused = self.paused
        self.paused = False
        if was_paused:
            await self.system("Agent resumed")
        await self._continue()

    async def _continue(self) -> None:
        if self.takeover_active:
            await self.set_state(S.paused)
            return
        if any(a.status == ApprovalStatus.pending for a in self.approvals.values()):
            await self.set_state(S.awaiting_approval)
            return
        speech = [e for e in self.events if e.kind == EventKind.speech]
        last = speech[-1] if speech else None
        if last is None:
            await self.set_state(S.connecting)
            self.schedule(self._open(), kind="agent")
        elif self.meet:
            if self._needs_reply or self.queued_nudges:
                self.schedule(self.run_agent_turn(
                    directive=NUDGE_DIRECTIVE if not self._needs_reply else None,
                    allow_hold=not self._needs_reply), kind="agent")
            else:
                await self.set_state(S.listening)
        elif last.speaker == Speaker.counterparty:
            self.schedule(self.run_agent_turn(), kind="agent")
        elif self.queued_nudges:
            self.schedule(self.run_agent_turn(directive=NUDGE_DIRECTIVE, allow_hold=True),
                          kind="agent")
        elif self.conv.mode == ConversationMode.simulated:
            self.schedule(self.run_simulator_turn(), kind="simulator")
        else:
            await self.set_state(S.listening)

    async def interrupt(self, *, barge_in: bool = False) -> None:
        if self.state != S.speaking:
            return
        self._drop_speculation()
        await self._cancel_task()
        await self.set_state(S.interrupted)
        telemetry.get().record("playback", "barge-in" if barge_in else "stopped by you",
                               start=telemetry.now_ms(), status="cancelled",
                               attrs={"barge_in": barge_in})
        await self.system("Agent interrupted" + (" by the other party" if barge_in else ""))
        await self.set_state(S.listening)
        if not barge_in and self.conv.mode == ConversationMode.simulated and not self.paused:
            self.schedule(self.run_simulator_turn(), kind="simulator")

    async def take_over(self) -> None:
        if self.takeover_active or self.state in (S.completed, S.failed):
            return
        self.takeover_active = True
        self._drop_speculation()
        await self._cancel_task()
        await self.set_state(S.paused)
        await self.system("You took over. Messages you type are spoken to the other party.")
        telemetry.get().record("orchestration", "you took over", start=telemetry.now_ms(),
                               attrs={"human_intervention": True})

    async def release(self) -> None:
        if not self.takeover_active:
            return
        self.takeover_active = False
        self.paused = False
        await self.system("The agent is back in control")
        await self._continue()

    async def principal_say(self, text: str) -> None:
        """Takeover mode: the principal's typed words are relayed with the agent's voice."""
        if not self.takeover_active or not text.strip():
            return
        language = next((e.language for e in reversed(self.events)
                         if e.speaker == Speaker.counterparty and e.language), None)
        self.schedule(self._relay(text.strip(), language), kind="agent")

    async def _relay(self, text: str, language: str | None) -> None:
        await self.speak(Speaker.user, text, language or self.spec.communication.languages[0])
        await self.set_state(S.paused)
        if self.conv.mode == ConversationMode.simulated:
            self.schedule(self.run_simulator_turn(), kind="simulator")

    async def decide(self, approval_id: str, decision: ApprovalDecision) -> None:
        approval = self.approvals.get(approval_id)
        if not approval or approval.status != ApprovalStatus.pending:
            return
        plan = self.pending_plans.pop(approval_id, None)
        self._drop_speculation()
        res = approval_manager.resolve(approval, decision, plan)
        telemetry.get().record(
            "orchestration", f"approval {decision.decision.value}",
            start=approval.created_at.timestamp() * 1000, end=telemetry.now_ms(),
            attrs={"approval_id": approval.id, "kind": approval.kind.value,
                   "decision": decision.decision.value, "human_intervention": True})
        self._bg_task(self._save_approval(approval))
        label = {"approved": "Approved", "rejected": "Rejected",
                 "alternative": "Replaced with your reply"}[decision.decision.value]
        await self.add_event(TranscriptEvent(
            conversation_id=self.conv.id, speaker=Speaker.user, kind=EventKind.approval,
            text=f"{label}: {decision.alternative_text or approval.proposed}",
            meta={"approval_id": approval.id, "decision": decision.decision.value}))
        await self.emit({"type": "approval.resolved", "approval": approval.model_dump(mode="json")})
        self.negotiation.approval_required = any(
            a.status == ApprovalStatus.pending for a in self.approvals.values())
        if res.instruction:
            self.instructions.append((None, res.instruction))
            self.authorised_amounts |= set(extract_amounts(res.instruction))
        if res.disclose_key:
            f = self.profile.field(res.disclose_key)
            if f and f.value:
                self.approved_disclosures[f.key] = f.value
        if res.authorise_amounts and plan:
            self.authorised_amounts |= {o.amount for o in plan.offers_made if o.amount}
            self.authorised_amounts |= set(extract_amounts(plan.response_text))
        if decision.decision.value == "rejected" and plan:
            # A "no" withdraws any earlier permission for those figures (e.g. from a nudge).
            refused = {o.amount for o in plan.offers_made if o.amount}
            refused |= set(extract_amounts(plan.response_text + " " + approval.proposed))
            self.authorised_amounts -= refused
        if res.commitment:
            self.commitment_approved = True
            self.negotiation.commitments.append(res.commitment)
            if res.commitment not in self.negotiation.agreements:
                self.negotiation.agreements.append(res.commitment)
        await self.emit_negotiation()
        if self.paused or self.takeover_active:
            await self.set_state(S.paused)
            return
        if res.speak_proposed and plan:
            self.schedule(self.speak_agent_plan(plan), kind="agent")
        else:
            self.schedule(self.run_agent_turn(directive=res.directive), kind="agent")

    async def set_muted(self, muted: bool) -> None:
        self.muted = muted
        await self.emit(self.state_msg())

    # ---- microphone / STT (live mode) ------------------------------------------------------
    async def on_audio(self, pcm: bytes) -> None:
        closed = (S.completed, S.failed, S.ready) if self.meet else (
            S.completed, S.failed, S.ready, S.connecting)
        if self.handed_off or self.superseded:
            return
        if not self.channel.uses_microphone or self.muted or self.state in closed:
            return
        if self.stt is None:
            if time.monotonic() < self.stt_retry_at:
                return
            try:
                # Always detect: measured as accurate as a fixed language in all 11, and it
                # keeps English said in between as English (so amounts stay readable).
                self.stt = await self.c.stt.open_stream("auto")
            except AppError as e:
                self.stt_retry_at = time.monotonic() + 5
                await self.error(e)
                await self._cant_hear()
                return
            self.stt_task = asyncio.create_task(self._stt_loop(self.stt))
        await self.stt.send_pcm(pcm)

    async def _stt_loop(self, stream: STTStream) -> None:
        partial_ids: dict[Any, str] = {}
        try:
            async for ev in stream.events():
                uid = partial_ids.setdefault(ev.utterance, f"utt-{time.time_ns()}")
                if self.handed_off or self.superseded:
                    return
                self._note_stt(ev, uid)
                if ev.type in ("partial", "final") and ev.text.strip():
                    self._hearing_failed_at = None
                    if self.deaf:
                        self.deaf = False
                        await self.system("Sakhi can hear the meeting again.")
                if ev.type == "partial" and ev.text.strip():
                    self.channel.heard_speech(self)
                    self._utt_start.setdefault(uid, time.time())
                    if self.meet and is_backchannel(ev.text):
                        continue  # "hmm", "okay": not an interruption
                    if self.state == S.speaking and self.task_kind == "agent":
                        await self.interrupt(barge_in=True)
                    await self.emit({"type": "transcript.partial", "utterance_id": uid,
                                     "speaker": "counterparty", "text": ev.text})
                elif ev.type == "final":
                    partial_ids.pop(ev.utterance, None)
                    await self.counterparty_said(ev.text, to_name(ev.language_code), "voice", uid)
                elif ev.type == "error":
                    await self.error(AppError(ErrorKind.speech_failed, ev.error or "STT error",
                                              provider="Sarvam", retryable=True))
                    if ev.fatal:
                        await self._cant_hear()
                        break
        finally:
            if self.stt is stream:
                self.stt = None
                self.stt_retry_at = time.monotonic() + 1.5

    def _note_stt(self, ev, uid: str) -> None:
        """Speech and recognition timings for one utterance, from Sarvam's own events."""
        rec, now = telemetry.get(), telemetry.now_ms()
        v = self._vad.setdefault(uid, {"partials": 0})
        if ev.type == "speech_start":
            v.setdefault("start", now)
        elif ev.type == "speech_end":
            v["end"] = now
            self._vad_end[uid] = now
        elif ev.type == "partial" and ev.text.strip():
            v.setdefault("first_partial", now)
            v["partials"] += 1
        elif ev.type == "final":
            self._vad.pop(uid, None)
            start = v.get("start") or v.get("first_partial") or now
            end = v.get("end") or now
            if not self.meet:  # in a meeting, who spoke when comes from the meeting itself
                rec.record("user_speech", "speech (VAD)" if "start" in v else "speech (partials)",
                           start=start, end=end, provider="sarvam",
                           attrs={"source": "vad" if "start" in v else "partials",
                                  "utterance": uid})
            text = ev.text.strip()
            rec.record("stt", "transcribe", start=v.get("end") or v.get("first_partial") or now,
                       end=now, provider="sarvam", model=self.c.settings.sarvam_stt_model,
                       status="ok" if text else "error", output=text,
                       error=None if text else "empty transcript",
                       attrs={"language": ev.language_code, "partials": v["partials"],
                              "speech_end_to_final_ms": round(now - v["end"]) if v.get("end")
                              else None, "utterance": uid, "confidence": "unavailable"})
        elif ev.type == "error":
            rec.record("stt", "stream error", start=now, status="error", provider="sarvam",
                       error=ev.error or "STT error", attrs={"fatal": ev.fatal})

    async def _cant_hear(self) -> None:
        """Two failures close together are an outage: say so where the follower can see it."""
        now, before = time.monotonic(), self._hearing_failed_at
        self._hearing_failed_at = now
        if self.meet and not self.deaf and before is not None and now - before < 30:
            self.deaf = True
            telemetry.get().record("stt", "hearing outage", start=telemetry.now_ms(),
                                   status="error", provider="sarvam",
                                   error="speech recognition failed twice within 30 s")
            await self.system("Sakhi can't hear the meeting right now. She keeps trying; you can "
                              "steer her with nudges.")

    async def _close_stt(self) -> None:
        if self.stt:
            await self.stt.close()
            self.stt = None
        if self.stt_task:
            self.stt_task.cancel()
            self.stt_task = None

    async def shutdown(self) -> None:
        self._drop_speculation()
        await self._cancel_task()
        await self._close_stt()


class AudioSpans:
    """Speech synthesis and playback of one line, and the response latency it closes.

    The synthesis span runs from the request to the last audio chunk; playback from the first
    chunk sent until the listener's player reports the end, or until it is cut off. When the
    agent answers the other side, the first audio also closes the turn's response span.
    """

    def __init__(self, session: LiveSession, event: TranscriptEvent, speaker: Speaker, *,
                 voice=None, provider: str | None = None, prerendered: bool = False,
                 text_only: bool = False) -> None:
        self.s, self.event, self.speaker, self.text_only = session, event, speaker, text_only
        rec = telemetry.get()
        attrs = {"speaker": speaker.value, "line": event.id, "chars": len(event.text),
                 "language": event.language}
        self.synth = None if text_only else rec.start(
            "tts", "synthesize", provider=provider,
            model=session.c.settings.sarvam_tts_model if provider == "sarvam" else None,
            input=event.text,
            attrs=attrs | {"voice": getattr(voice, "speaker", None),
                           "language_code": getattr(voice, "language_code", None),
                           "prerendered": prerendered})
        self.track = "user_speech" if speaker == Speaker.counterparty else "playback"
        self.attrs = attrs | {"text_only": text_only}
        self.play = None

    def first_audio(self) -> None:
        rec, now = telemetry.get(), telemetry.now_ms()
        if self.synth is not None and self.synth.span is not None:
            self.synth.set(time_to_first_audio_ms=round(now - self.synth.span.start))
        name = ("simulated other side" if self.speaker == Speaker.counterparty else
                "you (relayed)" if self.speaker == Speaker.user else "agent speaks")
        self.play = rec.start(self.track, name, start=now, output=self.event.text,
                              attrs=self.attrs)
        frm = self.s._turn_from
        if self.speaker == Speaker.agent and frm is not None:
            self.s._turn_from = None
            rec.record("turn", "response", start=frm[0], end=now,
                       attrs={"measured_from": frm[1], "line": self.event.id})

    def synth_done(self, *, error: str | None = None, cancelled: bool = False,
                   audio_s: float | None = None) -> None:
        if self.synth is not None:
            self.synth.end("error" if error else "cancelled" if cancelled else "ok",
                           error=error, audio_seconds=round(audio_s, 2) if audio_s else None)

    def done(self, *, cancelled: bool = False, confirmed: bool | None = None) -> None:
        if self.play is None:
            return
        self.play.end("cancelled" if cancelled else "ok", playback_confirmed=confirmed,
                      interrupted=cancelled or None)
        if self.speaker == Speaker.counterparty:
            # Simulated: the other side finished speaking; her reply's latency starts here.
            self.s._turn_from = (telemetry.now_ms(), "their line finished playing")
