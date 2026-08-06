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
# GitHub's secondary rate limit returns 403, not 429, and blocks *before* creating anything —
# safe to retry even for POSTs that otherwise opt out of retries via max_retries=0.
RATE_LIMIT_MAX_RETRIES = 3
RATE_LIMIT_DEFAULT_WAIT_SECONDS = 60.0

try:
    import certifi
    _ssl_context = ssl.create_default_context(cafile=certifi.where())
except Exception:
    _ssl_context = None


def gh_headers(accept: str, github_token: str, *, content_type: str = None) -> dict:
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

    `max_retries=0` is explicit, not inherited: these POSTs aren't idempotent, so a
    retry could duplicate the side effect.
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

    Callers opt into backoff retries via `max_retries`, since they're only safe for
    idempotent requests. `urllib.error.HTTPError`/`URLError` are raised unwrapped once
    retries are exhausted or the failure isn't retryable.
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
            body = exc.read().decode(errors="replace") if exc.fp else ""
            is_rate_limited = exc.code == 403 and (
                "rate limit" in body.lower() or exc.headers.get("Retry-After")
            )
            if is_rate_limited and attempt < RATE_LIMIT_MAX_RETRIES:
                retry_after = exc.headers.get("Retry-After")
                # No explicit Retry-After from GitHub: back off exponentially, since a fixed
                # wait already proved too short once for a heavy request (e.g. a multi-comment review).
                wait = float(retry_after) if retry_after else RATE_LIMIT_DEFAULT_WAIT_SECONDS * (2 ** attempt)
                _log.warning(
                    f"{method} {url} hit a secondary rate limit, retrying in {wait:.0f}s... "
                    f"(attempt {attempt + 1}/{RATE_LIMIT_MAX_RETRIES})"
                )
                time.sleep(wait)
                attempt += 1
                continue
            if attempt < max_retries and exc.code in RETRYABLE_STATUS_CODES:
                wait = RETRY_BACKOFF_BASE_SECONDS * (2 ** attempt)
                _log.warning(
                    f"{method} {url} returned {exc.code}, retrying in {wait:.1f}s... "
                    f"(attempt {attempt + 1}/{max_retries})"
                )
                time.sleep(wait)
                attempt += 1
                continue
            _log.error(
                f"{method} {url} failed permanently with status {exc.code} after {attempt + 1} attempt(s). "
                f"Response: {body[:500]}"
            )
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
