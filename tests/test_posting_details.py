"""Public posting details use logged-out requests and fail closed only on evidence."""

import httpx
import pytest

from backend.scraping.sources import SourceError
from backend.scraping.sources.ats import Detail, fetch_detail, posting_ref

BODY = "Build useful robots with Python and ROS. " * 5
UUID = "12345678-1234-1234-1234-123456789abc"


def response_for(adapter):
    if adapter == "smartrecruiters":
        return {"active": True, "applyUrl": "https://example.test/apply",
                "location": {"fullLocation": "Cloudhaven"},
                "typeOfEmployment": {"label": "Permanent"},
                "experienceLevel": {"label": "Junior"},
                "customField": [{"fieldLabel": "Team", "valueLabel": "Robotics"}],
                "jobAd": {"sections": {"jobDescription": {"text": f"<p>{BODY}</p>"}}}}
    if adapter == "greenhouse":
        return {"absolute_url": "https://example.test/apply",
                "content": f"&lt;p&gt;{BODY}&lt;/p&gt;", "location": {"name": "Cloudhaven"}}
    if adapter == "ashby":
        return {"jobs": [{"id": UUID, "title": "Engineer", "descriptionPlain": BODY,
                          "applyUrl": "https://example.test/apply", "location": "Cloudhaven",
                          "employmentType": "Permanent"}]}
    return {"descriptionPlain": BODY, "applyUrl": "https://example.test/apply",
            "categories": {"location": "Cloudhaven", "commitment": "Permanent"},
            "lists": [{"text": "Requirements", "content": "<p>Python and ROS</p>"}],
            "additionalPlain": "Join our team.", "salaryDescriptionPlain": "Salary disclosed."}


async def test_inactive_smartrecruiters_answer_200_is_closed():
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"active": False})
    )) as client:
        result = await fetch_detail(client, {"adapter": "smartrecruiters", "slug": "luma"}, "12")
    assert result.is_open is False


@pytest.mark.parametrize("adapter", ["smartrecruiters", "greenhouse", "ashby", "lever"])
async def test_adapter_open_closed_and_no_cookie(adapter):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=response_for(adapter))

    cfg = {"adapter": adapter, "slug": "luma/robotics", "region": "eu"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                cookies={"session": "fake"},
                                headers={"Authorization": "Bearer fake"}) as client:
        result = await fetch_detail(client, cfg, UUID)
    assert result.is_open is True
    assert "Build useful robots" in result.text and "Location: Cloudhaven" in result.text
    assert result.apply_url == "https://example.test/apply"
    assert "cookie" not in requests[0].headers and "authorization" not in requests[0].headers
    assert "luma%2Frobotics" in str(requests[0].url)
    if adapter == "lever":
        assert requests[0].url.host == "api.eu.lever.co"
        assert "Requirements" in result.text and "Salary disclosed." in result.text
    if adapter == "smartrecruiters":
        assert "Level: Junior" in result.text and "Team: Robotics" in result.text
    for status in (404, 410):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r, status=status: httpx.Response(status, json={})
        )) as client:
            if adapter == "ashby":  # only the board was asked for, so the board is missing
                with pytest.raises(SourceError, match="board not found"):
                    await fetch_detail(client, cfg, UUID)
            else:
                assert await fetch_detail(client, cfg, UUID) == Detail(False, "", None)


@pytest.mark.parametrize("adapter", ["smartrecruiters", "greenhouse", "ashby", "lever"])
async def test_html_404_is_not_closed(adapter):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(404, text="<html>Unavailable</html>",
                                headers={"content-type": "text/html"})
    )) as client:
        with pytest.raises(SourceError) as error:
            await fetch_detail(client, {"adapter": adapter, "slug": "luma"}, UUID)
    assert error.value.kind == "transient"


@pytest.mark.parametrize("body", [[], {}, {"jobs": {}}, {"jobs": [None]},
                                  {"jobs": [{"title": "Broken"}]}])
async def test_malformed_ashby_board_is_not_closed(body):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=body)
    )) as client:
        with pytest.raises(SourceError):
            await fetch_detail(client, {"adapter": "ashby", "slug": "luma"}, UUID)


