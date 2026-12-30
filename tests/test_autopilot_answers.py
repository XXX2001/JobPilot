"""What autopilot may accept, leave out and send: lists of what is allowed, all else is refused."""

from types import SimpleNamespace

import pytest

from backend.applier.harness import unattended as u
from backend.applier.harness.form_model import Fact


def box(label, *, required=True, **more):
    return dict(kind="click", role="checkbox", checked="false", full_label=label, label=label,
                required=required, group=1, group_size=1, submits=False, frame=0, node=1) | more


@pytest.mark.parametrize("label", [
    "I have read and accept the privacy policy *",
    "I agree to the processing of my personal data for recruitment purposes",
    "I accept the Terms and Conditions and the Privacy Notice of Example Labs",
    "I have read the job applicant privacy notice",
    "J'ai lu et j'accepte la politique de confidentialité",
    "J’accepte les conditions générales d’utilisation",
    "Ich habe die Datenschutzerklärung gelesen und akzeptiere sie",
    "Ich stimme der Verarbeitung meiner personenbezogenen Daten zu",
])
def test_a_required_notice_may_be_accepted(label):
    assert u.required_terms(box(label), "Example Labs") == label


@pytest.mark.parametrize("label", [
    "I agree",
    "I agree to the privacy policy and to receive job offers",
    "I accept the privacy policy and the transfer of my data to partners",
    "I accept that you keep my personal data for 24 months",
    "I hereby confirm all statements and information in this application under the terms",
    "I accept the processing of my data by any company under the privacy policy",
    "I accept the terms of employment",
    "I accept the conditions of the job",
    "I certify that the information is true and accept the privacy policy",
    "I agree to a background check under the privacy policy",
    "I do not accept the privacy policy",
    "I consent to the processing of my health data under the privacy policy",
    "I have a criminal record",
    "J'accepte la politique de confidentialité et de recevoir vos offres",
    "Je certifie sur l'honneur avoir lu la politique de confidentialité",
    "Ich akzeptiere die Datenschutzerklärung und den Newsletter",
    "Я согласен с privacy policy accept",
])
def test_anything_more_than_the_notice_is_the_owners(label):
    assert u.required_terms(box(label), "Example Labs") is None


def test_only_a_required_empty_box_of_its_own_is_accepted():
    label = "I accept the privacy policy"
    assert u.required_terms(box(label), "")
    for other in (
        dict(required=False), dict(checked="true"), dict(role="radio"), dict(submits=True),
        dict(full_nearby="By ticking this box you also receive our newsletter"),
        dict(full_nearby="I certify that all my answers are correct"),
    ):
        assert u.required_terms(box(label) | other, "") is None
    # The words around the box count as well when they are its question.
    assert u.required_terms(box("I accept", full_question="Privacy policy"), "")
    assert u.required_terms(box(label, full_question="Marketing and privacy"), "") is None


# ── A required question whose one answer is a plain yes ───────────────────────

# LinkedIn wraps the links that leave it, and names each one "Open <address>" for a reader.
WRAPPED = "https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fexample%2Ecom%2F{}&urlhash=ab"


def link(text, href, *said):
    return dict(text=text, href=href, said=list(said))


LINKS = [
    link("CGU", WRAPPED.format("terms"), "Open https://example.com/terms"),
    link("Politique de confidentialité", WRAPPED.format("privacy"),
         "Open https://example.com/privacy"),
]


def yes(question, label="Oui", links=LINKS, **more):
    """The one answer of a question, as the page reader gives it."""
    if links is LINKS:  # the words of a link are words of its question
        links = [found if found["text"] in question else found | dict(text="") for found in LINKS]
    return box(label, role="radio", full_question=question, question=question,
               links=links) | more


FRENCH = "Êtes-vous d'accord avec les CGU et la Politique de confidentialité de EXAMPLE?"


