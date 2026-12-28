# Mailbox tracking: open points

**Audience:** anyone who takes the reader of replies in the JobPilot Chrome further.

The shipped behaviour is in [gmail.md](../architecture/gmail.md#replies-read-in-the-jobpilot-chrome). This page lists what is not established or not done.

## Not checked against the live Gmail page

No test loads Gmail. `tests/test_gmail_chrome_list.py` uses a local copy of the list (`tests/fixtures/harness/mailbox_list.html`) that was written from knowledge of the page. These are assumptions, each to be checked in the first supervised read:

| Assumption | Where | If it is wrong |
|---|---|---|
| The list is `tr.zA` rows inside `div[role="main"]`; an unread row has the class `zE` | `backend/gmail/chrome_list.py#_READ` | "mailbox not readable", or every row counts as read (then no alert) |
| The sender is a `span` with the attributes `email` and `name` | the same | "mailbox not readable" |
| The subject is `.bog`, the preview line `.y2` | the same | "mailbox not readable"; an empty preview weakens the category |
| The conversation and its newest mail are in `data-legacy-thread-id` and `data-legacy-last-message-id` | the same | "mailbox not readable" |
| A message number holds its time in milliseconds above its lowest 20 bits | `backend/gmail/chrome_list.py#_received` | rows are skipped, or get a wrong time; a wrong time can drop a row as older than its application |
| An empty search shows a `td.TC` cell | `backend/gmail/chrome_list.py#_READ` | an empty search reads as "mailbox not readable" |
| The search is addressed by `#search/<query>`, its later pages by `/p2`, and Gmail keeps that address | `backend/gmail/chrome_list.py#search_url` | "mailbox not readable" for the first page; later pages are not read |
| `after:YYYY/MM/DD` and `-in:sent -in:draft -in:chats` work in the search of the web page as documented | the same | more or fewer rows; the filter in code still decides |
| The page title names the mailbox address | `backend/gmail/chrome_list.py#read_list` | the warning about another address is never shown |
| The Atom feed's title names the address of each signed-in account | `backend/applier/harness/mailbox.py#_find_account` (already used by the verification reader) | the first mailbox is read |
| Gmail shows no interstitial inside `mail.google.com` that the reader could mistake for a list | | the list structure is required, so the expected result is "mailbox not readable" |

How Gmail reacts to a background tab that loads the full page every 30 minutes is not established either.

## Known gaps

- An application that was sent before the hosts of its form were recorded has no `reached_hosts`. A reply from an application system that was reached from a job board is kept by the employer's name and waits in the Inbox.
- The sending domain of an application system that is not in `backend/applier/site_policy.py#KNOWN_SYSTEMS` is recognised only when it is the domain of the form's site or carries its name.
- The category comes from the subject and the preview line. English and French only.
- The Inbox does not suggest an application for a kept row without one.
- A link that JobPilot made cannot be removed from the job page; the route exists (`backend/api/correspondence.py#unlink`).
- The Settings card has no "read now" button, by design: the rhythm is the only way a read starts.
- A filled form that waits for the owner counts as "in the owner's hands" for 15 minutes only (`backend/gmail/mailbox_tracking.py#HANDED_OVER_MINUTES`). After that the reader may open its background tab while the owner is in that form. Whether the owner is in a tab right now is not known to JobPilot.
- A row whose newest sender is the owner is skipped. A reply that arrived and was answered between two reads is therefore not tracked. An owner who sends from an alias that is not the profile's address is not recognised as the owner; whether the list then shows their own words is not checked on Gmail.
- A read sees at most 3 pages of the search (`backend/gmail/chrome_list.py#MAX_PAGES`). In a busy mailbox the first read does not reach back to the oldest application; the log says so with a count.
- When Gmail's feed fails once, the first mailbox is read and the card can say "this mailbox is not the address on your applications" until the next good read.
- If the backend process is killed during a read, the reader's tab stays open in the Chrome. A cancelled read closes it.
- A sender that is attached as "not proven" (`related_domain`, `employer_domain`) never sends the alert, also for a true interview invitation: the owner sees it on the job page and in the Inbox only.
- The words that may follow a company name in its domain are a short fixed list (`backend/gmail/mailbox_tracking.py#_AFTER_A_COMPANY`). An employer whose domain is not its name ("acme.com" for "Acme Robotics" counts, "acr-group.com" does not) is kept by the name in sender or subject and waits in the Inbox.

## One review pass

A fresh reviewer attacked the first version. Fixed after it: a host on the way of a form no longer stands for the employer without the employer's name; domains that only resemble the employer's name are not attached; every kept row must speak of an application; the alert needs a domain of the form itself; conditional sentences are no request for information; a rejection after a thank-you is a rejection; a row that fails to store does not lose the alert; the switch holds during a read; the owner's own newest mail is skipped. The points above are what was left.
