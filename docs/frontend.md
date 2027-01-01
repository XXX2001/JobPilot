# Frontend (Svelte)

The `frontend/` folder is a SvelteKit 2 and Svelte 5 single-page application. It is built to static
files and served by the backend. The menu has five screens: Today, Jobs, Applications, Documents and
Settings.

Screens, components, calls to the backend, live updates, build, tests and known limits are on
[Frontend](architecture/frontend.md). Every route is in
[frontend routes](reference/generated/frontend-routes.md).

## Stack

| Concern | Choice |
| --- | --- |
| Framework | SvelteKit 2 on Svelte 5 (`$state`, `$props`, `$effect`) |
| Build | Vite (`frontend/vite.config.ts`) |
| Output | static adapter with `index.html` as fallback (`frontend/svelte.config.js`) |
| Styling | Tailwind CSS with CSS variables for dark and light (`frontend/src/app.css`, `frontend/tailwind.config.js`) |
| Shared parts | `frontend/src/lib/components/ui/`: page title, card, row, button, tabs and others ([look](architecture/frontend.md#look)) |
| Dark mode | `mode-watcher`, dark until somebody chooses (`frontend/src/app.html`) |
| Icons | `lucide-svelte` |
| Tests | Vitest (`frontend/vitest.config.ts`) |

## Commands

```bash
cd frontend
npm ci
npm run build    # writes frontend/build/
npm run check    # svelte-check
npm run test     # Vitest
```

`npm run dev` starts Vite on its own port. It has no proxy: set `VITE_API_BASE_URL` to the address of
the backend.

## First run

While set-up is incomplete, Today sends you to `/onboarding` once per browser session
(`frontend/src/lib/utils/onboarding.ts#shouldAutoRedirect`). The four steps are: you, CV, keywords,
and a source with a first batch.
