# The JobPilot Chrome

JobPilot drives one long-lived genuine Chrome on a profile of its own, `$DATA/jobpilot-chrome` (`$DATA` = `JOBPILOT_DATA_DIR`, default `./data`) or the folder chosen with `--chrome-profile`. You sign in there by hand, once. The form driver, the Tier 1 filler and the LinkedIn reader attach to it over CDP. The browser-use filler (Tier 2) never does. Design record: spec decisions D11–D14 ([decision log](decisions-2026-11-14.md)). Proof scripts: `docs/superpowers/proofs/chrome/`.

| Module | Role |
|---|---|
| `jobpilot`, `scripts/launcher/main.py` | Native backend lifecycle and opening the app in JobPilot's Chrome |
| `docker/supervisor.py` | Docker Chrome lifecycle, virtual display and noVNC |
| `backend/browser/chrome.py` | Launch, find, attach, close |
| `backend/browser/choices.py` | Remembered choices: profile folder, sites switched on, paused sites (`$DATA/choices.json`) |
| `backend/browser/sessions.py` | Signed in, signed out or unknown, per site |
| `backend/api/browser.py` | `/api/browser/status`, `/api/browser/open`, `/api/browser/signed-in-sites` |
| `backend/monitor/linkedin_detail.py` | Reads matched LinkedIn job pages in that Chrome. Off by default |
| `backend/applier/form_filler.py` | Tier 1 apply. Attaches when the Chrome runs (`open_context`, commit `ad687bd`) |
| `backend/applier/_strategy_common.py` | Tier 2 apply. Always a browser of its own, so it cannot run in Docker |
| `backend/applier/harness/runner.py` | The [form driver](applying.md#form-driver), used when a form model or `DECISION_MODEL_URL` is set, through `open_context` |
| `frontend/src/lib/components/SetupWizard.svelte` | Step 6 "Accounts" |

## Why a dedicated data dir

- Chrome 136 and later refuse `--remote-debugging-port` on the default user data dir. `ensure_chrome_running` refuses `~/.config/google-chrome` before Chrome gets the chance. The spec measured it on Chrome 157.
- The owner's everyday profile and any managed work profile must never be automated (D11). `choices.is_everyday_profile` refuses the profiles of the usual browsers, also through a symlink, and `check_profile` refuses a folder inside any other Chrome profile, one that cannot be written, or one with other files.
- The profile is the owner's applications browser and is signed into Google (Gmail), reversing D14 on the owner's decision of 2026-11-15: JobPilot uses that session for "Sign in with Google" on job sites and to read verification mail (`harness/mailbox.py`). Chrome Sync stays off. Community reports say Google can refuse sign-in in a browser started with a debug port; if it does, start the same `--user-data-dir` once without `--remote-debugging-port`, sign in, close it, and let JobPilot restart it: the session cookies carry over.

## Launch

### Native launcher

After the [native setup](../README.md#native-setup), run `./jobpilot start`. It checks
`uv`, Google Chrome, the frontend build, Tectonic, `curl`, writer availability and
the app port, starts the backend on loopback, and waits for `/api/health` before
calling `show_app`. That helper starts or reuses the dedicated JobPilot Chrome and
opens or focuses the app tab. The launcher finds Google Chrome on `PATH` or in the
macOS Applications directories. If the app tab cannot open, it prints the URL.

Run `./jobpilot setup` to sign in by hand (see [Signing in](#signing-in)). `./jobpilot status` reports backend health, the profile folder, Chrome and the state of
each sign-in; `./jobpilot logs` follows the backend output.
`./jobpilot stop` leaves Chrome running. `./jobpilot stop --chrome` also closes it
cleanly through CDP and waits until it is gone, so that the logins are saved.

### Signing in

Google refuses a sign-in in a Chrome that a program can control ("This browser or app may not be
secure"). `./jobpilot setup` therefore does this:

1. It reads the sessions in the JobPilot Chrome.
2. For the sites that are not signed in, or cannot be checked, it stops the backend and closes the
   JobPilot Chrome. It asks first when either was already running, because filled forms in its tabs
   are lost.
3. It starts the same profile as a plain Chrome window, with `--user-data-dir` and the sign-in pages
   and nothing else: no remote-control port, no automation flag, no program attached. No program
   types or clicks there. This is not a disguise: it is your own sign-in in an ordinary window.
4. It waits until you close the window, or press Enter.
5. It starts JobPilot again when it was running (without `--autopilot`), else only the controlled
   Chrome, and prints the session states.

`./jobpilot setup` and `./jobpilot status` also say whether forms give the address of the mailbox
that JobPilot reads, and the Today screen shows a line when they do not. When that cannot be read,
the command prints the profile e-mail and asks you to check it. Nothing is changed for you.

While that window is open JobPilot starts no Chrome on the profile. If setup is interrupted, close
the window and run `./jobpilot start`.

While the window is being prepared, setup also adds a "JobPilot" bookmark for the app's address to
the bookmarks bar when it is absent. It edits the file only while no Chrome uses the profile, keeps
the other bookmarks, and leaves a file that it cannot read as it is (`backend/browser/bookmarks.py`).

**Open sign-in pages** on the welcome page opens tabs in the controlled Chrome. That works for job
sites, not for Google.

### Docker (optional)

With `docker compose up -d`, the container supervisor starts Xvfb, Chrome, x11vnc,
noVNC and the backend in order, waiting for each dependency. You control this Chrome
through [the noVNC view](http://127.0.0.1:6080/vnc.html?autoconnect=true), or **Open
the Chrome view** in the app at `http://127.0.0.1:8000`. Read its password from
`data/chrome-view.password` on the Docker host and sign in to Google
there. The profile persists in `/app/data/jobpilot-chrome` (host `data/jobpilot-chrome`).

Compose sets `JOBPILOT_CHROME_VIEW_URL`; only the supervisor owns Chrome's lifecycle
in this mode. Chrome uses a sandbox and the supplied seccomp profile, with CDP on
container loopback port 9222. The supervisor records `DevToolsActivePort` for the
backend's attach helpers.
Neither CDP nor raw VNC (5900) is published; the app and Chrome view are published
on host loopback only.

**In Docker, no fallback browser is ever launched.** Endpoint discovery retries
three one-second probes with pauses (up to roughly five seconds). If Chrome is
still unavailable, `/api/browser/open` returns 503 and the form driver and
Tier 1 fail instead of launching a per-site browser. Tier 2 does not run in Docker. A supervised child
exit stops the other processes; if Chrome's sandbox cannot start, startup fails
closed and never retries with the sandbox disabled. See the [Docker guide](docker.md)
for setup, private remote access and sandbox troubleshooting.

### Native Chrome helper

`ensure_chrome_running(data_dir, port=0, extra_args=(), timeout=20)` returns `{"port", "ws", "version", "reused", "pid"?}` and is idempotent:

1. Applies the whole check of `--chrome-profile` (`choices.check_profile`), each time: an everyday profile, a folder inside another profile, or a folder with files and without JobPilot's marker is refused before anything is written, removed or started, and the message says why. `running_endpoint` applies it too.
2. `_active(data_dir)` reads `DevToolsActivePort` in the data dir and probes `http://127.0.0.1:<port>/json/version`. The WebSocket path must match the file, so a stale file or a port reused by another process is not mistaken for this Chrome. If it is live: `reused: True`.
3. If a Chrome process runs on this dir without a debug port: `RuntimeError` ("close it first"). Otherwise `SingletonLock` decides, as in Chrome: it names a computer and a process. Only when that process is dead on this computer are the `Singleton*` files removed. A lock of another computer, of a live process (also when a new program got the old number) or without a name is left, with a message.
4. Creates the dir with mode 700, removes a stale `DevToolsActivePort`, and starts `/usr/bin/google-chrome --user-data-dir=<dir> <FLAGS> <extra_args> about:blank` in its own session (`start_new_session=True`), so Chrome outlives the app. Output goes to `$DATA/jobpilot-chrome.chrome.log`.
5. Polls `_active` every 0.2 s until the endpoint is up. `RuntimeError` if Chrome exits, `TimeoutError` after `timeout`.

`FLAGS`:

| Flag | Why |
|---|---|
| `--remote-debugging-port=0` | Chrome picks a free loopback port and writes it to `DevToolsActivePort` |
| `--no-first-run`, `--no-default-browser-check` | No first-run dialogs |

Never pass to the dedicated JobPilot Chrome (D12): `--enable-automation`, `--no-sandbox`, `--remote-allow-origins=*`, `--headless`, `--disable-blink-features=AutomationControlled`, or browser-use's `disable_security=True`. Nothing hides that the browser is automated. Tasks close their page, never the context, because the context is the owner's session. `ensure_chrome_running` does not check `extra_args` against this list. Native callers (`show_app` and `POST /api/browser/open`) pass none.

Attaching (`attach()`) uses `no_defaults=True`, so your own tabs keep their dialogs and
downloads. An open dialog box can keep Chrome from answering: JobPilot then stops after 10 s
and asks you to close it. JobPilot's own tab comes from `new_tab()`; dialogs there are refused
and reported while JobPilot drives, and left to you with `owner_answers()` or `hand_over()`.
The new tab opens behind yours and raises no window. It gets focus emulation, so forms can be
filled while the window is covered or minimised.

LinkedIn, Indeed and Welcome to the Jungle are opened with your sign-in only when switched on:
one rule, `choices.signed_in_sites()`. The last choice made with `--sites` or in Settings counts;
without one, `SIGNED_IN_SITES`. All are off by default, because LinkedIn and Indeed prohibit
automation.

When a run finds you signed out of LinkedIn, the site is paused and you are told once. Each later
job stops before a page is opened, until the sign-in is back. Indeed and Welcome to the Jungle
never pause this way, because no session cookie of theirs is proven. Status lines say once that
their sign-in cannot be detected.

Other helpers:

- `running_endpoint()`: the endpoint when the JobPilot Chrome is running, else `None`. It never starts Chrome. Every reader goes through it.
- `close_chrome(ws)`: CDP `Browser.close`. Chrome shuts down cleanly and flushes the cookie DB, which SIGTERM may not do. The native launcher calls it for `./jobpilot stop --chrome`.
- `my_chrome_pids(data_dir)`, `wait_gone(data_dir)`: processes started on this data dir only.
- `open_context(pw, profile_dir, args)`: `(context, attached)`. The JobPilot Chrome's default context; Chrome is started when it is not running (Docker raises an error instead). Only where no Google Chrome is installed, an employer's site still gets a Playwright profile of its own; LinkedIn, Indeed and Welcome to the Jungle never do.

## Risk: the local debug port

The CDP port listens on 127.0.0.1 without authentication. Any local process can find it and drive the logged-in Chrome (demonstrated in the proofs). Accepted for a single-user machine (spec, known unknowns). Automatic closing when idle is not built. Natively, Chrome keeps running after `./jobpilot stop`; use `./jobpilot stop --chrome` to close it. The data dir is mode 700, so other users cannot read `DevToolsActivePort` or the cookies. A process of the same user can. Docker keeps CDP on container loopback without publishing it; stopping the container also stops Chrome.

## API and setup wizard

`backend/api/browser.py`, prefix `/api/browser`:

| Route | Behaviour |
|---|---|
| `GET /status` (`browser_status`) | `{"running": false, "logged_in": {}, "sessions": {}}` when the Chrome is not running. It never starts it. Otherwise `{"running": true, "logged_in": {"google": bool}}`, plus the sites switched on, and `"sessions"`: `signed_in`, `signed_out` or `unknown` for Google and the three sites |
| `POST /open` (`open_browser`) | `ensure_chrome_running(chrome_dir())` in a thread (503 if Chrome does not start). Then opens a tab (`PUT /json/new?<url>`) on each login page in `LOGIN_PAGES` whose site is not logged in: Google/Gmail, and the sites switched on. A site that has a tab gets no second one. Needs the local session, like every POST under `/api` |
| `GET /mailbox` | `{"state": "same" \| "other" \| "unknown", "email"}`: whether the profile e-mail is one of the accounts whose mail JobPilot can read. It reads the title of the Gmail feeds in a background tab and opens no mail; an answer is kept 10 minutes. Addresses are not logged |
| `GET /signed-in-sites` | `{"linkedin": bool, "indeed": bool, "wttj": bool}` |
| `PUT /signed-in-sites` | The switches of Settings, Search, Sites. Takes any of the three; one left out keeps its state |

In Docker, both responses also include `view_url` from `JOBPILOT_CHROME_VIEW_URL`
and `view_password_hint: "data/chrome-view.password"`, never the password itself.
`POST /open` only attaches to the supervised Chrome and opens missing sign-in tabs;
it returns 503 if that Chrome is unavailable. It never calls the native launcher.

Login detection (`browser/sessions.py`) looks for a session cookie by name and expiry, never at its value: LinkedIn's `li_at`, Google's `SID` and Indeed's `PPID`. Indeed's name is unproven, so its absence counts as unknown.

The welcome page's first step ("You") and the setup wizard show the login state with "Open sign-in pages" (`POST /open`) and a refresh (`GET /status`). They ask for Google, and for LinkedIn only when it is switched on. In Docker the control becomes **Open the Chrome view**, opens missing sign-in tabs, and links to noVNC with the host password-file hint.

## Reading LinkedIn job pages

This is off by default. It needs both `LINKEDIN_READER_ENABLED=true` and LinkedIn switched on. LinkedIn prohibits automation and may restrict your account.

The logged-out guest search gives cards without a description (the monitor adapters are signed out; the older rule that all discovery is signed out is [withdrawn](decisions-2027-01-01.md#decided-by-the-owner)). After a `linkedin_guest` poll is committed, the cards that matched are opened once each in the owner's logged-in Chrome, the way the owner would open them. Pages are only read for jobs that already matched, a few at a time. The caller is `_read_linkedin_pages` in the poller ([monitor.md](monitor.md#linkedin-page-reading)).

`backend/monitor/linkedin_detail.py#read_jobs`:

- Returns `{}` without opening anything when `running_endpoint()` is `None`, the URL list is empty, or the budget is spent. Budget = `min(MAX_PER_POLL, MAX_PER_DAY − opened today)`.
- Attaches with `chrome.attach` and uses `browser.contexts[0]`, the owner's session. Each URL gets a new tab, and the tab is closed in `finally`. The context is never closed.
- Pacing: `GAP_S = (6, 18)` s uniform between two pages, plus a 1.5–4 s dwell after the content loads. `goto` waits for `domcontentloaded` (30 s timeout). It then waits until `main` holds more than 400 characters (15 s).
- Caps: `MAX_PER_POLL = 5`, `MAX_PER_DAY = 80`. Each navigation counts, a login wall included. The day counter `_opened` is in memory and resets on restart.
- Login wall: if the page URL lands on `/login`, `/authwall`, `/checkpoint`, `/uas/login` or `/signup` (`_WALL`), it logs a warning and stops reading for this poll. The next poll tries again and spends one page of the cap.
- A page that fails to load or parse is logged and skipped.

`backend/monitor/linkedin_detail.py#parse` returns a description and an apply method. It works on the visible text of `main`, in English and French:

- Description: the text between "About the job" / "À propos de l'offre d'emploi" and the first end marker ("Set alert for similar jobs", "About the company", Premium upsell, or their French forms). Empty when there is no "About the job" heading.
- `apply_method`, from the text above that heading: `closed` ("No longer accepting applications", …), else `easy_apply`, else `external` (a bare "Apply" / "Postuler" line), else `unknown`.

What the poller does with it:

| Outcome | Stored | Notified |
|---|---|---|
| Chrome not running, cap spent, reading off, or reading raised | Card unchanged (title-only, `provisional`) | see [monitor.md](monitor.md#notifications) |
| Page read, description found | `description`, `apply_method`, rescored match | same, if not closed and the new score ≥ `min_score` |
| Page read, no description | `apply_method` only | same, unless closed |
| Closed, or the new score is below `min_score` | as above. The match stays in the queue as `new` | no |
| Seeding poll | Nothing read | nothing is notified on a seed |

This reader never searches or paginates while signed in. It is not the only signed-in use in discovery: the search plan also reads posting pages in this Chrome, and with `CHROME_SEARCH_SITES` (empty by default) it opens LinkedIn results pages there. Owner: [job discovery](architecture/job-discovery.md#reading-postings-in-the-signed-in-chrome).

## Form driver

A confirmed form model (**Settings, Automation, Form model**) or `DECISION_MODEL_URL` turns on the form driver for every site. What it does, what it sends and what it leaves to you is in [applying.md](applying.md#form-driver).

It opens its own tab through `open_context`, in the dedicated JobPilot Chrome, which it starts when needed. Docker fails if its supervised Chrome is unavailable. It never closes an attached context. The filled tab stays open for you. With a launched per-site browser, the driver keeps Playwright, the context and the page in memory until the application process exits. With the attached JobPilot Chrome, it disconnects Playwright; Chrome and your tab stay open.

Fields below the fold are found by scrolling: first the panels that hold form fields (a modal, an inner pane), then the document. Lists of buttons outside a form are never scrolled to complete a form.

AUTO stays off by default (`JOBPILOT_AUTO_SUBMIT_ENABLED=false`). [Autopilot](applying.md#autopilot) sends without a review. When you turn AUTO on, a form that passes the ready check is shown for your approval; corrections trigger another review. Review keys identify the frame and node, with labels in the review note. Cross-origin frame fields are read-only in this review. The approved send control is clicked once; the destination must confirm. This check reads the main page only, not frames. Another form step or an uncertain result becomes `needs_verification`, without retry. If the button cannot be clicked (covered or hidden) and the form is still there unchanged, nothing was sent and you get a new review. If the page changed in the meantime, you may have sent the form, so the result is `needs_verification`.

## Job-site accounts

Accounts are created while a form is being filled: for a job you picked, and for a job that JobPilot picked only at the Send level with permission to accept required terms.

Set your profile email and sign in to Google (Gmail) in the JobPilot Chrome from the
welcome page's **You** step. When an isolated job-site account page offers **Sign in
with Google**, **Continuer avec Google**, **Se connecter avec Google**, or Google's
embedded sign-in button, the harness prefers Google if that browser context has a
`SID` cookie for `https://mail.google.com` and the profile email is set. Without
those prerequisites, it keeps the password flow; a Google-only control does not
by itself trigger an account hand-off.

Code handles both Google popups and same-tab navigation. It selects only the account
whose whole email address matches the profile email, ignoring case. On consent
screens it clicks only **Continue**, **Continuer**, **Autoriser**, **Allow**,
**Weiter**, or **Zulassen**. It never types on Google pages. A missing matching
account, password prompt, identity/2-step verification, or captcha stops this path.
The harness waits up to 15 seconds for the Google window and up to 30 seconds for
the site to leave its account page. A closed popup alone is not success.

Successful Google sign-in appears in **Settings → Search → Sites** with method
`google`, the profile email, and status `signed_in`. If Google cannot finish, the
harness uses the site's password form when available; otherwise it reports
**Sign-in needed on &lt;host&gt;** and leaves sign-in to the owner. Google account pages
are never handled by a model. For a job that JobPilot picked without the Send level and the permission to
accept terms, Google is used only where an account is already on record: a first Google
sign-in would open a new account.

For the password flow, set the shared job-site password on the welcome page
(`JOB_SITE_PASSWORD` is the environment fallback). Code fills password
inputs, required terms are listed in the review, and marketing opt-ins stay
unticked. **Settings, Search, Sites** can also
generate a strong one. Email verification uses Gmail in the same browser; see below. Passwords never enter
model requests or review summaries. New accounts are capped at 10 per local day.

Both paths require an isolated account page: any file input, textarea,
contenteditable element, or non-account field disqualifies it, including hidden
fields and fields in frames. Prior application typing or an upload also prevents
account automation. The application submit guard remains in place. LinkedIn,
Indeed, other sites requiring the owner's login, and Google's own hosts are
excluded from this account flow; only the dedicated Google helper handles Google's
sign-in screens.

**One account per site.** With an account on record JobPilot only signs in, with the same method.
A refused sign-in goes to you; it never opens a second account.

**Emailed codes and links** (`harness/mailbox.py`). JobPilot reads Gmail in a tab of its own and
closes it afterwards. It looks at the unread mail of the inbox, its tabs and spam for up to 5
minutes, in the mailbox whose address is the applicant's, also when several Google accounts are
signed in; a mailbox it cannot name is not read. Mail from before the sign-up is never used, and
Google's clock decides. The code or link is taken from the list of unread mail when it is there:
nothing is opened then. **A verification mail that JobPilot has to open becomes read in Gmail**;
JobPilot changes nothing else there. It opens a mail only when the sender's domain is the site's
or that of its application system, or that of any known application system when the mail names
the company and the site is on none. A mail that only names the company is never opened, in spam or
elsewhere. A link is followed only when it belongs to the site or to its application system. Each
redirect of the link is checked too: when one leads to another site, that page is not requested,
the tab is closed and you finish the sign-up yourself. The
code is entered like any other text, without a key press. You are told in one sentence what happened: code
read, link opened, no mail, or that a Google sign-in is needed.

The Google fixtures cover local popup and same-tab flows. A live check against a real
SuccessFactors posting is still pending.

## From your phone

A form can wait for you: a CAPTCHA, a sign-in, or a button that only you may press. You can do that step in the tab of the JobPilot Chrome, or from your phone. How it is built: [Phone hand-over](architecture/phone-handover.md).

The phone page controls a browser that is signed in to your accounts. It is off until you switch it on. A link works for 15 minutes, for one tab, and ends when you press Done. Whoever has the link and can reach its address can use that tab until then.

### Switch it on

1. Open **Settings → Automation → Your turn, from your phone**.
2. Tick "Make a link when a form waits for me".
3. Choose how the phone reaches JobPilot, then save:

| Way | What you do | Where the link opens |
|---|---|---|
| Nothing | Leave the address empty | On this computer only. The link starts with `http://127.0.0.1:8000` |
| `tailscale serve` | Run `tailscale serve 8000` on the computer (see `tailscale serve --help` for the background form). Tailscale prints an address such as `https://laptop.example.ts.net`. Enter that address | On every device of your tailnet |

JobPilot keeps listening on `127.0.0.1` and changes nothing on your computer or network. `tailscale serve` needs HTTPS certificates switched on in your tailnet; Tailscale asks for it the first time. Do not use `tailscale funnel` for this port: it publishes the same address on the internet.

The address must be HTTPS on a name that ends in `.ts.net`, or a loopback or Tailscale address. Any other address is refused.

### When a form waits

1. The form in "JobPilot fills these" shows what waits and the link. With `NTFY_URL` set, the alert on your phone carries the same link; whoever can read that ntfy topic gets it too.
2. Open the link. The page shows the tab.
3. Choose what your finger does: **Tap and drag** acts in the tab, **Scroll** scrolls it, **Move view** moves the picture. **+** and **−** change the size of the picture. To type, tap the field in the picture, write in the text box and press **Type**.
4. Do the step yourself. JobPilot and its models do nothing in the tab while you are there. If you press something besides the CAPTCHA in a form that holds typed text, JobPilot may treat the form as yours and not send it.
5. Press **Done**. JobPilot reads the page again and goes on. If the step is not finished, it asks again with a new link.

If you do the step at the computer before you open the link, JobPilot goes on by itself as before.

The page has no address bar and no command for another tab, cannot upload or download, and does not use the clipboard of the computer. A link of the site still does what it does in Chrome: it can take the tab to another address or open another tab, which the phone does not show. A dialog box of the site is not shown: close it in the JobPilot Chrome.

## Not built

- **Closing Chrome automatically when idle.** Native users can close it with `./jobpilot stop --chrome`.
- **A proven session check for Indeed and Welcome to the Jungle.** Indeed's cookie name was never compared with a real session; none is known for Welcome to the Jungle.
