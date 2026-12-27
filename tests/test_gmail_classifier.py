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


@pytest.mark.parametrize("text, expected", [
    ("Nous souhaitons vous inviter à un entretien mardi.", "interview_invite"),
    ("Nous souhaitons vous rencontrer jeudi.", "interview_invite"),
    ("Nous souhaiterions vous rencontrer.", "interview_invite"),
    ("Nous aimerions vous rencontrer.", "interview_invite"),
    ("Nous voulons vous proposer un entretien.", "interview_invite"),
    ("Nous souhaitons vous convier à un entretien.", "interview_invite"),
    ("Convocation à un entretien.", "interview_invite"),
    ("Invitation à l’entretien.", "interview_invite"),
    ("Invitation à votre entretien.", "interview_invite"),
    ("Nous souhaitons planifier un entretien téléphonique.", "interview_invite"),
    ("Nous souhaitons fixer un rendez-vous.", "interview_invite"),
    ("Nous souhaitons convenir d'un échange téléphonique.", "interview_invite"),
    ("Quelles sont vos disponibilités pour un entretien ?", "interview_invite"),
    ("Êtes-vous disponible pour un appel ?", "interview_invite"),
    ("Seriez-vous disponible pour une visio ?", "interview_invite"),
    ("Merci de nous indiquer vos disponibilités pour un échange.", "interview_invite"),
    ("Votre entretien téléphonique est confirmé.", "interview_invite"),
    ("Votre entretien en visioconférence est prévu le mardi.", "interview_invite"),
    ("Si vous êtes toujours intéressé, nous vous proposons un entretien mardi.", "interview_invite"),
    ("Votre candidature a été retenue pour un entretien.", "interview_invite"),
    ("Nous ne pourrons pas vous proposer d'entretien.", "rejection"),
    ("Si votre profil correspond, nous vous contacterons pour un entretien.", "ats_ack"),
    ("Si votre candidature est retenue, nous souhaitons vous inviter à un entretien.", "ats_ack"),
    ("En cas de sélection, nous souhaitons vous rencontrer.", "ats_ack"),
    ("Le cas échéant, nous pourrons vous proposer un entretien.", "ats_ack"),
    ("Nous souhaitons vous inviter à un éventuel entretien.", "ats_ack"),
    ("10 conseils pour réussir votre entretien d'embauche.", "ats_ack"),
    ("Technicien d'entretien : votre candidature a été reçue.", "ats_ack"),
    ("Entretien des locaux : votre candidature a été reçue.", "ats_ack"),
    ("Suite à notre entretien, merci pour votre temps.", "ats_ack"),
    ("Nous avons bien reçu votre candidature. Le processus comprend un entretien.", "ats_ack"),
    ("Nous ne souhaitons pas vous rencontrer.", "ats_ack"),
    ("Conseils pour planifier un entretien : préparez vos questions.", "ats_ack"),
])
def test_french_interview_invitations(text, expected):
    assert classify("no-reply@greenhouse.io", "Fictional Robotics", text)[0] == expected


@pytest.mark.parametrize("text, expected", [
    ("Voici votre promesse d'embauche.", "offer"),
    ("Veuillez trouver notre proposition d’embauche.", "offer"),
    ("Votre lettre d'engagement est jointe.", "offer"),
    ("Nous avons le plaisir de vous proposer le poste de roboticien.", "offer"),
    ("Nous sommes heureux de vous proposer le poste.", "offer"),
    ("Nous sommes ravis de vous proposer le poste.", "offer"),
    ("Voici notre offre d'embauche.", "offer"),
    ("Votre candidature est acceptée pour le poste.", "offer"),
    ("Votre candidature a été retenue pour le poste.", "offer"),
    ("5 nouvelles offres d'emploi.", "ats_ack"),
    ("Une offre d'emploi qui correspond à votre profil.", "ats_ack"),
    ("Nous souhaitons vous proposer un entretien pour le poste.", "interview_invite"),
    ("Votre candidature a été retenue pour un entretien.", "interview_invite"),
    ("Si votre candidature est acceptée pour le poste, nous vous écrirons.", "ats_ack"),
    ("En cas de sélection, vous recevrez une promesse d'embauche.", "ats_ack"),
    ("Il ne s'agit pas d'une offre d'embauche.", "ats_ack"),
    ("Nous ne sommes pas heureux de vous proposer le poste.", "ats_ack"),
    ("Aucune promesse d'embauche ne vous est faite.", "ats_ack"),
    ("Nous ne pouvons pas vous proposer le poste.", "ats_ack"),
    ("Une promesse d'embauche pourrait suivre si votre profil est retenu.", "ats_ack"),
])
def test_french_offer(text, expected):
    assert classify("no-reply@greenhouse.io", "Fictional Robotics", text)[0] == expected


