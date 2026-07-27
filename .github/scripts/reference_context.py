"""Read-only source context prepended to every agent prompt.

A GitHub PR diff carries only three unchanged lines around each hunk, so a guard
clause, early return, or validation call sitting slightly outside a hunk is
invisible to the model — which then reports it as missing. The workflow checks the
repository out, so the real code is on disk: this module pulls the full body of
every function and class the diff touches and renders it ahead of the diff itself.

The diff is left untouched, so comment anchoring is unaffected by this context.
"""

from pathlib import Path

from config import MAX_CONTEXT_CHARS, MAX_SCOPE_LINES
from scope_resolver import ScopeMatch, get_enclosing_scope_snippets

REFERENCE_HEADER = "## REFERENCE CONTEXT (current file state — read-only, NOT part of the diff)"

_FENCE_LANGUAGE = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
}

_BLOCK_SEPARATOR = "\n\n"


def _render_block(path: str, match: ScopeMatch, source: str | None) -> str:
    header = f"### `{path}` — {match.label} (lines {match.start_line}-{match.end_line})"
    if source is None:
        return f"{header}\n_Body omitted: this scope is longer than {MAX_SCOPE_LINES} lines._"
    language = _FENCE_LANGUAGE.get(Path(path).suffix.lower(), "")
    return f"{header}\n```{language}\n{source}\n```"


def build_reference_context(diff_files) -> str:
    """Render the reference block for every scope the diff touches, or "" if there is none.

    Blocks are emitted until MAX_CONTEXT_CHARS is exhausted. An oversized block is
    skipped rather than ending the scan, so one large file cannot starve the rest.
    """
    blocks: list[str] = []
    remaining = MAX_CONTEXT_CHARS

    for diff_file in diff_files:
        modified_lines = diff_file.get_modified_line_numbers()
        if not modified_lines:
            continue
        for match, source in get_enclosing_scope_snippets(diff_file.path, modified_lines, MAX_SCOPE_LINES):
            block = _render_block(diff_file.path, match, source)
            cost = len(block) + len(_BLOCK_SEPARATOR)
            if cost > remaining:
                continue
            blocks.append(block)
            remaining -= cost

    if not blocks:
        return ""
    return REFERENCE_HEADER + _BLOCK_SEPARATOR + _BLOCK_SEPARATOR.join(blocks) + _BLOCK_SEPARATOR
