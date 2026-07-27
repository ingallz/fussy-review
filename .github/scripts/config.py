import logging
import os
from pathlib import Path

_log = logging.getLogger(__name__)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GITHUB_TOKEN   = os.environ.get("GITHUB_TOKEN", "")
REPO           = os.environ.get("GITHUB_REPOSITORY", "")
PR_NUMBER      = os.environ.get("PR_NUMBER", "")
MAX_DIFF_CHARS = int(os.environ.get("MAX_DIFF_CHARS", "35000"))
MAX_CONCURRENT_AGENTS = int(os.environ.get("MAX_CONCURRENT_AGENTS", "3"))
PROMPTS_DIR    = Path(__file__).parent.parent / "prompts"

_ALL_AGENTS = [
    ("reliability",    "Reliability & Security"),
    ("performance",    "Performance & Scalability"),
    ("maintainability","Maintainability"),
    ("correctness",    "Correctness"),
    ("readability",    "Readability"),
]

_KNOWN_AGENT_SLUGS = {slug for slug, _ in _ALL_AGENTS}
_FALSE_VALUES = {"false", "no", "0", "off"}


def _parse_agents_config(config_content: str) -> dict:
    """Parse the AGENTS_CONFIG env var into a {slug: enabled} dict.

    Expected format is one `slug: value` pair per line. Blank lines and
    `#`-prefixed (or trailing `#`) comments are ignored. Slugs are matched
    case-insensitively against `_ALL_AGENTS`; unknown slugs are logged and
    skipped. A value is treated as falsy (agent disabled) when, after
    stripping and lowercasing, it is one of `_FALSE_VALUES` — anything else
    is treated as truthy (agent enabled).
    """
    config = {}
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

MODEL_HIERARCHY = [
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
]

TRANSIENT_ERROR_KEYWORDS = (
    "429", "resource_exhausted", "504", "503", "gateway timeout",
    "timed out", "timeout", "404", "not found",
)

RPM_LIMITS = {
    "gemini-3.6-flash": 5,
    "gemini-3.5-flash": 5,
    "gemini-3.5-flash-lite": 15,
    "gemini-3-flash-preview":  5,
    "gemini-3.1-flash-lite": 15,
    "gemini-2.5-flash": 5,
    "gemini-2.5-flash-lite": 10,
}

CATEGORY_EMOJI = {
    "bug": "🐛", "security": "🔒", "performance": "⚡",
    "style": "🎨", "suggestion": "💡",
}
