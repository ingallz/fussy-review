/**
 * The findings of the most recent review, and the one place anything renders them from.
 *
 * The fix-prompt view, the tree, and the status bar all read this store and redraw on its change
 * event, so a finding arriving mid-run updates every surface at once.
 */

import * as vscode from 'vscode';

import { SEVERITIES, type Finding, type Severity } from './protocol';

/** A structured dedup key, immune to a delimiter appearing inside any one field. */
function findingKey(finding: Finding): string {
  return JSON.stringify([finding.fingerprint, finding.agent, finding.line]);
}

export interface RunSummary {
  provider: string;
  model: string;
  chunks: number;
  failures: number;
  quotaExhausted: number;
  finished: boolean;
}

export class FindingsStore implements vscode.Disposable {
  private readonly findingsChanged = new vscode.EventEmitter<void>();
  private byPath = new Map<string, Finding[]>();
  private seen = new Set<string>();
  private prompt = '';
  private currentSummary: RunSummary | undefined;
  private totalCount = 0;

  readonly onFindingsChanged = this.findingsChanged.event;

  get paths(): string[] {
    return [...this.byPath.keys()].sort();
  }

  get total(): number {
    return this.totalCount;
  }

  get fixPrompt(): string {
    return this.prompt;
  }

  get summary(): RunSummary | undefined {
    return this.currentSummary;
  }

  findingsFor(path: string): Finding[] {
    return this.byPath.get(path) ?? [];
  }

  countBySeverity(): Record<Severity, number> {
    const counts = Object.fromEntries(SEVERITIES.map((severity) => [severity, 0])) as Record<Severity, number>;
    for (const findings of this.byPath.values()) {
      for (const finding of findings) {
        counts[finding.severity] += 1;
      }
    }
    return counts;
  }

  /** Clear everything and open a new run, so a rerun replaces its predecessor's findings. */
  startRun(summary: RunSummary): void {
    this.byPath.clear();
    this.seen.clear();
    this.totalCount = 0;
    this.prompt = '';
    this.currentSummary = summary;
    this.findingsChanged.fire();
  }

  updateSummary(patch: Partial<RunSummary>): void {
    if (this.currentSummary) {
      this.currentSummary = { ...this.currentSummary, ...patch };
      this.findingsChanged.fire();
    }
  }

  /**
   * Add findings from one agent.
   *
   * Deduplicated on fingerprint plus agent: two chunks of one file can surface the same
   * finding, and the same line can legitimately draw comments from several agents.
   */
  add(findings: Finding[], fixPrompt = this.prompt): void {
    let added = 0;
    for (const finding of findings) {
      const key = findingKey(finding);
      if (this.seen.has(key)) {
        continue;
      }
      this.seen.add(key);
      const existing = this.byPath.get(finding.path);
      if (existing) {
        existing.push(finding);
      } else {
        this.byPath.set(finding.path, [finding]);
      }
      added += 1;
    }
    const promptChanged = fixPrompt !== this.prompt;
    this.prompt = fixPrompt;
    if (added || promptChanged) {
      this.totalCount += added;
      this.findingsChanged.fire();
    }
  }

  finishRun(fixPrompt: string, failures: number, quotaExhausted: number): void {
    this.prompt = fixPrompt;
    this.updateSummary({ failures, quotaExhausted, finished: true });
  }

  clear(): void {
    this.byPath.clear();
    this.seen.clear();
    this.totalCount = 0;
    this.prompt = '';
    this.currentSummary = undefined;
    this.findingsChanged.fire();
  }

  dispose(): void {
    this.findingsChanged.dispose();
  }
}
