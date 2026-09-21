/**
 * The settings box: provider and API key, which agents run, and the severity floor.
 *
 * These three are the settings worth a form. Everything else stays in `settings.json`, where a
 * number like `maxDiffChars` belongs. The panel is a singleton — a second invocation reveals
 * the open one rather than stacking duplicates that could save over each other.
 */

import * as vscode from 'vscode';

import { clearApiKey, storeApiKey } from './credentials';
import { SEVERITIES, type Severity } from './protocol';
import { renderSettingsHtml } from './settings-panel-view';
import { PROVIDER_KEYS, readSettings, REVIEW_AGENTS, writeReviewChoices, type Provider } from './settings';

const VIEW_TYPE = 'fussyReview.settings';

/** What the page is allowed to send. Anything else is ignored rather than trusted. */
interface SaveMessage {
  type: 'save';
  provider: unknown;
  model: unknown;
  modelLadder: unknown;
  agents: unknown;
  minSeverity: unknown;
  apiKey: unknown;
}

function nonce(): string {
  // Only needs to be unpredictable per page load, which is what the CSP nonce contract asks for.
  // `% 36` biases low digits slightly, which is irrelevant at this entropy for a CSP nonce —
  // don't copy this pattern where uniform distribution actually matters.
  const bytes = new Uint8Array(32);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => (b % 36).toString(36)).join('');
}

function isProvider(value: unknown): value is Provider {
  return typeof value === 'string' && Object.hasOwn(PROVIDER_KEYS, value);
}

function isSeverity(value: unknown): value is Severity {
  return typeof value === 'string' && (SEVERITIES as readonly string[]).includes(value);
}

/**
 * Whether `value` has the shape `save` needs to process safely.
 *
 * Each field is checked for its expected type rather than trusted, so a malformed message
 * (e.g. `agents` sent as `null` or a string) is rejected outright instead of falling through
 * to a per-field default that could silently corrupt settings — `agents` in particular, where
 * anything that is not a plain object would make `readAgents` treat every agent as enabled.
 */
function isSaveMessage(value: unknown): value is SaveMessage {
  if (typeof value !== 'object' || value === null) {
    return false;
  }
  const message = value as Record<string, unknown>;
  // `typeof null === 'object'`, so `agents` needs the extra `!== null` the other fields don't.
  const agentsIsObject = typeof message.agents === 'object' && message.agents !== null;
  return (
    message.type === 'save' &&
    (message.provider === undefined || typeof message.provider === 'string') &&
    (message.model === undefined || typeof message.model === 'string') &&
    (message.modelLadder === undefined || typeof message.modelLadder === 'string') &&
    (message.agents === undefined || agentsIsObject) &&
    (message.minSeverity === undefined || typeof message.minSeverity === 'string') &&
    (message.apiKey === undefined || typeof message.apiKey === 'string')
  );
}

/**
 * Normalize the agent map to exactly the known slugs.
 *
 * Rebuilt from `REVIEW_AGENTS` rather than trusting the page's keys, so a stray key cannot end
 * up in `settings.json` where it would fail the manifest's `additionalProperties: false`.
 * An omitted agent counts as enabled, matching the engine's default.
 */
function readAgents(value: unknown): Record<string, boolean> {
  const source = (typeof value === 'object' && value !== null ? value : {}) as Record<string, unknown>;
  return Object.fromEntries(REVIEW_AGENTS.map(({ slug }) => [slug, source[slug] !== false]));
}

export class SettingsPanel {
  private static current: SettingsPanel | undefined;

  private readonly disposables: vscode.Disposable[] = [];

  private constructor(
    private readonly panel: vscode.WebviewPanel,
    private readonly context: vscode.ExtensionContext,
    private readonly log: vscode.LogOutputChannel,
  ) {
    panel.webview.html = renderSettingsHtml(nonce());
    this.disposables.push(
      panel.webview.onDidReceiveMessage((message) => void this.handle(message)),
      panel.onDidDispose(() => this.dispose()),
    );
  }

