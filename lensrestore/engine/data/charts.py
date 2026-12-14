import copy
import math
from typing import Any, Callable, Literal, Optional, Sequence
import numpy as np
LO_DEFAULT: float = 0.2
HI_DEFAULT: float = 0.8
CHART_KINDS: tuple[str, ...] = ('slanted_edge', 'circle', 'ring', 'dot_grid', 'checkerboard', 'siemens_star', 'flat_field', 'multi_target')
CONVENTIONS: dict[str, str] = {'image': 'float32 (H, W, C) linear; x right, y down; pixel centres at integer (x, y); image spans [-0.5, W-0.5] x [-0.5, H-0.5]', 'roi': '[x0, y0, x1, y1] integers, half-open: img[y0:y1, x0:x1]; 0<=x0<x1<=W, 0<=y0<y1<=H', 'r': 'r = hypot(x-cx, y-cy)/rho_max, cx=(W-1)/2, cy=(H-1)/2, rho_max=0.5*hypot(W,H) (lensrestore.engine.core.lens_state convention)', 'angles': 'degrees in pixel coords: 0=+x (right), 90=+y (down) == clockwise on screen; azimuth_deg = atan2(y-cy, x-cx) in (-180, 180]', 'edge_normal': 'normal_angle_deg points from the ink (inside) to the paper (outside)', 'tangential': "mtf_direction='tangential' when the edge normal is within 45 deg of the radial direction: the ESF is sampled along the radius -> meridional/tangential MTF (Zemax/CODE V convention); 'sagittal' otherwise", 'pixel_values': 'exact area average of the ideal chart over each pixel (100% fill-factor box pre-filter); ideal e-SFR == |sinc(f)| pixel-aperture MTF'}
PointMap = Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]]
_BAND = 0.5 * math.sqrt(2.0) + 1e-09
_ORIENT_TOL_DEG = 22.5

def pixel_edge_coverage(t: np.ndarray | float, nx: np.ndarray | float, ny: np.ndarray | float, h: float=1.0) -> np.ndarray:
    t = np.asarray(t, dtype=np.float64)
    a = h * np.abs(np.asarray(nx, dtype=np.float64))
    b = h * np.abs(np.asarray(ny, dtype=np.float64))
    big = np.maximum(np.maximum(a, b), 1e-12 * h)
    small = np.maximum(np.minimum(a, b), 1e-12 * h)
    s = 0.5 * (big + small)
    q_lo = (t + s) ** 2 / (2.0 * big * small)
    lin = (t + s - 0.5 * small) / big
    q_hi = 1.0 - (s - t) ** 2 / (2.0 * big * small)
    out = np.where(t <= -s, 0.0, np.where(t <= -s + small, q_lo, np.where(t <= s - small, lin, np.where(t < s, q_hi, 1.0))))
    return np.clip(out, 0.0, 1.0)

def image_geometry(H: int, W: int) -> tuple[float, float, float]:
    return ((W - 1) / 2.0, (H - 1) / 2.0, 0.5 * math.hypot(W, H))

def field_coords(x: Any, y: Any, H: int, W: int, cx: Optional[float]=None, cy: Optional[float]=None) -> tuple[Any, Any]:
    cx0, cy0, rho_max = image_geometry(H, W)
    cx = cx0 if cx is None else float(cx)
    cy = cy0 if cy is None else float(cy)
    dx = np.asarray(x, dtype=np.float64) - cx
    dy = np.asarray(y, dtype=np.float64) - cy
    rho = np.hypot(dx, dy)
    r = rho / rho_max
    az = np.where(rho < 1e-09, 0.0, np.degrees(np.arctan2(dy, dx)))
    if np.ndim(r) == 0:
        return (float(r), float(az))
    return (r, az)

def _roi(xmin: float, ymin: float, xmax: float, ymax: float, H: int, W: int) -> list[int]:
    x0 = int(math.ceil(xmin - 1e-09))
    x1 = int(math.floor(xmax + 1e-09)) + 1
    y0 = int(math.ceil(ymin - 1e-09))
    y1 = int(math.floor(ymax + 1e-09)) + 1
    x0 = min(max(x0, 0), W - 1)
    y0 = min(max(y0, 0), H - 1)
    x1 = min(max(x1, x0 + 1), W)
    y1 = min(max(y1, y0 + 1), H)
    return [x0, y0, x1, y1]

def _inside(xmin: float, ymin: float, xmax: float, ymax: float, H: int, W: int) -> bool:
    return xmin >= -1e-09 and ymin >= -1e-09 and (xmax <= W - 1 + 1e-09) and (ymax <= H - 1 + 1e-09)

def _cell_centres(H: int, W: int, grid: Sequence[int]) -> tuple[np.ndarray, np.ndarray, float, float]:
    rows, cols = (int(grid[0]), int(grid[1]))
    if rows < 1 or cols < 1:
        raise ValueError(f'grid must be positive, got {grid}')
    ch, cw = (H / rows, W / cols)
    xs = (np.arange(cols) + 0.5) * cw - 0.5
    ys = (np.arange(rows) + 0.5) * ch - 0.5
    return (ys, xs, ch, cw)

def _rot(deg: float) -> np.ndarray:
    th = math.radians(deg)
    c, s = (math.cos(th), math.sin(th))
    return np.array([[c, -s], [s, c]])

def _wrap_deg(a: float) -> float:
    a = (a + 180.0) % 360.0 - 180.0
    return 180.0 if a == -180.0 else a

def _check_common(H: int, W: int, channels: int, supersample: int, *levels: float) -> None:
    if H < 8 or W < 8:
        raise ValueError(f'image too small: {H}x{W}')
    if channels not in (1, 3):
        raise ValueError(f'channels must be 1 or 3, got {channels}')
    if supersample < 1:
        raise ValueError('supersample must be >= 1')
    for v in levels:
        if not 0.0 <= v <= 1.0:
            raise ValueError(f'chart level {v} outside [0, 1]')

