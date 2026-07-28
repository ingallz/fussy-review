"""Post-processing applied to agent findings before they reach GitHub.

Findings arrive as dicts (see `diff_parser.map_comments_to_lines`) carrying at
least `path`, `line`, `side`, `severity` and `review_comment`. Passes run over
them: drop anything below the configured severity threshold, enforce the per-agent
noise budget, drop findings already posted in a previous action run, and merge
findings that landed on the same line so a single line never receives one comment
per agent.
"""

import difflib
import hashlib
import logging
import re
from config import SEVERITY_ORDER
from diff_processing.diff_parser import COMMENT_SIDE

_log = logging.getLogger(__name__)

_UNKNOWN_SEVERITY_RANK = len(SEVERITY_ORDER)

# Text similarity above which two findings are treated as the same underlying
# issue even when nothing else matches (see `is_already_posted`).
_FUZZY_MATCH_THRESHOLD = 0.75

_FINGERPRINT_MARKER = "fussy-review"
_FINGERPRINT_RE = re.compile(rf"<!--\s*{_FINGERPRINT_MARKER}\s+fps=([0-9a-f,]+)\s*-->")
# Mirrors `format_comment_body`'s template so a previous run's rendered comment can
# be split back into its individual findings. The emoji class covers each severity
# icon's base codepoint; `️?` swallows the variation selector "warning" carries.
_SEGMENT_RE = re.compile(
    r"[⛔⚠\U0001F4A1]️?\s*\*\*\[[^·\]]+?·\s*(?:[^·\]]+?·\s*)?[^\]]+?\]\*\*\s*"
    r"(?P<text>.*?)(?=\n\n[⛔⚠\U0001F4A1]|\n\n<!--|\Z)",
    re.DOTALL,
)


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
    concatenated, most severe first, into a single comment per line. A trailing
    HTML comment records every finding's fingerprint so a later run can recognize
    and skip them (see `compute_fingerprint`, `is_already_posted`) — it renders
    invisibly on GitHub.
    """
    grouped: dict[tuple[str, int], list[dict]] = {}
    for comment in comments:
        grouped.setdefault((comment["path"], comment["line"]), []).append(comment)

    merged = []
    for (path, line), group in grouped.items():
        group.sort(key=lambda c: severity_rank(c.get("severity", "warning")))
        if len(group) > 1:
            _log.debug(f"  Merging {len(group)} findings on {path} line {line}")
        body = "\n\n".join(c["body"] for c in group)
        fps = ",".join(c["fp"] for c in group)
        merged.append({
            "path": path,
            "line": line,
            "side": COMMENT_SIDE,
            "body": f"{body}\n\n<!-- {_FINGERPRINT_MARKER} fps={fps} -->",
        })
    return merged


def compute_fingerprint(path: str, anchor: str, agent_label: str) -> str:
    """Stable id for "same agent, same line" across runs, independent of wording.

    Keyed on the anchor (normalized line content) rather than the line number,
    since the line number shifts with every commit but the code it points at
    usually doesn't. Rule id and severity are deliberately excluded: a model that
    reclassifies the same issue between runs (warning -> blocker, BEYOND -> a
    real rule id) should still be recognized as a repeat.
    """
    digest = hashlib.sha256(f"{path}|{anchor}|{agent_label}".encode()).hexdigest()
    return digest[:12]


def index_existing_comments(existing: list[dict]) -> tuple[set[str], dict[str, list[str]]]:
    """Build the lookup used to drop findings already posted in a previous run.

    Returns `(fingerprints, texts_by_path)`: the fingerprint set catches exact
    repeats via the marker `merge_duplicate_lines` embeds. `texts_by_path` is a
    fallback for comments posted before this marker existed, or for a finding the
    model reworded enough that its anchor no longer matches — it holds each
    previously rendered finding's plain text, per file, for a fuzzy-match pass.
    """
    fingerprints: set[str] = set()
    texts_by_path: dict[str, list[str]] = {}
    for comment in existing:
        body = comment.get("body", "")
        path = comment.get("path", "")
        match = _FINGERPRINT_RE.search(body)
        if match:
            fingerprints.update(match.group(1).split(","))
        for segment in _SEGMENT_RE.finditer(body):
            texts_by_path.setdefault(path, []).append(segment.group("text").strip())
    return fingerprints, texts_by_path


def is_already_posted(comment: dict, existing_fps: set[str], existing_texts: dict[str, list[str]]) -> bool:
    if comment["fp"] in existing_fps:
        return True
    return any(
        difflib.SequenceMatcher(None, comment["review_comment"], text).ratio() >= _FUZZY_MATCH_THRESHOLD
        for text in existing_texts.get(comment["path"], [])
    )


def drop_already_posted(
    comments: list[dict], existing_fps: set[str], existing_texts: dict[str, list[str]]
) -> list[dict]:
    """Filter out findings a previous action run already posted on this PR."""
    return [c for c in comments if not is_already_posted(c, existing_fps, existing_texts)]
