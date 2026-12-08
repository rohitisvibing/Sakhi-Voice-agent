"""Provider/repository wiring. Swap implementations here without touching the engine."""

import logging
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings, get_settings
from app.providers.llm.base import LLMProvider
from app.providers.llm.demo import DemoLLM
from app.providers.llm.openrouter import OpenRouterProvider
from app.providers.meet.recall import Recall
from app.providers.stt.base import STTProvider
from app.providers.stt.sarvam import SarvamSTT
from app.providers.translate.base import TranslationProvider
from app.providers.translate.sarvam import SarvamTranslator
from app.providers.tts.base import TTSProvider
from app.providers.tts.sarvam import SarvamTTS
from app.repositories.base import Repository
from app.repositories.memory import MemoryRepository
from app.repositories.supabase_repo import SupabaseRepository

log = logging.getLogger(__name__)
MEET_SAMPLE_RATE = 16000


@dataclass
class Container:
    settings: Settings
    llm: LLMProvider
    stt: STTProvider
    tts: TTSProvider
    repo: Repository
    translator: TranslationProvider | None = None
    payments: Any = None  # a Razorpay client; tests swap in a fake
    meet: Any = None  # a Recall client; tests swap in a fake
    meet_tts: TTSProvider | None = None  # TTS rendered at the meeting's sample rate

    @property
    def demo(self) -> bool:
        return self.llm.is_demo

    @property
    def voice_available(self) -> bool:
        return bool(self.settings.sarvam_api_key)


def build_container(settings: Settings | None = None) -> Container:
    s = settings or get_settings()
    use_demo = s.demo_mode or not s.openrouter_api_key
    if use_demo:
        log.warning("OpenRouter key missing or DEMO_MODE=true: running the demo LLM.")
    if s.db_configured:
        repo: Repository = SupabaseRepository(s)
    else:
        log.warning("Supabase not configured: using the in-memory repository (data is lost "
                    "on restart).")
        repo = MemoryRepository(seed_principal_id=s.default_principal_id)
    llm = DemoLLM() if use_demo else OpenRouterProvider(s)
    meet_tts = SarvamTTS(s.model_copy(update={"sarvam_tts_sample_rate": MEET_SAMPLE_RATE}))
    _telemetry(s, repo)
    return Container(settings=s, llm=llm, stt=SarvamSTT(s), tts=SarvamTTS(s), repo=repo,
                     translator=SarvamTranslator(s, fallback=llm), meet_tts=meet_tts,
                     meet=Recall(s) if s.meet_configured else None)


def _telemetry(s: Settings, repo: Repository) -> None:
    from app.telemetry import recorder
    from app.telemetry.langfuse import exporter

    recorder.install(recorder.Recorder(
        enabled=s.telemetry_enabled, sample_rate=s.telemetry_sample_rate,
        capture_io=s.telemetry_capture_io, retention_days=s.telemetry_retention_days,
        sink=repo.add_spans, exporter=exporter(s), pruner=repo.prune_spans))


_container: Container | None = None


def get_container() -> Container:
    global _container
    if _container is None:
        _container = build_container()
    return _container


def set_container(c: Container) -> None:
    global _container
    _container = c
