"""Post-processing applied to agent findings before they reach GitHub.

Findings arrive as dicts (see `diff_parser.map_comments_to_lines`) carrying at
least `path`, `line`, `side`, `severity` and `review_comment`. Three passes run over
them: drop anything below the configured severity threshold, enforce the per-agent
noise budget, and merge findings that landed on the same line so a single line never
receives one comment per agent.
"""

import logging
from config import SEVERITY_ORDER
from diff_processing.diff_parser import COMMENT_SIDE

_log = logging.getLogger(__name__)

_UNKNOWN_SEVERITY_RANK = len(SEVERITY_ORDER)


def severity_rank(severity: str) -> int:
    """Sort key: 0 is the most severe. Unrecognised values sort last."""
    try:
        return SEVERITY_ORDER.index(severity)
    except ValueError:
        return _UNKNOWN_SEVERITY_RANK


def filter_by_min_severity(comments: list[dict], min_severity: str) -> list[dict]:
    threshold = severity_rank(min_severity)
    return [c for c in comments if severity_rank(c.get("severity", "warning")) <= threshold]


def apply_noise_budget(comments: list[dict], max_comments: int) -> list[dict]:
    """Keep only the most severe `max_comments` findings, preserving model order within a severity."""
    if max_comments <= 0 or len(comments) <= max_comments:
        return comments
    ranked = sorted(comments, key=lambda c: severity_rank(c.get("severity", "warning")))
    return ranked[:max_comments]


def merge_duplicate_lines(comments: list[dict]) -> list[dict]:
    """Collapse findings sharing a line into one comment.

    Overlapping rules across agents can put several findings on the same line.
    Rather than dropping all but one (which loses real information) the bodies are
    concatenated, most severe first, into a single comment per line.
    """
    grouped: dict[tuple[str, int], list[dict]] = {}
    for comment in comments:
        grouped.setdefault((comment["path"], comment["line"]), []).append(comment)

    merged = []
    for (path, line), group in grouped.items():
        group.sort(key=lambda c: severity_rank(c.get("severity", "warning")))
        if len(group) > 1:
            _log.debug(f"  Merging {len(group)} findings on {path} line {line}")
        merged.append({
            "path": path,
            "line": line,
            "side": COMMENT_SIDE,
            "body": "\n\n".join(c["body"] for c in group),
        })
    return merged
