"""Unified-diff parsing: split a diff into chunks, into files and hunks, and anchor
each model-reported line back to a line number in the new file."""

import difflib
import io
import logging
import re
from typing import NamedTuple, NotRequired, TypedDict

from config import FUZZY_MATCH_MIN_LENGTH, FUZZY_MATCH_THRESHOLD
from schemas import AgentReviewResult

_log = logging.getLogger(__name__)

NEW_FILE_PATH_PREFIX = "+++ b/"

# Only added lines may be commented on, so every anchor lands in the new file.
COMMENT_SIDE = "RIGHT"


class LineAnchor(NamedTuple):
    """A file + line-number pair identifying one added line in the diff."""
    path: str
    line_number: int


class AddedLine(NamedTuple):
    """One added line as a fuzzy-match candidate."""
    normalized: str
    path: str
    line_number: int


class Finding(TypedDict):
    """One review agent's comment, anchored to a line in the diff.

    `map_comments_to_lines` builds everything but `agent`, `fingerprint` and `body`,
    which `review.run_agent` fills in once the comment survives filtering.
    """
    path: str
    line: int
    side: str
    severity: str
    rule_id: str
    review_comment: str
    anchor: str
    agent: NotRequired[str]
    fingerprint: NotRequired[str]
    body: NotRequired[str]


class ReviewComment(TypedDict):
    """What `merge_duplicate_lines` collapses one or more `Finding`s into: the
    per-agent fields are folded into the rendered `body`."""
    path: str
    line: int
    side: str
    body: str


class DiffHunk:
    def __init__(self, header: str, lines: list[str]):
        self.header = header
        self.lines = lines

    def iter_added_lines(self):
        """Yield (new-file line number, raw diff line) for every added (+) line."""
        match = re.search(r"\+(\d+)(?:,(\d+))?", self.header)
        if not match:
            return

        current_new_line = int(match.group(1))
        for line in self.lines:
            if line.startswith("+"):
                yield current_new_line, line
                current_new_line += 1
            elif not line.startswith("-"):
                current_new_line += 1  # Deleted lines don't advance the new file counter

    def get_modified_line_numbers(self) -> list[int]:
        return [line_number for line_number, _ in self.iter_added_lines()]


class DiffFile:
    def __init__(self, path: str, hunks: list[DiffHunk]):
        self.path = path
        self.hunks = hunks

    def iter_added_lines(self):
        for hunk in self.hunks:
            yield from hunk.iter_added_lines()

    def get_modified_line_numbers(self) -> list[int]:
        lines = []
        for hunk in self.hunks:
            lines.extend(hunk.get_modified_line_numbers())
        return lines


def split_diff_into_chunks(diff_text: str, max_chars: int) -> list[str]:
    if max_chars <= 0 or len(diff_text) <= max_chars:
        return [diff_text]

    file_diffs = []
    current_file = []
    for line in io.StringIO(diff_text):
        if line.startswith("diff --git ") and current_file:
            file_diffs.append("".join(current_file))
            current_file = []
        current_file.append(line)
    if current_file:
        file_diffs.append("".join(current_file))

    chunks = []
    current_chunk = []
    current_len = 0

    for file_diff in file_diffs:
        if current_len + len(file_diff) > max_chars and current_chunk:
            chunks.append("".join(current_chunk))
            current_chunk = []
            current_len = 0
        current_chunk.append(file_diff)
        current_len += len(file_diff)

    if current_chunk:
        chunks.append("".join(current_chunk))

    return chunks


def parse_diff(diff_text: str) -> list[DiffFile]:
    files = []
    current_path = None
    current_hunk_header = ""
    current_hunk_lines = []
    hunks = []

    for line in diff_text.split("\n"):
        if line.startswith("diff --git"):
            if current_path and current_hunk_lines:
                hunks.append(DiffHunk(current_hunk_header, current_hunk_lines))
            if current_path:
                files.append(DiffFile(current_path, hunks))
            current_path = None
            current_hunk_header = ""
            current_hunk_lines = []
            hunks = []
        elif line.startswith(NEW_FILE_PATH_PREFIX):
            current_path = line[len(NEW_FILE_PATH_PREFIX):]
        elif line.startswith("@@ "):
            if current_hunk_lines:
                hunks.append(DiffHunk(current_hunk_header, current_hunk_lines))
            current_hunk_header = line
            current_hunk_lines = []
        elif current_path and not line.startswith("--- "):
            if line.startswith("+") or line.startswith("-") or line.startswith(" ") or line == "":
                current_hunk_lines.append(line)

    if current_path and current_hunk_lines:
        hunks.append(DiffHunk(current_hunk_header, current_hunk_lines))
    if current_path:
        files.append(DiffFile(current_path, hunks))

    return files


def map_comments_to_lines(
    diff_files: list[DiffFile],
    ai_result: AgentReviewResult,
) -> list[Finding]:
    """Map AI lineContent to new-file line numbers for inline comments.

    Anchors on `line` + `side` rather than a diff `position`, which is an offset into
    the diff text and silently shifts whenever the rendered diff changes.
    """
    comments = []
    line_map: dict[str, list[LineAnchor]] = {}
    for diff_file in diff_files:
        for line_number, raw_line in diff_file.iter_added_lines():
            normalized = _normalize_code(raw_line[1:])
            if normalized:
                line_map.setdefault(normalized, []).append(LineAnchor(diff_file.path, line_number))
    fuzzy_index = _index_by_length(line_map)

    # A normalized line can repeat in the diff; tracking claims lets repeated findings
    # advance to the next occurrence instead of all anchoring to the first.
    used_indices: dict[str, int] = {}
    claimed: set[LineAnchor] = set()

    for review in ai_result.reviews:
        normalized = _normalize_reported_line(review.line_content)
        if not normalized:
            continue

        anchor = _resolve_anchor(normalized, review.line_content, line_map, fuzzy_index, used_indices, claimed)
        if not anchor:
            _log.warning(f"  Skipping unmatched line: {review.line_content[:60]}")
            continue

        claimed.add(anchor)
        comments.append({
            "path": anchor.path,
            "line": anchor.line_number,
            "side": COMMENT_SIDE,
            "severity": review.severity,
            "rule_id": review.rule_id,
            "review_comment": review.review_comment,
            "anchor": normalized,
        })

    return comments


