from __future__ import annotations
import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.data.chart_registry import element_kind
DISC_RULE = {'small': (2, 6), 'dot': (4, 10), 'large': (6, 16)}
SQUARE_N = 6
NOISE_BLOCK = 4
TOKEN_TYPES = ('disc', 'square', 'ring', 'fiducial', 'xcorner', 'star', 'noise_patch')

@dataclass
class Ink:
    key: str
    etype: str
    kind: str
    center: np.ndarray
    radius: float
    pts: np.ndarray
    wts: np.ndarray
    shape: str = 'circle'
    poly: Optional[np.ndarray] = None
    panel: Optional[int] = None
    meta: dict = field(default_factory=dict)

    @property
    def mass(self) -> float:
        return float(self.wts.sum())

    @property
    def centroid(self) -> np.ndarray:
        return (self.wts[:, None] * self.pts).sum(0) / self.wts.sum()

def _gl(n: int) -> tuple[np.ndarray, np.ndarray]:
    x, w = np.polynomial.legendre.leggauss(int(n))
    return (x, w)

def disc_rule(center: Sequence[float], R: float, nr: int=4, nth: int=10, density: float=1.0, r_in: float=0.0) -> tuple[np.ndarray, np.ndarray]:
    x, w = _gl(nr)
    s0, s1 = (float(r_in) ** 2, float(R) ** 2)
    s = s0 + (s1 - s0) * (x + 1.0) / 2.0
    ws = (s1 - s0) / 2.0 * w
    th = (np.arange(nth) + 0.5) * 2.0 * np.pi / nth
    r = np.sqrt(s)
    pts = np.stack([center[0] + r[:, None] * np.cos(th)[None, :], center[1] + r[:, None] * np.sin(th)[None, :]], -1)
    wts = density * 0.5 * ws[:, None] * np.full((1, nth), 2.0 * np.pi / nth)
    return (pts.reshape(-1, 2), wts.reshape(-1))

def rect_rule(center: Sequence[float], hx: float, hy: float, angle_rad: float=0.0, n: int=SQUARE_N, density: float=1.0, local_offset: Sequence[float]=(0.0, 0.0)) -> tuple[np.ndarray, np.ndarray]:
    x, w = _gl(n)
    a = local_offset[0] + hx * x
    b = local_offset[1] + hy * x
    A, B = np.meshgrid(a, b, indexing='xy')
    W = np.outer(w, w) * hx * hy * density
    c, s = (math.cos(angle_rad), math.sin(angle_rad))
    X = center[0] + c * A - s * B
    Y = center[1] + s * A + c * B
    return (np.stack([X.ravel(), Y.ravel()], -1), W.ravel())

def _square_poly(center, h, angle_rad) -> np.ndarray:
    c, s = (math.cos(angle_rad), math.sin(angle_rad))
    loc = np.array([[-h, -h], [h, -h], [h, h], [-h, h]])
    return np.stack([center[0] + c * loc[:, 0] - s * loc[:, 1], center[1] + s * loc[:, 0] + c * loc[:, 1]], -1)

def _disc_nodes(R_cu: float, px_cu: float) -> tuple[int, int]:
    r_px = R_cu / px_cu
    if r_px <= 3.0:
        return DISC_RULE['small']
    if r_px <= 16.0:
        return DISC_RULE['dot']
    return DISC_RULE['large']

def _noise_ink(e: Mapping, paper: float, ink: float) -> tuple[np.ndarray, np.ndarray]:
    from lensrestore.engine.estimation.io_capture import noise_values
    c, n = (float(e['cell']), int(e['n']))
    vals = noise_values(e['seed'], e['patch_id'], n, e['kind'], ink, paper)
    rho = (paper - vals) / (paper - ink)
    x0, y0 = (e['center'][0] - 0.5 * n * c, e['center'][1] - 0.5 * n * c)
    B = NOISE_BLOCK
    pts, wts = ([], [])
    for jb in range(0, n, B):
        for ib in range(0, n, B):
            blk = rho[jb:jb + B, ib:ib + B]
            m = float(blk.sum())
            if m <= 0:
                continue
            jj, ii = np.meshgrid(np.arange(jb, jb + blk.shape[0]), np.arange(ib, ib + blk.shape[1]), indexing='ij')
            cx = x0 + (ii + 0.5) * c
            cy = y0 + (jj + 0.5) * c
            pts.append([(blk * cx).sum() / m, (blk * cy).sum() / m])
            wts.append(m * c * c)
    return (np.asarray(pts, dtype=np.float64).reshape(-1, 2), np.asarray(wts, dtype=np.float64))

