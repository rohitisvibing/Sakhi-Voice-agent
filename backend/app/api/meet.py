"""Google Meet: adding Sakhi to a meeting, taking her out, and Recall's signed events."""

import json
import logging
from typing import Literal

from fastapi import APIRouter, Request

from app.api.ownership import owned_conversation
from app.api.profiles import Principal
from app.core import meet_tokens as tokens
from app.core.deps import Container, get_container
from app.core.errors import AppError, ErrorKind
from app.models.common import Schema, utcnow
from app.models.conversation import (
    MEET_ENDED,
    Conversation,
    ConversationMode,
    ConversationState,
    MeetStatus,
)
from app.models.mission import MissionStatus
from app.models.principal import PrincipalProfile
from app.models.transcript import EventKind, Speaker, TranscriptEvent
from app.providers.meet.recall import verify
from app.realtime.meet_stream import parse_at
from app.realtime.session import LiveSession
from app.services import billing

log = logging.getLogger(__name__)
router = APIRouter(tags=["meet"])
_OVER = (ConversationState.completed, ConversationState.failed)
MAX_BODY = 65_536
REPORT_IDLE_S = 20.0  # how long the meeting's own server gets to write the report

NOTES = {
    MeetStatus.waiting: "Sakhi is asking to join. Admit her from the meeting.",
    MeetStatus.denied: "Nobody admitted Sakhi. Ask the host to let her in, then add her again.",
    MeetStatus.blocked: "Google didn't let Sakhi ask to join this meeting.",
    MeetStatus.failed: "Sakhi couldn't join the meeting.",
}


class JoinRequest(Schema):
    confirm: Literal[True]


def status_of(code: str, sub: str | None) -> MeetStatus | None:
    sub = sub or ""
    if "blocked" in sub or "knocking_disabled" in sub:
        return MeetStatus.blocked
    match code:
        case "joining_call":
            return MeetStatus.joining
        case "in_waiting_room":
            return MeetStatus.waiting
        case "in_call_not_recording" | "in_call_recording" | "recording_permission_allowed":
            return MeetStatus.in_meeting
        case "call_ended" | "done":
            if "waiting_room" in sub or "denied" in sub or "not_accepted" in sub:
                return MeetStatus.denied
            return MeetStatus.left
        case "fatal":
            return MeetStatus.failed
    return None


async def apply_status(c: Container, conv: Conversation, status: MeetStatus) -> None:
    """Move the status forward; a meeting Sakhi never got into is closed here."""
    if not await c.repo.set_meet_status(conv.id, status.value):
        return
    if note := NOTES.get(status):
        await c.repo.add_event(TranscriptEvent(
            conversation_id=conv.id, speaker=Speaker.system, kind=EventKind.event, text=note,
            meta={"meet_status": status.value}))
    if status in (MeetStatus.denied, MeetStatus.blocked, MeetStatus.failed, MeetStatus.left):
        fresh = await c.repo.get_conversation(conv.id)
        # Once she has been in, the server holding the meeting finishes it and reports.
        if fresh and fresh.meet_started_at is None and fresh.state not in _OVER \
                and fresh.meet_epoch == 0:
            await c.repo.update_meet(conv.id, state=ConversationState.failed.value
                                     if c.repo.name == "supabase" else ConversationState.failed,
                                     ended_at=utcnow())


async def refresh(c: Container, conv: Conversation) -> None:
    """Ask Recall where the bot is (while someone is watching it join or leave)."""
    if not conv.meet_bot_id or c.meet is None:
        return
    if conv.state in _OVER:
        # The meeting was finished but its server was cut off: make sure the bot is out.
        if conv.meet_epoch > 0 and conv.meet_status not in MEET_ENDED \
                and await c.meet.leave(conv.meet_bot_id):
            await c.repo.set_meet_status(conv.id, MeetStatus.left.value)
        return
    got = await c.meet.status(conv.meet_bot_id)
    status = status_of(*got) if got else None
    if not status:
        return
    await apply_status(c, conv, status)
    quiet = (utcnow() - conv.updated_at).total_seconds()
    if status in MEET_ENDED and conv.meet_epoch > 0 and quiet > 90:
        # She's out and the server that held the meeting died before finishing it.
        await finish_orphan(c, conv.id)


async def finish_orphan(c: Container, conversation_id: str) -> None:
    epoch = await c.repo.claim_meeting(conversation_id)  # only one caller gets to finish it
    conv = await c.repo.get_conversation(conversation_id)
    mission = await c.repo.get_mission(conv.mission_id) if conv else None
    if epoch is None or conv is None or mission is None:
        return
    conv.meet_epoch = epoch
    profile = await c.repo.get_profile(mission.principal_id) \
        or PrincipalProfile.blank(mission.principal_id)
    session = LiveSession(c, conv, mission, profile, await c.repo.list_events(conv.id),
                          await c.repo.list_approvals(conv.id))
    session.restore(conv.meet_checkpoint)
    await session.poll_room()
    await session.finish("Sakhi left the meeting.")
    if session.report_task:
        await session.report_task


def owes_report(conv: Conversation) -> bool:
    return (conv.mode == ConversationMode.meet and conv.state == ConversationState.completed
            and conv.meet_epoch > 0)


