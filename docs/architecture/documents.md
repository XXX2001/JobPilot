# Documents

**Audience:** anyone who changes CV or cover-letter generation, the edit rules, or the choice of the file that is uploaded to an employer.

This page says how a base LaTeX file becomes a PDF for one job, and which checks an edit and a file pass. Read it before you change `backend/latex/` or the document routes.

## What it is

The module copies the owner's base LaTeX CV or letter, asks the writing model for a few text edits, filters those edits, and compiles the result with Tectonic (a LaTeX compiler). It stores each result as a new version of a `TailoredDocument`. It also turns a PDF or Word CV into the LaTeX template at upload. It does not check that a model's new text is true, and it never writes to the base file during tailoring.

## What lives where

| File | What it holds | Rule it must keep |
|---|---|---|
| `backend/latex/pipeline.py` | `CVPipeline`, `LetterPipeline` | Work on a copy. A model failure leaves the base text |
| `backend/latex/applicator.py` | `CVApplicator`: applies CV edits | Replace only visible source text, at most three edits |
| `backend/latex/escaping.py` | Escaping and the structure check of one edit | A change that breaks the LaTeX structure is refused |
| `backend/latex/parser.py`, `backend/latex/injector.py` | Comment markers, used by the letter | A missing paragraph leaves the text as it is |
| `backend/latex/compiler.py` | `LaTeXCompiler`, the Tectonic subprocess | Time-limited; a failure raises |
| `backend/latex/artifacts.py` | Path resolution, hashes, selection checks | The selected document is the uploaded document |
| `backend/latex/regeneration.py` | Durable CV regeneration | A new row appears only with a valid PDF |
| `backend/latex/support_files.py` | Copy of class, style, image and font files | Top level of the template folder only |
| `backend/latex/cv_import.py` | PDF or DOCX to LaTeX | The result must compile |
| `backend/api/documents.py` | Document routes | Every letter or CV version is kept |

## How it works

### Tailoring in a batch

1. The batch finds the base CV: the profile path, else the first template by name (`backend/latex/artifacts.py#resolve_base_source`, called from `backend/scheduler/batch_runner.py#_resolve_cv_path`).
2. With tailoring off, or when the fit assessment says no change, `backend/latex/pipeline.py#CVPipeline.generate_base_cv` compiles the unchanged CV.
3. Otherwise `backend/latex/pipeline.py#CVPipeline.generate_tailored_cv` copies the CV and its support files.
4. With a fit assessment, `backend/llm/cv_modifier.py#CVModifier.modify_from_assessment` asks for edits. Without one, `backend/llm/job_analyzer.py#JobAnalyzer.analyze` builds a job context first, then `backend/llm/cv_modifier.py#CVModifier.modify` asks for edits. The job context is cached per job for one hour, at most 100 jobs.
5. `backend/latex/applicator.py#CVApplicator.apply` filters and applies the edits.
6. `backend/latex/compiler.py#LaTeXCompiler.compile` makes the PDF. The batch stores a row with the PDF hash and the diff (`backend/scheduler/batch_runner.py#BatchRunner._store_tailored_doc`).

```mermaid
flowchart TD
  A[base CV] --> B{tailoring wanted}
  B -- no --> E[compile]
  B -- yes --> C[model proposes edits]
  C -- model error --> E
  E -- edited CV does not compile --> B2[compile the base CV]
  C --> D[edit checks]
  D --> E
  E -- error --> F[no document]
  E --> G[TailoredDocument row]
```

### The safety gate on a CV edit

The gate is code. The prompt rules are only instructions to the model.

1. Only edits with confidence 0.7 or more count (`backend/llm/validators.py#CVReplacement.is_applicable`).
2. At most three edits, highest confidence first (`backend/llm/validators.py#CVModifierOutput.top_three`, `backend/latex/applicator.py#CVApplicator`).
3. The original text must be found outside comments and before the end of the document. The body is searched first, then the preamble. An exact match wins over a match that ignores whitespace differences (`backend/latex/applicator.py#_locate`).
4. Text under an Experience, Education, Formation or Certifications heading, or between the `JOBPILOT:EXPERIENCE` markers, is never matched (`backend/latex/applicator.py#_protected`). A heading that mixes one of these with another word, such as Skills and Experience, is protected too.
5. `backend/latex/escaping.py#fit_latex_edit` escapes new punctuation. It refuses an edit that adds a command the original text does not have, changes environments or comments, changes structural control symbols, or unbalances braces or table cells.

