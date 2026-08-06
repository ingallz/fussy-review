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
};

const VENV_DIR_NAME = 'engine-venv';

/** Default bound on a subprocess call: generous for quick interpreter/import checks. */
const DEFAULT_RUN_TIMEOUT_MS = 30_000;
/** Venv creation and `pip install` can legitimately take much longer than a version check. */
const INSTALL_RUN_TIMEOUT_MS = 120_000;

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

function run(
  executable: string,
  args: string[],
  log: vscode.LogOutputChannel,
  timeoutMs = DEFAULT_RUN_TIMEOUT_MS,
): Promise<{ code: number; output: string }> {
  return new Promise((resolve) => {
    log.debug(`$ ${executable} ${args.join(' ')}`);
    const child = spawn(executable, args, { env: process.env, timeout: timeoutMs });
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
 * and `prompts/` as siblings.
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
function interpreterCandidates(configured: string): string[] {
  const fromPythonExtension = vscode.workspace
    .getConfiguration('python')
    .get<string>('defaultInterpreterPath', '')
    .trim();
  const fallbacks = process.platform === 'win32' ? ['py', 'python'] : ['python3', 'python'];
  return [configured, fromPythonExtension, ...fallbacks].filter(Boolean);
}

async function isUsableInterpreter(executable: string, log: vscode.LogOutputChannel): Promise<boolean> {
  // 3.11 is the floor: the engine annotates with `X | None` unions and uses `NotRequired`.
  const { code } = await run(executable, ['-c', 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'], log);
  return code === 0;
}

async function missingImports(executable: string, provider: Provider, log: vscode.LogOutputChannel): Promise<string[]> {
  const modules = [...CORE_IMPORTS, ...PROVIDER_IMPORTS[provider]];
  const moduleSet = new Set(modules);
  const probe = modules.map((name) => `try:\n import ${name}\nexcept ImportError:\n print(${JSON.stringify(name)})`).join('\n');

  // Written to a temp file rather than passed via `-c`: the probe grows with the number of
  // modules checked, and a long enough command-line argument risks hitting OS length limits.
  const probeDir = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'fussy-review-probe-'));
  const probeFile = path.join(probeDir, 'probe.py');
  try {
    await fs.promises.writeFile(probeFile, probe, 'utf8');
    const { code, output } = await run(executable, [probeFile], log);
    if (code !== 0) {
      throw new DependencyError(`Could not check for missing Python packages: ${output.slice(-500)}`);
    }
    return output.split('\n').map((line) => line.trim()).filter((line) => moduleSet.has(line));
  } finally {
    await fs.promises.rm(probeDir, { recursive: true, force: true }).catch(() => {});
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
  const managed = venvPython(path.join(context.globalStorageUri.fsPath, VENV_DIR_NAME));
  const candidates = configuredPath ? [configuredPath] : [managed, ...interpreterCandidates('')];

  for (const candidate of candidates) {
    if (candidate === managed && !fs.existsSync(managed)) {
      continue;
    }
    if (await isUsableInterpreter(candidate, log)) {
      log.info(`Using Python interpreter: ${candidate}`);
      return { executable: candidate, ...engine };
    }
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
 */
export async function installDependencies(
  context: vscode.ExtensionContext,
  configuredPath: string,
  log: vscode.LogOutputChannel,
): Promise<string> {
  const engine = locateEngine(context.extensionPath);
  const venvRoot = path.join(context.globalStorageUri.fsPath, VENV_DIR_NAME);
  const target = venvPython(venvRoot);

  if (!fs.existsSync(target)) {
    const seed = await resolvePythonEnv(context, configuredPath, log, engine);
    log.info(`Creating virtual environment at ${venvRoot}`);
    await fs.promises.mkdir(context.globalStorageUri.fsPath, { recursive: true });
    const created = await run(seed.executable, ['-m', 'venv', venvRoot], log, INSTALL_RUN_TIMEOUT_MS);
    if (created.code !== 0) {
      throw new DependencyError(`Could not create a virtual environment: ${created.output}`);
    }
  }

  log.info(`Installing ${path.basename(engine.requirements)} into ${venvRoot}`);
  const installed = await run(
    target,
    ['-m', 'pip', 'install', '--disable-pip-version-check', '-r', engine.requirements],
    log,
    INSTALL_RUN_TIMEOUT_MS,
  );
  log.debug(installed.output);
  if (installed.code !== 0) {
    throw new DependencyError(`pip install failed: ${installed.output.split('\n').slice(-5).join(' ')}`);
  }
  return target;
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
  const install = 'Install now';
  const choice = await vscode.window.showWarningMessage(
    `Fussy Review needs ${missing.length} Python package(s) it cannot import: ${missing.join(', ')}.`,
    install,
    'Cancel',
  );
  if (choice !== install) {
    return undefined;
  }

  const executable = await vscode.window.withProgress(
    { location: vscode.ProgressLocation.Notification, title: 'Fussy Review: installing Python dependencies…' },
    () => installDependencies(context, configuredPath, log),
  );
  return { ...env, executable };
}
