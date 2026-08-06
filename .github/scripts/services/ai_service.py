"""Retries, rate limiting and model deranking around a `ModelProvider` call."""

import time
import logging
import threading
import concurrent.futures
from typing import Callable, TypeVar
import tenacity
from pydantic import BaseModel
from config import (
    ATTEMPTS_PER_MODEL, DEFAULT_MODEL, DEFAULT_RPM, MAX_CONCURRENT_AGENTS, MODEL_HIERARCHY,
    REQUEST_TIMEOUT_S, RPM_LIMITS, TRANSIENT_ERROR_KEYWORDS,
)
from schemas import AgentReviewResult
from services.providers import ModelProvider, TransientProviderError

_log = logging.getLogger(__name__)

BACKOFF_BASE_SECONDS = 5.0
BACKOFF_MULTIPLIER = 2
# Ceiling on one backoff sleep. Uncapped doubling reaches 40 minutes by the tenth attempt, so a
# raised ATTEMPTS_PER_MODEL would spend its budget sleeping rather than retrying.
BACKOFF_MAX_SECONDS = 60.0


def backoff_seconds(failures: int) -> float:
    """Seconds to wait after `failures` consecutive failures on the current model."""
    uncapped = BACKOFF_BASE_SECONDS * BACKOFF_MULTIPLIER**failures
    if uncapped > BACKOFF_MAX_SECONDS:
        _log.warning(
            f"Backoff for {failures} failures ({uncapped:.1f}s) exceeds the {BACKOFF_MAX_SECONDS}s "
            "cap; clamping to a constant wait."
        )
    return min(BACKOFF_MAX_SECONDS, uncapped)

def build_model_ladder(start_model: str, hierarchy: list[str]) -> list[str]:
    """The models a run may use, in the order it rotates through them.

    Falling back never moves to a *stronger* model, so a start model inside the hierarchy drops
    the entries above it. One pinned from outside the hierarchy leads it instead, since there is
    nothing to rank it against.
    """
    if start_model in hierarchy:
        return hierarchy[hierarchy.index(start_model):]
    return [start_model, *hierarchy]


# Attempts rotate through the ladder rather than exhausting one model before moving on: when the
# preferred model is rate-limited or wedged, the very next attempt is already on a different one,
# instead of four more doomed tries against the same endpoint. Each model still gets
# ATTEMPTS_PER_MODEL tries — they are just spread across that many passes.
MODEL_LADDER = build_model_ladder(DEFAULT_MODEL, MODEL_HIERARCHY)
LADDER_SIZE = max(1, len(MODEL_LADDER))
ROUNDS = ATTEMPTS_PER_MODEL
MAX_ATTEMPTS = ROUNDS * LADDER_SIZE
DEFAULT_MAX_RETRIES = MAX_ATTEMPTS - 1

# Backoff is paid once per completed pass, not per attempt: moving to the next model is itself the
# response to a failure, so sleeping mid-pass would only delay reaching a model that might work.
_BACKOFF_TOTAL = sum(backoff_seconds(i) for i in range(ROUNDS - 1))

# Safety net for the whole sequence, for the case an SDK timeout never fires. Derived from the
# worst case the retry policy actually permits, so it can only ever cut a genuinely wedged call
# and never a sequence that was still working through the ladder.
OVERALL_TIMEOUT_S = max(600, int(MAX_ATTEMPTS * REQUEST_TIMEOUT_S + _BACKOFF_TOTAL))

# Per-model token bucket. A model's RPM is a budget for the minute, not a minimum gap between
# requests, so a bucket holding a full minute's worth is the honest model of it: agents that fit
# inside the budget all start at once, and only once it is spent does anyone wait.
_rate_tokens: dict[str, float] = {}
_rate_updated: dict[str, float] = {}
_rate_limit_lock = threading.Lock()
# Enforces OVERALL_TIMEOUT_S on the blocking provider call; shared rather than a thread per call.
_timeout_executor = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_AGENTS)

T = TypeVar("T", bound=BaseModel)


