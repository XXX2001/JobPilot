# pyright: strict, reportPrivateUsage=false
"""A phone number beside a dialling code that the page shows.

Some phone fields stand with a button or a list that shows a dialling code, such as "+33".
The number that is sent is then that code and what the field holds. A stored number of another
country, typed as it is stored, would be sent under the wrong code.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Sequence

import phonenumbers
from playwright.async_api import ElementHandle, Frame, Page
from playwright.async_api import Error as PlaywrightError

from . import picks
from .execute import StalePage, note_work, press

type Number = phonenumbers.PhoneNumber

_NUMBER = r"\+?[\d\s()./-]+"
#: Stands for the code of a phone whose country nobody has chosen yet.
UNCHOSEN = "none"
# What a search box that asks for the country of a phone number is called: a word of each kind,
# and no word of another subject ("In which country would you like to be mobile?").
_PHONE_WORDS = ("phone telephone téléphone mobile cell handy telefon telefonnummer mobilnummer dial "
                "dialing dialling calling indicatif téléphonique vorwahl ländervorwahl").split()
_COUNTRY_WORDS = ("country code prefix préfixe pays land ländercode indicatif vorwahl "
                  "ländervorwahl").split()
_OTHER_WORDS = ("region territory area international number numéro nummer of for your the de du des "
                "le la votre et and or ou und der die das ihre für device select choose one "
                "required obligatoire pflichtfeld search").split()


def asks_country(name: str) -> bool:
    """Whether a field of this name asks for the country of a phone number."""
    words = set(re.findall(r"[^\W\d_]+", name.lower()))
    return bool(words & {*_PHONE_WORDS} and words & {*_COUNTRY_WORDS}
                and words <= {*_PHONE_WORDS, *_COUNTRY_WORDS, *_OTHER_WORDS})


def is_number(text: str) -> bool:
    """Whether a value is written as a phone number, and not as a date."""
    text = text.strip()
    if re.fullmatch(r"\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{2,4}", text):
        return False
    return bool(re.fullmatch(_NUMBER, text)) and len(re.sub(r"\D", "", text)) >= 7


def abroad(text: str):
    """A number written with its country, as "+33 ..." or "0033 ...", else None."""
    text = re.sub(r"^00", "+", text.strip())
    # "+44 (0)20 ...": the "(0)" is dialled at home only.
    text = re.sub(r"^(\+\d{1,3})\s*\(0\)", r"\1 ", text)
    if not text.startswith("+") or not re.fullmatch(_NUMBER, text):
        return None
    try:
        return phonenumbers.parse(text, None)
    except phonenumbers.NumberParseException:
        return None


def device_type(options: Sequence[str], stored: str) -> str | None:
    """Only unambiguous numbering plans distinguish mobile from fixed lines."""
    number = abroad(stored)
    if not number:
        return None
    names = {
        phonenumbers.PhoneNumberType.MOBILE: {"mobile", "mobile phone", "cell", "cell phone", "portable"},
        phonenumbers.PhoneNumberType.FIXED_LINE: {"landline", "fixed line", "fixe"},
    }.get(phonenumbers.number_type(number), set())
    matches = [o for o in options if o.strip().casefold() in names]
    return matches[0] if len(matches) == 1 else None


def _whole(number: Number) -> str:
    """The digits of a number as they are dialled from abroad, without the "+"."""
    return f"{number.country_code}{phonenumbers.national_significant_number(number)}"


def fits(code: str, number: Number) -> bool:
    """Whether a dialling code that a page shows is the code of the country of *number*.

    "+1 876" is not: it holds digits of the number, and nothing says how the page joins them.
    """
    return code == str(number.country_code)


def national(number: Number) -> str:
    """The digits of a number after its dialling code, without the "0" of a call at home."""
    return phonenumbers.national_significant_number(number)


# The helpers of the scripts below. A dialling code is "+" and up to three digits, and no
# number goes on after it: "France (+33)" shows one, "+33 1 99 00 12 34" is a number. With
# the digits of an area after it, as "+1 876", it is read whole, and is the code of no country.
_HELPERS = f"""
    const PHONES = {json.dumps(_PHONE_WORDS)}, COUNTRIES = {json.dumps(_COUNTRY_WORDS)},
        OTHERS = {json.dumps(_OTHER_WORDS)};
