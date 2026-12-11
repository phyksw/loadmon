"""The rough first map of the dot chart (the start of the lens learning) must follow a lens whose distortion bends across the field.

The map is an odd polynomial fitted ring by ring, each ring wider than the last.  For a lens whose distortion rises quickly and then
stays flat, a wide step to the edge extrapolates the map far past the outer dots: their windows catch neighbouring dots or nothing,
and the learning that starts from this map then cuts the corner dots.  A ring is taken again with a smaller step when its new dots
moved, in the middle, more than half a window from the extrapolated map, either all of them or the outer part of the step; after a
shortened ring the next steps grow from that step.  The test leaves out what moves far on every lens: windows cut by the sensor
edge, inks much smaller than the common dot, and dots lost where the lens gives no light.  A lens whose rings all pass runs exactly
as before.  The made-up lenses below are not any real design.
"""
import math

import numpy as np
import pytest

from lensrestore.engine.estimation.v1.inks import Ink, disc_rule
from lensrestore.engine.estimation.v1.tokens import ImageView
from lensrestore.engine.estimation.v3 import bootstrap_v3 as BV

PITCH_CU, R_CU, MARK_CU, T = 0.048, 0.0044, 0.0024, 0.75
S_PX = 2300.0                                                 # image height of the chart's half diagonal (made up)
C0 = np.array([1999.5, 1499.5])
FRAMING = {"half_diag_tan": T, "roll_deg": 0.0, "offset_cu": [0.0, 0.0]}


def rising(top, width, s=S_PX):
    """distortion that rises to ``top`` by about twice ``width`` of the field and then stays flat"""
    return lambda w: s * w * (1.0 + top * (1.0 - np.exp(-(w / width) ** 2)))


def gentle(s=S_PX):
    return lambda w: s * w * (1.0 + 0.01 * w ** 2)


def _ink(key, c, r):
    pts, wts = disc_rule(c, r)
    return Ink(key=key, etype="disc", kind="dot", center=c, radius=r, pts=pts, wts=wts)


def _lattice(marks=False):
    inks = []
    for i in range(-16, 17):
        for j in range(-12, 13):
            c = np.array([i * PITCH_CU, j * PITCH_CU])
            inks.append(_ink(f"L0:{i},{j}", c, R_CU))
            if marks and abs(i) >= 6:                          # a small mark beside each outer dot
                inks.append(_ink(f"M:{i},{j}", c + np.array([0.009, 0.009]), MARK_CU))
    return inks


def _true_px(xy, radial):
    w = np.hypot(xy[..., 0], xy[..., 1])
    out = np.repeat(C0[None], len(xy), 0)
    ok = w > 1e-12
    out[ok] = C0 + (radial(w[ok]) / w[ok])[:, None] * xy[ok]
    return out


def _preview(inks, radial, dark_px=None):
    """a 1000 x 750 preview (4 x 4 binned) of dark dots on paper, with soft edges; no light at all (picture and flat) farther than
    ``dark_px`` from the centre, as with a lens whose image circle ends inside the sensor"""
    b, Wp, Hp = 4, 1000, 750
    xs = b * np.arange(Wp) + 0.5 * (b - 1)
    ys = b * np.arange(Hp) + 0.5 * (b - 1)
    img = np.full((Hp, Wp), 0.8)
    centres = _true_px(np.array([k.center for k in inks]), radial)
    for k, p in zip(inks, centres):
        w = float(np.hypot(*k.center))
        rpx = k.radius * (radial(w) / w if w > 1e-12 else radial(1e-6) / 1e-6)
        j0, j1 = np.searchsorted(xs, [p[0] - rpx - 8, p[0] + rpx + 8])
        i0, i1 = np.searchsorted(ys, [p[1] - rpx - 8, p[1] + rpx + 8])
        if j1 <= j0 or i1 <= i0:
            continue
        X, Y = np.meshgrid(xs[j0:j1], ys[i0:i1])
        edge = np.clip((np.hypot(X - p[0], Y - p[1]) - rpx) / 3.0 + 0.5, 0.0, 1.0)
        img[i0:i1, j0:j1] = np.minimum(img[i0:i1, j0:j1], 0.2 + 0.6 * edge)
    flat = np.ones((Hp, Wp))
    if dark_px is not None:
        X, Y = np.meshgrid(xs, ys)
        lit = np.hypot(X - C0[0], Y - C0[1]) <= dark_px
        img, flat = img * lit, flat * lit
    return ImageView(img=np.repeat(img[None], 3, 0), flat=np.repeat(flat[None], 3, 0), x0=0.0, y0=0.0, b=b, kind="preview",
                     shot="infocus", set_id="dot_grid")


