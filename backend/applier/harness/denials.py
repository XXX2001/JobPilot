"""The few questions to which the silence of the papers is a "no".

No list of what must not be denied is complete: a residence card, a policy that was read, a right
to work. So this is the list of what may be denied, and everything else gets no answer:

- an earlier job with this employer, or a relative or friend there,
- an earlier application to it, when JobPilot's own records hold none,
- a named licence, certificate or registration number.

A named skill or tool is the fourth kind: :func:`backend.applier.harness.infer.topic`.
"""

import re

from backend.applier.harness.form_model import _normal

_LEGAL_FORMS = re.compile(r"\b(?:gmbh|ag|se|kg|sa|sas|sarl|inc|ltd|llc|plc|co|bv|nv|spa|srl)\b")
# The employer, whatever it is called. Its own name is replaced by "us" before.
_THEM = re.compile(
    r"\b(?:us|our|here|nous|notre|nos|ici|uns|unser\w*|hier|(?:this|the) (?:company|group|organi[sz]ation|firm|employer)|"
    r"cette (?:entreprise|societe)|(?:l'|la |le |ce )(?:entreprise|societe|groupe)|(?:diesem|im) unternehmen)\b")
# A question of one of these kinds has no word outside its list. "Are you free to work for us?",
# "Have you read our policy for employees?" and "Are you working here legally?" have one.
_COMMON = """a an the of our us here this company group organisation organization firm employer one any its or and in at for with by to
    before previously ever already past formerly currently current now is are was were do does did have has had been you your
    subsidiary subsidiaries affiliate affiliates entities entity companies part
    avez vous etes est ce que qu il elle une un l la le les d de des du chez nous notre nos dans au sein pour par avec ou et
    deja auparavant precedemment actuellement ete entreprise societe groupe filiale filiales ses ici passe cette
    haben sie sind waren war bei uns unserem unserer unseren unser im in der die das den dem einer eines ein eine einem oder und fur
    bereits schon einmal fruher jemals zuvor derzeit aktuell unternehmen firma konzern hier tochtergesellschaft tochtergesellschaften"""
_WORKED = frozenset((_COMMON + """ worked work working employed employee employees intern interned internship contractor
    consultant former ex previous staff member freelancer temp as trainee apprentice completed done
    travaille travailler salarie salariee employe employee employees collaborateur collaboratrice ancien ancienne stagiaire stage alternant
    alternance effectue interimaire prestataire membre personnel
    gearbeitet beschaftigt angestellt tatig gewesen mitarbeiter mitarbeiterin ehemaliger ehemalige ehemaliges praktikum praktikant
    werkstudent absolviert""").split())
# An enumeration of jobs qualifies "worked for". It does not make "student"
# a safe word elsewhere (a separate question about current enrolment).
_ROLE = (r"(?:(?:an? )?(?:employee|temporary(?: employee| worker)?|student worker|"
         r"contractor|intern|consultant|apprentice))")
_WORKED_AS = re.compile(
    r"have you (?:(?:ever|previously) )?worked (?:for|at) us"
    r"(?: or (?:any |one )?of (?:its|it's|our) subsidiaries)?"
    rf" as {_ROLE}(?:(?:, (?:or )?| or ){_ROLE})+[?. *]*")
_BEFORE = re.compile(
    r"\b(?:worked|been|former|ex|previous(?:ly)?|before|ever|past|completed|done|travaille|ete|ancien\w*|deja|auparavant|effectue|"
    r"gearbeitet|waren|war|gewesen|ehemalig\w*|fruher|bereits|absolviert)\b")
_A_JOB = re.compile(
    r"\b(?:worked|employed|employee|intern(?:ed|ship)?|contractor|"
    r"travaille|salariee?|employee?|collabora\w*|stagiaire|stage|alternan\w*|gearbeitet|beschaftigt|angestellt|tatig|mitarbeiter\w*|"
    r"prakti\w*|werkstudent)\b")
_KNOWN_THERE = frozenset((_COMMON + """ relative relatives family member members friend friends related anyone someone who whom
    works work working employed employee employees staff yours close know husband wife spouse sibling siblings parent parents
    parente parents proche proches famille ami amis amie amies membre membres travaillant travaille travaillent employe salarie salaries collaborateur
    collaborateurs quelqu un lien liens familial familiaux connaissez qui vos votre
    verwandte verwandter verwandten angehorige angehoriger familie familienmitglied familienmitglieder freunde freund arbeiten arbeitet
    beschaftigt mitarbeiter kennen jemanden ihrer ihre mit verwandt verschwagert""").split())
_A_RELATIVE = re.compile(
    r"\b(?:relatives?|family|related|friends?|proches?|famille|parente?|amie?s?|familia\w*|verwandt\w*|angehorige\w*|"
    r"familie\w*|freunde?)\b")
