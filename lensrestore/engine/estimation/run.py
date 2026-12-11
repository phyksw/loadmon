from lensrestore.engine.core.manifest import _rel_to_root
import copy
import json
import math
import time
import traceback
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
import numpy as np
import torch
from lensrestore.engine.core.lens_state import LensState
from lensrestore.engine.core.manifest import PROJECT_ROOT
from lensrestore.engine.estimation import io_capture as IO
from lensrestore.engine.estimation.common import SymmetryPrior
from lensrestore.engine.estimation.estimate import EstimateConfig, estimate
DEFAULT_LEARN_CONFIG: dict[str, Any] = {'mode': 'hybrid', 'init': None, 'tier': None, 'chart': None, 'iters': 20, 'pr_iters': [40, 30], 'grid': [6, 8], 'psf_size': 21, 'symmetry': 'rotational', 'measure_sfr': True, 'max_pr_targets': 64, 'supersample': 4, 'noise': False, 'likelihood_noise': dict(IO.DEFAULT_LIKELIHOOD_NOISE), 'sensor_noise': None, 'allow_stale': False, 'fallback': True}
LIMITATIONS_V0 = ['one reduced preview only: the fine detail of the lens is not observed']

def _jsonable(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {str(k): _jsonable(v) for k, v in obj.items() if not str(k).startswith('_') and (not isinstance(v, LensState))}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if torch.is_tensor(obj):
        return _jsonable(obj.detach().cpu().numpy())
    if isinstance(obj, np.ndarray):
        return _jsonable(obj.tolist())
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj) if math.isfinite(float(obj)) else None
    if isinstance(obj, float) and (not math.isfinite(obj)):
        return None
    if isinstance(obj, Path):
        return obj.as_posix()
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return repr(obj)[:200]

def _rel(p: str | Path) -> str:
    try:
        return _rel_to_root(Path(p).resolve()).as_posix()
    except ValueError:
        return str(p)
SPEC_KEYS = ('fno_working', 'fno_paraxial', 'efl_mm', 'hfov_deg', 'pixel_pitch_um', 'primary_um', 'cra_deg_by_field', 'cra_max_deg', 'field_r', 'exit_pupil_distance_mm', 'ttl_mm', 'n_elements')

def design_hint_from_zoo(design: str, tier: int=2) -> dict:
    zoo = json.loads((PROJECT_ROOT / 'configs' / 'lens_library' / 'zoo.json').read_text(encoding='utf-8'))
    name = Path(str(design)).stem
    spec = {}
    for d in zoo.get('designs', []):
        if d['id'] == name:
            spec = d.get('spec', {})
    if not spec:
        spec = ((zoo.get('reference_designs') or {}).get(name) or {}).get('spec', {})
    if not spec:
        raise ValueError(f'design {name!r} not in configs/lens_library/zoo.json')
    h = {'design': name, 'tier': int(tier), 'spec': {k: spec[k] for k in SPEC_KEYS if k in spec}, 'sensor_config': 'configs/sensors/example.yaml', 'noise': False}
    if int(tier) == 1:
        h['prescription'] = ('configs/lens_library' if name.startswith('zoo_') else 'configs/lenses') + f'/{name}.yaml'
    return h

def _interleave(n: int) -> np.ndarray:

    def rad_inv(i: int) -> float:
        f, r = (0.5, 0.0)
        while i:
            r += f * (i & 1)
            i >>= 1
            f *= 0.5
        return r
    return np.argsort([rad_inv(i) for i in range(n)], kind='stable')

def _spread_targets(meta: dict) -> dict:
    by: dict[str, list] = {}
    for t in meta['targets']:
        by.setdefault(t['type'], []).append(t)
    out = []
    for typ, ts in by.items():
        ts = sorted(ts, key=lambda t: (round(t['center_px'][1], 3), round(t['center_px'][0], 3)))
        out += [ts[i] for i in _interleave(len(ts))]
    for i, t in enumerate(out):
        t['id'] = i
    meta = dict(meta)
    meta['targets'] = out
    return meta

