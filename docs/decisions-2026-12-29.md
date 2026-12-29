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
| The site's apply button is written into the trace | A stop at that button left an empty trace |
| The screen says when autopilot starts the next form | The start of a day is drawn up to 45 minutes after the hour the owner set, and nothing said so |
| A share button passes only as the bare button or with a network or e-mail: "Share on LinkedIn", "Partager par e-mail", "Auf Xing teilen". "Share on:" at the start of a sentence is a heading, and the rest of the sentence is judged as usual | The first real one-page form was held by its share buttons. They post the job where the visitor says, and nothing of the applicant. A line that ends in ":" runs into the next one, so the heading stood in front of the job title |
| "Share with", "share by SMS", and any share sentence with another word stay held | "With" names who gets something, and a longer sentence can give data away. An allow list of whole buttons cannot be widened by a word |
| "Anything else you want to share", "les informations que vous souhaitez partager", "Informationen, die Sie teilen möchten" pass at the end of a sentence only, with "with us" at most | It is the applicant who chooses what to tell the reader of the form. "... to share with our partners" names another reader, and so does a sentence that goes on |
| A pay range passes when it is alone on its line: two amounts with a currency, at least 1,000 each, the lower first, the higher at most three times the lower, with the period and "gross" at most | The posting's pay stood beside an icon, without the word "salary". Below 1,000 it may be a price or an hourly rate; a wider range is no pay. One amount, or any word beside the range, says too little about what the money is for |
| The range is judged on the whole line, before the line is cut into sentences | "45.000 € - 55.000 €" is cut at its points, and no sentence of it is a range |
| A picture that only the style sheet draws is decoration when it stands before the first field, outside every form, dialog, fieldset and group, is nothing to press, names no field and is not placed out of the flow. A field must follow it | The banner of an employer's page held the form. The conditions of a form stand with the form or below it; a box in the head of the page that cannot be pressed is not where they are |
| `<img>`, `<canvas>`, `<svg>`, `<video>` and `role="img"` hold the form wherever they stand | The page itself says that these are content. A style sheet says decoration, and that is only believed in the head of the page |
| A box placed with `absolute`, `fixed` or `sticky` is not decoration, nor is "::after" of a box around the form | Where it stands in the document does not say where it is drawn: it may lie over the form or below it |
| No model reads a picture | Only what code reads on the page confirms a send |
| The country list of a phone widget passes when it stands alone with one phone field in a small box, JobPilot typed a stored number there, and the list shows the country of that number | The widget chose the country from the number that was typed. It adds nothing to the number. Every other value the site sets stays a hold |
| The country comes from the library `phonenumbers`, not from a table in the code | A table written by hand is wrong for countries that share a code, and goes out of date |
| A number stored without its country proves no country | "06 12 34 56 78" under a list set to Germany would be sent as a German number |
| The list must be called by the words of a phone or a country only, and its label may not hold a word of the list of conditions | "Country of the newsletter" beside a phone field is another question |
| The country of a phone widget counts as it was last seen | The widget shows "International" until the number is typed. A step that is gone cannot be read again at the end |
| A phone number beside a dialling code is right only under the code of its own country, and is typed there without the code | On a second real form the number of one country stood beside the code of another, and the field was read back as filled: the comparison ignored the "+". The number that would have been sent was wrong |
| Beside a code, the field may hold the number as it is dialled at home, with or without the "0" in front, or the whole number with its "+". Country code and number without the "+" is refused | A site may put the code in front of what the field holds. The library would guess that the code is in the field already; the site may not |
| The driver chooses the country in the page's own list, in code, and only the one entry that carries the code and the country. Then the page is read again | The model's click on the button of the widget is skipped, because an unknown control on a form is never clicked, and that rule stays. An open list offers the model only the entries on the screen and a search field for which it has no fact |
| When the country cannot be chosen, nothing is typed, and the owner reads the code on the page and the stored number | A wrong number must never be sent; a field left empty costs a click |
| The same question is asked after typing, in the ready check and before the review or the send | A widget may change its country after the number is in |

## Measurements

One form step, with a screenshot, on a prompt of the size of a real step. List price of Claude Sonnet, 2026-12-29.

| How Claude is called | Tokens read | List price | Seconds |
|---|---|---|---|
| As before: assistant's system prompt, cache on | 11,000 (all written to the cache, none read back) | 0.047 USD | 3.5 |
| Instructions as system prompt, fixed schema, cache on | 7,770 (1,560 read back) | 0.027 USD | 3.4 |
| Instructions as system prompt, cache off | 7,760 | 0.018 USD | 3.3 |

A real LinkedIn form of three pages after the change: 7 calls, 4,200 to 6,000 tokens read and 215 to 670 written per call, 2.5 to 6.3 s per call, 0.09 USD in all.

## Known limits

The measurements are from one day and one form. The list price is not a bill: a Claude plan is not charged per call, and how a plan counts cached tokens is not established.
