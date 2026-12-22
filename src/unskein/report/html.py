"""Self-contained HTML pages for unskein's reports: one per report and an index.

Formatting only. Everything that comes from a report (module names, paths,
anything the analyzed code or a model wrote) is escaped; a page loads nothing
from outside itself and its content policy forbids scripts.
"""

from dataclasses import dataclass
from html import escape
from urllib.parse import quote

from unskein import __version__
from unskein.i18n import Lang, t
from unskein.report.markup import (
    Align,
    Block,
    Heading,
    ListItem,
    Paragraph,
    Span,
    SpanKind,
    Table,
    parse_inline,
)

INDEX_NAME = "index.html"
NOT_REPORTED = "—"
CONTENT_POLICY = "default-src 'none'; style-src 'unsafe-inline'"
_SPAN_TAGS = {SpanKind.CODE: "code", SpanKind.STRONG: "strong", SpanKind.EMPHASIS: "em"}
STYLE = """\
:root {
  color-scheme: light dark;
  --text: #1c2024; --muted: #5b6470; --page: #ffffff; --panel: #f3f5f7; --line: #d5dae0;
  --link: #0b57a4;
}
@media (prefers-color-scheme: dark) {
  :root {
    --text: #e4e7ea; --muted: #9aa4af; --page: #14171a; --panel: #1e2327; --line: #353c44;
    --link: #8ab8f0;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; text-size-adjust: 100%; }
body {
  margin: 0 auto; padding: 1.25rem 1rem 3rem; max-width: 62rem;
  font: 1rem/1.55 system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
  color: var(--text); background: var(--page);
}
h1, h2, h3, h4, h5, h6 { line-height: 1.25; margin: 2rem 0 0.6rem; }
h1 { font-size: 1.65rem; margin-top: 1rem; }
h2 { font-size: 1.3rem; padding-bottom: 0.25rem; border-bottom: 1px solid var(--line); }
h3 { font-size: 1.08rem; }
h4, h5, h6 { font-size: 1rem; }
p, ul { margin: 0.6rem 0; }
ul { padding-left: 1.3rem; }
li { margin: 0.2rem 0; }
a { color: var(--link); }
code {
  font: 0.9em ui-monospace, "Cascadia Mono", Consolas, Menlo, monospace;
  background: var(--panel); border-radius: 3px; padding: 0.08em 0.3em;
  overflow-wrap: anywhere;
}
.table-scroll { overflow-x: auto; margin: 0.8rem 0; border: 1px solid var(--line); }
table { border-collapse: collapse; width: 100%; font-size: 0.94rem; }
th, td { padding: 0.4rem 0.7rem; border-bottom: 1px solid var(--line); vertical-align: top; }
th { text-align: left; background: var(--panel); white-space: nowrap; }
tr:last-child td { border-bottom: 0; }
td code { white-space: nowrap; }
.right { text-align: right; font-variant-numeric: tabular-nums; }
.center { text-align: center; }
nav { display: flex; flex-wrap: wrap; gap: 0.3rem 1.2rem; font-size: 0.94rem; }
nav, footer { color: var(--muted); }
nav { padding-bottom: 0.7rem; border-bottom: 1px solid var(--line); }
footer { margin-top: 2.5rem; padding-top: 0.7rem; border-top: 1px solid var(--line);
  font-size: 0.85rem; }
@media print { nav { display: none; } .table-scroll { overflow: visible; border: 0; } }
"""


@dataclass(frozen=True)
class Link:
    """A link to another page of the same folder.

    Attributes:
        file_name: Name of the page's file, as it is on disk.
        label: Plain text of the link.
    """

    file_name: str
    label: str


@dataclass(frozen=True)
class ReportPage:
    """Everything one report's page is rendered from.

    Attributes:
        title: Plain-text title of the report.
        source_name: File name of the Markdown report.
        blocks: The report's blocks.
        previous: The report before it in the index, or None.
        following: The report after it in the index, or None.
    """

    title: str
    source_name: str
    blocks: tuple[Block, ...]
    previous: Link | None = None
    following: Link | None = None


