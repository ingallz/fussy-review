/**
 * One review, start to finish: everything between a command being invoked and the findings
 * being on screen.
 *
 * Holds the pieces a run needs — interpreter, credentials, repository — so the command
 * handlers stay a one-line description of what to review.
 */

import * as vscode from 'vscode';

import type { AgentProgressStore } from './agent-progress';
import type { AgentsViewProvider } from './agents-view';
import type { ChangeWatcher } from './change-watcher';
import { resolveApiKey } from './credentials';
import type { FindingsStore } from './findings-store';
import type { FixPromptViewProvider } from './fix-prompt-view';
import { SEVERITIES, type ReviewEvent } from './protocol';
import { DependencyError, ensureDependencies, resolvePythonEnv, type PythonEnv } from './python-env';
import { ReviewRunner, type ReviewRequest } from './review-runner';
import { readSettings, type ReviewSettings } from './settings';
import type { ReviewStatusBar } from './status-bar';

export interface SessionTargets {
  store: FindingsStore;
  fixPromptView: FixPromptViewProvider;
  statusBar: ReviewStatusBar;
  watcher: ChangeWatcher;
  progress: AgentProgressStore;
  agentsView: AgentsViewProvider;
}

/** Best a caught value can tell us, whether it's a real `Error` or something else entirely. */
function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** Log `message` and show it to the user, both prefixed the same way across this class. */
function reportError(log: vscode.LogOutputChannel, message: string): void {
  log.error(message);
  void vscode.window.showErrorMessage(`Fussy Review: ${message}`);
}

