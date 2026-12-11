import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Any, Optional, Sequence
import numpy as np
from lensrestore.engine.core.manifest import PROJECT_ROOT
from lensrestore.engine.data.capture_io import CAPTURE_ROOT, CAPTURE_SCHEMA, LAYOUT_SNAPSHOT, TRUTH_NOTE, _rel, _write_json, gt_leaks, lens_split, seed_tag, split_sidecar, tf_shot_id, truth_path, unit_id
FOCUS_TABLES_ROOT = CAPTURE_ROOT / '_tables'
CAPTURE_CONFIG = PROJECT_ROOT / 'configs' / 'charts' / 'capture_default.yaml'
FOCUS_TABLE_TAG = 'focus_tables/2'
DEFAULT_DZ_UM = (-20.0, -10.0, 10.0, 20.0)
CAPTURE_MINOR = 1
FOCUS_API_NOTE = 'focus tables = lensrestore.engine.optrender.tables.load_or_build_tables(unit, focus_range_um=F) (public API since renderer 1.1); AF planes = OpticalRenderer(tables, focus_shift_um=dz) / set_focus_shift(dz)'

def _peak_rss_gb() -> float:
    try:
        import psutil
        mi = psutil.Process(os.getpid()).memory_info()
        return float(getattr(mi, 'peak_wset', mi.rss)) / 1000000000.0
    except Exception:
        return float('nan')

def _gpu_peak_gb(reset: bool=False) -> float:
    try:
        import torch
        if not torch.cuda.is_available():
            return 0.0
        v = torch.cuda.max_memory_allocated() / 1000000000.0
        if reset:
            torch.cuda.reset_peak_memory_stats()
        return float(v)
    except Exception:
        return 0.0

def focus_tables_path(unit, focus_range_um: float, root: Path=FOCUS_TABLES_ROOT) -> Path:
    return Path(root) / unit.design / unit.tag / f'tables_focus{int(math.ceil(float(focus_range_um)))}um.npz'

def canonical_focus_range(focus_range_um: Optional[float]=None) -> float:
    try:
        F_cfg = float(load_capture_config()['focus_range_um'])
    except Exception:
        F_cfg = 0.0
    return max(float(focus_range_um or 0.0), F_cfg)

def _focus_extension_meta(t, F: float, psf_half_max: int, storage: str) -> dict:
    from lensrestore.engine.optrender import VERSION
    m = t.meta
    half = (int(m['psf_K']) - 1) // 2
    cap = m.get('capture') or {}
    return {'tag': FOCUS_TABLE_TAG, 'focus_range_um': float(m.get('focus_range_um', F)), 'dz_unit_um': float(m.get('dz_tilt_um', 0.0)), 'dz_window_um': float(m.get('dz_unit_um', 0.0)), 'r999_um': float(m.get('geometric_r999_um', 0.0)), 'psf_half_max': int(psf_half_max), 'psf_half': half, 'window_capped': bool(cap.get('window_capped', half >= int(psf_half_max))), 'optrender_version': VERSION, 'table_impl': m.get('impl'), 'pupil_storage': storage, 'build_s': float((m.get('timings') or {}).get('total_s', 0.0)), 'method': FOCUS_API_NOTE}

def load_or_build_focus_tables(unit, focus_range_um: float, device: Optional[str]='auto', force: bool=False, path: Optional[Path]=None, psf_half_max: int=240, verbose: bool=True, root: Path=FOCUS_TABLES_ROOT, storage: Optional[str]=None, **kw):
    from lensrestore.engine.optrender.tables import load_or_build_tables
    if storage is None:
        try:
            storage = str(load_capture_config().get('table_storage', 'float32'))
        except Exception:
            storage = 'float32'
    F = canonical_focus_range(focus_range_um) if path is None else float(focus_range_um)
    path = Path(path) if path is not None else focus_tables_path(unit, F, root)
    t = load_or_build_tables(unit, device=device, force=force, path=path, focus_range_um=F, pupil_storage=storage, psf_half_max=int(psf_half_max), verbose=verbose, **kw)
    t.meta['focus_extension'] = _focus_extension_meta(t, F, int(psf_half_max), t.pupil_storage)
    t.meta['cache_path'] = _rel(path)
    return t

def make_capture_renderer(tables, dz_um: float=0.0, sensor_cfg: Optional[dict]=None, device: str='auto', **kw):
    from lensrestore.engine.optrender.render import OpticalRenderer
    return OpticalRenderer(tables, sensor_cfg=sensor_cfg, device=device, focus_shift_um=float(dz_um), **kw)

def load_capture_config(path: Path | str=CAPTURE_CONFIG, **overrides) -> dict:
    import yaml
    cfg = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    cfg['_path'] = _rel(path)
    for k, v in overrides.items():
        if v is not None:
            cfg[k] = v
    cfg['dz_um'] = [float(v) for v in cfg.get('dz_um', DEFAULT_DZ_UM)]
    cfg.setdefault('table_storage', 'float32')
    if cfg['table_storage'] not in ('float32', 'q16'):
        raise ValueError('table_storage: float32 | q16')
    sig = float(cfg.get('af_error_sigma_um', 0.0) or 0.0)
    sig_s = float(cfg.get('af_scale_sigma', 0.0) or 0.0)
    clip = float(cfg.get('af_error_clip_sigma', 3.0) or 3.0)
    reach = [abs(v) * (1.0 + clip * sig_s) + clip * sig for v in cfg['dz_um'] if abs(v) > 1e-12]
    if cfg.get('focus_range_um') in (None, 'auto'):
        need = max(reach + [0.0])
        cfg['focus_range_um'] = float(math.ceil(need - 1e-09)) if need > 0 else 0.0
    if any((v > float(cfg['focus_range_um']) + 1e-09 for v in reach)):
        raise ValueError('focus_range_um smaller than max|dz| (1 + clip sigma_scale) + clip sigma')
    return cfg