""" + r"""
    const wordsOf = t => (t || '').toLowerCase().match(/\p{L}+/gu) || [];
    const asksCountry = t => { const w = wordsOf(t); return w.some(x => PHONES.includes(x)) &&
        w.some(x => COUNTRIES.includes(x)) &&
        w.every(x => [...PHONES, ...COUNTRIES, ...OTHERS].includes(x)); };
    const asksPhone = t => wordsOf(t).some(x => PHONES.includes(x));
    const cache = window.__jobpilotHarness;
    const nameOf = e => cache?.nameOf?.(e) || '';
    // A search box that asks for the country of the phone, and the code of the chosen entry.
    // By its name, or, where it names the field only "Search" (Workday's countryPhoneCode), by a
    // chosen country that shows one dialling code: "France (+33)", a bare "+33" or "(+33)". A
    // stray "+N" in other text ("Remote +5", "+3 months") is no code, and a box whose chosen
    // shows none (a plain search field) is not one. This is read only beside a phone number.
    const codeChosen = t => {
        if (codes(t).length !== 1) return false;
        const p = plain(t);
        return /\(\s*\+\s*\d{1,3}(?:[ -]?\d{1,4})?\s*\)/.test(p) || bare(p);
    };
    const countryBox = k => { if (k.tagName !== 'INPUT') return null;
        const box = cache?.picker?.(k);
        return box && (asksCountry(nameOf(k)) || box.chosen.some(codeChosen)) ? box : null; };
    const codesOf = (k, box) => { const found = [...new Set(codes(box.chosen.join(' ')))];
        return (found.length ? found : ['none']).map(code => [code, true, k]); };
    const plain = t => (t || '').normalize('NFKC');
    const CODE = /(?<![\w+])\+ ?(\d{1,3}(?:[ -]?\d{1,4})?)(?![\s-]?\d)/g;
    const codes = t => [...plain(t).matchAll(CODE)].map(m => m[1].replace(/\D/g, ''));
    // A text that is a code and little else: "+33", "(+33)", "FR +33".
    const bare = t => codes(t).length === 1 &&
        !/\d/.test(plain(t).replace(CODE, '')) &&
        plain(t).replace(CODE, '').replace(/[\s()\[\]]/g, '').length <= 3;
    const list = '[role=dialog],[role=listbox],[role=menu],dialog,datalist,select';
    const up = e => e.parentElement || e.getRootNode().host || null;
    const own = e => [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.data).join(' ');
    // What shows a dialling code in a box around the field. Each as [code, whether a reader
    // sees it as text beside the field, the control that shows it].
    const within = (box, e) => {
        const found = [];
        for (const k of [box, ...box.querySelectorAll('*')]) {
            if (k === e || k.contains(e) && k !== box || !k.checkVisibility() ||
                k.closest('[role=listbox],[role=option],[role=menu],datalist,option')) continue;
            const asked = countryBox(k);
            if (asked) { found.push(...codesOf(k, asked)); continue; }
            const marked = () => codes([k.getAttribute('aria-label'), k.title,
                                        k.getAttribute('alt')].filter(Boolean).join(' '));
            if (k.tagName === 'SELECT') {
                const chosen = k.selectedOptions[0];
                for (const code of new Set(codes(`${chosen?.label || ''} ${k.value}`)))
                    found.push([code, true, k]);
            } else if (k.matches('button,[role=button],[role=combobox]:not(input)')) {
                const seen = codes(k.innerText);
                for (const code of new Set(seen)) found.push([code, true, k]);
                if (!seen.length) for (const code of new Set(marked()))
                    found.push([code, false, k]);
            } else if (k.closest('button,[role=button],[role=combobox]:not(input),select')) {
                continue;  // The words of a control were read with the control.
            } else if (k.matches('input') && (k.readOnly || k.disabled) && bare(k.value)) {
                found.push([codes(k.value)[0], true, null]);
            } else if (bare(own(k))) {
                // In a label it is a hint about the number, not the start of it.
                found.push([codes(own(k))[0], !k.closest('label,legend'), null]);
            } else for (const code of new Set(marked())) found.push([code, false, null]);
        }
        return found;
    };
    // The nearest box around the field that shows a code: at most six levels up, inside
    // the form, and not past a box that holds another phone field or a whole part of a form.
    const fields = 'input:not([type=hidden],[type=checkbox],[type=radio],[type=submit],' +
        '[type=button],[type=reset],[type=image],[type=file]),textarea,select,[contenteditable]';
    const shows = e => {
        let box = e;
        for (let i = 0; i < 6; i++) {
            const next = up(box);
            if (!next || next.matches('form,body,html')) break;
            const others = [...next.querySelectorAll(fields)].filter(f =>
                f !== e && f.checkVisibility() && !f.closest(list));
            if (others.some(f => f.type === 'tel') || others.length > 3) break;
            box = next;
            const found = within(box, e);
            if (found.length) return found;
        }
        return far(e);
    };
    // Such a search box can be a field of its own, among many others. It belongs to the phone
    // field when the form has one of each; with more, nothing says which code counts.
    const far = e => {
        if (!cache?.picker || !asksPhone(nameOf(e)) || countryBox(e)) return [];
        const inputs = [...(e.closest('form') || document).querySelectorAll('input')]
            .filter(k => ['text', 'search', 'tel'].includes(k.type) && k.checkVisibility());
        const boxes = inputs.filter(k => k !== e && countryBox(k));
        if (!boxes.length) return [];
        const phones = inputs.filter(k => !cache.picker(k) && asksPhone(nameOf(k)) &&
            !/\bext/i.test(nameOf(k)));
        return boxes.length === 1 && phones.length === 1 ? codesOf(boxes[0], countryBox(boxes[0])) :
            [['1', true, null], ['2', true, null]];
    };
