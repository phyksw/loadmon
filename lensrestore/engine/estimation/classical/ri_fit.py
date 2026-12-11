from __future__ import annotations
from dataclasses import dataclass, field
from typing import Mapping, Optional, Sequence
import numpy as np
import torch
from lensrestore.engine.core.lens_state import LensState
from lensrestore.engine.estimation.common import chart_to_sensor_points, sensor_to_lens_points
from lensrestore.engine.physics import to_params
__all__ = ['RIFit', 'fit_ri_curve', 'measure_patches', 'fit_ri_from_chart', 'fit_ri_from_flat']

@dataclass
class RIFit:
    ri_coef: np.ndarray
    level: float
    rms_rel: float
    r: np.ndarray = field(default_factory=lambda: np.zeros(0))
    values: np.ndarray = field(default_factory=lambda: np.zeros(0))
    n: int = 0
    ok: bool = True

    def ri(self, r: np.ndarray) -> np.ndarray:
        r2 = np.asarray(r, dtype=np.float64) ** 2
        a1, a2, a3 = self.ri_coef
        return 1.0 + a1 * r2 + a2 * r2 ** 2 + a3 * r2 ** 3

    def summary(self) -> dict:
        return {'ri_coef': self.ri_coef.tolist(), 'level': self.level, 'rms_rel': self.rms_rel, 'n': self.n, 'ri_at_1': float(self.ri(np.array([1.0]))[0]), 'r_max_measured': float(self.r.max()) if self.r.size else float('nan'), 'ok': self.ok}

def fit_ri_curve(r: np.ndarray, values: np.ndarray, *, weights: Optional[np.ndarray]=None, ridge: Sequence[float]=(0.0, 0.0001, 0.001), robust_iter: int=3) -> RIFit:
    r = np.asarray(r, dtype=np.float64).reshape(-1)
    v = np.asarray(values, dtype=np.float64).reshape(-1)
    ok = np.isfinite(r) & np.isfinite(v) & (v > 0)
    r, v = (r[ok], v[ok])
    w = np.ones_like(v) if weights is None else np.asarray(weights, dtype=np.float64).reshape(-1)[ok]
    if v.size < 4:
        return RIFit(np.zeros(3), float(np.nanmean(v)) if v.size else float('nan'), float('nan'), r, v, int(v.size), ok=False)
    r2 = r * r
    A = np.stack([np.ones_like(r2), r2, r2 ** 2, r2 ** 3], 1)
    lam = np.diag([0.0, *ridge])
    rw = np.ones_like(v)
    beta = np.zeros(4)
    for _ in range(max(1, robust_iter)):
        ww = w * rw
        Aw = A * ww[:, None]
        scale = float(ww.sum())
        beta = np.linalg.solve(A.T @ Aw + lam * scale, Aw.T @ v)
        res = v - A @ beta
        mad = 1.4826 * float(np.median(np.abs(res - np.median(res)))) + 1e-12
        rw = 1.0 / np.maximum(1.0, np.abs(res) / (2.5 * mad))
    E = float(beta[0])
    coef = beta[1:] / E if abs(E) > 1e-12 else np.zeros(3)
    rel = (v - A @ beta) / max(E, 1e-12)
    return RIFit(np.asarray(coef, dtype=np.float64), E, float(np.sqrt(np.mean(rel ** 2))), r, v, int(v.size))

def _trimmed_mean(x: np.ndarray, frac: float=0.2) -> float:
    x = np.sort(np.asarray(x, dtype=np.float64).reshape(-1))
    n = x.size
    k = int(n * frac)
    return float(x[k:n - k].mean()) if n - 2 * k > 0 else float(x.mean())

