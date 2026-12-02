/**
 * Finds a Python interpreter that can run the review engine, and installs what it needs.
 *
 * The engine is the same Python that runs in CI, so the extension has to locate both an
 * interpreter and the engine's own source. When no usable interpreter is configured, a
 * virtual environment is created under the extension's global storage — the user's system
 * Python is never installed into.
 */

import { spawn } from 'child_process';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import * as vscode from 'vscode';

import type { Provider } from './settings';

/** Imports the engine cannot start without, plus the SDK the chosen provider needs. */
const CORE_IMPORTS = ['tenacity', 'pydantic', 'tree_sitter', 'tree_sitter_python'];
const PROVIDER_IMPORTS: Record<Provider, string[]> = {
  gemini: ['google.genai'],
  nvidia: ['openai'],
  // Nothing to import: the CLI is the backend, reached by subprocess rather than an SDK.
  antigravity: [],
};

/** Per-provider module list, membership set, and probe script — built once at module load
 * rather than on every `missingImports` call, since none of it depends on anything but the
 * two constants above. */
const _MODULES_BY_PROVIDER = Object.fromEntries(
  (Object.keys(PROVIDER_IMPORTS) as Provider[]).map((provider) => [
    provider,
    [...CORE_IMPORTS, ...PROVIDER_IMPORTS[provider]],
  ]),
) as Record<Provider, string[]>;
const _MODULE_SET_BY_PROVIDER = Object.fromEntries(
  (Object.keys(_MODULES_BY_PROVIDER) as Provider[]).map((provider) => [provider, new Set(_MODULES_BY_PROVIDER[provider])]),
) as Record<Provider, Set<string>>;
const _PROBE_BY_PROVIDER = Object.fromEntries(
  (Object.keys(_MODULES_BY_PROVIDER) as Provider[]).map((provider) => [
    provider,
    _MODULES_BY_PROVIDER[provider]
      .map((name) => `try:\n import ${name}\nexcept ImportError:\n print(${JSON.stringify(name)})`)
      .join('\n'),
  ]),
) as Record<Provider, string>;

const VENV_DIR_NAME = 'engine-venv';

/** Button label for the "missing packages" prompt — also compared against the user's choice. */
const INSTALL_BUTTON_LABEL = 'Install now';

/** Default bound on a subprocess call: generous for quick interpreter/import checks. */
const DEFAULT_RUN_TIMEOUT_MS = 30_000;
/** Venv creation and `pip install` can legitimately take much longer than a version check. */
const INSTALL_RUN_TIMEOUT_MS = 120_000;
/** Interpreter checks in flight at once: each spawns a subprocess, so an unbounded fan-out
 * over a long candidate list risks exhausting file descriptors or process limits. */
const CANDIDATE_PROBE_CONCURRENCY = 4;

export interface PythonEnv {
  /** Interpreter to run `local_review.py` with. */
  executable: string;
  /** Directory holding `local_review.py`; also the `PYTHONPATH` the engine imports from. */
  scriptsDir: string;
  requirements: string;
}

export class DependencyError extends Error {}

function venvPython(root: string): string {
  return process.platform === 'win32'
    ? path.join(root, 'Scripts', 'python.exe')
    : path.join(root, 'bin', 'python');
}

/** Where the managed virtual environment lives for a given extension context. */
function managedVenvRoot(context: vscode.ExtensionContext): string {
  return path.join(context.globalStorageUri.fsPath, VENV_DIR_NAME);
}

function run(
  executable: string,
  args: string[],
  log: vscode.LogOutputChannel,
  timeoutMs = DEFAULT_RUN_TIMEOUT_MS,
): Promise<{ code: number; output: string }> {
  return new Promise((resolve) => {
    log.debug(`$ ${executable} ${args.join(' ')}`);
    let child;
    try {
      child = spawn(executable, args, { env: process.env, timeout: timeoutMs });
    } catch (error) {
      resolve({ code: -1, output: error instanceof Error ? error.message : String(error) });
      return;
    }
    let output = '';
    let settled = false;
    const collect = (chunk: Buffer) => {
      output += chunk.toString();
    };
    child.stdout.on('data', collect);
    child.stderr.on('data', collect);

    const timer = setTimeout(() => {
      if (settled) {
        return;
      }
      settled = true;
      child.kill();
      log.warn(`$ ${executable} ${args.join(' ')} timed out after ${timeoutMs}ms; killed`);
      resolve({ code: -1, output: `Timed out after ${timeoutMs}ms` });
    }, timeoutMs);

    const finish = (result: { code: number; output: string }) => {
      if (settled) {
        return;
      }
      settled = true;
      clearTimeout(timer);
      if (result.code !== 0) {
        log.warn(`$ ${executable} ${args.join(' ')} exited with code ${result.code}: ${result.output.slice(-500)}`);
      }
      resolve(result);
    };

    child.on('error', (error) => finish({ code: -1, output: error.message }));
    child.on('close', (code) => finish({ code: code ?? -1, output: output.trim() }));
  });
}

