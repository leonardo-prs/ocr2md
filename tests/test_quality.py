"""Page checks: skipped text, repetition loops, broken tables, cleanup."""
from ocr2md.quality import assess, clean, normalize_words

LAYER = " ".join(
    f"Paragraph {i} explains scheduling theory with periodic tasks and deadlines number {100 + i}."
    for i in range(20)
)
FULL = "\n\n".join(
    f"Paragraph {i} explains *scheduling theory* with periodic tasks and deadlines number {100 + i}."
    for i in range(20)
)


def test_complete_transcription_passes():
    a = assess(FULL, LAYER)
    assert a.coverage and a.coverage > 0.95 and not a.severe


def test_skipped_text_is_severe():
    half = "\n\n".join(FULL.split("\n\n")[:8])
    a = assess(half, LAYER)
    assert a.severe and a.coverage < 0.75
    assert any("coverage" in i for i in a.issues)


def test_latex_and_text_layer_forms_compare_equal():
    assert normalize_words(r"$D_i$ and $\tau_{i}$ with $f_{\mathrm{HCLK}}$") == \
        normalize_words("Di and τi with fHCLK")
    assert normalize_words("trans-\nfer three-processor") == normalize_words("transfer threeprocessor")


def test_repetition_loop_is_severe():
    looped = "Intro text here.\n\n" + "\n".join(["| 1 | foo bar baz | 2 |"] * 40)
    assert assess(looped).severe


def test_dot_leaders_are_not_a_loop():
    toc = "\n".join(f"Table {i}. Electrical characteristic number {i} . . . . . . . . . . . . {i + 10}"
                    for i in range(40))
    assert not assess(toc).severe


def test_table_column_mismatch_is_reported():
    a = assess("| a | b |\n|---|---|\n| 1 | 2 | 3 |")
    assert any("table" in i for i in a.issues) and not a.severe


def test_truncation_is_severe():
    assert assess("text", truncated=True).severe


def test_clean_strips_wrappers():
    assert clean("```markdown\n# Title\n\ntext\n```") == "# Title\n\ntext"
    assert clean("Here is the transcription:\n\n# Title") == "# Title"
    assert clean("# Title\n\n```python\nx = 1\n```") == "# Title\n\n```python\nx = 1\n```"
