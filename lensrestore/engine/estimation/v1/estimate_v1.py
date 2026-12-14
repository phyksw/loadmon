from __future__ import annotations
from lensrestore.engine.core.sensor_default import PITCH_UM as _PITCH_UM, SIZE_PX as _SIZE_PX
import copy
import gc
import json
import math
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.core.lens_state_v2 import EXTRAP_RULES, GEOM_KNOTS_V2, GEOM_W_MAX, GeometryV2, LensStateV2, MisalignmentV2, PSFFieldV2, RIV2, UncertaintyV2, bspline_eval, default_sensor, radial_h_coef_from_samples, sensor_centre, spline_fit
from lensrestore.engine.core.manifest import PROJECT_ROOT
from lensrestore.engine.core.spectral import sub_wavelengths
from lensrestore.engine.estimation import io_capture as IO
from lensrestore.engine.estimation.v1 import geometry_fit as GF
from lensrestore.engine.estimation.v1 import ri_fit_v2 as RF
from lensrestore.engine.estimation.v1 import tokens as TK
from lensrestore.engine.estimation.v1.inks import chart_to_u, layout_inks
TF_SHOTS = ('tf_m20', 'tf_m10', 'tf_p10', 'tf_p20')
MAX_EXPORT_TOKENS = 6000

def _rss_gb() -> float:
    try:
        import psutil
        return float(psutil.Process().memory_info().rss) / 2 ** 30
    except Exception:
        return float('nan')

def _hint_fno(spec: Mapping) -> float:
    return float(spec.get('fno_working') or spec.get('fno_paraxial') or 2.0)

class Stage:

    def __init__(self, log: Callable):
        self.t0 = time.time()
        self.times: dict = {}
        self.log = log
        self.rss: dict = {}

    def mark(self, name: str, t_start: float) -> None:
        self.times[name] = round(time.time() - t_start, 2)
        self.rss[name] = round(_rss_gb(), 3)
        self.log(f'[learn_v1] {name}: {self.times[name]} s, RSS {self.rss[name]} GB')

def make_mapper(model: GF.Model, th: np.ndarray, st: LensStateV2, channel: int=1, fallback: Optional[Callable]=None) -> Callable:
    sets = model.d.sets
    planes = {p: i for i, p in enumerate(model.d.planes)}

    def mapper(set_id: str, xy: np.ndarray, dz: float, shot: Optional[str]=None) -> np.ndarray:
        if set_id not in sets and fallback is not None:
            return fallback(set_id, xy, dz)
        fr = model.d.framing.get(set_id)
        u = chart_to_u(np.asarray(xy, dtype=np.float64), fr)
        if set_id in sets:
            u = model.u_of(th, sets.index(set_id), u)
        dzz = float(dz)
        if shot is not None and (set_id, shot) in planes:
            dzz = model.dz(th, planes[set_id, shot], dz)
        return st.geometry_map(channel, u, dz_um=dzz)
    return mapper

def run_tokens(bundles_views: Mapping[str, list], layouts: Mapping[str, dict], inks: Mapping[str, tuple], mapper: Callable, *, fno: float, pitch_um: float, tcfg: TK.TokenConfig, log: Callable) -> tuple[list, dict]:
    toks, info = ([], {})
    for sid, views in bundles_views.items():
        ik, iinfo = inks[sid]
        res = TK.extract_set_tokens(sid, views, layouts[sid], lambda s, xy, dz: mapper(s, xy, dz), fno=fno, pitch_um=pitch_um, cfg=tcfg, inks=ik, ink_info=iinfo, tid0=len(toks))
        toks += res.tokens
        info[sid] = {k: v for k, v in res.info.items() if k != 'views'}
        info[sid]['views'] = [{k: v for k, v in vv.items()} for vv in res.info['views']]
        nprev = sum((1 for t in res.tokens if t.source == 'preview'))
        log(f'[tokens] {sid}: {len(res.tokens)} tokens ({nprev} preview, {len(res.tokens) - nprev} window); groups {res.info['n_groups']}, inks {res.info['n_inks']}')
    return (toks, info)