  /** Whether a key is stored for each provider, which is all the page is told about secrets. */
  private async keyStatus(): Promise<Record<Provider, boolean>> {
    const entries = await Promise.all(
      (Object.keys(PROVIDER_KEYS) as Provider[]).map(async (provider) => {
        // A keyless provider is always "ready": it has no key to store and none to miss.
        if (PROVIDER_KEYS[provider].keyless) {
          return [provider, true] as const;
        }
        const stored = await this.context.secrets.get(`fussyReview.${PROVIDER_KEYS[provider].env}`);
        // An ambient key counts as present: `buildEnv` falls back to it, so reviews would work.
        return [provider, Boolean(stored) || Boolean(process.env[PROVIDER_KEYS[provider].env])] as const;
      }),
    );
    return Object.fromEntries(entries) as Record<Provider, boolean>;
  }

  private async postState(type: 'state' | 'saved'): Promise<void> {
    const settings = readSettings();
    await this.panel.webview.postMessage({
      type,
      provider: settings.provider,
      model: settings.model,
      modelLadder: settings.modelLadder,
      agents: readAgents(settings.agents),
      minSeverity: settings.minSeverity,
      keyStatus: await this.keyStatus(),
    });
  }

  private async save(message: SaveMessage): Promise<void> {
    const settings = readSettings();
    const provider = isProvider(message.provider) ? message.provider : settings.provider;
    const model = typeof message.model === 'string' ? message.model.trim() : settings.model;
    const modelLadder = typeof message.modelLadder === 'string' ? message.modelLadder : settings.modelLadder;
    const minSeverity = isSeverity(message.minSeverity) ? message.minSeverity : settings.minSeverity;
    const agents = readAgents(message.agents);

    if (!Object.values(agents).some(Boolean)) {
      void vscode.window.showWarningMessage('Fussy Review: keep at least one review criterion enabled.');
      return;
    }

    await writeReviewChoices({ provider, model, modelLadder, agents, minSeverity });
    const key = PROVIDER_KEYS[provider].keyless || typeof message.apiKey !== 'string'
      ? ''
      : message.apiKey.trim();
    if (key) {
      await storeApiKey(this.context, provider, key);
    }

    const enabled = Object.values(agents).filter(Boolean).length;
    this.log.info(`Settings saved: ${provider}, ${enabled}/${REVIEW_AGENTS.length} agents, min severity ${minSeverity}`);
    await this.postState('saved');
  }

  private async handle(message: unknown): Promise<void> {
    if (typeof message !== 'object' || message === null) {
      return;
    }
    const typed = message as { type?: unknown; provider?: unknown };
    switch (typed.type) {
      case 'ready':
        await this.postState('state');
        break;
      case 'save':
        if (!isSaveMessage(message)) {
          this.log.warn('Ignoring malformed "save" message from the settings webview.');
          void vscode.window.showWarningMessage('Fussy Review: could not save settings — the request was malformed.');
          break;
        }
        await this.save(message);
        break;
      case 'clearKey':
        if (isProvider(typed.provider)) {
          await clearApiKey(this.context, typed.provider);
          this.log.info(`Removed the stored ${PROVIDER_KEYS[typed.provider].label} key.`);
          await this.postState('saved');
        }
        break;
      default:
        break;
    }
  }

  private dispose(): void {
    SettingsPanel.current = undefined;
    vscode.Disposable.from(...this.disposables).dispose();
    this.panel.dispose();
  }

  static show(context: vscode.ExtensionContext, log: vscode.LogOutputChannel): void {
    if (SettingsPanel.current) {
      SettingsPanel.current.panel.reveal();
      return;
    }
    const panel = vscode.window.createWebviewPanel(
      VIEW_TYPE,
      'Fussy Review Settings',
      vscode.ViewColumn.Active,
      // No `localResourceRoots`: the page is self-contained, so it needs access to nothing on disk.
      { enableScripts: true, retainContextWhenHidden: true, localResourceRoots: [] },
    );
    SettingsPanel.current = new SettingsPanel(panel, context, log);
  }
}
