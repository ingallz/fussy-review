/**
 * The Fix Prompt view: the whole run folded into one prompt, ready to paste into a coding agent.
 *
 * This is the extension's only output for findings. Diagnostics were dropped deliberately —
 * reading squiggles one at a time is the slow way to act on a review, and the prompt hands the
 * complete work list to an agent in a single paste.
 */

import * as vscode from 'vscode';

import type { FindingsStore } from './findings-store';
import { renderFixPromptHtml } from './fix-prompt-view-html';

function nonce(): string {
  return Array.from({ length: 32 }, () => Math.floor(Math.random() * 36).toString(36)).join('');
}

export class FixPromptViewProvider implements vscode.WebviewViewProvider, vscode.Disposable {
  static readonly viewType = 'fussyReview.fixPrompt';

  private view: vscode.WebviewView | undefined;
  private readonly disposables: vscode.Disposable[] = [];
  private running = false;

  constructor(private readonly store: FindingsStore) {
    this.disposables.push(store.onFindingsChanged(() => void this.push()));
  }

  private async push(): Promise<void> {
    if (!this.view?.visible) {
      return; // a hidden webview drops messages; `ready` re-requests state when it returns
    }
    await this.view.webview.postMessage({
      type: 'state',
      prompt: this.store.fixPrompt,
      total: this.store.total,
      running: this.running,
    });
  }

  private async handle(message: unknown): Promise<void> {
    if (typeof message !== 'object' || message === null) {
      return;
    }
    if ((message as { type?: unknown }).type !== 'copy' || !this.store.fixPrompt) {
      return;
    }
    await vscode.env.clipboard.writeText(this.store.fixPrompt);
    await this.view?.webview.postMessage({ type: 'copied' });
  }

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    view.webview.options = { enableScripts: true, localResourceRoots: [] };
    view.webview.html = renderFixPromptHtml(nonce());
    this.disposables.push(
      view.webview.onDidReceiveMessage((message) => void this.handle(message)),
      view.onDidChangeVisibility(() => void this.push()),
    );
  }

  setRunning(running: boolean): void {
    this.running = running;
    void this.push();
  }

  dispose(): void {
    vscode.Disposable.from(...this.disposables).dispose();
  }
}
