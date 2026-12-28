"""Read verification mail through the existing Chrome session, without clicking mail.

The unread feed is read first and changes nothing. A message whose code or link is not in the
feed is opened, only from the site or its application system. Gmail then marks it as read.
"""

import asyncio
import re
import time
import unicodedata
from collections.abc import Collection
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Literal
from urllib.parse import SplitResult, parse_qs, unquote_plus, urlsplit
from xml.etree import ElementTree

from playwright.async_api import BrowserContext, Page, Response
from playwright.async_api import Error as PlaywrightError
from tld import get_fld

from backend.applier.site_policy import KNOWN_SYSTEMS, landed_on_blocked_site
from backend.browser.chrome import new_tab

FEED_URL = "https://mail.google.com/mail/feed/atom"
# The inbox, then its tabs Updates, Promotions, Social and Forums, then spam. Each feed lists
# unread mail only. Social, Forums and spam follow Gmail's own label names, not checked live.
FEED_LABELS = (
    "",
    "/%5Esmartlabel_notification",
    "/%5Esmartlabel_promo",
    "/%5Esmartlabel_social",
    "/%5Esmartlabel_group",
    "/%5Es",
)
MAX_ACCOUNTS = 6  # Google accounts of one profile that are looked at
# One list: a system whose pages may take the owner's data is one whose mail may be read.
ATS_MAIL_DOMAINS = KNOWN_SYSTEMS
# Several domains of one application system.
_SAME_SYSTEM = {"myworkdayjobs": "myworkday", "myworkdaysite": "myworkday",
                "sapsf": "successfactors"}

_ATOM = "{http://purl.org/atom/ns#}"
_CODE_WORD = re.compile(
    r"\b(?:code|verification|vérification|bestätigung|verifizierung|otp|"
    r"(?:bestätigungs|verifizierungs|sicherheits|aktivierungs|einmal|zugangs)-?code)\b", re.I)
_DASH = r"[-‐‑‒–]"
_CODE = re.compile(
    # One digit per box or table cell, two halves, or one piece.
    rf"(?<!\w)(?:[0-9](?:(?:\s{{1,3}}|{_DASH})[0-9]){{3,7}}|"
    rf"[A-Z0-9]{{3}}(?:\s|{_DASH})[A-Z0-9]{{3}}|[0-9]{{4}}(?:\s|{_DASH})[0-9]{{4}}|"
    rf"[0-9]{{2}}(?:(?:\s|{_DASH})[0-9]{{2}}){{2,3}}|[0-9]{{4,8}}|[A-Z0-9]{{6}})(?!\w)")
# "654321 is your verification code": the only wording that puts the code first.
_CODE_BEFORE = re.compile(
    r"\s+(?:is|est|ist|lautet)\s+(?:your|votre|ihr|dein)\s+(?:[\w-]+\s+){0,2}?"
    r"(?:\w*code|otp)\b", re.I)
_NUMBER = re.compile(r"(?<!\w)\+?[0-9](?:[0-9 .()/-]*[0-9])?(?!\w)")
_VERIFY_LINK = re.compile(
    r"verif|v[ée]rif|confirm|activat|validat|valider|activer|best(?:ä|ae)tig|aktivier", re.I)
_EXCLUDED_LINK = re.compile(
    r"unsub|d(?:e|é|es|és)-?a[ck]tiv|cancel|annul|stornier|widerruf|revoke|reject|refus|"
    r"not-?me|report|d[ée]sabonn|d[ée]sinscri|abmeld|abbestell|opt-?out|delete|supprimer|l(?:ö|oe)sch",
    re.I)
_NON_CODE_LABEL = re.compile(
    r"\b(?:code\s+postal|postal\s+code|(?:req\s+)?id|r[eé]f[eé]rence|"
    r"order)(?:\s+(?:is|est|number|no\.?))?\s*[:#=.-]?\s*$",
    re.I,
)
# Shorter summaries are taken as whole mails (assumed: Gmail documents no length).
_WHOLE_SUMMARY = 60
_CUT_END = re.compile(rf"(?:(?<!\w)[0-9A-Z]+(?:\s|{_DASH}|…|\.)*)+$")
_DURATION = re.compile(r"\s*(?:minutes?|hours?|jours?|heures?|days?|stunden?)\b", re.I)
_APPLICATION_VERB = (
    r"(sav|enregistr|submit|soumettr|envoy|sen[dt]|valid|confirm|complet|"
    r"finali|transmet|abschließ|abschliess|ab(?:zu)?schick|ab(?:zu)?send|"
    r"ein(?:zu)?reich|apply|postul|bewerb)"
)
_APPLICATION_NOUN = r"(application|candidature|dossier|bewerbung)"
_APPLICATION_TEXT = re.compile(
    _APPLICATION_VERB + r".{0,60}" + _APPLICATION_NOUN + "|"
    + _APPLICATION_NOUN + r".{0,60}" + _APPLICATION_VERB
    + r"|apply.{0,60}profile?|profile?.{0,60}apply|"
    r"review your application|recapitulatif de (votre|ma) candidature|"
    r"Zusammenfassung Ihrer Bewerbung|bewerbung bestatigen|"
    r"confirm your application|confirmer votre candidature|"
    r"/application|/apply|/candidature|/bewerbung",
    re.I,
)


