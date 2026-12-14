from __future__ import annotations
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional
import numpy as np
import torch
N_ZERNIKE = 37

@dataclass
class SensorSpec:
    width_px: int = 512
    height_px: int = 384
    pixel_pitch_um: float = 1.0
    cfa: Optional[str] = None
    read_noise: float = 0.002
    shot_noise_gain: float = 0.01

    @property
    def rho_max_px(self) -> float:
        return 0.5 * float(np.hypot(self.width_px, self.height_px))

@dataclass
class LensState:
    name: str
    wavelengths_um: list[float]
    field_r: np.ndarray
    zernike: np.ndarray
    distortion_k: np.ndarray
    ri_coef: np.ndarray
    fno: float = 2.0
    efl_mm: float = 4.0
    ttl_mm: float = 5.0
    tangential_p: np.ndarray = field(default_factory=lambda: np.zeros(2))
    fx: Optional[float] = None
    fy: Optional[float] = None
    cx: Optional[float] = None
    cy: Optional[float] = None
    tilt_x_deg: float = 0.0
    tilt_y_deg: float = 0.0
    rot_deg: float = 0.0
    shift_x_px: float = 0.0
    shift_y_px: float = 0.0
    sensor: SensorSpec = field(default_factory=SensorSpec)
    pupil_vignetting: Optional[np.ndarray] = None
    pupil_scale_xy: Optional[np.ndarray] = None
    notes: str = ''

    def __post_init__(self) -> None:
        self.field_r = np.asarray(self.field_r, dtype=np.float64)
        self.zernike = np.asarray(self.zernike, dtype=np.float64)
        self.distortion_k = np.asarray(self.distortion_k, dtype=np.float64)
        self.ri_coef = np.asarray(self.ri_coef, dtype=np.float64)
        self.tangential_p = np.asarray(self.tangential_p, dtype=np.float64)
        if isinstance(self.sensor, dict):
            self.sensor = SensorSpec(**self.sensor)
        F, L = (len(self.field_r), len(self.wavelengths_um))
        assert self.zernike.shape == (F, L, N_ZERNIKE), self.zernike.shape
        assert self.distortion_k.shape == (L, 3), self.distortion_k.shape
        assert self.ri_coef.shape == (3,)
        if self.pupil_vignetting is not None:
            self.pupil_vignetting = np.asarray(self.pupil_vignetting, dtype=np.float64)
        if self.pupil_scale_xy is not None:
            self.pupil_scale_xy = np.asarray(self.pupil_scale_xy, dtype=np.float64)
            assert self.pupil_scale_xy.shape == (F, L, 2), self.pupil_scale_xy.shape
            assert np.all(self.pupil_scale_xy > 0), 'pupil_scale_xy must be > 0'
        pitch_mm = self.sensor.pixel_pitch_um * 0.001
        if self.fx is None:
            self.fx = self.efl_mm / pitch_mm
        if self.fy is None:
            self.fy = self.efl_mm / pitch_mm
        if self.cx is None:
            self.cx = (self.sensor.width_px - 1) / 2.0
        if self.cy is None:
            self.cy = (self.sensor.height_px - 1) / 2.0

    @property
    def n_fields(self) -> int:
        return len(self.field_r)

    @property
    def n_wavelengths(self) -> int:
        return len(self.wavelengths_um)

    def ri(self, r: np.ndarray | torch.Tensor):
        r2 = r * r
        a1, a2, a3 = (float(a) for a in self.ri_coef)
        return 1.0 + a1 * r2 + a2 * r2 ** 2 + a3 * r2 ** 3

    def intrinsics_matrix(self) -> np.ndarray:
        return np.array([[self.fx, 0, self.cx], [0, self.fy, self.cy], [0, 0, 1.0]])

    def to_dict(self) -> dict:
        d = asdict(self)
        for k, v in list(d.items()):
            if isinstance(v, np.ndarray):
                d[k] = v.tolist()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> 'LensState':
        d = dict(d)
        d['sensor'] = SensorSpec(**d.get('sensor', {}))
        for key in ('pupil_vignetting', 'pupil_scale_xy'):
            if d.get(key) is not None:
                d[key] = np.asarray(d[key])
        return cls(**d)

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=1), encoding='utf-8')

    @classmethod
    def load(cls, path: str | Path) -> 'LensState':
        return cls.from_dict(json.loads(Path(path).read_text(encoding='utf-8')))

    @classmethod
    def ideal(cls, name: str='ideal', wavelengths_um=(0.62, 0.55, 0.47), field_r=(0.0, 0.3, 0.5, 0.7, 0.85, 1.0), **kw) -> 'LensState':
        F, L = (len(field_r), len(wavelengths_um))
        return cls(name=name, wavelengths_um=list(wavelengths_um), field_r=np.array(field_r), zernike=np.zeros((F, L, N_ZERNIKE)), distortion_k=np.zeros((L, 3)), ri_coef=np.zeros(3), **kw)
