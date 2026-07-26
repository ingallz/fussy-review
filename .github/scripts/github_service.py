import json
import ssl
import sys
import time
import urllib.request
import urllib.error

HTTP_TIMEOUT_SECONDS = 120
GET_MAX_RETRIES = 3
RETRY_BACKOFF_BASE_SECONDS = 2.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

try:
    import certifi
    _ssl_context = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _ssl_context = None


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
    return _gh_request(url, headers={
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github.v3.diff",
        "X-GitHub-Api-Version": "2022-11-28",
    }, max_retries=GET_MAX_RETRIES).decode()


def gh_post_review(repo: str, pr_number: str, github_token: str, comments: list[dict]) -> None:
    """Post inline review comments using the Pull Request Review API."""
    if not comments:
        print("  No comments to post.")
        return
    url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews"
    body = {
        "body": "",
        "event": "COMMENT",
        "comments": comments,
    }
    _gh_request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    print(f"  Posted review with {len(comments)} inline comment(s).")


def gh_post_issue_comment(repo: str, pr_number: str, github_token: str, body: str) -> None:
    """Post a regular issue comment."""
    url = f"https://api.github.com/repos/{repo}/issues/{pr_number}/comments"
    _gh_request(url, data=json.dumps({"body": body}).encode(), method="POST", headers={
        "Authorization": f"Bearer {github_token}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "X-GitHub-Api-Version": "2022-11-28",
    })