def _application_text(text: str) -> bool:
    normalized = unicodedata.normalize("NFD", unquote_plus(text))
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    return bool(_APPLICATION_TEXT.search(re.sub(r"\s+", " ", normalized)))


@dataclass(frozen=True)
class Verification:
    code: str | None = None
    link: str | None = None


def extract_code(text: str) -> str | None:
    """Choose a code up to 40 characters after a cue, excluding common unrelated numbers."""
    if _application_text(text):
        return None
    cues = [
        cue
        for cue in _CODE_WORD.finditer(text)
        if not (
            re.match(r"\s+postal\b", text[cue.end() :], re.I)
            or re.search(r"\bpostal\s+$", text[: cue.start()], re.I)
        )
    ]
    phones = [
        number.span()
        for number in _NUMBER.finditer(text)
        if number.group().startswith("+") or len(re.sub(r"\D", "", number.group())) > 8
    ]
    candidates: list[tuple[int, int, str]] = []
    for match in _CODE.finditer(text):
        value = re.sub(rf"\s|{_DASH}", "", match.group())
        if not any(character.isdigit() for character in value):
            continue
        if re.fullmatch(r"(?:19|20)[0-9]{2}", value):
            continue
        if any(start <= match.start() and match.end() <= end for start, end in phones):
            continue
        if _NON_CODE_LABEL.search(text[: match.start()]) or _DURATION.match(text[match.end() :]):
            continue
        if _CODE_BEFORE.match(text[match.end() :]):
            candidates.append((0, match.start(), value))
            continue
        for cue in cues:
            distance = match.start() - cue.end()
            if 0 <= distance <= 40:
                candidates.append((distance, match.start(), value))
    return min(candidates)[2] if candidates else None


def _registrable_domain(host: str) -> str:
    return get_fld(f"https://{host.casefold().rstrip('.')}", fail_silently=True) or ""


def _http_url(link: str) -> SplitResult | None:
    if re.search(r"[\s\\\x00-\x1f\x7f]", link):
        return None
    try:
        url = urlsplit(link)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.password is not None
        ):
            return None
        _ = url.port  # Reject malformed ports as well as malformed hosts.
        return url
    except ValueError:
        return None


def _application_verification_link(link: str) -> bool:
    url = _http_url(link)
    if url is None:
        return False
    wording = unquote_plus(f"{url.path}?{url.query}#{url.fragment}")
    return bool(_VERIFY_LINK.search(wording)) and _application_text(wording)


def _systems(site_host: str, hosts: Collection[str] = ()) -> set[str]:
    """The application systems that this application uses: of its site and the hosts it opened."""
    return {_system(_registrable_domain(host)) for host in (site_host, *hosts) if host} - {""}


def _of_application(domain: str, site_host: str, hosts: Collection[str] = ()) -> bool:
    """Whether a registered domain is the application's own site or the system it uses.

    Another known application system is a stranger here, like any other site.
    """
    return bool(domain) and (
        domain == _registrable_domain(site_host) or _system(domain) in _systems(site_host, hosts))


