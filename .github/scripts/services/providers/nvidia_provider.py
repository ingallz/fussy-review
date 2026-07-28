"""NVIDIA NIM backend: the OpenAI-compatible chat-completions endpoint served by
NVIDIA Build (`integrate.api.nvidia.com`) or by a self-hosted NIM container."""

import re
import threading

from openai import OpenAI

from config import (
    NVIDIA_API_KEY, NVIDIA_BASE_URL, NVIDIA_MAX_TOKENS, NVIDIA_TEMPERATURE, REQUEST_TIMEOUT_S,
)

from .base import T, TransientProviderError

# Reasoning models that keep their scratchpad out of `reasoning_content` inline it in
# the message body instead; the JSON object is what follows.
_THINK_BLOCK = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.DOTALL | re.IGNORECASE)


def extract_json_object(text: str) -> str:
    """Return the outermost JSON object in `text`.

    NIM constrains output to the schema through guided decoding, but that support
    varies by model and release: a model that does not honour it answers with a
    fenced block or a reasoning preamble wrapped around otherwise valid JSON.
    Recovering the object costs one scan and saves the whole agent run.
    """
    cleaned = _THINK_BLOCK.sub("", text)
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise TransientProviderError(f"response contained no JSON object: {cleaned.strip()[:200]!r}")
    return cleaned[start:end + 1]


class NvidiaProvider:
    label = "NVIDIA NIM"
    key_env = "NVIDIA_API_KEY"

    def __init__(self, client: OpenAI | None = None):
        self.api_key = NVIDIA_API_KEY
        self._client = client
        self._lock = threading.Lock()

    def _get_client(self) -> OpenAI:
        """Build the client on first use so importing this module never needs a key.

        `max_retries=0` hands retrying to `ai_service`: the SDK's own retries would
        bypass the per-model rate limiter and the deranking ladder.
        """
        if self._client is None:
            with self._lock:
                if self._client is None:
                    self._client = OpenAI(
                        base_url=NVIDIA_BASE_URL,
                        api_key=self.api_key,
                        timeout=REQUEST_TIMEOUT_S,
                        max_retries=0,
                    )
        return self._client

    def generate(self, model: str, system_prompt: str, user_content: str, response_schema: type[T]) -> T:
        response = self._get_client().chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            temperature=NVIDIA_TEMPERATURE,
            max_tokens=NVIDIA_MAX_TOKENS,
            # `by_alias` keeps the camelCase field names the prompts' output contract
            # asks for. `strict` is deliberately omitted: NIM adheres to the schema
            # without it, while strict mode additionally demands every property be
            # required and `additionalProperties: false` throughout — constraints a
            # Pydantic schema with defaults does not satisfy.
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": response_schema.__name__,
                    "schema": response_schema.model_json_schema(by_alias=True),
                },
            },
        )
        if not response.choices:
            raise TransientProviderError(f"no choices returned by {model}")
        choice = response.choices[0]
        # Truncation at the token cap leaves a half-written object; retrying or
        # deranking can still produce a usable review, so treat it as transient.
        if choice.finish_reason == "length":
            raise TransientProviderError(
                f"{model} response truncated at NVIDIA_MAX_TOKENS ({NVIDIA_MAX_TOKENS}); raise the cap if this repeats"
            )
        content = (choice.message.content or "").strip() if choice.message else ""
        if not content:
            raise TransientProviderError(f"empty response from {model} (finish_reason={choice.finish_reason})")
        return response_schema.model_validate_json(extract_json_object(content))
