"""The socket of Sakhi's meeting page: the meeting's sound, both ways.

Page -> server: {"type":"hello","token"} first; binary frames of PCM16 @16 kHz; {"type":"done",
"turn"}; {"type":"ping"}. Server -> page: ready, audio, end, clear, rollover, bye.

A server function lives 300 s, a meeting longer. Before the limit, in a quiet moment, this
server saves a checkpoint and tells the page to reconnect; whichever server answers takes the
lease (a higher epoch) and carries on. Older servers can't save any more.
"""

import asyncio
import contextlib
import json
import logging
import time
from datetime import datetime

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core import meet_tokens as tokens
from app.core.deps import Container, get_container
from app.models.common import utcnow
from app.models.conversation import ConversationMode, ConversationState
from app.models.principal import PrincipalProfile
from app.telemetry import recorder as telemetry

from .meet_channel import MeetChannel
from .session import LiveSession
from .session_manager import manager

log = logging.getLogger(__name__)
router = APIRouter()
POLL_S = 0.5
MAX_FRAME = 16_000          # bytes in one message (100 ms of audio is 3200)
MAX_BYTES_PER_S = 96_000    # three times real time, so a reconnect can flush its buffer
BURST = 1_000_000           # ...and up to 30 s of buffered audio at once
RETURN_S = 30.0             # how long a dropped page may take to come back
FINISH_S = 45.0             # closing notes and the report, once a meeting is over
_ENDED = (ConversationState.completed, ConversationState.failed)


@router.websocket("/ws/meet")
async def meet_socket(ws: WebSocket) -> None:
    await ws.accept()
    c = get_container()
    try:
        async with asyncio.timeout(10):
            raw = await ws.receive_text()
        hello = json.loads(raw) if len(raw) <= 2000 else None
        token = hello.get("token") if isinstance(hello, dict) else None
        conv_id = tokens.check(c.settings.link_secret, token if isinstance(token, str) else None)
    except (TimeoutError, ValueError, KeyError, WebSocketDisconnect):
        conv_id = None
    if not conv_id:
        log.warning("meeting page with a bad token; closing")
        with contextlib.suppress(Exception):
            await ws.close(code=4401)
        return
    session = await _take(c, conv_id, ws)
    if session is None:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "bye"})
            await ws.close(code=4404)
        return
    session.bind_telemetry()
    telemetry.get().record("orchestration", "server took the meeting", start=telemetry.now_ms(),
                           attrs={"epoch": session.conv.meet_epoch})
    await _run(c, session, ws)


async def _take(c: Container, conv_id: str, ws: WebSocket) -> LiveSession | None:
    """Take the lease and rebuild the session from the database."""
    conv = await c.repo.get_conversation(conv_id)
    if conv is None or conv.mode != ConversationMode.meet or conv.state in _ENDED:
        return None
    old = manager.sessions.pop(conv_id, None)
    if old is not None:
        await old.abandon()
    epoch = await c.repo.claim_meeting(conv_id)
    if epoch is None:
        return None
    conv = await c.repo.get_conversation(conv_id)
    mission = await c.repo.get_mission(conv.mission_id) if conv else None
    if conv is None or mission is None:
        return None
    conv.meet_epoch = epoch
    if conv.meet_started_at is None:
        conv.meet_started_at = utcnow()
    profile = await c.repo.get_profile(mission.principal_id) \
        or PrincipalProfile.blank(mission.principal_id)
    session = LiveSession(c, conv, mission, profile, await c.repo.list_events(conv_id),
                          await c.repo.list_approvals(conv_id))
    session.restore(conv.meet_checkpoint)
    channel = session.channel
    assert isinstance(channel, MeetChannel)
    channel.bind(ws)
    manager.sessions[conv_id] = session
    await c.repo.set_meet_status(conv_id, "in_meeting")
    return session


