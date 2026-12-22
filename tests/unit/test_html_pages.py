from pathlib import Path

import pytest

from unskein.errors import ErrorKey, UnskeinError
from unskein.html_pages import DEFAULT_OUTPUT_DIR, headline_figures, write_html_pages
from unskein.i18n import Lang
from unskein.report.html import INDEX_NAME
from unskein.report.markup import parse_blocks

SCAN = (
    "# Analysis of demo\n\n## General metrics\n\n"
    "| Metric | Value |\n|---|---|\n| Modules | 3 |\n| Dependency cycles | 1 |\n\n"
    "## Most coupled modules\n\n| Module | Ca | Ce |\n|---|---:|---:|\n| `app.a` | 1 | 1 |\n"
)
PLAN = (
    "# Untangle plan for demo\n\n## Tangle 1: 2 modules\n\n"
    "| Import | Step | Cost | Evidence |\n|---|---|---|---|\n"
    "| `app.b` → `app.a` | Lazy import | 1 | `app/b.py:1` |\n"
)


def _reports(folder: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir())}


def test_writes_a_page_per_report_and_an_index(tmp_path: Path) -> None:
    source = _reports(tmp_path, {"demo-scan.md": SCAN, "demo-untangle.md": PLAN, "notes.txt": "x"})

    result = write_html_pages(source, None, Lang.EN)

    target = source / DEFAULT_OUTPUT_DIR
    assert result.output == target
    assert result.index == target / INDEX_NAME
    assert result.reports == 2
    assert sorted(path.name for path in target.iterdir()) == [
        "demo-scan.html",
        "demo-untangle.html",
        INDEX_NAME,
    ]


def test_pages_link_to_each_other_in_file_name_order(tmp_path: Path) -> None:
    source = _reports(tmp_path, {"b.md": PLAN, "A.md": SCAN, "c.md": SCAN})

    write_html_pages(source, None, Lang.EN)

    middle = (source / DEFAULT_OUTPUT_DIR / "b.html").read_text(encoding="utf-8")
    assert '<a href="A.html" rel="prev">Previous: Analysis of demo</a>' in middle
    assert '<a href="c.html" rel="next">Next: Analysis of demo</a>' in middle


def test_index_shows_the_figures_of_scan_reports_only(tmp_path: Path) -> None:
    source = _reports(tmp_path, {"demo-scan.md": SCAN, "demo-untangle.md": PLAN})

    index = write_html_pages(source, None, Lang.EN).index.read_text(encoding="utf-8")

    assert '<th class="right">Modules</th><th class="right">Dependency cycles</th>' in index
    assert (
        '<tr><td><a href="demo-scan.html">Analysis of demo</a></td>'
        '<td class="right">3</td><td class="right">1</td></tr>'
    ) in index
    assert '<td><a href="demo-untangle.html">' not in index
    assert '<li><a href="demo-untangle.html">Untangle plan for demo</a>' in index


def test_output_folder_is_created_and_sources_are_untouched(tmp_path: Path) -> None:
    source = tmp_path / "reports"
    source.mkdir()
    _reports(source, {"demo.md": SCAN})
    before = _snapshot(source)
    target = tmp_path / "site" / "pages"

    result = write_html_pages(source, target, Lang.ES)

    assert result.output == target
    assert (target / "demo.html").is_file()
    assert _snapshot(source) == before


def test_output_is_deterministic_and_uses_unix_newlines(tmp_path: Path) -> None:
    source = _reports(tmp_path, {"demo-scan.md": SCAN, "demo-untangle.md": PLAN})

    write_html_pages(source, tmp_path / "one", Lang.EN)
    write_html_pages(source, tmp_path / "two", Lang.EN)

    first = _snapshot(tmp_path / "one")
    assert first == _snapshot(tmp_path / "two")
    assert all(b"\r" not in page for page in first.values())


def test_title_falls_back_to_the_file_name(tmp_path: Path) -> None:
    source = _reports(tmp_path, {"untitled.md": "Just text.\n"})

    page = (write_html_pages(source, None, Lang.EN).output / "untitled.html").read_text(
        encoding="utf-8"
    )

    assert "<title>untitled</title>" in page


def test_report_with_a_byte_order_mark_keeps_its_title(tmp_path: Path) -> None:
    (tmp_path / "demo.md").write_text(SCAN, encoding="utf-8-sig")

    index = write_html_pages(tmp_path, None, Lang.EN).index.read_text(encoding="utf-8")

    assert '<a href="demo.html">Analysis of demo</a>' in index


def test_hostile_report_content_is_escaped_in_page_and_index(tmp_path: Path) -> None:
    hostile = "<img src=x onerror=alert(1)>"
    report = (
        f"# Analysis of {hostile}\n\n| Metric | Value |\n|---|---|\n| {hostile} | `{hostile}` |\n"
    )
    source = _reports(tmp_path, {"demo.md": report})

    result = write_html_pages(source, None, Lang.EN)

    for page in result.output.iterdir():
        text = page.read_text(encoding="utf-8")
        assert "<img" not in text
        assert "&lt;img src=x onerror=alert(1)&gt;" in text


def test_missing_folder_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UnskeinError) as error:
        write_html_pages(tmp_path / "nope", None, Lang.EN)

    assert error.value.key is ErrorKey.PATH_NOT_FOUND


def test_folder_without_reports_is_a_usage_error(tmp_path: Path) -> None:
    with pytest.raises(UnskeinError) as error:
        write_html_pages(tmp_path, None, Lang.EN)

    assert error.value.key is ErrorKey.NO_REPORTS_FOUND
    assert not (tmp_path / DEFAULT_OUTPUT_DIR).exists()


def test_report_that_would_replace_the_index_is_a_usage_error(tmp_path: Path) -> None:
    source = _reports(tmp_path, {"Index.md": SCAN})

    with pytest.raises(UnskeinError) as error:
        write_html_pages(source, None, Lang.EN)

    assert error.value.key is ErrorKey.REPORT_NAMED_INDEX
    assert not (tmp_path / DEFAULT_OUTPUT_DIR).exists()


def test_output_that_is_a_file_is_a_usage_error(tmp_path: Path) -> None:
    source = _reports(tmp_path, {"demo.md": SCAN})
    target = tmp_path / "taken"
    target.write_text("", encoding="utf-8")

    with pytest.raises(UnskeinError) as error:
        write_html_pages(source, target, Lang.EN)

    assert error.value.key is ErrorKey.PATH_NOT_FOUND


def test_headline_figures_come_from_a_first_table_of_two_columns() -> None:
    assert headline_figures(tuple(parse_blocks(SCAN))) == (
        ("Modules", "3"),
        ("Dependency cycles", "1"),
    )
    assert headline_figures(tuple(parse_blocks(PLAN))) == ()
    assert headline_figures(tuple(parse_blocks("# No tables\n"))) == ()
