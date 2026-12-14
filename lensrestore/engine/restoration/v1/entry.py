from __future__ import annotations
import time
from typing import Any, Mapping, Optional
import numpy as np
__all__ = ['restore_v1', 'convert_state']
_CONVERTED: dict = {}

def convert_state(state: Any) -> tuple[Any, Optional[dict]]:
    from lensrestore.engine.core.lens_state_v2 import is_v2
    if is_v2(state):
        return (state, None)
    from lensrestore.engine.core.lens_state_convert import to_v2
    from lensrestore.engine.restoration.v1.windows import state_fingerprint
    fp = state_fingerprint(state)
    if fp not in _CONVERTED:
        st, rep = to_v2(state)
        _CONVERTED[fp] = (st, {'from': 'v1', 'accepted': rep.get('accepted'), 'lossy': rep.get('lossy'), 'geometry_max_px': (rep.get('geometry') or {}).get('max_px'), 'ri_max_pct': (rep.get('ri') or {}).get('max_pct')})
        while len(_CONVERTED) > 8:
            _CONVERTED.pop(next(iter(_CONVERTED)))
    return _CONVERTED[fp]

def _chw(a: Any, layout: str) -> tuple[np.ndarray, bool]:
    a = np.asarray(a, dtype=np.float32)
    if a.ndim != 3:
        raise ValueError(f'view must be a 3-D image, got shape {a.shape}')
    if layout == 'HWC' or (layout != 'CHW' and a.shape[-1] in (1, 3) and (a.shape[0] not in (1, 3))):
        return (np.ascontiguousarray(a.transpose(2, 0, 1)), True)
    return (a, False)

def _view_spec(name: str, img: np.ndarray, meta: Mapping, W: int, H: int) -> tuple[list, int]:
    w = dict((meta.get('windows') or {}).get(name) or {})
    b = int(w.get('bin') or (meta.get('binning') or {}).get(name) or (4 if name.startswith('preview') else 1))
    box = w.get('box')
    if box is None:
        box = [0, 0, W, H] if b > 1 else [0, 0, img.shape[-1], img.shape[-2]]
    box = [int(v) for v in box]
    if (box[3] - box[1], box[2] - box[0]) != (img.shape[-2] * b, img.shape[-1] * b):
        raise ValueError(f'view {name!r}: box {box} (bin {b}) does not match the image {img.shape[-2:]}')
    if not (0 <= box[0] < box[2] <= W and 0 <= box[1] < box[3] <= H):
        raise ValueError(f'view {name!r}: box {box} outside the {W} x {H} sensor')
    if b == 1 and (box[2] - box[0] > 1024 or box[3] - box[1] > 1024):
        raise ValueError(f'view {name!r}: native windows larger than 1024 px are never processed')
    return (box, b)

def _gnorm(plan: Any, cfg: Optional[Mapping]=None) -> np.ndarray:
    from lensrestore.engine.restoration.v1.transfer import apply_sv_transfer
    if plan.gnorm is None:
        lay = plan.layout
        one = np.ones((lay.H, lay.W))
        plan.gnorm = np.stack([apply_sv_transfer(one, plan.T[c], lay.ex, lay.ey, lay.R, lay.N) for c in range(plan.T.shape[0])]).astype(np.float32)
    return plan.gnorm

def _apply(plan: Any, a: np.ndarray, flat_norm: bool=True, exposure: Optional[np.ndarray]=None) -> np.ndarray:
    from lensrestore.engine.restoration.v1.remap import resample, spline_coefficients
    from lensrestore.engine.restoration.v1.transfer import apply_sv_transfer
    lay = plan.layout
    g = _gnorm(plan) if flat_norm else None
    ext = getattr(plan, 'ext', None)
    out = np.empty(a.shape, np.float32)
    for c in range(a.shape[0]):
        x = a[c].astype(np.float64) / np.maximum(plan.ri_s[c].astype(np.float64), 1e-12)
        if ext is None:
            J = resample(spline_coefficients(x), plan.col[c], plan.row[c])
            Y = apply_sv_transfer(J, plan.T[c], lay.ex, lay.ey, lay.R, lay.N)
        else:
            from lensrestore.engine.restoration.v1.fixes import context_pad
            coef = spline_coefficients(x)
            J = resample(coef, plan.col[c], plan.row[c])
            Y = apply_sv_transfer(J, plan.T[c], lay.ex, lay.ey, lay.R, lay.N, pad=context_pad(J, coef, ext, c))
        if g is not None:
            Y = Y / np.maximum(g[c].astype(np.float64), 0.5)
        out[c] = (Y * plan.ri_t[c]).astype(np.float32)
        if exposure is not None:
            out[c] *= exposure[c]
    return out