async def _run(c: Container, session: LiveSession, ws: WebSocket) -> None:
    channel = session.channel
    assert isinstance(channel, MeetChannel)
    opened = time.monotonic()
    tokens_left, refilled = float(BURST), opened
    rolled = False
    receive: asyncio.Task | None = None
    poller = asyncio.create_task(_poll(c, session))
    try:
        await session.poll_room()
        await channel.send({"type": "ready"})
        await session.start_meeting()
        receive = asyncio.create_task(ws.receive())
        while session.state not in _ENDED and not session.superseded:
            age = time.monotonic() - opened
            if age > c.settings.meet_rollover_max_s or (
                    age > c.settings.meet_rollover_s and session.quiet()):
                await session.handoff()
                telemetry.get().record("orchestration", "handover to a fresh server",
                                       start=telemetry.now_ms(),
                                       attrs={"after_s": round(age), "forced": age > c.settings
                                              .meet_rollover_max_s})
                await channel.send({"type": "rollover"})
                rolled = True
                break
            done, _ = await asyncio.wait({receive}, timeout=0.25)
            if not done:
                continue
            msg = receive.result()
            if msg.get("type") == "websocket.disconnect":
                break
            receive = asyncio.create_task(ws.receive())
            if (data := msg.get("bytes")) is not None:
                now = time.monotonic()
                tokens_left = min(BURST, tokens_left + (now - refilled) * MAX_BYTES_PER_S)
                refilled = now
                tokens_left -= len(data)
                if len(data) > MAX_FRAME or len(data) % 2 or tokens_left < 0:
                    log.warning("meeting page sent too much audio; closing")
                    break
                await session.on_audio(data)
                continue
            text = msg.get("text") or ""
            try:
                p = json.loads(text) if len(text) <= 2000 else None
            except ValueError:
                p = None
            if isinstance(p, dict) and p.get("type") == "done":
                channel.played(str(p.get("turn")))
            elif isinstance(p, dict) and p.get("type") == "ping":
                await channel.send({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("meeting socket error")
    finally:
        if receive and not receive.done():
            receive.cancel()
        if session.state not in _ENDED and not session.superseded and not rolled:
            channel.closed = True
            await session.handoff()
        if session.state in _ENDED and not session.superseded:
            # Remove and the time cap finish the meeting from the poller: let that complete
            # before it is cancelled, and keep the socket (so this server) open for the report.
            await _settle_finish(session)
        with contextlib.suppress(Exception):
            await ws.close()
        if session.state not in _ENDED:
            await _await_return(c, session, opened)
            if session.state in _ENDED:
                await _settle_finish(session)
        poller.cancel()
        if manager.sessions.get(session.conv.id) is session:
            manager.sessions.pop(session.conv.id, None)


async def _settle_finish(session: LiveSession) -> None:
    end = time.monotonic() + FINISH_S
    while not session.finish_done and time.monotonic() < end:
        await asyncio.sleep(0.05)
    if session.report_task:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(session.report_task),
                                   timeout=max(0.1, end - time.monotonic()))


async def _await_return(c: Container, session: LiveSession, opened: float) -> None:
    """The page is gone. If nobody takes the meeting over, it's finished: write the report."""
    end = min(time.monotonic() + RETURN_S, opened + 292.0)
    while time.monotonic() < end and not session.superseded:
        await asyncio.sleep(1.0)
        await session.check_lease()
        bot = session.conv.meet_bot_id
        if not session.superseded and bot and c.meet is not None:
            st = await c.meet.status(bot)
            if st and st[0] in ("call_ended", "done", "fatal"):
                break
    await session.check_lease()
    if not session.superseded:
        await session.finish("Sakhi left the meeting.")


async def _poll(c: Container, session: LiveSession) -> None:
    """Who is here, controls sent from another server, and whether we still hold the meeting."""
    from .websocket_manager import dispatch_command  # circular at import time

    n = 0
    while session.state not in _ENDED and not session.superseded:
        await asyncio.sleep(POLL_S)
        n += 1
        try:
            await session.poll_room()
            await session.check_company()
            if n % 4 == 0:
                await session.check_lease()
            commands = [] if session.handed_off \
                else await c.repo.take_call_commands(session.conv.id)
        except Exception as e:  # noqa: BLE001 - keep the meeting going
            log.warning("meeting poll failed: %s", e)
            continue
        if not session.handed_off and session.past_cap():
            await session.finish("Reached the 30-minute meeting limit.")
        for cmd in commands:
            try:
                await dispatch_command(session, cmd.get("type"), cmd.get("payload") or {})
            except Exception:
                log.exception("meeting command failed")


def parse_at(raw) -> datetime:
    try:
        at = datetime.fromisoformat(str(raw))
        return at if at.tzinfo else utcnow()
    except ValueError:
        return utcnow()
