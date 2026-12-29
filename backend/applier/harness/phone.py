"""A phone number beside a dialling code that the page shows.

Some phone fields stand with a button or a list that shows a dialling code, such as "+33".
The number that is sent is then that code and what the field holds. A stored number of another
country, typed as it is stored, would be sent under the wrong code.
"""

import asyncio
import re

import phonenumbers
from playwright.async_api import Error as PlaywrightError

_NUMBER = r"\+?[\d\s()./-]+"


def abroad(text: str):
    """A number written with its country, as "+33 ..." or "0033 ...", else None."""
    text = re.sub(r"^00", "+", text.strip())
    if not text.startswith("+") or not re.fullmatch(_NUMBER, text):
        return None
    try:
        return phonenumbers.parse(text, None)
    except phonenumbers.NumberParseException:
        return None


def national(number) -> str:
    """The digits of a number after its dialling code, without the "0" of a call at home."""
    return phonenumbers.national_significant_number(number)


# The helpers of the scripts below. A dialling code is "+" and up to three digits, and no
# number goes on after it: "France (+33)" shows one, "+33 6 12 34 56 78" is a number.
_HELPERS = r"""
    const CODE = /(?<![\w+])\+ ?(\d{1,3})(?![\s-]?\d)/g;
    const codes = t => [...(t || '').matchAll(CODE)].map(m => m[1]);
    const fields = 'input:not([type=hidden],[type=checkbox],[type=radio],[type=submit],' +
        '[type=button],[type=reset],[type=image],[type=file],[type=search]),textarea,' +
        '[contenteditable]';
    const list = '[role=dialog],[role=listbox],[role=menu],dialog,datalist,select';
    // The field's own box: the largest one around it, at most four levels up, that holds no
    // other field. The search field of a list that drops down is no other field.
    const boxOf = e => {
        let box = e;
        for (let i = 0; i < 4 && box.parentElement &&
             !box.parentElement.matches('form,body,html') &&
             ![...box.parentElement.querySelectorAll(fields)].some(f =>
                 f !== e && f.checkVisibility() && !f.closest(list)); i++)
            box = box.parentElement;
        return box === e ? null : box;
    };
    // What shows a dialling code in that box: a button or a list, in its words or in its
    // label or title, and an element whose whole text is a code. Each as [code, whether a
    // reader sees it as text, the control].
    const shows = e => {
        const box = boxOf(e), found = [];
        for (const k of box ? box.querySelectorAll('*') : []) {
            if (k === e || !k.checkVisibility() ||
                k.closest('[role=listbox],[role=option],[role=menu],datalist,option')) continue;
            if (k.tagName === 'SELECT') {
                const chosen = k.selectedOptions[0];
                for (const code of new Set(codes(`${chosen?.label || ''} ${k.value}`)))
                    found.push([code, true, k]);
            } else if (k.matches('button,[role=button],[role=combobox]:not(input)')) {
                const seen = codes(k.innerText);
                for (const code of new Set(seen)) found.push([code, true, k]);
                if (!seen.length)
                    for (const code of new Set(codes(
                        `${k.getAttribute('aria-label') || ''} ${k.title || ''}`)))
                        found.push([code, false, k]);
            } else if (!k.children.length && /^\s*\+ ?\d{1,3}\s*$/.test(k.textContent) &&
                       !k.closest('button,[role=button],[role=combobox],select'))
                found.push([codes(k.textContent)[0], true, null]);
        }
        return found;
    };
"""
_BESIDE = f"""node => {{{_HELPERS}
    const e = window.__jobpilotHarness?.nodes.get(node);
    if (!e?.isConnected) return null;
    const found = shows(e);
    return found.length ? {{codes: [...new Set(found.map(f => f[0]))],
                           seen: found.some(f => f[1])}} : null;
}}"""
# The one control that shows the code, when it can be used to choose another country.
_CONTROL = f"""node => {{{_HELPERS}
    const e = window.__jobpilotHarness?.nodes.get(node);
    const controls = e?.isConnected ? [...new Set(shows(e).map(f => f[2]).filter(Boolean))] : [];
    const k = controls.length === 1 ? controls[0] : null;
    // Never a control that may send the form or leave the page.
    if (!k || k.matches(':disabled') || k.getAttribute('aria-disabled') === 'true' ||
        k.tagName === 'BUTTON' && k.type !== 'button' && k.form || k.closest('a[href]'))
        return null;
    return k;
}}"""
# The entry of the opened list that carries the dialling code, and the country when several do.
_ENTRY = f"""([k, code, region]) => {{{_HELPERS}
    const root = k.tagName === 'SELECT' ? k :
        (k.getAttribute('aria-controls') || '').split(/\\s+/).map(id => id &&
            (k.getRootNode().getElementById?.(id) || document.getElementById(id)))
            .find(Boolean) || k.parentElement;
    const carries = o => codes(o.tagName === 'OPTION' ? `${{o.label}} ${{o.value}}` :
        o.innerText).includes(code) || o.getAttribute('data-dial-code') === code;
    const named = o => [...o.attributes].some(a =>
        a.value.toLowerCase() === region || a.name === 'id' &&
        RegExp(`(?:^|[-_])${{region}}$`, 'i').test(a.value));
    let entries = [...root.querySelectorAll('option,[role=option]')].filter(o =>
        (o.tagName === 'OPTION' || o.checkVisibility()) && !o.disabled &&
        o.getAttribute('aria-disabled') !== 'true' && carries(o));
    if (entries.length > 1) entries = entries.filter(named);
    return entries.length === 1 ? entries[0] : null;
}}"""


