# -*- coding: utf-8 -*-
"""Self-contained tests of the automatic chart recognition: charts are DRAWN here (no lens, no project data) and put into the picture
with a known rotation, shift, size, lens-like radial distortion and corner darkening; the recognition must name the chart and place
every mark.  Run:  python -m pytest tests/test_chartfind.py -q   (or: python tests/test_chartfind.py)"""
import math
import sys
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lensrestore.chartfind import core as CF  # noqa: E402
from lensrestore.chartfind import learn_chart as LC  # noqa: E402

W, H = 640, 480
HW, HH = 0.8, 0.6


def dot_lattice_layout():
    pitch, rad = 0.06, 0.008
    mem = [[i, j, i * pitch, j * pitch] for j in range(-9, 10) for i in range(-12, 13)]
    extra = [{"id": 0, "type": "square", "center": [0.21, -0.09], "side": 0.03, "angle_deg": 0.0},      # irregular marks pin the lattice
             {"id": 1, "type": "square", "center": [-0.33, 0.15], "side": 0.03, "angle_deg": 0.0}]
    mem = [m for m in mem if all(math.hypot(m[2] - e["center"][0], m[3] - e["center"][1]) > 0.035 for e in extra)]
    return {"chart_id": "dots", "frame": {"half_width": HW, "half_height": HH},
            "lattices": [{"id": 0, "type": "dot_lattice", "radius": rad, "members": mem}], "elements": extra, "rois": []}


def marks_layout(seed=3):
    rng = np.random.default_rng(seed)
    els, pts = [], []
    while len(els) < 46:
        c = np.array([rng.uniform(-0.74, 0.74), rng.uniform(-0.54, 0.54)])
        if pts and np.min(np.hypot(*(np.array(pts) - c).T)) < 0.11:
            continue
        pts.append(c)
        if len(els) % 2:
            els.append({"id": len(els), "type": "disc", "center": c.tolist(), "radius": 0.017})
        else:
            els.append({"id": len(els), "type": "square", "center": c.tolist(), "side": 0.034, "angle_deg": 7.0})
    return {"chart_id": "marks", "frame": {"half_width": HW, "half_height": HH}, "lattices": [], "elements": els, "rois": []}


def ink_at(layout, q):
    """1 where the chart point q (N, 2) is ink"""
    out = np.zeros(len(q), bool)
    for la in layout.get("lattices", []):
        c = np.array([m[2:4] for m in la["members"]], float)
        d, _ = cKDTree(c).query(q)
        out |= d <= la["radius"]
    for e in layout.get("elements", []):
        dx, dy = q[:, 0] - e["center"][0], q[:, 1] - e["center"][1]
        if e["type"] == "disc":
            out |= np.hypot(dx, dy) <= e["radius"]
        elif e["type"] == "square":
            a = math.radians(e.get("angle_deg", 0.0))
            u, v = math.cos(a) * dx + math.sin(a) * dy, -math.sin(a) * dx + math.cos(a) * dy
            out |= (np.abs(u) <= e["side"] / 2) & (np.abs(v) <= e["side"] / 2)
    return out


def forward(q, roll_deg, shift_px, scale, k3):
    """the test's own picture model: rotation, radial distortion r' = r (1 + k3 r^2) about the image centre, scale, shift of the chart"""
    a = math.radians(roll_deg)
    s0 = 0.5 * math.hypot(W, H) * scale
    x, y = math.cos(a) * q[:, 0] - math.sin(a) * q[:, 1], math.sin(a) * q[:, 0] + math.cos(a) * q[:, 1]
    x, y = x + shift_px[0] / s0, y + shift_px[1] / s0
    f = 1.0 + k3 * (x * x + y * y)
    return np.c_[(W - 1) / 2 + s0 * x * f, (H - 1) / 2 + s0 * y * f]


