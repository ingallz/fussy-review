"""Newline-delimited JSON narration, one event per line on stdout.

An IDE renders a review as it happens rather than reading a log after it, so the local
entrypoint streams events instead of printing prose. Human-readable logging still goes to
stderr, which keeps this stream parseable no matter how noisy a provider gets.
"""

import json
import sys
import threading
from typing import TextIO

from diff_processing.diff_parser import Finding
from reporting.fix_prompt import render_fix_prompt
from reporting.progress import AgentReport, NoOpReporter

# Fields of a `Finding` an editor needs. `fingerprint` doubles as a stable id across runs,
# so a client can tell a re-reported finding from a new one.
_FINDING_FIELDS = (
    "path", "line", "side", "severity", "rule_id", "review_comment", "anchor", "agent",
    "fingerprint", "body",
)


class JsonReporter(NoOpReporter):
    """Emits one JSON object per line, flushed immediately so progress arrives live.

    Agents run concurrently and all report through one instance, so every event is
    serialized whole and written under a lock. Streaming straight into `sys.stdout` instead
    produces interleaved, unparseable lines the moment two agents report at once.
    """

    def __init__(self, stream: TextIO = sys.stdout, scope_label: str = "the working tree"):
        self._stream = stream
        self._lock = threading.Lock()
        self._scope_label = scope_label
        # Kept so every `agent_finished` can carry the prompt for the run so far: the client
        # shows a usable prompt after the first agent instead of waiting for the last one.
        self._findings: list[Finding] = []
        self._findings_lock = threading.Lock()

    def _emit(self, event: str, **fields) -> None:
        """Write one JSON line: `{"event": event, **fields}`.

        `fields` is intentionally open — each public method below (`run_started`,
        `chunk_started`, `agent_finished`, ...) defines its own event's shape by the keyword
        arguments it passes here; this just serializes and writes whatever it's given.
        """
        # `default=str` so an unexpected value degrades to text instead of killing the run
        # mid-stream, which would leave the client waiting on an event that never arrives.
        line = json.dumps({"event": event, **fields}, default=str) + "\n"
        with self._lock:
            self._stream.write(line)
            self._stream.flush()

    def _serialize_finding(self, finding: dict) -> dict:
        """A finding reduced to the fields a client consumes, so internal keys stay internal."""
        return {key: finding[key] for key in _FINDING_FIELDS if key in finding}

    def run_started(
        self, provider_label: str, model: str, diff_chars: int, num_chunks: int, num_agents: int, rpm: int
    ) -> None:
        self._emit(
            "run_started", provider=provider_label, model=model,
            diffChars=diff_chars, chunks=num_chunks, agents=num_agents, rpm=rpm,
        )

    def chunk_started(
        self, chunk_idx: int, num_chunks: int, chunk_chars: int, num_files: int, context_chars: int
    ) -> None:
        self._emit(
            "chunk_started", chunk=chunk_idx, chunks=num_chunks,
            chunkChars=chunk_chars, files=num_files, contextChars=context_chars,
        )

    def agent_started(self, index: int, total: int, display: str) -> None:
        self._emit("agent_started", index=index, total=total, agent=display)

    def agent_throttled(self, display: str, seconds: float, model: str) -> None:
        self._emit("agent_throttled", agent=display, seconds=round(seconds, 1), model=model)

    def agent_attempt(self, display: str, number: int, total: int, model: str) -> None:
        self._emit("agent_attempt", agent=display, attempt=number, maxAttempts=total, model=model)

    def agent_finished(self, report: AgentReport, findings: list[Finding]) -> None:
        # Rendered under its own lock, not `_lock`: `_emit` takes that one and a re-entry would
        # deadlock the run on the first agent to report.
        with self._findings_lock:
            self._findings.extend(findings)
            fix_prompt = render_fix_prompt(self._findings, self._scope_label)
        self._emit(
            "agent_finished", agent=report.display, reported=report.reported,
            unmatched=report.unmatched, filtered=report.filtered, kept=report.kept,
            findings=[self._serialize_finding(f) for f in findings],
            fixPrompt=fix_prompt,
        )

    def agent_failed(self, display: str, error: str, quota_exhausted: bool) -> None:
        self._emit("agent_failed", agent=display, error=error, quotaExhausted=quota_exhausted)

    def note(self, message: str) -> None:
        self._emit("note", message=message)

    def run_finished(self, findings: list[Finding], failures: int, quota_exhausted: int, fix_prompt: str) -> None:
        self._emit(
            "run_finished", total=len(findings), failures=failures,
            quotaExhausted=quota_exhausted, fixPrompt=fix_prompt,
        )

    def run_failed(self, message: str) -> None:
        self._emit("run_failed", error=message)