async def code_beside(frame, node) -> tuple[str, bool] | None:
    """The dialling code that the page shows beside a field, and whether it stands there as text.

    None without one. An empty code when the box shows several: then nothing says which counts.
    """
    try:
        found = await frame.evaluate(_BESIDE, node)
    except PlaywrightError:
        return None
    if not found:
        return None
    return (found["codes"][0] if len(found["codes"]) == 1 else ""), found["seen"]


def under_code(code: str, shown: str, stored: str) -> bool | None:
    """Whether a field beside the dialling code *code* holds the *stored* number.

    The field may hold the number as it is dialled in its country, with or without the "0" in
    front, or the whole number with its "+". The code must be that of the number: "+33" beside
    the digits of a Greek number makes a French number of them. None when the stored number
    has no country: then nothing can be compared.
    """
    number = abroad(stored)
    if number is None:
        return None
    if code != str(number.country_code):
        return False
    shown, digits = shown.strip(), re.sub(r"\D", "", shown)
    if not re.fullmatch(_NUMBER, shown):
        return False
    if shown.startswith("+") or digits.startswith("00"):
        return digits.removeprefix("00") == f"{number.country_code}{national(number)}"
    usual = phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.NATIONAL)
    return digits in {national(number), re.sub(r"\D", "", usual)}


def wrong_country(code: str, stored: str) -> str:
    """What the owner reads about a phone field that stands under another country."""
    shows = f"the country code +{code}" if code else "several country codes"
    return (f"the page shows {shows} beside this field, and the stored number is "
            f"{' '.join(stored.split())}: choose the country of the number and check the field")


async def wrong_under(frame, node, value: str, shown: str) -> str | None:
    """Why a phone field does not hold the number *value* under the code beside it, else None.

    None also for a field without such a code, and for a number stored without its country:
    these are judged by what the field shows alone.
    """
    if abroad(value) is None:
        return None
    beside = await code_beside(frame, node)
    if beside is None or under_code(beside[0], shown, value):
        return None
    return wrong_country(beside[0], value)


async def choose_country(page, frame, node, number) -> bool:
    """Choose the country of *number* in the list that stands with a phone field.

    The control that shows the code is opened, and the one entry that carries the code of the
    number is chosen: by its country when several countries share the code. True only when
    the page then shows that code beside the field.
    """
    code = str(number.country_code)
    region = (phonenumbers.region_code_for_number(number) or "").lower()
    try:
        control = (await frame.evaluate_handle(_CONTROL, node)).as_element()
        if control is None or not region:
            return False
        await control.evaluate("e => window.__jobpilotHarness.touched.add(e)")
        if await control.evaluate("e => e.tagName === 'SELECT'"):
            entry = (await frame.evaluate_handle(_ENTRY, [control, code, region])).as_element()
            if entry is None:
                return False
            await control.select_option(index=await entry.evaluate("o => o.index"), timeout=1000)
        else:
            await control.click(timeout=2000)
            entry = None
            for _ in range(10):
                entry = (await frame.evaluate_handle(_ENTRY, [control, code, region])).as_element()
                if entry is not None:
                    break
                await asyncio.sleep(0.1)
            if entry is None:
                # Close the list again: by the key, or by the control that opened it.
                await page.keyboard.press("Escape")
                if await control.evaluate("e => e.getAttribute('aria-expanded') === 'true'"):
                    await control.click(timeout=2000)
                return False
            await entry.scroll_into_view_if_needed(timeout=2000)
            await entry.click(timeout=2000)
        for _ in range(10):
            if await code_beside(frame, node) == (code, True):
                return True
            await asyncio.sleep(0.1)
    except PlaywrightError:
        return False
    return False


__all__ = ["abroad", "choose_country", "code_beside", "national", "under_code", "wrong_country",
           "wrong_under"]