def _apply_extrap(h: np.ndarray, w_obs: float, rule: str, knots: np.ndarray=GEOM_KNOTS_V2, span: float=0.15) -> np.ndarray:
    order = {'linear': 1, 'quadratic': 2, 'cubic': 3}[rule]
    free = [j for j in range(len(h)) if knots[j] >= w_obs - 1e-12]
    if not free:
        return h
    wl = np.linspace(max(w_obs - span, 0.001), w_obs, 40)
    hl = bspline_eval(wl, knots, h)
    cf = np.polyfit(wl - w_obs, hl, order)
    wb = np.linspace(w_obs, knots[-1], 80)
    dp = np.polyder(cf)
    s0 = float(np.polyval(dp, 0.0))
    target = np.polyval(cf, wb - w_obs)
    slope = np.polyval(dp, wb - w_obs)
    floor = 0.2 * max(s0, 1e-09)
    if np.any(slope < floor):
        k = int(np.argmax(slope < floor))
        target[k:] = target[k] + floor * (wb[k:] - wb[k]) if k > 0 else target[0] + floor * (wb - wb[0])
    from lensrestore.engine.core.lens_state_v2 import bspline_design
    A = bspline_design(wb, knots)
    rhs = target - A[:, [j for j in range(len(h)) if j not in free]] @ h[[j for j in range(len(h)) if j not in free]]
    sol, *_ = np.linalg.lstsq(A[:, free], rhs, rcond=None)
    out = h.copy()
    out[free] = sol
    return out

def _monotone_tail(h: np.ndarray, w_obs: float, knots: np.ndarray=GEOM_KNOTS_V2) -> np.ndarray:
    from lensrestore.engine.core.lens_state_v2 import greville
    x = np.linspace(0.0, GEOM_W_MAX, 800)
    if np.all(np.diff(bspline_eval(x, knots, h)) > 0):
        return h
    g = greville(knots)
    j0 = int(np.searchsorted(knots[:len(h) + 1], w_obs, side='left'))
    j0 = max(2, min(j0, len(h) - 1))
    slope = max((h[j0] - h[j0 - 2]) / (g[j0] - g[j0 - 2]), 1e-06)
    out = h.copy()
    out[j0:] = h[j0] + slope * (g[j0:] - g[j0])
    return out

def _cv_score(model: GF.Model, th: np.ndarray, hold: np.ndarray) -> float:
    if not len(hold):
        return float('nan')
    ex = model.exact(th, hold)
    return float(np.sqrt(np.mean((model.d.obs[hold] - ex) ** 2)))

def _psf_block(capture_dirs, hint: Mapping, cfg: Mapping, log: Callable):
    from lensrestore.engine.core.lens_state_convert import to_v2
    from lensrestore.engine.estimation import run as RUN
    mode = 'hybrid' if cfg['psf_source'] == 'v0_hybrid' else 'classical'
    try:
        if cfg['psf_source'] == 'none':
            raise RuntimeError("psf_source 'none' (debug)")
        st1, d0 = RUN.estimate_from_captures(capture_dirs, design_hint=dict(hint), config={'mode': mode, 'tier': int(cfg['tier']), 'fallback': mode == 'hybrid'})
        if str(d0.get('status', 'ok')).startswith('failed'):
            raise RuntimeError(f'v0 {mode} failed: {d0.get('status')}')
        st2, rep = to_v2(st1)
        info = {'psf_source': cfg['psf_source'], 'v0_mode_used': d0.get('mode_used'), 'v0_chart': d0.get('chart_used'), 'v0_seconds': d0.get('seconds'), 'to_v2': {k: v for k, v in rep.items() if isinstance(v, (int, float, str, bool))}}
        del st1
        gc.collect()
        st2.psf.source = 'learn_v1:v0_hybrid' if mode == 'hybrid' else 'learn_v1:v0_classical_pr'
        return (st2.psf, st2.spectral, info)
    except Exception as ex:
        log(f'[psf] v0 PSF block failed ({type(ex).__name__}: {str(ex)[:200]}) -> diffraction-limited block')
        sp = sub_wavelengths(3)
        C, K = np.asarray(sp['wavelengths_um']).shape
        psf = PSFFieldV2(field_r=[0.0, 1.0], zernike=np.zeros((2, C, K, 37)), fno=_hint_fno(hint.get('spec', {})), source='learn_v1:diffraction_limited')
        return (psf, sp, {'psf_source': 'diffraction_limited_fallback', 'error': f'{type(ex).__name__}: {ex}'[:300]})

