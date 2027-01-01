"""What the papers prove about the languages a person speaks.

A wrong level is a false claim that an interview shows at once. So every question about a language,
a level, fluency, a mother tongue or a working language comes here, also one that names no
language, and it is answered only from stored answers about languages or from a line of the CV in
which the level directly follows its language. Each language in the answer has to reach the level
that the question asks for. Where that level cannot be read, there is no answer.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import date

from backend.applier.harness.form_model import _normal

_NO = {"0", "no", "non", "nein", "none", "aucun", "aucune", "keine", "οχι"}
_YES = {"yes", "oui", "ja", "ναι"}
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
# The languages that applications ask for. Each name stands apart, so that a level is read only
# where it follows its own language.
_TONGUES = {name: re.compile(rf"\b(?:{words})\b") for name, words in {
    "english": r"english|anglais\w*|englisch\w*|αγγλικ\w*", "french": r"french|francais\w*|franzosisch\w*|γαλλικ\w*",
    "german": r"german|allemand\w*|deutsch\w*|γερμανικ\w*", "spanish": r"spanish|espagnol\w*|spanisch\w*|ισπανικ\w*",
    "italian": r"italian|italien\w*|ιταλικ\w*", "dutch": r"dutch|neerlandais\w*|niederlandisch\w*|hollandais|ολλανδικ\w*",
    "portuguese": r"portug\w*|πορτογαλικ\w*", "polish": r"polish|polonais\w*|polnisch\w*|πολωνικ\w*", "arabic": r"arab\w*|αραβικ\w*",
    "greek": r"greek|grec\w*|griechisch\w*|ελληνικ\w*", "chinese": r"chinese|chinois\w*|chinesisch\w*|mandarin|κινεζικ\w*",
    "japanese": r"japan\w*|japonais\w*|ιαπωνικ\w*", "russian": r"russ\w*|ρωσικ\w*", "turkish": r"turk\w*|turc\w*|τουρκικ\w*",
    "swedish": r"swedish|suedois\w*|schwedisch\w*|σουηδικ\w*", "danish": r"danish|danois\w*|danisch\w*|δανικ\w*",
    "czech": r"czech|tcheque\w*|tschechisch\w*|τσεχικ\w*", "romanian": r"romanian|roumain\w*|rumanisch\w*|ρουμανικ\w*",
    "ukrainian": r"ukrain\w*|ουκρανικ\w*", "hindi": "hindi", "norwegian": r"norwegian|norvegien\w*|norwegisch\w*|νορβηγικ\w*",
    "hungarian": r"hungarian|hongrois\w*|ungarisch\w*", "catalan": r"catalan\w*|katalanisch\w*",
    "bulgarian": r"bulgarian|bulgare\w*|bulgarisch\w*|βουλγαρικ\w*", "finnish": r"finnish|finnois\w*|finnisch\w*", "korean": r"korea\w*|coreen\w*|κορεατικ\w*", "latin": r"latin|λατινικ\w*"}.items()}


def tongues(text: str) -> frozenset[str]:
    return frozenset(name for name, words in _TONGUES.items() if words.search(text))


_FLUENT = re.compile(r"\b(?:fluen\w*|courant|couramment|fliessend|verhandlungssicher|native|bilingu\w*|"
                     r"maternelle|mother tongue|muttersprach\w*|c[12])\b")
_A_LEVEL = (rf"(?:{_FLUENT.pattern}|\b(?:[ab][12]|basic|beginner|elementary|intermediate|advanced|notions|"
            r"debutant\w*|scolaire|intermediaire|avance\w*|grundkenntnisse|anfanger\w*)\b)")
# The only shapes in which a level counts, each a part of a line by itself: "German: B1",
# "German (native", "German level B1", "Fluent in German". Any other word makes it something else:
# "German C1 course", "School German".
_NOT_REACHED = re.compile(
    r"\b(?:exams?|expected|angestrebt|desired|only|nur|seulement|uniquement|reading|writing|speaking|listening|lu|ecrit|oral|"
    r"lesen|lecture|planned|learn\w*|learners?|apprentissage|lerne\w*|course|in progress|goals?|ziel|objectif|"
    r"targets?|team|wanted|want|reach|wish|would|future|required|teaching|forgotten|passive|rusty|school)\b")
_BEFORE_LEVEL = r"\W*(?:(?:level|niveau|language|langue|sprache|proficiency|kenntnisse)\W+){0,2}"
_PART = re.compile(r"[|,;/\u2022\u00b7\n]|(?<=[.!?])\s| [-\u2013\u2014] ")
_TEST_SCORE = re.compile(r"\W*\b(?:toeic|toefl|ielts)\b[^\w|;/\n]*\d*")
_HEADING = re.compile(r"^\W*(?:languages?|langues?|sprachen?|sprachkenntnisse)(?: (?:spoken|parlees)(?: and levels)?)?\s*:")


def _on_language(text: str, tongue: str) -> str:
    """The language with its level, as a text states it, or "" when that is not beyond doubt."""
    name, found = _TONGUES[tongue].pattern, set[str]()
    above = ""
    for line in map(_normal, text.splitlines()):
        heading, above = above if len(above.split()) < 5 else "", line
        if re.search(name, line) and (_NOT_REACHED.search(line) or _NOT_REACHED.search(heading) or any(
                int(year) >= date.today().year for year in _YEAR.findall(line))):
            return ""
        line = _TEST_SCORE.sub(" ", _HEADING.sub("", line))
        parts = [" ".join(part.split()) for part in _PART.split(line)]
        for part, after in zip(parts, [*parts[1:], ""], strict=True):
            if re.search(name, part) is None or re.fullmatch(rf"\W*{_A_LEVEL}\W*", after):
                continue  # "English, German (native, A2)" counts the levels in another order.
            if level := (re.fullmatch(rf"\W*{name}{_BEFORE_LEVEL}({_A_LEVEL})(?: level| niveau)?\W*", part)
                         or re.fullmatch(rf"\W*(?:level|niveau)\W+(?:de |in |of |d')?{name}\W*({_A_LEVEL})\W*", part)
                         or re.fullmatch(rf"\W*({_A_LEVEL})\W*(?:(?:in|en|im)\W+)?{name}\W*", part)):
                found.add(level.group(1))
            elif re.search(_A_LEVEL, part):
                return ""
    return f"{tongue} {found.pop()}" if len(found) == 1 else ""


# A question that asks for more than a word of the language, in any language.
_GOOD = re.compile(r"\b(?:proficien\w*|(?:good|excellent|strong|full|working) (?:command|knowledge|level)|"
                   r"command of|(?:bonne?|excellente?) (?:maitrise|connaissance|niveau)|maitris\w*|"
                   r"(?:sehr )?gute?\w* \w*kenntnisse|beherrsch\w*)\b")
# A "yes" is proved by a level only when the question asks for the level and for nothing else. "Are
# you German?" and "Are you fluent in German and a good driver?" ask for more.
_ASKS_LANGUAGE = (
    r"\W*(?:(?:do|can) you (?:speak|write|read|understand)(?: and (?:speak|write|read|understand))? "
    r"(?:fluent |good )?{0}(?: fluently| well)?{1}|"
    r"(?:are you|have you) (?:fluent|proficient) in (?:written and spoken )?{0}|(?:fluent|fluency|proficiency) in {0}|"
    r"is your {0}(?: level)? (?:at least |at )?(?:level )?(?:{2}|fluent|good)(?: level)?(?: or (?:above|higher|better))?|"
    r"do you have (?:an? |at least )?(?:very )?(?:good|excellent|strong|fluent|professional|business|full professional) "
    r"(?:(?:command|knowledge|level|proficiency) (?:of|in) )?{0}(?: skills| level| proficiency)?|"
    r"{0}(?: level)?(?: {2})?(?: level)?(?: or (?:above|higher|better))?|"
    r"(?:parlez-vous|maitrisez-vous|pratiquez-vous) (?:couramment )?(?:le |l')?{0}(?: couramment)?{1}|"
    r"avez-vous un (?:bon|tres bon|excellent) niveau (?:d'|de |en ){0}|"
    r"votre {0} est-il courant|"
    r"μιλατε {0}|"
    r"sprechen sie (?:fliessend |gut |sehr gut )?{0}(?: fliessend)?{1}|haben sie (?:sehr )?gute {0}"
    r")\W*")
# "Can you work in X?": from B2 on.
_WORKS_IN = (r"\W*(?:(?:can|could) you work in|are you able to work in|(?:are you|would you be) comfortable (?:with )?working in|"
             r"etes-vous a l'aise (?:pour travailler )?en|pouvez-vous travailler en|konnen sie auf) {0}(?: arbeiten)?\W*")
_IS_NATIVE = (r"\W*(?:is {0} your (?:mother tongue|native language|first language)|"
              r"is your (?:mother tongue|native language|first language) {0}|are you an? native {0} speaker|"
              r"(?:le |l')?{0} est-(?:il|elle) votre langue maternelle|ist {0} ihre muttersprache)\W*")
# "Do you speak X?" and nothing more.
_PLAIN_LANGUAGE = re.compile(
    rf"\W*(?:(?:do|can) you speak|parlez-vous|sprechen sie)\s+(?:l'|le )?(?:{"|".join(words.pattern for words in _TONGUES.values())})\W*")


def _as_stated(stored: str) -> str:
    """A stored answer as a CV would write it: "English level: C1" is "English: C1"."""
    meaning, _, value = stored.partition(": ")
    if _NATIVE.search(meaning) and re.fullmatch(r"[^\W\d_]+", value.strip()):
        return f"{value}: native"  # "Mother tongue: Greek"
    if len(named := tongues(meaning)) == 1 and not tongues(value):
        return f"{next(iter(named))}: {value}"
    return value


def _asks_level(asked: str, tongue: str) -> bool:
    """Whether the question asks how well one language is spoken, and nothing more."""
    level = r"(?:level )?[abc][12]"
    at = rf"(?: (?:at|with|mit|avec|auf)(?: an?| le| un| dem)? (?:least |niveau |level )?{level}(?: level)?(?: or (?:above|higher))?)?"
    return bool(re.fullmatch(_ASKS_LANGUAGE.format(_TONGUES[tongue].pattern, at, level), asked))


_NATIVE = re.compile(r"\b(?:native|mother tongue|first language|maternelle|muttersprach\w*|μητρικ\w*)\b")
_WELL = re.compile(
    r"\b(?:working language|langue de travail|arbeitssprache|professional\w*|professionnel\w*|business|advanced|avancee?|"
    r"excellente?s?|ausgezeichnet\w*|(?:very |tres |sehr )?(?:good|well|bien|bonn?e?s?|gut\w*)|ευχερ\w*|αριστ\w*)\b")
# Words that make a question one about languages, when it names none of them.
_ABOUT = re.compile(
    rf"{_FLUENT.pattern}|{_NATIVE.pattern}|{_GOOD.pattern}|"
    r"\b(?:languages?|langues?|sprach\w*|\w*sprache\w*|linguisti\w*|speak|spoken|parle[rz]?|parlees?|sprechen|cefr|cecrl?|"
    r"(?:zwei|drei|mehr)sprachig\w*|(?:bi|tri|multi)lingu\w*|plurilingue\w*|γλωσσ\w*|διγλωσσ\w*|επιπεδο|ομιλ\w*|μιλα\w*)\b|\b(?:level|niveau|stufe)\b.{0,12}\b[abc][12]\b|^\W*[abc][12]\W*$")
# Languages whose level is not read from a CV: a question about one gets no answer.
_OTHERS = re.compile(
    r"\b(?:basque|breton|cors(?:e|ican)|irish|welsh|flemish|flamand|luxembourg\w*|serbian|croatian|slovak\w*|sloven\w*|albanian|estonian|"
    r"latvian|lithuanian|hebrew|persian|farsi|urdu|bengali|tamil|punjabi|vietnamese|vietnamien|thai|indonesian|malay|swahili|"
    r"berber|berbere|tamazight|afrikaans|icelandic|armenian|georgian|klingon)\b")
_NOT_SPOKEN = re.compile(
    r"\b(?:programming|scripting|coding|markup|query|programmation|programmier\w*|cloud|react)[ -]?(?:languages?|sprach\w*|native)?\b|"
    r"\blangages?\b")
# "Which languages do you speak?", and nothing of a level: what the CV gives at B1 or more.
_WHICH_SPOKEN = re.compile(
    r"\W*(?:(?:which|what)(?: other| foreign)? languages? (?:do|can) you speak|(?:foreign )?languages?(?: spoken| skills)?(?: and levels?)?|"
    r"quelles? langues? (?:etrangeres? )?parlez-vous|langues?(?: etrangeres?)?(?: parlees?)?(?: et niveaux?)?|"
    r"welche (?:fremd)?sprachen sprechen sie|(?:fremd)?sprachen|sprachkenntnisse|(?:ξενεσ )?γλωσσεσ)\W*")
# The words of a question that asks how well one language is spoken.
_WHICH_LEVEL = frozenset("""what which is your of the in level how well do you speak language skills skill proficiency knowledge
    current please indicate select quel quelle est votre niveau de d en le la l langue maitrise indiquez wie gut sprechen sie ihr
    ihre ist welches auf haben kenntnisse sprachniveau sprachkenntnisse επιπεδο γνωσησ γνωση σασ στα των ποιο ειναι το τα""".split())
# A stored answer gives a level only when its question holds no other word: not "French
# comprehension", "your partner's French" or "the French of your team".
_OF_THE_OWNER = _WHICH_LEVEL | frozenset("""languages langues sprachen spoken parlees gesprochene levels niveaux foreign etrangeres
    all i my mother tongue native first maternelle muttersprache and et und fluent fluency""".split())
# All languages that a person speaks: one that this list does not name is not spoken.
_THE_WHOLE_LIST = re.compile(
    r"(?:all )?(?:the )?languages? (?:that )?(?:i speak|you speak|spoken)(?: (?:and|with) (?:their |your )?levels?)?|"
    r"langues parlees(?: et (?:leurs )?niveaux?)?|gesprochene sprachen(?: und niveaus?)?|sprachen und niveaus?")
# CEFR levels in words, and the levels that each word stands for. One table for the papers and
# for the form. "Bilingual" says more than C1, and "professional" has no place in it.
_IN_WORDS: tuple[tuple[re.Pattern[str], range], ...] = tuple((re.compile(rf"\b(?:{words})\b"), levels) for words, levels in (
    (r"native(?: speaker)?|mother tongue|bilingu\w*|(?:langue )?maternelle|muttersprach\w*", range(7, 8)),
    (r"upper[ -]intermediate|intermediaire superieure?|obere mittelstufe", range(4, 5)),
    (r"advanced|fluent|proficient|avancee?|courant|fliessend|verhandlungssicher", range(5, 8)),
    (r"intermediate|intermediaire|mittelstufe", range(3, 4)),
    (r"basic|beginner|elementary|notions|debutante?|scolaire|grundkenntnisse|anfanger\w*", range(1, 3)),
))
_FILLER = frozenset("and et und level niveau language languages langue langues sprachen or above higher at και (".split())
_BASIC = re.compile(r"basic|beginner|elementary|notions|debutant|scolaire|grundkenntnisse|anfanger")


def _rank(level: str) -> int:
    """How high a level is: 1 (A1) to 6 (C2), and 7 for a native speaker."""
    if _NATIVE.search(level):
        return 7
    if found := re.search(r"\b([abc])([12])\b", level):
        return "abc".index(found[1]) * 2 + int(found[2])
    if _FLUENT.search(level):
        return 5
    return 1 if _BASIC.search(level) else 3 if re.search("intermedia", level) else 5


def _claims_only(said: str, proof: str) -> bool:
    """Whether a level that a form offers says no more, and nothing less, than the proved one.

    It may name the level twice: "C1 (Advanced)", "B1 - Intermediate", "Fluent / C1".
    """
    holds = _rank(proof)
    if re.search(_A_LEVEL, said) and set(re.findall(r"\w+", said)) <= set(re.findall(r"\w+", proof)) | _FILLER:
        return True
    levels = re.findall(r"\b[abc][12]\b", said)
    rest = re.sub(r"\b[abc][12]\b", " ", said)
    words = list[range]()
    for word, stands_for in _IN_WORDS:  # "upper intermediate" goes before "intermediate"
        if word.search(rest):
            words.append(stands_for)
            rest = word.sub(" ", rest)
    return bool(levels or words) and all(_rank(level) == holds for level in levels) and all(
        holds in stands_for for stands_for in words) and set(re.findall(r"\w+", rest)) <= _FILLER


def _asked_for(asked: str) -> int | None:
    """The level that a question asks for, or None when that cannot be read."""
    levels = {_rank(level) for level in re.findall(r"\b[abc][12]\b", asked)}
    if _NATIVE.search(asked):
        levels.add(7)
    elif re.search(r"\bbilingu\w*", asked):
        levels.add(7)  # "Bilingual in": more than a C1.
    elif _FLUENT.search(re.sub(r"\bc[12]\b", " ", asked)) or _GOOD.search(asked) or _WELL.search(asked):
        levels.add(5)
    if levels:
        return max(levels)
    return 3 if _WHICH_SPOKEN.fullmatch(asked) else None


def about_languages(question: str, options: Iterable[str] = (), answer: str = "") -> bool:
    """Whether a question, one of its options or the answer is about a language that is spoken."""
    texts = [_NOT_SPOKEN.sub(" ", _normal(text)) for text in (question, *options, answer)]
    return any(tongues(text) or _ABOUT.search(text) or _OTHERS.search(text) for text in texts)


def _of_the_owner(stored: str) -> bool:
    """Whether the question of a stored answer asks for the owner's level and for nothing else."""
    meaning = stored.partition(": ")[0]
    for words in _TONGUES.values():
        meaning = words.sub(" ", meaning)
    return set(re.findall(r"\w+", meaning)) <= _OF_THE_OWNER


