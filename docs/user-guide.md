# JobPilot User Guide

This is a practical, end-to-end walkthrough of JobPilot: what you click, where, and what each action does. It follows the order you would naturally use the app, from first launch to tracking applications.

If you have not installed JobPilot yet, start with the [README quickstart](../README.md#run-it). For how the system works under the hood, see the [architecture reference](architecture/README.md); for the secrets JobPilot stores and how they are protected, see [Credentials & encryption](architecture/security.md#the-encryption-key).

---

## 1. First-run onboarding (`/onboarding`)

The first time you open JobPilot at **http://localhost:8000**, the dashboard checks your setup status. If anything essential is missing, it redirects you to the onboarding wizard at **`/onboarding`** (once per session — you can choose to do it later). You can also reach it directly at any time.

The wizard has four steps, and it resumes on the first one that still needs attention:

1. **You** — Your details, the writing model, the sign-ins in the JobPilot Chrome (Google; LinkedIn only if you switched it on) and the shared job-site password.
2. **CV Template** — Upload your base LaTeX CV (a `.tex` file). Every tailored CV is derived from it. See [Custom CV templates](custom-templates.md).
3. **Keywords** — The search keywords that describe the roles you want.
4. **First Batch** — Pick a job source and launch your first discovery batch.

The setup wizard also asks for your shortlist criteria and the form model. You can set both at any time in Settings.

---

## 2. Configure profile, keywords, and sources (Settings)

The menu has five screens: **Today**, **Jobs**, **Applications** (tracker, inbox and statistics), **Documents** (CV and letters) and **Settings**. Today starts with the loop: how many jobs joined your list today, what was sent out of your limit, what waits for you and why, and how far JobPilot goes by itself.

The **Settings** page has four groups. Links under the group names jump to a section. Each section loads and saves by itself, and your unsaved edits stay while you switch groups.

**You**

- **Profile** — Your name, email, phone, and location (these get injected into application forms), plus the **Base CV Path** and base letter path. This is also where the **template compile-test** button lives (see [section 6](#6-cv-and-letters-editors)).
- **Criteria** — Contract types, level, technician jobs, regions and lowest salary. The shortlist sorts new jobs with these. An empty criterion never causes a skip.
- **Answers** — The answers JobPilot may reuse in forms, and common questions to fill in once. Consent and sensitive answers are never stored. For the exact names that answer the usual questions, see [the persona](applying.md#the-persona-answers-to-usual-questions).

**Search**

- **Preferences** — Keywords (include / exclude), locations, countries, salary minimum, the per-day application limit, and the minimum match score below which jobs are discarded.
- **Sites** — Toggle the built-in job boards (used by the search, without your account), see the job-site accounts, and see whether JobPilot may use LinkedIn or Indeed with your sign-in.
- **Sources** — Manage discovery sources, including adding your own custom "lab" URLs (company or research-lab pages) to scrape.
- **Monitor** — The sources that are polled for new postings, and their state.

**Automation**

- **Level** — How far JobPilot goes by itself (see [Autopilot](#autopilot)).
- **Form model** — Who fills forms: off (default), automatic, local only or Claude only. The screen says what is sent before you confirm.
- **Phone page** — A link that opens a waiting form on your phone (see [the phone page](browser.md#switch-it-on)).

**System**

- **Integrations** — Connect or disconnect Gmail (see [section 9](#9-gmail-integration)).
- **Status** — The state of the app, its keys and its tools.

Spend a moment in **Preferences** and **Sources**: keywords and enabled sources are what every batch run depends on.

---

## 3. Running a batch and the dry-run preview

Batches run only when you trigger them. The separate [monitor](getting-started-monitor.md), off by default, looks for new postings by itself. From the **Jobs** page you have two buttons:

- **Preview today's matches** (dry run) — Runs the scrape + match/rank steps **inline** and shows you what today's batch *would* surface, **without writing anything to the database and without making the CV-tailoring AI calls**. Use this to sanity-check your keywords and sources before committing. The preview lists each candidate match with its title, company, location, and score. Dismiss it when you're done.
- **Refresh / Scan for jobs** — Triggers the real batch in the background and returns immediately. The pipeline scrapes your enabled sources, deduplicates, scores against your search settings, stores the survivors, and pre-generates tailored CVs for the top matches. Progress is pushed live to the UI over a WebSocket, and the queue reloads when it finishes.

If a batch is already running, a second trigger is rejected (you'll see a "search already in progress" message) — wait for the current run to finish.

---

## 4. Reviewing the queue and applying

The **Jobs** page lists your matches.

### The shortlist and Prepare

Each job shows the shortlist verdict (apply, maybe or skip) with the reason and a quote from the posting. Skipped jobs stay in the list until your own labels show that skips hide nothing you want; closed and rejected jobs are behind **Show closed and refused jobs**. Tick the jobs you want and press **Prepare**; a LinkedIn job first asks you for the employer's application link. **Waiting for you** lists the filled forms, the open questions, the sign-ins and the CAPTCHAs. After you send a form in its tab, return to JobPilot: it reads the tab once, and otherwise asks you **Sent** or **Not sent**.

JobPilot fills one form at a time, keeps at most 3 filled tabs waiting, pauses between forms and stops at your daily limit. Prepare needs a form model or `DECISION_MODEL_URL` ([details](applying.md#prepare-queue)).

### Apply modes

- **Assisted** — JobPilot fills the form and leaves the tab open. You check it and send it.
- **Manual** — JobPilot opens the application link. You do everything.
- **Auto** — Off by default, and hidden until you set `JOBPILOT_AUTO_SUBMIT_ENABLED=true` or switch on Autopilot. JobPilot fills the form, asks for your approval, then sends it.

### Autopilot

One setting, **Settings → Automation**, says how far JobPilot goes by itself. **Off**: nothing starts by itself. **Find**: it searches the job sites every day. **Prepare**: it also picks the best jobs and fills their forms, and you press Send. **Send**: it also sends the ready forms without showing them to you, within your daily limit and active hours. At that level, the switches under **Advanced** let it accept required terms, pick jobs from "Apply first", send texts it wrote, and send on LinkedIn, Indeed and Welcome to the Jungle with the profile you keep there. It holds a form as soon as the page mentions money, marketing, sharing or an agreement, so expect some harmless forms to wait for you. A form with anything left to you still waits in **Waiting for you**. **Pause** on the Jobs page stops it before the next send. The tracker shows what it filled and accepted. See [autopilot](applying.md#autopilot).

With a form model, consent boxes, signatures, sensitive questions, CAPTCHAs and questions without a stored answer are yours. Two exceptions: the required terms of an employer account that JobPilot creates are ticked and listed for you, and at the level **Send** JobPilot tries a reCAPTCHA once when it is the last thing missing. See [what is left to you](applying.md#what-is-always-left-to-you).

JobPilot does not open LinkedIn, Indeed or Welcome to the Jungle with your sign-in unless you switch the site on in **Settings, Search, Sites** or with `./jobpilot start --sites`. LinkedIn and Indeed prohibit automation and may restrict or close your account. While a site is off, paste the employer's own application link.

### The review modal (Auto only)

When a form is ready, JobPilot opens a **review modal** showing what it filled. **Edit** any mis-filled field there; your edits travel with your approval, and the dialog stays open until JobPilot confirms it received the decision. **Confirm** to send, or **Cancel** to abort.

You can also **skip** a match you're not interested in, which removes it from the active queue.

---

## 5. The job detail page and "Why this score"

Click into any match to open its **job detail** page (`/jobs/[id]`). Here you can:

- Read the full listing (title, company, location, salary, description).
- Start an apply mode (Auto only when you enabled it).
- View the CV diff — exactly which lines the AI changed in your tailored CV.

### "Why this score"

The detail page includes a **"Why this score"** panel that explains the relevance score in plain terms. It combines the per-keyword hit breakdown (which of your keywords matched, and where) with a comparison against your configured salary expectations, so you can see *why* a job ranked where it did rather than just trusting a number.

---

## 6. CV and Letters editors

- **CV editor (`/cv`)** — Browse your tailored CV history, preview the generated PDFs, and inspect the diff between your base template and each tailored version. You can **regenerate** a tailored CV for a match if you want a fresh pass.
- **Letters view (`/letters`)** — The cover-letter counterpart of the CV editor. View the tailored letter PDFs and **regenerate** the customized paragraph when you want a different take.

### Template compile-test (Settings → You → Profile)

Before relying on your template in a batch, use the **compile-test** button on **Settings → You → Profile**. It compiles your current base CV template with Tectonic and reports success or the compilation error — a quick way to catch a broken `.tex` template before it blocks an application. For template requirements, see [Custom CV templates](custom-templates.md).

---

## 7. The application tracker

The **Tracker** (`/tracker`, under **Applications**) is your record of everything you've applied to. A filled form waits as prepared until you say **Sent** or **Not sent** (**Mark submitted** in the tracker). Each application then moves through statuses — applied, interview, offer, rejected, and so on — and you can update an application's status and add notes or events as your job hunt progresses. This is where you keep the human side of the pipeline organized.

---

## 8. Daily limit and source health

- JobPilot enforces a **daily application cap** (configurable in Settings → Search). Sent and possibly sent applications count. A filled form that waits for you does not. The day starts at UTC midnight.
- The dashboard and queue surface **source health**, so you can tell at a glance whether a given board is returning results.

---

## 9. Gmail integration

Gmail is **optional** and disabled until you configure it. To use it, set the Gmail OAuth values in `.env` (see the Gmail section of `.env.example`), then connect from **Settings → System → Integrations**:

1. Click **Connect** to start the OAuth flow. JobPilot requests read-only mailbox access.
2. Once connected, JobPilot can sync recent mail and surface application-related correspondence, which you can review and link to specific applications (the **Inbox** view, `/inbox`).
3. Click **Disconnect** at any time to revoke the connection from JobPilot's side.

With `NTFY_URL` set, a mail that looks like an interview invitation or an offer about one of your applications sends the alert "An employer answered. Open your mail."

Your Gmail OAuth tokens are encrypted at rest with the same key that protects your site credentials. See [Credentials & encryption](architecture/security.md#the-encryption-key) for what that key protects, what happens if you lose it, and how to back it up.

---

## 10. Phone alerts and the background service

Set `NTFY_URL` in `.env` to get alerts on your phone: a suitable new job, a form that needs you, a daily summary of waiting forms and an employer's answer. Alerts about jobs, forms and mail name no job or employer. A "Source disabled" alert names the source.

On Linux, `./jobpilot install-service` keeps JobPilot running with your session and checks every 15 minutes that it works. `./jobpilot uninstall-service` removes it. See [Service](configuration.md#service).

---

## Where to go next

- **[Architecture](architecture/README.md)** — how discovery, scoring, tailoring, and applying work, one page per module.
- **[Custom CV templates](custom-templates.md)** — bring your own LaTeX template.
- **[Contributing](../CONTRIBUTING.md)** — if you want to develop JobPilot.