def test_rejection_beats_french_interview_and_offer():
    assert classify("sender@example.test", "Invitation à un entretien",
                    "Nous ne pourrons pas vous proposer d'entretien.")[0] == "rejection"
    assert classify("sender@example.test", "Votre promesse d'embauche",
                    "Votre candidature n'a pas été retenue.")[0] == "rejection"


def test_french_offer_beats_english_interview():
    assert classify("sender@example.test", "Interview invitation",
                    "Voici votre promesse d'embauche.")[0] == "offer"


@pytest.mark.parametrize("space", [" ", "\u00a0"])
@pytest.mark.parametrize("apostrophe", ["'", "’"])
def test_french_mail_normalization(space, apostrophe):
    text = "Nous souhaitons convenir d'un entretien.".replace(" ", space).replace("'", apostrophe)
    assert classify("sender@example.test", None, text)[0] == "interview_invite"


def test_french_positive_is_checked_per_sentence():
    assert classify("sender@example.test", "Si votre profil correspond, nous vous contacterons.",
                    "Nous souhaitons vous inviter à un entretien.")[0] == "interview_invite"
    assert classify("sender@example.test", "Aucune offre n'était disponible auparavant.",
                    "Voici votre promesse d'embauche.")[0] == "offer"


@pytest.mark.parametrize("text", [
    "Si tout se passe bien, voici votre promesse d'embauche.",
    "Nous serions heureux de vous proposer le poste si vous acceptez ces conditions.",
    "Lorsque votre candidature sera sélectionnée, nous souhaitons vous inviter à un entretien.",
    "Une fois votre dossier retenu, nous souhaitons vous rencontrer.",
    "Votre candidature est reçue, notre processus prévoit de vous inviter à un entretien après sélection.",
    "La prochaine étape du processus consiste à planifier un entretien.",
    "Comment planifier un entretien : notre guide pratique.",
])
def test_french_process_and_conditional_promises_are_acknowledgements(text):
    assert classify("no-reply@greenhouse.io", "Fictional Robotics", text)[0] == "ats_ack"


@pytest.mark.parametrize("text", [
    "Pour un entretien, quelles sont vos disponibilités ?",
    "Pour un échange téléphonique sur votre candidature, seriez-vous disponible mardi ?",
    "Votre entretien en visio est confirmé.",
    "Votre entretien de recrutement est prévu le mardi.",
])
def test_french_interview_schedule_word_order(text):
    assert classify("sender@example.test", "Fictional Robotics", text)[0] == "interview_invite"


@pytest.mark.parametrize("text", [
    "N'hésitez pas à nous indiquer vos disponibilités pour un entretien.",
    "Quand seriez-vous disponible pour un entretien ?",
    "Pourrions-nous planifier un premier entretien la semaine prochaine ?",
    "Nous n'avons pas réussi à vous joindre, nous vous proposons un entretien jeudi.",
    "Si vous êtes disponible, je vous propose un entretien pour parler de votre profil.",
    "Votre candidature a retenu notre attention, nous serions ravis de vous rencontrer.",
    "Suite à votre candidature, pouvons-nous convenir d'un premier échange ?",
    "Votre entretien technique aura lieu mardi. En cas d'empêchement, prévenez-nous.",
    "Convocation entretien - poste de roboticien.",
    "Merci de confirmer votre présence à l’entretien du 5 janvier.",
    "Nous vous proposons un entretien mardi avec les candidats finalistes.",
])
def test_french_interviews_in_ordinary_wording(text):
    assert classify("sender@example.test", "Fictional Robotics", text)[0] == "interview_invite"