def restore_v1(images: Mapping[str, Any], meta: Mapping[str, Any], lens_slim: Any, lens_target: Any, config: Optional[Mapping]=None, info_out: Optional[dict]=None) -> dict:
    from lensrestore.engine.restoration.v1 import validate_config
    from lensrestore.engine.restoration.v1.transfer import validate_nsr_map
    from lensrestore.engine.restoration.v1.windows import cache_info, get_view_plan, state_fingerprint
    t_all = time.perf_counter()
    cfg = validate_config(config)
    ls, rep_s = convert_state(lens_slim)
    lt, rep_t = convert_state(lens_target)
    if ls.n_channels != lt.n_channels:
        raise ValueError('slim and target states must have the same channels')
    if (ls.sensor.width_px, ls.sensor.height_px) != (lt.sensor.width_px, lt.sensor.height_px):
        raise ValueError('slim and target states must describe the same sensor')
    W, H = (int(lt.sensor.width_px), int(lt.sensor.height_px))
    s = meta.get('sensor') or {}
    if s.get('width_px') and (int(s['width_px']), int(s['height_px'])) != (W, H):
        raise ValueError(f"meta sensor {s.get('width_px')} x {s.get('height_px')} != the states' {W} x {H}")
    noise_note = None
    if cfg['noise']:
        rn, gn = (float(ls.sensor.read_noise), float(ls.sensor.shot_noise_gain))
        if rn == 0.0 and gn == 0.0:
            noise_note = 'noise=True but the slim sensor model has zero read / shot noise: constant NSR only'
        else:
            raise NotImplementedError('restoration v1 noise-aware NSR is not available; use nsr / nsr_map')
    nsr_map = validate_nsr_map(cfg['nsr_map'], lt.n_channels, ls.psf.field_r)
    expo = None
    if cfg.get('exposure_gain') is not None:
        from lensrestore.engine.restoration.v1.fixes import exposure_vector
        expo = exposure_vector(cfg['exposure_gain'], lt.n_channels)
    fp_s, fp_t = (state_fingerprint(ls), state_fingerprint(lt))
    layout = str(meta.get('layout', 'CHW')).upper()
    out: dict = {}
    views: dict = {}
    for name, img in images.items():
        t0 = time.perf_counter()
        a, transposed = _chw(img, layout)
        if a.shape[0] != lt.n_channels:
            raise ValueError(f'view {name!r} has {a.shape[0]} channels, the lenses {lt.n_channels}')
        box, b = _view_spec(name, a, meta, W, H)
        plan, hit = get_view_plan(ls, lt, fp_s, fp_t, box, b, a.shape[-2:], cfg, nsr_map=nsr_map, use_cache=bool(cfg['cache']))
        t1 = time.perf_counter()
        r = _apply(plan, a, bool(cfg['flat_norm']), expo)
        vi = {'cache_hit': hit, 'plan': plan.info if not hit else {'timing_s': plan.info.get('timing_s'), 'n_nodes': plan.info.get('n_nodes')}, 'seconds_plan': round(t1 - t0, 3), 'seconds_apply': round(time.perf_counter() - t1, 3), 'bin': b, 'box': box, 'n_nodes': plan.layout.n_nodes, 'node_grid': [len(plan.layout.ey), len(plan.layout.ex)]}
        views[name] = vi
        out[name] = np.ascontiguousarray(r.transpose(1, 2, 0)) if transposed else r
    if info_out is not None:
        import lensrestore.engine.restoration.v1 as _pkg
        fixd = dict(getattr(_pkg, 'FIX_DEFAULTS', {}), nsr_rel=None, edge_fit=None)
        info_out.update({'views': views, 'config': {k: v if k not in ('nsr_map', 'node_transfer') else None if v is None else 'given' for k, v in cfg.items() if not (k in fixd and v == fixd[k])}, 'model_name': 'v1 (RI_s divide -> per-channel exact remap -> sensor-frame Wiener transfer -> RI_t)', 'noise': bool(cfg['noise']), 'noise_note': noise_note, 'converted': {k: v for k, v in (('slim', rep_s), ('target', rep_t)) if v is not None}, 'cache': cache_info(), 'seconds': round(time.perf_counter() - t_all, 3), 'fingerprints': {'slim': fp_s[:12], 'target': fp_t[:12]}})
    return out
