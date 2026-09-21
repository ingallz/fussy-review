/**
 * The markup for the settings box.
 *
 * The document is static: no state is interpolated into it beyond the fixed catalogs baked in
 * at build time, so there is nothing to escape and nothing to smuggle in. Values arrive over
 * `postMessage` after the page reports itself ready, and a stored API key is never among them —
 * the page only ever learns whether one exists.
 */

import { DEFAULT_MODEL_RPM, MODEL_CATALOG, PROVIDER_KEYS, REVIEW_AGENTS, SEVERITY_CHOICES } from './catalog';

/**
 * Escapes a value for safe interpolation inside an HTML attribute or text node.
 *
 * The embedded browser script below (`SCRIPT`) has its own `escapeHtml` with the same five
 * replacements in the same order — it can't call this function directly since it runs in the
 * webview, not the extension host, so keep the two escaping rules byte-for-byte identical by hand.
 */
function escapeAttr(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/'/g, '&#39;');
}

const STYLES = `
  :root { color-scheme: light dark; }
  body {
    font-family: var(--vscode-font-family); font-size: var(--vscode-font-size);
    color: var(--vscode-foreground); background: transparent;
    padding: 0 1.25rem 2rem; margin: 0 auto; max-width: 44rem; line-height: 1.5;
  }
  h1 { font-size: 1.35rem; font-weight: 600; margin: 1.5rem 0 0.25rem; }
  .subtitle { color: var(--vscode-descriptionForeground); margin: 0 0 1.75rem; }
  fieldset {
    border: 1px solid var(--vscode-panel-border, rgba(128,128,128,0.35));
    border-radius: 6px; padding: 1rem 1.1rem 1.1rem; margin: 0 0 1.25rem; min-width: 0;
  }
  legend { padding: 0 0.4rem; font-weight: 600; }
  .hint { color: var(--vscode-descriptionForeground); font-size: 0.92em; margin: 0 0 0.9rem; }
  label.row {
    display: flex; gap: 0.65rem; align-items: flex-start;
    padding: 0.45rem 0.5rem; border-radius: 4px; cursor: pointer;
  }
  label.row:hover { background: var(--vscode-list-hoverBackground); }
  label.row input { margin: 0.25rem 0 0; flex: none; accent-color: var(--vscode-focusBorder); }
  .row-text { display: flex; flex-direction: column; }
  .row-title { font-weight: 500; }
  .row-blurb { color: var(--vscode-descriptionForeground); font-size: 0.9em; }
  input[type="password"], input[type="text"], input[type="number"] {
    box-sizing: border-box; padding: 0.45rem 0.55rem; border-radius: 4px;
    color: var(--vscode-input-foreground); background: var(--vscode-input-background);
    border: 1px solid var(--vscode-input-border, transparent); font-family: inherit; font-size: inherit;
  }
  input[type="password"], input[type="text"] { width: 100%; }
  input:focus-visible, button:focus-visible, label.row:focus-within {
    outline: 1px solid var(--vscode-focusBorder); outline-offset: 1px;
  }
  .key-status { margin: 0.6rem 0 0.85rem; font-size: 0.92em; }
  .key-status.present { color: var(--vscode-testing-iconPassed, #3fb950); }
  .key-status.absent { color: var(--vscode-editorWarning-foreground, #d29922); }
  .buttons { display: flex; gap: 0.5rem; flex-wrap: wrap; align-items: center; }
  button {
    font-family: inherit; font-size: inherit; padding: 0.4rem 0.9rem; border-radius: 4px;
    border: 1px solid transparent; cursor: pointer;
    color: var(--vscode-button-foreground); background: var(--vscode-button-background);
  }
  button:hover { background: var(--vscode-button-hoverBackground); }
  button.secondary {
    color: var(--vscode-button-secondaryForeground); background: var(--vscode-button-secondaryBackground);
  }
  button.secondary:hover { background: var(--vscode-button-secondaryHoverBackground); }
  footer { display: flex; gap: 0.6rem; align-items: center; margin-top: 1.5rem; }
  #saved { color: var(--vscode-testing-iconPassed, #3fb950); opacity: 0; transition: opacity 0.15s; }
  #saved.show { opacity: 1; }
  a { color: var(--vscode-textLink-foreground); }

  .model-list { display: flex; flex-direction: column; gap: 0.4rem; margin: 0 0 0.75rem; padding: 0; list-style: none; }
  .model-item {
    display: flex; align-items: center; gap: 0.65rem;
    padding: 0.5rem 0.6rem; border-radius: 6px;
    background: var(--vscode-editorWidget-background, rgba(128,128,128,0.08));
    border: 1px solid var(--vscode-panel-border, rgba(128,128,128,0.25));
    transition: opacity 0.1s, border-color 0.1s;
  }
  .model-item.dragging { opacity: 0.35; }
  .model-item.drag-over { border-color: var(--vscode-focusBorder); }
  .model-handle { flex: none; cursor: grab; color: var(--vscode-descriptionForeground); user-select: none; letter-spacing: -2px; }
  .model-handle:active { cursor: grabbing; }
  .model-index {
    flex: none; width: 1.3rem; text-align: center; font-variant-numeric: tabular-nums;
    color: var(--vscode-descriptionForeground); font-size: 0.85em;
  }
  .model-name {
    flex: 1; min-width: 0; font-family: var(--vscode-editor-font-family, monospace); font-size: 0.95em;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .model-rpm {
    flex: none; font-size: 0.8em; color: var(--vscode-descriptionForeground);
    padding: 0.15rem 0.55rem; border-radius: 999px; background: var(--vscode-badge-background, rgba(128,128,128,0.18));
  }
  .model-remove {
    flex: none; border: none; background: transparent; color: var(--vscode-descriptionForeground);
    cursor: pointer; font-size: 1.05rem; line-height: 1; padding: 0.15rem 0.45rem; border-radius: 4px;
  }
  .model-remove:hover { background: var(--vscode-toolbar-hoverBackground, rgba(128,128,128,0.2)); color: var(--vscode-errorForeground, #f14c4c); }
  .model-empty {
    color: var(--vscode-descriptionForeground); font-size: 0.9em; padding: 0.7rem; text-align: center;
    border: 1px dashed var(--vscode-panel-border, rgba(128,128,128,0.35)); border-radius: 6px; margin: 0 0 0.75rem;
  }
  .add-model-form {
    display: flex; gap: 0.65rem; align-items: flex-end; flex-wrap: wrap;
    margin-top: 0.65rem; padding: 0.75rem; border-radius: 6px;
    background: var(--vscode-editorWidget-background, rgba(128,128,128,0.06));
    border: 1px solid var(--vscode-panel-border, rgba(128,128,128,0.25));
  }
  .add-model-form.hidden { display: none; }
  .field { display: flex; flex-direction: column; gap: 0.3rem; }
  .field label { font-size: 0.8em; color: var(--vscode-descriptionForeground); }
  .field.name { flex: 1; min-width: 11rem; }
  .field.rpm input { width: 6rem; }
  .add-model-actions { display: flex; gap: 0.4rem; margin-left: auto; }
`;

