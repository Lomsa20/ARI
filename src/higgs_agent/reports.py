"""Write generated tables into hand-maintained markdown files (docs/stores.md, docs/coverage.md).

A generated block sits between two HTML-comment markers. Regenerating replaces only that
block, so hand-written notes elsewhere in the file survive every run.

Pipeline position: reporting for every stage (used by scrapers/pipeline.py and
catalog/coverage.py).
"""

from __future__ import annotations

from pathlib import Path


def replace_generated(path: Path, start: str, end: str, block: str, title: str) -> None:
    """Put `block` between the `start` and `end` marker lines of the file at `path`.

    If the file or the markers don't exist yet, the file is created with `title` as its
    heading and the markers are appended. Side effect: writes the file.
    """
    generated = f"{start}\n{block}\n{end}"
    text = path.read_text(encoding="utf-8") if path.exists() else f"# {title}\n\n"
    i, j = text.find(start), text.find(end)
    if i != -1 and j != -1:
        text = text[:i] + generated + text[j + len(end) :]
    else:
        text = text.rstrip() + "\n\n" + generated + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
