#!/usr/bin/env python3
"""Check relative links in the repository's Markdown files.

Standard library only, no network access. For every ``*.md`` file under the
repository root (skipping ``.git/``, ``.claude/``, ``build/`` and
``node_modules/``) it checks:

* inline links and images ``[text](target)`` and reference definitions
  ``[id]: target``;
* relative targets exist, resolved against the Markdown file's directory
  (targets starting with ``/`` resolve against the repository root);
* ``#anchor`` fragments on Markdown targets (or on the same file) match a
  heading, using GitHub's slug rules, or an ``id``/``name`` attribute;
* ``#L10`` / ``#L10-L20`` fragments only need the file to exist.

``http://``, ``https://``, ``mailto:`` and any other URL scheme are ignored.
Links inside fenced code blocks and inline code spans are ignored.

Usage: ``python3 tools/check_links.py [ROOT]``. Exits 1 if any link is broken.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

SKIP_DIRS = frozenset({".git", ".claude", "build", "node_modules", ".pytest_cache", ".hypothesis", ".venv"})

SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")
FENCE_CLOSE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})[ \t]*$")
CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1")
# Matches the "](target)" part of an inline link or image; works even when the
# link text contains nested brackets such as [![badge](img)](href).
INLINE_TARGET_RE = re.compile(r"\]\(\s*(<[^>]*>|[^()\s]+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
REFERENCE_DEF_RE = re.compile(r"^ {0,3}\[([^\]^][^\]]*)\]:[ \t]*(<[^>]*>|\S+)")
ATX_HEADING_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
SETUP_UNDERLINE_RE = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
HTML_ANCHOR_RE = re.compile(r"""\b(?:id|name)=["']([^"']+)["']""")
HEADING_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
LINE_FRAGMENT_RE = re.compile(r"L\d+(?:-L\d+)?")


@dataclass(frozen=True)
class Problem:
    path: str
    line: int
    target: str
    reason: str

    def format(self) -> str:
        return f"{self.path}:{self.line}: broken link -> {self.target} ({self.reason})"


def _iter_lines(text: str) -> Iterator[tuple[int, str, bool]]:
    """Yield ``(line_number, line, in_code_block)`` for every line of ``text``."""
    fence: tuple[str, int] | None = None
    for number, line in enumerate(text.splitlines(), 1):
        if fence is None:
            opened = FENCE_OPEN_RE.match(line)
            if opened and not (opened.group(1)[0] == "`" and "`" in opened.group(2)):
                fence = (opened.group(1)[0], len(opened.group(1)))
                yield number, line, True
            else:
                yield number, line, False
            continue
        closed = FENCE_CLOSE_RE.match(line)
        if closed and closed.group(1)[0] == fence[0] and len(closed.group(1)) >= fence[1]:
            fence = None
        yield number, line, True


def _strip_code_spans(line: str) -> str:
    """Blank out inline code spans, keeping column positions."""
    return CODE_SPAN_RE.sub(lambda m: " " * len(m.group(0)), line)


def extract_links(text: str) -> list[tuple[int, str]]:
    """Return ``(line_number, target)`` for each inline link and reference definition."""
    links: list[tuple[int, str]] = []
    for number, line, in_code in _iter_lines(text):
        if in_code:
            continue
        for match in INLINE_TARGET_RE.finditer(_strip_code_spans(line)):
            links.append((number, _clean_target(match.group(1))))
        ref = REFERENCE_DEF_RE.match(line)
        if ref:
            links.append((number, _clean_target(ref.group(2))))
    return links


def _clean_target(raw: str) -> str:
    target = raw.strip()
    if target.startswith("<") and target.endswith(">"):
        target = target[1:-1].strip()
    return target


def github_slug(heading: str) -> str:
    """Slug GitHub generates for a heading: lowercase, drop punctuation, spaces to hyphens."""
    text = HEADING_LINK_RE.sub(r"\1", heading).replace("`", "").replace("*", "")
    slug_chars: list[str] = []
    for char in text.strip().lower():
        if char == " ":
            slug_chars.append("-")
        elif char.isalnum() or char in "-_":
            slug_chars.append(char)
    return "".join(slug_chars)


def heading_anchors(text: str) -> set[str]:
    """All anchors a Markdown document exposes: headings (with GitHub's -1, -2 suffixes) and id/name attributes."""
    anchors: set[str] = set()
    seen: dict[str, int] = {}
    previous = ""
    for _number, line, in_code in _iter_lines(text):
        if in_code:
            previous = ""
            continue
        heading_text: str | None = None
        atx = ATX_HEADING_RE.match(line)
        if atx:
            heading_text = atx.group(1) or ""
        elif previous.strip() and SETUP_UNDERLINE_RE.match(line):
            heading_text = previous
        if heading_text is not None:
            slug = github_slug(heading_text)
            count = seen.get(slug, 0)
            anchors.add(slug if count == 0 else f"{slug}-{count}")
            seen[slug] = count + 1
        anchors.update(HTML_ANCHOR_RE.findall(line))
        previous = "" if atx else line
    return anchors


def check_link(source: Path, target: str, root: Path, anchor_cache: dict[Path, set[str]]) -> str | None:
    """Return a reason string if ``target`` (found in ``source``) is broken, else ``None``."""
    if not target:
        return "empty target"
    if SCHEME_RE.match(target):
        return None  # http(s), mailto and other URLs: not checked (no network)

    path_part, _, fragment = target.partition("#")
    path_part = unquote(path_part)
    if not path_part:
        resolved = source
    elif path_part.startswith("/"):
        resolved = root / path_part.lstrip("/")
    else:
        resolved = source.parent / path_part
    resolved = Path(os.path.normpath(resolved))

    if not resolved.exists():
        return "file not found"
    fragment = unquote(fragment)
    if not fragment or LINE_FRAGMENT_RE.fullmatch(fragment):
        return None
    if resolved.is_dir() or resolved.suffix.lower() != ".md":
        return None
    if resolved not in anchor_cache:
        anchor_cache[resolved] = heading_anchors(resolved.read_text(encoding="utf-8", errors="replace"))
    if fragment not in anchor_cache[resolved]:
        return "anchor not found"
    return None


def iter_markdown_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if name.lower().endswith(".md"):
                yield Path(dirpath) / name


@dataclass(frozen=True)
class Report:
    files: int
    links_checked: int
    problems: list[Problem]


def check_tree(root: Path) -> Report:
    root = root.resolve()
    anchor_cache: dict[Path, set[str]] = {}
    problems: list[Problem] = []
    files = 0
    checked = 0
    for md_file in iter_markdown_files(root):
        files += 1
        text = md_file.read_text(encoding="utf-8", errors="replace")
        rel = md_file.relative_to(root).as_posix()
        for number, target in extract_links(text):
            if SCHEME_RE.match(target):
                continue
            checked += 1
            reason = check_link(md_file, target, root, anchor_cache)
            if reason is not None:
                problems.append(Problem(rel, number, target, reason))
    return Report(files, checked, problems)


def default_root() -> Path:
    return Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(args[0]) if args else default_root()
    report = check_tree(root)
    for problem in report.problems:
        print(problem.format())
    summary = (
        f"linkcheck: {report.files} Markdown files, {report.links_checked} relative links checked, "
        f"{len(report.problems)} broken"
    )
    print(summary, file=sys.stderr)
    return 1 if report.problems else 0


if __name__ == "__main__":
    sys.exit(main())
