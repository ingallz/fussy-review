"""Builds the unified diff a local review runs over, straight out of the git repository.

The GitHub entrypoint gets its diff from the pull request API. An IDE has no pull
request, so the same shapes are reconstructed from the working tree: what is uncommitted,
what is staged, or what the current branch adds on top of its base.
"""

import logging
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager

logger = logging.getLogger(__name__)

# Same three lines of surrounding context GitHub renders, so the reference-context
# machinery sees the diffs it was tuned against.
_CONTEXT_LINES = 3

_GIT_DIFF_FLAGS = (
    "--no-color",
    "--no-ext-diff",
    f"-U{_CONTEXT_LINES}",
    # A rename rendered as similarity metadata carries no `+` lines to anchor findings to,
    # so ask for the added content instead.
    "--no-renames",
)

# `working` is the default: what an author is about to commit, staged or not.
DIFF_SCOPES = ("working", "staged", "unstaged", "branch")

# Tried in order when no base ref is configured for the `branch` scope.
_BASE_REF_CANDIDATES = ("origin/HEAD", "origin/main", "origin/master", "main", "master")

# An untracked file past this size is data, a build artefact, or a vendored blob — none of
# which the agents are meant to read, and any of which would swallow the diff budget.
_MAX_UNTRACKED_BYTES = 200_000

# Each untracked file costs one `git diff --no-index` subprocess; past this count (an
# untracked `node_modules` or build directory, say) that fan-out dominates wall time, so the
# rest are skipped rather than diffed.
_MAX_UNTRACKED_FILES = 500


class GitError(RuntimeError):
    """A git invocation that failed in a way the caller has to surface to the user."""


def _run_git(repo_root: str, *args: str) -> str:
    """Run one git command in `repo_root` and return its stdout.

    Exit code 1 is success for `git diff`: it means differences were found. Anything else
    must exit 0.
    """
    completed = subprocess.run(
        ("git", *args),
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if completed.returncode > (1 if args[0] == "diff" else 0):
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"`git {' '.join(args)}` failed: {stderr or f'exit code {completed.returncode}'}")
    return completed.stdout.decode("utf-8", errors="replace")


def _resolve_base_ref(repo_root: str, configured: str) -> str:
    """The ref the current branch is measured against, verifying it exists first."""
    candidates = (configured,) if configured else _BASE_REF_CANDIDATES
    for candidate in candidates:
        if candidate.startswith("-"):
            # A user-typed branch name reaches git as an argument; never let it parse as an option.
            raise GitError(f"Invalid ref {candidate!r}.")
        completed = subprocess.run(
            ("git", "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"),
            cwd=repo_root,
            capture_output=True,
            check=False,
        )
        if completed.returncode == 0:
            return candidate
    tried = ", ".join(candidates)
    raise GitError(f"Could not resolve a ref to compare (tried: {tried}).")


def _untracked_files(repo_root: str) -> list[str]:
    """Paths git knows nothing about yet, excluding anything `.gitignore` covers."""
    output = _run_git(repo_root, "ls-files", "--others", "--exclude-standard", "-z")
    return [path for path in output.split("\0") if path]


def _is_within_paths(path: str, paths: tuple[str, ...]) -> bool:
    """Whether `path` is one of `paths` or lives under one of them as a directory."""
    return any(path == p or path.startswith(f"{p}/") for p in paths)


