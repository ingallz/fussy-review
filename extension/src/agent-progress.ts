/**
 * Live per-agent state for the sidebar: who is waiting on a model, who came back, with what.
 *
 * The engine reports agents by display name, which carries a `(Part 1/2)` suffix once a diff is
 * chunked. That is resolved back to a slug here so the sidebar keeps five stable rows instead of
 * growing one per chunk.
 */

import * as vscode from 'vscode';

import { REVIEW_AGENTS } from './catalog';

/**
 * `throttled` is its own phase, not a flavour of `running`: on a 5-req/min model an agent
 * spends nearly all its time here, and showing that as "waiting on a model" was what made a
 * quota queue look like a stalled request.
 */
export type AgentPhase = 'off' | 'idle' | 'queued' | 'throttled' | 'running' | 'done' | 'failed' | 'exhausted';

/**
 * The glyph shown for each phase in the sidebar.
 *
 * Typed as `Record<AgentPhase, string>` so adding a phase without a glyph here is a compile
 * error, rather than a silent fallback discovered only in the webview.
 */
export const AGENT_PHASE_GLYPHS: Record<AgentPhase, string> = {
  off: '○',
  idle: '○',
  queued: '◔',
  throttled: '⏳',
  running: '●',
  done: '✓',
  failed: '✕',
  exhausted: '⚠',
};

/** `Correctness (Part 2/3)` → the label plus which chunk it is on. */
const PART_SUFFIX = /\s*\(Part (\d+)\/(\d+)\)\s*$/;

/** Phases meaning "this agent is still mid-run", as opposed to settled (done/failed/idle/off). */
const UNFINISHED_PHASES: readonly AgentPhase[] = ['running', 'throttled', 'queued'];

export interface AgentState {
  slug: string;
  label: string;
  phase: AgentPhase;
  /** Findings kept after filtering, summed across chunks. */
  kept: number;
  /** Raw findings the model returned, before anchoring and filtering. */
  reported: number;
  chunk: number;
  chunks: number;
  /** Chunks this agent has finished, so a multi-chunk run isn't reported as done after one. */
  chunksDone: number;
  /**
   * Requests this agent has in flight right now.
   *
   * More than one is normal: the engine submits every (chunk, agent) pair to one pool, so an
   * agent can be working several parts at once. Without this count, one part finishing would
   * mark the whole agent done while its other parts were still running.
   */
  inFlight: number;
  /** Epoch ms the agent last began waiting on a model, for the elapsed-time ticker. */
  startedAt?: number;
  elapsedMs?: number;
  /** Epoch ms the current rate-limit wait ends, for the countdown in the sidebar. */
  throttledUntil?: number;
  /** Which model is answering right now, and how far into the retry ladder this is. */
  model?: string;
  attempt?: number;
  maxAttempts?: number;
  error?: string;
}

function blank(slug: string, label: string, enabled: boolean): AgentState {
  return {
    slug,
    label,
    phase: enabled ? 'idle' : 'off',
    kept: 0,
    reported: 0,
    chunk: 0,
    chunks: 1,
    chunksDone: 0,
    inFlight: 0,
  };
}

export class AgentProgressStore implements vscode.Disposable {
  private readonly changed = new vscode.EventEmitter<void>();
  private states = new Map<string, AgentState>();

  readonly onDidChange = this.changed.event;

  constructor() {
    this.reset({});
  }

  /**
   * Close out one finished request, leaving the agent running if others are still in flight.
   *
   * `done` only once every chunk is in — reporting done after the first of eight was what made
   * an agent with seven parts left to go read as finished and clean.
   */
  private _settleOne(state: AgentState, now: number): void {
    state.inFlight = Math.max(0, state.inFlight - 1);
    if (state.inFlight > 0) {
      return;
    }
    state.phase = state.chunksDone >= state.chunks ? 'done' : 'queued';
    state.elapsedMs = state.startedAt ? now - state.startedAt : state.elapsedMs;
    state.startedAt = undefined;
    state.throttledUntil = undefined;
  }

  /** Resolve a reported display name to the row it belongs to. */
  private locate(display: string): { state: AgentState; chunk: number; chunks: number } | undefined {
    const match = PART_SUFFIX.exec(display);
    const label = match ? display.slice(0, match.index) : display;
    const agent = REVIEW_AGENTS.find((candidate) => candidate.label === label);
    const state = agent && this.states.get(agent.slug);
    if (!state) {
      return undefined;
    }
    const chunk = match ? Number(match[1]) : 1;
    const chunks = match ? Number(match[2]) : 1;
    return { state, chunk, chunks };
  }

