# User guide

**Audience:** the person who runs JobPilot. No knowledge of the code is needed.

JobPilot finds job postings, sorts them, fills application forms in a Chrome window of its own and, if you allow it, sends them. It runs on your computer. Some text goes to the model providers and sites you set up ([what leaves the computer](architecture/security.md#which-service-receives-which-data)).

LinkedIn and Indeed prohibit automation and may restrict or close your account. Their public pages are searched signed out. Use of your sign-in there is off until you turn it on.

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
4. In **Settings, You, Criteria**, set contract, level, regions and lowest salary. The shortlist does nothing until criteria are saved, and autopilot picks only sorted jobs.
5. In **Settings, You, Answers**, add the answers that forms ask for again and again ([the persona](applying.md#the-persona-answers-to-usual-questions)).
6. In **Settings, Automation, Form model**, choose who fills forms ([modes](architecture/matching-and-shortlist.md#which-model)). It is off at first, and autopilot sends nothing without it.
7. To search and apply on LinkedIn, Indeed or Welcome to the Jungle with your account, switch the site on in **Settings, Search, Sites**.
8. Where an employer's site needs an account, JobPilot uses one job-site password. Set your own on the welcome page, or let JobPilot make one ([accounts](applying.md#new-accounts-and-lost-sign-ins)).
9. To add an employer's own site, give its address under **Settings, Search, Sources, Custom Websites**. A company's home page is enough. JobPilot visits it once, signed out, learns how to search and read its list of jobs, and keeps that ([custom sites](architecture/job-discovery.md#the-first-visit-to-a-site-of-the-owner)).

Some settings stand in the file `.env` ([configuration](configuration.md)). `CAPTCHA_MODEL_URL` (a small decision model) gives the free title rejection and the CAPTCHA try. `CHROME_SEARCH_SITES=linkedin` moves the LinkedIn search for France and Greece into the signed-in Chrome.

## 3. Choose how far JobPilot goes

**Settings, Automation, Level.** Today shows the level.

| Level | What starts by itself | What you do |
| --- | --- | --- |
| **Off** | Nothing. **Scan for Jobs** and the jobs you pick still run | Everything else |
| **Find** | The daily search and sorting | Pick jobs, press **Prepare**, send |
| **Prepare** | Also picks the best jobs and fills their forms, inside the active hours. Never sends, and opens no new site account for a job it picked itself | Check each filled form and press send in its tab |
| **Send** | Also accepts required terms, creates site accounts and sends ready forms without showing them to you, within the daily limit and active hours. A job you tick and **Prepare** is sent the same way | Read what was sent. Nothing that JobPilot picked waits for you |

Going up to Prepare or Send asks you to read what you allow and to confirm it. The first time you choose Send, all six switches under **Advanced** are on: switch off what you do not allow before you confirm. They are: accept required privacy notices and terms; pick jobs by itself; send texts the form model wrote; send on LinkedIn, Indeed and Welcome to the Jungle; tick "I have read and accept" boxes; verify each form. With a switch off, JobPilot does not do that thing, and a form that needs it is not sent. Their exact effect: [autopilot](applying.md#autopilot).

**Pause** (on Jobs and in Settings) stops JobPilot picking jobs, filling the jobs it picked, and sending. A form that is being filled is not sent: one that you ticked waits for you, one that JobPilot picked ends as not sent. Jobs you ticked yourself are still filled and wait for you. Pause does not stop the search. The level **Off** (or **Switch off**) stops the search too. Active hours are 08:30 to 20:30 unless you change them, and each day starts up to 45 minutes late.

A sent application cannot be taken back.

## 4. A day at the level Send

The default active hours are 08:30 to 20:30. To start earlier, for example at 07:30, set **From** under **Settings, Automation**. Each day starts up to 45 minutes after that time.

The computer must be on, and JobPilot must be running. JobPilot cannot wake a computer that sleeps.

During the active hours JobPilot keeps the computer awake while it picks and sends by itself and the limits of the day are not reached. The screen stays on too. This works with GNOME only; elsewhere, switch automatic suspend off yourself. Outside these hours the computer may sleep. On Linux, no form starts after a sleep before the network is back.

| When | What happens |
| --- | --- |
| All day, also outside the active hours | Searching, reading postings and sorting run in their own pace (searches in the signed-in Chrome only by day). Each job is sorted into **Apply first**, **Worth a look** or **Probably not** (apply, maybe and skip in the code) |
| From the start of the active hours | JobPilot picks jobs and fills one form at a time, with a pause between forms. It sends each form that passes [every check](architecture/prepare-queue-and-autopilot.md#when-a-form-is-sent-without-the-owner) |
| End of the active hours | No form starts. A form that is ready later is not sent |

**Order of the jobs.** Jobs that you ticked go first. Then the jobs in **Apply first**, then those in **Worth a look**, each best score first. A job in **Probably not**, a closed job, a job that a filter excludes and a job that you rejected or applied to are not picked. A second try waits until the jobs that had no form yet are done.

**Limits of a day.** A day here begins at midnight UTC.

| Limit | Value | Holds |
| --- | --- | --- |
| Sent, or not confirmed | Your daily limit, 10 unless you change it | All queued forms |
| Forms started, sent or not | 30 (`ATTEMPTS_PER_DAY_MAX`) | Only the jobs JobPilot picked |
| Second tries | 10 | Only the jobs JobPilot picked |
| New site accounts | 10 | All forms. This one counts from your local midnight |

30 started forms do not mean 10 sent ones: on many days fewer are sent.

**Second tries.** A job whose form failed is tried once more, only when nothing can have been sent and nobody typed or clicked in its tab. A form that ended "Not sent" waits a day, or less when the code of the forms changed on your computer. Another failure waits an hour. A try that ended because no form model answered does not count, up to 5 forms of one job.

**When the next search starts.** From the level Find on, each board searches again 24 hours after its last search (`SEARCH_REPEAT_HOURS` changes the time). Where JobPilot picks the jobs itself, it first finishes the jobs already found: nothing is left to read, to sort or to apply to. A search round has one day: in the signed-in Chrome until the next 20:00, else 24 hours. What is left of it then waits for the found jobs too, and the whole round starts again. **Scan for Jobs** starts a search as soon as the search hours allow; the boards are asked a few requests an hour.

**When no model answers.** A form for which no form model answered does not use up the job's try. The jobs that JobPilot picked then wait 30 minutes. After that a model has to answer one small question before the next one starts, asked every 30 minutes. A job that you ticked still starts.

## 5. How a form ends

For a job that JobPilot picked, at the level Send:

| Ending | Meaning | Where you see it | What happens next |
| --- | --- | --- | --- |
| **Sent** | The site showed a confirmation | **Today**, "Sent today"; **Applications, Tracker, Sent** | Nothing. It is never applied to again |
| **Not confirmed** | It may have gone out and no confirmation was seen | **Jobs**, "Forms not confirmed"; **Applications, Tracker**, "Not confirmed" | Never tried again. Say **Sent** or **Not sent** if you know, for example from the employer's mail |
| **Not sent**, with a reason | Nothing was sent. The tab is closed | **Today**, "Stopped today"; **Jobs**, "Not sent" | At most one second try |
| Back in the queue | The site signed you out, or LinkedIn objected before anything was filled | **Jobs** | It starts when you sign in again, or after the 24 hours of the stop |

A form that you started (you ticked the job, or pressed an apply button) keeps its tab. A filled one waits on **Jobs** under **Filled forms**; one that stopped is under **Not sent** or **Forms not confirmed**. Press **Sent** or **Not sent** when you have dealt with it. A closed tab proves nothing.

## 6. Why was a job not sent

1. **Jobs**, **Not sent** (or **Forms not confirmed**): open the job and read the reason. "What it did" lists the steps.
2. No entry there, and you did not press **Close** on it: the job was never started. Check these in order.

| Check | Cause |
| --- | --- |
| The job's sorting and its reason on **Jobs** | It is in **skip**, closed, rejected by you, or a hard filter excludes it. Or it is not sorted yet |
| The message under **Next in line** on **Jobs**, shown while forms are queued | The queue stands still: pause, outside the active hours, daily limit, 30 started forms, no form model, pace, a site that waits or needs your sign-in |
| The sentence on top of **Today** and the count under **Sent today** | With nothing queued there may be no message: the daily limit or the 30 started forms are used up, or the active hours are over |
| **Settings, Search, Sites** | The job's site is switched off. Its jobs are not picked; paste the employer's own application link |
| The level | Only at **Prepare** and **Send** does JobPilot pick jobs |
| `./jobpilot logs` | Errors of the app |

Common reasons for **Not sent**: a required question that no stored answer, CV or posting answers; a sign-in or a CAPTCHA that did not pass by itself; a consent, signature or payment that JobPilot does not give; a page it could not read with certainty ([the rules](direction.md#the-fixed-rules-at-the-send)). A stored answer in **Settings, You, Answers** often fixes the first kind.

## 7. The screens

| Screen | What you do there |
| --- | --- |
| **Today** | In one sentence: what was sent today out of the limit, and what was stopped. Then what comes next, **Sent today**, **Stopped today** with the reasons, **Next in line** and **What's new**. **Not confirmed** holds what waits for you. The **Automation** button leads to the level |
| **Jobs** | What is filled now or next, then the jobs in three groups: **Apply first**, **Worth a look**, **Probably not**. Press a job to see the reason and its buttons. Tick jobs and press **Prepare**. **Scan for Jobs** starts a search. **Preview today's matches** (under the three dots) looks at your own sites that JobPilot has not learnt, and saves nothing. Closed and refused jobs are behind their own button. **Filled forms** holds forms with an open tab and their questions. **Not sent** says why a form was not sent. **Forms not confirmed** holds those that may have been sent |
| **Job page** | The posting, "Why this score", the CV changes, and **Assisted Apply** (filled, you send), **Open & Apply** (you do everything) and **Auto Apply** (filled, you approve a review, JobPilot sends; only when sending is permitted) |
| **Applications** | **Tracker** (**Sent**: what reached an employer, when, the proof and the reply; **Not confirmed**: prepared or tried, you can say **Sent** or **Not sent**. All applications by state, with notes, are the next tab), **Inbox** (mail about applications), **Statistics** |
| **Documents** | **CV** and **Letters**: view, compare with your base file, make again |
| **Settings** | **You** (profile, criteria, answers), **Search** (preferences, sites, sources, monitor), **Automation** (level, form model, phone page), **System** (integrations, status) |

The screens are dark until you choose light.

## 8. What waits for you, and why

Only forms that you started wait, and at the levels Find and Prepare the forms that JobPilot filled.

On **Today** these stand under **Not confirmed**; an expired login stands by itself.

| Today says | Why | What to do |
| --- | --- | --- |
| A form is filled: check it and send it | The level is Find or Prepare, or a check held a form that you started | Open its tab in the JobPilot Chrome, check, press send. Come back, and press **Sent** or **Not sent** if asked |
| A form needs an answer from you | No stored answer proves it | Answer; you may store the answer for next time |
| A form needs a step from you | A button, box, consent, signature or page that JobPilot leaves to you | Do it in the tab |
| A form waits for a CAPTCHA | The automated try is only for a reCAPTCHA v2 that is the last thing missing | Solve it in the tab |
| A form waits for you to sign in | The site asks for a login or a code | Sign in in the tab |
| A form stopped and may have been sent | The form stopped and it may have gone out | Look on the site, then **Sent** or **Not sent** |
| A site login has expired | The site signed you out | **Settings, Search, Sites** |

**Sent** records the application as yours. **Not sent** closes the tab and frees the job.

At most 3 filled forms wait at a time (6 with autopilot on). Then no further form that would wait starts until you deal with one. At Send, the forms that JobPilot picked still start. A filled form that waits does not count in the daily limit. [What is always left to you](applying.md#what-is-always-left-to-you). The whole path of one job: [a day from start to end](architecture/README.md#a-day-from-start-to-end).

## 9. Optional

- **Employers' replies** (**Settings, System, Integrations**): connect Gmail read-only, or switch on mailbox tracking, to see replies in the Inbox. No mail changes an application's status. Not checked live ([Gmail](gmail.md)).
- **Phone alerts**: set `NTFY_URL`. Alerts about jobs, forms, mail and sources name no job, employer or source.
- **Phone page**: act on a waiting tab from your phone ([how](browser.md#from-your-phone)).
- **Monitor**: polls public job feeds, off by default ([set-up](getting-started-monitor.md)).

## If something is wrong

- Look at `./jobpilot status` and `./jobpilot logs` first.
- A source gives nothing: **Settings, Search, Sources**. A site may have refused, and JobPilot waits.
- A signed-in site is quiet for a day: it objected once, and JobPilot stops reading it for 24 hours. The search status on Jobs says so.
- What is known not to work: [status](status.md).
