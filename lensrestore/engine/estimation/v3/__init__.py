from __future__ import annotations
from typing import Any, Mapping, Optional, Sequence
DEFAULT_LEARN_V3_CONFIG: dict[str, Any] = {'tier': 2, 'noise': False, 'strict': False, 'cv_holdout': 0.2, 'extrap': 'cv', 'geometry_loss': 'cauchy', 'geometry_reject_k': 8.0, 'geometry_reject_floor_px': 0.15, 'geometry_accept_rms_px': 0.05, 'geometry_max_reject_frac': 0.2, 'geometry_agree_px': 0.01, 'geometry_try_p': True, 'micro_dot_tokens': True, 'micro_dot_sigma_px': 0.05, 'micro_dot_trunc_gain': 3.0, 'export_tokens': True, 'psf': True, 'max_panels': 6, 'min_panel_dots': 3, 'dots_per_panel': 6, 'psf_min_planes': 3, 'psf_nfev': 14, 'psf_nfev_screen': 6, 'psf_starts_keep': 2, 'psf_focus_anchor': 'contract', 'psf_focus_pin_sigma_px': 0.0005, 'psf_ref_half_px': 24, 'psf_shift_sigma_focus_px': 0.07, 'psf_shift_sigma_tf_px': 0.2, 'psf_zernike_bound': 2.0, 'psf_half_px': 10, 'patch_half_px': 8, 'psf_n_pupil': 48, 'psf_min_q': 2.0, 'tf_defocus_law': 'oblique', 'psf_inband_tilt': 'off', 'psf_inband_chain_sigma': 0.4, 'psf_inband_two_signs': True, 'psf_inband_sign': 'global', 'pupil_clip_lo': 0.06, 'pupil_clip_hi': 1.3, 'psf_on_failed_geometry': False, 'psf_panel_seconds_guess': 45.0, 'time_budget_s': 420.0, 'cache': True, 'cache_dir': None}
OWNER = 'LEARN'

def validate_config(config: Optional[Mapping]) -> dict:
    cfg = dict(DEFAULT_LEARN_V3_CONFIG)
    for k, v in dict(config or {}).items():
        if k not in cfg:
            raise ValueError(f'unknown lens learning v3 config key {k!r} (known: {sorted(cfg)})')
        cfg[k] = v
    if int(cfg['tier']) != 2:
        raise ValueError('lens learning v3 supports tier 2 only (spec values; no prescription)')
    if cfg['noise']:
        raise ValueError('lens learning v3: noise must be False')
    if cfg['tf_defocus_law'] not in ('paraxial', 'oblique'):
        raise ValueError("tf_defocus_law must be 'paraxial' or 'oblique'")
    if cfg['psf_inband_tilt'] not in ('off', 'fit', 'coma'):
        raise ValueError("psf_inband_tilt must be 'off', 'fit' or 'coma'")
    if not float(cfg['psf_inband_chain_sigma']) >= 0:
        raise ValueError('psf_inband_chain_sigma must be >= 0')
    if cfg['psf_inband_sign'] not in ('global', 'panel'):
        raise ValueError("psf_inband_sign must be 'global' or 'panel'")
    if cfg['extrap'] not in ('cv', 'none', 'linear', 'quadratic', 'cubic'):
        raise ValueError('extrap must be cv | none | linear | quadratic | cubic')
    if not float(cfg['pupil_clip_lo']) > 0.05 or float(cfg['pupil_clip_lo']) > 0.08:
        raise ValueError('pupil_clip_lo must be in (0.05, 0.08]')
    if int(cfg['max_panels']) < 1 or int(cfg['psf_min_planes']) < 3:
        raise ValueError('max_panels >= 1 and psf_min_planes >= 3')
    if int(cfg['patch_half_px']) > int(cfg['psf_half_px']):
        raise ValueError('patch_half_px must not exceed psf_half_px')
    if cfg['psf_focus_anchor'] not in ('contract', 'measured'):
        raise ValueError("psf_focus_anchor must be 'contract' or 'measured'")
    if int(cfg['psf_ref_half_px']) < int(cfg['psf_half_px']) or not float(cfg['psf_focus_pin_sigma_px']) > 0:
        raise ValueError('psf_ref_half_px >= psf_half_px and psf_focus_pin_sigma_px > 0')
    if not float(cfg['micro_dot_trunc_gain']) >= 0:
        raise ValueError('micro_dot_trunc_gain must be >= 0')
    return cfg

def estimate_v3_from_captures(capture_dirs: Sequence[Any], design_hint: Optional[Mapping]=None, config: Optional[Mapping]=None):
    from lensrestore.engine.estimation.v3.estimate_v3 import estimate_v3_from_captures as _f
    return _f(capture_dirs, design_hint=design_hint, config=config)
