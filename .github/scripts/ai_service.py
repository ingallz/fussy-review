import os
import time
import logging
import threading
import concurrent.futures
from typing import TypeVar
import google.genai as genai
import google.genai.types as genai_types
import tenacity
from pydantic import BaseModel
from config import GEMINI_API_KEY, MAX_CONCURRENT_AGENTS, MODEL_HIERARCHY, RPM_LIMITS, TRANSIENT_ERROR_KEYWORDS
from schemas import AgentReviewResult

T = TypeVar("T", bound=BaseModel)

_log = logging.getLogger(__name__)

# Start at the top of the hierarchy: deranking only ever moves down it, so a default
# taken from the middle permanently forfeits every stronger model above it.
DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "").strip() or MODEL_HIERARCHY[0]
REQUEST_TIMEOUT_MS = 120_000  # 2 minutes
OVERALL_TIMEOUT_S = 600  # safety net for the whole retry+derank sequence, in case the SDK-level timeout never fires
BACKOFF_BASE_SECONDS = 5.0
BACKOFF_MULTIPLIER = 2
# Transient failures on the primary model are common. Retrying it with backoff before
# downgrading keeps a passing spike from silently moving the whole review onto a
# weaker model, which costs far more in review quality than it saves in latency.
ATTEMPTS_PER_MODEL = 2
_last_request_time: dict[str, float] = {}
_rate_limit_lock = threading.Lock()
# Shared executor for enforcing OVERALL_TIMEOUT_S on the blocking Gemini call;
# reused across calls instead of spinning up a new thread per invocation.
_timeout_executor = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_AGENTS)


def get_rate_limit_delay(model: str) -> float:
    rpm = RPM_LIMITS.get(model, 10)
    if rpm <= 0:
        _log.warning(f"Invalid RPM limit ({rpm}) for model {model}; falling back to 10.")
        rpm = 10
    return 60.0 / rpm


# ponytail: returns next fallback model without mutating persistent model state across agent runs
def get_next_deranked_model(current_model: str) -> str | None:
    if current_model in MODEL_HIERARCHY:
        idx = MODEL_HIERARCHY.index(current_model)
        if idx + 1 < len(MODEL_HIERARCHY):
            return MODEL_HIERARCHY[idx + 1]
    elif MODEL_HIERARCHY:
        return MODEL_HIERARCHY[0]
    return None


def enforce_rate_limit(model: str):
    delay = get_rate_limit_delay(model)
    with _rate_limit_lock:
        now = time.time()
        next_allowed = max(now, _last_request_time.get(model, 0.0) + delay)
        _last_request_time[model] = next_allowed
        wait = next_allowed - now
    if wait > 0:
        _log.info(f"⏳ Rate limiting: waiting {wait:.1f}s before request (model: {model})")
        time.sleep(wait)


_client: genai.Client | None = None
_client_lock = threading.Lock()


def get_client() -> genai.Client:
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = genai.Client(api_key=GEMINI_API_KEY)
    return _client


def is_transient_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(err in msg for err in TRANSIENT_ERROR_KEYWORDS)


def gemini(
    system_prompt: str,
    user_content: str,
    agent_name: str = "",
    max_retries: int = 4,
    client: genai.Client | None = None,
    response_schema: type[T] = AgentReviewResult,
) -> T:
    """Send a request to Gemini, retrying with backoff and deranking
    to the next model in MODEL_HIERARCHY on transient/rate-limit/not-found errors.

    Non-transient errors (e.g. invalid request, auth failure) are raised immediately.
    Raises the last exception if max_retries is exhausted without a deranked
    model available.
    """
    prefix = f"[{agent_name}] " if agent_name else ""
    client = client or get_client()
    # ponytail: reset to initial default model for each agent/rule run
    current_model = DEFAULT_MODEL
    attempt_count = 0
    failures_on_current = 0

    def will_derank() -> bool:
        """Whether the next failure should downgrade rather than retry the same model."""
        return (failures_on_current + 1 >= ATTEMPTS_PER_MODEL
                and get_next_deranked_model(current_model) is not None)

    def wait_strategy(retry_state: tenacity.RetryCallState) -> float:
        if will_derank():
            return 0.0
        return BACKOFF_BASE_SECONDS * (BACKOFF_MULTIPLIER ** (retry_state.attempt_number - 1))

    def before_sleep(retry_state: tenacity.RetryCallState) -> None:
        nonlocal current_model, failures_on_current
        exc = retry_state.outcome.exception()
        _log.warning(f"{prefix}Attempt {retry_state.attempt_number} failed with model {current_model}: {str(exc)[:200]}")
        if will_derank():
            next_model = get_next_deranked_model(current_model)
            _log.warning(
                f"{prefix}🔻 Deranking model from {current_model} to {next_model}. "
                f"Findings from here on come from a weaker model."
            )
            current_model = next_model
            failures_on_current = 0
        else:
            failures_on_current += 1
            _log.warning(f"{prefix}Waiting {retry_state.next_action.sleep:.1f}s before retrying {current_model}...")

    @tenacity.retry(
        retry=tenacity.retry_if_exception(is_transient_error),
        wait=wait_strategy,
        stop=tenacity.stop_after_attempt(max_retries + 1),
        before_sleep=before_sleep,
        reraise=True,
    )
    def _attempt() -> T:
        nonlocal attempt_count
        attempt_count += 1
        enforce_rate_limit(current_model)
        _log.info(f"{prefix}Sending request using model: {current_model} (attempt {attempt_count})")
        response = client.models.generate_content(
            model=current_model,
            contents=user_content,
            config=genai_types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                response_schema=response_schema,
                http_options=genai_types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
            ),
        )
        return response_schema.model_validate_json(response.text)

    future = _timeout_executor.submit(_attempt)
    try:
        return future.result(timeout=OVERALL_TIMEOUT_S)
    except concurrent.futures.TimeoutError:
        _log.error(f"{prefix}Gemini call exceeded overall timeout of {OVERALL_TIMEOUT_S}s; aborting.")
        raise
