"""Validation and normalization for individual `config` settings.

Each resolver takes what it needs as an argument and returns the value to bind, so
`config` stays a flat list of constants (same reason as `env_readers`). Every one of
them degrades to a documented default rather than raising: a malformed environment
should not take the whole review run down with it.
"""

import logging
import os
from urllib.parse import urlsplit

from env_readers import FALSE_VALUES

_log = logging.getLogger(__name__)


def resolve_provider(raw: str, known_providers: tuple[str, ...], default: str) -> str:
    """Which model backend answers every agent request this run."""
    value = raw.strip().lower()
    if not value:
        return default
    if value not in known_providers:
        _log.warning(f"Unknown AI_PROVIDER {raw!r}; expected one of {', '.join(known_providers)}. Falling back to '{default}'.")
        return default
    return value


def resolve_github_api_base(raw: str, default: str) -> str:
    """Points at github.com by default; override for a GitHub Enterprise Server instance
    (e.g. https://github.example.com/api/v3).

    Every GitHub API call, including the `Authorization: Bearer <token>` header, is
    sent to this host — an unvalidated value would let a malformed or malicious
    override redirect the token to an attacker-controlled host, so anything that
    isn't an `https://` URL with a host is rejected. Userinfo (`https://user@host/`)
    is rejected too: different HTTP clients resolve the authority differently when
    userinfo is present, which an attacker could exploit to steer the token to a
    host of their choosing.
    """
    value = raw.strip()
    if not value:
        return default
    parsed = urlsplit(value)
    is_https = parsed.scheme == "https"
    has_host = bool(parsed.netloc)
    has_userinfo = bool(parsed.username or parsed.password)
    if not (is_https and has_host and not has_userinfo):
        _log.warning(f"Invalid GITHUB_API_BASE {raw!r}; must be an https:// URL with a host and no userinfo. Falling back to {default!r}.")
        return default
    return value


# Bounds of a valid similarity ratio: above 1 no findings would ever match as
# duplicates, below 0 every finding would.
_MIN_SIMILARITY = 0.0
_MAX_SIMILARITY = 1.0


def resolve_fuzzy_threshold(raw: str, default: float) -> float:
    """Text similarity above which two findings are treated as the same underlying
    issue even when nothing else matches (see `comment_filters.is_already_posted`).
    Must be in [`_MIN_SIMILARITY`, `_MAX_SIMILARITY`] (0.0 to 1.0).
    """
    value = raw.strip()
    if not value:
        return default
    try:
        parsed = float(value)
    except ValueError:
        _log.warning(f"Invalid float value for FUZZY_MATCH_THRESHOLD: {value!r}; using default {default}.")
        return default
    if not (_MIN_SIMILARITY <= parsed <= _MAX_SIMILARITY):
        _log.warning(f"FUZZY_MATCH_THRESHOLD {parsed} outside [{_MIN_SIMILARITY}, {_MAX_SIMILARITY}]; using default {default}.")
        return default
    return parsed


def parse_agents_config(config_content: str, known_slugs: set[str]) -> dict[str, bool]:
    """Parse the AGENTS_CONFIG env var into a {slug: enabled} dict.

    Expected format is one `slug: value` pair per line. Blank lines and
    `#`-prefixed (or trailing `#`) comments are ignored. Slugs are matched
    case-insensitively against `known_slugs`; unknown slugs are logged and
    skipped. A value is treated as falsy (agent disabled) when, after
    stripping and lowercasing, it is one of `FALSE_VALUES` — anything else
    is treated as truthy (agent enabled).
    """
    config: dict[str, bool] = {}
    for line in config_content.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        slug, _, value = line.partition(":")
        slug = slug.strip().lower()
        if slug not in known_slugs:
            _log.warning(f"Unknown agent slug '{slug}' in AGENTS_CONFIG; ignoring.")
            continue
        config[slug] = value.strip().lower() not in FALSE_VALUES
    return config


def resolve_default_model(model_hierarchy: list[str], override_env_vars: tuple[str, ...]) -> str:
    """Pin the model to start from, per `override_env_vars` in order. Deranking only
    ever moves down `model_hierarchy`, so the default is its first (strongest) entry
    — a default taken from the middle would permanently forfeit every stronger model
    above it.
    """
    for name in override_env_vars:
        override = os.environ.get(name, "").strip()
        if override:
            return override
    return model_hierarchy[0]


def resolve_min_severity(raw: str, severity_order: tuple[str, ...]) -> str:
    """Lowest severity still worth posting. Defaults to `nit` (post everything)."""
    value = raw.strip().lower()
    if not value:
        return "nit"
    if value not in severity_order:
        _log.warning(f"Invalid MIN_SEVERITY {raw!r}; expected one of {', '.join(severity_order)}. Falling back to 'nit'.")
        return "nit"
    return value
