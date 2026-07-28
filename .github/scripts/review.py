#!/usr/bin/env python3
"""
Multi-agent PR code review entrypoint.
Reviews Readability, Correctness, Maintainability, Performance, and Reliability,
and posts inline comments on specific code lines.
"""

import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from config import (
    PR_NUMBER, REPO, GITHUB_TOKEN, MAX_DIFF_CHARS, AGENTS, PROMPTS_DIR,
    MAX_CONCURRENT_AGENTS, MAX_COMMENTS_PER_AGENT, MIN_SEVERITY,
    COMMON_PROMPT_FILE, SEVERITY_EMOJI, FINDING_LABEL_SEPARATOR, DEFAULT_MODEL,
    SUMMARIZE_COMMENT,
)
from services.github_service import (
    gh_get_diff, gh_post_review, gh_list_review_comments,
)
from services.conversation_service import gh_post_issue_comment
from diff_processing.diff_parser import (
    DiffFile, Finding, parse_diff, map_comments_to_lines, split_diff_into_chunks,
)
from diff_processing.comment_filters import (
    ExistingComments, filter_by_min_severity, apply_noise_budget, merge_duplicate_lines,
    compute_fingerprint, index_existing_comments, drop_already_posted, escape_html_comments,
)
from services.ai_service import generate_review, is_transient_error
from services.providers import get_provider
from code_context.reference_context import build_reference_context
from reporting.fix_prompt import build_fix_prompt

PROVIDER = get_provider()


@dataclass
class AgentOutcome:
    """Result of one agent run. `findings` is None on failure; `quota_exhausted`
    distinguishes a provider quota/rate-limit exhaustion (external, self-recovering —
    doesn't indict this PR's code) from a genuine failure (bug, bad auth, malformed
    response) that should still fail the check."""
    findings: list[Finding] | None
    quota_exhausted: bool = False


@dataclass
class ReviewContext:
    chunk_idx: int
    num_chunks: int
    total_agents: int
    diff_files: list[DiffFile]
    user_msg: str
    comment_index: ExistingComments


@dataclass
class RunConfig:
    """Settings shared across every chunk in a run, kept out of process_chunk's
    positional parameters so adding a new run-wide setting doesn't touch its call site."""
    num_chunks: int
    total_agents: int
    comment_index: ExistingComments


def main():
    # Without this the modules' warnings — unmatched findings, model deranking,
    # blocked file reads — are discarded and the CI log shows no reason for silence.
    logging.basicConfig(level=logging.INFO, format="    %(levelname)s %(message)s", stream=sys.stderr)
    validate_required_env()

    print(f"Provider: {PROVIDER.label} · starting model: {DEFAULT_MODEL}")
    print(f"Fetching diff and existing review comments for PR #{PR_NUMBER} in {REPO}…")
    with ThreadPoolExecutor() as executor:
        diff_future = executor.submit(gh_get_diff, REPO, PR_NUMBER, GITHUB_TOKEN)
        comments_future = executor.submit(gh_list_review_comments, REPO, PR_NUMBER, GITHUB_TOKEN)
        diff = diff_future.result()
        try:
            existing_comments = comments_future.result()
        except Exception as exc:
            print(f"⚠️  Failed to fetch existing review comments, proceeding without dedup: {exc}", file=sys.stderr)
            existing_comments = []
    diff_len = len(diff)
    comment_index = index_existing_comments(existing_comments)
    print(f"Found {len(existing_comments)} existing review comment(s) ({len(comment_index.fingerprints)} fingerprinted) from previous runs.")

    chunks = split_diff_into_chunks(diff, MAX_DIFF_CHARS)
    num_chunks = len(chunks)

    if num_chunks > 1:
        print(f"⚠️ Diff size ({diff_len:,} chars) exceeds chunk limit ({MAX_DIFF_CHARS:,} chars). Splitting into {num_chunks} chunks.")
    else:
        print(f"Loaded diff ({diff_len:,} chars)")

    config = RunConfig(num_chunks, len(AGENTS), comment_index)

    total_failures = 0
    total_quota_exhausted = 0
    all_findings = []
    for chunk_idx, chunk in enumerate(chunks, 1):
        failures, quota_exhausted, findings = process_chunk(chunk, chunk_idx, config)
        total_failures += failures
        total_quota_exhausted += quota_exhausted
        all_findings.extend(findings)

    total_failures += post_findings(all_findings, total_quota_exhausted)

    if SUMMARIZE_COMMENT:
        post_summary_comment(all_findings)

    if total_failures:
        print(f"\n❌ {total_failures} agent run(s) failed. See warnings above.", file=sys.stderr)
        sys.exit(1)

    if total_quota_exhausted:
        print(
            f"\n⚠️  {total_quota_exhausted} agent run(s) skipped: {PROVIDER.label} retries exhausted. "
            "Not failing the check — this is an external quota issue, not a defect in this PR. "
            "See the summary note posted on the PR.",
            file=sys.stderr,
        )

    print("\nDone ✅")


