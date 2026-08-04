"""Every setting the review run reads from its environment, resolved once at import.

Parsing lives in `env_readers`, per-setting validation in `config_resolvers`.
"""

import os
from pathlib import Path

from config_resolvers import (
    parse_agents_config, resolve_default_model, resolve_fuzzy_threshold,
    resolve_github_api_base, resolve_min_severity, resolve_provider,
)
from env_readers import bool_env, float_env, int_env
from model_catalog import models_for

# --- Provider and credentials ---
KNOWN_PROVIDERS = ("gemini", "nvidia")
DEFAULT_PROVIDER = "gemini"
assert DEFAULT_PROVIDER in KNOWN_PROVIDERS
AI_PROVIDER    = resolve_provider(os.environ.get("AI_PROVIDER", ""), KNOWN_PROVIDERS, DEFAULT_PROVIDER)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
NVIDIA_API_KEY = os.environ.get("NVIDIA_API_KEY", "")
# Override to review through a self-hosted NIM container.
NVIDIA_BASE_URL = os.environ.get("NVIDIA_BASE_URL", "").strip() or "https://integrate.api.nvidia.com/v1"
# Low but non-zero: near-deterministic without the degenerate repetition greedy decoding falls into.
NVIDIA_TEMPERATURE = float_env("NVIDIA_TEMPERATURE", 0.2)
# Shared by the visible answer and, on reasoning models, the thinking before it.
NVIDIA_MAX_TOKENS = int_env("NVIDIA_MAX_TOKENS", 16384)

# --- GitHub target ---
GITHUB_TOKEN   = os.environ.get("GITHUB_TOKEN", "")
REPO           = os.environ.get("GITHUB_REPOSITORY", "")
PR_NUMBER      = os.environ.get("PR_NUMBER", "")
DEFAULT_GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_BASE = resolve_github_api_base(os.environ.get("GITHUB_API_BASE", ""), DEFAULT_GITHUB_API_BASE)

# --- Diff and context budgets ---
MAX_DIFF_CHARS = int_env("MAX_DIFF_CHARS", 35000)
MAX_CONCURRENT_AGENTS = int_env("MAX_CONCURRENT_AGENTS", 5)
# Hard cap per agent per chunk, mirroring the prompts' own cap so a verbose model can't flood the PR.
MAX_COMMENTS_PER_AGENT = int_env("MAX_COMMENTS_PER_AGENT", 10)
# Reference context budget: MAX_SCOPE_LINES drops one oversized scope's body,
# MAX_CONTEXT_CHARS caps the whole block.
MAX_CONTEXT_CHARS = int_env("MAX_CONTEXT_CHARS", 60000)
MAX_SCOPE_LINES = int_env("MAX_SCOPE_LINES", 150)
DEFAULT_FUZZY_MATCH_THRESHOLD = 0.75
FUZZY_MATCH_THRESHOLD = resolve_fuzzy_threshold(os.environ.get("FUZZY_MATCH_THRESHOLD", ""), DEFAULT_FUZZY_MATCH_THRESHOLD)
# Below this normalized length a fuzzy match is likely a coincidental hit on
# boilerplate ("return null;", "}") rather than a real paraphrase.
FUZZY_MATCH_MIN_LENGTH = 8

# --- Prompts and agents ---
PROMPTS_DIR    = Path(__file__).parent.parent / "prompts"
# Appended to every agent prompt: shared context limits, evidence bar, output contract.
COMMON_PROMPT_FILE = "_common.md"

_ALL_AGENTS = [
    ("reliability",    "Reliability & Security"),
    ("performance",    "Performance & Scalability"),
    ("maintainability","Maintainability"),
    ("correctness",    "Correctness"),
    ("readability",    "Readability"),
]

_agents_config = parse_agents_config(
    os.environ.get("AGENTS_CONFIG", ""), {slug for slug, _ in _ALL_AGENTS}
)

AGENTS = [(slug, label) for slug, label in _ALL_AGENTS if _agents_config.get(slug, True)]

# --- Model ladder ---
_MODELS = models_for(AI_PROVIDER)

MODEL_HIERARCHY = [name for name, _ in _MODELS]
RPM_LIMITS = dict(_MODELS)

# Precedence order: explicit AI_MODEL wins over the provider-specific fallback.
_MODEL_OVERRIDE_ENV_VARS = ("AI_MODEL", f"{AI_PROVIDER.upper()}_MODEL")

if not MODEL_HIERARCHY:
    raise RuntimeError(f"No models configured for provider {AI_PROVIDER!r}; check model_catalog.models_for.")
DEFAULT_MODEL = resolve_default_model(MODEL_HIERARCHY, _MODEL_OVERRIDE_ENV_VARS)

# --- Request timeouts ---
# NVIDIA's reasoning models routinely spend over a minute on a full chunk; Gemini's flash tier doesn't.
GEMINI_TIMEOUT_S = 120
NVIDIA_TIMEOUT_S = 300
_DEFAULT_REQUEST_TIMEOUT_S = {"gemini": GEMINI_TIMEOUT_S, "nvidia": NVIDIA_TIMEOUT_S}
REQUEST_TIMEOUT_S = int_env("REQUEST_TIMEOUT_S", _DEFAULT_REQUEST_TIMEOUT_S[AI_PROVIDER])
REQUEST_TIMEOUT_MS = REQUEST_TIMEOUT_S * 1000  # the Gemini SDK takes milliseconds

# --- Error classification (matched against the lowercased exception message) ---
# Both spellings needed: the API's JSON error reason keeps the underscore, the SDK
# exception class name (ResourceExhausted) does not.
RATE_LIMIT_KEYWORDS = ("429", "resource_exhausted", "resourceexhausted")
SERVER_ERROR_KEYWORDS = ("504", "503", "gateway timeout", "overloaded")
TIMEOUT_KEYWORDS = ("timed out", "timeout")
NOT_FOUND_KEYWORDS = ("404", "not found", "410", "end of life")
CONNECTION_ERROR_KEYWORDS = ("connection error", "connection reset", "connection refused")

TRANSIENT_ERROR_KEYWORDS = (
    RATE_LIMIT_KEYWORDS + SERVER_ERROR_KEYWORDS + TIMEOUT_KEYWORDS + NOT_FOUND_KEYWORDS + CONNECTION_ERROR_KEYWORDS
)

# --- Severity and rendering ---
# Most to least severe; index doubles as the sort/threshold rank.
SEVERITY_ORDER = ("blocker", "warning", "nit")

SEVERITY_EMOJI = {"blocker": "⛔", "warning": "⚠️", "nit": "💡"}

# Shared with `comment_filters` so its header-parsing regex stays in sync with the template.
FINDING_LABEL_SEPARATOR = " · "

MIN_SEVERITY = resolve_min_severity(os.environ.get("MIN_SEVERITY", ""), SEVERITY_ORDER)

# `rule_id` value for a finding no listed rule covers.
BEYOND_RULE_ID = "BEYOND"


def has_real_rule_id(rule_id: str) -> bool:
    return bool(rule_id) and rule_id != BEYOND_RULE_ID

# Default kept in sync with `.env.example`; update both if it changes.
POST_FIX_PROMPT = bool_env("POST_FIX_PROMPT", False)
