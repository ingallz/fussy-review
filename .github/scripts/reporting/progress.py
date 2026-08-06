"""Progress sinks for a review run.

`review_engine` narrates a run through this interface rather than printing directly, so
the same pipeline can log to a CI console or stream machine-readable events to an IDE.
"""

import sys
from dataclasses import dataclass
from typing import Protocol

from diff_processing.diff_parser import Finding

_SEPARATOR = "=" * 50
_AGENT_SEPARATOR = "-" * 50


@dataclass
class AgentReport:
    """What became of one agent's findings on one chunk, from raw output to kept.

    Every stage between `reported` and `kept` is counted so a reporter can explain a
    silent agent instead of showing an unexplained zero.
    """
    display: str
    reported: int = 0
    unmatched: int = 0
    filtered: int = 0
    repeated: int = 0
    kept: int = 0


class ReviewReporter(Protocol):
    """Narration hooks a review run calls as it progresses."""

    def run_started(
        self, provider_label: str, model: str, diff_chars: int, num_chunks: int, num_agents: int, rpm: int
    ) -> None: ...

    def chunk_started(
        self, chunk_idx: int, num_chunks: int, chunk_chars: int, num_files: int, context_chars: int
    ) -> None: ...

    def agent_started(self, index: int, total: int, display: str) -> None: ...

    def agent_throttled(self, display: str, seconds: float, model: str) -> None: ...

    def agent_attempt(self, display: str, number: int, total: int, model: str) -> None: ...

    def agent_finished(self, report: AgentReport, findings: list[Finding]) -> None: ...

    def agent_failed(self, display: str, error: str, quota_exhausted: bool) -> None: ...

    def note(self, message: str) -> None: ...

    def run_finished(self, findings: list[Finding], failures: int, quota_exhausted: int, fix_prompt: str) -> None: ...

    def run_failed(self, message: str) -> None: ...


class NoOpReporter:
    """Default no-op implementations for the informational `ReviewReporter` hooks.

    `agent_throttled`, `agent_attempt`, and `run_finished` report progress a reporter may have
    nothing to add for. A reporter that doesn't care about one inherits a silent default here
    instead of redeclaring an empty method itself, so `ConsoleReporter` and `JsonReporter` (and
    any reporter added later) only override the hooks they actually use.
    """

    def agent_throttled(self, display: str, seconds: float, model: str) -> None:
        """No-op by default. `ConsoleReporter` relies on this because `ai_service` already
        logs every rate-limit wait, and repeating it here would double every line of an
        already chatty CI log."""

    def agent_attempt(self, display: str, number: int, total: int, model: str) -> None:
        """No-op by default. `ConsoleReporter` relies on this for the same reason: `ai_service`
        logs the model and attempt as each request goes out."""

    def run_finished(self, findings: list[Finding], failures: int, quota_exhausted: int, fix_prompt: str) -> None:
        """No-op by default. `ConsoleReporter` relies on this because `review.py`'s own
        `main()` already prints the run's outcome once `review_diff` returns."""


class ConsoleReporter(NoOpReporter):
    """Human-readable narration, matching what the GitHub Action log has always shown.

    Leaves `agent_throttled`, `agent_attempt`, and `run_finished` as the silent defaults
    inherited from `NoOpReporter` — see there for why each is a no-op here.
    """

    def run_started(
        self, provider_label: str, model: str, diff_chars: int, num_chunks: int, num_agents: int, rpm: int
    ) -> None:
        pace = f" · {rpm} req/min ({60 / rpm:.0f}s apart)" if rpm > 0 else ""
        print(f"Provider: {provider_label} · starting model: {model}{pace}")
        if num_chunks > 1:
            print(f"⚠️ Diff size ({diff_chars:,} chars) exceeds the chunk limit. Splitting into {num_chunks} chunks.")
        else:
            print(f"Loaded diff ({diff_chars:,} chars)")

    def chunk_started(
        self, chunk_idx: int, num_chunks: int, chunk_chars: int, num_files: int, context_chars: int
    ) -> None:
        if num_chunks > 1:
            print(f"\n{_SEPARATOR}")
            print(f"📦 [Chunk {chunk_idx}/{num_chunks}] Size: {chunk_chars:,} chars")
            print(_SEPARATOR)
        print(f"Parsed {num_files} file(s) in chunk {chunk_idx}")
        if context_chars:
            print(f"  Added {context_chars:,} chars of enclosing-scope reference context.")

    def agent_started(self, index: int, total: int, display: str) -> None:
        print(f"\n  {_AGENT_SEPARATOR}")
        print(f"  🤖 [Rule {index}/{total}] Running agent: {display}")
        print(f"  {_AGENT_SEPARATOR}")

    def agent_finished(self, report: AgentReport, findings: list[Finding]) -> None:
        print(f"    Got {report.reported} review(s)")
        if report.unmatched:
            print(f"    ⚠️  Discarded {report.unmatched} finding(s): lineContent matched no added line in the diff.")
        if report.filtered:
            print(f"    Dropped {report.filtered} finding(s) below the severity floor or over the noise budget.")
        if report.repeated:
            print(f"    Skipped {report.repeated} finding(s) already posted in a previous run.")
        if not report.kept:
            print(f"    ✅ No new issues reported by {report.display} agent.")

    def agent_failed(self, display: str, error: str, quota_exhausted: bool) -> None:
        reason = "exhausted its retries across every fallback model" if quota_exhausted else "failed"
        print(f"    ⚠️  {display} agent {reason}: {error}", file=sys.stderr)

    def note(self, message: str) -> None:
        print(message)

    def run_failed(self, message: str) -> None:
        print(f"❌ {message}", file=sys.stderr)