@pytest.mark.parametrize("question, label", [
    (FRENCH, "Oui"),
    ("Êtes-vous d’accord avec les CGU et la Politique de confidentialité de EXAMPLE ? *", "Oui"),
    ("Acceptez-vous les CGU et la politique de confidentialité de Example ?", "J'accepte"),
    ("Do you agree to the Terms and the Privacy Policy of EXAMPLE?", "Yes"),
    ("Do you agree with EXAMPLE's Terms of Use and Privacy Policy?", "I agree"),
    ("Do you accept the terms and conditions and the privacy policy of Example?", "Yes"),
    ("Sind Sie mit den AGB und der Datenschutzerklärung von EXAMPLE einverstanden?", "Ja"),
    ("Stimmen Sie den Nutzungsbedingungen und der Datenschutzerklärung von EXAMPLE zu?",
     "Ich stimme zu"),
    # The employer's own notice, as for a box.
    ("Do you agree to the privacy policy of Invented Robotics?", "Yes"),
    # A title, and the acceptance as the one answer.
    ("Terms and Privacy Policy of EXAMPLE", "I agree"),
    ("Datenschutzerklärung von EXAMPLE", "Ich stimme zu"),
])
def test_a_required_question_with_one_plain_yes_is_a_notice_box(question, label):
    action = yes(question, label)
    assert u.required_terms(action, "Invented Robotics") == f"{question} {label}"
    # The same question on a box or a switch.
    for role in ("checkbox", "switch"):
        assert u.required_terms(action | dict(role=role), "Invented Robotics")


@pytest.mark.parametrize("question, label", [
    # More than the notice, with the one "yes".
    ("Êtes-vous d'accord avec les CGU de EXAMPLE et le partage de vos données avec nos "
     "partenaires ?", "Oui"),
    ("Êtes-vous d'accord avec les CGU de EXAMPLE et pour recevoir notre newsletter ?", "Oui"),
    ("Êtes-vous d'accord avec les CGU de EXAMPLE et pour rejoindre notre vivier ?", "Oui"),
    ("Je certifie l'exactitude de mes réponses et j'accepte les CGU de EXAMPLE", "Oui"),
    ("Do you agree to the Terms of EXAMPLE and to a background check?", "Yes"),
    ("Do you agree to the Terms and the Privacy Policy of EXAMPLE and its affiliates?", "Yes"),
    ("Do you agree that EXAMPLE may share your personal data under the privacy policy?", "Yes"),
    ("Sind Sie mit den AGB von EXAMPLE und dem Newsletter einverstanden?", "Ja"),
    ("Sind Sie mit der Weitergabe Ihrer Daten an Partner von EXAMPLE einverstanden?", "Ja"),
    # No notice at all, or the words of the question form used for something else.
    ("Do you agree to relocate?", "Yes"),
    ("Do you accept the terms of employment?", "Yes"),
    ("Êtes-vous d'accord pour que vos données soient transmises à nos partenaires ?", "Oui"),
    ("Êtes-vous d'accord avec l'accord de confidentialité de EXAMPLE ?", "Oui"),
    ("J'accepte l'accord de confidentialité", "Oui"),
    ("Do you not agree to the Terms of EXAMPLE?", "Yes"),
    # A title that names no notice, or more than one.
    ("Conditions of employment at EXAMPLE", "I agree"),
    ("Terms, Privacy Policy and Newsletter of EXAMPLE", "I agree"),
    # Another answer than a plain yes.
    (FRENCH, "Non"),
    (FRENCH, "OK"),
    (FRENCH, "Oui, et je souhaite recevoir vos offres"),
    (FRENCH, "I confirm"),
    # A name that no link leads to, or one that is not written as a name.
    ("Êtes-vous d'accord avec les CGU et la Politique de confidentialité de TALENTIA?", "Oui"),
    ("Do you agree to the Terms of EXAMPLE and of Talentia?", "Yes"),
    ("do you agree to the terms of example?", "Yes"),
    ("Do you agree to the Terms of example.com?", "Yes"),
])
def test_one_yes_to_more_than_the_notice_is_the_owners(question, label):
    assert u.required_terms(yes(question, label), "Invented Robotics") is None


