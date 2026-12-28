"""A local HTTP server that stands in for a job board in tests: no test asks a real site.

It serves synthetic search pages and posting pages with the class names of the signed-out
LinkedIn pages, counts every request, and can be told to refuse.
"""

from __future__ import annotations

import threading
import time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FIXTURES = Path(__file__).parent / "fixtures" / "boards"


def card(job_id: int, title: str, company: str = "Acme Robotics", place: str = "Paris, France") -> str:
    return f"""
    <li><div class="base-card relative base-search-card base-search-card--link job-search-card"
             data-entity-urn="urn:li:jobPosting:{job_id}">
      <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/slug-{job_id}?refId=x">
        <span class="sr-only">{escape(title)}</span></a>
      <div class="base-search-card__info">
        <h3 class="base-search-card__title">{escape(title)}</h3>
        <h4 class="base-search-card__subtitle"><a href="#">{escape(company)}</a></h4>
        <div class="base-search-card__metadata">
          <span class="job-search-card__location">{escape(place)}</span>
        </div>
      </div>
    </div></li>"""


def search_page(cards: list[str]) -> str:
    return ("<html><head><title>Jobs</title></head><body><main>"
            f"<ul class=\"jobs-search__results-list\">{''.join(cards)}</ul></main></body></html>")


def posting_page(text: str) -> str:
    return ("<html><head><title>Job</title></head><body><section class=\"description\">"
            f"<div class=\"show-more-less-html__markup\"><p>{escape(text)}</p></div>"
            "</section></body></html>")


class Board:
    """``pages``: path -> (status, headers, body) or a callable(query) returning that."""

    def __init__(self) -> None:
        self.requests: list[tuple[float, str]] = []  # (monotonic time, path?query)
        self.pages: dict = {}
        self.default = (404, {}, "<title>Not found</title>")
        board = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                parts = urlsplit(self.path)
                board.requests.append((time.monotonic(), self.path))
                page = board.pages.get(parts.path, board.default)
                if callable(page):
                    page = page(parse_qs(parts.query), parts.path)
                status, headers, body = page
                data = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):  # quiet
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def paths(self) -> list[str]:
        return [path for _, path in self.requests]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
