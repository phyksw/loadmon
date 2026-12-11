from __future__ import annotations
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.estimation.v1.inks import Ink, chart_to_u, ink_spectrum, inside_foreign, layout_inks
CHANNELS = ('R', 'G', 'B')
CHANNEL_LAMBDA_UM = (0.61, 0.54, 0.465)

def airy_r995_px(fno: float, lam_um: float, pitch_um: float, frac: float=0.005) -> float:
    return 2.0 * lam_um * fno / (math.pi ** 2 * frac) / pitch_um

def mtf_diffraction(f_cy_px: float, fno: float, lam_um: float, pitch_um: float) -> float:
    nu = f_cy_px / (pitch_um * 0.001)
    x = nu * lam_um * 0.001 * fno
    if x >= 1.0:
        return 0.0
    return float(2.0 / math.pi * (math.acos(x) - x * math.sqrt(1.0 - x * x)))

@dataclass
class TokenConfig:
    margin_r995: float = 2.0
    min_margin_r995: float = 1.0
    aberr_allow_px: float = 2.0
    clean_px: float = 60.0
    sigma_floor_window_px: float = 0.003
    sigma_floor_preview_px: float = 0.01
    preview_exclude_kinds: tuple = ('micro_dot',)
    min_clean_px: int = 200
    edge_px: float = 1.0

@dataclass
class ImageView:
    img: np.ndarray
    flat: np.ndarray
    x0: float
    y0: float
    b: int
    kind: str
    shot: str
    dz_cmd: float = 0.0
    roi_id: Optional[str] = None
    set_id: str = ''

    @property
    def H(self) -> int:
        return int(self.img.shape[1])

    @property
    def W(self) -> int:
        return int(self.img.shape[2])

    def centres(self) -> tuple[np.ndarray, np.ndarray]:
        b = self.b
        return (self.x0 + b * np.arange(self.W) + 0.5 * (b - 1), self.y0 + b * np.arange(self.H) + 0.5 * (b - 1))

    def bounds(self) -> tuple[float, float, float, float]:
        return (self.x0 - 0.5, self.y0 - 0.5, self.x0 - 0.5 + self.b * self.W, self.y0 - 0.5 + self.b * self.H)

@dataclass
class Token:
    tid: int
    set_id: str
    shot: str
    source: str
    dz_cmd: float
    group: int
    ink_keys: list
    m: np.ndarray
    sigma: np.ndarray
    mass: np.ndarray
    paper: np.ndarray
    margin_px: float
    n_px: int
    b: int
    stair_px: np.ndarray = field(default_factory=lambda: np.zeros((3, 2)))
    ok: np.ndarray = field(default_factory=lambda: np.ones(3, dtype=bool))
    holdout: bool = False
    r_pred: float = 0.0

    def to_json(self, resid: Optional[np.ndarray]=None) -> dict:
        d = {'tid': self.tid, 'set': self.set_id, 'shot': self.shot, 'src': self.source, 'dz_cmd': self.dz_cmd, 'group': self.group, 'inks': list(self.ink_keys), 'm': np.round(self.m, 5).tolist(), 'sigma': np.round(self.sigma, 5).tolist(), 'mass': np.round(self.mass, 4).tolist(), 'paper': np.round(self.paper, 6).tolist(), 'margin_px': round(float(self.margin_px), 2), 'n_px': int(self.n_px), 'b': int(self.b), 'ok': [bool(v) for v in self.ok], 'holdout': bool(self.holdout), 'r': round(float(self.r_pred), 4), 'stair_px': np.round(self.stair_px, 4).tolist()}
        if resid is not None:
            d['resid'] = np.round(resid, 5).tolist()
        return d