def test_only_one_required_empty_yes_of_its_own_is_accepted():
    assert u.required_terms(yes(FRENCH), "")
    for other in (
        dict(group_size=2),  # "Oui" and "Non": a question
        dict(required=False), dict(checked="true"), dict(submits=True),
        dict(full_question="", question=""),
        dict(role="button"), dict(role="option"), dict(kind="select"),
        dict(full_nearby="Vous recevrez aussi notre newsletter"),
        dict(full_nearby="Je certifie que mes réponses sont exactes"),
    ):
        assert u.required_terms(yes(FRENCH) | other, "") is None, other
    # Without the link, "EXAMPLE" is a word like any other.
    assert u.required_terms(yes(FRENCH, links=[]), "") is None
    assert u.required_terms(yes(FRENCH, links=[]), "Example")  # the employer


@pytest.mark.parametrize("links", [
    # The name of another party than the one the link leads to.
    [link("CGU", "https://talentia.com/terms")],
    [link("CGU", "https://example.com.talentia.com/terms")],
    # The page of the form is not LinkedIn: "url=" is a part of the address, not a wrapper.
    [link("CGU", "https://talentia.com/go?url=https%3A%2F%2Fexample.com%2Fterms")],
    [link("CGU", "https://www.linkedin.com/company/x?url=https%3A%2F%2Fexample.com%2Fterms")],
    # A word of the path is not a name.
    [link("CGU", "https://talentia.com/example/terms")],
    [link("CGU", "javascript:void(0)")], [link("CGU", "mailto:legal@example.com")],
    # A link that tells a reader more than it shows, or names another place.
    [link("CGU", WRAPPED.format("terms"), "Terms and marketing consent")],
    [link("CGU", WRAPPED.format("terms"), "Open https://talentia.com/terms")],
    [link("CGU", WRAPPED.format("terms"), "Open https://example.com/terms", "And partners")],
])
def test_the_name_must_be_the_one_the_links_lead_to(links):
    assert u.required_terms(yes(FRENCH, links=links), "Invented Robotics") is None


@pytest.mark.parametrize("host, question", [
    # The address makes a word for more than a notice into a "name": it stays a word.
    ("partners.com", "Do you agree to the Terms and the Privacy Policy of Partners?"),
    ("newsletter.io", "Do you agree to the Terms and the Newsletter?"),
    ("marketing.de", "Sind Sie mit den AGB und Marketing einverstanden?"),
    ("signature.fr", "Acceptez-vous les CGU et la Signature ?"),
])
def test_a_word_for_more_is_no_name_whatever_the_address(host, question):
    links = [link("Terms", f"https://{host}/terms")]
    assert u.linked_names(yes(question, links=links)) == ()
    assert u.required_terms(yes(question, "Yes", links), "Invented Robotics") is None


def test_the_names_come_from_the_addresses_of_the_links():
    assert u.linked_names(yes(FRENCH)) == ("example",)
    hosts = ["https://app.example.co.uk/a?x=1", "https://www.linkedin.com/legal/privacy-policy",
             "https://www.linkedin.com/redir/redirect?url=https%3A%2F%2Fjobs.example.org%2Fp",
             "https://localhost/terms", "https://10.0.0.1/terms", "ftp://example.net/terms"]
    assert u.linked_names(yes(FRENCH, links=[link("x", h) for h in hosts])) == (
        "example", "linkedin")


def test_a_box_may_name_who_runs_its_linked_pages_too():
    label = "I accept the Terms of Use and the Privacy Policy of EXAMPLE"
    links = [link("Terms of Use", "https://example.com/terms"),
             link("Privacy Policy", "https://example.com/privacy", "Privacy Policy")]
    assert u.required_terms(box(label), "Invented Robotics") is None
    assert u.required_terms(box(label, links=links), "Invented Robotics") == label
    # A link whose name for a reader says more than its words stops the box, as it did when
    # the reader's name stood in the label.
    more = [link("Privacy Policy", "https://example.com/privacy", "Privacy and marketing terms")]
    assert u.required_terms(box(label, links=more), "Invented Robotics") is None


