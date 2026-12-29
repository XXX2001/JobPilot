# Decisions of 2026-12-29 — Claude as the form model

What changed after the first live applications with Claude as the only form model, and why. How it works: [language models](architecture/llm.md), [form driver](architecture/form-driver.md).

| Decision | Why |
|---|---|
| Every model call is recorded: purpose, seconds, tokens, list price | Nothing said what Claude was used for or how much. A fix of the cost needs a number before and after |
| The record holds numbers and labels only | A prompt holds the CV and the form. The record must be safe to read and to keep |
| Claude gets a short system prompt of JobPilot | The system prompt of the coding assistant is about 4,200 tokens, sent with every call, and no call uses it |
| A form step gives its fixed instructions as the system prompt | They are the same at every step, and Claude then needs no other system prompt |
| The prompt cache is off for Claude | Each call is one request with its own prompt. The allowed targets of a step are part of the answer schema, the schema is part of the tools, and the tools open the cached part: nothing was ever read back, and writing to the cache costs twice the price of plain input |
| The answer schema of a step keeps its allowed values | With the cache off, a fixed schema saves nothing, and the allowed values hold the answer to what the page offers |
| The effort of Claude is not lowered | Measured: about 120 reasoning tokens a step at the default, about 100 at `low`. The gain is below the noise |
| LinkedIn's apply button is found by its name, not by its class | The class `jobs-apply-button` is gone from the posting page. The name is what the owner reads |
| A form in a native `<dialog>` counts as a dialog | LinkedIn's form has no `role="dialog"` |
| The ready check goes back to the top of the page at once, never with a drawn scroll | A page with `scroll-behavior: smooth` draws a plain scroll over half a second. The check read the page while it moved, took it for a page that changed, and the form never ended |
| A written letter ends with the applicant's name | The first live letter ended on "Kind regards," |
| The sentence about a missing requirement says what the applicant has, with its true length | The first live letter began it with "I do not have 2 to 3 years of experience". It was true and it was the worst way to say it |
| A change of the form-model mode keeps the plain-HTTP permission of the saved address | Going to Claude and back lost it, and the local server was then refused. The permission is for an address, and the address had not changed |
| Posting pages are read in the signed-in JobPilot Chrome, at a pace of their own | Signed out, the site refused 2 of 4 posting pages in one night, and a job without its text cannot be judged. Reasons and limits: [job discovery](architecture/job-discovery.md) |
| The site's apply button is written into the trace | A stop at that button left an empty trace |
| The screen says when autopilot starts the next form | The start of a day is drawn up to 45 minutes after the hour the owner set, and nothing said so |

## Measurements

One form step, with a screenshot, on a prompt of the size of a real step. List price of Claude Sonnet, 2026-12-29.

| How Claude is called | Tokens read | List price | Seconds |
|---|---|---|---|
| As before: assistant's system prompt, cache on | 11,000 (all written to the cache, none read back) | 0.047 USD | 3.5 |
| Instructions as system prompt, fixed schema, cache on | 7,770 (1,560 read back) | 0.027 USD | 3.4 |
| Instructions as system prompt, cache off | 7,760 | 0.018 USD | 3.3 |

A real LinkedIn form of three pages after the change: 7 calls, 4,200 to 6,000 tokens read and 215 to 670 written per call, 2.5 to 6.3 s per call, 0.09 USD in all.

A real one-page form on an employer's site, from the adapted CV to "ready": 1 job analysis and 1 CV edit (about 10 s and 5,400 tokens read each), 9 form steps, 1 letter (4,976 tokens read), 65 s of work, about 0.19 USD.

## Known limits

The measurements are from one day and one form. The list price is not a bill: a Claude plan is not charged per call, and how a plan counts cached tokens is not established.
