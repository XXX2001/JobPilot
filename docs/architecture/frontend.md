# Frontend

**Audience:** anyone who changes a screen, adds a call to the backend or debugs what the browser shows.

This page says what each screen is for and how the frontend talks to the backend. Read it before you change anything under `frontend/`.

## What it is

The frontend is a SvelteKit application, compiled to static files and run entirely in the browser. It shows the data and sends commands through the [API](api.md). It holds no business state that the backend does not have, apart from short-lived browser storage such as the identifiers of pending reviews. It does not render on a server: `frontend/svelte.config.js#adapter-static` builds a single-page application with `index.html` as fallback.

## What lives where

Paths are under `frontend/src/`. Every route is listed in [frontend-routes.md](../reference/generated/frontend-routes.md).

| File or folder | What it holds | Rule it must keep |
|---|---|---|
| `frontend/src/routes/+layout.svelte` | Navigation (five screens, and the tabs of a grouped screen), toasts, global dialogs, status bar, hotkey wiring | Global UI lives here, once |
| `frontend/src/routes/` | One folder per screen | A screen loads its own data |
| `frontend/src/lib/components/` | Shared components; `settings/` has one component per settings section | Commands go through `apiFetch` |
| `frontend/src/lib/stores/` | `websocket.ts`, `toast.ts`, `dailyLimit.ts`; patterns in `frontend/src/lib/stores/README.md` | Components read stores, they do not open sockets |
| `frontend/src/lib/api.ts`, `frontend/src/lib/api/gmail.ts` | HTTP client and Gmail calls | One place for the session |
| `frontend/src/lib/types/` | Hand-written types for REST (`api.ts`, `today.ts`, `assist.ts`) and WebSocket (`ws.ts`) | Kept in step with the backend by hand |
| `frontend/src/lib/utils/` | Pure functions, with their tests beside them | Logic worth a test goes here, not in a component |

### Screens

The navigation has five screens. `frontend/src/lib/utils/screens.ts#SCREENS` says which routes each one groups: Today (`/`), Jobs (`/queue`, `/jobs/[id]`), Applications (`/tracker`, `/inbox`, `/analytics`), Documents (`/cv`, `/letters`) and Settings. A grouped screen shows its routes as tabs. The routes did not move, so notifications and old links open the same page.

| Route | Screen | What it is for |
|---|---|---|
| `/` | `frontend/src/routes/+page.svelte` | Today: the loop (`frontend/src/lib/components/TodayLoop.svelte`: new jobs, sent, waiting for you, automation), readiness strip, source health, new matches, week figures. While set-up is incomplete, sends the user to onboarding once per session |
| `/onboarding` | `frontend/src/routes/onboarding/+page.svelte` | First run in four steps: you, CV, keywords, a source and a first batch |
| `/queue` | `frontend/src/routes/queue/+page.svelte` | Jobs: shortlist, prepare queue, autopilot bar, batch progress, review of documents, apply |
| `/jobs/[id]` | `frontend/src/routes/jobs/[id]/+page.svelte` | One match: description, score explanation, CV differences, linked mails, apply |
| `/tracker` | `frontend/src/routes/tracker/+page.svelte` | What was sent and what may have been; the applications as a Kanban board, follow-ups, notes |
| `/inbox` | `frontend/src/routes/inbox/+page.svelte` | Mails not linked to an application |
| `/cv` | `frontend/src/routes/cv/+page.svelte` | Upload of the base CV and history of tailored CVs |
| `/letters` | `frontend/src/routes/letters/+page.svelte` | Letter history, preview, regeneration |
| `/settings` | `frontend/src/routes/settings/+page.svelte` | Four groups: You (profile, criteria, answers), Search (preferences, sites, sources, monitor), Automation (level, form model, phone page), System (integrations, status). `?tab=` names a section: it opens the group and scrolls to the section (`frontend/src/lib/utils/screens.ts#settingsPlace`) |
| `/analytics` | `frontend/src/routes/analytics/+page.svelte` | Statistics: counts, trends and a set-up wizard |
| error | `frontend/src/routes/+error.svelte` | Error page |

All settings sections stay mounted and only the active group is visible, so unsaved edits survive a change of group.

### Shared components

