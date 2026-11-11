/**
 * Runs one review: spawns `local_review.py` and turns its stdout into typed events.
 *
 * The engine streams NDJSON so findings surface agent by agent instead of all at the end.
 * Its stderr is human-readable logging, which goes straight to the output channel.
 */

import { ChildProcess, ChildProcessWithoutNullStreams, spawn } from 'child_process';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as vscode from 'vscode';

import { isReviewEvent, REVIEW_SCOPE, type ReviewEvent } from './protocol';
import type { PythonEnv } from './python-env';
import { buildEnv, MODEL_CATALOG, type ReviewSettings } from './settings';

// Above this many paths, `--path` per entry risks the OS's command-line length limit, so the
// list moves to a temp file instead (see `preparePathsFile`/`buildArgs`).
const PATHS_ARG_THRESHOLD = 200;

// Mirrors `config.DEFAULT_REQUEST_TIMEOUT_S` / `DEFAULT_ATTEMPTS_PER_MODEL` and
// `ai_service.BACKOFF_MAX_SECONDS` — used to size the child-process timeout below from the
// engine's own retry budget rather than a guessed constant.
const DEFAULT_REQUEST_TIMEOUT_S = 300;
const DEFAULT_ATTEMPTS_PER_MODEL = 5;
const MAX_BACKOFF_S = 60;
// Extra headroom over the computed worst case, and a floor so a short custom ladder never
// yields an unreasonably tight timeout.
const CHILD_TIMEOUT_SAFETY_MULTIPLIER = 1.5;
const CHILD_TIMEOUT_FLOOR_MS = 10 * 60_000;
// Grace period between SIGTERM and SIGKILL when a timed-out engine doesn't exit on its own.
const SIGKILL_GRACE_MS = 5_000;

// Forces UTF-8 I/O on the Python interpreter regardless of the host locale, so the engine's
// NDJSON stream decodes consistently across OSes (notably Windows, where the default code page
// otherwise mangles non-ASCII finding text).
const PYTHON_UTF8_FLAG = ['-X', 'utf8'];

// Consecutive start/exit failures before `run()` short-circuits instead of spawning again.
const FAILURE_THRESHOLD = 3;
// How long that short-circuit lasts after the threshold is hit.
const FAILURE_COOLDOWN_MS = 60_000;
// Minimum spacing between the end of one run and the start of the next.
const MIN_RUN_INTERVAL_MS = 2_000;

export interface ReviewRequest {
  repoRoot: string;
  /** Repository-relative paths to restrict the diff to; empty reviews every unstaged change. */
  paths: string[];
  /** Review what `source` adds on top of `target` instead of the unstaged changes. */
  branches?: { source: string; target: string };
  settings: ReviewSettings;
  apiKey: string;
}

export interface ReviewOutcome {
  /** False when the run was cancelled before the engine reported a result. */
  completed: boolean;
  exitCode: number;
}

function buildArgs(request: ReviewRequest, pathsFile: string | undefined): string[] {
  const args = request.branches
    ? ['--scope', 'branch', '--base', request.branches.target, '--head', request.branches.source]
    : ['--scope', REVIEW_SCOPE];
  args.push('--repo-root', request.repoRoot);
  if (pathsFile) {
    args.push('--paths-file', pathsFile);
  } else {
    for (const relativePath of request.paths) {
      args.push('--path', relativePath);
    }
  }
  return args;
}

/**
 * Write `paths` to a temp file and return its path, or `undefined` when there are few enough
 * to pass as individual `--path` arguments.
 *
 * A long `--path` list per entry risks the OS's command-line length limit; a temp file has no
 * such ceiling. `local_review.py` reads it back with `--paths-file`.
 */
async function preparePathsFile(paths: string[]): Promise<string | undefined> {
  if (paths.length <= PATHS_ARG_THRESHOLD) {
    return undefined;
  }
  const file = path.join(os.tmpdir(), `fussy-review-paths-${process.pid}-${Date.now()}.txt`);
  await fs.promises.writeFile(file, paths.join('\n'), 'utf8');
  return file;
}

/** Best-effort cleanup shared by both places `run()` can bail out; a leftover temp file is harmless. */
function cleanupPathsFile(pathsFile: string | undefined): void {
  if (pathsFile) {
    fs.promises.unlink(pathsFile).catch(() => {
      // Best-effort cleanup; a leftover temp file is harmless.
    });
  }
}

