/**
 * The tree in the activity bar: the unstaged files, with their findings nested beneath.
 *
 * The same list serves both states. Before a review it is what would be reviewed; after one
 * it is the same files annotated with what the agents found. A file never appears or vanishes
 * because a review ran, which is what makes the count trustworthy at a glance.
 */

import * as path from 'path';
import * as vscode from 'vscode';

import type { ChangedFile } from './git';
import type { ChangeWatcher } from './change-watcher';
import type { FindingsStore } from './findings-store';
import { SEVERITIES, type Finding, type Severity } from './protocol';

const SEVERITY_ICONS: Record<Severity, vscode.ThemeIcon> = {
  blocker: new vscode.ThemeIcon('error', new vscode.ThemeColor('list.errorForeground')),
  warning: new vscode.ThemeIcon('warning', new vscode.ThemeColor('list.warningForeground')),
  nit: new vscode.ThemeIcon('lightbulb'),
};

const SEVERITY_RANK = Object.fromEntries(SEVERITIES.map((severity, i) => [severity, i])) as Record<Severity, number>;

/** `+12 −4`, or what the file is instead when line counts do not describe it. */
function describeChange(file: ChangedFile | undefined): string {
  if (!file) {
    return 'no longer changed';
  }
  if (file.tooLarge) {
    return 'new file · too large to review';
  }
  if (file.untracked) {
    return 'new file';
  }
  const parts = [file.added ? `+${file.added}` : '', file.removed ? `−${file.removed}` : ''].filter(Boolean);
  return parts.join(' ') || 'changed';
}

function describeFindings(findings: Finding[]): string {
  if (findings.length === 0) {
    return '';
  }
  const counts = SEVERITIES.map((severity) => ({
    severity,
    count: findings.filter((finding) => finding.severity === severity).length,
  })).filter((entry) => entry.count > 0);
  return counts.map((entry) => `${entry.count} ${entry.severity}`).join(', ');
}

class FileNode extends vscode.TreeItem {
  constructor(readonly relativePath: string, repoRoot: string, file: ChangedFile | undefined, findings: Finding[]) {
    super(
      path.basename(relativePath),
      findings.length > 0 ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.None,
    );
    const directory = path.dirname(relativePath);
    const location = directory === '.' ? '' : `${directory} · `;
    const summary = describeFindings(findings);
    this.description = `${location}${describeChange(file)}${summary ? ` · ${summary}` : ''}`;
    this.resourceUri = vscode.Uri.file(path.join(repoRoot, relativePath));
    this.tooltip = relativePath;
    this.contextValue = 'fussyReview.file';
    this.command = { command: 'vscode.open', title: 'Open File', arguments: [this.resourceUri] };
  }
}

class FindingNode extends vscode.TreeItem {
  constructor(readonly finding: Finding, repoRoot: string) {
    super(finding.review_comment.split('\n')[0].trim(), vscode.TreeItemCollapsibleState.None);
    const rule = finding.rule_id && finding.rule_id !== 'BEYOND' ? ` · ${finding.rule_id}` : '';
    this.description = `line ${finding.line} · ${finding.agent}${rule}`;
    this.iconPath = SEVERITY_ICONS[finding.severity];
    this.tooltip = new vscode.MarkdownString(finding.body);
    this.contextValue = 'fussyReview.finding';
    const uri = vscode.Uri.file(path.join(repoRoot, finding.path));
    const position = new vscode.Position(Math.max(finding.line - 1, 0), 0);
    this.command = {
      command: 'vscode.open',
      title: 'Open Finding',
      arguments: [uri, { selection: new vscode.Range(position, position) } satisfies vscode.TextDocumentShowOptions],
    };
  }
}

type Node = FileNode | FindingNode;

export class FindingsTreeProvider implements vscode.TreeDataProvider<Node>, vscode.Disposable {
  // Backing emitter for the VS Code-mandated `onDidChangeTreeData`; kept distinct from the
  // store's and watcher's own change emitters, which fire for unrelated reasons.
  private readonly treeChanged = new vscode.EventEmitter<void>();
  private readonly disposables: vscode.Disposable[];

  readonly onDidChangeTreeData = this.treeChanged.event;

  constructor(
    private readonly store: FindingsStore,
    private readonly watcher: ChangeWatcher,
  ) {
    this.disposables = [
      store.onFindingsChanged(() => this.treeChanged.fire()),
      watcher.onFilesChanged(() => this.treeChanged.fire()),
    ];
  }

  /**
   * Every path worth a row: what is unstaged now, plus anything a finding still points at.
   *
   * The second half matters after a fix — the file drops out of the diff, and its remaining
   * findings would silently disappear with it rather than being seen as addressed.
   */
  private paths(): string[] {
    const paths = new Set(this.watcher.changedFiles.map((file) => file.path));
    for (const withFindings of this.store.paths) {
      paths.add(withFindings);
    }
    return [...paths].sort();
  }

  getTreeItem(node: Node): vscode.TreeItem {
    return node;
  }

  getChildren(node?: Node): Node[] {
    const repoRoot = this.watcher.repoRoot;
    if (!node) {
      const byPath = new Map(this.watcher.changedFiles.map((file) => [file.path, file]));
      return this.paths().map(
        (relativePath) =>
          new FileNode(relativePath, repoRoot, byPath.get(relativePath), this.store.findingsFor(relativePath)),
      );
    }
    if (node instanceof FileNode) {
      return [...this.store.findingsFor(node.relativePath)]
        .sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity] || a.line - b.line)
        .map((finding) => new FindingNode(finding, repoRoot));
    }
    return [];
  }

  // The caller (see `extension.ts`) registers this instance in `context.subscriptions`,
  // which is what actually triggers this `dispose()`.
  dispose(): void {
    vscode.Disposable.from(...this.disposables).dispose();
    this.treeChanged.dispose();
  }
}