def validate_required_env():
    missing = [name for name, value in (
        ("PR_NUMBER", PR_NUMBER), ("GITHUB_REPOSITORY", REPO), ("GITHUB_TOKEN", GITHUB_TOKEN),
        (PROVIDER.key_env, PROVIDER.api_key),
    ) if not value]
    if missing:
        print(f"❌ Missing required environment variable(s): {', '.join(missing)}", file=sys.stderr)
        sys.exit(1)


def process_chunk(chunk, chunk_idx, config: RunConfig) -> tuple[int, int, list[Finding]]:
    if config.num_chunks > 1:
        print(f"\n==================================================")
        print(f"📦 [Chunk {chunk_idx}/{config.num_chunks}] Size: {len(chunk):,} chars")
        print(f"==================================================")

    diff_files = parse_diff(chunk)
    print(f"Parsed {len(diff_files)} file(s) in chunk {chunk_idx}")

    reference = build_reference_context(diff_files)
    if reference:
        print(f"  Added {len(reference):,} chars of enclosing-scope reference context.")
    user_msg = f"{reference}## DIFF TO REVIEW\n\n```diff\n{chunk}\n```"
    ctx = ReviewContext(
        chunk_idx, config.num_chunks, config.total_agents, diff_files, user_msg, config.comment_index,
    )

    failures = 0
    quota_exhausted = 0
    findings = []
    with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_AGENTS) as executor:
        futures = [
            executor.submit(run_agent, i, slug, label, ctx)
            for i, (slug, label) in enumerate(AGENTS)
        ]
        for future in futures:
            try:
                outcome = future.result()
            except Exception as exc:
                print(f"    ⚠️  Agent worker raised an unhandled exception: {exc}", file=sys.stderr)
                failures += 1
                continue
            if outcome.findings is None:
                if outcome.quota_exhausted:
                    quota_exhausted += 1
                else:
                    failures += 1
            else:
                findings.extend(outcome.findings)

    return failures, quota_exhausted, findings


def run_agent(i, slug, label, ctx: ReviewContext) -> AgentOutcome:
    """Run one agent over the chunk and return its outcome."""
    agent_display = f"{label} (Part {ctx.chunk_idx}/{ctx.num_chunks})" if ctx.num_chunks > 1 else label

    print(f"\n  --------------------------------------------------")
    print(f"  🤖 [Rule {i+1}/{ctx.total_agents}] Running agent: {agent_display}")
    print(f"  --------------------------------------------------")
    try:
        result = query_agent(slug, agent_display, ctx)
    except OSError as exc:
        print(f"    ⚠️  [Rule {i+1}/{ctx.total_agents}] Failed to read prompt for '{slug}': {exc}", file=sys.stderr)
        return AgentOutcome(None)
    except Exception as exc:
        quota_exhausted = is_transient_error(exc)
        reason = "exhausted its retries across every fallback model" if quota_exhausted else "failed"
        print(f"    ⚠️  [Rule {i+1}/{ctx.total_agents}] {agent_display} agent {reason}: {exc}", file=sys.stderr)
        return AgentOutcome(None, quota_exhausted=quota_exhausted)

    anchored = anchor_findings(result, ctx)
    kept = filter_findings(anchored)
    fresh = dedupe_against_posted(kept, ctx.comment_index, label, agent_display)
    format_findings(fresh, label)
    return AgentOutcome(fresh)


def post_findings(findings: list[Finding], quota_exhausted: int = 0) -> int:
    """Merge every agent's findings into a single review so one line never gets one
    comment per agent. Returns 1 if posting failed, 0 otherwise.

    `quota_exhausted` becomes a summary note on the review so a run degraded by
    provider quota/rate-limit exhaustion is visible on the PR itself, not just in the
    Actions log — even when there happen to be no inline comments to attach it to.
    """
    summary = ""
    if quota_exhausted:
        summary = (
            f"⚠️ {quota_exhausted} review agent(s) could not run this pass: every {PROVIDER.label} fallback model "
            "kept failing transiently (rate limit, quota, timeout, or an unusable response). This review may be "
            f"incomplete for this commit — rerun once it recovers, or check billing/quota for the configured "
            f"`{PROVIDER.key_env}`."
        )

    if not findings and not summary:
        print("\n  ✅ No issues found.")
        return 0

    comments = merge_duplicate_lines(findings) if findings else []
    merged_away = len(findings) - len(comments)
    suffix = f" ({merged_away} merged onto shared lines)" if merged_away else ""
    print(f"\n  Posting {len(comments)} inline comment(s) from {len(findings)} finding(s){suffix}…")
    try:
        gh_post_review(REPO, PR_NUMBER, GITHUB_TOKEN, comments, summary)
    except Exception as exc:
        print(f"  ⚠️  Failed to post review: {exc}", file=sys.stderr)
        return 1
    return 0


