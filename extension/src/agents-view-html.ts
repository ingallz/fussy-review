/**
 * Markup for the Agents view in the sidebar.
 *
 * Static, like the settings box: rows are built client-side from state pushed over
 * `postMessage`, so nothing is interpolated into the document and there is nothing to escape —
 * with one deliberate exception: the phase-to-glyph map, injected as a `renderAgentsHtml`
 * parameter (see `phaseGlyphs` below) so callers/tests can supply their own instead of this
 * module reaching into `agent-progress.ts` on its own.
 * The elapsed-time ticker runs in the page rather than being pushed from the extension — a
 * once-per-second `postMessage` for a cosmetic counter is not worth the traffic.
 */

import { AGENT_PHASE_GLYPHS, type AgentPhase } from './agent-progress';

const STYLES = `
  :root { color-scheme: light dark; }
  body {
    font-family: var(--vscode-font-family); font-size: var(--vscode-font-size);
    color: var(--vscode-foreground); padding: 0.5rem 0.25rem 0.75rem; margin: 0;
  }
  ul { list-style: none; margin: 0 0 0.5rem; padding: 0; }
  li {
    display: grid; grid-template-columns: 1.1rem 1fr auto; gap: 0.5rem;
    align-items: baseline; padding: 0.3rem 0.4rem; border-radius: 4px;
  }
  li.off { opacity: 0.45; }
  li.running, li.throttled { background: var(--vscode-list-hoverBackground); }
  .glyph { text-align: center; font-size: 0.95em; line-height: 1.4; }
  .glyph.running { animation: pulse 1.1s ease-in-out infinite; }
  .throttled .glyph, .throttled .meta { color: var(--vscode-descriptionForeground); }
  .queued .meta { color: var(--vscode-descriptionForeground); }
  @keyframes pulse { 0%,100% { opacity: 0.35; } 50% { opacity: 1; } }
  .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .meta { color: var(--vscode-descriptionForeground); font-size: 0.88em; font-variant-numeric: tabular-nums; }
  .done .meta { color: var(--vscode-foreground); }
  .failed .glyph, .failed .meta { color: var(--vscode-errorForeground, #f85149); }
  .exhausted .glyph, .exhausted .meta { color: var(--vscode-editorWarning-foreground, #d29922); }
  .err {
    grid-column: 2 / -1; color: var(--vscode-errorForeground, #f85149);
    font-size: 0.85em; white-space: normal; overflow-wrap: anywhere;
  }
  .detail {
    grid-column: 2 / -1; color: var(--vscode-descriptionForeground);
    font-size: 0.85em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .detail .retry { color: var(--vscode-editorWarning-foreground, #d29922); }
  /* One segment per diff chunk this agent is working through: green once it reports back,
     amber while a request for it is in flight, and left uncoloured until its turn comes. */
  .chunk-bar { grid-column: 2 / -1; display: flex; gap: 2px; height: 5px; margin: 3px 0 1px; }
  .chunk-seg { flex: 1; min-width: 2px; border-radius: 2px; background: var(--vscode-panel-border, rgba(128,128,128,0.3)); }
  .chunk-seg.done { background: var(--vscode-testing-iconPassed, #3fb950); }
  .chunk-seg.active { background: var(--vscode-editorWarning-foreground, #d29922); }
  hr { border: none; border-top: 1px solid var(--vscode-panel-border, rgba(128,128,128,0.3)); margin: 0.6rem 0; }
  .control { padding: 0 0.4rem; }
  .control-head { display: flex; justify-content: space-between; align-items: baseline; gap: 0.5rem; }
  .control-head label { font-size: 0.92em; }
  .control-head output { font-variant-numeric: tabular-nums; font-weight: 600; }
  input[type="range"] { width: 100%; margin: 0.35rem 0 0.15rem; accent-color: var(--vscode-focusBorder); }
  .blurb { color: var(--vscode-descriptionForeground); font-size: 0.84em; margin: 0; }
  .summary { padding: 0 0.4rem; color: var(--vscode-descriptionForeground); font-size: 0.88em; }
`;

/**
 * The page script.
 *
 * Rows are rebuilt with `textContent`, never `innerHTML`, so a provider error message quoted into
 * `state.error` is inserted as text and cannot introduce markup.
 *
 * Takes the phase-glyph JSON as a parameter (built by `renderAgentsHtml` from its `phaseGlyphs`
 * argument) instead of importing `AGENT_PHASE_GLYPHS` and baking it in directly, so the mapping
 * isn't hardcoded into this module and can be swapped out by a caller or a test.
 */