def _speaks_not(asked: str, cv: str, stored: Sequence[str]) -> bool:
    """Whether the owner's list of all their languages leaves out the one that is asked for."""
    asks = tongues(asked)
    if len(asks) != 1 or not _PLAIN_LANGUAGE.fullmatch(asked) or asks & tongues(
            _normal("\n".join((cv, *stored)))):
        return False
    lists = [value for meaning, _, value in (_normal(fact).partition(": ") for fact in stored)
             if _THE_WHOLE_LIST.fullmatch(meaning.strip(" ?"))]
    return len(lists) == 1 and all(
        tongues(part) for part in re.split(r"[,;/\n]| and | et | und ", lists[0]))


def _level_of(tongue: str, cv: str, stored: Sequence[str]) -> str:
    """The level of one language in plain words: the stored answers say it first, then the CV."""
    for fact in stored:
        meaning, _, value = _normal(fact).partition(": ")
        if value.strip(" .!") in _NO and tongue in tongues(meaning):
            return ""
    said = {_on_language(_as_stated(text), tongue) for fact in stored
            if tongue in tongues(text := _normal(fact)) and not _NOT_REACHED.search(text)
            and re.search(_A_LEVEL, text) and _of_the_owner(text)}
    if said:
        return said.pop() if len(said) == 1 else ""
    return _on_language(cv, tongue)


