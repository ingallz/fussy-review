"""Per-provider model ladders, each strongest first so the entry doubles as the default.

Retired models are removed rather than left to 404, since each dead entry burns retry
budget before a working model is reached.
"""

_GEMINI_MODELS = [
    ("gemini-3.6-flash", 5),
    ("gemini-3.5-flash", 5),
    ("gemini-3-flash-preview", 5),
    ("gemini-3.5-flash-lite", 15),
    ("gemini-3.1-flash-lite", 15),
]

# Entries are expected to answer a JSON-schema-constrained request with output that validates
# against `schemas.AgentReviewResult`. RPMs sit well under the free tier's ~40/minute
# account-wide budget, since agents run concurrently while the limiter only paces one model
# at a time.
_NVIDIA_MODELS = [
    ("minimaxai/minimax-m3", 25),
    ("deepseek-ai/deepseek-v4-flash", 25),
    ("z-ai/glm-5.2", 25),
    ("thinkingmachines/inkling", 25),
    ("stepfun-ai/step-3.7-flash", 25),
    ("deepseek-ai/deepseek-v4-pro", 25),
    ("nvidia/nemotron-3-super-120b-a12b", 25),
]

# Model ids as `agy models` lists them. The CLI bills against its own subscription rather than
# a per-minute API quota, but each call is a whole agent turn taking a minute or more, so the RPM
# here paces how many local subprocesses pile up at once.
_ANTIGRAVITY_MODELS = [
    ("gemini-3.8-flash-high", 10),
    ("gemini-3.7-flash-medium", 10),
    ("claude-sonnet-4-6", 10),
    ("gpt-oss-120b-medium", 10),
]

_PROVIDER_MODELS = {
    "gemini": _GEMINI_MODELS,
    "nvidia": _NVIDIA_MODELS,
    "antigravity": _ANTIGRAVITY_MODELS,
}

# Assumed budget for a model neither the catalog nor MODEL_LADDER_CONFIG gives an RPM for.
# 10 is a conservative floor picked to sit under every free-tier limit above (5-25 rpm) — revisit
# it if a provider's free tier drops below that.
DEFAULT_RPM = 10


def models_for(provider: str) -> list[tuple[str, int]]:
    """The `(model, rpm)` ladder for `provider`, strongest model first."""
    try:
        return _PROVIDER_MODELS[provider]
    except KeyError:
        raise ValueError(f"No model ladder defined for provider {provider!r}.") from None
