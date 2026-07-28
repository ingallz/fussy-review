"""Model backends. `get_provider()` resolves the one this run should use."""

from functools import lru_cache

from config import AI_PROVIDER

from .base import ModelProvider, TransientProviderError

__all__ = ["ModelProvider", "TransientProviderError", "get_provider"]


@lru_cache(maxsize=None)
def get_provider(name: str = "") -> ModelProvider:
    """Return the backend for `name`, defaulting to `AI_PROVIDER`.

    Imports are deferred so a run only pays for — and only needs a working install
    of — the SDK of the provider it actually uses. `name` is already validated by
    `config`, so an unrecognised value can only come from a direct call here.
    """
    provider_name = (name or AI_PROVIDER).lower()
    if provider_name == "nvidia":
        from .nvidia_provider import NvidiaProvider
        return NvidiaProvider()
    if provider_name == "gemini":
        from .gemini_provider import GeminiProvider
        return GeminiProvider()
    raise ValueError(f"Unknown AI provider {provider_name!r}.")
