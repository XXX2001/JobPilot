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
| A form that asks for the cover letter as a file gets a letter that JobPilot writes | A real form with two required files, CV and letter, stopped at the letter. A letter document needs a letter template, and an owner who uploaded only a CV has none |
| The letter file is written by the writer of the text fields | One set of rules for every text that goes to an employer: only the CV and the profile, the language, the voice, the gap. One purpose in the usage record |
| A letter file may hold 2,400 characters; the writer is asked for 2,000 | The 1,000 characters of a typed text are for typing. One page holds about 3,200 characters at 11 points under the letterhead, so 2,400 leaves a quarter of the page for short lines |
| A letter that is too long or cut off gives no file; it is never shortened | A typed answer can end on an earlier sentence. A letter cut there has no closing, and the name would stand under a sentence of the body |
| The letter is typeset with a template of JobPilot, not of the owner | It must work for an owner who has no letter template, and its source must hold nothing that JobPilot did not write or escape |
| Every value in the letter's source is escaped character by character | Tectonic reads and writes any file that a command names, with or without `--untrusted`. Only a source without commands from the text is safe |
| A character that the font lacks stops the compile | The other choice is a letter with holes that nobody sees before the employer |
| The letter file counts as a written text | The owner reads the text in the report, and autopilot sends it only with "Send texts the form model wrote". The sentence of that option now names the letter file |
| A written letter goes only to a field that asks for a letter alone and takes a PDF: a known phrase, and beside it only words that say nothing | A letter in a field for a diploma, a resignation letter or a "cover page" is worse than an empty field. A list of words to refuse missed these; with a list of words to accept, an unknown word leaves the field to the owner. The rule for a letter that the owner gave is unchanged |
| An optional letter file stays empty | Many forms have an optional letter upload. Writing there would hold each of them for the owner, or send a letter nobody asked for, and cost a model call. The prompt lets the model pass by an optional text field, so that the driver writes optional letters today is not established |
| One try per form | A second call costs a model call and gives the owner two different letters to read |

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
