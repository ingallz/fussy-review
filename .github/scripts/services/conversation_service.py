import logging

from config import GITHUB_API_BASE
from services.github_service import _validate_repo_and_pr
from services.http_client import gh_post_json

_log = logging.getLogger(__name__)

# Posted after every other step has finished, so a stall here shouldn't be able to
# wedge the run for the full HTTP_TIMEOUT_SECONDS — `post_summary_comment` treats this
# call as best-effort and moves on regardless.
_ISSUE_COMMENT_TIMEOUT_SECONDS = 30


def gh_post_issue_comment(repo: str, pr_number: str, github_token: str, body: str) -> None:
    """Post a standalone comment on the PR conversation.

    The `issues` endpoint (a pull request is an issue) rather than `pulls/.../reviews`:
    this comment belongs to no line of the diff, so it has to land in the Conversation
    tab where it stays readable and copyable regardless of which files are expanded.
    """
    _validate_repo_and_pr(repo, pr_number)
    url = f"{GITHUB_API_BASE}/repos/{repo}/issues/{pr_number}/comments"
    try:
        gh_post_json(url, {"body": body}, github_token, timeout=_ISSUE_COMMENT_TIMEOUT_SECONDS)
    except Exception:
        _log.error(f"Failed to post summary comment to {url}.")
        raise
    _log.info(f"Posted summary comment ({len(body):,} chars).")
