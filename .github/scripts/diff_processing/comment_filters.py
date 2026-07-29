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
from dataclasses import dataclass
from config import SEVERITY_ORDER, SEVERITY_EMOJI, FINDING_LABEL_SEPARATOR, FUZZY_MATCH_THRESHOLD
from diff_processing.diff_parser import COMMENT_SIDE, Finding, ReviewComment

_log = logging.getLogger(__name__)

_UNKNOWN_SEVERITY_RANK = len(SEVERITY_ORDER)

_FINGERPRINT_MARKER = "fussy-review"
# The identity `github.token` posts comments under (see action.yml). Existing
# comments are trusted only when authored by this login: anyone who can comment
# on the PR can otherwise compute a finding's fingerprint from the public diff
# (see `compute_fingerprint`) and post a forged `<!-- fussy-review fps=... -->`
# marker to make a real future finding silently disappear.
_BOT_LOGIN = "github-actions[bot]"
# Anchored to the absolute end of the body (`\Z`, not `$`, which would also match
# just before a trailing newline): `merge_duplicate_lines` always appends this
# trailer last, so nothing legitimate ever follows it. An AI review_comment can
# quote attacker-controlled diff content verbatim, and that content could contain
# a forged `<!-- fussy-review fps=... -->` marker; without the anchor, `.search()`
# would happily match that forged marker wherever it sits in the body and poison
# `fingerprints` with an attacker-chosen hash, letting them silently suppress a
# real future finding. Anchoring guarantees only our own appended trailer counts.
_FINGERPRINT_RE = re.compile(rf"<!--\s*{_FINGERPRINT_MARKER}\s+fps=([0-9a-f,]+)\s*-->\s*\Z")
_FINGERPRINT_HASH_LENGTH = 12

# Mirrors `format_comment_body`'s template so a previous run's rendered comment can
# be split back into its individual findings, built from the same constants the
# template uses so the two can't silently drift apart. The emoji class covers
# each severity icon's base codepoint; the literal `\ufe0f?` swallows the variation selector
# "warning" carries (escaped explicitly since the raw character is invisible and
# formatters/Unicode normalization can silently drop it, breaking the regex). The
# lookahead requires a full header start (not just a bare emoji) so a finding
# whose text happens to contain a paragraph starting with one of these emoji
# doesn't get truncated there.
_EMOJI_CLASS = "".join(dict.fromkeys(emoji[0] for emoji in SEVERITY_EMOJI.values()))
_SEP = re.escape(FINDING_LABEL_SEPARATOR.strip())
_HEADER_START = rf"[{_EMOJI_CLASS}]\ufe0f?\s*\*\*\["
_FOOTER_START = rf"<!--\s*{_FINGERPRINT_MARKER}"

# A header label is `text · text` (agent · optional rule id · severity); the
# optional-rule-id variant repeats the same `label ·` shape once more before the
# final label, so it's expressed as an optional repetition of `_LABEL_PATTERN`
# rather than duplicated inline.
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

    `fingerprints` catches exact repeats via the marker `merge_duplicate_lines`
    embeds. `texts_by_path` is a fallback for comments posted before this marker
    existed, or for a finding the model reworded enough that its anchor no longer
    matches — it holds each previously rendered finding's plain text, per file,
    for a fuzzy-match pass.
    """
    fingerprints: set[str]
    texts_by_path: dict[str, list[str]]


def filter_by_min_severity(comments: list[Finding], min_severity: str) -> list[Finding]:
    threshold = severity_rank(min_severity)
    return [c for c in comments if severity_rank(c.get("severity", "warning")) <= threshold]


def apply_noise_budget(comments: list[Finding], max_comments: int) -> list[Finding]:
    """Keep only the most severe `max_comments` findings, preserving model order within a severity."""
    if max_comments <= 0 or len(comments) <= max_comments:
        return comments
    ranked = sorted(comments, key=lambda c: severity_rank(c.get("severity", "warning")))
    return ranked[:max_comments]


def compute_fingerprint(path: str, anchor: str, agent_label: str) -> str:
    """Stable id for "same agent, same line" across runs, independent of wording.

    Keyed on the anchor (normalized line content) rather than the line number,
    since the line number shifts with every commit but the code it points at
    usually doesn't. Rule id and severity are deliberately excluded: a model that
    reclassifies the same issue between runs (warning -> blocker, BEYOND -> a
    real rule id) should still be recognized as a repeat.
    """
    digest = hashlib.sha256(f"{path}|{anchor}|{agent_label}".encode()).hexdigest()
    return digest[:_FINGERPRINT_HASH_LENGTH]


def index_existing_comments(existing: list[dict]) -> ExistingComments:
    """Parse previously-posted comment bodies into the lookup `is_already_posted` checks.

    Splits each rendered comment (which may hold several merged findings, see
    `merge_duplicate_lines`) back into fingerprints and per-finding text via `_SEGMENT_RE`.
    Comments not authored by `_BOT_LOGIN` are ignored entirely, since anyone who can
    comment on the PR could otherwise plant a fingerprint or fake finding text.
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
    """Filter out findings a previous action run already posted on this PR."""
    return [c for c in comments if not is_already_posted(c, existing)]


def merge_duplicate_lines(comments: list[Finding]) -> list[ReviewComment]:
    """Collapse findings sharing a line into one comment.

    Overlapping rules across agents can put several findings on the same line.
    Rather than dropping all but one (which loses real information) the bodies are
    concatenated, most severe first, into a single comment per line. A trailing
    HTML comment records every finding's fingerprint so a later run can recognize
    and skip them (see `compute_fingerprint`, `is_already_posted`) — it renders
    invisibly on GitHub.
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

    review_comment can quote attacker-controlled diff content verbatim. Left
    unescaped, that quoted text could contain a forged `<!-- fussy-review fps=... -->`
    marker, which a later run's `index_existing_comments` would parse back out and
    use to silently mark a real future finding as already posted (see `_FINGERPRINT_RE`).

    Lives here (rather than in `review.py`, where it's also used to render the posted
    body) so `is_already_posted` can apply the exact same transformation before
    comparing a fresh `review_comment` against already-escaped text pulled from
    previously posted comments — otherwise a finding quoting `<!--` or `-->` would
    never match its own earlier posting and get duplicated.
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

    The fallback exists for comments posted before the fingerprint marker existed, or
    reworded findings whose anchor no longer matches. `real_quick_ratio`/`quick_ratio`
    are cheap length/multiset upper bounds on the eventual ratio, so most non-matches
    are pruned before the O(N*M) SequenceMatcher comparison ever runs. The matcher is
    built once with `review_comment` as seq1 and reused via `set_seq2` per candidate,
    since seq1 is the same for every comparison in this loop.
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