def element_ink(e: Mapping, layout: Mapping) -> Optional[Ink]:
    t = e['type']
    paper = float(layout['levels']['paper'])
    inkl = float(layout['levels']['ink'])
    px_cu = float((layout.get('frame') or {}).get('px_cu_nominal') or 0.0004)
    if t not in TOKEN_TYPES:
        return None
    if str(e.get('polarity', 'dark')) != 'dark' and t in ('disc', 'square', 'ring'):
        raise ValueError(f'element {e.get('id')}: only dark-polarity elements are supported by the ink model')
    key = f'e{int(e['id'])}'
    cen = np.asarray(e['center'], dtype=np.float64)
    kind = element_kind(dict(e), px_cu)
    if t == 'disc':
        R = float(e['radius'])
        nr, nth = _disc_nodes(R, px_cu)
        pts, wts = disc_rule(cen, R, nr, nth)
        return Ink(key, t, kind, cen, R, pts, wts, panel=e.get('panel'))
    if t == 'ring':
        r0, r1 = (float(e['r_in']), float(e['r_out']))
        nr, nth = _disc_nodes(r1, px_cu)
        pts, wts = disc_rule(cen, r1, nr, max(nth, 16), r_in=r0)
        return Ink(key, t, kind, cen, r1, pts, wts)
    if t == 'star':
        R = float(e['radius'])
        pts, wts = disc_rule(cen, R, 6, 16, density=0.5)
        return Ink(key, t, kind, cen, R, pts, wts, meta={'n_cycles': int(e.get('n_cycles', 0)), 'profile': e.get('profile', 'sine'), 'rule': '1/2-density disc (exact for polynomial integrands of degree < n_cycles)'})
    if t == 'square':
        h = 0.5 * float(e['side'])
        a = math.radians(float(e['angle_deg']))
        pts, wts = rect_rule(cen, h, h, a, SQUARE_N)
        return Ink(key, t, kind, cen, h * math.sqrt(2.0), pts, wts, shape='poly', poly=_square_poly(cen, h, a))
    if t in ('fiducial', 'xcorner'):
        hs = float(e['half_size'])
        a = math.radians(float(e.get('angle_deg', 0.0))) if t == 'xcorner' else 0.0
        q = 0.5 * hs
        quads = [(-q, -q), (q, q)] if e.get('phase', 'A') == 'A' else [(q, -q), (-q, q)]
        P, Wt = ([], [])
        for ox, oy in quads:
            p, w = rect_rule(cen, q, q, a, SQUARE_N, local_offset=(ox, oy))
            P.append(p)
            Wt.append(w)
        return Ink(key, t, kind, cen, hs * math.sqrt(2.0), np.concatenate(P), np.concatenate(Wt), shape='poly', poly=_square_poly(cen, hs, a))
    if t == 'noise_patch':
        pts, wts = _noise_ink(e, paper, inkl)
        h = 0.5 * float(e['side'])
        return Ink(key, t, kind, cen, h * math.sqrt(2.0), pts, wts, shape='poly', poly=_square_poly(cen, h, 0.0))
    return None

def layout_inks(layout: Mapping) -> tuple[list[Ink], dict]:
    inks: list[Ink] = []
    skipped: dict[str, int] = {}
    foreign: list[dict] = []
    px_cu = float((layout.get('frame') or {}).get('px_cu_nominal') or 0.0004)
    for e in layout['elements']:
        if e['type'] == 'paper_patch':
            continue
        ink = element_ink(e, layout)
        if ink is None:
            skipped[e['type']] = skipped.get(e['type'], 0) + 1
            continue
        inks.append(ink)
    for L in layout.get('lattices', []):
        if L['type'] == 'dot_lattice':
            R = float(L['radius'])
            nr, nth = _disc_nodes(R, px_cu)
            for i, j, x, y in L['members']:
                cen = np.array([float(x), float(y)])
                pts, wts = disc_rule(cen, R, nr, nth)
                inks.append(Ink(f'L{int(L['id'])}:{int(i)},{int(j)}', 'disc', 'dot', cen, R, pts, wts))
        elif L['type'] == 'checkerboard':
            ex, ey = (float(v) for v in L['extent'])
            foreign.append({'kind': 'checkerboard', 'rect': [-ex, -ey, ex, ey], 'holes': [list(map(float, k)) for k in L.get('knockouts', [])], 'note': 'checker lattice: no isolated ink support (skipped as token; apertures must avoid it)'})
            skipped['checkerboard_lattice'] = skipped.get('checkerboard_lattice', 0) + 1
        else:
            skipped[L['type']] = skipped.get(L['type'], 0) + 1
    by: dict[str, int] = {}
    for k in inks:
        by[k.kind] = by.get(k.kind, 0) + 1
    return (inks, {'by_kind': by, 'skipped': skipped, 'foreign': foreign, 'n': len(inks)})

def chart_to_u(xy: np.ndarray, framing: Mapping) -> np.ndarray:
    xy = np.asarray(xy, dtype=np.float64)
    T = float(framing['half_diag_tan'])
    a = math.radians(float(framing.get('roll_deg', 0.0) or 0.0))
    off = np.asarray(framing.get('offset_cu') or (0.0, 0.0), dtype=np.float64)
    d = xy - off
    c, s = (math.cos(a), math.sin(a))
    return T * np.stack([c * d[..., 0] - s * d[..., 1], s * d[..., 0] + c * d[..., 1]], -1)

def inside_foreign(xy: np.ndarray, foreign: Sequence[Mapping], pad: float=0.0) -> np.ndarray:
    xy = np.asarray(xy, dtype=np.float64).reshape(-1, 2)
    out = np.zeros(len(xy), dtype=bool)
    for f in foreign:
        x0, y0, x1, y1 = f['rect']
        ins = (xy[:, 0] >= x0 - pad) & (xy[:, 0] <= x1 + pad) & (xy[:, 1] >= y0 - pad) & (xy[:, 1] <= y1 + pad)
        for h in f.get('holes', []):
            hx0, hy0, hx1, hy1 = h
            ins &= ~((xy[:, 0] > hx0 + pad) & (xy[:, 0] < hx1 - pad) & (xy[:, 1] > hy0 + pad) & (xy[:, 1] < hy1 - pad))
        out |= ins
    return out

def ink_spectrum(pts_px: np.ndarray, wts: np.ndarray, freq: Sequence[float]) -> complex:
    ph = -2j * np.pi * (pts_px[:, 0] * freq[0] + pts_px[:, 1] * freq[1])
    return complex((wts * np.exp(ph)).sum() / max(float(wts.sum()), 1e-300))
