# Documentation maintenance rules

**Audience:** anyone, person or agent, who changes code or documentation in this repository.

**Read [direction.md](direction.md) first.** It holds the decisions of the owner, the open questions and the
fixed rules at the send. Do not record anything else as a decision of the owner.

## Who owns what

| Place | Holds | Rule |
|---|---|---|
| `docs/README.md` | the single portal | every current page is reachable from it |
| `docs/architecture/` | one page per module, current behaviour | change the page in the same change as the code |
| `docs/c4/` | [the architecture model](c4/README.md) | a change of the architecture updates the model in the same pull request |
| `docs/reference/` | [what is in reference](reference/README.md) | complete lists, no explanations |
| `docs/reference/generated/` | tables produced by `tools/gen_reference.py` | never edit by hand |
| `docs/direction.md` | the owner's decisions, and what is open | add a decision only when the owner made it |
| `docs/decisions-*.md` | why the code is as it is, dated | history goes here, not in module pages |
| `docs/archive/` | superseded pages | history; do not update, do not cite as current behaviour |

## One owner per subject

Each subject has one page that owns it. Other pages link to that page. They do not copy its tables
or repeat its rules. Lists that the code can produce (routes, settings, tables and columns, files,
screens) are not written by hand: link to the generated page.

A page that no longer describes the code is corrected, or moved to `docs/archive/` with its links
updated.

## Writing

- Plain English, short sentences, present tense. No praise.
- Describe what the code does now. Write "not established" rather than guess.
- The repository is public: no private address, host name, person or employer name, and no
  personal data.

## Anchors

A statement about code is pinned with an anchor in backticks: a path from the repository root,
`#`, then a symbol or a token.

```text
`backend/config.py#Settings`          Python: top-level function, class or assignment
`backend/config.py#Settings.is_configured`   Python: a member of a top-level class
`frontend/src/lib/api.ts#apiFetch`    other files: a literal string in the file, without spaces
`backend/config.py`                   a bare path, which must exist
```

A backticked string counts as a bare path when it contains a slash and ends in a known file
extension, or names an existing directory. Placeholders with `*`, `<>` or `{}`, strings that start
with `/`, and paths under `data/` and `bin/` are not checked. Text in fenced code blocks is not
checked.

Point anchors at symbols, not line numbers. Local Markdown links, with their `#heading` part, are
checked too.

## Commands

Run from the repository root.

| When | Command |
|---|---|
| before changing a file: which pages cite it | `python tools/check_docs.py --changed <path>` |
| after changing routes, settings, models, migrations, Python files or screens | `python tools/gen_reference.py` |
| after any change to code or documentation | `python tools/check_docs.py` |
| the same two checks as the test run does them | `uv run pytest tests/test_docs.py` |

The checks prove that what a page points at exists. They do not prove that the page is true: after
a change in behaviour, read the citing pages and correct them.
