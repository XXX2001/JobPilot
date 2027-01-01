"""What an employer's mail says, from its sender, subject and preview line. No model."""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

# Sender domain (or fragment) → ATS vendor name. Matches use a *contains* test
# so tenant-scoped Workday hosts like "careers.acme.myworkday.com" still hit.
ATS_DOMAINS: dict[str, str] = {
    "greenhouse-mail.io": "greenhouse",
    "greenhouse.io": "greenhouse",
    "hire.lever.co": "lever",
    "jobs.lever.co": "lever",
    "myworkday.com": "workday",
    "myworkdayjobs.com": "workday",
    "ashbyhq.com": "ashby",
    "workablemail.com": "workable",
    "workable.com": "workable",
    "smartrecruiters.com": "smartrecruiters",
    "taleo.net": "taleo",
    "icims.com": "icims",
    "bamboohr.com": "bamboohr",
}

# Newsletters / job-board digests we should never escalate.
NOISE_DOMAINS: tuple[str, ...] = (
    "newsletter@indeed.com",
    "linkedin-jobs@linkedin.com",
    "alerts@glassdoor.com",
)

REJECTION_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\bnot moving forward\b",
        r"\bunfortunately\b.*\b(decided|chosen)\b",
        r"\bdecided to (proceed|move forward) with other\b",
        r"\bregret(fully)? (to )?inform(ing)?\b",
        r"\bnot (the )?right fit\b",
        r"\bwon't be moving forward\b",
        r"\b(?:decided|chosen|chose) not to (?:move forward|proceed|progress)\b",
        r"\b(?:will not|won't|are not|not) be (?:proceeding|progressing|moving forward)\b",
    ]
]
# An optional adverb follows the auxiliary, never "pas": "pas encore" is pending.
_ADVERB = r"(?:\w+\s+)?"
# "ne pouvons donner suite qu'aux ..." and "... à toutes les candidatures" are general notices.
_SUITE = (
    r"(?:donner|réserver) (?:(?:une|de) )?suite\b"
    r"(?!(?: favorable)? (?:qu['e]|à tou(?:te)?s les))"
)
_FRENCH_REJECTION_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        rf"\bn'(?:a|ont)\s+{_ADVERB}pas (?:été|pu être) (?:retenue?s?|sélectionnée?s?)\b",
        rf"\bn'(?:a|ont)\s+{_ADVERB}pas retenu (?:toute )?notre attention\b",
        rf"\bn'est\s+{_ADVERB}pas retenue?\b",
        rf"\bn'avons\s+{_ADVERB}pas (?:pu )?(?:retenue?|retenir)\b",
        rf"\bne (?:pouvons|pourrons|souhaitons)\s+{_ADVERB}(?:pas )?(?:y )?{_SUITE}",
        rf"\bne donnerons\s+{_ADVERB}pas (?:(?:une|de) )?suite\b",
        rf"\bne (?:pas (?:pouvoir )?|pouvoir )(?:y )?{_SUITE}",
        r"\bne pas (?:pouvoir )?retenir (?:votre|ta)\b",
        rf"\bne (?:pouvons|pourrons|sommes)\s+{_ADVERB}pas (?:en mesure de )?"
        r"vous (?:proposer|accorder) (?:d'|un )entretien\b(?! (?:avant|d'ici|cette semaine"
        r"|ce jour))",
        r"\b(?:avons|a) (?:retenu|choisi|sélectionné) (?:un |une |d')autres? (?:candidat"
        r"|candidature|profil)",
        r"\bcandidature (?:est|a (?:malheureusement )?été) (?:refusée|rejetée)\b",
        r"\b(?:avons le|sommes au|ai le|suis au) regret (?:de\b|d')",
    ]
]
_FRENCH_CONDITION = re.compile(
    r"\b(?:sans (?:aucune? )?(?:réponse|retour|nouvelles?)|"
    r"(?:en l'absence|à défaut|faute) de (?:réponse|retour|nouvelles?)|"
    r"si vous n'avez (?:pas|reçu)|si vous ne recevez|(?:passé|au-delà de) ce délai|"
    r"considérer que)\b",
    re.IGNORECASE,
)
# The rejection wording sits in a conditional clause: "Si votre candidature n'est pas
# retenue, ...". Only that clause counts: "Même si votre profil est intéressant, nous
# n'avons pas retenu votre candidature" is a rejection. A short aside such as
# "si, après étude, votre candidature ..." does not end the clause.
_FRENCH_CONDITIONAL_CLAUSE = re.compile(
    r"\b(?:si|s'ils?|(?:cas|hypothèse|éventualité) où|lorsqu(?:e|'\w+)|quand|"
    r"dont (?:la candidature|le profil))\b"
    r"(?:(?:\s+[\w'-]+){0,2}\s*,[^,]*,)?(?:(?!\bmais\b)[^,])*$",
    re.IGNORECASE,
)


