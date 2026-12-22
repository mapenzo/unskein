"""Parser of the Markdown dialect unskein writes its own reports in.

Only what ``report/markdown.py`` and ``report/untangle.py`` emit is understood:
headings, paragraphs, pipe tables, bullet lists one level deep and, inline,
code spans, bold and italics. It is not a general Markdown parser; anything
else stays literal text.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

_HEADING = re.compile(r"^(#{1,6}) +(.+?)\s*$")
_LIST_ITEM = re.compile(r"^( *)- +(.*)$")
_SEPARATOR_CELL = re.compile(r"^:?-+:?$")
_INLINE = re.compile(
    r"`(?P<code>[^`]+)`"
    r"|\*\*(?P<strong>\S(?:.*?\S)??)\*\*"
    r"|\*(?P<emphasis>[^\s*](?:.*?[^\s*])??)\*"
)
TABLE_EDGE = "|"
CELL_ESCAPE = "\\"
CODE_MARK = "`"


class Align(StrEnum):
    """How a table column is aligned.

    Attributes:
        LEFT: The default, also for a column with no separator cell.
        RIGHT: ``---:``, the columns of numbers.
        CENTER: ``:---:``.
    """

    LEFT = "left"
    RIGHT = "right"
    CENTER = "center"


class SpanKind(StrEnum):
    """What a piece of inline text is.

    Attributes:
        TEXT: Plain text.
        CODE: A code span; its text is literal.
        STRONG: Bold; may hold code spans and italics.
        EMPHASIS: Italics; may hold code spans.
    """

    TEXT = "text"
    CODE = "code"
    STRONG = "strong"
    EMPHASIS = "emphasis"


@dataclass(frozen=True)
class Span:
    """One piece of inline text.

    Attributes:
        kind: What the piece is.
        text: Its literal text, for ``TEXT`` and ``CODE``.
        children: The pieces inside it, for ``STRONG`` and ``EMPHASIS``.
    """

    kind: SpanKind
    text: str = ""
    children: tuple["Span", ...] = ()


@dataclass(frozen=True)
class Heading:
    """A heading.

    Attributes:
        level: From 1 (the report's title) to 6.
        text: Its inline Markdown.
    """

    level: int
    text: str


@dataclass(frozen=True)
class Paragraph:
    """A paragraph.

    Attributes:
        lines: Its lines of inline Markdown, as written.
    """

    lines: tuple[str, ...]


@dataclass(frozen=True)
class Table:
    """A pipe table.

    Attributes:
        header: Inline Markdown of each header cell; empty without a separator row.
        alignments: Alignment of each column of the header.
        rows: Inline Markdown of each cell, row by row.
    """

    header: tuple[str, ...]
    alignments: tuple[Align, ...]
    rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class ListItem:
    """One item of a bullet list.

    Attributes:
        lines: Its lines of inline Markdown; the indented lines under it follow the first.
        children: Inline Markdown of the items nested under it.
    """

    lines: tuple[str, ...]
    children: tuple[str, ...] = ()


@dataclass(frozen=True)
class BulletList:
    """A bullet list.

    Attributes:
        items: Its items, in order.
    """

    items: tuple[ListItem, ...]


Block = Heading | Paragraph | Table | BulletList


def parse_blocks(markdown: str) -> list[Block]:
    """Split a report into its blocks.

    Args:
        markdown: A report as unskein writes it.

    Returns:
        The blocks, in order; text in no known shape becomes paragraphs.
    """
    blocks: list[Block] = []
    lines = markdown.splitlines()
    position = 0
    while position < len(lines):
        line = lines[position]
        heading = _HEADING.match(line)
        if not line.strip():
            position += 1
        elif heading:
            blocks.append(Heading(len(heading.group(1)), heading.group(2)))
            position += 1
        elif line.startswith(TABLE_EDGE):
            end = _run_end(lines, position, _is_table_line)
            blocks.append(_table(lines[position:end]))
            position = end
        elif _LIST_ITEM.match(line):
            end = _run_end(lines, position, _is_list_line)
            blocks.append(_bullet_list(lines[position:end]))
            position = end
        else:
            end = _run_end(lines, position, _is_paragraph_line)
            blocks.append(Paragraph(tuple(text.strip() for text in lines[position:end])))
            position = end
    return blocks


def parse_inline(text: str) -> tuple[Span, ...]:
    """Split inline Markdown into code spans, bold, italics and plain text.

    An asterisk or backtick with no partner stays literal text.

    Args:
        text: Inline Markdown.

    Returns:
        The pieces, in order.
    """
    spans: list[Span] = []
    position = 0
    for match in _INLINE.finditer(text):
        if match.start() > position:
            spans.append(Span(SpanKind.TEXT, text[position : match.start()]))
        if match.group("code") is not None:
            spans.append(Span(SpanKind.CODE, match.group("code")))
        elif match.group("strong") is not None:
            spans.append(Span(SpanKind.STRONG, children=parse_inline(match.group("strong"))))
        else:
            spans.append(Span(SpanKind.EMPHASIS, children=parse_inline(match.group("emphasis"))))
        position = match.end()
    if position < len(text):
        spans.append(Span(SpanKind.TEXT, text[position:]))
    return tuple(spans)


def plain_text(text: str) -> str:
    """Return inline Markdown without its markers, for titles and labels.

    Args:
        text: Inline Markdown.

    Returns:
        The text a reader sees.
    """
    return "".join(_span_text(span) for span in parse_inline(text))


def _span_text(span: Span) -> str:
    """Return the text of a piece, with the pieces inside it.

    Args:
        span: A piece of inline text.

    Returns:
        Its text, markers dropped.
    """
    return span.text + "".join(_span_text(child) for child in span.children)


def _run_end(lines: list[str], start: int, belongs: Callable[[str], bool]) -> int:
    """Return where a run of lines of one block ends.

    Args:
        lines: Every line of the report.
        start: First line of the block.
        belongs: Predicate saying whether a line continues the block.

    Returns:
        The position after the block's last line.
    """
    end = start + 1
    while end < len(lines) and belongs(lines[end]):
        end += 1
    return end


def _is_table_line(line: str) -> bool:
    """Say whether a line is a table row.

    Args:
        line: A line of the report.

    Returns:
        True for a line that starts with a pipe.
    """
    return line.startswith(TABLE_EDGE)


def _is_list_line(line: str) -> bool:
    """Say whether a line continues a bullet list.

    Args:
        line: A line of the report.

    Returns:
        True for an item, nested or not, and for an indented line under an item.
    """
    return bool(line.strip()) and (bool(_LIST_ITEM.match(line)) or line.startswith("  "))


def _is_paragraph_line(line: str) -> bool:
    """Say whether a line continues a paragraph.

    Args:
        line: A line of the report.

    Returns:
        True unless the line is blank or starts another kind of block.
    """
    return bool(line.strip()) and not (
        _HEADING.match(line) or line.startswith(TABLE_EDGE) or _LIST_ITEM.match(line)
    )


def _table(lines: list[str]) -> Table:
    """Build a table from its lines.

    Args:
        lines: The rows, header and separator included when present.

    Returns:
        The table; without a separator row every line is a body row.
    """
    rows = [_split_row(line) for line in lines]
    has_header = len(rows) > 1 and all(_SEPARATOR_CELL.match(cell) for cell in rows[1])
    if not has_header:
        return Table((), (), tuple(rows))
    header = rows[0]
    separators = rows[1] + ("",) * (len(header) - len(rows[1]))
    alignments = tuple(_alignment(cell) for cell in separators[: len(header)])
    return Table(header, alignments, tuple(rows[2:]))


def _alignment(separator: str) -> Align:
    """Read a column's alignment from its separator cell.

    Args:
        separator: A cell such as ``---`` or ``---:``.

    Returns:
        The alignment.
    """
    if separator.endswith(":"):
        return Align.CENTER if separator.startswith(":") else Align.RIGHT
    return Align.LEFT


def _split_row(line: str) -> tuple[str, ...]:
    """Split a table row into its cells.

    A pipe inside a code span or right after a backslash is text, not a cell edge.

    Args:
        line: A table row.

    Returns:
        The cells, trimmed, without the empty ones the edge pipes leave.
    """
    cells: list[str] = []
    current: list[str] = []
    in_code = False
    for character in line.strip():
        if character == TABLE_EDGE and current and current[-1] == CELL_ESCAPE:
            current[-1] = TABLE_EDGE
        elif character == TABLE_EDGE and not in_code:
            cells.append("".join(current).strip())
            current = []
        else:
            in_code = in_code != (character == CODE_MARK)
            current.append(character)
    cells.append("".join(current).strip())
    if cells and not cells[-1]:
        cells.pop()
    return tuple(cells[1:])


def _bullet_list(lines: list[str]) -> BulletList:
    """Build a bullet list from its lines.

    Args:
        lines: Items, nested items and the indented lines under an item; the first is an item.
            A nested item with no item above it counts as an item.

    Returns:
        The list.
    """
    items: list[tuple[list[str], list[str]]] = []
    for line in lines:
        item = _LIST_ITEM.match(line)
        if item and not (item.group(1) and items):
            items.append(([item.group(2)], []))
        elif item:
            items[-1][1].append(item.group(2))
        else:
            items[-1][0].append(line.strip())
    return BulletList(tuple(ListItem(tuple(text), tuple(children)) for text, children in items))