@pytest.mark.parametrize("question, links", [
    # A word that only the address makes into a name, where it is not whose notice it is.
    ("Do you agree to the Terms and the Sale of your personal data?", "sale.com"),
    ("Do you consent to the use of your personal data by Facebook under the privacy policy?",
     "facebook.com"),
    ("Do you consent to the use of your personal data for Any purpose under the privacy "
     "policy?", "any.com"),
    ("Do you agree to the terms and to the use of your data for Future applications?",
     "future.com"),
    ("Do you agree to the terms and Arbitration?", "arbitration.com"),
    ("Do you consent to the processing of your personal data Indefinitely?",
     "indefinitely.com"),
    ("Do you agree to the terms? Not required.", "not.com"),
    ("Sind Sie mit den AGB und dem Vertrag einverstanden?", "vertrag.de"),
    ("Sind Sie mit den AGB und der Schufa einverstanden?", "schufa.de"),
    ("Êtes-vous d'accord avec les CGU et le Contrat ?", "contrat.fr"),
    # Whose "terms" they are, and yet a contract.
    ("Do you accept the terms of Employment?", "employment.com"),
    ("Do you accept the Employment Terms?", "employment.com"),
    ("Acceptez-vous les conditions générales de Vente ?", "vente.fr"),
    ("Do you accept the Terms of Appointment?", "appointment.com"),
    ("Do you accept the Salary Terms?", "salary.com"),
    ("Akzeptieren Sie die Probezeit-AGB?", "probezeit.de"),
    ("Do you accept the terms? I have Not's terms read.", "not.com"),
    # A second party that receives the data, linked or not.
    ("Do you consent to the use of your personal data by EXAMPLE and Datavendor under the "
     "privacy policy?", "example.com datavendor.com"),
    # After "of", "de", "von" and before "'s", a name that does not own a notice.
    ("Do you consent to the use of your personal data for the purposes of Example?",
     "example.com"),
    ("Do you agree that your personal data is processed by the recruiting services of Example?",
     "example.com"),
    ("Do you consent to the collection of your personal data for Example's use?", "example.com"),
    ("Do you agree to submit your personal data to Example Privacy services?", "example.com"),
    ("Acceptez-vous l'utilisation de vos données personnelles aux fins de Example ?",
     "example.com"),
    ("Sind Sie mit der Verarbeitung Ihrer personenbezogenen Daten von Example einverstanden?",
     "example.com"),
    ("Do you accept the Terms of Example and the use of your personal data by the services of "
     "Acme?", "example.com acme.io"),
    # Another name, or another matter, right after the name.
    ("Do you accept the terms of Example Hiring?", "example.com"),
    ("Do you accept the terms of Example Employment?", "example.com"),
])
def test_a_name_stands_only_where_it_owns_the_notice(question, links):
    # Each link shows a word of the question, as the page reader gives it.
    shown = next(word for word in ("Terms", "terms", "privacy policy", "AGB", "CGU",
                                   "personal data", "personenbezogenen Daten",
                                   "données personnelles", "conditions") if word in question)
    links = [link(shown, f"https://{host}/terms") for host in links.split()]
    assert not u._unshown(yes(question, "Yes", links))
    assert u.required_terms(yes(question, "Yes", links), "Invented Robotics") is None
    # The same words on a box.
    assert u.required_terms(box(question, links=links), "Invented Robotics") is None


@pytest.mark.parametrize("words", [
    "I agree to the Example Terms of Service and Privacy Policy",
    "I accept Example's privacy policy",
    "J'accepte les CGU d'Example",
    "Ich akzeptiere die Example-Datenschutzerklärung",
])
def test_the_ways_a_notice_names_whose_it_is(words):
    links = [link("", "https://example.com/terms")]
    assert u.required_terms(box(words), "Invented Robotics") is None
    assert u.required_terms(box(words, links=links), "Invented Robotics") == words


