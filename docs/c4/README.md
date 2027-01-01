# Architecture model (LikeC4)

**Audience:** anyone who wants to see how the parts of JobPilot fit, or who changes the architecture.

The model is a map of the code as [LikeC4](https://likec4.dev) text files in `model/`. It describes the code
and its defaults, not one installation. The [architecture pages](../architecture/README.md) say how each module
behaves; when they differ, the code wins.

The arrows are checked against the code of version 1.0.0 (2027-01-02).

## Open it

Needs Node 22.24 or newer, and Python 3 for the evidence check. Run in `docs/c4/`:

| Command | Result |
|---|---|
| `npm ci` | installs the pinned LikeC4 |
| `npm start` | the interactive model in a browser, with live reload. Click a box for its links and code |
| `npm run export` | one picture per view in `export/png/` and the whole model as one page in `export/site/` (ignored by git). The pictures need a Playwright browser: `npx playwright install chromium` |

The file and line of each step show as notes in the interactive model, not in the pictures.

## Which view answers which question

| Question | View |
|---|---|
| What does JobPilot talk to? | `index` (1. Context) |
| What runs, and what is stored? | `containers` (2) |
| Which areas does the backend have? | `backend` (3) |
| How does search and judging work? | `discovery` (4a), `discoveryLive` (4a-live, the paced board search) |
| What is autopilot, and what starts a form? | `applying` (4b) |
| What is inside the form driver? | `harness` (4c) |
| What can stop a job or an application? | `gates` (5) |
| Which model is asked where? | `models` (6) |
| What happens in a day, from search to send? | `jobToSent` (8a) |
| What happens in one step of a form? | `oneStep` (8b) |
| What is checked before a form is sent? | `formToSend` (8c) |
| What happens at a CAPTCHA? | `captchaTry` (8d) |
| Where does it run? | `deployment` (9) |

[EVIDENCE.md](EVIDENCE.md) lists the file and line behind each arrow.

## Keep it true

A change of the architecture updates the model in the same pull request. Then run:

```sh
npm run validate && npm run evidence
```

`evidence` reads every quoted line again, reports OK, MOVED or BROKEN, and writes `EVIDENCE.md`. It fails on
BROKEN or missing evidence, not on MOVED. Set the new line number in `model/relationships.c4` for a moved line.
`JP_REPO=/path` checks against another checkout.

What the check does not prove:

- that an arrow or a description still means the same, or that the code has nothing new;
- the notes of the dynamic views (`model/views.c4`), which name files and no lines, and the counts in
  descriptions: they were read by hand.

CI validates the model when a file under `docs/c4/` changes. It does not run the evidence check.
