import pytest
from markdownify import markdownify


@pytest.mark.parametrize("attribute", [
    'hidden', 'hidden="false"', 'style="display:none"',
    'style="color: red; DISPLAY : None !important; color: blue"',
    'style=" visibility : HIDDEN !IMPORTANT "',
])
def test_hidden_html_removed_with_nested_children(attribute):
    from backend.scraping.html_text import html_to_markdown

    html = f'<p>Visible</p><div {attribute}>Hidden<span hidden>Nested</span></div><p>End</p>'
    assert html_to_markdown(html) == "Visible\n\nEnd"


@pytest.mark.parametrize("html", [
    "", "plain text", "<h2>Title</h2><p>Text <b>bold</b> &amp; more.</p>",
    '<ul><li>One</li><li><a href="https://example.test">Two</a></li></ul>',
    '<p style="display: block; visibility: visible">Kept<img src="x"></p>',
    '<p style="--display:none; content: visibility:hidden">Kept</p>',
    '<table><tr><th>Title</th></tr><tr><td>Value</td></tr></table>',
])
def test_normal_html_output_unchanged(html):
    from backend.scraping.html_text import html_to_markdown

    assert html_to_markdown(html) == markdownify(html, heading_style="ATX", strip=["img"]).strip()


@pytest.mark.parametrize("tag", ["template", "script", "style"])
def test_never_displayed_elements_removed(tag):
    from backend.scraping.html_text import html_to_markdown

    assert html_to_markdown(f"<p>Visible</p><{tag}>Unseen</{tag}><p>End</p>") == "Visible\n\nEnd"
