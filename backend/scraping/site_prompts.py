"""What the app knows about each job site: addresses, countries and prompts. Data only."""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

INDEED_DOMAINS: dict[str, str] = {
    "fr": "fr.indeed.com", "gb": "uk.indeed.com", "de": "de.indeed.com",
    "es": "es.indeed.com", "it": "it.indeed.com", "nl": "indeed.nl",
    "be": "be.indeed.com", "ca": "ca.indeed.com", "au": "au.indeed.com",
    "us": "www.indeed.com", "in": "in.indeed.com", "br": "br.indeed.com",
    "sg": "sg.indeed.com",
}

GOOGLE_DOMAINS: dict[str, str] = {
    "fr": "www.google.fr", "gb": "www.google.co.uk", "de": "www.google.de",
    "es": "www.google.es", "it": "www.google.it", "nl": "www.google.nl",
    "be": "www.google.be", "ca": "www.google.ca", "au": "www.google.com.au",
    "us": "www.google.com", "in": "www.google.co.in", "br": "www.google.com.br",
    "sg": "www.google.com.sg",
}




# Common location names → 2-letter country codes
LOCATION_TO_COUNTRY: dict[str, str] = {
    "france": "fr", "paris": "fr", "lyon": "fr", "marseille": "fr",
    "toulouse": "fr", "bordeaux": "fr", "strasbourg": "fr", "nantes": "fr",
    "united kingdom": "gb", "uk": "gb", "london": "gb", "manchester": "gb",
    "germany": "de", "berlin": "de", "munich": "de", "frankfurt": "de",
    "deutschland": "de", "hamburg": "de",
    "united states": "us", "usa": "us", "new york": "us",
    "netherlands": "nl", "amsterdam": "nl",
    "spain": "es", "madrid": "es", "barcelona": "es",
    "italy": "it", "milan": "it", "rome": "it",
    "belgium": "be", "brussels": "be", "bruxelles": "be",
    "switzerland": "ch", "zurich": "ch", "geneva": "ch", "gen\u00e8ve": "ch",
    "canada": "ca", "toronto": "ca", "montreal": "ca",
    "australia": "au", "sydney": "au", "melbourne": "au",
    "austria": "at", "vienna": "at", "wien": "at",
    "poland": "pl", "warsaw": "pl",
    "india": "in", "singapore": "sg", "brazil": "br",
}


def country_of(place: str) -> str:
    """The 2-letter code of a place or a code that the owner wrote, or "" when it is unknown."""
    key = place.strip().lower()
    return LOCATION_TO_COUNTRY.get(key) or (key if key in LOCATION_TO_COUNTRY.values() else "")


class SiteConfig(TypedDict):
    """One site of the settings screen. ``account_flow.py`` of the applier reads it too."""

    name: str
    display_name: str
    type: Literal["browser", "lab_url"]
    requires_login: bool
    country_codes: list[str]  # the first one is used when the owner names no country
    base_url: str
    login_url: NotRequired[str]


SITE_CONFIGS: dict[str, SiteConfig] = {
    "linkedin": {
        "name": "linkedin",
        "display_name": "LinkedIn",
        "type": "browser",
        "requires_login": True,
        "country_codes": ["gb", "us", "de", "fr", "nl", "ca", "au"],
        "base_url": "https://www.linkedin.com/jobs/",
        "login_url": "https://www.linkedin.com/login",
    },
    "indeed": {
        "name": "indeed",
        "display_name": "Indeed",
        "type": "browser",
        "requires_login": False,
        "country_codes": ["gb", "us", "ca", "au", "de", "fr"],
        "base_url": "https://www.indeed.com/jobs",
    },
    "google_jobs": {
        "name": "google_jobs",
        "display_name": "Google Jobs",
        "type": "browser",
        "requires_login": False,
        "country_codes": ["gb", "us", "de", "fr", "nl"],
        "base_url": "https://www.google.com/search",
    },
    "welcome_to_the_jungle": {
        "name": "welcome_to_the_jungle",
        "display_name": "Welcome to the Jungle",
        "type": "browser",
        "requires_login": False,
        "country_codes": ["fr", "gb", "de", "nl"],
        "base_url": "https://www.welcometothejungle.com/en/jobs",
    },
    "glassdoor": {
        "name": "glassdoor",
        "display_name": "Glassdoor",
        "type": "browser",
        "requires_login": False,
        "country_codes": ["fr"],
        "base_url": "https://www.glassdoor.fr/index.htm",
    },
    "lab_website": {
        "name": "lab_website",
        "display_name": "Custom Website",
        "type": "lab_url",
        "requires_login": False,
        "country_codes": [],
        "base_url": "",
    },
}


def display_name(site: str | None) -> str:
    config = SITE_CONFIGS.get(site or "")
    return config["display_name"] if config else site or "The site"


# The instruction for the browser agent on one of the owner's own sites. An own prompt of a
# source can use the same fields.
CUSTOM_SITE_PROMPT = """You are on a careers or job listings page: {url}
Find any job or position openings listed on this page.
These may be labeled as: positions, openings, careers, jobs, vacancies,
internships, apprenticeships, PhD, postdoc, or any other job-related listing.
For each position found (up to {max_jobs}), extract whatever is available:
- title: The position title
- company: The company or organisation name (infer from page if not explicit)
- location: Location if shown (null if not)
- salary: Salary if shown (null if not)
- posted_date: When posted if shown (null if not)
- description: Full job description text (as much as available)
- apply_url: The link to apply or more details (use current URL if no direct link)
Return the results as a JSON array. Return empty array [] if no positions found."""

# Where the results are on a page, tried in order. Only for a page that no reader in code
# (boards.py) recognised.
CONTENT_SELECTORS: dict[str, tuple[str, ...]] = {
    "linkedin": (".jobs-search__results-list", ".two-pane-serp-page__results-list", "main"),
    "indeed": ("#mosaic-jobResults", ".jobsearch-ResultsList"),
    "google_jobs": ("#search", "#rso", ".MjjYud"),
    "welcome_to_the_jungle": ("[data-testid='search-results-list-item-wrapper']",),
    "glassdoor": (
        "[data-test='jobListing']", ".react-job-listing", ".JobsList_jobListItem",
        ".JobsList_wrapper",
    ),
}

# What the writing model is asked about such a page, with one hint for the links of a site.
EXTRACTION_PROMPT = """You are a job listing extractor. Extract all job listings from the \
page content below. Only real postings, no category links and no navigation.
{hint}
Return a JSON array. Each job object must have:
- title: job title
- company: company name
- location: location string
- salary: salary text or null
- posted_date: posting date or null
- description: full job description text (as much as available on the page), or null if not shown
- apply_url: direct URL to the job posting

Return ONLY the JSON array, no prose, no markdown fences.

Page content:
{page}
"""
LINK_HINTS: dict[str, str] = {
    "linkedin": (
        "The job ID is in links like /jobs/view/1234567890/ or in data-job-id. apply_url is "
        "https://www.linkedin.com/jobs/view/JOBID/."
    ),
    "glassdoor": (
        "Job links look like /Emploi/company-title-location-JV_IC....htm or "
        "/partner/jobListing.htm?pos=... . Put https://www.glassdoor.fr before a relative link."
    ),
    "google_jobs": "Never use a link that starts with # as apply_url.",
}
