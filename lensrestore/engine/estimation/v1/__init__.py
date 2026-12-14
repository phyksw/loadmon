from __future__ import annotations
from typing import Any, Mapping, Optional, Sequence
DEFAULT_LEARN_V1_CONFIG: dict[str, Any] = {'tier': 2, 'psf_source': 'classical_pr', 'tilt': 'geometry', 'cv_holdout': 0.2, 'extrap': 'cv', 'export_tokens': True, 'noise': False}
OWNER = 'LEARN'

def validate_config(config: Optional[Mapping]) -> dict:
    cfg = dict(DEFAULT_LEARN_V1_CONFIG)
    for k, v in dict(config or {}).items():
        if k not in cfg:
            raise ValueError(f'unknown lens learning v1 config key {k!r} (known: {sorted(cfg)})')
        cfg[k] = v
    return cfg

def estimate_v1_from_captures(capture_dirs: Sequence[Any], design_hint: Optional[Mapping]=None, config: Optional[Mapping]=None):
    from lensrestore.engine.estimation.v1.estimate_v1 import estimate_v1_from_captures as _f
    return _f(capture_dirs, design_hint=design_hint, config=config)
