from __future__ import annotations
import copy
import gc
import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.core.lens_state_v2 import LensStateV2, UncertaintyV2, default_sensor, sensor_centre
from lensrestore.engine.core.manifest import PROJECT_ROOT
from lensrestore.engine.estimation.psf_quick import dots_v3 as DV
from lensrestore.engine.estimation.psf_quick import tf_v3 as TF
from lensrestore.engine.estimation.v1 import geometry_fit as GF
from lensrestore.engine.estimation.v1 import ri_fit_v2 as RF
from lensrestore.engine.estimation.v1 import tokens as TK
from lensrestore.engine.estimation.v1.inks import layout_inks
from lensrestore.engine.estimation.v3 import bootstrap_v3 as BV
from lensrestore.engine.estimation.v3 import geometry_v3 as G3
from lensrestore.engine.estimation.v3 import status as ST
from lensrestore.engine.estimation.v3.geometry_stage import StageConfig, run_geometry
V3_VERSION = 'learn_v3/4'
MAX_EXPORT_TOKENS = 600
CACHE_ROOT = PROJECT_ROOT / 'work' / 'cache' / 'learn_v3'
FNO_KEYS = ('fno_working', 'fno_paraxial')

def _rss_gb() -> float:
    try:
        import psutil
        return float(psutil.Process().memory_info().rss) / 2 ** 30
    except Exception:
        return float('nan')

class _Stages:

    def __init__(self, log: Callable):
        self.log, self.times, self.rss = (log, {}, {})

    def mark(self, name: str, t_start: float) -> None:
        self.times[name] = round(self.times.get(name, 0.0) + time.time() - t_start, 2)
        self.rss[name] = round(_rss_gb(), 3)
        self.log(f'[learn_v3] {name}: {self.times[name]} s, RSS {self.rss[name]} GB')

def _jsonable(o: Any) -> Any:
    if isinstance(o, Mapping):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, np.ndarray):
        return _jsonable(o.tolist())
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return float(o) if math.isfinite(float(o)) else None
    if isinstance(o, Path):
        return o.as_posix()
    if isinstance(o, (str, int, bool)) or o is None:
        return o
    return repr(o)[:200]

def check_hint(hint: Optional[Mapping]) -> tuple[Optional[dict], Optional[float], Optional[str], dict]:
    info: dict = {'accepted_fno_keys': list(FNO_KEYS), 'note': 'the hint focal length is not used by lens learning v3'}
    if not isinstance(hint, Mapping) or not hint:
        return (None, None, 'no design hint', info)
    spec = hint.get('spec')
    if not isinstance(spec, Mapping) or not spec:
        return (None, None, "design hint without a 'spec' block (empty)", info)
    spec = dict(spec)
    info['spec_keys'] = sorted((str(k) for k in spec))
    for k in FNO_KEYS:
        v = spec.get(k)
        if v is None:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            return (spec, None, f'design hint: {k} = {v!r} is not a number', info)
        if not (math.isfinite(f) and 0.7 < f < 32.0):
            return (spec, None, f'design hint: {k} = {f} is not a plausible F-number', info)
        info.update({'fno': f, 'fno_key': k})
        return (spec, f, None, info)
    return (spec, None, f'design hint has no F-number (keys {list(FNO_KEYS)}; found {info['spec_keys']})', info)
GEO_CFG_KEYS = ('tier', 'noise', 'cv_holdout', 'extrap', 'geometry_loss', 'geometry_reject_k', 'geometry_reject_floor_px', 'geometry_accept_rms_px', 'geometry_max_reject_frac', 'geometry_agree_px', 'geometry_try_p', 'micro_dot_tokens', 'micro_dot_sigma_px', 'micro_dot_trunc_gain', 'patch_half_px')
PSF_CFG_KEYS = ('min_panel_dots', 'dots_per_panel', 'psf_min_planes', 'psf_nfev', 'psf_nfev_screen', 'psf_starts_keep', 'psf_shift_sigma_focus_px', 'psf_shift_sigma_tf_px', 'psf_zernike_bound', 'psf_half_px', 'patch_half_px', 'psf_n_pupil', 'psf_min_q', 'tf_defocus_law', 'pupil_clip_lo', 'pupil_clip_hi', 'psf_focus_anchor', 'psf_focus_pin_sigma_px', 'psf_ref_half_px')

