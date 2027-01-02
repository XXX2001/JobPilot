"""Answer the usual form questions from the stored persona, however a form words them.

The send check wants a stored answer to use the very words of the question: "Notice period:
1 month" does not prove "Quel est votre préavis ?". This module knows the usual wordings, in
English, French and German. A question gets an answer only when its whole wording is a known one
and a stored answer settles it by itself; anything else goes to the owner like before.
"""

import hashlib
import re
from collections.abc import Iterable, Sequence

from backend.applier.harness.form_model import Fact, _normal, owner_only
from backend.applier.harness.snapshot import match_option
from backend.applier.harness.unattended import _MARK, _truth, proven
from backend.matching.scorer import _COUNTRY_NAMES, _place
from backend.matching.scorer import job_countries as _named

# ── Places ────────────────────────────────────────────────────────────────────

EU = frozenset(
    "at be bg cy cz de dk ee es fi fr gr hr hu ie it lt lu lv mt nl pl pt ro se si sk".split())
# "Europe" and "the EEA" are more than the EU.
_UNION = {"eu", "ue", "european union", "union europeenne", "europaischen union"}
_GERMAN = {"deutschland": "de", "frankreich": "fr", "osterreich": "at", "griechenland": "gr",
           "spanien": "es", "italien": "it", "belgien": "be", "niederlanden": "nl"}
_HERE = re.compile(
    r"here|this country|(?:the )?country (?:where|in which) (?:this|the) (?:job|role|position) is "
    r"(?:located|based)|ce pays|pays (?:du poste|ou se (?:trouve|situe) le poste)")


def job_countries(location: str | None) -> frozenset[str]:
    """The countries that the place of a job names."""
    return frozenset(_named(location or "", ""))


_HOME = re.compile(
    r"(?:your |votre )?(?:country(?:\s*/\s*(?:region|territory)| or region| of residence)?|"
    r"pays(?: de residence)?|land|wohnsitzland)\W*")


def asks_home(question: str) -> bool:
    return bool(_HOME.fullmatch(_normal(question)))


_ADDRESS = re.compile(
    r"(?:(?:my|your) )?(?:(?:personal|contact|basic) (?:information|details|info)|information|"
    r"(?:home |mailing |residential |current )?address|coordonnees|informations personnelles|"
    r"adresse|personliche daten|kontakt(?:daten)?|anschrift)\W*")


def home_context(question: str, titles: dict[str, list[str]]) -> bool:
    """A bare 'Country' under education, an earlier job or a relative is not our address."""
    if re.search(r"residence|wohnsitzland", _normal(question)):
        return True
    headings = titles.get("inside") or titles.get("outside")
    return bool(headings and _ADDRESS.fullmatch(_normal(headings[0])))


def home_country(options: Sequence[str], location: str, facts: Sequence[Fact] = ()) -> str | None:
    """Require an explicit country in the profile. A job location or a city alone is ambiguous."""
    places = [location, *(f.value for f in facts if _normal(f.meaning) == "current city and country")]
    countries = {country for place in places for country in job_countries(place)}
    if len(countries) != 1:
        return None
    country, = countries
    if not any(_COUNTRY_NAMES.get(_place(place.rsplit(",", 1)[-1])) == country for place in places):
        return None
    matches = [o for o in options if _COUNTRY_NAMES.get(_place(o)) == country]
    return matches[0] if len(matches) == 1 else None


