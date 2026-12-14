from __future__ import annotations
from typing import Any, Mapping, Optional
DEFAULT_RESTORE_V1_CONFIG: dict[str, Any] = {'node_px': 16, 'preview_node_px': 64, 'nsr': 0.003, 'nsr_map': None, 'nsr_rel': None, 'edge_fit': None, 'alias_nsr': False, 'noise': False, 'tile_margin_px': 32, 'preview_tile_margin_px': 32, 'psf_half_px': 24, 'psf_supersample': 5, 'n_pupil': 64, 'table_dr': 0.02, 'remap_grid_px': 2.0, 'preview_remap_grid_px': 8.0, 'flat_norm': True, 'cache': True, 'node_transfer': None, 'nyquist_taper': None, 'kernel_taper': None, 'tile_margin_auto_px': None, 'tile_margin_auto_spill': 0.05, 'kernel_spill_limit': None, 'exposure_gain': None, 'edge_context': False}
FIX_DEFAULTS: dict[str, Any] = {k: DEFAULT_RESTORE_V1_CONFIG[k] for k in ('nyquist_taper', 'kernel_taper', 'tile_margin_auto_px', 'tile_margin_auto_spill', 'kernel_spill_limit', 'exposure_gain', 'edge_context')}
OWNER = 'RESTORE'

def validate_config(config: Optional[Mapping]) -> dict:
    cfg = dict(DEFAULT_RESTORE_V1_CONFIG)
    for k, v in dict(config or {}).items():
        if k not in cfg:
            raise ValueError(f'unknown restoration v1 config key {k!r} (known: {sorted(cfg)})')
        cfg[k] = v
    for k in ('node_px', 'preview_node_px', 'tile_margin_px', 'preview_tile_margin_px', 'psf_half_px'):
        if not float(cfg[k]) > 0:
            raise ValueError(f'restoration v1 config {k} must be > 0')
    if not float(cfg['nsr']) > 0:
        raise ValueError('restoration v1 config nsr must be > 0')
    rel = cfg['nsr_rel']
    if rel is not None:
        if not isinstance(rel, Mapping) or set(rel) - {'lam', 'f0', 'p'} or 'lam' not in rel:
            raise ValueError("restoration v1 config nsr_rel must be {'lam': > 0, 'f0': > 0, 'p': >= 0} (f0 and p optional)")
        if not (float(rel['lam']) > 0 and float(rel.get('f0', 1.0)) > 0 and (float(rel.get('p', 0.0)) >= 0)):
            raise ValueError('restoration v1 config nsr_rel needs lam > 0, f0 > 0 and p >= 0')
    if cfg['edge_fit'] is not None:
        from lensrestore.engine.restoration.v1.edge_fit import options
        options(cfg['edge_fit'])
    if int(cfg['psf_supersample']) % 2 == 0:
        raise ValueError('restoration v1 config psf_supersample must be odd')
    if any((cfg[k] is not None and cfg[k] is not False for k in FIX_DEFAULTS if k != 'tile_margin_auto_spill')):
        from lensrestore.engine.restoration.v1.fixes import validate_fix_config
        validate_fix_config(cfg)
    return cfg

def restore_v1(images: Mapping[str, Any], meta: Mapping[str, Any], lens_slim: Any, lens_target: Any, config: Optional[Mapping]=None, info_out: Optional[dict]=None) -> dict:
    from lensrestore.engine.restoration.v1.entry import restore_v1 as _impl
    return _impl(images, meta, lens_slim, lens_target, config, info_out=info_out)