class _ConvexPolygon:

    def __init__(self, verts: np.ndarray) -> None:
        v = np.asarray(verts, dtype=np.float64).reshape(-1, 2)
        e = np.roll(v, -1, axis=0) - v
        ln = np.hypot(e[:, 0], e[:, 1])
        keep = ln > 1e-12
        v, e, ln = (v[keep], e[keep], ln[keep])
        if len(v) < 3:
            raise ValueError('degenerate polygon')
        n = np.stack([e[:, 1], -e[:, 0]], axis=1) / ln[:, None]
        off = np.einsum('ij,ij->i', n, v)
        c = v.mean(axis=0)
        flip = n @ c - off > 0
        n[flip] *= -1.0
        off[flip] *= -1.0
        self.verts, self.n, self.off = (v, n, off)

    def bounds(self) -> tuple[float, float, float, float]:
        lo, hi = (self.verts.min(axis=0), self.verts.max(axis=0))
        return (float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1]))

    def sdf(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        d = x[..., None] * self.n[:, 0] + y[..., None] * self.n[:, 1] - self.off
        return d.max(axis=-1)

    def sub_coverage(self, x: np.ndarray, y: np.ndarray, h: float) -> np.ndarray:
        cov = np.ones(np.shape(x))
        for (nx, ny), o in zip(self.n, self.off):
            cov *= pixel_edge_coverage(o - (x * nx + y * ny), nx, ny, h)
        return cov

class _Disc:

    def __init__(self, cx: float, cy: float, radius: float) -> None:
        self.cx, self.cy, self.R = (float(cx), float(cy), float(radius))

    def bounds(self) -> tuple[float, float, float, float]:
        return (self.cx - self.R, self.cy - self.R, self.cx + self.R, self.cy + self.R)

    def sdf(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        return np.hypot(x - self.cx, y - self.cy) - self.R

    def sub_coverage(self, x: np.ndarray, y: np.ndarray, h: float) -> np.ndarray:
        dx, dy = (x - self.cx, y - self.cy)
        rho = np.hypot(dx, dy)
        safe = np.maximum(rho, 1e-12)
        return pixel_edge_coverage(self.R - rho, dx / safe, dy / safe, h)

class _Annulus:

    def __init__(self, cx: float, cy: float, r_in: float, r_out: float) -> None:
        if not 0.0 < r_in < r_out:
            raise ValueError('annulus needs 0 < r_in < r_out')
        self.cx, self.cy, self.Ri, self.Ro = (float(cx), float(cy), float(r_in), float(r_out))

    def bounds(self) -> tuple[float, float, float, float]:
        return (self.cx - self.Ro, self.cy - self.Ro, self.cx + self.Ro, self.cy + self.Ro)

    def sdf(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        rho = np.hypot(x - self.cx, y - self.cy)
        return np.maximum(rho - self.Ro, self.Ri - rho)

    def sub_coverage(self, x: np.ndarray, y: np.ndarray, h: float) -> np.ndarray:
        dx, dy = (x - self.cx, y - self.cy)
        rho = np.hypot(dx, dy)
        safe = np.maximum(rho, 1e-12)
        nx, ny = (dx / safe, dy / safe)
        return pixel_edge_coverage(self.Ro - rho, nx, ny, h) * pixel_edge_coverage(rho - self.Ri, nx, ny, h)

def _accumulate(cov: np.ndarray, shape: Any, ss: int, area: Optional[float]=None, sign: float=1.0) -> None:
    H, W = cov.shape
    bx0, by0, bx1, by1 = shape.bounds()
    x0 = max(int(math.floor(bx0)) - 1, 0)
    y0 = max(int(math.floor(by0)) - 1, 0)
    x1 = min(int(math.ceil(bx1)) + 2, W)
    y1 = min(int(math.ceil(by1)) + 2, H)
    if x0 >= x1 or y0 >= y1:
        return
    X, Y = np.meshgrid(np.arange(x0, x1, dtype=np.float64), np.arange(y0, y1, dtype=np.float64))
    d = shape.sdf(X, Y)
    c = (d < 0).astype(np.float64)
    band = np.abs(d) < _BAND
    if band.any():
        o = (np.arange(ss) + 0.5) / ss - 0.5
        sx = X[band][:, None, None] + o[None, None, :]
        sy = Y[band][:, None, None] + o[None, :, None]
        sx, sy = np.broadcast_arrays(sx, sy)
        c[band] = shape.sub_coverage(sx, sy, 1.0 / ss).mean(axis=(1, 2))
    if area is not None:
        tot = c.sum()
        fully_inside = bx0 >= 0.5 and by0 >= 0.5 and (bx1 <= W - 1.5) and (by1 <= H - 1.5)
        if tot > 0 and fully_inside:
            c = np.clip(c * (area / tot), 0.0, 1.0)
    cov[y0:y1, x0:x1] += c if sign == 1.0 else sign * c

def _compose(cov: np.ndarray, background: float, ink: float, channels: int) -> np.ndarray:
    v = background + (ink - background) * np.clip(cov, 0.0, 1.0)
    img = v.astype(np.float32)[..., None]
    if channels == 3:
        img = np.repeat(img, 3, axis=2)
    return np.ascontiguousarray(img)

def _to_jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_jsonable(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return _to_jsonable(obj.tolist())
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    return obj

def _base_meta(kind: str, H: int, W: int, channels: int, lo: float, hi: float, background: float, params: dict) -> dict:
    cx, cy, rho_max = image_geometry(H, W)
    return {'chart': kind, 'H': int(H), 'W': int(W), 'channels': int(channels), 'cx': cx, 'cy': cy, 'rho_max': rho_max, 'lo': float(lo), 'hi': float(hi), 'background': float(background), 'params': _to_jsonable(params), 'conventions': dict(CONVENTIONS), 'targets': []}

def _finish(meta: dict, targets: list[dict]) -> dict:
    for i, t in enumerate(targets):
        t['id'] = i
    meta['targets'] = targets
    meta['n_targets'] = len(targets)
    counts: dict[str, int] = {}
    for t in targets:
        counts[t['type']] = counts.get(t['type'], 0) + 1
    meta['by_type'] = counts
    return _to_jsonable(meta)

def _target(ttype: str, x: float, y: float, roi: list[int], H: int, W: int, **extra: Any) -> dict:
    r, az = field_coords(x, y, H, W)
    t = {'id': -1, 'type': ttype, 'center_px': [float(x), float(y)], 'roi': roi, 'r': float(r), 'azimuth_deg': float(az)}
    t.update(extra)
    return t
_EDGE_DEFS = (('top', 0, 1, (0.0, -1.0)), ('right', 1, 2, (1.0, 0.0)), ('bottom', 2, 3, (0.0, 1.0)), ('left', 3, 0, (-1.0, 0.0)))

def _edge_angles(p0: Sequence[float], p1: Sequence[float], normal_hint: Sequence[float], mid: Sequence[float], H: int, W: int) -> dict:
    p0 = np.asarray(p0, dtype=np.float64)
    p1 = np.asarray(p1, dtype=np.float64)
    t = p1 - p0
    t /= max(float(np.hypot(*t)), 1e-12)
    n = np.array([t[1], -t[0]])
    if float(n @ np.asarray(normal_hint, dtype=np.float64)) < 0:
        n = -n
    edge_angle = math.degrees(math.atan2(t[1], t[0])) % 180.0
    normal_angle = _wrap_deg(math.degrees(math.atan2(n[1], n[0])))
    dev_v = edge_angle - 90.0
    dev_h = edge_angle if edge_angle < 90.0 else edge_angle - 180.0
    if abs(dev_v) <= _ORIENT_TOL_DEG:
        orientation, slant, axis = ('near_vertical', dev_v, 'x')
    elif abs(dev_h) <= _ORIENT_TOL_DEG:
        orientation, slant, axis = ('near_horizontal', dev_h, 'y')
    else:
        orientation, axis = ('oblique', 'normal')
        slant = dev_v if abs(dev_v) < abs(dev_h) else dev_h
    cx, cy, _ = image_geometry(H, W)
    rv = np.asarray(mid, dtype=np.float64) - np.array([cx, cy])
    rn = float(np.hypot(*rv))
    if rn < 1e-09:
        n2r, direction = (None, 'undefined')
    else:
        cosang = min(1.0, abs(float(n @ rv)) / rn)
        n2r = math.degrees(math.acos(cosang))
        direction = 'tangential' if n2r <= 45.0 else 'sagittal'
    return {'edge_angle_deg': float(edge_angle), 'normal_angle_deg': float(normal_angle), 'orientation': orientation, 'slant_deg': float(slant), 'mtf_axis': axis, 'normal_to_radial_deg': None if n2r is None else float(n2r), 'mtf_direction': direction}

def _slanted_square(xc: float, yc: float, side: float, rot_deg: float, H: int, W: int, roi_len_frac: float, roi_half_width_frac: float) -> tuple[_ConvexPolygon, dict]:
    Rm = _rot(rot_deg)
    hs = side / 2.0
    local = np.array([[-hs, -hs], [hs, -hs], [hs, hs], [-hs, hs]])
    corners = local @ Rm.T + np.array([xc, yc])
    L = roi_len_frac * side
    w = roi_half_width_frac * side
    edges = []
    for name, i0, i1, nl in _EDGE_DEFS:
        p0, p1 = (corners[i0], corners[i1])
        n = Rm @ np.asarray(nl)
        t = (p1 - p0) / np.hypot(*p1 - p0)
        mid = 0.5 * (p0 + p1)
        rect = np.array([mid + sa * t * (L / 2) + sb * n * w for sa in (-1, 1) for sb in (-1, 1)])
        roi = _roi(rect[:, 0].min(), rect[:, 1].min(), rect[:, 0].max(), rect[:, 1].max(), H, W)
        r, az = field_coords(mid[0], mid[1], H, W)
        rec = {'name': name, 'p0_px': p0.tolist(), 'p1_px': p1.tolist(), 'center_px': mid.tolist(), 'roi': roi, 'r': r, 'azimuth_deg': az, 'roi_rect': {'center_px': mid.tolist(), 'length_px': float(L), 'width_px': float(2 * w), 'angle_deg': 0.0}}
        rec.update(_edge_angles(p0, p1, n, mid, H, W))
        rec['roi_rect']['angle_deg'] = rec['edge_angle_deg']
        edges.append(rec)
    roi = _roi(corners[:, 0].min() - w, corners[:, 1].min() - w, corners[:, 0].max() + w, corners[:, 1].max() + w, H, W)
    tgt = _target('slanted_square', xc, yc, roi, H, W, side_px=float(side), angle_deg=float(rot_deg), corners_px=corners.tolist(), edges=edges)
    return (_ConvexPolygon(corners), tgt)

def _square_rotation(orientation: str, angle_deg: float, x: float, y: float, H: int, W: int) -> float:
    if orientation == 'grid':
        return float(angle_deg)
    if orientation == 'radial':
        _, az = field_coords(x, y, H, W)
        return float(az + angle_deg)
    raise ValueError(f"orientation must be 'grid' or 'radial', got {orientation!r}")

def _radial_side_scale(angle_deg: float) -> float:
    th = math.radians(angle_deg)
    return (abs(math.cos(th)) + abs(math.sin(th))) / math.sqrt(2.0)

def slanted_edge_chart(H: int, W: int, grid: tuple[int, int]=(5, 7), angle_deg: float=5.0, *, size_frac: float=0.5, orientation: Literal['grid', 'radial']='grid', lo: float=LO_DEFAULT, hi: float=HI_DEFAULT, channels: int=1, supersample: int=4, roi_len_frac: float=0.6, roi_half_width_frac: float=0.4) -> tuple[np.ndarray, dict]:
    _check_common(H, W, channels, supersample, lo, hi)
    ys, xs, ch, cw = _cell_centres(H, W, grid)
    side = size_frac * min(ch, cw)
    if orientation == 'radial':
        side *= _radial_side_scale(angle_deg)
    cov = np.zeros((H, W))
    targets = []
    for i, yc in enumerate(ys):
        for j, xc in enumerate(xs):
            rot = _square_rotation(orientation, angle_deg, xc, yc, H, W)
            shape, tgt = _slanted_square(xc, yc, side, rot, H, W, roi_len_frac, roi_half_width_frac)
            _accumulate(cov, shape, supersample)
            tgt['cell'] = [i, j]
            targets.append(tgt)
    params = dict(grid=list(grid), angle_deg=angle_deg, size_frac=size_frac, orientation=orientation, supersample=supersample, roi_len_frac=roi_len_frac, roi_half_width_frac=roi_half_width_frac)
    meta = _base_meta('slanted_edge', H, W, channels, lo, hi, hi, params)
    meta.update(ink='inside', side_px=float(side))
    return (_compose(cov, hi, lo, channels), _finish(meta, targets))

def _circle_target(kind: str, xc: float, yc: float, R: float, ring_width_frac: float, margin: float, H: int, W: int) -> tuple[Any, dict]:
    roi = _roi(xc - R - margin, yc - R - margin, xc + R + margin, yc + R + margin, H, W)
    r, az = field_coords(xc, yc, H, W)
    extra: dict[str, Any] = {'radius_px': float(R)}
    if kind == 'ring':
        r_in = R * (1.0 - ring_width_frac)
        shape: Any = _Annulus(xc, yc, r_in, R)
        extra['radius_in_px'] = float(r_in)
    elif kind == 'disc':
        shape = _Disc(xc, yc, R)
    else:
        raise ValueError(f"circle kind must be 'disc' or 'ring', got {kind!r}")
    extra['tangential_normal_deg'] = float(az) if r > 0 else None
    extra['sagittal_normal_deg'] = _wrap_deg(float(az) + 90.0) if r > 0 else None
    return (shape, _target(kind, xc, yc, roi, H, W, **extra))

def circle_chart(H: int, W: int, grid: tuple[int, int]=(5, 7), *, kind: Literal['disc', 'ring']='disc', radius_frac: float=0.3, ring_width_frac: float=0.35, lo: float=LO_DEFAULT, hi: float=HI_DEFAULT, channels: int=1, supersample: int=4) -> tuple[np.ndarray, dict]:
    _check_common(H, W, channels, supersample, lo, hi)
    if not 0.0 < radius_frac <= 0.45:
        raise ValueError('radius_frac must be in (0, 0.45]')
    ys, xs, ch, cw = _cell_centres(H, W, grid)
    m = min(ch, cw)
    R = radius_frac * m
    margin = 0.5 * (0.5 * m - R)
    cov = np.zeros((H, W))
    targets = []
    for i, yc in enumerate(ys):
        for j, xc in enumerate(xs):
            shape, tgt = _circle_target(kind, xc, yc, R, ring_width_frac, margin, H, W)
            area = math.pi * R * R if kind == 'disc' and R < 2 else None
            _accumulate(cov, shape, supersample, area)
            tgt['cell'] = [i, j]
            targets.append(tgt)
    params = dict(grid=list(grid), kind=kind, radius_frac=radius_frac, ring_width_frac=ring_width_frac, supersample=supersample)
    meta = _base_meta('circle' if kind == 'disc' else 'ring', H, W, channels, lo, hi, hi, params)
    meta.update(ink='inside', radius_px=float(R))
    return (_compose(cov, hi, lo, channels), _finish(meta, targets))

def _apply_h(Hm: np.ndarray, x: Any, y: Any) -> tuple[np.ndarray, np.ndarray]:
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    w = Hm[2, 0] * x + Hm[2, 1] * y + Hm[2, 2]
    if np.any(w <= 1e-09):
        raise ValueError('homography maps chart points behind the camera')
    return ((Hm[0, 0] * x + Hm[0, 1] * y + Hm[0, 2]) / w, (Hm[1, 0] * x + Hm[1, 1] * y + Hm[1, 2]) / w)

def homography_mapping(Hm: np.ndarray) -> PointMap:
    Hm = np.asarray(Hm, dtype=np.float64)
    return lambda x, y: _apply_h(Hm, x, y)

def _map_poly(Hm: Optional[np.ndarray], pts: np.ndarray) -> np.ndarray:
    if Hm is None:
        return pts
    x, y = _apply_h(Hm, pts[:, 0], pts[:, 1])
    return np.stack([x, y], axis=1)

def dot_grid_chart(H: int, W: int, pitch_px: Optional[float]=None, *, dot_radius_frac: float=0.2, polarity: Literal['dark', 'bright']='dark', homography: Optional[np.ndarray]=None, lo: float=LO_DEFAULT, hi: float=HI_DEFAULT, channels: int=1, supersample: int=4, roi_half_frac: float=0.45) -> tuple[np.ndarray, dict]:
    _check_common(H, W, channels, supersample, lo, hi)
    if not 0.0 < dot_radius_frac < 0.45:
        raise ValueError('dot_radius_frac must be in (0, 0.45)')
    if polarity not in ('dark', 'bright'):
        raise ValueError("polarity must be 'dark' or 'bright'")
    cx, cy, _ = image_geometry(H, W)
    p = float(pitch_px) if pitch_px else max(6.0, min(H, W) / 12.0)
    R = dot_radius_frac * p
    half = roi_half_frac * p
    Hm = None if homography is None else np.asarray(homography, dtype=np.float64)
    if Hm is None:
        imax, jmax = (int((cx - half) // p), int((cy - half) // p))
        irange, jrange = (range(-imax, imax + 1), range(-jmax, jmax + 1))
    else:
        try:
            ux, uy = _apply_h(np.linalg.inv(Hm), [0.0, W - 1.0, W - 1.0, 0.0], [0.0, 0.0, H - 1.0, H - 1.0])
            irange = range(int(math.floor((ux.min() - cx) / p)) - 1, int(math.ceil((ux.max() - cx) / p)) + 2)
            jrange = range(int(math.floor((uy.min() - cy) / p)) - 1, int(math.ceil((uy.max() - cy) / p)) + 2)
        except ValueError:
            imax, jmax = (int(2 * cx // p) + 2, int(2 * cy // p) + 2)
            irange, jrange = (range(-imax, imax + 1), range(-jmax, jmax + 1))
        if len(irange) * len(jrange) > 200000:
            raise ValueError('homography makes the dot grid too dense; increase pitch_px')
    theta = np.linspace(0.0, 2 * np.pi, 48, endpoint=False)
    cov = np.zeros((H, W))
    targets = []
    for j in jrange:
        for i in irange:
            x, y = (cx + i * p, cy + j * p)
            box = np.array([[x - half, y - half], [x + half, y - half], [x + half, y + half], [x - half, y + half]])
            if Hm is None:
                shape: Any = _Disc(x, y, R)
                xm, ym = (x, y)
                ext = (x - half, y - half, x + half, y + half)
            else:
                try:
                    mb = _map_poly(Hm, box)
                    xm_a, ym_a = _apply_h(Hm, x, y)
                except ValueError:
                    continue
                xm, ym = (float(xm_a), float(ym_a))
                ext = (mb[:, 0].min(), mb[:, 1].min(), mb[:, 0].max(), mb[:, 1].max())
                if not _inside(*ext, H, W):
                    continue
                circ = np.stack([x + R * np.cos(theta), y + R * np.sin(theta)], axis=1)
                shape = _ConvexPolygon(_map_poly(Hm, circ))
            if not _inside(*ext, H, W):
                continue
            area = math.pi * R * R if Hm is None and R < 2 else None
            _accumulate(cov, shape, supersample, area)
            targets.append(_target('dot', xm, ym, _roi(*ext, H, W), H, W, radius_px=float(R), grid_index=[i, j], polarity=polarity))
    params = dict(pitch_px=p, dot_radius_frac=dot_radius_frac, polarity=polarity, homography=None if Hm is None else Hm.tolist(), supersample=supersample, roi_half_frac=roi_half_frac)
    bg, ink = (hi, lo) if polarity == 'dark' else (lo, hi)
    meta = _base_meta('dot_grid', H, W, channels, lo, hi, bg, params)
    meta.update(ink='dots', pitch_px=p, radius_px=float(R), center_index=[0, 0])
    return (_compose(cov, bg, ink, channels), _finish(meta, targets))

def checkerboard(H: int, W: int, squares: tuple[int, int]=(6, 8), *, square_px: Optional[float]=None, border_frac: float=0.05, homography: Optional[np.ndarray]=None, lo: float=LO_DEFAULT, hi: float=HI_DEFAULT, channels: int=1, supersample: int=4) -> tuple[np.ndarray, dict]:
    _check_common(H, W, channels, supersample, lo, hi)
    rows, cols = (int(squares[0]), int(squares[1]))
    if rows < 2 or cols < 2:
        raise ValueError('need at least 2x2 squares')
    cx, cy, _ = image_geometry(H, W)
    s = float(square_px) if square_px else min(H * (1 - 2 * border_frac) / rows, W * (1 - 2 * border_frac) / cols)
    xb, yb = (cx - cols * s / 2.0, cy - rows * s / 2.0)
    Hm = None if homography is None else np.asarray(homography, dtype=np.float64)
    cov = np.zeros((H, W))
    for i in range(rows):
        for j in range(cols):
            if (i + j) % 2:
                continue
            q = np.array([[xb + j * s, yb + i * s], [xb + (j + 1) * s, yb + i * s], [xb + (j + 1) * s, yb + (i + 1) * s], [xb + j * s, yb + (i + 1) * s]])
            _accumulate(cov, _ConvexPolygon(_map_poly(Hm, q)), supersample)
    half = 0.4 * s
    targets = []
    for i in range(1, rows):
        for j in range(1, cols):
            x, y = (xb + j * s, yb + i * s)
            box = np.array([[x - half, y - half], [x + half, y - half], [x + half, y + half], [x - half, y + half]])
            mb = _map_poly(Hm, box)
            ext = (mb[:, 0].min(), mb[:, 1].min(), mb[:, 0].max(), mb[:, 1].max())
            if not _inside(*ext, H, W):
                continue
            (xm, ym), = _map_poly(Hm, np.array([[x, y]]))
            targets.append(_target('corner', xm, ym, _roi(*ext, H, W), H, W, grid_index=[j - 1, i - 1], object_xy=[float(j), float(i)]))
    outer = _map_poly(Hm, np.array([[xb, yb], [xb + cols * s, yb], [xb + cols * s, yb + rows * s], [xb, yb + rows * s]]))
    params = dict(squares=[rows, cols], square_px=s, border_frac=border_frac, homography=None if Hm is None else Hm.tolist(), supersample=supersample)
    meta = _base_meta('checkerboard', H, W, channels, lo, hi, hi, params)
    meta.update(ink='dark squares, (row 0, col 0) dark', square_px=s, pattern_size=[cols - 1, rows - 1], board_corners_px=outer.tolist())
    return (_compose(cov, hi, lo, channels), _finish(meta, targets))

def _render_star(img: np.ndarray, xc: float, yc: float, R: float, r_in: float, n: int, profile: str, lo: float, hi: float, bg: float, ss: int) -> None:
    H, W = img.shape
    x0, x1 = (max(int(math.floor(xc - R)) - 1, 0), min(int(math.ceil(xc + R)) + 2, W))
    y0, y1 = (max(int(math.floor(yc - R)) - 1, 0), min(int(math.ceil(yc + R)) + 2, H))
    if x0 >= x1 or y0 >= y1:
        return
    o = (np.arange(ss) + 0.5) / ss - 0.5
    sx = (np.arange(x0, x1, dtype=np.float64)[:, None] + o[None, :]).reshape(-1)
    mid, amp = (0.5 * (lo + hi), 0.5 * (hi - lo))
    rows_per_chunk = max(1, int(2000000 // max(1, sx.size * ss)))
    for ya in range(y0, y1, rows_per_chunk):
        yb = min(ya + rows_per_chunk, y1)
        sy = (np.arange(ya, yb, dtype=np.float64)[:, None] + o[None, :]).reshape(-1)
        X, Y = np.meshgrid(sx, sy)
        dx, dy = (X - xc, Y - yc)
        rho = np.hypot(dx, dy)
        phi = np.arctan2(dy, dx)
        if profile == 'sine':
            star = mid + amp * np.cos(n * phi)
        else:
            psi = n * phi - 0.5 * np.pi
            dphi = (psi - np.pi * np.round(psi / np.pi)) / n
            dist = rho * np.abs(np.sin(dphi))
            d = np.where(np.cos(n * phi) < 0.0, -dist, dist)
            phib = phi - dphi
            star = hi - (hi - lo) * pixel_edge_coverage(-d, -np.sin(phib), np.cos(phib), 1.0 / ss)
        star = np.where(rho < r_in, mid, star)
        safe = np.maximum(rho, 1e-12)
        c_out = pixel_edge_coverage(R - rho, dx / safe, dy / safe, 1.0 / ss)
        val = bg + (star - bg) * c_out
        img[ya:yb, x0:x1] = val.reshape(yb - ya, ss, x1 - x0, ss).mean(axis=(1, 3))

def siemens_star_chart(H: int, W: int, grid: tuple[int, int]=(3, 5), *, n_cycles: int=32, radius_frac: float=0.42, profile: Literal['sine', 'square']='sine', background: Optional[float]=None, lo: float=LO_DEFAULT, hi: float=HI_DEFAULT, channels: int=1, supersample: int=8) -> tuple[np.ndarray, dict]:
    _check_common(H, W, channels, supersample, lo, hi)
    if profile not in ('sine', 'square'):
        raise ValueError("profile must be 'sine' or 'square'")
    bg = 0.5 * (lo + hi) if background is None else float(background)
    _check_common(H, W, channels, supersample, bg)
    ys, xs, ch, cw = _cell_centres(H, W, grid)
    m = min(ch, cw)
    R = radius_frac * m
    r_in = max(n_cycles / math.pi, 1.0)
    if r_in >= R:
        raise ValueError(f'star too small for {n_cycles} cycles (R={R:.1f}px, Nyquist radius {r_in:.1f}px): reduce n_cycles or the grid')
    margin = 0.5 * (0.5 * m - R)
    img2 = np.full((H, W), bg, dtype=np.float64)
    targets = []
    for i, yc in enumerate(ys):
        for j, xc in enumerate(xs):
            _render_star(img2, xc, yc, R, r_in, n_cycles, profile, lo, hi, bg, supersample)
            roi = _roi(xc - R - margin, yc - R - margin, xc + R + margin, yc + R + margin, H, W)
            targets.append(_target('star', xc, yc, roi, H, W, radius_px=float(R), inner_radius_px=float(r_in), n_cycles=int(n_cycles), profile=profile, cell=[i, j]))
    params = dict(grid=list(grid), n_cycles=n_cycles, radius_frac=radius_frac, profile=profile, supersample=supersample)
    meta = _base_meta('siemens_star', H, W, channels, lo, hi, bg, params)
    meta.update(freq_formula='f(rho) = n_cycles / (2*pi*rho) [cycles/px]', nyquist_radius_px=float(n_cycles / math.pi))
    img = img2.astype(np.float32)[..., None]
    if channels == 3:
        img = np.repeat(img, 3, axis=2)
    return (np.ascontiguousarray(img), _finish(meta, targets))

def flat_field(H: int, W: int, level: float=HI_DEFAULT, *, channels: int=1, patch_grid: tuple[int, int]=(7, 9), patch_frac: float=0.5) -> tuple[np.ndarray, dict]:
    _check_common(H, W, channels, 1, level)
    rows, cols = (int(patch_grid[0]), int(patch_grid[1]))
    ps = patch_frac * min(H / rows, W / cols)
    hw = 0.5 * ps
    xs = np.linspace(hw, W - 1 - hw, cols) if cols > 1 else np.array([(W - 1) / 2.0])
    ys = np.linspace(hw, H - 1 - hw, rows) if rows > 1 else np.array([(H - 1) / 2.0])
    targets = []
    for i, y in enumerate(ys):
        for j, x in enumerate(xs):
            targets.append(_target('flat_patch', x, y, _roi(x - hw, y - hw, x + hw, y + hw, H, W), H, W, level=float(level), cell=[i, j]))
    params = dict(level=level, patch_grid=[rows, cols], patch_frac=patch_frac)
    meta = _base_meta('flat_field', H, W, channels, level, level, level, params)
    img = np.full((H, W, channels), level, dtype=np.float32)
    return (img, _finish(meta, targets))
MULTI_TARGET_LAYOUTS: tuple[str, ...] = ('full', 'legacy')
DOT_SEARCH_FRAC: float = 0.45
DOT_SEARCH_FRAC_OUTER: float = 0.35
EDGE_SLACK: float = 0.025
DOT_INNER_R: float = 0.86
CORNER_APEX_KINDS: tuple[str, ...] = ('dot', 'square', 'circle')
CORNER_APEX_DEFAULT: tuple[str, ...] = ('dot', 'square', 'dot', 'circle')
FIDUCIAL_NAMES: tuple[str, ...] = ('TL', 'TR', 'BR', 'BL')
FIDUCIAL_PHASES: tuple[str, ...] = ('A', 'B', 'B', 'B')

def _quadrant_signs(xc: float, yc: float, cx: float, cy: float) -> tuple[int, int]:
    eps = 1e-06
    if xc > cx + eps:
        sx = -1
    elif xc < cx - eps:
        sx = 1
    else:
        sx = 1 if yc <= cy + eps else -1
    if yc > cy + eps:
        sy = -1
    elif yc < cy - eps:
        sy = 1
    else:
        sy = 1 if xc <= cx + eps else -1
    return (sx, sy)

def _point_poly_dist(px: float, py: float, verts: np.ndarray) -> float:
    a = np.asarray(verts, dtype=np.float64).reshape(-1, 2)
    b = np.roll(a, -1, axis=0)
    ab = b - a
    t = ((px - a[:, 0]) * ab[:, 0] + (py - a[:, 1]) * ab[:, 1]) / np.maximum((ab * ab).sum(1), 1e-12)
    t = np.clip(t, 0.0, 1.0)
    return float(np.hypot(px - (a[:, 0] + t * ab[:, 0]), py - (a[:, 1] + t * ab[:, 1])).min())

def _disc_polygon(xc: float, yc: float, R: float, n: int=64) -> np.ndarray:
    th = np.linspace(0.0, 2.0 * np.pi, n, endpoint=False)
    Rp = R * math.sqrt(2.0 * math.pi / (n * math.sin(2.0 * math.pi / n)))
    return np.stack([xc + Rp * np.cos(th), yc + Rp * np.sin(th)], axis=1)

class _MappedDisc:

    def __init__(self, Hm: np.ndarray, cx: float, cy: float, R: float) -> None:
        self.Hm = np.asarray(Hm, dtype=np.float64)
        self.G = np.linalg.inv(self.Hm)
        self.c = (float(cx), float(cy))
        self.R = float(R)

    def bounds(self) -> tuple[float, float, float, float]:
        p = _map_poly(self.Hm, _disc_polygon(self.c[0], self.c[1], 1.06 * self.R + 0.5, 32))
        return (float(p[:, 0].min()) - 1.0, float(p[:, 1].min()) - 1.0, float(p[:, 0].max()) + 1.0, float(p[:, 1].max()) + 1.0)

    def _geom(self, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        G = self.G
        a = G[0, 0] * x + G[0, 1] * y + G[0, 2]
        b = G[1, 0] * x + G[1, 1] * y + G[1, 2]
        w = G[2, 0] * x + G[2, 1] * y + G[2, 2]
        qx, qy = (a / w, b / w)
        w2 = w * w
        j00, j01 = ((G[0, 0] * w - a * G[2, 0]) / w2, (G[0, 1] * w - a * G[2, 1]) / w2)
        j10, j11 = ((G[1, 0] * w - b * G[2, 0]) / w2, (G[1, 1] * w - b * G[2, 1]) / w2)
        dx, dy = (qx - self.c[0], qy - self.c[1])
        rho = np.hypot(dx, dy)
        safe = np.maximum(rho, 1e-12)
        nx, ny = (dx / safe, dy / safe)
        gx, gy = (j00 * nx + j10 * ny, j01 * nx + j11 * ny)
        gn = np.maximum(np.hypot(gx, gy), 1e-12)
        return ((self.R - rho) / gn, gx / gn, gy / gn)

    def sdf(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        d, _, _ = self._geom(x, y)
        return -d

    def sub_coverage(self, x: np.ndarray, y: np.ndarray, h: float) -> np.ndarray:
        d, nx, ny = self._geom(x, y)
        return pixel_edge_coverage(d, nx, ny, h)

def _raster_shapes(shapes: Sequence[tuple], H: int, W: int, ss: int, Hm: Optional[np.ndarray]=None) -> np.ndarray:
    cov = np.zeros((H, W), dtype=np.float32 if H * W > 4000000 else np.float64)
    for s in shapes:
        kind = s[0]
        if kind == 'poly':
            verts = s[1] if Hm is None else _map_poly(Hm, np.asarray(s[1], dtype=np.float64))
            _accumulate(cov, _ConvexPolygon(verts), ss)
        elif kind == 'disc':
            _, x, y, R, area = s
            if Hm is None:
                _accumulate(cov, _Disc(x, y, R), ss, area)
            else:
                _accumulate(cov, _MappedDisc(Hm, x, y, R), ss)
        elif kind == 'ring':
            _, x, y, ri, ro = s
            if Hm is None:
                _accumulate(cov, _Annulus(x, y, ri, ro), ss)
            else:
                _accumulate(cov, _MappedDisc(Hm, x, y, ro), ss)
                _accumulate(cov, _MappedDisc(Hm, x, y, ri), ss, sign=-1.0)
        else:
            raise ValueError(f'unknown shape kind {kind!r}')
    return cov

def _circle_shape(kind: str, x: float, y: float, R: float, ring_width_frac: float) -> tuple:
    if kind == 'ring':
        return ('ring', float(x), float(y), float(R * (1.0 - ring_width_frac)), float(R))
    return ('disc', float(x), float(y), float(R), None)

class _LayoutError(RuntimeError):
    pass

def corner_apex_kinds(corner_apex: Any='auto') -> tuple[str, str, str, str]:
    alias = {'dot': 'dot', 'square': 'square', 'slanted_square': 'square', 'circle': 'circle', 'disc': 'circle', 'ring': 'circle'}
    if isinstance(corner_apex, str):
        kinds = list(CORNER_APEX_DEFAULT) if corner_apex == 'auto' else [corner_apex] * 4
    else:
        kinds = [str(k) for k in corner_apex]
    if len(kinds) != 4 or any((k not in alias for k in kinds)):
        raise ValueError(f"corner_apex must be 'auto', one of {CORNER_APEX_KINDS} or a sequence of 4 of them (TL, TR, BR, BL), got {corner_apex!r}")
    out = tuple((alias[k] for k in kinds))
    return (out[0], out[1], out[2], out[3])

def rho_of(H: int, W: int) -> float:
    return 0.5 * math.hypot(W, H)

def _apex_offset(H: int, W: int, r_goal: float) -> float:
    S = float(W + H)
    rho2 = 0.25 * float(W * W + H * H)
    disc = S * S - 8.0 * rho2 * (1.0 - r_goal * r_goal)
    return max(0.0, 0.25 * (S - math.sqrt(max(disc, 0.0))))

def _ext(rot_deg: float) -> float:
    th = math.radians(rot_deg)
    return abs(math.cos(th)) + abs(math.sin(th))

def _mt_corner_cell(i: int, j: int, k: int, apex: str, H: int, W: int, cw: float, ch: float, g: dict, fiducials: bool, shapes: list, targets: list, fids: list) -> dict:
    land = W >= H
    ex = 1.0 if j == 0 else -1.0
    ey = 1.0 if i == 0 else -1.0
    X0 = -0.5 if j == 0 else W - 0.5
    Y0 = -0.5 if i == 0 else H - 0.5

    def P(u: float, v: float) -> tuple[float, float]:
        return (X0 + ex * u, Y0 + ey * v)

    def B(border: str, s: float, t: float) -> tuple[float, float]:
        return P(t, s) if (border == 'short') == land else P(s, t)
    m, cd, clr, Rd = (g['m'], g['cd'], g['clr'], g['Rd'])
    loc_t: list[dict] = []
    loc_s: list[list] = []

    def free(cands: list[dict]) -> bool:
        return not _audit(loc_t + cands, [], H, W, m, g['orientation'], zone_margin=g['zm'], ink_clearance=clr, patch_margin=g['pcl'])

    def add(sh: list, t: dict, **extra: Any) -> dict:
        t.update(cell=[i, j], corner=True, **extra)
        loc_t.append(t)
        loc_s.append(sh)
        return t

    def half_ext(kind: str, size: float, x: float, y: float) -> float:
        if kind == 'square':
            return 0.5 * size * _ext(_square_rotation(g['orientation'], g['angle_deg'], x, y, H, W))
        return float(size) if kind == 'circle' else float(Rd)

    def make(kind: str, x: float, y: float, size: float) -> tuple[list, dict]:
        if kind == 'square':
            rot = _square_rotation(g['orientation'], g['angle_deg'], x, y, H, W)
            sq, t = _slanted_square(x, y, size, rot, H, W, 0.6, 0.4)
            t['sub'] = 'square'
            return ([('poly', sq.verts)], t)
        if kind == 'circle':
            cm = max(2.0, g['circle_margin'] * size / g['Rc'])
            _, t = _circle_target(g['circle_kind'], x, y, size, g['ring_width_frac'], cm, H, W)
            t['sub'] = 'circle'
            return ([_circle_shape(g['circle_kind'], x, y, size, g['ring_width_frac'])], t)
        dh = g['dot_half_corner']
        t = _target('dot', x, y, _roi(x - dh, y - dh, x + dh, y + dh, H, W), H, W, radius_px=float(Rd), polarity='dark', sub='dot1')
        return ([('disc', x, y, Rd, math.pi * Rd * Rd if Rd < 2 else None)], t)
    a_goal = _apex_offset(H, W, g['apex_r'])
    if apex == 'dot':
        size, a = (Rd, cd + Rd)
    else:
        std = g['side'] if apex == 'square' else g['Rc']
        a, size = (a_goal, std)
        for _ in range(4):
            unit = half_ext(apex, 1.0, *P(a, a))
            size = min(max((a_goal - cd) / unit, g['apex_min'] * std), std)
            a = cd + size * unit
    xa, ya = P(a, a)
    apex_size = float(size)
    sh, ta = make(apex, xa, ya, apex_size)
    add(sh, ta, apex=True, tier=0)
    e_apex = half_ext(apex, apex_size, xa, ya)
    far = cd + 2.0 * e_apex
    rest = [kd for kd in ('dot', 'square', 'circle') if kd != apex]
    s_max = 2.0 * max(cw, ch)
    for tier, (border, kind) in enumerate(zip(('short', 'long'), rest), start=1):
        size = Rd if kind == 'dot' else g['corner_scale'] * (g['side'] if kind == 'square' else g['Rc'])
        s, done = (far + clr, False)
        while s <= s_max:
            e = half_ext(kind, size, *B(border, s, cd))
            e = half_ext(kind, size, *B(border, s + e, cd + e))
            x, y = B(border, s + e, cd + e)
            sh, t = make(kind, x, y, size)
            if free([t]):
                add(sh, t, tier=tier)
                done = True
                break
            s += g['step']
        if not done:
            raise _LayoutError(f'corner {FIDUCIAL_NAMES[k]}: no room for the {kind} along the {border} border')
    hp, hi = (g['hp'], g['hi'])

    def patch(x: float, y: float, h: float) -> dict:
        return _target('bg_patch', x, y, _roi(x - h, y - h, x + h, y + h, H, W), H, W, level=float(hi), sub='bg')
    n_patch = 0
    if apex in ('dot', 'circle'):
        found = False
        for h in np.linspace(hp, 1.0, 9):
            for u0 in (0.0, 0.25, 0.5, 1.0):
                t = patch(*P(u0 + h, u0 + h), float(h))
                x0, y0, x1, y1 = t['roi']
                if min(x1 - x0, y1 - y0) >= 3 and free([t]):
                    add([], t, tier=0)
                    n_patch += 1
                    found = True
                    break
            if found:
                break
    for border in ('short', 'long'):
        t_in = max(0.25, 0.5 * cd) + hp
        s = far + g['pcl'] + 1.0
        while s <= s_max:
            t = patch(*B(border, s + hp, t_in), hp)
            if free([t]):
                add([], t, tier=0)
                n_patch += 1
                break
            s += g['step']
    xf, yf = P(0.75 * cw, 0.75 * ch)
    if fiducials:
        f = g['f']
        quads = {'TL': [[xf - f, yf - f], [xf, yf - f], [xf, yf], [xf - f, yf]], 'TR': [[xf, yf - f], [xf + f, yf - f], [xf + f, yf], [xf, yf]], 'BR': [[xf, yf], [xf + f, yf], [xf + f, yf + f], [xf, yf + f]], 'BL': [[xf - f, yf], [xf, yf], [xf, yf + f], [xf - f, yf + f]]}
        dark = ('TL', 'BR') if FIDUCIAL_PHASES[k] == 'A' else ('TR', 'BL')
        for q in dark:
            shapes.append(('poly', np.asarray(quads[q], dtype=np.float64)))
        pad = 0.6 * f
        r, az = field_coords(xf, yf, H, W)
        fids.append({'id': k, 'type': 'fiducial', 'name': FIDUCIAL_NAMES[k], 'phase': FIDUCIAL_PHASES[k], 'pattern': '2x2 checker; phase A = dark top-left + bottom-right quadrants, B = dark top-right + bottom-left (chart orientation); the saddle point is the centre', 'center_px': [float(xf), float(yf)], 'r': float(r), 'azimuth_deg': float(az), 'half_size_px': float(f), 'corners_px': [[xf - f, yf - f], [xf + f, yf - f], [xf + f, yf + f], [xf - f, yf + f]], 'squares': [{'quadrant': q, 'corners_px': quads[q]} for q in dark], 'roi': _roi(xf - f - pad, yf - f - pad, xf + f + pad, yf + f + pad, H, W), 'cell': [i, j]})
    else:
        dh, bg_off, bg_hx, bg_hy = (g['dot_half'], g['bg_off'], g['bg_hx'], g['bg_hy'])
        add([('disc', xf, yf, Rd, math.pi * Rd * Rd if Rd < 2 else None)], _target('dot', xf, yf, _roi(xf - dh, yf - dh, xf + dh, yf + dh, H, W), H, W, radius_px=float(Rd), polarity='dark', sub='dot2'), tier=3)
        for sgn in (-1.0, 1.0):
            yb = yf + sgn * bg_off
            add([], _target('bg_patch', xf, yb, _roi(xf - bg_hx, yb - bg_hy, xf + bg_hx, yb + bg_hy, H, W), H, W, level=float(hi), sub='bg'), tier=3)
    for sh in loc_s:
        shapes.extend(sh)
    targets.extend(loc_t)
    rec: dict[str, Any] = {'corner': FIDUCIAL_NAMES[k], 'cell': [i, j], 'apex': apex, 'apex_r': float(ta['r']), 'apex_center_px': list(ta['center_px']), 'apex_size_px': apex_size, 'n_bg_patches': n_patch, 'note': 'apex_size_px: dot radius / square side / circle radius; r_* in the chart frame'}
    for t in loc_t:
        if t['type'] != 'bg_patch':
            key = {'slanted_square': 'square', 'disc': 'circle', 'ring': 'circle'}.get(t['type'], t['type'])
            rec[f'r_{key}'] = max(rec.get(f'r_{key}', 0.0), float(t['r']))
    rec['r_bg_patch'] = max([float(t['r']) for t in loc_t if t['type'] == 'bg_patch'] or [0.0])
    return rec

def _box_poly_intersect(box: Sequence[float], verts: np.ndarray) -> bool:
    v = np.asarray(verts, dtype=np.float64).reshape(-1, 2)
    x0, y0, x1, y1 = (float(t) for t in box)
    if v[:, 0].max() < x0 or v[:, 0].min() > x1 or v[:, 1].max() < y0 or (v[:, 1].min() > y1):
        return False
    bc = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
    e = np.roll(v, -1, axis=0) - v
    for nx, ny in np.stack([e[:, 1], -e[:, 0]], axis=1):
        pv, pb = (v @ (nx, ny), bc @ (nx, ny))
        if pv.max() < pb.min() or pb.max() < pv.min():
            return False
    return True

def _box_circle_dist(box: Sequence[float], x: float, y: float) -> float:
    x0, y0, x1, y1 = (float(t) for t in box)
    return float(math.hypot(max(x0 - x, 0.0, x - x1), max(y0 - y, 0.0, y - y1)))

def _inside_poly(x: float, y: float, verts: np.ndarray) -> bool:
    return bool(_ConvexPolygon(verts).sdf(np.array([x]), np.array([y]))[0] <= 0.0)

def _poly_poly_dist(a: np.ndarray, b: np.ndarray) -> float:
    if any((_inside_poly(p[0], p[1], b) for p in a)) or any((_inside_poly(p[0], p[1], a) for p in b)):
        return 0.0
    return min(min((_point_poly_dist(p[0], p[1], b) for p in a)), min((_point_poly_dist(p[0], p[1], a) for p in b)))

def dot_search_zone(x: float, y: float, r: float, sub: float, H: int, W: int, margin: float=0.0, edge_slack: Optional[float]=None) -> list[float]:
    frac = DOT_SEARCH_FRAC if r <= DOT_INNER_R else DOT_SEARCH_FRAC_OUTER
    hs = int(math.ceil(frac * sub - 1e-09))
    slack = EDGE_SLACK * 0.5 * math.hypot(W, H) if edge_slack is None else float(edge_slack)
    lo_x, hi_x = (min(hs, (W - 1) // 2), max(W - 1 - hs, (W - 1) // 2))
    lo_y, hi_y = (min(hs, (H - 1) // 2), max(H - 1 - hs, (H - 1) // 2))
    rx, ry = (int(round(x)), int(round(y)))
    cx0, cy0 = (int(np.clip(rx, lo_x, hi_x)), int(np.clip(ry, lo_y, hi_y)))
    box = [cx0 - hs - 0.5 - margin, cy0 - hs - 0.5 - margin, cx0 + hs + 0.5 + margin, cy0 + hs + 0.5 + margin]
    if rx < lo_x:
        box[2] += slack
    elif rx > hi_x:
        box[0] -= slack
    if ry < lo_y:
        box[3] += slack
    elif ry > hi_y:
        box[1] -= slack
    return box

def _audit(targets: Sequence[dict], fiducials: Sequence[dict], H: int, W: int, sub: float, orientation: str, *, zone_margin: float, ink_clearance: float=1.0, patch_margin: float=1.0) -> list[str]:
    ink: list[tuple[Any, str, str, Any]] = []
    zones: list[tuple[str, Any, list[float]]] = []
    for n, t in enumerate(targets):
        own = ('t', n)
        name = f'{t['type']}#{(t['id'] if int(t.get('id', -1)) >= 0 else 'new%d' % n)}'
        ty = t['type']
        if ty == 'slanted_square':
            ink.append((own, name, 'poly', np.asarray(t['corners_px'], dtype=np.float64)))
            if orientation == 'grid':
                for e in t.get('edges', []):
                    x0, y0, x1, y1 = e['roi']
                    zones.append((name + ':' + e['name'], own, [x0 - 0.5, y0 - 0.5, x1 - 0.5, y1 - 0.5]))
        elif ty in ('disc', 'ring', 'dot'):
            x, y = t['center_px']
            ink.append((own, name, 'circle', (float(x), float(y), float(t['radius_px']))))
            if ty == 'dot':
                zones.append((name + ':search', own, dot_search_zone(float(x), float(y), float(t['r']), sub, H, W, zone_margin)))
                x0, y0, x1, y1 = t['roi']
                zones.append((name + ':roi', own, [x0 - 0.5, y0 - 0.5, x1 - 0.5, y1 - 0.5]))
            else:
                x0, y0, x1, y1 = t['roi']
                zones.append((name + ':roi', own, [x0 - 0.5, y0 - 0.5, x1 - 0.5, y1 - 0.5]))
        elif ty in ('bg_patch', 'flat_patch'):
            x0, y0, x1, y1 = t['roi']
            pm = float(patch_margin)
            zones.append((name, None, [x0 - 0.5 - pm, y0 - 0.5 - pm, x1 - 0.5 + pm, y1 - 0.5 + pm]))
    for f in fiducials:
        own = ('f', f['id'])
        name = f'fiducial#{f['id']}'
        for q in f['squares']:
            ink.append((own, name, 'poly', np.asarray(q['corners_px'], dtype=np.float64)))
        x0, y0, x1, y1 = f['roi']
        zones.append((name + ':box', own, [x0 - 0.5, y0 - 0.5, x1 - 0.5, y1 - 0.5]))
    if not ink:
        return []

    def bbox(kind: str, geo: Any) -> list[float]:
        if kind == 'poly':
            return [geo[:, 0].min(), geo[:, 1].min(), geo[:, 0].max(), geo[:, 1].max()]
        x, y, R = geo
        return [x - R, y - R, x + R, y + R]
    boxes = np.array([bbox(kd, gm) for _, _, kd, gm in ink], dtype=np.float64).reshape(-1, 4)
    out: list[str] = []
    cl = float(ink_clearance)
    for a in range(len(ink)):
        near = np.flatnonzero((boxes[:, 0] <= boxes[a, 2] + cl) & (boxes[:, 2] >= boxes[a, 0] - cl) & (boxes[:, 1] <= boxes[a, 3] + cl) & (boxes[:, 3] >= boxes[a, 1] - cl))
        for b in near[near > a]:
            oa, na, ka, ga = ink[a]
            ob, nb, kb, gb = ink[int(b)]
            if oa == ob:
                continue
            if ka == 'circle' and kb == 'circle':
                d = math.hypot(ga[0] - gb[0], ga[1] - gb[1]) - ga[2] - gb[2]
            elif ka == 'circle' or kb == 'circle':
                (cx_, cy_, R), poly = (ga, gb) if ka == 'circle' else (gb, ga)
                d = 0.0 if _inside_poly(cx_, cy_, poly) else _point_poly_dist(cx_, cy_, poly) - R
            else:
                d = _poly_poly_dist(ga, gb)
            if d < cl:
                out.append(f'ink {na} and {nb} only {d:.2f} px apart')
    for zname, owner, z in zones:
        cand = np.flatnonzero((boxes[:, 0] <= z[2]) & (boxes[:, 2] >= z[0]) & (boxes[:, 1] <= z[3]) & (boxes[:, 3] >= z[1]))
        for b in cand:
            ob, nb, kb, gb = ink[int(b)]
            if owner is not None and ob == owner:
                continue
            hit = _box_circle_dist(z, gb[0], gb[1]) < gb[2] if kb == 'circle' else _box_poly_intersect(z, gb)
            if hit:
                out.append(f'zone {zname} contains ink of {nb}')
    return out

def layout_audit(meta: dict, *, ink_clearance_px: float=1.0, zone_margin_px: Optional[float]=None) -> list[str]:
    sub = float(meta.get('subcell_px', 0.1 * min(meta['H'], meta['W'])))
    margin = max(1.5, 0.05 * sub) if zone_margin_px is None else float(zone_margin_px)
    orientation = meta.get('params', {}).get('orientation', 'grid')
    return _audit(meta['targets'], meta.get('fiducials', []) or [], int(meta['H']), int(meta['W']), sub, orientation, zone_margin=margin, ink_clearance=ink_clearance_px)

def _multi_target_build(H: int, W: int, grid: Sequence[int], angle_deg: float, orientation: str, square_frac: float, circle_frac: float, dot_frac: float, circle_kind: str, ring_width_frac: float, lo: float, hi: float, channels: int, supersample: int, layout: str, fiducials: bool, corner_margin: float, fiducial_frac: float, corner_apex: Any='auto', apex_r: float=0.952, corner_scale: float=0.75) -> tuple[list[tuple], dict]:
    _check_common(H, W, channels, supersample, lo, hi)
    if square_frac > 0.7 or circle_frac > 0.38 or dot_frac > 0.15:
        raise ValueError('target fractions too large for the multi-target layout')
    if layout not in MULTI_TARGET_LAYOUTS:
        raise ValueError(f'layout must be one of {MULTI_TARGET_LAYOUTS}, got {layout!r}')
    if not 0.0 <= corner_margin <= 0.1:
        raise ValueError('corner_margin must be in [0, 0.1] (fraction of the half diagonal)')
    if not 0.05 <= fiducial_frac <= 0.42:
        raise ValueError('fiducial_frac must be in [0.05, 0.42] (fraction of the sub-cell)')
    if circle_kind not in ('disc', 'ring'):
        raise ValueError(f"circle kind must be 'disc' or 'ring', got {circle_kind!r}")
    if not 0.85 <= apex_r <= 0.995:
        raise ValueError('apex_r must be in [0.85, 0.995]')
    if not 0.4 <= corner_scale <= 1.0:
        raise ValueError('corner_scale must be in [0.4, 1]')
    apex_kinds = corner_apex_kinds(corner_apex)
    cx, cy, rho = image_geometry(H, W)
    ys, xs, ch, cw = _cell_centres(H, W, grid)
    rows, cols = (int(grid[0]), int(grid[1]))
    sh, sw = (ch / 2.0, cw / 2.0)
    m = min(sh, sw)
    side_grid = square_frac * m
    side = side_grid * (_radial_side_scale(angle_deg) if orientation == 'radial' else 1.0)
    Rc, Rd = (circle_frac * m, dot_frac * m)
    g = dict(m=m, Rd=Rd, Rc=Rc, side=side, side_grid=side_grid, orientation=orientation, angle_deg=angle_deg, circle_kind=circle_kind, ring_width_frac=ring_width_frac, circle_margin=0.12 * m, dot_half=0.4 * m, bg_off=0.3 * m, bg_hx=0.15 * m, bg_hy=0.075 * m, hi=hi, f=fiducial_frac * m, apex_kinds=apex_kinds, apex_r=float(apex_r), corner_scale=float(corner_scale), apex_min=0.5, dot_half_corner=min(0.4, DOT_SEARCH_FRAC_OUTER - 0.02) * m)
    g['cd'] = max(1.5, corner_margin * rho)
    g['clr'] = max(2.0, 0.06 * m)
    g['zm'] = max(2.5, 0.08 * m)
    g['pcl'] = max(2.0, 0.06 * m)
    g['hp'] = max(1.5, 0.08 * m)
    g['step'] = max(0.25, 0.01 * m)
    note = ''
    full = layout == 'full'
    if full and (rows < 2 or cols < 2):
        full, note = (False, 'corner clusters need a grid of at least 2x2 cells (one frame corner per cell)')
    params = dict(grid=list(grid), angle_deg=angle_deg, orientation=orientation, square_frac=square_frac, circle_frac=circle_frac, dot_frac=dot_frac, circle_kind=circle_kind, ring_width_frac=ring_width_frac, supersample=supersample, layout=layout, fiducials=bool(fiducials), corner_margin=corner_margin, fiducial_frac=fiducial_frac, corner_apex=list(apex_kinds), apex_r=float(apex_r), corner_scale=float(corner_scale))
    shapes: list[tuple] = []
    meta: dict = {}
    if full:
        try:
            shapes, meta = _mt_cells(H, W, ys, xs, cw, ch, cx, cy, g, True, bool(fiducials), params, channels, lo, hi)
            conflicts = layout_audit(meta)
        except _LayoutError as ex:
            conflicts = [str(ex)]
        if conflicts:
            full, note = (False, f'corner clusters disabled ({len(conflicts)} layout conflicts, e.g. {conflicts[0]})')
    if not full:
        shapes, meta = _mt_cells(H, W, ys, xs, cw, ch, cx, cy, g, False, False, params, channels, lo, hi)
    if note:
        meta['layout_note'] = note
    return (shapes, meta)

def _mt_cells(H: int, W: int, ys: np.ndarray, xs: np.ndarray, cw: float, ch: float, cx: float, cy: float, g: dict, full: bool, use_fid: bool, params: dict, channels: int, lo: float, hi: float) -> tuple[list[tuple], dict]:
    rows, cols = (len(ys), len(xs))
    sh, sw = (ch / 2.0, cw / 2.0)
    m, side, Rc, Rd = (g['m'], g['side'], g['Rc'], g['Rd'])
    orientation, angle_deg = (g['orientation'], g['angle_deg'])
    circle_kind, ring_width_frac = (g['circle_kind'], g['ring_width_frac'])
    shapes: list[tuple] = []
    targets: list[dict] = []
    fids: list[dict] = []
    clusters: list[dict] = []
    corner_k = {(0, 0): 0, (0, cols - 1): 1, (rows - 1, cols - 1): 2, (rows - 1, 0): 3}
    dh, bg_off, bg_hx, bg_hy = (g['dot_half'], g['bg_off'], g['bg_hx'], g['bg_hy'])
    for i, yc in enumerate(ys):
        for j, xc in enumerate(xs):
            if full and (i, j) in corner_k:
                k = corner_k[i, j]
                clusters.append(_mt_corner_cell(i, j, k, g['apex_kinds'][k], H, W, cw, ch, g, use_fid, shapes, targets, fids))
                continue
            sx, sy = _quadrant_signs(xc, yc, cx, cy)
            xs_, ys_ = (xc - sx * sw / 2.0, yc - sy * sh / 2.0)
            rot = _square_rotation(orientation, angle_deg, xs_, ys_, H, W)
            shape, tgt = _slanted_square(xs_, ys_, side, rot, H, W, 0.6, 0.4)
            shapes.append(('poly', shape.verts))
            tgt.update(cell=[i, j], sub='square')
            targets.append(tgt)
            xcir, ycir = (xc + sx * sw / 2.0, yc + sy * sh / 2.0)
            shapes.append(_circle_shape(circle_kind, xcir, ycir, Rc, ring_width_frac))
            _, tgt = _circle_target(circle_kind, xcir, ycir, Rc, ring_width_frac, g['circle_margin'], H, W)
            tgt.update(cell=[i, j], sub='circle')
            targets.append(tgt)
            for name, xd, yd in (('dot1', xc + sx * sw / 2.0, yc - sy * sh / 2.0), ('dot2', xc - sx * sw / 2.0, yc + sy * sh / 2.0)):
                shapes.append(('disc', xd, yd, Rd, math.pi * Rd * Rd if Rd < 2 else None))
                roi = _roi(xd - dh, yd - dh, xd + dh, yd + dh, H, W)
                targets.append(_target('dot', xd, yd, roi, H, W, radius_px=float(Rd), polarity='dark', cell=[i, j], sub=name))
                for sgn in (-1.0, 1.0):
                    yb = yd + sgn * bg_off
                    roi = _roi(xd - bg_hx, yb - bg_hy, xd + bg_hx, yb + bg_hy, H, W)
                    targets.append(_target('bg_patch', xd, yb, roi, H, W, level=float(hi), cell=[i, j], sub='bg'))
    clusters.sort(key=lambda c: FIDUCIAL_NAMES.index(c['corner']))
    meta = _base_meta('multi_target', H, W, channels, lo, hi, hi, params)
    desc = '2x2 sub-cells per cell: square on the outer diagonal, circle on the inner diagonal, dots on the other diagonal; mirrored per quadrant (point-symmetric about the optical centre)'
    if full:
        desc += '; CORNER cells (full coverage): one apex target in the extreme corner (TL/TR/BR/BL = ' + '/'.join(g['apex_kinds']) + "), the two other PSF kinds along the short / long frame border just outside the apex's estimator zones, paper patches next to the apex, " + ('registration fiducial' if use_fid else 'inner dot') + ' on the inner diagonal'
    meta.update(ink='targets', subcell_px=float(m), side_px=float(side), radius_px=float(Rc), dot_radius_px=float(Rd), layout=desc, layout_name='full' if full else 'legacy', corner_clusters=clusters if full else [], dot_isolation_px=float(DOT_SEARCH_FRAC * m), fiducials=sorted(fids, key=lambda d: d['id']))
    if full:
        meta['corner_apex'] = list(g['apex_kinds'])
        meta['corner_geometry'] = {'clearance_px': float(g['cd']), 'ink_clearance_px': float(g['clr']), 'dot_zone_margin_px': float(g['zm']), 'patch_clearance_px': float(g['pcl']), 'corner_patch_half_px': float(g['hp']), 'apex_r_goal': float(g['apex_r']), 'corner_scale': float(g['corner_scale']), 'dot_search_frac': [DOT_SEARCH_FRAC, DOT_SEARCH_FRAC_OUTER], 'edge_slack_px': float(EDGE_SLACK * rho_of(H, W)), 'dot_inner_r': DOT_INNER_R}
    return (shapes, _finish(meta, targets))

def _field_reach(meta: dict) -> dict:
    out: dict[str, float] = {}
    for t in meta['targets']:
        if t.get('in_frame', True):
            out[t['type']] = round(max(out.get(t['type'], 0.0), float(t['r'])), 4)
    for f in meta.get('fiducials', []):
        if f.get('in_frame', True):
            out['fiducial'] = round(max(out.get('fiducial', 0.0), float(f['r'])), 4)
    return out

def _multi_target(H: int, W: int, grid: Sequence[int], angle_deg: float, kw: dict, render: bool) -> tuple[Optional[np.ndarray], dict]:
    homography = kw.pop('homography', None)
    chart_hw = kw.pop('chart_hw', None)
    channels = int(kw.get('channels', 1))
    supersample = int(kw.get('supersample', 4))
    lo, hi = (float(kw.get('lo', LO_DEFAULT)), float(kw.get('hi', HI_DEFAULT)))
    if homography is None:
        if chart_hw is not None and (int(chart_hw[0]), int(chart_hw[1])) != (int(H), int(W)):
            raise ValueError('chart_hw differs from (H, W): pass the chart -> image homography')
        Hc, Wc, Hm = (int(H), int(W), None)
    else:
        _check_common(H, W, channels, supersample, lo, hi)
        Hm = np.asarray(homography, dtype=np.float64).reshape(3, 3)
        if abs(Hm[2, 2]) < 1e-12:
            raise ValueError('degenerate homography')
        Hm = Hm / Hm[2, 2]
        Hc, Wc = (int(chart_hw[0]), int(chart_hw[1])) if chart_hw is not None else (int(H), int(W))
    shapes, meta = _multi_target_build(Hc, Wc, tuple((int(v) for v in grid)), float(angle_deg), **kw)
    if Hm is not None:
        meta['params'].update(homography=Hm.tolist(), chart_hw=[Hc, Wc])
        meta = project_meta(meta, Hm, (int(H), int(W)))
    meta['field_reach'] = _field_reach(meta)
    if not render:
        return (None, meta)
    cov = _raster_shapes(shapes, int(H), int(W), supersample, Hm)
    return (_compose(cov, hi, lo, channels), meta)

def multi_target_chart(H: int, W: int, grid: tuple[int, int]=(5, 7), angle_deg: float=5.0, *, orientation: Literal['grid', 'radial']='grid', square_frac: float=0.62, circle_frac: float=0.34, dot_frac: float=0.1, circle_kind: Literal['disc', 'ring']='disc', ring_width_frac: float=0.35, lo: float=LO_DEFAULT, hi: float=HI_DEFAULT, channels: int=1, supersample: int=4, layout: Literal['full', 'legacy']='full', fiducials: bool=True, corner_margin: float=0.015, fiducial_frac: float=0.36, corner_apex: Any='auto', apex_r: float=0.952, corner_scale: float=0.75, homography: Optional[np.ndarray]=None, chart_hw: Optional[Sequence[int]]=None) -> tuple[np.ndarray, dict]:
    kw = dict(orientation=orientation, square_frac=square_frac, circle_frac=circle_frac, dot_frac=dot_frac, circle_kind=circle_kind, ring_width_frac=ring_width_frac, lo=lo, hi=hi, channels=channels, supersample=supersample, layout=layout, fiducials=fiducials, corner_margin=corner_margin, fiducial_frac=fiducial_frac, corner_apex=corner_apex, apex_r=apex_r, corner_scale=corner_scale, homography=homography, chart_hw=chart_hw)
    img, meta = _multi_target(H, W, grid, angle_deg, kw, render=True)
    return (img, meta)

def multi_target_layout(H: int, W: int, grid: tuple[int, int]=(5, 7), angle_deg: float=5.0, **kw: Any) -> dict:
    base = dict(orientation='grid', square_frac=0.62, circle_frac=0.34, dot_frac=0.1, circle_kind='disc', ring_width_frac=0.35, lo=LO_DEFAULT, hi=HI_DEFAULT, channels=1, supersample=4, layout='full', fiducials=True, corner_margin=0.015, fiducial_frac=0.36, corner_apex='auto', apex_r=0.952, corner_scale=0.75, homography=None, chart_hw=None)
    unknown = set(kw) - set(base)
    if unknown:
        raise TypeError(f'unexpected arguments {sorted(unknown)}')
    base.update(kw)
    _, meta = _multi_target(H, W, grid, angle_deg, base, render=False)
    return meta

def make_chart(kind: str, H: int, W: int, **kw: Any) -> tuple[np.ndarray, dict]:
    if kind == 'slanted_edge':
        return slanted_edge_chart(H, W, **kw)
    if kind == 'circle':
        return circle_chart(H, W, **kw)
    if kind == 'ring':
        return circle_chart(H, W, kind='ring', **kw)
    if kind == 'dot_grid':
        return dot_grid_chart(H, W, **kw)
    if kind == 'checkerboard':
        return checkerboard(H, W, **kw)
    if kind == 'siemens_star':
        return siemens_star_chart(H, W, **kw)
    if kind == 'flat_field':
        return flat_field(H, W, **kw)
    if kind == 'multi_target':
        return multi_target_chart(H, W, **kw)
    raise ValueError(f'unknown chart kind {kind!r}; choose from {CHART_KINDS}')

def chart_to_tensor(img: np.ndarray, n_channels: Optional[int]=None, device: Any=None):
    import torch
    a = np.asarray(img, dtype=np.float32)
    if a.ndim == 2:
        a = a[..., None]
    if a.ndim != 3:
        raise ValueError(f'expected (H, W) or (H, W, C), got {a.shape}')
    C = a.shape[2]
    if n_channels is not None and n_channels != C:
        if C != 1:
            raise ValueError(f'cannot map {C} channels to {n_channels}')
        a = np.repeat(a, n_channels, axis=2)
    t = torch.from_numpy(np.ascontiguousarray(a.transpose(2, 0, 1)))[None]
    return t if device is None else t.to(device)

def _is_point(v: Any) -> bool:
    return isinstance(v, (list, tuple)) and len(v) == 2 and all((isinstance(c, (int, float)) and (not isinstance(c, bool)) for c in v))

def _is_box(v: Any) -> bool:
    return isinstance(v, (list, tuple)) and len(v) == 4 and all((isinstance(c, (int, float)) and (not isinstance(c, bool)) for c in v))

def warp_meta(meta: dict, mapping: PointMap, *, pad_px: float=0.0) -> dict:
    H, W = (int(meta['H']), int(meta['W']))

    def mp(pt: Sequence[float]) -> list[float]:
        x, y = mapping(np.array([float(pt[0])]), np.array([float(pt[1])]))
        return [float(np.asarray(x).reshape(-1)[0]), float(np.asarray(y).reshape(-1)[0])]

    def mbox(b: Sequence[float]) -> list[int]:
        x0, y0, x1, y1 = (float(c) for c in b)
        x1, y1 = (x1 - 1.0, y1 - 1.0)
        s = np.linspace(0.0, 1.0, 9)
        px = np.concatenate([x0 + (x1 - x0) * s, np.full(9, x1), x1 - (x1 - x0) * s, np.full(9, x0)])
        py = np.concatenate([np.full(9, y0), y0 + (y1 - y0) * s, np.full(9, y1), y1 - (y1 - y0) * s])
        mx, my = mapping(px, py)
        mx, my = (np.asarray(mx, dtype=np.float64), np.asarray(my, dtype=np.float64))
        return _roi(mx.min() - pad_px, my.min() - pad_px, mx.max() + pad_px, my.max() + pad_px, H, W)

    def walk(obj: Any) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                if k == 'roi' and _is_box(v):
                    out[k] = mbox(v)
                elif k.endswith('_px') and _is_point(v):
                    out[k] = mp(v)
                elif k.endswith('_px') and isinstance(v, list) and v and all((_is_point(q) for q in v)):
                    out[k] = [mp(q) for q in v]
                elif k in ('params', 'conventions'):
                    out[k] = copy.deepcopy(v)
                else:
                    out[k] = walk(v)
            if 'center_px' in out and 'r' in out and ('azimuth_deg' in out):
                cxm, cym = out['center_px']
                out['r'], out['azimuth_deg'] = field_coords(cxm, cym, H, W)
                out['in_frame'] = bool(-0.5 <= cxm <= W - 0.5 and -0.5 <= cym <= H - 0.5)
            if 'p0_px' in out and 'p1_px' in out and ('normal_angle_deg' in obj):
                th = math.radians(float(obj['normal_angle_deg']))
                out.update(_edge_angles(out['p0_px'], out['p1_px'], (math.cos(th), math.sin(th)), out.get('center_px', out['p0_px']), H, W))
                if isinstance(out.get('roi_rect'), dict):
                    out['roi_rect']['angle_deg'] = out['edge_angle_deg']
            return out
        if isinstance(obj, list):
            return [walk(v) for v in obj]
        return obj
    res = walk(meta)
    res['warped'] = True
    res['warp_note'] = 'geometry mapped ideal->observed; scalar sizes (radius_px, side_px, ...) are in ideal-chart pixels'
    return _to_jsonable(res)

def local_scale(homography: np.ndarray, x: float, y: float) -> float:
    Hm = np.asarray(homography, dtype=np.float64).reshape(3, 3)
    w = Hm[2, 0] * x + Hm[2, 1] * y + Hm[2, 2]
    if abs(w) < 1e-12:
        raise ValueError("point on the homography's horizon")
    u = Hm[0, 0] * x + Hm[0, 1] * y + Hm[0, 2]
    v = Hm[1, 0] * x + Hm[1, 1] * y + Hm[1, 2]
    j = np.array([[Hm[0, 0] * w - u * Hm[2, 0], Hm[0, 1] * w - u * Hm[2, 1]], [Hm[1, 0] * w - v * Hm[2, 0], Hm[1, 1] * w - v * Hm[2, 1]]]) / (w * w)
    return float(math.sqrt(abs(float(np.linalg.det(j)))))

def project_meta(meta: dict, homography: np.ndarray, out_hw: Sequence[int]) -> dict:
    Hm = np.asarray(homography, dtype=np.float64).reshape(3, 3)
    Hm = Hm / Hm[2, 2]
    h, w = (int(out_hw[0]), int(out_hw[1]))
    Hc, Wc = (int(meta['H']), int(meta['W']))
    ccx, ccy, _ = image_geometry(Hc, Wc)
    s0 = local_scale(Hm, ccx, ccy)

    def scale_walk(obj: Any, s: float) -> Any:
        if isinstance(obj, dict):
            if _is_point(obj.get('center_px')):
                s = local_scale(Hm, float(obj['center_px'][0]), float(obj['center_px'][1]))
            out: dict[str, Any] = {}
            for k, v in obj.items():
                if k in ('params', 'conventions'):
                    out[k] = copy.deepcopy(v)
                elif k.endswith('_px') and isinstance(v, (int, float)) and (not isinstance(v, bool)):
                    out[k] = float(v) * s
                else:
                    out[k] = scale_walk(v, s)
            return out
        if isinstance(obj, list):
            return [scale_walk(v, s) for v in obj]
        return obj
    m1 = scale_walk(meta, s0)
    m1['H'], m1['W'] = (h, w)
    out = warp_meta(m1, homography_mapping(Hm))
    cx, cy, rho = image_geometry(h, w)
    out.update(cx=cx, cy=cy, rho_max=rho, chart_frame={'H': Hc, 'W': Wc, 'homography': Hm.tolist(), 'scale_px_per_chart_px': s0}, warp_note='geometry imaged chart -> image by chart_frame.homography; scalar sizes (*_px) scaled by the local magnification')
    return _to_jsonable(out)
