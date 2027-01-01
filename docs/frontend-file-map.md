# Frontend File Map

Every application-code file in `frontend/src/`, its single responsibility, what it imports internally, and what backend endpoints or stores it uses.

Generated files (`.svelte-kit/`, `node_modules/`) and config files (`app.html`, `app.d.ts`, `vite.config.ts`) are excluded.

---

## Routes (`frontend/src/routes/`)

| File | Responsibility | Depends on (internal) | Uses |
|------|---------------|----------------------|------|
| `routes/+layout.svelte` | Root shell: navigation (five screens and their tabs), dark-mode toggle, WS status indicator, daily-limit pill, hotkey wire-up, global modals | `stores/websocket`, `stores/dailyLimit`, `components/StatusBar`, `components/LoginRequiredModal`, `components/HotkeyHelp`, `utils/{hotkeys,screens}` | `GET /api/applications/limit-status` (via store); WS `/ws` |
| `routes/+page.svelte` | Today page: the loop of the day, new matches, week stats, source health; first-run redirect | `lib/api`, `stores/websocket`, `components/{TodayLoop,NewMatchesFeed,WeekStats,SourceHealthPills,ReadyStrip}`, `utils/onboarding` | `GET /api/today`, `GET /api/settings/status`; WS new-match messages |
| `routes/queue/+page.svelte` | Jobs page: card list, Auto/Manual/Skip mode selector, batch-scan trigger, keyboard navigation, auto-apply confirm modal | `lib/api`, `stores/websocket`, `components/CVReviewPanel`, `components/FloatingEmoji`, `components/BatchPipelineTracker`, `utils/easterEggs`, `utils/hotkeys` | `GET /api/queue`, `POST /api/queue/refresh`, `GET /api/queue/status`, `PATCH /api/queue/{id}/skip`, `PATCH /api/queue/{id}/status`; WS `apply_review` / `status` messages |
| `routes/+error.svelte` | SvelteKit error boundary: displays HTTP status + playful error copy | `components/FloatingEmoji`, `utils/easterEggs` | — |
| `routes/tracker/+page.svelte` | Application Tracker: tabbed Kanban (All / Needs follow-up), status drag-and-drop, event log, rejection milestone toasts, CSV export link | `lib/api`, `components/KanbanBoard`, `components/FloatingEmoji`, `components/EasterEggToast`, `utils/easterEggs` | `GET /api/applications`, `PATCH /api/applications/{id}`, `POST /api/applications/{id}/events` |
| `routes/cv/+page.svelte` | CV page: drag-and-drop `.tex` upload, tailored CV history list with PDF/diff links | `lib/api`, `components/FloatingEmoji`, `utils/easterEggs` | `GET /api/settings/profile`, `POST /api/settings/profile/cv-upload`, `GET /api/documents` |
| `routes/settings/+page.svelte` | Settings page with four groups of sections; `?tab=` opens one section. The Sites section says whether LinkedIn and Indeed may be used with your sign-in | the section components below, `utils/{screens,keepInView}` | `GET /api/browser/signed-in-sites`; each tab calls its own endpoints |
| `routes/analytics/+page.svelte` | Statistics page: summary stats, 30-day daily trend chart, setup wizard gate | `lib/api`, `components/SetupWizard` | `GET /api/analytics/summary`, `GET /api/analytics/trends`, `GET /api/settings/status` |
| `routes/jobs/[id]/+page.svelte` | Job detail view: full description, score indicator, apply controls, tailored-CV diff tab | `lib/api`, `components/ScoreIndicator`, `utils/easterEggs` | `GET /api/queue/{id}`, `POST /api/applications/{match_id}/apply`, `GET /api/documents/{id}/diff` |

---

## Components (`frontend/src/lib/components/`)

