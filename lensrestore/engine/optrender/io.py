from __future__ import annotations
import json
import os
import time
from pathlib import Path
from typing import Any, Optional
import numpy as np

def public_spectral(sp: Optional[dict]) -> Optional[dict]:
    if not sp:
        return sp
    if str(sp.get('rule', '')).startswith('gauss-hermite-'):
        return sp
    info = sp.get('info', {}) or {}
    return {'rule': sp.get('rule'), 'channels': sp.get('channels'), 'scene_assumption': sp.get('scene_assumption'), 'status': info.get('status'), 'config_sha256': info.get('config_sha256'), 'photon_weighting': info.get('photon_weighting'), 'channel_stats': info.get('channel_stats'), 'note': 'representative CFA x QE x IR-cut sensor model (configs/sensors); per-unit Gauss nodes private'}

def provenance_for(tables, *, bin: int, window: Optional[list], scene: Any=None, extra: Optional[dict]=None) -> dict:
    from lensrestore.engine.optrender import VERSION
    m = tables.meta
    prov = {'renderer': 'optrender', 'version': VERSION, 'table_version': m.get('version'), 'design': m['design'], 'unit_seed': m['seed'], 'unit_tag': m['tag'], 'prescription_hash': m['prescription_hash'], 'unit_hash': m['unit_hash'], 'tolerance_values': m.get('tolerance_values', {}), 'misalignment': m.get('misalignment', {}), 'refocus': m.get('refocus', {}), 'sensor': dict(m.get('sensor', {}), config=m.get('sensor_config')), 'bin': int(bin), 'effective_pixel_um': float(m['pitch_mm']) * 1000.0 * int(bin), 'window': window, 'noise': False, 'created_by': f'lensrestore.engine.optrender (pid {os.getpid()})', 'created': time.strftime('%Y-%m-%d %H:%M:%S'), 'spectral': public_spectral(m.get('spectral')), 'spectral_quadrature': {k: (m.get('spectral') or {}).get(k) for k in ('wavelengths_um', 'weights', 'ref_index', 'counts', 'channel_of')}, 'units': 'linear relative irradiance per channel; uniform radiance 1 -> 1 at the paraxial on-axis reference (A_stop T(0) / s0^2)', 'table_impl': m.get('impl'), 'focus_range_um': m.get('focus_range_um'), 'flux_weighting': m.get('flux_weighting', '|U|^2 (renderer 1.0)')}
    cap = m.get('capture')
    if cap:
        prov['energy_capture'] = {k: cap.get(k) for k in ('window_half_um', 'window_half_needed_um', 'window_capped', 'channel_min_r_le_1', 'channel_max_r_le_1', 'node_r', 'lost_by_node_rgb')}
        prov['energy_capture']['policy'] = 'kernel core keeps the in-window energy eps (Parseval, physical total); 1 - eps re-added as an r^-3 halo outside the window'
    if scene is not None:
        prov['scene'] = scene.describe() if hasattr(scene, 'describe') else str(scene)
    if extra:
        prov.update(extra)
    return prov

def save_rendered(path_stem: str | Path, img_chw: np.ndarray, provenance: dict, png_scale: float=1.0) -> dict:
    import cv2
    stem = Path(path_stem)
    stem.parent.mkdir(parents=True, exist_ok=True)
    a = np.asarray(img_chw, dtype=np.float32)
    if a.ndim != 3:
        raise ValueError('expected (C, H, W)')
    hwc = np.ascontiguousarray(a.transpose(1, 2, 0))
    np.save(stem.with_suffix('.npy'), hwc)
    q = np.clip(np.round(hwc / png_scale * 65535.0), 0, 65535).astype(np.uint16)
    if q.shape[2] == 3:
        q = q[:, :, ::-1]
    ok, buf = cv2.imencode('.png', q)
    if not ok:
        raise IOError('PNG encoding failed')
    stem.with_suffix('.png').write_bytes(buf.tobytes())
    prov = dict(provenance, png_scale=float(png_scale), shape_hwc=list(hwc.shape), dtype_npy='float32', png='16-bit linear, value * 65535 / png_scale, clipped', files={'npy': stem.with_suffix('.npy').name, 'png': stem.with_suffix('.png').name})
    stem.with_suffix('.json').write_text(json.dumps(prov, indent=1, default=float), encoding='utf-8')
    return prov

def load_rendered(path_stem: str | Path, prefer: str='npy') -> tuple[np.ndarray, dict]:
    import cv2
    stem = Path(path_stem)
    if stem.suffix in ('.npy', '.png', '.json'):
        stem = stem.with_suffix('')
    prov = json.loads(stem.with_suffix('.json').read_text(encoding='utf-8'))
    if prefer == 'png':
        q = cv2.imdecode(np.frombuffer(stem.with_suffix('.png').read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
        if q.ndim == 3:
            q = q[:, :, ::-1]
        hwc = q.astype(np.float32) / 65535.0 * float(prov.get('png_scale', 1.0))
    else:
        hwc = np.load(stem.with_suffix('.npy'))
    if hwc.ndim == 2:
        hwc = hwc[..., None]
    return (np.ascontiguousarray(hwc.transpose(2, 0, 1)), prov)
