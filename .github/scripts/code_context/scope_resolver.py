"""Maps modified line numbers back to the functions and classes that contain them."""

import os
import bisect
import logging
from dataclasses import dataclass
from typing import NamedTuple, TYPE_CHECKING

from code_context.tree_sitter_parsers import get_parser_for_file

if TYPE_CHECKING:
    from tree_sitter import Node

_log = logging.getLogger(__name__)

_SCOPE_NODE_TYPES = ("function_definition", "class_definition", "function_declaration", "method_definition", "class_declaration")

# Python hangs decorators off a wrapping node rather than the definition itself;
# without widening to it, `@router.post(...)` would be cut from the snippet.
_DECORATOR_WRAPPER_TYPES = ("decorated_definition",)


class ScopeMatch(NamedTuple):
    """A function or class enclosing at least one modified line."""
    label: str        # e.g. "class UserService -> def login"
    start_line: int   # 1-indexed, inclusive
    end_line: int     # 1-indexed, inclusive


def get_enclosing_scope_snippets(
    file_path: str,
    target_lines: list[int],
    max_lines: int,
) -> list[tuple[ScopeMatch, str | None]]:
    """Each scope in `file_path` containing one of `target_lines` (1-indexed), with its
    current on-disk source.

    Source is `None` past `max_lines` so one function can't eat the prompt budget;
    scopes nested inside an already-returned source are skipped.
    """
    if not _filter_valid_lines(target_lines):
        return []

    code = _read_source(file_path)
    if code is None:
        return []

    source_lines = code.splitlines()
    snippets: list[tuple[ScopeMatch, str | None]] = []

    for match in resolve_scope_matches_in_source(file_path, code, target_lines):
        already_shown = any(
            source is not None and kept.start_line <= match.start_line and match.end_line <= kept.end_line
            for kept, source in snippets
        )
        if already_shown:
            continue
        span = match.end_line - match.start_line + 1
        body = None if span > max_lines else "\n".join(source_lines[match.start_line - 1:match.end_line])
        snippets.append((match, body))

    return snippets


def resolve_scope_matches_in_source(file_path: str, code: str, target_lines: list[int]) -> list[ScopeMatch]:
    """The scopes in `code` enclosing `target_lines` (1-indexed), outermost first so the
    caller can collapse nested matches."""
    valid_lines = _filter_valid_lines(target_lines)
    if not valid_lines:
        return []

    parser = get_parser_for_file(file_path)
    if not parser:
        return []

    try:
        tree = parser.parse(bytes(code, "utf8"))
    except Exception as exc:
        _log.debug(f"Tree-sitter parse error for {file_path}: {exc}")
        return []

    found_scopes = set()
    _collect_scopes(tree.root_node, valid_lines, _ScopeContext([], None, found_scopes))
    return sorted(found_scopes, key=lambda m: (m.start_line, -m.end_line))


def _filter_valid_lines(target_lines: list[int]) -> list[int]:
    return sorted({n for n in target_lines if isinstance(n, int) and not isinstance(n, bool) and n > 0})


def _read_source(file_path: str) -> str | None:
    # file_path comes from the untrusted "+++ b/" diff header, which can embed ".."
    # segments, so reject anything resolving outside the checked-out repository root.
    safe_dir = os.path.abspath(os.getcwd())
    target_path = os.path.abspath(file_path)
    if target_path != safe_dir and not target_path.startswith(safe_dir + os.sep):
        _log.warning(f"Blocked out-of-bounds file access: {file_path}")
        return None

    if not os.path.exists(target_path):
        return None

    try:
        with open(target_path, "rb") as f:
            raw = f.read()
    except OSError as exc:
        _log.debug(f"Could not read file {file_path}: {exc}")
        return None

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        _log.warning(f"{file_path} is not valid UTF-8, decoding with replacement characters: {exc}")
        return raw.decode("utf-8", errors="replace")


@dataclass
class _ScopeContext:
    """State threaded through `_collect_scopes`'s descent: `scope_stack`/`scope_node`
    fork per nested scope, while `found_scopes` is the accumulator every call shares."""
    scope_stack: list[str]
    scope_node: "Node | None"
    found_scopes: set

    def entering(self, label: str, node: "Node") -> "_ScopeContext":
        return _ScopeContext(self.scope_stack + [label], node, self.found_scopes)


def _collect_scopes(node: "Node", lines: list[int], ctx: _ScopeContext) -> None:
    """Descend once, partitioning sorted `lines` among children, so each node is visited
    at most once however many target lines there are.

    A line settles at the deepest node containing it, recording its scope chain there.
    """
    if node.type in _SCOPE_NODE_TYPES:
        name_node = node.child_by_field_name("name")
        if name_node and name_node.text:
            name_str = name_node.text.decode("utf-8", errors="ignore")
            kind = "class" if "class" in node.type else "def"
            ctx = ctx.entering(f"{kind} {name_str}", node)

    claimed = 0
    for child in node.children:
        child_start = child.start_point[0] + 1
        child_end = child.end_point[0] + 1
        lo = bisect.bisect_left(lines, child_start)
        hi = bisect.bisect_right(lines, child_end)
        if hi > lo:
            _collect_scopes(child, lines[lo:hi], ctx)
            claimed += hi - lo

    if claimed < len(lines) and ctx.scope_stack:
        start_line, end_line = _scope_span(ctx.scope_node)
        ctx.found_scopes.add(ScopeMatch(" -> ".join(ctx.scope_stack), start_line, end_line))


def _scope_span(node: "Node") -> tuple[int, int]:
    """1-indexed inclusive line span of a scope node, widened over any decorators."""
    start_node = node
    if node.parent is not None and node.parent.type in _DECORATOR_WRAPPER_TYPES:
        start_node = node.parent
    return start_node.start_point[0] + 1, node.end_point[0] + 1
