"""Check that the documentation still points at things that exist.

Standard library only. Checked pages: docs/README.md, docs/CLAUDE.md,
docs/architecture/**.md and docs/reference/**.md.

* Anchors in backticks, ``path#symbol``. In a Python file the symbol is a
  module-level function, class or assignment, or ``Class.member``. In any other
  file it is a literal token without spaces that occurs in the file.
* Bare paths in backticks: a string with a slash that ends in a known extension
  or names an existing directory.
* Local Markdown links, including ``#heading`` fragments.

Generated pages are checked for links only. Fenced code blocks are ignored.

    python tools/check_docs.py                    exit 1 and list every problem
    python tools/check_docs.py --changed <path>   list the pages that cite a file
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parent.parent
PAGES = ("docs/README.md", "docs/CLAUDE.md")
PAGE_DIRS = ("docs/architecture", "docs/reference")
GENERATED = "docs/reference/generated/"
EXTENSIONS = (
    ".py",
    ".md",
    ".svelte",
    ".ts",
    ".js",
    ".mjs",
    ".cjs",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".sh",
    ".ps1",
    ".html",
    ".css",
    ".ini",
    ".cfg",
    ".txt",
    ".lock",
    ".mako",
    ".tex",
    ".sql",
)
# Written while the app runs or installed locally: never part of the repository.
RUNTIME_PREFIXES = ("data/", "bin/")

FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
CODE_RE = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)")
LINK_RE = re.compile(r"\]\(\s*(<[^>]*>|(?:[^()\s]|\([^()\s]*\))+)(?:\s+\"[^\"]*\")?\s*\)")
REFERENCE_RE = re.compile(r"^\s{0,3}\[[^\]^]+\]:\s+(<[^>]*>|\S+)")
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def pages(root: Path) -> list[Path]:
    found = [root / name for name in PAGES if (root / name).is_file()]
    for folder in PAGE_DIRS:
        found += (root / folder).rglob("*.md")
    return sorted(found)


def prose_lines(text: str):
    """Yield (line number, line) outside fenced code blocks."""
    fence = ""
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE_RE.match(line)
        if fence:
            if match and match.group(1).startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
        elif match:
            fence = match.group(1)
        else:
            yield number, line


def code_spans(line: str) -> list[str]:
    return [m.group(2).strip().replace("\\|", "|") for m in CODE_RE.finditer(line)]


def parse_reference(root: Path, span: str) -> tuple[str, str | None] | None:
    """Return (path, symbol or None) if a code span cites a file, else None."""
    path, mark, symbol = span.partition("#")
    if not path or any(c in path for c in " *<>{}$…") or "..." in path or "://" in path:
        return None
    if path.startswith(("/", "~", "-", "..")) or path.startswith(RUNTIME_PREFIXES):
        return None
    has_extension = path.endswith(EXTENSIONS)
    if mark:
        return (path, symbol) if has_extension or (root / path).is_file() else None
    if "/" in path and (has_extension or (root / path).is_dir()):
        return path, None
    return None


def python_symbols(source: str) -> set[str]:
    symbols: set[str] = set()

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            names: list[str] = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names = [node.name]
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    names += [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]
            elif isinstance(node, (ast.If, ast.Try, ast.With)):
                for field in ("body", "orelse", "finalbody"):
                    visit(getattr(node, field, []), prefix)
                for handler in getattr(node, "handlers", []):
                    visit(handler.body, prefix)
            symbols.update(prefix + name for name in names)
            if isinstance(node, ast.ClassDef) and not prefix:
                visit(node.body, node.name + ".")

    visit(ast.parse(source).body, "")
    return symbols


def anchor_problem(root: Path, path: str, symbol: str | None) -> str | None:
    target = root / path
    if symbol is None:
        return None if target.exists() else f"path does not exist: {path}"
    if not target.is_file():
        return f"anchored file does not exist: {path}#{symbol}"
    if not symbol or " " in symbol:
        return f"anchor needs a symbol or token without spaces: {path}#{symbol}"
    source = target.read_text(encoding="utf-8", errors="replace")
    if path.endswith(".py"):
        try:
            symbols = python_symbols(source)
        except SyntaxError:
            return f"cannot parse {path}"
        return None if symbol in symbols else f"symbol not found: {path}#{symbol}"
    return None if symbol in source else f"token not found: {path}#{symbol}"


def heading_slugs(text: str) -> set[str]:
    """Fragments a Markdown page offers, following GitHub's rule for headings."""
    slugs: set[str] = set()
    counts: dict[str, int] = {}
    for _, line in prose_lines(text):
        slugs.update(re.findall(r"<a\s+(?:id|name)=[\"']([^\"']+)[\"']", line))
        match = re.match(r"^\s{0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$", line)
        if not match:
            continue
        title = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", match.group(1))
        title = re.sub(r"<[^>]+>(?![^`]*`)", "", title).replace("`", "").replace("*", "")
        slug = re.sub(r"[^\w\- ]", "", title.strip().lower()).replace(" ", "-")
        seen = counts.get(slug, 0)
        counts[slug] = seen + 1
        slugs.add(f"{slug}-{seen}" if seen else slug)
    return slugs


def link_problem(root: Path, page: Path, link: str) -> str | None:
    link = link.strip("<>")
    if not link or SCHEME_RE.match(link) or link.startswith("//"):
        return None
    path, _, fragment = link.partition("#")
    path = unquote(path.partition("?")[0])
    if not path:
        target = page
    elif path.startswith("/"):
        target = root / path.lstrip("/")
    else:
        target = page.parent / path
    if not target.exists():
        return f"broken link: {link}"
    if fragment and target.is_file() and target.suffix == ".md":
        if unquote(fragment).lower() not in heading_slugs(target.read_text(encoding="utf-8")):
            return f"missing heading: {link}"
    return None


def check(root: Path = REPO_ROOT) -> list[str]:
    problems = []
    for page in pages(root):
        name = page.relative_to(root).as_posix()
        generated = name.startswith(GENERATED)
        for number, line in prose_lines(page.read_text(encoding="utf-8")):
            found = []
            if not generated:
                for span in code_spans(line):
                    reference = parse_reference(root, span)
                    if reference:
                        found.append(anchor_problem(root, *reference))
            bare = CODE_RE.sub("", line)
            links = LINK_RE.findall(bare) + REFERENCE_RE.findall(bare)
            found += [link_problem(root, page, link) for link in links]
            problems += [f"{name}:{number}: {problem}" for problem in found if problem]
    return problems


def citing_pages(root: Path, source: str) -> list[str]:
    """Hand-written pages that anchor or name the given file."""
    path = Path(source)
    if path.is_absolute():
        path = path.resolve().relative_to(root.resolve())
    wanted = path.as_posix()
    result = []
    for page in pages(root):
        name = page.relative_to(root).as_posix()
        if name.startswith(GENERATED):
            continue
        for _, line in prose_lines(page.read_text(encoding="utf-8")):
            references = (parse_reference(root, span) for span in code_spans(line))
            if any(r and r[0] == wanted for r in references):
                result.append(name)
                break
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--changed", metavar="PATH", help="list the pages that cite this file")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root")
    args = parser.parse_args(argv)
    if args.changed:
        for name in citing_pages(args.root, args.changed):
            print(name)
        return 0
    problems = check(args.root)
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