def _learn_estimate_config(cfg: Mapping[str, Any], init: str) -> EstimateConfig:
    ec = EstimateConfig(init=init)
    ec.pr.iters = tuple((int(i) for i in cfg['pr_iters']))
    ec.refine.iters = int(cfg['iters'])
    ec.refine.grid_hw = tuple((int(v) for v in cfg['grid']))
    ec.refine.psf_size = int(cfg['psf_size'])
    ec.symmetry = SymmetryPrior(mode=str(cfg.get('symmetry', 'rotational')))
    ec.measure_sfr = bool(cfg.get('measure_sfr', True))
    if cfg.get('max_pr_targets'):
        ec.pr.max_targets = int(cfg['max_pr_targets'])
    return ec

def _report_summary(rep: Mapping[str, Any]) -> dict:
    keep = ('mode', 'init', 'timings', 'geometry', 'geometry_refit', 'ri', 'ri_refit', 'phase_retrieval', 'phase_retrieval_polish', 'refine', 'twin', 'symmetry', 'field_coverage', 'params', 'scene_margin_px')
    out = {k: rep[k] for k in keep if k in rep}
    if 'sfr' in rep:
        out['sfr'] = {'n_ok': rep['sfr'].get('n_ok'), 'field': rep['sfr'].get('field')}
    g = out.get('geometry')
    if isinstance(g, dict) and isinstance(g.get('dots'), dict):
        d = g['dots']
        out['geometry'] = {**{k: v for k, v in g.items() if k != 'dots'}, 'dots': {'n': len(d.get('ideal_xy', [])), 'sigma_px_median': d.get('sigma_px_median')}}
    return _jsonable(out)
LEARN_MODELS = ('v0', 'v1', 'v2', 'v3', 'v4')

