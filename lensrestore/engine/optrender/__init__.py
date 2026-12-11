from __future__ import annotations
import importlib
from typing import Any
VERSION = '1.2.0'
_EXPORTS = {'Prescription': 'lensrestore.engine.optrender.lens', 'Tracer': 'lensrestore.engine.optrender.lens', 'SpectralModel': 'lensrestore.engine.optrender.spectral', 'default_spectral': 'lensrestore.engine.optrender.spectral', 'SensorGeometry': 'lensrestore.engine.optrender.sensor', 'load_sensor_config': 'lensrestore.engine.optrender.sensor', 'native_window_fields': 'lensrestore.engine.optrender.sensor', 'Misalignment': 'lensrestore.engine.optrender.sensor', 'OpticalUnit': 'lensrestore.engine.optrender.units', 'make_unit': 'lensrestore.engine.optrender.units', 'load_unit': 'lensrestore.engine.optrender.units', 'load_tolerance_config': 'lensrestore.engine.optrender.units', 'UnitTables': 'lensrestore.engine.optrender.tables', 'build_tables': 'lensrestore.engine.optrender.tables', 'load_or_build_tables': 'lensrestore.engine.optrender.tables', 'OpticalRenderer': 'lensrestore.engine.optrender.render', 'render_preview': 'lensrestore.engine.optrender.render', 'render_window': 'lensrestore.engine.optrender.render', 'make_scene': 'lensrestore.engine.optrender.scenes', 'FlatScene': 'lensrestore.engine.optrender.scenes', 'SlantedSquareScene': 'lensrestore.engine.optrender.scenes', 'SiemensStarScene': 'lensrestore.engine.optrender.scenes', 'DeadLeavesScene': 'lensrestore.engine.optrender.scenes', 'ImageScene': 'lensrestore.engine.optrender.scenes', 'chart_scene': 'lensrestore.engine.optrender.scenes', 'chart_to_scene_uv': 'lensrestore.engine.optrender.scenes', 'scene_uv_to_sensor': 'lensrestore.engine.optrender.scenes', 'sensor_to_scene_uv': 'lensrestore.engine.optrender.scenes', 'mc_render': 'lensrestore.engine.optrender.mc_render', 'save_rendered': 'lensrestore.engine.optrender.io', 'load_rendered': 'lensrestore.engine.optrender.io', 'provenance_for': 'lensrestore.engine.optrender.io'}
__all__ = sorted(_EXPORTS) + ['VERSION']

def __getattr__(name: str) -> Any:
    mod = _EXPORTS.get(name)
    if mod is None:
        raise AttributeError(f"module 'lensrestore.engine.optrender' has no attribute {name!r}")
    return getattr(importlib.import_module(mod), name)
