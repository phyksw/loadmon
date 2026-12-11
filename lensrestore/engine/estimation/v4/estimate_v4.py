from __future__ import annotations
import copy
import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.core.lens_state_v2 import LensStateV2
from lensrestore.engine.core.manifest import PROJECT_ROOT
from lensrestore.engine.estimation.psf_quick import dots_v3 as DV
from lensrestore.engine.estimation.psf_quick import tf_v3 as TF
from lensrestore.engine.estimation.psf_quick import tf_v4 as T4
from lensrestore.engine.estimation.v3 import estimate_v3 as E3
from lensrestore.engine.estimation.v3 import status as ST
V4_VERSION = 'learn_v4/2'
DEGRADED_INFOCUS = 'degraded:infocus_sample_missing'

def worst_v4(codes) -> str:
    s = ST.worst(codes)
    if s == ST.OK and DEGRADED_INFOCUS in set(codes):
        return DEGRADED_INFOCUS
    return s
CACHE_ROOT = PROJECT_ROOT / 'work' / 'cache' / 'learn_v4'
PSF_V4_CFG_KEYS = ('min_panel_dots', 'dots_per_panel', 'psf_min_planes', 'psf_shift_sigma_tf_px', 'psf_half_px', 'patch_half_px', 'psf_n_pupil', 'psf_min_q', 'tf_defocus_law', 'pupil_clip_lo', 'pupil_clip_hi', 'psf_focus_pin_sigma_px', 'psf_ref_half_px', 'psf_form', 'psf_asbuilt', 'psf_k', 'psf_axis_r', 'psf_focus_position', 'psf_cofit_gain', 'psf_cofit_floor_px', 'psf_breathing', 'psf_continuity_mu', 'psf_continuity_scale', 'psf_max_iter', 'psf_tol', 'psf_panels_per_group', 'psf_group_gap')

def psf_key(bundles: Sequence[Any], gkey: str, cfg: Mapping) -> str:
    shots = []
    for b in sorted(bundles, key=lambda b_: str(b_.manifest.get('capture_id'))):
        shots.append([[s.get('shot_id'), s.get('dz_um'), len(s.get('files', {}))] for s in b.manifest.get('shots', [])])
    doc = {'v': T4.PSF_V4_VERSION, 'driver': V4_VERSION, 'geo': gkey, 'shots': shots, 'cfg': {k: cfg[k] for k in PSF_V4_CFG_KEYS}}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()[:20]

def fit_config(cfg: Mapping) -> T4.FitConfigV4:
    return T4.FitConfigV4(form=str(cfg['psf_form']), asbuilt=bool(cfg['psf_asbuilt']), axis_r=float(cfg['psf_axis_r']), focus=str(cfg['psf_focus_position']), focus_pin_sigma_px=float(cfg['psf_focus_pin_sigma_px']), cofit_gain=float(cfg['psf_cofit_gain']), cofit_floor_px=float(cfg['psf_cofit_floor_px']), breathing=str(cfg['psf_breathing']), shift_sigma_tf_px=float(cfg['psf_shift_sigma_tf_px']), continuity_mu=float(cfg['psf_continuity_mu']), continuity_scale=float(cfg['psf_continuity_scale']), max_iter=int(cfg['psf_max_iter']), tol=float(cfg['psf_tol']), half_px=int(cfg['psf_half_px']), hp=int(cfg['patch_half_px']), n_pupil=int(cfg['psf_n_pupil']), min_q=float(cfg['psf_min_q']), law=str(cfg['tf_defocus_law']), ref_half_px=int(cfg['psf_ref_half_px']), slope_fd_floor=float(cfg['psf_slope_fd_floor']))

