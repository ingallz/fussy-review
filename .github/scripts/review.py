#!/usr/bin/env python3
"""GitHub entrypoint: review a pull request's diff and post inline comments on its lines.

The reviewing itself lives in `review_engine`; this module only supplies the diff, the
comments already posted, and the place the findings go. See `local_review.py` for the
same engine driven from an IDE against the local working tree.
"""

import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from config import DEFAULT_MODEL, GITHUB_TOKEN, POST_FIX_PROMPT, PR_NUMBER, REPO
from diff_processing.comment_filters import index_existing_comments, merge_duplicate_lines
from diff_processing.diff_parser import Finding
from reporting import ConsoleReporter, ReviewReporter, build_fix_prompt
from review_engine import review_diff
from services.github_service import (
    gh_get_diff, gh_list_review_comments, gh_post_issue_comment, gh_post_review,
)
from services.providers import get_provider

PROVIDER = get_provider()


def validate_required_env():
    missing = [name for name, value in (
        ("PR_NUMBER", PR_NUMBER), ("GITHUB_REPOSITORY", REPO), ("GITHUB_TOKEN", GITHUB_TOKEN),
        (PROVIDER.key_env, PROVIDER.api_key),
    ) if not value]
    if missing:
        print(f"❌ Missing required environment variable(s): {', '.join(missing)}", file=sys.stderr)
        sys.exit(1)


def fetch_diff_and_comments() -> tuple[str, list[dict]]:
    """Both GitHub reads at once: neither depends on the other, and the diff is the slow one."""
    with ThreadPoolExecutor() as executor:
        diff_future = executor.submit(gh_get_diff, REPO, PR_NUMBER, GITHUB_TOKEN)
        comments_future = executor.submit(gh_list_review_comments, REPO, PR_NUMBER, GITHUB_TOKEN)
        diff = diff_future.result()
        try:
            existing_comments = comments_future.result()
        except Exception as exc:
            print(f"⚠️  Failed to fetch existing review comments, proceeding without dedup: {exc}", file=sys.stderr)
            existing_comments = []
    return diff, existing_comments


def post_findings(findings: list[Finding], quota_exhausted: int = 0) -> int:
    """Merge every agent's findings into a single review. Returns 1 if posting failed.

    `quota_exhausted` becomes a summary note so a degraded run is visible on the PR
    itself, not just in the Actions log.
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


def post_summary_comment(
    findings: list[Finding],
    scope_label: str,
    post_comment_fn: Callable[[str, str, str, str], None] = gh_post_issue_comment,
) -> None:
    """Post the run's findings as one ready-to-paste prompt for an AI coding agent.

    Best-effort: a convenience on top of the inline review, so a failure only warns.
    `post_comment_fn` defaults to the real GitHub call but can be swapped in tests.
    """
    if not findings:
        return
    print(f"\n  Posting fix-it prompt summarising {len(findings)} finding(s)…")
    try:
        post_comment_fn(REPO, PR_NUMBER, GITHUB_TOKEN, build_fix_prompt(findings, scope_label))
    except Exception as exc:
        print(f"  ⚠️  Failed to post the summary comment: {exc}", file=sys.stderr)


def run_review(reporter: ReviewReporter, post_fix_prompt: bool = POST_FIX_PROMPT) -> int:
    """Fetch the diff, run the review, post the results, and return the process exit code."""
    print(f"Fetching diff and existing review comments for PR #{PR_NUMBER} in {REPO}…")
    diff, existing_comments = fetch_diff_and_comments()
    comment_index = index_existing_comments(existing_comments)
    print(
        f"Found {len(existing_comments)} existing review comment(s) "
        f"({len(comment_index.fingerprints)} fingerprinted) from previous runs."
    )

    result = review_diff(
        diff, PROVIDER, reporter=reporter, comment_index=comment_index, starting_model=DEFAULT_MODEL,
    )

    failures = result.failures + post_findings(result.findings, result.quota_exhausted)

    if post_fix_prompt:
        scope_label = f"the repository `{REPO}` (pull request #{PR_NUMBER})"
        post_summary_comment(result.findings, scope_label)

    if failures:
        print(f"\n❌ {failures} agent run(s) failed. See warnings above.", file=sys.stderr)
        return 1

    if result.quota_exhausted:
        print(
            f"\n⚠️  {result.quota_exhausted} agent run(s) skipped: {PROVIDER.label} retries exhausted. "
            "Not failing the check — this is an external quota issue, not a defect in this PR. "
            "See the summary note posted on the PR.",
            file=sys.stderr,
        )

    print("\nDone ✅")
    return 0


def main():
    # Without this the modules' warnings are discarded and the CI log shows no reason for silence.
    logging.basicConfig(level=logging.INFO, format="    %(levelname)s %(message)s", stream=sys.stderr)
    validate_required_env()
    sys.exit(run_review(ConsoleReporter()))


if __name__ == "__main__":
    main()