| Component (in `lib/components/`) | Role |
|---|---|
| `PrepareList.svelte`, `OpenQuestions.svelte`, `SentButtons.svelte`, `LinkPrompt.svelte` | Forms being filled, their questions, "sent or not sent", a missing employer link |
| `ShortlistRow.svelte`, `CVReviewPanel.svelte`, `ApplyReviewModal.svelte`, `DiffBlock.svelte` | Pick jobs, check documents, approve a filled form |
| `SentList.svelte`, `KanbanBoard.svelte`, `LinkApplicationModal.svelte` | Tracker and mail linking |
| `LoginRequiredModal.svelte`, `StatusBar.svelte`, `HotkeyHelp.svelte` | Global, mounted by the layout |
| `TodayLoop.svelte`, `ReadyStrip.svelte`, `NewMatchesFeed.svelte`, `WeekStats.svelte`, `SourceHealthPills.svelte` | The parts of Today |
| `AutopilotBar.svelte`, `BatchPipelineTracker.svelte`, `StepTrace.svelte` | State of automation and of a search on Jobs; the steps of one form |
| `BrowserLogins.svelte`, `GmailConnectCard.svelte`, `SetupWizard.svelte` | Set-up |

### Look

The colours are CSS variables in `frontend/src/app.css`, one set for dark and one for light. `frontend/tailwind.config.js#tone` maps the Tailwind colour names to them: green is good, amber and yellow warn, red is bad, blue informs. Use those names, not hex values, so a screen follows both modes. There is one font, from the system, and no decorative animation. The look asks nothing of the network.

## How it works

### One action traced: preparing forms

1. The queue screen registers its hotkeys and loads matches, the shortlist report, sites and the batch state (`frontend/src/routes/queue/+page.svelte#syncBatchStatus`).
2. The user ticks jobs and presses Prepare. The screen posts to `/api/prepare` with `frontend/src/lib/api.ts#apiFetch`.
3. `apiFetch` calls `frontend/src/lib/api.ts#ensureSession` first, because this is a command.
4. A refusal carries extra fields, which the screen reads with `errorBody` to point at the jobs concerned.
5. `frontend/src/lib/components/PrepareList.svelte` reads the queue again, and keeps polling while a form is queued or filling (`frontend/src/lib/utils/prepare.ts#refreshDelay`). It waits while the page is hidden.
6. When the user comes back to the tab, it asks the backend to check the waiting forms (`frontend/src/lib/components/PrepareList.svelte#comeBack`).

```mermaid
flowchart LR
  S[Screen or component] -->|apiFetch| H[HTTP /api]
  H --> S
  B[Backend events] -->|WebSocket /ws| W[stores/websocket.ts]
  W --> M[messages store]
  W --> L[loginPrompt]
  W --> T[toasts]
  M --> S
```

### Calls and types

- `frontend/src/lib/api.ts#apiFetch` sends cookies, sets the JSON content type except for `FormData`, returns `undefined` for 204 and throws `frontend/src/lib/api.ts#ApiError` for other failures.
- The session is memoized: it is asked once, and again after a 401 (`frontend/src/lib/api.ts#resetSession`). A command that gets 401 is retried once.
- `frontend/src/lib/utils/formModel.ts#errorText` turns an error into a sentence for the user.
- Calls use `apiFetch`; an address that the browser loads itself comes from `frontend/src/lib/api.ts#apiUrl`.
- There is no code generation. The types are copies of the backend models.

### WebSocket client

`frontend/src/lib/stores/websocket.ts#connectWs` opens one socket for the application. It gets the session first, then connects to the same host (or to `VITE_API_BASE_URL`).

- Known messages are appended to the `messages` store, which keeps the last 200. A screen that subscribes also gets the old ones.
- `login_required` opens the dialog through `loginPrompt`; the dialog answers `login_done` or `login_cancel`.
- `gmail_message_received` raises a toast (`frontend/src/lib/stores/toast.ts#pushToast`), and so does `captcha_detected` (`frontend/src/lib/utils/captchaToast.ts#captchaToast`).
- After a drop it reconnects with exponential backoff and random jitter, at most 30 s apart (`frontend/src/lib/utils/backoff.ts#nextBackoffDelay`).
- `frontend/src/lib/stores/websocket.ts#onWsConnect` lets a screen re-read state after a reconnect.
- A pending review is also kept in browser storage and re-read over HTTP (`frontend/src/lib/components/ApplyReviewModal.svelte#recoverPendingReviews`).

### Stores and hotkeys