| File | Responsibility | Depends on (internal) | Uses |
|------|---------------|----------------------|------|
| `components/StatusBar.svelte` | Bottom status bar: last WS message, batch-progress narration | `stores/websocket`, `utils/easterEggs` | WS `status` messages (reads some legacy type names) |
| `components/LoginRequiredModal.svelte` | Modal prompted by `login_required` WS message; sends `login_done` / `login_cancel` back | `stores/websocket` | WS `login_required`; sends `login_done` / `login_cancel` |
| `components/HotkeyHelp.svelte` | `?`-triggered modal listing active keybindings grouped by route | `utils/hotkeys` (`helpOpen`, `activeBindings`) | — |
| `components/BatchPipelineTracker.svelte` | Animated step-progress display shown while a batch scan is running | `stores/websocket` | WS `status` messages (`progress` field drives step states) |
| `components/CVReviewPanel.svelte` | Step-through review panel: shows tailored CV diff per job, triggers apply, registers route hotkeys | `lib/api`, `components/DiffBlock`, `components/EasterEggToast`, `utils/easterEggs`, `utils/hotkeys` | `GET /api/queue/{id}`, `POST /api/applications/{match_id}/apply`; `GET /api/documents/{id}/diff` |
| `components/KanbanBoard.svelte` | Drag-and-drop Kanban with status columns, card expansion, event log entry | `lib/api`, `components/ScoreIndicator`, `stores/websocket`, `utils/easterEggs` | `GET /api/queue/{id}` (for job title/company); emits `update` / `addEvent` events to parent |
| `components/ScoreIndicator.svelte` | SVG ring gauge displaying a match score (0–100) in green / yellow / red | — | — |
| `components/DiffBlock.svelte` | Side-by-side or inline word-diff view for a single CV section | `utils/wordDiff` | — |
| `components/EasterEggToast.svelte` | Auto-dismissing toast with emoji for milestones / fun messages | — | — |
| `components/FloatingEmoji.svelte` | Animated floating emoji for empty states and error pages | — | — |
| `components/SetupWizard.svelte` | Setup wizard: AI and keys, CV template, keywords, criteria, form model, accounts | `components/settings/{CriteriaTab,FormModelTab}`, `components/BrowserLogins` | `/api/settings/*`, `/api/shortlist/criteria`, `/api/form-model` |
| `components/BrowserLogins.svelte` | Sign-in state of the JobPilot Chrome, per site | `lib/api` | `GET /api/browser/status`, `POST /api/browser/open` |
| `components/settings/SessionSites.svelte` | The three site switches and the job-site password | `lib/api` | `/api/browser/signed-in-sites`, `/api/settings/job-site-password` |
| `components/TodayLoop.svelte` | Top of Today: new jobs, sent out of the limit, waiting for you, automation level | `lib/api`, `stores/dailyLimit`, `utils/{autopilot,prepare,todayLoop}` | `GET /api/queue`, `GET /api/queue/status`, `GET /api/applications`, `GET /api/prepare`, `GET /api/autopilot` |
| `components/ReadyStrip.svelte` | What is ready or missing, on the Today page | `lib/api` | `/api/browser/status`, `/api/monitor/status`, `/api/settings/status` |
| `components/settings/CriteriaTab.svelte` | Shortlist criteria and what is sent to sort jobs | `lib/api`, `types/assist`, `utils/formModel` | `GET/PUT /api/shortlist/criteria` |
| `components/settings/FormModelTab.svelte` | Form model mode, server, what is sent, confirmation and test | `lib/api`, `types/assist`, `utils/formModel` | `GET/PUT /api/form-model`, `POST /api/form-model/test` |
| `components/settings/AutopilotTab.svelte` | Autopilot switch, options, hours, pause, and the text the owner confirms | `lib/api`, `types/assist`, `utils/{autopilot,formModel}` | `GET/PUT /api/autopilot`, `POST /api/autopilot/pause` |
| `components/AutopilotBar.svelte` | Line on the Jobs page while autopilot is on or paused | `lib/api`, `types/assist`, `utils/{autopilot,formModel}` | `GET /api/autopilot`, `POST /api/autopilot/pause` |
| `components/settings/AnswersTab.svelte` | Stored answers and common questions | `lib/api`, `types/assist` | `/api/answers`, `/api/answers/starter` |

---

## Stores (`frontend/src/lib/stores/`)

| File | Responsibility | Depends on (internal) | Uses |
|------|---------------|----------------------|------|
| `stores/websocket.ts` | WebSocket singleton: `connectWs()`, exponential-backoff reconnect, `messages` readable, `wsStatus` writable, `loginPrompt` writable, typed `send()`, `onWsConnect()` callback registry | `types/ws` (`asWSMessage`, `ClientMessage`) | WS `/ws` endpoint |
| `stores/dailyLimit.ts` | Lazy-loaded readable for daily application limit; polls every 60 s; `limitColour()` helper | `lib/api` | `GET /api/applications/limit-status` |

---

## Utils (`frontend/src/lib/utils/`)

| File | Responsibility | Depends on (internal) | Uses |
|------|---------------|----------------------|------|
| `utils/hotkeys.ts` | Global single-key hotkey dispatcher: `register()` / `deregister()` per route, `handle()` keydown listener, `helpOpen` / `activeBindings` stores, `setCurrentRoute()` for layout sync | — | — |
| `utils/easterEggs.ts` | Pure string-lookup helpers for playful copy: rejection milestones, empty-state messages, loading quips, batch-completion toasts, CV toasts, profile status | — | — |
| `utils/formModel.ts` | Error text and helpers of the form model screen (tests in `formModel.test.ts`) | `types/assist` | — |
| `utils/autopilot.ts` | What a change newly allows, and its texts (tests in `autopilot.test.ts`) | `types/assist` | — |
| `utils/screens.ts` | The five screens, their routes, and the groups of Settings (tests in `screens.test.ts`) | — | — |
| `utils/keepInView.ts` | Scrolls to a section and keeps it in view while the page above it loads | — | — |
| `utils/todayLoop.ts` | What is new and sent today, and what waits for the owner, counted once (tests in `todayLoop.test.ts`) | `types/{assist,today}` | — |
| `utils/wordDiff.ts` | LCS-based word-level diff: `wordDiff(original, edited) → DiffSpan[]` | — | — |

---

## Types (`frontend/src/lib/types/`)

| File | Responsibility | Depends on (internal) | Uses |
|------|---------------|----------------------|------|
| `types/assist.ts` | Types of criteria, form model, answers and the prepare queue routes | — | — (type-only) |
| `types/ws.ts` | TypeScript mirror of `backend/api/ws_models.py`: `WSMessage` discriminated union (server→client), `ClientMessage` union (client→server), `asWSMessage()` narrowing guard | — | — (type-only; mirrors backend Pydantic models) |

---

## Top-level lib (`frontend/src/lib/`)

| File | Responsibility | Depends on (internal) | Uses |
|------|---------------|----------------------|------|
| `lib/api.ts` | `apiFetch<T>(path, options)` — thin `fetch` wrapper: prepends `VITE_API_BASE_URL`, sets `Content-Type: application/json`, throws on non-2xx | — | All REST endpoints (called by every page and several components) |
| `lib/index.ts` | SvelteKit `$lib` package marker (empty, boilerplate) | — | — |
