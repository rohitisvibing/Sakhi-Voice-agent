"""Records spans without ever slowing down or breaking a conversation.

Spans go into a bounded in-process buffer; a background task writes them in batches. Every
failure is swallowed and counted. Which conversation, turn and parent a span belongs to rides
on context variables, so providers deep in the call stack need no extra arguments: tasks
created inside a conversation inherit its context.
"""

import asyncio
import contextlib
import hashlib
import logging
import re
import time
import zlib
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from .schema import Span

log = logging.getLogger(__name__)

MAX_TEXT = 4000
BATCH = 50
FLUSH_S = 2.0
QUEUE_MAX = 5000


@dataclass
class TraceCtx:
    trace_id: str
    agent_id: str | None = None
    session_id: str | None = None
    secrets: tuple[str, ...] = ()        # values that must never be stored
    sampled: bool = True


_trace: ContextVar[TraceCtx | None] = ContextVar("tel_trace", default=None)
_turn: ContextVar[str | None] = ContextVar("tel_turn", default=None)
_parent: ContextVar[str | None] = ContextVar("tel_parent", default=None)
# A dict an LLM provider fills while a call runs (usage, time to first token, the race).
_call: ContextVar[dict | None] = ContextVar("tel_call", default=None)

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
_KEY = re.compile(r"\b(?:sk|pk|rk|whsec|key|token)[-_][A-Za-z0-9_\-]{12,}|\b[A-Za-z0-9_\-]{40,}\b")


def redact(text: str | None, secrets: tuple[str, ...] = ()) -> str | None:
    if text is None:
        return None
    for s in secrets:
        if s and len(s) >= 3:
            text = text.replace(s, "[redacted]")
    text = _EMAIL.sub("[email]", text)
    text = _PHONE.sub("[phone]", text)
    return _KEY.sub("[secret]", text)


def prompt_version(text: str | None) -> str | None:
    """A short, stable id for a prompt's wording, so changes to it can be compared."""
    return hashlib.sha256(text.encode()).hexdigest()[:8] if text else None


def now_ms() -> float:
    return time.time() * 1000


class Handle:
    """An open span. Set fields while it runs; `end()` records it (once)."""

    def __init__(self, rec: "Recorder | None", span: Span | None) -> None:
        self._rec, self.span, self._done = rec, span, False

    @property
    def id(self) -> str | None:
        return self.span.span_id if self.span else None

    def set(self, **attrs: Any) -> None:
        if self.span is not None:
            self.span.attrs.update({k: v for k, v in attrs.items() if v is not None})

    def end(self, status: str | None = None, *, output: str | None = None,
            error: str | None = None, end: float | None = None, **attrs: Any) -> None:
        if self._done or self.span is None or self._rec is None:
            return
        self._done = True
        s = self.span
        s.end = end if end is not None else now_ms()
        if status:
            s.status = status  # type: ignore[assignment]
        if output is not None:
            s.output = output
        if error:
            s.error = error[:600]
        self.set(**attrs)
        self._rec.emit(s)


_NULL = Handle(None, None)


