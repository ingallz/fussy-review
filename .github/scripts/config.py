"""Every setting the review run reads from its environment, resolved once at import.

Parsing lives in `env_readers`, per-setting validation in `config_resolvers`.
"""

import logging
import os
from pathlib import Path

from config_resolvers import (
    parse_agents_config, parse_model_ladder, resolve_default_model, resolve_fuzzy_threshold,
    resolve_github_api_base, resolve_min_severity, resolve_provider,
)
from env_readers import bool_env, float_env, int_env
from model_catalog import DEFAULT_RPM, models_for

logger = logging.getLogger(__name__)

# --- Provider and credentials ---
KNOWN_PROVIDERS = ("gemini", "nvidia", "antigravity")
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
# The Antigravity CLI reviews with its own credentials, so this names a binary, not a key.
ANTIGRAVITY_BIN = os.environ.get("ANTIGRAVITY_BIN", "").strip() or "agy"

# --- GitHub target ---
GITHUB_TOKEN   = os.environ.get("GITHUB_TOKEN", "")
REPO           = os.environ.get("GITHUB_REPOSITORY", "")
PR_NUMBER      = os.environ.get("PR_NUMBER", "")
DEFAULT_GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_BASE = resolve_github_api_base(os.environ.get("GITHUB_API_BASE", ""), DEFAULT_GITHUB_API_BASE)

# --- Diff and context budgets ---
MAX_DIFF_CHARS = int_env("MAX_DIFF_CHARS", 35000)
# Floored at MIN_CONCURRENT_AGENTS: this sizes two thread pools, and
# `ThreadPoolExecutor(max_workers=0)` raises, which would take the whole run down rather
# than merely reviewing sequentially.
MIN_CONCURRENT_AGENTS = 1
MAX_CONCURRENT_AGENTS = max(MIN_CONCURRENT_AGENTS, int_env("MAX_CONCURRENT_AGENTS", 25))
# Separate, smaller cap for the context-prep pool: that pool does CPU-bound tree-sitter
# parsing and disk reads, not model calls, so it shouldn't scale with MAX_CONCURRENT_AGENTS
# (which is sized for the model provider's RPM budget, paced by ai_service's token bucket).
DEFAULT_CONTEXT_PREP_WORKERS_CAP = 8
MAX_CONTEXT_PREP_WORKERS = min(
    MAX_CONCURRENT_AGENTS, int_env("MAX_CONTEXT_PREP_WORKERS_CAP", DEFAULT_CONTEXT_PREP_WORKERS_CAP)
)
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
# MODEL_LADDER_CONFIG lets a run pick its own order and add models the built-in catalog has
# never heard of; a blank config (the default) keeps the provider's catalog ladder as-is.
_CATALOG_MODELS = models_for(AI_PROVIDER)
_MODEL_LADDER_CONFIG_RAW = os.environ.get("MODEL_LADDER_CONFIG", "")
_parsed_model_ladder = parse_model_ladder(_MODEL_LADDER_CONFIG_RAW, _CATALOG_MODELS, DEFAULT_RPM)
if _MODEL_LADDER_CONFIG_RAW.strip() and not _parsed_model_ladder:
    logger.warning(
        "MODEL_LADDER_CONFIG is set but has no valid model lines "
        "(only blanks/comments?); falling back to the built-in catalog ladder."
    )
_MODELS = _parsed_model_ladder or _CATALOG_MODELS

MODEL_HIERARCHY = [name for name, _ in _MODELS]
RPM_LIMITS = dict(_MODELS)

# Precedence order: explicit AI_MODEL wins over the provider-specific fallback.
_MODEL_OVERRIDE_ENV_VARS = ("AI_MODEL", f"{AI_PROVIDER.upper()}_MODEL")

if not MODEL_HIERARCHY:
    raise RuntimeError(f"No models configured for provider {AI_PROVIDER!r}; check model_catalog.models_for.")
DEFAULT_MODEL = resolve_default_model(MODEL_HIERARCHY, _MODEL_OVERRIDE_ENV_VARS)

# --- Request timeouts ---
# How long one request may take before it is abandoned and retried. Long enough for a reasoning
# model to finish a full chunk, since cutting one off mid-answer turns a single slow request
# into a whole retry-and-derank sequence and yields findings from a weaker model. Shared across
# providers (no more per-provider override), so it is sized for NVIDIA's reasoning models, which
# routinely run past a minute — Gemini finishes well within this window too.
DEFAULT_REQUEST_TIMEOUT_S = 300
# A misconfigured REQUEST_TIMEOUT_S of 0 or 1 would trip on every real request against a
# reasoning model, burning the whole ATTEMPTS_PER_MODEL budget on requests that were never
# going to succeed. Floored well above the fastest plausible response instead of at 1.
MIN_REQUEST_TIMEOUT_S = 30
REQUEST_TIMEOUT_S = max(MIN_REQUEST_TIMEOUT_S, int_env("REQUEST_TIMEOUT_S", DEFAULT_REQUEST_TIMEOUT_S))
REQUEST_TIMEOUT_MS = REQUEST_TIMEOUT_S * 1000  # the Gemini SDK takes milliseconds

# --- Retry policy ---
# Failures tolerated on one model before dropping to the next in the ladder. A 429 or a
# truncated generation usually clears on a retry, so spending several attempts on the preferred
# model beats accepting findings from a weaker one. `ai_service` sizes the whole retry budget
# from this, so the ladder stays reachable however high it is set.
DEFAULT_ATTEMPTS_PER_MODEL = 5
MIN_ATTEMPTS_PER_MODEL = 1
ATTEMPTS_PER_MODEL = max(MIN_ATTEMPTS_PER_MODEL, int_env("ATTEMPTS_PER_MODEL", DEFAULT_ATTEMPTS_PER_MODEL))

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
