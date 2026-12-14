from __future__ import annotations
import math
from typing import Any, Optional, Sequence
import numpy as np
CLIP_LO_DEFAULT = 0.06
CLIP_HI_DEFAULT = 1.3

def _axis(state: Any) -> np.ndarray:
    return np.array([state.geometry.cx_px, state.geometry.cy_px], dtype=np.float64)

def _ri_rel(state: Any, c: int, p: np.ndarray) -> np.ndarray:
    return np.asarray(state.ri_at(c, p), dtype=np.float64) / float(state.ri_at(c, _axis(state)[None])[0])

def pupil_scales(state: Any, c: int, p: np.ndarray, *, clip_lo: float=CLIP_LO_DEFAULT, clip_hi: float=CLIP_HI_DEFAULT, ri: Optional[np.ndarray]=None) -> dict:
    if not clip_lo > 0.05:
        raise ValueError('clip_lo must be > 0.05 (lensrestore/engine/physics/psf.py rejects smaller pupil scales)')
    p = np.asarray(p, dtype=np.float64).reshape(-1, 2)
    u = state.geometry_inverse(c, p)
    tan_th = np.hypot(u[:, 0], u[:, 1])
    th = np.arctan(tan_th)
    u_ref = float(state.geometry.u_ref)
    w = tan_th / u_ref
    h = state.radial_h(c, w)
    h1 = state.radial_h(c, w, deriv=1)
    f = float(state.radial_h(c, np.array([0.0]), deriv=1)[0]) / u_ref
    small = w < 1e-09
    sag0 = np.where(small, 1.0, f * np.sin(th) / np.where(small, 1.0, h))
    tan0 = f * np.cos(th) ** 3 * u_ref / h1
    rel = _ri_rel(state, c, p) if ri is None else np.asarray(ri, dtype=np.float64).reshape(-1)
    tau = rel / (sag0 * tan0)
    raw = {'sag': sag0, 'tan': rel / sag0}
    r = np.hypot(*(p - _axis(state)).T) / float(state.rho_max_px)
    out = {'sag0': sag0, 'tan0': tan0, 'ri': rel, 'transmission': tau, 'theta_deg': np.degrees(th), 'r': r, 'clips': []}
    for k in ('sag', 'tan'):
        v = np.clip(raw[k], clip_lo, clip_hi)
        for i in np.where(v != raw[k])[0]:
            out['clips'].append({'i': int(i), 'r': float(r[i]), 'channel': int(c), 'axis': k, 'raw': float(raw[k][i]), 'to': float(v[i])})
        out[k] = v
    return out

def pupil_scales_numeric(state: Any, c: int, p: np.ndarray, eps: float=1e-05) -> dict:
    p = np.asarray(p, dtype=np.float64).reshape(-1, 2)
    u = state.geometry_inverse(c, p)

    def to_p(lm):
        n = np.sqrt(1.0 - (lm ** 2).sum(-1))
        return state.geometry_map(c, lm / n[..., None])
    lm = u / np.sqrt(1.0 + (u ** 2).sum(-1))[:, None]
    A = np.zeros((len(p), 2, 2))
    for j in range(2):
        d = np.zeros(2)
        d[j] = eps
        A[:, :, j] = (to_p(lm + d) - to_p(lm - d)) / (2 * eps)
    z = np.zeros((1, 2))
    A0 = np.stack([(to_p(z + np.eye(2)[j] * eps) - to_p(z - np.eye(2)[j] * eps))[0] / (2 * eps) for j in range(2)], 1)
    f = math.sqrt(abs(float(np.linalg.det(A0))))
    d = p - _axis(state)
    rho = np.hypot(d[:, 0], d[:, 1])
    ok = rho > 1e-09
    er = np.where(ok[:, None], d / np.where(ok, rho, 1.0)[:, None], np.array([[0.0, 1.0]]))
    ea = np.stack([-er[:, 1], er[:, 0]], -1)
    Ai = np.linalg.inv(A)
    return {'sag0': f * np.linalg.norm(np.einsum('nab,nb->na', Ai, ea), axis=1), 'tan0': f * np.linalg.norm(np.einsum('nab,nb->na', Ai, er), axis=1)}

def node_scales(state: Any, field_r: Sequence[float], *, clip_lo: float=CLIP_LO_DEFAULT, clip_hi: float=CLIP_HI_DEFAULT) -> tuple[np.ndarray, dict]:
    fr = np.asarray(field_r, dtype=np.float64).reshape(-1)
    ax = _axis(state)
    L = float(state.rho_max_px)
    W, H = (float(state.sensor.width_px), float(state.sensor.height_px))
    dg = np.array([[W, H], [-W, H], [-W, -H], [W, -H]]) / math.hypot(W, H)
    C = state.n_channels
    out = np.ones((len(fr), C, 2))
    info: dict = {'clips': [], 'transmission': [], 'transmission_max': 0.0, 'law': 'front-stop etendue', 'clip': [float(clip_lo), float(clip_hi)]}
    for c in range(C):
        ri = np.mean([_ri_rel(state, c, ax + fr[:, None] * L * d[None, :]) for d in dg], axis=0)
        res = pupil_scales(state, c, ax + fr[:, None] * L * dg[0][None, :], clip_lo=clip_lo, clip_hi=clip_hi, ri=ri)
        out[:, c, 0], out[:, c, 1] = (res['sag'], res['tan'])
        for k in res['clips']:
            info['clips'].append({kk: vv for kk, vv in k.items() if kk != 'i'} | {'node': int(k['i'])})
        info['transmission'].append([float(v) for v in res['transmission']])
        info['transmission_max'] = max(info['transmission_max'], float(np.max(res['transmission'])))
    info['n_clipped'] = len(info['clips'])
    info['transmission_above_1'] = bool(info['transmission_max'] > 1.05)
    return (out, info)
