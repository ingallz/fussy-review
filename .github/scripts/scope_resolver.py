import os
import bisect
import logging
from pathlib import Path

_log = logging.getLogger(__name__)

# ponytail: lazy-loaded tree-sitter parsers per extension with safe fallback if dependencies missing
_PARSERS = {}

_SCOPE_NODE_TYPES = ("function_definition", "class_definition", "function_declaration", "method_definition", "class_declaration")


def _load_python_language(_ext):
    import tree_sitter_python as tspy
    return tspy.language()


def _load_javascript_language(_ext):
    import tree_sitter_javascript as tsjs
    return tsjs.language()


def _load_typescript_language(ext):
    import tree_sitter_typescript as tsts
    lang_fn = getattr(tsts, "language_tsx", None) if ext == ".tsx" else getattr(tsts, "language_typescript", None)
    if not lang_fn:
        lang_fn = getattr(tsts, "language", None)
    return lang_fn() if lang_fn else None


def _load_go_language(_ext):
    import tree_sitter_go as tsgo
    return tsgo.language()


_LANGUAGE_LOADERS = {
    ".py": _load_python_language,
    ".js": _load_javascript_language,
    ".jsx": _load_javascript_language,
    ".mjs": _load_javascript_language,
    ".ts": _load_typescript_language,
    ".tsx": _load_typescript_language,
    ".go": _load_go_language,
}


def _get_parser_for_file(file_path: str):
    ext = Path(file_path).suffix.lower()
    loader = _LANGUAGE_LOADERS.get(ext)
    if not loader:
        return None

    if ext in _PARSERS:
        return _PARSERS[ext]

    parser = None
    lang = None

    try:
        from tree_sitter import Language, Parser
        raw_lang = loader(ext)
        if raw_lang:
            lang = Language(raw_lang)
    except Exception as exc:
        _log.debug(f"Tree-sitter parser not available for {ext}: {exc}")

    if lang:
        try:
            parser = Parser(lang)
        except Exception as exc:
            _log.debug(f"Failed to create parser for {ext}: {exc}")

    _PARSERS[ext] = parser
    return parser


def _collect_scopes(node, lines, scope_stack, found_scopes):
    """
    Descend once, partitioning `lines` (sorted) among children as we go, so every
    node in the tree is visited at most once regardless of how many target lines
    there are. `scope_stack` accumulates enclosing function/class labels on the
    way down; a line "settles" at the deepest node still containing it, at which
    point its full scope chain is recorded.
    """
    if node.type in _SCOPE_NODE_TYPES:
        name_node = node.child_by_field_name("name")
        if name_node and name_node.text:
            name_str = name_node.text.decode("utf-8", errors="ignore")
            kind = "class" if "class" in node.type else "def"
            scope_stack = scope_stack + [f"{kind} {name_str}"]

    claimed = 0
    for child in node.children:
        child_start = child.start_point[0] + 1
        child_end = child.end_point[0] + 1
        lo = bisect.bisect_left(lines, child_start)
        hi = bisect.bisect_right(lines, child_end)
        if hi > lo:
            _collect_scopes(child, lines[lo:hi], scope_stack, found_scopes)
            claimed += hi - lo

    if claimed < len(lines) and scope_stack:
        found_scopes.add(" -> ".join(scope_stack))


def _filter_valid_lines(target_lines: list[int]) -> list[int]:
    return sorted({n for n in target_lines if isinstance(n, int) and not isinstance(n, bool) and n > 0})


def resolve_scopes_in_source(file_path: str, code: str, target_lines: list[int]) -> list[str]:
    """
    Given source code as a string (parsed using the parser selected for file_path's
    extension) and a list of target line numbers (1-indexed), returns a list of
    enclosing scope strings (e.g. ['class UserService -> def login']).
    """
    valid_lines = _filter_valid_lines(target_lines)
    if not valid_lines:
        return []

    parser = _get_parser_for_file(file_path)
    if not parser:
        return []

    try:
        tree = parser.parse(bytes(code, "utf8"))
    except Exception as exc:
        _log.debug(f"Tree-sitter parse error for {file_path}: {exc}")
        return []

    found_scopes = set()
    _collect_scopes(tree.root_node, valid_lines, [], found_scopes)
    return sorted(found_scopes)


def get_enclosing_scopes(file_path: str, target_lines: list[int]) -> list[str]:
    """
    Given a file path and a list of target line numbers (1-indexed),
    returns a list of enclosing scope strings (e.g. ['class UserService -> def login']).
    """
    if not _filter_valid_lines(target_lines) or not os.path.exists(file_path):
        return []

    try:
        with open(file_path, "rb") as f:
            raw = f.read()
    except OSError as exc:
        _log.debug(f"Could not read file {file_path}: {exc}")
        return []

    try:
        code = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        _log.warning(f"{file_path} is not valid UTF-8, decoding with replacement characters: {exc}")
        code = raw.decode("utf-8", errors="replace")

    return resolve_scopes_in_source(file_path, code, target_lines)
