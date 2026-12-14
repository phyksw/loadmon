# -*- coding: utf-8 -*-
"""Where the comparison view opens a picture set (its square of most fine detail, picked as the comparison report picks its detail
spot) and the numbers it writes under the pictures (the verdict's reading of the pattern scene)."""
import json
import os

import numpy as np
import pytest
from scipy import ndimage as ndi

from lensrestore import report as R
from lensrestore.ui import framedata as FD
from lensrestore.ui import server as UI
from lensrestore.ui import viewdata as VD
from test_ui import call, make_job, srv  # noqa: F401  (srv is the fixture of the page tests)
from test_ui_frame import NAME, make_piece, write_state


def save(path, arrays):
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(path, __key__=np.array("k"), **arrays)


def textured(rng, shape):
    """a coarse ground with a patch of fine texture at rows 96..160, columns 40..104"""
    t = 0.45 + ndi.gaussian_filter(rng.uniform(-0.3, 0.3, shape), (0, 4, 4))
    t[:, 96:160, 40:104] += 0.15 * rng.uniform(-1, 1, (shape[0], 64, 64))
    return t


def test_the_view_picks_the_spot_the_report_picks():
    t = textured(np.random.default_rng(5), (3, 200, 240))
    lo, hi = VD.fine_band(0.12)
    assert (lo, hi) == pytest.approx((0.09, 0.27))
    at = VD.fine_spot(t, lo, hi)
    assert at[:2] == tuple(int(x) for x in R.detail_spot(t, lo, hi))           # one rule for the report and the page
    assert abs(at[0] - 96) <= 4 and abs(at[1] - 40) <= 4 and at[2] > 0
    assert VD.fine_spot(t[:, :50], lo, hi) is None                              # smaller than the square
    assert VD.fine_spot(np.full((3, 100, 100), 0.4), lo, hi) is None            # no fine detail at all
    assert VD.fine_band(None) == VD.FINE_BAND_PLAIN and VD.fine_band(0.3)[1] == 0.45


def test_squares_are_tried_in_steps_and_only_where_all_is_restored():
    a = np.zeros((300, 400))
    a[200:264, 300:364], a[20:84, 20:84] = 1.0, 2.0
    seen = np.ones((300, 400), np.uint8)
    seen[:150, :150] = 0
    assert VD.spot_of(a)[:2] == (20, 20)
    assert VD.spot_of(a, 64, seen)[:2] == (200, 300)                           # the stronger square is not restored
    assert VD.spot_of(a, 64, seen, step=4)[:2] == (200, 300)
    seen[230, 330] = 0                                                         # one pixel left out: the square does not count
    assert VD.spot_of(a, 64, seen)[:2] != (200, 300) and VD.spot_of(a, 64, seen, step=4)[:2] != (200, 300)
    assert VD.spot_of(np.zeros((300, 400))) is None and VD.spot_of(a[:50]) is None


@pytest.fixture()
def place_work(srv):
    """one test place of 160 x 160 scored pixels: the target a fine texture, before = the target blurred, after = the target"""
    jid = make_job(srv)
    w = srv.jobs_dir / "pair_01" / "work"
    views = [{"view": "d00", "box": [1900, 1400, 2100, 1600], "score_box": [20, 20, 180, 180], "score_box_native": [1920, 1420, 2080, 1580],
              "r": 0.0, "azimuth_deg": 0.0}]
    (w / "scenes").mkdir(parents=True)
    (w / "scenes" / "views.json").write_text(json.dumps(views), encoding="utf-8")
    (w / "scenes" / "slim_views.json").write_text(json.dumps([dict(views[0], skip=None, seen=1.0)]), encoding="utf-8")
    rng = np.random.default_rng(7)
    target, slim, rest = {}, {}, {}
    for s in ("edge", "texture", "flat"):
        t = rng.uniform(0.2, 0.7, (3, 200, 200)) if s != "flat" else np.full((3, 200, 200), 0.8)
        target["%s|d00" % s] = t.astype(np.float32)
        slim["%s|d00" % s] = t.astype(np.float32)
        rest["%s|d00|remap" % s] = ndi.gaussian_filter(t, (0, 1.0, 1.0))[:, 20:180, 20:180].astype(np.float32)
        rest["%s|d00|restored" % s] = rest["%s|d00|restored_plain" % s] = t[:, 20:180, 20:180].astype(np.float32)
    rest["edge|d00|restored_plain"] = rest["edge|d00|restored"] + np.float32(0.02)
    save(w / "scenes" / "target.npz", target)
    save(w / "scenes" / "slim.npz", slim)
    save(w / "restore" / "slim.npz", rest)
    return jid, w


