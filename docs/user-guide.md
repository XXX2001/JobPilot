# User guide

**Audience:** the person who runs JobPilot. No knowledge of the code is needed.

JobPilot finds job postings, sorts them, fills application forms in a Chrome window of its own and, if you allow it, sends them. It runs on your computer. Some text goes to the model providers and sites you set up ([what leaves the computer](architecture/security.md#which-service-receives-which-data)).

LinkedIn and Indeed prohibit automation and may restrict or close your account. Their switches are off until you turn them on.

## 1. Install, start, stop

Install once: [native setup](../README.md#run-it) (Linux or macOS), or [Docker](docker.md).

```bash
./jobpilot start           # starts the app and opens it in the JobPilot Chrome
./jobpilot status          # health, Chrome, sign-ins
./jobpilot logs            # Ctrl-C stops following the log
./jobpilot stop            # stops the app, keeps Chrome open
./jobpilot stop --chrome   # closes Chrome too
```

The app is at `http://127.0.0.1:8000` (`JOBPILOT_PORT` changes the port). On Linux, `./jobpilot install-service` keeps it running while you are logged in; `./jobpilot uninstall-service` removes it ([service](configuration.md#service)). Nothing happens while JobPilot is stopped or the computer is off.

## 2. Set up once

1. On the welcome page (`/onboarding`), fill in **You**: name, email and the writing model. Then add your base CV (a LaTeX `.tex` file; a PDF or DOCX is converted to LaTeX by the writing model; see [custom templates](custom-templates.md)) and search keywords.
2. Sign in by hand in JobPilot's own Chrome: `./jobpilot setup`. JobPilot types no password there. Keep Chrome Sync off.
3. In **Settings, Search, Preferences**, set keywords, places and the daily application limit.
4. In **Settings, You, Criteria**, set contract, level, regions and lowest salary. The shortlist does nothing until criteria are saved.
5. In **Settings, You, Answers**, add the answers that forms ask for again and again ([the persona](applying.md#the-persona-answers-to-usual-questions)).
6. In **Settings, Automation, Form model**, choose who fills forms ([modes](architecture/matching-and-shortlist.md#which-model)). It is off at first, and autopilot sends nothing without it.
7. To search and apply on LinkedIn, Indeed or Welcome to the Jungle with your account, switch the site on in **Settings, Search, Sites**.

Some settings stand in the file `.env` ([configuration](configuration.md)). `CAPTCHA_MODEL_URL` (a small decision model) gives the free title rejection and the CAPTCHA try. `CHROME_SEARCH_SITES=linkedin` moves the LinkedIn search for France and Greece into the signed-in Chrome.

## 3. Choose how far JobPilot goes

**Settings, Automation, Level.** Today shows the level.

| Level | What starts by itself | What you do |
| --- | --- | --- |
| **Off** | Nothing. **Scan for Jobs** and the jobs you pick still run | Everything else |
| **Find** | The daily search and sorting | Pick jobs, press **Prepare**, send |
| **Prepare** | Also picks the best jobs and fills their forms, inside the active hours. Never sends, and opens no new site account for a job it picked itself | Check each filled form and press send in its tab |
| **Send** | Also accepts required terms, creates site accounts and sends ready forms without showing them to you, within the daily limit and active hours. A job you tick and **Prepare** is sent the same way | Answer what waits for you |

Going up to Prepare or Send asks you to read what you allow and to confirm it. The first time you choose Send, all six switches under **Advanced** are on: switch off what you do not allow before you confirm. They are: accept required privacy notices and terms; pick jobs by itself; send texts the form model wrote; send on LinkedIn, Indeed and Welcome to the Jungle; tick "I have read and accept" boxes; verify each form. With a switch off, JobPilot does not do that thing, and the forms that need it wait for you. Their exact effect: [autopilot](applying.md#autopilot).

**Pause** (on Jobs and in Settings) stops JobPilot picking jobs, filling the jobs it picked, and sending; a form being filled goes to you. Jobs you ticked yourself are still filled and wait for you. Pause does not stop the search. The level **Off** (or **Switch off**) stops the search too. Active hours are 08:30 to 20:30 unless you change them, and each day starts up to 45 minutes late.

A sent application cannot be taken back.

## 4. The screens

| Screen | What you do there |
| --- | --- |
| **Today** | In one sentence: what was sent today out of the limit, and what was stopped. Then what comes next, the jobs behind those numbers with the reason, and the new jobs. **Automation** leads to the level |
| **Jobs** | What is filled now or next, then the list in three groups: **Apply first**, **Worth a look**, **Probably not**. Press a job to see the reason and its buttons. Tick jobs and press **Prepare**. **Scan for Jobs** searches now. **Preview today's matches** (under the three dots) looks at your custom sites without saving. Closed and refused jobs are behind their own button. **Filled forms** holds forms with an open tab and their questions. **Not sent** says why a form was not sent. **Forms not confirmed** holds those that may have been sent |
| **Job page** | The posting, "Why this score", the CV changes, and **Assisted Apply** (filled, you send), **Open & Apply** (you do everything) and **Auto Apply** (filled, you approve a review, JobPilot sends; only when sending is permitted) |
| **Applications** | **Tracker** (**Sent**: what reached an employer, when, the proof and the reply; **Not confirmed**: prepared or tried, you can say **Sent** or **Not sent**. All applications by state, with notes, are the next tab), **Inbox** (mail about applications), **Statistics** |
| **Documents** | **CV** and **Letters**: view, compare with your base file, make again |
| **Settings** | **You** (profile, criteria, answers), **Search** (preferences, sites, sources, monitor), **Automation** (level, form model, phone page), **System** (integrations, status) |

## 5. What waits for you, and why

| Today says | Why | What to do |
| --- | --- | --- |
| A form is filled: check it and send it | The level is Find or Prepare, or a check held the form | Open its tab in the JobPilot Chrome, check, press send. Come back, and press **Sent** or **Not sent** if asked |
| A form needs an answer from you | No stored answer proves it | Answer; you may store the answer for next time |
| A form needs a step from you | A button, box, consent, signature or page that JobPilot leaves to you | Do it in the tab |
| A form waits for a CAPTCHA | The automated try is only for a reCAPTCHA v2 that is the last thing missing | Solve it in the tab |
| A form waits for you to sign in | The site asks for a login or a code | Sign in in the tab |
| A form stopped and may have been sent | The form stopped and it may have gone out | Look on the site, then **Sent** or **Not sent** |
| A site login has expired | The site signed you out | **Settings, Search, Sites** |

**Sent** records the application as yours. **Not sent** closes the tab and frees the job. A closed tab proves nothing; say which it was.

Why a form is held instead of sent: [the checks](architecture/prepare-queue-and-autopilot.md#when-a-form-is-sent-without-the-owner). Always yours: consent, signatures, sensitive questions and questions without a stored answer ([list and exceptions](applying.md#what-is-always-left-to-you)).

JobPilot fills one form at a time, keeps only a few filled tabs waiting, pauses between forms and stops at your daily limit. The day starts at UTC midnight. A filled form that waits does not count. Details: [pace rules](architecture/prepare-queue-and-autopilot.md#pace-rules). The whole path of one job: [a day from start to end](architecture/README.md#a-day-from-start-to-end).

## 6. Optional

- **Employers' replies** (**Settings, System, Integrations**): connect Gmail read-only, or switch on mailbox tracking, to see replies in the Inbox. No mail changes an application's status. Not checked live ([Gmail](gmail.md)).
- **Phone alerts**: set `NTFY_URL`. Alerts about jobs, forms, mail and sources name no job, employer or source.
- **Phone page**: act on a waiting tab from your phone ([how](browser.md#from-your-phone)).
- **Monitor**: polls public job feeds, off by default ([set-up](getting-started-monitor.md)).

## If something is wrong

- Look at `./jobpilot status` and `./jobpilot logs` first.
- A source gives nothing: **Settings, Search, Sources**. A site may have refused, and JobPilot waits.
- A signed-in site is quiet for a day: it objected once, and JobPilot stops reading it for 24 hours. The search status on Jobs says so.
- What is known not to work: [status](status.md).
