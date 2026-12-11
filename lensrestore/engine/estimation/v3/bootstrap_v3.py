from __future__ import annotations
from lensrestore.engine.core.sensor_default import PITCH_UM as _PITCH_UM, SIZE_PX as _SIZE_PX
import copy
import math
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from scipy.optimize import least_squares
from lensrestore.engine.core.lens_state_v2 import default_sensor, sensor_centre
from lensrestore.engine.estimation.v1.geometry_fit import RadialGuess, _fit_radial, spec_cra_table
from lensrestore.engine.estimation.v1.inks import Ink, chart_to_u
SCALE_HYPOTHESES = tuple(np.round(np.arange(0.7, 1.2501, 0.05), 3))
RING_GROWTH = 1.4
RING_SHIFT_FRAC = 0.5
RING_HALVINGS = 4
RING_MIN_STEP = 0.02
RING_TAIL = 0.6
RING_TAIL_MIN = 8
RING_BIG = 0.75
RING_LIT = 0.05
NOMINAL_PX_CU = 0.0004

def deficit_image(view: Any) -> tuple[np.ndarray, float]:
    I = np.asarray(view.img, dtype=np.float64)
    F = np.asarray(view.flat, dtype=np.float64)
    ratio = I / np.maximum(F, 1e-12)
    P0 = float(np.percentile(ratio[min(1, ratio.shape[0] - 1)], 90))
    return ((P0 * F - I).mean(0), P0)

def mean_shift(D: np.ndarray, view: Any, pred: np.ndarray, radius: np.ndarray, iters: int=5) -> np.ndarray:
    xs, ys = view.centres()
    b = int(view.b)
    out = np.full((len(pred), 2), np.nan)
    for n in range(len(pred)):
        cxy = np.array(pred[n], dtype=np.float64)
        Rs = float(radius[n])
        okp = False
        for _ in range(int(iters)):
            j0 = int(max(0, math.floor((cxy[0] - Rs - view.x0) / b)))
            j1 = int(min(view.W, math.ceil((cxy[0] + Rs - view.x0) / b) + 1))
            i0 = int(max(0, math.floor((cxy[1] - Rs - view.y0) / b)))
            i1 = int(min(view.H, math.ceil((cxy[1] + Rs - view.y0) / b) + 1))
            if j1 - j0 < 2 or i1 - i0 < 2:
                okp = False
                break
            X, Y = np.meshgrid(xs[j0:j1], ys[i0:i1])
            d = np.clip(D[i0:i1, j0:j1], 0.0, None) * (np.hypot(X - cxy[0], Y - cxy[1]) <= Rs)
            s = d.sum()
            if s <= 0:
                okp = False
                break
            new = np.array([(d * X).sum() / s, (d * Y).sum() / s])
            okp = True
            if np.hypot(*new - cxy) < 0.01:
                cxy = new
                break
            cxy = new
        if okp:
            out[n] = cxy
    return out

def _candidates(inks: Sequence[Ink]) -> list:
    cand = [k for k in inks if k.radius / NOMINAL_PX_CU >= 2.0]
    return cand if len(cand) >= 6 else list(inks)

def _terms(w_lim: float) -> int:
    return 1 if w_lim <= 0.2 else 2 if w_lim <= 0.5 else 3 if w_lim <= 0.8 else 4

