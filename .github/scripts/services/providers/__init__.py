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


# Adding a provider only requires a new entry here (and in config.KNOWN_PROVIDERS) —
# no dispatch logic to edit. Lives beside the factories it names rather than in the
# constants block, since naming a function requires that function to already exist.
_PROVIDER_FACTORIES = {
    "nvidia": _load_nvidia,
    "gemini": _load_gemini,
}