def chart_through_focus(cfg: dict, chart_id: Optional[str]) -> bool:
    sp = cfg.get('shot_plan') or {}
    mode = str(sp.get('mode', 'plan'))
    if chart_id is None or mode == 'all' or (not sp):
        return True
    if mode == 'none':
        return False
    if mode != 'plan':
        raise ValueError(f'shot_plan.mode {mode!r} (plan | all | none)')
    return str(chart_id) in {str(c) for c in sp.get('through_focus_charts', [])}

def shot_list(cfg: dict, chart_id: Optional[str]=None) -> list[dict]:
    out = [{'shot_id': 'infocus', 'kind': 'chart', 'dz_um': 0.0, 'preview': True}, {'shot_id': 'flat', 'kind': 'flat', 'dz_um': 0.0, 'preview': True}]
    if not chart_through_focus(cfg, chart_id):
        return out
    for dz in cfg['dz_um']:
        if abs(dz) < 1e-12:
            continue
        out.append({'shot_id': tf_shot_id(dz), 'kind': 'chart', 'dz_um': float(dz), 'preview': False})
    return out

def select_shots(all_shots: list[dict], spec: Optional[str | Sequence[str]]) -> list[dict]:
    if spec in (None, 'all'):
        return list(all_shots)
    names = spec.split(',') if isinstance(spec, str) else list(spec)
    want = set()
    for n in (s.strip() for s in names):
        if n == 'tf':
            want |= {s['shot_id'] for s in all_shots if s['shot_id'].startswith('tf_')}
        else:
            want.add(n)
    unknown = want - {s['shot_id'] for s in all_shots}
    if unknown:
        raise ValueError(f'unknown shots {sorted(unknown)}; available {[s['shot_id'] for s in all_shots]}')
    return [s for s in all_shots if s['shot_id'] in want]

def capture_seed_key(design: str, tag: Any, chart_id: str) -> str:
    return f'{Path(str(design)).stem}:{seed_tag(tag)}:{chart_id}'

def _rng(key: str) -> np.random.Generator:
    return np.random.default_rng(int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'little'))

def af_errors(cfg: dict, seed_key: str) -> dict:
    sig = float(cfg.get('af_error_sigma_um', 0.0) or 0.0)
    sig_s = float(cfg.get('af_scale_sigma', 0.0) or 0.0)
    clip = float(cfg.get('af_error_clip_sigma', 3.0) or 3.0)
    rng = _rng(seed_key + ':af')
    z = float(rng.standard_normal())
    scale = 1.0 + (sig_s * float(np.clip(z, -clip, clip)) if sig_s > 0 else 0.0)
    off = {}
    for dz in cfg['dz_um']:
        zk = float(rng.standard_normal())
        if abs(dz) > 1e-12:
            off[tf_shot_id(dz)] = sig * float(np.clip(zk, -clip, clip)) if sig > 0 else 0.0
    return {'sigma_um': sig, 'scale_sigma': sig_s, 'clip_sigma': clip, 'scale': scale, 'offset_um': off, 'seed_key': seed_key, 'model': 'dz_actual = scale * dz_commanded + offset (through-focus planes only)'}

def actual_dz(shot: dict, err: dict) -> float:
    dz = float(shot['dz_um'])
    if abs(dz) < 1e-12:
        return 0.0
    return float(err['scale']) * dz + float(err['offset_um'].get(shot['shot_id'], 0.0))

def framing_jitter_values(cfg: dict, seed_key: str) -> dict:
    fj = cfg.get('framing_jitter') or {}
    if not fj.get('enabled', False):
        return {'enabled': False, 'roll_deg': 0.0, 'offset_cu': [0.0, 0.0], 'overfill': 0.0, 'seed_key': seed_key}
    u = _rng(seed_key + ':framing').uniform(-1.0, 1.0, 4)
    off = float(fj.get('offset_cu', 0.0))
    return {'enabled': True, 'distribution': 'uniform', 'roll_deg': float(fj.get('roll_deg', 0.0)) * float(u[0]), 'offset_cu': [off * float(u[1]), off * float(u[2])], 'overfill': float(fj.get('overfill', 0.0)) * float(u[3]), 'seed_key': seed_key}

def target_edge_margin(renderer, layout: dict, framing) -> tuple[float, str]:
    W, H = (int(renderer.cfg['width_px']), int(renderer.cfg['height_px']))
    worst, who = (float('inf'), '')
    for r in layout['rois']:
        x, y = r['center']
        hx, hy = r['half_extent']
        pts = np.array([[x + sx * hx, y + sy * hy] for sx in (-1, 1) for sy in (-1, 1)])
        u, v = framing.chart_to_uv(pts[:, 0], pts[:, 1])
        q = renderer.forward_map(np.column_stack([u, v]), 1)
        m = min(float(q[:, 0].min()) + 0.5, float(q[:, 1].min()) + 0.5, W - 0.5 - float(q[:, 0].max()), H - 0.5 - float(q[:, 1].max()))
        if m < worst:
            worst, who = (m, r['roi_id'])
    return (worst, who)

def actual_framing(renderer, layout: dict, rig_framing, jit: dict, margin_px: float, step: float, max_steps: int=80):
    from lensrestore.engine.data.chart_zoo import jittered_framing
    fr = jittered_framing(rig_framing, jit['roll_deg'], jit['offset_cu'], jit['overfill'])
    worst0, who0 = target_edge_margin(renderer, layout, fr)
    worst, who, k = (worst0, who0, 0)
    while worst < margin_px and k < max_steps:
        k += 1
        fr = jittered_framing(rig_framing, jit['roll_deg'], jit['offset_cu'], jit['overfill'] - k * step, note=f'; operator back-off {k} x {step:g} (target margin {worst0:.1f} px < {margin_px:g})')
        worst, who = target_edge_margin(renderer, layout, fr)
    if worst < margin_px:
        raise RuntimeError(f'{layout['chart_id']}: no actual framing keeps every target >= {margin_px} px inside')
    rec = {**jit, 'backoff_steps': k, 'backoff_step': step, 'overfill_total_error': float(jit['overfill']) - k * step, 'target_margin_px_before': worst0, 'target_margin_px': worst, 'worst_roi': who, 'margin_px': margin_px}
    return (fr, rec)

