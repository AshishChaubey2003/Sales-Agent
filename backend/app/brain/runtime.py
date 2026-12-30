"""Sales Brain ka runtime: keys, LLM provider, registry, services ek saath.

Import par kuch nahi banta: app ke lifespan me `start_runtime` chalta hai. Config
adhoori ho to runtime `None` rehta hai aur brain endpoints stable 503 dete hain; baaki
API chalti rehti hai. Startup par na DB se connect hota hai na LLM ko call jaati hai.
Error/log me sirf setting ke NAAM aate hain, values ya key file ka path kabhi nahi.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

import httpx
from sqlalchemy.orm import Session

from app.brain.conversations import ConversationService
from app.brain.errors import BrainNotConfigured
from app.brain.llm import LlmProvider
from app.brain.llm.base import LlmError
from app.brain.llm.factory import build_provider
from app.brain.tools import ToolRegistry
from app.brain.tools.handlers import build_registry
from app.brain.turn import TurnService
from app.config import Settings
from app.crypto import KeyProvider, load_key_provider
from app.crypto.keys import KeyFileError

logger = logging.getLogger("app.brain.runtime")

PRODUCTION: Final = "production"


@dataclass
class BrainRuntime:
    conversations: ConversationService
    turns: TurnService
    registry: ToolRegistry
    provider: LlmProvider
    keys: KeyProvider

    def close(self) -> None:
        """Shutdown: tool thread pool aur (agar hai to) provider ka HTTP client band."""
        self.registry.close()
        closer = getattr(self.provider, "close", None)
        if callable(closer):
            closer()


def missing_settings(settings: Settings) -> list[str]:
    """Kaunsi zaroori settings set nahi (sirf naam)."""
    missing: list[str] = []
    if settings.data_keys_file is None:
        missing.append("DATA_KEYS_FILE")
    if settings.llm_provider == "groq":
        if settings.groq_api_key is None:
            missing.append("GROQ_API_KEY")
        if settings.groq_model is None:
            missing.append("GROQ_MODEL")
    return missing


FactoryProvider = Callable[[], Callable[[], Session]]


def build_runtime(
    settings: Settings,
    factory_provider: FactoryProvider,
    *,
    provider: LlmProvider | None = None,
    http_client: httpx.Client | None = None,
) -> BrainRuntime:
    """Poora runtime banao ya `BrainNotConfigured`. Network/DB ko haath nahi lagata.

    `provider` (tests ke liye) production me mana hai; `http_client` sirf Groq
    provider ka transport badalne ke liye (tests me asli call roko).
    """
    missing = missing_settings(settings)
    if missing:
        raise BrainNotConfigured("missing settings: " + ", ".join(missing))
    if provider is not None and settings.app_env.lower() == PRODUCTION:
        raise BrainNotConfigured("injected LLM provider is not allowed in production")
    if settings.data_keys_file is None:  # pragma: no cover (missing_settings ne roka)
        raise BrainNotConfigured("missing settings: DATA_KEYS_FILE")
    try:
        keys = load_key_provider(settings.data_keys_file)
    except KeyFileError:
        raise BrainNotConfigured("encryption key file is not usable") from None
    if provider is None:
        try:
            provider = build_provider(settings, client=http_client)
        except LlmError:
            raise BrainNotConfigured("LLM provider is not configured") from None
    # Engine (lazy, connect nahi karta) sirf poori config ke baad banta hai.
    session_factory = factory_provider()
    registry = build_registry(session_factory)
    return BrainRuntime(
        conversations=ConversationService(session_factory, keys),
        turns=TurnService(session_factory, keys, provider, registry),
        registry=registry,
        provider=provider,
        keys=keys,
    )


def start_runtime(
    settings: Settings, factory_provider: FactoryProvider
) -> BrainRuntime | None:
    """Lifespan startup: kabhi raise nahi karta. Na ban paye to None (503 mode)."""
    try:
        runtime = build_runtime(settings, factory_provider)
    except BrainNotConfigured as error:
        # Message me sirf setting ke naam / fixed wajah hai: secret ya path nahi.
        logger.warning("sales brain not configured: %s", error)
        return None
    except Exception as error:  # noqa: BLE001 (startup kabhi na gire; sirf type log)
        logger.error("sales brain failed to start: %s", type(error).__name__)
        return None
    logger.info("sales brain ready provider=%s", runtime.provider.name)
    return runtime