def _french_rejection(sentence: str) -> bool:
    if _FRENCH_CONDITION.search(sentence):
        return False
    return any(
        not _FRENCH_CONDITIONAL_CLAUSE.search(sentence[: match.start()])
        for pattern in _FRENCH_REJECTION_PATTERNS
        for match in pattern.finditer(sentence)
    )


INTERVIEW_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\binterview\b.*\b(invitation|invite|scheduling)\b",
        r"\b(invitation|invite)\b.*\binterview\b",
        r"\bnext step(s)?\b.*\b(call|chat|conversation)\b",
        r"\b(would|are) you available\b",
        r"\bcalendly\.com\b",
        r"\bsavvycal\.com\b",
        r"\bcal\.com\b",
    ]
]
OFFER_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"\boffer letter\b",
        r"\bcompensation (package|details)\b",
        r"\bpleased to extend\b",
        r"\bwelcome aboard\b",
    ]
]

# "un premier entretien", "un entretien": an "éventuel entretien" is deliberately not read.
_TALK = (
    r"(?:un |une |l'|votre |cet )"
    r"(?:premier |première |court |nouvel |prochain |second |deuxième )?"
)
_AVAILABLE = (
    r"\b(?:vos (?:prochaines )?(?:disponibilités|créneaux)|(?:êtes|seriez)-vous disponible|"
    r"vous (?:êtes|seriez) disponible)\b"
)
_FRENCH_INTERVIEW = re.compile(
    rf"\bvous (?:inviter|invitons|invite|convier|convions|convie|proposer|proposons|propose) "
    rf"(?:à )?{_TALK}entretien\b"
    rf"|\bconfirmer votre (?:présence|disponibilité) (?:à|pour) {_TALK}entretien\b"
    r"|\bvous recevoir (?:[\w'-]+ ){0,5}(?:en|pour un|lors d'un) entretien\b"
    rf"|\b(?:convocation|invitation) (?:à )?(?:{_TALK})?entretien\b"
    rf"|\b(?:planifier|fixer|convenir|organiser|programmer) (?:d')?{_TALK}entretien\b"
    rf"|{_AVAILABLE}.*\bentretien\b|\bpour {_TALK}entretien\b.*{_AVAILABLE}"
    r"|\bentretien(?: (?:téléphonique|technique|vidéo|rh|en visio(?:conférence)?|en présentiel"
    r"|de recrutement|d'embauche))? (?:est (?:bien )?(?:confirmé|prévu|fixé|planifié)|aura lieu)\b"
    r"|\bvotre (?:candidature|profil) (?:est|a (?:bien )?été) (?:retenue?|sélectionnée?) "
    r"pour (?:un|passer un|la suite|un premier) (?:entretien|du processus)\b",
    re.IGNORECASE,
)
# A bank or a garage also writes these: they count only in a mail about an application.
_FRENCH_MEETING = re.compile(
    r"\b(?:souhaitons|souhaite|souhait de|souhaiterions|aimerions|aimerais|serions (?:ravis"
    r"|heureux) de|"
    r"serais (?:ravie?|heureu(?:x|se)) de) vous rencontrer\b"
    rf"|\b(?:planifier|fixer|convenir|organiser|programmer|proposer|proposons"
    rf"|propose) (?:d')?{_TALK}"
    r"(?:rendez-vous|échange|appel|visio)\b"
    rf"|{_AVAILABLE}.*\b(?:échange|échanger|visio|appel|rendez-vous)\b"
    rf"|\bpour {_TALK}(?:échange|visio|appel|rendez-vous)\b.*{_AVAILABLE}",
    re.IGNORECASE,
)
_APPLICATION_CONTEXT = re.compile(
    r"\b(?:candidatures?|candidat|postulé|recrutement|recruteu(?:r|se)|embauche|entretien|"
    r"votre (?:profil|cv)|(?:le|du|au|ce) poste)\b",
    re.IGNORECASE,
)
_FRENCH_OFFER = re.compile(
    r"\b(?:promesse|proposition|offre) d'embauche\b|\blettre d'engagement\b"
    r"|\b(?:plaisir|heureux|heureuse|ravie?s?) de vous (?:proposer|offrir) (?:le|ce|un) poste\b"
    r"|\bvotre candidature (?:est|a (?:bien )?été) (?:acceptée|retenue) pour (?:le|ce) poste\b",
    re.IGNORECASE,
)
# The mail describes what happens to selected candidates, not a decision about this one.
_FRENCH_HYPOTHESIS = re.compile(
    r"\ben cas (?:de (?:pré)?sélection|de (?:retour|réponse|suite|avis) (?:favorable|positi(?:f"
    r"|ve))|d'intérêt)"
    r"|\b(?:le cas échéant|dans le cas où|au cas où|à condition|sous réserve (?:que|de (?:la "
    r"|votre )?sélection))\b"
    r"|\bsi\b(?:\s*,[^,]*,)?\s+(?:(?:votre|ton) (?:profil|candidature|dossier|parcours"
    r"|expérience|cv)"
    r"|vous (?:êtes|étiez) (?:pré)?(?:retenu|sélectionné))"
    r"|\b(?:lorsque|quand|une fois|dès que|après) (?:que )?(?:votre|la|l'|sélection)"
    # "Après étude de votre dossier, nous vous invitons": only a later decision is a hypothesis.
    r"|\baprès (?:étude|analyse|examen)\b(?!.*\b(?:invitons|invite|proposons|propose|souhaitons|"
    r"souhaite|souhaiterions|aimerions|avons|convions)\b)"
    r"|\b(?:processus|étapes?)\b.*\b(?:comprend|comporte|prévoit|consiste)\b"
    r"(?!.*\bnous vous (?:invitons|proposons|convions)\b)"
    r"|\b(?:guide pratique|comment (?:planifier|préparer|réussir))\b|\b(?:conseils"
    r"|astuces)\b.*\bentretien\b"
    r"|\b(?:candidats?|profils?|candidatures) (?:\w+ )?(?:retenus|sélectionnés|retenues"
    r"|sélectionnées|correspondant)\b"
    r"|\bchaque candidat\b|\bannulé"
    r"|\bentretien (?:de |du |des )(?:votre |vos |la |l'|notre )?(?:véhicule|voiture|chaudière|"
    r"moto|garage|locaux|bâtiments?|machines?|équipements?|espaces verts|jardin|installations?|"
    r"climatisation|logement)\b",
    re.IGNORECASE,
)
# "Entretien" is also the maintenance of a thing, anywhere in the sentence.
_MAINTENANCE = re.compile(
    r"\b(?:garage|garagiste|moto|véhicule|voiture|vélo|chaudière|chauffage|climatisation|ascenseur|"
    r"vidange|révision|plombier|jardinier|toiture|piscine)\b", re.IGNORECASE,
)
# Read only in the clause of the wording: "N'hésitez pas à ..." and "Nous n'avons pas pu
# vous joindre, nous vous proposons un entretien" are still invitations.
_FRENCH_NEGATED = re.compile(
    r"\b(?:ne|pas|jamais|aucune?|sans|éventuel(?:le)?|pourrons|pourrez|pourrait|pourra"
    r"|recevrez)\b|\bn'",
    re.IGNORECASE,
)
_NOT_A_NEGATION = re.compile(r"\bn'hésite(?:z|r)? (?:surtout )?pas\b", re.IGNORECASE)
_FRENCH_OFFER_CONDITION = re.compile(r"\b(?:si|serions|serait)\b", re.IGNORECASE)


