import json

from config import GITHUB_API_BASE
from services.http_client import gh_headers, gh_request


def gh_post_issue_comment(repo: str, pr_number: str, github_token: str, body: str) -> None:
    """Post a standalone comment on the PR conversation.

    The `issues` endpoint (a pull request is an issue) rather than `pulls/.../reviews`:
    this comment belongs to no line of the diff, so it has to land in the Conversation
    tab where it stays readable and copyable regardless of which files are expanded.
    """
    url = f"{GITHUB_API_BASE}/repos/{repo}/issues/{pr_number}/comments"
    gh_request(
        url,
        data=json.dumps({"body": body}).encode(),
        method="POST",
        headers=gh_headers("application/vnd.github+json", github_token, content_type="application/json"),
    )
    print(f"  Posted summary comment ({len(body):,} chars).")
