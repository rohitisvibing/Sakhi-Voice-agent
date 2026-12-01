import base64

import httpx
import pytest
import respx

from app.core.config import Settings
from app.core.errors import ErrorKind, ProviderError
from app.models.engine import SimulatorTurn
from app.providers.llm.base import Message
from app.providers.llm.openrouter import OpenRouterProvider
from app.providers.tts.base import Voice
from app.providers.tts.sarvam import SarvamTTS, strip_wav


def s(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


async def test_openrouter_missing_key():
    with pytest.raises(ProviderError) as e:
        await OpenRouterProvider(s()).complete_json(SimulatorTurn, [Message("user", "hi")],
                                                    task="t")
    assert e.value.kind == ErrorKind.missing_key and "OPENROUTER_API_KEY" in e.value.message


def _chat(content: str) -> dict:
    return {"id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content}}]}


@respx.mock
async def test_openrouter_rate_limit_maps_to_typed_error():
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(429, json={"error": {"message": "slow down"}},
                                    headers={"retry-after": "3"}))
    p = OpenRouterProvider(s(openrouter_api_key="k"), max_retries=0)
    with pytest.raises(ProviderError) as e:
        await p.complete_json(SimulatorTurn, [Message("user", "hi")], task="t")
    assert e.value.kind == ErrorKind.rate_limited and e.value.retryable


@respx.mock
async def test_openrouter_invalid_json_is_retried_once():
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=[
        httpx.Response(200, json=_chat("not json")),
        httpx.Response(200, json=_chat('```json\n{"text": "Hello"}\n```')),
    ])
    p = OpenRouterProvider(s(openrouter_api_key="k"))
    out = await p.complete_json(SimulatorTurn, [Message("user", "hi")], task="t")
    assert out.text == "Hello" and route.call_count == 2


@respx.mock
async def test_openrouter_5xx_is_upstream_error():
    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(503, json={"error": {"message": "down"}}))
    p = OpenRouterProvider(s(openrouter_api_key="k"), max_retries=0)
    with pytest.raises(ProviderError) as e:
        await p.complete_json(SimulatorTurn, [Message("user", "hi")], task="t")
    assert e.value.kind == ErrorKind.upstream


def _wav(pcm: bytes) -> bytes:
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(pcm)
    return buf.getvalue()


def test_strip_wav():
    pcm = b"\x01\x02" * 100
    assert strip_wav(_wav(pcm)) == pcm
    assert strip_wav(pcm) == pcm


@respx.mock
async def test_tts_falls_back_to_rest_when_stream_fails(monkeypatch):
    pcm = b"\x00\x01" * 50
    respx.post("https://api.sarvam.ai/text-to-speech").mock(return_value=httpx.Response(
        200, json={"audios": [base64.b64encode(_wav(pcm)).decode()]}))
    tts = SarvamTTS(s(sarvam_api_key="k", sarvam_ws_url="ws://127.0.0.1:9"))
    chunks = [c async for c in tts.synthesize("Hello", Voice("priya", "en-IN"))]
    assert b"".join(chunks) == pcm


async def test_tts_missing_key_and_unsupported_language():
    tts = SarvamTTS(s())
    with pytest.raises(ProviderError) as e:
        [c async for c in tts.synthesize("hi", Voice("priya", "en-IN"))]
    assert e.value.kind == ErrorKind.missing_key
    tts = SarvamTTS(s(sarvam_api_key="k"))
    with pytest.raises(ProviderError) as e:
        [c async for c in tts.synthesize("hi", Voice("priya", "fr-FR"))]
    assert e.value.kind == ErrorKind.unsupported_language