@dataclass(frozen=True)
class IndexEntry:
    """One report in the index.

    Attributes:
        link: Its page, labeled with the report's title.
        source_name: File name of the Markdown report.
        figures: Label and value, as inline Markdown, of each headline figure it reports.
    """

    link: Link
    source_name: str
    figures: tuple[tuple[str, str], ...] = ()


def render_inline(text: str) -> str:
    """Render inline Markdown as HTML.

    Args:
        text: Inline Markdown from a report.

    Returns:
        HTML with every character of the text escaped.
    """
    return "".join(_span(span) for span in parse_inline(text))


def render_blocks(blocks: tuple[Block, ...]) -> str:
    """Render a report's blocks as HTML.

    Args:
        blocks: Blocks of a report.

    Returns:
        One HTML element per line, in order.
    """
    return "\n".join(_block(block) for block in blocks)


def render_report_page(page: ReportPage, lang: Lang) -> str:
    """Render one report as a complete HTML document.

    Args:
        page: The report and its neighbors.
        lang: Language of the navigation and the footer.

    Returns:
        The document.
    """
    links = [_anchor(Link(INDEX_NAME, t("html.nav.index", lang)))]
    if page.previous:
        label = t("html.nav.previous", lang, title=page.previous.label)
        links.append(_anchor(Link(page.previous.file_name, label), rel="prev"))
    if page.following:
        label = t("html.nav.next", lang, title=page.following.label)
        links.append(_anchor(Link(page.following.file_name, label), rel="next"))
    opening = f'<nav aria-label="{escape(t("html.nav", lang))}">'
    navigation = "\n".join([opening, *links, "</nav>"])
    footer = t("html.footer", lang, version=__version__, source=page.source_name)
    body = [navigation, "<main>", render_blocks(page.blocks), "</main>", _footer(footer)]
    return _document(page.title, "\n".join(body), lang)


def render_index_page(entries: tuple[IndexEntry, ...], lang: Lang) -> str:
    """Render the index: the headline figures of each report, then every report.

    Args:
        entries: The reports, in the order to list them.
        lang: Language of the page's own text.

    Returns:
        The document.
    """
    title = t("html.index_title", lang)
    body = ["<main>", f"<h1>{escape(title)}</h1>", f"<p>{escape(t('html.index_intro', lang))}</p>"]
    if any(entry.figures for entry in entries):
        body += [f"<h2>{escape(t('html.headline', lang))}</h2>", _headline_table(entries, lang)]
    body += [f"<h2>{escape(t('html.all_reports', lang))}</h2>", "<ul>"]
    body += [
        f"<li>{_anchor(entry.link)} — <code>{escape(entry.source_name)}</code></li>"
        for entry in entries
    ]
    footer = t("html.index_footer", lang, version=__version__)
    body += ["</ul>", "</main>", _footer(footer)]
    return _document(title, "\n".join(body), lang)


def _document(title: str, body: str, lang: Lang) -> str:
    """Wrap a page's body in the HTML document every page shares.

    Args:
        title: Plain-text title of the page.
        body: HTML of the body, already escaped.
        lang: Language declared for the page.

    Returns:
        The document, ending with a newline.
    """
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{lang}">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{CONTENT_POLICY}">\n'
        f'<meta name="generator" content="unskein {escape(__version__)}">\n'
        f"<title>{escape(title)}</title>\n"
        f"<style>\n{STYLE}</style>\n"
        "</head>\n"
        f"<body>\n{body}\n</body>\n"
        "</html>\n"
    )


def _footer(text: str) -> str:
    """Render the footer of a page.

    Args:
        text: Plain text of the footer.

    Returns:
        The footer element.
    """
    return f"<footer>{escape(text)}</footer>"


def _anchor(link: Link, rel: str | None = None) -> str:
    """Render a link to a page of the same folder.

    Args:
        link: The page and the link's text.
        rel: Relation of the page to this one, such as ``prev``.

    Returns:
        The anchor element; the file name is percent-encoded, so it cannot name a scheme.
    """
    relation = f' rel="{rel}"' if rel else ""
    return f'<a href="{escape(quote(link.file_name))}"{relation}>{escape(link.label)}</a>'


