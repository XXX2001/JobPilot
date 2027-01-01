# Getting started with the discovery monitor

This guide takes you from a fresh clone to your first job notification on your phone.

The discovery monitor runs inside JobPilot. It polls unless the [automation level](applying.md#autopilot) is **Off**. It checks job sources on a short timer, scores every new posting against your skills, and tells your phone about the suitable ones. Polling and scoring use no AI model. Sorting the new jobs afterwards does (see [the shortlist](#the-shortlist-apply-maybe-skip)).

> **Monitor or Scan for Jobs?** **Scan for Jobs** queues searches of the job boards, which are sent a few per hour, and searches your own sites. The monitor polls by itself with plain web requests. Where JobPilot picks the jobs itself, no source is polled again while jobs found earlier still wait; a newly added source is still polled once. You can use both.

---

## What you need

- JobPilot installed and starting (see [Run it](../README.md#run-it)).
- A model, for the shortlist and so for phone alerts about jobs: a form model or a writing model. Without one, matches still show in the web app.
- A phone with the **ntfy** app (Android or iOS), for push notifications. Optional.

In the commands below, `data/` is the data folder in the project (the `JOBPILOT_DATA_DIR` setting). Run commands from the project folder.

---

## Step 1: set up ntfy on your phone

ntfy delivers a push to everyone subscribed to a *topic*. A topic is just a name. There is no password: **anyone who knows the topic name can read your notifications and send to it.** So pick a long, random name.

1. Make a random topic name, for example:

   ```bash
   python3 -c "import secrets; print('jobpilot-' + secrets.token_urlsafe(16))"
   ```

2. Install the ntfy app on your phone and subscribe to that topic (on the default server `ntfy.sh`, or on your own ntfy server).
3. Check that it works. Send a test from your computer:

   ```bash
   curl -d "test from JobPilot" https://ntfy.sh/<your-topic>
   ```

   The phone should show it within seconds.

Alerts about jobs name no job, employer or link. The text still goes through the ntfy server you chose; you can run your own.

---

## Step 2: turn the monitor on in `.env`

Add these lines to `.env` in the project folder:

```dotenv
MONITOR_ENABLED=true
NTFY_URL=https://ntfy.sh/<your-topic>
# Optional, the defaults are fine:
# MONITOR_TICK_SECONDS=30
# MONITOR_MAX_CONCURRENCY=8
```

| Setting | Default | What it does |
|---|---|---|
| `MONITOR_ENABLED` | `false` | Turns the monitor on. When off, nothing is polled. |
| `NTFY_URL` | empty | Your ntfy topic address. When empty, there are no phone notifications. New matches still show in the web app. |
| `MONITOR_TICK_SECONDS` | `30` | How often JobPilot looks for sources that are due. Each source also has its own interval (see Step 6). |
| `MONITOR_MAX_CONCURRENCY` | `8` | How many sources are polled at the same time. |

Leave `JOBPILOT_AUTO_SUBMIT_ENABLED` at `false` (the default). With it off and the automation level below **Send**, JobPilot never clicks the final *Submit* button for you.

**Restart JobPilot** after any change to `.env`. Settings are read only at startup.

To check: open **Settings → Search → Monitor** in the web app. It should say *Polling is on*.

---

## Step 3: tell JobPilot what you are looking for

1. Upload your CV in the onboarding wizard (`/onboarding`) or under **Documents → CV** (`/cv`).
2. In **Settings → Search**, fill in:
   - **Keywords to include**: the job titles or fields you want (for example "data engineer").
   - **Locations**: cities or countries (for example "Paris" or "France"). The watchlist import in Step 6 needs at least one.
   - **Match confidence threshold**: the lowest score that counts as a match. The default is 30.
   - Optionally, excluded keywords and excluded companies.
3. Save. Saving rescores the jobs JobPilot already has.

How the score works, in short: JobPilot reads the skills a posting asks for, using a built-in list of skills (no AI model), and checks how many of them you have. A skill the posting calls *required* counts more than a *nice to have*. A title that matches your keywords counts more. The full rules are in [Matching & fit scoring](matching.md).

---

## Step 4: sign in to Google in the JobPilot Chrome (optional)

Polling needs no sign-in. The JobPilot Chrome is used to fill applications; it has its own profile in `data/jobpilot-chrome` and is never your everyday Chrome profile. Sign in to Google there for job-site Google sign-in and verification mail:

1. Open **Settings → Search → Sites** and find the card **Sign-ins and password for employer sites**.
2. Click **Open the JobPilot browser** and sign in by hand.
3. Click **Check logins**.

Keep **Chrome Sync off**. See [The JobPilot Chrome](browser.md).

LinkedIn is not opened with your sign-in unless you switch it on (see [How LinkedIn is handled](#how-linkedin-is-handled)).

---

## Step 5: list your skills (recommended)

By default JobPilot reads your skills from your CV. A skill file is more reliable. When the file lists at least one skill, it replaces the skills read from the CV.

1. Copy the example:

   ```bash
   cp scripts/defaults/my_skills.example.txt data/my_skills.txt
   ```

2. Edit `data/my_skills.txt`. One skill per line, with other spellings after `|`:

   ```text
   python | python3
   ros 2 | ros2
   docker
   !Go | golang
   ```

   - Lines starting with `#` are comments.
   - `!` in front of a name makes it case-sensitive. Use it for names that are also ordinary words (`!Go`, `!C`).
   - A skill the built-in list does not know is fine. It is added.

3. New jobs use the file from the next poll. Jobs already found are rescored at the next restart.

You can also read and replace the file through the app's API (`GET` / `PUT /api/settings/skills`). A `PUT` checks the file, saves it and rescores right away. An empty file removes it and JobPilot goes back to reading the CV.

```bash
python3 -c "import json,sys; print(json.dumps({'my_skills': open('data/my_skills.txt').read()}))" \
  | curl -X PUT http://127.0.0.1:8000/api/settings/skills \
      -H "X-JobPilot-Session: $(cat data/.session_secret)" \
      -H "Content-Type: application/json" -d @-
```

Advanced: `data/skills.txt`, if present, replaces the whole built-in skill list. Most people do not need it.

---

## Step 6: add sources

A *source* is one thing the monitor polls: one company's job board, or one saved search on LinkedIn or Indeed.

| Source type (`adapter`) | What it polls | Default interval | Full description? |
|---|---|---|---|
| `greenhouse` | One company board on Greenhouse | 1 min | yes |
| `ashby` | One company board on Ashby | 1 min | yes |
| `smartrecruiters` | One company board on SmartRecruiters | 1 min | no, title only |
| `indeed` | One Indeed search | 7 min | yes |
| `lever` | One company board on Lever | 1 min | yes |
| `linkedin_guest` | One LinkedIn search, logged out | 5 min | no, title only (see below) |

All polling is logged out: no account and no cookies are sent.

### Company boards: import a watchlist

`scripts/import_watchlist.py` adds many company boards at once from a CSV file. For each board in the file, it fetches the board once and keeps it only if at least one job is in your **Locations** (Step 3), and, with `--title-regex`, if that job's title also matches.

```bash
uv run python scripts/import_watchlist.py --ats greenhouse --csv my_greenhouse.csv
uv run python scripts/import_watchlist.py --ats ashby --csv my_ashby.csv --title-regex 'engineer|developer'
uv run python scripts/import_watchlist.py --ats smartrecruiters --csv my_smartrecruiters.csv --limit 20
uv run python scripts/import_watchlist.py --ats lever --csv my_lever.csv
```

- For a CSV of company boards, `--ats` is `greenhouse`, `ashby`, `smartrecruiters` or `lever`.
- `--limit N` reads only the first N rows.
- It makes one request per second, and prints `keep <name>` or `skip <name>` for each board.
- You can run it again safely. Boards already added are skipped.
- On a machine where a `PYTHONPATH` from another tool (ROS, for example) breaks `uv run`, put `env -u PYTHONPATH` in front of the command.

The CSV needs a header line and a `sample_url` column. Other columns are ignored. `sample_url` is the address of any job on the company's hosted board. JobPilot reads the board name from it:

```text
company,sample_url
Example Corp,https://job-boards.greenhouse.io/examplecorp/jobs/1234567
```

Only boards hosted on `greenhouse.io`, `ashbyhq.com`, `smartrecruiters.com`, `jobs.lever.co` or `jobs.eu.lever.co` work. A company whose jobs live on its own site is skipped. An EU Lever board is named `lever:eu:<name>`.

Ready-made watchlist CSVs exist in the developer's working copy under `docs/superpowers/proofs/ats/watchlist/`, but that folder is not in the repository. On a fresh clone, make your own CSV.

### A single company board

You can add one board without a CSV. This skips the location check:

```bash
curl -X POST http://127.0.0.1:8000/api/monitor/sources \
  -H "X-JobPilot-Session: $(cat data/.session_secret)" \
  -H "Content-Type: application/json" \
  -d '{"adapter": "greenhouse", "name": "greenhouse:examplecorp", "config": {"slug": "examplecorp"}}'
```

For Lever, add `"region": "eu"` to `config` for a board on `jobs.eu.lever.co`.

### LinkedIn and Indeed searches

These are added with the same command. The body has:

- `adapter`: `linkedin_guest` or `indeed`.
- `name`: any name you like. It must be unique.
- `config`: the search (see below).
- `interval_s` (optional): seconds between polls. Leave it out to use the default.

LinkedIn search:

```bash
curl -X POST http://127.0.0.1:8000/api/monitor/sources \
  -H "X-JobPilot-Session: $(cat data/.session_secret)" \
  -H "Content-Type: application/json" \
  -d '{"adapter": "linkedin_guest", "name": "linkedin:data:Paris",
       "config": {"keywords": "data engineer", "location": "Paris, France"}}'
```

Indeed search:

```bash
curl -X POST http://127.0.0.1:8000/api/monitor/sources \
  -H "X-JobPilot-Session: $(cat data/.session_secret)" \
  -H "Content-Type: application/json" \
  -d '{"adapter": "indeed", "name": "indeed:data:Paris",
       "config": {"what": "data engineer", "where": "Paris", "country": "FR", "radius_km": 30}}'
```

For Indeed, `what` and `where` are required. `country` is a two-letter country code (default `FR`), and `radius_km` defaults to 30.

The answer is the new source. `409` means the name is taken. `422` means the adapter name is wrong.

Keep the number of LinkedIn searches small (one or two), and do not set a shorter interval than the default. Each LinkedIn poll can make up to five requests.

---

## Step 7: wait for the first notification

Open **Settings → Search → Monitor**. You see every source, its interval, its last and next poll, how many jobs it has seen, and its health. The pause/resume button stops or restarts one source.

**The first poll of a source sends nothing.** It stores and scores everything already on the board or in the search. From the second poll on, new jobs can be announced.

New matches appear in the "What's new" section of the Today page and in the queue. A suitable one also reaches your phone, if `NTFY_URL` is set.

Each job is matched once. A job you have already seen, or one reposted with the same title, city and description, is not new.

---

## The shortlist: apply, maybe, skip

Give your criteria in **Settings → You → Criteria**. Every 2 minutes JobPilot sorts up to 5 new matches, newest posting first, also those from a first poll. For SmartRecruiters, Greenhouse, Ashby and Lever it first reads the full public posting. Each job gets **apply**, **maybe** or **skip**, with a reason. A job known only by its title is marked as title only. The shortlist does not judge it. For the cards of a job board's own search, the [title gate](architecture/matching-and-shortlist.md#the-title-gate) does judge the title: it keeps the ones worth opening, and takes the others out of the queue.

**What goes to a model:** the posting, your criteria, your search keywords and the text of your CV, with contact details removed as far as they can be recognised. It goes to the form model you confirmed in **Settings → Automation → Form model**, or to your writing model while that is off.

To fill forms for the jobs you choose, use **Prepare** on the Jobs page ([Prepare queue](applying.md#prepare-queue)).

---

## What a notification says

Title `New match`, text `A new job looks suitable. Open JobPilot to read it.` It is sent only for a job marked **apply** that passed your filters and was matched less than 24 hours ago. If no model has answered for an hour, one message says that new matches are waiting.

A notification titled **Source disabled** means a source was refused with an authorisation error (for example, Indeed's app key stopped working). It names no source; the log does. That source is not retried until you resume it.

---

## How LinkedIn is handled

The LinkedIn search is polled **logged out** and returns job titles only. Such a job cannot be judged, so it sends no phone alert.

Reading the full job page with your own account is **off by default**. To switch it on, add both lines to `.env`, restart, and sign in to LinkedIn in the JobPilot Chrome:

```dotenv
SIGNED_IN_SITES=linkedin
LINKEDIN_READER_ENABLED=true
```

LinkedIn prohibits automation and may restrict your account. When it is on, JobPilot opens the page of a matched job in a new tab, reads the description and whether the job is closed, and rescores it. It reads at most 5 pages per poll and 80 per day (a restart resets the count), 6 to 18 seconds apart. Nothing is read on a source's first poll. If the Chrome is closed or LinkedIn shows a login or security check, reading stops for that poll. After LinkedIn objects to a form or to a signed-in read of the search plan, no page is read for 24 hours.

---

## Troubleshooting

**Settings → Search → Monitor says polling is off.** Set `MONITOR_ENABLED=true` in `.env` and restart JobPilot.

**A source shows "failed" in its health column.** JobPilot waits longer after each failure (up to 6 hours) and tries again by itself. `blocked: HTTP 429` or `HTTP 403` means the site is refusing requests for now; it usually recovers. `HTTP 404` on a company board usually means a wrong board name. Click resume to try again at once.

**A source is paused and I did not pause it.** It was disabled after an authorisation error (you also got a "Source disabled" notification). Fix the cause, then click resume.

**LinkedIn matches are always "title only".** This is normal while reading is off. If you switched it on:
- Check the JobPilot Chrome is running and signed in (**Check logins**).
- If LinkedIn asks you to log in again or to pass a check, do it by hand in that window. `data/logs/jobpilot.log` shows "LinkedIn asks for a login or a check".
- The limits above may have been reached.

**The JobPilot browser does not open.** Google Chrome must be installed (`google-chrome` on the PATH). If another Chrome is already using `data/jobpilot-chrome` without remote control, close it first. Chrome's own log is in `data/jobpilot-chrome.chrome.log`.

**No matches at all.**
- Wait for the second poll: the first one is silent.
- Look at the queue. Matches without a phone alert are there.
- Check that a model is set up, and that the shortlist marked a job **apply**.
- Lower the **Match confidence threshold**. Above 50, title-only jobs can never match.
- Check **Locations** and excluded keywords: a job outside your locations scores 0.
- Check your keywords and `data/my_skills.txt`. A job that names none of your skills scores 0.
- Check `NTFY_URL`, and that the test push in Step 1 worked.

**`curl` answers `Session required; reload the app`.** The `X-JobPilot-Session` header is missing or wrong. It must hold the content of `data/.session_secret`.

**Will running the tests send notifications?** No. The test suite always turns the monitor off and clears `NTFY_URL`, whatever your `.env` says, and it uses a temporary data folder. Your real database and your phone are not touched. (If `uv run pytest` fails at import on a machine with a `PYTHONPATH` from another tool, run `env -u PYTHONPATH uv run pytest`.)

---

## Risks and limits

- **Site terms.** LinkedIn's User Agreement prohibits automated access to its site, including scraping. Indeed and other sites have similar terms. Polling is logged out, but that does not remove every risk. **If you switch on LinkedIn reading and LinkedIn restricts or closes your account, that risk is yours.**
- **The LinkedIn guest search is not an official API.** It can change or stop working at any time. JobPilot then backs off, and the source shows failures.
- **The JobPilot Chrome can be controlled by any program on your computer** while it runs, through its local remote-control port. Use it for job sites and the Google (Gmail) account used for applications, keep Chrome Sync off, and leave unrelated personal browsing and banking in your everyday browser. See [The JobPilot Chrome](browser.md).
- **ntfy topics are public by name.** Anyone who knows yours can read your notifications and send to your phone.
- **Scores and verdicts are filters, not judgements.** The score comes from a skill list; the verdict comes from a model and can be wrong. Skipped jobs can be checked. Title-only scores are rough.

---

## Not covered here, or not built yet

- **Applying**: see [applying](applying.md) and the [user guide](user-guide.md).
- **Welcome to the Jungle** as a monitor source (the paced board search covers it).
- **Teamtailor and Personio** company boards.
- **Automatic sending** is off by default (`JOBPILOT_AUTO_SUBMIT_ENABLED=false`, and no **Send** level in Settings → Automation).