def cache_keys(bundles: Sequence[Any], spec: Mapping, cfg: Mapping) -> tuple[str, str]:
    geo_sets, all_shots = ([], [])
    for b in sorted(bundles, key=lambda b_: str(b_.manifest.get('capture_id'))):
        m = b.manifest
        focus = [[s.get('shot_id'), s.get('kind'), len(s.get('files', {})), bool(s.get('preview'))] for s in m.get('shots', []) if abs(float(s.get('dz_um') or 0.0)) < 1e-09]
        geo_sets.append([str(m.get('capture_id')), str(m.get('created')), str(m.get('updated')), str((m.get('chart') or {}).get('layout_sha256')), len(m.get('rois', [])), focus])
        all_shots.append([[s.get('shot_id'), s.get('dz_um'), len(s.get('files', {}))] for s in m.get('shots', [])])
    hint = {k: spec.get(k) for k in (*FNO_KEYS, 'pixel_pitch_um', 'field_r', 'cra_deg_by_field', 'cra_max_deg')}
    gdoc = {'v': V3_VERSION, 'sets': geo_sets, 'spec': hint, 'cfg': {k: cfg[k] for k in GEO_CFG_KEYS}}
    gk = hashlib.sha256(json.dumps(gdoc, sort_keys=True, default=str).encode()).hexdigest()[:20]
    pcfg = {k: cfg[k] for k in PSF_CFG_KEYS}
    if str(cfg.get('psf_inband_tilt', 'off')) != 'off':
        pcfg['psf_inband_tilt'] = str(cfg['psf_inband_tilt'])
        pcfg['psf_inband_chain_sigma'] = float(cfg['psf_inband_chain_sigma'])
        pcfg['psf_inband_two_signs'] = bool(cfg['psf_inband_two_signs'])
        pcfg['psf_inband_sign'] = str(cfg['psf_inband_sign'])
    pdoc = {'v': TF.PSF_V3_VERSION, 'geo': gk, 'shots': all_shots, 'cfg': pcfg}
    return (gk, hashlib.sha256(json.dumps(pdoc, sort_keys=True, default=str).encode()).hexdigest()[:20])

def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(obj), encoding='utf-8')
    os.replace(tmp, path)

def dot_gap_px(inks: Sequence[Any], mapper: Callable) -> Optional[float]:
    from scipy.spatial import cKDTree
    dots = [k for k in inks if k.kind == 'dot']
    if len(dots) < 10:
        return None
    sups = TK.ink_supports(dots, mapper)
    c = np.array([s_.c for s_ in sups])
    r = np.array([s_.r for s_ in sups])
    d, j = cKDTree(c).query(c, k=2)
    return float(np.percentile(d[:, 1] - r - r[j[:, 1]], 2))

def _token_config(fno: float, pitch: float, gap_px: Optional[float]=None) -> tuple[TK.TokenConfig, dict]:
    cfg = TK.TokenConfig()
    r995 = TK.airy_r995_px(fno, max(TK.CHANNEL_LAMBDA_UM), pitch) + cfg.aberr_allow_px
    info = {'r995_px': float(r995), 'margin_r995': float(cfg.margin_r995), 'min_margin_r995': float(cfg.min_margin_r995), 'dot_gap_px': gap_px, 'capped': False}
    if gap_px is not None and math.isfinite(gap_px):
        cap = 0.48 * float(gap_px) / r995
        if cap < cfg.margin_r995:
            cfg.margin_r995 = max(cap, 0.5)
            cfg.min_margin_r995 = min(cfg.min_margin_r995, cfg.margin_r995)
            info.update({'capped': True, 'margin_r995': float(cfg.margin_r995), 'min_margin_r995': float(cfg.min_margin_r995)})
    info['margin_px'] = float(cfg.margin_r995 * r995)
    return (cfg, info)

def find_micro_bundle(bundles: Sequence[Any]) -> Optional[Any]:
    best, key = (None, None)
    for b in bundles:
        try:
            pn = DV.panels_of(b.manifest, b.layout)
        except Exception:
            pn = []
        if not pn:
            continue
        k = (len([s for s in b.manifest.get('shots', []) if s.get('kind') == 'chart' and s.get('files')]), len(pn))
        if key is None or k > key:
            best, key = (b, k)
    return best

