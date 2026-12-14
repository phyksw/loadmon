# -*- coding: utf-8 -*-
"""The comparison report: the photos of a job, the measurements it shows (the transfer against the target lens picture as the
judge reads it, the slanted-edge MTF on the edges of the edge scene, the share of fine detail), the page itself (one file that
asks for nothing, Korean words, no special dashes), and how the page server offers photos and serves the report."""
import html
import json
import math
import re
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from scipy import ndimage as ndi
from scipy.special import ndtr

from lensrestore import names as NM
from lensrestore import pipeline as P
from lensrestore import report as R
from lensrestore.engine.judge import spec_check as SC
from lensrestore.ui import framedata as FD
from lensrestore.ui import server as UI
from lensrestore.ui import viewdata as VD
from test_ui import KEY, call, make_job, srv  # noqa: F401  (srv is the fixture of the page tests)
from test_ui_live import work  # noqa: F401  (a work folder with two test places)

N, M = 128, 16                     # the score box of the made-up run, and the margin of its windows


def square(n, centre, side, angle_deg, sigma, lo=0.1, hi=0.8):
    """a bright square turned by angle_deg on a dark ground, its edges blurred by a Gaussian of sigma pixels"""
    y, x = np.mgrid[0:n, 0:n].astype(np.float64)
    a = math.radians(angle_deg)
    u = (x - centre[0]) * math.cos(a) + (y - centre[1]) * math.sin(a)
    v = -(x - centre[0]) * math.sin(a) + (y - centre[1]) * math.cos(a)
    h = side / 2.0
    return lo + (hi - lo) * ndtr((h - u) / sigma) * ndtr((h + u) / sigma) * ndtr((h - v) / sigma) * ndtr((h + v) / sigma)


def gauss_mtf(f, sigma):
    return math.exp(-2.0 * math.pi ** 2 * sigma ** 2 * f ** 2)


# ----------------------------------------------------------------------------------------------------------- the photos
def test_the_photos_of_a_job_are_the_readable_files_of_its_folder_by_name(tmp_path):
    assert NM.list_pictures(tmp_path) == []
    d = tmp_path / NM.PICTURES_DIR
    d.mkdir()
    for n in ("b.png", "A.jpg", "d.JPEG", "c.txt", "README.txt", "e.webp"):
        (d / n).write_bytes(b"x")
    (d / "f.png").mkdir()
    got = NM.list_pictures(tmp_path)
    assert [q["name"] for q in got] == ["A.jpg", "b.png", "d.JPEG", "e.webp"]
    assert got[0]["rel"] == "pictures/A.jpg" and got[0]["path"] == d / "A.jpg"
    assert [q["name"] for q in NM.list_pictures(tmp_path, limit=2)] == ["A.jpg", "b.png"]


def test_a_photo_is_named_by_its_content(tmp_path):
    job = SimpleNamespace(path=tmp_path / "job.yaml")
    d = tmp_path / "pictures"
    d.mkdir()
    for i, n in enumerate(("A Street 01.png", "b.png", "c.png", "d.png", "e.png", "f.png", "g.png")):
        Image.new("RGB", (8, 6), (10 * i, 20, 30)).save(d / n)
    pics, n = P.job_pictures(job)
    assert n == 7 and [q["name"] for q in pics] == ["A Street 01.png", "b.png", "c.png", "d.png", "e.png", "f.png"]   # the first six
    assert re.fullmatch(r"pic-a-street-01-[0-9a-f]{10}", pics[0]["id"])
    first = pics[0]["id"]
    assert P.job_pictures(job)[0][0]["id"] == first                                               # the same file, the same name
    Image.new("RGB", (8, 6), (200, 20, 30)).save(d / "A Street 01.png")
    assert P.job_pictures(job)[0][0]["id"] != first                                               # a new photo under the old name


