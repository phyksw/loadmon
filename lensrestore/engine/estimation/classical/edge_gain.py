from __future__ import annotations
import json
import math
from pathlib import Path
from typing import Any, Optional
import numpy as np
from scipy import ndimage as ndi
FIT_BAND = (0.02, 0.4)
F_GRID = np.round(np.arange(FIT_BAND[0], FIT_BAND[1] + 1e-09, 0.01), 4)
CLEAR_PX = 14
HALF_W_PX = 26
RING_TOL = 0.03
SIDE_PX = (30.0, 110.0)
TABLE = {'S': 7, 'half_px': 24, 'n_pupil': 64}
VERSION = 1

def find_square(img: np.ndarray) -> Optional[tuple]:
    lo, hi = (np.percentile(img, 5), np.percentile(img, 95))
    if not hi > lo:
        return None
    dark = img < 0.5 * (lo + hi)
    lab, n = ndi.label(dark)
    if n == 0:
        return None
    h, w = img.shape
    idx = list(range(1, n + 1))
    sizes = ndi.sum(dark, lab, idx)
    cms = ndi.center_of_mass(dark, lab, idx)
    best = min(range(n), key=lambda i: math.hypot(cms[i][1] - w / 2.0, cms[i][0] - h / 2.0) - 0.001 * sizes[i])
    m = lab == best + 1
    side = math.sqrt(float(m.sum()))
    if not SIDE_PX[0] <= side <= SIDE_PX[1]:
        return None
    ys, xs = np.nonzero(m)
    if xs.min() == 0 or ys.min() == 0 or xs.max() == w - 1 or (ys.max() == h - 1):
        return None
    cy, cx = ndi.center_of_mass(m)
    gy, gx = np.gradient(ndi.gaussian_filter(np.asarray(img, np.float64), 1.0))
    ring = ndi.binary_dilation(m, iterations=3) & ~ndi.binary_erosion(m, iterations=3)
    z = np.sum(np.hypot(gx, gy)[ring] * np.exp(4j * np.arctan2(gy[ring], gx[ring])))
    return (float(cx), float(cy), side, float(np.angle(z) / 4.0))

def read_edges(capture_dir: Any, channels: list, centre_px: np.ndarray, half_diag_px: float) -> list:
    from lensrestore.engine.estimation.classical import sfr as SFR
    recs = []
    for f in sorted(Path(capture_dir).glob('roi_*.npy')):
        meta = json.loads(f.with_suffix('.json').read_text(encoding='utf-8'))
        x0, y0 = (float(meta['window'][0]), float(meta['window'][1]))
        img = np.load(f)
        names = list((meta.get('spectral') or {}).get('channels') or channels)
        mid = names.index('G') if 'G' in names else len(names) // 2
        sq = find_square(img[..., mid])
        if sq is None:
            continue
        cx, cy, side, phi = sq
        sc = np.array([cx + x0, cy + y0]) - centre_px
        rho_sq = float(np.hypot(*sc) / half_diag_px)
        rad = sc / max(float(np.hypot(*sc)), 1e-09)
        for k in range(4):
            a = phi + k * math.pi / 2
            nrm = np.array([math.cos(a), math.sin(a)])
            tan = np.array([-nrm[1], nrm[0]])
            c = np.array([cx, cy]) + 0.5 * side * nrm
            L = 0.5 * side - CLEAR_PX
            if L < 6:
                continue
            pos = c + [x0, y0] - centre_px
            rho = float(np.hypot(*pos) / half_diag_px)
            rel = math.atan2(rad[0] * nrm[1] - rad[1] * nrm[0], float(rad @ nrm)) if rho_sq > 0.01 else 0.0
            rel = (rel + math.pi / 2) % math.pi - math.pi / 2
            cls = 'T' if abs(rel) < math.radians(20) else 'S' if abs(rel) > math.radians(70) else 'D'
            for ci, cname in enumerate(names):
                if cname not in channels:
                    continue
                r = SFR.esfr(np.asarray(img[..., ci], np.float64), c, tan, nrm, L, HALF_W_PX, oversample=4)
                if not (r.ok and len(r.freq) > 8):
                    continue
                v = np.interp(F_GRID, r.freq, r.sfr)
                lowf = float(np.interp(0.02, r.freq, r.sfr))
                if not (0.93 <= lowf <= 1.07 and float(v.max()) <= 1.15):
                    continue
                recs.append({'roi': f.stem, 'ch': cname, 'rho_square': rho_sq, 'rho': rho, 'rel': rel, 'cls': cls, 'mtf': v})
    return recs