def _french_positive(sentence: str, pattern: re.Pattern[str]) -> bool:
    if _FRENCH_HYPOTHESIS.search(sentence):
        return False
    if _MAINTENANCE.search(sentence) and not re.search(
        r"\b(?:candidature|poste|recrutement|embauche)\b", sentence, re.IGNORECASE
    ):
        return False
    for match in pattern.finditer(sentence):
        clause = re.split(r"[,:]| et | mais ", sentence[: match.start()])[-1]
        denied_after = re.match(r"\s*(?:n'|ne )", sentence[match.end() :], re.IGNORECASE)
        if not denied_after and not _FRENCH_NEGATED.search(_NOT_A_NEGATION.sub("", clause)):
            return True
    return False


# "Nous souhaiterions échanger avec vous. Quelles sont vos disponibilités ?"
_WANTS_TO_TALK = re.compile(
    r"\b(?:souhait\w+|aimer\w+|serai\w* (?:ravi|heureu)\w*(?: de| d')?|voudr\w+) (?:pouvoir )?"
    r"(?:échanger|discuter|m'entretenir|nous entretenir) avec vous\b", re.IGNORECASE,
)
_AVAILABILITY = re.compile(_AVAILABLE, re.IGNORECASE)


def _asks_for_a_talk(sentences: list[str]) -> bool:
    return any(
        _french_positive(first, _WANTS_TO_TALK) and _french_positive(second, _AVAILABILITY)
        for first, second in pairwise(sentences)
    )