# Scope translations to one country. The country filter's list of cities groups
# *different* cities together and cannot establish that two names are equivalent.
_CITY_NAMES = {
    (code, _normal(name)): names
    for code, names in (
        ("gr", ("Athens", "Athènes", "Athen", "Αθήνα", "Athina")),
        ("gr", ("Thessaloniki", "Thessalonique", "Θεσσαλονίκη", "Salonica")),
        ("gr", ("Piraeus", "Le Pirée", "Piräus", "Πειραιάς")),
        ("gr", ("Heraklion", "Héraklion", "Iraklio", "Ηράκλειο")),
        ("de", ("Munich", "München")), ("de", ("Cologne", "Köln")),
        ("de", ("Hamburg", "Hambourg")), ("gb", ("London", "Londres", "Λονδίνο")),
        ("be", ("Brussels", "Bruxelles", "Brussel", "Brüssel")),
        ("fr", ("Paris", "Παρίσι")), ("fr", ("Lyon", "Lyons", "Λυών")),
        ("fr", ("Marseille", "Marseilles", "Μασσαλία")),
        ("at", ("Vienna", "Vienne", "Wien")), ("ch", ("Geneva", "Genève", "Genf")),
        ("it", ("Rome", "Roma", "Rom")), ("it", ("Milan", "Milano", "Mailand")),
        ("es", ("Barcelona", "Barcelone")), ("pt", ("Lisbon", "Lisbonne", "Lisboa")),
    )
    for name in names
}


def alternate_city_query(location: str, facts: Sequence[Fact]) -> str | None:
    """One other spelling for a search that returned no suggestions at all."""
    home = [part.strip() for part in location.split(",")]
    if len(home) not in (2, 3) or not home_country([home[-1]], location, facts):
        return None
    city = _normal(home[0])
    names = _CITY_NAMES.get((_COUNTRY_NAMES[_place(home[-1])], city), ())
    # Prefer the French spelling when the profile uses a local script.
    return next((name for name in (*names[1:2], *names) if _normal(name) != city), None)


def city_suggestion(options: Sequence[str], location: str, facts: Sequence[Fact]) -> str | None:
    """Match the whole city and the explicit home country, never a prefix or the first hit."""
    home = [part.strip() for part in location.split(",")]
    if len(home) not in (2, 3) or not home_country([home[-1]], location, facts):
        return None
    names = _CITY_NAMES.get((_COUNTRY_NAMES[_place(home[-1])], _normal(home[0])), (home[0],))
    cities = {_normal(name) for name in names}
    matches = []
    for option in options:
        parts = [part.strip() for part in option.split(",")]
        if (len(parts) in (2, 3) and _normal(parts[0]) in cities
                and (len(home) == 2 or len(parts) == 3 and _normal(parts[1]) == _normal(home[1]))
                and home_country([parts[-1]], location, facts)
                and all(re.fullmatch(r"[^\W\d_]+(?:[ .'-]+[^\W\d_]+)*", part)
                        for part in parts)):
            matches.append(option)
    return matches[0] if len(matches) == 1 else None


def _everywhere(place: str | None, countries: frozenset[str]) -> bool | None:
    """True: the question is on the whole EU. False: on a part of it. None: not known, or more.

    A question that names no place is on the country of the job.
    """
    if place is None or _HERE.fullmatch(place):
        return False if countries and countries <= EU else None
    if place in _UNION:
        return True
    code = _GERMAN.get(place) or _COUNTRY_NAMES.get(_place(place))
    return False if code in EU else None


# ── The same thing in other words ─────────────────────────────────────────────

_UNITS = {"day": "days?|jours?|tage?n?", "week": "weeks?|semaines?|wochen?",
          "month": "months?|mois|monate?n?", "year": "years?|ans?|annees?|jahre?n?"}
_IN_WORDS = {"en": {"day": "day days", "week": "week weeks", "month": "month months"},
             "fr": {"day": "jour jours", "week": "semaine semaines", "month": "mois mois"},
             "de": {"day": "Tag Tage", "week": "Woche Wochen", "month": "Monat Monate"}}
_SAME = [
    {"hybrid", "hybride", "hybrid work", "hybrid working", "travail hybride"},
    {"remote", "remote work", "remote working", "teletravail", "a distance", "homeoffice",
     "home office"},
    {"on-site", "onsite", "on site", "sur site", "presentiel", "en presentiel", "vor ort"},
    {"bachelor", "bachelor's", "bachelor's degree", "bachelors degree", "bachelor degree"},
    {"master", "master's", "master's degree", "masters degree", "master degree",
     "diplome de master", "masterabschluss"},
    {"phd", "ph.d", "phd degree", "doctorate", "doctorate degree", "doctoral degree", "doctorat"},
    {"native", "native speaker", "native or bilingual", "native or bilingual proficiency",
     "mother tongue", "langue maternelle", "muttersprache"},
]
# "C1 - Advanced" is C1; "B2 / C1", "C1 or higher" and "below C1" are not.
_LEVEL = re.compile(
    r"(?:(?:level|niveau) )?(?P<cefr>[abc][12])(?:\W+(?:advanced|proficient|proficiency|fluent|"
    r"upper|intermediate|elementary|beginner|avance|autonome|courant|intermediaire|maitrise|"
    r"debutant|fortgeschritten))*\W*")


