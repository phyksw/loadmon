from __future__ import annotations
from lensrestore.engine.optrender import aim as _aim
from lensrestore.engine.optrender import epframe as _ep
import math
from dataclasses import dataclass
from typing import Optional, Sequence
import numpy as np
import torch
from lensrestore.engine.optrender.lens import Tracer

def edge_coverage(t: torch.Tensor, nx: torch.Tensor, ny: torch.Tensor, h: float) -> torch.Tensor:
    a = h * nx.abs()
    b = h * ny.abs()
    big = torch.clamp(torch.maximum(a, b), min=1e-12 * h)
    small = torch.clamp(torch.minimum(a, b), min=1e-12 * h)
    s = 0.5 * (big + small)
    q_lo = (t + s) ** 2 / (2.0 * big * small)
    lin = (t + s - 0.5 * small) / big
    q_hi = 1.0 - (s - t) ** 2 / (2.0 * big * small)
    out = torch.where(t <= -s, torch.zeros_like(t), torch.where(t <= -s + small, q_lo, torch.where(t <= s - small, lin, torch.where(t < s, q_hi, torch.ones_like(t)))))
    return torch.clamp(out, 0.0, 1.0)

def pupil_grid(n_p: int) -> tuple[np.ndarray, np.ndarray, float]:
    dP = 2.0 / n_p
    g = -1.0 + (np.arange(n_p) + 0.5) * dP
    X, Y = np.meshgrid(g, g)
    keep = np.hypot(X, Y) <= 1.0 + 0.75 * dP
    return (X[keep], Y[keep], dP)

@dataclass
class ChiefTable:
    theta: np.ndarray
    h: np.ndarray
    M: np.ndarray
    N: np.ndarray
    opl: np.ndarray
    valid: np.ndarray

def chief_table(tr: Tracer, theta: np.ndarray, z_ref: float) -> ChiefTable:
    th = np.asarray(theta, dtype=np.float64)
    L = len(tr.wavelengths_um)
    h, M, N, opl, val = (np.zeros((L, th.size)) for _ in range(5))
    for w in range(L):
        r = tr.chief_rays(th, w, z_end=z_ref)
        h[w] = r.y.cpu().numpy()
        M[w] = r.M.cpu().numpy()
        N[w] = r.N.cpu().numpy()
        opl[w] = r.opl.cpu().numpy()
        val[w] = r.valid.cpu().numpy()
    return ChiefTable(th, h, M, N, opl, val.astype(bool))

def corner_angle(tr: Tracer, height_mm: float, wl_idx: int, z_ref: float, hi_deg: float=60.0) -> float:
    th = np.linspace(0.0, math.radians(hi_deg), 721)
    r = tr.chief_rays(th, wl_idx, z_end=z_ref)
    y = r.y.cpu().numpy()
    ok = r.valid.cpu().numpy() & np.isfinite(y)
    k = np.flatnonzero(~ok | (y > height_mm))
    if k.size == 0:
        raise ValueError(f'chief ray never reaches {height_mm} mm')
    k = int(k[0])
    lo, hi = (th[max(k - 1, 0)], th[k])
    for _ in range(6):
        g = np.linspace(lo, hi, 33)
        rr = tr.chief_rays(g, wl_idx, z_end=z_ref)
        yy = rr.y.cpu().numpy()
        bad = ~rr.valid.cpu().numpy() | ~np.isfinite(yy) | (yy > height_mm)
        j = int(np.flatnonzero(bad)[0]) if bad.any() else g.size - 1
        lo, hi = (g[max(j - 1, 0)], g[j])
    return 0.5 * (lo + hi)

def chief_fail_angle(tr: Tracer, wl_idx: int, z_ref: float, hi_deg: float=60.0) -> float:
    th = np.linspace(0.0, math.radians(hi_deg), 721)
    v = tr.chief_rays(th, wl_idx, z_end=z_ref).valid.cpu().numpy()
    if v.all():
        return float(th[-1])
    k = int(np.flatnonzero(~v)[0])
    lo, hi = (th[max(k - 1, 0)], th[k])
    for _ in range(6):
        g = np.linspace(lo, hi, 33)
        vv = tr.chief_rays(g, wl_idx, z_end=z_ref).valid.cpu().numpy()
        j = int(np.flatnonzero(~vv)[0]) if (~vv).any() else g.size - 1
        lo, hi = (g[max(j - 1, 0)], g[j])
    return float(lo)