async def test_ashby_absent_is_closed():
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"jobs": []})
    )) as client:
        assert await fetch_detail(client, {"adapter": "ashby", "slug": "luma"}, UUID) == (
            Detail(False, "", None)
        )


@pytest.mark.parametrize("url,adapter,external_id,region", [
    ("https://jobs.smartrecruiters.com/luma/123-engineer", "smartrecruiters", "123", None),
    ("https://boards.greenhouse.io/luma/jobs/123", "greenhouse", "123", None),
    ("https://job-boards.greenhouse.io/luma/jobs/123", "greenhouse", "123", None),
    (f"https://jobs.ashbyhq.com/luma/{UUID}/application", "ashby", UUID, None),
    (f"https://jobs.lever.co/luma/{UUID}/apply", "lever", UUID, "global"),
    (f"https://jobs.eu.lever.co/luma/{UUID}", "lever", UUID, "eu"),
])
def test_posting_ref(url, adapter, external_id, region):
    cfg, ident = posting_ref(url)
    assert cfg["adapter"] == adapter and cfg["slug"] == "luma" and ident == external_id
    assert cfg.get("region") == region


@pytest.mark.parametrize("url", [None, "", "http://jobs.smartrecruiters.com/luma/123",
    "https://jobs.smartrecruiters.com.example.test/luma/123",
    "https://jobs.smartrecruiters.com@evil.example.test/luma/123",
    "https://user:pass@jobs.smartrecruiters.com/luma/123",
    "https://jobs.smartrecruiters.com:443/luma/123",
    "https://jobs.smartrecruiters.com/luma/not-digits",
    "https://boards.greenhouse.io/luma/123", "https://jobs.lever.co/luma/not-a-uuid",
])
def test_posting_ref_rejects_lookalikes(url):
    assert posting_ref(url) is None


async def test_short_body_cannot_be_padded_by_facts():
    body = response_for("smartrecruiters")
    body["jobAd"]["sections"]["jobDescription"]["text"] = "Short"
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=body)
    )) as client:
        result = await fetch_detail(client, {"adapter": "smartrecruiters", "slug": "luma"}, "12")
    assert result.text == ""


async def test_another_odd_ashby_entry_does_not_hide_this_posting():
    body = {"jobs": [{"id": "different-id", "location": ["odd"]}, *response_for("ashby")["jobs"]]}
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=body)
    )) as client:
        detail = await fetch_detail(client, {"adapter": "ashby", "slug": "luma"}, UUID)
    assert detail.is_open is True and "Build useful robots" in detail.text


@pytest.mark.parametrize("adapter,empty", [
    ("smartrecruiters", ("experienceLevel", "typeOfEmployment", "customField", "location")),
    ("greenhouse", ("location",)), ("lever", ("categories", "additionalPlain")),
])
async def test_null_optional_fields_do_not_lose_the_posting(adapter, empty):
    body = response_for(adapter) | dict.fromkeys(empty)
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=body)
    )) as client:
        detail = await fetch_detail(client, {"adapter": adapter, "slug": "luma"}, UUID)
    assert detail.is_open is True and "Build useful robots" in detail.text


@pytest.mark.parametrize("adapter,body", [
    ("smartrecruiters", {"active": "false"}),
    ("smartrecruiters", {"active": True, "jobAd": []}),
    ("greenhouse", {"content": []}),
    ("lever", {"descriptionPlain": BODY, "lists": ["odd"]}),
    ("lever", []),
])
async def test_unexpected_posting_shape_is_transient(adapter, body):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=body)
    )) as client:
        with pytest.raises(SourceError) as error:
            await fetch_detail(client, {"adapter": adapter, "slug": "luma"}, UUID)
    assert error.value.kind == "transient"


async def test_smartrecruiters_missing_active_means_unknown():
    body = response_for("smartrecruiters")
    del body["active"]
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=body)
    )) as client:
        detail = await fetch_detail(client, {"adapter": "smartrecruiters", "slug": "luma"}, "12")
    assert detail.is_open is None and "Build useful robots" in detail.text