def _jitter(key: str, J: int) -> tuple[int, int]:
    if J <= 0:
        return (0, 0)
    h = hashlib.sha256(key.encode()).digest()
    return (int(h[0]) % (2 * J + 1) - J, int(h[1]) % (2 * J + 1) - J)

def defocus_c4_waves(dz_um: float, fno: float, wl_um: float) -> float:
    return float(dz_um) / (16.0 * fno * fno * wl_um)

def defocus_c4_waves_cone(dz_um: float, sin_u: float, wl_um: float) -> float:
    return float(dz_um) * (1.0 - math.sqrt(max(0.0, 1.0 - sin_u * sin_u))) / (2.0 * wl_um)

def af_block(design_path: Path | str, cfg: dict, through_focus: bool=True) -> dict:
    from lensrestore.engine.data.chart_zoo import nominal_working_fno
    wf = nominal_working_fno(design_path)
    N, su, wl = (wf['fno_working'], wf['sin_u_image'], wf['wavelength_um'])
    dz = [v for v in cfg['dz_um'] if abs(v) > 1e-12] if through_focus else []
    return {'dz_um': list(dz), 'through_focus': bool(through_focus), 'dz_um_plan': list(cfg['dz_um']), 'af_error_sigma_um': float(cfg.get('af_error_sigma_um', 0.0) or 0.0), 'af_scale_sigma': float(cfg.get('af_scale_sigma', 0.0) or 0.0), 'af_error_model': 'actual dz = scale x commanded + per-plane offset (values unknown to the lens learning; only the sigmas are public)', 'focus_range_um': float(cfg['focus_range_um']), 'convention': "dz = sensor-plane displacement along +Z (lens -> sensor) from the unit's as-built image plane z_ref (dz > 0: sensor behind focus); = lens moved by -dz (object at infinity)", 'fno_working_nominal': N, 'wavelength_um': wl, 'fno_source': wf['method'], 'fringe_c4_waves_G': {tf_shot_id(v): defocus_c4_waves(v, N, wl) for v in dz}, 'fringe_c4_waves_G_cone': {tf_shot_id(v): defocus_c4_waves_cone(v, su, wl) for v in dz}, 'c4_note': f"Fringe Z4 diversity c4 = dz / (16 N^2 lambda) with the nominal design's WORKING F/# N = {N:.4f} (real marginal ray) at lambda = {wl:.3f} um; '_cone' = dz (1 - cos u') / (2 lambda) without the small-NA approximation"}

def write_capture_image(stem: Path, img, prov: dict) -> dict:
    from lensrestore.engine.optrender.io import save_rendered
    public, hidden = split_sidecar(prov)
    leaks = gt_leaks(public)
    if leaks:
        raise RuntimeError(f'ground truth in a public sidecar: {leaks}')
    pub = save_rendered(stem, img, public)
    _write_json(truth_path(stem), hidden)
    return pub

def _priv(m: dict) -> dict:
    p = m.get('private')
    if isinstance(p, dict):
        return p
    return {'tables': m.get('tables', {}), 'budget': m.get('budget', {'runs': []}), 'key_static': m.get('key_static'), 'unit': {k: (m.get('unit') or {}).get(k) for k in ('unit_hash', 'prescription_hash', 'unit_dir')}}

def plan_windows(renderer, layout: dict, framing, cfg: dict, unit_hash: str, framing_actual=None) -> list[dict]:
    W, H = (int(renderer.cfg['width_px']), int(renderer.cfg['height_px']))
    cx, cy = ((W - 1) / 2.0, (H - 1) / 2.0)
    rho_px = 0.5 * math.hypot(W, H)
    J = int(cfg.get('window_jitter_px', 4))
    fa = framing_actual or framing
    out = []
    for r in layout['rois']:
        x, y = r['center']
        hx, hy = r['half_extent']
        pts = np.array([[x, y]] + [[x + sx * hx, y + sy * hy] for sx in (-1, 1) for sy in (-1, 1)])
        u, v = framing.chart_to_uv(pts[:, 0], pts[:, 1])
        ua, va = fa.chart_to_uv(pts[:, 0], pts[:, 1])
        px = renderer.forward_map(np.column_stack([ua, va]), 1)
        p = px[0]
        tb = [float(px[1:, 0].min()), float(px[1:, 1].min()), float(px[1:, 0].max()), float(px[1:, 1].max())]
        n = int(r['window_px'])
        jx, jy = _jitter(f'{unit_hash}:{layout['chart_id']}:{r['roi_id']}', J)
        x0 = int(round(p[0] + jx - n / 2.0 + 0.5))
        y0 = int(round(p[1] + jy - n / 2.0 + 0.5))
        x0c, y0c = (min(max(x0, 0), W - n), min(max(y0, 0), H - n))
        box = [x0c, y0c, x0c + n, y0c + n]
        wc = [x0c + (n - 1) / 2.0, y0c + (n - 1) / 2.0]
        margin = min(tb[0] - (box[0] - 0.5), tb[1] - (box[1] - 0.5), box[2] - 0.5 - tb[2], box[3] - 0.5 - tb[3])
        in_sensor = tb[0] >= -0.5 and tb[1] >= -0.5 and (tb[2] <= W - 0.5) and (tb[3] <= H - 0.5)
        uc, vc = (float(u[0]), float(v[0]))
        out.append({'roi_id': r['roi_id'], 'kind': r['kind'], 'element_ids': r['element_ids'], 'lattice_refs': r['lattice_refs'], 'measures': r['measures'], 'chart_center_cu': r['center'], 'chart_rho': r['rho'], 'chart_azimuth_deg': r['azimuth_deg'], 'chart_half_extent_cu': r['half_extent'], 'rig_field_angle_deg': math.degrees(math.atan(math.hypot(uc, vc))), 'rig_field_azimuth_deg': math.degrees(math.atan2(vc, uc)) if math.hypot(uc, vc) > 0 else 0.0, 'window_size_px': n, 'window_box': box, 'window_center_px': wc, 'window_r': math.hypot(wc[0] - cx, wc[1] - cy) / rho_px, 'window_azimuth_deg': math.degrees(math.atan2(wc[1] - cy, wc[0] - cx)), 'window_shifted_px': [x0c - x0, y0c - y0], '_truth': {'center_px_G_infocus': [float(p[0]), float(p[1])], 'target_box_px': tb, 'jitter_px': [jx, jy], 'target_window_margin_px': float(margin), 'target_in_sensor': bool(in_sensor), 'r': math.hypot(p[0] - cx, p[1] - cy) / rho_px}})
    return out

