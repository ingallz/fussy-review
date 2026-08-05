/**
 * Markup for the Fix Prompt view in the sidebar.
 *
 * Static like the other webviews: the prompt arrives over `postMessage` and is written with
 * `textContent`, so model-authored text quoting a user's diff can never become markup.
 */

const STYLES = `
  :root { color-scheme: light dark; }
  body {
    font-family: var(--vscode-font-family); font-size: var(--vscode-font-size);
    color: var(--vscode-foreground); padding: 0.5rem 0.5rem 0.75rem; margin: 0;
    display: flex; flex-direction: column; height: 100vh; box-sizing: border-box;
  }
  header { display: flex; align-items: center; gap: 0.5rem; margin-bottom: 0.5rem; flex: none; }
  header .count { color: var(--vscode-descriptionForeground); font-size: 0.9em; }
  button {
    font-family: inherit; font-size: inherit; padding: 0.3rem 0.75rem; border-radius: 4px;
    border: 1px solid transparent; cursor: pointer;
    color: var(--vscode-button-foreground); background: var(--vscode-button-background);
  }
  button:hover { background: var(--vscode-button-hoverBackground); }
  button:disabled { opacity: 0.5; cursor: default; }
  button:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: 1px; }
  pre {
    flex: 1; margin: 0; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere;
    font-family: var(--vscode-editor-font-family, monospace);
    font-size: var(--vscode-editor-font-size, 0.9em);
    background: var(--vscode-textCodeBlock-background, rgba(128,128,128,0.1));
    border: 1px solid var(--vscode-panel-border, rgba(128,128,128,0.3));
    border-radius: 4px; padding: 0.6rem; user-select: text;
  }
  .empty {
    color: var(--vscode-descriptionForeground); font-size: 0.92em;
    border: none; background: none; padding: 0.4rem 0;
  }
`;

const COPIED_FEEDBACK_MS = 1500;

const SCRIPT = `
  const vscode = acquireVsCodeApi();
  const body = document.getElementById('prompt');
  const copy = document.getElementById('copy');
  const count = document.getElementById('count');

  window.addEventListener('message', (msg) => {
    const data = msg.data;
    if (data.type === 'state') {
      const hasPrompt = Boolean(data.prompt);
      body.className = hasPrompt ? '' : 'empty';
      body.textContent = hasPrompt
        ? data.prompt
        : (data.running
            ? 'Reviewing\\u2026 the prompt appears once every agent has reported.'
            : 'Run a review to build a fix-it prompt from its findings.');
      count.textContent = hasPrompt ? data.total + (data.total === 1 ? ' finding' : ' findings') : '';
      copy.disabled = !hasPrompt;
    }
    if (data.type === 'copied') {
      copy.textContent = 'Copied';
      setTimeout(() => { copy.textContent = 'Copy'; }, ${COPIED_FEEDBACK_MS});
    }
  });

  copy.addEventListener('click', () => vscode.postMessage({ type: 'copy' }));
  vscode.postMessage({ type: 'ready' });
`;

export function renderFixPromptHtml(nonce: string): string {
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
  <header>
    <button type="button" id="copy" disabled>Copy</button>
    <span class="count" id="count"></span>
  </header>
  <pre id="prompt" class="empty"></pre>
  <script nonce="${nonce}">${SCRIPT}</script>
</body>
</html>`;
}
