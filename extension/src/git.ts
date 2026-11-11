/**
 * The little git the extension needs for itself.
 *
 * The engine builds the diff it reviews; this module answers the two questions the UI has
 * before any review runs — which repository am I in, and what is currently unstaged.
 */

import { execFile } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import * as vscode from 'vscode';

/** Mirrors `local_diff._MAX_UNTRACKED_BYTES`: past this the engine skips the file. */
const MAX_UNTRACKED_BYTES = 200_000;

/** Caps concurrent `fs.promises.stat` calls so a repo with thousands of untracked files can't exhaust file descriptors. */
const CONCURRENT_STAT_LIMIT = 50;

/** Bounds each untracked-file `stat` call so a slow/network filesystem can't hang the whole refresh. */
const STAT_TIMEOUT_MS = 5_000;

export interface ChangedFile {
  /** Repository-relative, forward-slashed — the form git and the engine both use. */
  path: string;
  added: number;
  removed: number;
  untracked: boolean;
  /** True when the engine will skip this file, so the tree does not promise a review of it. */
  tooLarge: boolean;
}

function git(args: string[], cwd: string): Promise<string> {
  return new Promise((resolve, reject) => {
    // Diffs of a large working tree comfortably exceed the default 1 MB buffer.
    execFile('git', args, { cwd, maxBuffer: 32 * 1024 * 1024, timeout: 30_000 }, (error, stdout, stderr) => {
      if (error) {
        const trimmedStderr = stderr.trim();
        reject(new Error(trimmedStderr ? `${error.message}: ${trimmedStderr}` : error.message));
        return;
      }
      resolve(stdout);
    });
  });
}

/**
 * Parse `git diff --numstat -z` into per-file line counts.
 *
 * `-z` emits `added\tremoved\tpath\0` per entry. A binary file reports `-` for both counts,
 * which becomes zero here: there are no lines to review either way.
 */
function parseNumstat(output: string): ChangedFile[] {
  const files: ChangedFile[] = [];
  for (const entry of output.split('\0')) {
    if (!entry) {
      continue;
    }
    const [added, removed, ...rest] = entry.split('\t');
    const filePath = rest.join('\t');
    if (!filePath) {
      continue;
    }
    files.push({
      path: filePath,
      added: Number.parseInt(added, 10) || 0,
      removed: Number.parseInt(removed, 10) || 0,
      untracked: false,
      tooLarge: false,
    });
  }
  return files;
}

/**
 * `fs.promises.stat` with a hard deadline.
 *
 * `stat` has no built-in timeout, so a slow or unresponsive filesystem (a network drive, a
 * stalled mount) can hang indefinitely. That would block the whole `unstagedChanges` call, not
 * just the one file, so every call here is bounded.
 */
function statWithTimeout(filePath: string, timeoutMs: number): Promise<fs.Stats> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`stat timed out after ${timeoutMs}ms: ${filePath}`)), timeoutMs);
    fs.promises.stat(filePath).then(
      (stats) => {
        clearTimeout(timer);
        resolve(stats);
      },
      (error: unknown) => {
        clearTimeout(timer);
        reject(error);
      },
    );
  });
}

async function untrackedFiles(repoRoot: string): Promise<ChangedFile[]> {
  const output = await git(['ls-files', '--others', '--exclude-standard', '-z'], repoRoot);
  const paths = output.split('\0').filter(Boolean);
  const stats: (number | undefined)[] = [];
  for (let i = 0; i < paths.length; i += CONCURRENT_STAT_LIMIT) {
    const chunk = paths.slice(i, i + CONCURRENT_STAT_LIMIT);
    const chunkStats = await Promise.all(
      chunk.map(async (filePath) => {
        try {
          return (await statWithTimeout(path.join(repoRoot, filePath), STAT_TIMEOUT_MS)).size;
        } catch {
          return undefined; // vanished between listing and stat, or the stat hung; nothing to review
        }
      }),
    );
    stats.push(...chunkStats);
  }
  const files: ChangedFile[] = [];
  for (const [i, filePath] of paths.entries()) {
    const size = stats[i];
    if (size === undefined) {
      continue;
    }
    files.push({ path: filePath, added: 0, removed: 0, untracked: true, tooLarge: size > MAX_UNTRACKED_BYTES });
  }
  return files;
}

export async function resolveRepoRoot(startDir: string): Promise<string> {
  const root = (await git(['rev-parse', '--show-toplevel'], startDir)).trim();
  if (!root) {
    throw new Error(`${startDir} is not inside a git repository.`);
  }
  return root;
}

/**
 * Every file the engine would review right now: unstaged edits to tracked files, plus files
 * git does not track yet.
 *
 * Deliberately the same set `local_diff.build_diff('unstaged', …)` produces, so the count
 * the UI shows and the diff the agents read cannot disagree.
 */
export async function unstagedChanges(repoRoot: string): Promise<ChangedFile[]> {
  const [tracked, untracked] = await Promise.all([
    git(['diff', '--numstat', '--no-renames', '-z'], repoRoot).then(parseNumstat),
    untrackedFiles(repoRoot),
  ]);
  return [...tracked, ...untracked].sort((a, b) => a.path.localeCompare(b.path));
}

/** Local and remote-tracking branches, most recently committed first, for picking what to compare. */
export async function listBranches(repoRoot: string): Promise<string[]> {
  const output = await git(
    ['for-each-ref', '--sort=-committerdate', '--format=%(refname:short)%09%(symref)', 'refs/heads', 'refs/remotes'],
    repoRoot,
  );
  // A symbolic ref such as `origin/HEAD` is an alias of another branch in the list, not a branch.
  return output
    .split('\n')
    .map((line) => line.split('\t'))
    .filter(([ref, symref]) => ref && !symref)
    .map(([ref]) => ref);
}

/**
 * The workspace folder a review should run in.
 *
 * Falls back to asking when several are open and none is implied by the active editor,
 * since reviewing the wrong repository silently would waste a full run of model calls.
 */
export async function pickWorkspaceFolder(): Promise<vscode.WorkspaceFolder | undefined> {
  const folders = vscode.workspace.workspaceFolders ?? [];
  if (folders.length === 0) {
    void vscode.window.showErrorMessage('Fussy Review needs an open folder inside a git repository.');
    return undefined;
  }
  if (folders.length === 1) {
    return folders[0];
  }
  const active = vscode.window.activeTextEditor?.document.uri;
  const implied = active ? vscode.workspace.getWorkspaceFolder(active) : undefined;
  return (
    implied ?? (await vscode.window.showWorkspaceFolderPick({ placeHolder: 'Which folder should Fussy Review review?' }))
  );
}

/** A repository-relative, forward-slashed path, which is the form git and the engine use. */
export function relativeToRepo(repoRoot: string, fileUri: vscode.Uri): string {
  return path.relative(repoRoot, fileUri.fsPath).split(path.sep).join('/');
}
