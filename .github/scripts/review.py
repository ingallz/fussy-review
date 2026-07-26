#!/usr/bin/env python3
"""
Multi-agent PR code review entrypoint.
Reviews Readability, Correctness, Maintainability, Performance, and Reliability,
and posts inline comments on specific code lines.
"""

import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from config import PR_NUMBER, REPO, GITHUB_TOKEN, MAX_DIFF_CHARS, AGENTS, PROMPTS_DIR, MAX_CONCURRENT_AGENTS, CATEGORY_EMOJI
from github_service import gh_get_diff, gh_post_review
from diff_parser import parse_diff, map_comments_to_positions, split_diff_into_chunks
from ai_service import gemini
from scope_resolver import get_enclosing_scopes


@dataclass
class ReviewContext:
    chunk_idx: int
    num_chunks: int
    total_agents: int
    diff_files: list
    user_msg: str


def format_comment_body(category: str, review_comment: str, agent_label: str) -> str:
    emoji = CATEGORY_EMOJI.get(category, "💡")
    return f"{emoji} **[{agent_label}]** {review_comment}"


def run_agent(i, slug, label, ctx: ReviewContext) -> bool:
    prompt_path = PROMPTS_DIR / f"{slug}.md"
    agent_display = f"{label} (Part {ctx.chunk_idx}/{ctx.num_chunks})" if ctx.num_chunks > 1 else label

    print(f"\n  --------------------------------------------------")
    print(f"  🤖 [Rule {i+1}/{ctx.total_agents}] Running agent: {agent_display}")
    print(f"  --------------------------------------------------")
    try:
        system_prompt = prompt_path.read_text()
    except OSError as exc:
        print(f"    ⚠️  [Rule {i+1}/{ctx.total_agents}] Failed to read prompt {prompt_path}: {exc}", file=sys.stderr)
        return False
    try:
        result = gemini(system_prompt, ctx.user_msg, agent_name=agent_display)
        print(f"    Got {len(result.reviews)} review(s)")
    except Exception as exc:
        print(f"    ⚠️  [Rule {i+1}/{ctx.total_agents}] {agent_display} agent failed: {exc}", file=sys.stderr)
        return False

    comments = [
        {
            "path": comment["path"],
            "position": comment["position"],
            "body": format_comment_body(comment["category"], comment["review_comment"], label),
        }
        for comment in map_comments_to_positions(ctx.diff_files, result)
    ]
    if comments:
        print(f"    Posting {len(comments)} inline comment(s)…")
        try:
            gh_post_review(REPO, PR_NUMBER, GITHUB_TOKEN, comments)
        except Exception as exc:
            print(f"    ⚠️  Failed to post review: {exc}", file=sys.stderr)
            return False
    else:
        print(f"    ✅ No issues found by {agent_display} agent.")
    return True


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
    with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_AGENTS) as executor:
        futures = [
            executor.submit(run_agent, i, slug, label, ctx)
            for i, (slug, label) in enumerate(AGENTS)
        ]
        for future in futures:
            try:
                if not future.result():
                    failures += 1
            except Exception as exc:
                print(f"    ⚠️  Agent worker raised an unhandled exception: {exc}", file=sys.stderr)
                failures += 1
    return failures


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