@dataclass
class Support:
    kind: str
    c: np.ndarray
    r: float = 0.0
    poly: Optional[np.ndarray] = None

    def bbox(self) -> np.ndarray:
        if self.kind == 'circle':
            return np.array([self.c[0] - self.r, self.c[1] - self.r, self.c[0] + self.r, self.c[1] + self.r])
        return np.array([self.poly[:, 0].min(), self.poly[:, 1].min(), self.poly[:, 0].max(), self.poly[:, 1].max()])

    def dist(self, X: np.ndarray, Y: np.ndarray) -> np.ndarray:
        if self.kind == 'circle':
            return np.hypot(X - self.c[0], Y - self.c[1]) - self.r
        P = self.poly
        n = len(P)
        area = 0.5 * np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])
        sgn = 1.0 if area > 0 else -1.0
        out = np.full(X.shape, -np.inf)
        for k in range(n):
            a, b = (P[k], P[(k + 1) % n])
            e = b - a
            L = math.hypot(e[0], e[1])
            nx, ny = (sgn * e[1] / L, -sgn * e[0] / L)
            out = np.maximum(out, (X - a[0]) * nx + (Y - a[1]) * ny)
        return out

def ink_support(ink: Ink, mapper: Callable[[np.ndarray], np.ndarray]) -> Support:
    return ink_supports([ink], mapper)[0]

def _support_points(ink: Ink) -> np.ndarray:
    if ink.shape == 'poly' and ink.poly is not None:
        P = ink.poly
        return np.concatenate([P[k] + np.linspace(0, 1, 5, endpoint=False)[:, None] * (P[(k + 1) % len(P)] - P[k]) for k in range(len(P))], 0)
    th = np.linspace(0, 2 * np.pi, 12, endpoint=False)
    return np.concatenate([ink.center[None], ink.center + ink.radius * np.stack([np.cos(th), np.sin(th)], -1)], 0)

def ink_supports(inks: Sequence[Ink], mapper: Callable[[np.ndarray], np.ndarray]) -> list:
    pts = [_support_points(k) for k in inks]
    if not pts:
        return []
    n = np.cumsum([0] + [len(p) for p in pts])
    q_all = mapper(np.concatenate(pts, 0))
    out = []
    for i, k in enumerate(inks):
        q = q_all[n[i]:n[i + 1]]
        if k.shape == 'poly' and k.poly is not None:
            out.append(Support('poly', q.mean(0), poly=_convex_hull(q)))
        else:
            out.append(Support('circle', q[0], float(np.max(np.hypot(*(q[1:] - q[0]).T)))))
    return out

def _convex_hull(p: np.ndarray) -> np.ndarray:
    pts = sorted(map(tuple, np.asarray(p, dtype=np.float64)))
    if len(pts) <= 2:
        return np.asarray(pts)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lower, upper = ([], [])
    for q in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], q) <= 0:
            lower.pop()
        lower.append(q)
    for q in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], q) <= 0:
            upper.pop()
        upper.append(q)
    return np.asarray(lower[:-1] + upper[:-1])

def group_inks(supports: Sequence[Support], gap_px: float, panels: Optional[Sequence[Optional[int]]]=None) -> np.ndarray:
    n = len(supports)
    parent = np.arange(n)

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = (find(i), find(j))
        if ri != rj:
            parent[rj] = ri
    if n == 0:
        return parent
    bc = np.array([s.c for s in supports])
    br = np.array([s.r if s.kind == 'circle' else float(np.max(np.hypot(*(s.poly - s.c).T))) for s in supports])
    from scipy.spatial import cKDTree
    tree = cKDTree(bc)
    rmax = float(br.max())
    for i in range(n):
        for j in tree.query_ball_point(bc[i], br[i] + rmax + gap_px):
            if j <= i:
                continue
            if math.hypot(*bc[i] - bc[j]) - br[i] - br[j] < gap_px:
                union(i, j)
    if panels is not None:
        first: dict = {}
        for i, pnl in enumerate(panels):
            if pnl is None:
                continue
            if pnl in first:
                union(first[pnl], i)
            else:
                first[pnl] = i
    roots = np.array([find(i) for i in range(n)])
    _, gid = np.unique(roots, return_inverse=True)
    return gid

