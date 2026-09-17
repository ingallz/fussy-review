/**
 * The wire format `local_review.py` speaks: one JSON object per line on stdout.
 *
 * Kept in step with `.github/scripts/reporting/json_reporter.py`, which is the only
 * writer of these events.
 */

export type Severity = 'blocker' | 'warning' | 'nit';

export const SEVERITIES: readonly Severity[] = ['blocker', 'warning', 'nit'];

/**
 * The only scope this extension reviews: what is changed in the working tree but not yet
 * staged, plus files git does not track yet. That is the code you are still writing, which
 * is where a review is worth the wait.
 */
export const REVIEW_SCOPE = 'unstaged';

/** One agent's comment on one line, already anchored to a line in the new file. */
export interface Finding {
  path: string;
  line: number;
  side: string;
  severity: Severity;
  rule_id: string;
  review_comment: string;
  /** The whitespace-normalized source of the line, used to re-anchor it after edits. */
  anchor: string;
  agent: string;
  /** Stable across runs, so a re-reported finding is recognisable as the same one. */
  fingerprint: string;
  body: string;
}

export type ReviewEvent =
  | {
      event: 'run_started';
      provider: string;
      model: string;
      diffChars: number;
      chunks: number;
      agents: number;
      /** Requests per minute the starting model allows; 0 when unknown. */
      rpm: number;
    }
  | { event: 'chunk_started'; chunk: number; chunks: number; chunkChars: number; files: number; contextChars: number }
  | { event: 'agent_started'; index: number; total: number; agent: string }
  | { event: 'agent_throttled'; agent: string; seconds: number; model: string }
  | { event: 'agent_attempt'; agent: string; attempt: number; maxAttempts: number; model: string }
  | {
      event: 'agent_finished';
      agent: string;
      reported: number;
      unmatched: number;
      filtered: number;
      kept: number;
      findings: Finding[];
      /** The fix prompt for the run so far, so the view fills in agent by agent. */
      fixPrompt: string;
    }
  | { event: 'agent_failed'; agent: string; error: string; quotaExhausted: boolean }
  | { event: 'note'; message: string }
  | { event: 'run_finished'; total: number; failures: number; quotaExhausted: number; fixPrompt: string }
  | { event: 'run_failed'; error: string };

/**
 * Whether `value` is an event this extension understands.
 *
 * A provider that writes to stdout, or a future engine event this build predates, would
 * otherwise surface as a crash rather than a line worth ignoring.
 */
export function isReviewEvent(value: unknown): value is ReviewEvent {
  return typeof value === 'object' && value !== null && typeof (value as ReviewEvent).event === 'string';
}
