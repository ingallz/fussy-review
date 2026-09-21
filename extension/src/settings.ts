/**
 * Translates VS Code settings into the environment the Python engine reads.
 *
 * The engine resolves every knob from environment variables at import (see
 * `.github/scripts/config.py`), so there is no second configuration format to keep in
 * sync — a setting here becomes the env var the GitHub Action already sets.
 */

import * as vscode from 'vscode';

import { CONFIG_SECTION, PROVIDER_KEYS, REVIEW_AGENTS, type Provider } from './catalog';
import type { Severity } from './protocol';

// Re-exported so the rest of the extension keeps importing its configuration vocabulary from
// one place, while `catalog` stays free of `vscode` and therefore testable on its own.
export {
  CONFIG_SECTION, DEFAULT_MODEL_RPM, MODEL_CATALOG, PROVIDER_KEYS, REVIEW_AGENTS, SEVERITY_CHOICES,
} from './catalog';
export type { Provider } from './catalog';

export interface ReviewSettings {
  provider: Provider;
  model: string;
  modelLadder: string;
  nvidiaBaseUrl: string;
  agents: Record<string, boolean>;
  minSeverity: Severity;
  maxConcurrentAgents: number;
  /** Both 0 mean "leave it to the engine", which keeps each default in one place. */
  requestTimeoutSeconds: number;
  attemptsPerModel: number;
  maxCommentsPerAgent: number;
  maxDiffChars: number;
  maxContextChars: number;
  maxScopeLines: number;
  pythonPath: string;
}

function agentsConfig(agents: Record<string, boolean>): string {
  // One `slug: true|false` per line, the format `config_resolvers.parse_agents_config` parses.
  return REVIEW_AGENTS.map(({ slug }) => `${slug}: ${agents[slug] !== false}`).join('\n');
}

export function readSettings(scope?: vscode.Uri): ReviewSettings {
  const config = vscode.workspace.getConfiguration(CONFIG_SECTION, scope);
  return {
    provider: config.get<Provider>('provider', 'gemini'),
    model: config.get<string>('model', '').trim(),
    modelLadder: config.get<string>('modelLadder', ''),
    nvidiaBaseUrl: config.get<string>('nvidiaBaseUrl', '').trim(),
    agents: config.get<Record<string, boolean>>('agents', {}),
    minSeverity: config.get<Severity>('minSeverity', 'nit'),
    // Floored at 1: the engine sizes two thread pools from this, and zero workers would raise.
    maxConcurrentAgents: Math.max(1, config.get<number>('maxConcurrentAgents', 25)),
    requestTimeoutSeconds: Math.max(0, config.get<number>('requestTimeoutSeconds', 0)),
    attemptsPerModel: Math.max(0, config.get<number>('attemptsPerModel', 0)),
    maxCommentsPerAgent: config.get<number>('maxCommentsPerAgent', 10),
    maxDiffChars: config.get<number>('maxDiffChars', 35000),
    maxContextChars: config.get<number>('maxContextChars', 60000),
    maxScopeLines: config.get<number>('maxScopeLines', 150),
    pythonPath: config.get<string>('pythonPath', '').trim(),
  };
}

/**
 * Persist the three choices the settings box owns.
 *
 * Written at the user (global) level rather than the workspace: a provider and an API key are
 * a property of the machine, not of the repository open in this window, and a workspace value
 * would silently override the user's choice in every other project.
 */
export async function writeReviewChoices(choices: {
  provider: Provider;
  model: string;
  modelLadder: string;
  agents: Record<string, boolean>;
  minSeverity: Severity;
}): Promise<void> {
  const config = vscode.workspace.getConfiguration(CONFIG_SECTION);
  await Promise.all([
    config.update('provider', choices.provider, vscode.ConfigurationTarget.Global),
    config.update('model', choices.model, vscode.ConfigurationTarget.Global),
    config.update('modelLadder', choices.modelLadder, vscode.ConfigurationTarget.Global),
    config.update('agents', choices.agents, vscode.ConfigurationTarget.Global),
    config.update('minSeverity', choices.minSeverity, vscode.ConfigurationTarget.Global),
  ]);
}

/** Persist the sidebar's parallelism slider. Global, for the same reason as the other choices. */
export async function writeConcurrency(value: number): Promise<void> {
  await vscode.workspace
    .getConfiguration(CONFIG_SECTION)
    .update('maxConcurrentAgents', value, vscode.ConfigurationTarget.Global);
}

/**
 * The environment for one review subprocess.
 *
 * Only the selected provider's key is passed through, so a key stored for the other
 * backend never reaches a process that has no use for it. `PYTHONUNBUFFERED` is what makes
 * the NDJSON stream arrive live instead of in one block when the run ends.
 */
export function buildEnv(settings: ReviewSettings, apiKey: string, scriptsDir: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    PYTHONPATH: scriptsDir,
    PYTHONUNBUFFERED: '1',
    AI_PROVIDER: settings.provider,
    AGENTS_CONFIG: agentsConfig(settings.agents),
    MODEL_LADDER_CONFIG: settings.modelLadder,
    MIN_SEVERITY: settings.minSeverity,
    MAX_CONCURRENT_AGENTS: String(settings.maxConcurrentAgents),
    MAX_COMMENTS_PER_AGENT: String(settings.maxCommentsPerAgent),
    MAX_DIFF_CHARS: String(settings.maxDiffChars),
    MAX_CONTEXT_CHARS: String(settings.maxContextChars),
    MAX_SCOPE_LINES: String(settings.maxScopeLines),
  };

  if (settings.model) {
    env.AI_MODEL = settings.model;
  }
  // Left unset at 0 so the engine's own defaults stay the single source of truth.
  if (settings.requestTimeoutSeconds > 0) {
    env.REQUEST_TIMEOUT_S = String(settings.requestTimeoutSeconds);
  }
  if (settings.attemptsPerModel > 0) {
    env.ATTEMPTS_PER_MODEL = String(settings.attemptsPerModel);
  }
  if (settings.provider === 'nvidia' && settings.nvidiaBaseUrl) {
    env.NVIDIA_BASE_URL = settings.nvidiaBaseUrl;
  }

  const keyEnv = PROVIDER_KEYS[settings.provider].env;
  delete env.GEMINI_API_KEY;
  delete env.NVIDIA_API_KEY;
  if (!keyEnv) {
    return env;
  }
  if (apiKey) {
    env[keyEnv] = apiKey;
  } else if (process.env[keyEnv]) {
    // Falls back to the ambient key, so a machine that already exports one for the CLI
    // needs no second copy in secret storage.
    env[keyEnv] = process.env[keyEnv];
  }

  return env;
}
