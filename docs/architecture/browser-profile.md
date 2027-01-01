# JobPilot Chrome: profile and browser control

**Audience:** anyone who changes how JobPilot starts, attaches to or closes Chrome, or which sites it may open with your sign-in.

This page describes the dedicated Chrome profile and the code that controls it. Read it before you change `backend/browser/` or `backend/api/browser.py`.

## What it is

JobPilot drives one long-lived Google Chrome on a profile folder of its own and attaches to it over the Chrome DevTools Protocol (CDP), a local debugging interface. You sign in to job sites and Google in that window by hand. The module never uses your everyday Chrome profile and does not hide that the browser is automated. What JobPilot does inside a form is in [applying.md](../applying.md).

## What lives where

| File | What it holds | The rule it must keep |
|---|---|---|
| `backend/browser/chrome.py` | Launch, find, attach, tabs, dialogs, close, lock handling | Change nothing in a folder that fails the profile check |
| `backend/browser/choices.py` | Remembered profile folder, site switches, paused sites, the [phone page](phone-handover.md) setting; profile checks | A file that cannot be read switches every site off |
| `backend/browser/sessions.py` | Signed in, signed out or unknown, per site | Read cookie names and expiry only |
| `backend/browser/quiet.py` | What a reader of JobPilot's own needs to use the running Chrome: is a form busy, one tab of its own, a guard on what that tab loads | A reader never starts the Chrome, gives it back when a form starts, and closes its tab |
| `backend/api/browser.py` | `/api/browser` routes, sign-in pages | A status read never starts Chrome |
| `backend/applier/site_policy.py` | Which sites a link may lead to | Lookalike domains are not the real site |
| `backend/utils/browser_path.py` | Finds a Patchright or Playwright Chromium for the other browser paths | Result is cached |
| `docker/supervisor.py` | Chrome in the container | The supervisor alone owns it |

## How it works

### Which folder

`backend/browser/chrome.py#chrome_dir` returns the remembered profile, else the folder jobpilot-chrome in the data folder. In the container there is only the data folder one.

### Profile check

`backend/browser/choices.py#check_profile` refuses:

- an everyday Chrome, Chromium, Brave, Edge, Vivaldi or Opera profile, or a folder in or above one (`backend/browser/choices.py#is_everyday_profile`, also through links),
- a folder inside another Chrome profile,
- a path that is not a folder, or one you do not own or cannot write,
- a non-empty folder without JobPilot's marker file, except the default folder.

The check runs when you choose a folder and, outside the container, again before every start and every reuse (`backend/browser/chrome.py#_check_profile`, `backend/browser/chrome.py#running_endpoint`).

### Start and attach, end to end

1. A caller runs `backend/browser/chrome.py#ensure_chrome_running`.
2. In the container it only reuses the supervised Chrome, or raises.
3. It checks the folder. `backend/browser/chrome.py#_active` reads the port file that Chrome writes in the profile and asks `127.0.0.1` for the version. The WebSocket path must match the file, so a stale file or a reused port is not taken for this Chrome.
4. Without a live endpoint it takes a lock beside the profile (`backend/browser/chrome.py#_one_start`), looks again, and calls `backend/browser/chrome.py#_launch`.
5. The launch clears a dead lock, sets the folder to mode 700, writes the marker, and starts Chrome in its own session with a free debug port and no first-run dialogs (`backend/browser/chrome.py#FLAGS`). Chrome outlives JobPilot. Its output goes to a log file beside the profile.
6. A client attaches with `backend/browser/chrome.py#attach`: CDP with no default overrides, so your downloads and dialogs stay as they are. If Chrome does not answer in time, it raises `backend/browser/chrome.py#AttachBlocked`, usually because a dialog box is open.

```mermaid
flowchart TD
    A[ensure_chrome_running] --> B{container?}
    B -- yes --> C{endpoint live?}
    C -- yes --> R[reuse]
    C -- no --> X[error]
    B -- no --> D{profile check passes?}
    D -- no --> X
    D -- yes --> E{endpoint live?}
    E -- yes --> R
    E -- no --> F{Chrome on this folder without a port, or doubtful lock?}
    F -- yes --> X
    F -- no --> G[start Chrome, wait for endpoint]
```

### Lock handling

Chrome marks a profile in use with a lock file that names a host and a process. `backend/browser/chrome.py#_clear_stale_lock` removes it only when that process is dead on this computer. It keeps the lock and tells you when the lock names another host, a live process, or nothing readable, and when a Chrome process uses the folder without a debug port. Without `/proc` it leaves the decision to Chrome.

### Tabs: whose turn it is

