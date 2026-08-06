"""The provider- and sink-agnostic half of a review run.

`review_diff` takes a unified diff and hands back every finding the enabled agents raised
against it. Where that diff came from and where the findings go is the caller's business:
`review.py` fetches a pull request and posts inline comments, `local_review.py` reads
`git diff` from the working tree and prints JSON for an IDE to render.
"""

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from agent_runner import ReviewContext, run_agent
from code_context.reference_context import build_reference_context
from config import AGENTS, MAX_CONCURRENT_AGENTS, MAX_CONTEXT_PREP_WORKERS, MAX_DIFF_CHARS, RPM_LIMITS
from diff_processing.comment_filters import ExistingComments
from diff_processing.diff_parser import Finding, parse_diff, split_diff_into_chunks
from reporting.progress import ReviewReporter
from services.providers import ModelProvider

_log = logging.getLogger(__name__)

# What a run with nothing posted before it sees: every finding counts as new.
EMPTY_COMMENT_INDEX = ExistingComments(set(), {})


@dataclass
class RunResult:
    """Everything a caller needs to report and post a finished run."""
    findings: list[Finding] = field(default_factory=list)
    failures: int = 0
    quota_exhausted: int = 0


def _build_context(
    chunk_idx: int, chunk: str, num_chunks: int, comment_index: ExistingComments,
    provider: ModelProvider, reporter: ReviewReporter,
) -> ReviewContext:
    diff_files = parse_diff(chunk)
    reference = build_reference_context(diff_files)
    reporter.chunk_started(chunk_idx, num_chunks, len(chunk), len(diff_files), len(reference))
    return ReviewContext(
        chunk_idx=chunk_idx,
        num_chunks=num_chunks,
        diff_files=diff_files,
        user_msg=f"{reference}## DIFF TO REVIEW\n\n```diff\n{chunk}\n```",
        comment_index=comment_index,
        provider=provider,
        reporter=reporter,
    )


def _prepare_contexts(
    chunks: list[str], comment_index: ExistingComments,
    provider: ModelProvider, reporter: ReviewReporter,
) -> list[ReviewContext]:
    """Parse every chunk and read its reference context, before any model call goes out.

    Done up front rather than per task because the five agents reviewing a chunk share one
    context: building it lazily would repeat the tree-sitter parse once per agent. Chunks don't
    depend on each other, so they parse in a small pool instead of one at a time; `executor.map`
    keeps the returned list in chunk order regardless of which one finishes first.
    """
    if not chunks:
        return []
    num_chunks = len(chunks)
    with ThreadPoolExecutor(max_workers=min(num_chunks, MAX_CONTEXT_PREP_WORKERS)) as executor:
        return list(executor.map(
            lambda item: _build_context(item[0], item[1], num_chunks, comment_index, provider, reporter),
            enumerate(chunks, 1),
        ))


def _collect(futures, reporter: ReviewReporter) -> RunResult:
    """Drain the submitted agent runs into one result, keeping a failure from losing the rest.

    Collected in completion order rather than submission order, so a future still waiting on
    its model call doesn't hold up extracting results already sitting in finished ones.
    """
    result = RunResult()
    for future in as_completed(futures):
        try:
            outcome = future.result()
        except Exception as exc:
            reporter.agent_failed("agent worker", f"unhandled exception: {exc}", False)
            result.failures += 1
            continue
        if outcome.findings is None:
            if outcome.quota_exhausted:
                result.quota_exhausted += 1
            else:
                result.failures += 1
        else:
            result.findings.extend(outcome.findings)
    return result


def review_diff(
    diff: str,
    provider: ModelProvider,
    reporter: ReviewReporter,
    comment_index: ExistingComments = EMPTY_COMMENT_INDEX,
    starting_model: str = "",
) -> RunResult:
    """Review `diff` with every enabled agent.

    Every (chunk, agent) pair goes into one pool rather than a pool per chunk. A barrier at each
    chunk boundary would hold the agents that finished early idle until the slowest one caught
    up — on a diff split many ways, that is most of the run spent below capacity. Submitting in
    chunk order keeps the pool working through the diff roughly front to back regardless.

    `comment_index` suppresses findings a previous run already reported; the default empty
    index treats every finding as new, which is what a local, one-off run wants.
    """
    chunks = split_diff_into_chunks(diff, MAX_DIFF_CHARS)
    # The starting model's quota. Falling back can move off it mid-run, so this is the ceiling a
    # run begins under rather than a promise about every request in it.
    reporter.run_started(
        provider.label, starting_model, len(diff), len(chunks), len(AGENTS),
        RPM_LIMITS.get(starting_model, 0),
    )

    contexts = _prepare_contexts(chunks, comment_index, provider, reporter)
    with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_AGENTS) as executor:
        futures = [
            executor.submit(run_agent, i + 1, slug, label, ctx)
            for ctx in contexts
            for i, (slug, label) in enumerate(AGENTS)
        ]
        return _collect(futures, reporter)
