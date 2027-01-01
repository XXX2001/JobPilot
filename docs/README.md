# JobPilot documentation

**Audience:** everyone. This is the single entry to the documentation.

**Before you change anything, read [direction](direction.md)**: what the owner decided, what is open, and the fixed rules at the send.

## Choose one route

| You want to | Start here |
|---|---|
| Use the app | [user guide](user-guide.md), [monitor set-up](getting-started-monitor.md), [applying](applying.md), [deployment](deployment.md), [Docker](docker.md) |
| Set up one part of the app | [configuration](configuration.md), [model providers](llm-providers.md), [browser](browser.md), [custom templates](custom-templates.md), [monitor](monitor.md) |
| Follow a day from start to end | [a day from start to end](architecture/README.md#a-day-from-start-to-end) |
| Understand the system | [system overview](architecture/README.md), [architecture model](c4/README.md) |
| Change the code | [development](development.md), [code review](code-review.md), [documentation rules](CLAUDE.md) |
| Look up exact details | [reference](reference/README.md) |
| Know why it is so | decisions: [2026-11-14](decisions-2026-11-14.md), [2026-12-27](decisions-2026-12-27.md), [2026-12-28](decisions-2026-12-28.md), [2026-12-28, sites](decisions-2026-12-28-sites.md), [2026-12-29](decisions-2026-12-29.md), [2026-12-29, captcha](decisions-2026-12-29-captcha.md), [2026-12-30](decisions-2026-12-30.md), [2026-12-31](decisions-2026-12-31.md), [2026-12-31 to 2027-01-01](decisions-2027-01-01.md) |
| Know what works, what was seen live and what is open | [status](status.md) |
| See open problems and proposals | [work](work/README.md) |
| Read history | [archive](archive/README.md) |

## What to trust

When two sources differ, the one higher in this list wins.

1. The running code.
2. The [generated reference](reference/README.md#generated-pages).
3. The [architecture pages](architecture/README.md).
4. The guides.
5. The decision records, as the record of why.
6. The [archive](archive/README.md), as history only.

## Folder map

| Place | Holds |
|---|---|
| `docs/architecture/` | one page per module, current behaviour; start at [the overview](architecture/README.md) |
| `docs/c4/` | [the architecture model](c4/README.md): LikeC4 diagrams with the code line behind each arrow |
| `docs/reference/` | complete lists, produced from the code |
| `docs/work/` | open investigations, not shipped behaviour |
| `docs/archive/` | superseded pages |
| `docs/reviews/` | dated reviews of earlier revisions |
| `docs/superpowers/` | working plans and specifications |
| `docs/*.md` | guides, decision records and older overview pages |

Older pages that cover the same subjects as the architecture pages are still in `docs/`:
[API reference](api-reference.md), [data model](data-model.md),
[documents](documents.md), [Gmail](gmail.md), [matching](matching.md), [scraping](scraping.md),
[frontend](frontend.md), [file map](file-map.md) and [frontend file map](frontend-file-map.md).
The architecture pages come first.
