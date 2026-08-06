/**
 * The status bar item: how much is unstaged, and what the last review made of it.
 *
 * Idle it is a badge on the watcher — the changes waiting to be reviewed. Running, it names
 * the agent currently in flight, since a review spends nearly all its time waiting on a model
 * and a slow run would otherwise be indistinguishable from a stalled one.
 */

import * as vscode from 'vscode';

import type { ChangeWatcher } from './change-watcher';
import type { FindingsStore } from './findings-store';
import { SEVERITIES } from './protocol';

export class ReviewStatusBar implements vscode.Disposable {
  private readonly item = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 100);
  private readonly subscriptions: vscode.Disposable[];
  private activeAgents = new Set<string>();
  private running = false;

  constructor(
    private readonly store: FindingsStore,
    private readonly watcher: ChangeWatcher,
  ) {
    this.item.command = 'fussyReview.showFindings';
    const onFindings = store.onFindingsChanged(() => this.render());
    const onFiles = watcher.onFilesChanged(() => this.render());
    this.subscriptions = [onFindings, onFiles];
  }

  /** `$(error) 2 $(warning) 5` — omits severities with nothing in them. */
  private tallies(): string {
    const counts = this.store.countBySeverity();
    const icons = { blocker: 'error', warning: 'warning', nit: 'lightbulb' } as const;
    return SEVERITIES.filter((severity) => counts[severity])
      .map((severity) => `$(${icons[severity]}) ${counts[severity]}`)
      .join(' ');
  }

  private renderRunning(): void {
    const inFlight = [...this.activeAgents];
    let waitingOn: string;
    if (inFlight.length === 0) {
      waitingOn = 'starting…';
    } else if (inFlight.length === 1) {
      waitingOn = inFlight[0];
    } else {
      waitingOn = `${inFlight.length} agents`;
    }
    const tallies = this.tallies();
    this.item.text = `$(sync~spin) Review: ${waitingOn}${tallies ? ` · ${tallies}` : ''}`;
    const summary = this.store.summary;
    this.item.tooltip = summary
      ? `Reviewing unstaged changes with ${summary.provider} (${summary.model || 'default model'}).`
      : 'Reviewing unstaged changes.';
  }

  private renderIdle(): void {
    const changedCount = this.watcher.changedFiles.length;
    const summary = this.store.summary;

    if (summary?.finished && this.store.total > 0) {
      this.item.text = `$(checklist) Review: ${this.tallies()}`;
      this.item.tooltip = `${this.store.total} finding(s) from the last review. Click to open the Findings view.`;
    } else if (summary?.finished) {
      this.item.text = '$(pass) Review: clean';
      this.item.tooltip = 'The last review found nothing in your unstaged changes.';
    } else if (changedCount > 0) {
      this.item.text = `$(git-compare) ${changedCount} unstaged`;
      this.item.tooltip = `${changedCount} file(s) with unstaged changes. Click to open the Findings view and review them.`;
    } else {
      this.item.text = '$(git-compare) No unstaged changes';
      this.item.tooltip = 'Nothing to review yet.';
    }

    const hasFailures = Boolean(summary && summary.failures);
    const hasQuotaIssues = Boolean(summary && summary.quotaExhausted);
    if (summary && (hasFailures || hasQuotaIssues)) {
      this.item.tooltip += `\n${summary.failures} agent failure(s), ${summary.quotaExhausted} skipped on exhausted retries.`;
    }
  }

  private render(): void {
    if (this.running) {
      this.renderRunning();
    } else {
      this.renderIdle();
    }
    this.item.show();
  }

  agentStarted(agent: string): void {
    this.activeAgents.add(agent);
    this.render();
  }

  agentEnded(agent: string): void {
    this.activeAgents.delete(agent);
    this.render();
  }

  setRunning(running: boolean): void {
    this.running = running;
    if (!running) {
      this.activeAgents.clear();
    }
    this.render();
  }

  /** Draw for the first time, so the badge is present before anything has happened. */
  activate(): void {
    this.render();
  }

  dispose(): void {
    if (this.subscriptions) {
      vscode.Disposable.from(...this.subscriptions).dispose();
    }
    this.item.dispose();
  }
}
