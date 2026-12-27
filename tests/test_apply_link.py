import pytest

from backend.scraping import deduplicator


@pytest.mark.parametrize("host", [
    "linkedin.com", "www.linkedin.com", "fr.indeed.com", "glassdoor.co.uk",
    "www.glassdoor.com.au", "adzuna.co.za", "www.adzuna.com.br", "google.com",
    "www.google.com",
])
def test_aggregator_hosts(host):
    assert deduplicator.is_aggregator(f"https://{host}/job")


@pytest.mark.parametrize("url", [
    "https://notlinkedin.com/job", "https://linkedin.com.evil.test/job",
    "https://careers.google.com/job", "https://glassdoor.evil.test/job",
    "https://adzuna.evil.test/job", "https://[", "not a url", "",
])
def test_other_and_malformed_hosts(url):
    assert not deduplicator.is_aggregator(url)


@pytest.mark.parametrize("host", [
    "greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
    "myworkdayjobs.com", "myworkdaysite.com", "workable.com", "recruitee.com",
    "teamtailor.com", "personio.com", "personio.de", "icims.com", "taleo.net",
    "bamboohr.com", "jobvite.com", "breezy.hr", "successfactors.com", "successfactors.eu",
])
def test_ats_link_improves_aggregator(host):
    assert deduplicator.better_link("https://linkedin.com/job", f"https://jobs.{host}/1")


@pytest.mark.parametrize("current,new,source,expected", [
    (None, "https://a/1", "", True), ("https://a/1", None, "", False),
    ("https://a/1", "https://a/2", "greenhouse", False),
    ("https://linkedin.com/1", "https://employer.test/1", "greenhouse", True),
    ("https://linkedin.com/1", "https://employer.test/1", "ashby", True),
    ("https://linkedin.com/1", "https://employer.test/1", "smartrecruiters", True),
    ("https://linkedin.com/1", "https://unknown.test/1", "linkedin", False),
    ("https://indeed.com/1", "https://unknown.test/1", "indeed", False),
    ("https://linkedin.com/1", "https://indeed.com/1", "greenhouse", False),
    ("https://linkedin.com/1", "https://notlever.co/1", "", False),
    ("https://linkedin.com/1", "https://lever.co.evil.test/1", "", False),
    ("https://linkedin.com/1", "https://[", "greenhouse", False),
])
def test_better_link(current, new, source, expected):
    assert deduplicator.better_link(current, new, source) is expected
