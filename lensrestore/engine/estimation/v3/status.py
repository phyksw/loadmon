from __future__ import annotations
from typing import Any, Optional
OK = 'ok'
PARTIAL_PSF = 'partial:psf_out_of_time'
GEOMETRY_ONLY = 'geometry_only:psf_stage_disabled'
FAIL_HINT = 'failed:design_hint_missing'
FAIL_NO_SETS = 'failed:no_usable_capture_set'
FAIL_GEOMETRY = 'failed:geometry_not_converged'
FAIL_TF_MISSING = 'failed:through_focus_missing'
FAIL_PSF = 'failed:psf_block_not_run'
PRECEDENCE = (FAIL_HINT, FAIL_NO_SETS, FAIL_GEOMETRY, FAIL_TF_MISSING, FAIL_PSF, PARTIAL_PSF, GEOMETRY_ONLY, OK)
ALL = PRECEDENCE
RESUMABLE = (PARTIAL_PSF,)

def worst(codes) -> str:
    codes = set(codes)
    for s in PRECEDENCE:
        if s in codes:
            return s
    return OK

def is_ok(status: str) -> bool:
    return status == OK

class LEARNv3Error(RuntimeError):

    def __init__(self, status: str, diagnostics: dict, state: Optional[Any]=None):
        super().__init__(f'lens learning v3: {status}: {'; '.join((str(f.get('message', '')) for f in diagnostics.get('failures', [])))}'[:600])
        self.status = status
        self.diagnostics = diagnostics
        self.state = state