_EVIDENCE = re.compile(
    r"\b(?:candidatures?|candidate?s?|candidacy|applications?|applied|applying|applicants?|postulé|"
    r"recrut\w*|recruit\w*|hiring|embauche|entretien d'embauche|job|position|role|"
    r"(?:le|du|au|ce|un|votre) poste|votre (?:profil|cv|parcours)|your (?:profile|resume|cv)"
    r"|interview)\b",
    re.IGNORECASE,
)
_INVITATION = re.compile(
    r"\b(?:invitation|convocation|inviter|invitons|invite|convi\w+) (?:à )?(?:un |l'"
    r"|votre )?(?:\w+ )?entretien\b"
    r"|\bentretien (?:technique|téléphonique|vidéo|rh|en visio\w*|en présentiel)\b"
    r"|\blettre d'engagement\b|\boffer letter\b", re.IGNORECASE,
)
_JOB_ADVERT = re.compile(
    r"\b(?:nouvelles? offres?|new jobs?|job alert|alerte emploi|offres? d'emploi|jobs? for you)\b",
    re.IGNORECASE,
)


def _plain(text: str | None) -> str:
    text = unicodedata.normalize("NFC", html.unescape(text or ""))
    return re.sub(r"\s+", " ", text.replace("\u2019", "'").replace("\u02bc", "'")).strip()


def about_an_application(from_address: str, subject: str | None, snippet: str | None) -> bool:
    """Whether a mail shows evidence of an application, before it may ring the phone.

    The category is only a label: "Are you available tonight for dinner?" and a garage's
    "entretien" also get one.
    """
    text = f"{_plain(subject)} ; {_plain(snippet)}"
    return not _JOB_ADVERT.search(text) and (
        _vendor_for(from_address) is not None
        or _EVIDENCE.search(text) is not None
        or (_INVITATION.search(text) is not None and not _MAINTENANCE.search(text))
    )


