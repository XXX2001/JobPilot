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


def test_optional_offers_stay_empty_and_other_boxes_go_to_the_owner():
    assert u.optional_offer(box("Keep me informed: newsletter and job alerts", required=False))
    assert u.optional_offer(box("Add me to your talent pool, I agree", required=False))
    assert u.optional_offer(box("I agree to receive marketing e-mails")) is None  # required
    assert u.optional_offer(box("I accept the privacy policy", required=False)) is None
    ticked = box("Subscribe to the newsletter", required=False, checked="true")
    assert u.optional_offer(ticked) is None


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
        "and Terms of Service apply.\nBy clicking Accept you agree to the use of cookies.\n"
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