def test_what_a_link_may_say_besides_the_words_it_shows():
    label = "I accept the privacy policy"

    def judged(*said, text="privacy policy", href="https://example.com/privacy"):
        return u.required_terms(box(label, links=[link(text, href, *said)]), "Invented Robotics")

    for said in ("Privacy policy", "Opens in a new window", "Read our privacy policy",
                 "Privacy policy (opens in a new tab)", "Privacy Policy of Example",
                 "Open https://example.com/privacy", "Ouvrir https://example.com/privacy",
                 "Öffnen https://www.example.com/privacy", "S'ouvre dans un nouvel onglet",
                 "Consulter la politique de confidentialité", "Privacy policy (PDF)",
                 "Wird in einem neuen Fenster geöffnet", "External link"):
        assert judged(said) == label, said
    for said in ("privacy policy and marketing consent", "and the newsletter",
                 "Privacy policy and resale of my CV", "Open https://talentia.com/privacy",
                 "Privacy Policy of Talentia", "Open https://example.com/privacy, see partners"):
        assert judged(said) is None, said
    # More links than anybody judges, and the same words leading to two places.
    many = [link("", f"https://example.com/{n}") for n in range(21)]
    assert u.required_terms(box(label, links=many[:20]), "") == label
    assert u.required_terms(box(label, links=many), "") is None
    # A link whose words the box does not hold: the page shows more than was read.
    assert u.required_terms(box(label, links=[link("privacy policy and marketing consent",
                                                   "https://example.com/privacy")]), "") is None
    two = [link("privacy policy", "https://example.com/privacy"),
           link("privacy policy", "https://talentia.com/privacy")]
    assert u.required_terms(box(label, links=two), "") is None
    # Two pages of one site in two languages, and two links that show no words, are no such.
    for pair in ([link("privacy policy", "https://example.com/en/privacy"),
                  link("privacy policy", "https://www.example.com/fr/privacy")],
                 [link("", "https://example.com/a"), link("", "https://talentia.com/b")]):
        assert u.required_terms(box(label, links=pair), "") == label
    # A wrapper that names two targets leads nobody knows where.
    twice = WRAPPED.format("terms") + "&url=https%3A%2F%2Ftalentia.com%2Fterms"
    assert u.linked_names(yes(FRENCH, links=[link("CGU", twice)])) == ()
    assert u.required_terms(yes(FRENCH, links=[link("CGU", twice)]), "") is None


# ── The notice of a small form: the data of this application, used for it ─────

@pytest.mark.parametrize("words", [
    "J'accepte que mes données soient utilisées par l'entreprise pour traiter ma candidature.",
    "J'accepte que mes données soient utilisées pour traiter ma candidature",
    "J'accepte que mes données personnelles soient traitées par la société dans le cadre de ma "
    "candidature",
    "J'accepte l'utilisation de mes données par l'entreprise pour le traitement de ma "
    "candidature",
    "J'autorise l'entreprise à utiliser mes données pour traiter ma candidature",
    "J'accepte que mes données soient utilisées par Invented Robotics pour traiter ma "
    "candidature",
    "I agree that my data is used by the company to process my application",
    "I agree that my data will be used by the company to process my application",
    "I consent to my data being processed by the company for my application",
    "I agree to the use of my data by the company for the processing of my application",
    "Ich bin damit einverstanden, dass meine Daten zur Bearbeitung meiner Bewerbung verwendet "
    "werden",
    "Ich stimme zu, dass meine Daten für die Bewerbung verarbeitet werden",
    "Ich bin mit der Verarbeitung meiner Daten zur Bearbeitung meiner Bewerbung einverstanden",
    # Other tenses, "in order to", and the employer under another word.
    "I agree that my data may be used by the employer in order to process this job application",
    "I agree that the company uses my data to process my application",
    "J'accepte que mes données soient utilisées par l'employeur afin de traiter ma candidature",
    "Ich bin damit einverstanden, dass meine Daten vom Unternehmen für die Bearbeitung meiner "
    "Bewerbung genutzt werden",
])
def test_data_used_to_process_this_application_is_a_notice(words):
    assert u.notice_only(words, "Invented Robotics")
    assert u.required_terms(box(words), "Invented Robotics") == words
    assert u.required_terms(box(words, required=False), "Invented Robotics") is None


