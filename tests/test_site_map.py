"""Site maps: invented pages only, no real site's markup."""

import json
import time

import pytest
from pydantic import TypeAdapter, ValidationError

from backend.config import settings
from backend.scraping import site_map as sm
from backend.scraping.page_maps import CardMap, Linked, Numbered, PostingMap

URL = "https://example.com/jobs?q=engineer"
JOB_TEXT = "You build robot arms and test them on real lines. " * 6


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "jobpilot_data_dir", str(tmp_path))


def _page(count=4, tag="article", hidden=False, duplicate=False):
    cards = []
    if hidden:
        cards.append(
            '<article aria-hidden="true" data-ref="job-99990000">'
            "<h2>Hidden Job</h2>"
            '<span data-kind="company">Hidden Co</span>'
            '<span data-kind="place">Nowhere</span></article>'
        )
    for i in range(1, count + 1):
        job_id = 10010001 if duplicate and i == 2 else 10010000 + i
        cards.append(
            f'<{tag} data-ref="job-{job_id}"><a href="/en/job/engineer-{i}?visit={i}7">'
            f"<h2>Engineer {i}</h2></a>"
            f'<span data-kind="company">Company {i}</span>'
            f'<span data-kind="place">Paris</span><time>2026-12-2{i % 9}</time>'
            f"</{tag}>"
        )
    return "<html><body><div>" + "".join(cards) + "</div></body></html>"


def said(tag="article", **changes) -> dict[str, str]:
    """A model's answer about that page."""
    return {
        "kind": "list", "card": f"//{tag}", "title": ".//h2",
        "company": ".//span[@data-kind='company']", "place": ".//span[@data-kind='place']",
        "posted": ".//time", "link": "", "id": r"job-(\d+)",
        "address": "https://example.com/jobs/{}", "text": "",
    } | changes


def model(*answers):
    """Answers the questions one by one. ``asked`` keeps the prompts."""
    asked: list[str] = []
    left = iter(answers)

    async def ask(prompt, schema):
        asked.append(prompt)
        answer = next(left)
        assert set(schema["required"]) <= {"kind", *said()}
        return answer
    ask.asked = asked
    return ask


async def test_a_page_is_learnt_once_and_then_read_without_a_model():
    ask = model(said())
    assert (await sm.read_cards(_page(), URL, "example")) == ([], "")
    jobs = await sm.learn_cards(_page(), URL, "example", ask=ask)
    assert len(ask.asked) == 1 and "<page>" in ask.asked[0]
    again, why = (await sm.read_cards(_page(hidden=True, duplicate=True), URL, "example"))
    assert why == "" and len(jobs) == 4
    assert [job.external_id for job in again] == [
        "example-10010001", "example-10010003", "example-10010004"]
    first = again[0]
    assert (first.title, first.company, first.location) == ("Engineer 1", "Company 1", "Paris")
    assert first.url == first.apply_url == "https://example.com/jobs/10010001"
    assert first.posted_at.day == 21


async def test_the_link_of_a_card_is_its_identity_without_the_visit():
    ask = model(said(link=".//a/@href", id="", address=""))
    jobs = await sm.learn_cards(_page(), URL, "example", ask=ask)
    assert jobs[0].url == "https://example.com/en/job/engineer-1?visit=17"
    other = _page().replace("?visit=17", "?visit=99")
    assert (await sm.read_cards(other, URL, "example"))[0][0].external_id == jobs[0].external_id


async def test_links_that_differ_only_in_their_query_are_refused_and_the_model_is_told():
    page = _page()
    for i in range(1, 5):
        page = page.replace(f"/en/job/engineer-{i}?visit={i}7", f"/open?job=1001000{i}")
    ask = model(said(link=".//a/@href", id="", address=""), said())
    assert len(await sm.learn_cards(page, URL, "example", ask=ask)) == 4
    assert "do not tell the jobs apart" in ask.asked[1]