A refused edit is skipped and logged. The others still apply. The answer schema accepts only the section labels Profile, Skills and Additional Information (`backend/llm/validators.py#CVReplacement`). The gate does not check that the matched text is in the labelled section, and it checks no facts.

When the edited CV does not compile, the pipeline compiles the unchanged CV instead (`backend/latex/pipeline.py#CVPipeline.generate_tailored_cv`).

### The cover letter

`backend/latex/pipeline.py#LetterPipeline.generate_tailored_letter` copies the letter template and reads the paragraph between the `LETTER:PARA` comment markers (`backend/latex/parser.py#LaTeXParser.extract_sections`). `backend/llm/cv_editor.py#CVEditor.edit_letter` rewrites it from the title, company and the first 500 characters of the description. An edit that does not pass `backend/latex/escaping.py#fit_latex_edit` keeps the original paragraph. `backend/latex/injector.py#LaTeXInjector.inject_letter_edit` then writes the paragraph and replaces the `{company_name}` placeholder, also when the model fails. The name written is the one the model returns, else the job's company.

The route `backend/api/documents.py#regenerate_letter` runs this inside the request and adds a new version. The "Write cover letter" button of a job page calls it, also for a first letter.

### Regeneration of a CV

A regeneration is a row in a small job table, so it survives a restart. The row moves `queued`, `running`, then `succeeded` or `failed`.

1. `backend/api/documents.py#regenerate_documents` calls `backend/latex/regeneration.py#request_cv_regeneration`, which saves a `DocumentOperation` before the answer. An active operation for the match is returned again. Without `force`, an unchanged and still valid result is reused.
2. `backend/latex/regeneration.py#schedule` runs it on a task with its own database session.
3. `backend/latex/regeneration.py#run_operation` claims the row, runs the CV pipeline into a folder of its own, and adds the document and the success state in one commit.
4. After a restart, `backend/latex/regeneration.py#resume_pending` puts running rows back to queued and runs them.

### Which file is uploaded

`backend/api/applications.py#_select_documents` picks the files of an application. With an explicit choice it takes exactly that choice. In that case a cover letter is attached only when it is named too. Without a choice it takes the newest valid CV and letter, and the base CV when no tailored CV is valid. The prepare queue and autopilot give no choice (`backend/applier/prepare.py#_fill`). Each tailored file passes `backend/latex/artifacts.py#validate_document`: same match, same type, a PDF that opens with at least one page, and the recorded SHA-256 hash. The base CV is compiled once per source content (`backend/latex/artifacts.py#ensure_base_cv_pdf`). The upload uses a read-only copy made for that attempt (`backend/latex/artifacts.py#pin_for_attempt`).

### Upload of a base CV

`backend/api/settings.py#upload_cv` accepts LaTeX source or class files and PDF or DOCX files, each of at most 5 MB. For PDF and DOCX, `backend/latex/cv_import.py#extract_text` reads the text and `backend/latex/cv_import.py#convert_to_latex` asks the writing model to fill the bundled template. `backend/api/settings.py#_compile_check` compiles that converted result before it is saved; an uploaded LaTeX file is not compiled at upload. A class file is stored beside the templates and does not become the base CV. Scanned images give too little text and are refused. How to write your own template: [custom-templates.md](../custom-templates.md).

### Where files are stored

All paths are under the data folder. The database keeps the paths, not the files.

| Folder | Content |
|---|---|
| templates/ | Base CV, letter and support files |
| cvs/ *match and title* / *run id* | Batch CVs: cv.tex, cv.pdf, support files |
| cvs/ *match and title* / op*N* | Regenerated CVs |
| cvs/base/ *source hash* | The compiled base CV |
| letters/ *match and title* / *random id* | Cover letters: letter.tex, letter.pdf |
| attempts/ *random id* | The pinned copy of each upload |

