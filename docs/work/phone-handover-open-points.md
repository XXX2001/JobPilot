# Phone hand-over: open points

What the first version of the [phone hand-over](../architecture/phone-handover.md) leaves open, after one review on 2026-12-28. The shipped behaviour is on the module page; this note lists what is not built or not established.

## Not established

- **A real phone over `tailscale serve`.** The tests open the page in a phone-sized local Chromium against a local server. No test used a phone, a tailnet or a headed Chrome.
- **Tailscale Funnel.** Whether Funnel marks its requests in `X-Forwarded-For` is not established. If it does not, a request from the internet through Funnel looks like one from this computer, and the link is the only protection. Do not switch Funnel on for this port.
- **Chrome's local-network prompt.** Whether Chrome asks before a public web page opens a socket to `127.0.0.1` was not tested. The socket checks its `Origin` either way (`backend/applier/handover.py#refusal`).
- **Keys.** Whether one of the listed keys alone (`backend/applier/handover.py#KEYS`) can make Chrome leave the page.

## Not built

- **A link that opens once.** The phone's browser stores the opened link in its history. The secret opens nothing after Done or after 15 minutes. A first use that swaps the secret would close this, and would also make a second tap on the same alert fail.
- **Tabs the site opens.** A press on a link with a new-window target opens a tab that the phone does not show, and JobPilot does not close it. A press on a plain link takes the tab to another address; the phone then shows that address. Closing such tabs would be an action of JobPilot during the owner's turn, so it was left out.
- **Dialog boxes.** A dialog of the site is not in the picture, and the tab gives no picture while it is open. The owner closes it in the JobPilot Chrome.
- **A waiting tab after its run ended.** Only a wait inside a running form gets a link (`backend/applier/harness/agent.py#_Run.phone_link`). A tab that was left open for the owner after the run stopped has none.
- **The end of an owner's turn without Done.** After the owner's page has shown the tab, the driver reads nothing until Done or the end of the link. A phone that drops off the network therefore holds the form for up to 15 minutes; the step the owner did is then read (`backend/applier/harness/agent.py#_LINK_ENDED_POLLS`).
- **Docker.** The connection comes from the container network there, so the page is refused.

## Accepted for now

- **The alert carries the link.** Everyone who reads the ntfy topic of `NTFY_URL` gets the link. They still need a path to the address. A private topic or a self-hosted server is the owner's choice.
- **The count of wrong links.** It is kept for each asker, and an asker is the connection's address plus the `X-Forwarded-For` text (`backend/api/handover.py#_asker`). A program on this computer can invent that text and reach the limit for everyone (`backend/applier/handover.py#WRONG_MAX_ALL`), which refuses the owner's link for a minute. Such a program can already do more harm than that.
- **Who is served, behind uvicorn's defaults.** The server takes the connection's address from `X-Forwarded-For` when the connection comes from loopback. Both checks of the rule then read the forwarded address, and a request passes only when it is private. A connection from elsewhere keeps its true address. The result is the same as without that default.
- **A download is cancelled after it begins** (`backend/applier/handover.py#Handover._stop_download`). A very small file can be complete before the cancel arrives.

## After the merge

- `docs/reference/generated/` is not part of the commit. Run `tools/gen_reference.py` and commit its output; until then `tests/test_docs.py#test_generated_reference_is_current` fails.