def bootstrap_reference(view: Any, inks: Sequence[Ink], framing: Mapping, *, spec: Optional[Mapping]=None, pitch_um: float = _PITCH_UM, sensor_wh: tuple = _SIZE_PX, margin_px: float=40.0, scales: Sequence[float]=SCALE_HYPOTHESES, log: Callable=lambda m: None) -> tuple[RadialGuess, dict]:
    T = float(framing['half_diag_tan'])
    W, H = sensor_wh
    rho_max = 0.5 * math.hypot(W, H)
    c0 = sensor_centre(default_sensor()).astype(np.float64)
    D, P0 = deficit_image(view)
    cand = _candidates(inks)
    u_c = np.array([chart_to_u(k.centroid, framing) for k in cand])
    w_c = np.hypot(u_c[:, 0], u_c[:, 1]) / T
    r_cu = np.array([k.radius for k in cand])
    order = np.argsort(w_c)
    rep: dict = {'P0': P0, 'n_candidates': len(cand), 'passes': [], 'scales': []}
    n1 = min(len(cand), 9)
    w1 = float(min(max(w_c[order[n1 - 1]] * 1.0001, 0.05), 0.4))
    sel = np.where(w_c <= w1)[0]
    if len(sel) < 4:
        sel = order[:min(len(cand), 6)]
        w1 = float(w_c[sel].max() * 1.0001)
    best, best_key = (None, None)
    for k in scales:
        g = RadialGuess(T=T, framing=dict(framing), c=c0.copy(), psi=0.0, a=np.array([k * rho_max, 0.0, 0.0, 0.0]), cra=spec_cra_table(spec or {}), pitch_um=pitch_um, rho_max=rho_max)
        obs = mean_shift(D, view, g.map_u(u_c[sel]), r_cu[sel] * g.a[0] + 0.6 * margin_px)
        good = sel[np.isfinite(obs[:, 0])]
        if len(good) < 4:
            rep['scales'].append({'scale': float(k), 'n': int(len(good))})
            continue
        g2, info = _fit_radial(g, u_c[good], obs[np.isfinite(obs[:, 0])], 1)
        n_in = int(len(good) - info['n_out'])
        res = np.hypot(*(g2.map_u(u_c[good]) - obs[np.isfinite(obs[:, 0])]).T)
        n_ok = int((res < 2.0).sum())
        rep['scales'].append({'scale': float(k), 'n': int(len(good)), 'n_ok': n_ok, 'rms_px': info['rms_px'], 'slope': float(g2.a[0] / rho_max)})
        key = (n_ok, n_in, -info['rms_px'])
        if best_key is None or key > best_key:
            best, best_key = (g2, key)
    if best is None:
        raise ValueError(f'bootstrap {getattr(view, 'set_id', '?')}: no slope hypothesis found the innermost inks')
    g = best
    rep['ring1'] = {'w_lim': w1, 'n': int(len(sel)), 'slope_over_rho_max': float(g.a[0] / rho_max), 'n_ok': int(best_key[0])}
    log(f'[bootstrap v3 {getattr(view, 'set_id', '')}] ring 1 (w <= {w1:.3f}): slope {g.a[0] / rho_max:.3f} x rho_max, {best_key[0]} of {len(sel)} inks consistent')
    w_all = float(w_c.max())
    obs = np.full((len(cand), 2), np.nan)
    w_fit = w1
    Fm = np.asarray(view.flat, dtype=np.float64).mean(0)
    F_ref = float(np.percentile(Fm, 99))
    xs_v, ys_v = view.centres()
    r_big = RING_BIG * float(np.percentile(r_cu, 90))
    wl, n_rings, step = (w1, 0, None)
    while wl < w_all or n_rings == 0:
        wt = min(wl * RING_GROWTH, w_all) if wl < w_all else w_all
        if step is not None:
            wt = min(wt, wl + RING_GROWTH * step)
        sel = np.where(w_c <= wt * 1.0000001)[0]
        pred = g.map_u(u_c[sel])
        rad = r_cu[sel] * g.a[0] + 0.6 * margin_px
        o = mean_shift(D, view, pred, rad)
        sel0, pred0, rad0, o0 = (sel, pred, rad, o)
        halved = 0
        while True:
            moved = np.hypot(o[:, 0] - pred[:, 0], o[:, 1] - pred[:, 1]) / rad
            lost = ~np.isfinite(moved)
            moved[lost] = np.inf
            new = (w_c[sel] > wl * 1.0000001) & (r_cu[sel] >= r_big)
            uncut = (pred[:, 0] - rad >= 0.0) & (pred[:, 0] + rad <= W - 1.0) & (pred[:, 1] - rad >= 0.0) & (pred[:, 1] + rad <= H - 1.0)
            jj = np.clip(np.searchsorted(xs_v, pred[:, 0]), 0, len(xs_v) - 1)
            ii = np.clip(np.searchsorted(ys_v, pred[:, 1]), 0, len(ys_v) - 1)
            dark = lost & (Fm[ii, jj] < RING_LIT * F_ref)
            found = new & uncut & ~lost
            tail = new & uncut & ~dark & (w_c[sel] > wl + RING_TAIL * (wt - wl))
            far = bool(found.sum() >= 4 and np.median(moved[found]) > RING_SHIFT_FRAC) or bool(tail.sum() >= RING_TAIL_MIN and np.median(moved[tail]) > RING_SHIFT_FRAC)
            if not far or halved >= RING_HALVINGS or wt - wl <= RING_MIN_STEP:
                break
            halved += 1
            wt = wl + 0.5 * (wt - wl)
            keep = w_c[sel0] <= wt * 1.0000001
            sel, pred, rad, o = (sel0[keep], pred0[keep], rad0[keep], o0[keep])
        obs[sel] = o
        good = sel[np.isfinite(o[:, 0])]
        if halved or step is not None:
            step = wt - wl
        wl, n_rings = (wt, n_rings + 1)
        if len(good) < 4:
            continue
        g, info = _fit_radial(g, u_c[good], obs[good], min(_terms(wt), max(1, (len(good) - 3) // 2)))
        w_fit = float(w_c[good].max())
        rep['passes'].append({'w_lim': float(wt), 'n': int(len(good)), **info, **({'step_halved': halved} if halved else {}), **({'still_far': True} if far else {})})
        log(f"[bootstrap v3 {getattr(view, 'set_id', '')}] w <= {wt:.3f}: {len(good)} inks, rms {info['rms_px']:.3f} px"
            + (f' (step halved {halved} times: the outer dots were far from the extrapolated map)' if halved else '')
            + (' (still far from the extrapolated map at the smallest step: the map near this ring is uncertain)' if far else ''))
    rep.update({'c': g.c.tolist(), 'psi_deg': math.degrees(g.psi), 'a': g.a.tolist(), 'w_fit_max': w_fit, 'slope_over_rho_max': float(g.a[0] / rho_max)})
    return (g, rep)

def bootstrap_follow(view: Any, inks: Sequence[Ink], framing: Mapping, ref: RadialGuess, *, margin_px: float=40.0, log: Callable=lambda m: None) -> tuple[RadialGuess, dict]:
    T = float(framing['half_diag_tan'])
    D, P0 = deficit_image(view)
    cand = _candidates(inks)
    u_c = np.array([chart_to_u(k.centroid, framing) for k in cand])
    w_c = np.hypot(u_c[:, 0], u_c[:, 1]) / T
    r_cu = np.array([k.radius for k in cand])
    pw = np.array([1.0, 3.0, 5.0, 7.0])
    a0 = ref.a * (T / ref.T) ** pw
    g = RadialGuess(T=T, framing=dict(framing), c=ref.c.copy(), psi=ref.psi, a=a0.copy(), cra=ref.cra, pitch_um=ref.pitch_um, rho_max=ref.rho_max)
    rep: dict = {'P0': P0, 'n_candidates': len(cand), 'passes': []}

    def with_pose(x):
        gg = copy.copy(g)
        gg.c = np.asarray(x[:2], dtype=np.float64)
        gg.psi = float(x[2])
        gg.a = a0 * math.exp(float(x[3])) ** pw
        return gg
    x = np.array([g.c[0], g.c[1], g.psi, 0.0])
    w_fit = 0.0
    for wl in (0.5, 10.0):
        sel = np.where(w_c <= wl)[0]
        if len(sel) < 3:
            continue
        gg = with_pose(x)
        o = mean_shift(D, view, gg.map_u(u_c[sel]), r_cu[sel] * gg.a[0] + 0.6 * margin_px)
        ok = np.isfinite(o[:, 0])
        good = sel[ok]
        if len(good) < 3:
            continue
        keep = np.ones(len(good), dtype=bool)
        for _ in range(3):
            sol = least_squares(lambda v: (with_pose(v).map_u(u_c[good][keep]) - o[ok][keep]).ravel(), x, method='lm', x_scale=np.array([1.0, 1.0, 0.001, 0.001]))
            r = np.hypot(*(with_pose(sol.x).map_u(u_c[good]) - o[ok]).T)
            new = r <= max(6.0 * (np.median(r[keep]) + 1e-06), 2.0)
            x = sol.x
            if np.array_equal(new, keep) or new.sum() < 3:
                break
            keep = new
        w_fit = float(w_c[good][keep].max())
        rep['passes'].append({'w_lim': float(wl), 'n': int(len(good)), 'rms_px': float(np.sqrt(np.mean(r[keep] ** 2))), 'n_out': int((~keep).sum())})
        log(f'[bootstrap v3 {getattr(view, 'set_id', '')}] pose, w <= {wl}: {len(good)} inks, rms {rep['passes'][-1]['rms_px']:.3f} px')
    last = rep['passes'][-1] if rep['passes'] else None
    bad = last is None or last['rms_px'] > 3.0 or abs(x[3]) > 0.03 or (abs(x[2] - ref.psi) > math.radians(1.0)) or (float(np.hypot(x[0] - ref.c[0], x[1] - ref.c[1])) > 60.0)
    if bad:
        rep['pose_rejected'] = {'x': [float(v) for v in x], 'reason': 'outside the placement jitter or rms > 3 px'}
        x = np.array([ref.c[0], ref.c[1], ref.psi, 0.0])
        log(f'[bootstrap v3 {getattr(view, 'set_id', '')}] pose fit rejected -> reference pose')
    g = with_pose(x)
    sel = np.arange(len(cand))
    o = mean_shift(D, view, g.map_u(u_c), r_cu * g.a[0] + 0.6 * margin_px)
    good = sel[np.isfinite(o[:, 0])]
    if len(good) >= 30 and (not bad):
        g, info = _fit_radial(g, u_c[good], o[good], 4)
        w_fit = float(w_c[good].max())
        rep['passes'].append({'w_lim': 'all, own polynomial', 'n': int(len(good)), **info})
    rep.update({'c': g.c.tolist(), 'psi_deg': math.degrees(g.psi), 'a': g.a.tolist(), 'w_fit_max': w_fit, 'scale_vs_ref': float(math.exp(x[3]))})
    return (g, rep)

def reference_set(candidates: Mapping[str, Sequence[Ink]]) -> str:
    return max(sorted(candidates), key=lambda s: len([k for k in candidates[s] if k.radius / NOMINAL_PX_CU >= 2.0]))
