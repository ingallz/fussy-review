"""The contract every model backend implements, so `ai_service` can own retries,
rate limiting and deranking without knowing which vendor answers the request."""

import threading
from typing import Generic, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
C = TypeVar("C")


class TransientProviderError(RuntimeError):
    """A response that arrived but is unusable in a way another attempt can fix:
    an empty completion, output truncated at the token cap, or text that contains
    no JSON object. Treated as transient so the run retries and deranks instead of
    failing the whole review on one bad generation."""


class LazyClientProvider(Generic[C]):
    """Thread-safe lazy construction of the vendor SDK client, shared by every backend.

    The API key is a constructor argument rather than being read from `config`
    directly, so a provider can be built with a different key in isolation (e.g. in
    tests) without monkeypatching the config module.
    """

    def __init__(self, api_key: str, client: C | None = None):
        self.api_key = api_key
        self._client = client
        self._lock = threading.Lock()

    def _build_client(self) -> C:
        raise NotImplementedError

    def _get_client(self) -> C:
        """Build the client on first use so importing this module never needs a key."""
        if self._client is None:
            with self._lock:
                if self._client is None:
                    self._client = self._build_client()
        return self._client


class ModelProvider(Protocol):
    """A backend able to answer a review request with a schema-validated object."""

    label: str    # human-readable vendor name, used in logs and in the note posted on the PR
    key_env: str  # name of the environment variable holding this backend's API key
    api_key: str  # the key itself, so the entrypoint can fail fast when it is missing

    def generate(
        self,
        model: str,
        system_prompt: str,
        user_content: str,
        response_schema: type[T],
    ) -> T:
        """Return the model's answer parsed into `response_schema`.

        Raises `TransientProviderError` for a retryable bad generation; any other
        exception is passed through to `ai_service`, which decides from the message
        whether it is transient (rate limit, timeout, retired model) or fatal.
        """
        ...
