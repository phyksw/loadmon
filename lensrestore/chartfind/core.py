# -*- coding: utf-8 -*-
"""Automatic chart recognition: which chart is in the picture, where every target is, and which target is which.

No prior pose is needed.  The picture may be rotated, shifted, scaled, distorted by the lens and darkened towards the corners; the
chart is described by a layout file (targets with type, position and size in chart units), so a new chart needs a new layout file and
no code.

Method (classical, deterministic; numpy + scipy):
  1. ink map        brightness divided by the paper level (a flat-field shot when given, else the local upper envelope) -> 0 on paper,
                    about 0.75 on ink, whatever the vignetting
  2. blobs          connected ink regions at a low threshold; regions that hold several solid cores (checker squares touching at their
                    corners, the two squares of a 2 x 2 fiducial) are split at a high threshold.  Every target type becomes blobs:
                    dots, squares, rings, checker cells, fiducial quadrants
  3. hypotheses     pairs of neighbouring blobs near the image centre against pairs of neighbouring layout targets vote for a
                    similarity transform (scale, rotation, shift); lens distortion is small near the centre
  4. growth         the best hypotheses are grown inside-out: matched targets fit a radial distortion model (rotation, chart offset,
                    odd polynomial, optional perspective), the model predicts the next ring of targets
  5. lattice slide  charts that repeat (dot grid, checkerboard) can lock one pitch off; shifted copies are tried until the count of
                    explained blobs and found targets stops improving (the chart border or any irregular mark decides)
  6. choice         the layout with the best agreement (Dice coefficient of matched targets against expected targets and seen blobs)
Output: chart id, per target the image position (matched blob or model prediction), the mapping model and quality numbers.

Coordinates: image pixels, x right, y down, pixel centres at integers.  Chart units (cu): origin at the chart centre, x right, y down,
1 cu = half diagonal of the chart's active area (layout['frame'])."""
import json
import math
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi
from scipy.optimize import least_squares
from scipy.spatial import cKDTree

__all__ = ["Layout", "load_layouts", "ink_map", "find_blobs", "register", "find_chart", "find_session", "follow", "locate", "Model"]

INK_DEFICIT = 0.75            # 1 - ink / paper of the charts (ink 0.2, paper 0.8); only a starting value, measured per image
T_LO = 0.16                   # low threshold of the ink map (fraction of full ink ~ 0.2)
T_HI_FRAC = 0.60              # high threshold as a fraction of the measured ink level (above the 0.5 saddle of touching squares)


# ---------------------------------------------------------------------------------------------------------------- layout
class Layout:
    """Targets of one chart as blobs: x, y [cu], ink area [cu^2], label, element / lattice reference."""

    def __init__(self, doc, name=None):
        self.doc = doc
        self.chart_id = str(doc.get("chart_id") or name or "chart")
        self.family = str(doc.get("family", ""))
        fr = doc.get("frame") or {}
        self.half_w, self.half_h = float(fr.get("half_width", 0.8)), float(fr.get("half_height", 0.6))
        rows = []
        for la in doc.get("lattices", []):
            if la["type"] == "dot_lattice":
                a = math.pi * float(la["radius"]) ** 2
                for i, j, x, y in la["members"]:
                    rows.append((x, y, a, "L%d:%d,%d" % (la["id"], i, j), "dot"))
            elif la["type"] == "checkerboard":
                rows += self._checker_cells(la)
        for el in doc.get("elements", []):
            t, c = el.get("type"), el.get("center")
            eid = "e%d" % el.get("id", len(rows))
            if t == "disc":
                rows.append((c[0], c[1], math.pi * float(el["radius"]) ** 2, eid, "disc"))
            elif t == "square":
                rows.append((c[0], c[1], float(el["side"]) ** 2, eid, "square"))
            elif t == "ring":
                rows.append((c[0], c[1], math.pi * (float(el["r_out"]) ** 2 - float(el["r_in"]) ** 2), eid, "ring"))
            elif t in ("fiducial", "xcorner"):
                h = float(el["half_size"])
                ang = math.radians(float(el.get("angle_deg", 0.0)))
                ca, sa = math.cos(ang), math.sin(ang)
                quads = ((-1, -1), (1, 1)) if str(el.get("phase", "A")).upper() == "A" else ((1, -1), (-1, 1))
                for k, (qx, qy) in enumerate(quads):
                    dx, dy = 0.5 * h * qx, 0.5 * h * qy
                    rows.append((c[0] + ca * dx - sa * dy, c[1] + sa * dx + ca * dy, h * h, "%s.%d" % (eid, k), "quad"))
            elif t == "star":
                rows.append((c[0], c[1], 0.5 * math.pi * float(el.get("radius", el.get("r_out", 0.02))) ** 2, eid, "star"))
            elif t == "blob":
                rows.append((c[0], c[1], float(el["area"]), eid, "blob"))
            elif t == "noise_patch":
                rows.append((c[0], c[1], 0.5 * float(el["side"]) ** 2, eid, "patch"))    # a fine random pattern reads as half ink
        self._set(rows)

    def _set(self, rows, parent_idx=None):
        self.rows = rows
        self.parent_idx = np.arange(len(rows)) if parent_idx is None else np.asarray(parent_idx, int)
        self.x = np.array([r[0] for r in rows], float)
        self.y = np.array([r[1] for r in rows], float)
        self.area = np.array([r[2] for r in rows], float)
        self.label = [r[3] for r in rows]
        self.kind = [r[4] for r in rows]
        self.n = len(rows)
        self.whole = np.array([not r[4].endswith("_part") for r in rows], bool)
        self.q = np.c_[self.x, self.y] if self.n else np.zeros((0, 2))
        if self.n >= 2:
            tree = cKDTree(self.q)
            k = min(9, self.n)
            dd, ii = tree.query(self.q, k=k)
            self.nn = dd[:, 1]                                  # nearest-neighbour distance [cu]
            self.nbr = ii[:, 1:]                                # neighbour indices
            # the steps a repeating chart can slip by: neighbour difference vectors that many targets share
            v = (self.q[self.nbr[:, :4]] - self.q[:, None, :]).reshape(-1, 2)
            key = np.round(v / max(float(np.median(self.nn)), 1e-9) * 8).astype(int)
            uniq, cnt = np.unique(key, axis=0, return_counts=True)
            keep = cnt >= 0.25 * self.n
            self.slide = np.array([v[np.all(key == u, axis=1)].mean(0) for u in uniq[keep]]) if keep.any() else np.zeros((0, 2))
        else:
            self.nn, self.nbr, self.slide = np.ones(self.n), np.zeros((self.n, 0), int), np.zeros((0, 2))

    def _checker_cells(self, la):
        """dark cells of a checkerboard that lie completely inside its extent and outside the knock-out rectangles"""
        sq, ang, par = float(la["square"]), math.radians(float(la.get("angle_deg", 0.0))), int(la.get("dark_parity", 0))
        ex, ey = (float(v) for v in la["extent"])
        ox, oy = (float(v) for v in la.get("origin", (0.0, 0.0)))
        ca, sa = math.cos(ang), math.sin(ang)
        kn = [tuple(float(v) for v in k) for k in la.get("knockouts", [])]
        n = int(math.ceil(math.hypot(ex, ey) / sq)) + 1
        out = []
        for i in range(-n, n):
            for j in range(-n, n):
                if (i + j) % 2 != par:
                    continue
                cs = [(ox + ca * u * sq - sa * v * sq, oy + sa * u * sq + ca * v * sq) for u, v in ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1))]
                if all(abs(x) > ex + sq or abs(y) > ey + sq for x, y in cs):
                    continue
                poly = _clip_rect(cs, -ex, -ey, ex, ey)
                ar, cx, cy = _poly_area_centroid(poly)
                if ar < 0.03 * sq * sq:
                    continue
                if any(k[0] - 0.7 * sq <= cx <= k[2] + 0.7 * sq and k[1] - 0.7 * sq <= cy <= k[3] + 0.7 * sq for k in kn):
                    continue                                    # cells cut by a knock-out window are left out (irregular shapes)
                out.append((cx, cy, ar, "L%d:c%d,%d" % (la["id"], i, j), "cell" if ar > 0.98 * sq * sq else "cell_part"))
        return out

    def subset(self, mask):
        """the same chart with only the targets of the mask (neighbour tables rebuilt); parent_idx points back"""
        idx = np.flatnonzero(mask)
        s = object.__new__(Layout)
        s.doc, s.chart_id, s.family, s.half_w, s.half_h = self.doc, self.chart_id, self.family, self.half_w, self.half_h
        s._set([self.rows[i] for i in idx], self.parent_idx[idx])
        return s