def _resolve_anchor(
    normalized: str,
    reported: str,
    line_map: dict[str, list[LineAnchor]],
    fuzzy_index: dict[int, list[AddedLine]],
    used_indices: dict[str, int],
    claimed: set[LineAnchor],
) -> LineAnchor | None:
    """Resolve one reported line to an anchor: an exact `line_map` hit first, falling
    back to `_find_fuzzy_match` when the model paraphrased instead of quoting."""
    matches = line_map.get(normalized, [])
    if matches:
        idx = used_indices.get(normalized, 0)
        used_indices[normalized] = idx + 1
        return matches[min(idx, len(matches) - 1)]

    anchor = _find_fuzzy_match(normalized, fuzzy_index, claimed)
    if anchor:
        _log.debug(f"  Fuzzy-matched line: {reported[:60]} -> {anchor.path}:{anchor.line_number}")
    return anchor


def _index_by_length(line_map: dict[str, list[LineAnchor]]) -> dict[int, list[AddedLine]]:
    """Bucket every added line by normalized length, so `_find_fuzzy_match` can skip
    whole groups whose length makes clearing the threshold impossible."""
    index: dict[int, list[AddedLine]] = {}
    for normalized, anchors in line_map.items():
        for anchor in anchors:
            index.setdefault(len(normalized), []).append(AddedLine(normalized, anchor.path, anchor.line_number))
    return index


def _find_fuzzy_match(
    normalized: str, fuzzy_index: dict[int, list[AddedLine]], claimed: set[LineAnchor],
) -> LineAnchor | None:
    """Fall back to text similarity when a reported line isn't an exact match, since
    models paraphrase quoted lines and discarding the finding loses a real issue.

    `real_quick_ratio`/`quick_ratio` are cheap upper bounds that prune most non-matches
    before the O(N*M) `ratio()` runs. Already-claimed lines are skipped so a paraphrased
    finding can't steal an anchor another finding matched exactly. Candidates under
    `FUZZY_MATCH_MIN_LENGTH` never match at all: too short to be more than a
    coincidental hit on boilerplate, however short the reported line is. Scans every
    bucket for the best score (rather than the first hit) so the result can't depend on
    dict iteration order, short-circuiting only on a perfect 1.0.
    """
    best: LineAnchor | None = None
    best_ratio = 0.0
    matcher = difflib.SequenceMatcher(None, normalized)
    for candidate in _iter_fuzzy_candidates(fuzzy_index, len(normalized)):
        anchor = LineAnchor(candidate.path, candidate.line_number)
        if anchor in claimed:
            continue
        matcher.set_seq2(candidate.normalized)
        upper_bound = max(matcher.real_quick_ratio(), matcher.quick_ratio())
        # `<=` not `<`: an upper bound that merely ties the best can never beat it.
        if upper_bound < FUZZY_MATCH_THRESHOLD or upper_bound <= best_ratio:
            continue
        ratio = matcher.ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best = anchor
            if best_ratio >= 1.0:
                break

    return best if best_ratio >= FUZZY_MATCH_THRESHOLD else None


def _iter_fuzzy_candidates(fuzzy_index: dict[int, list[AddedLine]], reported_length: int):
    """Yield only candidates from buckets whose length could clear
    `FUZZY_MATCH_THRESHOLD` against a line of `reported_length`."""
    for length, candidates in fuzzy_index.items():
        if length < FUZZY_MATCH_MIN_LENGTH:
            continue
        if _max_possible_ratio(reported_length, length) < FUZZY_MATCH_THRESHOLD:
            continue
        yield from candidates


def _max_possible_ratio(len_a: int, len_b: int) -> float:
    """Upper bound on `SequenceMatcher(a, b).ratio()` from the lengths alone: ratio is
    2*M/T, and matching characters M can be at most min(len_a, len_b)."""
    total = len_a + len_b
    return 2 * min(len_a, len_b) / total if total else 0.0


def _normalize_code(text: str) -> str:
    """Collapse whitespace so a quoted line matches regardless of indentation."""
    return re.sub(r"\s+", " ", text.strip())


def _is_commentable(reported: str) -> bool:
    """Whether a reported line could anchor to an added line at all.

    Checked unstripped: indented source lines legitimately start with `-` (YAML items,
    `--flag`), so stripping first would misclassify them as removed.
    """
    return bool(reported) and not reported.startswith("-")


def _strip_added_marker(reported: str) -> str:
    """Strip a leading `+` diff marker, tolerating stray whitespace before it.

    Models often quote the bare source line rather than the diff line, so both forms
    are accepted; see `_is_commentable` for why `-` gets no such leniency.
    """
    if reported.startswith("+"):
        return reported[1:]
    stripped = reported.strip()
    return stripped[1:] if stripped.startswith("+") else reported


def _normalize_reported_line(reported: str) -> str | None:
    """Normalize a model-reported line for lookup, or None if it is not commentable."""
    if not _is_commentable(reported):
        return None
    return _normalize_code(_strip_added_marker(reported)) or None