def _span(span: Span) -> str:
    """Render one piece of inline text.

    Args:
        span: The piece.

    Returns:
        Its HTML.
    """
    if span.kind is SpanKind.TEXT:
        return escape(span.text)
    tag = _SPAN_TAGS[span.kind]
    inner = escape(span.text) + "".join(_span(child) for child in span.children)
    return f"<{tag}>{inner}</{tag}>"


def _block(block: Block) -> str:
    """Render one block.

    Args:
        block: The block.

    Returns:
        Its HTML element.
    """
    if isinstance(block, Heading):
        return f"<h{block.level}>{render_inline(block.text)}</h{block.level}>"
    if isinstance(block, Paragraph):
        return f"<p>{_lines(block.lines)}</p>"
    if isinstance(block, Table):
        header = tuple(render_inline(cell) for cell in block.header)
        rows = tuple(tuple(render_inline(cell) for cell in row) for row in block.rows)
        return _table(header, block.alignments, rows)
    return "<ul>\n" + "\n".join(_list_item(item) for item in block.items) + "\n</ul>"


def _lines(lines: tuple[str, ...]) -> str:
    """Render the lines of a paragraph or a list item, keeping each on its own line.

    Args:
        lines: Lines of inline Markdown.

    Returns:
        Their HTML, joined with line breaks.
    """
    return "<br>\n".join(render_inline(line) for line in lines)


def _list_item(item: ListItem) -> str:
    """Render a list item with the items nested under it.

    Args:
        item: The item.

    Returns:
        Its ``li`` element.
    """
    nested = ""
    if item.children:
        children = "\n".join(f"<li>{render_inline(child)}</li>" for child in item.children)
        nested = f"\n<ul>\n{children}\n</ul>\n"
    return f"<li>{_lines(item.lines)}{nested}</li>"


def _table(
    header: tuple[str, ...], alignments: tuple[Align, ...], rows: tuple[tuple[str, ...], ...]
) -> str:
    """Render a table inside a container that scrolls sideways by itself.

    Args:
        header: HTML of each header cell; empty for a table with no header.
        alignments: Alignment of each column; columns beyond them align left.
        rows: HTML of each cell, row by row.

    Returns:
        The container with the table.
    """
    lines = ['<div class="table-scroll">', "<table>"]
    if header:
        lines += ["<thead>", _table_row(header, alignments, "th"), "</thead>"]
    lines += ["<tbody>", *(_table_row(row, alignments, "td") for row in rows), "</tbody>"]
    return "\n".join([*lines, "</table>", "</div>"])


def _table_row(cells: tuple[str, ...], alignments: tuple[Align, ...], tag: str) -> str:
    """Render one table row.

    Args:
        cells: HTML of each cell.
        alignments: Alignment of each column.
        tag: ``th`` or ``td``.

    Returns:
        The ``tr`` element.
    """
    rendered = []
    for column, cell in enumerate(cells):
        align = alignments[column] if column < len(alignments) else Align.LEFT
        attribute = "" if align is Align.LEFT else f' class="{align}"'
        rendered.append(f"<{tag}{attribute}>{cell}</{tag}>")
    return "<tr>" + "".join(rendered) + "</tr>"


def _headline_table(entries: tuple[IndexEntry, ...], lang: Lang) -> str:
    """Render the table of headline figures, one row per report that has any.

    A column per figure label, in the order the reports first name them; a
    report that lacks a figure shows ``NOT_REPORTED`` there.

    Args:
        entries: The reports.
        lang: Language of the first column's heading.

    Returns:
        The table in its container.
    """
    labels: list[str] = []
    for entry in entries:
        for label, _ in entry.figures:
            if label not in labels:
                labels.append(label)
    header = (escape(t("html.report", lang)), *(render_inline(label) for label in labels))
    rows = []
    for entry in entries:
        if not entry.figures:
            continue
        figures = dict(entry.figures)
        values = (
            render_inline(figures[label]) if label in figures else NOT_REPORTED for label in labels
        )
        rows.append((_anchor(entry.link), *values))
    alignments = (Align.LEFT, *(Align.RIGHT for _ in labels))
    return _table(header, alignments, tuple(rows))
