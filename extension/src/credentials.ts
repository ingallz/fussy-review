/**
 * The provider API key: where it is stored, and how it is asked for.
 *
 * Keys live in VS Code's encrypted `SecretStorage`, never in settings JSON — a settings file
 * is synced, shown in the UI, and easy to commit by accident.
 */

import * as vscode from 'vscode';

import { CONFIG_SECTION, PROVIDER_KEYS, type Provider } from './catalog';

/** The `SecretStorage` key a provider's API key is stored under. */
function secretKeyFor(provider: Provider): string {
  return `${CONFIG_SECTION}.${PROVIDER_KEYS[provider].env}`;
}

export async function storeApiKey(
  context: vscode.ExtensionContext,
  provider: Provider,
  key: string,
): Promise<void> {
  await context.secrets.store(secretKeyFor(provider), key);
}

/** Prompt for and store a key, replacing whatever was saved for `provider`. */
export async function promptForApiKey(
  context: vscode.ExtensionContext,
  provider: Provider,
): Promise<string | undefined> {
  const { hint, label } = PROVIDER_KEYS[provider];
  const value = await vscode.window.showInputBox({
    title: `Fussy Review — ${label} API key`,
    prompt: hint,
    password: true,
    ignoreFocusOut: true,
  });
  const trimmedValue = value?.trim();
  if (!trimmedValue) {
    return undefined;
  }
  await storeApiKey(context, provider, trimmedValue);
  return trimmedValue;
}

/**
 * The key to review with, offering the settings box when there is none.
 *
 * An empty string is a success, not a failure: it means a key is already exported in the
 * environment, which `buildEnv` passes through, so a machine set up for the CLI is never asked
 * twice. `undefined` means the user has no key and declined to add one now.
 */
export async function resolveApiKey(
  context: vscode.ExtensionContext,
  provider: Provider,
): Promise<string | undefined> {
  if (PROVIDER_KEYS[provider].keyless) {
    return '';
  }
  const stored = await context.secrets.get(secretKeyFor(provider));
  if (stored) {
    return stored;
  }
  if (process.env[PROVIDER_KEYS[provider].env]) {
    return '';
  }

  const openAction = 'Open settings';
  const choice = await vscode.window.showWarningMessage(
    `Fussy Review has no ${PROVIDER_KEYS[provider].label} API key stored.`,
    openAction,
    'Enter one now',
  );
  if (choice === openAction) {
    // Deliberately does not wait for the panel: saving there is its own action, and blocking
    // the review on a form the user may never submit would hold the progress notification open.
    await vscode.commands.executeCommand('fussyReview.openSettings');
    return undefined;
  }
  if (choice === undefined) {
    return undefined;
  }
  return promptForApiKey(context, provider);
}

export async function clearApiKey(context: vscode.ExtensionContext, provider: Provider): Promise<void> {
  await context.secrets.delete(secretKeyFor(provider));
}
