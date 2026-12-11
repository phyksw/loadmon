from __future__ import annotations
from typing import Any, Sequence
import numpy as np
MODES = ('off', 'fit', 'coma')

def split(mode: str) -> tuple[float, float]:
    if mode == 'coma':
        return (2.0 / 3.0, 1.0 / 3.0)
    return (1.0, 0.0) if mode == 'fit' else (0.0, 0.0)

def cauchy_dev(lam_um: Sequence[float], weights: Sequence[float]) -> np.ndarray:
    lam = np.asarray(lam_um, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    w = w / w.sum()
    b = lam ** (-2)
    return b - float((w * b).sum())

def z3_per_unit(lam_um: Sequence[float], weights: Sequence[float], s_tan: Any, fno: float, pitch_um: float) -> np.ndarray:
    lam = np.asarray(lam_um, dtype=np.float64)
    s = np.asarray(s_tan, dtype=np.float64)
    return -cauchy_dev(lam, weights) * float(pitch_um) * s[..., None] / (2.0 * float(fno) * lam)

def shift_px(amp: Any, lam_um: Sequence[float], weights: Sequence[float]) -> np.ndarray:
    return np.asarray(amp, dtype=np.float64)[..., None] * cauchy_dev(lam_um, weights)