# The employer asks the applicant for something before it goes on.
_INFO_REQUEST = re.compile(
    r"\b(?:need|needs|require|requires|requesting|request|missing|provide|send us|submit|upload)\b"
    r".{0,60}\b(?:additional|further|more|missing|following) (?:information|details|documents?)\b"
    r"|\b(?:additional|further|more|missing) (?:information|details|documents?)\b.{0,40}"
    r"\b(?:needed|required|requested)\b"
    r"|\b(?:please|kindly) (?:complete|finish|fill (?:in|out))\b.{0,60}"
    r"\b(?:application|assessment|questionnaire|form|test)\b"
    r"|\b(?:please|kindly) take (?:the|our|this|a|an)\b.{0,40}"
    r"\b(?:assessment|questionnaire|test)\b"
    r"|\byour application is (?:incomplete|not (?:yet )?complete)\b"
    r"|\b(?:complete|finish|finalise|finalize) your application\b"
    r"|\b(?:fournir|transmettre|envoyer|adresser|joindre|besoin|manque|nécessite|demandons)\b"
    r".{0,60}\b(?:informations?|pièces?|documents?|éléments?) (?:complémentaires?|manquante?s?"
    r"|supplémentaires?)\b"
    r"|\b(?:informations?|pièces?|documents?|éléments?) (?:complémentaires?|manquante?s?"
    r"|supplémentaires?) (?:sont |est )?"
    r"(?:nécessaires?|requis(?:e|es)?|demandée?s?|attendue?s?)\b"
    r"|\b(?:merci|prions|invitons à|demandons) (?:de |d')(?:bien vouloir )?(?:compléter|fournir|"
    r"nous (?:faire parvenir|transmettre|envoyer|adresser)|remplir|finaliser|passer)\b.{0,60}"
    r"\b(?:candidature|dossier|profil|formulaire|questionnaire|test|évaluation|cv|"
    r"informations?|documents?|pièces?|éléments?)\b"
    r"|\bvotre (?:candidature|dossier) est incompl(?:ète|et)\b"
    r"|\b(?:compléter|finaliser) votre (?:candidature|dossier|profil)\b",
    re.IGNORECASE,
)
# "If you need more information, write to us" offers help, and "we will write if we need
# more" asks for nothing yet.
_OFFER_OF_HELP = re.compile(
    r"\b(?:if|should|in case|once|when|whether) (?:you|we|they|it|any|further|more)\b"
    r"|\bfor (?:more|further) (?:information|details)\b"
    r"|\b(?:si|lorsque|quand|dès que) (?:vous|nous|des|d')|\ble cas échéant\b"
    r"|\ben cas de (?:besoin|nécessité)\b"
    r"|\bpour (?:toute|plus d'|de plus amples|tout) \w+", re.IGNORECASE,
)
# "We'd love to schedule a call": an invitation, when the mail is about an application.
_ARRANGES_A_TALK = re.compile(
    r"\b(?:schedule|set up|arrange|book|organi[sz]e|plan) (?:a|an|your|the|some)\b.{0,25}"
    r"\b(?:call|interview|conversation|chat|meeting)\b", re.IGNORECASE,
)
# The employer or its system says that the application arrived.
_CONFIRMATION = re.compile(
    r"\b(?:we|we've|we have|has been|have) (?:successfully |now )?received your application\b"
    r"|\bthank(?:s| you) for (?:applying|your application|submitting your application)\b"
    r"|\byour application (?:has been|was|is) (?:successfully )?(?:received|submitted|sent)\b"
    r"|\bapplication (?:received|submitted|confirmation)\b"
    r"|\b(?:avons|ai) bien reçu votre (?:candidature|dossier)\b"
    r"|\bvotre candidature (?:a|nous a) (?:bien )?été (?:reçue|enregistrée|envoyée|transmise|"
    r"prise en compte)\b|\bvotre candidature nous est bien parvenue\b"
    r"|\b(?:accusé de réception|confirmation) de (?:votre |ta )?candidature\b"
    r"|\b(?:merci|remercions) (?:d'avoir postulé|pour votre candidature|de votre candidature)\b"
    r"|\bcandidature (?:bien )?(?:reçue|enregistrée|envoyée)\b",
    re.IGNORECASE,
)
# A preview that thanks and then turns: the decision is in the part that the list cuts off.
_DECISION_FOLLOWS = re.compile(
    r"\b(?:after careful|carefully) (?:consideration|review|reviewed|considered)\b"
    r"|\b(?:however|unfortunately|malheureusement|toutefois|néanmoins|cependant)\b"
    r"|\b(?:will not|won't|not be|unable to|no longer|regret|decided|chosen)\b"
    r"|\bne (?:pouvons|sommes|donnerons|serons|pourrons)\b|\bn'(?:avons|est|a|ont) pas\b"
    r"|\b(?:malgré|en dépit de) (?:l'intérêt|la qualité|tout l'intérêt)\b"
    r"|\baprès (?:une )?(?:étude|examen|analyse) attenti(?:f|ve)\b",
    re.IGNORECASE,
)