@respx.mock
async def test_tts_quota_error_is_not_retried():
    respx.post("https://api.sarvam.ai/text-to-speech").mock(
        return_value=httpx.Response(402, json={"error": {"code": "insufficient_quota_error"}}))
    tts = SarvamTTS(s(sarvam_api_key="k", sarvam_ws_url="ws://127.0.0.1:9"))
    with pytest.raises(ProviderError) as e:
        [c async for c in tts.synthesize("hi", Voice("priya", "en-IN"))]
    assert e.value.kind == ErrorKind.quota_exhausted


@respx.mock
async def test_openrouter_hung_request_times_out_and_retries():
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=[
        httpx.ReadTimeout("hung"),
        httpx.Response(200, json=_chat('{"text": "Hi"}')),
    ])
    p = OpenRouterProvider(s(openrouter_api_key="k", llm_timeout_live_s=0.5))
    out = await p.complete_json(SimulatorTurn, [Message("user", "hi")], task="turn")
    assert out.text == "Hi" and route.call_count == 2
    assert route.calls[0].request.extensions["timeout"]["read"] == 0.5


@respx.mock
async def test_live_calls_switch_reasoning_off_and_cache_the_prefix():
    import json as _json
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=_chat('{"text": "Hi"}')))
    p = OpenRouterProvider(s(openrouter_api_key="k"))
    await p.complete_json(SimulatorTurn, [Message("system", "rules", cache=True),
                                          Message("user", "hi")], task="turn", role="live")
    body = _json.loads(route.calls[0].request.content)
    assert body["model"] == "anthropic/claude-haiku-5.5"
    assert body["reasoning"] == {"enabled": False}
    assert body["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["messages"][1]["content"] == "hi"


@respx.mock
async def test_reasoning_switch_is_dropped_if_the_model_rejects_it():
    import json as _json
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=[
        httpx.Response(400, json={"error": {"message": "reasoning is not supported"}}),
        httpx.Response(200, json=_chat('{"text": "Hi"}')),
    ])
    p = OpenRouterProvider(s(openrouter_api_key="k"))
    out = await p.complete_json(SimulatorTurn, [Message("user", "hi")], task="turn", role="live")
    assert out.text == "Hi"
    assert "reasoning" not in _json.loads(route.calls[1].request.content)


async def test_prerendered_audio_plays_while_still_rendering():
    import asyncio

    from app.realtime.audio_buffer import AudioBuffer
    gate = asyncio.Event()

    async def tts():
        yield b"a"
        await gate.wait()
        yield b"b"

    buf = AudioBuffer(tts())
    got = []

    async def read():
        async for c in buf:
            got.append(c)

    reader = asyncio.create_task(read())
    await asyncio.sleep(0.01)
    assert got == [b"a"]  # first chunk is out before rendering finished
    gate.set()
    await reader
    assert got == [b"a", b"b"]


async def test_prerender_failure_is_raised_to_the_reader_for_fallback():
    from app.realtime.audio_buffer import AudioBuffer

    async def tts():
        raise ProviderError(ErrorKind.speech_failed, "down")
        yield b""  # pragma: no cover

    buf = AudioBuffer(tts())
    with pytest.raises(ProviderError):
        async for _ in buf:
            pass


def test_language_is_guessed_from_the_script():
    from app.providers.languages import guess_code
    assert guess_code("ಬಾಡಿಗೆ ₹35,000") == "kn-IN"
    assert guess_code("किराया ₹35,000 है") == "hi-IN"
    assert guess_code("Rent is ₹35,000") is None


@respx.mock
async def test_translation_passes_an_explicit_language_when_tag_is_missing():
    import json as _json

    from app.providers.translate.sarvam import SarvamTranslator
    route = respx.post("https://api.sarvam.ai/translate").mock(
        return_value=httpx.Response(200, json={"translated_text": "The rent"}))
    out = await SarvamTranslator(s(sarvam_api_key="k")).to_english("ಬಾಡಿಗೆ", "auto")
    assert out == "The rent"
    assert _json.loads(route.calls[0].request.content)["source_language_code"] == "kn-IN"


