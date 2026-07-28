"""Google Gemini backend (google-genai SDK)."""

import threading

import google.genai as genai
import google.genai.types as genai_types

from config import GEMINI_API_KEY, REQUEST_TIMEOUT_MS

from .base import T, TransientProviderError


class GeminiProvider:
    label = "Gemini"
    key_env = "GEMINI_API_KEY"

    def __init__(self, client: genai.Client | None = None):
        self.api_key = GEMINI_API_KEY
        self._client = client
        self._lock = threading.Lock()

    def _get_client(self) -> genai.Client:
        """Build the client on first use so importing this module never needs a key."""
        if self._client is None:
            with self._lock:
                if self._client is None:
                    self._client = genai.Client(api_key=self.api_key)
        return self._client

    def generate(self, model: str, system_prompt: str, user_content: str, response_schema: type[T]) -> T:
        response = self._get_client().models.generate_content(
            model=model,
            contents=user_content,
            config=genai_types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                response_schema=response_schema,
                http_options=genai_types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
            ),
        )
        # `.text` is None when the candidate was blocked or came back empty; parsing
        # that would raise an opaque type error instead of a retryable failure.
        if not (response.text or "").strip():
            raise TransientProviderError(f"empty response from {model} (no candidate text returned)")
        return response_schema.model_validate_json(response.text)
