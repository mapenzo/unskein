"""Orchestration of ``unskein html``: a folder of Markdown reports as HTML pages."""

from dataclasses import dataclass
from pathlib import Path

from unskein.errors import ErrorKey, UnskeinError
from unskein.i18n import Lang
from unskein.report.html import (
    INDEX_NAME,
    IndexEntry,
    Link,
    ReportPage,
    render_index_page,
    render_report_page,
)
from unskein.report.markup import Block, Heading, Table, parse_blocks, plain_text

REPORT_PATTERN = "*.md"
PAGE_SUFFIX = ".html"
DEFAULT_OUTPUT_DIR = "html"
TITLE_LEVEL = 1
FIGURE_COLUMNS = 2
# A report saved by a Windows editor may start with a byte-order mark.
REPORT_ENCODING = "utf-8-sig"


@dataclass(frozen=True)
class HtmlResult:
    """What ``unskein html`` wrote.

    Attributes:
        output: Folder the pages are in.
        index: The index page.
        reports: How many reports were rendered.
    """

    output: Path
    index: Path
    reports: int


@dataclass(frozen=True)
class _Report:
    """One Markdown report read from the folder.

    Attributes:
        source_name: Its file name.
        page_name: File name of its page.
        title: Its plain-text title.
        blocks: Its blocks.
    """

    source_name: str
    page_name: str
    title: str
    blocks: tuple[Block, ...]

    @property
    def link(self) -> Link:
        """Return the link to the report's page, labeled with its title."""
        return Link(self.page_name, self.title)


def write_html_pages(source: Path, output: Path | None, lang: Lang) -> HtmlResult:
    """Render every Markdown report of a folder as a page, plus an index of them all.

    The reports are the ``.md`` files directly inside the folder, in file-name
    order. Pages that already exist are overwritten; nothing else is touched.

    Args:
        source: Folder with the Markdown reports.
        output: Folder to write the pages to; None means ``html`` inside ``source``.
        lang: Language of the index, the navigation and the footers.

    Returns:
        Where the pages are and how many reports they cover.

    Raises:
        UnskeinError: If ``source`` is not a folder, holds no report, holds one
            whose page would be the index, or ``output`` is a file.
    """
    if not source.is_dir():
        raise UnskeinError(ErrorKey.PATH_NOT_FOUND, {"path": str(source)})
    reports = _read_reports(source)
    target = output if output is not None else source / DEFAULT_OUTPUT_DIR
    if target.exists() and not target.is_dir():
        raise UnskeinError(ErrorKey.PATH_NOT_FOUND, {"path": str(target)})
    target.mkdir(parents=True, exist_ok=True)
    for position, report in enumerate(reports):
        page = ReportPage(
            title=report.title,
            source_name=report.source_name,
            blocks=report.blocks,
            previous=reports[position - 1].link if position else None,
            following=reports[position + 1].link if position + 1 < len(reports) else None,
        )
        _write(target / report.page_name, render_report_page(page, lang))
    entries = tuple(
        IndexEntry(report.link, report.source_name, headline_figures(report.blocks))
        for report in reports
    )
    index = target / INDEX_NAME
    _write(index, render_index_page(entries, lang))
    return HtmlResult(output=target, index=index, reports=len(reports))


def headline_figures(blocks: tuple[Block, ...]) -> tuple[tuple[str, str], ...]:
    """Return the figures of a report's first table when it is a label/value table.

    That is the general metrics table of a ``scan`` report, in either language;
    an untangle plan, whose first table has more columns, has none.

    Args:
        blocks: Blocks of a report.

    Returns:
        Label and value of each row, as inline Markdown; empty when there are none.
    """
    first_table = next((block for block in blocks if isinstance(block, Table)), None)
    if first_table is None or len(first_table.header) != FIGURE_COLUMNS:
        return ()
    return tuple((row[0], row[1]) for row in first_table.rows if len(row) == FIGURE_COLUMNS)


def _read_reports(source: Path) -> list[_Report]:
    """Read the folder's reports, in file-name order.

    Args:
        source: Folder with the Markdown reports.

    Returns:
        The reports.

    Raises:
        UnskeinError: If there is no report, or one's page would be the index.
    """
    paths = sorted(
        (path for path in source.glob(REPORT_PATTERN) if path.is_file()),
        key=lambda path: (path.name.casefold(), path.name),
    )
    if not paths:
        raise UnskeinError(ErrorKey.NO_REPORTS_FOUND, {"path": str(source)})
    reports = []
    for path in paths:
        page_name = path.stem + PAGE_SUFFIX
        if page_name.casefold() == INDEX_NAME:
            raise UnskeinError(ErrorKey.REPORT_NAMED_INDEX, {"path": str(path)})
        # Bytes that are not UTF-8 show as U+FFFD in the page instead of ending the run.
        blocks = tuple(parse_blocks(path.read_text(encoding=REPORT_ENCODING, errors="replace")))
        reports.append(_Report(path.name, page_name, _title(blocks, path), blocks))
    return reports


def _title(blocks: tuple[Block, ...], path: Path) -> str:
    """Return a report's title: its first top-level heading, or its file name.

    Args:
        blocks: Blocks of the report.
        path: The report's file.

    Returns:
        The title as plain text.
    """
    for block in blocks:
        if isinstance(block, Heading) and block.level == TITLE_LEVEL:
            return plain_text(block.text)
    return path.stem


def _write(path: Path, document: str) -> None:
    """Write a page as UTF-8 with the same bytes on every platform.

    Args:
        path: File to write.
        document: The HTML document.
    """
    path.write_text(document, encoding="utf-8", newline="\n")