_ASKED_FOR_A_JOB = frozenset((_COMMON + """ applied apply application applications position positions job jobs role roles vacancy submitted made
    postule candidate candidature candidatures postulee poste postes offre offres depose
    beworben bewerbung stelle stellen""").split())
_AN_APPLICATION = re.compile(r"\b(?:applied|postule|candidate|beworben)\b")
# The records know this employer, not its group, and they say nothing of an application of today.
_NOT_ON_RECORD = frozenset("""group groupe konzern subsidiary subsidiaries affiliate affiliates entities entity companies filiale
    filiales tochtergesellschaft tochtergesellschaften now current currently actuellement derzeit aktuell""".split())
_HAVE_YOU = re.compile(r"\W*(?:have you|did you|avez-vous|haben sie)\b")

_LEAD = (r"(?:(?:do|did) you (?:currently |already |also )?(?:have|hold|possess|own)|have you (?:got|obtained)|"
         r"(?:what is|quel est|wie lautet)|(?:avez|possedez|detenez)-vous|etes-vous (?:titulaire|detenteur|en possession)(?: d(?:e |'))?|"
         r"disposez-vous d(?:e |')|haben sie|besitzen sie|verfugen sie uber)")
_DET = r"(?:(?:an?|the|any|your|full|une?|le|la|les|l'|votre|d'une?|du|des|einen?|eine|den|die|das|ihre?|valid|current|valide|gultigen?) ?)*"
# What a trade calls its papers. A word outside this list ("residence card", "eligibility
# certificate") can be a paper that says who a person is, or what they may do.
_TRADE = (r"(?:driving|driver'?s?|forklift|fork lift|lift truck|crane|hgv|lgv|truck|lorry|pilot|drone|boat|welding|welder|soudure|soudage|schweiss\w*|"
          r"electrical|electricity|electrician|electrique\w*|elektro\w*|b[012][vrtc]?|h0b0|h[012]v?|br|bc|first[ -]aid|secourisme|sst|erste[ -]hilfe|"
          r"pmp|prince2|itil|scrum(?: master| product owner)?|psm|csm|safe|lean|(?:lean )?six sigma|(?:green|black|yellow) belt|"
          r"aws|azure|gcp|google cloud|cisco|ccna|ccnp|comptia|microsoft|oracle|sap|salesforce|red hat|rhcsa|cka|cissp|ceh|"
          r"istqb|togaf|cfa|cpa|acca|haccp|atex|cofrend|cswp|cswa|solidworks|catia|labview|clad|tuv|iso ?\d{4,5}|nebosh|iosh|ipaf|pasma|cscs|vca|"
          r"scaffolding|echafaudage|rigging|lifting|diving|plumbing|gas safe|nursing|teaching|professional|professionnel\w*|trade|technical)")
_NAMES = rf"{_TRADE}(?:[ -]{_TRADE})*"
_PAPER = (
    rf"(?:{_NAMES} (?:licen[cs]e|certificate|certification|registration (?:number|no)|ticket)|"
    rf"(?:certificat|certification|habilitation|licence|brevet|zertifikat|zertifizierung|certificate|licen[cs]e) "
    rf"(?:(?:in|en|de|du|as|for|fur) |d')?{_NAMES}|"
    r"licen[cs]e b|permis de conduire|permis (?:[a-e]|be|ce|c1|vl|pl|cariste)|(?:pkw-?|lkw-?)?fuhrerschein|fahrerlaubnis|"
    r"(?:gabel)?staplerschein|kranschein|schweisserschein|caces|"
    r"(?:numero |n° ?)?(?:adeli|rpps)(?: (?:number|no))?|numero d'(?:inscription|enregistrement) professionnel\w*)")
_CLASS = r"(?: \(?(?:(?:category|categorie|class|classe|klasse|kategorie|der klasse) ?)?(?:[a-e]|be|ce|c1|r ?\d+\w*|\d+\w?)\)?)?"
_A_PAPER = re.compile(rf"\W*(?:{_LEAD}\W*)?{_DET}{_PAPER}{_CLASS}\W*")
_CERTIFIED = re.compile(
    rf"\W*(?:are you|etes-vous|sind sie) (?:an? )?{_NAMES}[ -](?:certified|licen[cs]ed|certifiee?|zertifiziert)\W*")
# "Experience with working in the EU legally" is about a status, not about a skill.
_A_STATUS = re.compile(
    r"\b(?:resid\w*|permits?|permis|visas?|immigra\w*|citizen\w*|nationa\w*|legal\w*|right|rights|authori[sz]\w*|eligib\w*|status|"
    r"working|living|travailler|arbeiten|aufenthalt\w*|sejour)\b")