async def test_a_hung_draft_is_cut_off_and_retried_once():
    import asyncio

    from app.core.errors import ProviderError

    p = OpenRouterProvider(s(openrouter_api_key="k", llm_timeout_draft_s=0.05))
    tries = 0

    class Hung:
        async def post(self, *a, **k):
            nonlocal tries
            tries += 1
            await asyncio.sleep(30)

    p._client = Hung()
    with pytest.raises(ProviderError):
        await p._chat([], role="extraction", temperature=0, max_tokens=10, response_format=None,
                      deadline=0.05, retries=1)
    assert tries == 2


def _draft_provider(monkeypatch, *scripts):
    """Each script is (delay before the first word, total delay, result or error)."""
    import asyncio
    p = OpenRouterProvider(s(openrouter_api_key="k", llm_hedge_after_s=0.05,
                             llm_hedge_slow_s=0.1, llm_timeout_draft_s=0.6))
    calls, cancelled = [], []

    async def stream(body, began):
        n = len(calls)
        calls.append(body)
        first, total, result = scripts[n]
        try:
            await asyncio.sleep(first)
            if not isinstance(result, Exception):
                began.set()
            await asyncio.sleep(total - first)
        except asyncio.CancelledError:
            cancelled.append(n)
            raise
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(p, "_stream", stream)
    return p, calls, cancelled


async def _race(p):
    return await p._chat_raced([], role="extraction", temperature=0, max_tokens=10,
                               response_format=None)


@pytest.mark.parametrize("scripts,want,count", [
    ([(0, 0.02, "one")], "one", 1),                              # healthy: no second request
    ([(9, 9, "one"), (0, 0.02, "two")], "two", 2),               # never starts
    ([(0, 9, "one"), (0, 0.02, "two")], "two", 2),               # starts, then stalls
    ([(0.1, 0.12, "one"), (9, 9, "two")], "one", 2),             # slow start still wins
    ([(0, 0, httpx.ReadError("x")), (0, 0.02, "two")], "two", 2),  # fails at once
    ([(0.1, 0.2, "one"), (0, 0, httpx.ReadError("x"))], "one", 2),  # backup fails
])
async def test_a_stalled_draft_races_a_backup(monkeypatch, scripts, want, count):
    p, calls, cancelled = _draft_provider(monkeypatch, *scripts)
    assert await _race(p) == want and len(calls) == count
    assert "provider" not in calls[0]
    if count == 2:
        assert calls[1]["provider"] == {"ignore": ["anthropic"]}
    assert len(cancelled) == sum(1 for x in scripts if x[1] == 9)


async def test_a_rejected_draft_is_not_raced(monkeypatch):
    err = ProviderError(ErrorKind.quota_exhausted, "no", provider="OpenRouter", retryable=False)
    p, calls, _ = _draft_provider(monkeypatch, (0, 0, err))
    with pytest.raises(ProviderError) as e:
        await _race(p)
    assert e.value is err and len(calls) == 1


@respx.mock
async def test_streamed_draft_ignores_keepalives_and_refuses_a_cut_off_reply():
    import asyncio
    url = "https://openrouter.ai/api/v1/chat/completions"
    ok = (': OPENROUTER PROCESSING\n\ndata: {"choices":[{"delta":{"content":"{\\"a\\""}}]}\n\n'
          'data: {"choices":[{"delta":{"content":":1}"},"finish_reason":"stop"}]}\n\n'
          'data: [DONE]\n\n')
    p = OpenRouterProvider(s(openrouter_api_key="k"))
    respx.post(url).mock(return_value=httpx.Response(200, text=ok))
    assert await p._stream({}, asyncio.Event()) == '{"a":1}'
    respx.post(url).mock(return_value=httpx.Response(200, text=ok.split("data: {")[0]))
    began = asyncio.Event()
    with pytest.raises(ProviderError):
        await p._stream({}, began)
    assert not began.is_set()