def _unit(text: str) -> str | None:
    return next((unit for unit, words in _UNITS.items() if re.fullmatch(words, text)), None)


def _duration(text: str) -> tuple[int, str] | None:
    found = re.fullmatch(r"(\d{1,2}) ?([a-z]+)", _normal(text).strip(" ."))
    unit = _unit(found[2]) if found else None
    return (int(found[1]), unit) if found and unit else None


def _meaning(text: str):
    """What a value says, so that the same thing in another language compares as equal."""
    plain = _normal(text).strip(" .!")
    if (truth := _truth(text)) is not None:
        return truth
    if length := _duration(text):
        return str(length[0]) if length[1] == "year" else length
    if people := _people(plain):
        return "people", people
    if level := _LEVEL.fullmatch(plain):
        return level["cefr"]
    return next((n for n, words in enumerate(_SAME) if plain in words), None)


def _same(option: str, value: str) -> bool:
    if match_option([option], value) == 0:
        return True
    said = _meaning(option)
    # "is": True and the first group of words are equal numbers in Python.
    stored = value if value.isdigit() else _meaning(value)
    return said is not None and type(said) is type(stored) and said == stored


def _written(value: str, language: str) -> str:
    """The value as it is typed into a form of this language."""
    if (truth := _truth(value)) is not None:
        return {"en": ("No", "Yes"), "fr": ("Non", "Oui"), "de": ("Nein", "Ja")}[language][truth]
    if people := _people(value):
        return _PEOPLE[people].split()[_PEOPLE_WRITTEN[language]].capitalize()
    length = _duration(value)
    if length and length[1] != "year":
        return f"{length[0]} {_IN_WORDS[language][length[1]].split()[length[0] > 1]}"
    return value


#: A nationality: English, French, German, then the country's own names.
_PEOPLE = {
    "de": "german allemand allemande deutsch germany allemagne deutschland",
    "es": "spanish espagnol espagnole spanisch spain espagne spanien",
    "fr": "french francais francaise franzosisch france frankreich",
    "gr": "greek grec grecque griechisch greece grece griechenland hellenic",
    "it": "italian italien italienne italienisch italy italie",
    "pt": "portuguese portugais portugaise portugiesisch portugal",
}
_PEOPLE_WRITTEN = {"en": 0, "fr": 2, "de": 3}  # the French form agrees with "nationalité"


def _people(text: str) -> str | None:
    plain = _normal(text).strip(" .")
    return next((code for code, words in _PEOPLE.items() if plain in words.split()), None)


# ── The stored answers ────────────────────────────────────────────────────────

_TONGUES = {
    "english": "english anglais englisch", "french": "french francais franzosisch",
    "german": "german allemand deutsch", "greek": "greek grec griechisch",
    "spanish": "spanish espagnol spanisch", "italian": "italian italien italienisch",
}
# The page asks for another amount than the yearly gross one, in euros.
_OTHER_PAY = re.compile(
    r"[$£]|k ?€|€ ?k\b|\b(?:month\w*|mois|mensuel\w*|monat\w*|net|nett?e?s?|netto|day|daily|jours?|"
    r"journalier\w*|tag|tages\w*|tjm|hour\w*|heures?|horaire\w*|stunde\w*|week\w*|current|actuel\w*|"
    r"variable|bonus|k|ke|keur|thousands?|milliers|usd|gbp|chf|dollars?|pounds?)\b")


