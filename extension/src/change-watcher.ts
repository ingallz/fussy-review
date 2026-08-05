/**
 * Keeps the current set of unstaged changes up to date, without ever running a review.
 *
 * This is the "monitor" half of the extension: the tree and the status bar always show what
 * would be reviewed if you asked, and asking stays an explicit action. Nothing here spends a
 * model call.
 */

import * as vscode from 'vscode';

import { resolveRepoRoot, unstagedChanges, type ChangedFile } from './git';

/**
 * Long enough that a burst of saves, a branch switch, or a formatter rewriting a file
 * collapses into one `git diff`; short enough to feel immediate.
 */
const REFRESH_DEBOUNCE_MS = 400;

/** Explicit field-by-field equality, so a new `ChangedFile` field must be added here to affect it. */
function changedFilesEqual(a: readonly ChangedFile[], b: readonly ChangedFile[]): boolean {
  return (
    a.length === b.length &&
    a.every(
      (file, i) =>
        file.path === b[i].path &&
        file.added === b[i].added &&
        file.removed === b[i].removed &&
        file.untracked === b[i].untracked &&
        file.tooLarge === b[i].tooLarge,
    )
  );
}

export class ChangeWatcher implements vscode.Disposable {
  private readonly filesChanged = new vscode.EventEmitter<void>();
  // Disposed via `dispose()`, but only ever called because the caller (see `extension.ts`)
  // registers this instance in `context.subscriptions`; this class does not register itself.
  private readonly disposables: vscode.Disposable[] = [];
  private timer: NodeJS.Timeout | undefined;
  private files: ChangedFile[] = [];
  private root = '';
  private refreshing = false;
  private refreshAgain = false;

  readonly onFilesChanged = this.filesChanged.event;

  constructor(private readonly log: vscode.LogOutputChannel) {}

  get repoRoot(): string {
    return this.root;
  }

  get changedFiles(): readonly ChangedFile[] {
    return this.files;
  }

  private async refreshNow(): Promise<void> {
    if (!this.root) {
      return;
    }
    // A refresh triggered while one is in flight is remembered rather than run
    // concurrently, so a save storm cannot pile up overlapping `git diff` calls.
    if (this.refreshing) {
      this.refreshAgain = true;
      return;
    }
    this.refreshing = true;
    try {
      do {
        this.refreshAgain = false;
        const files = await unstagedChanges(this.root);
        if (!changedFilesEqual(files, this.files)) {
          this.files = files;
          this.filesChanged.fire();
        }
      } while (this.refreshAgain);
    } catch (error) {
      this.log.warn(`Could not read unstaged changes: ${String(error)}`);
    } finally {
      this.refreshing = false;
    }
  }

  private schedule(): void {
    if (this.timer) {
      clearTimeout(this.timer);
    }
    this.timer = setTimeout(() => {
      this.timer = undefined;
      void this.refreshNow();
    }, REFRESH_DEBOUNCE_MS);
  }

  /**
   * Start watching `folder`'s repository.
   *
   * Watching the workspace covers edits and new files; watching `.git/index` is what catches
   * staging, unstaging, and branch switches, which change the unstaged set without touching
   * any file in the tree.
   */
  async start(folder: vscode.WorkspaceFolder): Promise<void> {
    this.root = await resolveRepoRoot(folder.uri.fsPath);
    this.log.info(`Watching unstaged changes in ${this.root}`);

    const workspaceWatcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(folder, '**/*'));
    const indexWatcher = vscode.workspace.createFileSystemWatcher(
      new vscode.RelativePattern(vscode.Uri.file(this.root), '.git/{index,HEAD}'),
    );
    for (const watcher of [workspaceWatcher, indexWatcher]) {
      this.disposables.push(
        watcher,
        watcher.onDidCreate(() => this.schedule()),
        watcher.onDidChange(() => this.schedule()),
        watcher.onDidDelete(() => this.schedule()),
      );
    }

    await this.refreshNow();
  }

  /** Force a refresh now, for the cases a watcher cannot see (an external `git` command). */
  async refresh(): Promise<void> {
    await this.refreshNow();
  }

  dispose(): void {
    if (this.timer) {
      clearTimeout(this.timer);
    }
    vscode.Disposable.from(...this.disposables).dispose();
    this.filesChanged.dispose();
  }
}