/** Radio or checkbox rows, built from the same descriptor lists the engine is configured from. */
function rows({
  kind,
  name,
  items,
}: {
  kind: 'radio' | 'checkbox';
  name: string;
  items: readonly { value: string; title: string; blurb: string }[];
}) {
  return items
    .map(
      (item) => `
      <label class="row">
        <input type="${kind}" name="${name}" value="${escapeAttr(item.value)}" />
        <span class="row-text">
          <span class="row-title">${escapeAttr(item.title)}</span>
          <span class="row-blurb">${escapeAttr(item.blurb)}</span>
        </span>
      </label>`,
    )
    .join('');
}

const PROVIDER_ROWS = rows({
  kind: 'radio',
  name: 'provider',
  items: (Object.keys(PROVIDER_KEYS) as (keyof typeof PROVIDER_KEYS)[]).map((key) => ({
    value: key,
    title: PROVIDER_KEYS[key].title,
    blurb: PROVIDER_KEYS[key].env || 'no API key needed',
  })),
});

/** Autocomplete hints for the "add model" field — every catalog model across both providers. */
const MODEL_SUGGESTIONS = Object.values(MODEL_CATALOG)
  .flat()
  .map((model) => `<option value="${escapeAttr(model.name)}"></option>`)
  .join('');

