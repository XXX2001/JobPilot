# Phone hand-over

**Audience:** anyone who changes how the owner acts in a waiting tab from another device, or who may reach that page.

This page tells how JobPilot makes a link for a tab that waits for the owner, what the page behind the link shows and passes on, and who may open it. Read it before you change `backend/applier/handover.py`, `backend/api/handover.py`, the phone rule in `backend/api/access.py` or the waits in `backend/applier/harness/agent.py`. The owner's steps are in [the browser guide](../browser.md#from-your-phone).

## What it is

When a form waits for the owner (a CAPTCHA, a sign-in, a button that only the owner may press), JobPilot can make a link. The link opens a small page that shows the picture of that one tab and passes the owner's presses, moves, scrolling and text on to it. The owner does the step and presses Done; the form driver then reads the page again and goes on as after any hand-over.

The hand-over solves, reads and answers no CAPTCHA; the automated try is a separate step ([captcha](captcha.md)). Between the link and Done no model is asked and JobPilot does nothing of its own in the tab. The feature is off until the owner switches it on.

## What lives where

| File | What it holds | The rule it must keep |
| --- | --- | --- |
| `backend/applier/handover.py` | The setting, the address rule, who is served, the links that work now, the picture, the events that may be passed on | Only the owner's events reach the tab, one browser command for one event |
| `backend/api/handover.py` | `/api/handover` for the owner's screens; `/handover` and its socket for the phone | The secret part of a link is in no request line |
| `backend/api/handover_page.html` | The page the link opens | It asks for nothing but its own socket |
| `backend/api/access.py` | The exception of the access boundary for `/handover` | Everything else stays closed to the phone |
| `backend/applier/harness/agent.py` | The waits that get a link | No model call and no own action from the link to Done |
| `backend/applier/harness/runner.py` | Starts links for a run and puts the link in the alert | The link is in no screen event and no log |
| `backend/browser/choices.py` | The stored setting | A file that cannot be read means off |
| `frontend/src/lib/components/PhoneLink.svelte`, `frontend/src/lib/components/settings/PhonePage.svelte` | The link on the waiting form, and the setting | The link is fetched with a command, not listed |

## How it works

### One CAPTCHA, from the wait to Done

