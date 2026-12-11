from typing import Any, Mapping, Optional
RESTORE_MODELS = ('v0', 'v1')

def _is_v2(state: Any) -> bool:
    return int(getattr(state, 'contract_version', 1) or 1) >= 2

def restore_images(images: Mapping[str, Any], meta: Mapping[str, Any], lens_slim: Any, lens_target: Any, config: Optional[Mapping[str, Any]]=None) -> dict:
    cfg = dict(config or {})
    info_out = cfg.pop('info_out', None)
    if lens_slim is None or lens_target is None:
        raise ValueError("restore_images needs both lens states (the 'none' pipeline does not call restoration)")
    any_v2 = _is_v2(lens_slim) or _is_v2(lens_target)
    model = str(cfg.pop('model', None) or ('v1' if any_v2 else 'v0'))
    if model not in RESTORE_MODELS:
        raise ValueError(f"config['model'] must be one of {RESTORE_MODELS}, got {model!r}")
    if model == 'v1':
        from lensrestore.engine.restoration.v1 import restore_v1
        return restore_v1(images, meta, lens_slim, lens_target, cfg, info_out=info_out)
    from lensrestore.engine.restoration.io_views import restore_views
    allow_lossy = bool(cfg.pop('allow_lossy_v1', False))
    if any_v2:
        if not allow_lossy:
            raise ValueError("restoration v0 refuses LensState v2 inputs (contract v1 only); use config['model'] = 'v1', or set config['allow_lossy_v1'] = True to convert them with the LOSSY to_v1")
        from lensrestore.engine.core.lens_state_convert import to_v1
        reps = {}
        if _is_v2(lens_slim):
            lens_slim, reps['slim'] = to_v1(lens_slim)
        if _is_v2(lens_target):
            lens_target, reps['target'] = to_v1(lens_target)
        if info_out is not None:
            info_out['lossy_v1'] = {k: {'geometry_max_px': r['geometry']['max_px'], 'ri_max_pct': r['ri']['max_pct']} for k, r in reps.items()}
    return restore_views(images, meta, lens_slim, lens_target, cfg, info_out=info_out)