def test_a_place_opens_on_its_finest_detail_with_the_verdicts_numbers(srv, place_work):
    jid, w = place_work
    job = srv.jobs_dir / "pair_01" / "job.yaml"
    assert UI.judge_freq(job) == pytest.approx((0.12, 60.0))                   # 60 lp/mm on 2.0 um pixels
    st, d, _ = call(srv, "GET", "/api/view/look?id=%s&set=place:d00:texture" % jid)
    assert st == 200 and d["kind"] == "transfer" and d["lp_mm"] == [60, 120]
    x0, y0, x1, y1 = d["spot"]
    assert (x1 - x0, y1 - y0) == (64, 64) and 0 <= x0 and x1 <= 160 and 0 <= y0 and y1 <= 160
    with np.load(w / "scenes" / "target.npz") as z:
        T = z["texture|d00"][:, 20:180, 20:180]
    with np.load(w / "restore" / "slim.npz") as z:
        before = z["texture|d00|remap"]
    want = R.transfer(before, T, 0.0, (0.12, 0.24))
    assert d["values"]["before"] == pytest.approx([want[0.12], want[0.24]])    # the reading of the verdict and the report
    assert d["values"]["after"] == pytest.approx([1.0, 1.0], abs=0.02) and d["values"]["target"] == [1.0, 1.0]
    assert d["values"]["before"][0] < 0.85 and d["values"]["before"][1] < d["values"]["before"][0]
    assert d["plain"] == {"max_pct": 0.0, "share_pct": 0.0}                    # the clamp changed nothing: the page says so
    st, e, _ = call(srv, "GET", "/api/view/look?id=%s&set=place:d00:edge" % jid)
    assert st == 200 and e["kind"] is None and e["values"] == {} and e["spot"] is not None       # no torch in the page: no edge MTF
    assert e["plain"]["max_pct"] == pytest.approx(2.0, abs=1e-3) and e["plain"]["share_pct"] == 100.0
    st, f, _ = call(srv, "GET", "/api/view/look?id=%s&set=place:d00:flat" % jid)
    assert st == 200 and f["spot"] is None and f["kind"] is None
    for bad in ("place:d35:texture", "place:d00:nope", "frame:nope", "place:../x:texture"):
        st, b, _ = call(srv, "GET", "/api/view/look?id=%s&set=%s" % (jid, bad))
        assert st == 400 and b["error"], bad


def test_a_job_without_a_judge_frequency_still_opens_on_a_spot(srv, place_work):
    jid, w = place_work
    job = srv.jobs_dir / "pair_01" / "job.yaml"
    job.write_text(job.read_text(encoding="utf-8").replace("mtf_lp_mm: 60", "mtf_lp_mm:"), encoding="utf-8")
    assert UI.judge_freq(job) == (None, None)
    st, d, _ = call(srv, "GET", "/api/view/look?id=%s&set=place:d00:texture" % jid)
    assert st == 200 and d["spot"] is not None and d["kind"] is None and d["lp_mm"] is None


def test_a_piece_opens_on_its_finest_restored_detail_whatever_the_strips(tmp_path, monkeypatch):
    d = make_piece(tmp_path, tiles_done=(True, False))                         # the left half restored
    t = np.load(d / "target.npy")
    rng = np.random.default_rng(2)
    t[:, 100:164, 300:364] += 0.15 * rng.uniform(-1, 1, (3, 64, 64))          # finer detail in the half that is not restored
    t[:, 200:264, 40:104] += 0.08 * rng.uniform(-1, 1, (3, 64, 64))
    np.save(d / "target.npy", t.astype(np.float32))
    sid = "frame:" + NAME
    a = FD.look(tmp_path, sid, 0.12, 60.0)
    x0, y0, x1, y1 = a["spot"]
    assert abs(x0 - 40) <= 4 and abs(y0 - 200) <= 4 and (x1 - x0, y1 - y0) == (64, 64) and x1 <= 256      # inside the restored half
    assert a["kind"] is None and a["values"] == {} and a["lp_mm"] == [60.0, 120.0]
    assert a["inside"] is True and a["done"] is False
    assert FD.look(tmp_path, sid, 0.12, 60.0) is a                             # kept while the files are the same
    monkeypatch.setattr(FD, "STRIP", 96)
    VD.LOOKS.items.clear()
    FD._MAP.update(key=None, blocks=None)
    b = FD.look(tmp_path, sid, 0.12, 60.0)["spot"]                             # read in strips of other heights: the same place
    assert abs(b[0] - x0) <= 4 and abs(b[1] - y0) <= 4
    whole = VD.fine_spot(t, *VD.fine_band(0.12), restored=np.load(d / "seen.npy"))
    assert abs(whole[0] - 200) <= 4 and abs(whole[1] - 40) <= 4


