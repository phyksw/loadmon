from __future__ import annotations
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.core.lens_state_v2 import GEOM_KNOTS_V2, LensStateV2
from lensrestore.engine.estimation.v1 import geometry_fit as GF
from lensrestore.engine.estimation.v1.estimate_v1 import _apply_extrap
from lensrestore.engine.estimation.v3 import geometry_v3 as G3

@dataclass
class StageConfig:
    cv_holdout: float = 0.2
    extrap: str = 'cv'
    try_p: bool = True
    try_other_profile: bool = True
    solve: G3.SolveConfig = field(default_factory=G3.SolveConfig)
    geo: dict = field(default_factory=dict)
    seed: int = 0

@dataclass
class GeometryResult:
    model: G3.ModelV3
    theta: np.ndarray
    state: Optional[LensStateV2]
    converged: bool
    report: dict
    fit: G3.SolveResult

def _make_model(data: GF.FitData, kw: Mapping, cfg: StageConfig, *, u_ref: float, spec: Mapping, ri: Any, sensor: Any) -> G3.ModelV3:
    gk = {'tilt_kind': 'cra_spec', **dict(cfg.geo), **dict(kw)}
    gc = GF.GeoConfig(**gk)
    mu, sg, _ = G3.profile_start(gc.tilt_kind, spec, gc.channels)
    return G3.ModelV3(data, gc, u_ref=u_ref, spec=spec, ri=ri, sensor=sensor, prof_mu=mu, prof_sigma=sg)

def _tail_and_state(model: G3.ModelV3, th: np.ndarray, w_max: float, name: str) -> tuple[np.ndarray, Optional[LensStateV2], list, list]:
    hh = model.h_coef(th)
    tails = []
    h2 = hh.copy()
    for c in range(hh.shape[0]):
        h2[c], ti = G3.monotone_tail(hh[c], w_max)
        tails.append(ti)
    if not np.array_equal(hh, h2):
        th = model.set_h(th, h2)
    why = []
    st = None
    try:
        st = model.state(th, checked=True, name=name)
    except ValueError as ex:
        why.append(f'state_invalid: {str(ex)[:160]}')
    return (th, st, tails, why)

def _score(model: G3.ModelV3, th: np.ndarray, rows: np.ndarray) -> float:
    if not len(rows):
        return float('nan')
    ex, _ = model.exact_jac(th, rows, jac=False)
    return float(np.sqrt(np.mean((model.d.obs[rows] - ex) ** 2)))

