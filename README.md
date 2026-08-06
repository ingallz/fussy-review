# 🤖 Multi-Agent PR Review with Gemini AI or NVIDIA NIM

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](#-license)
[![Powered by Gemini](https://img.shields.io/badge/Powered%20by-Gemini%20AI-4285F4)](https://aistudio.google.com/)
[![Powered by NVIDIA NIM](https://img.shields.io/badge/Powered%20by-NVIDIA%20NIM-76B900)](https://build.nvidia.com/)

Code review powered by **Google Gemini AI** or **NVIDIA NIM** using a **Multi-Agent Architecture (5 Independent AI Reviewers)**, in two places:

- **As a GitHub Action.** Drop it into any repository's workflow and every PR gets an instant, structured review — inline comments, no manual setup beyond an API key.
- **As a VS Code extension.** The same five agents review your **unstaged changes** locally, before you stage or commit. No GitHub account, token, or pull request involved. See **[Use it in VS Code](#-use-it-in-vs-code)**.

Both run the same engine: the same prompts, the same severity model, the same tree-sitter reference context. Only the diff source and where the findings land differ.

---

## 📚 Table of Contents

- [Quick Overview](#-quick-overview)
- [Key Features](#-key-features)
- [Live Examples](#-live-examples)
- [Use it in VS Code](#-use-it-in-vs-code)
- [Setup & Usage Guide](#-setup--usage-guide)
- [Configuration Reference](#️-configuration-reference)
- [Repository Structure](#-repository-structure)
- [License](#-license)

---

## ⚡ Quick Overview

### How it works

```mermaid
flowchart TD
    A[PR diff / unstaged changes] --> B{Diff too large?}
    B -->|Yes| C[Split into chunks]
    B -->|No| D[Single chunk]
    C --> E["Build reference context<br/>(tree-sitter reads the full function/class touched)"]
    D --> E

    subgraph Agents["5 independent AI agents — run in parallel"]
        direction LR
        R[Readability]
        Co[Correctness]
        M[Maintainability]
        P[Performance]
        S[Reliability & Security]
    end

    E --> Agents
    Agents --> G["Merge same-line findings, filter by severity"]
    G --> H[GitHub inline comments / VS Code Problems panel]
```

A raw diff only shows a few lines around each change, so a model can easily miss a guard clause sitting just outside it and report it as missing. The tree-sitter step fixes that by handing each agent the full source of the function or class the diff touches, not just the hunk.

### Install in VS Code (fastest way)

```bash
code --install-extension extension/fussy-review-0.1.0.vsix
```

Then, in VS Code: run **Fussy Review: Set API Key** from the Command Palette, paste a free key from [Google AI Studio](https://aistudio.google.com/), edit a file, and press ▶. No GitHub account, push, or PR needed — findings show up in the **Problems** panel.

### Install for PR reviews on GitHub

1. Add a `GEMINI_API_KEY` repository secret (**Settings → Secrets and variables → Actions**) — get a key at [Google AI Studio](https://aistudio.google.com/).
2. Create `.github/workflows/pr-review.yml`:
   ```yaml
   name: Multi-Agent PR Review
   on:
     pull_request:
       types: [opened, synchronize, reopened]
   permissions:
     contents: read
     pull-requests: write
   jobs:
     review:
       runs-on: ubuntu-latest
       steps:
         - uses: actions/checkout@v5
         - uses: ingallz/fussy-review@latest
           env:
             GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
   ```
3. Open a PR — the review posts automatically as inline comments.

*(Full configuration — per-agent toggles, NVIDIA NIM, severity thresholds — below.)*

---

## 🌟 Key Features

- 🤖 **5 Independent Specialist AI Agents**:
  1. **Readability**: Code cleanliness, formatting, naming conventions, and readability.
  2. **Correctness**: Logic bugs, edge cases, type errors, and potential runtime crashes.
  3. **Maintainability**: Architectural structure, code complexity, modularity, and extensibility.
  4. **Performance & Scalability**: Performance bottlenecks, resource leaks, and query optimization.
  5. **Reliability & Security**: Security vulnerabilities, data leakage, and exception handling.

- 🎚️ **Severity-Aware Findings**:
  - Every finding carries a machine-readable `severity` (`blocker` / `warning` / `nit`) and the ID of the rule it violates, rendered as `⛔ **[Correctness · C3 · blocker]** …`.
  - Set `min_severity` to suppress everything below a threshold — e.g. `blocker` for a quiet, high-signal review on busy repositories.

- 🔇 **Noise Control**:
  - Each agent is capped at `max_comments_per_agent` findings per chunk, most severe kept first.
  - Findings from different agents that land on the **same line are merged into one comment** instead of stacking up, and all agents post through a **single review** per chunk.
  - Shared prompt contract holds the agents to an evidence bar: they only report what is visible in the diff, instead of guessing about code they cannot see.

- 🔎 **Full-Scope Reference Context**:
  - A PR diff carries only three unchanged lines around each hunk, so a guard clause just outside a hunk looks absent and gets reported as missing. Every agent is additionally given the **complete current source of each function and class the diff touches**, read from the checked-out tree via tree-sitter (Python, JS/JSX, TS/TSX, Go).
  - That block is read-only: findings can still only be filed against added (`+`) lines of the diff.
  - Tune with `max_context_chars` (default `60000`, `0` disables) and `max_scope_lines` (default `150`, above which a scope contributes its name only).

- 📦 **Smart Auto-Chunking for Large PRs**:
  - Automatically splits large PR diffs into manageable chunks ($\le 35,000$ characters / ~350–400 lines of code) to review 100% of the diff sequentially without losing context or hitting API rate limits.

- 🛡️ **Auto Model Fallback & Reset (Deranking)**:
  - Automatically deranks to fallback models (`gemini-3.6-flash` → `gemini-3.5-flash` → `gemini-3.5-flash-lite`…, or `z-ai/glm-5.2` → `openai/gpt-oss-120b` → …) upon encountering API errors or rate limits (`429`).
  - Resets back to the primary preferred model for each subsequent agent rule execution.

- 🔌 **Two Interchangeable Model Backends**:
  - `provider: gemini` (default) talks to Google AI Studio; `provider: nvidia` talks to the OpenAI-compatible endpoint of [NVIDIA Build / NIM](https://build.nvidia.com/) — the same code path serves a self-hosted NIM container via `NVIDIA_BASE_URL`.
  - Findings are requested as JSON-schema-constrained output on both backends, so the structured contract the agents answer against does not change with the provider.
  - Every model in the NVIDIA ladder is one that verifiably honours that schema; a model that answers with a fenced block or a reasoning preamble is still recovered instead of losing the agent's whole run.

- 💬 **Direct Line-by-Line Inline Comments**:
  - Posts inline review comments directly onto specific code lines in the GitHub PR **Files changed** tab.

- 🤖 **One-Paste Fix-It Prompt** (`post_fix_prompt: true`):
  - Adds a final comment on the PR conversation that folds the whole review into **a single ready-to-paste prompt** for an AI coding agent (Claude Code, Cursor, Copilot…) — instructions, every finding, its severity, the file, the line, and the exact offending code.
  - Sits in a collapsed `<details>` block inside a fenced code block, so it never buries the conversation and GitHub renders a one-click copy button on it.
  - No more opening **Files changed** and transcribing each inline comment by hand: copy once, paste, and the agent has the full work list with locations.

---

## 👀 Live Examples

Want to see the action in action before wiring it into your own repo? Browse real, closed pull requests reviewed end-to-end by all 5 agents:

**➡️ [View example reviews on closed PRs](https://github.com/ingallz/fussy-review/pulls?q=is%3Apr+is%3Aclosed)**

Each linked PR shows the actual inline comments the agents posted and the chunking behavior on larger diffs — a good reference for what to expect on your own pull requests.

---

## 💻 Use it in VS Code

A pull-request review arrives after you have already pushed. The extension moves the same five agents to the moment the code is still in your editor.

It **watches your unstaged changes** — the activity-bar view and the status bar always show which files changed and by how much, which costs nothing but a `git diff --numstat`. **Reviewing is an explicit action**: press ▶ and the agents read the diff. Nothing is triggered by saving, and no model call happens until you ask for one.

Findings land in the **Problems panel** as diagnostics (`blocker` → Error, `warning` → Warning, `nit` → Info) and in the tree grouped under their file. **Copy Fix-It Prompt** puts the whole review on your clipboard as one prompt for Claude Code, Cursor, or Copilot.

New, untracked files are included — the change most worth reviewing is the file you just created, and `git diff` alone would not show it.

### Getting started

```bash
cd extension
npm install
npm run compile
npm run package          # produces fussy-review-0.1.0.vsix
code --install-extension fussy-review-0.1.0.vsix
```

Python 3.11+ is the only prerequisite; the extension offers to create its own virtual environment and install the engine's dependencies into it, leaving your system and project Pythons alone.

Full command list, settings, and cost-control notes: **[extension/README.md](extension/README.md)**.

### The engine is also a CLI

The local entrypoint runs standalone, and supports scopes the extension deliberately does not surface:

```bash
export GEMINI_API_KEY=…
python .github/scripts/local_review.py --scope unstaged            # what the extension reviews
python .github/scripts/local_review.py --scope staged              # staged changes only
python .github/scripts/local_review.py --scope working             # staged + unstaged
python .github/scripts/local_review.py --scope branch --base main  # the branch's own work
python .github/scripts/local_review.py --scope working --path src/api.py
```

It writes one JSON object per line on stdout and human-readable logging on stderr, so it drops into a pre-commit hook or any other tooling without a GitHub token.

---

## 🚀 Setup & Usage Guide

Add the API key secret for your provider (table in [Configuration Reference](#️-configuration-reference)), then create the workflow below. See [Quick Overview](#-quick-overview) for the minimal version of these same two steps.

### Full workflow example

```yaml
name: Multi-Agent PR Review

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  pull-requests: write

jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout repository
        uses: actions/checkout@v5

      - name: Run Multi-Agent Code Review
        uses: ingallz/fussy-review@latest
        with:
          agents: |
            reliability: false
            performance: true
            maintainability: true
            correctness: true
            readability: false
          min_severity: warning
          post_fix_prompt: true
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
```

*Note: `GITHUB_TOKEN` does not need to be set — the action uses the token GitHub automatically provisions for the workflow run. Every input is optional — omit the whole `with:` block to run all 5 agents and post findings of every severity.*

To review through NVIDIA NIM instead, set the `provider` input and pass the matching secret:

```yaml
      - name: Run Multi-Agent Code Review
        uses: ingallz/fussy-review@latest
        with:
          provider: nvidia
          model: z-ai/glm-5.2      # optional; omit to start from the strongest model in the ladder
        env:
          NVIDIA_API_KEY: ${{ secrets.NVIDIA_API_KEY }}
```

NVIDIA Build's free tier allows roughly **40 requests per minute** account-wide, and its larger reasoning models take appreciably longer per chunk than Gemini's flash tier — the per-request timeout defaults to 300s for `nvidia` versus 120s for `gemini`.

---

## ⚙️ Configuration Reference

| Secret (`env:`) | Required | Description |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | When `provider: gemini` | Google Gemini API key from AI Studio. |
| `NVIDIA_API_KEY` | When `provider: nvidia` | NVIDIA Build API key (`nvapi-…`). |

| Input (`with:`) | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `provider` | No | `gemini` | Model backend: `gemini` or `nvidia`. |
| `model` | No | strongest in ladder | Pin the model to start deranking from, e.g. `gemini-3.6-flash`, `z-ai/glm-5.2`, `openai/gpt-oss-120b`. |
| `agents` | No | all enabled | One `slug: true\|false` per line to enable/disable individual agents. Valid slugs: `reliability`, `performance`, `maintainability`, `correctness`, `readability`. Omitted agents default to enabled. |
| `min_severity` | No | `nit` | Lowest severity worth posting: `blocker`, `warning`, or `nit`. Findings below the threshold are discarded before anything is posted. |
| `max_comments_per_agent` | No | `10` | Hard cap on findings kept per agent per diff chunk, most severe first. |
| `max_context_chars` | No | `60000` | Budget for the read-only reference context (full source of every scope the diff touches). Set to `0` to disable it. |
| `max_scope_lines` | No | `150` | A function or class longer than this contributes its name to the reference context but not its body. |
| `post_fix_prompt` | No | `false` | Post one extra comment on the PR conversation holding every finding of the run as a single ready-to-paste prompt for an AI coding agent. Covers the findings that run posted — repeats already reported by an earlier run stay in that run's own summary comment. |

Additional knobs are read straight from the environment (`env:`) and rarely need changing:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `NVIDIA_BASE_URL` | `https://integrate.api.nvidia.com/v1` | Point at a self-hosted NIM container instead of NVIDIA Build. |
| `NVIDIA_MAX_TOKENS` | `16384` | Token cap per response, shared by the answer and (on reasoning models) the thinking before it. |
| `NVIDIA_TEMPERATURE` | `0.2` | Sampling temperature for the NVIDIA backend. |
| `REQUEST_TIMEOUT_S` | `120` (gemini) / `300` (nvidia) | Per-request timeout before the attempt is retried or deranked. |
| `MAX_DIFF_CHARS` | `35000` | Chunk size the PR diff is split into. |
| `MAX_CONCURRENT_AGENTS` | `25` | Agents queried in parallel per chunk. |
| `MODEL_LADDER_CONFIG` | built-in catalog | Override the fallback order for the selected provider: one `model` or `model: requestsPerMinute` per line, tried top to bottom. A name outside the built-in catalog is added rather than rejected. Empty keeps the provider's catalog ladder as-is. |

---

## 📁 Repository Structure

```text
.
├── .github/
│   ├── scripts/
│   │   ├── code_context/
│   │   │   ├── reference_context.py  # Full source of every scope the diff touches
│   │   │   ├── scope_resolver.py     # AST lookup of the functions/classes a diff touches
│   │   │   └── tree_sitter_parsers.py # Per-extension tree-sitter parser factory
│   │   ├── diff_processing/
│   │   │   ├── comment_filters.py    # Severity threshold, noise budget & same-line merging
│   │   │   └── diff_parser.py        # Diff parsing, chunking & line anchoring
│   │   ├── services/
│   │   │   ├── providers/
│   │   │   │   ├── base.py             # Provider contract & retryable-generation error
│   │   │   │   ├── gemini_provider.py  # Google Gemini backend (google-genai)
│   │   │   │   └── nvidia_provider.py  # NVIDIA NIM backend (OpenAI-compatible)
│   │   │   ├── ai_service.py         # Rate limiting, retries & model deranking
│   │   │   ├── github_service.py     # GitHub REST API service (Diff, review & PR comments)
│   │   │   └── http_client.py        # Shared GitHub request headers, retries & TLS setup
│   │   ├── reporting/
│   │   │   ├── fix_prompt.py         # Whole run's findings as one paste-ready AI prompt
│   │   │   ├── json_reporter.py      # NDJSON progress events for the IDE extension
│   │   │   └── progress.py           # Reporter contract & the CI console implementation
│   │   ├── config.py             # Every setting resolved from the environment (values only)
│   │   ├── config_resolvers.py   # Validation & normalization behind each config setting
│   │   ├── env_readers.py        # Typed env-var readers (int/float/bool)
│   │   ├── local_diff.py         # Builds the diff to review from the local git repository
│   │   ├── local_review.py       # IDE entrypoint: local changes in, NDJSON findings out
│   │   ├── model_catalog.py      # Per-provider model ladders & their RPM limits
│   │   ├── review.py             # GitHub entrypoint: PR diff in, inline comments out
│   │   ├── review_engine.py      # The shared pipeline both entrypoints run the agents through
│   │   └── schemas.py            # Definitive Pydantic schemas for AI outputs
│   ├── prompts/                # System prompts for the 5 specialized agents
│   │   ├── _common.md          # Shared context limits, evidence bar & output contract
│   │   ├── correctness.md
│   │   ├── maintainability.md
│   │   ├── performance.md
│   │   ├── readability.md
│   │   └── reliability.md
│   └── workflows/
│       └── pr-review.yml       # GitHub Actions workflow definition
├── extension/                  # VS Code extension (see extension/README.md)
│   ├── src/
│   │   ├── change-watcher.ts   # Keeps the unstaged-change set live, without reviewing
│   │   ├── diagnostics.ts      # Findings → Problems panel, re-anchored against edits
│   │   ├── extension.ts        # Activation & command wiring
│   │   ├── findings-store.ts   # The current run's findings, shared by every view
│   │   ├── findings-view.ts    # Activity-bar tree: changed files & their findings
│   │   ├── git.ts              # Repository root & the unstaged file list
│   │   ├── protocol.ts         # The NDJSON contract with local_review.py
│   │   ├── python-env.ts       # Interpreter discovery & managed venv bootstrap
│   │   ├── review-runner.ts    # Spawns the engine, parses its event stream
│   │   ├── review-session.ts   # One review, start to finish
│   │   ├── settings.ts         # VS Code settings → the engine's environment
│   │   └── status-bar.ts       # Unstaged badge, live progress, findings tally
│   └── scripts/bundle-python.mjs # Copies the engine into the packaged .vsix
├── action.yml                  # Composite GitHub Action manifest
├── requirements.txt             # Pinned Python dependencies installed by the action
└── README.md
```

---

## 📄 License

MIT License.
