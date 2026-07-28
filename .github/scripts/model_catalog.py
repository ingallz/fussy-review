"""Per-provider model ladders: which models a run may use, in which order, and how
many requests per minute each tolerates.

Each list is ordered strongest first; deranking only ever walks down it, so the first
entry doubles as the default. Retired models are removed rather than left to 404,
since each dead entry burns retry budget before a working model is reached. Pairing
the name with its RPM limit here keeps the order and the limits from drifting apart.
"""

_GEMINI_MODELS = [
    ("gemini-3.6-flash", 5),
    ("gemini-3.5-flash", 5),
    ("gemini-3-flash-preview", 5),
    ("gemini-3.5-flash-lite", 15),
    ("gemini-3.1-flash-lite", 15),
]

# Every entry was checked against the hosted NVIDIA Build catalog for the one thing
# this pipeline depends on: answering a JSON-schema-constrained request with output
# that validates against `schemas.AgentReviewResult`. Models that ignore the schema,
# or that the catalog has retired, are left out. The free tier allows roughly 40
# requests/minute across the whole account, so each model is held well under that —
# agents run concurrently while the limiter only paces one model at a time.
_NVIDIA_MODELS = [
    ("minimaxai/minimax-m3", 25),
    ("z-ai/glm-5.2", 25),
    ("deepseek-ai/deepseek-v4-pro", 25),
    ("nvidia/nemotron-3-super-120b-a12b", 25),
]

_PROVIDER_MODELS = {"gemini": _GEMINI_MODELS, "nvidia": _NVIDIA_MODELS}


def models_for(provider: str) -> list[tuple[str, int]]:
    """The `(model, rpm)` ladder for `provider`, strongest model first."""
    try:
        return _PROVIDER_MODELS[provider]
    except KeyError:
        raise ValueError(f"No model ladder defined for provider {provider!r}.") from None