def test_a_photo_that_cannot_be_read_or_decoded_is_left_out_and_never_stops_a_stage(tmp_path, monkeypatch):
    from lensrestore import whole as WH
    from lensrestore.engine.optrender import scenes as SCN
    job = SimpleNamespace(path=tmp_path / "job.yaml")
    d = tmp_path / "pictures"
    d.mkdir()
    for i, n in enumerate(("a.png", "b.png", "c.png", "d.png")):
        Image.new("RGB", (8, 6), (10 * i, 20, 30)).save(d / n)
    plain = Path.read_bytes

    def locked(self):
        if self.name == "b.png":
            raise PermissionError("locked")
        return plain(self)

    monkeypatch.setattr(Path, "read_bytes", locked)
    pics, n = P.job_pictures(job)
    assert n == 4 and [q["name"] for q in pics] == ["a.png", "c.png", "d.png"]                # the next one by name stands in
    monkeypatch.setattr(Path, "read_bytes", plain)
    (d / "c.png").write_bytes(b"not a picture at all")
    monkeypatch.setattr(WH, "frame_size", lambda job_: (40, 30))
    monkeypatch.setattr(P, "_tables", lambda job_, role: None)
    monkeypatch.setattr(SCN, "default_half_diag_tan", lambda tt: 0.5)
    pics, _ = P.job_pictures(job)
    half, scenes, bad = P._picture_scenes(job, pics)
    assert half == 0.5 and [q["name"] for q, _why in bad] == ["c.png"] and "c.png" in bad[0][1]
    assert set(scenes) == {q["id"] for q in pics if q["name"] != "c.png"}


def test_a_photo_stored_on_its_side_is_turned_as_the_camera_marked_it(tmp_path):
    from PIL import ImageOps
    from lensrestore import whole as WH
    a = np.zeros((30, 40, 3), np.uint8)
    a[:, :20], a[:, 20:] = (200, 30, 30), (30, 30, 200)                                         # as stored: left red, right blue
    ex = Image.Exif()
    ex[0x0112] = 6                                                                               # 'turn a quarter clockwise to show'
    Image.fromarray(a).save(tmp_path / "side.jpg", exif=ex, quality=95)
    with Image.open(tmp_path / "side.jpg") as im:
        ImageOps.exif_transpose(im).save(tmp_path / "upright.png")
    assert WH.picture_turn(tmp_path / "side.jpg") == 6 and WH.picture_turn(tmp_path / "upright.png") in (None, 1)
    got = WH.picture_array(tmp_path / "side.jpg", 40, 30)
    np.testing.assert_allclose(got, WH.picture_array(tmp_path / "upright.png", 40, 30), atol=1e-6)
    assert got[0, :, 0].mean() > 2 * got[0, :, 2].mean() and got[-1, :, 2].mean() > 2 * got[-1, :, 0].mean()   # red on top now


# -------------------------------------------------------------------------------------------------------- measuring
def test_the_transfer_is_the_lowest_colour_and_direction_as_the_judge_reads_it():
    f, f2 = SC.F_SPEC, 2 * SC.F_SPEC
    rng = np.random.default_rng(5)
    t = ndi.gaussian_filter(rng.uniform(0.2, 0.8, (3, 256, 256)), (0, 0.6, 0.6), mode="wrap")
    assert all(abs(v - 1.0) < 1e-6 for v in R.transfer(t, t, 0.0, (f, f2)).values())
    x = ndi.gaussian_filter(t, (0, 1.0, 1.0), mode="wrap")
    x[2] = ndi.gaussian_filter(t[2], 1.4, mode="wrap")                                            # one colour is softer
    got = R.transfer(x, t, 0.4, (f, f2))
    assert abs(got[f] - gauss_mtf(f, 1.4)) < 0.03 and abs(got[f2] - gauss_mtf(f2, 1.4)) < 0.03
    rec = SC.summarize(SC.measure(x, t, {"T": 0.4, "S": 0.4 + math.pi / 2.0}))
    assert abs(got[f] - rec["worst"]["v"]) < 1e-9                                                  # the verdict table's value


