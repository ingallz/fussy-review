# Fussy Review — Multi-Agent Code Review for VS Code

Watches your **unstaged git changes** and reviews them with **5 independent AI agents** before you stage, commit, or open a pull request.

Entirely local: no GitHub account, no token, no pull request. The only thing that leaves your machine is the diff, sent to the model provider you configure.

This is the same review engine as the [Multi-Agent PR Review](../README.md) GitHub Action — the same five specialist prompts, the same severity model, the same tree-sitter reference context — pointed at your working tree instead of a pull request.

---

## What it does

**Monitors.** The activity-bar view and the status bar always show which files have unstaged changes and how much changed in each. That part is free — it runs `git diff --numstat`, nothing else, and never calls a model.

**Reviews on request.** Press the ▶ button (or run **Fussy Review: Review Unstaged Changes**) and five agents read the diff concurrently:

| Agent | Looks for |
| :--- | :--- |
| **Readability** | Naming, formatting, code cleanliness |
| **Correctness** | Logic bugs, edge cases, type errors, runtime crashes |
| **Maintainability** | Structure, complexity, modularity |
| **Performance & Scalability** | Bottlenecks, resource leaks, query patterns |
| **Reliability & Security** | Vulnerabilities, data leakage, exception handling |

Findings land in the **Problems panel** as diagnostics (`blocker` → Error, `warning` → Warning, `nit` → Info) and in the tree grouped under their file.

Reviews never run on their own. Nothing is triggered by saving, and no model call happens until you ask for one.

### Included in the review

- **New, untracked files.** The change most worth reviewing is a file you just created, and `git diff` alone would not show it. Files over 200 KB are skipped, and the tree labels them as such.
- **The full source of every function and class the diff touches**, read from disk via tree-sitter (Python, JS/JSX, TS/TSX, Go). A diff carries only three lines of surrounding context, so a guard clause just outside a hunk looks absent and gets reported as missing. This block fixes that. It is read-only — findings can still only be filed against added lines.

### Not included