@dataclass
class Recorder:
    enabled: bool = True
    sample_rate: float = 1.0
    capture_io: bool = True
    retention_days: int = 30
    sink: Any = None                      # an async callable(list[dict]); the repository
    exporter: Any = None                  # optional: an async callable(list[Span])
    pruner: Any = None                    # async callable(before: datetime): drop old spans
    queue: deque = field(default_factory=lambda: deque(maxlen=QUEUE_MAX))
    dropped: int = 0
    written: int = 0
    _task: asyncio.Task | None = None
    _wake: asyncio.Event | None = None
    _last_prune: float = 0.0

    # ---- context ---------------------------------------------------------------------
    def sampled(self, trace_id: str) -> bool:
        if not self.enabled:
            return False
        if self.sample_rate >= 1:
            return True
        return (zlib.crc32(trace_id.encode()) % 10_000) / 10_000 < self.sample_rate

    def bind(self, trace_id: str, *, agent_id: str | None = None, session_id: str | None = None,
             secrets: list[str] | tuple[str, ...] = ()) -> None:
        """From here on in this task (and tasks it starts), spans belong to this conversation."""
        _trace.set(TraceCtx(trace_id, agent_id, session_id,
                            tuple(sorted({s for s in secrets if s}, key=len, reverse=True)),
                            self.sampled(trace_id)))

    @staticmethod
    def set_turn(turn_id: str | None) -> None:
        _turn.set(turn_id)

    @staticmethod
    def turn() -> str | None:
        return _turn.get()

    @staticmethod
    def trace_id() -> str | None:
        ctx = _trace.get()
        return ctx.trace_id if ctx else None

    @staticmethod
    def call_info() -> dict | None:
        return _call.get()

    @staticmethod
    def begin_call() -> dict:
        info: dict = {}
        _call.set(info)
        return info

    # ---- recording -------------------------------------------------------------------
    def start(self, track: str, name: str, *, start: float | None = None,
              parent_id: str | None = None, **fields: Any) -> Handle:
        ctx = _trace.get()
        if ctx is None or not ctx.sampled:
            return _NULL
        try:
            span = Span(trace_id=ctx.trace_id, agent_id=ctx.agent_id, session_id=ctx.session_id,
                        turn_id=fields.pop("turn_id", None) or _turn.get(),
                        parent_id=parent_id if parent_id is not None else _parent.get(),
                        track=track, name=name, start=start if start is not None else now_ms(),
                        **fields)
        except Exception as e:  # noqa: BLE001 - telemetry must never break a conversation
            self.dropped += 1
            log.debug("bad span %s/%s: %s", track, name, e)
            return _NULL
        return Handle(self, span)

    @contextlib.asynccontextmanager
    async def span(self, track: str, name: str, **fields: Any):
        h = self.start(track, name, **fields)
        token = _parent.set(h.id) if h.id else None
        try:
            yield h
        except asyncio.CancelledError:
            h.end("cancelled")
            raise
        except Exception as e:
            h.end("error", error=f"{type(e).__name__}: {e}")
            raise
        else:
            h.end()
        finally:
            if token is not None:
                with contextlib.suppress(ValueError):
                    _parent.reset(token)

    def record(self, track: str, name: str, *, start: float, end: float | None = None,
               status: str = "ok", **fields: Any) -> str | None:
        """A span whose times are already known."""
        h = self.start(track, name, start=start, **fields)
        h.end(status, end=end if end is not None else start)
        return h.id

    def emit(self, span: Span) -> None:
        try:
            ctx = _trace.get()
            secrets = ctx.secrets if ctx and ctx.trace_id == span.trace_id else ()
            for f in ("input", "output", "error"):
                v = getattr(span, f)
                if v is None:
                    continue
                if f != "error" and not self.capture_io:
                    setattr(span, f, f"[not captured: {len(v)} chars]")
                    continue
                v = redact(v, secrets)
                setattr(span, f, v if len(v) <= MAX_TEXT else v[:MAX_TEXT] + " …[truncated]")
            if len(self.queue) == self.queue.maxlen:
                self.dropped += 1
            self.queue.append(span)
            self._kick()
        except Exception as e:  # noqa: BLE001
            self.dropped += 1
            log.debug("span not queued: %s", e)

    # ---- writing ---------------------------------------------------------------------
    def _kick(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._wake is None or self._task is None or self._task.done():
            self._wake = asyncio.Event()
            self._task = loop.create_task(self._run())
        if len(self.queue) >= BATCH:
            self._wake.set()

    async def _run(self) -> None:
        assert self._wake is not None
        while self.queue:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), FLUSH_S)
            self._wake.clear()
            await self.flush()

    async def flush(self) -> None:
        while self.queue:
            batch = [self.queue.popleft() for _ in range(min(BATCH, len(self.queue)))]
            try:
                if self.sink is not None:
                    await self.sink([s.model_dump(mode="json") for s in batch])
                self.written += len(batch)
            except Exception as e:  # noqa: BLE001 - a database outage only costs telemetry
                self.dropped += len(batch)
                log.warning("telemetry write failed (%d spans dropped): %s", len(batch), e)
            if self.exporter is not None:
                with contextlib.suppress(Exception):
                    await self.exporter(batch)

        if self.pruner is not None and time.time() - self._last_prune > 3600:
            self._last_prune = time.time()
            from datetime import UTC, datetime, timedelta
            with contextlib.suppress(Exception):
                await self.pruner(datetime.now(UTC) - timedelta(days=self.retention_days))

    async def drain(self) -> None:
        """Write everything now (end of a conversation, before analysis)."""
        await self.flush()


_recorder = Recorder(enabled=False)


def get() -> Recorder:
    return _recorder


def install(rec: Recorder) -> Recorder:
    global _recorder
    _recorder = rec
    return rec