/**
 * How long one review may run before it is treated as hung and killed.
 *
 * Derived from the engine's own retry budget (`config.py`/`ai_service.py`): every model in the
 * ladder gets `attemptsPerModel` tries at up to `requestTimeoutSeconds` each before the engine
 * gives up on one agent/chunk call, plus backoff between passes. This must stay comfortably
 * above that worst case, or a legitimately slow-but-progressing review gets killed for no
 * reason.
 */
function childTimeoutMs(settings: ReviewSettings): number {
  const requestTimeoutS = settings.requestTimeoutSeconds > 0 ? settings.requestTimeoutSeconds : DEFAULT_REQUEST_TIMEOUT_S;
  const attemptsPerModel = settings.attemptsPerModel > 0 ? settings.attemptsPerModel : DEFAULT_ATTEMPTS_PER_MODEL;
  const ladderSize = Math.max(1, MODEL_CATALOG[settings.provider]?.length ?? 1);
  const maxAttempts = attemptsPerModel * ladderSize;
  const worstCaseSingleTaskMs = (maxAttempts * requestTimeoutS + attemptsPerModel * MAX_BACKOFF_S) * 1000;
  return Math.max(CHILD_TIMEOUT_FLOOR_MS, worstCaseSingleTaskMs * CHILD_TIMEOUT_SAFETY_MULTIPLIER);
}

/**
 * Split a byte stream into whole lines, holding a partial trailing line for the next chunk.
 *
 * A finding-heavy `agent_finished` event easily exceeds one pipe read, so a naive
 * per-chunk `JSON.parse` would fail on exactly the events that matter most.
 */
function lineSplitter(onLine: (line: string) => void): (chunk: Buffer) => void {
  let buffer = '';
  return (chunk: Buffer) => {
    buffer += chunk.toString('utf8');
    let newline = buffer.indexOf('\n');
    while (newline !== -1) {
      onLine(buffer.slice(0, newline));
      buffer = buffer.slice(newline + 1);
      newline = buffer.indexOf('\n');
    }
  };
}

export class ReviewRunner {
  private child: ChildProcess | undefined;
  // Circuit breaker (Finding 6): a broken Python environment fails every launch, and there is
  // no point paying a full timeout to rediscover that on every attempt.
  private consecutiveFailures = 0;
  private lastFailureAt = 0;
  // Rate limit (Finding 7): guards against a user re-triggering a review immediately after
  // the previous one finished.
  private lastRunFinishedAt = 0;

  constructor(private readonly log: vscode.LogOutputChannel) {}

  get isRunning(): boolean {
    return this.child !== undefined;
  }

  /** Record the outcome of a launch/run for the circuit breaker; a user cancellation counts as neither. */
  private recordOutcome(success: boolean): void {
    if (success) {
      this.consecutiveFailures = 0;
    } else {
      this.consecutiveFailures += 1;
      this.lastFailureAt = Date.now();
    }
  }

  private handleLine(line: string, onEvent: (event: ReviewEvent) => void): void {
    const trimmed = line.trim();
    if (!trimmed) {
      return;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      // Anything an SDK prints to stdout lands here; log it rather than failing the run.
      this.log.warn(`Ignoring non-JSON line from the engine: ${trimmed.slice(0, 200)}`);
      return;
    }
    if (isReviewEvent(parsed)) {
      onEvent(parsed);
    } else {
      this.log.warn(`Ignoring unrecognised engine event: ${trimmed.slice(0, 200)}`);
    }
  }

  cancel(): void {
    if (!this.child) {
      return;
    }
    this.log.info('Cancelling the running review.');
    // SIGTERM, not SIGKILL: the engine's worker threads get to unwind, and an in-flight
    // provider request is abandoned rather than leaving a half-written stdout line.
    this.child.kill('SIGTERM');
  }