- Staged changes, committed work, and branch comparisons. The extension is deliberately scoped to what you are still writing. The Python engine supports those scopes if you want them from a terminal — see [CLI usage](#cli-usage).

---

## Setup

1. **Install Python 3.11 or newer**, if you do not have it. The extension will offer to create its own virtual environment and install the engine's dependencies into it — your system and project Pythons are left alone.
2. **Store an API key**: run **Fussy Review: Set API Key** from the Command Palette.

| Provider | Where to get a key |
| :--- | :--- |
| `gemini` (default) | [Google AI Studio](https://aistudio.google.com/) |
| `nvidia` | [NVIDIA Build](https://build.nvidia.com/) — an `nvapi-…` key |
| `antigravity` | No key — see [Reviewing through the Antigravity CLI](#reviewing-through-the-antigravity-cli) |

The key goes into VS Code's encrypted `SecretStorage`, not into settings JSON. If you already export `GEMINI_API_KEY` or `NVIDIA_API_KEY` in your environment, the extension uses that and never asks.

3. **Edit something** and press ▶.

---

## Commands

| Command | What it does |
| :--- | :--- |
| **Review Unstaged Changes** | Reviews every unstaged change with all enabled agents |
| **Review Unstaged Changes in Current File** | Same, narrowed to the active file — the cheapest useful run |
| **Copy Fix-It Prompt for an AI Coding Agent** | Copies every finding as one paste-ready prompt for Claude Code, Cursor, or Copilot |
| **Cancel Running Review** | Stops the run and abandons in-flight requests |
| **Clear Findings** / **Refresh Unstaged Changes** | Housekeeping |
| **Set API Key** / **Clear Stored API Key** | Credential management |
| **Install Python Dependencies** | Rebuilds the managed virtual environment |
| **Show Log** | Opens the output channel with the engine's own logging |

### The fix-it prompt

Rather than reading each finding and fixing it by hand, **Copy Fix-It Prompt** folds the whole review into a single prompt — instructions, every finding, its severity, the file, the line, and the exact offending code — and puts it on your clipboard. Paste it into a coding agent and it has the full work list.

The prompt explicitly tells the agent that a finding may be a false positive and to reject it with a reason rather than contort the code.

---

## Settings

| Setting | Default | Meaning |
| :--- | :--- | :--- |
| `fussyReview.provider` | `gemini` | `gemini`, `nvidia`, or `antigravity` |
| `fussyReview.model` | *(empty)* | Pin a model, e.g. `gemini-3.6-flash`. Empty starts from the strongest in the provider's fallback ladder |
| `fussyReview.nvidiaBaseUrl` | *(empty)* | Point at a self-hosted NIM container |
| `fussyReview.agents` | all `true` | Per-agent toggle. Each disabled agent is one fewer model call |
| `fussyReview.minSeverity` | `nit` | `blocker` gives a quiet, high-signal review |
| `fussyReview.maxCommentsPerAgent` | `10` | Cap per agent per chunk, most severe kept first |
| `fussyReview.maxDiffChars` | `35000` | Larger diffs are split into chunks reviewed in sequence |
| `fussyReview.maxContextChars` | `60000` | Budget for the reference context. `0` disables it |
| `fussyReview.maxScopeLines` | `150` | A longer function contributes its name but not its body |
| `fussyReview.pythonPath` | *(empty)* | Interpreter to use. Empty auto-detects, then falls back to the managed virtual environment |

### Keeping the cost down

A full run is `5 agents × chunks` model calls. To spend less:

- **Review Unstaged Changes in Current File** instead of everything.
- Turn off agents you do not need in `fussyReview.agents`.
- Set `fussyReview.minSeverity` to `warning` or `blocker` — this filters after the call, so it buys signal rather than money.

Findings are cheap to re-check: the model deranks automatically down its fallback ladder on rate limits, so a `429` degrades the review rather than failing it.

---

## Reviewing through the Antigravity CLI

Set `fussyReview.provider` to `antigravity` and reviews run through the [`agy`](https://antigravity.google/) CLI already installed on your machine, against whatever subscription it is signed in with. There is no API key to store — the settings panel hides the key box entirely for this provider.

Each agent becomes one `agy --print` subprocess, constrained to the review schema with the CLI's own `--json-schema` flag, so the free-form agent answer comes back as the same structured result the hosted providers return. Slash-command expansion is disabled for those runs: a diff line starting with `/` would otherwise be read as one of your own commands.

Two things to expect, compared with the hosted backends:

- **It is slower.** A turn is a whole agent run, not a single completion — a minute or more per agent per chunk. Reviewing one file at a time is the comfortable way to use it.
- **The model names are the CLI's.** `agy models` lists them (`gemini-3.8-flash-high`, `claude-sonnet-4-6`, …); they are not the API model ids the other providers use.

`ANTIGRAVITY_BIN` overrides which binary is invoked, if `agy` is not on your `PATH`.

---

## Line numbers and edits

Findings are anchored to line numbers from the diff as it stood when the review ran. Keep editing and those numbers shift. Each finding also carries the normalized text of its line, and the extension re-anchors against the file's current contents within ±30 lines — so a diagnostic follows its line through unrelated edits above it.

Fix the underlying code and the finding does not disappear on its own; **Clear Findings** or another review is what clears it.

---

## CLI usage

The engine is a plain Python entrypoint, and it supports scopes the extension does not surface:

```bash
export GEMINI_API_KEY=…
python .github/scripts/local_review.py --scope unstaged   # what the extension reviews
python .github/scripts/local_review.py --scope staged     # staged changes only
python .github/scripts/local_review.py --scope working    # staged + unstaged
python .github/scripts/local_review.py --scope branch --base main
python .github/scripts/local_review.py --scope working --path src/api.py
```

It writes one JSON object per line on stdout and human-readable logging on stderr.

---

## Development

```bash
cd extension
npm install
npm run compile        # or: npm run watch
```

Press <kbd>F5</kbd> to launch an Extension Development Host. Run straight from a checkout, the extension finds the engine at `../.github/scripts`; `npm run bundle-python` copies it into `extension/python/` for packaging, which `vscode:prepublish` does automatically.

```bash
npm run package        # builds a .vsix
```

Publishing to the Marketplace additionally needs a 128×128 PNG at `resources/marketplace-icon.png` referenced by an `icon` field, and a `LICENSE` file.

## License

MIT
