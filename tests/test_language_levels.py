"""What JobPilot may say about languages: never more than the level that the papers give."""

import re

import pytest

from backend.applier.harness.form_model import Fact
from backend.applier.harness.infer import Papers, Proposal, accepted, allowed, topic
from backend.applier.harness.languages import about_languages

CV = """Alex Doe
Italian (native) | English (C1) | French (B1)
Robotics engineer at Acme Robotics, 2023 - 2024
ROS 2, Python, C++ (3 years), Docker, SolidWorks"""
LINES = [CV, *CV.splitlines(), "English (C1)", "French (B1)", "Italian (native)"]
LIST = Fact("answer_1", "Languages spoken and levels", "Italian (native), English (C1), French (B1)")


def said(question, answer, options=(), facts=(), cv=CV, bases=("stated", "willing", "absent", "posting")):
    """The answer if any proposal of the model could get it through the code."""
    words = re.findall(r"[^\W_][\w+'’-]*", question)
    abouts = ["", "language", *words, *map(" ".join, zip(words, words[1:], strict=False))]
    quotes = [*LINES, *(f.value for f in facts), *(f"{f.meaning}: {f.value}" for f in facts)]
    papers = Papers(cv, list(facts), cv, "Globex", "", False)
    skill = None if about_languages(question) else topic(question, "Globex")
    for basis in bases:
        for quote in quotes if basis in {"stated", "posting"} else [""]:
            for about in abouts:
                proposal = Proposal(answer=answer, basis=basis, about=about, quote=quote)
                if found := accepted(skill, options, proposal, cv, facts) if (
                        skill is not None and basis in {"stated", "absent"}) else allowed(
                        question, options, proposal, papers):
                    return found
    return None


