"""Page stitching: paragraphs and tables split by page breaks, running heads."""
from ocr2md.assembler import assemble
from ocr2md.models import PageResult


def pages(*contents):
    return [PageResult(page_num=i, content=c) for i, c in enumerate(contents, start=1)]


def test_paragraph_cut_by_page_break_is_joined():
    md = assemble(pages("Intro.\n\nThe scheduler picks the", "task with the earliest deadline.\n\nNext."))
    assert "The scheduler picks the task with the earliest deadline." in md
    assert md.index("earliest deadline.") < md.index("<!-- page 2 -->") < md.index("Next.")


def test_hyphenated_word_across_pages_is_joined():
    md = assemble(pages("A long trans-", "fer of data."))
    assert "A long transfer of data." in md


def test_finished_sentence_is_not_joined():
    md = assemble(pages("First page ends here.", "Second page starts."))
    assert "here.\n\n<!-- page 2 -->\n\nSecond" in md


def test_heading_on_next_page_is_not_joined():
    md = assemble(pages("text without a period", "# Chapter 2"))
    assert "<!-- page 2 -->\n\n# Chapter 2" in md


def test_paragraph_continues_after_floated_figure():
    md = assemble(pages(
        "By analyzing the",
        "[DIAGRAM: a timeline]\n\n**Figure 4.2** Schedule.\n\nfrequencies, we see that it works.",
    ))
    assert "By analyzing the frequencies, we see that it works." in md
    assert md.index("works.") < md.index("[DIAGRAM")


def test_table_continued_on_next_page_is_merged():
    md = assemble(pages(
        "| a | b |\n|---|---|\n| 1 | 2 |",
        "| a | b |\n|---|---|\n| 3 | 4 |",
    ))
    assert "| 1 | 2 |\n| 3 | 4 |" in md
    assert md.count("| a | b |") == 1


def test_table_continuation_without_header_keeps_first_row():
    md = assemble(pages(
        "| a | b |\n|---|---|\n| 1 | 2 |",
        "| 3 | 4 |\n|---|---|\n| 5 | 6 |",
    ))
    assert "| 1 | 2 |\n| 3 | 4 |\n| 5 | 6 |" in md


def test_running_heads_kept_by_the_model_are_removed():
    contents = [f"*Periodic Task Scheduling*\n\nBody of page {i}.\n\n{80 + i}" for i in range(6)]
    md = assemble(pages(*contents))
    assert "Periodic Task Scheduling" not in md
    assert all(f"Body of page {i}." in md for i in range(6))
    assert "\n85\n" not in md


def test_code_block_blank_lines_survive():
    md = assemble(pages("```\na\n\n\n\nb\n```"))
    assert "a\n\n\n\nb" in md


def test_toc_anchors_are_unique():
    md = assemble(pages("# Intro\n\ntext.", "# Intro\n\nmore."), toc=True)
    assert "(#intro)" in md and "(#intro-1)" in md


def test_paragraph_continues_past_footnotes_of_previous_page():
    md = assemble(pages(
        "The proof is optimal² and the bound",
        "holds for every task set.",
    ))
    assert "the bound holds for every task set." in md
    md = assemble(pages(
        "The proof is optimal² and the bound\n\n---\n\n²See [LW82] for details.",
        "holds for every task set.",
    ))
    assert "the bound holds for every task set." in md
    assert md.index("every task set.") < md.index("²See [LW82]")


def test_thematic_break_without_footnotes_blocks_join():
    md = assemble(pages("A paragraph that ends without a period\n\n---\n\nAnother part", "continues here."))
    assert "Another part continues here." in md