def pick_link(
    links: list[str], site_host: str, sender_domain: str = "", named: Collection[str] = (),
    hosts: Collection[str] = (),
) -> str | None:
    """Choose an HTTPS verification link, binding ATS links to their sender or tenant.

    ``named``: links whose text says that they verify, while their address may say nothing.
    ``hosts``: the hosts this application opened; they tell which application system it uses.
    """
    site_domain = _registrable_domain(site_host)
    sender_system = _system(_registrable_domain(sender_domain))
    site_host = site_host.casefold().rstrip(".")
    for link in links:
        url = _http_url(link)
        if url is None or url.scheme != "https":
            continue
        host = (url.hostname or "").casefold().rstrip(".")
        domain = _registrable_domain(host)
        if not domain:
            continue
        if domain in ATS_MAIL_DOMAINS:
            # The system of this application, and sent by that system or to this very tenant.
            # "myworkday.com" and "myworkdayjobs.com" are one system.
            if not _of_application(domain, site_host, hosts) or (
                    _system(domain) != sender_system and host != site_host):
                continue
        elif domain != site_domain:
            continue
        wording = unquote_plus(f"{url.path}?{url.query}#{url.fragment}")
        if (
            not _application_text(wording)
            and not _EXCLUDED_LINK.search(wording)
            and (link in named or _VERIFY_LINK.search(wording))
        ):
            return link
    return None


class LinkLeft(RuntimeError):
    """A verification link led away from the site; the text is the host it led to."""


def _on_site(url: str, site_host: str, hosts: Collection[str] = ()) -> bool:
    """Whether a page is on the site of the application or on the application system it uses."""
    parsed = _http_url(url)
    if parsed is None or landed_on_blocked_site(url):
        return False
    return _of_application(_registrable_domain(parsed.hostname or ""), site_host, hosts)


_WINDOW_WAIT_S = 2.0  # for a window that the opened page opens to show where it leads


async def follow_link(
    context: BrowserContext, link: str, site_host: str, hosts: Collection[str] = ()
) -> None:
    """Open a verification link in a tab of its own, and close that tab.

    The address of the link was checked; where it leads was not. Every page the tab asks
    for, redirects included, must be on the site or on the application system that this
    application uses: the first one that is not is never requested, and LinkLeft tells the
    caller. A window that the page opens, or that such a window opens, is judged like a
    redirect and closed in every case;
    one that is elsewhere, or that shows no address, gives LinkLeft too.
    """
    page = await new_tab(context)
    left: list[str] = []
    windows: list[Page] = []

    def opened(window: Page) -> None:
        windows.append(window)
        window.on("popup", opened)  # A window can open a window of its own.

    page.on("popup", opened)
    try:
        # As for the mailbox: Playwright routes see only the first request of a redirect chain.
        session = await context.new_cdp_session(page)
        main_frame_id = (await session.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]

        async def guard_navigation(event: dict[str, Any]) -> None:
            url = event["request"]["url"]
            if event.get("frameId") == main_frame_id and not _on_site(url, site_host, hosts):
                left.append(url)
                method = "Fetch.failRequest"
                params = {"requestId": event["requestId"], "errorReason": "Aborted"}
            else:
                method = "Fetch.continueRequest"
                params = {"requestId": event["requestId"]}
            with suppress(PlaywrightError):
                await session.send(method, params)

        session.on("Fetch.requestPaused", guard_navigation)
        await session.send("Fetch.enable", {"patterns": [{"resourceType": "Document"}]})
        try:
            await page.goto(link, wait_until="domcontentloaded")
        except PlaywrightError:
            if not left:
                raise
        if not left and not _on_site(page.url, site_host, hosts):
            left.append(page.url)  # Where it ended, however it got there.
        if not left:
            # A page opens its window while it loads, or just after.
            with suppress(PlaywrightError):
                await page.wait_for_load_state("load", timeout=_WINDOW_WAIT_S * 1000)
            await asyncio.sleep(0.2)
    finally:
        with suppress(PlaywrightError):
            await page.close()
        for window in windows:  # The list grows while a window opens another one.
            with suppress(PlaywrightError):
                if window.url in {"", "about:blank"}:
                    with suppress(PlaywrightError):
                        await window.wait_for_url(
                            lambda url: url not in {"", "about:blank"},
                            wait_until="commit", timeout=_WINDOW_WAIT_S * 1000)
                if not _on_site(window.url, site_host, hosts):
                    left.append(window.url)
                elif not left:
                    # It may open a window of its own while it loads, or just after.
                    with suppress(PlaywrightError):
                        await window.wait_for_load_state("load", timeout=_WINDOW_WAIT_S * 1000)
                    await asyncio.sleep(0.2)
            with suppress(PlaywrightError):
                await window.close()
    if left:
        raise LinkLeft(urlsplit(left[0]).hostname or "another window")


async def google_session(context: BrowserContext) -> bool:
    """Whether this Chrome holds a Google session cookie that has not run out."""
    now = time.time()
    return any(
        cookie.get("name") == "SID" and cookie.get("value")
        and not 0 <= cookie.get("expires", -1) <= now
        for cookie in await context.cookies("https://mail.google.com"))