export class ReviewSession {
  private readonly runner: ReviewRunner;
  private readonly resolveApiKey: typeof resolveApiKey;
  private readonly readSettings: typeof readSettings;

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly targets: SessionTargets,
    private readonly log: vscode.LogOutputChannel,
    runner?: ReviewRunner,
    apiKeyResolver: typeof resolveApiKey = resolveApiKey,
    settingsProvider: typeof readSettings = readSettings,
  ) {
    this.runner = runner ?? new ReviewRunner(log);
    this.resolveApiKey = apiKeyResolver;
    this.readSettings = settingsProvider;
  }

  get isRunning(): boolean {
    return this.runner.isRunning;
  }

  private applyEvent(event: ReviewEvent): void {
    const { store, statusBar, progress } = this.targets;
    // One timestamp per event, so an agent's elapsed time is measured against when the engine
    // said it started rather than when each render happened to run.
    const now = Date.now();
    switch (event.event) {
      case 'run_started':
        store.startRun({
          provider: event.provider,
          model: event.model,
          chunks: event.chunks,
          failures: 0,
          quotaExhausted: 0,
          finished: false,
        });
        progress.setChunks(event.chunks);
        this.targets.agentsView.setRunModel(event.model, event.rpm);
        this.log.info(
          `${event.provider} · ${event.model} · ${event.chunks} chunk(s) · ${event.agents} agent(s)` +
            (event.rpm > 0 ? ` · ${event.rpm} req/min (~${Math.round(60 / event.rpm)}s apart)` : ''),
        );
        break;
      case 'agent_started':
        statusBar.agentStarted(event.agent);
        progress.started(event.agent, now);
        break;
      case 'agent_throttled':
        progress.throttled(event.agent, { seconds: event.seconds, model: event.model, now });
        break;
      case 'agent_attempt':
        progress.attempt(event.agent, { number: event.attempt, total: event.maxAttempts, model: event.model });
        break;
      case 'agent_finished':
        statusBar.agentEnded(event.agent);
        progress.finished(event.agent, { kept: event.kept, reported: event.reported, now });
        store.add(event.findings, event.fixPrompt);
        break;
      case 'agent_failed':
        statusBar.agentEnded(event.agent);
        progress.failed(event.agent, { error: event.error, exhausted: event.quotaExhausted, now });
        this.log.error(`${event.agent}: ${event.error}`);
        break;
      case 'run_finished':
        store.finishRun(event.fixPrompt, event.failures, event.quotaExhausted);
        break;
      case 'run_failed':
        this.log.error(event.error);
        void vscode.window.showErrorMessage(`Fussy Review: ${event.error}`);
        break;
      case 'note':
        this.log.info(event.message);
        break;
      default:
        break;
    }
  }

  private reportOutcome(subject: string): void {
    const { store } = this.targets;
    const summary = store.summary;
    if (!summary?.finished) {
      return;
    }
    if (store.total === 0) {
      void vscode.window.showInformationMessage(`Fussy Review: no findings in ${subject}.`);
    } else {
      const counts = store.countBySeverity();
      const breakdown = SEVERITIES.filter((severity) => counts[severity])
        .map((severity) => `${counts[severity]} ${severity}`)
        .join(', ');
      this.log.info(`${store.total} finding(s): ${breakdown}`);
    }
    if (summary.quotaExhausted) {
      void vscode.window.showWarningMessage(
        `Fussy Review: ${summary.quotaExhausted} agent(s) ran out of retries across every fallback model. This review may be incomplete.`,
      );
    }
  }

  /** Everything checkable before a single model call, so a misconfiguration costs nothing. */
  private async prepare(settings: ReviewSettings): Promise<{ env: PythonEnv; apiKey: string } | undefined> {
    let env: PythonEnv | undefined;
    try {
      env = await resolvePythonEnv(this.context, settings.pythonPath, this.log);
      env = await ensureDependencies(this.context, env, settings.provider, settings.pythonPath, this.log);
    } catch (error) {
      reportError(this.log, error instanceof DependencyError ? error.message : String(error));
      return undefined;
    }
    if (!env) {
      return undefined; // the user declined the dependency install
    }

    let apiKey: string | undefined;
    try {
      apiKey = await this.resolveApiKey(this.context, settings.provider);
    } catch (error) {
      reportError(this.log, `Could not resolve an API key: ${errorMessage(error)}`);
      return undefined;
    }
    return apiKey === undefined ? undefined : { env, apiKey };
  }

  cancel(): void {
    this.runner.cancel();
  }

  /**
   * Review the unstaged changes the watcher is tracking, optionally narrowed to `paths`.
   *
   * The repository comes from the watcher rather than being resolved again, so the review can
   * only ever cover the changes the UI is already showing.
   */
  async review(paths: string[] = []): Promise<void> {
    if (this.runner.isRunning) {
      void vscode.window.showWarningMessage('Fussy Review is already running. Cancel it first.');
      return;
    }

    const repoRoot = this.targets.watcher.repoRoot;
    if (!repoRoot) {
      void vscode.window.showErrorMessage('Fussy Review needs an open folder inside a git repository.');
      return;
    }

    // Refreshed first so "nothing to review" reflects the tree the user is looking at.
    await this.targets.watcher.refresh();
    const tracked = this.targets.watcher.changedFiles;
    const pathSet = new Set(paths);
    const inScope = paths.length > 0 ? tracked.filter((file) => pathSet.has(file.path)) : tracked;
    if (inScope.length === 0) {
      void vscode.window.showInformationMessage(
        paths.length > 0
          ? 'Fussy Review: that file has no unstaged changes.'
          : 'Fussy Review: nothing to review — no unstaged changes.',
      );
      return;
    }

    await this.execute(
      { repoRoot, paths },
      `${inScope.length} file(s) with unstaged changes`,
      'your unstaged changes',
    );
  }

  /** Review what `source` adds on top of `target` — the same diff a merge request shows. */
  async reviewBranches(source: string, target: string): Promise<void> {
    if (this.runner.isRunning) {
      void vscode.window.showWarningMessage('Fussy Review is already running. Cancel it first.');
      return;
    }
    const repoRoot = this.targets.watcher.repoRoot;
    if (!repoRoot) {
      void vscode.window.showErrorMessage('Fussy Review needs an open folder inside a git repository.');
      return;
    }
    const label = `${source} → ${target}`;
    await this.execute({ repoRoot, paths: [], branches: { source, target } }, label, label);
  }

  private async execute(
    scope: Pick<ReviewRequest, 'repoRoot' | 'paths' | 'branches'>,
    title: string,
    subject: string,
  ): Promise<void> {
    // Read once and reused for the whole run, so a setting changed mid-review cannot leave
    // the interpreter and the diff budget resolved from different configurations.
    const settings = this.readSettings();
    const prepared = await this.prepare(settings);
    if (!prepared) {
      return;
    }

    // Reset before the engine speaks, so the sidebar shows five idle rows the moment the run
    // starts rather than the previous run's results until the first agent reports.
    this.targets.progress.reset(settings.agents);
    this.targets.agentsView.setRunning(true);
    this.targets.fixPromptView.setRunning(true);
    await vscode.commands.executeCommand('setContext', 'fussyReview.running', true);
    this.targets.statusBar.setRunning(true);

    try {
      await vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: `Fussy Review: ${title}`,
          cancellable: true,
        },
        async (progress, token) => {
          const outcome = await this.runner.run(
            prepared.env,
            { ...scope, settings, apiKey: prepared.apiKey },
            token,
            (event) => {
              this.applyEvent(event);
              if (event.event === 'agent_started') {
                progress.report({ message: `${event.agent} (${event.index}/${event.total})` });
              }
            },
          );
          if (!outcome.completed && !token.isCancellationRequested) {
            void vscode.window.showErrorMessage(
              `Fussy Review: the engine exited with code ${outcome.exitCode} without reporting a result. See the log for details.`,
            );
          }
        },
      );
    } catch (error) {
      // The runner can reject before spawning anything at all (already running, circuit
      // breaker open, rate-limited) — surface that the same way a mid-run failure is surfaced,
      // rather than letting it fall out as an unhandled rejection.
      reportError(this.log, errorMessage(error));
    } finally {
      // Cancelling kills the engine mid-request, so agents left mid-flight get no closing event
      // and would otherwise spin in the sidebar forever.
      this.targets.progress.settle();
      this.targets.agentsView.setRunning(false);
      this.targets.fixPromptView.setRunning(false);
      this.targets.statusBar.setRunning(false);
      await vscode.commands.executeCommand('setContext', 'fussyReview.running', false);
    }

    this.reportOutcome(subject);
  }
}
