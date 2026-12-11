# -*- coding: utf-8 -*-
"""Test setup: make ``lensrestore`` importable from the release folder and keep the linear algebra library to two
threads (short tests, no need to load every core)."""
import os
import sys
from pathlib import Path

for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_k, "2")

_RELEASE = Path(__file__).resolve().parents[2]
if str(_RELEASE) not in sys.path:
    sys.path.insert(0, str(_RELEASE))
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