A Svelte store is a value that components subscribe to. `frontend/src/lib/stores/dailyLimit.ts#dailyLimit` counts its subscribers: it polls the daily limit only while something shows it. `frontend/src/lib/utils/hotkeys.ts` is a registry of key bindings per route; the layout sends every key press to it, and a screen registers on mount and deregisters on destroy.

### Build and serving

`npm run build` in `frontend/` writes `frontend/build/`. The backend serves it at `/` through `backend/main.py#SPAStaticFiles`: unknown paths return `index.html`, hashed files under `/_app/immutable/` are cached for a year, and the rest is revalidated. Without a build, the backend logs a warning and serves only the API. The launcher refuses to start without it. The Docker image builds it in its own stage (`Dockerfile#frontend-builder`).

For development, `npm run dev` starts Vite on its own port. `frontend/vite.config.ts` has no proxy, so `VITE_API_BASE_URL` must point at the backend.

## Interfaces

- Calls: the HTTP routes in [api-routes.md](../reference/generated/api-routes.md) and the WebSocket described in [API](api.md).
- Offers: the screens in [frontend-routes.md](../reference/generated/frontend-routes.md).

## Rules

- A command goes through `apiFetch`, which carries the session. `frontend/src/lib/api.test.ts#establishes`
- Do not set `Content-Type` for a `FormData` body. `frontend/src/lib/api.test.ts#REGRESSION`
- A review decision names the snapshot on screen, is retried with the same key after a network failure and not after a conflict (`frontend/src/lib/utils/reviewDecision.ts#submitReviewDecision`). `frontend/src/lib/utils/reviewDecision.test.ts#idempotency`
- The documents sent are the ones that were reviewed (`frontend/src/lib/utils/documentSelection.ts#applyRequestBody`). `frontend/src/lib/utils/documentSelection.test.ts#use_base_cv`
- Automatic apply is offered only when the server says it is enabled; an unknown answer counts as disabled (`frontend/src/routes/queue/+page.svelte#autoSubmitEnabled`).
- A new message type goes into `frontend/src/lib/types/ws.ts#asWSMessage`, or the client drops it.
- The frontend has 0 type errors and 0 warnings in CI (continuous integration, `.github/workflows/ci.yml#--fail-on-warnings`).

## Settings

| Name | Effect |
|---|---|
| `VITE_API_BASE_URL` | Build-time base address of the backend; empty means the same origin |

The settings the screens edit belong to the backend: see [config-vars.md](../reference/generated/config-vars.md).

## Tests

- `npm run test` runs Vitest in a Node environment (`frontend/vitest.config.ts#environment`). The tests are `frontend/src/lib/api.test.ts` and the `*.test.ts` files in `frontend/src/lib/utils/`. `fetch` and browser storage are stubbed.
- `npm run check` runs `svelte-check` (`frontend/package.json#svelte-check`).
- No component or end-to-end browser test exists in `frontend/`.

## Known limits

- "Sent today" on the Today page counts the applications that reached an employer (`frontend/src/lib/utils/todayLoop.ts#sentToday`), among the 200 newest. "Today's quota" and the count in the sidebar come from `/api/applications/limit-status`, which counts a form that is being filled and not one that the owner sent from its tab. The two can differ.
- The `messages` store is typed `any[]`, so the compiler does not catch such drift.
- In the tracker, "Add note", the menu entry "Heard Back" and a drag to the "Heard Back" column always fail with HTTP 422: the API accepts neither the event types `note` and `heard_back` nor the status `heard_back` (`frontend/src/lib/components/KanbanBoard.svelte#heard_back`, `backend/api/applications.py#CreateEventRequest`). Nothing is changed by the failure.
- No screen handles `captcha_resolved`; the CAPTCHA toast leaves by itself. A CAPTCHA (human verification check) also shows in the prepare list through the request's `waiting_for` field.
- The mail toast links to the tracker when `linked_application_id` is not null. Only the reader of the JobPilot Chrome sets that field (`backend/gmail/mailbox_tracking.py#store`); for the Gmail connection the toast points to the inbox.
- The PDF frame of the Letters page and the CV link of a job page are relative addresses, so they ignore `VITE_API_BASE_URL`.
- No screen calls CV regeneration (`/api/documents/{match_id}/regenerate`).
- Behaviour of the development set-up with two origins was not run for this page.

## Related

- [API](api.md)
- [Generated screen list](../reference/generated/frontend-routes.md)
