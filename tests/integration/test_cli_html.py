from html.parser import HTMLParser
from pathlib import Path

import pytest
from typer.testing import CliRunner

from unskein.cli import app
from unskein.errors import ExitCode
from unskein.i18n import Lang, t

runner = CliRunner()
VOID_ELEMENTS = {"meta", "br"}


class _Outline(HTMLParser):
    """Collect what a page is made of, failing on tags closed out of order.

    Attributes:
        open_tags: Elements opened and not closed yet.
        seen: Every element name met.
        row_widths: Cell count of each row, table by table.
        links: Target of every anchor.
    """

    def __init__(self) -> None:
        super().__init__()
        self.open_tags: list[str] = []
        self.seen: set[str] = set()
        self.row_widths: list[list[int]] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Record an opening tag."""
        self.seen.add(tag)
        if tag == "table":
            self.row_widths.append([])
        if tag == "tr":
            self.row_widths[-1].append(0)
        if tag in ("td", "th"):
            self.row_widths[-1][-1] += 1
        if tag == "a":
            self.links.append(dict(attrs)["href"] or "")
        if tag not in VOID_ELEMENTS:
            self.open_tags.append(tag)

    def handle_endtag(self, tag: str) -> None:
        """Check a closing tag closes the innermost open element."""
        assert self.open_tags.pop() == tag


def _outline(page: Path) -> _Outline:
    outline = _Outline()
    outline.feed(page.read_text(encoding="utf-8"))
    outline.close()
    assert outline.open_tags == []
    return outline


@pytest.fixture
def reports(tmp_path: Path, circular_imports: Path, fixtures_dir: Path) -> Path:
    """Save real reports of the fixture projects, in both languages, in one folder."""
    folder = tmp_path / "reports"
    folder.mkdir()
    runs = [
        ["scan", str(circular_imports), "--no-ai", "--lang", "en", "-o", "circular-scan.md"],
        ["untangle", str(circular_imports), "--lang", "en", "-o", "circular-untangle.md"],
        ["scan", str(fixtures_dir / "star_project"), "--no-ai", "--star-fixes", "--lang", "es"]
        + ["-o", "star-scan.md"],
    ]
    for arguments in runs:
        arguments[-1] = str(folder / arguments[-1])
        assert runner.invoke(app, arguments).exit_code == ExitCode.OK
    return folder


@pytest.mark.parametrize("lang", list(Lang))
def test_html_renders_real_reports_as_well_formed_linked_pages(reports: Path, lang: Lang) -> None:
    result = runner.invoke(app, ["html", str(reports), "--lang", lang])

    target = reports / "html"
    assert result.exit_code == ExitCode.OK
    assert str(target / "index.html") in result.output
    pages = sorted(target.iterdir())
    assert [page.name for page in pages] == [
        "circular-scan.html",
        "circular-untangle.html",
        "index.html",
        "star-scan.html",
    ]
    for page in pages:
        outline = _outline(page)
        assert all(len(set(widths)) == 1 for widths in outline.row_widths), page.name
        assert all((target / link).is_file() for link in outline.links), page.name
        assert outline.seen.isdisjoint({"script", "link", "img", "iframe"}), page.name
    index = (target / "index.html").read_text(encoding="utf-8")
    assert t("html.index_title", lang) in index
    assert "Analysis of circular_imports" in index and "Análisis de star_project" in index


def test_html_keeps_the_content_of_a_real_report(reports: Path) -> None:
    runner.invoke(app, ["html", str(reports), "--lang", "en"])

    plan = (reports / "html" / "circular-untangle.html").read_text(encoding="utf-8")
    scan = (reports / "html" / "star-scan.html").read_text(encoding="utf-8")
    assert "<h1>Untangle plan for circular_imports</h1>" in plan
    assert "<td><code>app.b</code> → <code>app.a</code></td>" in plan
    assert "<code>from app.types import D</code>" in scan
    assert "`" not in plan and "`" not in scan


def test_html_writes_to_the_given_folder(reports: Path, tmp_path: Path) -> None:
    target = tmp_path / "site"

    result = runner.invoke(app, ["html", str(reports), "-o", str(target), "--lang", "en"])

    assert result.exit_code == ExitCode.OK
    assert (target / "index.html").is_file()
    assert not (reports / "html").exists()


def test_html_language_follows_the_environment(
    reports: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UNSKEIN_LANG", "es")

    runner.invoke(app, ["html", str(reports)])

    index = (reports / "html" / "index.html").read_text(encoding="utf-8")
    assert index.startswith('<!DOCTYPE html>\n<html lang="es">')
    assert t("html.all_reports", Lang.ES) in index


def test_html_without_reports_exits_with_usage_error(tmp_path: Path) -> None:
    result = runner.invoke(app, ["html", str(tmp_path), "--lang", "en"])

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert "No .md reports found" in result.output


def test_html_on_a_missing_folder_exits_with_usage_error(tmp_path: Path) -> None:
    result = runner.invoke(app, ["html", str(tmp_path / "nope"), "--lang", "es"])

    assert result.exit_code == ExitCode.USAGE_ERROR
    assert "no existe" in result.output