def may_deny(question: str, company: str, *, applied: bool | None = None) -> bool:
    """Whether silence of the papers answers this question with a "no".

    *applied*: whether JobPilot's records hold an application to this employer.
    """
    asked = _normal(question)
    if _A_PAPER.fullmatch(asked) or _CERTIFIED.fullmatch(asked):
        return True
    # Do not turn a country into the employer pronoun during case folding.
    if re.search(r"\bUS\b", question) or re.search(r"\bin (?:the )?us\b", asked):
        return False
    asked = _named_us(question, company)
    if company.strip() and _WORKED_AS.fullmatch(asked):
        return True
    words = set(re.findall(r"[^\W_]+", asked))
    if not _THEM.search(asked):
        return False
    if _A_RELATIVE.search(asked):
        return words <= _KNOWN_THERE
    if _AN_APPLICATION.search(asked):
        return applied is False and bool(_HAVE_YOU.match(asked)) and words <= _ASKED_FOR_A_JOB - _NOT_ON_RECORD
    return bool(_A_JOB.search(asked) and _BEFORE.search(asked)) and words <= _WORKED


def may_lack(skill: str) -> bool:
    """Whether silence of the papers about this skill is a "no"."""
    return not _A_STATUS.search(_normal(skill))


def asks_application(question: str) -> bool:
    """Whether it asks for an earlier application, which the records answer and no CV."""
    return bool(_AN_APPLICATION.search(_normal(question)))


# Words of a question that do not say what it is about.
GENERIC = frozenset("""
    have has had been being ever never already currently previously before valid number numero nummer
    registration licence license licensed certificate certification certified certificat diploma
    diplome degree card carte professional professionnel professionnelle hold possess possedez
    titulaire avez vous etes your votre vos ihre with avec the and les des une any company group
    groupe societe entreprise gmbh sas sarl inc ltd llc plc former ancien ancienne employee
    employed worked work working job salarie travaille deja member membre experience
""".split())
# Words of company names that a CV also holds for other reasons.
ORDINARY = frozenset("""
    engineering electric electronics energies energy technologies technology tech systems system
    solutions services service consulting industries industrie industry international global universal
    robots robotics robotik france deutschland germany europe laboratories laboratoires labs research
    institute institut university universite health medical foods digital software data automation
    automotive aerospace space defence defense digital partners holding general national united first
    design control mobility motion power the and und der die das les des pour for
""".split())
# More first words of company names that are no name of their own: what it is, or a place.
_KIND = GENERIC | ORDINARY | frozenset("""
    the le la les l ste ets etablissements company compagnie laboratoire laboratory laboratories
    labo lab centre center hopital hospital clinique clinic universitat ecole school fondation
    foundation association agence agency cabinet bureau office banque bank caisse mutuelle union
    federation nationale internationale generale european europeen europeenne federal regional
    french paris lyon german deutsche deutschland swiss suisse british american greek greece
    hellenic new air water food sante pharma bio energie conseil ingenierie interim recrutement
    recruitment personnel staff government gouvernement ministry ministere public police army
    armee children enfants kids people retail education training media sport sports travel security
    insurance assurance finance construction transport logistics logistique marketing nature
""".split())
_A_NAME = re.compile(r"[^\W\d_][^\W_]{2,}")


def short_names(company: str) -> tuple[str, ...]:
    """What an employer with a name of several words is called for short: the first of them.

    Live 2027-01-02: the posting gave the whole name, and its form asked about the first word.
    A first word that says what the company is, or where, or that a CV holds for other reasons,
    is no name of its own. So each short name is also one that the papers are searched for.
    """
    words = _LEGAL_FORMS.sub(" ", _normal(company)).split()
    return (words[0],) if len(words) > 1 and words[0] not in _KIND and _A_NAME.fullmatch(words[0]) else ()


def _named_us(question: str, company: str) -> str:
    """The question with "us" in place of the employer's name."""
    asked = _normal(question)
    name = " ".join(_normal(company).split())
    for known in (name, " ".join(_LEGAL_FORMS.sub(" ", name).split())):
        if len(known) > 1:
            asked = re.sub(rf"(?<!\w){re.escape(known)}(?!\w)", "us", asked)
    # The short name only as a name: right after "for", and it alone begins with a capital
    # letter. "Worked for a bank" is none, and a question in capitals does not tell.
    for short in () if asked != _normal(question) else short_names(company):
        found = re.search(
            rf"(?<!\w)(?:for|pour|chez|bei|fur|für)\s+({re.escape(short)})(?!\w)", question, re.I)
        if found and found[1][0].isupper() and not re.search(
                r"\s[^\W\d_]*[A-ZÀ-Þ]", question[:found.start(1)].rstrip()):
            asked = _normal(f"{question[:found.start(1)]}us{question[found.end(1):]}")
    return asked