def test_the_transfer_is_also_given_for_each_colour_and_direction():
    f, f2 = SC.F_SPEC, 2 * SC.F_SPEC
    rng = np.random.default_rng(5)
    t = ndi.gaussian_filter(rng.uniform(0.2, 0.8, (3, 256, 256)), (0, 0.6, 0.6), mode="wrap")
    x = t.copy()
    x[1] = ndi.gaussian_filter(t[1], (0.0, 1.4), mode="wrap")                                     # green softer across (x) only
    cells = R.transfer_cells(x, t, 0.0, (f, f2))
    assert set(cells) == {(c, d, g) for c in range(3) for d in ("T", "S") for g in (f, f2)}
    g = cells[(1, "T", f)]                                                                         # T at the centre: across
    assert gauss_mtf(f, 1.4) - 0.01 < g < gauss_mtf(f * math.cos(math.radians(25.0)), 1.4) + 0.01  # the band is 50 degrees wide
    assert cells[(1, "S", f)] > g + 0.2
    assert all(abs(cells[(c, d, f)] - 1.0) < 0.01 for c in (0, 2) for d in ("T", "S"))
    low = R.transfer(x, t, 0.0, (f, f2))
    assert low[f] == min(v for (_c, _d, g), v in cells.items() if g == f)


def test_the_spot_of_most_fine_detail_is_found():
    rng = np.random.default_rng(3)
    t = ndi.gaussian_filter(rng.uniform(0.3, 0.7, (3, 256, 256)), (0, 4.0, 4.0))                   # smooth everywhere
    y, x = np.mgrid[0:64, 0:64]
    t[:, 100:164, 40:104] += 0.2 * np.sin(2 * np.pi * SC.F_SPEC * 1.4 * (x + 0.5 * y))             # but one patch of fine stripes
    i0, j0 = R.detail_spot(t, 0.75 * SC.F_SPEC, 2.25 * SC.F_SPEC)
    assert abs(i0 - 100) <= 4 and abs(j0 - 40) <= 4
    assert R.detail_spot(t[:, :50, :50], 0.1, 0.3) is None                                       # smaller than the spot


def test_the_slim_pictures_are_shown_at_the_targets_overall_level():
    tv = {"d00": {"score_box": [8, 8, 40, 40]}}
    tg = {"flat|d00": np.full((3, 48, 48), 0.5)}
    rs = {"flat|d00|remap": np.stack([np.full((32, 32), 0.5 * k) for k in (0.984, 0.985, 0.987)])}
    g = R.overall_gain(tg, rs, tv, "d00")
    assert np.allclose(g, [1 / 0.984, 1 / 0.985, 1 / 0.987])
    x = np.ones((3, 4, 4))
    assert np.allclose(R.level(x, g)[:, 0, 0], g) and R.level(np.ones((4, 4)), g).shape == (4, 4)
    note = R.level_note(g)
    assert "어둡게" in note and "빨강 1.6 %" in note and "파랑 1.3 %" in note
    assert R.level_note(np.ones(3)) == "" and R.level_note(np.array([1.001, 0.999, 1.0])) == ""
    assert np.all(R.overall_gain({}, rs, tv, "d00") == 1.0)                                       # no flat scene: shown as it is
    assert np.all(R.overall_gain(tg, {"flat|d00|remap": np.zeros((3, 32, 32))}, tv, "d00") == 1.0)


def test_a_spot_full_of_fine_texture_wins_over_one_bright_line():
    rng = np.random.default_rng(5)
    t = ndi.gaussian_filter(rng.uniform(0.25, 0.35, (3, 256, 256)), (0, 4.0, 4.0))                 # a dark ground
    t[:, 20:84, 180:182] += 0.6                                                                    # one bright thin bar
    y, x = np.mgrid[0:64, 0:64]
    t[:, 150:214, 60:124] += 0.08 * np.sin(2 * np.pi * SC.F_SPEC * 1.4 * (x + 0.5 * y))           # faint fine stripes
    i0, j0 = R.detail_spot(t, 0.75 * SC.F_SPEC, 2.25 * SC.F_SPEC)
    assert abs(i0 - 150) <= 4 and abs(j0 - 60) <= 4