async def test_cards_without_a_job_are_left_out_and_a_map_that_misses_cards_is_refused():
    page = _page(10).replace('href="/en/job/engineer-3?visit=37"', "").replace(
        "/en/job/engineer-5?", "https://partner.example/ad/5?")
    linked = said(link=".//a/@href", id="", address="")
    jobs = await sm.learn_cards(page, URL, "example", ask=model(linked))
    assert [job.title[-1] for job in jobs] == list("12467890")  # no advertisement, no bare link
    bare = page.replace("job-100", "job-")  # links in words, and no long number on the page
    one = sm.CardMap.model_validate({
        "card": "(//article)[1]", "title": ".//h2", "company": ".//span",
        "job": {"kind": "link", "link": ".//a/@href"}})
    assert sm.fault(bare, one, "example", URL) == "Only 1 job cards were read."


async def test_no_result_beside_a_list_asks_the_model_once_and_then_waits():
    ask = model({"kind": "empty"})
    for _ in range(3):
        assert isinstance(
            await sm.learn_cards(_page(), URL, "example", ask=ask), sm.Nothing)
    assert len(ask.asked) == 1


def test_the_model_does_not_get_what_stands_around_the_list_of_a_signed_in_page():
    page = _page(6).replace("<body>", "<body><header>Alex Example</header>").replace(
        "</body>", "<div><aside>Message from Kim</aside><p>Kim: see you</p></div></body>")
    small = sm.reduced(page, signed_in=True)
    assert "Engineer 6" in small and "Alex" not in small and "Kim" not in small
    assert "Alex" in sm.reduced(page)


@pytest.mark.parametrize("part, value", [
    ("card", "x" * 301), ("card", "//["),
    ("title", "//h2"), ("title", ".//*[document('x')]"), ("title", ".//div[ancestor::*//span]"),
    ("company", ".//span[id('x')]"),
    ("link", "//a/@href"), ("link", "https://elsewhere.example/"),
    ("id", r"job-(\d+)-(\d+)"), ("id", r"job-\d+"), ("id", r"(job-\d+)+"), ("id", "job-("),
    ("id", "x" * 121),
    # Each of these could search for a very long time.
    ("id", r"(\d{5})(?:a|a)*b"), ("id", r"(?:\w{1,}){1,}!(\d+)"), ("id", r"(.+)x"),
    ("id", r"job-(\d+|a)"),
    ("address", "http://example.com/jobs/{}"), ("address", "https://example.com/jobs/"),
    ("address", "https://example.com/jobs/{}/{}"), ("address", "https://{}.example.com/jobs/1"),
])
def test_maps_that_must_be_refused(part, value):
    parts = {"id": r"job-(\d+)", "address": "https://example.com/jobs/{}"}
    job = {"kind": "link", "link": value} if part == "link" else {"kind": "number"} | parts
    data = {"card": "//article", "title": ".//h2", "job": job}
    TypeAdapter(CardMap).validate_python(
        data | {"job": {"kind": "number"} | parts})  # the rest of it is right
    target = job if part in job else data
    target[part] = value
    with pytest.raises(ValidationError):
        CardMap.model_validate(data)


@pytest.mark.parametrize("card", [
    "//*[count(//*[count(//*) > 1]) > 1]", "//*[.//*[.//a]]", "//*[a | //b]", "//*[a and //b]",
    "//*[.//*//*]", "//*//*//*//*//*//*", "//*[following::a]", "//*[ul[li[count(.//a) > 1]]]",
])
def test_a_map_that_could_read_for_minutes_is_refused(card):
    with pytest.raises(ValidationError):
        PostingMap(text=card)
    PostingMap(text="(//main//div[contains(concat(' ', @class, ' '), ' a ')][.//h3])[1]/p[a or b]")


