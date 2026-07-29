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
    """
    For each function/class in `file_path` containing one of `target_lines` (1-indexed),
    return the scope together with its full source text as it currently stands on disk.

    The source is `None` when the scope spans more than `max_lines`; the caller keeps
    the label as a locator rather than spending the whole prompt budget on one function.
    A scope entirely contained in one whose source was already returned is skipped,
    since that source already shows it.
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
    """
    Given source code as a string (parsed using the parser selected for file_path's
    extension) and a list of target line numbers (1-indexed), returns the enclosing
    scopes, ordered outermost-first so nested matches can be collapsed by the caller.
    """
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
    # file_path comes from the PR diff's "+++ b/" header, which is untrusted:
    # a crafted commit tree can embed ".." path segments, so reject anything
    # that would resolve outside the checked-out repository root.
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
    """The state threaded through `_collect_scopes`'s descent.

    `scope_stack` and `scope_node` grow into a new context per nested scope (see
    `entering`); `found_scopes` is the one accumulator every call shares and mutates
    in place, since it collects results rather than describing "where we are".
    """
    scope_stack: list[str]
    scope_node: "Node | None"
    found_scopes: set

    def entering(self, label: str, node: "Node") -> "_ScopeContext":
        return _ScopeContext(self.scope_stack + [label], node, self.found_scopes)


def _collect_scopes(node: "Node", lines: list[int], ctx: _ScopeContext) -> None:
    """
    Descend once, partitioning `lines` (sorted) among children as we go, so every
    node in the tree is visited at most once regardless of how many target lines
    there are. `ctx.scope_stack` accumulates enclosing function/class labels on the
    way down and `ctx.scope_node` tracks the innermost of them; a line "settles" at
    the deepest node still containing it, at which point its full scope chain and the
    span of its innermost scope are recorded.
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
