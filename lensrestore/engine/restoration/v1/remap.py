from __future__ import annotations
import math
from typing import Any, Optional, Sequence
import numpy as np
__all__ = ['view_pixel_coords', 'remap_positions', 'remap_jacobian', 'native_to_index', 'spline_coefficients', 'resample', 'interp_response', 'mean_interp_response', 'frac_offsets', 'bspline3']

def view_pixel_coords(box: Sequence[int], b: int, shape_hw: Sequence[int]) -> tuple[np.ndarray, np.ndarray]:
    x0, y0 = (int(box[0]), int(box[1]))
    H, W = (int(shape_hw[0]), int(shape_hw[1]))
    b = int(b)
    return (x0 + b * np.arange(W) + 0.5 * (b - 1), y0 + b * np.arange(H) + 0.5 * (b - 1))

def native_to_index(px: np.ndarray, py: np.ndarray, box: Sequence[int], b: int) -> tuple[np.ndarray, np.ndarray]:
    b = int(b)
    return ((px - box[0] - 0.5 * (b - 1)) / b, (py - box[1] - 0.5 * (b - 1)) / b)

def _cr_matrix(xf: np.ndarray, xc0: float, g: float, n: int) -> np.ndarray:
    t = (np.asarray(xf, dtype=np.float64) - xc0) / g
    i = np.floor(t).astype(np.int64)
    f = t - i
    w = np.stack([-0.5 * f + f * f - 0.5 * f ** 3, 1 - 2.5 * f * f + 1.5 * f ** 3, 0.5 * f + 2 * f * f - 1.5 * f ** 3, -0.5 * f * f + 0.5 * f ** 3], -1)
    A = np.zeros((len(xf), n))
    rows = np.arange(len(xf))
    for k in range(4):
        idx = i - 1 + k
        if np.any(idx < 0) or np.any(idx >= n):
            raise ValueError('Catmull-Rom grid too small for the requested points')
        np.add.at(A, (rows, idx), w[:, k])
    return A

def remap_positions(ls: Any, lt: Any, c: int, xs: np.ndarray, ys: np.ndarray, *, dz_um: float=0.0, grid_px: float=2.0, return_stats: bool=False):
    xs = np.asarray(xs, dtype=np.float64).reshape(-1)
    ys = np.asarray(ys, dtype=np.float64).reshape(-1)
    g = float(grid_px)
    xc = np.arange(xs.min() - 2 * g, xs.max() + 3 * g, g)
    yc = np.arange(ys.min() - 2 * g, ys.max() + 3 * g, g)
    XC, YC = np.meshgrid(xc, yc)
    q = np.stack([XC, YC], -1)
    u, res = lt.geometry_inverse(c, q, dz_um=dz_um, return_residual=True)
    p = ls.geometry_map(c, u, dz_um=dz_um)
    d = p - q
    Ax = _cr_matrix(xs, xc[0], g, len(xc))
    Ay = _cr_matrix(ys, yc[0], g, len(yc))
    px = Ay @ d[..., 0] @ Ax.T + xs[None, :]
    py = Ay @ d[..., 1] @ Ax.T + ys[:, None]
    if return_stats:
        return (px, py, {'grid_px': g, 'n_exact': int(q.shape[0] * q.shape[1]), 'inverse_residual_px': float(res)})
    return (px, py)

def remap_jacobian(ls: Any, lt: Any, c: int, q: np.ndarray, *, dz_um: float=0.0) -> tuple[np.ndarray, np.ndarray]:
    q = np.asarray(q, dtype=np.float64).reshape(-1, 2)
    u = lt.geometry_inverse(c, q, dz_um=dz_um)
    p = ls.geometry_map(c, u, dz_um=dz_um)
    Js = ls.geometry_jacobian(c, u, dz_um=dz_um)
    Jt = lt.geometry_jacobian(c, u, dz_um=dz_um)
    return (p, Js @ np.linalg.inv(Jt))

def spline_coefficients(img2d: np.ndarray) -> np.ndarray:
    from scipy import ndimage
    return ndimage.spline_filter(np.asarray(img2d, dtype=np.float64), order=3, mode='mirror')

def resample(coef: np.ndarray, col: np.ndarray, row: np.ndarray) -> np.ndarray:
    from scipy import ndimage
    shp = np.shape(col)
    out = ndimage.map_coordinates(coef, [np.asarray(row, np.float64).reshape(-1), np.asarray(col, np.float64).reshape(-1)], order=3, mode='mirror', prefilter=False)
    return out.reshape(shp)

def bspline3(t: np.ndarray) -> np.ndarray:
    a = np.abs(np.asarray(t, dtype=np.float64))
    return np.where(a < 1.0, (4.0 - 6.0 * a * a + 3.0 * a ** 3) / 6.0, np.where(a < 2.0, (2.0 - a) ** 3 / 6.0, 0.0))

def interp_response(delta: np.ndarray, f: np.ndarray) -> np.ndarray:
    delta = np.asarray(delta, dtype=np.float64)
    f = np.asarray(f, dtype=np.float64)
    num = np.zeros(np.broadcast(delta, f).shape, dtype=np.complex128)
    for m in (-2, -1, 0, 1):
        t = delta + m
        num = num + bspline3(t) * np.exp(-2j * math.pi * f * t)
    return num / ((2.0 + np.cos(2.0 * math.pi * f)) / 3.0)

def frac_offsets(col: np.ndarray, row: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return (np.mod(col, 1.0), np.mod(row, 1.0))

def mean_interp_response(deltas: np.ndarray, f: np.ndarray, *, bins: int=32) -> np.ndarray:
    d = np.asarray(deltas, dtype=np.float64).reshape(-1)
    f = np.asarray(f, dtype=np.float64)
    if d.size == 0:
        return np.ones(f.shape, dtype=np.complex128)
    if float(np.ptp(d)) < 1e-06:
        return interp_response(float(d.mean()), f)
    idx = np.clip((d * bins).astype(np.int64), 0, bins - 1)
    cnt = np.bincount(idx, minlength=bins)
    tot = np.bincount(idx, weights=d, minlength=bins)
    out = np.zeros(f.shape, dtype=np.complex128)
    for k in np.flatnonzero(cnt):
        out = out + cnt[k] / d.size * interp_response(tot[k] / cnt[k], f)
    return out
