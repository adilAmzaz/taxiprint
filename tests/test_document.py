import sys
from pathlib import Path

import pymupdf
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.document import PrintJob, compute_price, prepare_job  # noqa: E402


@pytest.mark.parametrize("pages,price", [(0, 0.0), (1, 0.50), (2, 0.70),
                                         (5, 1.30), (10, 2.30)])
def test_price(pages, price):
    assert compute_price(pages) == price


def _make_pdf(path, texts):
    doc = pymupdf.open()
    for t in texts:
        page = doc.new_page()
        if t:
            page.insert_text((72, 72), t, fontsize=24)
    doc.save(path)


def test_blank_pages_removed(tmp_path):
    src = tmp_path / "doc.pdf"
    _make_pdf(src, ["Page one", "", "Page three", ""])
    job = prepare_job(PrintJob(src, "Gmail", "a@b.c"), tmp_path / "work")
    assert job.total_pages == 4
    assert job.blank_pages == [2, 4]
    assert job.pages_to_print == 2
    assert job.price == 0.70
    assert pymupdf.open(job.pdf_path).page_count == 2


def test_all_blank_is_skipped(tmp_path):
    src = tmp_path / "empty.pdf"
    _make_pdf(src, ["", ""])
    job = prepare_job(PrintJob(src, "Gmail", "x"), tmp_path / "work")
    assert job.status == "Skipped" and job.price == 0.0


def test_jpeg_to_pdf(tmp_path):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (800, 1100), "white")
    ImageDraw.Draw(img).rectangle([100, 100, 700, 500], fill="black")
    src = tmp_path / "photo.jpg"
    img.save(src)
    job = prepare_job(PrintJob(src, "WhatsApp", "+33600000000"), tmp_path / "work")
    assert job.error == ""
    assert job.total_pages == 1 and job.blank_pages == []
    assert job.price == 0.50


def test_single_small_word_is_not_blank(tmp_path):
    src = tmp_path / "small.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Hi", fontsize=8)
    doc.new_page()
    doc.save(src)
    job = prepare_job(PrintJob(src, "Gmail", "x"), tmp_path / "work")
    assert job.blank_pages == [2]


def test_scanned_page_with_small_mark_not_blank(tmp_path):
    from PIL import Image, ImageDraw
    img = Image.new("L", (1240, 1754), 250)          # light grey "scanner" page
    ImageDraw.Draw(img).text((100, 100), "signature", fill=0)
    src = tmp_path / "scan.png"
    img.save(src)
    job = prepare_job(PrintJob(src, "WhatsApp", "x"), tmp_path / "work")
    assert job.blank_pages == []


def test_noisy_blank_scan_is_blank(tmp_path):
    import random
    from PIL import Image
    img = Image.new("L", (1240, 1754), 245)
    px = img.load()
    for _ in range(20):                               # a few dust specks
        px[random.randrange(1240), random.randrange(1754)] = 0
    src = tmp_path / "blank_scan.jpg"
    img.save(src)
    job = prepare_job(PrintJob(src, "WhatsApp", "x"), tmp_path / "work")
    assert job.status == "Skipped"