class _Persona:
    """One question to the stored answers; each method answers it, or returns None."""

    def __init__(self, facts: list[Fact], found, countries, around):
        self.values: dict[str, str] = {}
        for fact in facts:
            self.values.setdefault(_normal(fact.meaning), fact.value.strip())
        self.found, self.countries, self.around = found.groupdict(), countries, around

    def get(self, *meanings: str) -> str | None:
        return next((self.values[m] for m in meanings if self.values.get(m)), None)

    def _claim(self, meaning: str, everywhere: bool) -> bool | None:
        """A yes or no about the whole EU. Only *everywhere* holds in each country as well."""
        whole = _everywhere(self.found.get("place"), self.countries)
        said = _truth(self.get(meaning) or "")
        return said if whole or whole is False and said is everywhere else None

    def work(self):
        return self._claim("authorised to work in the eu", True)

    def sponsor(self):
        return self._claim("needs visa sponsorship in the eu", False)

    def sponsor_later(self):
        # No need today says nothing about later: a permit can end. A citizen never needs one.
        if self.citizen() and _everywhere(self.found.get("place"), self.countries) is not None:
            return False
        return True if self.sponsor() else None

    def nationality(self):
        value = self.get("nationality")
        return value if value and _people(value) else None

    def citizen(self):
        """Of a country of the EU. Another nationality may stand beside one: never a No."""
        return True if _people(self.get("nationality") or "") in EU else None

    def work_unsponsored(self):
        may, needs = self.work(), self.sponsor()
        return False if may is False else True if may and needs is False else None

    def notice(self):
        value, asked = self.get("notice period"), self.found.get("unit")
        if not value or not asked:
            return value
        length = _duration(value)
        return str(length[0]) if length and length[1] == _unit(asked) else None

    def start(self):
        return self.get("earliest start date")

    def salary(self):
        digits = re.sub(r"(?:€|eur|euros?)$|(?<=\d)[ .,](?=\d{3}\b)", "", _normal(
            self.get("expected yearly gross salary") or "").strip()).strip()
        # Five digits read as a yearly amount, also where the form does not say it.
        if not re.fullmatch(r"\d{5,6}", digits) or _OTHER_PAY.search(self.around):
            return None
        return digits

    def relocate(self):
        return _truth(self.get("willing to relocate") or "")

    def arrangement(self):
        return self.get("preferred work arrangement")

    def comfortable(self):
        # What he prefers suits him; of the others the stored answer says nothing.
        value = self.arrangement()
        return True if value and _same(self.found["mode"], value) else None

    def level(self):
        tongue = next((name for name, words in _TONGUES.items()
                       if self.found["x"] in words.split()), None)
        return self.get(f"{tongue} level") if tongue else None

    def speaks(self):
        said = _meaning(self.level() or "")
        return True if said in {"b2", "c1", "c2"} or said == _meaning("native") else None

    def languages(self):
        return self.get("languages spoken and levels", "languages and levels")

    def degree(self):
        return self.get("highest degree")

    def completed(self):
        value = self.degree()
        return True if value and _same(self.found["degree"], value) else None

    def employed(self):
        return _truth(self.get("currently employed") or "")

    def employer(self):
        return None if self.employed() is False else self.get("current employer")

    def title(self):
        return None if self.employed() is False else self.get("current job title")

    def years(self):
        value = self.get("years of professional experience") or ""
        found = re.fullmatch(r"(\d{1,2})(?: (?:years?|ans|jahre))?", _normal(value))
        return found[1] if found else None

    def home(self):
        return self.get("current city and country")

    def regions(self):
        return self.get("regions accepted")


# ── The known wordings ────────────────────────────────────────────────────────
# Matched on the whole question: small letters, no accents, no brackets, commas or slashes.
# A pattern may hold any place or language: what the method does not know has no answer.

_IN = r"(?:(?: (?:in|within) (?:the )?(?:following country:? )?| (?=here$))(?P<place>.+?))?"
_IN_FR = r"(?: (?:en|au|aux|dans|au sein de) (?:l'|la |le |les )?(?P<place>.+?))?"
_IN_DE = r"(?: in (?:der |den )?(?P<place>.+?))?"
_WHAT = r"(?:what is |what's |what are |please (?:enter|indicate|state|select|specify) )?(?:your )?"
_QUEL = r"(?:quel(?:le)?s? (?:est|sont) |(?:veuillez )?indiquer |indiquez )?(?:votre |vos )?"
_WAS = r"(?:(?:was|wie|welches) (?:ist|sind|lautet|lauten) )?(?:ihre? )?"