def test_fine_detail_is_read_only_in_the_directions_that_hold_it():
    y, x = np.mgrid[0:256, 0:256]
    rng = np.random.default_rng(3)
    soft = ndi.gaussian_filter(rng.uniform(-1, 1, (256, 256)), 3.0, mode="wrap")              # coarse detail in every direction
    t1 = 0.5 + 0.2 * np.cos(2 * math.pi * 0.2 * x) + 0.1 * soft                                # fine stripes across x only
    F = SC.spec2(t1)
    assert R.sector_share(F, 0.0, 0.2) > 0.5 and R.sector_share(F, math.pi / 2, 0.2) < R.MIN_SHARE
    assert R.sector_share(F, 0.0, 0.1) < R.MIN_SHARE                                           # not at another frequency
    assert R.sector_share(SC.spec2(np.ones((64, 64))), 0.0, 0.1) == 0.0                        # nothing but brightness
    t = np.stack([t1] * 3)
    xb = ndi.gaussian_filter(t, (0, 1.0, 1.0), mode="wrap")
    got = R.transfer(xb, t, 0.0, (0.2,), min_share=R.MIN_SHARE)[0.2]                           # across the stripes: read
    assert abs(got - gauss_mtf(0.2, 1.0)) < 0.03
    assert R.transfer(xb, t, math.pi / 4, (0.2,), min_share=R.MIN_SHARE)[0.2] is None          # both sectors empty: not read
    assert R.transfer(xb, t, math.pi / 4, (0.2,))[0.2] is not None                             # (the judge's own reading has no such gate)


def test_edges_of_a_turned_square_are_found_and_read_as_their_blur():
    c = (80.3, 79.6)
    g = square(160, c, 96, 5.0, 1.0)
    edges = R.find_edges(g)
    assert len(edges) == 4 and sorted(e["x"] for e in edges) == [False, False, True, True]
    for e in edges:
        assert (np.array(c) - e["c"]) @ e["n"] > 0                                                # the normal points to the bright side
        assert e["hw"] >= 8 and e["L"] >= 10
    curve, at, n = R.edge_mtf(g, edges, (0.125, 0.25))
    assert n == 4 and abs(curve[0] - 1.0) < 1e-9
    assert abs(at[0] - gauss_mtf(0.125, 1.0)) < 0.03 and abs(at[1] - gauss_mtf(0.25, 1.0)) < 0.03
    assert np.allclose(np.interp([0.125, 0.25], R.EDGE_GRID, curve), at, atol=0.01)
    flat = np.full((64, 64), 0.4)
    assert R.find_edges(flat) == [] and R.edge_mtf(flat, [], (0.125,)) == (None, None, 0)


