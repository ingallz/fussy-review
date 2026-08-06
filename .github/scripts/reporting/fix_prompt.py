"""Renders a whole run's findings into one copy-paste prompt for an AI coding agent.

`render_fix_prompt` is the prompt itself; `build_fix_prompt` wraps it for GitHub, where it
is posted as a single PR conversation comment when `POST_FIX_PROMPT` is enabled. An IDE
copies the unwrapped prompt to the clipboard instead, so it has no wrapper and no size cap.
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
   refer to the revision that was reviewed and may have shifted since; when the line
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


def _build_header(body: str, total: int, omitted: int, scope_label: str) -> str:
    """The text inside the fence: task description, requirements, findings body."""
    header = "\n\n".join([
        f"Fix the {total} code review finding(s) below in {scope_label}, reported by an "
        "automated multi-agent review of the diff.",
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
    """Render the per-file sections within `budget`, returning the text and the findings
    it covers. Overflow is dropped least-severe-first: GitHub rejects an over-long body
    outright, so losing a nit beats losing the whole comment."""
    return _truncate(sorted(findings, key=_rank), budget, _render_sections)


def _truncate(items: list[Finding], budget: int, render: Callable[[list[Finding]], str]) -> tuple[str, list[Finding]]:
    """Drop items off the end of `items` until `render(items)` fits within `budget`."""
    rendered = render(items)
    while len(rendered) > budget and items:
        items = items[:-1]
        rendered = render(items)
    return rendered, items


def _render_sections(findings: list[Finding]) -> str:
    """One `### path` section per file, each listing that file's findings."""
    return "\n\n".join(
        "\n".join([f"### `{path}`", "", *[_render_finding(f) for f in group]])
        for path, group in _group_by_path(findings).items()
    )


def _group_by_path(findings: list[Finding]) -> dict[str, list[Finding]]:
    """Group findings under their file, files alphabetical and findings by line, so an
    agent acting on the prompt opens each file once instead of revisiting it."""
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
    """Wrap `text` as inline code, padded when it starts or ends with a backtick — GFM
    would otherwise read that backtick as extending the fence and swallow it."""
    fence = _fence_for(text, minimum=1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _fence_for(text: str, minimum: int = 3) -> str:
    """Shortest backtick run that can delimit `text` without being closed early by it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(minimum, longest + 1)


def render_fix_prompt(findings: list[Finding], scope_label: str) -> str:
    """The prompt on its own: task, requirements, and every finding grouped by file.

    `findings` must already be render-ready, carrying the fields `_format_findings` sets
    upstream. Nothing is dropped — a clipboard has no size limit to fit.
    """
    if not findings:
        return ""
    return _build_header(
        _render_sections(sorted(findings, key=_rank)), len(findings), omitted=0, scope_label=scope_label
    )


def build_fix_prompt(findings: list[Finding], scope_label: str) -> str:
    """The prompt wrapped for GitHub: a collapsed disclosure holding one fenced block.

    Truncated least-severe-first to fit `MAX_COMMENT_CHARS`, since GitHub rejects an
    over-long body outright and losing a nit beats losing the whole comment.
    """
    if not findings:
        return ""
    # Measured against the worst case (every finding kept, omission note present) so the
    # reserved budget can only overestimate what the wrapper actually costs.
    worst_case_wrapper = _wrap_in_details(
        _build_header("", total=len(findings), omitted=len(findings), scope_label=scope_label),
        len(findings), findings,
    )
    budget = max(MAX_COMMENT_CHARS - len(worst_case_wrapper), 0)
    body, kept = _render_findings(findings, budget)
    omitted = len(findings) - len(kept)
    return _wrap_in_details(
        _build_header(body, total=len(kept), omitted=omitted, scope_label=scope_label),
        total=len(kept), kept=kept,
    )