/**
 * Baked in at build time, not interpolated from any runtime message — see the file doc comment.
 *
 * The script indexes this object with `message.provider`, which the extension host already
 * validates with `isProvider` before it is ever posted back (see settings-panel.ts), so it can
 * never be an arbitrary string like `__proto__`.
 */
const MODEL_CATALOG_JSON = JSON.stringify(MODEL_CATALOG);

/** Baked in for the same reason as the catalog above: the key section's per-provider wording. */
const PROVIDER_KEYS_JSON = JSON.stringify(PROVIDER_KEYS);

const AGENT_ROWS = rows({
  kind: 'checkbox',
  name: 'agent',
  items: REVIEW_AGENTS.map((agent) => ({ value: agent.slug, title: agent.label, blurb: agent.blurb })),
});

const SEVERITY_ROWS = rows({
  kind: 'radio',
  name: 'severity',
  items: SEVERITY_CHOICES.map((choice) => ({ value: choice.value, title: choice.label, blurb: choice.blurb })),
});

/**
 * The page script.
 *
 * Kept to reading the form and posting it back — every decision about what a value means stays
 * on the extension side, where it can be validated before it touches settings or secrets.
 */
const SCRIPT = `
  const vscode = acquireVsCodeApi();
  const $ = (sel) => document.querySelector(sel);
  const checked = (name) => document.querySelector(\`input[name="\${name}"]:checked\`)?.value;
  // Same five replacements, same order, as the extension host's escapeAttr in this file — that
  // function runs in Node, this one in the webview, so they can't share code, only the rule set.
  // Kept null-safe (unlike escapeAttr) because this renders model names into the DOM on every
  // list update; a malformed entry should fall back to an empty string, not crash the webview.
  const escapeHtml = (value) =>
    (value == null ? '' : String(value))
      .replace(/&/g, '&amp;')
      .replace(/"/g, '&quot;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/'/g, '&#39;');
  let keyStatus = { gemini: false, nvidia: false, antigravity: true };

  const MODEL_CATALOG = ${MODEL_CATALOG_JSON};
  const PROVIDER_KEYS = ${PROVIDER_KEYS_JSON};
  const DEFAULT_MODEL_RPM = ${DEFAULT_MODEL_RPM};
  // The sequential model list this panel edits: order is try-order, first is where a review
  // starts. Rebuilt from the persisted MODEL_LADDER_CONFIG text on every 'state' message.
  let models = [];
  let dragIndex = null;

  function defaultModelsFor(provider) {
    const providerModels = MODEL_CATALOG[provider];
    if (!providerModels) {
      // A provider with no catalog entry silently produced an empty list before this warning —
      // surfacing it makes a misconfigured/missing catalog entry debuggable instead of mysterious.
      console.warn('No MODEL_CATALOG entry for provider "' + provider + '" — falling back to an empty model list.');
      return [];
    }
    return providerModels.map((m) => ({ name: m.name, rpm: m.rpm }));
  }

  // Mirrors config_resolvers.parse_model_ladder: one 'name' or 'name: rpm' per line, '#' comments.
  function parseLadder(raw, provider) {
    const lines = (raw || '').split('\\n').map((line) => line.split('#')[0].trim()).filter(Boolean);
    if (!lines.length) return defaultModelsFor(provider);
    const providerModels = MODEL_CATALOG[provider] || [];
    const seen = new Set();
    const parsed = [];
    for (const line of lines) {
      const colonIndex = line.indexOf(':');
      const name = (colonIndex === -1 ? line : line.slice(0, colonIndex)).trim();
      if (!name || seen.has(name)) continue;
      seen.add(name);
      const rpmPart = colonIndex === -1 ? '' : line.slice(colonIndex + 1).trim();
      const catalogEntry = providerModels.find((m) => m.name === name);
      let rpm = catalogEntry ? catalogEntry.rpm : DEFAULT_MODEL_RPM;
      const hasRpmOverride = rpmPart !== '';
      const parsedRpm = Number(rpmPart);
      const isValidRpm = Number.isFinite(parsedRpm) && parsedRpm > 0;
      if (hasRpmOverride && isValidRpm) rpm = Math.round(parsedRpm);
      parsed.push({ name, rpm });
    }
    return parsed.length ? parsed : defaultModelsFor(provider);
  }

  function serializeLadder() {
    return models.map((m) => m.name + ': ' + m.rpm).join('\\n');
  }

  function renderModelList() {
    const list = $('#model-list');
    if (!models.length) {
      list.innerHTML = '<li class="model-empty">No models — add at least one below.</li>';
      return;
    }
    list.innerHTML = models
      .map(
        (m, i) =>
          '<li class="model-item" draggable="true" data-index="' + i + '">' +
          '<span class="model-handle" aria-hidden="true">\\u22ee\\u22ee</span>' +
          '<span class="model-index">' + (i + 1) + '</span>' +
          '<span class="model-name" title="' + escapeHtml(m.name) + '">' + escapeHtml(m.name) + '</span>' +
          '<span class="model-rpm">' + m.rpm + ' rpm</span>' +
          '<button type="button" class="model-remove" data-index="' + i + '" aria-label="Remove ' + escapeHtml(m.name) + '">\\u00d7</button>' +
          '</li>',
      )
      .join('');
    attachModelListListeners(list);
  }

  // Split out of renderModelList so rendering and event-wiring can be read separately; still
  // called on every render because renderModelList replaces the list's DOM nodes wholesale, so
  // there is nothing on the previous nodes worth preserving a listener on.
  function attachModelListListeners(list) {
    for (const item of list.querySelectorAll('.model-item')) {
      item.addEventListener('dragstart', () => {
        dragIndex = Number(item.dataset.index);
        item.classList.add('dragging');
      });
      item.addEventListener('dragend', () => item.classList.remove('dragging'));
      item.addEventListener('dragover', (e) => {
        e.preventDefault();
        item.classList.add('drag-over');
      });
      item.addEventListener('dragleave', () => item.classList.remove('drag-over'));
      item.addEventListener('drop', (e) => {
        e.preventDefault();
        item.classList.remove('drag-over');
        const target = Number(item.dataset.index);
        if (dragIndex === null || dragIndex === target) return;
        const [moved] = models.splice(dragIndex, 1);
        models.splice(target, 0, moved);
        dragIndex = null;
        renderModelList();
      });
    }
    for (const button of list.querySelectorAll('.model-remove')) {
      button.addEventListener('click', () => {
        models.splice(Number(button.dataset.index), 1);
        renderModelList();
      });
    }
  }

  function hideAddModelForm() {
    $('#model-add-form').classList.add('hidden');
    $('#model-add-name').value = '';
    $('#model-add-rpm').value = '';
  }

  $('#model-add-toggle').addEventListener('click', () => {
    $('#model-add-form').classList.remove('hidden');
    $('#model-add-name').focus();
  });
  $('#model-add-cancel').addEventListener('click', hideAddModelForm);
  $('#model-add-name').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') $('#model-add-confirm').click();
  });
  $('#model-add-confirm').addEventListener('click', () => {
    const name = $('#model-add-name').value.trim();
    if (!name) return;
    const catalog = MODEL_CATALOG[checked('provider') || 'gemini'] || [];
    const rpmInput = $('#model-add-rpm').value;
    const parsedRpm = Number(rpmInput);
    const hasRpmOverride = rpmInput !== '' && Number.isFinite(parsedRpm) && parsedRpm > 0;
    const catalogRpm = catalog.find((m) => m.name === name)?.rpm;
    const rpm = hasRpmOverride ? Math.round(parsedRpm) : catalogRpm ?? DEFAULT_MODEL_RPM;
    models = models.filter((m) => m.name !== name);
    models.push({ name, rpm });
    renderModelList();
    hideAddModelForm();
  });

  // The label/placeholder/link text describing which provider's key this is.
  function renderKeyLabel(provider, present) {
    $('#key-label').textContent = PROVIDER_KEYS[provider].label + ' API key';
    $('#key-input').placeholder = present ? 'A key is stored — type to replace it' : 'Paste your key here';
    $('#key-link').href = PROVIDER_KEYS[provider].keyUrl;
  }

  // The present/absent status indicator: its class, its message, and the clear button's visibility.
  function renderKeyStatusDisplay(present) {
    const status = $('#key-status');
    status.className = 'key-status ' + (present ? 'present' : 'absent');
    status.textContent = present
      ? '\\u2713 A key is stored for this provider.'
      : '\\u26a0 No key stored yet. Reviews cannot run until you add one.';
    $('#key-clear').style.display = present ? '' : 'none';
  }

  function renderKeySection() {
    const provider = checked('provider') || 'gemini';
    // A keyless provider has nothing to paste, store or clear, so the whole block goes away
    // rather than showing an input that would be discarded on save.
    const keyless = Boolean(PROVIDER_KEYS[provider].keyless);
    $('#key-section').style.display = keyless ? 'none' : '';
    $('#key-hint').textContent = keyless
      ? PROVIDER_KEYS[provider].hint
      : 'Which backend answers the review. Each provider keeps its own stored key.';
    if (keyless) return;
    const present = keyStatus[provider];
    renderKeyLabel(provider, present);
    renderKeyStatusDisplay(present);
  }

  window.addEventListener('message', (event) => {
    const message = event.data;
    switch (message.type) {
      case 'state': {
        keyStatus = message.keyStatus;
        // The extension host already validates provider/minSeverity with isProvider/isSeverity
        // before posting a message back (see settings-panel.ts), so CSS.escape here is
        // defense-in-depth rather than the only thing standing between this and a broken selector.
        const radio = document.querySelector('input[name="provider"][value="' + CSS.escape(message.provider) + '"]');
        if (radio) radio.checked = true;
        models = parseLadder(message.modelLadder, message.provider);
        renderModelList();
        for (const box of document.querySelectorAll('input[name="agent"]')) {
          box.checked = message.agents[box.value] !== false;
        }
        const severity = document.querySelector(
          'input[name="severity"][value="' + CSS.escape(message.minSeverity) + '"]',
        );
        if (severity) severity.checked = true;
        renderKeySection();
        break;
      }
      case 'saved':
        keyStatus = message.keyStatus;
        $('#key-input').value = '';
        renderKeySection();
        $('#saved').classList.add('show');
        setTimeout(() => $('#saved').classList.remove('show'), 2000);
        break;
      default:
        break;
    }
  });

  for (const radio of document.querySelectorAll('input[name="provider"]')) {
    radio.addEventListener('change', () => {
      renderKeySection();
      // A list built for the previous provider means nothing to this one; reset to its catalog.
      models = defaultModelsFor(checked('provider'));
      renderModelList();
    });
  }

  $('#key-clear').addEventListener('click', () => {
    vscode.postMessage({ type: 'clearKey', provider: checked('provider') });
  });

  $('#save').addEventListener('click', () => {
    const agents = {};
    for (const box of document.querySelectorAll('input[name="agent"]')) agents[box.value] = box.checked;
    vscode.postMessage({
      type: 'save',
      provider: checked('provider'),
      // The list's first entry is now the sole source of the starting model.
      model: '',
      modelLadder: serializeLadder(),
      agents,
      minSeverity: checked('severity'),
      apiKey: $('#key-input').value,
    });
  });

  // Tells the extension host the page's listeners are wired up and it can reply; on 'ready' the
  // host (settings-panel.ts) posts back a 'state' message with the current provider, model
  // ladder, agents, min severity, and key status, which the 'message' handler above uses to
  // populate the form for the first time.
  vscode.postMessage({ type: 'ready' });
`;

