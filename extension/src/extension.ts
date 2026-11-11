/**
 * Extension entry point: builds the shared state and binds the commands to it.
 *
 * Everything runs against the local git repository — the unstaged changes, nothing else. No
 * GitHub token, no pull request, no network beyond the model provider. The reviewing itself is
 * the same Python engine the GitHub Action runs (see `.github/scripts/review_engine.py`).
 */

import * as vscode from 'vscode';

import { AgentProgressStore } from './agent-progress';
import { AgentsViewProvider } from './agents-view';
import { ChangeWatcher } from './change-watcher';
import { clearApiKey, promptForApiKey } from './credentials';
import { FindingsStore } from './findings-store';
import { FindingsTreeProvider } from './findings-view';
import { FixPromptViewProvider } from './fix-prompt-view';
import { listBranches, pickWorkspaceFolder, relativeToRepo } from './git';
import { DependencyError, installDependencies } from './python-env';
import { ReviewSession } from './review-session';
import { SettingsPanel } from './settings-panel';
import { PROVIDER_KEYS, type Provider } from './catalog';
import { readSettings } from './settings';
import { ReviewStatusBar } from './status-bar';

/** The provider currently selected in settings, with its display label looked up alongside it. */
function getCurrentProvider(): { provider: Provider; label: string } {
  const providerId = readSettings().provider;
  if (!PROVIDER_KEYS[providerId]) {
    throw new Error(`Invalid or missing provider in settings: ${providerId}`);
  }
  return { provider: providerId, label: PROVIDER_KEYS[providerId].label };
}

async function copyFixPrompt(store: FindingsStore): Promise<void> {
  if (!store.fixPrompt) {
    void vscode.window.showInformationMessage(
      store.total > 0
        ? 'Fussy Review: the fix-it prompt is only available once a review has finished.'
        : 'Fussy Review: no findings to build a fix-it prompt from.',
    );
    return;
  }
  await vscode.env.clipboard.writeText(store.fixPrompt);
  void vscode.window.showInformationMessage(
    `Fussy Review: fix-it prompt for ${store.total} finding(s) copied. Paste it into your AI coding agent.`,
  );
}

/** Review only the active file's unstaged changes, which is the cheapest useful run. */
async function reviewCurrentFile(session: ReviewSession, watcher: ChangeWatcher): Promise<void> {
  const document = vscode.window.activeTextEditor?.document;
  if (!document || document.uri.scheme !== 'file') {
    void vscode.window.showWarningMessage('Fussy Review: open a file on disk to review it.');
    return;
  }
  if (!watcher.repoRoot) {
    void vscode.window.showErrorMessage('Fussy Review needs an open folder inside a git repository.');
    return;
  }
  await session.review([relativeToRepo(watcher.repoRoot, document.uri)]);
}

/** Pick a source and a target branch, then review what the source adds — a merge request's diff. */
async function reviewBranches(session: ReviewSession, watcher: ChangeWatcher): Promise<void> {
  if (!watcher.repoRoot) {
    void vscode.window.showErrorMessage('Fussy Review needs an open folder inside a git repository.');
    return;
  }
  let branches: string[];
  try {
    branches = await listBranches(watcher.repoRoot);
  } catch (error) {
    void vscode.window.showErrorMessage(`Fussy Review: could not list branches: ${String(error)}`);
    return;
  }
  const source = await vscode.window.showQuickPick(branches, {
    title: 'Fussy Review: source branch (the changes to review)',
  });
  if (!source) {
    return;
  }
  const target = await vscode.window.showQuickPick(
    branches.filter((branch) => branch !== source),
    { title: `Fussy Review: target branch (${source} will merge into)` },
  );
  if (!target) {
    return;
  }
  await session.reviewBranches(source, target);
}

async function setApiKey(context: vscode.ExtensionContext): Promise<void> {
  const { provider, label } = getCurrentProvider();
  if (await promptForApiKey(context, provider)) {
    void vscode.window.showInformationMessage(
      `Fussy Review: ${label} API key saved to this editor's secret storage.`,
    );
  }
}

async function forgetApiKey(context: vscode.ExtensionContext): Promise<void> {
  const { provider, label } = getCurrentProvider();
  await clearApiKey(context, provider);
  void vscode.window.showInformationMessage(`Fussy Review: stored ${label} key removed.`);
}

