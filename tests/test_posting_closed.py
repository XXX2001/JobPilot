"""A job that the employer has closed: named as closed, not as a form that failed."""

from __future__ import annotations

import pytest

from backend.applier.harness import outcome
from backend.applier.verification import closed_posting
from tests.test_harness_facts import (  # noqa: F401
    ScriptedModel,
    browser,
    content,
    page,
    run,
    short_handoffs,
)

GONE = "Nous n'avons pas réussi à trouver cette offre"
OTHERS = '<a href="#">Voir les autres offres</a>'


@pytest.mark.parametrize("sentence", [
    GONE,
    "Nous n’avons pas réussi à trouver cette offre",
    "Cette offre n'est plus disponible.",
    "L'offre a été pourvue",
    "Cette annonce est expirée",
    "Ce poste a été pourvu.",
    "Nous n'acceptons plus de candidatures pour ce poste",
    "This job is no longer available.",
    "The position has been filled",
    "No longer accepting applications",
    "Sorry, we couldn't find that job.",
    "This posting was removed",
    "Diese Stelle ist nicht mehr verfügbar.",
    "Die Stellenanzeige wurde deaktiviert",
    "Diese Position ist bereits besetzt",
])
def test_the_sentence_of_a_closed_job_is_found(sentence):
    found = closed_posting(f"Careers\n  {sentence}  \nAll jobs")
    assert found == " ".join(sentence.split()).replace("’", "'")


@pytest.mark.parametrize("text", [
    "Page not found",
    "404",
    "Le site est en maintenance",
    "Cette offre est ouverte jusqu'au 31 janvier",
    "This job is open to applicants from the EU",
    "Diese Stelle ist ab sofort zu besetzen",
    "Votre candidature a bien été prise en compte",
    "We could not find your account",
    "The position of the valve is closed during the test",
    "",
    None,
])
def test_another_page_that_is_missing_is_not_a_closed_job(text):
    assert closed_posting(text) is None


class Lost(ScriptedModel):
    """The model of a real run names a page without a form as something else than a form."""

    def __init__(self, steps=(), kind="error"):
        super().__init__(steps)
        self.kind = kind

    async def complete_json(self, *args, **kwargs):
        return {**await super().complete_json(*args, **kwargs), "page_kind": self.kind}


pytestmark_async = pytest.mark.asyncio(loop_scope="module")


@pytestmark_async
@pytest.mark.parametrize("kind, steps", [
    ("error", [("CLICK", "Voir les autres offres", "none")]),  # the verdict alone is enough
    ("job_description", []),  # "DONE" on a page that is no form
])
async def test_a_job_that_the_employer_closed_ends_as_closed(page, kind, steps):  # noqa: F811
    """Seen live 2026-12-29: a portal led to the employer's page of a job that was gone, and
    the run ended as "the form model stopped … try again"."""
    await content(page, f"<h1>Emplois</h1><p>{GONE}</p>{OTHERS}")
    with pytest.raises(outcome.PostingClosed) as stopped:
        await run(page, models=[Lost(steps, kind)])
    assert stopped.value.sentence == GONE
    assert stopped.value.result is not None and not stopped.value.result.typed


@pytestmark_async
async def test_a_form_that_can_be_filled_is_not_closed_by_a_sentence_about_a_job(page):  # noqa: F811
    """The sentence may be about another job of the list beside the form."""
    await content(page, f"<form><label>Known<input></label></form><p>{GONE}</p>")
    result = await run(page, models=[Lost([("TYPE_TEXT", "Known", "known")], "error")])
    assert len(result.typed) == 1


@pytestmark_async
async def test_a_page_without_a_form_and_without_the_sentence_stops_as_before(page):  # noqa: F811
    await content(page, f"<h1>Emplois</h1><p>Page introuvable</p>{OTHERS}")
    with pytest.raises(outcome.HarnessBlocked) as stopped:
        await run(page, models=[Lost([], "error")])
    assert not isinstance(stopped.value, outcome.PostingClosed)
