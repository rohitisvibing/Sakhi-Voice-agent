"""Sarvam Translate for live counterparty lines, with an LLM fallback."""

import logging
import re

import httpx

from app.core.config import Settings
from app.core.errors import AppError, ErrorKind, ProviderError, from_http_status, missing_key
from app.providers.languages import guess_code
from app.providers.llm.base import LLMProvider, Message

from .base import TranslationProvider

log = logging.getLogger(__name__)
MAX_CHARS = 1000


_GLUED = re.compile(r"(\d)(?=[^\d\s,.\-/%₹])")


def _unglue(text: str) -> str:
    """'15000ಕ್ಕೆ' reads to the translator as one strange word: give the number room."""
    return _GLUED.sub(r"\1 ", text)


def _amounts(text: str) -> set[float]:
    from app.services.policy_guard import extract_amounts  # services import providers
    return {v for v in extract_amounts(text) if v >= 100}


class SarvamTranslator(TranslationProvider):
    name = "sarvam"

    def __init__(self, settings: Settings, fallback: LLMProvider | None = None) -> None:
        self.s = settings
        self.fallback = fallback
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.s.sarvam_base_url, timeout=8)
        return self._client

    async def to_english(self, text: str, source_language_code: str = "auto") -> str:
        """English for the principal, with every amount exactly as said: a wrong figure here
        could make them approve the wrong deal."""
        source = source_language_code
        if not source or source == "auto" or source == "en-IN":
            # Auto-detection fails on short or code-mixed lines; the script is a safer guide.
            source = guess_code(text) or "auto"
        said = _amounts(text)
        try:
            out = await self._sarvam(_unglue(text), source)
            if said <= _amounts(out):  # every figure said survives (words may add more)
                return out
            log.warning("Sarvam translation changed an amount; asking the LLM instead")
        except AppError as e:
            if self.fallback is None or self.fallback.is_demo:
                raise
            log.warning("Sarvam translate failed (%s); using the LLM", e.message)
            out = None
        if self.fallback is not None and not self.fallback.is_demo:
            llm = (await self.fallback.complete_text(
                [Message("system", "This is one line someone said aloud in a negotiation (often "
                                   "about rent or a price), possibly in colloquial speech. "
                                   "Translate it into English faithfully and literally: don't "
                                   "add meaning (an offer is not a discount). Keep every number "
                                   "exactly as written, in digits. Output only the translation."),
                 Message("user", text)],
                task="translate", role="live", temperature=0, max_tokens=400)).strip()
            if said <= _amounts(llm) or out is None:
                out = llm
        assert out is not None
        lost = said - _amounts(out)
        if lost:
            # Never let a changed figure through silently.
            out += " [as said: " + ", ".join(f"₹{v:,.0f}" for v in sorted(lost)) + "]"
        return out

    async def _sarvam(self, text: str, source: str) -> str:
        if not self.s.sarvam_api_key:
            raise missing_key("Sarvam", "SARVAM_API_KEY")
        body = {"input": text[:MAX_CHARS], "source_language_code": source or "auto",
                "target_language_code": "en-IN", "model": self.s.sarvam_translate_model}
        try:
            r = await self._http().post("/translate", json=body,
                                        headers={"api-subscription-key": self.s.sarvam_api_key})
        except httpx.HTTPError as e:
            raise ProviderError(ErrorKind.upstream, "Could not reach Sarvam Translate.",
                                provider="Sarvam", retryable=True) from e
        if r.status_code >= 400:
            raise from_http_status("Sarvam", r.status_code, r.text)
        out = (r.json().get("translated_text") or "").strip()
        if not out:
            raise ProviderError(ErrorKind.upstream, "Sarvam returned no translation.",
                                provider="Sarvam")
        return out
