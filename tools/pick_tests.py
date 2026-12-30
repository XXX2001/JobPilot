"""Pick the test files that matter for a list of changed files.

Standard library only. Reads changed paths (one per line) on standard input, prints the
test files to run on standard output and what was left out on standard error.

Every changed test file is picked. For any other changed file, the test files that import
or name it are ranked (named after it first, then by number of mentions), and the files
take turns giving their best one until ``--limit`` is reached. The full suite in CI covers
the rest.

    git diff --name-only origin/main | python tools/pick_tests.py --limit 12
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def is_test(path: str) -> bool:
    return path.startswith("tests/") and Path(path).match("test_*.py")


def mentions(path: str) -> re.Pattern[str]:
    """What a file that uses ``path`` contains: an import, the path, or its bare name."""
    file = Path(path)
    if file.suffix != ".py":
        return re.compile(rf"(?<![\w.-]){re.escape(file.name)}(?!\w)")
    parts = file.with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    if parts[0] == "tests":  # helpers are imported as ``tests.name`` or as ``name``
        return re.compile(rf"(?:from|import)\s+(?:tests\.)?{re.escape(parts[-1])}\b")
    found = [re.escape(path), rf"\b{re.escape('.'.join(parts))}\b"]
    if len(parts) > 1:
        package, name = re.escape(".".join(parts[:-1])), re.escape(parts[-1])
        found.append(rf"from\s+{package}\s+import\s+(?:\([^)]*|[^\n(]*)\b{name}\b")
    else:
        found.append(rf"(?:from|import)\s+{re.escape(parts[0])}\b")
    return re.compile("|".join(found))


def users(path: str, tests: dict[str, str], root: Path) -> list[str]:
    """The test files that use ``path``, the closest first."""
    sources = [path]
    if path.startswith("backend/") and not path.endswith(".py"):
        # A script or a prompt is used through the module beside it that loads it.
        used = mentions(path)
        sources += [
            module.relative_to(root).as_posix()
            for module in sorted((root / path).parent.glob("*.py"))
            if used.search(module.read_text(encoding="utf-8"))
        ]
    if path.startswith("alembic/"):
        sources.append("backend/database.py")
    scores: dict[str, tuple[bool, int]] = {}
    for source in sources:
        pattern = mentions(source)
        names = (Path(source).stem, Path(source).parent.name)
        for test, text in tests.items():
            count = len(pattern.findall(text))
            if count:
                named = any(f"_{name}_" in f"_{Path(test).stem}_" for name in names)
                old = scores.get(test, (False, 0))
                scores[test] = (named or old[0], count + old[1])
    return sorted(scores, key=lambda test: (not scores[test][0], -scores[test][1], test))


def pick(changed: list[str], limit: int, root: Path = REPO_ROOT) -> tuple[list[str], list[str]]:
    """The test files to run, and one note per thing the caller should know."""
    tests = {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted((root / "tests").rglob("test_*.py"))
    }
    picked = [path for path in changed if path in tests]
    notes, queues = [], []
    for path in changed:
        if is_test(path) or path.startswith(("docs/", "frontend/")) or path.endswith(".md"):
            continue
        if Path(path).name == "conftest.py":
            notes.append(f"{path} is used by every test: only CI covers it fully")
            continue
        found = users(path, tests, root)
        if found:
            queues.append(found)
        else:
            notes.append(f"no test file names {path}")
    wanted = {test for queue in queues for test in queue} | set(picked)
    while len(picked) < limit and any(queues):
        for queue in queues:
            while queue and queue[0] in picked:
                queue.pop(0)
            if queue and len(picked) < limit:
                picked.append(queue.pop(0))
    if left := len(wanted) - len(picked):
        notes.append(f"{left} more test files name the changed code: left to CI")
    return picked, notes


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--limit", type=int, default=12)
    limit = parser.parse_args().limit
    changed = [line.strip() for line in sys.stdin if line.strip()]
    picked, notes = pick(changed, limit)
    for note in notes:
        print(f"note: {note}", file=sys.stderr)
    print("\n".join(picked))
    return 0


if __name__ == "__main__":
    sys.exit(main())