function buildScript(glyphsJson: string): string {
  return `
  const vscode = acquireVsCodeApi();
  // Serialized from the canonical Record<AgentPhase, string> in agent-progress.ts (passed in by
  // the caller), so TS exhaustiveness-checks the phase-to-glyph mapping there instead of
  // duplicating it by hand inside this plain-JS webview string.
  const GLYPHS = ${glyphsJson};
  let agents = [];
  let running = false;
  let rpm = 0;
  let primaryModel = '';
  let concurrency = 1;

  const SECONDS_PRECISION_THRESHOLD_MS = 10000;
  const ERROR_TRUNCATE_LENGTH = 220;
  const formatSeconds = (ms) => {
    const msNum = Number(ms);
    if (!Number.isFinite(msNum)) return '?s';
    const useHighPrecision = msNum < SECONDS_PRECISION_THRESHOLD_MS;
    return (msNum / 1000).toFixed(useHighPrecision ? 1 : 0) + 's';
  };
  // Drop the org prefix: 'minimaxai/minimax-m3' is only ever ambiguous with itself here, and
  // the sidebar is too narrow to spend characters on the vendor.
  const stripOrgPrefix = (model) => (model || '').split('/').pop();
  const formatFindings = (agent) => {
    const dropped = agent.reported - agent.kept;
    const base = agent.kept === 0 ? 'clean' : agent.kept + (agent.kept === 1 ? ' finding' : ' findings');
    return base + (dropped > 0 ? ' \\u00b7 ' + dropped + ' dropped' : '');
  };

  // Pure: takes "now" as a parameter instead of reading the clock itself, so the string-building
  // logic is testable in principle even though \`meta\` below is the one that actually runs live.
  function formatMeta(agent, now) {
    if (!agent) return '';
    if (agent.phase === 'off') return 'off';
    if (agent.phase === 'throttled') {
      // Folds "not set yet" and "already past" into the same zero result, so there is one
      // numeric expression here instead of a fallback plus a separate truthy guard.
      const left = Math.max(0, (agent.throttledUntil ?? 0) - now);
      return 'rate limit \\u00b7 ' + formatSeconds(left) + ' left';
    }
    if (agent.phase === 'running') {
      const hasStarted = agent.startedAt != null;
      return 'waiting on model' + (hasStarted ? ' \\u00b7 ' + formatSeconds(now - agent.startedAt) : '');
    }
    // Says *why* it is idle: it finished a part and is waiting for a free slot, not stalled.
    if (agent.phase === 'queued') {
      return formatFindings(agent) + ' \\u00b7 queued';
    }
    if (agent.phase === 'failed') return 'failed';
    if (agent.phase === 'exhausted') return 'retries out';
    if (agent.phase === 'done') {
      const elapsedMs = agent.elapsedMs ?? null;
      return formatFindings(agent) + (elapsedMs ? ' \\u00b7 ' + formatSeconds(elapsedMs) : '');
    }
    return '';
  }

  function meta(agent) {
    return formatMeta(agent, Date.now());
  }

  // One segment per diff chunk: green once it is reported back, amber while a request for it
  // is in flight (including a rate-limit hold, which still occupies the slot), uncoloured
  // otherwise. Built from counts alone — which specific chunk each segment stands for does not
  // matter, only how many are in each state.
  function chunkBar(agent) {
    if (agent.chunks <= 1) return null;
    const bar = document.createElement('div');
    bar.className = 'chunk-bar';
    const done = Math.min(agent.chunksDone, agent.chunks);
    const active = Math.min(agent.inFlight, agent.chunks - done);
    const pending = Math.max(0, agent.chunks - done - active);
    const segment = (state) => {
      const seg = document.createElement('span');
      seg.className = 'chunk-seg' + (state ? ' ' + state : '');
      return seg;
    };
    for (let i = 0; i < done; i++) bar.append(segment('done'));
    for (let i = 0; i < active; i++) bar.append(segment('active'));
    for (let i = 0; i < pending; i++) bar.append(segment(''));
    return bar;
  }

  function render() {
    const list = document.getElementById('agents');
    list.textContent = '';
    for (const a of agents) {
      const li = document.createElement('li');
      li.className = a.phase;
      const glyph = document.createElement('span');
      glyph.className = 'glyph ' + a.phase;
      glyph.textContent = GLYPHS[a.phase] || '\\u25cb';
      const name = document.createElement('span');
      name.className = 'name';
      name.textContent = a.label;
      name.title = a.label;
      const info = document.createElement('span');
      info.className = 'meta';
      info.textContent = meta(a);
      li.append(glyph, name, info);

      const bar = chunkBar(a);
      if (bar) li.append(bar);

      // Which model is answering, and how deep into the retry ladder. Shown while a request is
      // live, and kept afterwards whenever it took more than one try or fell off the preferred
      // model — those are the results worth trusting less.
      const fellBack = a.model && a.model !== primaryModel;
      const retried = a.attempt > 1;
      if (a.model && (a.phase === 'running' || a.phase === 'throttled' || fellBack || retried)) {
        const detail = document.createElement('span');
        detail.className = 'detail';
        detail.title = a.model;
        detail.textContent = stripOrgPrefix(a.model);
        if (retried) {
          const tries = document.createElement('span');
          tries.className = 'retry';
          tries.textContent = ' \\u00b7 try ' + a.attempt + '/' + (a.maxAttempts || '?');
          detail.append(tries);
        }
        li.append(detail);
      }

      if (a.error && (a.phase === 'failed' || a.phase === 'exhausted')) {
        const err = document.createElement('span');
        err.className = 'err';
        err.textContent = a.error.length > ERROR_TRUNCATE_LENGTH
          ? a.error.slice(0, ERROR_TRUNCATE_LENGTH) + '\\u2026'
          : a.error;
        li.append(err);
      }
      list.append(li);
    }
    // Counted in requests, not agents: one agent can hold several slots at once, so counting
    // rows would show a free slot that does not exist and make a queued agent look stalled.
    const inFlightCount = agents.reduce((n, agent) => n + (agent.inFlight || 0), 0);
    const throttledCount = agents.filter((agent) => agent.phase === 'throttled').length;
    const queued = agents.filter((a) => a.phase === 'queued').length;
    const enabledCount = agents.filter((a) => a.phase !== 'off').length;
    const summaryParts = [inFlightCount + '/' + concurrency + ' slots busy'];
    if (throttledCount) summaryParts.push(throttledCount + ' held by rate limit');
    if (queued) summaryParts.push(queued + ' waiting for a slot');
    document.getElementById('summary').textContent = running
      ? summaryParts.join(' \\u00b7 ')
      : enabledCount + ' of ' + agents.length + ' criteria enabled';

    // The honest ceiling: no amount of parallelism beats the model's requests-per-minute.
    const paceElement = document.getElementById('pace');
    paceElement.textContent = rpm > 0
      ? 'This model allows ' + rpm + ' requests/min, so agents queue about '
        + Math.round(60 / rpm) + 's apart however high this is set.'
      : 'Lower is gentler on rate limits; higher finishes sooner when quota allows.';
  }

  window.addEventListener('message', (event) => {
    const m = event.data;
    if (m.type !== 'state') return;
    // Drop null/undefined entries once, here, rather than guarding every access site below: a
    // malformed snapshot from the extension host must not crash the whole render.
    agents = (m.agents || []).filter((a) => a != null);
    running = m.running;
    rpm = m.rpm ?? 0;
    primaryModel = m.primaryModel ?? '';
    concurrency = m.concurrency;
    const slider = document.getElementById('concurrency');
    if (document.activeElement !== slider) slider.value = String(m.concurrency);
    document.getElementById('concurrency-value').textContent = slider.value;
    slider.disabled = running;
    render();
  });

  const slider = document.getElementById('concurrency');
  slider.addEventListener('input', () => {
    document.getElementById('concurrency-value').textContent = slider.value;
  });
  slider.addEventListener('change', () => {
    vscode.postMessage({ type: 'setConcurrency', value: Number(slider.value) });
  });

  // Only the elapsed and rate-limit counters move between pushes, and only while a run is live.
  setInterval(() => {
    if (running && agents.some((a) => a.phase === 'running' || a.phase === 'throttled')) render();
  }, 1000);

  vscode.postMessage({ type: 'ready' });
`;
}

/**
 * `phaseGlyphs` defaults to the canonical map in `agent-progress.ts` so existing callers are
 * unaffected, but accepting it as a parameter (rather than this module importing and inlining it
 * directly) means a caller — or a test — can supply its own without editing this file.
 */
export function renderAgentsHtml(
  nonce: string,
  maxConcurrency: number,
  phaseGlyphs: Record<AgentPhase, string> = AGENT_PHASE_GLYPHS,
): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <style nonce="${nonce}">${STYLES}</style>
</head>
<body>
  <ul id="agents"></ul>
  <p class="summary" id="summary"></p>
  <hr />
  <div class="control">
    <div class="control-head">
      <label for="concurrency">Agents in parallel</label>
      <output id="concurrency-value" for="concurrency"></output>
    </div>
    <input type="range" id="concurrency" min="1" max="${maxConcurrency}" step="1" />
    <p class="blurb" id="pace"></p>
  </div>
  <script nonce="${nonce}">${buildScript(JSON.stringify(phaseGlyphs))}</script>
</body>
</html>`;
}