def _clip_rect(poly, x0, y0, x1, y1):
    """Sutherland-Hodgman clip of a convex polygon [(x, y)] against an axis-aligned rectangle"""
    def clip(pts, inside, cross):
        out = []
        for k in range(len(pts)):
            a, b = pts[k - 1], pts[k]
            ia, ib = inside(a), inside(b)
            if ia and ib:
                out.append(b)
            elif ia and not ib:
                out.append(cross(a, b))
            elif not ia and ib:
                out.append(cross(a, b))
                out.append(b)
        return out

    def xcut(v):
        return lambda a, b: (v, a[1] + (b[1] - a[1]) * (v - a[0]) / (b[0] - a[0]))

    def ycut(v):
        return lambda a, b: (a[0] + (b[0] - a[0]) * (v - a[1]) / (b[1] - a[1]), v)
    pts = list(poly)
    for inside, cross in ((lambda p: p[0] >= x0, xcut(x0)), (lambda p: p[0] <= x1, xcut(x1)), (lambda p: p[1] >= y0, ycut(y0)), (lambda p: p[1] <= y1, ycut(y1))):
        if not pts:
            break
        pts = clip(pts, inside, cross)
    return pts


def _poly_area_centroid(pts):
    if len(pts) < 3:
        return 0.0, 0.0, 0.0
    a = cx = cy = 0.0
    for k in range(len(pts)):
        x0, y0 = pts[k - 1]
        x1, y1 = pts[k]
        w = x0 * y1 - x1 * y0
        a += w
        cx += (x0 + x1) * w
        cy += (y0 + y1) * w
    if abs(a) < 1e-18:
        return 0.0, 0.0, 0.0
    return abs(a) / 2.0, cx / (3.0 * a), cy / (3.0 * a)


def load_layouts(paths):
    out = []
    for p in paths:
        p = Path(p)
        out.append(Layout(json.loads(p.read_text(encoding="utf-8")), name=p.stem))
    return out


# ---------------------------------------------------------------------------------------------------------------- image side
def _grey(img):
    a = np.asarray(img, np.float64)
    return a if a.ndim == 2 else a[..., :3].mean(-1)