def job_advert(subject: str | None, snippet: str | None) -> bool:
    """Whether a mail offers jobs: an alert or a digest, not an answer to an application."""
    return _JOB_ADVERT.search(f"{subject or ''} ; {snippet or ''}") is not None


def _vendor_for(from_address: str) -> str | None:
    """By the domain only: "workable.com@smartrecruiters.com" is SmartRecruiters."""
    domain = from_address.lower().rsplit("@", 1)[-1]
    return next((vendor for part, vendor in ATS_DOMAINS.items() if part in domain), None)


Category = Literal[
    "noise", "rejection", "offer", "interview_invite", "info_request", "ats_ack", "unknown"
]


@dataclass(frozen=True)
class _Text:
    whole: str
    sentences: list[str]
    about_application: bool

    def has(self, *patterns: re.Pattern[str]) -> bool:
        return any(pattern.search(self.whole) for pattern in patterns)

    def says(self, sentence_says: Callable[[str], bool]) -> bool:
        return any(map(sentence_says, self.sentences))


def _rejects(text: _Text) -> bool:
    return text.has(*REJECTION_PATTERNS) or text.says(_french_rejection)


def _offers(text: _Text) -> bool:
    return text.has(*OFFER_PATTERNS) or text.says(
        lambda sentence: _french_positive(sentence, _FRENCH_OFFER)
        and not _FRENCH_OFFER_CONDITION.search(sentence)
    )


def _invites(text: _Text) -> bool:
    if text.has(*INTERVIEW_PATTERNS) or text.says(
        lambda sentence: _french_positive(sentence, _FRENCH_INTERVIEW)
    ):
        return True
    if text.about_application and (
        text.says(lambda sentence: _french_positive(sentence, _FRENCH_MEETING))
        or _asks_for_a_talk(text.sentences)
    ):
        return True
    return text.has(_ARRANGES_A_TALK) and (text.about_application or text.has(_EVIDENCE))


def _asks(text: _Text) -> bool:
    return text.says(lambda sentence: bool(_INFO_REQUEST.search(sentence))
                     and not _OFFER_OF_HELP.search(sentence))


def _confirms(text: _Text) -> bool:
    return text.has(_CONFIRMATION) and not text.has(_DECISION_FOLLOWS)


# The first that holds: a refusal that thanks for an interview is a refusal.
_RULES: tuple[tuple[Category, Callable[[_Text], bool]], ...] = (
    ("rejection", _rejects), ("offer", _offers), ("interview_invite", _invites),
    ("info_request", _asks), ("ats_ack", _confirms),
)
_SURE = 0.85


def classify(
    from_address: str, subject: str | None, snippet: str | None
) -> tuple[Category, float, str | None]:
    """(category, confidence, application system)."""
    if any(sender in from_address.lower() for sender in NOISE_DOMAINS):
        return "noise", _SURE, None
    subject, snippet, vendor = _plain(subject), _plain(snippet), _vendor_for(from_address)
    whole = f"{subject} {snippet}".strip()
    text = _Text(whole, re.split(r"[.!?;]", f"{subject};{snippet}"),
                 vendor is not None or _APPLICATION_CONTEXT.search(whole) is not None)
    for category, says in _RULES:
        if says(text):
            return category, _SURE, vendor
    return ("ats_ack", 0.7, vendor) if vendor else ("unknown", 0.0, None)
