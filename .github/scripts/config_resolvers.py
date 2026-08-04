"""Validation and normalization for individual `config` settings.

Every resolver degrades to a documented default rather than raising: a malformed
environment shouldn't take the whole review run down with it.
"""

import logging
import os
from urllib.parse import urlsplit

from env_readers import FALSE_VALUES

_log = logging.getLogger(__name__)


def resolve_provider(raw: str, known_providers: tuple[str, ...], default: str) -> str:
    value = raw.strip().lower()
    if not value:
        return default
    if value not in known_providers:
        _log.warning(f"Unknown AI_PROVIDER {raw!r}; expected one of {', '.join(known_providers)}. Falling back to '{default}'.")
        return default
    return value


def resolve_github_api_base(raw: str, default: str) -> str:
    """Points at github.com by default; override for a GitHub Enterprise Server instance.

    The `Authorization: Bearer <token>` header goes to this host, so anything but an
    `https://` URL with a host is rejected. Userinfo (`https://user@host/`) is rejected
    too, since HTTP clients disagree on which authority to resolve when it is present.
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


_MIN_SIMILARITY = 0.0
_MAX_SIMILARITY = 1.0


def resolve_fuzzy_threshold(raw: str, default: float) -> float:
    """Text similarity above which two findings count as the same underlying issue.
    Outside 0.0-1.0 nothing would ever match as a duplicate, or everything would."""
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

    Format is one `slug: value` per line, `#` starting a comment. Slugs match
    `known_slugs` case-insensitively; only `FALSE_VALUES` disables an agent.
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
    """Pin the model to start from, per `override_env_vars` in order. Falls back to the
    hierarchy's first entry, since deranking only ever moves down it."""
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
