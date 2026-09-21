/**
 * What the extension offers to choose from: providers, the five agents, the severity floor.
 *
 * Pure data, deliberately free of any `vscode` import, so the settings box's markup can be
 * rendered and checked without an editor host — and so there is exactly one list to keep in
 * step with `config.py`, rather than one in the UI and another in the code that runs.
 */

export const CONFIG_SECTION = 'fussyReview';

export type Provider = 'gemini' | 'nvidia' | 'antigravity';

/**
 * Each provider's key env var, the name shown to the user, and where a key comes from.
 *
 * `keyless` marks a backend that reviews through a locally installed CLI carrying its own
 * credentials: thre is no key to prompt for, store, or pass through, so every part of the
 * extension that deals in API keys skips it rather than asking for one that does not exist.
 */
export const PROVIDER_KEYS: Record<
  Provider,
  { env: string; title: string; label: string; hint: string; keyUrl: string; keyless?: true }
> = {
  gemini: {
    env: 'GEMINI_API_KEY',
    title: 'Gemini — Google AI Studio',
    label: 'Google AI Studio',
    hint: 'Paste your Gemini API key from aistudio.google.com',
    keyUrl: 'https://aistudio.google.com/apikey',
  },
  nvidia: {
    env: 'NVIDIA_API_KEY',
    title: 'NVIDIA NIM — NVIDIA Build',
    label: 'NVIDIA Build',
    hint: 'Paste your nvapi-… key from build.nvidia.com',
    keyUrl: 'https://build.nvidia.com/',
  },
  antigravity: {
    env: '',
    title: 'Antigravity — local agy CLI',
    label: 'Antigravity CLI',
    hint: 'No key needed — reviews run through the agy CLI already installed on this machine',
    keyUrl: 'https://antigravity.google/',
    keyless: true,
  },
};

/**
 * The five agents, in the order the settings box lists them.
 *
 * The slug is the contract with `config._ALL_AGENTS`; the label and blurb live here so the UI
 * and the thing it configures cannot drift into describing different agents.
 */
export const REVIEW_AGENTS = [
  { slug: 'reliability', label: 'Reliability & Security', blurb: 'Vulnerabilities, data leakage, exception handling' },
  { slug: 'performance', label: 'Performance & Scalability', blurb: 'Bottlenecks, resource leaks, query patterns' },
  { slug: 'maintainability', label: 'Maintainability', blurb: 'Structure, complexity, modularity' },
  { slug: 'correctness', label: 'Correctness', blurb: 'Logic bugs, edge cases, runtime crashes' },
  { slug: 'readability', label: 'Readability', blurb: 'Naming, formatting, code cleanliness' },
] as const;

/**
 * Known models per provider, strongest first with their catalog RPM — mirrors
 * `.github/scripts/model_catalog.py`'s fallback ladders by hand; there is no runtime bridge
 * between the two.
 *
 * The settings box seeds its model list from this catalog, but the list it builds is free-form:
 * any entry can be reordered, removed, or given its own RPM, and a name outside this catalog is
 * simply added rather than rejected — for a self-hosted NVIDIA NIM endpoint, for instance.
 */
export const MODEL_CATALOG: Record<Provider, readonly { name: string; rpm: number }[]> = {
  gemini: [
    { name: 'gemini-3.6-flash', rpm: 5 },
    { name: 'gemini-3.5-flash', rpm: 5 },
    { name: 'gemini-3-flash-preview', rpm: 5 },
    { name: 'gemini-3.5-flash-lite', rpm: 15 },
    { name: 'gemini-3.1-flash-lite', rpm: 15 },
  ],
  antigravity: [
    { name: 'gemini-3.8-flash-high', rpm: 10 },
    { name: 'gemini-3.7-flash-medium', rpm: 10 },
    { name: 'claude-sonnet-4-6', rpm: 10 },
    { name: 'gpt-oss-120b-medium', rpm: 10 },
  ],
  nvidia: [
    { name: 'minimaxai/minimax-m3', rpm: 25 },
    { name: 'deepseek-ai/deepseek-v4-flash', rpm: 25 },
    { name: 'z-ai/glm-5.2', rpm: 25 },
    { name: 'thinkingmachines/inkling', rpm: 25 },
    { name: 'stepfun-ai/step-3.7-flash', rpm: 25 },
    { name: 'deepseek-ai/deepseek-v4-pro', rpm: 25 },
    { name: 'nvidia/nemotron-3-super-120b-a12b', rpm: 25 },
  ],
};

/** Mirrors `model_catalog.DEFAULT_RPM`: the budget assumed for a model added outside the catalog. */
export const DEFAULT_MODEL_RPM = 10;

/** Severity floor options, most severe first — the order `config.SEVERITY_ORDER` uses. */
export const SEVERITY_CHOICES = [
  { value: 'blocker', label: 'Blocker only', blurb: 'Quietest. Wrong results, data loss, security holes, outage risk' },
  { value: 'warning', label: 'Warning and above', blurb: 'Skips optional polish, keeps anything with a real cost' },
  { value: 'nit', label: 'Everything', blurb: 'Includes nits. The default' },
] as const;
