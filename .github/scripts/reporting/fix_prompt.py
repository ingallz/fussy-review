"""Renders a whole run's findings into one copy-paste prompt for an AI coding agent.

Inline review comments are convenient to read but tedious to act on: handing them
to an assistant means opening the **Files changed** tab and transcribing each one
by hand. When `POST_FIX_PROMPT` is enabled, `review.py` posts this block as a
single PR conversation comment so the entire review — instructions, every finding,
and its location — can be copied in one go.

The findings are the ones this run posted; repeats already posted by an earlier run
are dropped upstream (see `comment_filters.drop_already_posted`) and stay in that
run's own summary comment.
"""

import re
from typing import Callable

from config import SEVERITY_EMOJI, SEVERITY_ORDER, FINDING_LABEL_SEPARATOR, has_real_rule_id
from diff_processing.comment_filters import severity_rank
from diff_processing.diff_parser import Finding

# GitHub rejects an issue comment body over 65,536 characters.
MAX_COMMENT_CHARS = 65_000

_REQUIREMENTS = """\
1. Fix every finding listed below — work through them all, skipping none.
2. Locate each one by its `file` path, line number, and the quoted code. Line numbers
   refer to the pull request's head commit and may have shifted since; when the line
   number and the quoted code disagree, trust the quoted code.
3. Address findings in severity order: ⛔ blocker first, then ⚠️ warning, then 💡 nit.
4. Keep each change minimal and scoped to its finding. Do not reformat, rename, or
   refactor anything the findings do not ask you to touch.
5. Preserve existing behaviour and public APIs unless a finding explicitly requires
   changing them.
6. A finding may be a false positive. Do not contort the code to satisfy one — leave it
   alone and say why you rejected it.
7. When you are done, run the project's linter and test suite, and fix anything you broke.
8. Finish with a short report: what you changed for each finding, and which findings you
   rejected and why."""


def build_fix_prompt(findings: list[Finding], repo: str, pr_number: str) -> str:
    """Build the summary comment: a collapsed disclosure holding one fenced prompt.

    `findings` must already be render-ready — each carrying the `agent`, `severity`,
    `rule_id`, `path`, `line`, `anchor`, and `review_comment` fields `format_findings`
    sets upstream. Findings are truncated least-severe-first to fit GitHub's comment
    size limit (`MAX_COMMENT_CHARS`); when the omitted count is non-zero, a note says
    so. Returns a self-contained GitHub-flavored Markdown block: a `<details>`
    disclosure wrapping one fenced ```markdown code block, ready to post as-is.
    """
    # Measure the wrapper against the worst case — every finding kept (the longest
    # possible severity breakdown and finding count) and the omission note present —
    # so the reserved budget can only overestimate, never underestimate, what the
    # wrapper actually costs once `_render_findings` returns its real body.
    worst_case_wrapper = _wrap_in_details(
        _build_header("", len(findings), len(findings), repo, pr_number),
        len(findings),
        findings,
    )
    budget = max(MAX_COMMENT_CHARS - len(worst_case_wrapper), 0)
    body, kept = _render_findings(findings, budget)
    omitted = len(findings) - len(kept)
    total = len(kept)
    return _wrap_in_details(_build_header(body, total, omitted, repo, pr_number), total, kept)


def _wrap_in_details(header: str, total: int, kept: list[Finding]) -> str:
    """Collapse `header` behind a `<details>` disclosure, fenced so GitHub adds a copy button."""
    fence = _fence_for(header)
    return "\n".join([
        f"<details><summary>🤖 <b>Fix-it prompt</b> — copy this to your AI coding agent "
        f"({total} finding(s): {_severity_breakdown(kept)})</summary>",
        "",
        f"{fence}markdown",
        header,
        fence,
        "",
        "</details>",
    ])


def _severity_breakdown(findings: list[Finding]) -> str:
    """`2 blocker, 5 warning` — omits severities with no findings."""
    counts = [
        (label, sum(1 for f in findings if f.get("severity") == label))
        for label in SEVERITY_ORDER
    ]
    return ", ".join(f"{count} {label}" for label, count in counts if count)


