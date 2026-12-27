"""Conservative French/German receipts, including the actual browser probe."""

import json
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from backend.applier.verification import PROBE_JS, classify_page, verify_page

CONFIRMATIONS = [
    "Nous avons bien reçu votre candidature.",
    "Avons bien reçu votre candidature.",
    "Merci d'avoir postulé !",
    "Merci d’avoir candidaté !",
    "Votre candidature a bien été prise en compte.",
    "Votre candidature a été prise en compte.",
    "Vielen Dank für Ihre Bewerbung!",
    "Danke für deine Bewerbung!",
]


@pytest.mark.parametrize("text", CONFIRMATIONS)
@pytest.mark.parametrize("space", [" ", "\u00a0"])
def test_new_confirmation(text, space):
    check = classify_page(text=text.upper().replace(" ", space), invalid_count=0, url="u")
    assert check.outcome == "confirmed"


@pytest.mark.parametrize("text", CONFIRMATIONS)
@pytest.mark.parametrize("guard, reason", [
    ({"invalid_count": 1}, "validation"),
    ({"apply_form": True}, "form"),
    ({"before_text": "same"}, "before"),
])
def test_strict_guards_never_reject(text, guard, reason):
    if guard.get("before_text") == "same":
        guard = {"before_text": text.replace(" ", "\u00a0").replace("'", "’")}
    check = classify_page(**({"text": text, "invalid_count": 0, "url": "u", "before_url": "u"} | guard))
    assert check.outcome == "unknown"
    assert reason in check.evidence.lower()


@pytest.mark.parametrize("text", [
    "Votre candidature n'a pas pu être envoyée", "Vous avez déjà postulé",
    "Merci de compléter votre candidature", "Ihre Bewerbung konnte nicht gesendet werden",
])
def test_failure_alone_does_not_confirm(text):
    assert classify_page(text=text, invalid_count=0, url="u").outcome == "unknown"


@pytest.mark.parametrize("conflict", [
    "Erreur", "échec", "nicht", "Fehler", "fehlgeschlagen", "leider",
    "Vous avez déjà postulé", "Sie haben sich bereits beworben",
    "Veuillez compléter votre candidature", "Merci de finaliser votre candidature",
    "Terminer votre candidature", "Bitte ergänzen Sie Ihre Angaben",
    "Bitte vervollständigen Sie Ihre Bewerbung", "Bitte ausfüllen",
    "Votre candidature est incomplète", "Ihre Bewerbung ist unvollständig",
])
@pytest.mark.parametrize("prefix", [True, False])
@pytest.mark.parametrize("invalid", [0, 1])
def test_conflicting_strict_receipt_is_unknown(conflict, prefix, invalid):
    receipt = "Nous avons bien reçu votre candidature."
    text = f"{conflict}. {receipt}" if prefix else f"{receipt} {conflict}."
    check = classify_page(text=text, invalid_count=invalid, url="u", before_url="u")
    assert check.outcome == "unknown"
    assert check.evidence


@pytest.mark.parametrize("clause", [
    "Si vous voyez", "Lorsque vous verrez", "Dès que vous lirez", "Une fois que vous lirez",
    "Après que vous aurez terminé, vous verrez", "Quand vous aurez terminé, vous verrez",
    "Wenn Sie fertig sind, sehen Sie", "Sobald Sie fertig sind, sehen Sie",
    "Nachdem Sie fertig sind, sehen Sie", "Falls Sie fertig sind, sehen Sie",
    "Vous verrez alors", "Vous recevrez le message", "Die Seite wird anzeigen",
])
def test_conditional_or_future_receipt_is_unknown(clause):
    check = classify_page(
        text=f'{clause} « Merci d’avoir postulé »', invalid_count=0, url="u"
    )
    assert check.outcome == "unknown"
    assert "conditional" in check.evidence or "future" in check.evidence


def test_conditional_in_previous_sentence_does_not_block():
    assert classify_page(text="Si nécessaire, contactez-nous. Merci d’avoir postulé !",
                         invalid_count=0, url="u").outcome == "confirmed"


@pytest.mark.parametrize("text", [
    "Thank you for applying", "Merci pour votre candidature",
    "Application successfully submitted. Nous avons bien reçu votre candidature.",
])
def test_existing_confirmation_still_wins_over_invalid_form(text):
    assert classify_page(text=text, invalid_count=2, apply_form=True, url="u", before_url="u").outcome == "confirmed"


@pytest.mark.parametrize("failure", ["nicht", "Fehler", "fehlgeschlagen", "leider", "déjà postulé", "bereits beworben"])
def test_new_failure_words_only_make_existing_receipts_unknown(failure):
    assert classify_page(text=f"Thank you for applying. {failure}", invalid_count=1,
                         url="u", before_url="u").outcome == "unknown"


@pytest.mark.parametrize("text", [
    "Merci d’avoir postulé\nVous recevrez un e-mail de confirmation",
    "Vielen Dank für Ihre Bewerbung\nWir werden uns bald bei Ihnen melden",
    "Votre candidature a bien été prise en compte et sera étudiée par notre équipe",
    "Vielen Dank für Ihre Bewerbung! Bitte antworten Sie nicht auf diese Nachricht.",
    "Si besoin, contactez-nous\nNous avons bien reçu votre candidature, elle sera étudiée",
])
def test_what_happens_next_does_not_hide_a_receipt(text):
    assert classify_page(text=text, invalid_count=0, url="u").outcome == "confirmed"