async def test_a_page_that_takes_too_long_holds_up_nothing(monkeypatch):
    await sm.learn_cards(_page(), URL, "example", ask=model(said("article")))
    monkeypatch.setattr(sm, "READ_TIME_S", 0.1)
    monkeypatch.setattr(sm, "_read", lambda *_: time.sleep(1))
    began = time.monotonic()
    jobs, why = await sm.read_cards(_page(), URL, "example")
    assert jobs == [] and "too long" in why and time.monotonic() - began < 0.9


async def test_changed_page_is_learnt_anew_and_the_old_map_stays_beside_it(tmp_path):
    await sm.learn_cards(_page(), URL, "example", ask=model(said("article")))
    why = (await sm.read_cards(_page(tag="section"), URL, "example"))[1]
    assert why == "No job card was read."
    ask = model(said("section"))
    assert len(await sm.learn_cards(_page(tag="section"), URL, "example", why, ask)) == 4
    assert why in ask.asked[0]
    stored = json.loads((tmp_path / "site_maps.json").read_text())["example.com"]
    assert (stored["map"]["card"], stored["previous"]["card"]) == ("//section", "//article")
    # A site can show the two layouts in turn.
    for tag in ("article", "section"):
        assert (await sm.read_cards(_page(tag=tag), URL, "example"))[1] == ""


async def test_an_answer_that_does_not_read_the_page_saves_nothing_and_pauses(tmp_path):
    ask = model(said("section"), said("section"))
    answer = await sm.learn_cards(_page(), URL, "example", ask=ask)
    assert answer == sm.Nothing("No job card was read.")
    # The next search of this site today does not ask the model again.
    assert isinstance(await sm.learn_cards(_page(), URL, "example", ask=ask), sm.Nothing)
    assert len(ask.asked) == 2 and not (tmp_path / "site_maps.json").exists()


@pytest.mark.parametrize("kind, page, answer", [
    ("wall", "<p>Tu cuenta tiene una restricción temporal</p>", sm.Wall()),
    ("wall", f"<p>Please verify you are not a robot</p><p>{'Our terms. ' * 99}</p>", sm.Wall()),
    # One wrong word of the model does not stop a site for a day.
    ("wall", _page(), sm.Nothing("The page shows no sign of a notice or a check.")),
    ("wall", f"<p>{'About our robots. ' * 99}</p>",
     sm.Nothing("The page shows no sign of a notice or a check.")),
    ("empty", "<p>Keine Treffer</p>", []),
    # The word alone is no proof on a page that repeats something.
    ("empty", _page(), sm.Nothing("The page lists something.")),
    ("nothing", "<p>About us</p>", sm.Nothing("It is no page of that kind.")),
])
async def test_what_the_page_says_besides_a_list_is_never_saved(kind, page, answer, tmp_path):
    ask = model(said(kind=kind), said(kind=kind))
    assert await sm.learn_cards(page, URL, "example", ask=ask) == answer
    assert not (tmp_path / "site_maps.json").exists()


async def test_a_page_with_one_job_is_learnt_when_it_lists_nothing_else():
    page = _page(count=1)
    assert len(await sm.learn_cards(page, URL, "example", ask=model(said()))) == 1
    narrow = said(card="//article[1]")
    assert isinstance(
        await sm.learn_cards(_page(), URL, "example", ask=model(narrow, narrow)), sm.Nothing)


def test_the_page_for_the_model_keeps_the_words_and_what_is_hidden():
    page = ("<div class='x kTzQwe css-1ab list-item-jobPlace' data-ref='job-1001'><!-- c --> kept "
            "<script>no()</script> too<span></span> after<i aria-hidden=true>false job</i></div>")
    small = sm.reduced(page)
    assert "kept" in small and "too" in small and "after" in small and "no()" not in small
    assert 'class="list-item-jobPlace"' in small  # only the names made of words
    assert 'aria-hidden="true"' in small and "job-1001" in small