JobPilot works in tabs it opens itself.

- `backend/browser/chrome.py#new_tab` opens a tab behind yours on an attached Chrome, without raising the window, and turns on focus emulation so that a covered window still draws.
- On JobPilot's turn, a page dialog is dismissed and its text kept for the report; "Leave this page?" is accepted (`backend/browser/chrome.py#_on_dialog`). Popups from the tab follow the same rule.
- `backend/browser/chrome.py#hand_over` and `backend/browser/chrome.py#owner_answers` give the dialogs to you. `backend/browser/chrome.py#dialog_left_open` detects an open one without closing it.
- On your own tabs, `attach` adds a dialog listener that does nothing, so the dialog is not dismissed.
- Callers close the tab they opened, never the attached context.

Two readers that run by themselves use the running Chrome for a page of JobPilot's own: the mail list ([Gmail](gmail.md)) and the posting pages of the search plan ([job discovery](job-discovery.md#reading-postings-in-the-signed-in-chrome)), with its results pages for a board in `CHROME_SEARCH_SITES`. These two go through `backend/browser/quiet.py`. The older reader of LinkedIn pages (`backend/monitor/linkedin_detail.py`) and the reader of a verification mail during a form open their tab themselves.

- `backend/browser/quiet.py#running_chrome` attaches to the Chrome that runs, and gives nothing when none runs. A read never starts it.
- `backend/browser/quiet.py#busy` and `backend/browser/quiet.py#handed_over` say whether a form is being filled, a phone link is live, or a form was just left to you. A reader opens nothing then.
- `backend/browser/quiet.py#own_tab` opens one background tab and closes it when the read ends, also when the read is cancelled while the tab opens.
- `backend/browser/quiet.py#until_stopped` starts no read once a form has the Chrome, and ends a read when a form starts: it looks every half second, then cancels the read and waits until its tab is closed. The form does not wait for that.
- `backend/browser/quiet.py#guard_documents` fails a page that the tab asks for and that the reader refuses, before the request leaves. It also sees the next page of a redirect. The posting reader uses it; the mail reader has its own guard for Gmail (`backend/applier/harness/mailbox.py#keep_on_gmail`).

### Plain sign-in window

