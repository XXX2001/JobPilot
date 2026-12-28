# Code notes from the documentation pass of 2026-12-28

**Audience:** maintainers choosing what to fix next.

While writing and verifying the pages under [architecture](../architecture/README.md), the authors read the code and noted where it looked wrong, fragile, or different from what a guide says. Nothing here was changed in code. Each note was read from code and was not reproduced by running it, unless it says so. A note describes a suspicion until someone confirms it.

## Sending, autopilot and the apply engine

- Declared in WSMessage but never sent by backend/: scraping_status, matching_status, tailoring_status, apply_result, login_confirmed, error. So frontend/src/lib/stores/dailyLimit.ts never refreshes on apply_result and only the 60 s poll works.
- Batch matches never set ALERT_PENDING, so they never alert. The shortlist is scheduled only with MONITOR_ENABLED, so with the monitor off batch matches get no verdict and autopilot has nothing to pick.
- Adaptive scraper and most Tier 1 failures return [] instead of raising, so source health shows 'empty' rather than 'error'.
- The account registry row is written only on the turn after the sign-up click; a run that ends before then leaves no record and is not counted toward the daily cap.
- docs/applying.md names things that no longer exist (_apply_patches, _active_browser copied in a finally, RESULT_ASSISTED) and has stale line numbers for engine.py, form_filler.py and auto_apply.py.
- engine.py recording_next: if recording a prepared-only (awaiting_user_submission) outcome fails, the message still says 'Application may have been submitted to the remote site'.
- engine.py REMOTE_SUBMITTED_LOCAL_FAILED for manual mode adds an ApplicationEvent with application_id=None (no reservation). The write probably fails and is only logged; not tested by me.
- auto_apply.py and assisted_apply.py start the browser-use agent with disable_security=True, and build_browser adds --no-sandbox with chromium_sandbox=False.
- Two different daily counts: prepare._used_today counts waiting filled forms and owner-confirmed sends; DailyLimitGuard.used_today counts only reservations, so a form the owner sends himself never counts against the guard.
- With autopilot on, the active hours also delay queued jobs the owner picked himself, while the Apply button ignores them.
- An unattended form whose attached documents changed before the click ends as 'failed' (tab closed), unlike other last-moment differences, which go to the owner.
- backend/applier/answers.py approve() has no caller in backend/ (answer_open uses _approve).
- The older Tier 1 assisted path (PlaywrightFormFiller.fill_only) passes no additional answers and has no CAPTCHA check.
- state.py CAPTCHA_CHECK, FILLING, AWAITING_CONFIRM and SUBMITTING are pass-through states; all work happens in RECORDING's on_enter.
- Test: tests/test_batch_runner.py#test_batch_stops_cv_generation_at_daily_limit generates no CV (base_cv_path None), so it does not test the daily limit.
- Code behaviour for the owner, not changed: an unanswered Tier 1 review (30 min) falls back to Tier 2, which fills the form again (auto_apply.py#AutoApplyStrategy.apply).
- Code behaviour: manual mode opens blocked sites in the default browser (manual_apply.py).
- The test cited for the one-attempt-per-job and one-form-at-a-time rule in prepare-queue-and-autopilot.md covers only the same-job part.

## Accounts, mailbox and sign-in

- In runner.py, the notify() closure sends LoginRequired over the WebSocket for every kind other than 'captcha', so an 'advance' hand-off (press Next yourself) appears as a sign-in request in the UI. The phone alert uses the right text.
- accounts.new_accounts_today counts every new registry row, including a first Google sign-in to an account that already existed, against the limit of 10 new accounts.
- backend/applier/harness/send_guard.py holds only step evidence; the click guard itself is _Run.click_stop in agent.py.
- The account flow and mailbox check the Google SID cookie themselves, without the expiry test of sessions.has_cookie.
- backend/api/gmail_auth.py#oauth_callback requires 'code', so Google's error redirect (error without code) would get a validation error; the error value is also put into the redirect URL unencoded.
- backend/api/gmail.py#sync_now and backend/main.py#_run_gmail_poll each build a new GmailSyncWorker, so the per-account lock does not serialise them.

## Discovery, matching and batch

- frontend/src/lib/components/StatusBar.svelte reads scraping_progress, matching_progress, tailoring_progress and error.data.message; the backend never sends these shapes (known TODO in the file).
  Needs: frontend/src/lib/components/StatusBar.svelte — read the messages the backend sends (`status`), or drop the unsent shapes.
- The batch path and backend/api/jobs.py#search_jobs store no source_id. search_jobs is a third way jobs enter the database (no match is created), and no file in frontend/src calls it.
  Rejected: `source_id` with `external_id` is the monitor's identity for a posting; setting it from the batch would change how the monitor refreshes and closes rows. Removing the unused search route changes the API.

## Documents, models and Gmail

- backend/api/ws.py#broadcast_gmail_message_received never sets linked_application_id, so the toast in stores/websocket.ts always links to /inbox.
  Rejected: only the owner links mail, so a message that has just arrived has no linked application.
- frontend/src/lib/api/gmail.ts read helpers use plain fetch without VITE_API_BASE_URL; GmailConnectCard.svelte navigates to a relative /api/gmail/oauth/start.
  Needs: frontend/src/lib/api/gmail.ts and GmailConnectCard.svelte — use the API base URL.
- backend/main.py#lifespan: any failure in the scheduler block removes all periodic jobs with only a warning, and the message names only the Gmail scheduler.
  Needs: backend/main.py — isolate each periodic job and name the failed one in the warning.
- The only code found that creates a cover letter is POST /api/documents/{match_id}/letter/regenerate, and the Letters page only lists matches that already have a letter, so a first letter seems unreachable from the UI.
  Needs: frontend (queue or job page) — a button that calls the letter route for a match without a letter.
- A revoked token is now shown as not connected. Disconnect keeps the stored messages.
  Rejected: the stored messages carry the owner's links to applications; deleting them on disconnect destroys history.
- The update routes for matches and applications accept any transition.
  Rejected: they are how the owner corrects a wrong status.
- With the older decision-model client (no form model), a model judgement 'application_received' with probability >= 0.8 also marks an application confirmed (runner._submit), which is weaker than the rule that only destination phrases confirm.
  Needs: backend/applier/harness/runner.py — return needs_verification for a model judgement alone.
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

- Many modules under backend/ still have no docstring, so their summary is empty in module-map.md (main.py, config.py, defaults.py and the shared api modules have one now).
  Needs: the other modules of backend/api, gmail, latex, llm, matching, models, scraping and scheduler — a one-line docstring, by the owner of each area.
- backend/api/access.py guards only state changes and WebSockets; reads are open and /api/session hands the secret to any caller that passes the Host check, so the 0600 secret file does not keep out other local users who can reach the port.
  Rejected: closing this needs real authentication, which is a design change; it is listed under Known limits in security.md.
- backend/security/sanitizer.py sanitize_url accepts names that resolve to private addresses.
  Rejected: resolving needs a network lookup for each link, and the name can resolve differently at load time; localhost names are refused now.
- Autopilot active hours are checked only when a form starts (plan_next), not in before_click, so a form can be sent after the window ends. The confirmation text says only that forms start during active hours.
  Rejected: the hours gate the start of a form by design; the confirmation text and docs/applying.md say exactly that.
- Code: a generate_text error of the OpenAI-compatible client names the server address, and writing-call errors reach the log and the 502 body.
  Rejected: the address is the owner's own setting, and the message names it on purpose so that the owner can fix it; it is shown on this computer only.
