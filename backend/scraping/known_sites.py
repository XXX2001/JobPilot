"""What JobPilot knows about each job board: how to reach a search there and how to read it.

Data only. A further board is one more row; the code that uses a row is the same for all.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import quote, quote_plus

from backend.scraping.page_maps import CardMap, Numbered, PostingMap
from backend.scraping.site_prompts import GOOGLE_DOMAINS, INDEED_DOMAINS


@dataclass(frozen=True)
class Query:
    """One search, in the owner's words."""

    keyword: str
    place: str = ""
    country: str = "fr"  # a 2-letter code
    max_age_days: int | None = None
    page: int = 1


@dataclass(frozen=True)
class Search:
    """The address of a site's search.

    ``template`` holds ``{names}``. A part in ``[[double brackets]]`` is left out when one of its
    values is missing; a value missing elsewhere means that this search cannot be made there.
    """

    template: str
    step: int = 0  # by how much {offset} grows from one page to the next
    # {code}: what the site calls a place.
    codes: Mapping[str, str] = field(default_factory=dict[str, str])
    hosts: Mapping[str, str] = field(default_factory=dict[str, str])  # {host}, by country
    other_host: str = ""  # {host} of every other country
    age_days: int | None = None  # where the owner set no limit

    def address(self, query: Query) -> str:
        """The address of *query*, or ""."""
        values = self._values(query)
        missing = False

        def part(found: re.Match[str]) -> str:
            names = _NAME.findall(found[1])
            return found[1] if all(name in values for name in names) else ""

        def value(found: re.Match[str]) -> str:
            nonlocal missing
            missing = missing or found[1] not in values
            word = values.get(found[1], "")
            if found[1] not in ("keyword", "place"):
                return word
            in_query = "?" in address[:found.start()]
            return quote_plus(word) if in_query else quote(word, safe="")

        address = _OPTIONAL.sub(part, self.template)
        filled = _NAME.sub(value, address)
        return "" if missing else filled

    def _values(self, query: Query) -> dict[str, str]:
        age = query.max_age_days or self.age_days
        further = query.page > 1
        host = self.hosts.get(query.country, self.other_host.format(country=query.country))
        known: dict[str, str | int | None] = {
            "keyword": query.keyword.strip(),
            "place": query.place.strip(),
            "code": self.codes.get(query.place.strip().lower()),
            "host": host,
            "COUNTRY": query.country.upper(),
            "page": query.page if further else None,
            "offset": (query.page - 1) * self.step if further and self.step else None,
            "days": age,
            "seconds": age and age * 86400,
            "span": age and next((name for days, name in _SPANS if age <= days), "month"),
        }
        return {name: str(value) for name, value in known.items() if value}


_OPTIONAL = re.compile(r"\[\[(.*?)\]\]")
_NAME = re.compile(r"\{(\w+)\}")
_SPANS = ((1, "today"), (3, "3days"), (7, "week"))  # Google's words for the age of a job


@dataclass(frozen=True)
class KnownSite:
    """One board."""

    domain: str  # as ``budget.site_key`` names it
    signed_out: Search
    # In the JobPilot Chrome, with the owner's sign-in. None: the signed-out address.
    signed_in: Search | None = None
    sign_in: str = ""  # its name among the owner's sign-ins (``choices.SITES``)
    page_size: int = 10  # a page with fewer cards is the last one
    cards: CardMap | None = None  # the signed-in results page; None: learnt at the first visit
    posting: PostingMap | None = None  # the signed-in posting page; None: the same


# The first text box that is not the company's text about itself. The class names are generated.
_LINKEDIN_TEXT = (
    "(//*[@data-testid='expandable-text-box']"
    "[not(ancestor::*[starts-with(@componentkey, 'JobDetails_AboutTheCompany')])])[1]"
)
SITES: dict[str, KnownSite] = {
    "linkedin": KnownSite(
        domain="linkedin.com",
        signed_out=Search(
            "https://www.linkedin.com/jobs/search/?keywords={keyword}[[&location={place}]]"
            "[[&f_TPR=r{seconds}&sortBy=DD]][[&start={offset}]]", step=25),
        # Each code was seen live: the page showed jobs of that country only. With the bare word
        # "France" this search answered with jobs in India.
        signed_in=Search(
            "https://www.linkedin.com/jobs/search-results/?keywords={keyword}&geoId={code}"
            "&f_TPR=r{seconds}&sortBy=DD[[&start={offset}]]", step=25, age_days=7,
            codes={"france": "105015875", "greece": "104677530"}),
        sign_in="linkedin",
        page_size=25,
        cards=CardMap(
            card="//div[@role='button' and starts-with(@componentkey,'job-card-component-ref-')]",
            title=".//p/span[@aria-hidden='true']",
            company=".//div[p/span[@aria-hidden='true']]/following-sibling::div[1]/p",
            place=".//div[p/span[@aria-hidden='true']]/following-sibling::p[1]",
            job=Numbered(
                id=r"job-card-component-ref-(\d+)",
                address="https://www.linkedin.com/jobs/view/{}/"),
        ),
        posting=PostingMap(text=_LINKEDIN_TEXT),
    ),
    "indeed": KnownSite(
        domain="indeed.com",
        signed_out=Search(
            "https://{host}/jobs?q={keyword}&l=[[{place}]][[&fromage={days}]][[&start={offset}]]",
            step=10, hosts=INDEED_DOMAINS, other_host="{country}.indeed.com"),
        sign_in="indeed",
    ),
    "google_jobs": KnownSite(  # one page, and no address for a second one
        domain="google.com",
        signed_out=Search(
            "https://{host}/search?q={keyword}+emplois[[+{place}]]&udm=8"
            "[[&chips=date_posted:{span}]]", hosts=GOOGLE_DOMAINS, other_host="www.google.com"),
    ),
    "welcome_to_the_jungle": KnownSite(
        domain="welcometothejungle.com",
        signed_out=Search(
            "https://www.welcometothejungle.com/en/jobs?query={keyword}"
            "&refinementList[offices.country_reference_code][0]={COUNTRY}[[&page={page}]]"),
        sign_in="wttj",
    ),
    "glassdoor": KnownSite(  # France only; no age in the address
        domain="glassdoor.com",
        signed_out=Search(
            "https://www.glassdoor.fr/Emploi/emplois[[_IP{page}]].htm?suggestChosen=false"
            "&clickSource=searchBtn&typedKeyword={keyword}&locT=N&locId=0&jobType=all"),
    ),
}
NAMES = {site.domain: name for name, site in SITES.items()}


def name_of(domain: str) -> str | None:
    """The board at this domain (``budget.site_key``), if it is a known one."""
    return NAMES.get(domain)