def test_a_piece_that_is_being_made_finds_its_square_again_without_reading_its_target_again(tmp_path, monkeypatch):
    d = make_piece(tmp_path, tiles_done=(False, False))                        # nothing restored yet
    t = np.load(d / "target.npy")
    rng = np.random.default_rng(3)
    t[:, 100:164, 300:364] += 0.15 * rng.uniform(-1, 1, (3, 64, 64))          # the finest detail: in the right tile
    t[:, 200:264, 40:104] += 0.08 * rng.uniform(-1, 1, (3, 64, 64))
    np.save(d / "target.npy", t.astype(np.float32))
    made = []
    amp = VD.detail_amp
    monkeypatch.setattr(VD, "detail_amp", lambda *a, **k: made.append(1) or amp(*a, **k))
    sid = "frame:" + NAME
    a = FD.look(tmp_path, sid, 0.12, 60.0)
    assert a["inside"] is False and a["done"] is False                         # from the whole target picture, for now
    assert abs(a["spot"][0] - 300) <= 4 and abs(a["spot"][1] - 100) <= 4
    n = len(made)
    seen = np.load(d / "seen.npy")
    seen[:, :256] = 1                                                          # the left tile is restored: its finest square
    np.save(d / "seen.npy", seen)
    write_state(d, (True, False))
    b = FD.look(tmp_path, sid, 0.12, 60.0)
    assert b is not a and b["inside"] is True and b["done"] is False
    assert abs(b["spot"][0] - 40) <= 4 and abs(b["spot"][1] - 200) <= 4
    seen[:] = 1
    np.save(d / "seen.npy", seen)
    write_state(d, (True, True))
    c = FD.look(tmp_path, sid, 0.12, 60.0)
    assert c["inside"] is True and c["done"] is True and abs(c["spot"][0] - 300) <= 4
    assert len(made) == n                                                      # the target picture was read once


def test_the_numbers_are_read_at_the_frequency_of_the_verdict(srv, place_work):
    jid, w = place_work
    job = srv.jobs_dir / "pair_01" / "job.yaml"
    f = w / "result" / "verdict.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"places": [{"place": "d00"}], "spec": {"mtf_lp_mm": 50.0}, "spec_cycles_per_pixel": 0.1}), encoding="utf-8")
    assert UI.judge_freq(job) == pytest.approx((0.1, 50.0))                    # the job file says 60 lp/mm: the verdict was made at 50
    st, d, _ = call(srv, "GET", "/api/view/look?id=%s&set=place:d00:texture" % jid)
    assert st == 200 and d["lp_mm"] == [50, 100]
    later = f.stat().st_mtime + 5
    os.utime(w / "restore" / "slim.npz", (later, later))                       # pictures made again after the verdict: the job's
    assert UI.judge_freq(job) == pytest.approx((0.12, 60.0))
    f.write_text("[1, 2]", encoding="utf-8")
    os.utime(f, (later + 5, later + 5))
    assert UI.judge_freq(job) == pytest.approx((0.12, 60.0))                   # a verdict that is not one


def test_a_reading_that_fails_leaves_the_pictures_without_numbers(srv, place_work, monkeypatch):
    jid, w = place_work
    monkeypatch.setattr(R, "transfer", lambda *a, **k: {0.12: float("nan"), 0.24: 0.5})
    st, d, _ = call(srv, "GET", "/api/view/look?id=%s&set=place:d00:texture" % jid)
    assert st == 200 and d["values"]["before"] == [None, 0.5]                   # no NaN in the answer (the page reads JSON)

    def stop(*a, **k):
        raise SystemExit("this Python cannot run the flow")
    monkeypatch.setattr(R, "transfer", stop)
    VD.LOOKS.items.clear()
    st, d, _ = call(srv, "GET", "/api/view/look?id=%s&set=place:d00:texture" % jid)
    assert st == 200 and d["kind"] is None and d["values"] == {} and d["spot"] is not None