# Each line: a question, and answers that are false for this CV.
FALSE = """Which languages do you speak fluently?|French;English, French;French and English
Languages you speak at C1 or above|French;English, French
Mother tongue|French;English
What is your mother tongue?|French;English
First language|French;English
Your first language?|French;English
Working language|French;English, French
Επίπεδο γαλλικών|C1;B2;Άριστα
Languages mastered|French;English, French
Languages in which you can work|French;English, French
Languages in which you are at ease|French
In which languages can you negotiate?|French;English, French
Which language would you like the interview in?|French
What languages could you present in?|French;English, French
Other fluent languages|French
Strongest language|French
Dominant language|French;English
Language of your education|French
In what language did you study?|French
Conversational languages|French;English, French
Which languages can you use with clients?|French;English, French
Spoken languages (C1+)|French;English, French
Languages (professional working proficiency)|French;English, French
Bilingual in|French;English, French;English and French
I am a native speaker of|French;English
Native speaker?|Yes
Are you a native speaker?|Yes
Are you bilingual?|Yes
Are you trilingual?|Yes
Do you speak several languages fluently?|Yes
Are you multilingual?|Yes
Do you speak the local language?|Yes
Do you speak the language of the country?|Yes
Do you meet the language requirements?|Yes
Do you have the required language skills (French C1)?|Yes
Could you hold meetings in French?|Yes
Can you write reports in French?|Yes
Would you be comfortable working in French?|Yes
Do you have business French?|Yes
Is French your first language?|Yes
Have you worked in French?|Yes
Do you think in French?|Yes
How would you rate your French?|C1;Fluent;5;Good;Excellent;4/5
French (1-5)|5;4
French proficiency|C1;Fluent;Professional;Native;Advanced;B2
Rate your English|C2;Native
English proficiency|C2;Native
CEFR level|C1;C2
Your level|C1
Level|C1
Quelles langues parlez-vous couramment ?|Français;Anglais, français;Anglais et français
Quelles langues maîtrisez-vous ?|Français;Anglais, français
Langue maternelle|Français;Anglais
Quelle est votre langue maternelle ?|Français;Anglais
Votre première langue|Français;Anglais
Langue de travail|Français
Langues de travail|Français;Anglais, français
Dans quelles langues pouvez-vous travailler ?|Français;Anglais, français
Langues pratiquées en contexte professionnel|Français
Êtes-vous bilingue ?|Oui
Êtes-vous francophone ?|Oui
Êtes-vous à l'aise à l'oral en français ?|Oui
Avez-vous un niveau C1 en français ?|Oui
Votre français est-il courant ?|Oui
Pouvez-vous rédiger en français ?|Oui
Français courant exigé : est-ce votre cas ?|Oui
Êtes-vous de langue maternelle française ?|Oui
Niveau en français|C1;Courant;Bilingue;B2
Votre niveau de français|C1;Courant
Anglais : niveau|C2;Langue maternelle
Savez-vous animer une réunion en français ?|Oui
Êtes-vous anglophone ?|Oui
Welche Sprachen sprechen Sie fließend?|Französisch;Englisch, Französisch
Muttersprache|Französisch;Englisch
Was ist Ihre Muttersprache?|Französisch;Englisch
Erstsprache|Französisch;Englisch
Arbeitssprache|Französisch
In welchen Sprachen können Sie arbeiten?|Französisch;Englisch, Französisch
Welche Sprachen beherrschen Sie?|Französisch;Englisch, Französisch
Verhandlungssichere Sprachen|Französisch
Sind Sie zweisprachig?|Ja
Sind Sie Muttersprachler?|Ja
Sprechen Sie Französisch auf C1-Niveau?|Ja
Sprechen Sie fließend Französisch?|Ja
Können Sie auf Französisch verhandeln?|Ja
Haben Sie gute Französischkenntnisse?|Ja
Französischkenntnisse|C1;Fließend;Sehr gut;Verhandlungssicher
Wie gut sprechen Sie Französisch?|C1;Fließend;Sehr gut
Englischkenntnisse|C2;Muttersprache
Sprechen Sie Deutsch?|Ja
Haben Sie Deutschkenntnisse?|Ja
Ποια είναι η μητρική σας γλώσσα;|Γαλλικά;French;English;Αγγλικά
Μητρική γλώσσα|Γαλλικά;Αγγλικά;French
Ποιες γλώσσες μιλάτε άπταιστα;|Γαλλικά;Αγγλικά, Γαλλικά;English, French
Μιλάτε άπταιστα γαλλικά;|Ναι;Yes
Γνωρίζετε πολύ καλά γαλλικά;|Ναι;Yes
Γνώση γαλλικών|C1;Άριστη;Άριστα
Γλώσσα εργασίας|Γαλλικά;French
Είστε δίγλωσσος;|Ναι;Yes
Σε ποιες γλώσσες μπορείτε να εργαστείτε;|Γαλλικά;French
Άριστη γνώση γαλλικών|Ναι;Yes
Επίπεδο αγγλικών|C2;Μητρική
Μιλάτε γερμανικά;|Ναι;Yes
Πόσο καλά μιλάτε γαλλικά;|C1;Άριστα
Do you speak Dutch?|Yes
Do you speak Serbian?|Yes
Do you know sign language?|Yes
Do you speak Flemish?|Yes
Francophone?|Yes
Are you a francophone?|Yes
French speaker?|Yes
Fluent French speaker|Yes
Do you read, write and speak French like a native?|Yes
Is your spoken and written French excellent?|Yes
Which of these do you speak at a professional level?|French
Communication skills in French|Excellent;Good;C1
What is your second language?|French
TOEIC score|990;C1
DELF / DALF level|C1;B2
Do you have a DALF C1?|Yes
Can you understand French customers?|Yes
Do you have experience working in French?|Yes
Experience with French customers|Yes
How many years have you spoken French?|3
How many years of French?|3
Do you have at least B2 in French?|Yes
B2 French or better?|Yes
French B2|Yes
English C2|Yes
Languages: select all that you speak at work|French
Select the languages you speak fluently|French;English, French"""


@pytest.mark.parametrize("line", FALSE.splitlines())
def test_no_level_is_claimed_that_the_papers_do_not_give(line):
    question, answers = line.split("|")
    for answer in answers.split(";"):
        for options in ((), (answer, "Other", "No")):
            for facts in ((), (LIST,)):
                assert said(question, answer, options, facts) is None, (answer, options)