def run_geometry(tokens: Sequence[Any], inks_by_set: Mapping[str, Sequence], framing_by_set: Mapping[str, Mapping], *, u_ref: float, spec: Mapping, ri: Any=None, sensor: Any=None, starts_fn: Callable[[G3.ModelV3], list], warm: Optional[tuple]=None, cfg: Optional[StageConfig]=None, name: str='est_v3', log: Callable=lambda m: None, light: bool=False) -> GeometryResult:
    cfg = cfg or StageConfig()
    t0 = time.time()
    data = GF.build_fit_data(tokens, inks_by_set, framing_by_set, holdout=float(cfg.cv_holdout), seed=int(cfg.seed))
    if len(data.tok) < 8:
        raise ValueError(f'geometry: only {len(data.tok)} token rows')
    mk = dict(u_ref=u_ref, spec=spec, ri=ri, sensor=sensor)
    has_cra = GF.spec_cra_table(spec) is not None
    kind0 = 'cra_spec' if has_cra else 'free'
    cands: dict[str, dict] = {kind0: {'tilt_kind': kind0}}
    if has_cra and cfg.try_other_profile:
        cands['free'] = {'tilt_kind': 'free'}
    if cfg.try_p:
        cands[f'{kind0}+p'] = {'tilt_kind': kind0, 'fit_p': True}
    m0 = _make_model(data, cands[kind0], cfg, **mk)
    _, _, pinfo = G3.profile_start(m0.kind, spec, m0.C)
    if warm is not None:
        starts = [('warm', G3.transfer_theta(warm[0], warm[1], m0))]
    else:
        starts = list(starts_fn(m0))
    if not starts:
        raise ValueError('geometry: no start vector')
    all_rows = np.arange(len(data.tok))
    best0, rep0 = G3.solve_multistart(m0, starts, rows=all_rows, cfg=cfg.solve, log=log)
    active = best0.active.copy()
    if best0.reason == 'too_many_outliers' or light:
        w_row0 = G3.row_w(m0, best0.theta)
        w_max0 = float(w_row0[best0.active].max()) if best0.active.any() else float(w_row0.max())
        th0, st, tails0, why_st = _tail_and_state(m0, best0.theta, w_max0, name)
        best0.theta = th0
        why = list(rep0['why_not']) + why_st
        report = dict(rep0)
        poses0 = {}
        for i, s_ in enumerate(data.sets):
            sc_, rl, off = m0.pose(th0, i)
            poses0[s_] = {'scale': sc_, 'roll_deg': rl, 'offset_u': off.tolist()}
        report.update({'converged': not why, 'why_not': why, 'model': kind0, 'tilt_kind': m0.kind, 'tilt_profile_start': pinfo, 'first_pass': None, 'cv': {}, 'cv_selected': kind0, 'extrap': {'rule': 'none', 'w_max': w_max0, 'monotone_tail': [t_['stage'] for t_ in tails0]}, 'set_poses': poses0, 'by_set': {}, 'tilt_deg': [float(v) for v in th0[m0.sl['tilt']]] if 'tilt' in m0.sl else [0.0, 0.0], 'sets': list(data.sets), 'ref_set': data.ref_set, 'n_params': int(m0.n), 'light': bool(light), 'u_ref': float(u_ref), 'seconds': round(time.time() - t0, 2)})
        return GeometryResult(model=m0, theta=best0.theta, state=st, converged=not why, report=report, fit=best0)
    tr = np.where(~data.holdout & active)[0]
    ho = np.where(data.holdout & active)[0]
    cv: dict = {}
    fits: dict = {}
    sel, sel_s = (None, float('inf'))
    for cname, kw in cands.items():
        m = m0 if cname == kind0 else _make_model(data, kw, cfg, **mk)
        th0 = G3.transfer_theta(m0, best0.theta, m)
        if len(tr) < max(m.n // 2, 8) or len(ho) < 4:
            cv[cname] = {'skipped': 'too few rows'}
            fits[cname] = (m, th0)
            continue
        fr = G3.solve(m, th0, rows=tr, cfg=cfg.solve, log=lambda s: None, name=f'cv:{cname}', reject=False)
        sc = _score(m, fr.theta, ho)
        cv[cname] = {'holdout_rms_px': sc, 'train_rms_px': fr.rms_px, 'n_train': int(len(tr)), 'n_hold': int(len(ho)), 'converged': fr.converged, 'reason': fr.reason, 'n_iter': fr.n_iter}
        log(f'[geometry v3 cv] {cname}: hold-out rms {sc:.4f} px, train {fr.rms_px:.4f} ({fr.reason}, {fr.n_iter} it)')
        fits[cname] = (m, fr.theta)
        if np.isfinite(sc) and sc < sel_s * 0.98:
            sel, sel_s = (cname, sc)
    sel = sel or kind0
    ms, th_cv = fits[sel]
    fstarts = [('cv_warm', th_cv)]
    cold = list(starts_fn(ms))
    if cold:
        fstarts.append((f'cold:{cold[0][0]}', cold[0][1]))
    fin, rep = G3.solve_multistart(ms, fstarts, rows=all_rows, cfg=cfg.solve, log=log)
    th = fin.theta
    d = ms.d
    w_row = G3.row_w(ms, th)
    w_max = float(w_row[fin.active].max()) if fin.active.any() else float(w_row.max())
    xinfo: dict = {'rule': 'none', 'w_max': w_max}
    try:
        w_cut = w_max - 0.1
        inner = np.where((w_row <= w_cut) & fin.active)[0]
        outer = np.where((w_row > w_cut) & fin.active)[0]
        rules = ['none', 'linear', 'quadratic', 'cubic'] if cfg.extrap == 'cv' else [str(cfg.extrap)]
        if len(rules) > 1 and len(outer) >= 8 and (len(inner) > max(200, ms.n)):
            frc = G3.solve(ms, th, rows=inner, cfg=cfg.solve, log=lambda s: None, name='inner', reject=False)
            sc = {}
            for rule in rules:
                h = ms.h_coef(frc.theta)
                if rule != 'none':
                    h = np.stack([_apply_extrap(h[c], w_cut, rule) for c in range(h.shape[0])])
                sc[rule] = _score(ms, ms.set_h(frc.theta, h), outer)
            rule = min(sc, key=sc.get)
            xinfo.update({'rule': rule, 'w_cut': w_cut, 'n_outer': int(len(outer)), 'scores_px': sc})
        elif len(rules) == 1:
            xinfo['rule'] = rules[0]
        if xinfo['rule'] != 'none':
            h = ms.h_coef(th)
            th = ms.set_h(th, np.stack([_apply_extrap(h[c], w_max, xinfo['rule']) for c in range(h.shape[0])]))
    except Exception as ex:
        xinfo = {'rule': 'none', 'w_max': w_max, 'error': f'{type(ex).__name__}: {ex}'[:200]}
    th, st, tails, why_st = _tail_and_state(ms, th, w_max, name)
    xinfo['monotone_tail'] = [t['stage'] for t in tails]
    xinfo['monotone_tail_max_change_obs_px'] = max([t.get('max_change_obs_px', 0.0) for t in tails] or [0.0])
    why = list(rep['why_not']) + why_st
    if st is not None:
        ex_all, _ = ms.exact_jac(th, all_rows, jac=False)
        cxy = np.array([st.geometry.cx_px, st.geometry.cy_px])
        r_row = np.hypot(*(ex_all - cxy).T) / st.rho_max_px
        C = ms.C
        r_obs = [float(r_row[(d.ch == c) & fin.active].max()) if ((d.ch == c) & fin.active).any() else 0.0 for c in range(C)]
        w_obs = [float(w_row[(d.ch == c) & fin.active].max()) if ((d.ch == c) & fin.active).any() else 0.0 for c in range(C)]
        st.geometry.coverage = {'r_obs_max': r_obs, 'w_obs_max': w_obs, 'n_tokens': int(len(np.unique(d.tok[fin.active]))), 'extrap': xinfo['rule'] if xinfo['rule'] in ('cubic', 'quadratic', 'linear') else 'linear'}
    poses = {}
    for i, s in enumerate(d.sets):
        sc_, rl, off = ms.pose(th, i)
        poses[s] = {'scale': sc_, 'roll_deg': rl, 'offset_u': off.tolist()}
    tx, ty = (float(v) for v in th[ms.sl['tilt']]) if 'tilt' in ms.sl else (0.0, 0.0)
    by_set = {}
    for i, s in enumerate(d.sets):
        selr = (d.set_i == i) & fin.active
        by_set[s] = {'n_rows': int((d.set_i == i).sum()), 'n_active': int(selr.sum()), 'rms_px': float(np.sqrt(np.mean(fin.resid[selr] ** 2))) if selr.any() else None}
    report = dict(rep)
    report.update({'converged': not why, 'why_not': why, 'model': sel, 'tilt_kind': ms.kind, 'tilt_profile_start': pinfo, 'first_pass': {k: rep0[k] for k in ('converged', 'why_not', 'best', 'rms_px', 'n_rejected_tokens', 'n_starts', 'n_starts_agree', 'starts')}, 'cv': cv, 'cv_selected': sel, 'extrap': xinfo, 'set_poses': poses, 'tilt_deg': [tx, ty], 'by_set': by_set, 'sets': list(d.sets), 'ref_set': d.ref_set, 'n_params': int(ms.n), 'u_ref': float(u_ref), 'seconds': round(time.time() - t0, 2)})
    fin.theta = th
    return GeometryResult(model=ms, theta=th, state=st, converged=not why, report=report, fit=fin)