def trace_bundles(tr: Tracer, theta: Sequence[float], wl_idx: Sequence[int], z_ref: float, z_xp: float, n_p: int=96, eps: float=0.002, chunk_rays: int=600000, geometric: bool=False) -> dict:
    Px, Py, dP = pupil_grid(n_p)
    J = Px.size
    th = np.asarray(theta, dtype=np.float64).reshape(-1)
    wi = np.asarray(wl_idx, dtype=np.int64).reshape(-1)
    B = th.size
    assert wi.size == B
    keys = ['W', 'amp', 'f', 'sx', 'sy', 'sz', 'jac'] + (['dx', 'dy', 'Lr', 'Mr', 'Nr'] if geometric else [])
    out = {k: np.zeros((B, J), dtype=np.float32) for k in keys}
    out['ok'] = np.zeros((B, J), dtype=bool)
    for k in ('h', 'Mc', 'Nc', 'R', 'T', 'Oz', 'Ox', 'Oy', 'opl_c'):
        out[k] = np.zeros(B)
    per = max(1, chunk_rays // (5 * J))
    dev, dt = (tr.device, tr.dtype)
    Pxt = torch.as_tensor(Px, dtype=dt, device=dev)
    Pyt = torch.as_tensor(Py, dtype=dt, device=dev)
    offs = [(0.0, 0.0), (eps, 0.0), (-eps, 0.0), (0.0, eps), (0.0, -eps)]
    for b0 in range(0, B, per):
        b1 = min(B, b0 + per)
        nb = b1 - b0
        tb = torch.as_tensor(th[b0:b1], dtype=dt, device=dev)
        wb = torch.as_tensor(wi[b0:b1], dtype=torch.long, device=dev)
        zero = torch.zeros(nb, dtype=dt, device=dev)
        ch = _ep.chief(tr, tb, wb, z_end=z_ref) if getattr(tr, 'ep', None) is not None else tr.trace(zero, zero, zero, torch.sin(tb), torch.cos(tb), wb, z_end=z_ref, apertures=False)
        Pcy = ch.y
        Mc, Nc = (ch.M, ch.N)
        R = (z_ref - z_xp) / Nc
        opl_c = ch.opl - R
        X = torch.stack([(Pxt + ox).expand(nb, J) for ox, oy in offs], 0)
        Y = torch.stack([(Pyt + oy).expand(nb, J) for ox, oy in offs], 0)
        lt = torch.zeros_like(X)
        mt = torch.sin(tb)[None, :, None].expand_as(X)
        nt = torch.cos(tb)[None, :, None].expand_as(X)
        wt = wb[None, :, None].expand(5, nb, J)
        ew_ep = None
        if getattr(tr, 'ep', None) is not None:
            res, ew_ep = _ep.bundle_rays(tr, X, Y, tb, wb, z_ref)
        else:
            res = tr.trace((X * tr.r_stop).reshape(-1), (Y * tr.r_stop).reshape(-1), lt.reshape(-1), mt.reshape(-1), nt.reshape(-1), wt.reshape(-1), z_end=z_ref, apertures=False, record=True, cells=5)
        shp = (5, nb, J)
        x = res.x.reshape(shp)
        y = res.y.reshape(shp)
        Lr, Mr, Nr = (res.L.reshape(shp), res.M.reshape(shp), res.N.reshape(shp))
        opl = res.opl.reshape(shp)
        valid = res.valid.reshape(shp)
        marg = res.margins.reshape((-1,) + shp)
        dxs = x
        dys = y - Pcy[None, :, None]
        b = Lr * dxs + Mr * dys
        cc = dxs * dxs + dys * dys - (R * R)[None, :, None]
        disc = torch.clamp(b * b - cc, min=0.0)
        tau = -b - torch.sqrt(disc)
        Qx = x + tau * Lr
        Qy = y + tau * Mr
        Qz = z_ref + tau * Nr
        vx, vy, vz = (-Qx, Pcy[None, :, None] - Qy, z_ref - Qz)
        vn = torch.sqrt(vx * vx + vy * vy + vz * vz)
        sx, sy, sz = (vx / vn, vy / vn, vz / vn)
        W = opl + tau - opl_c[None, :, None]
        dsx_dx = (sx[1] - sx[2]) / (2 * eps)
        dsx_dy = (sx[3] - sx[4]) / (2 * eps)
        dsy_dx = (sy[1] - sy[2]) / (2 * eps)
        dsy_dy = (sy[3] - sy[4]) / (2 * eps)
        jac = (dsx_dx * dsy_dy - dsx_dy * dsy_dx).abs()
        g0 = marg[:, 0]
        gx = (marg[:, 1] - marg[:, 2]) / (2 * eps)
        gy = (marg[:, 3] - marg[:, 4]) / (2 * eps)
        gx = torch.nan_to_num(gx, nan=0.0, posinf=0.0, neginf=0.0)
        gy = torch.nan_to_num(gy, nan=0.0, posinf=0.0, neginf=0.0)
        gn = torch.sqrt(gx * gx + gy * gy)
        g0f = torch.nan_to_num(g0, nan=-1.0)
        dist = torch.where(gn > 1e-12, g0f / torch.clamp(gn, min=1e-12), torch.where(g0f > 0, torch.full_like(g0f, 1000000000.0), torch.full_like(g0f, -1000000000.0)))
        q = torch.argmin(dist, dim=0)
        dmin = torch.gather(dist, 0, q[None]).squeeze(0)
        nxq = torch.gather(gx, 0, q[None]).squeeze(0) / torch.clamp(torch.gather(gn, 0, q[None]).squeeze(0), min=1e-12)
        nyq = torch.gather(gy, 0, q[None]).squeeze(0) / torch.clamp(torch.gather(gn, 0, q[None]).squeeze(0), min=1e-12)
        f = edge_coverage(dmin, nxq, nyq, dP)
        ok = valid[0] & torch.isfinite(W[0]) & torch.isfinite(jac)
        f = torch.where(ok, f, torch.zeros_like(f))
        amp = f * torch.sqrt(torch.where(ok, jac / torch.clamp(sz[0], min=1e-09), torch.zeros_like(jac)))
        dA = dP * dP
        Oz = (f * jac).nan_to_num().sum(1) * dA
        Ox = (f * jac * sx[0] / sz[0]).nan_to_num().sum(1) * dA
        Oy = (f * jac * sy[0] / sz[0]).nan_to_num().sum(1) * dA
        ew = ew_ep if ew_ep is not None else _aim.cell_energy(tr, res.start, shp, eps)
        if ew is not None:
            ew = torch.where(ok, ew, torch.zeros_like(ew))
            amp = amp * torch.sqrt(ew)
            f = f * ew
        T = f.sum(1) * dA / math.pi
        sl = slice(b0, b1)
        out['W'][sl] = torch.where(ok, W[0], torch.zeros_like(W[0])).cpu().numpy()
        out['amp'][sl] = amp.cpu().numpy()
        out['f'][sl] = f.cpu().numpy()
        out['sx'][sl] = torch.nan_to_num(sx[0]).cpu().numpy()
        out['sy'][sl] = torch.nan_to_num(sy[0]).cpu().numpy()
        out['sz'][sl] = torch.nan_to_num(sz[0], nan=1.0).cpu().numpy()
        out['jac'][sl] = torch.nan_to_num(jac).cpu().numpy()
        out['ok'][sl] = ok.cpu().numpy()
        if geometric:
            out['dx'][sl] = torch.nan_to_num(dxs[0]).cpu().numpy()
            out['dy'][sl] = torch.nan_to_num(dys[0]).cpu().numpy()
            out['Lr'][sl] = torch.nan_to_num(Lr[0]).cpu().numpy()
            out['Mr'][sl] = torch.nan_to_num(Mr[0]).cpu().numpy()
            out['Nr'][sl] = torch.nan_to_num(Nr[0], nan=1.0).cpu().numpy()
        out['h'][sl] = Pcy.cpu().numpy()
        out['Mc'][sl] = Mc.cpu().numpy()
        out['Nc'][sl] = Nc.cpu().numpy()
        out['R'][sl] = R.cpu().numpy()
        out['opl_c'][sl] = opl_c.cpu().numpy()
        out['T'][sl] = T.cpu().numpy()
        out['Oz'][sl] = Oz.cpu().numpy()
        out['Ox'][sl] = Ox.cpu().numpy()
        out['Oy'][sl] = Oy.cpu().numpy()
        del res, marg, x, y, Lr, Mr, Nr, opl, valid
    out['Px'], out['Py'], out['dP'] = (Px, Py, dP)
    return out

def rms_wavefront_metric(tr: Tracer, theta: Sequence[float], wl_idx: Sequence[int], weights: Sequence[float], z_planes: Sequence[float], z_xp: float, n_p: int=32) -> np.ndarray:
    if getattr(tr, 'ep', None) is not None:
        return _ep.rms_wavefront_metric(tr, theta, wl_idx, weights, z_planes, z_xp, n_p)
    Px, Py, dP = pupil_grid(n_p)
    J = Px.size
    th = np.asarray(theta, dtype=np.float64)
    wi = np.asarray(wl_idx, dtype=np.int64)
    wts = np.asarray(weights, dtype=np.float64)
    dev, dt = (tr.device, tr.dtype)
    B = th.size
    Pxt = torch.as_tensor(Px, dtype=dt, device=dev).expand(B, J)
    Pyt = torch.as_tensor(Py, dtype=dt, device=dev).expand(B, J)
    tb = torch.as_tensor(th, dtype=dt, device=dev)[:, None].expand(B, J)
    wb = torch.as_tensor(wi, dtype=torch.long, device=dev)[:, None].expand(B, J)
    z_last = tr.zv[tr.S - 1]
    res = tr.trace((Pxt * tr.r_stop).reshape(-1), (Pyt * tr.r_stop).reshape(-1), torch.zeros(B * J, dtype=dt, device=dev), torch.sin(tb).reshape(-1), torch.cos(tb).reshape(-1), wb.reshape(-1), z_end=z_last, apertures=True)
    x0, y0 = (res.x.reshape(B, J), res.y.reshape(B, J))
    L, M, N = (res.L.reshape(B, J), res.M.reshape(B, J), res.N.reshape(B, J))
    opl0 = res.opl.reshape(B, J)
    val = res.valid.reshape(B, J)
    zero = torch.zeros(B, dtype=dt, device=dev)
    ch = tr.trace(zero, zero, zero, torch.sin(torch.as_tensor(th, dtype=dt, device=dev)), torch.cos(torch.as_tensor(th, dtype=dt, device=dev)), torch.as_tensor(wi, device=dev), z_end=z_last, apertures=False)
    lam = torch.as_tensor([tr.wavelengths_um[int(w)] * 0.001 for w in wi], dtype=dt, device=dev)
    out = []
    for zp in z_planes:
        t = (zp - z_last) / N
        x, y, opl = (x0 + t * L, y0 + t * M, opl0 + t)
        tc = (zp - z_last) / ch.N
        pcx = ch.x + tc * ch.L
        pcy = ch.y + tc * ch.M
        opc = ch.opl + tc
        R = (zp - z_xp) / ch.N
        dxs = x - pcx[:, None]
        dys = y - pcy[:, None]
        b = L * dxs + M * dys
        cc = dxs * dxs + dys * dys - (R * R)[:, None]
        tau = -b - torch.sqrt(torch.clamp(b * b - cc, min=0.0))
        W = (opl + tau - (opc - R)[:, None]) / lam[:, None]
        Wv = torch.where(val, W, torch.zeros_like(W))
        wv = val.to(dt)
        A = torch.stack([wv, Pxt * wv, Pyt * wv], -1)
        AtA = A.transpose(1, 2) @ A
        Atb = A.transpose(1, 2) @ Wv[..., None]
        coef = torch.linalg.solve(AtA + 1e-12 * torch.eye(3, dtype=dt, device=dev), Atb)
        resid = (Wv - (A @ coef).squeeze(-1)) * wv
        ms = (resid ** 2).sum(1) / torch.clamp(wv.sum(1), min=1.0)
        out.append(float((torch.as_tensor(wts, dtype=dt, device=dev) * ms).sum()))
    return np.array(out)
