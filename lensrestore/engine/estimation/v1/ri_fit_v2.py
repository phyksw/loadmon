from __future__ import annotations
import math
from dataclasses import dataclass
from typing import Optional, Sequence
import numpy as np
from lensrestore.engine.core.lens_state_v2 import RI_KNOTS_V2, RI_N_BASIS, RI_RHO_MAX, RIV2, _spline_penalty, bspline_design

@dataclass
class RIConfig:
    block_px: int = 8
    preview_block: int = 4
    preview_weight: float = 0.05
    smooth: float = 1e-06
    rounds: int = 6
    rho_max_px: float = 2500.0

def _block_mean(img: np.ndarray, k: int) -> np.ndarray:
    C, H, W = img.shape
    H2, W2 = (H // k, W // k)
    if H2 == 0 or W2 == 0:
        return np.zeros((C, 0, 0))
    return img[:, :H2 * k, :W2 * k].reshape(C, H2, k, W2, k).mean((2, 4))

def flat_samples(views: Sequence, cfg: Optional[RIConfig]=None) -> dict:
    cfg = cfg or RIConfig()
    X, Y, V, Wt, S = ([], [], [], [], [])
    for v in views:
        img = v.flat if getattr(v, 'flat', None) is not None else v.img
        b = int(v.b)
        k = cfg.block_px if v.kind == 'window' else cfg.preview_block
        bm = _block_mean(np.asarray(img, dtype=np.float64), k)
        if bm.size == 0:
            continue
        C, h, w = bm.shape
        xs = v.x0 - 0.5 + b * k * (np.arange(w) + 0.5)
        ys = v.y0 - 0.5 + b * k * (np.arange(h) + 0.5)
        XX, YY = np.meshgrid(xs, ys)
        area = float((b * k) ** 2)
        wt = area * (cfg.preview_weight if v.kind == 'preview' else 1.0) / cfg.block_px ** 2
        X.append(XX.ravel())
        Y.append(YY.ravel())
        V.append(bm.reshape(C, -1))
        Wt.append(np.full(XX.size, wt))
        S.append(np.full(XX.size, 0 if v.kind == 'window' else 1, dtype=np.int8))
    if not X:
        raise ValueError('no flat-field samples')
    return {'x': np.concatenate(X), 'y': np.concatenate(Y), 'v': np.concatenate(V, 1), 'w': np.concatenate(Wt), 'src': np.concatenate(S)}

def fit_ri(samples: dict, center_px: Sequence[float], *, cfg: Optional[RIConfig]=None, knots: np.ndarray=RI_KNOTS_V2) -> tuple[RIV2, dict]:
    cfg = cfg or RIConfig()
    L = float(cfg.rho_max_px)
    cx, cy = (float(center_px[0]), float(center_px[1]))
    dx = (samples['x'] - cx) / L
    dy = (samples['y'] - cy) / L
    rho = np.hypot(dx, dy)
    keep = rho <= knots[-1]
    dx, dy, rho = (dx[keep], dy[keep], rho[keep])
    V = samples['v'][:, keep]
    W = samples['w'][keep]
    src = samples['src'][keep]
    C = V.shape[0]
    B = bspline_design(rho, knots)
    nb = B.shape[1]
    D = _spline_penalty(knots)
    s_coef = np.zeros((C, nb))
    ab = np.zeros((C, 2))
    covs = np.zeros((C, nb + 2, nb + 2))
    rep_ch = []
    sw = np.sqrt(W)
    for c in range(C):
        v = V[c]
        a_b = np.zeros(2)
        lam = float(cfg.smooth) * float((W[:, None] * B * B).sum(0).mean()) / max(float((D * D).sum(1).mean()), 1e-30)
        for _ in range(int(cfg.rounds)):
            lin = 1.0 + a_b[0] * dx + a_b[1] * dy
            A = B * lin[:, None]
            M = np.vstack([A * sw[:, None], math.sqrt(lam) * D])
            rhs = np.concatenate([v * sw, np.zeros(D.shape[0])])
            sc, *_ = np.linalg.lstsq(M, rhs, rcond=None)
            s_val = B @ sc
            Mab = np.stack([s_val * dx, s_val * dy], -1)
            a_b, *_ = np.linalg.lstsq(Mab * sw[:, None], (v - s_val) * sw, rcond=None)
        lin = 1.0 + a_b[0] * dx + a_b[1] * dy
        s_val = B @ sc
        Jf = np.concatenate([B * lin[:, None], (s_val * dx)[:, None], (s_val * dy)[:, None]], 1)
        Pen = np.concatenate([math.sqrt(lam) * D, np.zeros((D.shape[0], 2))], 1)
        r0 = v - s_val * lin
        M = np.vstack([Jf * sw[:, None], Pen])
        rhs = np.concatenate([r0 * sw, -Pen[:, :nb] @ sc])
        step, *_ = np.linalg.lstsq(M, rhs, rcond=None)
        sc = sc + step[:nb]
        a_b = a_b + step[nb:]
        lin = 1.0 + a_b[0] * dx + a_b[1] * dy
        res = v - B @ sc * lin
        dof = max(len(v) - nb - 2, 1)
        s2 = float((W * res * res).sum() / dof)
        try:
            cov = np.linalg.inv(M.T @ M) * s2
        except np.linalg.LinAlgError:
            cov = np.full((nb + 2, nb + 2), np.nan)
        s_coef[c], ab[c], covs[c] = (sc, a_b, cov)
        rel = res / np.maximum(np.abs(v), 1e-12)
        wins = src == 0
        rep_ch.append({'rms_rel_pct': float(100 * np.sqrt(np.average(rel ** 2, weights=W))), 'window_max_rel_pct': float(100 * np.abs(rel[wins]).max()) if wins.any() else None, 'window_p95_rel_pct': float(100 * np.percentile(np.abs(rel[wins]), 95)) if wins.any() else None, 'preview_p95_rel_pct': float(100 * np.percentile(np.abs(rel[~wins]), 95)) if (~wins).any() else None, 'lin_ab': a_b.tolist()})
    rho_obs = float(min(rho.max() + 1e-09, RI_RHO_MAX))
    ri = RIV2(s_coef=s_coef, center_px=np.array([cx, cy]), knots_rho=knots, lin_ab=ab, rho_obs_max=rho_obs)
    rep = {'n_samples': int(len(rho)), 'n_window': int((src == 0).sum()), 'n_preview': int((src == 1).sum()), 'rho_obs_max': rho_obs, 'rho_window_max': float(rho[src == 0].max()) if (src == 0).any() else None, 'preview_weight': cfg.preview_weight, 'block_px': cfg.block_px, 'channels': rep_ch, 'center_px': [cx, cy]}
    return (ri, {'report': rep, 'cov': covs})

def ri_eval(ri: RIV2, c: int, x: np.ndarray, y: np.ndarray, rho_max_px: float=2500.0) -> np.ndarray:
    from lensrestore.engine.core.lens_state_v2 import bspline_eval
    dx = (np.asarray(x) - ri.center_px[0]) / rho_max_px
    dy = (np.asarray(y) - ri.center_px[1]) / rho_max_px
    rho = np.minimum(np.hypot(dx, dy), ri.knots_rho[-1])
    a, b = ri.lin_ab[c]
    return bspline_eval(rho, ri.knots_rho, ri.s_coef[c]) * (1.0 + a * dx + b * dy)
N_RI_PARAMS = RI_N_BASIS + 2
