from unskein.report.markup import (
    Align,
    BulletList,
    Heading,
    ListItem,
    Paragraph,
    Span,
    SpanKind,
    Table,
    parse_blocks,
    parse_inline,
    plain_text,
)


def test_headings_keep_their_level_and_inline_markdown() -> None:
    blocks = parse_blocks("# Analysis of demo\n\n### Orphan module (2)\n")

    assert blocks == [Heading(1, "Analysis of demo"), Heading(3, "Orphan module (2)")]


def test_consecutive_lines_are_one_paragraph_with_its_lines() -> None:
    blocks = parse_blocks("3 modules.\nMost coupled module: `app.a`.\n\nNext.\n")

    assert blocks == [
        Paragraph(("3 modules.", "Most coupled module: `app.a`.")),
        Paragraph(("Next.",)),
    ]


def test_table_reads_header_alignment_and_rows() -> None:
    blocks = parse_blocks("| Module | Ca |\n|---|---:|\n| `app.a` | 1 |\n| `app.b` | 2 |\n")

    assert blocks == [
        Table(
            header=("Module", "Ca"),
            alignments=(Align.LEFT, Align.RIGHT),
            rows=(("`app.a`", "1"), ("`app.b`", "2")),
        )
    ]


def test_table_without_separator_row_has_no_header() -> None:
    (table,) = parse_blocks("| a | b |\n| c | d |\n")

    assert isinstance(table, Table)
    assert table.header == ()
    assert table.rows == (("a", "b"), ("c", "d"))


def test_pipe_inside_a_code_span_or_escaped_is_not_a_cell_edge() -> None:
    (table,) = parse_blocks("| Option | Type |\n|---|---|\n| low\\|high | `int | None` |\n")

    assert isinstance(table, Table)
    assert table.rows == (("low|high", "`int | None`"),)


def test_empty_cells_are_kept() -> None:
    (table,) = parse_blocks("| a | b | c |\n|---|---|---|\n| 1 |  | 3 |\n| 1 | 2 | |\n")

    assert isinstance(table, Table)
    assert table.rows == (("1", "", "3"), ("1", "2", ""))


def test_list_keeps_nested_items_under_their_item() -> None:
    markdown = (
        "- `app.types` (2 statements)\n  - `app/a.py:1`: remove\n  - `app/b.py:1`: keep\n- `x`\n"
    )

    assert parse_blocks(markdown) == [
        BulletList(
            (
                ListItem(
                    ("`app.types` (2 statements)",), ("`app/a.py:1`: remove", "`app/b.py:1`: keep")
                ),
                ListItem(("`x`",)),
            )
        )
    ]


def test_indented_lines_under_an_item_belong_to_it() -> None:
    markdown = (
        "- **[high] God module** — `app.core`\n  It does everything.\n"
        "  *Recommendation:* Split it.\n"
    )

    (bullets,) = parse_blocks(markdown)

    assert bullets == BulletList(
        (
            ListItem(
                (
                    "**[high] God module** — `app.core`",
                    "It does everything.",
                    "*Recommendation:* Split it.",
                )
            ),
        )
    )


def test_nested_item_with_no_item_above_counts_as_an_item() -> None:
    assert parse_blocks("  - alone\n") == [BulletList((ListItem(("alone",)),))]


def test_blocks_need_no_blank_line_between_them() -> None:
    blocks = parse_blocks("## Title\nText.\n- item\n| a |\n|---|\n| 1 |\n")

    assert [type(block) for block in blocks] == [Heading, Paragraph, BulletList, Table]


def test_inline_splits_code_bold_and_italics() -> None:
    spans = parse_inline("*Fix:* use `a.b` and **never `c`**.")

    assert spans == (
        Span(SpanKind.EMPHASIS, children=(Span(SpanKind.TEXT, "Fix:"),)),
        Span(SpanKind.TEXT, " use "),
        Span(SpanKind.CODE, "a.b"),
        Span(SpanKind.TEXT, " and "),
        Span(
            SpanKind.STRONG,
            children=(Span(SpanKind.TEXT, "never "), Span(SpanKind.CODE, "c")),
        ),
        Span(SpanKind.TEXT, "."),
    )


def test_asterisk_inside_a_code_span_is_literal() -> None:
    assert parse_inline("`from x import *` and `from y import *`") == (
        Span(SpanKind.CODE, "from x import *"),
        Span(SpanKind.TEXT, " and "),
        Span(SpanKind.CODE, "from y import *"),
    )


def test_two_bold_runs_on_a_line_stay_separate() -> None:
    kinds = [span.kind for span in parse_inline("**a** b **c**")]

    assert kinds == [SpanKind.STRONG, SpanKind.TEXT, SpanKind.STRONG]


def test_unpaired_markers_stay_text() -> None:
    assert parse_inline("2 * 3 and a ` alone") == (Span(SpanKind.TEXT, "2 * 3 and a ` alone"),)


def test_plain_text_drops_the_markers() -> None:
    assert plain_text("Analysis of **my** `proj`") == "Analysis of my proj"