  snapshot(): AgentState[] {
    // REVIEW_AGENTS order, not insertion order, so rows never reshuffle mid-run.
    const rows = REVIEW_AGENTS.map(({ slug }) => this.states.get(slug));
    return rows.filter((state): state is AgentState => !!state);
  }

  /** Begin a run: every enabled agent back to idle, disabled ones marked off. */
  reset(enabled: Record<string, boolean>): void {
    this.states = new Map(
      REVIEW_AGENTS.map(({ slug, label }) => [slug, blank(slug, label, enabled[slug] !== false)]),
    );
    this.changed.fire();
  }

  /** Record how many chunks the run will put each agent through, once the engine says. */
  setChunks(chunks: number): void {
    for (const state of this.states.values()) {
      state.chunks = Math.max(1, chunks);
    }
    this.changed.fire();
  }

  started(display: string, now: number): void {
    const found = this.locate(display);
    if (!found) {
      return;
    }
    const { state } = found;
    const wasIdle = state.inFlight === 0;
    state.inFlight += 1;
    state.phase = 'running';
    state.chunk = found.chunk;
    state.error = undefined;
    // The elapsed clock and the model belong to the stretch of work, not to each part: with
    // several parts in flight, restarting them on every part would make the timer jump backwards.
    if (wasIdle) {
      state.startedAt = now;
      state.elapsedMs = undefined;
      state.throttledUntil = undefined;
      state.model = undefined;
      state.attempt = undefined;
    }
    this.changed.fire();
  }

  /**
   * A request is going out: record which model is answering and which try this is.
   *
   * Arrives after any rate-limit wait, so it also marks the end of a throttled stretch.
   */
  attempt(display: string, { number, total, model }: { number: number; total: number; model: string }): void {
    const found = this.locate(display);
    if (!found) {
      return;
    }
    Object.assign(found.state, {
      phase: 'running' satisfies AgentPhase,
      model,
      attempt: number,
      maxAttempts: total,
      throttledUntil: undefined,
    });
    this.changed.fire();
  }

  /**
   * The agent is holding for its model's next request slot.
   *
   * Fired after `started`, since the engine reserves the slot inside the attempt — so this
   * overrides `running`, which at that moment would be a lie.
   */
  throttled(display: string, { seconds, model, now }: { seconds: number; model: string; now: number }): void {
    const found = this.locate(display);
    if (!found) {
      return;
    }
    found.state.phase = 'throttled';
    found.state.throttledUntil = now + seconds * 1000;
    found.state.model = model;
    this.changed.fire();
  }

  /**
   * Record a completed agent.
   *
   * Counts accumulate rather than replace: with a chunked diff the same agent reports once per
   * chunk, and the sidebar should show its total for the run.
   */
  finished(display: string, { kept, reported, now }: { kept: number; reported: number; now: number }): void {
    const found = this.locate(display);
    if (!found) {
      return;
    }
    const { state } = found;
    state.kept += kept;
    state.reported += reported;
    state.chunk = found.chunk;
    state.chunks = Math.max(state.chunks, found.chunks);
    state.chunksDone += 1;
    this._settleOne(state, now);
    this.changed.fire();
  }

  failed(display: string, { error, exhausted, now }: { error: string; exhausted: boolean; now: number }): void {
    const found = this.locate(display);
    if (!found) {
      return;
    }
    const { state } = found;
    state.error = error;
    this._settleOne(state, now);
    // A failure outranks the queued/done the counter would otherwise leave behind, but only once
    // nothing is still running — an agent with other parts in flight has not failed yet.
    if (state.inFlight === 0) {
      state.phase = exhausted ? 'exhausted' : 'failed';
    }
    this.changed.fire();
  }

  /** Stop anything still in flight, for a cancelled or crashed run. */
  settle(): void {
    let touched = false;
    for (const state of this.states.values()) {
      if (UNFINISHED_PHASES.includes(state.phase)) {
        // `queued` means it did finish some chunks; keep that visible rather than resetting to idle.
        state.phase = state.chunksDone > 0 ? 'done' : 'idle';
        state.inFlight = 0;
        state.startedAt = undefined;
        state.throttledUntil = undefined;
        touched = true;
      }
    }
    if (touched) {
      this.changed.fire();
    }
  }

  dispose(): void {
    this.changed.dispose();
  }
}