def render(layout, roll_deg=0.0, shift_px=(0.0, 0.0), scale=1.0, k3=0.0, vignette=0.6, blur=0.8, ss=3):
    from scipy import ndimage as ndi
    a = math.radians(roll_deg)
    s0 = 0.5 * math.hypot(W, H) * scale
    g = (np.arange(ss) + 0.5) / ss - 0.5
    acc = np.zeros((H, W))
    yy, xx = np.mgrid[0:H, 0:W].astype(float)
    for oy in g:
        for ox in g:
            X, Y = (xx + ox - (W - 1) / 2) / s0, (yy + oy - (H - 1) / 2) / s0
            r = np.hypot(X, Y)
            ru = r.copy()
            for _ in range(12):                              # invert r = ru (1 + k3 ru^2)
                ru = r / (1.0 + k3 * ru * ru)
            fac = np.where(r > 1e-12, ru / np.maximum(r, 1e-12), 1.0)
            x, y = X * fac - shift_px[0] / s0, Y * fac - shift_px[1] / s0
            qx, qy = math.cos(a) * x + math.sin(a) * y, -math.sin(a) * x + math.cos(a) * y
            acc += ink_at(layout, np.c_[qx.ravel(), qy.ravel()]).reshape(H, W)
    ink = acc / (ss * ss)
    img = 0.8 - 0.6 * ndi.gaussian_filter(ink, blur)
    rr = np.hypot((xx - (W - 1) / 2) / (W / 2), (yy - (H - 1) / 2) / (H / 2)) / math.sqrt(2)
    shade = 1.0 - vignette * rr ** 2
    return img * shade, 1.0 * shade


CASES = [dict(roll_deg=0.0, shift_px=(0, 0), scale=1.0, k3=0.0), dict(roll_deg=6.0, shift_px=(25, -14), scale=0.85, k3=0.12),
         dict(roll_deg=-9.0, shift_px=(-30, 22), scale=1.12, k3=-0.10), dict(roll_deg=3.0, shift_px=(40, 30), scale=0.75, k3=0.25)]


def check(layout_doc, others, case, with_flat, tol_px=1.5):
    img, flat = render(layout_doc, **case)
    lays = [CF.Layout(d) for d in [layout_doc] + others]
    res = CF.find_chart(img, lays, flat=flat if with_flat else None)
    assert res["chart_id"] == layout_doc["chart_id"], (res["chart_id"], res["candidates"][:2])
    lay = res["_internal"]["layout"]
    truth = forward(lay.q, **case)
    pos = np.array([[t["x"], t["y"]] for t in res["targets"]])
    found = np.array([t["found"] for t in res["targets"]])
    inside = (truth[:, 0] > 8) & (truth[:, 1] > 8) & (truth[:, 0] < W - 9) & (truth[:, 1] < H - 9)
    err = np.hypot(*(pos - truth).T)
    assert found[inside].mean() > 0.97, found[inside].mean()
    assert err[inside & found].max() < tol_px, err[inside & found].max()
    return float(err[inside & found].max())


def test_lattice_chart_poses():
    for case in CASES:
        for flat in (True, False):
            check(dot_lattice_layout(), [marks_layout()], case, flat)


def test_irregular_chart_poses():
    for case in CASES:
        for flat in (True, False):
            check(marks_layout(), [dot_lattice_layout()], case, flat)


def test_quarter_turn_needs_option():
    lay = marks_layout()
    img, flat = render(lay, roll_deg=90.0)
    r = CF.find_chart(img, [CF.Layout(lay)], flat=flat, quarter_turns=(0, 1, 2, 3))
    assert r["chart_id"] == "marks" and abs(abs(r["model"]["roll_deg"]) - 90.0) < 0.5


def test_flat_and_unknown():
    _, flat = render(marks_layout())
    r = CF.find_chart(flat, [CF.Layout(marks_layout())], flat=flat)
    assert r["chart_id"] == "flat"


def test_layout_from_artwork_round_trip():
    doc = marks_layout()
    art, _ = render(doc, vignette=0.0, blur=0.0, ss=2)
    learned = LC.layout_from_artwork(art, chart_id="learned")
    kinds = learned["summary"]["by_type"]
    assert kinds.get("disc", 0) == 23 and kinds.get("square", 0) == 23, kinds
    case = dict(roll_deg=-5.0, shift_px=(18, 9), scale=0.9, k3=0.15)
    img, flat = render(doc, **case)
    res = CF.find_chart(img, [CF.Layout(learned), CF.Layout(dot_lattice_layout())], flat=flat)
    assert res["chart_id"] == "learned" and res["quality"]["matched"] >= 44


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
