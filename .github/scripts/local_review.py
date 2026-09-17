#!/usr/bin/env python3
"""IDE entrypoint: review local git changes and stream the findings as NDJSON on stdout.

Same engine and same five agents as the GitHub Action — only the diff source and the
destination differ. Nothing is posted anywhere: the caller (the VS Code extension) turns
the events into diagnostics. Human-readable logging goes to stderr so stdout stays
parseable.
"""

import argparse
import logging
import os
import sys

from config import DEFAULT_MODEL
from local_diff import DIFF_SCOPES, GitError, build_diff, repo_root_of
from reporting import JsonReporter, render_fix_prompt
from review_engine import review_diff
from services.providers import get_provider

# What the fix-it prompt calls the thing it is asking an agent to fix.
_SCOPE_LABELS = {
    "working": "your local working tree (uncommitted changes, staged or not)",
    "staged": "your local working tree (staged changes)",
    "unstaged": "your local working tree (unstaged changes)",
    "branch": "the current branch, compared against its base",
}


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scope", choices=DIFF_SCOPES, default="working",
        help="Which local changes to review (default: working).",
    )
    parser.add_argument(
        "--repo-root", default=".",
        help="Any path inside the repository to review; the git top level is resolved from it.",
    )
    parser.add_argument(
        "--base", default="",
        help="Base ref for --scope branch. Defaults to the first of origin/HEAD, main, master that exists.",
    )
    parser.add_argument(
        "--path", action="append", default=[], dest="paths",
        help="Restrict the diff to this path; repeatable. Relative to the repository root.",
    )
    parser.add_argument(
        "--paths-file", default="",
        help=(
            "Read additional paths from this file, one per line, and add them to --path. "
            "Used instead of many --path flags when the path list is too long for the "
            "command line."
        ),
    )
    args = parser.parse_args(argv)
    if args.paths_file:
        with open(args.paths_file, "r", encoding="utf-8") as handle:
            args.paths.extend(line.strip() for line in handle if line.strip())
    return args


def _resolve_diff(args: argparse.Namespace) -> tuple[str, str]:
    """The diff to review and the repository root it came from.

    Chdir'ing into that root is what lets `code_context` read the current source of every
    scope the diff touches, and what keeps its path-traversal guard meaningful.
    """
    repo_root = repo_root_of(os.path.abspath(args.repo_root))
    os.chdir(repo_root)
    return build_diff(args.scope, repo_root, args.base, tuple(args.paths)), repo_root


def main(argv: list[str] | None = None) -> int:
    # stderr, so the NDJSON on stdout stays machine-readable however loud a provider gets.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    reporter = JsonReporter(scope_label=_SCOPE_LABELS[args.scope])

    try:
        provider = get_provider()
        if not provider.api_key:
            raise RuntimeError(
                f"No API key for {provider.label}. Set {provider.key_env} before reviewing."
            )
        diff, repo_root = _resolve_diff(args)
    except (GitError, ValueError, RuntimeError) as exc:
        reporter.run_failed(str(exc))
        return 1

    reporter.note(f"Reviewing {args.scope} changes in {repo_root}")
    if not diff.strip():
        reporter.run_finished([], 0, 0, "")
        return 0

    try:
        result = review_diff(diff, provider, reporter, starting_model=DEFAULT_MODEL)
    except Exception as exc:
        reporter.run_failed(f"Review failed: {exc}")
        return 1

    fix_prompt = render_fix_prompt(result.findings, _SCOPE_LABELS[args.scope])
    reporter.run_finished(result.findings, result.failures, result.quota_exhausted, fix_prompt)
    return 1 if result.failures else 0


if __name__ == "__main__":
    sys.exit(main())