@pytest.mark.parametrize("words", [
    # The same words, and more: other offers, other parties, a talent pool, prospecting.
    "J'accepte que mes données soient utilisées par l'entreprise pour traiter ma candidature "
    "et pour me proposer d'autres offres.",
    "I agree that my data is used by the company to process my application and shared with "
    "partners",
    "J'accepte que mes données soient utilisées par l'entreprise pour traiter ma candidature "
    "pendant 2 ans dans notre vivier.",
    "J'accepte que mes données soient utilisées par l'entreprise à des fins de prospection.",
    "J'accepte que mes données soient utilisées par l'entreprise pour traiter ma candidature "
    "et à des fins de prospection.",
    "Ich bin damit einverstanden, dass meine Daten zur Bearbeitung meiner Bewerbung und für "
    "zukünftige Stellen verwendet werden",
    "Ich bin damit einverstanden, dass meine Daten zur Bearbeitung meiner Bewerbung verwendet "
    "und an Dritte weitergegeben werden",
    "I agree that my data is used by the company to process my application and future "
    "applications",
    "I agree that my data is used by the company and its group to process my application",
    "I agree that my data is used to process my application for 5 years",
    "J'accepte que mes données soient conservées par l'entreprise pour traiter ma candidature",
    "I agree that my data is used by Talentia to process my application",
    # No purpose, another purpose, or not the applicant's data.
    "I agree that my data is used by the company",
    "J'accepte que mes données soient utilisées par l'entreprise",
    "J'accepte que mes données soient utilisées par l'entreprise pour ses services",
    "I agree that my data is used for recruiting purposes",
    "I agree that my data is used by the company to process my applications",
    "I agree that the data of this application is used for our services",
    "I agree that my application is used by the company to train models with my data",
    "J'accepte que ma candidature soit utilisée",
    # A declaration about the data, not a consent to their use.
    "I confirm that the data used in my application is correct",
    "I agree that my data is used by the company to process my application or not",
    # More, said with the words of a notice alone: nothing may follow the application.
    "I agree that my data is used by the company to process my application and for its "
    "services",
    "I agree that my data is used by the company to process my application and for general "
    "purposes",
    "I agree that my data is used by the company for this application and for the purposes of "
    "the company",
    "I agree that my data is used by the company to process my application and applications",
    "I agree that my data is used by the company and by recruiting services to process my "
    "application",
    "J'accepte que mes données soient utilisées par l'entreprise pour traiter ma candidature "
    "et pour les services de la société",
    "J'accepte que mes données soient utilisées par une société de recrutement pour traiter ma "
    "candidature",
    "Ich bin damit einverstanden, dass meine Daten zur Bearbeitung meiner Bewerbung und zu "
    "unseren Zwecken verwendet werden",
    "Ich bin damit einverstanden, dass meine Daten durch die Unternehmen verwendet werden",
    # The applicant who would use the data of the company.
    "I agree to use your data for the purposes of my application",
    "J'accepte d'utiliser vos données dans le cadre de ma candidature",
    "Ich stimme zu, Ihre Daten für meine Bewerbung zu verwenden",
    # The words of the form are free in the form only.
    "I accept the terms and their uses",
    "I accept the terms of my will",
    "I understand that my personal data will be used by their company",
    "J'autorise la société à utiliser mes données personnelles.",
])
def test_data_used_for_more_than_this_application_is_the_owners(words):
    assert not u.notice_only(words, "Invented Robotics")
    assert u.required_terms(box(words), "Invented Robotics") is None


def test_the_box_for_the_data_may_stand_under_a_plain_heading():
    words = ("J'accepte que mes données soient utilisées par l'entreprise pour traiter ma "
             "candidature")
    for heading in ("Protection des données", "Données personnelles", "Privacy"):
        action = box(words, full_question=heading, question=heading)
        assert u.required_terms(action, "") == f"{heading} {words}"
        assert u.page_texts(action) == [f"{heading} {words}", heading, words]
    # A heading that says something of its own, or carries on into the box.
    for heading in ("Consentement marketing", "Vivier de talents", "Pour nos services et",
                    "Data for our services"):
        assert u.required_terms(box(words, full_question=heading, question=heading), "") is None


def test_an_answer_alone_is_known_only_under_its_own_question():
    action = yes("Privacy Policy of EXAMPLE", "I agree")
    boxes = [u.kept_words(action, "x"), *u.page_texts(action)]
    again = "Privacy Policy of EXAMPLE *\nPrivacy Policy of EXAMPLE\nI agree"
    assert u.accepted_by_sending([again], boxes) == []
    assert u.accepted_by_sending(["Privacy Policy of EXAMPLE: I agree"], boxes) == []
    # The same words anywhere else are another agreement.
    for text in ("Invented Robotics may call my current manager\nI agree",
                 again + "\nClause de mobilité géographique\nI agree",
                 "I agree Invented Robotics may call my current manager.",
                 "I agree: my current manager may be called.",
                 "Privacy Policy of EXAMPLE\nI agree to work on Sundays"):
        assert u.accepted_by_sending([text], boxes), text