async function installDependenciesCommand(
  context: vscode.ExtensionContext,
  log: vscode.LogOutputChannel,
): Promise<void> {
  const pythonPath = readSettings().pythonPath;
  try {
    const pythonExecutable = await vscode.window.withProgress(
      { location: vscode.ProgressLocation.Notification, title: 'Fussy Review: installing Python dependencies…' },
      () => installDependencies(context, pythonPath, log),
    );
    void vscode.window.showInformationMessage(`Fussy Review: dependencies installed into ${pythonExecutable}.`);
  } catch (error) {
    const message = error instanceof DependencyError ? error.message : String(error);
    log.error(message);
    void vscode.window.showErrorMessage(`Fussy Review: ${message}`);
  }
}

/**
 * Point the watcher at a repository.
 *
 * Failure is not an error dialog: an editor is often opened on a folder that is not a git
 * repository at all, and the extension simply has nothing to watch there.
 */
async function startWatching(watcher: ChangeWatcher, log: vscode.LogOutputChannel): Promise<void> {
  const folder = await pickWorkspaceFolder();
  if (!folder) {
    return;
  }
  try {
    await watcher.start(folder);
  } catch (error) {
    log.info(`Not watching ${folder.uri.fsPath}: ${String(error)}`);
  }
}

export function activate(context: vscode.ExtensionContext): void {
  const outputChannel = vscode.window.createOutputChannel('Fussy Review', { log: true });
  const store = new FindingsStore();
  const watcher = new ChangeWatcher(outputChannel);
  const findingsTreeProvider = new FindingsTreeProvider(store, watcher);
  const statusBar = new ReviewStatusBar(store, watcher);
  const progress = new AgentProgressStore();
  const agentsView = new AgentsViewProvider(progress, outputChannel);
  const fixPromptView = new FixPromptViewProvider(store);
  const session = new ReviewSession(
    context,
    { store, statusBar, watcher, progress, agentsView, fixPromptView },
    outputChannel,
  );

  const findingsTreeView = vscode.window.createTreeView('fussyReview.findings', {
    treeDataProvider: findingsTreeProvider,
    showCollapseAll: true,
  });

  const syncFindingsAndChangesContext = () => {
    void vscode.commands.executeCommand('setContext', 'fussyReview.hasFindings', store.total > 0);
    void vscode.commands.executeCommand('setContext', 'fussyReview.hasChanges', watcher.changedFiles.length > 0);
  };

  const registerCommand = (name: string, handler: (...args: never[]) => unknown) =>
    vscode.commands.registerCommand(name, handler);

  context.subscriptions.push(
    outputChannel,
    store,
    watcher,
    findingsTreeProvider,
    statusBar,
    findingsTreeView,
    progress,
    agentsView,
    fixPromptView,
    // `retainContextWhenHidden` on both: the run's outcome should still be on screen after
    // switching away and back, rather than being rebuilt empty.
    vscode.window.registerWebviewViewProvider(AgentsViewProvider.viewType, agentsView, {
      webviewOptions: { retainContextWhenHidden: true },
    }),
    vscode.window.registerWebviewViewProvider(FixPromptViewProvider.viewType, fixPromptView, {
      webviewOptions: { retainContextWhenHidden: true },
    }),
    store.onFindingsChanged(syncFindingsAndChangesContext),
    watcher.onFilesChanged(syncFindingsAndChangesContext),
    registerCommand('fussyReview.openSettings', () => SettingsPanel.show(context, outputChannel)),
    registerCommand('fussyReview.review', () => session.review()),
    registerCommand('fussyReview.reviewCurrentFile', () => reviewCurrentFile(session, watcher)),
    registerCommand('fussyReview.reviewBranches', () => reviewBranches(session, watcher)),
    registerCommand('fussyReview.refresh', () => watcher.refresh()),
    registerCommand('fussyReview.cancel', () => session.cancel()),
    registerCommand('fussyReview.clearFindings', () => store.clear()),
    registerCommand('fussyReview.copyFixPrompt', () => copyFixPrompt(store)),
    registerCommand('fussyReview.setApiKey', () => setApiKey(context)),
    registerCommand('fussyReview.clearApiKey', () => forgetApiKey(context)),
    registerCommand('fussyReview.installDependencies', () => installDependenciesCommand(context, outputChannel)),
    registerCommand('fussyReview.showLog', () => outputChannel.show()),
    // Not contributed to the palette: this is what the status bar item clicks through to.
    registerCommand('fussyReview.showFindings', () => vscode.commands.executeCommand('fussyReview.findings.focus')),
    // A folder added or removed can change which repository is the one worth watching.
    vscode.workspace.onDidChangeWorkspaceFolders(() => void startWatching(watcher, outputChannel)),
  );

  statusBar.activate();
  void startWatching(watcher, outputChannel).then(syncFindingsAndChangesContext);
}

export function deactivate(): void {
  // Everything is registered through `context.subscriptions`, which VS Code disposes for us.
}