def post_summary_comment(findings: list[Finding]) -> None:
    """Post the run's findings as one ready-to-paste prompt for an AI coding agent.

    Best-effort: the inline review is the product and this comment is a convenience on
    top of it, so a failure here warns and moves on rather than failing the check.
    """
    if not findings:
        return
    print(f"\n  Posting fix-it prompt summarising {len(findings)} finding(s)…")
    try:
        gh_post_issue_comment(REPO, PR_NUMBER, GITHUB_TOKEN, build_fix_prompt(findings, REPO, PR_NUMBER))
    except Exception as exc:
        print(f"  ⚠️  Failed to post the summary comment: {exc}", file=sys.stderr)


def query_agent(slug: str, agent_display: str, ctx: ReviewContext):
    """Load the agent's system prompt and query the model with it. Raises OSError if the
    prompt file is missing, or whatever exception `generate_review()` raises on failure."""
    system_prompt = load_system_prompt(slug)
    result = generate_review(system_prompt, ctx.user_msg, PROVIDER, agent_name=agent_display)
    print(f"    Got {len(result.reviews)} review(s)")
    return result


def anchor_findings(result, ctx: ReviewContext) -> list[Finding]:
    """Match each raw finding's lineContent to an added line in the diff, dropping
    findings that don't anchor to any line."""
    anchored = map_comments_to_lines(ctx.diff_files, result)
    unmatched = len(result.reviews) - len(anchored)
    if unmatched:
        print(f"    ⚠️  Discarded {unmatched} finding(s): lineContent matched no added line in the diff.")
    return anchored


def filter_findings(anchored: list[Finding]) -> list[Finding]:
    """Apply the severity floor and per-agent noise budget."""
    kept = apply_noise_budget(filter_by_min_severity(anchored, MIN_SEVERITY), MAX_COMMENTS_PER_AGENT)
    dropped = len(anchored) - len(kept)
    if dropped:
        print(f"    Dropped {dropped} finding(s) below '{MIN_SEVERITY}' or over the noise budget.")
    return kept


def dedupe_against_posted(
    kept: list[Finding], comment_index: ExistingComments, label: str, agent_display: str
) -> list[Finding]:
    """Fingerprint each finding and drop the ones already posted in a previous run."""
    for comment in kept:
        comment["fingerprint"] = compute_fingerprint(comment["path"], comment["anchor"], label)
    fresh = drop_already_posted(kept, comment_index)
    repeated = len(kept) - len(fresh)
    if repeated:
        print(f"    Skipped {repeated} finding(s) already posted in a previous run.")
    if not fresh:
        print(f"    ✅ No new issues reported by {agent_display} agent.")
    return fresh


def format_findings(fresh: list[Finding], label: str) -> list[Finding]:
    """Render each finding's comment body in place, and record which agent filed it.

    `agent` is kept as a field of its own (not only inside the rendered `body`) so the
    summary comment can label findings without parsing the header back apart.
    """
    for comment in fresh:
        comment["agent"] = label
        comment["body"] = format_comment_body(
            comment["severity"], comment["rule_id"], comment["review_comment"], label
        )
    return fresh


def format_comment_body(severity: str, rule_id: str, review_comment: str, agent_label: str) -> str:
    emoji = SEVERITY_EMOJI.get(severity, "💡")
    rule = f"{rule_id}{FINDING_LABEL_SEPARATOR}" if rule_id and rule_id != "BEYOND" else ""
    safe_comment = escape_html_comments(review_comment)
    return f"{emoji} **[{agent_label}{FINDING_LABEL_SEPARATOR}{rule}{severity}]** {safe_comment}"


@lru_cache(maxsize=None)
def load_system_prompt(slug: str) -> str:
    """Agent-specific rules followed by the shared contract, which stays last so the
    output format is the most recent instruction the model sees."""
    agent_prompt = (PROMPTS_DIR / f"{slug}.md").read_text()
    common_prompt = (PROMPTS_DIR / COMMON_PROMPT_FILE).read_text()
    return f"{agent_prompt}\n\n{common_prompt}"


if __name__ == "__main__":
    main()