/**
 * Where the engine's Python lives: bundled inside the packaged extension, or the
 * repository's own `.github` tree when running the extension straight from a checkout.
 *
 * `config.py` reads its prompts from `<parent>/prompts`, so both layouts keep `scripts/`
 * and `prompts/` as siblings. Checked in this order, packaged layout first: a packaged
 * install never has the repo's `.github` tree alongside it, so the first match is always
 * the right one in practice.
 */
function locateEngine(extensionPath: string): { scriptsDir: string; requirements: string } {
  const candidates = [
    { root: path.join(extensionPath, 'python'), requirements: path.join(extensionPath, 'python', 'requirements.txt') },
    { root: path.join(extensionPath, '..', '.github'), requirements: path.join(extensionPath, '..', 'requirements.txt') },
  ];
  for (const candidate of candidates) {
    const scriptsDir = path.join(candidate.root, 'scripts');
    if (fs.existsSync(path.join(scriptsDir, 'local_review.py'))) {
      return { scriptsDir, requirements: candidate.requirements };
    }
  }
  throw new DependencyError(
    'Could not find the review engine (local_review.py). Reinstall the extension, or run `npm run bundle-python` in the extension folder if you are developing it.',
  );
}

/** Interpreters worth trying, best first: the explicit setting, then the Python extension's. */
function interpreterCandidates(configured: string, fromPythonExtension: string): string[] {
  if (process.platform === 'win32') {
    return [configured, fromPythonExtension, 'py', 'python'].filter(Boolean);
  }
  // Versioned names matter: a bare `python3` is often an older system/pyenv Python while
  // Homebrew installs a newer one only as `python3.X`. The Homebrew dirs are listed by
  // absolute path because an editor launched from the macOS Dock does not inherit the
  // shell's PATH, so `/opt/homebrew/bin` is usually missing from it.
  const versioned = ['python3.14', 'python3.13', 'python3.12', 'python3.11'];
  const homebrew = ['/opt/homebrew/bin', '/usr/local/bin']
    .flatMap((dir) => versioned.map((name) => path.join(dir, name)))
    .filter((candidate) => fs.existsSync(candidate));
  return [configured, fromPythonExtension, 'python3', ...versioned, ...homebrew, 'python'].filter(Boolean);
}

/**
 * Candidate-ordering policy for `resolvePythonEnv`: an explicitly configured path wins
 * outright; otherwise the managed venv is preferred over ad hoc system interpreters.
 */
function candidateInterpreters(configuredPath: string, managedVenvPython: string, fromPythonExtension: string): string[] {
  return configuredPath ? [configuredPath] : [managedVenvPython, ...interpreterCandidates('', fromPythonExtension)];
}