def learned_camera(state: Any, recs: list, table: dict=TABLE) -> None:
    from lensrestore.engine.restoration.v1 import transfer as TR, windows as WN
    keep = getattr(state.psf, 'edge_gain', None)
    state.psf.edge_gain = None
    try:
        z_axis = float(WN._tilt_span(state, 0.0)[0])
        r_nodes = np.round(np.arange(0.0, 1.0 + 1e-09, 0.02), 6)
        box = np.abs(np.sinc(F_GRID))
        for c, cname in enumerate(state.channels):
            mine = [r for r in recs if r['ch'] == cname]
            if not mine:
                continue
            tab = TR.LocalOTFTable(state, c, r_nodes, g_max=FIT_BAND[1] * 1.15, z_axis=z_axis, span=0.0, n_t=1, S=int(table['S']), half_px=int(table['half_px']), n_pupil=int(table['n_pupil']))
            for r in mine:
                th = math.pi / 2 - r['rel']
                gx, gy = (F_GRID * math.cos(th), F_GRID * math.sin(th))
                o = tab.lookup(np.array([min(r['rho'], 1.0)]), np.array([z_axis]), gx[None, :], gy[None, :])[0]
                r['learned'] = np.abs(o).astype(np.float64) * box
    finally:
        state.psf.edge_gain = keep

def rings_of(recs: list) -> list:
    rs = sorted(set((round(r['rho_square'], 4) for r in recs)))
    rings, cur = ([], [])
    for v in rs:
        if cur and v - cur[0] > RING_TOL:
            rings.append(float(np.mean(cur)))
            cur = []
        cur.append(v)
    if cur:
        rings.append(float(np.mean(cur)))
    return rings

def fit_one(rows: list) -> Optional[tuple]:
    A, y, w = ([], [], [])
    for r in rows:
        for f, m, l in zip(F_GRID, r['mtf'], r['learned']):
            if l > 0.05 and m > 0.02:
                A.append([f * f, f ** 4])
                y.append(-math.log(m / l))
                w.append(l * l)
    if len(y) < 6:
        return None
    A, y, w = (np.asarray(A), np.asarray(y), np.asarray(w))
    sw = np.sqrt(w)
    sol = np.linalg.lstsq(A * sw[:, None], y * sw, rcond=None)[0]
    return (float(sol[0]), float(sol[1]), int(len(y)))

def factor(eg: dict, ch: str, rho: float, th: float, f: np.ndarray) -> np.ndarray:
    from lensrestore.engine.restoration.v1.transfer import edge_gain_factor
    g = np.asarray(f, np.float64)
    gx, gy = (g * math.cos(th), g * math.sin(th))
    return np.array([edge_gain_factor(eg, ch, np.array([rho]), np.array([x]), np.array([y]))[0, 0, 0] for x, y in zip(gx, gy)])

def calibrate(state: Any, capture_dir: Any, table: dict=TABLE) -> dict:
    centre = np.array([float(state.geometry.cx_px), float(state.geometry.cy_px)])
    half = float(state.rho_max_px)
    chans = list(state.channels)
    recs = read_edges(capture_dir, chans, centre, half)
    if not recs:
        state.psf.edge_gain = None
        return {'status': 'no edges read', 'n_edges': 0}
    learned_camera(state, recs, table)
    rings = rings_of(recs)
    near = lambda r: int(np.argmin([abs(r['rho_square'] - q) for q in rings]))
    a = {d: [[0.0] * len(rings) for _ in chans] for d in ('S', 'T')}
    b = {d: [[0.0] * len(rings) for _ in chans] for d in ('S', 'T')}
    pts = {d: [[0] * len(rings) for _ in chans] for d in ('S', 'T')}
    for ci, cname in enumerate(chans):
        for d in ('S', 'T'):
            for k in range(len(rings)):
                rows = [r for r in recs if r['ch'] == cname and r['cls'] == d and (near(r) == k)]
                if len(rows) == 0 and k == 0 and (rings[0] < 0.05):
                    rows = [r for r in recs if r['ch'] == cname and r['cls'] in ('S', 'T') and (near(r) == 0)]
                res = fit_one(rows) if rows else None
                if res is not None:
                    a[d][ci][k], b[d][ci][k], pts[d][ci][k] = res
    eg = {'version': VERSION, 'rings': rings, 'channels': chans, 'a': a, 'b': b, 'f_max': FIT_BAND[1], 'source': 'e-SFR of the in-focus edge chart / camera MTF of the learned description', 'points': pts}
    err_before, err_after = ([], [])
    for r in recs:
        sel = (F_GRID >= 0.1) & (F_GRID <= 0.3) & (r['learned'] > 0.05)
        if not sel.any():
            continue
        fac = factor(eg, r['ch'], r['rho'], math.pi / 2 - r['rel'], F_GRID[sel])
        err_before.append(np.log(r['learned'][sel] / r['mtf'][sel]))
        err_after.append(np.log(r['learned'][sel] * fac / r['mtf'][sel]))
    eb, ea = (np.concatenate(err_before), np.concatenate(err_after))
    state.psf.edge_gain = eg
    return {'status': 'ok', 'n_edges': len(recs), 'rings': [round(v, 4) for v in rings], 'rms_log_error_before': float(np.sqrt(np.mean(eb ** 2))), 'rms_log_error_after': float(np.sqrt(np.mean(ea ** 2))), 'largest_before': float(np.max(np.abs(eb))), 'largest_after': float(np.max(np.abs(ea)))}
