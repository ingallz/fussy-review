import logging
import os
from pathlib import Path
from typing import Callable, TypeVar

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


GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GITHUB_TOKEN   = os.environ.get("GITHUB_TOKEN", "")
REPO           = os.environ.get("GITHUB_REPOSITORY", "")
PR_NUMBER      = os.environ.get("PR_NUMBER", "")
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
_FALSE_VALUES = {"false", "no", "0", "off"}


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

# Ordered strongest first; deranking only ever walks down this list, so the first
# entry is also the default. Retired models are removed rather than left to 404,
# since each dead entry burns retry budget before a working model is reached.
# Single source of truth for model order and its RPM limit, so the two never drift.
_MODELS = [
    ("gemini-3.6-flash", 5),
    ("gemini-3.5-flash", 5),
    ("gemini-3-flash-preview", 5),
    ("gemini-3.5-flash-lite", 15),
    ("gemini-3.1-flash-lite", 15),
]

MODEL_HIERARCHY = [name for name, _ in _MODELS]
RPM_LIMITS = dict(_MODELS)

TRANSIENT_ERROR_KEYWORDS = (
    "429", "resource_exhausted", "504", "503", "gateway timeout",
    "timed out", "timeout", "404", "not found",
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