@pytest.mark.parametrize("text", [
    "« Merci d’avoir postulé » s’affichera à la fin",
    "Vielen Dank für Ihre Bewerbung! Bitte füllen Sie alle Felder aus",
    "Merci d’avoir postulé ! Nous n’avons pas pu lire votre CV",
    "FAQ — Exemple : « Nous avons bien reçu votre candidature. »",
    "Le message de succès est « Votre candidature a bien été prise en compte. »",
    "Beispiel einer Bestätigung: Vielen Dank für Ihre Bewerbung.",
    "If you see the message Merci d’avoir postulé, you are done",
    "Une fois le formulaire envoyé vous lirez : merci d’avoir postulé",
])
def test_announced_or_contradicted_receipt_is_unknown(text):
    assert classify_page(text=text, invalid_count=0, url="u").outcome == "unknown"


async def test_verify_page_passes_form_flag():
    page = AsyncMock()
    page.evaluate.return_value = {"text": CONFIRMATIONS[0], "invalid": 0, "url": "u", "form": True}
    assert (await verify_page(page)).outcome == "unknown"


@pytest_asyncio.fixture
async def page():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.route("**/*", lambda route: route.abort())
        yield page
        await browser.close()


@pytest.mark.parametrize("form", [
    '<form><input type="file"></form>',
    '<form><input type="file" hidden></form>',
    '<form><input type="email"><button>Postuler</button></form>',
    '<input type="tel"><a href="#">Envoyer ma candidature</a>',
    '<textarea></textarea><button type="button">Apply now</button>',
    '<input><input type="submit" value="Submit application">',
    '<input><button>Bewerben</button>',
    '<form><textarea></textarea><button>Valider ma candidature</button></form>',
    '<input><button>Bewerbung abschicken</button>',
    '<form><input><input type="email"><input type="tel"><button>Envoyer</button></form>',
    '<input><button>Bewerbung absenden</button>',
    '<input><button>Apply for this job</button>',
    '<input><button>Submit your application</button>',
    '<input><button>Envoyer ma candidature !</button>',
    '<input><button>Bewerbung senden</button>',
])
async def test_quoted_confirmation_beside_application_form(page, form):
    await page.set_content(f'<p>Nous avons bien reçu votre candidature.</p>{form}')
    data = json.loads(await page.evaluate(PROBE_JS))
    assert data["form"] is True
    assert (await verify_page(page)).outcome == "unknown"


@pytest.mark.parametrize("fields", [
    '<form><input type="search"><button>Search</button></form>'
    '<form><input type="email"><button>Subscribe to newsletter</button></form>',
    '<form hidden><input type="file"></form>',
    '<form style="display:none"><input><button>Apply</button></form>',
    '<input disabled><button>Apply</button>',
    '<input type="hidden"><button>Apply</button>',
    '<input><button hidden>Apply</button>',
    '<input type="search"><button>Apply</button>',
])
async def test_real_receipt_without_application_form(page, fields):
    await page.set_content(f'<p>Vielen Dank für Ihre Bewerbung!</p>{fields}')
    data = json.loads(await page.evaluate(PROBE_JS))
    assert data["form"] is False
    assert (await verify_page(page)).outcome == "confirmed"


async def test_probe_without_body(page):
    await page.set_content('<p>Placeholder</p>')
    await page.evaluate('document.body.remove()')
    data = json.loads(await page.evaluate(PROBE_JS))
    assert data["form"] is False
    assert data["text"] == ""


@pytest.mark.parametrize("text", [
    "Merci d'avoir postulé ! Dernière étape : confirmez votre adresse e-mail pour valider votre candidature.",
    "Vielen Dank für Ihre Bewerbung! Bitte bestätigen Sie Ihre E-Mail-Adresse, um die Bewerbung abzuschließen.",
    "Vielen Dank für Ihre Bewerbung. Bitte prüfen Sie Ihre Angaben und klicken Sie auf Absenden.",
    "Vielen Dank für Ihre Bewerbung bei Beispiel GmbH. Schritt 3 von 4: Fragebogen",
    "Votre candidature a été prise en compte comme brouillon. Envoyez-la avant le 5 mai.",
])
def test_unfinished_application_is_not_confirmed(text):
    check = classify_page(text=text, invalid_count=0, url="https://jobs.example.com/b",
                          before_url="https://jobs.example.com/a", before_text="Formulaire")
    assert check.outcome == "unknown"


@pytest.mark.parametrize("text", [
    "Merci d'avoir postulé ! Vérifiez régulièrement vos e-mails.",
    "Vielen Dank für Ihre Bewerbung! Schritt 4 von 4. Prüfen Sie bitte auch Ihren Spam-Ordner.",
])
def test_receipt_with_mail_advice_is_confirmed(text):
    assert classify_page(text=text, invalid_count=0, url="https://jobs.example.com/b").outcome == "confirmed"


@pytest.mark.parametrize("label", ["Envoyer", "Absenden", "Senden", "Submit"])
async def test_review_page_with_a_send_button_is_not_a_receipt(page, label):
    await page.set_content(f"<p>Vielen Dank für Ihre Bewerbung!</p><button>{label}</button>")
    assert (await verify_page(page)).outcome == "unknown"