_MAY = (r"(?:are you (?:(?:currently|legally) )*(?:authori[sz]ed|eligible|allowed|entitled|"
        r"permitted)|do you (?:currently )?have (?:the )?(?:legal )?(?:right|authori[sz]ation)|"
        r"authori[sz]ed|eligible|right) to (?:legally )?work")
_MAY_FR = (r"(?:etes-vous (?:(?:actuellement|legalement) )*(?:autorise|habilite)e? "
           r"(?:legalement )?a travailler|avez-vous (?:le droit|l'autorisation) de travailler|"
           r"pouvez-vous legalement travailler)")
_AID = r"(?:(?:an?|any|visa|work|employment|employer|company|immigration) )*sponsorship"
_AID_FOR = (r"(?: (?:to (?:legally )?work|to be (?:legally )?authori[sz]ed to work|"
            r"for (?:an? )?(?:employment|work)(?: visa)?(?: status)?))?")
_AID_FR = r"(?:d'un |d'une |d'|de )(?:parrainage|sponsoring|sponsorship|sponsor)"
_AID_FOR_FR = r"(?: (?:de|pour(?: un| le| votre)?) visa)?(?: de travail)?(?: pour travailler)?"
_LATER = r"(?:now|currently),? or (?:(?:at any time )?in the future|later)"

_PAY = r"(?:(?:annual|yearly|gross) )*"
_PER = (r"(?: (?:per year|a year|per annum|annual|annually|yearly|gross|in|euros?|eur|€|"
        r"annuel(?:le)?s?|brut(?:e)?s?|par an|an|en|year|brutto|(?:pro |im )?jahr|jahrlich))*")
_JOB = r"(?: for (?:this|the) (?:job|role|position))?"
_WAY = r"(?P<mode>on-?site|on site|remote|hybrid)"
_NOW = r"(?:currently|presently)"

