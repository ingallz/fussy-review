"""Post-processing applied to agent findings before they reach GitHub: severity
floor, noise budget, dedup against previous runs, and same-line merging."""

import difflib
import hashlib
import logging
import re
from dataclasses import dataclass
from config import SEVERITY_ORDER, SEVERITY_EMOJI, FINDING_LABEL_SEPARATOR, FUZZY_MATCH_THRESHOLD
from diff_processing.diff_parser import COMMENT_SIDE, Finding, ReviewComment

_log = logging.getLogger(__name__)

_UNKNOWN_SEVERITY_RANK = len(SEVERITY_ORDER)

_FINGERPRINT_MARKER = "fussy-review"
# Only this login is trusted: anyone who can comment on the PR could otherwise
# compute a finding's fingerprint from the public diff and post a forged marker to
# make a real future finding silently disappear.
_BOT_LOGIN = "github-actions[bot]"
# `\Z`-anchored (not `$`) so only our own appended trailer counts: a review_comment
# quoting attacker-controlled diff content could embed a forged marker mid-body,
# poisoning `fingerprints` with a chosen hash to suppress a real future finding.
_FINGERPRINT_RE = re.compile(rf"<!--\s*{_FINGERPRINT_MARKER}\s+fps=([0-9a-f,]+)\s*-->\s*\Z")
_FINGERPRINT_HASH_LENGTH = 12

# Mirrors `format_comment_body`'s template, built from the same constants so the two
# can't drift. `\ufe0f?` swallows the variation selector "warning" carries (escaped
# explicitly since the raw character is invisible and formatters can silently drop it).
# The lookahead requires a full header start so a finding whose text merely begins a
# paragraph with one of these emoji isn't truncated there.
_EMOJI_CLASS = "".join(dict.fromkeys(emoji[0] for emoji in SEVERITY_EMOJI.values()))
_SEP = re.escape(FINDING_LABEL_SEPARATOR.strip())
_HEADER_START = rf"[{_EMOJI_CLASS}]\ufe0f?\s*\*\*\["
_FOOTER_START = rf"<!--\s*{_FINGERPRINT_MARKER}"

# `agent · optional rule id · severity`, the optional middle expressed as a
# repetition of the same shape rather than duplicated inline.
_LABEL_PATTERN = rf"[^{_SEP}\]]+?{_SEP}\s*"
_OPTIONAL_RULE_PATTERN = rf"(?:{_LABEL_PATTERN})?"
_SEGMENT_RE = re.compile(
    rf"{_HEADER_START}{_LABEL_PATTERN}{_OPTIONAL_RULE_PATTERN}[^\]]+?\]\*\*\s*"
    rf"(?P<text>.*?)(?=\n\n{_HEADER_START}|\n\n{_FOOTER_START}|\Z)",
    re.DOTALL,
)


@dataclass
class ExistingComments:
    """Lookup used to drop findings already posted in a previous run.

    `fingerprints` catches exact repeats; `texts_by_path` backs the fuzzy fallback
    for pre-marker comments and reworded findings.
    """
    fingerprints: set[str]
    texts_by_path: dict[str, list[str]]


def filter_by_min_severity(comments: list[Finding], min_severity: str) -> list[Finding]:
    threshold = severity_rank(min_severity)
    return [c for c in comments if severity_rank(c.get("severity", "warning")) <= threshold]


def apply_noise_budget(comments: list[Finding], max_comments: int) -> list[Finding]:
    """Keep the most severe `max_comments` findings, preserving model order within a severity."""
    if max_comments <= 0 or len(comments) <= max_comments:
        return comments
    ranked = sorted(comments, key=lambda c: severity_rank(c.get("severity", "warning")))
    return ranked[:max_comments]


def compute_fingerprint(path: str, anchor: str, agent_label: str) -> str:
    """Stable id for "same agent, same line" across runs, independent of wording.

    Keyed on the anchor rather than the line number, which shifts with every commit.
    Rule id and severity are excluded so a reclassified finding still reads as a repeat.
    """
    digest = hashlib.sha256(f"{path}|{anchor}|{agent_label}".encode()).hexdigest()
    return digest[:_FINGERPRINT_HASH_LENGTH]