def _key(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=float).encode()).hexdigest()[:24]

def _sidecar_key(stem: Path) -> Optional[str]:
    stem = Path(stem)
    t = truth_path(stem)
    if not t.exists() or not stem.with_suffix('.json').exists() or (not stem.with_suffix('.npy').exists()):
        return None
    try:
        return json.loads(t.read_text(encoding='utf-8')).get('private', {}).get('capture_key')
    except Exception:
        return None

def _space_order(plan: list[dict], step: float=512.0) -> list[dict]:

    def key(p):
        b = p['window_box']
        row = int((b[1] + b[3]) / 2.0 // step)
        x = (b[0] + b[2]) / 2.0
        return (row, x if row % 2 == 0 else -x)
    return sorted(plan, key=key)

def run_capture(design: str, seed: Any, chart_id: str, *, cfg: Optional[dict]=None, shots: Any=None, roi_ids: Optional[Sequence[str]]=None, device: str='auto', root: Path=CAPTURE_ROOT, tables_root: Path=FOCUS_TABLES_ROOT, units_root: Optional[Path]=None, force: bool=False, table_kw: Optional[dict]=None, layout: Optional[dict]=None, max_seconds: Optional[float]=None, log=print, planes: str='all', renderer: Any=None, tables: Any=None) -> dict:
    from lensrestore.engine.data.chart_zoo import chart_scene, fitted_framing, layout_path, layout_sha256, load_layout, load_zoo, resolve_design_path
    from lensrestore.engine.optrender import VERSION
    from lensrestore.engine.optrender.io import provenance_for
    from lensrestore.engine.optrender.scenes import FlatScene
    from lensrestore.engine.optrender.sensor import load_sensor_config
    from lensrestore.engine.optrender.units import UNITS_ROOT, make_unit
    if planes not in ('all', 'infocus', 'tf'):
        raise ValueError("planes: 'all' | 'infocus' | 'tf'")
    t_run0 = time.time()
    cfg = cfg or load_capture_config()
    sensor = load_sensor_config()
    design_path = resolve_design_path(design)
    layout = layout or load_layout(chart_id)
    chart_id = layout['chart_id']
    framing = fitted_framing(layout, design_path)
    through_focus = chart_through_focus(cfg, chart_id)
    af = af_block(design_path, cfg, through_focus=through_focus)
    unit = make_unit(design_path, seed, out_root=units_root or UNITS_ROOT, device='cpu')
    uid = unit_id(unit.design, unit.tag)
    F = float(cfg['focus_range_um'])
    storage = str(cfg.get('table_storage', 'float32'))
    _gpu_peak_gb(reset=True)
    t0 = time.time()
    if tables is None:
        tables = load_or_build_focus_tables(unit, F, device=device, path=focus_tables_path(unit, F, tables_root), storage=storage, psf_half_max=int(cfg.get('psf_half_max', 240)), **table_kw or {})
    elif tables.meta.get('unit_hash') != unit.unit_hash:
        raise ValueError('run_capture: the given tables belong to another unit')
    t_tables = time.time() - t0
    tm = tables.meta
    fe = tm.get('focus_extension', {})
    pv = dict(cfg.get('preview', {}))
    pbin = int(pv.get('bin') or sensor.get('test_mode', {}).get('preview_bin', 4))
    wcfg = dict(cfg.get('window', {}))
    w_node, w_S = (int(wcfg.get('node_px', 16)), int(wcfg.get('S', 6)))
    p_node, p_S = (int(pv.get('node_px', 64)), int(pv.get('S', 4)))
    flat_level = float(cfg.get('flat_level', 1.0))
    out = Path(root) / uid / chart_id
    mpath = out / 'manifest.json'
    lay_ref = layout_path(chart_id)
    if renderer is not None and renderer.t is not tables:
        raise ValueError('run_capture: renderer and tables do not match')
    R = renderer if renderer is not None else make_capture_renderer(tables, 0.0, sensor_cfg=sensor, device=device)
    R.set_focus_shift(0.0)
    eng = R.engine_info()
    seed_key = capture_seed_key(unit.design, unit.tag, chart_id)
    fz = load_zoo().get('framing', {})
    jit = framing_jitter_values(cfg, seed_key)
    framing_act, framing_err = actual_framing(R, layout, framing, jit, float(fz.get('fit_margin_px', 16.0)), float(fz.get('fit_step', 0.0025)))
    af_err = af_errors(cfg, seed_key)
    static = {'unit': {'design': unit.design, 'seed': unit.seed, 'tag': unit.tag, 'unit_id': uid, 'unit_hash': unit.unit_hash, 'prescription_hash': unit.prescription_hash, 'unit_dir': _rel(unit.dir) if unit.dir else None}, 'tables': {'path': tm.get('cache_path'), 'focus_extension': {k: v for k, v in fe.items() if k not in ('build_s', 'method')}, 'table_version': tm.get('version'), 'table_impl': tm.get('impl'), 'optrender_version': tm.get('optrender_version', VERSION), 'pupil_storage': tables.pupil_storage, 'psf_K': tm['psf_K'], 'psf_window_px': tm['psf_K'] * tm['psf_delta_mm'] / tm['pitch_mm'], 'n_p': tm['n_p'], 'n_nodes': tm['n_nodes'], 'z_ref_mm': tm['z_ref_mm'], 'params': tm.get('params')}, 'chart': {'chart_id': chart_id, 'split': layout['split'], 'family': layout['family'], 'layout': _rel(lay_ref) if lay_ref.exists() else None, 'layout_params_sha256': layout['params_sha256'], 'layout_sha256': layout_sha256(layout), 'levels': layout['levels'], 'n_rois': len(layout['rois'])}, 'framing': framing_act.to_dict(), 'sensor': {'name': sensor.get('name'), 'config': sensor.get('_path'), 'width_px': int(sensor['width_px']), 'height_px': int(sensor['height_px']), 'pixel_pitch_um': float(sensor['pixel_pitch_um'])}, 'render': {'renderer': 'optrender', 'version': VERSION, 'psf_mode': 'wave', 'noise': False, 'window_node_px': w_node, 'window_S': w_S, 'preview_bin': pbin, 'preview_node_px': p_node, 'preview_S': p_S, 'flat_level': flat_level, 'ri_mode': 'energy', 'psf_engine': eng.get('engine'), 'psf_engine_params': {k: eng[k] for k in ('w', 'sigma') if k in eng}, 'renderer_class': 'lensrestore.engine.optrender.render.OpticalRenderer (focus_shift_um = AF plane)'}}
    key_static = _key({k: static[k] for k in ('unit', 'tables', 'chart', 'framing', 'sensor', 'render')})
    manifest: dict = {}
    superseded: Optional[dict] = None
    if mpath.exists():
        try:
            old = json.loads(mpath.read_text(encoding='utf-8'))
            if not force and old.get('schema') == CAPTURE_SCHEMA and (_priv(old).get('key_static') == key_static):
                manifest = old
            else:
                superseded = old
        except Exception:
            manifest = {}
    if not manifest:
        manifest = {'schema': CAPTURE_SCHEMA, 'capture_id': f'{uid}/{chart_id}', 'created': time.strftime('%Y-%m-%d %H:%M:%S'), 'shots': [], 'rois': [], 'truth': {}, 'private': {'budget': {'runs': []}}, 'status': 'pending'}
    manifest['schema_minor'] = CAPTURE_MINOR
    manifest.pop('stale', None)
    priv = manifest.setdefault('private', {})
    priv['note'] = TRUTH_NOTE
    priv['unit'] = {k: static['unit'][k] for k in ('unit_hash', 'prescription_hash', 'unit_dir')}
    priv['unit']['design_path'] = _rel(design_path)
    priv['tables'] = dict(static['tables'], policy=priv.get('tables', {}).get('policy', 'keep'))
    priv['key_static'] = key_static
    priv['engine'] = eng
    priv.setdefault('budget', {'runs': []})
    manifest.update({k: static[k] for k in ('chart', 'sensor', 'render')})
    manifest['framing'] = framing.to_dict()
    manifest['framing']['note'] = "nominal RIG framing (public).  The actual chart placement of this capture differs by an unknown small error -- ground truth, kept under 'truth' only"
    snap = out / LAYOUT_SNAPSHOT
    out.mkdir(parents=True, exist_ok=True)
    if not snap.exists() or layout_sha256(json.loads(snap.read_text(encoding='utf-8'))) != layout_sha256(layout):
        _write_json(snap, layout)
    manifest['chart']['layout_snapshot'] = _rel(snap)
    manifest['unit'] = {k: static['unit'][k] for k in ('design', 'seed', 'tag', 'unit_id')}
    manifest['unit']['lens_split'] = lens_split(unit.design, unit.seed)
    manifest['af'] = af
    manifest['capture_config'] = {k: v for k, v in cfg.items() if not k.startswith('_')}
    manifest['shot_plan'] = {'through_focus': through_focus, 'rule': 'through-focus planes only for the PSF charts of configs/charts/capture_default.yaml shot_plan; other charts: in-focus + flat'}
    truth = manifest['truth']
    truth['note'] = 'GROUND TRUTH of the simulation -- never an input of the lens learning (a real lab does not have it): exact target positions per shot / channel, actual dz (AF step errors), actual chart placement (framing jitter), window jitter, unit tolerances and misalignment (unit.json)'
    truth['unit_json'] = _rel(Path(unit.dir) / 'unit.json') if unit.dir else None
    truth['misalignment'] = unit.mis.to_dict()
    truth['refocus'] = unit.refocus
    truth['tolerance_values'] = unit.tolerances
    truth['framing_actual'] = framing_act.to_dict()
    truth['framing_error'] = framing_err
    truth['af_error'] = af_err
    plan = plan_windows(R, layout, framing, cfg, unit.unit_hash, framing_actual=framing_act)
    if superseded is not None and (not roi_ids):
        _move_superseded(out, superseded, {p['roi_id'] for p in layout['rois']}, log)
    if roi_ids:
        want = set(roi_ids)
        plan = [p for p in plan if p['roi_id'] in want]
        manifest['rois'] = _merge_rois(manifest.get('rois', []), plan)
    else:
        manifest['rois'] = [{k: v for k, v in p.items() if k != '_truth'} for p in plan]
    troi = truth.setdefault('rois', {})
    for p in plan:
        troi.setdefault(p['roi_id'], {}).update(p['_truth'])
    all_shots = shot_list(cfg, chart_id)
    todo = select_shots(all_shots, shots)
    if planes == 'infocus':
        todo = [s for s in todo if abs(s['dz_um']) < 1e-12]
    elif planes == 'tf':
        todo = [s for s in todo if abs(s['dz_um']) >= 1e-12]
    shots_rec = {s['shot_id']: s for s in manifest.get('shots', [])}
    for s in all_shots:
        rec = shots_rec.setdefault(s['shot_id'], {'shot_id': s['shot_id'], 'preview': None, 'files': {}, 'status': 'pending', 'n_windows': 0})
        rec.update({'kind': s['kind'], 'dz_um': s['dz_um']})
    manifest['shots'] = [shots_rec[s['shot_id']] for s in all_shots]
    dz_act = truth.setdefault('dz_um_actual', {})
    for k in [k for k in dz_act if k not in shots_rec or k not in {s['shot_id'] for s in all_shots}]:
        dz_act.pop(k)
    for s in all_shots:
        dz_act[s['shot_id']] = actual_dz(s, af_err)
    _write_json(mpath, manifest)
    chart_sc = chart_scene(layout, framing_act, public_framing=framing)
    flat_sc = FlatScene(level=(flat_level,) * 3)
    run_rec = {'started': time.strftime('%Y-%m-%d %H:%M:%S'), 'shots': [s['shot_id'] for s in todo], 'rois': None if not roi_ids else list(roi_ids), 'device': str(R.dev), 't_tables_s': t_tables, 'engine': eng.get('engine'), 'planes': planes, 'groups': []}
    groups: dict[float, list[dict]] = {}
    for s in todo:
        groups.setdefault(round(dz_act[s['shot_id']], 9), []).append(s)
    stopped = False

    def over_budget(reserve: float=0.0) -> bool:
        return max_seconds is not None and time.time() - t_run0 + reserve > float(max_seconds)
    order = sorted(plan, key=lambda p_: R.window_order_key(p_['window_box'])) if hasattr(R, 'window_order_key') else _space_order(plan)
    for dz_key, grp in sorted(groups.items(), key=lambda kv: (abs(kv[0]) > 0, kv[0])):
        if over_budget():
            stopped = True
            break
        dz = float(dz_act[grp[0]['shot_id']])
        tg0 = time.time()
        _gpu_peak_gb(reset=True)
        R.set_focus_shift(dz)
        k_group0 = R.stats['kernels']
        g = {'dz_um_actual': dz, 'shots': [s['shot_id'] for s in grp], 't_preview_s': 0.0, 'windows': [], 'rois': []}
        scenes = {s['shot_id']: chart_sc if s['kind'] == 'chart' else flat_sc for s in grp}

        def prov(s, box, extra, bin_=1, scenes=scenes, dz=dz):
            base = {'created_by': 'lensrestore.engine.data.capture', 'capture_id': manifest['capture_id'], 'chart_id': chart_id, 'chart_split': layout['split'], 'layout_params_sha256': layout['params_sha256'], 'shot_id': s['shot_id'], 'shot_kind': s['kind'], 'dz_um_commanded': s['dz_um'], 'focus_tables': tm.get('cache_path'), 'truth': {'dz_um_actual': dz, **({'framing_actual': framing_act.to_dict()} if s['kind'] == 'chart' else {})}}
            base.update(extra)
            return provenance_for(tables, bin=bin_, window=box, scene=scenes[s['shot_id']], extra=base)
        pending = []
        for s in grp:
            if not s['preview']:
                continue
            stem = out / s['shot_id'] / f'preview_bin{pbin}'
            ck = _key([key_static, s['shot_id'], s['kind'], dz, 'preview', pbin, p_node, p_S])
            if not force and _sidecar_key(stem) == ck:
                shots_rec[s['shot_id']]['preview'] = _rel(stem)
                continue
            pending.append((s, stem, ck))
        if pending and over_budget(reserve=60.0):
            stopped = True
            pending = []
        if pending:
            t1 = time.time()
            ress = R.render_preview([scenes[s['shot_id']] for s, _, _ in pending], bin=pbin, node_px=p_node, S=p_S)
            dt = time.time() - t1
            for (s, stem, ck), res in zip(pending, ress):
                info = {k: res.info.get(k) for k in ('tiles', 't_total_s', 'node_px', 'S', 'kernel_size', 'psf_engine', 'conv_mode')}
                info['t_shared_s'] = dt
                write_capture_image(stem, res.image, prov(s, None, {'capture_key': ck, 'render_info': info}, bin_=pbin))
                shots_rec[s['shot_id']]['preview'] = _rel(stem)
                priv.setdefault('shot_timing', {})[s['shot_id']] = {'t_preview_s': dt / len(pending)}
            g['t_preview_s'] += dt
            _write_json(mpath, manifest)
            log(f'[capture] {uid}/{chart_id} dz {dz:+.2f}: {len(pending)} preview(s) bin {pbin}: {dt:.1f} s')
        for p in order if not stopped else []:
            box = p['window_box']
            need = []
            for s in grp:
                stem = out / s['shot_id'] / p['roi_id']
                ck = _key([key_static, s['shot_id'], s['kind'], dz, box, w_node, w_S])
                if not force and _sidecar_key(stem) == ck:
                    shots_rec[s['shot_id']]['files'][p['roi_id']] = _rel(stem)
                    continue
                need.append((s, stem, ck))
            if not need:
                continue
            if over_budget():
                stopped = True
                break
            t1 = time.time()
            k0 = R.stats['kernels']
            ress = R.render_region([scenes[s['shot_id']] for s, _, _ in need], box, bin=1, S=w_S, node_px=w_node)
            dt = time.time() - t1
            new_k = R.stats['kernels'] - k0
            for (s, stem, ck), res in zip(need, ress):
                info = {k: res.info.get(k) for k in ('n_nodes', 'kernel_size', 'margin_px', 't_kernels_s', 't_total_s', 't_box_total_s', 'samples_beyond_table', 'psf_engine', 'conv_mode', 'n_scenes')}
                write_capture_image(stem, res.image, prov(s, box, {'capture_key': ck, 'roi_id': p['roi_id'], 'roi_kind': p['kind'], 'window_box': box, 'window_r': p['window_r'], 'window_azimuth_deg': p['window_azimuth_deg'], 'rig_field_angle_deg': p['rig_field_angle_deg'], 'render_info': info}))
                shots_rec[s['shot_id']]['files'][p['roi_id']] = _rel(stem)
                g['windows'].append({'shot_id': s['shot_id'], 'roi_id': p['roi_id'], 'size': p['window_size_px'], 't_s': dt / len(need), 'n_nodes': res.info['n_nodes'], 'new_kernels': int(new_k) if s is need[0][0] else 0, 'kernel_size': res.info['kernel_size'], 'margin_px': res.info['margin_px']})
            g['rois'].append({'roi_id': p['roi_id'], 'shots': [s['shot_id'] for s, _, _ in need], 't_s': dt, 'n_nodes': ress[0].info['n_nodes'], 'new_kernels': int(new_k), 'size': p['window_size_px']})
            _write_json(mpath, manifest)
        for s in grp:
            for p in plan:
                uv = np.array(framing_act.chart_to_uv(*p['chart_center_cu']), dtype=np.float64).reshape(1, 2)
                cen = [R.forward_map(uv, c)[0].tolist() for c in range(R.C)]
                troi.setdefault(p['roi_id'], {}).setdefault('center_px_by_shot', {})[s['shot_id']] = cen
        for s in all_shots:
            rec = shots_rec[s['shot_id']]
            n_done = sum((1 for p in manifest['rois'] if p['roi_id'] in rec['files']))
            rec['n_windows'] = n_done
            full = n_done == len(manifest['rois']) and (rec['preview'] is not None or not s['preview'])
            rec['status'] = 'complete' if full else 'partial' if n_done or rec['preview'] else 'pending'
        g['t_s'] = time.time() - tg0
        g['peak_rss_gb'] = _peak_rss_gb()
        g['gpu_peak_gb'] = _gpu_peak_gb()
        g['kernels'] = R.stats['kernels'] - k_group0
        run_rec['groups'].append(g)
        _write_json(mpath, manifest)
        log(f'[capture] {uid}/{chart_id} dz {dz:+.2f} um ({', '.join(g['shots'])}): {g['t_s']:.1f} s, {len(g['windows'])} windows, peak RSS {g['peak_rss_gb']:.2f} GB, GPU {g['gpu_peak_gb']:.2f} GB')
    R.set_focus_shift(0.0)
    run_rec['t_total_s'] = time.time() - t_run0
    run_rec['peak_rss_gb'] = _peak_rss_gb()
    run_rec['stopped_by_time_budget'] = bool(stopped)
    if stopped:
        log(f'[capture] {uid}/{chart_id}: time budget {max_seconds:.0f} s reached -- run again to continue')
    priv['budget']['runs'].append(run_rec)
    full_layout = len(manifest['rois']) == len(layout['rois'])
    manifest['status'] = 'complete' if full_layout and all((s['status'] == 'complete' for s in manifest['shots'])) else 'partial'
    manifest['updated'] = time.strftime('%Y-%m-%d %H:%M:%S')
    priv['budget']['summary'] = budget_summary(manifest)
    _write_json(mpath, manifest)
    if renderer is None:
        del R
        _empty_cuda()
    return manifest

def unit_disk_mb(design: str, seed: Any, root: Path=CAPTURE_ROOT, tables_root: Path=FOCUS_TABLES_ROOT, units_root: Optional[Path]=None) -> dict:
    from lensrestore.engine.data.chart_zoo import resolve_design_path
    from lensrestore.engine.optrender.units import UNITS_ROOT, seed_tag as _st
    design_id = Path(str(resolve_design_path(design))).stem
    tag = _st(seed)
    cdir = Path(root) / unit_id(design_id, tag)
    tdir = Path(tables_root) / design_id / tag
    udir = Path(units_root or UNITS_ROOT) / design_id / tag

    def mb(d: Path) -> float:
        return sum((f.stat().st_size for f in d.rglob('*') if f.is_file())) / 1000000.0 if d.exists() else 0.0
    return {'captures_mb': mb(cdir), 'focus_tables_mb': mb(tdir), 'unit_dir_mb': mb(udir), 'total_mb': mb(cdir) + mb(tdir) + mb(udir)}

def tables_policy_for(design: str, seed: Any, policy: str='auto') -> str:
    if policy in ('keep', 'drop'):
        return policy
    if policy != 'auto':
        raise ValueError('tables policy: auto | keep | drop')
    return 'drop' if lens_split(Path(str(design)).stem, seed) == 'train' else 'keep'

def drop_unit_tables(design: str, seed: Any, root: Path=CAPTURE_ROOT, tables_root: Path=FOCUS_TABLES_ROOT, units_root: Optional[Path]=None, log=print) -> dict:
    from lensrestore.engine.data.chart_zoo import resolve_design_path
    from lensrestore.engine.optrender.units import UNITS_ROOT, seed_tag as _st
    design_id = Path(str(resolve_design_path(design))).stem
    tag = _st(seed)
    freed = 0.0
    files = list((Path(tables_root) / design_id / tag).glob('*.npz'))
    std = Path(units_root or UNITS_ROOT) / design_id / tag / 'tables.npz'
    if std.exists():
        files.append(std)
    for f in files:
        freed += f.stat().st_size / 1000000.0
        f.unlink()
    for mp in (Path(root) / unit_id(design_id, tag)).glob('*/manifest.json'):
        m = json.loads(mp.read_text(encoding='utf-8'))
        m.setdefault('private', {}).setdefault('tables', {}).update(policy='dropped', dropped=time.strftime('%Y-%m-%d %H:%M:%S'), dropped_note='train unit -- tables deleted after its capture sets were complete')
        _write_json(mp, m)
    log(f'[capture] {design_id}/{tag}: {len(files)} table file(s) deleted, {freed:.0f} MB freed')
    return {'files': [_rel(f) for f in files], 'freed_mb': freed}

def run_unit_captures(design: str, seed: Any, charts: Sequence[str], *, cfg: Optional[dict]=None, device: str='auto', root: Path=CAPTURE_ROOT, tables_root: Path=FOCUS_TABLES_ROOT, units_root: Optional[Path]=None, force: bool=False, table_kw: Optional[dict]=None, max_seconds: Optional[float]=None, tables_policy: str='keep', before_drop=None, log=print) -> dict:
    from lensrestore.engine.data.chart_zoo import resolve_design_path
    from lensrestore.engine.optrender.sensor import load_sensor_config
    from lensrestore.engine.optrender.units import UNITS_ROOT, make_unit
    t0 = time.time()
    cfg = cfg or load_capture_config()
    design_path = resolve_design_path(design)
    unit = make_unit(design_path, seed, out_root=units_root or UNITS_ROOT, device='cpu')
    F = float(cfg['focus_range_um'])
    tables = load_or_build_focus_tables(unit, F, device=device, path=focus_tables_path(unit, F, tables_root), storage=str(cfg.get('table_storage', 'float32')), psf_half_max=int(cfg.get('psf_half_max', 240)), **table_kw or {})
    t_tables = time.time() - t0
    R = make_capture_renderer(tables, 0.0, sensor_cfg=load_sensor_config(), device=device)
    rep = {'design': unit.design, 'tag': unit.tag, 'charts': {}, 't_tables_s': t_tables, 'phases': {}}
    left = lambda: None if max_seconds is None else max(0.0, float(max_seconds) - (time.time() - t0))
    for phase in ('infocus', 'tf'):
        tp = time.time()
        for chart in charts:
            if left() is not None and left() < 30.0:
                break
            m = run_capture(design, seed, chart, cfg=cfg, device=device, root=root, tables_root=tables_root, units_root=units_root, force=force, table_kw=table_kw, max_seconds=left(), log=log, planes=phase, renderer=R, tables=tables)
            rep['charts'][chart] = {'status': m['status'], 'n_windows': sum((s['n_windows'] for s in m['shots']))}
        rep['phases'][phase] = time.time() - tp
    rep['t_total_s'] = time.time() - t0
    rep['complete'] = bool(charts) and all((rep['charts'].get(c, {}).get('status') == 'complete' for c in charts))
    pol = tables_policy_for(unit.design, unit.seed, tables_policy)
    rep['tables_policy'] = pol
    rep['disk_before_drop'] = unit_disk_mb(unit.design, unit.seed, root, tables_root, units_root)
    del R
    _empty_cuda()
    if pol == 'drop' and rep['complete']:
        if before_drop is not None:
            rep['before_drop'] = before_drop(tables)
        del tables
        rep['dropped'] = drop_unit_tables(unit.design, unit.seed, root, tables_root, units_root, log=log)
    rep['disk'] = unit_disk_mb(unit.design, unit.seed, root, tables_root, units_root)
    rep['peak_rss_gb'] = _peak_rss_gb()
    return rep

def _move_superseded(out: Path, old: dict, keep_rois: set, log=print) -> Optional[Path]:
    stems = [(s['shot_id'], rid, st) for s in old.get('shots', []) for rid, st in s.get('files', {}).items() if rid not in keep_rois]
    dst = Path(out) / f'_superseded_{time.strftime('%Y%m%d_%H%M%S')}'
    dst.mkdir(parents=True, exist_ok=True)
    (dst / 'manifest.json').write_text(json.dumps(old, indent=1, default=float), encoding='utf-8')
    n = 0
    for shot, rid, st in stems:
        p = Path(st) if Path(st).is_absolute() else PROJECT_ROOT / st
        for f in (p.with_suffix('.npy'), p.with_suffix('.png'), p.with_suffix('.json'), truth_path(p)):
            if f.exists():
                (dst / shot).mkdir(parents=True, exist_ok=True)
                f.replace(dst / shot / f.name)
                n += 1
    log(f'[capture] {old.get('capture_id')}: superseded manifest + {n} files of {len(stems)} dropped ROI windows moved to {_rel(dst)}')
    return dst

def _merge_rois(old: list[dict], plan: list[dict]) -> list[dict]:
    by = {r['roi_id']: r for r in old}
    for p in plan:
        by[p['roi_id']] = {k: v for k, v in p.items() if k != '_truth'}
    return [by[k] for k in sorted(by)]

def _empty_cuda() -> None:
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass

def budget_summary(manifest: dict) -> dict:
    runs = _priv(manifest).get('budget', {}).get('runs', [])
    groups = [g for run in runs for g in run.get('groups', [])]
    wins = [w for g in groups for w in g.get('windows', [])]
    kern = [w for w in wins if w['new_kernels'] > 0]
    cached = [w for w in wins if w['new_kernels'] == 0]
    s = {'n_windows_rendered': len(wins), 'n_kernel_windows': len(kern), 'n_cached_windows': len(cached), 't_windows_s': float(sum((w['t_s'] for w in wins))), 't_previews_s': float(sum((g.get('t_preview_s', 0.0) for g in groups))), 't_groups_s': float(sum((g['t_s'] for g in groups))), 't_tables_s': float(sum((run.get('t_tables_s', 0.0) for run in runs))), 't_runs_s': float(sum((run.get('t_total_s', 0.0) for run in runs))), 'peak_rss_gb': max([g.get('peak_rss_gb', 0.0) for g in groups] + [0.0]), 'gpu_peak_gb': max([g.get('gpu_peak_gb', 0.0) for g in groups] + [0.0])}
    if s['t_windows_s'] > 0:
        s['windows_per_s'] = len(wins) / s['t_windows_s']
    if s['t_groups_s'] > 0:
        s['windows_per_s_incl_previews'] = len(wins) / s['t_groups_s']
    rois = [r for g in groups for r in g.get('rois', [])]
    if rois:
        pair = [r for r in rois if r['new_kernels'] > 0 and len(r['shots']) >= 2]
        single = [r for r in rois if r['new_kernels'] > 0 and len(r['shots']) == 1]
        if pair:
            s['s_per_node_pair'] = float(np.median([r['t_s'] / max(r['n_nodes'], 1) for r in pair]))
            s['t_pair_roi_mean_s'] = float(np.mean([r['t_s'] for r in pair]))
        if single:
            s['s_per_node_single'] = float(np.median([r['t_s'] / max(r['n_nodes'], 1) for r in single]))
            s['t_single_roi_mean_s'] = float(np.mean([r['t_s'] for r in single]))
        s['new_kernels_per_node'] = float(sum((r['new_kernels'] for r in rois)) / max(sum((r['n_nodes'] for r in rois)), 1))
    if kern:
        s['s_per_node'] = float(np.median([w['t_s'] / max(w['n_nodes'], 1) for w in kern]))
        s['t_kernel_window_mean_s'] = float(np.mean([w['t_s'] for w in kern]))
        s['margin_px'] = int(np.median([w['margin_px'] for w in kern]))
        s['nodes_per_window_mean'] = float(np.mean([w['n_nodes'] for w in kern]))
    if cached:
        s['t_cached_window_mean_s'] = float(np.mean([w['t_s'] for w in cached]))
    by_size: dict = {}
    for w in kern:
        by_size.setdefault(int(w['size']), []).append(w['t_s'])
    s['t_kernel_window_by_size_s'] = {str(k): float(np.mean(v)) for k, v in sorted(by_size.items())}
    return s