async def ensure_report(c: Container, conv: Conversation) -> bool:
    """Write the outcome of a finished meeting whose server was frozen before it could.
    False while another server still has it."""
    if not owes_report(conv) or not await c.repo.claim_report(conv.id, REPORT_IDLE_S):
        return False
    log.info("finishing meeting %s, left without a report", conv.id)
    if await c.repo.set_meet_status(conv.id, MeetStatus.left.value) \
            and conv.meet_bot_id and c.meet is not None:
        await c.meet.leave(conv.meet_bot_id)
    conv = await c.repo.get_conversation(conv.id) or conv
    mission = await c.repo.get_mission(conv.mission_id)
    if mission is None:
        return False
    profile = await c.repo.get_profile(mission.principal_id) \
        or PrincipalProfile.blank(mission.principal_id)
    session = LiveSession(c, conv, mission, profile, await c.repo.list_events(conv.id),
                          await c.repo.list_approvals(conv.id))
    session.restore(conv.meet_checkpoint)
    await session.poll_room()
    mission.status = MissionStatus.completed
    await c.repo.save_mission(mission)
    await session._generate_report()
    return await c.repo.get_report(conv.id) is not None


@router.post("/api/conversations/{conversation_id}/join", response_model=Conversation)
async def join(conversation_id: str, body: JoinRequest, pid: Principal) -> Conversation:
    c = get_container()
    conv, mission = await owned_conversation(c, conversation_id, pid)
    if conv.mode != ConversationMode.meet or not conv.meet_url:
        raise AppError(ErrorKind.invalid_state, "This conversation isn't a meeting.")
    if not (c.settings.meet_configured and c.meet is not None):
        raise AppError(ErrorKind.missing_key, "Google Meet isn't set up on this server yet.")
    await billing.check_can_start_call(c, mission)
    if not await c.repo.claim_join(conv.id):
        raise AppError(ErrorKind.invalid_state, "Sakhi was already added to this meeting.")
    s = c.settings
    base = s.public_base_url.rstrip("/")
    # Covers the wait to be admitted, the meeting and a late reconnect.
    token = tokens.make(s.link_secret, conv.id, 600 + s.meet_limit_seconds + 300)
    try:
        bot = await c.meet.join(conv.id, conv.meet_url, f"{base}/meet-bot#{token}",
                                f"{base}/api/meet/recall/events")
    except AppError:
        await apply_status(c, conv, MeetStatus.failed)
        raise
    await c.repo.update_meet(conv.id, meet_bot_id=bot)
    fresh = await c.repo.get_conversation(conv.id)
    if fresh and fresh.state in _OVER:  # cancelled while the bot was being created
        await c.meet.leave(bot)
    return fresh or conv


@router.post("/api/conversations/{conversation_id}/leave", response_model=Conversation)
async def leave(conversation_id: str, pid: Principal) -> Conversation:
    c = get_container()
    conv, _ = await owned_conversation(c, conversation_id, pid)
    if conv.mode != ConversationMode.meet:
        raise AppError(ErrorKind.invalid_state, "This conversation isn't a meeting.")
    fresh = await c.repo.get_conversation(conversation_id) or conv
    if fresh.state in _OVER:
        return fresh
    if fresh.meet_started_at is None and fresh.meet_epoch == 0:
        await c.repo.set_meet_status(conversation_id, MeetStatus.left.value)
        await c.repo.update_meet(conversation_id, state=ConversationState.failed.value
                                 if c.repo.name == "supabase" else ConversationState.failed,
                                 ended_at=utcnow())
    else:
        await c.repo.add_call_command(conversation_id, "end", {})
    latest = await c.repo.get_conversation(conversation_id) or fresh
    if latest.meet_bot_id and c.meet is not None \
            and not await c.meet.leave(latest.meet_bot_id):
        raise AppError(ErrorKind.upstream, "Couldn't reach the meeting service. Remove Sakhi from "
                       "inside Google Meet.", provider="Recall", retryable=True)
    return latest


@router.post("/api/meet/recall/events")
async def recall_events(req: Request) -> dict:
    c = get_container()
    raw = await req.body()
    if len(raw) > MAX_BODY or not verify(c.settings.recall_webhook_secret, req.headers, raw):
        raise AppError(ErrorKind.unauthorized, "Invalid signature.")
    try:
        msg = json.loads(raw)
        event, data = str(msg["event"]), msg["data"]
        bot = data["bot"]
        conv_id = str((bot.get("metadata") or {}).get("conversation_id") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"ok": True}
    conv = await c.repo.get_conversation(conv_id) if conv_id else None
    if conv is None or (conv.meet_bot_id and conv.meet_bot_id != bot.get("id")):
        return {"ok": True}
    inner = data.get("data") or {}
    kind, _, what = event.partition(".")
    if kind == "participant_events" and what in ("join", "leave", "speech_on", "speech_off"):
        p = inner.get("participant") or {}
        await c.repo.add_meet_event({
            "id": req.headers["webhook-id"], "conversation_id": conv.id, "kind": what,
            "participant_id": str(p.get("id")), "name": (p.get("name") or "")[:80] or None,
            "at": parse_at((inner.get("timestamp") or {}).get("absolute")).isoformat()})
    elif kind == "bot":
        status = status_of(what, inner.get("sub_code"))
        if status:
            await apply_status(c, conv, status)
    return {"ok": True}