def _diff_untracked(repo_root: str, paths: tuple[str, ...]) -> str:
    """Render untracked files as added-in-full diffs.

    Without this a brand-new file — the change most worth reviewing — is invisible, since
    `git diff` only reports on paths git already tracks. `--no-index` produces the same
    `+++ b/<path>` header the tracked diffs use, so nothing downstream can tell them apart.
    """
    blocks = []
    candidates = [path for path in _untracked_files(repo_root) if not paths or _is_within_paths(path, paths)]
    if len(candidates) > _MAX_UNTRACKED_FILES:
        logger.info(f"Skipping {len(candidates) - _MAX_UNTRACKED_FILES:,} untracked file(s) past the {_MAX_UNTRACKED_FILES:,}-file limit.")
        candidates = candidates[:_MAX_UNTRACKED_FILES]
    for path in candidates:
        absolute = os.path.join(repo_root, path)
        try:
            if os.path.getsize(absolute) > _MAX_UNTRACKED_BYTES:
                logger.info(f"Skipping untracked file over {_MAX_UNTRACKED_BYTES:,} bytes: {path}")
                continue
        except OSError:
            continue  # vanished or unreadable between listing and stat; nothing to review
        block = _run_git(repo_root, "diff", *_GIT_DIFF_FLAGS, "--no-index", "--", os.devnull, path)
        if block.strip():
            blocks.append(block)
    return "".join(blocks)


def _diff_args(scope: str, repo_root: str, base_ref: str, head_ref: str) -> tuple[str, ...]:
    """The revision selector `git diff` needs for `scope`."""
    if scope == "staged":
        return ("--cached",)
    if scope == "unstaged":
        return ()
    if scope == "working":
        return ("HEAD",)
    if scope == "branch":
        # Triple-dot compares against the merge base, so commits landing on the base
        # branch after this one forked don't show up as this branch's work.
        head = _resolve_base_ref(repo_root, head_ref) if head_ref else "HEAD"
        return (f"{_resolve_base_ref(repo_root, base_ref)}...{head}",)
    raise GitError(f"Unknown diff scope {scope!r}; expected one of {', '.join(DIFF_SCOPES)}.")


def repo_root_of(path: str) -> str:
    """The top level of the git repository containing `path`."""
    if not os.path.isdir(path):
        raise GitError(f"Not a directory: {path!r}")
    output = _run_git(path, "rev-parse", "--show-toplevel").strip()
    if not output:
        raise GitError(f"{path!r} is not inside a git repository.")
    return output


def resolve_commit(repo_root: str, ref: str) -> str:
    """`ref` pinned to a SHA, so the diff and the checked-out tree cannot drift apart mid-run."""
    return _run_git(repo_root, "rev-parse", "--verify", f"{_resolve_base_ref(repo_root, ref)}^{{commit}}").strip()


@contextmanager
def checkout_ref(repo_root: str, ref: str):
    """A directory holding `ref`'s committed tree, so reference context matches the diff.

    Without a ref that is the repository itself. Otherwise a throwaway detached worktree,
    which leaves the user's checkout and uncommitted work untouched. The caller may chdir
    into it; the original cwd is restored before it is removed.
    """
    if not ref:
        yield repo_root
        return
    commit = resolve_commit(repo_root, ref)
    original_cwd = os.getcwd()
    # ponytail: full checkout per review; slow on huge repos, sparse-checkout the diff paths if that bites.
    worktree = tempfile.mkdtemp(prefix="fussy-review-")
    try:
        _run_git(repo_root, "worktree", "add", "--detach", "--quiet", worktree, commit)
    except GitError:
        shutil.rmtree(worktree, ignore_errors=True)
        raise
    try:
        yield worktree
    finally:
        os.chdir(original_cwd)  # Windows cannot delete a directory that is some process's cwd
        try:
            _run_git(repo_root, "worktree", "remove", "--force", worktree)
        except GitError as exc:
            # The review already reported its result; a leftover checkout must not overturn it.
            logger.warning(f"Could not remove temporary worktree {worktree}: {exc}")


def build_diff(
    scope: str, repo_root: str, base_ref: str = "", paths: tuple[str, ...] = (), head_ref: str = ""
) -> str:
    """The unified diff for `scope`, restricted to `paths` when any are given.

    Untracked files are folded in for the scopes that describe uncommitted work; `staged`
    and `branch` are defined by what git already records, so they leave them out.
    """
    args = ["diff", *_GIT_DIFF_FLAGS, *_diff_args(scope, repo_root, base_ref, head_ref)]
    if paths:
        args.extend(["--", *paths])

    diff = _run_git(repo_root, *args)
    if scope in ("working", "unstaged"):
        diff += _diff_untracked(repo_root, paths)
    return diff