def measure_patches(img: np.ndarray, centers_xy: np.ndarray, half_wh: np.ndarray, *, trim: float=0.2) -> tuple[np.ndarray, np.ndarray]:
    a = np.asarray(img, dtype=np.float64)
    if a.ndim == 2:
        a = a[None]
    L, H, W = a.shape
    cen = np.asarray(centers_xy, dtype=np.float64)
    hw = np.broadcast_to(np.asarray(half_wh, dtype=np.float64), cen.shape)
    out = np.full((len(cen), L), np.nan)
    npx = np.zeros(len(cen), dtype=int)
    for i, (c, h) in enumerate(zip(cen, hw)):
        x0, x1 = (int(np.ceil(c[0] - h[0])), int(np.floor(c[0] + h[0])) + 1)
        y0, y1 = (int(np.ceil(c[1] - h[1])), int(np.floor(c[1] + h[1])) + 1)
        if x0 < 0 or y0 < 0 or x1 > W or (y1 > H) or (x1 - x0 < 2) or (y1 - y0 < 2):
            continue
        for l in range(L):
            out[i, l] = _trimmed_mean(a[l, y0:y1, x0:x1], trim)
        npx[i] = (x1 - x0) * (y1 - y0)
    return (out, npx)

def _lens_radius(sensor_xy: np.ndarray, params: Mapping, state: LensState) -> np.ndarray:
    p = to_params(state, dtype=torch.float64)
    for k, v in (params or {}).items():
        if k in p:
            p[k] = torch.as_tensor(np.asarray(v, dtype=np.float64), dtype=torch.float64)
    with torch.no_grad():
        pr = sensor_to_lens_points(torch.as_tensor(np.asarray(sensor_xy, dtype=np.float64)), p, state).numpy()
    return np.hypot(pr[:, 0] - float(p['cx']), pr[:, 1] - float(p['cy'])) / float(state.sensor.rho_max_px)

def fit_ri_from_chart(img: np.ndarray, chart_meta: Mapping, state: LensState, template_K: np.ndarray, *, params: Optional[Mapping]=None, shrink: float=0.7, types: Sequence[str]=('bg_patch', 'flat_patch')) -> RIFit:
    tg = [t for t in chart_meta['targets'] if t['type'] in types]
    if not tg:
        return RIFit(np.zeros(3), float('nan'), float('nan'), ok=False)
    ideal = np.asarray([t['center_px'] for t in tg], dtype=np.float64)
    half = np.asarray([[(t['roi'][2] - t['roi'][0]) * 0.5 * shrink, (t['roi'][3] - t['roi'][1]) * 0.5 * shrink] for t in tg], dtype=np.float64)
    p = to_params(state, dtype=torch.float64)
    for k, v in (params or {}).items():
        if k in p:
            p[k] = torch.as_tensor(np.asarray(v, dtype=np.float64), dtype=torch.float64)
    with torch.no_grad():
        sen = chart_to_sensor_points(ideal, p, state, template_K, wl=state.n_wavelengths // 2).numpy()
    lv, npx = measure_patches(img, sen, half)
    val = np.full(len(lv), np.nan)
    seen = np.isfinite(lv).any(axis=1)
    val[seen] = np.nanmean(lv[seen], axis=1)
    r = _lens_radius(sen, params or {}, state)
    return fit_ri_curve(r, val, weights=np.sqrt(np.maximum(npx, 1)))

def fit_ri_from_flat(img: np.ndarray, state: LensState, *, params: Optional[Mapping]=None, grid: tuple[int, int]=(15, 20), box_frac: float=0.6) -> RIFit:
    a = np.asarray(img, dtype=np.float64)
    if a.ndim == 2:
        a = a[None]
    _, H, W = a.shape
    gy, gx = grid
    ys = np.linspace(0, H - 1, gy)
    xs = np.linspace(0, W - 1, gx)
    hy, hx = (0.5 * box_frac * H / gy, 0.5 * box_frac * W / gx)
    cen = np.asarray([[x, y] for y in ys for x in xs])
    cen[:, 0] = np.clip(cen[:, 0], hx, W - 1 - hx)
    cen[:, 1] = np.clip(cen[:, 1], hy, H - 1 - hy)
    lv, npx = measure_patches(a, cen, np.array([hx, hy]))
    r = _lens_radius(cen, params or {}, state)
    return fit_ri_curve(r, np.nanmean(lv, axis=1), weights=np.sqrt(np.maximum(npx, 1)))