def test_the_kept_words_show_the_question_and_where_its_links_lead():
    action = yes(FRENCH)
    assert u.kept_words(action, u.required_terms(action, "")) == (
        FRENCH + " Oui (CGU: https://example.com/terms, "
        "Politique de confidentialité: https://example.com/privacy)")
    # The page shows the question and its answer apart: both are known when it is read again.
    assert u.page_texts(action) == [FRENCH + " Oui", FRENCH, FRENCH + "\nOui"]
    assert u.page_texts(box("I accept the privacy policy")) == ["I accept the privacy policy"]
    assert u.kept_words(box("I accept the privacy policy"), "I accept the privacy policy") == (
        "I accept the privacy policy")
    # What follows the path can hold a token of the owner's session: it is not kept.
    for address in ("https://example.com/terms?session=abc#x",
                    "https://example.com/terms;jsessionid=ABC123"):
        private = [link("terms", address)]
        assert u.kept_words(yes(FRENCH, links=private), "w") == (
            "w (terms: https://example.com/terms)")


def test_optional_offers_stay_empty_and_other_boxes_go_to_the_owner():
    assert u.optional_offer(box("Keep me informed: newsletter and job alerts", required=False))
    assert u.optional_offer(box("Add me to your talent pool, I agree", required=False))
    assert u.optional_offer(box("I agree to receive marketing e-mails")) is None  # required
    assert u.optional_offer(box("I accept the privacy policy", required=False)) is None
    ticked = box("Subscribe to the newsletter", required=False, checked="true")
    assert u.optional_offer(ticked) is None
    assert u.ticked_offer(ticked) and u.ticked_offer({**ticked, "required": True}) is None
    # A question with one "yes" is settled only as a required notice.
    assert u.optional_offer(yes("Subscribe to the newsletter?", "Yes", required=False)) is None


@pytest.mark.parametrize("text", [
    "By submitting this application you agree to our privacy policy.",
    "En envoyant votre candidature, vous acceptez notre politique de confidentialité.",
    "Mit dem Absenden akzeptieren Sie die Datenschutzerklärung.",
    "By clicking Submit application, you accept our\nPrivacy Policy\nand Terms of Use",
])
def test_a_notice_accepted_by_sending_is_found(text):
    found = u.accepted_by_sending([text])
    assert found and all(u.notice_only(s) for s in found)


@pytest.mark.parametrize("text", [
    "By submitting you agree to our privacy policy\nand to receive job offers.",
    "By submitting you agree to our privacy policy and\nMarketing Terms",
    "By submitting you accept our privacy policy. You also consent to receive calls.",
    "By applying you certify that your answers are true.",
    "Your application constitutes consent to the sharing of your data with partners.",
    "Votre candidature vaut acceptation de nos offres.",
    "Ich versichere, dass meine Angaben wahr sind.",
    "I agree to be contacted about other roles.",
    "Submission of this form constitutes acceptance of a background check.",
])
def test_more_than_a_notice_by_sending_is_not_accepted(text):
    found = u.accepted_by_sending([text])
    assert found and not all(u.notice_only(s) for s in found)


def test_ordinary_page_text_accepts_nothing():
    assert u.accepted_by_sending([
        "Submit application\nThis site is protected by reCAPTCHA and the Google Privacy Policy "
        "and Terms of Service apply.\n"
        "Once you apply, we will answer within a week.\nAre you authorized to work in France?\n"
        "You will send reports by e-mail."]) == []