1. The form driver meets a CAPTCHA and calls `backend/applier/harness/agent.py#_Run.handoff`. `backend/applier/harness/agent.py#_Run.phone_link` asks `backend/applier/handover.py#start` for a link. With the setting off it gets none, and the wait is the one described in [Form driver](form-driver.md#hand-overs).
2. `backend/applier/handover.py#Handover` draws 32 random bytes, keeps their SHA-256 digest and the whole link in memory, and sets the end of the link 15 minutes ahead (`backend/applier/handover.py#LIFETIME_S`). The link is `<address>/handover#<secret>`.
3. The runner's `notify` broadcasts the usual screen event, without the link. With `NTFY_URL` set, it adds the link to the alert text and as the address a tap opens (`backend/applier/harness/runner.py#_harness_apply`, `backend/monitor/notify.py#notify_text`).
4. The list of forms shows that the form waits (`backend/api/prepare.py#HandoverOut`: kind and end time only). The screen asks for the link with `POST /api/handover/link` (`backend/api/handover.py#link`), which needs the local session like every command.
5. The phone opens the link. `GET /handover` returns the same page for everyone (`backend/api/handover.py#page`). The part after `#` is never sent to a server. The page takes it out of the address bar, keeps it in the tab's session storage, and opens the socket `/handover/ws`.
6. The first socket message carries the secret. `backend/applier/handover.py#claim` compares its digest with every live link in constant time. A wrong link, an old one and an ended one get the same answer: the socket closes with code 4401.
7. `backend/api/handover.py#view` then sends the tab's picture about three times a second when it changed (`backend/applier/handover.py#Handover.frame`: `Page.captureScreenshot` as JPEG, plus the size of the tab in CSS pixels).
8. Each event of the page becomes one browser command (`backend/applier/handover.py#Handover.input`), at the coordinates the owner touched.
9. The owner presses Done. `backend/applier/handover.py#Handover.finish` ends the link, and `backend/applier/harness/agent.py#_Run.owner_pause` returns true. The loop observes the page again. If the CAPTCHA is still there, a new wait starts with a new link.

```mermaid
sequenceDiagram
    participant D as Form driver
    participant H as handover.py
    participant P as Phone page
    participant T as Waiting tab
    D->>H: start(tab, "captcha")
    H-->>D: link (memory only)
    D->>D: notify: screen event without link, alert with link
    P->>H: socket, first message: secret
    H->>T: Page.captureScreenshot
    H-->>P: picture
    P->>H: press at x, y
    H->>T: Input.dispatchMouseEvent
    P->>H: done
    H-->>D: Done
    D->>T: observe again, go on
```

### Which waits get a link

| Wait | Kind | Where | What Done does |
| --- | --- | --- | --- |
| CAPTCHA | `captcha` | `backend/applier/harness/agent.py#_Run.handoff` | The loop observes the page again |
| Sign-in | `signin` | `backend/applier/harness/agent.py#_Run.handoff` | The same |
| A button the owner must press | `press` | `backend/applier/harness/agent.py#_Run.owner_advance` | The step is read once: changed or confirmed goes on; unchanged ends as at the time limit |

A filled form that waits in its tab after the run has ended gets no link: no run holds its tab then. The older CAPTCHA wait (`backend/applier/captcha_handler.py#check_and_handle_captcha`) is skipped when a link exists.

### What the driver does during the wait

- With a link, the end of the wait is never asked of a model. On the decision-model path the page classification is replaced by the comparison the form-model path uses (`backend/applier/harness/agent.py#_Run.owner_handoff`).
- Until the owner opens the page, the driver reads the tab every 5 seconds as before, and the wait also ends when the page changes: the owner may do the step at the computer. The link ends with the wait.
- Once the owner's page has shown the tab (`backend/applier/handover.py#Handover.attach`), the driver reads nothing more. Only Done, the end of the link, a closed tab or a cancelled form ends the wait.
- The wait lasts as long as the link, also for an unattended form, which otherwise waits 60 seconds (`backend/applier/harness/agent.py#_Run.owner_wait_s`).
- When the link ends without Done (the phone lost the network, the page was closed), the driver reads the tab a few more times (`backend/applier/harness/agent.py#_LINK_ENDED_POLLS`). A step the owner did is then found by the same comparison, and the form goes on.
- A file chooser that opens during the wait is dropped: JobPilot attaches nothing (`backend/applier/harness/agent.py#_Run.filechooser`).

### What the page can do

`backend/applier/handover.py#Handover._command` accepts these events and nothing else:

| Event of the page | Browser command |
| --- | --- |
| press, move, release | `Input.dispatchMouseEvent`: `mousePressed`, `mouseMoved`, `mouseReleased`, left button |
| scroll | `Input.dispatchMouseEvent`: `mouseWheel` |
| text | `Input.insertText`, at most 2,000 characters, no control characters |
| a key of `backend/applier/handover.py#KEYS` | `Input.dispatchKeyEvent`. Shift goes along only with a key of `backend/applier/handover.py#SHIFT_KEYS` |

- A finger is passed on as the mouse: touch emulation would change what the site can read about the browser. No move is added between two events of the owner.
- There is no command for an address, back, reload, another tab, a script or the clipboard. Control, Alt and Meta are never sent, so no shortcut of the browser, no copy and no paste reaches the tab. Shift is sent with Tab, the arrows, Home and End only: with Enter it would open a link in a window, with Delete it would cut to the computer's clipboard.
- A link or a button of the site does what it does in Chrome: a press can take the tab to another address or open another tab.
- Coordinates outside the picture are refused, and nothing is passed on before the first picture.
- A download that starts in the tab while the page is open is cancelled (`backend/applier/handover.py#Handover._stop_download`: `Page.downloadWillBegin`, then `Browser.cancelDownload`). No setting of the browser is changed: other tabs, and this tab after the link, download as before.
- The picture shows only that tab. A window or tab that the page opens is not shown.

### Who is served

`backend/api/access.py#AccessBoundary` sends every request for `/handover` and `/handover/ws` (`backend/api/access.py#PHONE_PATHS`), and for no path below them, to `backend/applier/handover.py#refusal`. A request is served only when all of these hold:

1. The owner switched the phone page on.
2. The connection comes from a loopback address or from the Tailscale range (100.64.0.0/10, fd7a:115c:a1e0::/48). The address is the one the server reports for the connection.
3. Every address in every `X-Forwarded-For` and `Forwarded` line, when there is one, is in the same ranges (`backend/api/access.py#_forwarded`). These headers can only refuse a request, never admit one.
4. The `Host` is a loopback name, a host that the boundary accepts anyway, or the host of the address the owner chose.
5. For the socket: the `Origin`, when the browser sends one, has the host of the request. Another web page that the owner has open cannot open the socket.

A refused request gets 404, and a refused socket is closed. A request with the tailnet name for any other path still gets 403, so the phone reaches the page and its socket and nothing else. The phone has no session cookie: the link is its only key.

Wrong links are counted for each asker: the address of the connection together with what a proxy wrote in `X-Forwarded-For` (`backend/api/handover.py#_asker`). After 10 wrong links in 60 seconds that asker gets the same refusal for every link, the right one included, until the oldest is a minute old (`backend/applier/handover.py#WRONG_MAX`). Another device goes on. After 200 from all askers together, every link is refused (`backend/applier/handover.py#WRONG_MAX_ALL`).

### The address a link starts with

`backend/applier/handover.py#link_problem` accepts an empty address (links start with `http://127.0.0.1:<port>` and work on this computer only), an HTTPS address whose host ends in `.ts.net`, and a loopback or Tailscale-range address. It builds on `backend/applier/harness/form_config.py#address_problem` and refuses a path, a query and user information. `PUT /api/handover` answers 422 for anything else (`backend/api/handover.py#put_setting`). An address in the file that the rule refuses is not used.

JobPilot does not change the address it listens on and configures nothing on the computer.

### Where the secret is, and where it is not

| Place | Has the secret |
| --- | --- |
| Memory of the backend, for the life of the link | Yes (`backend/applier/handover.py#Handover`) |
| The answer of `POST /api/handover/link` to the owner's screen | Yes |
| The alert to `NTFY_URL` | Yes, when it is set |
| The database, `choices.json` | No |
| Logs, screen events (`captcha_detected`, `login_required`), the list of forms | No |
| A request line, a `Referer` header | No: it is after `#`, and the page sends `no-referrer` |
| The phone's history | Yes: the browser stores the opened address before the page replaces it. The secret opens nothing after Done or after 15 minutes |
| The phone tab's session storage | Yes, until the link ends or the tab closes |

## Interfaces

- Offers `start`, `of`, `of_request`, `claim` and `refusal` in `backend/applier/handover.py` to the form driver, the runner, the API and the access boundary.
- Calls the tab through a CDP session of its own (`Page.captureScreenshot`, `Page.getLayoutMetrics`, `Input.*`, `Page.downloadWillBegin`), cancels a download through a browser session (`Browser.cancelDownload`), and `backend/browser/choices.py#phone_handover` for the setting.
- Routes: `GET` and `PUT /api/handover`, `POST /api/handover/link`, `GET /handover`, the socket `/handover/ws`. See [API routes](../reference/generated/api-routes.md).
- Access rules for everything else: [security](security.md#access-boundary).

## Rules

| Rule | Anchor | Test |
| --- | --- | --- |
| No model call and no own action between the link and Done | `backend/applier/harness/agent.py#_Run.owner_handoff` | `tests/test_handover_tab.py#test_no_model_call_and_no_own_action_between_the_link_and_done` |
| A press is a press and a release, with no added move | `backend/applier/handover.py#Handover._command` | `tests/test_handover_tab.py#test_the_picture_is_the_tab_and_a_press_lands_where_the_owner_pressed` |
| A drag is each move of the owner and no more | `backend/applier/handover.py#Handover.input` | `tests/test_handover_tab.py#test_a_drag_is_each_move_of_the_owner_and_no_more` |
| Nothing but presses, moves, scrolling, text and listed keys is passed on | `backend/applier/handover.py#Handover._command` | `tests/test_handover.py#test_nothing_else_is_passed_on` |
| No Control, Alt or Meta | `backend/applier/handover.py#KEYS` | `tests/test_handover.py#test_no_event_carries_control_alt_or_meta` |
| No download and no file chooser | `backend/applier/harness/agent.py#_Run.filechooser` | `tests/test_handover_tab.py#test_no_download_and_no_file_chooser` |
| Off by default | `backend/browser/choices.py#phone_handover` | `tests/test_handover.py#test_off_by_default_and_nothing_is_served` |
| Served to loopback and the Tailscale range only | `backend/applier/handover.py#refusal` | `tests/test_handover.py#test_who_is_served` |
| The tailnet name reaches the phone page and nothing else | `backend/api/access.py#PHONE_PATHS` | `tests/test_handover.py#test_the_tailnet_name_reaches_the_phone_page_and_nothing_else` |
| Only a private address may start a link | `backend/applier/handover.py#link_problem` | `tests/test_handover.py#test_other_addresses_are_refused` |
| A wrong, an old and an ended link get the same answer | `backend/applier/handover.py#claim` | `tests/test_handover.py#test_wrong_old_and_ended_links_get_the_same_answer` |
| A link ends with Done, with the wait and with time | `backend/applier/handover.py#Handover.end` | `tests/test_handover.py#test_a_link_ends_with_done_with_the_wait_and_with_time` |
| Guesses are limited for the one who guesses | `backend/applier/handover.py#claim` | `tests/test_handover.py#test_guesses_are_limited_for_the_one_who_guesses` |
| Another web page cannot open the socket | `backend/applier/handover.py#refusal` | `tests/test_handover.py#test_another_web_page_cannot_open_the_socket` |
| Every forwarded address counts | `backend/api/access.py#_forwarded` | `tests/test_handover.py#test_every_forwarded_address_counts_also_from_a_second_header_line` |
| No model call on the decision-model path and for a sign-in | `backend/applier/harness/agent.py#_Run.owner_handoff` | `tests/test_handover_tab.py#test_no_model_call_without_a_form_model_and_for_a_sign_in` |
| A step done without Done is read when the link ends | `backend/applier/harness/agent.py#_Run.owner_wait_s` | `tests/test_handover_tab.py#test_a_step_done_from_the_phone_without_done_is_read_when_the_link_ends` |
| The link is in no log line | `backend/applier/handover.py#Handover` | `tests/test_handover.py#test_the_link_is_in_no_log_line` |
| The secret leaves the address bar and is in no request | `backend/api/handover_page.html#history.replaceState` | `tests/test_handover_tab.py#test_the_owner_ticks_the_box_from_the_phone_page_and_presses_done` |
| A closed tab ends the link | `backend/applier/handover.py#Handover.end` | `tests/test_handover_tab.py#test_a_closed_tab_ends_the_link` |
| Switching off ends every link | `backend/applier/handover.py#end_all` | `tests/test_handover.py#test_switching_off_ends_every_link` |

## Settings

- The switch and the address are stored in `choices.json` (`backend/browser/choices.py#remember_phone_handover`) and set in Settings, Automation, "Your turn, from your phone".
- `NTFY_URL`: when set, the alert of a wait carries the link. See [config variables](../reference/generated/config-vars.md).
- The life of a link, the number of wrong links and the picture rate are constants: `backend/applier/handover.py#LIFETIME_S`, `backend/applier/handover.py#WRONG_MAX`, `backend/api/handover.py#FRAME_SECONDS`.

## Tests

The tests use local Chromium and one invented page whose "CAPTCHA" is a checkbox. None contacts a site, an account or a CAPTCHA service.

| File | Covers |
| --- | --- |
| `tests/test_handover.py` | The address rule, who is served, the link, the socket's answers, the events that may be passed on. No browser |
| `tests/test_handover_tab.py` | Picture and input on a real tab, the form driver during a wait, the phone page opened in a phone-sized browser |
| `frontend/src/lib/utils/handover.test.ts` | The words and the address check of the screens |

## Known limits

- Whoever has the link and can reach the address controls that tab until the link ends. An alert through a public ntfy topic gives the link to everyone who reads the topic; they still need a path to the address.
- Requests that come through `tailscale serve` arrive from loopback. Whether Tailscale Funnel, which publishes the same name on the internet, marks its requests in `X-Forwarded-For` is not established. With Funnel on this port the link may be the only protection.
- The check of who is served reads the address the server reports. Started with uvicorn's defaults, the server takes that address from `X-Forwarded-For` when the connection comes from loopback.
- In Docker the connection comes from the container network, so the page is refused. Use the Chrome view there.
- A dialog box that the page opens is not in the picture, and the tab gives no picture while it is open. The phone page says so; the dialog is closed in the JobPilot Chrome.
- A press on a file input does nothing during the wait, also for an owner at the computer.
- A download is cancelled after it has begun. A very small file can be complete first; its file is then deleted (`backend/applier/handover.py#Handover._drop_download`). If Chrome refuses the commands, downloads stay allowed and a warning is logged.
- The browser of the phone keeps the opened link in its history. It opens nothing after Done or after 15 minutes; a link that opens only once is not built.
- A window or tab that the site opens (for example a sign-in in a new window) cannot be seen or reached from the phone, and JobPilot does not close it.
- Chrome, not JobPilot, decides what a pressed key does in the page. Keys with Control, Alt or Meta are not sent; whether one of the listed keys alone can make Chrome leave the page is not established.
- The picture has the size of the computer's tab. On a phone the owner enlarges it and moves it with the page's own controls.
- With the phone page open, an unattended form holds the queue for up to 15 minutes at each wait.
- A double click is passed on as two single clicks.
- The link is lost when the backend restarts; so is the wait.

## Related

- [Form driver](form-driver.md#hand-overs), [Prepare queue and autopilot](prepare-queue-and-autopilot.md)
- [Security](security.md#access-boundary), [API](api.md)
- [The JobPilot Chrome: from your phone](../browser.md#from-your-phone)
