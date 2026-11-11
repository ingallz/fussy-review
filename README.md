# 🤖 Multi-Agent PR Review

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](#-license)
[![Powered by Gemini](https://img.shields.io/badge/Powered%20by-Gemini%20AI-4285F4)](https://aistudio.google.com/)
[![Powered by NVIDIA NIM](https://img.shields.io/badge/Powered%20by-NVIDIA%20NIM-76B900)](https://build.nvidia.com/)

Code review powered by **Google Gemini AI** or **NVIDIA NIM** using a **Multi-Agent Architecture (5 Independent AI Reviewers)**, in two places:

- **As a GitHub Action.** Drop it into any repository's workflow and every PR gets an instant, structured review — inline comments, no manual setup beyond an API key.
- **As a VS Code extension.** The same five agents review your **unstaged changes** locally, before you stage or commit. No GitHub account, token, or pull request involved. Or run **Fussy Review: Review Branch Changes (Source → Target)**, pick two branches, and the agents review what the source adds on top of the target — a merge request, reviewed locally without checking it out. See **[Use it in VS Code](#-use-it-in-vs-code)**.

Both run the same engine: the same prompts, the same severity model, the same tree-sitter reference context. Only the diff source and where the findings land differ.

---

## 📚 Table of Contents

- [Quick Overview](#-quick-overview)
- [Live Examples](#-live-examples)
- [Use it in VS Code](#-use-it-in-vs-code)
- [Setup & Usage Guide](#-setup--usage-guide)
- [Configuration Reference](#️-configuration-reference)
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

### Reviewing without an API key

Set `fussyReview.provider` to `antigravity` and the five agents run through the [`agy`](https://antigravity.google/) CLI installed on your machine, on whatever subscription it is signed in with — no key to store, nothing to paste. Each agent is one `agy --print` subprocess held to the review schema by the CLI's own `--json-schema` flag, so the findings arrive in the same shape as from the hosted backends. It is markedly slower — a full agent turn per agent per chunk rather than a single completion — so it suits reviewing one file at a time.

This backend is local-only: a GitHub runner has no `agy` installed, so the Action still needs `gemini` or `nvidia`.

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

| Secret (`env:`) | Needed for |
| :--- | :--- |
| `GEMINI_API_KEY` | `provider: gemini` (default) |
| `NVIDIA_API_KEY` | `provider: nvidia` |

| Input (`with:`) | Default | Description |
| :--- | :--- | :--- |
| `provider` | `gemini` | Model backend: `gemini` or `nvidia`. |
| `model` | strongest in ladder | Pin the starting model, e.g. `gemini-3.6-flash`, `z-ai/glm-5.2`. |
| `agents` | all enabled | One `slug: true\|false` per line. Slugs: `reliability`, `performance`, `maintainability`, `correctness`, `readability`. |
| `min_severity` | `nit` | Lowest severity worth posting: `blocker`, `warning`, or `nit`. |
| `max_comments_per_agent` | `10` | Cap on findings kept per agent per diff chunk. |
| `post_fix_prompt` | `false` | Post one extra comment folding every finding into a paste-ready prompt for an AI coding agent. |

More advanced knobs (context size, chunking, model ladders, timeouts) live in `action.yml` and rarely need changing.

---

## 📄 License

MIT License.