_ASKED = [(answers, language, re.compile(pattern)) for answers, language, pattern in (
    # The right to work: the question without sponsorship comes first, as it is the longer one.
    ("work_unsponsored", "en", rf"(?:{_MAY}|can you (?:legally )?work){_IN} without "
        rf"(?:(?:the )?need(?:ing)? (?:for |of )?|requiring )?{_AID}"),
    ("work_unsponsored", "fr", rf"(?:{_MAY_FR}|pouvez-vous travailler){_IN_FR} sans "
        rf"(?:avoir besoin (?:d'un |d'))?(?:parrainage|sponsoring|sponsorship|sponsor)"
        rf"(?: de visa)?"),
    ("work", "en", _MAY + _IN),
    ("work", "fr", _MAY_FR + _IN_FR),
    ("work", "de", rf"(?:sind sie (?:berechtigt|befugt){_IN_DE} zu arbeiten)"),
    ("work", "de", rf"durfen sie(?: legal)?{_IN_DE} arbeiten"),
    ("sponsor_later", "en", rf"(?:do|will|would) you {_LATER} (?:need|require) "
        rf"{_AID}{_AID_FOR}{_IN}"),
    ("sponsor_later", "en", rf"(?:do|will|would) you (?:need|require) {_AID}{_AID_FOR}{_IN} "
        rf"{_LATER}"),
    ("sponsor_later", "fr", rf"avez-vous ou aurez-vous besoin {_AID_FR}{_AID_FOR_FR}{_IN_FR}"),
    ("sponsor", "en", rf"(?:do|will|would) you (?:currently )?(?:need|require) "
        rf"{_AID}{_AID_FOR}{_IN}"),
    ("sponsor", "en", rf"(?:visa )?sponsorship (?:required|needed){_IN}"),
    ("sponsor", "fr", rf"(?:avez|aurez|auriez)-vous besoin {_AID_FR}{_AID_FOR_FR}{_IN_FR}"),
    ("sponsor", "de", r"(?:benotigen|brauchen) sie (?:ein )?(?:visum|visa)?[- ]?sponsoring"
        + _IN_DE),

    ("nationality", "en", rf"{_WHAT}nationality"),
    ("nationality", "fr", rf"{_QUEL}nationalite"),
    ("nationality", "de", rf"{_WAS}(?:nationalitat|staatsangehorigkeit)"),
    ("citizen", "en", r"are you (?:an? )?(?:eu|european union) citizen|"
        r"are you a citizen of (?:the )?(?:eu|european union)"),
    ("citizen", "fr", r"etes-vous (?:un )?(?:citoyen(?:ne|e)?|ressortissante?) "
        r"(?:de l'(?:ue|union europeenne)|europeen(?:ne|e)?)"),

    ("notice", "en", rf"{_WHAT}(?:current )?notice period(?: in (?P<unit>days|weeks|months))?"),
    ("notice", "en", r"how long is your (?:current )?notice period|what notice period do you have"),
    ("notice", "en", r"how many (?P<unit>days|weeks|months)'? (?:of )?notice "
        r"(?:do you (?:have|need) to|must you) give"),
    ("notice", "fr", rf"{_QUEL}(?:(?:la )?duree (?:de (?:votre )?|du ))?(?:periode de )?preavis"
        r"(?: actuel)?(?: en (?:nombre de )?(?P<unit>jours|semaines|mois))?"),
    ("notice", "fr", r"quel(?:le duree de)? preavis avez-vous"),
    ("notice", "fr", r"combien de (?P<unit>jours|semaines|mois) de preavis avez-vous"),
    ("notice", "de", rf"(?:wie lang ist )?{_WAS}(?:aktuelle )?kundigungsfrist"
        r"(?: in (?P<unit>tagen|wochen|monaten))?"),

    # "Start date" alone is also asked of a former job, "availability" of an interview.
    ("start", "en", rf"{_WHAT}(?:earliest (?:possible |available )?|available )"
        r"(?:start(?:ing)?|joining) date"),
    ("start", "en", r"(?:when|how soon) (?:can|could|would) you (?:be able to |be available to )?"
        r"(?:start|join us)(?: work(?:ing)?)?|(?:from when|when) are you available to start"),
    ("start", "fr", rf"{_QUEL}(?:date de disponibilite|date de (?:debut|prise de poste) "
        r"au plus tot)"),
    ("start", "fr", r"(?:quand|(?:a partir de|a) (?:quand|quelle date)) (?:(?:pouvez|pourriez|"
        r"pourrez)-vous|(?:etes|seriez|serez)-vous disponible pour) "
        r"(?:commencer|debuter|demarrer)(?: a travailler)?"),
    ("start", "fr", r"a partir de (?:quand|quelle date) (?:etes|seriez|serez)-vous disponible"),
    ("start", "de", rf"{_WAS}fruhest(?:e[rs]?|moglicher?s?)(?: moglicher?s?)? "
        r"(?:eintrittstermin|eintrittsdatum|startdatum|starttermin)"),
    ("start", "de", r"ab wann sind sie verfugbar|(?:ab )?wann konnen sie (?:anfangen|beginnen|"
        r"starten)"),

    ("salary", "en", rf"{_WHAT}{_PAY}(?:expected|desired) {_PAY}salary{_PER}"),
    ("salary", "en", rf"{_WHAT}{_PAY}salary expectations?{_PER}"),
    ("salary", "fr", rf"{_QUEL}pretentions? salariales?(?: pour (?:ce|le) poste)?{_PER}"),
    ("salary", "fr", rf"{_QUEL}salaire (?:(?:annuel|brut) )*(?:souhaite|attendu|desire){_PER}"),
    ("salary", "fr", rf"{_QUEL}remuneration (?:annuelle brute|brute annuelle) "
        rf"(?:souhaitee|attendue){_PER}"),
    ("salary", "de", rf"{_WAS}(?:(?:brutto|jahres|bruttojahres|jahresbrutto)?-?gehalts"
        rf"(?:vorstellung(?:en)?|wunsch)|wunschgehalt){_PER}"),

    ("relocate", "en", r"(?:(?:are|would) you (?:be )?)?(?:willing|open|ready|prepared) to "
        rf"(?:relocate|relocating|relocation){_JOB}"),
    ("relocate", "fr", r"(?:(?:etes|seriez)-vous (?:pret|dispose|ouvert)e? a|accepteriez-vous de) "
        r"demenager(?: pour ce poste)?"),
    ("relocate", "de", r"(?:sind|waren) sie (?:umzugsbereit|zu einem umzug bereit|bereit "
        r"umzuziehen)"),

    ("arrangement", "en", rf"{_WHAT}preferred (?:work(?:ing)?|workplace) "
        r"(?:arrangement|model|mode|type)"),
    ("arrangement", "fr", rf"{_QUEL}(?:mode|organisation) de travail (?:prefere|souhaite)e?"),
    ("arrangement", "de", rf"{_WAS}bevorzugtes arbeitsmodell|welches arbeitsmodell bevorzugen sie"),
    ("comfortable", "en", rf"are you comfortable working (?:in an? )?{_WAY}"
        r"(?: (?:setting|environment|setup))?"),

    ("level", "en", rf"{_WHAT}(?:current )?(?P<x>[a-z]+) (?:language )?(?:level|proficiency)"
        r"(?: level)?"),
    ("level", "en", rf"(?:how would you rate )?{_WHAT}(?:current )?(?:level(?: of (?:proficiency|"
        r"fluency))?|proficiency(?: level)?) (?:of|in) (?:the )?(?P<x>[a-z]+)(?: language)?"),
    ("level", "en", r"how well do you speak (?P<x>[a-z]+)"),
    ("level", "fr", rf"{_QUEL}niveau (?:de langue )?(?:d'|de |en )(?P<x>[a-z]+)"),
    ("level", "de", r"(?:wie gut sind )?(?:ihre )?(?P<x>[a-z]+?)-?(?:kenntnisse|niveau)"),
    ("level", "de", r"wie gut sprechen sie (?P<x>[a-z]+)"),
    ("speaks", "en", r"do you speak (?P<x>[a-z]+)"),
    ("speaks", "fr", r"parlez-vous (?:l'|le )?(?P<x>[a-z]+)"),
    ("speaks", "de", r"sprechen sie (?P<x>[a-z]+)"),
    ("languages", "en", r"(?:which|what) languages do you speak(?: and at (?:which|what) levels?)?|"
        r"(?:spoken languages|languages spoken)(?: and levels?)?"),
    ("languages", "fr", r"quelles langues parlez-vous(?: et a quels? niveaux?)?|"
        r"langues parlees(?: et niveaux?)?"),
    ("languages", "de", r"welche sprachen sprechen sie"),

    ("degree", "en", rf"{_WHAT}(?:the )?highest (?:academic )?(?:degree|level of education|"
        r"education(?:al)? level)"
        r"(?: (?:you have )?(?:obtained|completed|achieved|earned|attained))?"),
    ("degree", "fr", rf"{_QUEL}(?:le )?(?:plus haut diplome|diplome le plus (?:eleve|haut)|"
        r"niveau d'etudes le plus eleve)(?: obtenu)?"),
    ("degree", "de", rf"{_WAS}hochster (?:akademischer )?(?:bildungs|studien|hochschul)?abschluss"),
    ("completed", "en", r"have you completed the following level of education: (?P<degree>.+)"),

    ("employer", "en", rf"(?:who is |{_WHAT})(?:your )?(?:name of (?:your )?)?current "
        r"(?:or (?:most recent|last) )?(?:employer|company)(?: name)?"),
    ("employer", "fr", rf"{_QUEL}(?:employeur actuel|(?:entreprise|societe) actuelle)"),
    ("employer", "de", rf"(?:wer ist )?{_WAS}(?:aktueller|derzeitiger) arbeitgeber"),
    ("title", "en", rf"{_WHAT}current (?:or (?:most recent|last) )?(?:job title|position|role)"),
    ("title", "fr", rf"{_QUEL}(?:(?:intitule (?:du |de (?:votre )?))?poste actuel|"
        r"fonction actuelle)"),
    ("title", "de", rf"{_WAS}(?:aktuelle|derzeitige) (?:position|berufsbezeichnung)"),
    ("employed", "en", rf"(?:are you )?{_NOW} employed"),
    ("employed", "fr", r"etes-vous (?:actuellement )?en (?:poste|emploi)|"
        r"etes-vous actuellement (?:employe|salarie)e?|occupez-vous actuellement un emploi"),
    ("employed", "de", r"sind sie (?:derzeit|aktuell|momentan) (?:berufstatig|beschaftigt|"
        r"angestellt)"),

    ("years", "en", r"how many (?:total )?years of (?:(?:total|overall|professional|work) )*"
        r"experience do you (?:currently )?have(?: in total)?"),
    ("years", "en", r"(?:total )?(?:number of )?years of (?:(?:total|professional|work) )*"
        r"experience"),
    ("years", "fr", r"combien d'annees d'experience(?: professionnelle)?(?: totale)? avez-vous"
        r"(?: au total)?|(?:nombre (?:total )?d')?annees d'experience(?: professionnelle)?"),
    ("years", "de", r"wie viele jahre (?:berufs|arbeits)erfahrung haben sie(?: insgesamt)?|"
        r"(?:anzahl )?jahre berufserfahrung"),

    ("home", "en", r"where (?:are you (?:currently )?(?:based|located|living)|"
        r"do you (?:currently )?live)|"
        r"in (?:which|what) city and country do you (?:currently )?live"),
    ("home", "fr", r"ou (?:habitez|residez|vivez)-vous(?: actuellement)?|ou etes-vous "
        r"(?:actuellement )?basee?|(?:ville et pays|lieu) de residence(?: actuel(?:le)?s?)?"),
    ("home", "de", r"wo (?:wohnen|leben) sie(?: derzeit| aktuell)?"),
    ("regions", "en", r"(?:in )?(?:which|what) regions would you (?:accept to )?work(?: in)?"),
    ("regions", "fr", r"dans quelles regions accepteriez-vous de travailler"),
)]