def micro_pose_and_dots(bundle: Any, state: Any, *, hp: int, log: Callable) -> tuple[DV.Pose, list, dict]:
    man, layout = (bundle.manifest, bundle.layout)
    framing = DV.set_framing(man)
    panels = DV.panels_of(man, layout)
    planes = DV.chart_planes(man)
    foc = [p for p in planes if abs(p['dz_um']) < 1e-09]
    if not panels or not foc:
        raise TF.ThroughFocusMissing('micro-dot set without panels or without an in-focus shot')
    foc_id = foc[0]['shot_id']
    flat_id = DV.flat_shot(man)
    use = [p for p in panels if not p.window_shifted]
    if len(use) < 3:
        use = panels
    g = min(1, state.n_channels - 1)
    pose, i0 = DV.pose_from_points(state, framing, np.array([p.centre_cu for p in use]), np.array([p.window_centre_px for p in use]), c=g, loss_px=3.0)
    contrast = 1.0 - float(layout['levels']['ink']) / float(layout['levels']['paper'])
    imgs: dict = {}
    want = {foc_id} | ({flat_id} if flat_id else set())
    for s, r, img, side in bundle.windows(shots=want, rois={p.roi_id for p in panels}):
        imgs[str(s['shot_id']), str(r['roi_id'])] = np.asarray(img, dtype=np.float64)
    C = int(state.n_channels)
    hs = max(int(hp) - 2, 3)

    def measure(ps: DV.Pose) -> list:
        out = []
        for pn in panels:
            im = imgs.get((foc_id, pn.roi_id))
            if im is None:
                continue
            fl = imgs.get((flat_id, pn.roi_id)) if flat_id else None
            org = np.array([pn.box[0], pn.box[1]], dtype=np.float64)
            pred = [DV.predict(state, c, pn.dots_cu, framing, ps)[0] - org for c in range(C)]
            rec = DV.measure_plane(im, fl, pred, contrast, hp=hp)
            rec_s = DV.measure_plane(im, fl, pred, contrast, hp=hs) if hs < int(hp) else None
            xy = np.full((len(pn.dots_cu), C, 2), np.nan)
            ws = np.full((len(pn.dots_cu), C), np.nan)
            for c in range(C):
                xy[rec[c]['idx'], c] = rec[c]['xy'] + org
                if rec_s is not None:
                    small = np.full((len(pn.dots_cu), 2), np.nan)
                    small[rec_s[c]['idx']] = rec_s[c]['xy'] + org
                    ws[:, c] = np.hypot(*(xy[:, c] - small).T)
            for j, eid in enumerate(pn.element_ids):
                out.append({'eid': int(eid), 'roi': pn.roi_id, 'cu': pn.dots_cu[j], 'xy': xy[j], 'ws': ws[j]})
        return out
    dots = measure(pose)
    ok = [d for d in dots if np.all(np.isfinite(d['xy'][g]))]
    info = {'n_panels': len(panels), 'n_windows_for_pose': len(use), 'pose_from_windows': pose.to_json(), 'fit_windows': i0, 'n_dots': len(dots), 'n_dots_measured': len(ok)}
    if len(ok) >= 6:
        pose, i1 = DV.pose_from_points(state, framing, np.array([d['cu'] for d in ok]), np.array([d['xy'][g] for d in ok]), c=g, pose0=pose, loss_px=0.3)
        info['fit_dots'] = i1
        dots = measure(pose)
        ok = [d for d in dots if np.all(np.isfinite(d['xy'][g]))]
        info['n_dots_measured'] = len(ok)
    info['pose'] = pose.to_json()
    info['centroid_window_half_px'] = int(hp)
    wsa = np.array([d['ws'] for d in dots], dtype=np.float64).reshape(-1, C)

    def _q(f: Callable) -> list:
        return [float(f(wsa[np.isfinite(wsa[:, c]), c])) if np.isfinite(wsa[:, c]).any() else None for c in range(C)]
    info['window_sensitivity_px'] = {'windows_half_px': [int(hs), int(hp)], 'median': _q(np.median), 'p95': _q(lambda v: np.percentile(v, 95)), 'max': _q(np.max), 'n_not_measured': int((~np.isfinite(wsa)).sum())}
    log(f'[learn_v3] micro-dot pose: scale {pose.scale:.5f}, roll {pose.roll_deg:.4f} deg, {len(ok)} of {len(dots)} dots measured, rms {info.get('fit_dots', {}).get('rms_px', float('nan')):.3f} px')
    return (pose, dots, info)

def dot_tokens(dots: Sequence[Mapping], set_id: str, sigma_px: float, tid0: int, group0: int, trunc_gain: float=0.0) -> list:
    out = []
    for n, d in enumerate(dots):
        xy = np.asarray(d['xy'], dtype=np.float64)
        ok = np.all(np.isfinite(xy), axis=1)
        if not ok.any():
            continue
        C = xy.shape[0]
        sig = np.full((C, 2), float(sigma_px))
        if float(trunc_gain) > 0 and d.get('ws') is not None:
            ws = np.asarray(d['ws'], dtype=np.float64).reshape(C)
            sig = np.hypot(sig, float(trunc_gain) * np.where(np.isfinite(ws), ws, 0.0)[:, None])
        out.append(TK.Token(tid=tid0 + len(out), set_id=set_id, shot='infocus', source=str(d['roi']), dz_cmd=0.0, group=int(group0 + n), ink_keys=[f'e{int(d['eid'])}'], m=xy, sigma=sig, mass=np.ones(C), paper=np.ones(C), margin_px=0.0, n_px=0, b=1, ok=ok))
    return out

