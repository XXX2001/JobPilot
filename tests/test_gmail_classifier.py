from __future__ import annotations

import pytest

from backend.gmail.classifier_heuristics import classify


@pytest.mark.parametrize("from_address,subject,expected_category,expected_vendor", [
    # ATS acks
    ("no-reply@greenhouse.io", "We received your application", "ats_ack", "greenhouse"),
    ("notifications@hire.lever.co", "Application received — Acme Corp", "ats_ack", "lever"),
    ("careers@acme.myworkday.com", "Application received", "ats_ack", "workday"),
    ("noreply@ashbyhq.com", "Thank you for applying", "ats_ack", "ashby"),
    # Rejections
    ("recruiter@acme.com", "Update on your application — unfortunately we have decided to proceed with other candidates",
     "rejection", None),
    ("hiring@beta.io", "Regretfully informing you", "rejection", None),
    # Interview invites
    ("recruiter@gamma.com", "Interview invitation — next steps", "interview_invite", None),
    ("hr@delta.io", "Are you available for a chat next week? calendly.com/delta-hr", "interview_invite", None),
    # Offers
    ("ceo@epsilon.io", "We are pleased to extend an offer letter", "offer", None),
    # Noise
    ("newsletter@indeed.com", "10 jobs you might like", "noise", None),
    # Unknown
    ("friend@gmail.com", "lunch tomorrow?", "unknown", None),
])
def test_classify_known_patterns(from_address, subject, expected_category, expected_vendor):
    category, confidence, vendor = classify(
        from_address=from_address, subject=subject, snippet=subject,
    )
    assert category == expected_category, f"got {category!r} (conf {confidence:.2f})"
    if expected_vendor is not None:
        assert vendor == expected_vendor


def test_vendor_matches_domain_not_local_part():
    """A vendor fragment in the local part must not beat the real sending domain.

    Regression for `_vendor_for` scanning the whole address: the local part
    `workable.com` previously won over the `smartrecruiters.com` domain.
    """
    _category, _confidence, vendor = classify(
        from_address="workable.com@smartrecruiters.com",
        subject="",
        snippet=None,
    )
    assert vendor == "smartrecruiters"


def test_confidence_capped_at_0_85():
    """Heuristic confidence never exceeds 0.85 so the Phase 2 LLM can override."""
    _, confidence, _ = classify(
        from_address="no-reply@greenhouse.io",
        subject="We received your application",
        snippet="Thanks",
    )
    assert 0.0 < confidence <= 0.85


def test_ats_vendor_alone_is_ats_ack_default():
    """If the sender is an ATS but the subject doesn't match a more specific
    pattern (rejection / interview / offer), default to 'ats_ack'."""
    cat, _, vendor = classify(
        from_address="random@boards.greenhouse.io",
        subject="Some neutral subject line",
        snippet="",
    )
    assert cat == "ats_ack"
    assert vendor == "greenhouse"


def test_rejection_pattern_beats_ats_default():
    """Rejection wording inside an ATS email is still classified as rejection."""
    cat, _, vendor = classify(
        from_address="no-reply@greenhouse.io",
        subject="Update — unfortunately we have decided to proceed with other candidates",
        snippet="Thank you for applying",
    )
    assert cat == "rejection"
    assert vendor == "greenhouse"  # vendor still extracted


