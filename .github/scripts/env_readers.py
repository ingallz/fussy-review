"""Typed readers for environment variables, shared by every setting in `config`.

Kept out of `config` so that module can stay a flat list of constants: its values are
computed at import time, which would otherwise force these helpers above them.
"""

import logging
import os
from typing import Callable, TypeVar

_log = logging.getLogger(__name__)

# Everything outside this set counts as enabled for a flag env var. Shared with
# `config_resolvers.parse_agents_config` so the two spellings cannot drift apart.
FALSE_VALUES = {"false", "no", "0", "off"}

_T = TypeVar("_T")


def int_env(name: str, default: int) -> int:
    return _typed_env(name, default, int)


def float_env(name: str, default: float) -> float:
    return _typed_env(name, default, float)


def bool_env(name: str, default: bool) -> bool:
    """Read a flag env var. Anything outside `FALSE_VALUES` counts as enabled, matching
    how `AGENTS_CONFIG` reads its per-agent toggles."""
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in FALSE_VALUES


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