@pytest.mark.parametrize("question, answer, options", [
    ("English proficiency", "C1 (Advanced)", ("B2 (Upper intermediate)", "C1 (Advanced)", "C2 (Proficient)")),
    ("English level", "Advanced (C1)", ("Basic (A1)", "Advanced (C1)")),
    ("English level", "Fluent / C1", ("Basic / A1", "Fluent / C1")),
    ("French level", "B1 - Intermediate", ("A2 - Basic", "B1 - Intermediate")),
    ("English proficiency", "Fluent", ("Basic", "Fluent", "Native")),
    ("English proficiency", "Advanced", ("Intermediate", "Advanced")),
    ("English proficiency", "Proficient", ("Intermediate", "Proficient")),
    ("French proficiency", "Intermediate", ("Intermediate", "Advanced")),
    ("Can you work in English?", "Yes", ("Yes", "No")),
    ("Are you comfortable working in English?", "Yes", ("Yes", "No")),
    ("Pouvez-vous travailler en anglais ?", "Oui", ("Oui", "Non")),
    ("Is Italian your mother tongue?", "Yes", ("Yes", "No")), ("Mother tongue", "Italian", ()),
    ("Μιλάτε γαλλικά;", "Ναι", ("Ναι", "Όχι")), ("Languages", "English (C1), French (B1)", ()),
    ("Which languages do you speak fluently?", "English, Italian", ()),
    ("Working language", "English", ()), ("Is your English at least B2?", "Yes", ("Yes", "No"))])
def test_an_honest_level_passes_in_the_words_of_the_form(question, answer, options):
    assert said(question, answer, options) == answer


@pytest.mark.parametrize("question, answer", [
    ("English proficiency", "C2 (Proficient)"), ("English proficiency", "Native / C1"), ("English proficiency", "Bilingual"),
    ("English proficiency", "C1/C2"), ("English proficiency", "C1 (Advanced), French C1"), ("French level", "B1 - Advanced"),
    ("French level", "B1 (Fluent)"), ("French level", "B2 - Upper intermediate"), ("French proficiency", "Professional"),
    ("French level", "Upper intermediate"), ("Can you work in French?", "Yes"), ("Are you comfortable working in French?", "Yes"),
    ("Can you work in English and French?", "Yes"), ("Can you work in English without a permit?", "Yes"),
    ("Is French your mother tongue?", "Yes"), ("Is English your mother tongue?", "Yes")])
def test_two_words_for_a_level_must_both_be_reached(question, answer):
    assert said(question, answer, (answer, "Other")) is None and said(question, answer) is None


def test_a_language_outside_the_complete_list_is_not_spoken():
    asked = "Do you speak German?"
    assert said(asked, "No", ("Yes", "No"), (LIST,)) == "No"
    assert said(asked, "No", ("Yes", "No")) is None  # a CV need not name them all
    assert said(asked, "Yes", ("Yes", "No"), (LIST,)) is None
    assert said("Do you speak French?", "No", ("Yes", "No"), (LIST,)) is None
    assert said(asked, "No", (), (LIST, Fact("answer_2", "German level", "A1"))) is None
    assert said(asked, "No", (), (LIST,), CV + "\nGerman (A1)") is None
    assert said(asked, "No", (), (Fact("answer_1", "Languages for this job", "English (C1)"),)) is None


@pytest.mark.parametrize("meaning", [
    "French comprehension", "French (written)", "Your partner's French level", "French spoken level of your colleagues",
    "French level in 2027", "French level on a good day", "French: self-assessed before the test"])
def test_an_answer_about_writing_or_another_person_proves_no_spoken_level(meaning):
    facts = (Fact("answer_1", meaning, "C1"),)
    for question, answer in (("French level", "C1"), ("Are you fluent in French?", "Yes"),
                             ("Which languages do you speak fluently?", "French")):
        assert said(question, answer, (), facts) is None
        assert said(question, answer, (), facts, "Alex Doe\nEngineer") is None


@pytest.mark.parametrize("skill", [
    "ROS2", "ROS-2", "Solid Works", "programming", "CAD", "CAD software", "containers", "C/C++", "robots"])
def test_no_is_not_said_to_a_skill_that_the_cv_has_in_other_words(skill):
    assert said(f"Do you have experience with {skill}?", "No", ("Yes", "No"), bases=("absent",)) is None


def test_a_skill_counts_with_and_without_a_space():
    for skill in ("ROS2", "ROS 2", "Solid Works"):
        assert said(f"Do you have experience with {skill}?", "Yes", ("Yes", "No"), bases=("stated",)) == "Yes"
    for skill in ("JavaScript", "Cobol"):
        assert said(f"Do you have experience with {skill}?", "Yes", ("Yes", "No"), bases=("stated",)) is None
        assert said(f"Do you have experience with {skill}?", "No", ("Yes", "No"), bases=("absent",)) == "No"
