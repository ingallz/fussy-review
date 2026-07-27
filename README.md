# 🤖 Multi-Agent PR Review with Gemini AI

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](#-license)
[![Powered by Gemini](https://img.shields.io/badge/Powered%20by-Gemini%20AI-4285F4)](https://aistudio.google.com/)

An automated GitHub Action for Pull Request code reviews powered by **Google Gemini AI** using a **Multi-Agent Architecture (5 Independent AI Reviewers)**.

Drop it into any repository's workflow and every PR gets an instant, structured review — inline comments, no manual setup beyond an API key.

---

## 📚 Table of Contents

- [Key Features](#-key-features)
- [Live Examples](#-live-examples)
- [Setup & Usage Guide](#-setup--usage-guide)
- [Configuration Reference](#️-configuration-reference)
- [Repository Structure](#-repository-structure)
- [License](#-license)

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
  - Automatically deranks to fallback models (`gemini-3.5-flash` → `gemini-2.5-flash` → `gemini-2.5-flash-lite`...) upon encountering API errors or rate limits (`429`).
  - Resets back to the primary preferred model for each subsequent agent rule execution.

- 💬 **Direct Line-by-Line Inline Comments**:
  - Posts inline review comments directly onto specific code lines in the GitHub PR **Files changed** tab.

---

## 👀 Live Examples

Want to see the action in action before wiring it into your own repo? Browse real, closed pull requests reviewed end-to-end by all 5 agents:

**➡️ [View example reviews on closed PRs](https://github.com/ingallz/fussy-review/pulls?q=is%3Apr+is%3Aclosed)**

Each linked PR shows the actual inline comments the agents posted and the chunking behavior on larger diffs — a good reference for what to expect on your own pull requests.

---

## 🚀 Setup & Usage Guide

### Step 1: Add `GEMINI_API_KEY` to Repository Secrets

1. Get a free or paid API key from [Google AI Studio](https://aistudio.google.com/).
2. Navigate to your GitHub Repository → **Settings** → **Secrets and variables** → **Actions**.
3. Click **New repository secret**:
   - **Name**: `GEMINI_API_KEY`
   - **Secret**: Paste your Gemini API key.

---

### Step 2: Create a GitHub Workflow

Create a file named `.github/workflows/pr-review.yml` in your repository:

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
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
```

*Note: `GITHUB_TOKEN` does not need to be set — the action uses the token GitHub automatically provisions for the workflow run. Every input is optional — omit the whole `with:` block to run all 5 agents and post findings of every severity.*

---

## ⚙️ Configuration Reference

| Secret (`env:`) | Required | Description |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | Yes | Google Gemini API key from AI Studio. |

| Input (`with:`) | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `agents` | No | all enabled | One `slug: true\|false` per line to enable/disable individual agents. Valid slugs: `reliability`, `performance`, `maintainability`, `correctness`, `readability`. Omitted agents default to enabled. |
| `min_severity` | No | `nit` | Lowest severity worth posting: `blocker`, `warning`, or `nit`. Findings below the threshold are discarded before anything is posted. |
| `max_comments_per_agent` | No | `10` | Hard cap on findings kept per agent per diff chunk, most severe first. |
| `max_context_chars` | No | `60000` | Budget for the read-only reference context (full source of every scope the diff touches). Set to `0` to disable it. |
| `max_scope_lines` | No | `150` | A function or class longer than this contributes its name to the reference context but not its body. |

---

## 📁 Repository Structure

```text
.
├── .github/
│   ├── scripts/
│   │   ├── ai_service.py         # Gemini API client, retries & model deranking
│   │   ├── comment_filters.py    # Severity threshold, noise budget & same-line merging
│   │   ├── config.py             # Environment variables, model hierarchy & severity settings
│   │   ├── diff_parser.py        # Diff parsing, chunking & line anchoring
│   │   ├── github_service.py     # GitHub REST API service (Diff & Review comments)
│   │   ├── reference_context.py  # Full source of every scope the diff touches
│   │   ├── review.py             # Main entrypoint orchestrating the 5 review agents
│   │   ├── schemas.py            # Definitive Pydantic schemas for AI outputs
│   │   ├── scope_resolver.py     # AST lookup of the functions/classes a diff touches
│   │   └── tree_sitter_parsers.py # Per-extension tree-sitter parser factory
│   ├── prompts/                # System prompts for the 5 specialized agents
│   │   ├── _common.md          # Shared context limits, evidence bar & output contract
│   │   ├── correctness.md
│   │   ├── maintainability.md
│   │   ├── performance.md
│   │   ├── readability.md
│   │   └── reliability.md
│   └── workflows/
│       └── pr-review.yml       # GitHub Actions workflow definition
├── action.yml                  # Composite GitHub Action manifest
├── requirements.txt             # Pinned Python dependencies installed by the action
└── README.md
```

---

## 📄 License

MIT License.
