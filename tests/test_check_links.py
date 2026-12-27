"""Unit tests for tools/check_links.py. Each test builds its own tree in a tmp dir."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_links  # noqa: E402


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def problems_of(root: Path) -> list[tuple[str, int, str, str]]:
    report = check_links.check_tree(root)
    return [(p.path, p.line, p.target, p.reason) for p in report.problems]


def test_good_relative_link_and_anchor_pass(tmp_path):
    write(tmp_path, "docs/guide.md", "# Guide\n\nSee [setup](setup.md) and [install](setup.md#install-steps).\n")
    write(tmp_path, "docs/setup.md", "# Setup\n\n## Install Steps\n\nText.\n")
    assert problems_of(tmp_path) == []


def test_missing_file_is_reported_with_line(tmp_path):
    write(tmp_path, "README.md", "intro\n\n[gone](missing/thing.md)\n")
    assert problems_of(tmp_path) == [("README.md", 3, "missing/thing.md", "file not found")]


def test_bad_anchor_is_reported(tmp_path):
    write(tmp_path, "a.md", "[x](b.md#no-such-heading)\n")
    write(tmp_path, "b.md", "# Real Heading\n")
    assert problems_of(tmp_path) == [("a.md", 1, "b.md#no-such-heading", "anchor not found")]


def test_same_file_anchor_and_slug_rules(tmp_path):
    write(
        tmp_path,
        "a.md",
        "# Title: The *Big* One!\n\n[ok](#title-the-big-one)\n[dup1](#repeat-1)\n[dup0](#repeat)\n"
        "## Repeat\n## Repeat\n[bad](#title-the-big)\n",
    )
    assert problems_of(tmp_path) == [("a.md", 8, "#title-the-big", "anchor not found")]


def test_external_links_are_ignored(tmp_path):
    write(
        tmp_path,
        "a.md",
        "[web](https://example.invalid/page)\n[plain](http://example.invalid/)\n"
        "[mail](mailto:nobody@example.invalid)\n[ftp](ftp://example.invalid/x)\n",
    )
    report = check_links.check_tree(tmp_path)
    assert report.problems == []
    assert report.links_checked == 0


def test_links_in_code_fences_are_ignored(tmp_path):
    write(
        tmp_path,
        "a.md",
        "```bash\n[broken](nope.md)\n```\n\n~~~\n[also](nope.md)\n~~~\n\n"
        "````md\n```\n[nested](nope.md)\n```\n````\n\n"
        "Inline `[code](nope.md)` is not a link, but [real](nope2.md) is.\n",
    )
    assert problems_of(tmp_path) == [("a.md", 15, "nope2.md", "file not found")]


def test_reference_definitions_are_checked(tmp_path):
    write(tmp_path, "b.md", "# Target\n")
    write(
        tmp_path,
        "a.md",
        "See [good][g] and [bad][x].\n\n[g]: b.md#target\n[x]: gone.md \"Title\"\n",
    )
    assert problems_of(tmp_path) == [("a.md", 4, "gone.md", "file not found")]


def test_line_fragments_only_need_the_file_to_exist(tmp_path):
    write(tmp_path, "tools/thing.py", "print(1)\n")
    write(tmp_path, "a.md", "[one](tools/thing.py#L10) [range](tools/thing.py#L10-L20)\n[lost](tools/other.py#L1)\n")
    assert problems_of(tmp_path) == [("a.md", 2, "tools/other.py#L1", "file not found")]


def test_skipped_directories_are_not_scanned(tmp_path):
    for skipped in (".git", ".claude", "build", "node_modules"):
        write(tmp_path, f"{skipped}/notes.md", "[broken](nope.md)\n")
    write(tmp_path, "ok.md", "no links here\n")
    report = check_links.check_tree(tmp_path)
    assert report.files == 1
    assert report.problems == []


def test_root_relative_link_resolves_from_repo_root(tmp_path):
    write(tmp_path, "docs/CONTRIBUTING.md", "# Contrib\n")
    write(tmp_path, "docs/deep/page.md", "[c](/docs/CONTRIBUTING.md) [d](../CONTRIBUTING.md)\n")
    assert problems_of(tmp_path) == []


def test_main_exit_status(tmp_path, capsys):
    write(tmp_path, "a.md", "[ok](a.md)\n")
    assert check_links.main([str(tmp_path)]) == 0
    write(tmp_path, "b.md", "[bad](nope.md)\n")
    assert check_links.main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert out.strip() == "b.md:1: broken link -> nope.md (file not found)"


def test_github_slug_rules():
    assert check_links.github_slug("Hello, World!") == "hello-world"
    assert check_links.github_slug("snake_case And-dash") == "snake_case-and-dash"
    assert check_links.github_slug("`code` [link](x.md)") == "code-link"
