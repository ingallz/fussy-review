"""Model backends. `get_provider()` resolves the one this run should use."""

from functools import lru_cache

from config import AI_PROVIDER

from .base import ModelProvider, TransientProviderError

__all__ = ["ModelProvider", "TransientProviderError", "get_provider"]


@lru_cache(maxsize=None)
def get_provider(name: str = "") -> ModelProvider:
    """Return the backend for `name`, defaulting to `AI_PROVIDER`.

    Imports are deferred so a run only needs a working install of the SDK it uses.
    """
    provider_name = name or AI_PROVIDER
    normalized_name = provider_name.lower()
    try:
        load_provider = _PROVIDER_FACTORIES[normalized_name]
    except KeyError:
        raise ValueError(f"Unknown AI provider {normalized_name!r}.") from None
    return load_provider()


def _load_nvidia() -> ModelProvider:
    from .nvidia_provider import NvidiaProvider
    return NvidiaProvider()


def _load_gemini() -> ModelProvider:
    from .gemini_provider import GeminiProvider
    return GeminiProvider()


def _load_antigravity() -> ModelProvider:
    from .antigravity_provider import AntigravityProvider
    return AntigravityProvider()


# Adding a provider means one entry here plus one in config.KNOWN_PROVIDERS.
_PROVIDER_FACTORIES = {
    "nvidia": _load_nvidia,
    "gemini": _load_gemini,
    "antigravity": _load_antigravity,
}