def proves_language(question: str, answer: str, cv: str, stored: Sequence[str]) -> bool:
    """Whether the papers prove this answer to a question about languages."""
    asked, said = _normal(question), _normal(answer).strip(" .!")
    asks, named = tongues(asked), tongues(said)
    if said in _NO:
        return _speaks_not(asked, cv, stored)
    if said in _YES or not named:
        if len(asks) != 1:
            return False  # "Are you bilingual?" names nothing that a level could prove.
        (tongue,) = asks
        if not (proof := _level_of(tongue, cv, stored)):
            return False
        if said not in _YES:
            words = set(re.findall(r"[^\W\d_]+", _TONGUES[tongue].sub(" ", asked)))
            return words <= _WHICH_LEVEL and _claims_only(said, proof)
        name = _TONGUES[tongue].pattern
        if re.fullmatch(_IS_NATIVE.format(name), asked):
            return _rank(proof) == 7
        if re.fullmatch(_WORKS_IN.format(name), asked):
            return _rank(proof) >= 4
        if not _asks_level(asked, tongue):
            return False
        return _rank(proof) >= (_asked_for(asked) or 3)
    needed = _asked_for(asked)
    if needed is None or asks and not named <= asks:
        return False
    if _WHICH_SPOKEN.fullmatch(asked) and re.search(_A_LEVEL, said):
        needed = 1  # "German A2" beside its name claims no more than that.
    rest = said
    for tongue in named:
        proof = _level_of(tongue, cv, stored)
        if not proof or _rank(proof) < needed:
            return False
        claimed = _on_language(said, tongue) if re.search(_A_LEVEL, said) else ""
        if re.search(_A_LEVEL, said) and (
                not claimed or not _claims_only(_TONGUES[tongue].sub(" ", claimed), proof)):
            return False
        rest = _TONGUES[tongue].sub(" ", rest)
    return set(re.findall(r"\w+", re.sub(_A_LEVEL, " ", rest))) <= _FILLER