"""
_BESIDE = f"""node => {{{_HELPERS}
    const e = window.__jobpilotHarness?.nodes.get(node);
    // Only a field that takes a number as text: no date, no list, no editor.
    if (!e?.isConnected || !e.matches('input') || !['tel', 'text'].includes(e.type)) return null;
    const found = shows(e);
    return found.length ? {{codes: [...new Set(found.map(f => f[0]))],
                           seen: found.some(f => f[1])}} : null;
}}"""
# The one control that shows the code, when it opens a list of countries. Never a control
# that may send the form or leave the page: a list says that it is one.
_CONTROL = f"""node => {{{_HELPERS}
    const e = window.__jobpilotHarness?.nodes.get(node);
    const controls = e?.isConnected ? [...new Set(shows(e).map(f => f[2]).filter(Boolean))] : [];
    const k = controls.length === 1 ? controls[0] : null;
    if (!k || k.matches(':disabled') || k.getAttribute('aria-disabled') === 'true') return null;
    if (k.tagName === 'SELECT') return k.multiple ? null : k;
    if (countryBox(k)) return k;
    const opens = /^(?:listbox|dialog|menu|tree|grid|true)$/.test(
        k.getAttribute('aria-haspopup') || '') || k.hasAttribute('aria-expanded') ||
        k.getAttribute('role') === 'combobox';
    // Without a word about a list, only a control that shows a code and nothing else: a country
    // in two letters and the name of an icon ("keyboard_arrow_down") may stand beside it.
    const plainCode = k.matches('button[type=button],[role=button]') && bare(k.innerText
        .replace(/[a-z]+(?:_[a-z]+)+\\b/g, ' ').replace(/\\b[A-Z]{{2}}\\b/g, ' '));
    if (!(opens || plainCode) || k.tagName === 'BUTTON' && k.type !== 'button' && k.form ||
        k.closest('a[href]') || !bare(k.innerText.replace(/\\p{{L}}+/gu, ' ')))
        return null;
    return k;
}}"""
# The entry of the opened list that carries the dialling code, and the country when several do.
_ENTRY = f"""([k, country, region]) => {{{_HELPERS}
    const root = k.tagName === 'SELECT' ? k :
        (k.getAttribute('aria-controls') || '').split(/\\s+/).map(id => id &&
            (k.getRootNode().getElementById?.(id) || document.getElementById(id)))
            .find(Boolean) || k.parentElement;
    const carries = o => codes(o.tagName === 'OPTION' ? `${{o.label}} ${{o.value}}` :
        o.innerText).includes(country) || o.getAttribute('data-dial-code') === country;
    const iso = o => (o.getAttribute('data-country-code') || o.getAttribute('data-country') ||
        (/^[A-Za-z]{{2}}$/.test(o.getAttribute('value') || '') ? o.getAttribute('value') : '')
        ).toLowerCase();
    const named = o => iso(o) === region || !iso(o) && RegExp(
        `(?:^|[-_])${{region}}$`, 'i').test(o.id);
    const listed = box => [...box.querySelectorAll('option,[role=option]')].filter(o =>
        (o.tagName === 'OPTION' || o.checkVisibility()) && !o.disabled &&
        o.getAttribute('aria-disabled') !== 'true' && carries(o));
    let entries = listed(root);
    // A list that is drawn apart from its button, in a layer of the page.
    if (!entries.length && k.tagName !== 'SELECT') entries = listed(document);
    if (entries.length > 1) entries = entries.filter(named);
    // An entry that names another country is not the one, also when it is the only one.
    return entries.length === 1 && (!iso(entries[0]) || iso(entries[0]) === region) ?
        entries[0] : null;
}}"""
_NODE = """k => { for (const [node, e] of window.__jobpilotHarness.nodes) if (e === k) return node;
    return null; }"""


async def component(frame: Frame, node: int) -> list[object] | None:
    """The structured number of a phone component, [] if it cannot be read."""
    return await frame.evaluate("""node => {
        const c = window.__jobpilotHarness;
        return c?.phoneData?.(c.nodes.get(node)) ?? null;
    }""", node)


def _matches_component(parts: list[object], stored: str, shown: str) -> bool:
    number = abroad(stored)
    if not number or len(parts) != 4:
        return False
    country, local, full, codes = parts
    code = str(number.country_code)
    return bool(isinstance(country, str) and country.upper() == phonenumbers.region_code_for_number(number)
                and isinstance(full, str) and full.startswith("+") and abroad(full) == number
                and isinstance(local, str) and under_code(code, local, stored)
                and under_code(code, shown, stored, seen=bool(codes))
                and codes in ([], [code]))


async def code_beside(frame: Frame, node: int) -> tuple[str, bool] | None:
    """The dialling code that the page shows beside a field, and whether it stands there as text.

    None without one. An empty code when the box shows several: then nothing says which counts.
    """
    found = await frame.evaluate(_BESIDE, node)
    if not found:
        return None
    return (found["codes"][0] if len(found["codes"]) == 1 else ""), found["seen"]


def under_code(code: str, shown: str, stored: str, seen: bool = True) -> bool | None:
    """Whether a field beside the dialling code *code* holds the *stored* number.

    The code must be the start of the number: "+33" beside the digits of a Greek number makes
    a French number of them. After a code that stands there as text (*seen*), the field holds
    the rest of the number, with or without the "0" of a call at home. Beside a code that is
    only in a label or a title, it may also hold the whole number with its "+". None when the
    stored number has no country: then nothing can be compared.
    """
    number = abroad(stored)
    if number is None:
        return None
    if not fits(code, number):
        return False
    shown, digits = " ".join(shown.split()), re.sub(r"\D", "", shown)
    if not re.fullmatch(_NUMBER, shown):
        return False
    if shown.startswith(("+", "00")):
        return not seen and digits[2 if shown.startswith("00") else 0:] == _whole(number)
    usual = phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.NATIONAL)
    return digits in {national(number), re.sub(r"\D", "", usual)}


def _said(stored: str) -> str:
    return " ".join(stored.split())


def _shows(code: str) -> str:
    if code == UNCHOSEN:
        return "no chosen country code"
    return f"the country code +{code}" if code else "several country codes"


def wrong_country(code: str, stored: str) -> str:
    """What the owner reads about a phone field that stands under another country."""
    shows = _shows(code)
    return (f"the page shows {shows} beside this field, and the stored number is "
            f"{_said(stored)}: choose the country of the number and check the field")


def no_country(code: str, stored: str) -> str:
    """What the owner reads about a number without its country beside a dialling code."""
    shows = _shows(code)
    return (f"the page shows {shows} beside this field, and the stored number {_said(stored)} "
            "has no country code: fill this field, and store the number with its country code")


def _dropped(shown: str, stored: str) -> str:
    return (f'the field holds "{_said(shown)}" and the stored number is {_said(stored)}: the '
            'page dropped the "+" of the country code, check the field and its country')


async def wrong_under(frame: Frame, node: int, value: str, shown: str) -> str | None:
    """Why a phone field does not hold the number *value*, else None.

    Beside a dialling code, the field must hold the number under the code of its own country,
    and a number stored without its country proves nothing there. Anywhere, the digits of the
    whole number without their "+" are not the number: the page reads them as a number of its
    own country. Everything else is judged by what the field shows alone.
    """
    if not is_number(value):
        return None
    try:
        if (parts := await component(frame, node)) is not None:
            return None if _matches_component(parts, value, shown) else (
                "the phone widget does not confirm the stored country and number")
        beside = await code_beside(frame, node)
    except PlaywrightError:
        return "the page could not be read beside this field: check the field"
    number = abroad(value)
    if beside is None:
        text = shown.strip()
        if number is None or text.startswith(("+", "00")) or re.sub(
                r"\D", "", text) != _whole(number):
            return None
        return _dropped(shown, value)
    if number is None:
        return no_country(beside[0], value)
    return None if under_code(beside[0], shown, value, beside[1]) else wrong_country(
        beside[0], value)


async def selected_country(frame: Frame, node: int, number: Number) -> tuple[int, str] | None:
    """Bind the selected item to this phone, even when it covers its search input."""
    control = (await frame.evaluate_handle(_CONTROL, node)).as_element()
    if control is None:
        return None
    try:
        if not await control.evaluate("e => !!window.__jobpilotHarness.picker?.(e)"):
            return None
        shown = await picks.chosen(control)
        if len(shown) == 1 and picks.country_of(number)(shown) == 0:
            listed = await control.evaluate(_NODE)
            if listed is not None:
                return listed, shown[0]
    finally:
        await control.dispose()
    return None


async def choose_country(page: Page, frame: Frame, node: int, number: Number) -> tuple[bool, int | None]:
    """Choose the country of *number* in the list that stands with a phone field.

    The control that shows the code is opened, and the one entry that carries the code of the
    number is chosen: by its country when several countries share the code. True only when
    the page then shows that code beside the field. With it, the control as the page reader
    numbers it, when it does.
    """
    country = str(number.country_code)
    region = (phonenumbers.region_code_for_number(number) or "").lower()
    target = [country, region]
    control = None
    try:
        control = (await frame.evaluate_handle(_CONTROL, node)).as_element()
        if control is None or not region:
            return False, None
        listed = await control.evaluate(_NODE)
        if await control.evaluate("e => !!window.__jobpilotHarness.picker?.(e)"):
            if not await choose_in_box(page, frame, control, number):
                return False, listed
            beside = await code_beside(frame, node)
            return bool(beside and beside[1] and fits(beside[0], number)), listed
        await control.evaluate("e => window.__jobpilotHarness.touched.add(e)")
        await note_work(frame.page, control)
        if await control.evaluate("e => e.tagName === 'SELECT'"):
            entry = (await frame.evaluate_handle(_ENTRY, [control, *target])).as_element()
            if entry is None:
                return False, listed
            await control.select_option(index=await entry.evaluate("o => o.index"), timeout=1000)
        else:
            await press(page, control)
            entry = None
            for _ in range(10):
                entry = (await frame.evaluate_handle(_ENTRY, [control, *target])).as_element()
                if entry is not None:
                    break
                await asyncio.sleep(0.1)
            if entry is None:
                await _close(page, control)
                return False, listed
            await press(page, entry)
        for _ in range(10):
            beside = await code_beside(frame, node)
            if beside and beside[1] and fits(beside[0], number):
                return True, listed
            await asyncio.sleep(0.1)
    except (PlaywrightError, StalePage):
        # A list that this opened is not left open over the form.
        try:
            if control is not None and await control.evaluate(
                    "e => e.tagName !== 'SELECT' && e.getAttribute('aria-expanded') === 'true'"):
                await _close(page, control)
        except (PlaywrightError, StalePage):
            pass
        return False, None
    return False, listed


async def choose_in_box(page: Page, frame: Frame, control: ElementHandle, number: Number) -> bool:
    """Choose the country of *number* in a search box, as the page then shows it."""
    try:
        got = await picks.pick(page, frame, control, picks.country_of(number))
        await picks.close(page, control)
        return bool(got.chosen)
    except (PlaywrightError, StalePage):
        await picks.close(page, control)
        return False


async def _close(page: Page, control: ElementHandle) -> None:
    """Close a list that was opened: by the control that opened it, else by the key.

    Never the key inside a dialog: there it would close the form with the list.
    """
    if await control.evaluate("e => e.getAttribute('aria-expanded') === 'true'"):
        await press(page, control)
    elif not await control.evaluate(
            "e => !!e.closest('dialog,[role=dialog],[role=alertdialog],[aria-modal=true]')"):
        await page.keyboard.press("Escape")


__all__ = ["abroad", "asks_country", "choose_country", "choose_in_box", "code_beside", "component",
           "device_type", "fits", "is_number", "national", "no_country", "selected_country", "under_code", "wrong_country", "wrong_under"]