def _plain(question: str) -> str:
    """The question without accents, marks and the "(e)" of "prêt(e)"."""
    text = re.sub(r"\(e\)|[·.]e\b", "e", _MARK.sub(" ", _normal(question)))
    text = " ".join(re.sub(r"[(),/\[\]]", " ", text).split()).strip(" *:?.")
    return re.sub(r"(?<=\S)\W+(?:yes no|oui non|ja nein)$", "", text).strip(" *:?.")


def states_nationality(question: str, fact: Fact | None) -> bool:
    """A plain question for the applicant's nationality, with the answer that was made for it.

    The owner stored that answer; every other private question stays theirs.
    """
    return fact is not None and fact.id.startswith("persona_") and any(
        answers in {"nationality", "citizen"} and pattern.fullmatch(_plain(question))
        for answers, _, pattern in _ASKED)


def answer(question: str, facts: Iterable[Fact], options: Sequence[str] | None = None, *,
           countries: frozenset[str] = frozenset(), around: str = "") -> Fact | None:
    """A fact for this very question, or None: then it is asked like any other.

    *options*: what the page offers to choose from; the fact then holds the one that says the
    stored value. *countries*: where the job is. *around*: other words at the field.
    """
    facts, text = list(facts), _plain(question)
    if owner_only(question):
        return None
    for answers, language, pattern in _ASKED:
        if found := pattern.fullmatch(text):
            break
    else:
        return None
    persona = _Persona(facts, found, countries, _normal(f"{question} {around}"))
    value = getattr(persona, answers)()
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        value = "Yes" if value else "No"
    if options is None:
        said = _written(value, language)
    else:
        same = [option for option in options if _same(option, value)]
        if len(same) != 1:
            return None
        said = same[0]
    if any(proven(question, said, fact) for fact in facts
           if answers != "nationality" or fact.id.startswith("persona_")):
        return None  # A stored answer, or a fact made on an earlier look, does already.
    digest = hashlib.sha256(f"{_normal(question)}\n{said}".encode()).hexdigest()[:12]
    return Fact("persona_" + digest, question.strip().rstrip(" *:"), said)