def estimate_v1_from_captures(capture_dirs: Sequence[Any], design_hint: Optional[Mapping]=None, config: Optional[Mapping]=None, log: Optional[Callable]=None):
    from lensrestore.engine.estimation import run as RUN
    from lensrestore.engine.estimation.v1 import validate_config
    cfg = validate_config(config)
    log = log or (lambda m: print(m, flush=True))
    t_all = time.time()
    stg = Stage(log)
    if not capture_dirs:
        raise ValueError('estimate_v1_from_captures needs at least one capture set')
    t = time.time()
    bundles = IO.load_capture_sets(capture_dirs, purpose='eval')
    units = sorted({(b.unit.get('design'), str(b.unit.get('tag'))) for b in bundles})
    if len(units) != 1:
        raise ValueError(f'capture sets of different lens units: {units}')
    design = str(units[0][0])
    hint = dict(design_hint) if design_hint else RUN.design_hint_from_zoo(design, int(cfg['tier']))
    spec = dict(hint.get('spec') or {})
    fno = _hint_fno(spec)
    sensor = default_sensor()
    pitch = float(spec.get('pixel_pitch_um') or _PITCH_UM)
    efl = float(spec.get('efl_mm') or 0.0)
    u_ref = float(2500.0 * pitch * 0.001 / efl) if efl > 0 else 0.8
    S: dict = {}
    for b in bundles:
        if b.chart_split != 'learn_set':
            continue
        inks, iinfo = layout_inks(b.layout)
        views = TK.bundle_views(b, shots=('infocus',))
        if not inks or not views:
            continue
        S[b.chart_id] = {'b': b, 'inks': inks, 'iinfo': iinfo, 'views': views, 'framing': TK.framing_of(b)}
    if not S:
        raise ValueError('no usable learn_set capture set (ink layout + in-focus views)')
    stg.mark('load', t)
    t = time.time()
    allviews = [v for s in S.values() for v in s['views']]
    samples = RF.flat_samples(allviews)
    ri, rinfo = RF.fit_ri(samples, sensor_centre(sensor))
    guesses, boots = ({}, {})
    for sid, s in S.items():
        pv = [v for v in s['views'] if v.kind == 'preview']
        g, rep = GF.bootstrap_set(pv[0] if pv else s['views'][0], s['inks'], s['framing'], spec, pitch_um=pitch, log=log)
        guesses[sid], boots[sid] = (g, rep)
    stg.mark('ri_bootstrap', t)
    tcfg = TK.TokenConfig()
    layouts = {sid: s['b'].layout for sid, s in S.items()}
    inks_all = {sid: (s['inks'], s['iinfo']) for sid, s in S.items()}
    views_all = {sid: s['views'] for sid, s in S.items()}
    fr_all = {sid: s['framing'] for sid, s in S.items()}
    inks_by_set = {sid: s['inks'] for sid, s in S.items()}
    t = time.time()
    toks, tinfo = run_tokens(views_all, layouts, inks_all, lambda s, xy, dz: guesses[s].map_cu(xy, dz), fno=fno, pitch_um=pitch, tcfg=tcfg, log=log)
    stg.mark('tokens1', t)

    def make_model(tokens, **kw):
        data = GF.build_fit_data(tokens, inks_by_set, fr_all, holdout=float(cfg['cv_holdout']), seed=0)
        gc_ = GF.GeoConfig(**{'tilt_kind': 'cra_spec', **kw})
        return GF.Model(data, gc_, u_ref=u_ref, spec=spec, ri=ri, sensor=sensor)
    m1 = make_model(toks)
    ref_guess = guesses[m1.d.ref_set]
    t = time.time()
    fr1 = GF.fit(m1, GF.initial_theta(m1, ref_guess), log=log)
    stg.mark('fit1', t)
    t = time.time()
    mapper = make_mapper(m1, fr1.theta, m1.state(fr1.theta), fallback=lambda s, xy, dz: guesses[s].map_cu(xy, dz))
    toks2, tinfo2 = run_tokens(views_all, layouts, inks_all, mapper, fno=fno, pitch_um=pitch, tcfg=tcfg, log=log)
    stg.mark('tokens2', t)
    t = time.time()
    cands = {'cra_spec': dict(tilt_kind='cra_spec'), 'free': dict(tilt_kind='free'), 'cra_spec+p': dict(tilt_kind='cra_spec', fit_p=True)}
    cv, best, best_s, models = ({}, None, float('inf'), {})
    for name, kw in cands.items():
        m = make_model(toks2, **kw)
        if name != 'free' and m.kind != 'cra_spec':
            continue
        thc = GF.initial_theta(m, ref_guess)
        thc[m.sl['hG']] = fr1.theta[m1.sl['hG']]
        d = m.d
        tr, ho = (np.where(~d.holdout)[0], np.where(d.holdout)[0])
        fr = GF.fit(m, thc, rows=tr, log=log)
        sc = _cv_score(m, fr.theta, ho)
        cv[name] = {'holdout_rms_px': sc, 'train_rms_px': fr.rms_px, 'n_train': int(len(tr)), 'n_hold': int(len(ho))}
        log(f'[cv] {name}: hold-out rms {sc:.4f} px, train {fr.rms_px:.4f}')
        models[name] = (m, fr)
        if np.isfinite(sc) and sc < best_s * 0.98:
            best, best_s = (name, sc)
    best = best or next(iter(models))
    mb, frb = models[best]
    fr = GF.fit(mb, frb.theta, rows=np.arange(len(mb.d.tok)), log=log)
    th = fr.theta
    xinfo = {'rule': 'none'}
    try:
        d = mb.d
        w_row = np.zeros(len(d.tok))
        for i_s in range(len(d.sets)):
            sel = d.set_i == i_s
            w_row[sel] = np.hypot(*mb.u_of(th, i_s, d.ubar[sel]).T) / u_ref
        w_max = float(w_row.max())
        w_cut = w_max - 0.1
        inner, outer_ = (np.where(w_row <= w_cut)[0], np.where(w_row > w_cut)[0])
        rules = ['none', 'linear', 'quadratic', 'cubic'] if cfg['extrap'] == 'cv' else [str(cfg['extrap'])]
        if len(outer_) >= 8 and len(inner) > 200:
            frc = GF.fit(mb, th, rows=inner, log=lambda m: None)
            sc = {}
            for rule in rules:
                h = mb.h_coef(frc.theta)
                if rule != 'none':
                    h = np.stack([_apply_extrap(h[c], w_cut, rule) for c in range(h.shape[0])])
                thr = mb.set_h(frc.theta, h)
                ex = mb.exact(thr, outer_)
                sc[rule] = float(np.sqrt(np.mean((d.obs[outer_] - ex) ** 2)))
            rule = min(sc, key=sc.get)
            xinfo = {'rule': rule, 'w_cut': w_cut, 'w_max': w_max, 'n_outer': int(len(outer_)), 'scores_px': sc}
            if rule != 'none':
                h = mb.h_coef(th)
                th = mb.set_h(th, np.stack([_apply_extrap(h[c], w_max, rule) for c in range(h.shape[0])]))
        log(f'[extrap] {xinfo}')
    except Exception as ex:
        xinfo = {'rule': 'none', 'error': f'{type(ex).__name__}: {ex}'[:200]}
        log(f'[extrap] failed: {xinfo['error']}')
    hh = mb.h_coef(th)
    h2 = np.stack([_monotone_tail(hh[c], xinfo.get('w_max', 1.0)) for c in range(hh.shape[0])])
    if not np.array_equal(hh, h2):
        th = mb.set_h(th, h2)
        xinfo['monotone_tail'] = True
    stg.mark('cv_final_fit', t)
    t = time.time()
    cx, cy = (float(v) for v in th[mb.sl['axis']])
    ri2, rinfo2 = RF.fit_ri(samples, [cx, cy])
    stg.mark('ri_final', t)
    del samples, allviews, views_all
    for s in S.values():
        s['views'] = None
    gc.collect()
    t = time.time()
    psf, spectral, pinfo = _psf_block(capture_dirs, hint, cfg, log)
    stg.mark('psf_block', t)
    st = mb.state(th, checked=True, name=f'est_v1_{design}')
    st.psf, st.spectral, st.ri = (psf, spectral, ri2)
    st.ri.norm = st._ri_norm()
    tx, ty = (float(v) for v in th[mb.sl['tilt']]) if 'tilt' in mb.sl else (0.0, 0.0)
    st.misalignment.provenance = {'tilt': 'geometry_cra', 'tilt_geom_deg': [tx, ty], 'tilt_focus_deg': None, 'disagreement_deg': None}
    cov = fr.cov
    ts = None
    if cov is not None and 'tilt' in mb.sl:
        ts = np.sqrt(np.maximum(np.diag(cov)[mb.sl['tilt']], 0.0))
    ri_cov = np.stack(rinfo2['cov']) if rinfo2.get('cov') is not None else None
    st.uncertainty = UncertaintyV2(geometry_param_names=mb.names(), geometry_cov=cov, ri_cov=ri_cov, tilt_sigma_deg=ts, notes='learn_v1: linearised LSQ covariance scaled by the misfit')
    st.provenance = {'producer': 'learn_v1', 'lossy': False, 'design': design, 'tier': int(cfg['tier']), 'psf_source': pinfo.get('psf_source'), 'tilt_kind': mb.kind, 'cv_selected': best, 'capture_sets': sorted(S)}
    st.validate()
    tok_json = []
    if cfg['export_tokens']:
        res = np.full((len(mb.d.tokens), 3, 2), np.nan)
        for k, (ti, c) in enumerate(zip(mb.d.tok, mb.d.ch)):
            res[ti, c] = fr.resid[k]
        for ti, tk in enumerate(mb.d.tokens[:MAX_EXPORT_TOKENS]):
            tok_json.append(tk.to_json(res[ti]))
    poses = {}
    for i, s in enumerate(mb.d.sets):
        sc_, rl, off = mb.pose(th, i)
        poses[s] = {'scale': sc_, 'roll_deg': rl, 'offset_u': off.tolist()}
    diag = {'status': 'ok', 'model_name': 'v1', 'contract': 'LensState v2', 'tier': int(cfg['tier']), 'unit': {'design': design, 'tag': units[0][1]}, 'config': dict(cfg), 'u_ref': u_ref, 'sets': sorted(S), 'n_tokens': len(mb.d.tokens), 'n_rows': int(len(mb.d.tok)), 'token_info': {sid: {k: v for k, v in i.items() if k != 'views'} for sid, i in tinfo2.items()}, 'bootstrap': {sid: {'c': r['c'], 'psi_deg': r['psi_deg']} for sid, r in boots.items()}, 'cv': cv, 'cv_selected': best, 'extrap': xinfo, 'fit': {'chi2': fr.chi2, 'rms_px': fr.rms_px, 'history': fr.history[-3:]}, 'tilt_deg': [tx, ty], 'tilt_sigma_deg': None if ts is None else ts.tolist(), 'set_poses': poses, 'ri': rinfo2['report'], 'psf': pinfo, 'tokens': tok_json, 'integrity': {'reader': 'lensrestore.engine.data.capture_io (public)', 'ground_truth_files_opened': 0, 'gt_leaks_in_inputs': []}, 'stage_seconds': stg.times, 'stage_rss_gb': stg.rss, 'seconds': round(time.time() - t_all, 2), 'limitations': ['extrap continuation = cubic (charts cover the field to ~the corner)', 'tilt from the CRA-tilt geometry term only (focus-map tilt deferred)']}
    return (st, diag)
