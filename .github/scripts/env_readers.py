"""Typed readers for environment variables, shared by every setting in `config`."""

import logging
import os
from typing import Callable, TypeVar

_log = logging.getLogger(__name__)

# Everything outside this set counts as enabled. Shared with
# `config_resolvers.parse_agents_config` so the two spellings can't drift apart.
FALSE_VALUES = {"false", "no", "0", "off"}

_T = TypeVar("_T")


def int_env(name: str, default: int) -> int:
    return _typed_env(name, default, int)


def float_env(name: str, default: float) -> float:
    return _typed_env(name, default, float)


def bool_env(name: str, default: bool) -> bool:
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
