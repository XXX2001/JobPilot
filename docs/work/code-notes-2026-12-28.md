# Code notes from the documentation pass of 2026-12-28

**Audience:** maintainers choosing what to fix next.

While writing and verifying the pages under [architecture](../architecture/README.md), the authors read the code and noted where it looked wrong, fragile, or different from what a guide says. Nothing here was changed in code. Each note was read from code and was not reproduced by running it, unless it says so. A note describes a suspicion until someone confirms it.

## Sending, autopilot and the apply engine

- auto_apply.py and assisted_apply.py start the browser-use agent with disable_security=True, and build_browser adds --no-sandbox with chromium_sandbox=False.
  Open: valid for the older browser-agent path. No test here runs that agent, so the flags are not changed blind; `--no-sandbox` is also what lets it start in a container. Listed under Known limits in docs/architecture/apply-engine.md.
- Two different daily counts: prepare._used_today counts waiting filled forms and owner-confirmed sends; DailyLimitGuard.used_today counts only reservations, so a form the owner sends himself never counts against the guard.
  Rejected: on purpose. The guard counts what JobPilot may send; a form the owner sends himself is his own act and the queue count already holds it back from new fills.
- With autopilot on, the active hours also delay queued jobs the owner picked himself, while the Apply button ignores them.
  Rejected: documented design. The queue has one pace for every job in it; the Apply button is the way to go at once.
- An unattended form whose attached documents changed before the click ends as 'failed' (tab closed), unlike other last-moment differences, which go to the owner.
  Rejected: the tab holds a file that is no longer the approved one, so leaving it open for a click would send the stale file. Closing it is the safe end.
- backend/applier/answers.py approve() has no caller in backend/ (answer_open uses _approve).
  Rejected: a thin committing form of `_approve` that the tests use to store an approved answer; no behaviour depends on it.
- The older Tier 1 assisted path (PlaywrightFormFiller.fill_only) passes no additional answers and has no CAPTCHA check.
  Rejected: this path runs only without a form model, fills and stops. The owner reads the page and sends, so a CAPTCHA or an unanswered question is in front of him.
- state.py CAPTCHA_CHECK, FILLING, AWAITING_CONFIRM and SUBMITTING are pass-through states; all work happens in RECORDING's on_enter.
  Rejected: cosmetic. The states are logged steps and docs/applying.md says so.
- Code behaviour: manual mode opens blocked sites in the default browser (manual_apply.py).
  Rejected: manual mode automates nothing. It opens the link for the owner in his own browser, which is what a blocked site allows.

## Accounts, mailbox and sign-in

- accounts.new_accounts_today counts every new registry row, including a first Google sign-in to an account that already existed, against the limit of 10 new accounts.
  Rejected: the site does not say whether a first Google sign-in made the account or found it. Counting it keeps the limit on the safe side.
- backend/applier/harness/send_guard.py holds only step evidence; the click guard itself is _Run.click_stop in agent.py.
  Rejected: a naming remark. A rename touches every import and test for no change in behaviour; the form driver page says where the click guard is.

## Discovery, matching and batch

- The batch path and backend/api/jobs.py#search_jobs store no source_id. search_jobs is a third way jobs enter the database (no match is created), and no file in frontend/src calls it.
  Rejected: `source_id` with `external_id` is the monitor's identity for a posting; setting it from the batch would change how the monitor refreshes and closes rows. Removing the unused search route changes the API.

## Documents, models and Gmail

- backend/api/ws.py#broadcast_gmail_message_received never sets linked_application_id, so the toast in stores/websocket.ts always links to /inbox.
  Rejected: only the owner links mail, so a message that has just arrived has no linked application.
- A revoked token is now shown as not connected. Disconnect keeps the stored messages.
  Rejected: the stored messages carry the owner's links to applications; deleting them on disconnect destroys history.
- The update routes for matches and applications accept any transition.
  Rejected: they are how the owner corrects a wrong status.
- Code (latent): deleting a match or job that has an auto or assisted application would be refused by the applications check constraint. No code that deletes jobs or matches was found.
  Rejected: no code deletes jobs or matches.

## API, frontend and WebSocket

- No frontend code calls POST /api/documents/{match_id}/regenerate or polls /api/documents/operations/{id}.
  Rejected: an unused API is a missing feature, not a fault; a screen for it is a design choice.
- frontend/src/lib/utils.ts#cn appears to be imported by no component (grep only).
  Rejected: a few lines of harmless helper; removing it and its two packages changes the lock file for no gain.
- Code: routes without a private validation class keep FastAPI's default 422 body, which can echo submitted input.
  Rejected: the echo goes only to the caller that sent the input, and the routes that take secrets use the private class.

## Runtime, configuration and security

- backend/api/access.py guards only state changes and WebSockets; reads are open and /api/session hands the secret to any caller that passes the Host check, so the 0600 secret file does not keep out other local users who can reach the port.
  Rejected: closing this needs real authentication, which is a design change; it is listed under Known limits in security.md.
- backend/security/sanitizer.py sanitize_url accepts names that resolve to private addresses.
  Rejected: resolving needs a network lookup for each link, and the name can resolve differently at load time; localhost names are refused now.
- Autopilot active hours are checked only when a form starts (plan_next), not in before_click, so a form can be sent after the window ends. The confirmation text says only that forms start during active hours.
  Rejected: the hours gate the start of a form by design; the confirmation text and docs/applying.md say exactly that.
- Code: a generate_text error of the OpenAI-compatible client names the server address, and writing-call errors reach the log and the 502 body.
  Rejected: the address is the owner's own setting, and the message names it on purpose so that the owner can fix it; it is shown on this computer only.
