# -*- coding: utf-8 -*-
"""The example photos that come with the program: used when a job has no photos of its own, named like the job's own, credited."""
import types

import numpy as np
from PIL import Image

from lensrestore import names as NM
from lensrestore import report as RP
from lensrestore import whole as WH

EXAMPLES = ["elephant.jpg", "library.jpg", "lion.jpg", "manhattan.jpg", "office.jpg"]


def test_the_program_carries_five_credited_example_photos():
    d = NM.example_pictures_dir()
    assert sorted(q.name for q in d.iterdir() if q.suffix.lower() in NM.PICTURE_TYPES) == EXAMPLES
    for name in EXAMPLES:
        credit = RP.photo_note(d / name)
        assert "CC BY-SA 4.0" in credit and "Wikimedia Commons" in credit and "https://commons.wikimedia.org/wiki/File:" in credit
    assert len(EXAMPLES) <= NM.MAX_PICTURES


def test_a_job_without_photos_takes_the_examples(tmp_path, monkeypatch):
    monkeypatch.setenv(NM.EXAMPLE_PICTURES_OFF, "1")
    (tmp_path / "pictures").mkdir()
    (tmp_path / "pictures" / "README.txt").write_text("not a photo", encoding="utf-8")      # the template's note is not a photo
    got = NM.list_pictures(tmp_path)
    assert [q["name"] for q in got] == EXAMPLES and all(q["example"] for q in got)
    assert [q["rel"] for q in got] == ["pictures/" + n for n in EXAMPLES]
    assert NM.picture_path(tmp_path, "pictures/library.jpg") == NM.example_pictures_dir() / "library.jpg"
    for bad in ("pictures/../README.md", "pictures/..\\README.md", "pictures/README.txt", "pictures/nothing.jpg", "other/library.jpg",
                "pictures/", "pictures/..", "library.jpg"):
        assert NM.picture_path(tmp_path, bad) is None
    job = types.SimpleNamespace(path=tmp_path / "job.yaml")
    assert WH.picture_file(job, "picture:pictures/lion.jpg") == (NM.example_pictures_dir() / "lion.jpg").resolve()


def test_own_photos_win_and_the_examples_can_be_turned_off(tmp_path, monkeypatch):
    monkeypatch.setenv(NM.EXAMPLE_PICTURES_OFF, "1")
    (tmp_path / "pictures").mkdir()
    Image.fromarray(np.zeros((8, 8, 3), np.uint8)).save(tmp_path / "pictures" / "mine.png")
    got = NM.list_pictures(tmp_path)
    assert [q["name"] for q in got] == ["mine.png"] and not got[0]["example"]
    assert NM.picture_path(tmp_path, "pictures/library.jpg") is None
    monkeypatch.setenv(NM.EXAMPLE_PICTURES_OFF, "0")
    assert NM.list_pictures(tmp_path / "elsewhere") == []


def test_a_credit_written_in_the_korean_code_page_is_shown(tmp_path):
    photo = tmp_path / "street.jpg"
    photo.write_bytes(b"")
    (tmp_path / "street.jpg.txt").write_bytes("찍은 사람 홍길동, CC BY 4.0".encode("cp949"))
    assert RP.photo_note(photo) == "찍은 사람 홍길동, CC BY 4.0"


def test_the_report_may_be_shown_inside_the_page_only():
    from lensrestore.ui import server as SV
    src = open(SV.__file__, encoding="utf-8").read()
    assert "frame-ancestors 'self'" in src and 'extra["X-Frame-Options"] = "SAMEORIGIN"' in src
    assert "sandbox allow-scripts" in SV.REPORT_CSP and "allow-same-origin" not in SV.REPORT_CSP   # the framed report stays walled off
    assert "frame-ancestors 'none'" in src                                                              # the page itself is never framed
