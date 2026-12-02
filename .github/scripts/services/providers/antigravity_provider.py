"""Antigravity CLI backend: reviews through the locally installed `agy` agent.

No API key — the CLI carries its own credentials — and no HTTP client either: one
subprocess per request, constrained to the agent schema with `--json-schema`, which is
what makes the free-form agent answer parse as a review result.
"""

import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from config import ANTIGRAVITY_BIN, REQUEST_TIMEOUT_S

from .base import T, TransientProviderError

_log = logging.getLogger(__name__)


def parse_response(stdout: str, model: str, response_schema: type[T]) -> T:
    """Validate and parse one completed `agy --output-format json` answer.

    The envelope's own `status` is ignored: a turn that ends on a tool error still carries a
    complete `structured_output`, and throwing that away would retry a review already done.
    """
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise TransientProviderError(f"unparseable response from {model}: {exc}") from exc
    payload = envelope.get("structured_output")
    if not payload:
        raise TransientProviderError(
            f"empty response from {model} (no structured_output; status {envelope.get('status')!r})"
        )
    return response_schema.model_validate(payload)


class AntigravityProvider:
    label = "Antigravity"
    key_env = "ANTIGRAVITY_BIN"

    def __init__(self, binary: str = ANTIGRAVITY_BIN):
        # The resolved path stands in for an API key: `api_key` is what the entrypoints check
        # to fail fast, and here what must exist is the CLI rather than a credential.
        # ~/.local/bin is where the agy installer puts the CLI, but an editor launched from
        # the macOS Dock does not inherit the shell PATH that adds it.
        self.api_key = (
            shutil.which(binary) or shutil.which(binary, path=str(Path.home() / ".local" / "bin")) or ""
        )
        self.binary = binary

    def generate(self, model: str, system_prompt: str, user_content: str, response_schema: type[T]) -> T:
        schema_file = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        try:
            json.dump(response_schema.model_json_schema(by_alias=True), schema_file)
            schema_file.close()
            completed = self._run(model, f"{system_prompt}\n\n{user_content}", schema_file.name)
        finally:
            Path(schema_file.name).unlink(missing_ok=True)

        if completed.returncode != 0 and not completed.stdout.strip():
            raise TransientProviderError(
                f"{self.binary} exited {completed.returncode}: {completed.stderr.strip()[:500]}"
            )
        if completed.stderr.strip():
            _log.debug(f"{self.binary} stderr: {completed.stderr.strip()[:500]}")
        return parse_response(completed.stdout, model, response_schema)

    def _run(self, model: str, prompt: str, schema_path: str) -> subprocess.CompletedProcess[str]:
        command = [
            self.api_key or self.binary,
            "--print", prompt,
            "--json-schema", schema_path,
            "--output-format", "json",
            # A diff line starting with `/` would otherwise expand as one of the user's own
            # slash commands, running their local skills on attacker-controlled text.
            "--disable-slash-commands",
            "--print-timeout", f"{REQUEST_TIMEOUT_S}s",
        ]
        if model:
            command += ["--model", model]
        # The CLI's own --print-timeout is the primary cut; this is the backstop for a process
        # that ignores it, so it is given a margin rather than the same deadline.
        return subprocess.run(command, capture_output=True, text=True, timeout=REQUEST_TIMEOUT_S + 30)
