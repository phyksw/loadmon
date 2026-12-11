from __future__ import annotations
from typing import Any, Sequence
import numpy as np
__all__ = ['ri_view', 'ri_points']

def _s_table(state: Any, c: int, rho_hi: float, n: int=20001) -> tuple[np.ndarray, np.ndarray]:
    rt = np.linspace(0.0, float(rho_hi) + 1e-06, int(n))
    s, _flag = state._s_rho(c, rt)
    return (rt, s)

def ri_points(state: Any, c: int, x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, float]:
    x = np.asarray(x, dtype=np.float64)
    y = np.asarray(y, dtype=np.float64)
    cx, cy = (float(v) for v in state.ri.center_px)
    L = float(state.rho_max_px)
    dx, dy = (x - cx, y - cy)
    rho = np.sqrt(dx * dx + dy * dy) / L
    rt, s = _s_table(state, c, float(np.max(rho)))
    a, b = state.ri.lin_ab[c]
    ri = np.interp(rho, rt, s) * (1.0 + a * dx / L + b * dy / L) / state.ri.norm[c]
    return (ri, float(np.mean(rho > state.ri.rho_obs_max + 1e-12)))

def ri_view(state: Any, c: int, box: Sequence[int], b: int, shape_hw: Sequence[int]) -> tuple[np.ndarray, float]:
    H, W = (int(shape_hw[0]), int(shape_hw[1]))
    b = int(b)
    x0, y0 = (int(box[0]), int(box[1]))
    xs = x0 + np.arange(W * b, dtype=np.float64)
    ys = y0 + np.arange(H * b, dtype=np.float64)
    if b == 1:
        ri, fr = ri_points(state, c, xs[None, :], ys[:, None])
        return (ri, fr)
    out = np.zeros((H, W))
    frs = []
    step = max(1, int(4000000 // max(W * b * b, 1)))
    for i0 in range(0, H, step):
        i1 = min(H, i0 + step)
        r, fr = ri_points(state, c, xs[None, :], ys[i0 * b:i1 * b][:, None])
        out[i0:i1] = r.reshape(i1 - i0, b, W, b).mean((1, 3))
        frs.append(fr * (i1 - i0))
    return (out, float(np.sum(frs) / H))