`backend/browser/chrome.py#open_plain_window` starts the same profile without a remote-control port,
for `./jobpilot setup` (`scripts/launcher/main.py#setup`). Under the start lock it refuses when any
Chrome still holds the profile, adds the bookmark (`backend/browser/bookmarks.py#add_bookmark`) and
starts Chrome with the profile folder and the pages only. Nothing is attached to it and no program
types or clicks there. While it runs, `ensure_chrome_running` refuses to start the controlled Chrome
on that folder. Why and the steps: [Signing in](../browser.md#signing-in).
`tests/test_plain_window.py`, `tests/test_launcher.py`.

Other tab operations: the app tab (`backend/browser/chrome.py#show_app`), the sign-in tabs (`backend/api/browser.py#open_sign_in_pages`), and the filled forms that wait for you, found and closed by their tab identifier (`backend/applier/prepare.py#find_tab`, `backend/applier/prepare.py#close_tab`).

### Sessions

`backend/browser/sessions.py#session_state` looks for one named cookie per site and checks only that it has not expired (`backend/browser/sessions.py#SESSION_COOKIES`). No cookie is known for Welcome to the Jungle. A missing Indeed cookie counts as unknown. The launcher and the app show those as "cannot be detected". When a site is found signed out, `backend/browser/sessions.py#note_state` pauses it and tells you once; a new sign-in ends the pause.

### Site switches and the effective rule

LinkedIn, Indeed and Welcome to the Jungle are used only when switched on.

1. The effective list is computed in one place: `backend/browser/choices.py#signed_in_sites`. A remembered choice (from `--sites` or Settings) replaces `SIGNED_IN_SITES`; an unreadable choice file gives an empty list.
2. `backend/browser/chrome.py#signed_in_site_enabled` asks that list.
3. `backend/applier/site_policy.py#may_automate` also requires the host to be under one of that site's real domains. `backend/applier/site_policy.py#refuse_blocked_site` applies it to pages that a link or redirect led to.
4. `backend/browser/chrome.py#_need_session` stops an apply run before it opens a page of a site that you are signed out of.
5. The LinkedIn reader needs the switch and `LINKEDIN_READER_ENABLED` (`backend/monitor/linkedin_detail.py#read_jobs`).

### Apply runs

`backend/browser/chrome.py#open_context` returns the JobPilot Chrome context, starting Chrome when needed. In the container it fails when the supervised Chrome does not answer. Only where no Google Chrome is found, a site without your sign-in gets a Playwright profile of its own. The browser-agent filler never attaches to the JobPilot Chrome and cannot run in the container (`backend/applier/_strategy_common.py#build_browser`).

At the Prepare or Send level, the prepare tick opens a closed JobPilot Chrome again inside the active hours (`backend/applier/prepare.py#_reopen_chrome`).

### Close

`backend/browser/chrome.py#close_chrome` sends the CDP close command, so that Chrome writes its cookies before it exits. `./jobpilot stop --chrome` calls it and waits with `backend/browser/chrome.py#wait_gone`. Outside the container, the JobPilot code closes Chrome in no other case. In the container, the supervisor signals Chrome to end when it stops (`docker/supervisor.py#Supervisor.stop`).

## Interfaces

Routes under `/api/browser`: show the app, read and set the site switches, read status, open the sign-in pages (`backend/api/browser.py#browser_status`, `backend/api/browser.py#open_browser`, `backend/api/browser.py#set_signed_in_sites`). See [api-routes.md](../reference/generated/api-routes.md). In the container, status and open also return the Chrome view URL and the name of the password file, not the password.

Callers: the form driver, the direct filler, the LinkedIn reader, the prepare queue, the mailbox reader and the launcher. The module calls Playwright, the Chrome HTTP endpoint on loopback, and the notification and WebSocket helpers when a session is lost.

## Rules

- Never automate an everyday or foreign profile. `backend/browser/choices.py#check_profile`; `tests/test_choices.py#test_everyday_profiles`, `tests/test_choices.py#test_a_folder_that_became_a_link_is_never_started_or_used`.
- A damaged choice file switches the sites off and is kept. `backend/browser/choices.py#_write`; `tests/test_choices.py#test_a_damaged_file_switches_the_sites_off_and_is_kept`.
- Never remove the lock of a live Chrome. `tests/test_browser_attach.py#test_the_lock_of_a_live_chrome_is_never_removed`, `tests/test_browser_attach.py#test_a_doubtful_lock_stays_and_the_owner_is_told`.
- Two starts give one Chrome. `tests/test_browser_attach.py#test_two_starts_at_once_give_one_chrome`.
- No flag hides automation. `tests/test_browser_attach.py#test_chrome_flags_do_not_hide_automation`.
- Do not answer dialogs on your tabs. `tests/test_browser_attach.py#test_attach_leaves_owner_dialog_open`.
- A JobPilot tab does not take the front. `tests/test_browser_attach.py#test_new_tab_leaves_the_owners_tab_in_front`.
- Never dump the cookies of the attached Chrome to a file. `backend/applier/captcha_handler.py#save_session`; `tests/test_browser_attach.py#test_save_session_never_dumps_the_owners_cookies`.
- A status read does not start Chrome. `tests/test_browser_api.py#test_status_does_not_start_chrome`.
- In the container, no other Chrome is ever launched. `tests/test_container_browser.py#test_container_ensure_cannot_launch_another_chrome`.
- A lost session is told once. `tests/test_browser_attach.py#test_a_lost_session_pauses_the_site_and_is_told_once`.

## Settings

Values: [config-vars.md](../reference/generated/config-vars.md).

| Name | Effect |
|---|---|
| `SIGNED_IN_SITES` | Sites switched on when no choice is remembered |
| `JOBPILOT_CHROME_VIEW_URL` | Set by Compose: attach only |
| `LINKEDIN_READER_ENABLED` | Lets the monitor read LinkedIn pages |
| `JOBPILOT_DATA_DIR` | Holds the default profile and the choice file |

The profile folder is a remembered choice, not an environment setting.

## Tests

`tests/test_browser_attach.py` (some tests start a real Chrome and local pages, and skip without Chrome), `tests/test_browser_api.py`, `tests/test_api_browser.py`, `tests/test_choices.py`, `tests/test_container_browser.py`.

## Known limits

- The CDP port listens on loopback without authentication. A local process of the same user can find it and drive the signed-in Chrome. See [security.md](security.md).
- The process checks read `/proc`, so on macOS JobPilot cannot see which process uses a folder.
- Chrome is searched on `PATH` and in the macOS application folders (`backend/browser/chrome.py#find_chrome`). Windows install paths are not searched.
- The session cookie name for Indeed was never compared with a real session.
- A dialog that opens during the fraction of a second of an attach can still be dismissed.
- Behaviour of real sites with a browser that has a debug port: not established from code.

## Related

[runtime.md](runtime.md), [security.md](security.md), [applying.md](../applying.md), [browser.md](../browser.md), [monitor.md](../monitor.md).