def estimate_from_captures(capture_dirs: Sequence[str | Path], design_hint: Optional[Mapping]=None, config: Optional[Mapping]=None) -> tuple[Any, dict]:
    cfg_in = dict(config or {})
    model = str(cfg_in.pop('model', 'v0'))
    if model not in LEARN_MODELS:
        raise ValueError(f"config['model'] must be one of {LEARN_MODELS}, got {model!r}")
    if model == 'v4':
        from lensrestore.engine.estimation.v4 import estimate_v4_from_captures
        return estimate_v4_from_captures(capture_dirs, design_hint=design_hint, config=cfg_in)
    if model == 'v3':
        from lensrestore.engine.estimation.v3 import estimate_v3_from_captures
        return estimate_v3_from_captures(capture_dirs, design_hint=design_hint, config=cfg_in)
    if model == 'v2':
        from lensrestore.engine.estimation.v2 import estimate_v2_from_captures
        return estimate_v2_from_captures(capture_dirs, design_hint=design_hint, config=cfg_in)
    if model == 'v1':
        from lensrestore.engine.estimation.v1 import estimate_v1_from_captures
        return estimate_v1_from_captures(capture_dirs, design_hint=design_hint, config=cfg_in)
    t_all = time.time()
    cfg = copy.deepcopy(DEFAULT_LEARN_CONFIG)
    for k, v in cfg_in.items():
        if k not in cfg:
            raise ValueError(f'unknown lens learning config key {k!r} (known: {sorted(cfg)})')
        cfg[k] = v
    if cfg['mode'] not in ('hybrid', 'classical'):
        raise ValueError("capture-set path: mode must be 'hybrid' or 'classical' (the learned estimator is untrained)")
    if not capture_dirs:
        raise ValueError('estimate_from_captures needs at least one capture set')
    bundles = IO.load_capture_sets(capture_dirs, purpose='eval', allow_stale=bool(cfg['allow_stale']))
    units = sorted({(b.unit.get('design'), str(b.unit.get('tag'))) for b in bundles})
    if len(units) != 1:
        raise ValueError(f'capture sets of different lens units: {units}')
    design = str(units[0][0])
    hint = dict(design_hint) if design_hint else design_hint_from_zoo(design, int(cfg.get('tier') or 2))
    tier = int(cfg['tier'] or hint.get('tier', 2))
    primary = IO.choose_primary(bundles, cfg.get('chart'))
    sensor = primary.sensor
    b = primary.preview_bin
    lik = dict(cfg['likelihood_noise'])
    noise_note = 'noise OFF: noise-free captures, sensor model = chi^2 weights only (numerical regulariser)'
    if cfg['noise']:
        sn = cfg.get('sensor_noise')
        if not sn:
            raise ValueError("noise=True needs config['sensor_noise'] = {read_noise, shot_noise_gain} of the captures")
        lik = {'read_noise': float(sn['read_noise']) / b, 'shot_noise_gain': float(sn['shot_noise_gain']) / b ** 2}
        noise_note = 'noise ON: sensor noise model of the captures (binned to the preview)'
    template, tinfo = IO.template_from_hint(hint, sensor, b, likelihood_noise=lik, tier=tier)
    init = cfg['init'] or ('template' if tier == 1 else 'blind')
    meta, ideal, cinfo = IO.chart_inputs(primary, template, supersample=int(cfg['supersample']))
    meta = _spread_targets(meta)
    obs = primary.previews['infocus']
    flat = primary.previews.get('flat')
    H, W = (template.sensor.height_px, template.sensor.width_px)
    if obs.shape[-2:] != (H, W):
        raise ValueError(f'preview {obs.shape} does not match the template frame {W}x{H}')
    obs_t = torch.from_numpy(np.ascontiguousarray(obs))
    flat_t = torch.from_numpy(np.ascontiguousarray(flat)) if flat is not None else None
    attempts, est, rep, mode_used, status = ([], None, {}, None, 'ok')
    modes = [cfg['mode']] + (['classical'] if cfg['mode'] == 'hybrid' and cfg['fallback'] else [])
    for mode in modes:
        t = time.time()
        try:
            est, rep = estimate(obs_t, meta, template, mode, ideal_chart=ideal, config=_learn_estimate_config(cfg, init), flat_img=flat_t)
            mode_used = mode
            attempts.append({'mode': mode, 'ok': True, 'seconds': round(time.time() - t, 2)})
            break
        except Exception as ex:
            attempts.append({'mode': mode, 'ok': False, 'seconds': round(time.time() - t, 2), 'error': f'{type(ex).__name__}: {ex}'[:400], 'trace': traceback.format_exc(limit=4)[-1500:]})
            if not cfg['fallback']:
                raise
    if est is None:
        est = copy.deepcopy(template)
        est.name = f'est_{template.name}_FAILED_template'
        status = 'failed_returned_template'
    elif mode_used != cfg['mode']:
        status = f'fallback_{mode_used}'
    for k in ('_scene', '_sfr_objects', 'classical_state'):
        rep.pop(k, None)
    del obs_t, flat_t, ideal
    import gc
    gc.collect()
    native = IO.state_to_native(est, sensor)
    native.notes = (est.notes + f' | capture-set path: chart {primary.chart_id} preview bin {b} -> native scale; design hint tier {tier}; {noise_note}').strip(' |')
    windows = {bb.chart_id: bb.window_summary() for bb in bundles}
    diag = {'status': status, 'model_name': 'v0 (classical / hybrid as is)', 'contract': 'LensState v1', 'tier': tier, 'mode_requested': cfg['mode'], 'mode_used': mode_used, 'init': init, 'attempts': attempts, 'unit': {'design': design, 'tag': units[0][1]}, 'design_hint': _jsonable(hint), 'capture_sets': [_rel(bb.capture_dir) for bb in bundles], 'charts_available': [bb.chart_id for bb in bundles], 'chart_used': primary.chart_id, 'chart_split': primary.chart_split, 'preview_bin': b, 'template': _jsonable(tinfo), 'chart': _jsonable(cinfo), 'windows_read_not_used_by_v0': _jsonable(windows), 'report': _report_summary(rep), 'noise': bool(cfg['noise']), 'noise_note': noise_note, 'inputs': IO.INPUT_NOTE, 'integrity': {'reader': 'lensrestore.engine.data.capture_io (public)', 'ground_truth_files_opened': 0, 'gt_leaks_in_inputs': []}, 'limitations': LIMITATIONS_V0, 'config': _jsonable(cfg), 'state_scale': {'estimated_at': [W, H], 'returned_at': [int(sensor['width_px']), int(sensor['height_px'])]}, 'seconds': round(time.time() - t_all, 2)}
    return (native, diag)