def _run(radial, marks=False, dark_px=None):
    """the rough map, and its largest error at the chart dots the sensor sees lit (inside 0.97 of the chart's half diagonal)"""
    inks = _lattice(marks)
    g, rep = BV.bootstrap_reference(_preview(inks, radial, dark_px), inks, FRAMING)
    xy = np.array([k.center for k in inks])
    true = _true_px(xy, radial)
    seen = (np.hypot(xy[:, 0], xy[:, 1]) <= 0.97) & (true[:, 0] >= 0) & (true[:, 0] <= 3999) & (true[:, 1] >= 0) & (true[:, 1] <= 2999)
    if dark_px is not None:
        seen &= np.hypot(*(true - C0).T) <= dark_px - 40.0
    err = np.hypot(*(g.map_cu(xy[seen]) - true[seen]).T)
    return g, rep, float(err.max())


def _as_before(monkeypatch, *args, **kw):
    with monkeypatch.context() as m:
        m.setattr(BV, "RING_HALVINGS", 0)                     # the rings as they were: one wide step after another
        return _run(*args, **kw)


@pytest.mark.parametrize("top, width", [(0.05, 0.30), (0.06, 0.35)])
def test_a_lens_whose_distortion_bends_gets_smaller_rings(monkeypatch, top, width):
    lens = rising(top, width)
    _g, old_rep, old_err = _as_before(monkeypatch, lens)
    _g, rep, new_err = _run(lens)
    assert not any(p.get("step_halved") for p in old_rep["passes"])
    assert any(p.get("step_halved") for p in rep["passes"])
    assert old_err > 50.0, old_err                            # the wide steps miss the outer dots
    assert new_err < 10.0, new_err                            # well inside the token windows of the learning (about 30 px)
    assert rep["w_fit_max"] > 0.95                            # the corner dots were found
    assert rep["passes"][-1]["n"] == len(_lattice())
    assert not any(p.get("still_far") for p in rep["passes"])


@pytest.mark.parametrize("case", ["plain", "past the sensor edge", "small marks beside the dots", "dark corners"])
def test_a_lens_whose_rings_pass_runs_exactly_as_before(monkeypatch, case):
    kw, without = {"plain": (dict(radial=gentle()), None),
                   "past the sensor edge": (dict(radial=gentle(2900.0)), None),          # outer dots beside or beyond the sensor edge
                   "small marks beside the dots": (dict(radial=gentle(), marks=True), ("RING_BIG", 0.0)),
                   "dark corners": (dict(radial=gentle(), dark_px=1900.0), ("RING_LIT", 0.0))}[case]   # a lit circle smaller than the chart
    g0, rep0, _e = _as_before(monkeypatch, **kw)
    g, rep, err = _run(**kw)
    assert not any(p.get("step_halved") or p.get("still_far") for p in rep["passes"])
    assert rep["passes"] == rep0["passes"] and np.array_equal(g.a, g0.a) and np.array_equal(g.c, g0.c)
    if not kw.get("marks"):
        assert err < 3.0, err            # (the marks catch the dot beside them and pull the rough map a few pixels, before as now)
    if without:
        with monkeypatch.context() as m:
            m.setattr(BV, *without)          # with the marks or the unlit dots counted, the rings of this lens would be cut short
            _g, rep1, _e = _run(**kw)
        assert any(p.get("step_halved") for p in rep1["passes"])


def test_the_ring_test_constants_are_sane():
    assert 0.0 < BV.RING_SHIFT_FRAC < 1.0
    assert BV.RING_HALVINGS >= 1 and 0.0 < BV.RING_MIN_STEP < 0.1
    assert 0.0 < BV.RING_TAIL < 1.0 and BV.RING_TAIL_MIN >= 4
    assert 0.5 <= BV.RING_BIG < 1.0 and 0.0 < BV.RING_LIT < 0.5
    assert MARK_CU < BV.RING_BIG * R_CU < R_CU                # the chart's corner marks are left out of the test, its dots are not
    assert math.isclose(BV.RING_GROWTH, 1.4)
