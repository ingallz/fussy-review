import json
import logging
import re
import time

from config import GITHUB_API_BASE
from diff_processing.diff_parser import ReviewComment
from services.http_client import gh_headers, gh_post_json, gh_request

_log = logging.getLogger(__name__)

GET_MAX_RETRIES = 3
GITHUB_API_PAGE_SIZE = 100
# GitHub's secondary rate limit can trigger on the number of sub-resources one request
# creates, not just how often you call it — a single review with 80+ comments reliably
# tripped it even after backoff, so large reviews go out in smaller batches with a pause
# between them instead of one giant request.
REVIEW_BATCH_SIZE = 15
REVIEW_BATCH_DELAY_SECONDS = 20
# Shorter than HTTP_TIMEOUT_SECONDS: this is the last, best-effort step of the run, so a
# stall here shouldn't wedge it.
_ISSUE_COMMENT_TIMEOUT_SECONDS = 30

# GitHub username/org rules: alphanumeric or single hyphens, never leading/trailing.
_OWNER_RE = re.compile(r"^(?!-)(?!.*--)[A-Za-z0-9-]{1,39}(?<!-)$")
# GitHub repo name rules, excluding bare `.`/`..` and the `.git`/`.lock` suffixes git treats specially.
_REPO_NAME_RE = re.compile(r"^(?!\.\.?$)(?!.*\.git$)(?!.*\.lock$)[A-Za-z0-9._-]{1,100}$")
_PR_NUMBER_RE = re.compile(r"^[1-9][0-9]*$")


def _validate_repo_and_pr(repo: str, pr_number: str) -> None:
    """Reject a malformed repo/pr_number before it's interpolated into a GitHub API
    URL, where it could otherwise inject extra path segments or query parameters."""
    has_slash = isinstance(repo, str) and "/" in repo
    owner, _, name = repo.partition("/") if has_slash else ("", "", "")
    owner_valid = has_slash and bool(_OWNER_RE.match(owner))
    name_valid = has_slash and bool(_REPO_NAME_RE.match(name))
    if not (owner_valid and name_valid):
        raise ValueError(f"Invalid repo {repo!r}; expected 'owner/name'.")
    if not isinstance(pr_number, (str, int)) or not _PR_NUMBER_RE.match(str(pr_number)):
        raise ValueError(f"Invalid pr_number {pr_number!r}; expected a positive integer.")


def _repo_url(kind: str, repo: str, pr_number: str, suffix: str = "") -> str:
    """Build a `{GITHUB_API_BASE}/repos/{repo}/{kind}/{pr_number}{suffix}` URL."""
    return f"{GITHUB_API_BASE}/repos/{repo}/{kind}/{pr_number}{suffix}"


def gh_get_diff(repo: str, pr_number: str, github_token: str) -> str:
    _validate_repo_and_pr(repo, pr_number)
    url = _repo_url("pulls", repo, pr_number)
    return gh_request(
        url,
        headers=gh_headers("application/vnd.github.v3.diff", github_token),
        max_retries=GET_MAX_RETRIES,
    ).decode()


def gh_list_review_comments(repo: str, pr_number: str, github_token: str) -> list[dict]:
    """Fetch every existing inline review comment on the PR, across all prior runs.

    Paginated because a long-lived PR accumulates comments past the API's default page size.
    """
    _validate_repo_and_pr(repo, pr_number)
    comments = []
    page = 1
    while True:
        url = _repo_url("pulls", repo, pr_number, f"/comments?per_page={GITHUB_API_PAGE_SIZE}&page={page}")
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

    `summary` becomes the top-level body of the first batch, and can stand alone when there
    are no inline comments to attach a note to (GitHub's COMMENT event needs a non-empty body).

    Comments go out in batches of `REVIEW_BATCH_SIZE`: see the constant's comment for why one
    big review isn't safe to just retry past.
    """
    _validate_repo_and_pr(repo, pr_number)
    comments = comments or []
    if not comments and not summary:
        print("  No comments to post.")
        return
    url = _repo_url("pulls", repo, pr_number, "/reviews")
    batches = [comments[i:i + REVIEW_BATCH_SIZE] for i in range(0, len(comments), REVIEW_BATCH_SIZE)] or [[]]
    posted = 0
    failed_batches = []
    for i, batch in enumerate(batches):
        try:
            gh_post_json(url, {"body": summary if i == 0 else "", "event": "COMMENT", "comments": batch}, github_token)
        except Exception as exc:
            failed_batches.append(i + 1)
            _log.error(
                f"Failed to post review batch {i + 1}/{len(batches)} ({len(batch)} comment(s)): {exc}"
            )
            continue
        posted += len(batch)
        print(f"  Posted review batch {i + 1}/{len(batches)}: {posted}/{len(comments)} inline comment(s) so far.")
        if i < len(batches) - 1:
            time.sleep(REVIEW_BATCH_DELAY_SECONDS)
    if failed_batches:
        raise RuntimeError(
            f"Failed to post {len(failed_batches)}/{len(batches)} review batch(es) (#{failed_batches}); "
            f"{posted}/{len(comments)} inline comment(s) were posted successfully."
        )


def gh_post_issue_comment(repo: str, pr_number: str, github_token: str, body: str) -> None:
    """Post a standalone comment on the PR conversation.

    Uses the `issues` endpoint (a PR is an issue) since this comment belongs to no line
    of the diff and has to land in the Conversation tab.
    """
    _validate_repo_and_pr(repo, pr_number)
    url = _repo_url("issues", repo, pr_number, "/comments")
    try:
        gh_post_json(url, {"body": body}, github_token, timeout=_ISSUE_COMMENT_TIMEOUT_SECONDS)
    except Exception:
        _log.error(f"Failed to post summary comment to {url}.")
        raise
    _log.info(f"Posted summary comment ({len(body):,} chars).")