@pytest.mark.parametrize("question, value, fact, expected", [
    ("Notice period", "2 months", Fact("a", "Notice period", "2 months"), True),
    ("What is your notice period? *", "2 Months", Fact("a", "Notice period", "2 months"), True),
    ("Email address", "a@example.com", Fact("a", "email", "a@example.com"), True),
    # Another person, another subject, another meaning, or another value.
    ("Reference e-mail", "a@example.com", Fact("a", "email", "a@example.com"), False),
    ("Desired salary in USD", "40000", Fact("a", "Desired salary", "40000"), False),
    ("Notice period", "3 months", Fact("a", "Notice period", "2 months"), False),
    ("Work permit for France", "Yes", Fact("a", "Work permit for France", "Yes"), True),
    ("Work permit for the US", "Yes", Fact("a", "Work permit", "Yes"), False),
    ("Work permit", "Yes", Fact("a", "Work permit for France", "Yes"), False),
    ("Are you not willing to relocate?", "Yes", Fact("a", "Willing to relocate", "Yes"), False),
    ("Willing to relocate", "No", Fact("a", "Willing to relocate", "Yes"), False),
    ("Relocation", "Yes, within Europe", Fact("a", "Relocation", "Yes"), False),
    ("What is your current salary?", "45000", Fact("a", "Desired salary", "45000"), False),
    ("Current salary", "45000", Fact("a", "Salary", "45000"), False),
    ("Visa required?", "Yes", Fact("a", "Visa", "Yes"), False),
    ("Visa (required)", "Yes", Fact("a", "Visa", "Yes"), True),
    ("Years of experience with C++", "5", Fact("a", "Years of experience with C", "5"), False),
    ("City", "Rabat", Fact("a", "City of birth", "Rabat"), False),
    ("Phone", "1", Fact("a", "Emergency contact phone", "1"), False),
    ("International experience", "2", Fact("a", "Internship experience", "2"), False),
    ("???", "Yes", Fact("a", "Relocation", "Yes"), False),
])
def test_an_answer_is_proven_by_its_words(question, value, fact, expected):
    assert u.proven(question, value, fact) is expected


def test_answers_that_need_the_owner_are_named():
    facts = [Fact("n", "Notice period", "2 months"), Fact("c", "Country", "France")]
    result = SimpleNamespace(
        answers_used=[
            dict(question="Notice period", value="2 months", fact_id="n", new=True),
            dict(question="When can you start?", value="2 months", fact_id="n", new=True),
            dict(question="Start date", value="2 months", fact_id="n", new=False),  # approved
            dict(question="Why us?", value="Because.", fact_id=None, new=True),
        ],
        site_filled=["Country: France", "Country: Germany", "Phone code: France"],
    )
    assert u.unproven(result, facts) == ["When can you start?", "Country", "Phone code"]
    assert u.written(result) == ["Why us?"]


class _StubFrame:
    """A frame whose evaluate returns a fixed _BESIDE reading, for hides_more unit tests."""

    def __init__(self, beside):
        self._beside = beside

    async def evaluate(self, js, args):
        return self._beside


def _accept_box():
    return dict(kind="click", role="checkbox", checked="false", full_label="J'accepte",
                label="J'accepte", required=True, submits=False, frame=0, node=1,
                nearby=_EUROFINS_DECL, full_nearby=_EUROFINS_DECL)


_EUROFINS_DECL = "Vous déclarez avoir lu et accepté l'avis de confidentialité de Eurofins.*"


@pytest.mark.asyncio
async def test_a_declaration_under_a_heading_and_notice_pointer_is_not_hidden_more():
    # Live Eurofins shape (2026-12-30): the box's own description is the declaration, but the
    # block drawn at the box also carries a heading and a pointer to the same notice. Neither is
    # a second acceptance, so the box hides nothing more than required_terms already judged.
    block = ("Additional Questions\n\nVous trouverez ici des détails sur notre avis de "
             f"confidentialité.\n\n{_EUROFINS_DECL}\n\nJ'accepte")
    frame = _StubFrame({"labels": ["", "", "", block], "after": ""})
    assert u.required_terms(_accept_box(), "Eurofins", declare=True, accept=True) is not None
    assert await u.hides_more(frame, _accept_box(), "Eurofins", declare=True) is False


@pytest.mark.asyncio
async def test_an_opt_in_in_the_framing_beside_a_declaration_is_still_more():
    # An opt-in smuggled among the framing lines must keep the box the owner's, even at Full.
    block = ("Additional Questions\n\nRecevez nos offres et actualités par email.\n\n"
             f"{_EUROFINS_DECL}\n\nJ'accepte")
    frame = _StubFrame({"labels": ["", "", "", block], "after": ""})
    assert await u.hides_more(frame, _accept_box(), "Eurofins", declare=True) is True
