import json
import logging
import ssl
import time
import urllib.request
import urllib.error

_log = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 120
RETRY_BACKOFF_BASE_SECONDS = 2.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
GITHUB_API_VERSION = "2022-11-28"

try:
    import certifi
    _ssl_context = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _ssl_context = None


def gh_headers(accept: str, github_token: str, *, content_type: str = None) -> dict:
    """Build the standard GitHub API request headers shared across endpoints."""
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Accept": accept,
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def gh_post_json(url: str, body: dict, github_token: str, *, timeout: int = HTTP_TIMEOUT_SECONDS) -> None:
    """POST a JSON `body` to a GitHub API `url` with the standard auth/content headers.

    Shared by every endpoint that posts a JSON payload (reviews, issue comments) so
    they can't drift apart on headers or encoding; each caller still builds its own
    `body` shape and logs its own success message.

    Always non-retrying (`max_retries=0`), explicitly, not by accident of
    `gh_request`'s default: every caller here POSTs a non-idempotent request, so
    retrying could duplicate the side effect.
    """
    gh_request(
        url,
        data=json.dumps(body).encode(),
        method="POST",
        headers=gh_headers("application/vnd.github+json", github_token, content_type="application/json"),
        max_retries=0,
        timeout=timeout,
    )


def gh_request(url: str, *, data: bytes = None, method: str = "GET", headers: dict, max_retries: int = 0, timeout: int = HTTP_TIMEOUT_SECONDS) -> bytes:
    """Build and send a GitHub API request, returning the raw response body.

    Retries (with exponential backoff) are only safe for idempotent requests, so
    callers must opt in via max_retries — GET requests default their own retries
    in the wrapper functions below, POSTs stay non-retrying to avoid duplicate side effects.

    `timeout` defaults to `HTTP_TIMEOUT_SECONDS` but callers for whom a stall is more
    costly (e.g. a best-effort call at the very end of the run) can pass a shorter one.

    `headers` is required and expected to come from `gh_headers`. Raises
    `urllib.error.HTTPError`/`URLError` unwrapped once `max_retries` is exhausted or
    the failure isn't retryable; verifies the peer via `certifi`'s CA bundle when
    that package is importable, falling back to the interpreter's default context
    otherwise.
    """
    kwargs = {"timeout": timeout}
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
                _log.warning(
                    f"{method} {url} returned {exc.code}, retrying in {wait:.1f}s... "
                    f"(attempt {attempt + 1}/{max_retries})"
                )
                time.sleep(wait)
                attempt += 1
                continue
            _log.error(f"{method} {url} failed permanently with status {exc.code} after {attempt + 1} attempt(s).")
            raise
        except urllib.error.URLError as exc:
            if attempt < max_retries:
                wait = RETRY_BACKOFF_BASE_SECONDS * (2 ** attempt)
                _log.warning(
                    f"{method} {url} failed ({exc.reason}), retrying in {wait:.1f}s... "
                    f"(attempt {attempt + 1}/{max_retries})"
                )
                time.sleep(wait)
                attempt += 1
                continue
            _log.error(f"{method} {url} failed permanently ({exc.reason}) after {attempt + 1} attempt(s).")
            raise
