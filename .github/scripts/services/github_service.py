import json
import logging
import re

from config import GITHUB_API_BASE
from diff_processing.diff_parser import ReviewComment
from services.http_client import gh_headers, gh_post_json, gh_request

_log = logging.getLogger(__name__)

GET_MAX_RETRIES = 3
GITHUB_API_PAGE_SIZE = 100
# Posted after every other step has finished, so a stall here shouldn't be able to
# wedge the run for the full HTTP_TIMEOUT_SECONDS — `post_summary_comment` treats this
# call as best-effort and moves on regardless.
_ISSUE_COMMENT_TIMEOUT_SECONDS = 30

# GitHub username/org rules: alphanumeric or single hyphens, never leading/trailing.
_OWNER_RE = re.compile(r"^(?!-)(?!.*--)[A-Za-z0-9-]{1,39}(?<!-)$")
# GitHub repo name rules: alphanumeric, `.`, `_`, `-`; never bare `.`/`..` or a
# `.git`/`.lock` suffix, which git treats specially.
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
    """Build a `{GITHUB_API_BASE}/repos/{repo}/{kind}/{pr_number}{suffix}` URL.

    Shared by every endpoint below so they can't drift apart on URL format.
    """
    return f"{GITHUB_API_BASE}/repos/{repo}/{kind}/{pr_number}{suffix}"


def gh_get_diff(repo: str, pr_number: str, github_token: str) -> str:
    """Fetch PR diff from GitHub REST API."""
    _validate_repo_and_pr(repo, pr_number)
    url = _repo_url("pulls", repo, pr_number)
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
    url = _repo_url("pulls", repo, pr_number, "/reviews")
    body = {
        "body": summary,
        "event": "COMMENT",
        "comments": comments,
    }
    gh_post_json(url, body, github_token)
    summary_suffix = " (+ summary note)" if summary else ""
    print(f"  Posted review with {len(comments)} inline comment(s).{summary_suffix}")


def gh_post_issue_comment(repo: str, pr_number: str, github_token: str, body: str) -> None:
    """Post a standalone comment on the PR conversation.

    The `issues` endpoint (a pull request is an issue) rather than `pulls/.../reviews`:
    this comment belongs to no line of the diff, so it has to land in the Conversation
    tab where it stays readable and copyable regardless of which files are expanded.
    """
    _validate_repo_and_pr(repo, pr_number)
    url = _repo_url("issues", repo, pr_number, "/comments")
    try:
        gh_post_json(url, {"body": body}, github_token, timeout=_ISSUE_COMMENT_TIMEOUT_SECONDS)
    except Exception:
        _log.error(f"Failed to post summary comment to {url}.")
        raise
    _log.info(f"Posted summary comment ({len(body):,} chars).")