async function isUsableInterpreter(executable: string, log: vscode.LogOutputChannel): Promise<boolean> {
  // 3.11 is the floor: the engine annotates with `X | None` unions and uses `NotRequired`.
  const { code } = await run(executable, ['-c', 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'], log);
  return code === 0;
}

/**
 * Run `fn` over `items`, at most `limit` calls in flight at once, preserving result order.
 *
 * A plain `Promise.all(items.map(fn))` would fire every call at once regardless of how long
 * `items` is; this keeps concurrency bounded however many candidates there are.
 */
async function mapWithConcurrencyLimit<T, R>(items: T[], limit: number, fn: (item: T) => Promise<R>): Promise<R[]> {
  const results: R[] = new Array(items.length);
  let nextIndex = 0;
  async function worker(): Promise<void> {
    for (let index = nextIndex++; index < items.length; index = nextIndex++) {
      results[index] = await fn(items[index]);
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return results;
}

/**
 * The first `candidates` entry that is a usable interpreter, checked concurrently rather than
 * one at a time: each check is a subprocess spawn bounded by `DEFAULT_RUN_TIMEOUT_MS`, so a
 * sequential scan pays that timeout in full for every unusable candidate ahead of a good one.
 * Bounded to `CANDIDATE_PROBE_CONCURRENCY` in flight regardless of how many candidates there
 * are, so a long candidate list can't spawn dozens of processes at once. Priority order is
 * preserved by picking the earliest candidate whose check succeeded, not whichever check
 * happens to finish first.
 */
async function firstUsableInterpreter(candidates: string[], log: vscode.LogOutputChannel): Promise<string | undefined> {
  const usable = await mapWithConcurrencyLimit(candidates, CANDIDATE_PROBE_CONCURRENCY, (candidate) =>
    isUsableInterpreter(candidate, log),
  );
  const index = usable.findIndex(Boolean);
  return index === -1 ? undefined : candidates[index];
}

async function missingImports(executable: string, provider: Provider, log: vscode.LogOutputChannel): Promise<string[]> {
  const moduleSet = _MODULE_SET_BY_PROVIDER[provider];
  const probe = _PROBE_BY_PROVIDER[provider];

  // Written to a temp file rather than passed via `-c`: the probe grows with the number of
  // modules checked, and a long enough command-line argument risks hitting OS length limits.
  const probeDir = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'fussy-review-probe-'));
  const probeFile = path.join(probeDir, 'probe.py');
  try {
    await fs.promises.writeFile(probeFile, probe, 'utf8');
    const { code, output } = await run(executable, [probeFile], log);
    if (code !== 0) {
      log.debug(`Probe script failed with full output: ${output}`);
      throw new DependencyError(`Could not check for missing Python packages: ${output.slice(-500)}`);
    }
    return output.split('\n').map((line) => line.trim()).filter((line) => moduleSet.has(line));
  } finally {
    await fs.promises.rm(probeDir, { recursive: true, force: true }).catch((err) => log.debug(`Failed to clean up probe dir: ${err.message}`));
  }
}

/**
 * Resolve the interpreter and engine location for a review run.
 *
 * A managed virtual environment is preferred over a bare system interpreter once it
 * exists, since it is the only one this extension is allowed to install into.
 */
export async function resolvePythonEnv(
  context: vscode.ExtensionContext,
  configuredPath: string,
  log: vscode.LogOutputChannel,
  engine: { scriptsDir: string; requirements: string } = locateEngine(context.extensionPath),
): Promise<PythonEnv> {
  const managedVenvPython = venvPython(managedVenvRoot(context));
  const fromPythonExtension = vscode.workspace
    .getConfiguration('python')
    .get<string>('defaultInterpreterPath', '')
    .trim();
  const candidates = candidateInterpreters(configuredPath, managedVenvPython, fromPythonExtension).filter((candidate) => {
    const isMissingManagedVenv = candidate === managedVenvPython && !fs.existsSync(managedVenvPython);
    return !isMissingManagedVenv;
  });

  const winner = await firstUsableInterpreter(candidates, log);
  if (winner) {
    log.info(`Using Python interpreter: ${winner}`);
    return { executable: winner, ...engine };
  }

  throw new DependencyError(
    'No Python 3.11+ interpreter found. Install Python 3.11 or newer, or point `fussyReview.pythonPath` at one.',
  );
}

/**
 * Create the managed virtual environment and install the engine's requirements into it.
 *
 * Returns the interpreter to use afterwards. Installing into a virtual environment rather
 * than the resolved interpreter keeps a system or project Python untouched.
 *
 * `bootstrapExecutable` lets a caller that already resolved an interpreter (e.g. via
 * `resolvePythonEnv`) hand it over directly, skipping the redundant re-resolution; when
 * omitted, one is resolved internally as before.
 */
export async function installDependencies(
  context: vscode.ExtensionContext,
  configuredPath: string,
  log: vscode.LogOutputChannel,
  bootstrapExecutable?: string,
): Promise<string> {
  const engine = locateEngine(context.extensionPath);
  const venvRoot = managedVenvRoot(context);
  const venvPythonPath = venvPython(venvRoot);

  if (!fs.existsSync(venvPythonPath)) {
    const executable = bootstrapExecutable ?? (await resolvePythonEnv(context, configuredPath, log, engine)).executable;
    log.info(`Creating virtual environment at ${venvRoot}`);
    await fs.promises.mkdir(context.globalStorageUri.fsPath, { recursive: true });
    // --clear: a leftover environment whose base Python was uninstalled keeps its dangling
    // `python` links otherwise, and the pip step below then fails with ENOENT.
    const venvResult = await run(executable, ['-m', 'venv', '--clear', venvRoot], log, INSTALL_RUN_TIMEOUT_MS);
    if (venvResult.code !== 0) {
      throw new DependencyError(`Could not create a virtual environment: ${venvResult.output}`);
    }
  }

  log.info(`Installing ${path.basename(engine.requirements)} into ${venvRoot}`);
  const installResult = await run(
    venvPythonPath,
    ['-m', 'pip', 'install', '--disable-pip-version-check', '-r', engine.requirements],
    log,
    INSTALL_RUN_TIMEOUT_MS,
  );
  log.debug(installResult.output);
  if (installResult.code !== 0) {
    throw new DependencyError(`pip install failed: ${installResult.output.split('\n').slice(-5).join(' ')}`);
  }
  return venvPythonPath;
}

/**
 * Ensure `env` can import everything a review needs, offering to install what is missing.
 *
 * Returns the env to run with — the managed interpreter when an install happened.
 */
export async function ensureDependencies(
  context: vscode.ExtensionContext,
  env: PythonEnv,
  provider: Provider,
  configuredPath: string,
  log: vscode.LogOutputChannel,
): Promise<PythonEnv | undefined> {
  const missing = await missingImports(env.executable, provider, log);
  if (missing.length === 0) {
    return env;
  }

  log.warn(`Missing Python packages: ${missing.join(', ')}`);
  const choice = await vscode.window.showWarningMessage(
    `Fussy Review needs ${missing.length} Python package(s) it cannot import: ${missing.join(', ')}.`,
    INSTALL_BUTTON_LABEL,
    'Cancel',
  );
  if (choice !== INSTALL_BUTTON_LABEL) {
    return undefined;
  }

  const managedInterpreter = await vscode.window.withProgress(
    { location: vscode.ProgressLocation.Notification, title: 'Fussy Review: installing Python dependencies…' },
    () => installDependencies(context, configuredPath, log),
  );
  return { ...env, executable: managedInterpreter };
}