export function renderSettingsHtml(rawNonce: string): string {
  if (!rawNonce) {
    // An empty nonce yields `style-src 'nonce-'`/`script-src 'nonce-'`, which blocks every
    // inline style and script and silently breaks the whole page — fail loudly instead.
    throw new Error('renderSettingsHtml requires a non-empty nonce.');
  }
  // Not HTML-escaped: the nonce must match byte-for-byte between the CSP header and the
  // `nonce` attributes below, and the generator only ever produces alphanumeric characters.
  const nonce = rawNonce;
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Fussy Review Settings</title>
  <style nonce="${nonce}">${STYLES}</style>
</head>
<body>
  <h1>Fussy Review</h1>
  <p class="subtitle">Reviews your unstaged git changes locally. Nothing leaves your machine except the diff.</p>

  <fieldset>
    <legend>Model provider</legend>
    <p class="hint" id="key-hint">Which backend answers the review. Each provider keeps its own stored key.</p>
    ${PROVIDER_ROWS}
    <div id="key-section">
      <p style="margin:1rem 0 0.4rem"><label id="key-label" for="key-input">API key</label></p>
      <input type="password" id="key-input" autocomplete="off" spellcheck="false" />
      <p id="key-status" class="key-status"></p>
      <div class="buttons">
        <a id="key-link" href="#">Get a key</a>
        <button type="button" class="secondary" id="key-clear">Remove stored key</button>
      </div>
    </div>
  </fieldset>

  <fieldset>
    <legend>Models</legend>
    <p class="hint">
      The order a review tries models in, top to bottom — the first is where it starts, the rest
      is what it falls back to on a transient failure. Drag <span aria-hidden="true">⋮⋮</span> to
      reorder, add as many as you like.
    </p>
    <ul id="model-list" class="model-list"></ul>
    <button type="button" class="secondary" id="model-add-toggle">+ Add model</button>
    <div id="model-add-form" class="add-model-form hidden">
      <div class="field name">
        <label for="model-add-name">Model name</label>
        <input type="text" id="model-add-name" list="model-suggestions" placeholder="e.g. gemini-3.6-flash" autocomplete="off" spellcheck="false" />
      </div>
      <div class="field rpm">
        <label for="model-add-rpm">Requests / min</label>
        <input type="number" id="model-add-rpm" min="1" placeholder="auto" />
      </div>
      <div class="add-model-actions">
        <button type="button" class="secondary" id="model-add-cancel">Cancel</button>
        <button type="button" id="model-add-confirm">Add</button>
      </div>
    </div>
    <datalist id="model-suggestions">${MODEL_SUGGESTIONS}</datalist>
  </fieldset>

  <fieldset>
    <legend>Review criteria</legend>
    <p class="hint">Each enabled agent is one model call per diff chunk. Turn off what you do not need.</p>
    ${AGENT_ROWS}
  </fieldset>

  <fieldset>
    <legend>Minimum severity</legend>
    <p class="hint">Findings below this are discarded after the model answers, so this buys signal rather than money.</p>
    ${SEVERITY_ROWS}
  </fieldset>

  <footer>
    <button type="button" id="save">Save</button>
    <span id="saved">Saved</span>
  </footer>

  <script nonce="${nonce}">${SCRIPT}</script>
</body>
</html>`;
}