@pytest.mark.parametrize("apostrophe", ["'", "&#39;", "\u2019", "\u02bc"])
@pytest.mark.parametrize("nfd", [False, True])
@pytest.mark.parametrize("text", [
    "Votre candidature n'a pas été retenue.",
    "Votre profil n'a malheureusement pas été retenu.",
    "Votre dossier n'a pas été sélectionné.",
    "Votre candidature n'a malheureusement pas été sélectionnée.",
    "Votre candidature n'est pas retenue.",
    "Votre profil n'est malheureusement pas retenu.",
    "Nous n'avons pas retenu votre candidature.",
    "Nous n'avons malheureusement pas pu retenir votre candidature.",
    "Nous ne pouvons malheureusement pas y donner une suite favorable.",
    "Nous ne souhaitons pas donner de suite.",
    "Nous ne pouvons malheureusement pas donner suite à votre candidature.",
    "Nous avons le regret de ne pas pouvoir donner suite à votre candidature.",
    "Nous ne donnerons pas suite.",
    "Nous ne donnerons pas de suite favorable.",
    "Nous ne donnerons malheureusement pas une suite.",
    "Nous avons décidé de ne pas y donner une suite favorable.",
    "Nous avons décidé de ne pas donner suite.",
    "Nous ne pouvons donner une suite favorable.",
    "Nous ne pouvons pas donner suite favorable.",
    "Nous avons le regret de vous informer de notre décision.",
    "Nous avons le regret de vous annoncer notre décision.",
    "Nous avons le regret de vous faire savoir notre décision.",
    "Nous avons le regret de ne pouvoir donner une suite favorable à votre candidature.",
    "Nous avons le regret de ne pas retenir votre candidature.",
    "Votre candidature n'a pas pu être retenue.",
    "Nous sommes au regret de vous informer que votre candidature n'a pas retenu notre attention.",
    "Votre profil n'a malheureusement pas retenu notre attention.",
    "Nous ne pourrons donner une suite favorable à votre candidature.",
    "Même si votre profil est intéressant, nous n'avons pas retenu votre candidature.",
    "Même si votre profil est intéressant, malheureusement, votre candidature n'a pas été retenue.",
    "Nous restons en contact si vous le souhaitez mais votre candidature n'a pas été retenue.",
])
def test_french_rejection_normalized(text, apostrophe, nfd):
    import unicodedata

    text = text.replace("'", apostrophe).replace(" ", "\u00a0  ")
    if nfd:
        text = unicodedata.normalize("NFD", text)
    assert classify("no-reply@greenhouse.io", "Votre candidature", text)[0] == "rejection"


@pytest.mark.parametrize("apostrophe", ["'", "&#39;", "\u2019", "\u02bc"])
def test_english_apostrophes_normalized(apostrophe):
    assert classify("sender@example.test", "We won't be moving forward".replace("'", apostrophe), None)[0] == "rejection"


@pytest.mark.parametrize("text", [
    "Sans réponse de notre part sous 3 semaines, veuillez considérer que votre candidature n'a pas été retenue.",
    "Sans retour sous un mois, c'est que nous ne donnerons pas suite.",
    "Sans nouvelles, votre candidature n'est pas retenue.",
    "En l'absence de réponse, votre candidature n'a pas été retenue.",
    "En l'absence de retour, nous ne donnerons pas suite.",
    "Faute de réponse, votre candidature n'a pas été retenue.",
    "Faute de retour, nous ne donnerons pas suite.",
    "Si vous n'avez pas de réponse, votre candidature n'est pas retenue.",
    "Si vous ne recevez rien, nous ne donnerons pas suite.",
    "Passé ce délai, votre candidature n'a pas été retenue.",
    "Votre candidature n'a pas encore été retenue.",
    "Au-delà de ce délai, votre candidature n'a pas été retenue.",
    "Merci de considérer que votre candidature n'a pas été retenue après 3 semaines.",
    "Nous avons bien reçu votre candidature.",
    "Si votre candidature n'est pas retenue, nous conserverons votre CV.",
    "Merci pour votre candidature. Si votre profil n'est pas retenu, vous serez informé par email.",
    "Nous vous répondrons même si votre candidature n'a pas été retenue.",
    "Dans le cas où votre candidature n'est pas retenue, vous recevrez un email.",
    "Au cas où nous ne pourrions pas avancer ou si nous ne pouvons pas donner suite, nous écrirons.",
    "Lorsque votre candidature n'est pas retenue, vous recevez un email.",
    "Si, après étude, votre candidature n'est pas retenue, vous recevrez un email.",
    "Si votre candidature, après étude, n'est pas retenue, vous recevrez un email.",
    "Les candidats dont le profil n'est pas retenu seront informés.",
    "Nous ne pouvons donner suite qu'aux candidatures complètes.",
    "Nous ne pourrons pas donner suite à toutes les candidatures.",
])
def test_french_conditionals_and_acknowledgements_are_not_rejections(text):
    assert classify("no-reply@greenhouse.io", "Votre candidature", text)[0] == "ats_ack"


@pytest.mark.parametrize("separator", [".", "!", "?", ";", None])
def test_real_rejection_after_conditional_sentence(separator):
    conditional = "Sans réponse, votre candidature n'a pas été retenue"
    rejection = "Votre candidature n'a pas été retenue"
    subject, snippet = (conditional, rejection) if separator is None else (
        "Votre candidature", conditional + separator + " " + rejection)
    assert classify("no-reply@greenhouse.io", subject, snippet)[0] == "rejection"