@pytest.mark.parametrize("text", [
    "Votre conseiller bancaire souhaite fixer un rendez-vous.",
    "Quelles sont vos disponibilités pour un appel ce week-end ?",
    "Pensez à planifier l'entretien de votre véhicule.",
    "La convocation à un entretien n'est pas automatique.",
    "Les candidats retenus seront contactés afin de convenir d'un entretien.",
    "Vous recevrez une invitation à un entretien après étude de votre candidature.",
])
def test_unrelated_or_general_french_mail_is_not_an_interview(text):
    assert classify("sender@example.test", "Bonjour", text)[0] == "unknown"


@pytest.mark.parametrize("text, expected", [
    ("Nous avons retenu un autre candidat. Votre invitation à un entretien est donc annulée.", "rejection"),
    ("Votre candidature est refusée. Nous vous souhaitons une offre d’embauche ailleurs.", "rejection"),
    ("Votre invitation à un entretien est annulée.", "ats_ack"),
    ("Les profils sélectionnés recevront une invitation à un entretien.", "ats_ack"),
    ("Missions : planifier un entretien avec chaque candidat.", "ats_ack"),
    ("Voici notre offre d’embauche, sous réserve de votre acceptation avant vendredi.", "offer"),
    ("Nous avons le plaisir de vous proposer un poste de développeur en CDI.", "offer"),
])
def test_french_outcomes_with_mixed_wording(text, expected):
    assert classify("notifications@hire.lever.co", "Fictional Robotics", text)[0] == expected


@pytest.mark.parametrize("subject, text", [
    ("Bonjour", "Après étude de votre dossier, nous vous invitons à un entretien le 5 janvier."),
    ("Bonjour", "Après analyse de votre candidature, nous souhaitons vous rencontrer."),
    ("Bonjour", "Notre processus comprend 3 étapes et nous vous proposons un premier entretien mardi."),
    ("Bonjour", "Nous serions ravis de vous recevoir dans nos locaux pour un entretien."),
    ("Candidature ingénieur", "Je souhaiterais échanger avec vous. Quelles sont vos disponibilités ?"),
    ("Bonjour", "Nous ne pouvons pas vous proposer un entretien avant le 5, "
                "seriez-vous disponible le 6 pour un entretien ?"),
])
def test_ordinary_openings_of_real_invitations(subject, text):
    assert classify("sender@example.test", subject, text)[0] == "interview_invite"


@pytest.mark.parametrize("text", [
    "Après étude de votre dossier, vous serez peut-être invité à un entretien.",
    "Après analyse des candidatures, une invitation à un entretien sera envoyée.",
    "Votre entretien est prévu lundi à 9h au garage",
    "Nous vous proposons un entretien complet de votre moto",
    "L'entretien est prévu le 12 janvier pour la chaudière",
    "Je souhaiterais échanger avec vous. Quelles sont vos disponibilités ?",
])
def test_later_decisions_and_maintenance_are_not_invitations(text):
    assert classify("sender@example.test", "Bonjour", text)[0] == "unknown"


@pytest.mark.parametrize("sender, subject, text, expected", [
    ("friend@example.test", "Tonight", "Hi, are you available tonight for dinner?", False),
    ("studio@example.test", "Yoga", "Book your yoga class on calendly.com/studio", False),
    ("gym@example.test", "Welcome aboard!", "Your gym membership is active.", False),
    ("site@example.test", "Nouvelle offre d'embauche : ingénieur", "", False),
    ("hr@example.test", "Your application", "Are you available on Tuesday?", True),
    ("no-reply@greenhouse.io", "Next step", "Are you available on Tuesday?", True),
    ("hr@example.test", "Bonjour", "Nous vous invitons à un entretien.", True),
    ("hr@example.test", "Bonjour", "Votre entretien technique est confirmé.", True),
])
def test_evidence_of_an_application(sender, subject, text, expected):
    from backend.gmail.classifier_heuristics import about_an_application

    assert about_an_application(sender, subject, text) is expected
