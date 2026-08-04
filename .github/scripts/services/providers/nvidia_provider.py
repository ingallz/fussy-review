"""NVIDIA NIM backend: the OpenAI-compatible chat-completions endpoint served by
NVIDIA Build (`integrate.api.nvidia.com`) or by a self-hosted NIM container."""

import re

from openai import OpenAI
from openai.types.chat import ChatCompletion

from config import (
    NVIDIA_API_KEY, NVIDIA_BASE_URL, NVIDIA_MAX_TOKENS, NVIDIA_TEMPERATURE, REQUEST_TIMEOUT_S,
)

from .base import LazyClientProvider, T, TransientProviderError

# Some reasoning models inline their scratchpad in the message body rather than
# `reasoning_content`; the JSON object is what follows.
_THINK_BLOCK = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.DOTALL | re.IGNORECASE)


def parse_response(response: ChatCompletion, model: str, response_schema: type[T]) -> T:
    """Validate and parse a completed response."""
    if not response.choices:
        raise TransientProviderError(f"no choices returned by {model}")
    choice = response.choices[0]
    # A cap-truncated object is half-written, but retrying or deranking can still yield
    # a usable review — hence transient.
    if choice.finish_reason == "length":
        raise TransientProviderError(
            f"{model} response truncated at NVIDIA_MAX_TOKENS ({NVIDIA_MAX_TOKENS}); raise the cap if this repeats"
        )
    content = (choice.message.content or "").strip() if choice.message else ""
    if not content:
        raise TransientProviderError(f"empty response from {model} (finish_reason={choice.finish_reason})")
    return response_schema.model_validate_json(extract_json_object(content))


def extract_json_object(text: str) -> str:
    """Return the outermost JSON object in `text`.

    NIM's guided decoding support varies by model, so a model that ignores it wraps
    valid JSON in a fenced block or reasoning preamble. One scan recovers the agent run.
    """
    cleaned = _THINK_BLOCK.sub("", text)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise TransientProviderError(f"response contained no JSON object: {cleaned.strip()[:200]!r}")
    return cleaned[start:end + 1]


class NvidiaProvider(LazyClientProvider[OpenAI]):
    label = "NVIDIA NIM"
    key_env = "NVIDIA_API_KEY"

    def __init__(self, api_key: str = NVIDIA_API_KEY, client: OpenAI | None = None):
        super().__init__(api_key, client)

    def _build_client(self) -> OpenAI:
        # `max_retries=0` hands retrying to `ai_service`: the SDK's own retries would
        # bypass the per-model rate limiter and the deranking ladder.
        return OpenAI(
            base_url=NVIDIA_BASE_URL,
            api_key=self.api_key,
            timeout=REQUEST_TIMEOUT_S,
            max_retries=0,
        )

    def generate(self, model: str, system_prompt: str, user_content: str, response_schema: type[T]) -> T:
        response = self._get_client().chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            temperature=NVIDIA_TEMPERATURE,
            max_tokens=NVIDIA_MAX_TOKENS,
            # `by_alias` keeps the camelCase names the prompts' output contract asks for.
            # `strict` is omitted deliberately: it would demand every property be required,
            # which a Pydantic schema with defaults can't satisfy, and NIM complies without it.
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": response_schema.__name__,
                    "schema": response_schema.model_json_schema(by_alias=True),
                },
            },
        )
        return parse_response(response, model, response_schema)
