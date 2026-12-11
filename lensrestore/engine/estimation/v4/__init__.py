from __future__ import annotations
from typing import Any, Mapping, Optional, Sequence
from lensrestore.engine.estimation.v3 import DEFAULT_LEARN_V3_CONFIG
from lensrestore.engine.estimation.v3 import validate_config as _validate_v3
V4_KEYS: dict[str, Any] = {'psf_form': 'standard', 'psf_asbuilt': False, 'psf_k': 9, 'psf_axis_r': 0.03, 'psf_focus_position': 'pin', 'psf_cofit_gain': 1.0, 'psf_cofit_floor_px': 0.01, 'psf_breathing': 'predicted', 'psf_continuity_mu': 0.001, 'psf_continuity_scale': 0.05, 'psf_max_iter': 25, 'psf_tol': 3e-06, 'psf_panels_per_group': 1, 'psf_group_gap': 0.006, 'psf_field_interp': 'hermite', 'psf_slopes': 'dotspan', 'psf_slope_fd_floor': 0.02, 'psf_node_step': 0.0125, 'psf_group_seconds_guess': 60.0, 'psf_infocus_extra': 'dot_grid', 'geometry_cache_from': None}
DEFAULT_LEARN_V4_CONFIG: dict[str, Any] = {**DEFAULT_LEARN_V3_CONFIG, **V4_KEYS}

def validate_config(config: Optional[Mapping]) -> dict:
    from lensrestore.engine.estimation.psf_quick import tf_v4 as T4
    cfg_in = dict(config or {})
    v4 = {k: cfg_in.pop(k) for k in list(cfg_in) if k in V4_KEYS}
    cfg = _validate_v3(cfg_in)
    cfg.update(V4_KEYS)
    cfg.update(v4)
    if cfg['psf_form'] not in T4.FORM_DEGREES:
        raise ValueError(f'psf_form must be one of {tuple(T4.FORM_DEGREES)}')
    if int(cfg['psf_k']) < 1:
        raise ValueError('psf_k must be >= 1')
    if cfg['psf_focus_position'] not in T4.FOCUS_MODES:
        raise ValueError(f'psf_focus_position must be one of {T4.FOCUS_MODES}')
    if cfg['psf_breathing'] not in ('predicted', 'off'):
        raise ValueError("psf_breathing must be 'predicted' or 'off'")
    if cfg['psf_field_interp'] not in T4.INTERPS:
        raise ValueError(f'psf_field_interp must be one of {T4.INTERPS}')
    if cfg['psf_slopes'] not in T4.SLOPE_RULES:
        raise ValueError(f'psf_slopes must be one of {T4.SLOPE_RULES}')
    if int(cfg['psf_panels_per_group']) < 1 or not float(cfg['psf_node_step']) > 0:
        raise ValueError('psf_panels_per_group >= 1 and psf_node_step > 0')
    if not float(cfg['psf_group_gap']) > 0:
        raise ValueError('psf_group_gap must be > 0')
    if not float(cfg['psf_continuity_mu']) >= 0 or not float(cfg['psf_continuity_scale']) > 0:
        raise ValueError('psf_continuity_mu >= 0 and psf_continuity_scale > 0')
    if cfg['psf_infocus_extra'] not in ('off', 'dot_grid'):
        raise ValueError("psf_infocus_extra must be 'off' or 'dot_grid'")
    return cfg

def estimate_v4_from_captures(capture_dirs: Sequence[Any], design_hint: Optional[Mapping]=None, config: Optional[Mapping]=None):
    from lensrestore.engine.estimation.v4.estimate_v4 import estimate_v4_from_captures as _f
    return _f(capture_dirs, design_hint=design_hint, config=config)
