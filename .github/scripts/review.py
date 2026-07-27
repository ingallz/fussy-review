#!/usr/bin/env python3
"""
Multi-agent PR code review entrypoint.
Reviews Readability, Correctness, Maintainability, Performance, and Reliability,
and posts inline comments on specific code lines.
"""

import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from config import (
    PR_NUMBER, REPO, GITHUB_TOKEN, MAX_DIFF_CHARS, AGENTS, PROMPTS_DIR,
    MAX_CONCURRENT_AGENTS, MAX_COMMENTS_PER_AGENT, MIN_SEVERITY,
    COMMON_PROMPT_FILE, SEVERITY_EMOJI,
)
from github_service import gh_get_diff, gh_post_review
from diff_parser import parse_diff, map_comments_to_positions, split_diff_into_chunks
from comment_filters import filter_by_min_severity, apply_noise_budget, merge_duplicate_positions
from ai_service import gemini
from scope_resolver import get_enclosing_scopes


@dataclass
class ReviewContext:
    chunk_idx: int
    num_chunks: int
    total_agents: int
    diff_files: list
    user_msg: str


@lru_cache(maxsize=None)
def load_system_prompt(slug: str) -> str:
    """Agent-specific rules followed by the shared contract, which stays last so the
    output format is the most recent instruction the model sees."""
    agent_prompt = (PROMPTS_DIR / f"{slug}.md").read_text()
    common_prompt = (PROMPTS_DIR / COMMON_PROMPT_FILE).read_text()
    return f"{agent_prompt}\n\n{common_prompt}"


def format_comment_body(severity: str, rule_id: str, review_comment: str, agent_label: str) -> str:
    emoji = SEVERITY_EMOJI.get(severity, "💡")
    rule = f"{rule_id} · " if rule_id and rule_id != "BEYOND" else ""
    return f"{emoji} **[{agent_label} · {rule}{severity}]** {review_comment}"


def run_agent(i, slug, label, ctx: ReviewContext) -> list[dict] | None:
    """Run one agent over the chunk and return its findings, or None if the run failed."""
    agent_display = f"{label} (Part {ctx.chunk_idx}/{ctx.num_chunks})" if ctx.num_chunks > 1 else label

    print(f"\n  --------------------------------------------------")
    print(f"  🤖 [Rule {i+1}/{ctx.total_agents}] Running agent: {agent_display}")
    print(f"  --------------------------------------------------")
    try:
        system_prompt = load_system_prompt(slug)
    except OSError as exc:
        print(f"    ⚠️  [Rule {i+1}/{ctx.total_agents}] Failed to read prompt for '{slug}': {exc}", file=sys.stderr)
        return None
    try:
        result = gemini(system_prompt, ctx.user_msg, agent_name=agent_display)
        print(f"    Got {len(result.reviews)} review(s)")
    except Exception as exc:
        print(f"    ⚠️  [Rule {i+1}/{ctx.total_agents}] {agent_display} agent failed: {exc}", file=sys.stderr)
        return None

    anchored = map_comments_to_positions(ctx.diff_files, result)
    kept = apply_noise_budget(filter_by_min_severity(anchored, MIN_SEVERITY), MAX_COMMENTS_PER_AGENT)
    dropped = len(anchored) - len(kept)
    if dropped:
        print(f"    Dropped {dropped} finding(s) below '{MIN_SEVERITY}' or over the noise budget.")
    if not kept:
        print(f"    ✅ No issues reported by {agent_display} agent.")

    for comment in kept:
        comment["body"] = format_comment_body(
            comment["severity"], comment["rule_id"], comment["review_comment"], label
        )
    return kept


def validate_required_env():
    missing = [name for name, value in (
        ("PR_NUMBER", PR_NUMBER), ("GITHUB_REPOSITORY", REPO), ("GITHUB_TOKEN", GITHUB_TOKEN)
    ) if not value]
    if missing:
        print(f"❌ Missing required environment variable(s): {', '.join(missing)}", file=sys.stderr)
        sys.exit(1)


def get_scope_context(diff_files):
    scope_info = []
    for diff_file in diff_files:
        lines = diff_file.get_modified_line_numbers()
        if lines:
            scopes = get_enclosing_scopes(diff_file.path, lines)
            if scopes:
                scope_info.append(f"- `{diff_file.path}`: {', '.join(scopes)}")

    if not scope_info:
        return ""
    print(f"  Extracted AST scope context for {len(scope_info)} file(s).")
    return "Enclosing Code Scopes modified:\n" + "\n".join(scope_info) + "\n\n"


def process_chunk(chunk, chunk_idx, num_chunks, total_agents) -> int:
    if num_chunks > 1:
        print(f"\n==================================================")
        print(f"📦 [Chunk {chunk_idx}/{num_chunks}] Size: {len(chunk):,} chars")
        print(f"==================================================")

    diff_files = parse_diff(chunk)
    print(f"Parsed {len(diff_files)} file(s) in chunk {chunk_idx}")

    scope_context = get_scope_context(diff_files)
    user_msg = f"{scope_context}Review the following code diff:\n\n```diff\n{chunk}\n```"
    ctx = ReviewContext(chunk_idx, num_chunks, total_agents, diff_files, user_msg)

    failures = 0
    findings = []
    with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_AGENTS) as executor:
        futures = [
            executor.submit(run_agent, i, slug, label, ctx)
            for i, (slug, label) in enumerate(AGENTS)
        ]
        for future in futures:
            try:
                result = future.result()
                if result is None:
                    failures += 1
                else:
                    findings.extend(result)
            except Exception as exc:
                print(f"    ⚠️  Agent worker raised an unhandled exception: {exc}", file=sys.stderr)
                failures += 1

    failures += post_findings(findings)
    return failures


def post_findings(findings: list[dict]) -> int:
    """Merge every agent's findings into a single review so one line never gets one
    comment per agent. Returns 1 if posting failed, 0 otherwise."""
    if not findings:
        print("\n  ✅ No issues found in this chunk.")
        return 0

    comments = merge_duplicate_positions(findings)
    merged_away = len(findings) - len(comments)
    suffix = f" ({merged_away} merged onto shared lines)" if merged_away else ""
    print(f"\n  Posting {len(comments)} inline comment(s) from {len(findings)} finding(s){suffix}…")
    try:
        gh_post_review(REPO, PR_NUMBER, GITHUB_TOKEN, comments)
    except Exception as exc:
        print(f"  ⚠️  Failed to post review: {exc}", file=sys.stderr)
        return 1
    return 0


def main():
    validate_required_env()

    print(f"Fetching diff for PR #{PR_NUMBER} in {REPO}…")
    diff = gh_get_diff(REPO, PR_NUMBER, GITHUB_TOKEN)
    diff_len = len(diff)

    chunks = split_diff_into_chunks(diff, MAX_DIFF_CHARS)
    num_chunks = len(chunks)

    if num_chunks > 1:
        print(f"⚠️ Diff size ({diff_len:,} chars) exceeds chunk limit ({MAX_DIFF_CHARS:,} chars). Splitting into {num_chunks} chunks.")
    else:
        print(f"Loaded diff ({diff_len:,} chars)")

    total_agents = len(AGENTS)

    total_failures = 0
    for chunk_idx, chunk in enumerate(chunks, 1):
        total_failures += process_chunk(chunk, chunk_idx, num_chunks, total_agents)

    if total_failures:
        print(f"\n❌ {total_failures} agent run(s) failed. See warnings above.", file=sys.stderr)
        sys.exit(1)

    print("\nDone ✅")


if __name__ == "__main__":
    main()
