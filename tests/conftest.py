import pymupdf
import pytest


@pytest.fixture
def sample_pdf(tmp_path):
    """A 6-page PDF whose pages each carry their own number, plus a '---' rule."""
    path = tmp_path / "sample.pdf"
    doc = pymupdf.open()
    for i in range(1, 7):
        page = doc.new_page(width=595, height=842)
        page.insert_text((50, 80), f"Capitulo {i}: Analise do Trimestre {i}", fontsize=16)
        page.insert_text((50, 120), f"Receita liquida: R$ {1000 * i},00", fontsize=11)
        page.insert_text((50, 160), "---", fontsize=10)
        page.insert_text((50, 180), f"Nota {i}: dados preliminares.", fontsize=9)
    doc.save(path)
    doc.close()
    return path