def _build_header(body: str, total: int, omitted: int, repo: str, pr_number: str) -> str:
    """The task description, requirements, and findings body — the text inside the fence."""
    header = "\n\n".join([
        f"Fix the {total} code review finding(s) below in the repository `{repo}` "
        f"(pull request #{pr_number}), reported by an automated multi-agent review of the PR diff.",
        "## Requirements",
        _REQUIREMENTS,
        "## Findings",
        body,
    ])
    if omitted:
        header += (
            f"\n\n_({omitted} lower-severity finding(s) omitted to stay within GitHub's "
            "comment size limit — see the inline comments on the **Files changed** tab.)_"
        )
    return header


def _render_findings(findings: list[Finding], budget: int) -> tuple[str, list[Finding]]:
    """Render the per-file findings sections within `budget` chars.

    Returns the text and the findings it covers. Anything that does not fit is dropped
    least-severe-first: GitHub rejects an over-long body outright, so losing a nit beats
    losing the whole comment. If even the single most severe finding's section does not
    fit, it is dropped too — the returned text never exceeds `budget`.
    """
    return _truncate(sorted(findings, key=_rank), budget, _render_sections)


def _truncate(items: list[Finding], budget: int, render: Callable[[list[Finding]], str]) -> tuple[str, list[Finding]]:
    """Drop items off the end of `items` until `render(items)` fits within `budget`.

    Pure policy, no Markdown knowledge: `render` is a callback so this can be tested
    with a stub renderer and a known budget without exercising the real templates.
    """
    rendered = render(items)
    while len(rendered) > budget and items:
        items = items[:-1]
        rendered = render(items)
    return rendered, items


def _render_sections(findings: list[Finding]) -> str:
    """Render one `### path` section per file, each listing that file's findings."""
    return "\n\n".join(
        "\n".join([f"### `{path}`", "", *[_render_finding(f) for f in group]])
        for path, group in _group_by_path(findings).items()
    )


def _group_by_path(findings: list[Finding]) -> dict[str, list[Finding]]:
    """Group findings under their file, files alphabetical and findings by line.

    Grouping by file keeps every finding for a file adjacent, so an agent acting on
    the prompt opens each file once instead of revisiting it per finding.
    """
    grouped: dict[str, list[Finding]] = {}
    for finding in sorted(findings, key=lambda f: (f.get("path", ""), f.get("line", 0))):
        grouped.setdefault(finding.get("path", "unknown"), []).append(finding)
    return grouped


def _render_finding(finding: Finding) -> str:
    """One findings-list entry: where it is, what the code says, what is wrong with it."""
    comment = " ".join((finding.get("review_comment") or "").split())
    lines = [f"- **Line {finding.get('line', '?')}** — {_label(finding)}"]
    anchor = finding.get("anchor")
    if anchor:
        lines.append(f"  - Code: {_inline_code(anchor)}")
    lines.append(f"  - Issue: {comment}")
    return "\n".join(lines)


def _label(finding: Finding) -> str:
    """`⛔ blocker · Correctness · C3` — severity, the agent that filed it, its rule."""
    severity = finding.get("severity", "warning")
    emoji = SEVERITY_EMOJI.get(severity, "💡")
    rule_id = finding.get("rule_id", "")
    label_parts = [finding.get("agent"), rule_id if has_real_rule_id(rule_id) else None]
    label_parts = [part for part in label_parts if part]
    parts = [f"{emoji} {severity}", *label_parts]
    return FINDING_LABEL_SEPARATOR.join(parts)


def _rank(finding: Finding) -> int:
    return severity_rank(finding.get("severity", "warning"))


def _inline_code(text: str) -> str:
    """Wrap `text` as inline code, padding when it would otherwise collide with the fence.

    One backtick unless the text itself contains a run: three would read as the start of
    a fenced block rather than an inline span. The padding space is needed because GFM
    treats a backtick immediately touching the fence as extending it, which would
    swallow part of `text` into the delimiter instead of rendering it as content.
    """
    fence = _fence_for(text, minimum=1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _fence_for(text: str, minimum: int = 3) -> str:
    """Shortest backtick run that can delimit `text` without being closed early by it.

    `minimum` must be >= 1; values <= 0 are treated as 1, since a zero-length fence
    can't delimit anything.
    """
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(minimum, longest + 1)