  /**
   * Run one review to completion, reporting events as they arrive.
   *
   * Resolves rather than rejecting on a failed run: the engine reports its own failures as
   * `run_failed` events, which the caller has already surfaced by the time this returns.
   */
  async run(
    env: PythonEnv,
    request: ReviewRequest,
    token: vscode.CancellationToken,
    onEvent: (event: ReviewEvent) => void,
  ): Promise<ReviewOutcome> {
    if (this.child) {
      throw new Error('A review is already running.');
    }
    // Circuit breaker: short-circuit while the environment is still within its cooldown
    // window instead of paying a full timeout to rediscover the same failure.
    if (
      this.consecutiveFailures >= FAILURE_THRESHOLD &&
      Date.now() - this.lastFailureAt < FAILURE_COOLDOWN_MS
    ) {
      throw new Error('Review engine has failed repeatedly; please check your Python environment.');
    }
    // Rate limit: refuse to start again immediately after the previous run finished.
    if (this.lastRunFinishedAt !== 0 && Date.now() - this.lastRunFinishedAt < MIN_RUN_INTERVAL_MS) {
      throw new Error('Please wait a moment before starting another review.');
    }

    const pathsFile = await preparePathsFile(request.paths);
    const args = [...PYTHON_UTF8_FLAG, path.join(env.scriptsDir, 'local_review.py'), ...buildArgs(request, pathsFile)];
    this.log.info(
      request.branches
        ? `Reviewing ${request.branches.source} → ${request.branches.target} in ${request.repoRoot}`
        : `Reviewing unstaged changes in ${request.repoRoot}`,
    );
    this.log.debug(`$ ${env.executable} ${args.join(' ')}`);

    let child: ChildProcessWithoutNullStreams;
    try {
      child = spawn(env.executable, args, {
        cwd: request.repoRoot,
        env: buildEnv(request.settings, request.apiKey, env.scriptsDir),
      });
    } catch (error) {
      // spawn() can throw synchronously (e.g. ENOENT on some platforms) instead of returning a
      // ChildProcess whose 'error' event we could listen for below. Reuse that same failure path
      // — log, emit `run_failed`, record the outcome — rather than letting this escape uncaught.
      const message = error instanceof Error ? error.message : String(error);
      this.log.error(`Could not start ${env.executable}: ${message}`);
      onEvent({ event: 'run_failed', error: `Could not start ${env.executable}: ${message}` });
      this.recordOutcome(false);
      this.lastRunFinishedAt = Date.now();
      cleanupPathsFile(pathsFile);
      return { completed: true, exitCode: -1 };
    }
    this.child = child;

    let cancelledByUser = false;
    const cancellation = token.onCancellationRequested(() => {
      cancelledByUser = true;
      this.cancel();
    });
    let sawResult = false;

    // Guard against a hung engine (stuck provider call, deadlock, infinite loop): kill it
    // rather than leaking the process and blocking the user from starting another review.
    let timedOut = false;
    let killTimer: NodeJS.Timeout | undefined;
    const timeoutMs = childTimeoutMs(request.settings);
    const timeoutTimer = setTimeout(() => {
      timedOut = true;
      this.log.warn(`Review engine did not finish within ${Math.round(timeoutMs / 1000)}s; terminating it.`);
      child.kill('SIGTERM');
      killTimer = setTimeout(() => child.kill('SIGKILL'), SIGKILL_GRACE_MS);
    }, timeoutMs);

    child.stdout.on(
      'data',
      lineSplitter((line) =>
        this.handleLine(line, (event) => {
          if (event.event === 'run_finished' || event.event === 'run_failed') {
            sawResult = true;
          }
          onEvent(event);
        }),
      ),
    );
    child.stderr.on(
      'data',
      lineSplitter((line) => {
        if (line.trim()) {
          this.log.appendLine(line);
        }
      }),
    );

    try {
      const exitCode = await new Promise<number>((resolve) => {
        child.on('error', (error) => {
          // Logged as well as surfaced as an event: a process that fails to start
          // (executable not found, permission denied) must not have its details
          // disappear if nothing is listening for the event.
          this.log.error(`Could not start ${env.executable}: ${error.message}`);
          onEvent({ event: 'run_failed', error: `Could not start ${env.executable}: ${error.message}` });
          sawResult = true;
          resolve(-1);
        });
        child.on('close', (code) => {
          // Logged unconditionally, independent of whether a `run_failed` event was also
          // emitted, so a crash that somehow bypasses the event handler still leaves a trace.
          // `code` is `null` when the process was killed by a signal rather than exiting
          // normally, which is falsy but not the same as a clean `0` exit.
          const exitedWithError = code !== null && code !== 0;
          if (exitedWithError) {
            this.log.warn(`Review engine exited with code ${code}.`);
          }
          if (timedOut && !sawResult) {
            onEvent({
              event: 'run_failed',
              error: `Review engine timed out after ${Math.round(timeoutMs / 1000)}s and was terminated.`,
            });
            sawResult = true;
          }
          resolve(code ?? -1);
        });
      });
      if (!cancelledByUser) {
        this.recordOutcome(exitCode === 0 && !timedOut);
      }
      return { completed: sawResult, exitCode };
    } finally {
      clearTimeout(timeoutTimer);
      if (killTimer) {
        clearTimeout(killTimer);
      }
      cleanupPathsFile(pathsFile);
      cancellation.dispose();
      this.child = undefined;
      this.lastRunFinishedAt = Date.now();
    }
  }
}