# --------------------------------------------------------------------------------------------------------- the page
def made_up_run(tmp_path, photos=1, restored=True):
    """a work folder as the stages leave it: two judged test places and one that is not judged, the design sheets of both lenses,
    and photos (rendered by both lenses, restored if asked)"""
    job_dir = tmp_path / "job"
    work = job_dir / "work"
    for d in ("lenses", "scenes", "restore", "result", "pictures"):
        (work / d if d != "pictures" else job_dir / d).mkdir(parents=True, exist_ok=True)
    job = SimpleNamespace(path=job_dir / "job.yaml", work=work, spec={"mtf_lp_mm": 60.0, "pass_ratio": 0.9, "overshoot_limit_pct": 1.0})
    sensor = {"pixel_pitch_um": 2.0, "width_px": 4000, "height_px": 3000}
    f_spec = 60.0 * 2.0e-3
    rng = np.random.default_rng(7)
    side = N + 2 * M
    sb = [M, M, M + N, M + N]
    places = [("d00", "화면 중심", 0.0, 0.0, [1920, 1420]), ("d35", "반대각의 0.35", 0.35, 36.87, [2560, 1900]),
              ("d95", "구석", 0.95, 36.87, [3640, 2740])]
    tv, sv, tg, rs, slim, rows = {}, [], {}, {}, {}, []
    for k, (vw, words, r, az, (x0, y0)) in enumerate(places):
        box = [x0, y0, x0 + side, y0 + side]
        tv[vw] = {"view": vw, "box": box, "score_box": sb, "r": r, "azimuth_deg": az}
        sv.append({"view": vw, "box": box, "score_box": sb, "source_shift_px": 3.0 + k, "skip": None if k < 2 else "outside", "seen": 1.0 if k < 2 else 0.97})
        edge = np.stack([square(side, (side / 2 + 0.3, side / 2 - 0.2), 90, 6.0 + k, 0.8)] * 3)
        tex = ndi.gaussian_filter(rng.uniform(0.2, 0.8, (3, side, side)), (0, 0.7, 0.7))
        tg.update({"edge|" + vw: edge, "texture|" + vw: tex, "flat|" + vw: np.full((3, side, side), 0.8 - 0.3 * r * r)})
        if k < 2:
            cut = lambda a: a[:, M:M + N, M:M + N]  # noqa: E731
            for s, a in (("edge", edge), ("texture", tex)):
                rs["%s|%s|restored" % (s, vw)] = cut(ndi.gaussian_filter(a, (0, 0.5, 0.5)))
                rs["%s|%s|remap" % (s, vw)] = cut(ndi.gaussian_filter(a, (0, 1.3, 1.3)))
            rs["flat|%s|restored" % vw] = cut(tg["flat|" + vw]) * 1.002
            slim["flat|" + vw] = np.full((3, side, side), 0.7 - 0.3 * r * r)
        rows.append({"place": vw, "place_text": words, "r": r, "judged": k < 2, "pass": k == 0, "why": [] if k == 0 else (["MTF 부족"] if k == 1 else ["슬림 렌즈가 이 자리의 97.0 % 만 봄"]),
                     "mtf_ratio_worst": 0.93 if k < 2 else None, "mtf_low": 0.915 if k < 2 else None, "overshoot_pct": {"R": 0.2, "G": 0.3, "B": None} if k < 2 else None,
                     "ripple_vs_limit": {"R": 0.5, "G": 0.4, "B": 0.6} if k < 2 else None, "position_shift_px": 0.05 if k < 2 else None,
                     "brightness_vs_centre_pct": [0.1, -0.2, 0.05] if k < 2 else None})
    P._save_npz(work / "scenes" / "slim.npz", slim, "k")
    doc = {"made": "시험용", "of": 2, "passed": 1, "not_judged": 1, "places": rows}
    for role, scale in (("target", 1.0), ("slim", 0.9)):
        sheet = {"name": role, "sensor_half_diagonal_mm": 6.1, "max_image_height_mm": 6.0,
                 "fields": [{"rel": q, "field_deg": 38.0 * q * scale, "image_height_mm": 6.0 * q, "distortion_pct": -2.0 * q * q / scale,
                             "ri": 1.0 - 0.5 * q * q * scale} for q in (0.0, 0.3, 0.5, 0.7, 0.9, 1.0, 1.1)]}
        if role == "target":                                                    # the object-side value is drawn when every field has it
            for f in sheet["fields"]:
                f["ri_object_side"] = 1.0 - 0.4 * f["rel"] ** 2
        (work / "lenses" / (role + ".sheet.json")).write_text(json.dumps(sheet), encoding="utf-8")
    for i in range(photos):
        Image.fromarray((rng.uniform(0, 255, (60, 80, 3))).astype(np.uint8)).save(job_dir / "pictures" / ("photo %d.png" % i))
    pics, _ = P.job_pictures(job)
    tp, rp = {}, {}
    for q in pics:
        for vw, *_ in places[:2]:
            a = ndi.gaussian_filter(rng.uniform(0.1, 0.9, (3, side, side)), (0, 1.0, 1.0))
            tp["%s|%s" % (q["id"], vw)] = a
            rp["%s|%s|restored" % (q["id"], vw)] = a[:, M:M + N, M:M + N] * 1.01
            rp["%s|%s|remap" % (q["id"], vw)] = ndi.gaussian_filter(a, (0, 1.2, 1.2))[:, M:M + N, M:M + N]
    if pics:
        P._save_npz(work / "scenes" / "target.pictures.npz", tp, "k")
        if restored:
            P._save_npz(work / "restore" / "slim.pictures.npz", rp, P._sha("restore pictures 2", "rk"))
        (work / "scenes" / "pictures.json").write_text(json.dumps({"half_diag_tan": 0.8, "pictures": [{"id": q["id"], "name": q["name"], "rel": q["rel"]} for q in pics]}),
                                                       encoding="utf-8")
    return job, doc, tv, sv, tg, rs, sensor, f_spec


