"""Sakhi Intelligence API. Real traces are for admins only (ADMIN_EMAILS); the public demo is
served as static files by the frontend and never reaches this API or the database."""

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends

from app.api.profiles import Principal
from app.core.auth import auth_required, verified_email
from app.core.deps import get_container
from app.core.errors import AppError, ErrorKind
from app.models.common import Schema
from app.telemetry import service
from app.telemetry.schema import Reference, Review
from app.telemetry.textmetrics import cer, wer

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/intel", tags=["intelligence"])


async def is_admin(pid: str) -> bool:
    c = get_container()
    if not auth_required(c.settings):
        return True  # local development without sign-in
    email = await verified_email(c, pid)
    return bool(email) and email in c.settings.admin_email_set


async def admin(pid: Principal) -> str:
    if not await is_admin(pid):
        raise AppError(ErrorKind.forbidden, "Only admins can open conversation traces.")
    c = get_container()
    return (await verified_email(c, pid)) or pid


Admin = Annotated[str, Depends(admin)]


@router.get("/me")
async def me(pid: Principal) -> dict:
    return {"admin": await is_admin(pid)}


def _match(s: dict, days: int | None, model: str | None, language: str | None,
           prompt: str | None, agent: str | None) -> bool:
    if days and s.get("started_at") and \
            datetime.fromisoformat(s["started_at"]) < datetime.now(UTC) - timedelta(days=days):
        return False
    return all(not want or s.get(k) == want for k, want in (
        ("model", model), ("language", language), ("prompt_version", prompt),
        ("agent_type", agent)))


async def _rows(days, model, language, prompt, agent) -> list[dict]:
    rows = await get_container().repo.list_analyses(1000)
    return [r for r in rows if _match(r["summary"], days, model, language, prompt, agent)]


@router.get("/overview")
async def overview(_: Admin, days: int | None = 30, model: str | None = None,
                   language: str | None = None, prompt: str | None = None,
                   agent: str | None = None) -> dict:
    all_rows = await get_container().repo.list_analyses(1000)
    rows = [r for r in all_rows if _match(r["summary"], days, model, language, prompt, agent)]
    facets = {k: sorted({r["summary"].get(k) for r in all_rows if r["summary"].get(k)})
              for k in ("model", "language", "prompt_version", "agent_type")}
    return service.overview(rows) | {"facets": facets}


@router.get("/conversations")
async def conversations(_: Admin, days: int | None = None, model: str | None = None,
                        language: str | None = None, prompt: str | None = None,
                        agent: str | None = None) -> dict:
    c = get_container()
    rows = await _rows(days, model, language, prompt, agent)
    seen = {r["trace_id"] for r in rows}
    out = [service.row(r) for r in rows]
    if not any((days, model, language, prompt, agent)):
        for conv in await c.repo.list_recent_conversations(200):
            if conv.id not in seen and conv.mode.value != "phone":
                out.append({"conversation_id": conv.id, "title": None, "mode": conv.mode.value,
                            "started_at": conv.created_at.isoformat(), "outcome": "unknown",
                            "telemetry": "not analysed", "findings": {}})
    return {"rows": out}


async def _conv(conversation_id: str):
    c = get_container()
    conv = await c.repo.get_conversation(conversation_id)
    if conv is None:
        raise AppError(ErrorKind.not_found, "Conversation not found.")
    return c, conv


@router.get("/conversations/{conversation_id}")
async def conversation(conversation_id: str, _: Admin) -> dict:
    c, conv = await _conv(conversation_id)
    d = await service.load(c, conv)
    if d is None:
        raise AppError(ErrorKind.not_found, "Mission not found.")
    stored = await c.repo.get_analysis(conv.id)
    if stored is None or stored.get("evaluator_version") != service.VERSION:
        stored = await service.analyse_and_store(c, conv)
    return service.view(d, stored, await c.repo.list_reviews(conv.id))


@router.post("/conversations/{conversation_id}/analyse")
async def reanalyse(conversation_id: str, _: Admin) -> dict:
    c, conv = await _conv(conversation_id)
    await service.analyse_and_store(c, conv)
    return await conversation(conversation_id, _)


class ReviewIn(Schema):
    target_id: str
    target_type: Literal["finding", "evaluation"]
    verdict: Literal["confirm", "reject", "rescore"]
    result: Literal["pass", "partial", "fail", "n/a"] | None = None
    note: str | None = None


@router.post("/conversations/{conversation_id}/reviews")
async def add_review(conversation_id: str, body: ReviewIn, who: Admin) -> dict:
    c, conv = await _conv(conversation_id)
    r = Review(trace_id=conv.id, reviewer=who, created_at=datetime.now(UTC).isoformat(),
               **body.model_dump())
    await c.repo.add_review(r.model_dump(mode="json"))
    return r.model_dump(mode="json")


class ReferenceIn(Schema):
    event_id: str
    text: str


@router.post("/conversations/{conversation_id}/references")
async def add_reference(conversation_id: str, body: ReferenceIn, who: Admin) -> dict:
    """A verified transcript of one line: scores recognition and re-runs the rules with it."""
    c, conv = await _conv(conversation_id)
    line = next((e for e in await c.repo.list_events(conv.id) if e.id == body.event_id), None)
    if line is None:
        raise AppError(ErrorKind.not_found, "That line isn't in this conversation.")
    ref = Reference(trace_id=conv.id, event_id=line.id, text=body.text.strip(),
                    wer=wer(body.text, line.text), cer=cer(body.text, line.text), reviewer=who,
                    created_at=datetime.now(UTC).isoformat())
    await c.repo.add_reference(ref.model_dump(mode="json"))
    await service.analyse_and_store(c, conv)
    return ref.model_dump(mode="json")


@router.get("/failures")
async def failures(_: Admin, days: int | None = 30, model: str | None = None,
                   language: str | None = None, prompt: str | None = None,
                   agent: str | None = None) -> dict:
    return service.failures(await _rows(days, model, language, prompt, agent))
