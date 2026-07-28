import json
import re

from config import GITHUB_API_BASE
from diff_processing.diff_parser import ReviewComment
from services.http_client import gh_headers, gh_request

GET_MAX_RETRIES = 3
GITHUB_API_PAGE_SIZE = 100

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _validate_repo_and_pr(repo: str, pr_number: str) -> None:
    """Reject a malformed repo/pr_number before it's interpolated into a GitHub API
    URL, where it could otherwise inject extra path segments or query parameters."""
    if not _REPO_RE.match(repo or ""):
        raise ValueError(f"Invalid repo {repo!r}; expected 'owner/name'.")
    if not str(pr_number).isdigit():
        raise ValueError(f"Invalid pr_number {pr_number!r}; expected a positive integer.")


def gh_get_diff(repo: str, pr_number: str, github_token: str) -> str:
    """Fetch PR diff from GitHub REST API."""
    _validate_repo_and_pr(repo, pr_number)
    url = f"{GITHUB_API_BASE}/repos/{repo}/pulls/{pr_number}"
    return gh_request(
        url,
        headers=gh_headers("application/vnd.github.v3.diff", github_token),
        max_retries=GET_MAX_RETRIES,
    ).decode()


def gh_list_review_comments(repo: str, pr_number: str, github_token: str) -> list[dict]:
    """Fetch every existing inline review comment on the PR, across all prior runs.

    Paginated at 100/page since a long-lived PR can accumulate comments past the
    API's default page size; GET requests are safe to retry on transient failures.
    """
    _validate_repo_and_pr(repo, pr_number)
    comments = []
    page = 1
    while True:
        url = f"{GITHUB_API_BASE}/repos/{repo}/pulls/{pr_number}/comments?per_page={GITHUB_API_PAGE_SIZE}&page={page}"
        page_comments = json.loads(gh_request(
            url,
            headers=gh_headers("application/vnd.github+json", github_token),
            max_retries=GET_MAX_RETRIES,
        ).decode())
        if not isinstance(page_comments, list):
            raise RuntimeError(f"Unexpected GitHub API response while listing review comments: {page_comments}")
        if not page_comments:
            break
        comments.extend(page_comments)
        if len(page_comments) < GITHUB_API_PAGE_SIZE:
            break
        page += 1
    return comments


def gh_post_review(repo: str, pr_number: str, github_token: str, comments: list[ReviewComment], summary: str = "") -> None:
    """Post inline review comments using the Pull Request Review API.

    `summary` becomes the review's top-level body — used on its own (with no inline
    comments) to surface a note GitHub's COMMENT event requires a non-empty body for
    when there's nothing else to attach it to, e.g. a run where every finding was
    already posted but some agents still failed.
    """
    _validate_repo_and_pr(repo, pr_number)
    comments = comments or []
    if not comments and not summary:
        print("  No comments to post.")
        return
    url = f"{GITHUB_API_BASE}/repos/{repo}/pulls/{pr_number}/reviews"
    body = {
        "body": summary,
        "event": "COMMENT",
        "comments": comments,
    }
    gh_request(
        url,
        data=json.dumps(body).encode(),
        method="POST",
        headers=gh_headers("application/vnd.github+json", github_token, content_type="application/json"),
    )
    summary_suffix = " (+ summary note)" if summary else ""
    print(f"  Posted review with {len(comments)} inline comment(s).{summary_suffix}")
