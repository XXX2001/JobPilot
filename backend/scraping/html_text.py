"""Convert visible job-description HTML to Markdown."""

import re

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter

_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)"
    r"\s*(?:!\s*important\s*)?(?:;|$)", re.IGNORECASE,
)


def html_to_markdown(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for element in soup.find_all(True):
        if element.decomposed:  # went with its hidden parent
            continue
        if (
            element.name in {"template", "script", "style"}
            or element.has_attr("hidden")
            or _HIDDEN_STYLE.search(str(element.get("style") or ""))
        ):
            element.decompose()
    return MarkdownConverter(heading_style="ATX", strip=["img"]).convert_soup(soup).strip()