def estimate_v4_from_bundles(bundles: Sequence[Any], design_hint: Optional[Mapping], cfg: Mapping, log: Optional[Callable]=None, t_start: Optional[float]=None):
    log = log or (lambda m: print(m, flush=True))
    t_all = time.time() if t_start is None else float(t_start)
    deadline = t_all + float(cfg['time_budget_s'])
    stg = E3._Stages(log)
    units = sorted({(b.unit.get('design'), str(b.unit.get('tag'))) for b in bundles})
    if len(units) != 1:
        raise ValueError(f'capture sets of different lens units: {units}')
    design = str(units[0][0])
    failures: list = []
    diag: dict = {'status': None, 'model_name': 'v4', 'version': V4_VERSION, 'psf_learner': T4.PSF_V4_VERSION, 'contract': 'LensState v2', 'tier': int(cfg['tier']), 'unit': {'design': design, 'tag': units[0][1]}, 'config': E3._jsonable(cfg), 'failures': failures, 'geometry_converged': False, 'usable': {'geometry': False, 'ri': False, 'psf': False}, 'resume': {'resumable': False}, 'integrity': {'reader': 'lensrestore.engine.data.capture_io (public)', 'ground_truth_files_opened': 0, 'gt_leaks_in_inputs': []}, 'capture_sets': [str(b.manifest.get('capture_id')) for b in bundles]}

    def finish(state, codes):
        status = worst_v4(codes) if codes else ST.OK
        diag['status'] = status
        diag['stage_seconds'], diag['stage_rss_gb'] = (stg.times, stg.rss)
        diag['seconds'] = round(time.time() - t_all, 2)
        if state is not None:
            state.provenance = dict(state.provenance, learn_model='v4', learn_status=status, geometry_converged=bool(diag['geometry_converged']), psf_valid=bool(diag['usable']['psf']))
            state.notes = f'lens learning v4 ({V4_VERSION}, PSF {T4.PSF_V4_VERSION}); status {status}; PSF block {state.provenance.get('psf_source')}'.strip()
            state.validate()
        clean = E3._jsonable(diag)
        diag.clear()
        diag.update(clean)
        log(f'[learn_v4] status {status} ({diag['seconds']} s)')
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
    spec, fno, problem, hinfo = E3.check_hint(hint)
    diag['hint'] = hinfo
    if problem:
        failures.append({'code': ST.FAIL_HINT, 'message': problem})
        return finish(None, [ST.FAIL_HINT])
    micro = E3.find_micro_bundle(bundles)
    tf_problem = None
    if micro is None:
        tf_problem = 'no capture set with micro-dot panels (through-focus PSF block impossible)'
    else:
        try:
            pl = DV.chart_planes(micro.manifest)
            TF.check_planes(pl, int(cfg['psf_min_planes']))
            diag['planes'] = [{'shot_id': p['shot_id'], 'dz_um': p['dz_um']} for p in pl]
        except TF.ThroughFocusMissing as ex:
            tf_problem = str(ex)
    cdir, gpath, cpath = (None, None, None)
    if bool(cfg['cache']):
        gkey, _ = E3.cache_keys(bundles, spec, cfg)
        pkey = psf_key(bundles, gkey, cfg)
        base = Path(cfg['cache_dir']) if cfg.get('cache_dir') else CACHE_ROOT / f'{design}__{units[0][1]}'
        cdir = base / gkey
        gpath = cdir / 'geometry.json'
        cpath = cdir / f'groups_{pkey}.json'
        diag['resume'].update({'cache_dir': str(cdir), 'geometry_key': gkey, 'psf_key': pkey})
        src = cfg.get('geometry_cache_from')
        if not gpath.exists() and src:
            sp = Path(src) / gkey / 'geometry.json'
            if sp.exists():
                cdir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(sp, gpath)
                diag['resume']['geometry_copied_from'] = str(sp)
                log(f'[learn_v4] geometry stage of the same key copied from {sp}')
    geo = None
    if gpath is not None and gpath.exists():
        try:
            doc = json.loads(gpath.read_text(encoding='utf-8'))
            if doc.get('version') == E3.V3_VERSION:
                st0 = None if doc.get('state') is None else LensStateV2.from_dict(doc['state'])
                geo = {'state': st0, 'converged': bool(doc['converged']), 'diag': doc['diag'], 'micro_pose': doc.get('micro_pose')}
                diag['resume']['geometry_from_cache'] = True
                log(f'[learn_v4] geometry / shading stage read from the cache ({gpath})')
        except Exception as ex:
            log(f'[learn_v4] cache entry unreadable ({type(ex).__name__}: {ex}); recomputing')
            geo = None
    if geo is None:
        diag['resume']['geometry_from_cache'] = False
        try:
            geo = E3.geometry_stage(bundles, spec, fno, cfg, log, stg)
        except ValueError as ex:
            code = ST.FAIL_NO_SETS if 'no usable learn_set' in str(ex) or 'no capture set with' in str(ex) else ST.FAIL_GEOMETRY
            failures.append({'code': code, 'message': f'{type(ex).__name__}: {ex}'[:400]})
            return finish(None, [code])
        if gpath is not None and geo['state'] is not None:
            E3._write_json(gpath, {'version': E3.V3_VERSION, 'state': geo['state'].to_dict(), 'converged': geo['converged'], 'diag': E3._jsonable(geo['diag']), 'micro_pose': geo['micro_pose']})
    gd = geo['diag']
    diag.update({k: gd.get(k) for k in gd})
    rep = gd.get('fit') or {}
    diag['geometry_converged'] = bool(geo['converged'])
    for k in ('cv', 'cv_selected', 'extrap', 'set_poses', 'tilt_deg'):
        diag[k] = rep.get(k)
    st_geo = geo['state']
    codes: list = []
    if st_geo is None:
        failures.append({'code': ST.FAIL_GEOMETRY, 'message': f'no valid geometry state: {rep.get('why_not')}'})
        return finish(None, [ST.FAIL_GEOMETRY])
    if not geo['converged']:
        failures.append({'code': ST.FAIL_GEOMETRY, 'message': f'geometry not converged: {rep.get('why_not')}'})
        codes.append(ST.FAIL_GEOMETRY)
    diag['usable']['geometry'] = bool(geo['converged'])
    diag['usable']['ri'] = True
    t = time.time()
    tmpl, pinfo = T4.template_k(st_geo, fno, int(cfg['psf_k']), clip_lo=float(cfg['pupil_clip_lo']), clip_hi=float(cfg['pupil_clip_hi']))
    psf_diag: dict = {'method': 'radial_v4', 'version': T4.PSF_V4_VERSION, 'fno': float(fno), 'pupil_law': pinfo, 'K': int(cfg['psf_k']), 'form': str(cfg['psf_form']), 'asbuilt': bool(cfg['psf_asbuilt']), 'defocus_law': str(cfg['tf_defocus_law']), 'focus_position': str(cfg['psf_focus_position']), 'breathing': str(cfg['psf_breathing']), 'field_interp': str(cfg['psf_field_interp']), 'slopes': str(cfg['psf_slopes']), 'status': 'not_run'}
    diag['psf'] = psf_diag
    st = copy.copy(st_geo)
    st.spectral = tmpl.spectral
    st.psf = tmpl.psf
    prov = {'producer': 'learn_v1', 'lossy': False, 'design': design, 'tier': int(cfg['tier']), 'psf_source': 'learn_v4:template_only(diffraction_limited, etendue pupil)', 'tilt_kind': rep.get('tilt_kind'), 'cv_selected': rep.get('cv_selected'), 'capture_sets': sorted(gd.get('sets') or [])}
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
            pose, _, mi = E3.micro_pose_and_dots(micro, tmpl, hp=int(cfg['patch_half_px']), log=log)
            psf_diag['pose_info'] = mi
        else:
            pose = DV.Pose(float(mp['scale']), float(mp['roll_deg']), tuple((float(v) for v in mp['offset_u'])))
        psf_diag['pose'] = pose.to_json()
        planes = DV.chart_planes(micro.manifest)
        prefer = TF.select_panels(DV.panels_of(micro.manifest, micro.layout), tmpl, planes, max_panels=6, min_dots=int(cfg['min_panel_dots']))[1]['priority']
        fcfg = fit_config(cfg)
        cache = T4.GroupCache(cpath, key=diag['resume'].get('psf_key', ''))
        bd_bundle, bd_pose = (None, None)
        bd_chart = str(cfg['psf_infocus_extra'])
        if bd_chart != 'off':
            cand = [b for b in bundles if str(getattr(b, 'chart_id', '')) == bd_chart]
            if cand:
                bd_bundle = cand[0]
                sp_ = (rep.get('set_poses') or {}).get(bd_bundle.chart_id)
                bd_pose = DV.Pose() if not sp_ else DV.Pose(float(sp_['scale']), float(sp_['roll_deg']), tuple((float(v) for v in sp_['offset_u'])))
        psf_diag['infocus_extra'] = {'requested': bd_chart, 'chart': bd_chart, 'found': bd_bundle is not None, 'fitted': None, 'pose': None if bd_pose is None else bd_pose.to_json()}
        res = T4.run_stage_v4(tmpl, st_geo, micro, pose, cfg=fcfg, min_dots=int(cfg['min_panel_dots']), dots_per_panel=int(cfg['dots_per_panel']), min_planes=int(cfg['psf_min_planes']), per_group=int(cfg['psf_panels_per_group']), prefer=prefer, cache=cache, deadline=deadline, est_group_s=float(cfg['psf_group_seconds_guess']), interp=str(cfg['psf_field_interp']), slopes=str(cfg['psf_slopes']), node_step=float(cfg['psf_node_step']), fd_floor=float(cfg['psf_slope_fd_floor']), gap=float(cfg['psf_group_gap']), bigdot_bundle=bd_bundle, bigdot_pose=bd_pose, log=log)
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
    groups = res['groups']
    keep = ('group', 'r', 'rois', 'panel_r', 'window_r', 'axis', 'cols', 'a42', 'amp', 'data_rms', 'rms_infocus', 'rms_defocus', 'status', 'iterations', 'start', 'seconds', 'n_psf', 'n_fun', 'n_jac', 'focus_shift_px', 'focus_shift_channel', 'focus_sigma_px', 'ws_px', 'tan_chi_measured', 'law', 'slope_dotspan', 'slope_dotspan_sd', 'dot_dr_span', 'breathing_max_px', 'sd_numbers', 'pupil_scale', 'per_item', 'continuity', 'start_costs', 'key', 'group_window_r', 'group_all_panels')
    psf_diag.update({'planes': res['planes'], 'select': res['select'], 'pending': res['pending'], 'n_groups_done': len(groups), 'n_from_cache': res['n_from_cache'], 't_groups_s': res['t_groups_s'], 'block': {k: v for k, v in res['block_info'].items() if k != 'numbers_at_nodes'}, 'breathing_profile': res['breathing'], 'ws_px': res['ws_px'], 'groups': [{k: g[k] for k in keep if k in g} for g in groups], 'bigdot': None if res.get('bigdot') is None else {k: res['bigdot'].get(k) for k in ('r', 'rois', 'panel_r', 'gap', 'windows', 'a42', 'a42_prior', 'amp', 'data_rms', 'status', 'iterations', 'seconds', 'per_item', 'key')}})
    if res['block'] is not None:
        st.psf = res['block']
        st.provenance = dict(prov, psf_source=f'learn_v4:psf({len(groups)} radius groups{('' if res['complete'] else ', INCOMPLETE')})')
    if not res['complete']:
        psf_diag['status'] = 'partial'
        diag['resume'].update({'resumable': cdir is not None, 'pending_groups': res['pending'], 'done_groups': [g['key'] for g in groups if 'key' in g], 'how': 'call again with the same capture sets, hint and config (same cache_dir)'})
        failures.append({'code': ST.PARTIAL_PSF, 'message': f'{len(res['pending'])} of {len(res['pending']) + len(groups)} radius groups not fitted within the time budget'})
        codes.append(ST.PARTIAL_PSF)
        return finish(st, codes)
    if not groups:
        failures.append({'code': ST.FAIL_PSF, 'message': 'no radius group was fitted'})
        psf_diag['status'] = 'failed'
        codes.append(ST.FAIL_PSF)
        return finish(st, codes)
    ie = psf_diag['infocus_extra']
    ie['fitted'] = res.get('bigdot') is not None
    if bd_chart != 'off' and (not ie['fitted']):
        why = res.get('bigdot_missing') or (f"no capture set of chart '{bd_chart}' among the inputs" if bd_bundle is None else 'not fitted')
        ie['why_not'] = why
        failures.append({'code': DEGRADED_INFOCUS, 'message': f"in-focus field sample ({bd_chart}) requested but not made: {why}.  The PSF block holds the radius groups only (weaker in the widest inner gap, near r 0.2-0.35); set psf_infocus_extra 'off' to accept that"})
        codes.append(DEGRADED_INFOCUS)
    psf_diag['status'] = 'ok'
    diag['usable']['psf'] = ST.FAIL_GEOMETRY not in codes
    return finish(st, codes)

def estimate_v4_from_captures(capture_dirs: Sequence[Any], design_hint: Optional[Mapping]=None, config: Optional[Mapping]=None, log: Optional[Callable]=None):
    from lensrestore.engine.estimation import io_capture as IO
    from lensrestore.engine.estimation.v4 import validate_config
    t0 = time.time()
    cfg = validate_config(config)
    if not capture_dirs:
        raise ValueError('estimate_v4_from_captures needs at least one capture set')
    bundles = IO.load_capture_sets(capture_dirs, purpose='eval')
    return estimate_v4_from_bundles(bundles, design_hint, cfg, log, t_start=t0)
