import logging
import os
from pathlib import Path
from typing import Callable, TypeVar
from urllib.parse import urlsplit

from model_catalog import models_for

_log = logging.getLogger(__name__)

_T = TypeVar("_T")


def _typed_env(name: str, default: _T, cast: Callable[[str], _T]) -> _T:
    """Read an env var through `cast`, falling back to `default` when unset or malformed."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return cast(raw)
    except ValueError:
        cast_name = getattr(cast, "__name__", "value")
        _log.warning(f"Invalid {cast_name} value for {name}: {raw!r}; using default {default}.")
        return default


def _int_env(name: str, default: int) -> int:
    return _typed_env(name, default, int)


def _float_env(name: str, default: float) -> float:
    return _typed_env(name, default, float)


_FALSE_VALUES = {"false", "no", "0", "off"}


def _bool_env(name: str, default: bool) -> bool:
    """Read a flag env var. Anything outside `_FALSE_VALUES` counts as enabled, matching
    how `AGENTS_CONFIG` reads its per-agent toggles."""
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in _FALSE_VALUES


KNOWN_PROVIDERS = ("gemini", "nvidia")


def _resolve_provider(raw: str, default: str = "gemini") -> str:
    """Which model backend answers every agent request this run."""
    value = raw.strip().lower()
    if not value:
        return default
    if value not in KNOWN_PROVIDERS:
        _log.warning(f"Unknown AI_PROVIDER {raw!r}; expected one of {', '.join(KNOWN_PROVIDERS)}. Falling back to '{default}'.")
        return default
    return value


AI_PROVIDER    = _resolve_provider(os.environ.get("AI_PROVIDER", ""))
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
NVIDIA_API_KEY = os.environ.get("NVIDIA_API_KEY", "")
# Points at NVIDIA Build by default; override to review through a self-hosted NIM container.
NVIDIA_BASE_URL = os.environ.get("NVIDIA_BASE_URL", "").strip() or "https://integrate.api.nvidia.com/v1"
# Low but non-zero: reviews should be near-deterministic without the degenerate
# repetition greedy decoding can fall into on long, structured outputs.
NVIDIA_TEMPERATURE = _float_env("NVIDIA_TEMPERATURE", 0.2)
# Shared by the visible answer and, on reasoning models, the thinking that precedes
# it — hence far above what ten findings alone would need.
NVIDIA_MAX_TOKENS = _int_env("NVIDIA_MAX_TOKENS", 16384)
GITHUB_TOKEN   = os.environ.get("GITHUB_TOKEN", "")
REPO           = os.environ.get("GITHUB_REPOSITORY", "")
PR_NUMBER      = os.environ.get("PR_NUMBER", "")
def _resolve_github_api_base(raw: str, default: str = "https://api.github.com") -> str:
    """Points at github.com by default; override for a GitHub Enterprise Server instance
    (e.g. https://github.example.com/api/v3).

    Every GitHub API call, including the `Authorization: Bearer <token>` header, is
    sent to this host — an unvalidated value would let a malformed or malicious
    override redirect the token to an attacker-controlled host, so anything that
    isn't an `https://` URL with a host is rejected.
    """
    value = raw.strip()
    if not value:
        return default
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.netloc:
        _log.warning(f"Invalid GITHUB_API_BASE {raw!r}; must be an https:// URL with a host. Falling back to {default!r}.")
        return default
    return value


GITHUB_API_BASE = _resolve_github_api_base(os.environ.get("GITHUB_API_BASE", ""))
MAX_DIFF_CHARS = _int_env("MAX_DIFF_CHARS", 35000)
MAX_CONCURRENT_AGENTS = _int_env("MAX_CONCURRENT_AGENTS", 3)
# Noise budget: hard cap on findings kept per agent per chunk, mirroring the cap
# the prompts ask for so a verbose model cannot flood the pull request anyway.
MAX_COMMENTS_PER_AGENT = _int_env("MAX_COMMENTS_PER_AGENT", 10)
# Reference context: full current source of every scope the diff touches, read off the
# checked-out tree to compensate for git's three-line hunk window. MAX_SCOPE_LINES drops
# the body of any single oversized function; MAX_CONTEXT_CHARS caps the block overall.
MAX_CONTEXT_CHARS = _int_env("MAX_CONTEXT_CHARS", 60000)
MAX_SCOPE_LINES = _int_env("MAX_SCOPE_LINES", 150)
def _resolve_fuzzy_threshold(default: float = 0.75) -> float:
    """Text similarity above which two findings are treated as the same underlying
    issue even when nothing else matches (see `comment_filters.is_already_posted`).
    Must be in [0.0, 1.0]: above 1 no findings would ever match as duplicates,
    below 0 every finding would.
    """
    value = _float_env("FUZZY_MATCH_THRESHOLD", default)
    if not 0.0 <= value <= 1.0:
        _log.warning(f"FUZZY_MATCH_THRESHOLD {value} outside [0.0, 1.0]; using default {default}.")
        return default
    return value


FUZZY_MATCH_THRESHOLD = _resolve_fuzzy_threshold()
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

_KNOWN_AGENT_SLUGS = {slug for slug, _ in _ALL_AGENTS}


def _parse_agents_config(config_content: str) -> dict[str, bool]:
    """Parse the AGENTS_CONFIG env var into a {slug: enabled} dict.

    Expected format is one `slug: value` pair per line. Blank lines and
    `#`-prefixed (or trailing `#`) comments are ignored. Slugs are matched
    case-insensitively against `_ALL_AGENTS`; unknown slugs are logged and
    skipped. A value is treated as falsy (agent disabled) when, after
    stripping and lowercasing, it is one of `_FALSE_VALUES` — anything else
    is treated as truthy (agent enabled).
    """
    config: dict[str, bool] = {}
    for line in config_content.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        slug, _, value = line.partition(":")
        slug = slug.strip().lower()
        if slug not in _KNOWN_AGENT_SLUGS:
            _log.warning(f"Unknown agent slug '{slug}' in AGENTS_CONFIG; ignoring.")
            continue
        config[slug] = value.strip().lower() not in _FALSE_VALUES
    return config


_agents_config = _parse_agents_config(os.environ.get("AGENTS_CONFIG", ""))

AGENTS = [(slug, label) for slug, label in _ALL_AGENTS if _agents_config.get(slug, True)]

_MODELS = models_for(AI_PROVIDER)

MODEL_HIERARCHY = [name for name, _ in _MODELS]
RPM_LIMITS = dict(_MODELS)


# Model override precedence: an explicit AI_MODEL wins over the provider-specific
# GEMINI_MODEL / NVIDIA_MODEL fallback (documented in .env.example).
_MODEL_OVERRIDE_ENV_VARS = ("AI_MODEL", f"{AI_PROVIDER.upper()}_MODEL")


def _resolve_default_model() -> str:
    """Pin the model to start from, per `_MODEL_OVERRIDE_ENV_VARS`. Deranking only
    ever moves down `MODEL_HIERARCHY`, so the default is its first (strongest) entry
    — a default taken from the middle would permanently forfeit every stronger model
    above it.
    """
    for name in _MODEL_OVERRIDE_ENV_VARS:
        override = os.environ.get(name, "").strip()
        if override:
            return override
    return MODEL_HIERARCHY[0]


DEFAULT_MODEL = _resolve_default_model()

# NVIDIA's larger reasoning models routinely spend more than a minute on a full diff
# chunk, so they get a longer per-request ceiling than Gemini's flash tier needs.
GEMINI_TIMEOUT_S = 120
NVIDIA_TIMEOUT_S = 300
_DEFAULT_REQUEST_TIMEOUT_S = {"gemini": GEMINI_TIMEOUT_S, "nvidia": NVIDIA_TIMEOUT_S}
REQUEST_TIMEOUT_S = _int_env("REQUEST_TIMEOUT_S", _DEFAULT_REQUEST_TIMEOUT_S[AI_PROVIDER])
REQUEST_TIMEOUT_MS = REQUEST_TIMEOUT_S * 1000  # the Gemini SDK takes milliseconds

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

# Ordered most to least severe; index doubles as the sort/threshold rank.
SEVERITY_ORDER = ("blocker", "warning", "nit")

SEVERITY_EMOJI = {"blocker": "⛔", "warning": "⚠️", "nit": "💡"}

# Separates the agent label, rule id, and severity inside a rendered finding's
# header (see `review.format_comment_body`). Shared with `comment_filters` so the
# regex that parses a rendered header back apart stays in sync with the template.
FINDING_LABEL_SEPARATOR = " · "


def _resolve_min_severity(raw: str) -> str:
    """Lowest severity still worth posting. Defaults to `nit` (post everything)."""
    value = raw.strip().lower()
    if not value:
        return "nit"
    if value not in SEVERITY_ORDER:
        _log.warning(f"Invalid MIN_SEVERITY {raw!r}; expected one of {', '.join(SEVERITY_ORDER)}. Falling back to 'nit'.")
        return "nit"
    return value


MIN_SEVERITY = _resolve_min_severity(os.environ.get("MIN_SEVERITY", ""))

# Post one extra PR conversation comment holding every finding of the run rendered as a
# single ready-to-paste prompt for an AI coding agent (see `reporting.fix_prompt`).
SUMMARIZE_COMMENT = _bool_env("SUMMARIZE_COMMENT", False)
