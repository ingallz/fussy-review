"""Every setting the review run reads from its environment, resolved once at import.

Values only: the env-var parsing lives in `env_readers` and the per-setting validation
in `config_resolvers`. This module's own job is wiring each setting to the resolver
that validates it, so no constant's line hides more than one resolver call's worth
of logic.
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
# Points at NVIDIA Build by default; override to review through a self-hosted NIM container.
NVIDIA_BASE_URL = os.environ.get("NVIDIA_BASE_URL", "").strip() or "https://integrate.api.nvidia.com/v1"
# Low but non-zero: reviews should be near-deterministic without the degenerate
# repetition greedy decoding can fall into on long, structured outputs.
NVIDIA_TEMPERATURE = float_env("NVIDIA_TEMPERATURE", 0.2)
# Shared by the visible answer and, on reasoning models, the thinking that precedes
# it — hence far above what ten findings alone would need.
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
# Noise budget: hard cap on findings kept per agent per chunk, mirroring the cap
# the prompts ask for so a verbose model cannot flood the pull request anyway.
MAX_COMMENTS_PER_AGENT = int_env("MAX_COMMENTS_PER_AGENT", 10)
# Reference context: full current source of every scope the diff touches, read off the
# checked-out tree to compensate for git's three-line hunk window. MAX_SCOPE_LINES drops
# the body of any single oversized function; MAX_CONTEXT_CHARS caps the block overall.
MAX_CONTEXT_CHARS = int_env("MAX_CONTEXT_CHARS", 60000)
MAX_SCOPE_LINES = int_env("MAX_SCOPE_LINES", 150)
DEFAULT_FUZZY_MATCH_THRESHOLD = 0.75
FUZZY_MATCH_THRESHOLD = resolve_fuzzy_threshold(os.environ.get("FUZZY_MATCH_THRESHOLD", ""), DEFAULT_FUZZY_MATCH_THRESHOLD)
# Character count (measured after `_normalize_code` collapses whitespace) below
# which a fuzzy match is more likely a coincidental hit on common boilerplate
# ("return null;", "}") than a real paraphrase of the same line.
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

# Model override precedence: an explicit AI_MODEL wins over the provider-specific
# GEMINI_MODEL / NVIDIA_MODEL fallback (documented in .env.example).
_MODEL_OVERRIDE_ENV_VARS = ("AI_MODEL", f"{AI_PROVIDER.upper()}_MODEL")

if not MODEL_HIERARCHY:
    raise RuntimeError(f"No models configured for provider {AI_PROVIDER!r}; check model_catalog.models_for.")
DEFAULT_MODEL = resolve_default_model(MODEL_HIERARCHY, _MODEL_OVERRIDE_ENV_VARS)

# --- Request timeouts ---
# NVIDIA's larger reasoning models routinely spend more than a minute on a full diff
# chunk, so they get a longer per-request ceiling than Gemini's flash tier needs.
GEMINI_TIMEOUT_S = 120
NVIDIA_TIMEOUT_S = 300
_DEFAULT_REQUEST_TIMEOUT_S = {"gemini": GEMINI_TIMEOUT_S, "nvidia": NVIDIA_TIMEOUT_S}
REQUEST_TIMEOUT_S = int_env("REQUEST_TIMEOUT_S", _DEFAULT_REQUEST_TIMEOUT_S[AI_PROVIDER])
REQUEST_TIMEOUT_MS = REQUEST_TIMEOUT_S * 1000  # the Gemini SDK takes milliseconds

# --- Error classification (matched against the lowercased exception message) ---
# "resource_exhausted" matches the API's JSON error-reason string (RESOURCE_EXHAUSTED,
# lowercased); "resourceexhausted" matches the SDK exception class name
# (ResourceExhausted) that some providers surface instead, which drops the underscore.
RATE_LIMIT_KEYWORDS = ("429", "resource_exhausted", "resourceexhausted")
SERVER_ERROR_KEYWORDS = ("504", "503", "gateway timeout", "overloaded")
TIMEOUT_KEYWORDS = ("timed out", "timeout")
NOT_FOUND_KEYWORDS = ("404", "not found", "410", "end of life")
# Network-level failures from the HTTP client (e.g. openai's APIConnectionError,
# "Connection error.") — a blip talking to the provider, not a defect in the request.
CONNECTION_ERROR_KEYWORDS = ("connection error", "connection reset", "connection refused")

TRANSIENT_ERROR_KEYWORDS = (
    RATE_LIMIT_KEYWORDS + SERVER_ERROR_KEYWORDS + TIMEOUT_KEYWORDS + NOT_FOUND_KEYWORDS + CONNECTION_ERROR_KEYWORDS
)

# --- Severity and rendering ---
# Ordered most to least severe; index doubles as the sort/threshold rank.
SEVERITY_ORDER = ("blocker", "warning", "nit")

SEVERITY_EMOJI = {"blocker": "⛔", "warning": "⚠️", "nit": "💡"}

# Separates the agent label, rule id, and severity inside a rendered finding's
# header (see `review.format_comment_body`). Shared with `comment_filters` so the
# regex that parses a rendered header back apart stays in sync with the template.
FINDING_LABEL_SEPARATOR = " · "

MIN_SEVERITY = resolve_min_severity(os.environ.get("MIN_SEVERITY", ""), SEVERITY_ORDER)

# `rule_id` carries this when a model reports something no listed rule covers, in
# which case there is no rule to name in the finding's header. Shared by `review.py`
# and `reporting.fix_prompt` so the "is this a real rule id?" check can't drift
# between the two renderers.
BEYOND_RULE_ID = "BEYOND"


def has_real_rule_id(rule_id: str) -> bool:
    return bool(rule_id) and rule_id != BEYOND_RULE_ID

# Post one extra PR conversation comment holding every finding of the run rendered as a
# single ready-to-paste prompt for an AI coding agent (see `reporting.fix_prompt`).
# Default kept in sync with `.env.example`; update both if it changes.
POST_FIX_PROMPT = bool_env("POST_FIX_PROMPT", False)