## Interfaces

- Routes under `/api/documents`: list, template check, compile test, PDF of a CV or letter, diff of the newest CV, CV regeneration and its state, letter regeneration. See [api-routes.md](../reference/generated/api-routes.md).
- `backend/api/documents.py#compile_test` compiles the base CV in a temporary folder. A compile error is a normal answer with `ok` false.
- Calls: the writing model ([llm.md](llm.md)) and the Tectonic program, searched on PATH and then in the project's bin folder.
- Tables: `tailored_documents` and `document_operations`, see [db-tables.md](../reference/generated/db-tables.md) and [data-model.md](data-model.md).

## Rules

- The base file is never changed by tailoring. `backend/latex/pipeline.py#CVPipeline.generate_tailored_cv`; `tests/test_latex_pipeline.py#test_cv_pipeline_does_not_modify_original` (runs without an edit model, so it covers the copy only, and needs Tectonic).
- A model error gives the base CV, not a failure. `backend/latex/pipeline.py#CVPipeline`; `tests/test_latex_pipeline.py#test_cv_pipeline_modifier_failure_falls_back`.
- An edit adds no new LaTeX command. `backend/latex/escaping.py#fit_latex_edit`; `tests/test_cv_applicator.py#test_applicator_rejects_new_latex_commands`.
- Only visible text changes. `backend/latex/applicator.py#_locate`; `tests/test_cv_applicator.py#test_only_visible_body_match_changes`.
- A changed or missing file is never uploaded. `backend/latex/artifacts.py#validate_document`; `tests/test_document_selection.py#test_modified_or_removed_artifact_fails_before_submission`.
- LaTeX source is never uploaded as a PDF. `backend/api/applications.py#_select_documents`; `tests/test_document_selection.py#test_legacy_request_never_passes_tex_source_as_pdf`.
- A failed regeneration keeps the previous version. `backend/latex/regeneration.py#run_operation`; `tests/test_document_regeneration.py#test_failed_regeneration_keeps_the_previous_pdf`.
- One active regeneration per match. `backend/models/operation.py#DocumentOperation`; `tests/test_document_regeneration.py#test_duplicate_request_returns_the_active_operation`.

## Settings

| Name | Effect |
|---|---|
| `TECTONIC_TIMEOUT_SECONDS` | Time limit of one compile |
| `LLM_PROVIDER` and related | The writing model, see [llm.md](llm.md) |
| `JOBPILOT_DATA_DIR` | Root of the folders above |

The tailoring switch, the base CV path and the base letter path are stored in the database, not in the environment. Values and defaults: [config-vars.md](../reference/generated/config-vars.md).

## Tests

`tests/test_latex_pipeline.py`, `tests/test_latex_parser.py`, `tests/test_latex_escaping.py`, `tests/test_cv_applicator.py`, `tests/test_cv_modifier.py`, `tests/test_job_analyzer.py`, `tests/test_job_context.py`, `tests/test_letter_injection.py`, `tests/test_document_selection.py`, `tests/test_document_regeneration.py`, `tests/test_documents_letter_regenerate.py`, `tests/test_compile_test_endpoint.py`, `tests/test_settings_cv_upload.py`, `tests/test_template_support_files.py`.

Models are faked. Several pipeline tests skip when Tectonic is not installed, and one applicator test also needs pdftotext.

## Known limits

- The gate does not check whether new text is true. It knows a protected section by its heading only (`section`, `cvsection`, `rSection`); text under a custom heading command is not protected.
- Regeneration reuses a result without looking at the profile: a change of the additional context needs `force` (`backend/latex/regeneration.py#_input_version`).
- Regeneration does not use the stored fit assessment and does not read the tailoring switch.
- The only code found that creates a letter is the regeneration route. The Letters page offers it for matches that already have a letter.
- A letter has no review diff and no durable operation.
- Pinned upload copies are never deleted.
- Whether Tectonic needs the network for a template is not established.

## Related

[llm.md](llm.md), [data-model.md](data-model.md), [custom-templates.md](../custom-templates.md), [applying.md](../applying.md).
