"""A Google Meet as a counterparty channel. Sakhi's page (/meet-bot) runs inside the meeting
bot: it streams the meeting's sound here, and plays what it is sent into the meeting."""

import asyncio
import base64
import contextlib
import time
from typing import TYPE_CHECKING

from app.providers.tts.base import Voice

from .counterparty import CounterpartyChannel

if TYPE_CHECKING:
    from app.models.transcript import TranscriptEvent

    from .session import LiveSession

CHUNK = 3200  # 100 ms of 16 kHz PCM16


class MeetChannel(CounterpartyChannel):
    kind = "meet"
    uses_microphone = True
    handles_audio = True
    ROSTER_WAIT_S = 5.0
    QUIET_S = 0.8         # this much quiet before she answers
    QUIET_MAX_S = 3.0     # but never wait longer than this

    def __init__(self) -> None:
        self.ws = None
        self.closed = False
        self._lock = asyncio.Lock()
        self._done: dict[str, asyncio.Event] = {}
        self.last_speech = 0.0

    def bind(self, ws) -> None:
        self.ws, self.closed = ws, False

    async def send(self, msg: dict) -> None:
        if self.ws is None or self.closed:
            return
        async with self._lock:
            with contextlib.suppress(Exception):  # the page may be mid-reconnect
                await self.ws.send_json(msg)

    async def play(self, session: "LiveSession", event: "TranscriptEvent", voice: Voice) -> None:
        tts = session.c.meet_tts or session.c.tts
        started, total, buf = time.monotonic(), 0, bytearray()
        ev = self._done[event.id] = asyncio.Event()
        spans = session.audio_spans(event, event.speaker, voice=voice, provider=tts.name)
        first = True

        async def out(pcm: bytes) -> None:
            await self.send({"type": "audio", "turn": event.id, "rate": tts.sample_rate,
                             "data": base64.b64encode(pcm).decode()})

        try:
            async for pcm in tts.synthesize(event.text, voice):
                if first:
                    first = False
                    spans.first_audio()
                total += len(pcm)
                buf += pcm
                while len(buf) >= CHUNK:
                    await out(bytes(buf[:CHUNK]))
                    del buf[:CHUNK]
            if buf:
                await out(bytes(buf[:len(buf) // 2 * 2]))
            await self.send({"type": "end", "turn": event.id})
            spans.synth_done(audio_s=total / 2 / tts.sample_rate)
            remaining = max(0.5, total / 2 / tts.sample_rate - (time.monotonic() - started))
            try:
                await asyncio.wait_for(ev.wait(), timeout=remaining + 4)
                spans.done(confirmed=True)
            except TimeoutError:
                spans.done(confirmed=False)
        except asyncio.CancelledError:
            spans.synth_done(cancelled=True)
            spans.done(cancelled=True)
            await self.send({"type": "clear"})
            raise
        except Exception as e:
            spans.synth_done(error=str(e))
            raise
        finally:
            self._done.pop(event.id, None)

    def played(self, turn: str) -> None:
        if ev := self._done.get(turn):
            ev.set()

    def heard_speech(self, session: "LiveSession", final: bool = False) -> None:
        # A final arrives once the recogniser has already waited out the pause.
        if not final:
            self.last_speech = time.monotonic()

    async def settle(self) -> None:
        """Wait for a moment of quiet, so she doesn't answer into someone's next sentence."""
        end = time.monotonic() + self.QUIET_MAX_S
        while (left := self.last_speech + self.QUIET_S - time.monotonic()) > 0 \
                and time.monotonic() < end:
            await asyncio.sleep(min(left, 0.1))

    async def prepare(self, session: "LiveSession") -> None:
        """Give the first participant event a moment to arrive."""
        end = time.monotonic() + self.ROSTER_WAIT_S
        while not session.room.present and time.monotonic() < end:
            await asyncio.sleep(0.1)
        if session.room.rehearsing and self.ROSTER_WAIT_S:
            # Others already in the room are announced a moment later: don't take it as rehearsal.
            await asyncio.sleep(min(1.0, self.ROSTER_WAIT_S))

    async def after_agent_turn(self, session: "LiveSession") -> None:
        await session.set_state_listening()

    async def close(self, session: "LiveSession") -> None:
        """Leave the meeting."""
        if not self.closed:
            await self.send({"type": "bye"})
            self.closed = True
        conv = session.conv
        # First, because once the bot leaves, this server's socket closes and it may be frozen.
        await session.c.repo.set_meet_status(conv.id, "left")
        fresh = await session.c.repo.get_conversation(conv.id)
        bot = (fresh.meet_bot_id if fresh else None) or conv.meet_bot_id
        if bot and session.c.meet is not None:
            await session.c.meet.leave(bot)