def geometry_stage(bundles: Sequence[Any], spec: Mapping, fno: float, cfg: Mapping, log: Callable, stg: _Stages) -> dict:
    from lensrestore.engine.estimation.v1.estimate_v1 import make_mapper, run_tokens
    t = time.time()
    sensor = default_sensor()
    pitch = float(bundles[0].sensor.get('pixel_pitch_um') or sensor.pixel_pitch_um)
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
    stg.mark('load_views', t)
    t = time.time()
    allviews = [v for s in S.values() for v in s['views']]
    samples = RF.flat_samples(allviews)
    ri, rinfo = RF.fit_ri(samples, sensor_centre(sensor))
    prev = {sid: [v for v in s['views'] if v.kind == 'preview'] for sid, s in S.items()}
    with_prev = {sid: S[sid]['inks'] for sid in S if prev[sid]}
    if not with_prev:
        raise ValueError('no capture set with an in-focus preview (bootstrap needs one)')
    ref = BV.reference_set(with_prev)
    g_ref, rep_ref = BV.bootstrap_reference(prev[ref][0], S[ref]['inks'], S[ref]['framing'], spec=spec, pitch_um=pitch, log=log)
    guesses, boots = ({ref: g_ref}, {ref: rep_ref})
    for sid in S:
        if sid == ref:
            continue
        if not prev[sid]:
            guesses[sid], boots[sid] = (g_ref, {'note': 'no preview: reference map used'})
            continue
        try:
            guesses[sid], boots[sid] = BV.bootstrap_follow(prev[sid][0], S[sid]['inks'], S[sid]['framing'], g_ref, log=log)
        except Exception as ex:
            guesses[sid], boots[sid] = (g_ref, {'error': f'{type(ex).__name__}: {ex}'[:200]})
    stg.mark('ri_bootstrap', t)
    u_ref = float(S[ref]['framing']['half_diag_tan'])
    tcfg, tcinfo = _token_config(fno, pitch, dot_gap_px(S[ref]['inks'], lambda xy: g_ref.map_cu(xy, 0.0)))
    layouts = {sid: s['b'].layout for sid, s in S.items()}
    inks_all = {sid: (s['inks'], s['iinfo']) for sid, s in S.items()}
    views_all = {sid: s['views'] for sid, s in S.items()}
    fr_all = {sid: s['framing'] for sid, s in S.items()}
    inks_by_set = {sid: s['inks'] for sid, s in S.items()}
    kind_of = {sid: {k.key: k.kind for k in s['inks']} for sid, s in S.items()}

    def keep_tokens(toks: list) -> list:
        out = [t_ for t_ in toks if not all((kind_of[t_.set_id].get(k) == 'micro_dot' for k in t_.ink_keys))]
        for i, t_ in enumerate(out):
            t_.tid = i
        return out
    t = time.time()
    toks, tinfo = run_tokens(views_all, layouts, inks_all, lambda s, xy, dz: guesses[s].map_cu(xy, dz), fno=fno, pitch_um=pitch, tcfg=tcfg, log=log)
    toks = keep_tokens(toks)
    stg.mark('tokens1', t)
    if len(toks) < 30:
        raise ValueError(f'only {len(toks)} geometry tokens (need at least 30)')
    scfg = G3.SolveConfig(loss=str(cfg['geometry_loss']), reject_k=float(cfg['geometry_reject_k']), reject_floor_px=float(cfg['geometry_reject_floor_px']), accept_rms_px=float(cfg['geometry_accept_rms_px']), max_reject_frac=float(cfg['geometry_max_reject_frac']), agree_px=float(cfg['geometry_agree_px']))
    stage_cfg = StageConfig(cv_holdout=float(cfg['cv_holdout']), extrap=str(cfg['extrap']), try_p=bool(cfg['geometry_try_p']), solve=scfg)
    T_ref = float(S[ref]['framing']['half_diag_tan'])

    def starts_fn(m: G3.ModelV3) -> list:
        return [('bootstrap', G3.theta_from_guess(m, g_ref, float(rep_ref['w_fit_max'])))] + G3.framing_starts(m, T_ref, distortions=(0.0,))
    mk = dict(u_ref=u_ref, spec=spec, ri=ri, sensor=sensor, starts_fn=starts_fn, cfg=stage_cfg, log=log)
    t = time.time()
    resA = run_geometry(toks, inks_by_set, fr_all, light=True, name='learn_v3_passA', **dict(mk, starts_fn=lambda m: starts_fn(m)[:1]))
    stg.mark('geometry_A', t)
    if resA.state is None:
        return {'state': None, 'converged': False, 'micro_pose': None, 'diag': {'fit': resA.report, 'bootstrap': boots, 'u_ref': u_ref, 'ri': rinfo['report'], 'token_info': tinfo, 'n_tokens': len(toks), 'sets': sorted(S)}}
    t = time.time()
    mapper = make_mapper(resA.model, resA.theta, resA.state, fallback=lambda s, xy, dz: guesses[s].map_cu(xy, dz))
    toks2, tinfo2 = run_tokens(views_all, layouts, inks_all, mapper, fno=fno, pitch_um=pitch, tcfg=tcfg, log=log)
    toks2 = keep_tokens(toks2)
    stg.mark('tokens2', t)
    micro = find_micro_bundle([s['b'] for s in S.values()])
    minfo: dict = {'used_as_tokens': False}
    micro_pose = None
    if micro is not None:
        t = time.time()
        try:
            pose, dots, minfo = micro_pose_and_dots(micro, resA.state, hp=int(cfg['patch_half_px']), log=log)
            micro_pose = pose.to_json()
            minfo['used_as_tokens'] = False
            if bool(cfg['micro_dot_tokens']):
                dt_ = dot_tokens(dots, micro.chart_id, float(cfg['micro_dot_sigma_px']), len(toks2), 1 + max([t_.group for t_ in toks2 if t_.set_id == micro.chart_id] or [0]) + 100000, trunc_gain=float(cfg['micro_dot_trunc_gain']))
                if len(dt_) >= 20:
                    toks2 = toks2 + dt_
                    for i, t_ in enumerate(toks2):
                        t_.tid = i
                    sg_ = np.concatenate([t_.sigma[t_.ok, 0] for t_ in dt_])
                    minfo.update({'used_as_tokens': True, 'n_dot_tokens': len(dt_), 'sigma_px': float(cfg['micro_dot_sigma_px']), 'trunc_gain': float(cfg['micro_dot_trunc_gain']), 'token_sigma_px': {'min': float(sg_.min()), 'median': float(np.median(sg_)), 'max': float(sg_.max())}})
        except Exception as ex:
            minfo = {'used_as_tokens': False, 'error': f'{type(ex).__name__}: {ex}'[:300]}
            log(f'[learn_v3] micro-dot pose / tokens failed: {minfo['error']}')
        stg.mark('micro_dot_tokens', t)
    t = time.time()
    res = run_geometry(toks2, inks_by_set, fr_all, warm=(resA.model, resA.theta), name='learn_v3_geometry', **mk)
    stg.mark('geometry_B', t)
    mb, th, fin = (res.model, res.theta, res.fit)
    if minfo.get('used_as_tokens') and res.state is not None:
        try:
            rr = np.linspace(0.05, 0.97, 24)
            az = np.linspace(0, 2 * np.pi, 16, endpoint=False)
            pts = np.array([res.state.geometry.cx_px, res.state.geometry.cy_px]) + (2500.0 * rr[:, None, None] * np.stack([np.cos(az), np.sin(az)], -1)[None]).reshape(-1, 2)
            inside = (pts[:, 0] > 0) & (pts[:, 0] < 3999) & (pts[:, 1] > 0) & (pts[:, 1] < 2999)
            g = min(1, res.state.n_channels - 1)
            u = res.state.geometry_inverse(g, pts[inside])
            dd = np.hypot(*(resA.state.geometry_map(g, u) - pts[inside]).T)
            rq = np.repeat(rr, len(az))[inside]
            minfo['map_change_vs_pass_A_px'] = {'rms': float(np.sqrt(np.mean(dd ** 2))), 'max': float(dd.max()), 'max_inside_r0p9': float(dd[rq < 0.9].max()) if (rq < 0.9).any() else None, 'note': 'pass A = light fit without the dot tokens (same data otherwise)'}
        except Exception as ex:
            minfo['map_change_vs_pass_A_px'] = {'error': f'{type(ex).__name__}: {ex}'[:160]}
    t = time.time()
    cx, cy = (float(v) for v in th[mb.sl['axis']])
    ri2, rinfo2 = RF.fit_ri(samples, [cx, cy])
    stg.mark('ri_final', t)
    st = res.state
    tx, ty = res.report['tilt_deg']
    if st is not None:
        st.ri = ri2
        st.ri.norm = st._ri_norm()
        st.misalignment.provenance = {'tilt': 'geometry_cra', 'tilt_geom_deg': [tx, ty], 'tilt_focus_deg': None, 'disagreement_deg': None}
        ts = None
        if fin.cov is not None and 'tilt' in mb.sl:
            ts = np.sqrt(np.maximum(np.diag(fin.cov)[mb.sl['tilt']], 0.0))
        ri_cov = np.stack(rinfo2['cov']) if rinfo2.get('cov') is not None else None
        st.uncertainty = UncertaintyV2(geometry_param_names=mb.names(), geometry_cov=fin.cov, ri_cov=ri_cov, tilt_sigma_deg=ts, notes='learn_v3: linearised robust LSQ covariance scaled by the misfit')
        keep = {k: spec[k] for k in (*FNO_KEYS, 'pixel_pitch_um') if spec.get(k) is not None}
        if mb.kind == 'cra_spec' and mb.cra is not None:
            keep['cra_table'] = mb.cra
        st.spec = keep
        st.validate()
        if micro is not None and minfo.get('used_as_tokens') and (micro.chart_id in res.report['set_poses']):
            micro_pose = dict(res.report['set_poses'][micro.chart_id])
            minfo['pose_final'] = micro_pose
        elif micro is not None and micro_pose is not None:
            try:
                _, dots2, mi2 = micro_pose_and_dots(micro, st, hp=int(cfg['patch_half_px']), log=log)
                micro_pose = mi2['pose']
                minfo['pose_final'] = mi2['pose']
                minfo['fit_dots_final'] = mi2.get('fit_dots')
                del dots2
            except Exception as ex:
                minfo['pose_final_error'] = f'{type(ex).__name__}: {ex}'[:200]
    tok_json = []
    if cfg['export_tokens']:
        resid = np.full((len(mb.d.tokens), 3, 2), np.nan)
        rej = set(fin.rejected_tokens)
        for k, (ti, c) in enumerate(zip(mb.d.tok, mb.d.ch)):
            resid[ti, c] = fin.resid[k]
        worst = np.argsort(-np.nan_to_num(np.nanmax(np.abs(resid), axis=(1, 2)), nan=0.0))
        for ti in worst[:MAX_EXPORT_TOKENS]:
            j = mb.d.tokens[int(ti)].to_json(resid[int(ti)])
            j['rejected'] = int(ti) in rej
            tok_json.append(j)
    fx = float(st.plate_scale_px) if st is not None else None
    efl_hint = spec.get('efl_mm')
    diag = {'fit': res.report, 'geometry_converged': bool(res.converged), 'pass_A': {k: resA.report.get(k) for k in ('converged', 'why_not', 'rms_px', 'n_rejected_tokens', 'starts', 'seconds')}, 'bootstrap': {sid: {k: r.get(k) for k in ('c', 'psi_deg', 'a', 'w_fit_max', 'slope_over_rho_max', 'scale_vs_ref', 'ring1', 'passes', 'error', 'note') if k in r} for sid, r in boots.items()}, 'bootstrap_reference': ref, 'u_ref': u_ref, 'u_ref_source': f'public framing half_diag_tan of {ref!r}', 'framing_tan': {sid: float(f['half_diag_tan']) for sid, f in fr_all.items()}, 'sets': sorted(S), 'n_tokens': len(mb.d.tokens), 'n_rows': int(len(mb.d.tok)), 'token_info': {sid: {k: v for k, v in i.items() if k != 'views'} for sid, i in tinfo2.items()}, 'token_margin': tcinfo, 'micro_dot': minfo, 'ri': rinfo2['report'], 'tokens': tok_json, 'plate_scale_px_per_tan': fx, 'hint_efl_check': None if not (efl_hint and fx) else {'hint_efl_mm': float(efl_hint), 'fitted_efl_mm': fx * pitch * 0.001, 'ratio': fx * pitch * 0.001 / float(efl_hint), 'note': 'diagnostic only: the hint focal length is not used'}}
    del samples, allviews
    gc.collect()
    return {'state': st, 'converged': bool(res.converged), 'diag': diag, 'micro_pose': micro_pose}

