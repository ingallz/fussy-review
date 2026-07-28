"""Per-extension tree-sitter parser factory.

Grammar packages are imported lazily and every failure degrades to `None`, so a
missing or incompatible grammar costs the caller its AST context rather than the
whole review run.
"""

import logging
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Parser

_log = logging.getLogger(__name__)

# ponytail: lazy-loaded tree-sitter parsers per extension with safe fallback if dependencies missing
_PARSERS = {}


def get_parser_for_file(file_path: str) -> "Parser | None":
    """Return a cached tree-sitter parser for the file's extension, or None."""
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


# Dispatch table for the loaders above, so it lives beside them rather than in the
# constants block: naming a function requires that function to already be defined.
_LANGUAGE_LOADERS = {
    ".py": _load_python_language,
    ".js": _load_javascript_language,
    ".jsx": _load_javascript_language,
    ".mjs": _load_javascript_language,
    ".ts": _load_typescript_language,
    ".tsx": _load_typescript_language,
    ".go": _load_go_language,
}
