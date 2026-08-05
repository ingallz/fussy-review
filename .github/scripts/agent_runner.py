"""One review agent's lifecycle: query the model, then narrow its output to what is worth
showing.

Every stage here discards findings — unanchorable, below the severity floor, over the noise
budget, already posted — and each one is counted into the `AgentReport` so a silent agent can
be explained rather than showing an unexplained zero.
"""

import logging
from dataclasses import dataclass
from functools import lru_cache

from config import (
    AGENTS, COMMON_PROMPT_FILE, FINDING_LABEL_SEPARATOR, MAX_COMMENTS_PER_AGENT, MIN_SEVERITY,
    PROMPTS_DIR, SEVERITY_EMOJI, has_real_rule_id,
)
from diff_processing.comment_filters import (
    ExistingComments, apply_noise_budget, compute_fingerprint, drop_already_posted,
    escape_html_comments, filter_by_min_severity,
)
from diff_processing.diff_parser import DiffFile, Finding, map_comments_to_lines
from reporting.progress import AgentReport, ReviewReporter
from services.ai_service import generate_review, is_transient_error
from services.providers import ModelProvider

_log = logging.getLogger(__name__)


@dataclass
class AgentOutcome:
    """Result of one agent run. `findings` is None on failure; `quota_exhausted` marks
    the external, self-recovering kind that shouldn't fail the check."""
    findings: list[Finding] | None
    quota_exhausted: bool = False


@dataclass
class ReviewContext:
    """Per-chunk state every agent working that chunk shares."""
    chunk_idx: int
    num_chunks: int
    diff_files: list[DiffFile]
    user_msg: str
    comment_index: ExistingComments
    provider: ModelProvider
    reporter: ReviewReporter


@lru_cache(maxsize=None)
def _load_system_prompt(slug: str) -> str:
    """Agent rules then the shared contract, which stays last so the output format is the
    most recent instruction the model sees."""
    agent_prompt = (PROMPTS_DIR / f"{slug}.md").read_text()
    common_prompt = (PROMPTS_DIR / COMMON_PROMPT_FILE).read_text()
    return f"{agent_prompt}\n\n{common_prompt}"


def _anchor_findings(result, ctx: ReviewContext, report: AgentReport) -> list[Finding]:
    """Match each finding's lineContent to an added line, dropping the ones that don't anchor."""
    anchored = map_comments_to_lines(ctx.diff_files, result)
    report.reported = len(result.reviews)
    report.unmatched = len(result.reviews) - len(anchored)
    return anchored


def _filter_findings(anchored: list[Finding], report: AgentReport) -> list[Finding]:
    """Apply the severity floor and per-agent noise budget."""
    kept = apply_noise_budget(filter_by_min_severity(anchored, MIN_SEVERITY), MAX_COMMENTS_PER_AGENT)
    report.filtered = len(anchored) - len(kept)
    return kept


def _dedupe_against_posted(
    kept: list[Finding], comment_index: ExistingComments, label: str, report: AgentReport
) -> list[Finding]:
    """Fingerprint each finding and drop the ones a previous run already posted."""
    for comment in kept:
        comment["fingerprint"] = compute_fingerprint(comment["path"], comment["anchor"], label)
    fresh = drop_already_posted(kept, comment_index)
    report.repeated = len(kept) - len(fresh)
    return fresh


def _format_findings(fresh: list[Finding], label: str) -> list[Finding]:
    """Render each finding's comment body in place, and record which agent filed it.

    `agent` stays a field of its own so the summary prompt can label findings without
    parsing the rendered header back apart.
    """
    for comment in fresh:
        comment["agent"] = label
        comment["body"] = format_comment_body(
            comment["severity"], comment["rule_id"], comment["review_comment"], label
        )
    return fresh


def format_comment_body(severity: str, rule_id: str, review_comment: str, agent_label: str) -> str:
    """`⛔ **[Correctness · C3 · blocker]** …` — the one rendering of a finding, shared by
    the GitHub comment body and the IDE's hover text."""
    emoji = SEVERITY_EMOJI.get(severity, "💡")
    rule = f"{rule_id}{FINDING_LABEL_SEPARATOR}" if has_real_rule_id(rule_id) else ""
    safe_comment = escape_html_comments(review_comment)
    return f"{emoji} **[{agent_label}{FINDING_LABEL_SEPARATOR}{rule}{severity}]** {safe_comment}"


def run_agent(index: int, slug: str, label: str, ctx: ReviewContext) -> AgentOutcome:
    """Query one agent and post-process its findings down to the ones worth showing.

    Never raises for a failed model call: a transient exhaustion and a hard failure are
    different outcomes to the caller, and both are reported through `AgentOutcome`.
    """
    display = f"{label} (Part {ctx.chunk_idx}/{ctx.num_chunks})" if ctx.num_chunks > 1 else label
    ctx.reporter.agent_started(index, len(AGENTS), display)
    report = AgentReport(display=display)

    try:
        result = generate_review(
            _load_system_prompt(slug), ctx.user_msg, ctx.provider, agent_name=display,
            on_throttle=lambda seconds, model: ctx.reporter.agent_throttled(display, seconds, model),
            on_attempt=lambda n, total, model: ctx.reporter.agent_attempt(display, n, total, model),
        )
    except OSError as exc:
        ctx.reporter.agent_failed(display, f"could not read the prompt for '{slug}': {exc}", False)
        return AgentOutcome(None)
    except Exception as exc:
        quota_exhausted = is_transient_error(exc)
        ctx.reporter.agent_failed(display, str(exc), quota_exhausted)
        return AgentOutcome(None, quota_exhausted=quota_exhausted)

    anchored = _anchor_findings(result, ctx, report)
    kept = _filter_findings(anchored, report)
    fresh = _dedupe_against_posted(kept, ctx.comment_index, label, report)
    _format_findings(fresh, label)
    report.kept = len(fresh)
    ctx.reporter.agent_finished(report, fresh)
    return AgentOutcome(fresh)
