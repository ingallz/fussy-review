"""Google Gemini backend (google-genai SDK)."""

import google.genai as genai
import google.genai.types as genai_types

from config import GEMINI_API_KEY, REQUEST_TIMEOUT_MS

from .base import LazyClientProvider, T, TransientProviderError


class GeminiProvider(LazyClientProvider[genai.Client]):
    label = "Gemini"
    key_env = "GEMINI_API_KEY"

    def __init__(self, api_key: str = GEMINI_API_KEY, client: genai.Client | None = None):
        super().__init__(api_key, client)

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
        return parse_response(response, model, response_schema)

    def _build_client(self) -> genai.Client:
        return genai.Client(api_key=self.api_key)


def parse_response(response: genai_types.GenerateContentResponse, model: str, response_schema: type[T]) -> T:
    """Validate and parse a completed response. Pure aside from raising on bad input,
    so it's testable with a fake response object instead of mocking the SDK client.

    `.text` is None when the candidate was blocked or came back empty; parsing that
    would raise an opaque type error instead of a retryable failure.
    """
    if not (response.text or "").strip():
        raise TransientProviderError(f"empty response from {model} (no candidate text returned)")
    return response_schema.model_validate_json(response.text)