def generate_review(
    system_prompt: str,
    user_content: str,
    provider: ModelProvider,
    agent_name: str = "",
    max_retries: int = DEFAULT_MAX_RETRIES,
    response_schema: type[T] = AgentReviewResult,
    on_throttle: Callable[[float, str], None] | None = None,
    on_attempt: Callable[[int, int, str], None] | None = None,
) -> T:
    """Send a request to `provider`, rotating through MODEL_LADDER on transient errors.
    Non-transient errors are raised immediately.

    Each failure moves straight to the next model in the ladder, wrapping round for another pass
    once it is exhausted, until every model has had ATTEMPTS_PER_MODEL turns. Backoff is paid
    between passes rather than between attempts, since switching model is itself the response to
    a failure and sleeping first would only delay reaching one that works.

    `on_throttle(seconds, model)` fires when the request has to wait for the model's rate
    limit. On a low-RPM model that wait dominates a run, and without it an agent doing
    nothing but respecting quota is indistinguishable from one stuck on a slow request.

    `on_attempt(number, total, model)` fires as each request goes out, so a caller can show
    which model is answering and how far through the ladder it is — a finding from the fourth
    model on the ninth try deserves less trust than one from the first on the first.
    """
    prefix = f"[{agent_name}] " if agent_name else ""
    # Local, not module state: every agent run restarts at the head of the ladder.
    attempt_index = 0

    def wait_strategy(retry_state: tenacity.RetryCallState) -> float:
        # `attempt_number` counts completed attempts, so it is also the next attempt's index.
        completed = retry_state.attempt_number
        is_mid_pass = completed % LADDER_SIZE != 0
        if is_mid_pass:
            return 0.0  # still mid-pass: the next model is the retry
        pass_number = completed // LADDER_SIZE - 1
        return backoff_seconds(pass_number)

    def before_sleep(retry_state: tenacity.RetryCallState) -> None:
        completed = retry_state.attempt_number
        failed_model_index = (completed - 1) % LADDER_SIZE
        next_model_index = completed % LADDER_SIZE
        failed_model = MODEL_LADDER[failed_model_index]
        next_model = MODEL_LADDER[next_model_index]
        exc = retry_state.outcome.exception()
        exc_message = str(exc)
        truncated = exc_message if len(exc_message) <= 200 else f"{exc_message[:200]}...(truncated)"
        _log.warning(f"{prefix}Attempt {completed}/{max_retries + 1} failed with model {failed_model}: {truncated}")
        sleep = retry_state.next_action.sleep
        if sleep:
            _log.warning(
                f"{prefix}[PASS_COMPLETE] Pass {completed // LADDER_SIZE} of {ROUNDS} done; every model failed. "
                f"Waiting {sleep:.1f}s, then starting over at {next_model}."
            )
        elif next_model != failed_model:
            _log.warning(
                f"{prefix}[FALLBACK] Falling back from {failed_model} to {next_model} "
                f"after {type(exc).__name__}: {truncated}"
            )

    @tenacity.retry(
        retry=tenacity.retry_if_exception(is_transient_error),
        wait=wait_strategy,
        stop=tenacity.stop_after_attempt(max_retries + 1),
        before_sleep=before_sleep,
        reraise=True,
    )
    def _attempt() -> T:
        nonlocal attempt_index
        model = MODEL_LADDER[attempt_index % LADDER_SIZE]
        attempt_index += 1
        enforce_rate_limit(model, on_throttle)
        # Reported after the rate-limit wait, so a caller that also shows throttling sees the
        # states in the order they actually happen: queued for quota, then sending.
        if on_attempt:
            on_attempt(attempt_index, max_retries + 1, model)
        _log.info(f"{prefix}Sending request using {provider.label} model: {model} (attempt {attempt_index})")
        return provider.generate(model, system_prompt, user_content, response_schema)

    future = _timeout_executor.submit(_attempt)
    try:
        return future.result(timeout=OVERALL_TIMEOUT_S)
    except concurrent.futures.TimeoutError:
        _log.error(f"{prefix}{provider.label} call exceeded overall timeout of {OVERALL_TIMEOUT_S}s; aborting.")
        raise


def is_transient_error(exc: BaseException) -> bool:
    if isinstance(exc, TransientProviderError):
        return True
    msg = str(exc).lower()
    return any(err in msg for err in TRANSIENT_ERROR_KEYWORDS)


def reserve_request_slot(model: str) -> float:
    """Take one request out of `model`'s per-minute budget; return the seconds to wait for it.

    The bucket holds `requests_per_minute` tokens and refills at `requests_per_minute/60` per second, so the first minute's
    worth of requests costs nothing and the rest are paced. Tokens are allowed to go negative:
    that is what reserves a future slot, so concurrent callers queue behind one another instead
    of all computing the same wait and firing together.

    A monotonic clock is used deliberately — a system clock stepping backwards mid-run would
    otherwise hand out a wait of hours.
    """
    requests_per_minute = resolve_rpm(model)
    capacity = float(requests_per_minute)
    refill_per_second = requests_per_minute / 60.0

    with _rate_limit_lock:
        now = time.monotonic()
        last = _rate_updated.get(model, now)
        elapsed = max(0.0, now - last)
        previous_tokens = _rate_tokens.get(model, capacity)
        refilled_tokens = previous_tokens + elapsed * refill_per_second
        tokens = min(capacity, refilled_tokens)
        _rate_updated[model] = now
        remaining_tokens = tokens - 1.0
        _rate_tokens[model] = remaining_tokens
        # A whole token available means the budget covers this request right now.
        if tokens >= 1.0:
            return 0.0
        token_deficit = 1.0 - tokens
        wait_seconds = token_deficit / refill_per_second
        return wait_seconds


def enforce_rate_limit(model: str, on_throttle: Callable[[float, str], None] | None = None):
    """Hold the caller until its reserved slot in the model's per-minute budget."""
    wait = reserve_request_slot(model)
    if wait > 0:
        if on_throttle:
            on_throttle(wait, model)
        _log.info(f"⏳ Rate limiting: waiting {wait:.1f}s before request (model: {model})")
        time.sleep(wait)


def resolve_rpm(model: str) -> int:
    """The model's requests-per-minute budget, falling back for one the catalog doesn't list."""
    requests_per_minute = RPM_LIMITS.get(model, DEFAULT_RPM)
    if requests_per_minute <= 0:
        # DEFAULT_RPM is itself guarded: callers divide by this value, so it must never be <= 0.
        safe_default = DEFAULT_RPM if DEFAULT_RPM > 0 else 1
        _log.warning(f"Invalid RPM limit ({requests_per_minute}) for model {model}; falling back to {safe_default}.")
        return safe_default
    return requests_per_minute


SECONDS_PER_MINUTE = 60.0


def get_rate_limit_delay(model: str) -> float:
    """Steady-state spacing once a model's burst budget is spent."""
    return SECONDS_PER_MINUTE / resolve_rpm(model)