def index_existing_comments(existing: list[dict]) -> ExistingComments:
    """Parse previously-posted comment bodies into the lookup `is_already_posted` checks.

    Comments not authored by `_BOT_LOGIN` are ignored: anyone who can comment on the
    PR could otherwise plant a fingerprint or fake finding text.
    """
    fingerprints: set[str] = set()
    texts_by_path: dict[str, list[str]] = {}
    for comment in existing:
        if (comment.get("user") or {}).get("login") != _BOT_LOGIN:
            continue
        body = comment.get("body", "")
        path = comment.get("path", "")
        match = _FINGERPRINT_RE.search(body)
        if match:
            fingerprints.update(match.group(1).split(","))
        for segment in _SEGMENT_RE.finditer(body):
            texts_by_path.setdefault(path, []).append(segment.group("text").strip())
    return ExistingComments(fingerprints, texts_by_path)


def drop_already_posted(comments: list[Finding], existing: ExistingComments) -> list[Finding]:
    return [c for c in comments if not is_already_posted(c, existing)]


def merge_duplicate_lines(comments: list[Finding]) -> list[ReviewComment]:
    """Collapse findings sharing a line into one comment, most severe first.

    The trailing HTML comment records each finding's fingerprint for later runs to
    skip; it renders invisibly on GitHub.
    """
    grouped: dict[tuple[str, int], list[Finding]] = {}
    for comment in comments:
        grouped.setdefault((comment["path"], comment["line"]), []).append(comment)

    merged = []
    for (path, line), group in grouped.items():
        group.sort(key=lambda c: severity_rank(c.get("severity", "warning")))
        if len(group) > 1:
            _log.debug(f"  Merging {len(group)} findings on {path} line {line}")
        body = "\n\n".join(c["body"] for c in group)
        fingerprints = ",".join(c["fingerprint"] for c in group)
        merged.append({
            "path": path,
            "line": line,
            "side": COMMENT_SIDE,
            "body": f"{body}\n\n<!-- {_FINGERPRINT_MARKER} fps={fingerprints} -->",
        })
    return merged


def escape_html_comments(text: str) -> str:
    """Neutralize `<!--`/`-->` in AI-generated text before it's posted or compared.

    Stops a review_comment quoting attacker-controlled diff content from smuggling in
    a forged fingerprint marker. `is_already_posted` applies the same transformation so
    a finding quoting `<!--` still matches its own earlier posting.
    """
    return text.replace("<!--", "&lt;!--").replace("-->", "--&gt;")


def severity_rank(severity: str) -> int:
    """Sort key: 0 is the most severe. Unrecognised values sort last."""
    try:
        return SEVERITY_ORDER.index(severity)
    except ValueError:
        return _UNKNOWN_SEVERITY_RANK


def is_already_posted(comment: Finding, existing: ExistingComments) -> bool:
    """Exact fingerprint match first; fuzzy text similarity as a fallback.

    The fallback covers pre-marker comments and reworded findings whose anchor moved.
    `real_quick_ratio`/`quick_ratio` are cheap upper bounds that prune most non-matches
    before the O(N*M) `ratio()` runs.
    """
    if comment["fingerprint"] in existing.fingerprints:
        return True
    review_comment = escape_html_comments(comment["review_comment"].strip())
    matcher = difflib.SequenceMatcher(None, review_comment)
    for text in existing.texts_by_path.get(comment["path"], []):
        if review_comment == text:
            return True
        matcher.set_seq2(text)
        if matcher.real_quick_ratio() < FUZZY_MATCH_THRESHOLD or matcher.quick_ratio() < FUZZY_MATCH_THRESHOLD:
            continue
        if matcher.ratio() >= FUZZY_MATCH_THRESHOLD:
            return True
    return False
