"""Renders a whole run's findings into one copy-paste prompt for an AI coding agent.

Inline review comments are convenient to read but tedious to act on: handing them
to an assistant means opening the **Files changed** tab and transcribing each one
by hand. When `SUMMARIZE_COMMENT` is enabled, `review.py` posts this block as a
single PR conversation comment so the entire review — instructions, every finding,
and its location — can be copied in one go.

The findings are the ones this run posted; repeats already posted by an earlier run
are dropped upstream (see `comment_filters.drop_already_posted`) and stay in that
run's own summary comment.
"""

import re

from config import SEVERITY_EMOJI, SEVERITY_ORDER, FINDING_LABEL_SEPARATOR
from diff_processing.comment_filters import severity_rank
from diff_processing.diff_parser import Finding

# GitHub rejects an issue comment body over 65,536 characters. The reserve covers
# everything wrapped around the findings list: the disclosure block, the task
# header, the requirements, the fences, and the truncation note itself.
MAX_COMMENT_CHARS = 65_000
_WRAPPER_RESERVE = 2_000

# `rule_id` carries this when a model reports something no listed rule covers, in
# which case there is no rule to name in the finding's header.
_BEYOND_RULE_ID = "BEYOND"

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


def _rank(finding: Finding) -> int:
    return severity_rank(finding.get("severity", "warning"))


def _fence_for(text: str, minimum: int = 3) -> str:
    """Shortest backtick run that can delimit `text` without being closed early by it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(minimum, longest + 1)


def _inline_code(text: str) -> str:
    """Wrap `text` as inline code, padding when it would otherwise collide with the fence.

    One backtick unless the text itself contains a run: three would read as the start of
    a fenced block rather than an inline span.
    """
    fence = _fence_for(text, minimum=1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _label(finding: Finding) -> str:
    """`⛔ blocker · Correctness · C3` — severity, the agent that filed it, its rule."""
    severity = finding.get("severity", "warning")
    emoji = SEVERITY_EMOJI.get(severity, "💡")
    rule_id = finding.get("rule_id", "")
    parts = [f"{emoji} {severity}"]
    parts += [part for part in (finding.get("agent"), rule_id) if part and part != _BEYOND_RULE_ID]
    return FINDING_LABEL_SEPARATOR.join(parts)


def _render_finding(finding: Finding) -> str:
    """One findings-list entry: where it is, what the code says, what is wrong with it."""
    comment = " ".join((finding.get("review_comment") or "").split())
    lines = [f"- **Line {finding.get('line', '?')}** — {_label(finding)}"]
    anchor = finding.get("anchor")
    if anchor:
        lines.append(f"  - Code: {_inline_code(anchor)}")
    lines.append(f"  - Issue: {comment}")
    return "\n".join(lines)


def _group_by_path(findings: list[Finding]) -> dict[str, list[Finding]]:
    """Group findings under their file, files alphabetical and findings by line.

    Grouping by file keeps every finding for a file adjacent, so an agent acting on
    the prompt opens each file once instead of revisiting it per finding.
    """
    grouped: dict[str, list[Finding]] = {}
    for finding in sorted(findings, key=lambda f: (f.get("path", ""), f.get("line", 0))):
        grouped.setdefault(finding.get("path", "unknown"), []).append(finding)
    return grouped


def _render_sections(findings: list[Finding]) -> str:
    """Render one `### path` section per file, each listing that file's findings."""
    return "\n\n".join(
        "\n".join([f"### `{path}`", "", *[_render_finding(f) for f in group]])
        for path, group in _group_by_path(findings).items()
    )


def _render_findings(findings: list[Finding], budget: int) -> tuple[str, list[Finding]]:
    """Render the per-file findings sections within `budget` chars.

    Returns the text and the findings it covers. Anything that does not fit is dropped
    least-severe-first: GitHub rejects an over-long body outright, so losing a nit beats
    losing the whole comment.
    """
    kept = sorted(findings, key=_rank)
    while True:
        sections = _render_sections(kept)
        if len(sections) <= budget or len(kept) <= 1:
            return sections, kept
        kept.pop()  # least severe, since `kept` is severity-ordered


def _severity_breakdown(findings: list[Finding]) -> str:
    """`2 blocker, 5 warning` — omits severities with no findings."""
    counts = [
        (severity, sum(1 for f in findings if f.get("severity") == severity))
        for severity in SEVERITY_ORDER
    ]
    return ", ".join(f"{count} {severity}" for severity, count in counts if count)


def build_fix_prompt(findings: list[Finding], repo: str, pr_number: str) -> str:
    """Build the summary comment: a collapsed disclosure holding one fenced prompt.

    The prompt is fenced so GitHub renders a copy button on it, and collapsed so a
    long review does not bury the PR conversation.
    """
    body, kept = _render_findings(findings, MAX_COMMENT_CHARS - _WRAPPER_RESERVE)
    omitted = len(findings) - len(kept)
    total = len(kept)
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
