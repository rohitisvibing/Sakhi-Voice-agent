"""OpenRouter LLM provider over its OpenAI-compatible chat completions API (server-side only)."""

import asyncio
import contextlib
import json
import logging
import re
from functools import partial

import httpx
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import ErrorKind, ProviderError, from_http_status, missing_key
from app.telemetry import recorder as telemetry

from .base import LLMProvider, Message, Role, T

log = logging.getLogger(__name__)

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
RETRY_STATUSES = {429, 500, 502, 503, 504}
# Live lines need speed, not deliberation: hidden reasoning tripled turn latency.
NO_REASONING_ROLES = {"live", "simulator"}
LIVE_TASKS = {"turn", "state", "simulate", "persona"}
# Drafting a mission: someone is watching a loading screen, so a stall gets a backup at once.
DRAFT_TASKS = {"extract", "refine"}


def _transient(e: BaseException | None) -> bool:
    return not isinstance(e, ProviderError) or e.retryable


def _parse_json(raw: str) -> dict:
    text = _FENCE.sub("", raw.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model output")
    return json.loads(text[start : end + 1])


class OpenRouterProvider(LLMProvider):
    name = "openrouter"

    def __init__(self, settings: Settings, max_retries: int = 2) -> None:
        self.settings = settings
        self.max_retries = max_retries
        self._client: httpx.AsyncClient | None = None
        self._reasoning_param_ok = True  # some models reject the reasoning switch

    def _http(self) -> httpx.AsyncClient:
        if not self.settings.openrouter_api_key:
            raise missing_key("OpenRouter", "OPENROUTER_API_KEY")
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.settings.openrouter_base_url,
                timeout=self.settings.llm_timeout_s,
                headers={"Authorization": f"Bearer {self.settings.openrouter_api_key}",
                         "X-Title": "Sakhi Voice Agents"},
            )
        return self._client

    async def _chat(self, messages: list[dict], *, role: Role, temperature, max_tokens,
                    response_format: dict | None, timeout: float | None = None,
                    deadline: float | None = None, retries: int | None = None) -> str:
        body: dict = {
            "model": self.settings.model_for(role),
            "messages": messages,
            "temperature": self.settings.llm_temperature if temperature is None else temperature,
            "max_tokens": max_tokens or self.settings.llm_max_tokens,
        }
        if response_format:
            body["response_format"] = response_format
        if role in NO_REASONING_ROLES and self._reasoning_param_ok:
            body["reasoning"] = {"enabled": False}
        body["usage"] = {"include": True}  # tokens and cost come back with the reply
        info = telemetry.get().call_info()
        client = self._http()
        max_retries = self.max_retries if retries is None else retries
        for attempt in range(max_retries + 1):
            if info is not None:
                info["attempts"] = info.get("attempts", 0) + 1
            try:
                # httpx's timeout restarts on every byte, and OpenRouter sends keep-alives while a
                # model hangs, so a real deadline needs its own clock.
                r = await asyncio.wait_for(
                    client.post("/chat/completions", json=body,
                                timeout=timeout or self.settings.llm_timeout_s), deadline)
            except (httpx.HTTPError, TimeoutError) as e:
                if attempt < max_retries:
                    log.warning("OpenRouter %s (attempt %d); retrying", type(e).__name__,
                                attempt + 1)
                    await asyncio.sleep(0.3 * 2**attempt)
                    continue
                raise ProviderError(ErrorKind.upstream, "Could not reach OpenRouter.",
                                    provider="OpenRouter", retryable=True) from e
            if r.status_code in RETRY_STATUSES and attempt < max_retries:
                wait = float(r.headers.get("retry-after") or 0.6 * 2**attempt)
                log.warning("OpenRouter %s (attempt %d); retrying in %.1fs", r.status_code,
                            attempt + 1, wait)
                await asyncio.sleep(wait)
                continue
            if r.status_code == 400 and "reasoning" in body and "reasoning" in r.text.lower():
                log.warning("Model rejected the reasoning switch; sending without it")
                self._reasoning_param_ok = False
                body.pop("reasoning")
                continue
            if r.status_code >= 400:
                ra = r.headers.get("retry-after")
                raise from_http_status("OpenRouter", r.status_code, r.text,
                                       float(ra) if ra else None)
            data = r.json()
            if info is not None:
                _note(info, data)
            if "error" in data and not data.get("choices"):
                err = data["error"]
                raise from_http_status("OpenRouter", int(err.get("code") or 502),
                                       str(err.get("message", "")))
            choices = data.get("choices") or []
            if not choices:
                raise ProviderError(ErrorKind.upstream, "OpenRouter returned no choices.",
                                    provider="OpenRouter", retryable=True)
            return choices[0].get("message", {}).get("content") or ""
        raise ProviderError(ErrorKind.upstream, "OpenRouter request failed.",
                            provider="OpenRouter", retryable=True)

    async def _stream(self, body: dict, began: asyncio.Event) -> str:
        """One streamed completion. Sets `began` at the first word (keep-alives don't count)."""
        out: list[str] = []
        finished = False
        info = telemetry.get().call_info()
        sent = telemetry.now_ms()
        async with self._http().stream("POST", "/chat/completions",
                                       json={**body, "stream": True, "usage": {"include": True}},
                                       timeout=self.settings.llm_timeout_draft_s) as r:
            if r.status_code >= 400:
                await r.aread()
                ra = r.headers.get("retry-after")
                raise from_http_status("OpenRouter", r.status_code, r.text,
                                       float(ra) if ra else None)
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if chunk.get("error"):
                    err = chunk["error"]
                    code = err.get("code")
                    raise from_http_status("OpenRouter", code if isinstance(code, int) else 502,
                                           str(err.get("message", "")))
                if info is not None and chunk.get("usage"):
                    _note(info, chunk)
                for ch in chunk.get("choices") or []:
                    if text := (ch.get("delta") or {}).get("content"):
                        out.append(text)
                        if info is not None and not began.is_set():
                            info.setdefault("ttft_ms", round(telemetry.now_ms() - sent))
                        began.set()
                    finished = finished or bool(ch.get("finish_reason"))
        if not finished or not out:
            raise ProviderError(ErrorKind.upstream, "OpenRouter ended the reply early.",
                                provider="OpenRouter", retryable=True)
        return "".join(out)

    async def _chat_raced(self, messages: list[dict], *, role: Role, temperature, max_tokens,
                          response_format: dict | None) -> str:
        """Start one draft; if it stalls, start another elsewhere and keep whichever ends first."""
        s = self.settings
        body: dict = {
            "model": s.model_for(role), "messages": messages,
            "temperature": s.llm_temperature if temperature is None else temperature,
            "max_tokens": max_tokens or s.llm_max_tokens,
        }
        if response_format:
            body["response_format"] = response_format
        began = asyncio.Event()
        first = asyncio.create_task(self._stream(body, began))
        word = asyncio.create_task(began.wait())
        tasks = [first]
        try:
            async with asyncio.timeout(s.llm_timeout_draft_s):
                await asyncio.wait({first, word}, timeout=s.llm_hedge_after_s,
                                   return_when=asyncio.FIRST_COMPLETED)
                if began.is_set() and not first.done():
                    await asyncio.wait({first}, timeout=s.llm_hedge_slow_s)
                if first.done() and (not first.exception() or not _transient(first.exception())):
                    return first.result()
                log.warning("draft stalled or failed; racing a second one")
                if (info := telemetry.get().call_info()) is not None:
                    info["hedged"] = True
                backup = {**body, "provider": {"ignore": [s.llm_hedge_ignore]}} \
                    if s.llm_hedge_ignore else body
                tasks.append(asyncio.create_task(self._stream(backup, asyncio.Event())))
                pending = {t for t in tasks if not t.done()}
                while pending:
                    done, pending = await asyncio.wait(pending,
                                                       return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        if not t.exception():
                            if (info := telemetry.get().call_info()) is not None:
                                info["winner"] = "first" if t is first else "backup"
                            return t.result()
                raise first.exception()
        except (httpx.HTTPError, TimeoutError, ValueError) as e:
            raise ProviderError(ErrorKind.upstream, "Could not reach OpenRouter.",
                                provider="OpenRouter", retryable=True) from e
        finally:
            for t in (*tasks, word):
                t.cancel()
            await asyncio.gather(*tasks, word, return_exceptions=True)

    async def _chat_draft(self, messages: list[dict], **kw) -> str:
        try:
            return await self._chat_raced(messages, **kw)
        except ProviderError as e:
            if not _transient(e):
                raise
            log.warning("both drafts failed (%s); one last try", e)
            if (info := telemetry.get().call_info()) is not None:
                info["last_try"] = True
        return await self._chat(messages, deadline=self.settings.llm_timeout_draft_s, retries=0,
                                **kw)

    async def complete_json(self, schema: type[T], messages: list[Message], *, task: str,
                            role: Role = "conversation", temperature=None, max_tokens=None) -> T:
        async with _llm_span(self.settings.model_for(role), task, role, messages) as (span, info):
            out = await self._complete_json(schema, messages, task=task, role=role,
                                            temperature=temperature, max_tokens=max_tokens)
            _finish(span, info, out.model_dump_json())
            return out

    async def _complete_json(self, schema: type[T], messages: list[Message], *, task: str,
                             role: Role, temperature, max_tokens) -> T:
        json_schema = schema.model_json_schema()
        # Anthropic models cache the stable prefix (system prompt, mission, profile) so live
        # turns only pay for the new part of the prompt.
        cache = self.settings.model_for(role).startswith("anthropic/")
        msgs = [m.as_dict(cache_control=cache) for m in messages]
        msgs.append({
            "role": "system",
            "content": "Respond with a single JSON object matching this JSON Schema. "
                       "No prose, no markdown.\n" + json.dumps(json_schema),
        })
        fmt: dict = {"type": "json_schema",
                     "json_schema": {"name": schema.__name__, "schema": json_schema,
                                     "strict": False}}
        draft = task in DRAFT_TASKS
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                send = self._chat_draft if draft else partial(
                    self._chat,
                    timeout=self.settings.llm_timeout_live_s if task in LIVE_TASKS else None)
                raw = await send(msgs, role=role, temperature=temperature, max_tokens=max_tokens,
                                 response_format=fmt)
            except ProviderError as e:
                # Some models reject json_schema; fall back to json_object once.
                if fmt["type"] == "json_schema" and e.kind == ErrorKind.upstream \
                        and not e.retryable:
                    fmt = {"type": "json_object"}
                    continue
                raise
            try:
                return schema.model_validate(_parse_json(raw))
            except (ValueError, ValidationError) as e:
                last_err = e
                log.warning("LLM %s returned invalid JSON (attempt %d): %s", task, attempt + 1, e)
                if attempt >= 1:
                    break
                msgs.append({"role": "assistant", "content": raw[:4000]})
                msgs.append({"role": "user", "content":
                             f"That output was invalid: {str(e)[:800]}. Return corrected JSON only."})
        raise ProviderError(ErrorKind.invalid_output,
                            f"The model returned an invalid {schema.__name__} for {task}.",
                            provider="OpenRouter", retryable=True) from last_err

    async def complete_text(self, messages: list[Message], *, task: str,
                            role: Role = "conversation", temperature=None, max_tokens=None) -> str:
        async with _llm_span(self.settings.model_for(role), task, role, messages) as (span, info):
            out = (await self._chat([m.as_dict() for m in messages], role=role,
                                    temperature=temperature, max_tokens=max_tokens,
                                    response_format=None)).strip()
            _finish(span, info, out)
            return out


def _note(info: dict, data: dict) -> None:
    """Usage and routing from an OpenRouter reply (or the last streamed chunk)."""
    u = data.get("usage") or {}
    if u:
        info["usage"] = {k: u.get(k) for k in ("prompt_tokens", "completion_tokens", "cost")
                         if u.get(k) is not None}
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens")
        if cached is not None:
            info["usage"]["cached_tokens"] = cached
        # With your own provider key (BYOK) OpenRouter's own charge is 0; the model's real cost
        # is the upstream one.
        upstream = (u.get("cost_details") or {}).get("upstream_inference_cost")
        if u.get("is_byok") and upstream is not None:
            info["usage"]["cost"] = upstream
            info["usage"]["byok"] = True
    if data.get("provider"):
        info["routed_to"] = data["provider"]


@contextlib.asynccontextmanager
async def _llm_span(model: str, task: str, role: str, messages: list[Message]):
    rec = telemetry.get()
    info = rec.begin_call()
    system = next((m.content for m in messages if m.role == "system"), None)
    prompt = "\n\n".join(f"[{m.role}] {m.content}" for m in messages)
    async with rec.span("llm", task, provider="openrouter", model=model, input=prompt,
                        attrs={"task": task, "role": role,
                               "prompt_version": telemetry.prompt_version(system),
                               "context_chars": len(prompt)}) as span:
        try:
            yield span, info
        finally:
            span.set(**{k: v for k, v in info.items() if k != "usage"})
            if info.get("usage"):
                span.set(usage=info["usage"])
                if span.span is not None and info["usage"].get("cost") is not None:
                    span.span.cost_usd = float(info["usage"]["cost"])


def _finish(span: telemetry.Handle, info: dict, output: str) -> None:
    if span.span is not None:
        span.span.output = output
