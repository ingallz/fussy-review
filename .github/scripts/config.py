import os
from pathlib import Path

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


def _parse_agents_config(raw: str) -> dict:
    config = {}
    for line in raw.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        slug, _, value = line.partition(":")
        config[slug.strip()] = value.strip().lower() not in ("false", "no", "0", "off")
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
