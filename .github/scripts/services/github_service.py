import json
import ssl
import sys
import time
import urllib.request
import urllib.error

from diff_processing.diff_parser import ReviewComment

HTTP_TIMEOUT_SECONDS = 120
GET_MAX_RETRIES = 3
RETRY_BACKOFF_BASE_SECONDS = 2.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
GITHUB_API_PAGE_SIZE = 100
GITHUB_API_VERSION = "2022-11-28"

try:
    import certifi
    _ssl_context = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _ssl_context = None


def _gh_headers(accept: str, github_token: str, *, content_type: str = None) -> dict:
    """Build the standard GitHub API request headers shared across endpoints."""
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": accept,
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _gh_request(url: str, *, data: bytes = None, method: str = "GET", headers: dict, max_retries: int = 0) -> bytes:
    """Build and send a GitHub API request, returning the raw response body.

    Retries (with exponential backoff) are only safe for idempotent requests, so
    callers must opt in via max_retries — GET requests default their own retries
    in the wrapper functions below, POSTs stay non-retrying to avoid duplicate side effects.
    """
    kwargs = {"timeout": HTTP_TIMEOUT_SECONDS}
    if _ssl_context:
        kwargs["context"] = _ssl_context

    attempt = 0
    while True:
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, **kwargs) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if attempt < max_retries and exc.code in RETRYABLE_STATUS_CODES:
                wait = RETRY_BACKOFF_BASE_SECONDS * (2 ** attempt)
                print(f"  ⚠️  GitHub API returned {exc.code}, retrying in {wait:.1f}s... (attempt {attempt + 1}/{max_retries})", file=sys.stderr)
                time.sleep(wait)
                attempt += 1
                continue
            raise
        except urllib.error.URLError as exc:
            if attempt < max_retries:
                wait = RETRY_BACKOFF_BASE_SECONDS * (2 ** attempt)
                print(f"  ⚠️  GitHub API request failed ({exc.reason}), retrying in {wait:.1f}s... (attempt {attempt + 1}/{max_retries})", file=sys.stderr)
                time.sleep(wait)
                attempt += 1
                continue
            raise


def gh_get_diff(repo: str, pr_number: str, github_token: str) -> str:
    """Fetch PR diff from GitHub REST API."""
    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}"
    return _gh_request(
        url,
        headers=_gh_headers("application/vnd.github.v3.diff", github_token),
        max_retries=GET_MAX_RETRIES,
    ).decode()


def gh_list_review_comments(repo: str, pr_number: str, github_token: str) -> list[dict]:
    """Fetch every existing inline review comment on the PR, across all prior runs.

    Paginated at 100/page since a long-lived PR can accumulate comments past the
    API's default page size; GET requests are safe to retry on transient failures.
    """
    comments = []
    page = 1
    while True:
        url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}/comments?per_page={GITHUB_API_PAGE_SIZE}&page={page}"
        page_comments = json.loads(_gh_request(
            url,
            headers=_gh_headers("application/vnd.github+json", github_token),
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
    comments = comments or []
    if not comments and not summary:
        print("  No comments to post.")
        return
    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews"
    body = {
        "body": summary,
        "event": "COMMENT",
        "comments": comments,
    }
    _gh_request(
        url,
        data=json.dumps(body).encode(),
        method="POST",
        headers=_gh_headers("application/vnd.github+json", github_token, content_type="application/json"),
    )
    summary_suffix = " (+ summary note)" if summary else ""
    print(f"  Posted review with {len(comments)} inline comment(s).{summary_suffix}")


def gh_post_issue_comment(repo: str, pr_number: str, github_token: str, body: str) -> None:
    """Post a standalone comment on the PR conversation.

    The `issues` endpoint (a pull request is an issue) rather than `pulls/.../reviews`:
    this comment belongs to no line of the diff, so it has to land in the Conversation
    tab where it stays readable and copyable regardless of which files are expanded.
    """
    url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments"
    _gh_request(
        url,
        data=json.dumps({"body": body}).encode(),
        method="POST",
        headers=_gh_headers("application/vnd.github+json", github_token, content_type="application/json"),
    )
    print(f"  Posted summary comment ({len(body):,} chars).")

