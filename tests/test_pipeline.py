"""Pipeline behaviour with a fake page converter: resume, fatal aborts, render errors, batches."""
import pymupdf
import pytest

import ocr2md.api as api
from ocr2md import settings
from ocr2md.converter import FatalAPIError
from ocr2md.models import PageResult


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "cache_dir", lambda: tmp_path / "cache")


def fake_llm(monkeypatch, calls, fail_once=frozenset(), fatal_on=None):
    seen = set()

    async def fake(run, page_num, page, info):
        calls.append(page_num)
        if fatal_on == page_num:
            raise FatalAPIError("fake 401")
        if page_num in fail_once and page_num not in seen:
            seen.add(page_num)
            return PageResult(page_num=page_num, failed=True, error="transient",
                              content=f"<!-- CONVERSION_FAILED page {page_num} -->")
        return PageResult(page_num=page_num, content=f"Pagina {page_num}.\n\n---\n\nNota {page_num}.")

    monkeypatch.setattr(api, "_convert_one", fake)


def options(**kw):
    return api.resolve_options(api_key="fake", config={}, **kw)


def run(inputs, **kw):
    return api.convert_many_sync(inputs, show_progress=False, _options=options(**kw))


def test_failed_page_is_retried_on_the_next_run(sample_pdf, monkeypatch, tmp_path):
    calls = []
    fake_llm(monkeypatch, calls, fail_once={2})
    doc = run([sample_pdf], pages="1-4")[0]
    assert doc.failed_pages == [2]
    assert list((tmp_path / "cache" / "partials").glob("*.jsonl")), "progress is kept after a failure"
    assert "---" in doc.markdown, "text containing '---' must not be dropped"

    calls.clear()
    doc = run([sample_pdf], pages="1-4")[0]
    assert doc.failed_pages == [] and calls == [2], "only the failed page is redone"
    assert not list((tmp_path / "cache" / "partials").glob("*.jsonl")), "progress is removed after a clean run"
    assert all(f"Nota {n}." in doc.markdown for n in range(1, 5))


def test_fresh_ignores_saved_progress(sample_pdf, monkeypatch):
    calls = []
    fake_llm(monkeypatch, calls, fail_once={2})
    run([sample_pdf], pages="1-3")
    calls.clear()
    run([sample_pdf], pages="1-3", fresh=True)
    assert sorted(calls) == [1, 2, 3]


def test_fatal_error_aborts_and_the_next_run_redoes_only_missing_pages(sample_pdf, monkeypatch):
    calls = []
    fake_llm(monkeypatch, calls, fatal_on=3)
    with pytest.raises(FatalAPIError):
        run([sample_pdf])
    done = set(calls) - {3}
    calls.clear()
    fake_llm(monkeypatch, calls)
    doc = run([sample_pdf])
    assert doc[0].failed_pages == []
    assert set(calls) <= {1, 2, 3, 4, 5, 6} - done | {3}
    assert 3 in calls


def test_several_documents_share_one_run(sample_pdf, tmp_path, monkeypatch):
    other = tmp_path / "other.pdf"
    d = pymupdf.open()
    d.new_page().insert_text((50, 80), "Outro documento", fontsize=14)
    d.save(other)
    calls = []
    fake_llm(monkeypatch, calls)
    docs = run([sample_pdf, other], pages="1-2")
    assert [len(x.pages) for x in docs] == [2, 1]
    assert docs[1].source.endswith("other.pdf")


def test_images_merge_into_one_document_and_a_bad_input_fails_alone(tmp_path, monkeypatch):
    pngs = []
    for i in range(1, 3):
        page = pymupdf.open().new_page(width=200, height=100)
        page.insert_text((10, 50), f"Pagina {i}", fontsize=14)
        path = tmp_path / f"p{i}.png"
        path.write_bytes(page.get_pixmap(dpi=72).tobytes("png"))
        pngs.append(path)
    broken = tmp_path / "p3.png"
    broken.write_bytes(b"not an image")
    calls = []
    fake_llm(monkeypatch, calls)
    bad, good = run([pngs + [broken], pngs])  # one unreadable input fails alone
    assert bad.error or bad.failed_pages == [3]
    doc = good
    assert [p.page_num for p in doc.pages] == [1, 2] and sorted(calls) == [1, 1, 2, 2]


def test_single_image_has_no_page_marker(tmp_path, monkeypatch):
    page = pymupdf.open().new_page(width=200, height=100)
    page.insert_text((10, 50), "Imagem", fontsize=14)
    path = tmp_path / "one.png"
    path.write_bytes(page.get_pixmap(dpi=72).tobytes("png"))
    fake_llm(monkeypatch, [])
    doc = run([path])[0]
    assert not doc.markdown.startswith("<!--")


def test_estimate_needs_no_key(sample_pdf):
    rows = api.estimate([sample_pdf], _options=api.resolve_options(config={}, need_key=False))
    assert rows[0]["pages"] == 6 and rows[0]["kinds"] == {"digital": 6}
    assert rows[0]["est_cost_usd"] is not None and rows[0]["est_input_tokens"] > 6 * 2000


def test_text_only_model_is_refused():
    with pytest.raises(settings.ConfigError, match="does not accept images"):
        api.resolve_options(config={}, model="cat-jam-free", need_key=False)


def test_bad_page_range_is_a_clear_error(sample_pdf):
    with pytest.raises(ValueError, match="Bad page range"):
        run([sample_pdf], pages="1-x")
