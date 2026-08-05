/**
 * The Agents view: a webview docked in the sidebar showing each agent's live progress, plus the
 * one knob that changes how a run is paced.
 *
 * A webview rather than a tree because a tree cannot animate, and the point of this view is to
 * show that a run is alive while five agents sit waiting on a model.
 */

import * as vscode from 'vscode';

import { renderAgentsHtml } from './agents-view-html';
import type { AgentProgressStore } from './agent-progress';
import { readSettings, writeConcurrency } from './settings';

/**
 * Ceiling for the sidebar's parallelism slider. A single chunk only ever has
 * `REVIEW_AGENTS.length` agents to run, but a large diff splits into several chunks, each
 * contributing its own (chunk, agent) pairs to the same pool — so more than five can still
 * help. Kept in sync with `fussyReview.maxConcurrentAgents`'s `maximum` in package.json.
 */
const MAX_CONCURRENCY = 25;

function nonce(): string {
  const bytes = new Uint32Array(32);
  crypto.getRandomValues(bytes);
  // `% 36` biases low digits slightly (0-3 land a hair more often than 4-35), but with 32
  // random bytes behind it that is irrelevant for a CSP nonce — don't copy this pattern where
  // uniform distribution actually matters (e.g. session tokens).
  return Array.from(bytes, (b) => (b % 36).toString(36)).join('');
}

// The caller (see `extension.ts`) must push this provider into `context.subscriptions` so
// `dispose()` below actually runs on deactivation — this class only cleans up after itself once
// asked to.
export class AgentsViewProvider implements vscode.WebviewViewProvider, vscode.Disposable {
  static readonly viewType = 'fussyReview.agents';

  private view: vscode.WebviewView | undefined;
  private readonly disposables: vscode.Disposable[] = [];
  private running = false;
  // `undefined` means "not set yet" (before `setRunModel` runs), distinct from a real 0/''.
  private rpm: number | undefined = undefined;
  private primaryModel: string | undefined = undefined;

  constructor(
    private readonly progress: AgentProgressStore,
    private readonly log: vscode.LogOutputChannel,
  ) {
    this.disposables.push(progress.onDidChange(() => void this.push()));
  }

  private async push(): Promise<void> {
    if (!this.view?.visible) {
      return; // a hidden webview drops messages; `ready` re-requests state when it returns
    }
    try {
      await Promise.race([
        this.view.webview.postMessage({
          type: 'state',
          agents: this.progress.snapshot(),
          running: this.running,
          rpm: this.rpm,
          primaryModel: this.primaryModel,
          concurrency: Math.min(readSettings().maxConcurrentAgents, MAX_CONCURRENCY),
        }),
        new Promise((_, reject) => setTimeout(() => reject(new Error('postMessage timed out')), 5000)),
      ]);
    } catch (error) {
      // The view can be disposed between the visibility check above and the call landing, or the
      // webview's handler can be stuck — either way this is not fatal to the run, just a missed
      // UI update, so log and move on rather than letting `void this.push()` callers surface an
      // unhandled rejection.
      this.log.warn(`Failed to push state to the Agents view: ${String(error)}`);
    }
  }

  private async handle(message: unknown): Promise<void> {
    if (typeof message !== 'object' || message === null) {
      return;
    }
    const typed = message as { type?: unknown; value?: unknown };
    if (typed.type === 'ready') {
      await this.push();
      return;
    }
    if (typed.type === 'setConcurrency') {
      // Clamped here rather than trusted: the slider's bounds are presentation, not validation.
      const raw = typeof typed.value === 'number' ? Math.round(typed.value) : NaN;
      if (!Number.isFinite(raw)) {
        return;
      }
      const value = Math.min(Math.max(raw, 1), MAX_CONCURRENCY);
      await writeConcurrency(value);
      this.log.info(`Agents in parallel set to ${value}.`);
      await this.push();
    }
  }

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    view.webview.options = { enableScripts: true, localResourceRoots: [] };
    view.webview.html = renderAgentsHtml(nonce(), MAX_CONCURRENCY);
    this.disposables.push(
      view.webview.onDidReceiveMessage((message) => void this.handle(message)),
      // Becoming visible again is the one moment the view's state can be stale, since pushes
      // while hidden are dropped.
      view.onDidChangeVisibility(() => void this.push()),
    );
  }

  setRunning(running: boolean): void {
    this.running = running;
    void this.push();
  }

  /**
   * What the run starts from: the preferred model, and its requests-per-minute budget.
   *
   * The view needs both — the budget explains why agents queue, and the model is the baseline
   * that makes a fallback to a weaker one visible.
   */
  setRunModel(model: string, rpm: number): void {
    this.primaryModel = model;
    this.rpm = rpm;
    void this.push();
  }

  dispose(): void {
    vscode.Disposable.from(...this.disposables).dispose();
  }
}
