# Multi-provider LLM

> JobPilot talks to LLMs through a provider-agnostic layer: two independent roles (generation, browser agent) each pick a provider via env. The form filler and the shortlist use a separate [form model](#form-model) chosen in the app.

## Overview

The generation and browser-agent calls go through one of two factory functions in
[`backend/llm/factory.py`](../backend/llm/factory.py). Each factory reads a
`*_PROVIDER` setting, imports the matching adapter lazily, and returns an object
satisfying a small `Protocol`. Consumers depend only on the Protocol — they
never import a concrete provider class — so switching providers is a pure
config change.

```
            ┌─────────────────── role: generation ───────────────────┐
LLM_PROVIDER ─► make_llm_client() ─► LLMClient  (Claude CLI | Codex CLI | OpenAICompatClient | AnthropicClient)
                                       │
                                       ├─ CVEditor, CVModifier, JobAnalyzer
                                       ├─ ScraplingFetcher
                                       └─ PlaywrightFormFiller (auto_apply / assisted_apply)

            ┌─────────────────── role: browser agent ────────────────┐
BROWSER_LLM_PROVIDER ─► make_browser_llm() ─► browser_use Chat* (ChatOpenAI)
                                                ├─ AdaptiveScraper
                                                └─ auto_apply / assisted_apply browser-use fallback
```

## Clients and errors

The client protocol, the neutral errors, which task uses which model, the time limits and the record of calls are on the [language models page](architecture/llm.md).

## The factory: `factory.py`

Both factory functions raise a `ValueError` on an unknown value. Imports are deferred inside each branch so an unused provider's SDK is not imported.

### `make_llm_client()` — generation

`LLM_PROVIDER` is `auto` (default), `claude`, `codex`, `openai` or `anthropic`. `auto` picks the first that is available (see [configuration](configuration.md#generation-llm_)). `claude` and `codex` run your logged-in command-line program (`providers/cli_agents.py`); Claude uses `sonnet` unless `LLM_CLI_MODEL` names another model.

### `make_browser_llm()` — browser agent (`factory.py`)

Returns a [browser-use](https://github.com/browser-use/browser-use) `Chat*`
instance, not an `LLMClient` — the browser agent runs its own loop. For
`BROWSER_LLM_PROVIDER` = `openai` / `anthropic` it returns `ChatOpenAI(...)`.
**browser-use ships no `ChatAnthropic`**, so `anthropic` is only usable through an
OpenAI-compatible endpoint and *requires* `BROWSER_LLM_BASE_URL`; without it
the factory raises a clear `ValueError`. The API key is
resolved from `BROWSER_LLM_API_KEY` → `OPENAI_API_KEY` → `ANTHROPIC_API_KEY`,
model defaults to `gpt-4o`.

## Form model

`backend/applier/harness/form_model.py` and `form_config.py`. It is chosen and confirmed in **Settings, Automation, Form model**, separately from `LLM_PROVIDER`. There are two providers:

| Provider | What it is |
|---|---|
| Local | Any OpenAI-compatible server: you give the address and the model name. It must accept images and a strict JSON schema. The key, if any, is `FORM_MODEL_API_KEY`. Redirects are not followed |
| Claude | The logged-in `claude` program, model `sonnet` |

`auto` tries the local server first and continues with Claude on the same page after a connection error, a timeout, two invalid answers or two steps without effect. A model that failed is not asked again for that form. Each provider handles one request at a time.

The Claude calls run with no tools, no settings sources, no MCP servers and no session persistence, with the prompt on stdin, in a temporary directory.

The shortlist, the title gate and the site maps of the board search use the confirmed form model too, and fall back to the writing model while it is off. What is sent in each mode: [applying.md](applying.md#form-model-modes).

## The adapters

### `OpenAICompatClient` (`backend/llm/providers/openai_compat.py`)

Adapter for **any** OpenAI-compatible endpoint — hosted OpenAI, DeepSeek, or a
local server (Ollama, LM Studio, vLLM) via `LLM_BASE_URL`.

- Generation default model `gpt-4o-mini`. How it asks for JSON is on the [language models page](architecture/llm.md#the-adapters).
- Key resolution: `LLM_API_KEY` → `OPENAI_API_KEY`, falling back to `"not-needed"`
  for keyless local servers (`openai_compat.py`).

> **Local reasoning models** (Qwen3, DeepSeek-R1): set `LLM_DISABLE_THINKING=true`
> to skip chain-of-thought — typically a large latency win. `LLM_TIMEOUT_SECONDS`
> defaults to `180` to accommodate the latency of these models (a single
> CV-tailoring call can take 100s+).

### `AnthropicClient` (`backend/llm/providers/anthropic_client.py`)

Generation-only adapter over the Anthropic Messages API.

- Default model `claude-haiku-4-5-20251001`, `max_tokens = 4096`.
- Key resolution: `LLM_API_KEY` → `ANTHROPIC_API_KEY`.
- **No JSON-mode flag exists** on Anthropic, so JSON requests are steered with a
  system instruction (`"Respond with only a single valid JSON object…"`) and
  parsed downstream. It does not ask again after a parse failure: it raises
  `LLMJSONError` (`anthropic_client.py`).

## Provider × role support matrix

| Provider | Generation (`LLM_PROVIDER`) | Browser agent (`BROWSER_LLM_PROVIDER`) |
|---|:---:|:---:|
| **openai** (+ compatible/local) | ✅ `OpenAICompatClient` | ✅ `ChatOpenAI` |
| **claude** / **codex** (CLI) | ✅ `ClaudeCLIClient` / `CodexCLIClient` | — |
| **anthropic** | ✅ `AnthropicClient` | ⚠️ only via OpenAI-compatible endpoint — requires `BROWSER_LLM_BASE_URL`; browser-use has no `ChatAnthropic` |

> Any other vendor exposing an OpenAI-compatible endpoint is reached through the `openai` provider by setting `*_BASE_URL` — it needs no dedicated adapter.

## Startup validation: `Settings.validate_runtime_config`

[`backend/config.py`](../backend/config.py) returns a list of human-readable
generation problems (empty == ready). It is **provider-aware**: it validates only the
credentials the *chosen* provider needs, so a fully-local OpenAI
setup is never asked for a hosted key. The app lifespan stops the startup if it
returns anything (`main.py`).

Checks per role:

- **Generation** (stops the startup): `auto` needs nothing; `claude` and `codex` need the program on PATH. `openai` needs `LLM_BASE_URL`
  (local) **or** `LLM_API_KEY`/`OPENAI_API_KEY` (hosted); `anthropic` needs
  `ANTHROPIC_API_KEY` (or `LLM_API_KEY`).
- **Browser** (`validate_browser_llm_config`, only warns): `openai` needs `BROWSER_LLM_BASE_URL`,
  `BROWSER_LLM_API_KEY` or `OPENAI_API_KEY`; `anthropic` needs `BROWSER_LLM_BASE_URL`.

The `_openai_compatible_ok` helper (`config.py`) encodes the rule that a
configured `*_BASE_URL` (a self-hosted server) satisfies the credential check
even without an API key.

## No embeddings

Job scoring and fit assessment run on a curated skill gazetteer
(`backend/matching/`), with no model call. The embedding role, its
`EMBEDDING_*` settings and `make_embedding_client()` were removed; such keys
left in a `.env` are ignored.

## Related

- [Configuration](configuration.md) — all `*_PROVIDER`, `*_MODEL`, `*_API_KEY`, `*_BASE_URL` env vars
- [Architecture](architecture/README.md) — how the LLM layer fits the overall system
- [API reference](api-reference.md)
- [File map](file-map.md) — `backend/llm/` layout
- [Deployment](deployment.md) — running with hosted vs local providers
- [Project README](../README.md)
