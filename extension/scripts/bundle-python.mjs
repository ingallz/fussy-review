/**
 * Copies the review engine into the extension so a packaged .vsix carries it.
 *
 * `config.py` resolves its prompts as `<parent of scripts>/prompts`, so the two directories
 * have to stay siblings. Running from a checkout needs none of this — `python-env.ts` falls
 * back to the repository's own `.github` tree.
 */

import { cp, mkdir, rm } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const extensionRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const repoRoot = dirname(extensionRoot);
const target = join(extensionRoot, 'python');

const COPIES = [
  { from: join(repoRoot, '.github', 'scripts'), to: join(target, 'scripts') },
  { from: join(repoRoot, '.github', 'prompts'), to: join(target, 'prompts') },
  { from: join(repoRoot, 'requirements.txt'), to: join(target, 'requirements.txt') },
];

// A stale copy would ship code the repository no longer has, so the target is rebuilt.
await rm(target, { recursive: true, force: true });
await mkdir(target, { recursive: true });

for (const { from, to } of COPIES) {
  await cp(from, to, {
    recursive: true,
    // Compiled bytecode is interpreter-specific and would be dead weight in the package.
    filter: (source) => !source.includes('__pycache__'),
  });
  console.log(`bundled ${from} -> ${to}`);
}