def test_a_map_whose_links_open_no_posting_is_refused_on_linkedin():
    page = "".join(f"<div data-job='{4200000000 + i}' id='ember{1000 + i}'><h3>J{i}</h3>"
                   f"<p>C</p><em>P</em></div>" for i in range(4))

    def problem(ident=r"^(\d+)$", address="https://www.linkedin.com/jobs/view/{}/"):
        cards = CardMap(card="//div[@data-job]", title=".//h3", company=".//p", place=".//em",
                        job=Numbered(id=ident, address=address))
        return sm.fault(page, cards, "linkedin", "https://www.linkedin.com/jobs/search/")
    assert problem() == ""
    wrong = "The link or the id does not lead to a job of this site."
    assert problem(
        address="https://www.linkedin.com/jobs/search-results/?currentJobId={}") == wrong
    assert problem(ident=r"^ember(\d+)$") == wrong


# ── The page of one job ──


def posting(text=JOB_TEXT, title="Robot technician", head="") -> str:
    return (f"<html><head>{head}</head><body><nav>Jobs Help</nav><h1>{title}</h1>"
            f"<div data-part='description'>{text}<button>more</button></div>"
            "<aside>Similar job: Welder</aside></body></html>")


JOB = "https://example.com/jobs/10010001"
BODY = {"kind": "posting", "text": "//div[@data-part='description']"}


async def test_a_posting_is_learnt_once_and_then_read_without_a_model():
    assert (await sm.read_posting(posting(), JOB, "example")) == ""
    text = await sm.learn_posting(posting(), JOB, "Robot  Technician", model(BODY))
    assert text == JOB_TEXT.strip()
    assert (await sm.read_posting(posting("Another text"), JOB, "example")) == "Another text"


@pytest.mark.parametrize("page, answers, why", [
    (posting("Short."), [BODY, BODY], "The text selects no description."),
    (posting(title="Welder"), [BODY, BODY], "The page is not about the job that was opened."),
    (posting(), [{"kind": "nothing", "text": ""}], "It is no page of that kind."),
])
async def test_a_posting_map_that_proves_nothing_is_not_saved(page, answers, why, tmp_path):
    ask = model(*answers)
    assert await sm.learn_posting(page, JOB, "Robot technician", ask) == sm.Nothing(why)
    assert not (tmp_path / "site_maps.json").exists()


async def test_the_block_that_a_site_writes_for_search_engines_comes_first():
    block = {"@context": "https://schema.org", "@type": "JobPosting", "title": "Robot technician",
             "description": f"<p>You repair <b>robots</b>.</p>\n<p>{JOB_TEXT}</p>"}
    head = '<script type="application/ld+json">{}</script>'
    one = head.format(json.dumps({"@graph": [{"@type": "WebSite"}, block]}))
    assert (await sm.read_posting(posting(head=one), JOB, "example")).startswith("You repair **robots**.")
    # A raw line break in the text, a broken block and a teaser are all seen on real sites.
    assert (await sm.read_posting(posting(head=one.replace("\\n", "\n")), JOB, "example"))
    for bad in ({"@graph": 5}, block | {"description": "A teaser"}):
        assert (await sm.read_posting(posting(head=head.format(json.dumps(bad))), JOB, "example")) == ""
    # Two of them: one is another job.
    assert (await sm.read_posting(posting(head=one + one), JOB, "example")) == ""


def test_a_damaged_file_or_an_old_map_counts_as_no_map(tmp_path):
    (tmp_path / "site_maps.json").write_text(json.dumps(
        {"example.com": {"map": {"card": "//li", "link": "https://example.com/{}"}}, "x": 1}))
    assert sm.card_maps(URL, "example") == [] and sm.card_maps("https://x/", "example") == []
    assert sm.posting_maps(JOB, "example") == []
    assert len(sm.card_maps("https://www.linkedin.com/", "linkedin")) == 1  # the shipped one
    sm._save("example.com#posting", PostingMap(text="//p"))
    assert sm.posting_maps(JOB, "example") == [PostingMap(text="//p")]
    assert Linked(link=".//a/@href").kind == "link"
