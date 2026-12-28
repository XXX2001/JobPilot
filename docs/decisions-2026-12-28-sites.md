# Decisions of 2026-12-28 — sites, one Chrome profile, pace

What changed and why. How it works today: [the JobPilot Chrome](browser.md) and [applying](applying.md).

| Decision | Why |
|---|---|
| `./jobpilot setup` opens the sign-in pages; the owner signs in by hand | JobPilot never types a Google, LinkedIn or Indeed password and creates no account there |
| The profile folder and the sites are remembered in `data/choices.json`; `.env` is never written | A start script must not rewrite a file that holds keys |
| The last choice wins: `--sites` or a switch in Settings replaces `SIGNED_IN_SITES` | One rule in one place (`backend/browser/choices.py`). An unreadable file switches every site off |
| Everyday browser profiles are refused, also through a symlink, as is a folder inside any Chrome profile | JobPilot must never drive the owner's own browser |
| `--autopilot` counts for one start. With the service it is passed on once, in a file that is used up when read and expires after 30 seconds | Sending without a look must be asked for each time |
| Welcome to the Jungle gets the same switch as LinkedIn and Indeed, off by default | It was always blocked before |
| One lasting Chrome for every run. It is started when needed; a separate profile per site is used only where no Google Chrome is installed, and never for the three sites | Two sessions of one account in two browsers get lost and look odd. Old profiles in `data/browser_profiles` are left alone |
| The search reads the three sites signed out | It used a second, saved sign-in in another browser |
| A site whose session is gone is paused, and the owner is told once | Otherwise each job fails for the same reason |
| Indeed without its cookie counts as "unknown", not "signed out" | The name of the cookie was never compared with a real session |
| JobPilot's tabs open behind the owner's | The owner may be using the same window |
| One account per employer site. A refused sign-in goes to the owner | A second account to get around a refusal is not acceptable |
| A generated job-site password is never shown | On a site, the owner uses "Forgot password". They can enter a password of their own instead |
| The stored profile path gets the full check at every use, not only when it is chosen | The file or the folder can change later, and JobPilot would write into a profile the owner browses with |
| A profile lock is removed only when the process it names is dead on this computer | The command line of a Chrome does not always show its profile. After a power cut another program can have the old number: then the owner is asked, and may delete the lock |
| A verification code or link is taken from the list of unread mail when it is there. A mail is opened only when the site or its application system sent it | Opening marks it as read, and any sender can write the company's name |
| Only mail of the applicant's own address, received after the sign-up by Google's clock, is used | Several Google accounts can be signed in, and an older mail holds another code |
| On LinkedIn and Indeed, a progress bar below its end proves that **Next** does not send | Their forms number no steps. On any other site a bar proves nothing. A button called "Submit" is never pressed |
| Typing, mouse, scrolling and reading take a person's time (`INPUT_PACE`) | This is pacing, not disguise: nothing hides that the browser is automated, and it does not prevent a site from noticing |
| Text is inserted, never typed with keys. The page checks the focus and inserts each piece in one step, then the value is compared | A page can move the focus between two keys: a space then presses a button. In 150 trials 14 keys reached another control, and one sent the form |
| Any other change of a field while it is filled leaves that field to the owner, who is told to check it, and the run goes on with the other fields | Going on in that field could put text in the wrong place. Allowed: the page's own separators, upper or lower case, and its length limit. The last piece is checked like the others, so the result does not depend on `INPUT_PACE`. The run stops at the third such field, or when something takes the focus and stays in front. Such a form is never ready, and JobPilot does not press **Next** on its step. A sign-up form goes to the owner at once. Before, any such change stopped the whole run when `INPUT_PACE` was above 0 |
| A press on the site's apply button counts as "may have been sent" when no form opens, also when it opens another site. That tab is closed | A one-click application cannot be excluded |

CAPTCHAs, phone codes and identity checks go to the owner, as before.

## What was measured

Eight invented local forms, filled with a scripted model that answers at once, on 2026-12-28:

| | `INPUT_PACE=0` | `INPUT_PACE=1` |
|---|---|---|
| Four-page form | 5 s | 20 to 21 s |
| All eight forms | 3 to 5 s each | 10 to 20 s each |

The time of a real form model comes on top.

## Known limits

- The LinkedIn, Indeed and Welcome to the Jungle forms were tested on invented local copies only.
- The form behind "Easy Apply" is recognised by a dialog with a progress bar or a title about
  applying, the Indeed form by its address. Both follow the known structure of the sites and were
  not checked on the real pages. When they differ, the run says that the button was pressed and
  that the owner must look.
- A page that adds letters or digits while a field is filled, for example a country code before a
  phone number, makes that field one for the owner to check. The form is then never ready.
- The length at which Gmail cuts the text in the unread list is not documented. A code or link at
  the very end of a text of 60 characters or more is not used from the list; the mail is opened.
- The feeds for the Social and Forums tabs and for spam follow Gmail's own label names. They were
  not checked with a real account. A feed that does not exist is skipped.
- Gmail marks a verification mail as read when JobPilot opens it. A mail that only names the
  company and shows its code or link only when opened is left to the owner.