def ink_map(img, flat=None):
    """(D, ink level): D = 1 - brightness / paper brightness; 0 on paper, about 0.75 on solid ink"""
    g = _grey(img)
    h, w = g.shape
    if flat is not None:
        n = g / np.maximum(_grey(flat), 1e-9)
        paper = float(np.percentile(n, 92))
        d = 1.0 - n / max(paper, 1e-9)
    else:
        k = max(15, int(round(0.07 * math.hypot(h, w))) | 1)
        small = max(1, k // 16)
        gs = g[::small, ::small]
        env = ndi.maximum_filter(gs, size=max(3, k // small), mode="nearest")
        env = ndi.uniform_filter(env, size=max(3, k // small), mode="nearest")
        env = ndi.zoom(env, (h / gs.shape[0], w / gs.shape[1]), order=1)[:h, :w] if small > 1 else env
        d = 1.0 - g / np.maximum(env, 1e-9)
    solid = d[d > 0.3]
    ink = float(np.percentile(solid, 80)) if solid.size > 50 else INK_DEFICIT
    return d, float(np.clip(ink, 0.35, 1.0))


def find_blobs(d, ink=INK_DEFICIT, min_area=3.0):
    """blobs of the ink map -> dict of arrays: x, y (ink-weighted centroid), area (ink-equivalent px^2), peak, edge (touches the border),
    split (cut out of a merged region)"""
    h, w = d.shape
    t_lo, t_hi = T_LO * ink / INK_DEFICIT, T_HI_FRAC * ink
    lab_lo, n_lo = ndi.label(d > t_lo)
    if n_lo == 0:
        return {k: np.zeros(0) for k in ("x", "y", "area", "peak")} | {"edge": np.zeros(0, bool), "split": np.zeros(0, bool)}
    lab_hi, n_hi = ndi.label(d > t_hi)
    idx_lo = np.arange(1, n_lo + 1)
    # how many solid cores does each low region hold?
    owner = np.zeros(n_hi + 1, int)
    if n_hi:
        pos = ndi.maximum_position(d, lab_hi, np.arange(1, n_hi + 1))
        owner[1:] = [lab_lo[int(p[0]), int(p[1])] for p in pos]
    cores = np.bincount(owner[1:], minlength=n_lo + 1) if n_hi else np.zeros(n_lo + 1, int)
    dpos = np.clip(d, 0.0, None)
    out = {k: [] for k in ("x", "y", "area", "peak", "edge", "split")}

    def add(labels, ids, split):
        if len(ids) == 0:
            return
        m = ndi.sum(dpos, labels, ids)
        cy, cx = np.array(ndi.center_of_mass(dpos, labels, ids)).T.reshape(2, -1)
        pk = ndi.maximum(d, labels, ids)
        sl = ndi.find_objects(labels)
        edge = np.array([sl[i - 1] is None or sl[i - 1][0].start == 0 or sl[i - 1][1].start == 0 or sl[i - 1][0].stop == h or sl[i - 1][1].stop == w
                         for i in ids])
        out["x"].append(cx)
        out["y"].append(cy)
        out["area"].append(np.asarray(m) / ink)
        out["peak"].append(np.asarray(pk))
        out["edge"].append(edge)
        out["split"].append(np.full(len(ids), split))
    add(lab_lo, idx_lo[cores[1:] <= 1], False)
    multi = np.flatnonzero(cores[1:] > 1) + 1
    if len(multi):
        ids = np.flatnonzero(np.isin(owner, multi))
        ids = ids[ids > 0]
        # a core cut at the high threshold has lost its rim: give the rim back by the ratio of the two thresholds (first order)
        add(lab_hi, ids, True)
        out["area"][-1] = out["area"][-1] * 1.0 + ndi.sum(np.ones_like(d), lab_hi, ids) * (1.0 - T_HI_FRAC) * 0.5
    res = {k: np.concatenate(v) if v else np.zeros(0) for k, v in out.items()}
    res["edge"], res["split"] = res["edge"].astype(bool), res["split"].astype(bool)
    keep = res["area"] >= min_area
    return {k: v[keep] for k, v in res.items()}


# ---------------------------------------------------------------------------------------------------------------- model
class Model:
    """chart point q [cu] -> image point p [px]:
        q' = q - q0;  rho = |q'|;  r = R(psi) q' (a1 + a3 rho^2 + a5 rho^4 + a7 rho^6);  p = c + r / (1 + kx r_x + ky r_y)
    c = distortion centre (the image centre unless fitted), kx, ky = perspective (chart or sensor tilt)."""
    NAMES = ("psi", "q0x", "q0y", "a1", "a3", "a5", "a7", "kx", "ky", "a9")

    def __init__(self, c, psi, q0, a1):
        self.c = np.array(c, float)
        self.p = np.array([psi, q0[0], q0[1], a1, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], float)

    def copy(self):
        m = Model(self.c, 0.0, (0.0, 0.0), 1.0)
        m.p = self.p.copy()
        return m

    @staticmethod
    def _map(p, c, q):
        psi, q0x, q0y, a1, a3, a5, a7, kx, ky, a9 = p
        dx, dy = q[:, 0] - q0x, q[:, 1] - q0y
        r2 = dx * dx + dy * dy
        f = a1 + r2 * (a3 + r2 * (a5 + r2 * (a7 + r2 * a9)))
        cs, sn = math.cos(psi), math.sin(psi)
        rx, ry = (cs * dx - sn * dy) * f, (sn * dx + cs * dy) * f
        den = 1.0 + kx * rx + ky * ry
        return np.c_[c[0] + rx / den, c[1] + ry / den]

    def map(self, q):
        return self._map(self.p, self.c, np.atleast_2d(np.asarray(q, float)))

    def local_scale(self, q):
        """px per cu around the chart points q (mean of the two axes)"""
        q = np.atleast_2d(np.asarray(q, float))
        e = 1e-4
        a = self.map(q + [e, 0]) - self.map(q - [e, 0])
        b = self.map(q + [0, e]) - self.map(q - [0, e])
        return np.sqrt(np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0])) / (2 * e)

    def fit(self, q, p, free, weights=None):
        """robust least squares on the listed parameter names; returns the rms residual [px]"""
        idx = [self.NAMES.index(n) for n in free]
        x0 = self.p[idx].copy()
        scale = np.array([{"psi": 0.01, "q0x": 0.01, "q0y": 0.01, "a1": 10.0, "a3": 10.0, "a5": 10.0, "a7": 10.0, "a9": 10.0, "kx": 1e-5, "ky": 1e-5}[n] for n in free])
        w = np.ones(len(q)) if weights is None else np.asarray(weights, float)

        def res(x):
            pp = self.p.copy()
            pp[idx] = x
            return ((self._map(pp, self.c, q) - p) * w[:, None]).ravel()
        r = least_squares(res, x0, x_scale=scale, loss="soft_l1", f_scale=1.0, max_nfev=60)
        self.p[idx] = r.x
        e = self.map(q) - p
        return float(np.sqrt(np.mean(np.sum(e * e, axis=1))))

    def as_dict(self):
        d = {n: float(v) for n, v in zip(self.NAMES, self.p)}
        d.update({"cx": float(self.c[0]), "cy": float(self.c[1]), "roll_deg": math.degrees(float(self.p[0]))})
        return d


# ---------------------------------------------------------------------------------------------------------------- registration
def _match(pred, tol, tree, det_area, exp_area, used_once=True):
    """nearest blob of every predicted target within its tolerance and with a compatible size -> (target idx, blob idx)"""
    dist, j = tree.query(pred, k=1)
    ok = dist <= tol
    ok &= j < len(det_area)
    jj = np.where(ok, j, 0)
    ratio = det_area[jj] / np.maximum(exp_area, 1e-9)
    ok &= (ratio > 0.45) & (ratio < 2.2)
    ti, bi, dd = np.flatnonzero(ok), j[ok], dist[ok]
    if used_once and len(bi):
        order = np.argsort(dd)
        seen, keep = set(), []
        for o in order:
            if bi[o] not in seen:
                seen.add(bi[o])
                keep.append(o)
        keep = np.array(sorted(keep), int)
        ti, bi = ti[keep], bi[keep]
    return ti, bi


def _grow(lay, blobs, tree, pts, model, shape, max_rho=None):
    """inside-out growth from a similarity start; returns (model, target idx, blob idx, rms)"""
    h, w = shape
    q, m = lay.q, model.copy()
    rho_all = np.hypot(q[:, 0] - m.p[1], q[:, 1] - m.p[2])
    r_max = float(rho_all.max()) + 1e-6 if max_rho is None else max_rho
    rad = max(0.22, 3.5 * float(np.median(lay.nn)))
    ti = bi = np.zeros(0, int)
    rms = float("inf")
    while True:
        rho = np.hypot(q[:, 0] - m.p[1], q[:, 1] - m.p[2])
        sel = np.flatnonzero(rho <= rad)
        if len(sel) == 0:
            sel = np.argsort(rho)[:min(6, lay.n)]
        pred = m.map(q[sel])
        ls = m.local_scale(q[sel])
        tol = np.maximum(1.5, 0.32 * lay.nn[sel] * ls)
        t, b = _match(pred, tol, tree, blobs["area"], lay.area[sel] * ls * ls)
        ti, bi = sel[t], b
        rms = _fit(lay, m, ti, bi, pts, rms)
        if rad >= r_max:
            break
        rad = min(rad * 1.3, r_max)
    # a sparse chart on a strongly distorting lens: the centre scale alone does not reach the outer targets.  Scan the cubic term
    # (the scale at the radius matched so far is kept) and take the value that explains most targets, then fit again.
    pred = m.map(q)
    inside = (pred[:, 0] > 2) & (pred[:, 1] > 2) & (pred[:, 0] < w - 3) & (pred[:, 1] < h - 3)
    if lay.n <= 120 and len(ti) >= 3 and len(ti) < 0.85 * int(inside.sum()):
        rin = float(np.median(np.hypot(q[ti, 0] - m.p[1], q[ti, 1] - m.p[2])))
        best_n, best_m, best_t = _scan_cubic(lay, m, rin, tree, blobs, n_steps=49)
        if best_n <= len(ti):
            best_m = None
        if best_m is not None:
            m, (ti, bi) = best_m, best_t
            for _ in range(3):
                rms = _fit(lay, m, ti, bi, pts, rms)
                pr = m.map(q)
                ls = m.local_scale(q)
                ti, bi = _match(pr, np.maximum(1.5, 0.32 * lay.nn * ls), tree, blobs["area"], lay.area * ls * ls)
            rms = _fit(lay, m, ti, bi, pts, rms)
    # targets the smooth model misses (strong distortion towards the corners): follow the neighbours.  The position of an unmatched
    # target is predicted from the model plus the residual of the matched targets around it; repeated while new ones are found.
    for _ in range(6):
        if len(ti) < 6 or len(ti) >= lay.n:
            break
        pred = m.map(q)
        res = pts[bi] - pred[ti]
        un = np.setdiff1d(np.arange(lay.n), ti, assume_unique=False)
        un = un[(pred[un, 0] > -20) & (pred[un, 1] > -20) & (pred[un, 0] < w + 20) & (pred[un, 1] < h + 20)]
        if len(un) == 0:
            break
        med = float(np.median(lay.nn))
        corr, d1 = _local_residual(q[un], q[ti], res, 0.5 * med)
        near = d1 <= np.maximum(2.6 * lay.nn[un], 2.5 * med)
        if not near.any():
            break
        un, corr, d1 = un[near], corr[near], d1[near]
        ls = m.local_scale(q[un])
        free = np.ones(len(pts), bool)
        free[bi] = False
        tol = np.maximum(np.maximum(1.5, 0.3 * lay.nn[un] * ls), 0.10 * d1 * ls)
        if len(pts) >= 2:
            d2, j2 = tree.query(pred[un] + corr, k=2)
            dist, j = d2[:, 0], j2[:, 0]
            alone = (d2[:, 1] > np.maximum(tol, 1.8 * dist)) | ~free[j2[:, 1]]
        else:
            dist, j = tree.query(pred[un] + corr, k=1)
            alone = np.ones(len(un), bool)
        ok = (dist <= tol) & free[j] & alone
        ratio = blobs["area"][j] / np.maximum(lay.area[un] * ls * ls, 1e-9)
        ok &= (ratio > 0.45) & (ratio < 2.2)
        if not ok.any():
            break
        cand_t, cand_b, cand_d = un[ok], j[ok], dist[ok]
        order = np.argsort(cand_d)
        seen, keep = set(), []
        for o in order:
            if cand_b[o] not in seen:
                seen.add(cand_b[o])
                keep.append(o)
        ti = np.r_[ti, cand_t[keep]]
        bi = np.r_[bi, cand_b[keep]]
        rms = _fit(lay, m, ti, bi, pts, rms)
    return m, ti, bi, rms


def _local_residual(qq, qm, rm, soft, k=8):
    """residual [px] of the smooth model at the chart points qq, read from the matched targets (qm, residuals rm) around each point:
    a weighted plane through the k nearest ones (so a residual that grows towards a corner is followed), the weighted mean when there
    are too few.  soft = softening distance of the weights [cu].  Returns (residual (N, 2), distance to the nearest matched target)."""
    kt = cKDTree(qm)
    k = min(k, len(qm))
    dd, ii = kt.query(qq, k=k)
    dd, ii = dd.reshape(len(qq), k), ii.reshape(len(qq), k)
    w = 1.0 / (dd + soft) ** 2
    out = (rm[ii] * w[..., None]).sum(1) / w.sum(1, keepdims=True)
    if k >= 5:
        dq = qm[ii] - qq[:, None, :]                                    # (N, k, 2)
        A = np.concatenate([np.ones((len(qq), k, 1)), dq], axis=2)      # plane: r = c0 + c1 dx + c2 dy, value at the point = c0
        Aw = A * w[..., None]
        N = np.einsum("nki,nkj->nij", Aw, A)
        b = np.einsum("nki,nkj->nij", Aw, rm[ii])
        good = np.linalg.cond(N) < 1e8
        if good.any():
            sol = np.linalg.solve(N[good] + 1e-12 * np.eye(3), b[good])
            plane = sol[:, 0, :]
            lim = 3.0 * np.abs(rm[ii][good]).max(axis=1) + 1.0          # never further out than the residuals seen nearby allow
            ok = np.all(np.abs(plane) <= lim, axis=1)
            idx = np.flatnonzero(good)[ok]
            out[idx] = plane[ok]
    return out, dd[:, 0]


def _scan_cubic(lay, m, rin, tree, blobs, n_steps=25, span=0.6):
    """few targets on a strongly distorting lens: try cubic terms from -span to +span (relative to the scale at chart radius rin,
    which is kept) and return (matches, model, (target idx, blob idx)) of the value that explains most targets"""
    q = lay.q
    s_in = m.p[3] + m.p[4] * rin * rin
    best = (-1, None, None)
    for delta in np.linspace(-span, span, n_steps):
        mm = m.copy()
        mm.p[4] = delta * s_in
        mm.p[3] = s_in - mm.p[4] * rin * rin
        mm.p[5:7] = 0.0
        mm.p[9] = 0.0
        pr = mm.map(q)
        ls = mm.local_scale(q)
        t2, b2 = _match(pr, np.maximum(1.5, 0.32 * lay.nn * ls), tree, blobs["area"], lay.area * ls * ls)
        if len(t2) > best[0]:
            best = (len(t2), mm, (t2, b2))
    return best


def _fit(lay, m, ti, bi, pts, rms):
    """fit the model on the matched whole targets; the number of free terms follows how many there are and how far they spread"""
    use = lay.whole[ti]
    tq, tp = lay.q[ti][use], pts[bi][use]
    n = len(tq)
    if n < 3:
        return rms
    free = ["psi", "q0x", "q0y", "a1"]
    spread = float(np.hypot(*(tq - tq.mean(0)).T).max())
    if n >= 8 and spread > 0.3:
        free.append("a3")
    if n >= 30 and spread > 0.55:
        free.append("a5")
    if n >= 60 and spread > 0.8:
        free.append("a7")
    if n >= 150 and spread > 0.9:
        free.append("a9")
    if n >= 40 and spread > 0.6:
        free += ["kx", "ky"]
    return m.fit(tq, tp, free)


def _score(lay, blobs, m, ti, bi, shape):
    """Dice agreement of matched targets against the targets expected in the frame and the blobs seen.  A target counts as expected
    when its centre falls inside the frame (a target cut by the image border is still seen as a blob), every blob counts as seen."""
    h, w = shape
    pred = m.map(lay.q)
    ls = m.local_scale(lay.q)
    inside = (pred[:, 0] >= 0) & (pred[:, 1] >= 0) & (pred[:, 0] <= w - 1) & (pred[:, 1] <= h - 1)
    visible = inside & (lay.area * ls * ls >= 4.0)
    n_exp = int(visible.sum())
    n_det = int(len(blobs["x"]))
    n_ok = int(np.isin(ti, np.flatnonzero(visible)).sum())
    dice = 2.0 * n_ok / max(n_exp + n_det, 1)
    return {"dice": float(dice), "matched": int(len(ti)), "matched_visible": n_ok, "expected": n_exp, "blobs": n_det,
            "missing": int(n_exp - n_ok), "unexplained": int(n_det - len(set(bi.tolist())))}


def register(lay, blobs, shape, roll_max_deg=12.0, quarter_turns=(0,), scale_range=(0.55, 1.6), shift_max=0.3, top=10, slide=True):
    """best mapping of one layout onto the blobs -> dict (model, matches, score) or None"""
    h, w = shape
    n_b = len(blobs["x"])
    s_nom = 0.5 * math.hypot(w, h)                             # px per cu when the chart fills the frame
    s_lo, s_hi = scale_range[0] * s_nom, scale_range[1] * s_nom
    full = lay
    lay = full.subset(full.area * (0.8 * s_nom) ** 2 >= 3.0)   # targets too small to be seen at this resolution take no part
    if lay.n < 3 or n_b < 3:
        return None
    pts = np.c_[blobs["x"], blobs["y"]]
    tree = cKDTree(pts)
    c0 = np.array([(w - 1) / 2.0, (h - 1) / 2.0])
    # --- blob pairs near the image centre
    order = np.argsort(np.hypot(*(pts - c0).T))
    cen = order[:min(14, n_b)]
    kb = min(5, n_b)
    _, nb_b = tree.query(pts[cen], k=kb)
    pa, pb = np.repeat(cen, kb - 1), nb_b[:, 1:].ravel()
    # --- layout pairs: every target near the chart centre with its neighbours
    zone = (np.hypot(*(pts[cen] - c0).T).max() / s_lo) + shift_max * 1.25
    la = np.flatnonzero(np.hypot(lay.x, lay.y) <= max(zone, 3 * float(np.median(lay.nn))))
    if len(la) < 2:
        la = np.argsort(np.hypot(lay.x, lay.y))[:min(lay.n, 12)]
    A = np.repeat(la, lay.nbr.shape[1])
    B = lay.nbr[la].ravel()
    vq = lay.q[B] - lay.q[A]
    lq, aq = np.hypot(vq[:, 0], vq[:, 1]), np.arctan2(vq[:, 1], vq[:, 0])
    votes = {}
    rmax = math.radians(roll_max_deg)
    for a, b in zip(pa, pb):
        vp = pts[b] - pts[a]
        lp, ap = math.hypot(*vp), math.atan2(vp[1], vp[0])
        s = lp / np.maximum(lq, 1e-12)
        psi = (ap - aq + math.pi) % (2 * math.pi) - math.pi
        ok = (s >= s_lo) & (s <= s_hi)
        rot_ok = np.zeros(len(s), bool)
        for kq in quarter_turns:
            dpsi = (psi - kq * math.pi / 2 + math.pi) % (2 * math.pi) - math.pi
            rot_ok |= np.abs(dpsi) <= rmax
        ok &= rot_ok
        ra, rb = np.sqrt(blobs["area"][a] / lay.area[A]) / s, np.sqrt(blobs["area"][b] / lay.area[B]) / s
        ok &= (ra > 0.5) & (ra < 2.0) & (rb > 0.5) & (rb < 2.0)
        for k in np.flatnonzero(ok):
            cs, sn = math.cos(psi[k]), math.sin(psi[k])
            qa = lay.q[A[k]]
            cx = pts[a][0] - s[k] * (cs * qa[0] - sn * qa[1])
            cy = pts[a][1] - s[k] * (sn * qa[0] + cs * qa[1])
            if math.hypot(cx - c0[0], cy - c0[1]) > shift_max * s_nom:
                continue
            key = (int(round(math.log(s[k]) / 0.04)), int(round(psi[k] / math.radians(1.5))), int(round(cx / (0.3 * lp))), int(round(cy / (0.3 * lp))))
            v = votes.get(key)
            if v is None:
                votes[key] = [1, s[k], psi[k], cx, cy, qa[0], qa[1]]
            else:
                v[0] += 1
                v[1] += s[k]
                v[2] += psi[k]
                v[3] += cx
                v[4] += cy
                v[5] += qa[0]
                v[6] += qa[1]
    if not votes:
        return None
    hyp = [(v[0], v[1] / v[0], v[2] / v[0], v[3] / v[0], v[4] / v[0], v[5] / v[0], v[6] / v[0]) for v in votes.values()]
    sparse = lay.n <= 120
    # --- quick consensus near the centre, ties broken by the smaller shift
    n_near = min(lay.n, 24)
    scored = []
    for nv, s, psi, cx, cy, qax, qay in sorted(hyp, key=lambda t: -t[0])[:(60 if sparse else 400)]:
        cs, sn = math.cos(psi), math.sin(psi)
        q0 = np.array([-(cs * (cx - c0[0]) + sn * (cy - c0[1])) / s, -(-sn * (cx - c0[0]) + cs * (cy - c0[1])) / s])
        m = Model(c0, psi, q0, s)
        if sparse:
            cnt, mm, _ = _scan_cubic(lay, m, float(math.hypot(qax - q0[0], qay - q0[1])), tree, blobs)
            pred = mm.map(lay.q)
            inside = (pred[:, 0] > 2) & (pred[:, 1] > 2) & (pred[:, 0] < w - 3) & (pred[:, 1] < h - 3)
            scored.append((cnt - 0.5 * (int(inside.sum()) - cnt), nv, -math.hypot(cx - c0[0], cy - c0[1]), mm))
            continue
        sel = np.argsort(np.hypot(lay.x - q0[0], lay.y - q0[1]))[:n_near]
        pred = m.map(lay.q[sel])
        t, b = _match(pred, np.maximum(1.5, 0.3 * lay.nn[sel] * s), tree, blobs["area"], lay.area[sel] * s * s)
        inside = (pred[:, 0] > 2) & (pred[:, 1] > 2) & (pred[:, 0] < w - 3) & (pred[:, 1] < h - 3)
        sc = len(t) - 0.5 * (int(inside.sum()) - len(t))
        scored.append((sc, nv, -math.hypot(cx - c0[0], cy - c0[1]), m))
    if not scored:
        return None
    scored.sort(key=lambda t: (-t[0], -t[1], -t[2]))
    best = None
    seen = []
    for sc, _, _, m0 in scored[:top]:
        m, ti, bi, rms = _grow(lay, blobs, tree, pts, m0, shape)
        if len(ti) < 3:
            continue
        key = (round(m.p[1] / max(float(np.median(lay.nn)), 1e-9) * 2), round(m.p[2] / max(float(np.median(lay.nn)), 1e-9) * 2), round(m.p[0] / 0.02))
        if key in seen:
            continue
        seen.append(key)
        st = _score(lay, blobs, m, ti, bi, shape)
        cand = {"model": m, "ti": ti, "bi": bi, "rms_px": rms, **st}
        if best is None or cand["dice"] > best["dice"] + 1e-9:
            best = cand
    if best is None:
        return None
    best["slides"] = 0
    best["runner_up_dice"] = None
    best["sub"] = lay
    best["ti_full"] = lay.parent_idx[best["ti"]]
    best["_ctx"] = (tree, pts)
    if slide:
        best = slide_search(best, blobs, shape)
    return best


def slide_search(best, blobs, shape, span=2, rounds=6):
    """A repeating chart (dot grid, checkerboard) can be registered a whole number of pitches off: the middle of the chart looks the
    same.  All shifts i v1 + j v2 (|i|, |j| <= span) of the two basis steps are grown and scored; the chart border, cut cells and any
    irregular mark make the right one stand out.  Equal agreement (within 0.004): the smaller chart offset wins.  Repeats while the
    best lies on the rim of the window."""
    lay = best["sub"]
    tree, pts = best["_ctx"]
    if len(lay.slide) < 2 or best["dice"] < 0.45:
        return best
    v = sorted(lay.slide, key=lambda u: float(np.hypot(*u)))
    v1 = v[0]
    v2 = next((u for u in v[1:] if abs(v1[0] * u[1] - v1[1] * u[0]) > 0.3 * np.hypot(*v1) * np.hypot(*u)), None)
    if v2 is None:
        return best

    def key(c):
        return (-round(c["dice"] / 0.004), float(np.hypot(c["model"].p[1], c["model"].p[2])))
    slides = 0
    for _ in range(rounds):
        cands = [(0, 0, best)]
        for i in range(-span, span + 1):
            for j in range(-span, span + 1):
                if i == 0 and j == 0:
                    continue
                m0 = best["model"].copy()
                m0.p[1] += i * v1[0] + j * v2[0]
                m0.p[2] += i * v1[1] + j * v2[1]
                m, ti, bi, rms = _grow(lay, blobs, tree, pts, m0, shape)
                if len(ti) < 3:
                    continue
                st = _score(lay, blobs, m, ti, bi, shape)
                cands.append((i, j, {"model": m, "ti": ti, "bi": bi, "rms_px": rms, **st}))
        cands.sort(key=lambda c: key(c[2]))
        i, j, top = cands[0]
        others = [c[2]["dice"] for c in cands[1:]]
        if top is best:
            best["runner_up_dice"] = max(others) if others else None
            break
        for k in ("sub", "_ctx"):
            top[k] = best[k]
        top["ti_full"] = lay.parent_idx[top["ti"]]
        slides += abs(i) + abs(j)
        top["runner_up_dice"] = max(c[2]["dice"] for c in cands[1:]) if len(cands) > 1 else None
        best = top
        if max(abs(i), abs(j)) < span:
            break
    best["slides"] = slides
    return best





# ---------------------------------------------------------------------------------------------------------------- top level
def _rescue_marks(lay, m, tf, bi, blobs, shape):
    """Corner marks (two small squares touching at a corner) that the smooth model misses far out, where the lattice of the chart
    has ended and strong distortion is not followed any more: such a mark is found as a PAIR of blobs nobody claimed, with the
    spacing, direction and sizes the layout expects, and only when exactly one such pair lies near the predicted place.
    Returns (target indices, blob indices) of the pairs found, two entries per mark; the model and the other matches are left as
    they are, and locate() uses a pair only for places at that mark."""
    h, w = shape
    pts = np.c_[blobs["x"], blobs["y"]]
    none = (np.zeros(0, int), np.zeros(0, int))
    if len(tf) < 6 or len(pts) < 2:
        return none
    groups = {}
    for i in range(lay.n):
        if lay.kind[i] == "quad":
            groups.setdefault(str(lay.label[i]).rsplit(".", 1)[0], []).append(i)
    have = set(int(v) for v in tf)
    free = np.ones(len(pts), bool)
    free[bi] = False
    todo = [idx for idx in groups.values() if len(idx) == 2 and not (idx[0] in have or idx[1] in have)]
    if not todo or not free.any():
        return none
    fidx = np.flatnonzero(free)
    ftree = cKDTree(pts[fidx])
    use = lay.whole[tf]
    pred = m.map(lay.q)
    res = pts[bi[use]] - pred[tf[use]]
    sp = float(np.median(lay.nn[tf[use]])) if use.any() else float(np.median(lay.nn))
    add_t, add_b = [], []
    for i0, i1 in todo:
        qc = 0.5 * (lay.q[i0] + lay.q[i1])
        corr, d1 = _local_residual(qc[None, :], lay.q[tf[use]], res, 0.5 * max(sp, 1e-9))
        ls = float(m.local_scale(qc[None, :])[0])
        pa, pb = pred[i0] + corr[0], pred[i1] + corr[0]
        c_pred, v = 0.5 * (pa + pb), pb - pa
        L = float(np.hypot(*v))
        if L < 0.5 or not (-0.05 * w <= c_pred[0] <= 1.05 * w and -0.05 * h <= c_pred[1] <= 1.05 * h):
            continue
        R = max(6.0, 0.45 * float(d1[0]) * ls)
        near = fidx[ftree.query_ball_point(c_pred, R + L)]
        near = [int(k) for k in near if k not in add_b]
        cands = []
        for ka in near:
            for kb in near:
                if ka == kb:
                    continue
                u = pts[kb] - pts[ka]
                Lu = float(np.hypot(*u))
                if not 0.5 * L <= Lu <= 2.0 * L or float(u @ v) < 0.82 * Lu * L:
                    continue
                ra = blobs["area"][ka] / max(lay.area[i0] * ls * ls, 1e-9)
                rb = blobs["area"][kb] / max(lay.area[i1] * ls * ls, 1e-9)
                if not (0.3 < ra < 3.0 and 0.3 < rb < 3.0):
                    continue
                if float(np.hypot(*(0.5 * (pts[ka] + pts[kb]) - c_pred))) <= R:
                    cands.append((ka, kb))
        if len(cands) == 1:
            add_t += [i0, i1]
            add_b += [cands[0][0], cands[0][1]]
    return np.array(add_t, int), np.array(add_b, int)


CHART_TIE = 0.03     # two layouts whose match scores differ by less than this cannot be told apart on this picture
LOW_MATCH = 0.90     # below this match score the recognition is doubtful (e.g. a lattice chart shot a quarter turn round)


def find_chart(img, layouts, flat=None, **opts):
    """Recognise the chart of a picture.  layouts: list of Layout.  Returns a dict:
        chart_id, score (Dice 0..1), candidates [{chart_id, dice}], model, targets [{label, kind, x, y, found, residual_px}], quality"""
    d, ink = ink_map(img, flat)
    blobs = find_blobs(d, ink)
    shape = d.shape
    res = []
    coarse = None
    for lay in layouts:
        r = register(lay, blobs, shape, slide=False, **opts)
        if any(k in ("star", "patch") for k in lay.kind):       # marks with fine inner structure break into pieces: look again, smoothed
            if coarse is None:
                coarse = find_blobs(ndi.gaussian_filter(d, max(1.5, 0.002 * math.hypot(*shape))), ink)
            r2 = register(lay, coarse, shape, slide=False, **opts)
            if r2 is not None and (r is None or r2["dice"] > r["dice"]):
                r = r2
                r["_blobs"] = coarse
        res.append((lay, r))
    ranked = sorted(res, key=lambda t: -(t[1]["dice"] if t[1] else -1.0))
    if ranked and ranked[0][1] is not None:
        blobs = ranked[0][1].get("_blobs", blobs)
        used = ranked[0][1].get("_blobs")
        ranked[0] = (ranked[0][0], slide_search(ranked[0][1], blobs, shape))
        if used is not None:
            ranked[0][1]["_blobs"] = used
    cands = [{"chart_id": lay.chart_id, "dice": (None if r is None else round(r["dice"], 4)), "matched": (0 if r is None else r["matched"])} for lay, r in ranked]
    lay, r = ranked[0]
    out = {"ink_level": ink, "n_blobs": int(len(blobs["x"])), "candidates": cands, "image_shape": [int(shape[0]), int(shape[1])]}
    if r is None or r["dice"] < 0.35 or r["matched"] < 4:
        nothing = len(blobs["x"]) < 3 and float(np.percentile(d, 99.5)) < 0.1
        out.update({"chart_id": "flat" if nothing else None, "score": 0.0 if not nothing else 1.0, "targets": [], "model": None,
                    "quality": {"reason": "no ink found: a flat field" if nothing else "no layout fits the blobs"}})
        return out
    m = r["model"]
    r["mark_t"], r["mark_b"] = _rescue_marks(lay, m, r["ti_full"], r["bi"], blobs, shape)
    rescued = len(r["mark_t"])
    if rescued:
        r["matched"], r["missing"], r["unexplained"] = r["matched"] + rescued, max(r["missing"] - rescued, 0), max(r["unexplained"] - rescued, 0)
    tf = r["ti_full"]
    pred = m.map(lay.q)
    found = np.zeros(lay.n, bool)
    found[tf] = True
    pos = pred.copy()
    pts = np.c_[blobs["x"], blobs["y"]]
    pos[tf] = pts[r["bi"]]
    resid = np.full(lay.n, np.nan)
    resid[tf] = np.hypot(*(pts[r["bi"]] - pred[tf]).T)
    if rescued:
        found[r["mark_t"]] = True
        pos[r["mark_t"]] = pts[r["mark_b"]]
    targets = [{"label": lay.label[i], "kind": lay.kind[i], "x": float(pos[i, 0]), "y": float(pos[i, 1]), "found": bool(found[i]),
                "residual_px": (None if not (found[i] and np.isfinite(resid[i])) else float(resid[i]))} for i in range(lay.n)]
    second = next((c for c in cands[1:] if c["dice"] is not None), None)
    # layouts that fit this picture as well as the chosen one (e.g. two charts whose visible marks are the same on a reduced picture)
    alike = [c["chart_id"] for c in cands[1:] if c["dice"] is not None and r["dice"] - c["dice"] < CHART_TIE]
    amb = r.get("runner_up_dice")
    out.update({"chart_id": lay.chart_id, "score": float(r["dice"]), "model": m.as_dict(), "targets": targets,
                "quality": {"matched": r["matched"], "expected_in_frame": r["expected"], "missing": r["missing"], "unexplained_blobs": r["unexplained"],
                            "rms_px": r["rms_px"], "max_px": float(np.nanmax(resid)) if found.any() else None, "slides": r.get("slides", 0),
                            "marks_found_as_pairs": int(rescued // 2),
                            "repeat_margin": (None if amb is None else float(r["dice"] - amb)),
                            "ambiguous_repeat": bool(amb is not None and r["dice"] - amb < 0.008),
                            "next_chart": (None if second is None else second["chart_id"]),
                            "chart_margin": (None if second is None else float(r["dice"] - second["dice"])),
                            "ambiguous_chart": bool(alike), "charts_alike": alike, "low_match": bool(r["dice"] < LOW_MATCH)}})
    out["_internal"] = {"layout": lay, "result": r, "blobs": blobs, "model": m}
    return out


def follow(result, reference):
    """Refit a chart with few targets on the lens model of a chart with many (same camera, same session): the radial law, the centre
    and the perspective terms are taken from the reference; only the pose of this chart is fitted (roll, offset, scale k, the scale
    entering as a_n k^n).  Changes result in place; returns the rms residual [px] or None when it was not applied."""
    it, rf = result.get("_internal"), reference.get("_internal")
    if not it or not rf or it is rf:
        return None
    lay, r, blobs = it["layout"], it["result"], it["blobs"]
    use = lay.whole[r["ti_full"]]
    tq, tp = lay.q[r["ti_full"]][use], np.c_[blobs["x"], blobs["y"]][r["bi"]][use]
    if len(tq) < 3:
        return None
    ref = rf["model"]
    m = it["model"]
    k0 = m.p[3] / ref.p[3] if ref.p[3] else 1.0

    def build(x):
        mm = ref.copy()
        k = math.exp(x[3])
        mm.p[0], mm.p[1], mm.p[2] = x[0], x[1], x[2]
        mm.p[3:7] = ref.p[3:7] * np.array([k, k ** 3, k ** 5, k ** 7])
        mm.p[9] = ref.p[9] * k ** 9
        return mm

    def res(x):
        return (build(x).map(tq) - tp).ravel()
    sol = least_squares(res, [m.p[0], m.p[1], m.p[2], math.log(max(k0, 1e-6))], x_scale=[0.01, 0.01, 0.01, 0.01], loss="soft_l1", f_scale=1.0, max_nfev=80)
    mm = build(sol.x)
    e = mm.map(tq) - tp
    rms = float(np.sqrt(np.mean(np.sum(e * e, axis=1))))
    it["model"] = r["model"] = mm
    result["model"] = mm.as_dict()
    result["quality"]["followed"] = reference.get("chart_id")
    result["quality"]["rms_px"] = rms
    pred = mm.map(lay.q)
    for i, tg in enumerate(result["targets"]):
        if not tg["found"]:
            tg["x"], tg["y"] = float(pred[i, 0]), float(pred[i, 1])
    return rms


def find_session(shots, layouts, **opts):
    """Several charts taken with the same camera.  shots: {name: (image, flat or None)}.  Every picture is recognised on its own; the
    chart with the most matched targets then lends its lens model to the charts with few targets (see follow)."""
    out = {n: find_chart(img, layouts, flat=fl, **opts) for n, (img, fl) in shots.items()}
    ok = [r for r in out.values() if r.get("model")]
    if ok:
        ref = max(ok, key=lambda r: r["quality"]["matched"])
        if ref["quality"]["matched"] >= 60:
            for r in ok:
                if r is not ref and r["quality"]["matched"] < 60:
                    follow(r, ref)
    return out


def locate(result, q, with_support=False):
    """image position of chart points q [cu] with the fitted model plus the local residual of the nearest matched targets.
    with_support: also the distance from each point to the nearest target that was really seen in the picture, in units of the
    typical spacing of the chart's targets (0 = a seen target sits there; large = the position is calculated from targets far away)"""
    it = result["_internal"]
    lay, r, m, blobs = it["layout"], it["result"], it["model"], it["blobs"]
    q = np.atleast_2d(np.asarray(q, float))
    p = m.map(q)
    use = lay.whole[r["ti_full"]]
    tf = r["ti_full"][use]
    sup = np.full(len(q), np.inf)
    if len(tf) >= 4:
        pts = np.c_[blobs["x"], blobs["y"]]
        res = pts[r["bi"][use]] - m.map(lay.q[tf])
        sp = float(np.median(r["sub"].nn))
        corr, d1 = _local_residual(q, lay.q[tf], res, 0.5 * sp)
        p = p + np.where((d1 < 4.0 * sp)[:, None], corr, 0.0)
        sup = d1 / max(sp, 1e-12)
    mt, mb = r.get("mark_t"), r.get("mark_b")
    if mt is not None and len(mt):                           # marks found as a pair of blobs: used only for places at the mark itself
        pts = np.c_[blobs["x"], blobs["y"]]
        for k in range(0, len(mt), 2):
            qa, qb = lay.q[mt[k]], lay.q[mt[k + 1]]
            size = float(np.hypot(*(qb - qa)))
            shift = 0.5 * ((pts[mb[k]] - m.map(qa[None, :])[0]) + (pts[mb[k + 1]] - m.map(qb[None, :])[0]))
            at = np.hypot(*(q - 0.5 * (qa + qb)).T) <= 1.5 * size
            if at.any():
                p[at] = m.map(q[at]) + shift
                sup[at] = 0.0
    return (p, sup) if with_support else p
