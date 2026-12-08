"""Optional: copy LLM spans to Langfuse over OpenTelemetry (OTLP/HTTP JSON).

Off unless LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set. Langfuse then receives the
(redacted) prompts and replies of model calls; Supabase stays the source of truth.
"""

import base64
import hashlib

import httpx

from app.core.config import Settings

from .schema import Span


def _hex(s: str, n: int) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[: n * 2]


def _attr(k: str, v) -> dict:
    if isinstance(v, bool):
        return {"key": k, "value": {"boolValue": v}}
    if isinstance(v, int):
        return {"key": k, "value": {"intValue": str(v)}}
    if isinstance(v, float):
        return {"key": k, "value": {"doubleValue": v}}
    return {"key": k, "value": {"stringValue": str(v)[:4000]}}


def to_otlp(spans: list[Span]) -> dict:
    out = []
    for s in spans:
        u = s.attrs.get("usage") or {}
        attrs = [_attr("langfuse.session.id", s.trace_id), _attr("gen_ai.system", s.provider or ""),
                 _attr("gen_ai.request.model", s.model or ""),
                 _attr("langfuse.observation.type", "generation"),
                 _attr("langfuse.observation.input", s.input or ""),
                 _attr("langfuse.observation.output", s.output or "")]
        if u.get("prompt_tokens") is not None:
            attrs.append(_attr("gen_ai.usage.input_tokens", int(u["prompt_tokens"])))
        if u.get("completion_tokens") is not None:
            attrs.append(_attr("gen_ai.usage.output_tokens", int(u["completion_tokens"])))
        if s.cost_usd is not None:
            attrs.append(_attr("gen_ai.usage.cost", float(s.cost_usd)))
        out.append({
            "traceId": _hex(s.trace_id, 16), "spanId": _hex(s.span_id, 8),
            **({"parentSpanId": _hex(s.parent_id, 8)} if s.parent_id else {}),
            "name": s.name, "kind": 3,
            "startTimeUnixNano": str(int(s.start * 1e6)),
            "endTimeUnixNano": str(int((s.end or s.start) * 1e6)),
            "attributes": attrs,
            "status": {"code": 2 if s.status == "error" else 1},
        })
    return {"resourceSpans": [{"resource": {"attributes": [_attr("service.name", "sakhi")]},
                               "scopeSpans": [{"scope": {"name": "sakhi"}, "spans": out}]}]}


def exporter(s: Settings):
    if not (s.langfuse_public_key and s.langfuse_secret_key):
        return None
    auth = base64.b64encode(f"{s.langfuse_public_key}:{s.langfuse_secret_key}".encode()).decode()
    url = s.langfuse_host.rstrip("/") + "/api/public/otel/v1/traces"

    async def send(spans: list[Span]) -> None:
        llm = [x for x in spans if x.track == "llm"]
        if not llm:
            return
        async with httpx.AsyncClient(timeout=10) as http:
            await http.post(url, json=to_otlp(llm), headers={"Authorization": f"Basic {auth}"})

    return send