def estimate_v3_from_bundles(bundles: Sequence[Any], design_hint: Optional[Mapping], cfg: Mapping, log: Optional[Callable]=None, t_start: Optional[float]=None):
    log = log or (lambda m: print(m, flush=True))
    t_all = time.time() if t_start is None else float(t_start)
    deadline = t_all + float(cfg['time_budget_s'])
    stg = _Stages(log)
    units = sorted({(b.unit.get('design'), str(b.unit.get('tag'))) for b in bundles})
    if len(units) != 1:
        raise ValueError(f'capture sets of different lens units: {units}')
    design = str(units[0][0])
    failures: list = []
    diag: dict = {'status': None, 'model_name': 'v3', 'version': V3_VERSION, 'contract': 'LensState v2', 'tier': int(cfg['tier']), 'unit': {'design': design, 'tag': units[0][1]}, 'config': _jsonable(cfg), 'failures': failures, 'geometry_converged': False, 'usable': {'geometry': False, 'ri': False, 'psf': False}, 'resume': {'resumable': False}, 'integrity': {'reader': 'lensrestore.engine.data.capture_io (public)', 'ground_truth_files_opened': 0, 'gt_leaks_in_inputs': []}, 'capture_sets': [str(b.manifest.get('capture_id')) for b in bundles]}

    def finish(state, codes):
        status = ST.worst(codes) if codes else ST.OK
        diag['status'] = status
        diag['stage_seconds'], diag['stage_rss_gb'] = (stg.times, stg.rss)
        diag['seconds'] = round(time.time() - t_all, 2)
        if state is not None:
            state.provenance = dict(state.provenance, learn_model='v3', learn_status=status, geometry_converged=bool(diag['geometry_converged']), psf_valid=bool(diag['usable']['psf']))
            state.notes = f'lens learning v3 ({V3_VERSION}); status {status}; PSF block {state.provenance.get('psf_source')}'.strip()
            state.validate()
        clean = _jsonable(diag)
        diag.clear()
        diag.update(clean)
        log(f'[learn_v3] status {status} ({diag['seconds']} s)')
        if bool(cfg['strict']) and status not in (ST.OK,):
            raise ST.LEARNv3Error(status, diag, state)
        return (state, diag)
    hint = design_hint
    if hint is None:
        try:
            from lensrestore.engine.estimation.run import design_hint_from_zoo
            hint = design_hint_from_zoo(design, int(cfg['tier']))
            diag['hint_source'] = 'design registry'
        except Exception as ex:
            diag['hint_source'] = f'none ({type(ex).__name__}: {ex})'[:200]
            hint = None
    else:
        diag['hint_source'] = 'caller'
    spec, fno, problem, hinfo = check_hint(hint)
    diag['hint'] = hinfo
    if problem:
        failures.append({'code': ST.FAIL_HINT, 'message': problem})
        return finish(None, [ST.FAIL_HINT])
    hinfo.update({'has_cra_table': GF.spec_cra_table(spec) is not None, 'has_cra_max_deg': spec.get('cra_max_deg') is not None, 'efl_mm_given': spec.get('efl_mm') is not None})
    micro = find_micro_bundle(bundles)
    tf_problem = None
    if micro is None:
        tf_problem = 'no capture set with micro-dot panels (through-focus PSF block impossible)'
    else:
        try:
            pl = DV.chart_planes(micro.manifest)
            TF.check_planes(pl, int(cfg['psf_min_planes']))
            diag['planes'] = [{'shot_id': p['shot_id'], 'dz_um': p['dz_um']} for p in pl]
            afn = (micro.manifest.get('af') or {}).get('fno_working_nominal')
            if afn:
                diag['hint']['capture_af_fno_working_nominal'] = float(afn)
                diag['hint']['fno_ratio_hint_over_capture'] = float(fno) / float(afn)
                diag['hint']['fno_mismatch_above_3_percent'] = bool(abs(float(fno) / float(afn) - 1.0) > 0.03)
        except TF.ThroughFocusMissing as ex:
            tf_problem = str(ex)
    cdir, ppath = (None, None)
    if bool(cfg['cache']):
        gkey, pkey = cache_keys(bundles, spec, cfg)
        base = Path(cfg['cache_dir']) if cfg.get('cache_dir') else CACHE_ROOT / f'{design}__{units[0][1]}'
        cdir = base / gkey
        ppath = cdir / f'panels_{pkey}.json'
        diag['resume'].update({'cache_dir': str(cdir), 'geometry_key': gkey, 'psf_key': pkey})
    geo = None
    gpath = None if cdir is None else cdir / 'geometry.json'
    if gpath is not None and gpath.exists():
        try:
            doc = json.loads(gpath.read_text(encoding='utf-8'))
            if doc.get('version') == V3_VERSION:
                st0 = None if doc.get('state') is None else LensStateV2.from_dict(doc['state'])
                geo = {'state': st0, 'converged': bool(doc['converged']), 'diag': doc['diag'], 'micro_pose': doc.get('micro_pose')}
                diag['resume']['geometry_from_cache'] = True
                log(f'[learn_v3] geometry / shading stage read from the cache ({gpath})')
        except Exception as ex:
            log(f'[learn_v3] cache entry unreadable ({type(ex).__name__}: {ex}); recomputing')
            geo = None
    if geo is None:
        diag['resume']['geometry_from_cache'] = False
        try:
            geo = geometry_stage(bundles, spec, fno, cfg, log, stg)
        except ValueError as ex:
            code = ST.FAIL_NO_SETS if 'no usable learn_set' in str(ex) or 'no capture set with' in str(ex) else ST.FAIL_GEOMETRY
            failures.append({'code': code, 'message': f'{type(ex).__name__}: {ex}'[:400]})
            return finish(None, [code])
        if gpath is not None and geo['state'] is not None:
            _write_json(gpath, {'version': V3_VERSION, 'state': geo['state'].to_dict(), 'converged': geo['converged'], 'diag': _jsonable(geo['diag']), 'micro_pose': geo['micro_pose']})
    gd = geo['diag']
    diag.update({k: gd.get(k) for k in gd})
    rep = gd.get('fit') or {}
    diag['geometry_converged'] = bool(geo['converged'])
    for k in ('cv', 'cv_selected', 'extrap', 'set_poses', 'tilt_deg'):
        diag[k] = rep.get(k)
    st = geo['state']
    codes: list = []
    if st is None:
        failures.append({'code': ST.FAIL_GEOMETRY, 'message': f'no valid geometry state: {rep.get('why_not')}'})
        return finish(None, [ST.FAIL_GEOMETRY])
    if not geo['converged']:
        failures.append({'code': ST.FAIL_GEOMETRY, 'message': f'geometry not converged: {rep.get('why_not')}'})
        codes.append(ST.FAIL_GEOMETRY)
    diag['usable']['geometry'] = bool(geo['converged'])
    diag['usable']['ri'] = True
    t = time.time()
    tmpl, pinfo = TF.make_template(st, fno, clip_lo=float(cfg['pupil_clip_lo']), clip_hi=float(cfg['pupil_clip_hi']))
    psf_diag: dict = {'method': 'radial_v3', 'version': TF.PSF_V3_VERSION, 'fno': float(fno), 'pupil_law': pinfo, 'defocus_law': str(cfg['tf_defocus_law']), 'focus_anchor': str(cfg['psf_focus_anchor']), 'inband_tilt': str(cfg['psf_inband_tilt']), 'status': 'not_run'}
    diag['psf'] = psf_diag
    st = copy.copy(st)
    st.psf = tmpl.psf
    prov = {'producer': 'learn_v1', 'lossy': False, 'design': design, 'tier': int(cfg['tier']), 'psf_source': 'learn_v3:template_only(diffraction_limited, etendue pupil)', 'tilt_kind': rep.get('tilt_kind'), 'cv_selected': rep.get('cv_selected'), 'capture_sets': sorted(gd.get('sets') or [])}
    st.provenance = prov
    stg.mark('psf_template', t)
    if not bool(cfg['psf']):
        psf_diag['status'] = 'disabled by config'
        codes.append(ST.GEOMETRY_ONLY)
        return finish(st, codes)
    if tf_problem:
        failures.append({'code': ST.FAIL_TF_MISSING, 'message': tf_problem})
        psf_diag['status'] = 'through_focus_missing'
        codes.append(ST.FAIL_TF_MISSING)
        return finish(st, codes)
    if not geo['converged'] and (not bool(cfg['psf_on_failed_geometry'])):
        psf_diag['status'] = 'skipped: geometry not converged'
        failures.append({'code': ST.FAIL_PSF, 'message': 'PSF block not run because the geometry did not converge'})
        codes.append(ST.FAIL_PSF)
        return finish(st, codes)
    t = time.time()
    try:
        mp = geo.get('micro_pose')
        if mp is None:
            pose, _, mi = micro_pose_and_dots(micro, tmpl, hp=int(cfg['patch_half_px']), log=log)
            psf_diag['pose_info'] = mi
        else:
            pose = DV.Pose(float(mp['scale']), float(mp['roll_deg']), tuple((float(v) for v in mp['offset_u'])))
        psf_diag['pose'] = pose.to_json()
        fcfg = TF.FitConfig(nfev=int(cfg['psf_nfev']), nfev_screen=int(cfg['psf_nfev_screen']), shift_sigma_focus_px=float(cfg['psf_shift_sigma_focus_px']), shift_sigma_tf_px=float(cfg['psf_shift_sigma_tf_px']), keep=int(cfg['psf_starts_keep']), bound=float(cfg['psf_zernike_bound']), half_px=int(cfg['psf_half_px']), hp=int(cfg['patch_half_px']), n_pupil=int(cfg['psf_n_pupil']), min_q=float(cfg['psf_min_q']), law=str(cfg['tf_defocus_law']), focus_anchor=str(cfg['psf_focus_anchor']), focus_pin_sigma_px=float(cfg['psf_focus_pin_sigma_px']), ref_half_px=int(cfg['psf_ref_half_px']), inband=str(cfg['psf_inband_tilt']), ib_sigma_chain=float(cfg['psf_inband_chain_sigma']), ib_two_signs=bool(cfg['psf_inband_two_signs']), ib_sign=str(cfg['psf_inband_sign']))
        cache = TF.PanelCache(ppath)
        res = TF.run_stage(tmpl, micro, pose, cfg=fcfg, max_panels=int(cfg['max_panels']), min_dots=int(cfg['min_panel_dots']), dots_per_panel=int(cfg['dots_per_panel']), min_planes=int(cfg['psf_min_planes']), cache=cache, deadline=deadline, est_panel_s=float(cfg['psf_panel_seconds_guess']), log=log)
    except TF.ThroughFocusMissing as ex:
        failures.append({'code': ST.FAIL_TF_MISSING, 'message': str(ex)[:400]})
        psf_diag['status'] = 'through_focus_missing'
        codes.append(ST.FAIL_TF_MISSING)
        stg.mark('psf_fit', t)
        return finish(st, codes)
    except Exception as ex:
        import traceback
        failures.append({'code': ST.FAIL_PSF, 'message': f'{type(ex).__name__}: {ex}'[:400], 'trace': traceback.format_exc(limit=6)[-1500:]})
        psf_diag['status'] = 'failed'
        codes.append(ST.FAIL_PSF)
        stg.mark('psf_fit', t)
        return finish(st, codes)
    stg.mark('psf_fit', t)
    rows = res['rows']
    psf_diag.update({'planes': res['planes'], 'select': res['select'], 'selected': res['selected'], 'pending': res['pending'], 'n_panels_done': len(rows), 'n_from_cache': res['n_from_cache'], 't_panels_s': res['t_panels_s'], 'block': res['block_info'], 'panels': {k: {kk: v[kk] for kk in ('r', 'p', 'rms', 'amp', 'start', 'at_bound', 'lsq_converged', 'z5sign_data', 'z5sign_fit', 'nfev', 'seconds', 'S', 'pupil_scale', 'x', 'per_plane', 'n_dots', 'shift_px', 'shift_minus_measured_px', 'shift_measured_px', 'focus_anchor', 'ref_minus_fit_centroid_px', 'S_ref', 'ref_half_px', 'info', 'ib', 'inband') if kk in v} for k, v in rows.items()}})
    bc = []
    for k, v in rows.items():
        tc = (v.get('info') or {}).get('tan_chi')
        if tc and v['r'] > 0.25:
            prof = [float(tmpl.tilt_t(c, np.array([v['r']]))[0]) for c in range(len(tc))]
            bc.append({'roi': k, 'r': v['r'], 'tan_chi_measured': [float(t_) for t_ in tc], 'tilt_profile_t': prof})
    if bc:
        ratio = [m_ / p_ for b_ in bc for m_, p_ in zip(b_['tan_chi_measured'], b_['tilt_profile_t']) if abs(p_) > 0.001]
        med = float(np.median(ratio)) if ratio else None
        psf_diag['breathing_check'] = {'panels': bc, 'median_measured_over_profile': med, 'profile_off_by_more_than_20_percent': bool(med is not None and (not 0.8 <= med <= 1.25)), 'note': 'the tilt angles of the state scale with 1 / (this ratio) when the profile came from a prior (no CRA table in the hint); the centroid map itself (tilt x profile) is fitted and not affected'}
    if res['block'] is not None:
        st.psf = res['block']
        st.provenance = dict(prov, psf_source=f'learn_v3:psf({len(rows)} panels{('' if res['complete'] else ', INCOMPLETE')})')
    if not res['complete']:
        psf_diag['status'] = 'partial'
        diag['resume'].update({'resumable': cdir is not None, 'pending_panels': res['pending'], 'done_panels': sorted(rows), 'how': 'call again with the same capture sets, hint and config (same cache_dir): the geometry stage and the finished panels are reused'})
        failures.append({'code': ST.PARTIAL_PSF, 'message': f'{len(res['pending'])} of {len(res['selected'])} panels not fitted within the time budget'})
        codes.append(ST.PARTIAL_PSF)
        return finish(st, codes)
    if not rows:
        failures.append({'code': ST.FAIL_PSF, 'message': 'no panel was fitted'})
        psf_diag['status'] = 'failed'
        codes.append(ST.FAIL_PSF)
        return finish(st, codes)
    psf_diag['status'] = 'ok'
    diag['usable']['psf'] = ST.FAIL_GEOMETRY not in codes
    return finish(st, codes)

def estimate_v3_from_captures(capture_dirs: Sequence[Any], design_hint: Optional[Mapping]=None, config: Optional[Mapping]=None, log: Optional[Callable]=None):
    from lensrestore.engine.estimation import io_capture as IO
    from lensrestore.engine.estimation.v3 import validate_config
    t0 = time.time()
    cfg = validate_config(config)
    if not capture_dirs:
        raise ValueError('estimate_v3_from_captures needs at least one capture set')
    bundles = IO.load_capture_sets(capture_dirs, purpose='eval')
    return estimate_v3_from_bundles(bundles, design_hint, cfg, log, t_start=t0)
