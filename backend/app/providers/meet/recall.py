"""Recall.ai: the service whose bot joins a Google Meet and opens our /meet-bot page in it.

Only the backend talks to Recall. Every limit is explicit: a forgotten bot costs money.
"""

import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import time
from collections.abc import Mapping

import httpx

from app.core.config import Settings
from app.core.errors import AppError, ErrorKind
from app.telemetry import recorder as telemetry

log = logging.getLogger(__name__)
BOT_NAME = "Sakhi (AI)"  # not "assistant": that word triggers other bots' bot detection
EVENTS = ("join", "leave", "speech_on", "speech_off")


def _err(message: str, retryable: bool = False) -> AppError:
    return AppError(ErrorKind.upstream, message, provider="Recall", retryable=retryable)


class Recall:
    def __init__(self, s: Settings) -> None:
        self.s = s
        self.base = f"https://{s.recall_region}.recall.ai/api/v1/bot/"

    async def _request(self, method: str, path: str = "", **kw) -> httpx.Response:
        async with httpx.AsyncClient(timeout=20, headers={
                "Authorization": self.s.recall_api_key}) as http:
            return await http.request(method, self.base + path, **kw)

    def body(self, conversation_id: str, url: str, page_url: str, events_url: str) -> dict:
        limit = self.s.meet_limit_seconds
        return {
            "meeting_url": url, "bot_name": BOT_NAME,
            "variant": {"google_meet": "web_4_core"},
            "metadata": {"conversation_id": conversation_id},
            "output_media": {"camera": {"kind": "webpage", "config": {"url": page_url}}},
            "automatic_leave": {
                "waiting_room_timeout": 300, "noone_joined_timeout": 300,
                "everyone_left_timeout": {"timeout": 20},
                "in_call_not_recording_timeout": limit + 60,
                "in_call_recording_timeout": limit + 60},
            "recording_config": {
                "retention": {"type": "timed", "hours": 1},  # the shortest Recall allows
                "realtime_endpoints": [{"type": "webhook", "url": events_url, "events": [
                    f"participant_events.{e}" for e in EVENTS]}]},
        }

    async def join(self, conversation_id: str, url: str, page_url: str, events_url: str) -> str:
        telemetry.get().bind(conversation_id)
        async with telemetry.get().span("orchestration", "meeting bot: join",
                                        provider="recall") as sp:
            bot = await self._join(conversation_id, url, page_url, events_url)
            sp.set(bot_id=bot)
            return bot

    async def _join(self, conversation_id: str, url: str, page_url: str,
                    events_url: str) -> str:
        # Never retried after a timeout: the bot may already be on its way.
        try:
            r = await self._request("POST", json=self.body(conversation_id, url, page_url,
                                                           events_url))
        except httpx.HTTPError as e:
            raise _err("Couldn't reach the meeting service. Try again in a minute.", True) from e
        if r.is_success:
            return str(r.json()["id"])
        log.warning("recall join refused (%s): %s", r.status_code, r.text[:200])
        if r.status_code in (401, 403):
            raise _err("The meeting service rejected Sakhi's key.")
        if r.status_code == 402:
            raise _err("The meeting service account is out of hours.")
        if r.status_code in (429, 507):
            raise _err("The meeting service is busy. Try again in a minute.", True)
        raise _err("The meeting service couldn't join that meeting. Check the link.")

    async def leave(self, bot_id: str) -> bool:
        async with telemetry.get().span("orchestration", "meeting bot: leave",
                                        provider="recall") as sp:
            ok = await self._leave(bot_id)
            if not ok:
                sp.end("error", error="leave not confirmed after 3 tries")
            return ok

    async def _leave(self, bot_id: str) -> bool:
        for attempt in range(3):
            try:
                r = await self._request("POST", f"{bot_id}/leave_call/")
                if r.is_success or r.status_code in (400, 404, 409):
                    return True  # 4xx: it has already left
            except httpx.HTTPError as e:
                log.warning("recall leave failed: %s", type(e).__name__)
            await asyncio.sleep(0.5 * (attempt + 1))
        log.error("recall bot %s could not be told to leave", bot_id)
        return False

    async def status(self, bot_id: str) -> tuple[str, str | None] | None:
        """The latest (code, sub_code), or None when unknown."""
        try:
            r = await self._request("GET", f"{bot_id}/")
            changes = r.json().get("status_changes") if r.is_success else None
        except (httpx.HTTPError, ValueError):
            return None
        if not changes:
            return None
        if any(c.get("code") == "call_ended" for c in changes):
            last = next(c for c in changes if c.get("code") == "call_ended")
        else:
            last = changes[-1]
        return str(last.get("code")), last.get("sub_code")


def verify(secret: str, headers: Mapping[str, str], raw: bytes, *, tolerance: int = 300) -> bool:
    """Recall's signature: HMAC-SHA256 over "<id>.<timestamp>.<body>"."""
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        msg_id, ts = headers["webhook-id"], headers["webhook-timestamp"]
        if not key or abs(time.time() - float(ts)) > tolerance:
            return False
        want = hmac.new(key, f"{msg_id}.{ts}.".encode() + raw, hashlib.sha256).digest()
        for part in headers["webhook-signature"].split():
            version, _, sig = part.partition(",")
            if version == "v1" and hmac.compare_digest(base64.b64decode(sig), want):
                return True
    except (KeyError, ValueError, binascii.Error):
        pass
    return False