def _min_dist(sups: Sequence[Support], X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    d = np.full(X.shape, np.inf)
    for s in sups:
        d = np.minimum(d, s.dist(X, Y))
    return d

def near_mask(view: ImageView, sups: Sequence[Support], dist_px: float) -> np.ndarray:
    near = np.zeros((view.H, view.W), dtype=bool)
    xs, ys = view.centres()
    b = view.b
    for s in sups:
        bx = s.bbox()
        j0 = int(max(0, math.floor((bx[0] - dist_px - view.x0) / b)))
        j1 = int(min(view.W, math.ceil((bx[2] + dist_px - view.x0) / b) + 1))
        i0 = int(max(0, math.floor((bx[1] - dist_px - view.y0) / b)))
        i1 = int(min(view.H, math.ceil((bx[3] + dist_px - view.y0) / b) + 1))
        if j1 <= j0 or i1 <= i0:
            continue
        X, Y = np.meshgrid(xs[j0:j1], ys[i0:i1])
        near[i0:i1, j0:j1] |= s.dist(X, Y) < dist_px
    return near

def paper_level(view: ImageView, all_sups: Sequence[Support], clean_px: float, min_px: int, fallback: Optional[np.ndarray]=None, foreign_mask: Optional[np.ndarray]=None) -> tuple[np.ndarray, dict]:
    clean = ~near_mask(view, all_sups, clean_px)
    if foreign_mask is not None:
        clean &= ~foreign_mask
    n = int(clean.sum())
    if n < min_px:
        if fallback is None:
            ratio = view.img / np.maximum(view.flat, 1e-12)
            P = np.percentile(ratio.reshape(ratio.shape[0], -1), 90, axis=1)
            return (P.astype(np.float64), {'n_clean': n, 'source': 'p90_ratio'})
        return (np.asarray(fallback, dtype=np.float64), {'n_clean': n, 'source': 'fallback'})
    ratio = view.img[:, clean] / np.maximum(view.flat[:, clean], 1e-12)
    P = np.median(ratio, axis=1)
    mad = np.median(np.abs(ratio - P[:, None]), axis=1)
    return (P.astype(np.float64), {'n_clean': n, 'source': 'clean_median', 'mad': mad.tolist()})

def measure_token(view: ImageView, sups: Sequence[Support], margin: float, P: np.ndarray, *, bg_band: tuple=(4.0, 16.0), others: Sequence[Support]=()) -> Optional[dict]:
    bb = np.array([s.bbox() for s in sups])
    x_lo, y_lo = (bb[:, 0].min() - margin, bb[:, 1].min() - margin)
    x_hi, y_hi = (bb[:, 2].max() + margin, bb[:, 3].max() + margin)
    X0, Y0, X1, Y1 = view.bounds()
    b = view.b
    pad = bg_band[1] + 2 * b
    j0 = int(max(0, math.floor((x_lo - pad - view.x0 + 0.5) / b)))
    j1 = int(min(view.W, math.ceil((x_hi + pad - view.x0 + 0.5) / b) + 1))
    i0 = int(max(0, math.floor((y_lo - pad - view.y0 + 0.5) / b)))
    i1 = int(min(view.H, math.ceil((y_hi + pad - view.y0 + 0.5) / b) + 1))
    if j1 <= j0 or i1 <= i0:
        return None
    xs, ys = view.centres()
    X, Y = np.meshgrid(xs[j0:j1], ys[i0:i1])
    d = _min_dist(sups, X, Y)
    A = d <= margin
    if x_lo < X0 + 0.5 * b or y_lo < Y0 + 0.5 * b or x_hi > X1 - 0.5 * b or (y_hi > Y1 - 0.5 * b):
        return None
    if not A.any():
        return None
    I = view.img[:, i0:i1, j0:j1].astype(np.float64)
    F = view.flat[:, i0:i1, j0:j1].astype(np.float64)
    D = P[:, None, None] * F - I
    w = D[:, A]
    px, py = (X[A], Y[A])
    mass = w.sum(1)
    m = np.stack([(w * px).sum(1) / mass, (w * py).sum(1) / mass], -1)
    band = (d > margin + bg_band[0]) & (d <= margin + bg_band[1])
    if others:
        band &= _min_dist(others, X, Y) > margin + bg_band[0]
    if band.sum() >= 8:
        sb = D[:, band].std(1)
    else:
        sb = np.zeros(D.shape[0])
    lever = np.stack([np.sqrt(((px - m[c, 0]) ** 2).sum()) for c in range(D.shape[0])])
    levy = np.stack([np.sqrt(((py - m[c, 1]) ** 2).sum()) for c in range(D.shape[0])])
    sig = np.stack([sb * lever, sb * levy], -1) / np.maximum(np.abs(mass), 1e-30)[:, None]
    return {'m': m, 'mass': mass * (b * b), 'n_px': int(A.sum()), 'sig_bg': sig, 'box': [j0, i0, j1, i1]}

def fit_margin(view: ImageView, sups: Sequence[Support], m_nom: float, m_min: float, edge: float) -> Optional[float]:
    bb = np.array([s.bbox() for s in sups])
    X0, Y0, X1, Y1 = view.bounds()
    room = min(bb[:, 0].min() - X0, bb[:, 1].min() - Y0, X1 - bb[:, 2].max(), Y1 - bb[:, 3].max()) - edge - 0.5 * view.b
    m = min(m_nom, room)
    return float(m) if m >= m_min else None

@dataclass
class SetTokens:
    set_id: str
    tokens: list
    inks: list
    groups: np.ndarray
    info: dict

def staircase_bound(view_b: int, pts_px: np.ndarray, wts: np.ndarray, fno: float, pitch_um: float) -> np.ndarray:
    out = np.zeros((len(CHANNEL_LAMBDA_UM), 2))
    f = 1.0 / view_b
    for c, lam in enumerate(CHANNEL_LAMBDA_UM):
        mt = mtf_diffraction(f, fno, lam, pitch_um)
        out[c, 0] = view_b / math.pi * mt * abs(ink_spectrum(pts_px, wts, (f, 0.0)))
        out[c, 1] = view_b / math.pi * mt * abs(ink_spectrum(pts_px, wts, (0.0, f)))
    return out

def extract_set_tokens(set_id: str, views: Sequence[ImageView], layout: Mapping, mapper: Callable[[str, np.ndarray, float], np.ndarray], *, fno: float, pitch_um: float, cfg: Optional[TokenConfig]=None, inks: Optional[list]=None, ink_info: Optional[dict]=None, tid0: int=0, mapper_inv: Optional[Callable[[np.ndarray], np.ndarray]]=None) -> SetTokens:
    cfg = cfg or TokenConfig()
    if inks is None:
        inks, ink_info = layout_inks(layout)
    ink_info = ink_info or {}
    r995 = airy_r995_px(fno, max(CHANNEL_LAMBDA_UM), pitch_um) + cfg.aberr_allow_px
    m_nom, m_min = (cfg.margin_r995 * r995, cfg.min_margin_r995 * r995)
    sup0 = ink_supports(inks, lambda xy: mapper(set_id, xy, 0.0))
    gid = group_inks(sup0, 2.0 * m_nom, [k.panel for k in inks])
    groups: dict[int, list[int]] = {}
    for i, g in enumerate(gid):
        groups.setdefault(int(g), []).append(i)
    foreign = list(ink_info.get('foreign', []))
    bad_groups: set = set()
    if foreign:
        for g, idx in groups.items():
            pts = np.concatenate([inks[i].pts for i in idx] + [inks[i].center[None] for i in idx], 0)
            sc = _local_scale(lambda xy: mapper(set_id, xy, 0.0), inks[idx[0]].center)
            if inside_foreign(pts, foreign, pad=(m_nom + 4.0) / sc).any():
                bad_groups.add(g)
    toks: list[Token] = []
    stats = {'n_inks': len(inks), 'n_groups': len(groups), 'foreign_excluded_groups': len(bad_groups), 'views': [], 'r995_px': r995, 'margin_nominal_px': m_nom, 'margin_min_px': m_min}
    P_set = None
    tree0 = None
    tid = tid0
    for view in sorted(views, key=lambda v: 0 if v.kind == 'preview' else 1):
        sups = [ink_support(k, lambda xy: mapper(set_id, xy, view.dz_cmd)) for k in inks] if abs(view.dz_cmd) > 1e-09 else sup0
        if sups is sup0 and tree0 is not None:
            tree, rad = tree0
        else:
            from scipy.spatial import cKDTree
            bbs = np.array([s_.bbox() for s_ in sups])
            tree = cKDTree(0.5 * (bbs[:, :2] + bbs[:, 2:]))
            rad = 0.5 * np.hypot(bbs[:, 2] - bbs[:, 0], bbs[:, 3] - bbs[:, 1])
            if sups is sup0:
                tree0 = (tree, rad)
        Pv, pinfo = paper_level(view, sups, cfg.clean_px, cfg.min_clean_px, fallback=P_set)
        if view.kind == 'preview' and view.shot == 'infocus':
            P_set = Pv
        X0, Y0, X1, Y1 = view.bounds()
        vstat = {'kind': view.kind, 'shot': view.shot, 'roi': view.roi_id, 'paper': np.round(Pv, 6).tolist(), 'paper_src': pinfo.get('source'), 'n_clean': pinfo.get('n_clean'), 'n_tokens': 0, 'skipped': {}}
        for g, idx in groups.items():
            if g in bad_groups:
                continue
            gs = [sups[i] for i in idx]
            bb = np.array([s.bbox() for s in gs])
            if bb[:, 2].max() < X0 or bb[:, 0].min() > X1 or bb[:, 3].max() < Y0 or (bb[:, 1].min() > Y1):
                continue
            kinds = {inks[i].kind for i in idx}
            if view.kind == 'preview' and kinds & set(cfg.preview_exclude_kinds):
                vstat['skipped']['preview_kind'] = vstat['skipped'].get('preview_kind', 0) + 1
                continue
            m = fit_margin(view, gs, m_nom, m_min, cfg.edge_px)
            if m is None:
                vstat['skipped']['clipped'] = vstat['skipped'].get('clipped', 0) + 1
                continue
            gc = 0.5 * (bb[:, :2].min(0) + bb[:, 2:].max(0))
            gr = 0.5 * float(np.hypot(*bb[:, 2:].max(0) - bb[:, :2].min(0)))
            cand = tree.query_ball_point(gc, gr + m + 40.0 + float(rad.max()))
            others = [sups[i] for i in cand if gid[i] != g]
            res = measure_token(view, gs, m, Pv, others=others)
            if res is None:
                vstat['skipped']['outside'] = vstat['skipped'].get('outside', 0) + 1
                continue
            pts_px = np.concatenate([mapper(set_id, inks[i].pts, view.dz_cmd) for i in idx], 0)
            wts = np.concatenate([inks[i].wts for i in idx])
            stair = staircase_bound(view.b, pts_px, wts, fno, pitch_um)
            floor = cfg.sigma_floor_preview_px if view.kind == 'preview' else cfg.sigma_floor_window_px
            sig = np.sqrt(res['sig_bg'] ** 2 + stair ** 2 + floor ** 2)
            ok = np.isfinite(res['m']).all(1) & (res['mass'] > 0)
            cpos = (wts[:, None] * pts_px).sum(0) / wts.sum()
            rr = float(np.hypot(cpos[0] - 1999.5, cpos[1] - 1499.5) / 2500.0)
            toks.append(Token(tid=tid, set_id=set_id, shot=view.shot, source='preview' if view.kind == 'preview' else str(view.roi_id), dz_cmd=view.dz_cmd, group=int(g), ink_keys=[inks[i].key for i in idx], m=res['m'], sigma=sig, mass=res['mass'], paper=Pv, margin_px=m, n_px=res['n_px'], b=view.b, stair_px=stair, ok=ok, r_pred=rr))
            tid += 1
            vstat['n_tokens'] += 1
        stats['views'].append(vstat)
    stats['n_tokens'] = len(toks)
    return SetTokens(set_id=set_id, tokens=toks, inks=inks, groups=gid, info=stats)

def _foreign_mask(view: ImageView, foreign: Sequence[Mapping], inv: Callable[[np.ndarray], np.ndarray], pad_px: float) -> np.ndarray:
    xs, ys = view.centres()
    X, Y = np.meshgrid(xs, ys)
    xy = inv(np.stack([X.ravel(), Y.ravel()], -1))
    return inside_foreign(xy, foreign, pad=pad_px * 0.0004).reshape(X.shape)

def _near(s: Support, bb: np.ndarray, pad: float) -> bool:
    b = s.bbox()
    return not (b[2] < bb[:, 0].min() - pad or b[0] > bb[:, 2].max() + pad or b[3] < bb[:, 1].min() - pad or (b[1] > bb[:, 3].max() + pad))

def _local_scale(mapper: Callable[[np.ndarray], np.ndarray], xy: np.ndarray, h: float=0.001) -> float:
    p = np.asarray(xy, dtype=np.float64)
    q = mapper(np.stack([p, p + [h, 0.0], p + [0.0, h]], 0))
    J = np.stack([(q[1] - q[0]) / h, (q[2] - q[0]) / h], 1)
    return float(math.sqrt(abs(np.linalg.det(J))))

def bundle_views(bundle: Any, *, shots: Sequence[str]=('infocus',), windows: bool=True, preview: bool=True) -> list[ImageView]:
    sid = bundle.chart_id
    out: list[ImageView] = []
    if preview and 'infocus' in bundle.previews and ('flat' in bundle.previews):
        b = int(bundle.preview_bin)
        out.append(ImageView(bundle.previews['infocus'], bundle.previews['flat'], x0=0.0, y0=0.0, b=b, kind='preview', shot='infocus', set_id=sid))
    if windows:
        flats = {}
        for s, roi, img, side in bundle.windows(shots={'flat'}):
            flats[roi['roi_id']] = img
        want = set(shots)
        for s, roi, img, side in bundle.windows(shots=want):
            rid = roi['roi_id']
            if rid not in flats:
                continue
            x0, y0, x1, y1 = (int(v) for v in roi['window_box'])
            bb = int(side.get('bin', 1) or 1)
            if bb != 1 or img.shape[1:] != (y1 - y0, x1 - x0):
                continue
            out.append(ImageView(img, flats[rid], x0=float(x0), y0=float(y0), b=1, kind='window', shot=s['shot_id'], dz_cmd=float(s.get('dz_um') or 0.0), roi_id=rid, set_id=sid))
    return out

def framing_of(bundle: Any) -> dict:
    fr = dict(bundle.manifest['framing'])
    return {'half_diag_tan': float(fr['half_diag_tan']), 'roll_deg': float(fr.get('roll_deg') or 0.0), 'offset_cu': [float(v) for v in fr.get('offset_cu') or (0.0, 0.0)]}

def nominal_u(inks: Sequence[Ink], framing: Mapping) -> list[np.ndarray]:
    return [chart_to_u(k.pts, framing) for k in inks]