def _gmail_url(link: str) -> bool:
    url = _http_url(link)
    return url is not None and url.hostname == "mail.google.com"


def _utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("since and mail timestamps must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True)
class _Message:
    id: str
    received: datetime
    sender_domain: str
    account: int = 0  # position of the Google account in this Chrome
    known: bool = False  # sent by the site or its application system: it may be opened
    found: Verification | None = None  # what the feed itself already shows

    @property
    def url(self) -> str:
        return (f"https://mail.google.com/mail/u/{self.account}/"
                f"?view=pt&search=all&th={self.id}")


def _message_id(entry: ElementTree.Element) -> str | None:
    for link in entry.findall(f"{_ATOM}link"):
        url = _http_url(link.get("href", ""))
        if (
            url is None
            or url.hostname != "mail.google.com"
            or link.get("rel", "alternate") != "alternate"
            or not (url.path == "/mail" or url.path.startswith("/mail/"))
            or url.path.startswith("/mail/feed")
        ):
            continue
        for message_id in parse_qs(url.query).get("message_id", []):
            if re.fullmatch(r"[0-9a-fA-F]{1,32}", message_id):
                return message_id.lower()
    atom_id = entry.findtext(f"{_ATOM}id", "").strip()
    match = re.fullmatch(r"tag:gmail\.google\.com,2004:([0-9]{1,32})", atom_id)
    return format(int(match[1]), "x") if match else None


def _system(domain: str) -> str:
    """The application system of a domain: "myworkdayjobs.com" and "myworkday.com" are one."""
    name = domain.split(".")[0]
    return _SAME_SYSTEM.get(name, name) if domain in ATS_MAIL_DOMAINS else ""


def _in_summary(title: str, summary: str, site_host: str, sender_domain: str,
                hosts: Collection[str] = ()) -> Verification | None:
    """The code or link that the feed shows. Gmail cuts a summary, so its end may be a part."""
    summary = summary.strip()
    if len(summary) >= _WHOLE_SUMMARY and not re.search(r"(?<![.…])[.!?]\s*$", summary):
        summary = _CUT_END.sub("", summary)
    if code := extract_code(f"{title}\n{summary}"):
        return Verification(code=code)
    links = [link.rstrip(".,;:!?)>\"'") for link in re.findall(r"https://\S+(?=\s)", summary)
             if "…" not in link and "..." not in link]
    link = pick_link(links, site_host, sender_domain, hosts=hosts)
    return Verification(link=link) if link else None


def _matching_messages(xml: str, since: datetime, site_host: str, company: str,
                       hosts: Collection[str] = ()) -> list[_Message]:
    # Gmail gives whole seconds. Never a mail from before the sign-up: its code is another one.
    cutoff = _utc(since).replace(microsecond=0) - timedelta(seconds=1)
    feed = ElementTree.fromstring(xml)
    company_pattern = (
        re.compile(rf"(?<!\w){re.escape(company.strip())}(?!\w)", re.I) if company.strip() else None
    )
    matches: list[_Message] = []
    for entry in feed.findall(f"{_ATOM}entry"):
        issued = entry.findtext(f"{_ATOM}issued") or entry.findtext(f"{_ATOM}modified")
        if not issued:
            continue
        try:
            received = _utc(datetime.fromisoformat(issued.strip()))
        except ValueError:
            continue
        if received < cutoff:
            continue
        sender = entry.findtext(f"{_ATOM}author/{_ATOM}email", "")
        sender_domain = (
            _registrable_domain(sender.rsplit("@", 1)[-1].strip()) if "@" in sender else ""
        )
        title = entry.findtext(f"{_ATOM}title", "")
        summary = entry.findtext(f"{_ATOM}summary", "")
        if _application_text(title + " " + summary):
            continue
        name = entry.findtext(f"{_ATOM}author/{_ATOM}name", "")
        # The site itself or the application system that this application uses. Any other
        # sender, another application system included, is a stranger.
        of_site = _of_application(sender_domain, site_host, hosts)
        named = bool(company_pattern
                     and (company_pattern.search(title) or company_pattern.search(name)))
        if not (of_site or named):
            continue
        message_id = _message_id(entry)
        if message_id:
            matches.append(_Message(
                message_id, received, sender_domain,
                known=of_site, found=_in_summary(
                    title, summary, site_host, sender_domain, hosts)))
    return sorted(matches, key=lambda message: message.received, reverse=True)


class _SignedOut(Exception):
    pass


class SignInNeeded(RuntimeError):
    """The mailbox cannot be read before the owner signs in; the text is for them."""

    def __init__(self, email: str, *, other: bool = False, unknown: bool = False):
        whose = email or "your address"
        super().__init__(
            f"Gmail did not show the mailbox of {whose} in the JobPilot Chrome. Look there for "
            "the e-mail and finish signing up in the open tab" if unknown else
            (f"The JobPilot Chrome is signed in to another Google account than {whose}. "
             if other else "The JobPilot Chrome is not signed in to Google. ")
            + f"Run ./jobpilot setup, sign in to Google as {whose} there, then start again"
        )


def _address(email: str) -> str:
    """One spelling per mailbox: Gmail ignores dots and what follows a plus."""
    name, _, domain = email.strip().casefold().rpartition("@")
    if domain in {"gmail.com", "googlemail.com"}:
        name, domain = name.split("+")[0].replace(".", ""), "gmail.com"
    return f"{name}@{domain}"


def _feed_url(account: int, label: str = "") -> str:
    # The first account has no number in the address that Gmail has always used.
    return (FEED_URL.replace("/mail/feed", f"/mail/u/{account}/feed") if account else FEED_URL
            ) + label


def _ahead(response: Response) -> timedelta:
    """How far Google's clock is ahead of this computer's: mail carries Google's time."""
    try:
        return parsedate_to_datetime(response.headers["date"]) - datetime.now(UTC)
    except (KeyError, ValueError, TypeError):
        return timedelta(0)


async def _find_account(page: Page, email: str, signed_out: asyncio.Event) -> int | None:
    """The position of the applicant's mailbox; None when Gmail gives no answer for now."""
    seen: list[str] = []
    for account in range(MAX_ACCOUNTS):
        signed_out.clear()
        try:
            response = await _gmail_goto(
                page, _feed_url(account), signed_out, wait_until="domcontentloaded")
            if response is None or response.status == 429 or response.status >= 500:
                return None  # For now only: it is asked again.
            if response.status != 200:
                break
            title = ElementTree.fromstring(await response.text()).findtext(f"{_ATOM}title", "")
        except _SignedOut:
            if account == 0:
                continue  # Only the first session may have ended.
            break
        except PlaywrightError:
            return None
        except ElementTree.ParseError:
            break
        found = re.search(r"[^\s<>()]+@[\w.-]+\w", title)
        if found is None:
            break  # Gmail does not say whose mailbox this is.
        address = _address(found[0])
        if address == _address(email):
            signed_out.clear()
            return account
        if address in seen:
            break  # Past the last account Gmail shows an earlier one again.
        seen.append(address)
    if signed_out.is_set() and not seen:
        raise _SignedOut
    signed_out.clear()
    if seen:
        raise SignInNeeded(email, other=True)
    return None


async def _gmail_goto(
    page: Page,
    url: str,
    signed_out: asyncio.Event,
    *,
    wait_until: Literal["domcontentloaded", "load"],
) -> Response | None:
    try:
        response = await page.goto(url, wait_until=wait_until)
    except PlaywrightError:
        if signed_out.is_set():
            raise _SignedOut from None
        raise
    current_url = _http_url(page.url)
    if signed_out.is_set() or (current_url and current_url.hostname == "accounts.google.com"):
        raise _SignedOut
    return response if _gmail_url(page.url) else None


async def keep_on_gmail(context: BrowserContext, page: Page, signed_out: asyncio.Event) -> None:
    """Abort every page that this tab asks for outside Gmail, before the request leaves.

    Playwright routes only intercept the first request of an HTTP redirect chain. Chrome's
    Fetch interception also guards every redirected document. A page of Google's sign-in
    sets *signed_out*: it is never loaded, so nothing can be typed or clicked there.
    """
    session = await context.new_cdp_session(page)
    frame_tree = await session.send("Page.getFrameTree")
    main_frame_id = frame_tree["frameTree"]["frame"]["id"]

    async def guard_navigation(event: dict[str, Any]) -> None:
        url = event["request"]["url"]
        if event.get("frameId") == main_frame_id and not _gmail_url(url):
            parsed = _http_url(url)
            if parsed and parsed.hostname == "accounts.google.com":
                signed_out.set()
            method = "Fetch.failRequest"
            params = {"requestId": event["requestId"], "errorReason": "Aborted"}
        else:
            method = "Fetch.continueRequest"
            params = {"requestId": event["requestId"]}
        with suppress(PlaywrightError):
            await session.send(method, params)

    session.on("Fetch.requestPaused", guard_navigation)
    await session.send("Fetch.enable", {"patterns": [{"resourceType": "Document"}]})


async def _read_mail(
    page: Page,
    since: datetime,
    site_host: str,
    company: str,
    candidates: dict[str, _Message],
    signed_out: asyncio.Event,
    account: int,
    hosts: Collection[str] = (),
) -> Verification | None:
    for label in FEED_LABELS:
        try:
            response = await _gmail_goto(
                page, _feed_url(account, label), signed_out, wait_until="domcontentloaded")
            if response is None or response.status != 200:
                continue
            xml = await response.text()
            if not xml.strip():
                continue
            for message in _matching_messages(
                    xml, since + _ahead(response), site_host, company, hosts):
                candidates[message.id] = replace(message, account=account)
        except (ElementTree.ParseError, PlaywrightError):
            continue

    # Gmail removes opened messages from the unread feeds. Retain their IDs for this wait.
    for message in sorted(candidates.values(), key=lambda item: (item.known, item.received),
                          reverse=True):
        if not message.known:
            # A name alone, which any sender can write, opens no mail and gives no code or link.
            continue
        if message.found:
            return message.found  # Nothing is opened, so the mail stays unread.
        try:
            response = await _gmail_goto(page, message.url, signed_out, wait_until="load")
            if response is None or response.status != 200:
                continue
            text = await page.evaluate(
                "() => document.title + '\\n' + (document.body?.innerText || '')"
            )
            anchors = await page.locator("a[href]").evaluate_all(
                "anchors => anchors.map(a => ({href: a.href, text: a.innerText}))"
            )
            if _application_text(text) or any(
                _application_verification_link(anchor["href"]) or _application_text(anchor["text"])
                for anchor in anchors
            ):
                continue
            code = extract_code(text)
            if code:
                return Verification(code=code)
            anchors = [a for a in anchors if not _EXCLUDED_LINK.search(a["text"])]
            link = pick_link(
                [a["href"] for a in anchors], site_host, message.sender_domain,
                [a["href"] for a in anchors if _VERIFY_LINK.search(a["text"])], hosts)
            if link:
                return Verification(link=link)
        except PlaywrightError:
            continue
    return None


async def wait_for_verification(
    context: BrowserContext,
    *,
    since: datetime,
    site_host: str,
    company: str,
    timeout_s: float = 300,
    poll_s: float = 10,
    email: str = "",
    hosts: Collection[str] = (),
) -> Verification | None:
    """Poll unread mail in one owned background page; prefer a code to a safe link.

    *hosts*: the hosts this application opened. With the site they tell which application
    system it uses: only that system's mail is opened and only its links are followed.

    None when no mail came in time. SignInNeeded at once when the mailbox of *email* cannot
    be read: waiting would not help.
    """
    since = _utc(since)
    if timeout_s <= 0:
        return None
    # Without a session Gmail answers with a password box of Chrome, which blocks the tab.
    if not await google_session(context):
        raise SignInNeeded(email)
    hosts = tuple(hosts)  # As they are now: a page opened later says nothing about this mail.
    page: Page | None = None
    page_task: asyncio.Task[Page] | None = None
    candidates: dict[str, _Message] = {}
    signed_out = asyncio.Event()
    account = None if email.strip() else 0

    try:
        async with asyncio.timeout(min(timeout_s, 300)):
            # Page creation can finish in Chrome after the caller is cancelled. Keep its
            # task alive so finally can acquire and close exactly the page we created.
            page_task = asyncio.create_task(new_tab(context))
            owned_page: Page = await asyncio.shield(page_task)
            page = owned_page
            await keep_on_gmail(context, owned_page, signed_out)
            while True:
                if account is None:
                    account = await _find_account(owned_page, email, signed_out)
                # Never a mailbox that is not known to be the applicant's.
                result = None if account is None else await _read_mail(
                    owned_page, since, site_host, company, candidates, signed_out, account,
                    hosts,
                )
                if result is not None:
                    return result
                await asyncio.sleep(max(poll_s, 0.01))
    except _SignedOut:
        raise SignInNeeded(email) from None
    except (TimeoutError, PlaywrightError):
        if account is None:
            raise SignInNeeded(email, unknown=True) from None
        return None
    finally:
        if page is None and page_task is not None:
            with suppress(PlaywrightError):
                page = await asyncio.shield(page_task)
        if page is not None:
            with suppress(PlaywrightError):
                await page.close()
