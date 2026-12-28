"""Site gates use the host a browser opens and never guess a trusted host."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.applier import RESULT_FAILED, assisted_apply, auto_apply
from backend.config import settings


@pytest.mark.parametrize("module,cls", [
    (auto_apply, auto_apply.AutoApplyStrategy),
    (assisted_apply, assisted_apply.AssistedApplyStrategy),
])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/jobs/1",
    "https://fr.indeed.com/job/1",
    "https://indeed.nl/job/1",
    "https://indeed.co.uk/job/1",
    "https://WWW.LINKEDIN.COM/jobs/1",
    "https://linkedin.com./jobs/1",
    "https://linkedin.com.example/jobs/1",
    r"https://www.linkedin.com\@jobs.example.com/",
    "https://welcometothejungle.com/jobs/1",
])
async def test_linkedin_and_indeed_open_no_browser(monkeypatch, module, cls, enabled, url):
    from backend.applier.harness import form_config, runner

    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ())
    monkeypatch.setattr(settings, "DECISION_MODEL_URL", "https://model.example.com" if enabled else "")
    monkeypatch.setattr(settings, "APPLY_TIER1_ENABLED", True)
    monkeypatch.setattr(form_config, "form_driver_enabled", AsyncMock(return_value=enabled))
    harness, browser, agent, opened = AsyncMock(), Mock(), Mock(), Mock()
    monkeypatch.setattr(runner, "harness_apply", harness)
    monkeypatch.setattr(module, "build_browser", browser)
    monkeypatch.setattr(module, "Agent", agent)
    monkeypatch.setattr("webbrowser.open", opened)
    monkeypatch.setattr("backend.llm.factory.make_llm_client", Mock(return_value=AsyncMock()))
    strategy = cls()
    strategy._form_filler = SimpleNamespace(fill_only=AsyncMock(), fill_and_submit=AsyncMock())
    tier2 = AsyncMock()
    if module is auto_apply:
        monkeypatch.setattr(strategy, "_browser_use_apply", tier2)
    else:
        monkeypatch.setattr(module, "_BROWSER_USE_AVAILABLE", False)

    result = await strategy.apply(apply_url=url, job_id=1)

    assert result.status == RESULT_FAILED
    assert "Paste the employer's application link" in result.message
    for call in (harness, browser, agent, opened, tier2,
                 strategy._form_filler.fill_only, strategy._form_filler.fill_and_submit):
        call.assert_not_called()


@pytest.mark.parametrize("enabled", [(), ("linkedin",), ("indeed",), ("wttj",)])
def test_signed_in_site_switches(monkeypatch, enabled):
    from backend.applier.site_policy import may_automate
    from backend.scraping.site_prompts import INDEED_DOMAINS

    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", enabled)
    for host in ("linkedin.com", "www.linkedin.com", "lnkd.in", "go.lnkd.in"):
        assert may_automate("https://" + host) is ("linkedin" in enabled)
    for host in {"indeed.com", "fr.indeed.com", *INDEED_DOMAINS.values()}:
        assert may_automate("https://" + host) is ("indeed" in enabled)
        assert may_automate("https://jobs." + host) is ("indeed" in enabled)
    for host in ("welcometothejungle.com", "www.welcometothejungle.com", "wttj.co"):
        assert may_automate("https://" + host) is ("wttj" in enabled)
    for host in ("linkedin.com.example", "indeed.com.example", "welcometothejungle.com.example",
                 "welcometothejungle.example", "wttj.com", "indeed.co.uk"):
        assert not may_automate("https://" + host)


@pytest.mark.parametrize("host,expected", [
    ("greenhouse.io.example", "other"), ("notgreenhouse.io", "other"),
    ("boards.greenhouse.io", "known_system"),
    ("indeed.wd3.myworkdayjobs.com", "known_system"),
    ("notlinkedin.com", "other"), ("indeedjobs.example", "other"),
    ("linkedin.com.example", "linkedin"), ("indeed.co.uk", "indeed"),
    ("lnkd.in", "linkedin"), ("jobs.wttj.example", "wttj"),
])
def test_known_system_suffix_is_not_fooled(host, expected):
    from backend.applier.site_policy import may_automate, site_of

    assert site_of("https://" + host) == expected
    assert may_automate("https://" + host) is (expected in {"other", "known_system"})


@pytest.mark.parametrize("url,expected", [
    ("HTTPS://WWW.LINKEDIN.COM./jobs", "www.linkedin.com"),
    (r"https://www.linkedin.com\@jobs.example.com/", "www.linkedin.com"),
    ("https://jobs.example.com@evil.example/", "evil.example"),
    ("https://%6cinkedin.com/", "linkedin.com"),
    ("https://ｌｉｎｋｅｄｉｎ．ｃｏｍ/", "linkedin.com"),
    ("https://café.example/", "xn--caf-dma.example"),
    ("https://jobs_team.example/", "jobs_team.example"),
    ("https://example.com:443/", "example.com"),
    ("https://jobs.example.com/apply?title=Test Engineer", "jobs.example.com"),
    ("https://link\tedin.com/", "linkedin.com"),
    ("https://link\u200bedin.com/", "linkedin.com"),
])
def test_browser_host(url, expected):
    from backend.applier.site_policy import _host

    assert _host(url) == expected


@pytest.mark.parametrize("url", [
    None, 42, [], {}, "", "about:blank", "file:///example.com", "https:///jobs",
    "https://[", "https://example.com:bad", "https://example.com:99999",
    "https://exam ple.com", "https://exam\u00a0ple.com", "https://exam\x00ple.com",
    "https://%zz.example", "https://%25.example", "https://%2f.example",
    "https://%40.example", "https://%00.example", "https://%EF%BC%85.example",
    "https://\ud800.example", "https://[::1]/",
])
def test_malformed_urls_never_raise(url):
    from backend.applier.site_policy import _host, may_automate, may_type_here, owner_message, site_of

    assert _host(url) == ""
    assert site_of(url) == "other"
    assert may_automate(url) is False
    assert may_type_here(url, apply_url=url, reached={""}) is False
    assert "Paste the employer's application link" in owner_message(url)


@pytest.mark.parametrize("frame,apply,reached,expected", [
    ("http://jobs.example.com", "https://jobs.example.com", set(), False),
    ("https://other.example", "https://jobs.example.com", set(), False),
    ("https://other.example", "https://jobs.example.com", {"other.example"}, True),
    ("https://www.jobs.example.com", "https://jobs.example.com", set(), True),
    ("https://jobs.example.com", "https://www.jobs.example.com", set(), True),
    ("https://sub.jobs.example.com", "https://jobs.example.com", set(), False),
    ("https://boards.greenhouse.io", "https://jobs.example.com", set(), True),
    ("https://greenhouse.io.example", "https://jobs.example.com", set(), False),
    ("", "", {""}, False), ("about:blank", "about:blank", set(), False),
    ("about:srcdoc", "https://jobs.example.com", set(), False),
    ("https://linkedin.com", "https://linkedin.com", {"linkedin.com"}, False),
    ("https://indeed.nl", "https://jobs.example.com", {"indeed.nl"}, False),
    ("https://wttj.com", "https://jobs.example.com", {"wttj.com"}, False),
    ("https://jobs.example.com@evil.example/", "https://jobs.example.com", set(), False),
    ("https://evil.example@jobs.example.com/", "https://jobs.example.com", set(), True),
    ("https://other.example", "", {"WWW.OTHER.EXAMPLE."}, True),
    ("https://other.example", "", {"%6fther.example"}, True),
    ("https://other.example", "", {"ｏｔｈｅｒ.example"}, True),
    ("https://other.example", "", {"x@other.example", "other.example/path", "other.example:443", ""}, False),
])
def test_may_type_here(monkeypatch, frame, apply, reached, expected):
    from backend.applier.site_policy import may_type_here

    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", ())
    assert may_type_here(frame, apply_url=apply, reached=reached) is expected


@pytest.mark.parametrize("host,name", [
    ("linkedin.com", "LinkedIn"), ("indeed.nl", "Indeed"),
    ("welcometothejungle.com", "Welcome to the Jungle"),
])
def test_owner_message(host, name):
    from backend.applier.site_policy import owner_message

    message = owner_message("https://" + host)
    assert name in message
    assert "JobPilot does not open" in message
    assert "Paste the employer's application link" in message


@pytest.mark.parametrize("frame,apply,enabled,expected", [
    ("https://smartapply.indeed.com/form", "https://fr.indeed.com/viewjob", ("indeed",), True),
    ("https://smartapply.indeed.com/form", "https://fr.indeed.com/viewjob", (), False),
    ("http://smartapply.indeed.com/form", "https://fr.indeed.com/viewjob", ("indeed",), False),
    ("https://smartapply.indeed.com.example/", "https://fr.indeed.com/", ("indeed",), False),
    # An employer's page never leads the form into another site by itself.
    ("https://smartapply.indeed.com/form", "https://jobs.example.com", ("indeed",), False),
    ("https://www.linkedin.com/jobs", "https://fr.indeed.com/", ("indeed", "linkedin"), False),
    ("https://jobs.example.com", "https://fr.indeed.com/", ("indeed",), False),
    ("https://app.welcometothejungle.com", "https://www.welcometothejungle.com", ("wttj",), True),
])
def test_an_enabled_site_may_use_its_other_hosts(monkeypatch, frame, apply, enabled, expected):
    from backend.applier.site_policy import may_type_here

    monkeypatch.setitem(settings.__dict__, "SIGNED_IN_SITES", enabled)
    assert may_type_here(frame, apply_url=apply, reached=set()) is expected