def test_the_report_is_one_page_that_asks_for_nothing(tmp_path):
    out = R.write(*made_up_run(tmp_path), "rk")
    assert out == tmp_path / "job" / "work" / "result" / "report.html"
    page = out.read_text(encoding="utf-8")
    assert page.startswith("<!DOCTYPE html>") and page.rstrip().endswith("</html>")
    assert chr(0x2014) not in page and chr(0xB7) not in page
    links = re.findall(r'(?:src|href)="([^"]*)"', page)
    assert links and all(u.startswith(("data:", "#")) for u in links)                            # pictures inside, no requests
    assert all(u.startswith("#") for u in re.findall(r"url\(([^)]*)\)", page))
    assert "<link" not in page and "@import" not in page and "fetch(" not in page
    charts = [json.loads(html.unescape(m)) for m in re.findall(r'data-c="([^"]*)"', page)]
    assert len(charts) == 2 + 2 + 1 + 1                     # MTF by place twice, a curve per judged place, illumination, distortion
    assert all(s["p"] for c in charts for s in c["s"] if s["n"] in ("타겟 렌즈", "복원 후"))
    design = {s["n"]: s["p"] for c in charts for s in c["s"] if s["n"].endswith("(설계)")}
    assert abs(design["타겟 렌즈 (설계)"][1][1] - 100 * (1 - 0.4 * 0.09)) < 1e-6                 # the object-side value
    assert abs(design["슬림 렌즈 (설계)"][1][1] - 100 * (1 - 0.5 * 0.09 * 0.9)) < 1e-6           # none on that sheet: its own value
    words_only = re.sub(r"data:image/[a-z]+;base64,[A-Za-z0-9+/=]+", "", page)
    assert "120 lp/mm 처럼 높은 무늬" in words_only and "102 lp/mm" not in words_only            # the frequencies of this job
    assert "91.5 %" in page and "아래 한계 (판정에 씀)" in page
    for words in ("화면 중심", "반대각의 0.35", "구석", "판정 안 함", "불합격", "MTF 부족", "photo 0.png", "주변 광량", "왜곡"):
        assert words in page, words
    assert page.count('class="viewer"') == 2 * (1 + 2)                                            # a photo and two test scenes per place
    assert page.count('class="viewer zoom"') == 2 and page.count('style="width:%dpx"' % (R.DETAIL_PX * R.DETAIL_ZOOM)) == 2
    assert "색, 방향" in page and page.count("<td><b>") == 2                                    # each judged place's lowest value
    assert page.count('<td class="wrap">') == 2 * 6                                              # six colour and direction rows a place
    assert len(set(re.findall(r'id="(clip\d+)"', page))) == len(charts)


def test_photos_not_yet_restored_or_not_given_are_said_in_words(tmp_path):
    page = R.write(*made_up_run(tmp_path / "a", restored=False), "rk").read_text(encoding="utf-8")
    assert "photo 0.png 은 찍거나 복원하지 못했습니다" in page and page.count('class="viewer"') == 2 * 2
    page = R.write(*made_up_run(tmp_path / "b", photos=0), "rk").read_text(encoding="utf-8")
    assert "pictures 폴더에 사진" in page and page.count('class="viewer"') == 2 * 2
    page = R.write(*made_up_run(tmp_path / "c"), "other inputs").read_text(encoding="utf-8")      # restored for other settings
    assert "찍거나 복원하지 못했습니다" in page


