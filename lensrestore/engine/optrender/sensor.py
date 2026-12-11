from __future__ import annotations
from lensrestore.engine.core.manifest import _rel_to_root
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional, Sequence
import numpy as np
import yaml
from lensrestore.engine.core.manifest import PROJECT_ROOT
SENSOR_CFG = __import__('pathlib').Path(__import__('os').environ.get('LENSRESTORE_SENSOR') or PROJECT_ROOT / 'configs' / 'sensors' / 'example.yaml')

def load_sensor_config(path: str | Path=SENSOR_CFG) -> dict:
    cfg = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    cfg['_path'] = str(_rel_to_root(Path(path).resolve()).as_posix()) if Path(path).resolve().is_relative_to(PROJECT_ROOT) else str(path)
    return cfg

@dataclass
class Misalignment:
    tilt_x_deg: float = 0.0
    tilt_y_deg: float = 0.0
    rot_deg: float = 0.0
    shift_x_um: float = 0.0
    shift_y_um: float = 0.0

    def rotation(self) -> np.ndarray:
        tx, ty, rz = (math.radians(v) for v in (self.tilt_x_deg, self.tilt_y_deg, self.rot_deg))
        Rx = np.array([[1, 0, 0], [0, math.cos(tx), -math.sin(tx)], [0, math.sin(tx), math.cos(tx)]])
        Ry = np.array([[math.cos(ty), 0, math.sin(ty)], [0, 1, 0], [-math.sin(ty), 0, math.cos(ty)]])
        Rz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]])
        return Rz @ Ry @ Rx

    def is_zero(self) -> bool:
        return all((abs(v) < 1e-15 for v in asdict(self).values()))

    def to_dict(self) -> dict:
        return {k: float(v) for k, v in asdict(self).items()}

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> 'Misalignment':
        return cls(**{k: float(v) for k, v in (d or {}).items() if k in cls.__dataclass_fields__})

@dataclass
class SensorGeometry:
    width_px: int
    height_px: int
    pitch_mm: float
    z_img_mm: float
    mis: Misalignment

    @classmethod
    def from_config(cls, cfg: dict, z_img_mm: float, mis: Optional[Misalignment]=None) -> 'SensorGeometry':
        return cls(int(cfg['width_px']), int(cfg['height_px']), float(cfg['pixel_pitch_um']) * 0.001, float(z_img_mm), mis or Misalignment())

    @property
    def cx(self) -> float:
        return (self.width_px - 1) / 2.0

    @property
    def cy(self) -> float:
        return (self.height_px - 1) / 2.0

    @property
    def rho_max_mm(self) -> float:
        return 0.5 * math.hypot(self.width_px, self.height_px) * self.pitch_mm

    @property
    def rho_max_px(self) -> float:
        return 0.5 * math.hypot(self.width_px, self.height_px)

    def frame(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        R = self.mis.rotation()
        O = np.array([self.mis.shift_x_um * 0.001, self.mis.shift_y_um * 0.001, self.z_img_mm])
        return (O, R[:, 0].copy(), R[:, 1].copy(), R[:, 2].copy())

    def pixel_to_ab(self, u_px, v_px):
        return ((np.asarray(u_px) - self.cx) * self.pitch_mm, (np.asarray(v_px) - self.cy) * self.pitch_mm)

    def ab_to_pixel(self, a, b):
        return (np.asarray(a) / self.pitch_mm + self.cx, np.asarray(b) / self.pitch_mm + self.cy)

    def to_dict(self) -> dict:
        return {'width_px': self.width_px, 'height_px': self.height_px, 'pitch_um': self.pitch_mm * 1000.0, 'z_img_mm': self.z_img_mm, 'misalignment': self.mis.to_dict()}

def native_window_fields(cfg: Optional[dict]=None, size: Optional[int]=None) -> list[dict]:
    cfg = cfg or load_sensor_config()
    W, H = (int(cfg['width_px']), int(cfg['height_px']))
    tm = cfg.get('test_mode', {})
    n = int(size or tm.get('native_window_px', 256))
    cx, cy = ((W - 1) / 2.0, (H - 1) / 2.0)
    rho = 0.5 * math.hypot(W, H)
    az_d = math.degrees(math.atan2(H, W))
    out = []
    specs = [(f'd{int(round(100 * r)):02d}', float(r), az_d, float(r) * rho) for r in tm.get('native_window_fields', [0.0, 0.35, 0.6, 0.8, 0.95])]
    specs += [('h80', 0.8, 0.0, 0.8 * W / 2.0), ('v80', 0.8, 90.0, 0.8 * H / 2.0)]
    for name, r_nom, az, dist in specs:
        x = cx + dist * math.cos(math.radians(az))
        y = cy + dist * math.sin(math.radians(az))
        x0 = int(round(x - n / 2.0 + 0.5))
        y0 = int(round(y - n / 2.0 + 0.5))
        x0 = min(max(x0, 0), W - n)
        y0 = min(max(y0, 0), H - n)
        xc, yc = (x0 + (n - 1) / 2.0, y0 + (n - 1) / 2.0)
        out.append({'name': name, 'r_nominal': r_nom, 'r': math.hypot(xc - cx, yc - cy) / rho, 'azimuth_deg': math.degrees(math.atan2(yc - cy, xc - cx)), 'center_px': [xc, yc], 'box': [x0, y0, x0 + n, y0 + n]})
    return out

def window_box(cfg: dict, field: Sequence[float] | None=None, box: Sequence[int] | None=None, size: int=256) -> list[int]:
    W, H = (int(cfg['width_px']), int(cfg['height_px']))
    if box is not None:
        x0, y0, x1, y1 = (int(v) for v in box)
        if not (0 <= x0 < x1 <= W and 0 <= y0 < y1 <= H):
            raise ValueError(f'box {box} outside the {W}x{H} sensor')
        return [x0, y0, x1, y1]
    r, az = (float(v) for v in field)
    cx, cy = ((W - 1) / 2.0, (H - 1) / 2.0)
    rho = 0.5 * math.hypot(W, H)
    x = cx + r * rho * math.cos(math.radians(az))
    y = cy + r * rho * math.sin(math.radians(az))
    x0 = min(max(int(round(x - size / 2.0 + 0.5)), 0), W - size)
    y0 = min(max(int(round(y - size / 2.0 + 0.5)), 0), H - size)
    return [x0, y0, x0 + size, y0 + size]