# --------------------------------------------------------------------------------------------------- the page server
def test_the_report_is_served_as_a_page_that_is_walled_off(srv, work):  # noqa: F811
    jid, w = work
    assert call(srv, "GET", "/api/job?id=" + jid)[1]["results"]["report"] is False
    (w / "result" / "report.html").write_text("<!DOCTYPE html><p>보고서</p>", encoding="utf-8")
    assert call(srv, "GET", "/api/job?id=" + jid)[1]["results"]["report"] is True
    steps = {(q["stage"], q["lens"]): q for q in call(srv, "GET", "/api/watch?id=" + jid)[1]["steps"]}
    assert any("비교 보고서" in n["what"] and not n["bad"] for n in steps[("judge", None)]["notes"])     # the steps tab points to it
    st, body, h = call(srv, "GET", "/files?id=%s&p=result/report.html&b=work&t=%s" % (jid, KEY), key=None)
    assert st == 200 and "보고서" in body.decode("utf-8") and h["Content-Type"] == "text/html; charset=utf-8"
    csp = h["Content-Security-Policy"]
    assert csp == UI.REPORT_CSP and "default-src 'none'" in csp and "sandbox allow-scripts" in csp and "allow-same-origin" not in csp
    assert "frame-ancestors 'self'" in csp and h["X-Frame-Options"] == "SAMEORIGIN"        # the result tab of the page shows it inside itself
    (w / "lenses").mkdir(exist_ok=True)
    (w / "lenses" / "other.html").write_text("<p>x</p>", encoding="utf-8")
    st, _, h = call(srv, "GET", "/files?id=%s&p=lenses/other.html&b=work&t=%s" % (jid, KEY), key=None)
    assert st == 200 and h["Content-Type"] == "application/octet-stream"                         # only the report is a page


def test_photos_can_be_put_in_and_are_offered_as_scenes_of_a_piece(srv, tmp_path):  # noqa: F811
    jid = make_job(srv)
    png = (tmp_path / "x.png")
    Image.new("RGB", (64, 48), (90, 120, 150)).save(png)
    st, d, _ = call(srv, "POST", "/api/upload?id=%s&dir=pictures&name=%s" % (jid, "b%20street.png"), raw=png.read_bytes())
    assert st == 200 and d["saved"] == "pictures/b street.png"
    job = call(srv, "GET", "/api/job?id=" + jid)[1]
    assert job["files"]["pictures"] == ["b street.png"]
    folder = Path(job["folder"])
    (folder / "pictures" / "notes.txt").write_text("x", encoding="utf-8")
    spec = "picture:pictures/b street.png"
    ch = FD.scene_choices(folder)
    assert [c[0] for c in ch] == list(NM.PIECE_SCENES) + [spec]
    assert ch[-1][1] == "사진: b street.png" and ch[-1][2] == NM.piece_scene_slug(spec)
    assert FD.offer(folder / "work", (4000, 3000), folder)[1]["scenes"] == ch
    args, words, set_id = FD.command({"scene": spec, "box": [0, 0, 64, 64]}, (4000, 3000), folder)
    assert args[:2] == ["--scene", spec] and set_id == "frame:" + NM.piece_name(spec, [0, 0, 64, 64]) and words.endswith("사진: b street.png")
    for bad in ("picture:pictures/notes.txt", "picture:pictures/none.png", "picture:../x.png"):
        with pytest.raises(VD.ViewError):
            FD.command({"scene": bad, "all": True}, (4000, 3000), folder)


def test_the_page_knows_every_folder_and_opens_the_report():
    page = (Path(UI.__file__).parent / "page.html").read_text(encoding="utf-8")
    info = re.search(r"const FOLDER_INFO = \{(.*?)\n\};", page, re.S).group(1)
    assert re.findall(r"^\s*(\w+): \[", info, re.M) == list(UI.FOLDERS)
    assert 'fileUrl("result/report.html", "work")' in page and "비교 보고서 새 창으로 열기" in page
    assert '<iframe class="reportframe"' in page             # shown inside the result tab too (walled off by its own sandbox policy)
