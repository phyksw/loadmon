from __future__ import annotations
from lensrestore.engine.core.sensor_default import PITCH_UM as _PITCH_UM, SIZE_PX as _SIZE_PX
import copy
import json
import math
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union
import numpy as np
from lensrestore.engine.core.lens_state import N_ZERNIKE, LensState, SensorSpec
CONTRACT_VERSION = 2
CHANNELS = ('R', 'G', 'B')
SPLINE_DEGREE = 3

def clamped_knots(interior: Sequence[float], lo: float, hi: float, degree: int=SPLINE_DEGREE) -> np.ndarray:
    inner = np.asarray(sorted((float(v) for v in interior)), dtype=np.float64)
    if inner.size and (inner[0] <= lo or inner[-1] >= hi):
        raise ValueError('interior knots must lie strictly inside (lo, hi)')
    return np.concatenate([np.full(degree + 1, float(lo)), inner, np.full(degree + 1, float(hi))])
GEOM_W_MAX = 1.25
GEOM_N_BASIS = 24
GEOM_KNOTS_VERSION = 'geom_knots_v2.0'
GEOM_KNOTS_V2 = clamped_knots([round(1.08 * (k / 20.0) ** 0.75, 4) for k in range(1, 21)], 0.0, GEOM_W_MAX)
RI_RHO_MAX = 1.05
RI_N_BASIS = 16
RI_KNOTS_VERSION = 'ri_knots_v2.0'
RI_KNOTS_V2 = clamped_knots([round(1.03 * (k / 12.0) ** 0.7, 4) for k in range(1, 13)], 0.0, RI_RHO_MAX)
assert len(GEOM_KNOTS_V2) == GEOM_N_BASIS + SPLINE_DEGREE + 1 and len(RI_KNOTS_V2) == RI_N_BASIS + SPLINE_DEGREE + 1
PSF_CONSTANTS = {'frame': 'sensor', 'pixel': 'once', 'defocus_law': 'paraxial', 'azimuth': 'rotate'}
PSF_SOURCES = ('design_trace', 'learn_v1:v0_classical_pr', 'learn_v1:v0_hybrid', 'converted', 'nominal_design', 'learn_v1:diffraction_limited', 'synthetic')
PRODUCERS = ('learn_v1', 'design_trace', 'converted', 'nominal_design', 'synthetic')
TILT_KINDS = {'cra_spec': 2, 'free': 3}
EXTRAP_RULES = ('cubic', 'quadratic', 'linear')

def _span(x: np.ndarray, t: np.ndarray, p: int, n: int) -> np.ndarray:
    i = np.searchsorted(t, x, side='right') - 1
    return np.clip(i, p, n - 1)

def _basis_funs(i: np.ndarray, x: np.ndarray, t: np.ndarray, p: int) -> np.ndarray:
    N = x.shape[0]
    out = np.zeros((N, p + 1))
    out[:, 0] = 1.0
    left = np.zeros((N, p + 1))
    right = np.zeros((N, p + 1))
    for j in range(1, p + 1):
        left[:, j] = x - t[i + 1 - j]
        right[:, j] = t[i + j] - x
        saved = np.zeros(N)
        for r in range(j):
            den = right[:, r + 1] + left[:, j - r]
            temp = np.where(den != 0.0, out[:, r] / np.where(den != 0.0, den, 1.0), 0.0)
            out[:, r] = saved + right[:, r + 1] * temp
            saved = left[:, j - r] * temp
        out[:, j] = saved
    return out

def _deriv_spline(t: np.ndarray, coef: np.ndarray, p: int) -> tuple[np.ndarray, np.ndarray, int]:
    n = coef.shape[-1]
    d = t[1 + p:n + p] - t[1:n]
    dc = p * (coef[..., 1:] - coef[..., :-1]) / np.where(d > 0, d, 1.0)
    dc = np.where(d > 0, dc, 0.0)
    return (t[1:-1], dc, p - 1)

def bspline_eval(x: np.ndarray, t: np.ndarray, coef: np.ndarray, degree: int=SPLINE_DEGREE, deriv: int=0) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    shp = x.shape
    xf = x.reshape(-1)
    t = np.asarray(t, dtype=np.float64)
    c = np.asarray(coef, dtype=np.float64)
    p = int(degree)
    for _ in range(int(deriv)):
        t, c, p = _deriv_spline(t, c, p)
    if p < 0:
        return np.zeros(c.shape[:-1] + shp)
    n = c.shape[-1]
    xc = np.clip(xf, t[p], t[n])
    i = _span(xc, t, p, n)
    B = _basis_funs(i, xc, t, p)
    idx = i[:, None] - p + np.arange(p + 1)[None, :]
    if c.ndim == 1:
        return (B * c[idx]).sum(1).reshape(shp)
    return np.einsum('nk,cnk->cn', B, c[:, idx]).reshape(c.shape[:-1] + shp)

def bspline_design(x: np.ndarray, t: np.ndarray, degree: int=SPLINE_DEGREE, deriv: int=0) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64).reshape(-1)
    t = np.asarray(t, dtype=np.float64)
    n = len(t) - int(degree) - 1
    eye = np.eye(n)
    return np.stack([bspline_eval(x, t, eye[j], degree, deriv) for j in range(n)], 1)

def _pchip_slopes(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    h = np.diff(x)
    dl = np.diff(y) / h
    m = np.zeros_like(y)
    if len(x) == 2:
        return np.full_like(y, dl[0])
    for k in range(1, len(x) - 1):
        if dl[k - 1] * dl[k] <= 0:
            m[k] = 0.0
        else:
            w1, w2 = (2 * h[k] + h[k - 1], h[k] + 2 * h[k - 1])
            m[k] = (w1 + w2) / (w1 / dl[k - 1] + w2 / dl[k])
    m[0] = ((2 * h[0] + h[1]) * dl[0] - h[0] * dl[1]) / (h[0] + h[1]) if len(x) > 2 else dl[0]
    if np.sign(m[0]) != np.sign(dl[0]):
        m[0] = 0.0
    m[-1] = ((2 * h[-1] + h[-2]) * dl[-1] - h[-1] * dl[-2]) / (h[-1] + h[-2]) if len(x) > 2 else dl[-1]
    if np.sign(m[-1]) != np.sign(dl[-1]):
        m[-1] = 0.0
    return m

def pchip_eval(x: np.ndarray, xk: np.ndarray, yk: np.ndarray, deriv: int=0) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    xk = np.asarray(xk, dtype=np.float64)
    yk = np.asarray(yk, dtype=np.float64)
    m = _pchip_slopes(xk, yk)
    xc = np.clip(x, xk[0], xk[-1])
    k = np.clip(np.searchsorted(xk, xc, side='right') - 1, 0, len(xk) - 2)
    h = xk[k + 1] - xk[k]
    s = (xc - xk[k]) / h
    y0, y1, m0, m1 = (yk[k], yk[k + 1], m[k], m[k + 1])
    if deriv == 0:
        h00, h10, h01, h11 = (2 * s ** 3 - 3 * s ** 2 + 1, s ** 3 - 2 * s ** 2 + s, -2 * s ** 3 + 3 * s ** 2, s ** 3 - s ** 2)
        val = h00 * y0 + h10 * h * m0 + h01 * y1 + h11 * h * m1
        lo, hi = (x < xk[0], x > xk[-1])
        val = np.where(lo, yk[0] + m[0] * (x - xk[0]), val)
        return np.where(hi, yk[-1] + m[-1] * (x - xk[-1]), val)
    if deriv == 1:
        d00, d10, d01, d11 = (6 * s ** 2 - 6 * s, 3 * s ** 2 - 4 * s + 1, -6 * s ** 2 + 6 * s, 3 * s ** 2 - 2 * s)
        val = (d00 * y0 + d01 * y1) / h + d10 * m0 + d11 * m1
        val = np.where(x < xk[0], m[0], val)
        return np.where(x > xk[-1], m[-1], val)
    raise ValueError('deriv must be 0 or 1')

def _rot(a_rad: float) -> np.ndarray:
    c, s = (math.cos(a_rad), math.sin(a_rad))
    return np.array([[c, -s], [s, c]])

def _arr(v: Any, shape: Optional[tuple]=None, name: str='') -> np.ndarray:
    a = np.array(v, dtype=np.float64, copy=True)
    if shape is not None and a.shape != tuple(shape):
        raise ValueError(f'{name}: shape {a.shape} != {tuple(shape)}')
    return a

def default_sensor() -> SensorSpec:
    return SensorSpec(width_px=_SIZE_PX[0], height_px=_SIZE_PX[1], pixel_pitch_um=_PITCH_UM, cfa='RGGB', read_noise=0.0, shot_noise_gain=0.0)

def sensor_centre(sensor: SensorSpec) -> np.ndarray:
    return np.array([(sensor.width_px - 1) / 2.0, (sensor.height_px - 1) / 2.0])

@dataclass
class GeometryV2:
    h_coef: np.ndarray
    cx_px: float = 1999.5
    cy_px: float = 1499.5
    psi_deg: float = 0.0
    u_ref: float = 0.8
    knots_w: np.ndarray = field(default_factory=lambda: GEOM_KNOTS_V2.copy())
    tilt_profile: dict = field(default_factory=lambda: {'kind': 'free', 'coef': np.zeros((3, 3))})
    p_tan: np.ndarray = field(default_factory=lambda: np.zeros(2))
    s_prism: np.ndarray = field(default_factory=lambda: np.zeros(4))
    object_frame: dict = field(default_factory=lambda: {'scale': 1.0, 'roll_deg': 0.0, 'offset_u': [0.0, 0.0]})
    coverage: dict = field(default_factory=dict)
    prior: Optional[dict] = None
    knots_version: str = GEOM_KNOTS_VERSION

    def __post_init__(self) -> None:
        self.h_coef = _arr(self.h_coef, name='geometry.h_coef')
        self.knots_w = _arr(self.knots_w, name='geometry.knots_w')
        self.p_tan = _arr(self.p_tan, (2,), 'geometry.p_tan')
        self.s_prism = _arr(self.s_prism, (4,), 'geometry.s_prism')
        tp = dict(self.tilt_profile)
        tp['kind'] = str(tp.get('kind', 'free'))
        tp['coef'] = _arr(tp.get('coef', np.zeros((self.h_coef.shape[0], TILT_KINDS.get(tp['kind'], 3)))), name='geometry.tilt_profile.coef')
        self.tilt_profile = tp
        of = dict(self.object_frame or {})
        self.object_frame = {'scale': float(of.get('scale', 1.0)), 'roll_deg': float(of.get('roll_deg', 0.0)), 'offset_u': [float(v) for v in of.get('offset_u', [0.0, 0.0])]}
        cov = dict(self.coverage or {})
        C = self.h_coef.shape[0] if self.h_coef.ndim == 2 else 0
        cov.setdefault('r_obs_max', [1.0] * C)
        cov.setdefault('w_obs_max', [1.0] * C)
        cov.setdefault('n_tokens', 0)
        cov.setdefault('extrap', 'cubic')
        cov['r_obs_max'] = [float(v) for v in cov['r_obs_max']]
        cov['w_obs_max'] = [float(v) for v in cov['w_obs_max']]
        cov['n_tokens'] = int(cov['n_tokens'])
        self.coverage = cov

@dataclass
class RIV2:
    s_coef: np.ndarray
    center_px: np.ndarray = field(default_factory=lambda: np.array([1999.5, 1499.5]))
    knots_rho: np.ndarray = field(default_factory=lambda: RI_KNOTS_V2.copy())
    lin_ab: Optional[np.ndarray] = None
    norm: Optional[np.ndarray] = None
    rho_obs_max: float = 1.0
    knots_version: str = RI_KNOTS_VERSION

    def __post_init__(self) -> None:
        self.s_coef = _arr(self.s_coef, name='ri.s_coef')
        self.center_px = _arr(self.center_px, (2,), 'ri.center_px')
        self.knots_rho = _arr(self.knots_rho, name='ri.knots_rho')
        C = self.s_coef.shape[0]
        self.lin_ab = np.zeros((C, 2)) if self.lin_ab is None else _arr(self.lin_ab, (C, 2), 'ri.lin_ab')
        self.norm = None if self.norm is None else _arr(self.norm, (C,), 'ri.norm')
        self.rho_obs_max = float(self.rho_obs_max)
OMIT_WHEN_NONE = frozenset({'edge_gain'})

@dataclass
class PSFFieldV2:
    field_r: np.ndarray
    zernike: np.ndarray
    fno: float = 2.0
    pupil_scale_xy: Optional[np.ndarray] = None
    pupil_vignetting: Optional[np.ndarray] = None
    source: str = 'synthetic'
    frame: str = 'sensor'
    pixel: str = 'once'
    defocus_law: str = 'paraxial'
    azimuth: str = 'rotate'
    edge_gain: Optional[dict] = None

    def __post_init__(self) -> None:
        self.field_r = _arr(self.field_r, name='psf.field_r').reshape(-1)
        self.zernike = _arr(self.zernike, name='psf.zernike')
        self.fno = float(self.fno)
        if self.pupil_scale_xy is not None:
            self.pupil_scale_xy = _arr(self.pupil_scale_xy, name='psf.pupil_scale_xy')
        if self.pupil_vignetting is not None:
            self.pupil_vignetting = _arr(self.pupil_vignetting, name='psf.pupil_vignetting').reshape(-1)

@dataclass
class MisalignmentV2:
    tilt_x_deg: float = 0.0
    tilt_y_deg: float = 0.0
    rot_deg: Optional[float] = None
    axis_offset_px: Optional[np.ndarray] = None
    refocus_dz_um: Optional[float] = None
    provenance: dict = field(default_factory=lambda: {'tilt': 'geometry_cra', 'tilt_geom_deg': [0.0, 0.0], 'tilt_focus_deg': None, 'disagreement_deg': None})

    def __post_init__(self) -> None:
        self.tilt_x_deg = float(self.tilt_x_deg)
        self.tilt_y_deg = float(self.tilt_y_deg)
        if self.rot_deg is not None:
            self.rot_deg = float(self.rot_deg)
        if self.axis_offset_px is not None:
            self.axis_offset_px = _arr(self.axis_offset_px, (2,), 'misalignment.axis_offset_px')
        if self.refocus_dz_um is not None:
            self.refocus_dz_um = float(self.refocus_dz_um)
        self.provenance = dict(self.provenance or {})

@dataclass
class UncertaintyV2:
    geometry_param_names: list = field(default_factory=list)
    geometry_cov: Optional[np.ndarray] = None
    ri_cov: Optional[np.ndarray] = None
    tilt_sigma_deg: Optional[np.ndarray] = None
    psf_sigma_rel: Optional[np.ndarray] = None
    notes: str = ''

    def __post_init__(self) -> None:
        self.geometry_param_names = [str(v) for v in self.geometry_param_names]
        for k in ('geometry_cov', 'ri_cov', 'tilt_sigma_deg', 'psf_sigma_rel'):
            v = getattr(self, k)
            if v is not None:
                setattr(self, k, _arr(v, name=f'uncertainty.{k}'))

@dataclass
class LensStateV2:
    name: str
    geometry: GeometryV2
    ri: RIV2
    psf: PSFFieldV2
    spectral: dict
    misalignment: MisalignmentV2 = field(default_factory=MisalignmentV2)
    sensor: SensorSpec = field(default_factory=default_sensor)
    channels: list = field(default_factory=lambda: list(CHANNELS))
    spec: dict = field(default_factory=dict)
    uncertainty: Optional[UncertaintyV2] = None
    provenance: dict = field(default_factory=dict)
    notes: str = ''
    contract_version: int = CONTRACT_VERSION

    def __post_init__(self) -> None:
        if isinstance(self.sensor, Mapping):
            self.sensor = SensorSpec(**dict(self.sensor))
        if isinstance(self.geometry, Mapping):
            self.geometry = GeometryV2(**dict(self.geometry))
        if isinstance(self.ri, Mapping):
            self.ri = RIV2(**dict(self.ri))
        if isinstance(self.psf, Mapping):
            self.psf = PSFFieldV2(**dict(self.psf))
        if isinstance(self.misalignment, Mapping):
            self.misalignment = MisalignmentV2(**dict(self.misalignment))
        if isinstance(self.uncertainty, Mapping):
            self.uncertainty = UncertaintyV2(**dict(self.uncertainty))
        sp = dict(self.spectral)
        sp['wavelengths_um'] = _arr(sp['wavelengths_um'], name='spectral.wavelengths_um')
        sp['weights'] = _arr(sp['weights'], name='spectral.weights')
        sp.setdefault('K', int(sp['wavelengths_um'].shape[-1]))
        sp['K'] = int(sp['K'])
        sp.setdefault('source', '')
        self.spectral = sp
        self.channels = [str(c) for c in self.channels]
        self.spec = _plain_spec(self.spec)
        self.provenance = dict(self.provenance or {})
        self.provenance.setdefault('lossy', False)
        xs, ys = sensor_centre(self.sensor)
        ax = np.array([self.geometry.cx_px - xs, self.geometry.cy_px - ys])
        m = self.misalignment
        if m.rot_deg is not None and abs(m.rot_deg - self.geometry.psi_deg) > 1e-09:
            raise ValueError(f'misalignment.rot_deg {m.rot_deg} != geometry.psi_deg {self.geometry.psi_deg} (derived)')
        if m.axis_offset_px is not None and np.max(np.abs(m.axis_offset_px - ax)) > 1e-09:
            raise ValueError('misalignment.axis_offset_px must equal (cx, cy) - sensor centre (derived)')
        m.rot_deg = float(self.geometry.psi_deg)
        m.axis_offset_px = ax
        if self.ri.norm is None:
            self.ri.norm = self._ri_norm()
        self.validate()

    @property
    def n_channels(self) -> int:
        return len(self.channels)

    @property
    def K(self) -> int:
        return int(self.spectral['wavelengths_um'].shape[1])

    @property
    def rho_max_px(self) -> float:
        return float(self.sensor.rho_max_px)

    @property
    def pitch_um(self) -> float:
        return float(self.sensor.pixel_pitch_um)

    @property
    def sensor_centre_px(self) -> np.ndarray:
        return sensor_centre(self.sensor)

    @property
    def is_lossy(self) -> bool:
        return bool(self.provenance.get('lossy', False))

    def validate(self, dense: int=2001) -> None:
        if int(self.contract_version) != CONTRACT_VERSION:
            raise ValueError(f'contract_version must be {CONTRACT_VERSION}, got {self.contract_version}')
        C = self.n_channels
        if C < 1:
            raise ValueError('at least one channel')
        g, ri, ps, sp = (self.geometry, self.ri, self.psf, self.spectral)
        wl, wt = (sp['wavelengths_um'], sp['weights'])
        if wl.ndim != 2 or wl.shape[0] != C or wt.shape != wl.shape:
            raise ValueError(f'spectral: wavelengths {wl.shape} / weights {wt.shape} must be (C={C}, K)')
        if not np.all(np.isfinite(wl)) or np.any(wl <= 0.2) or np.any(wl >= 2.0):
            raise ValueError('spectral.wavelengths_um must be in (0.2, 2.0) um')
        if np.any(wt < 0) or np.max(np.abs(wt.sum(1) - 1.0)) > 1e-09:
            raise ValueError(f'spectral.weights must be >= 0 and sum to 1 per channel (sums {wt.sum(1)})')
        if sp['K'] != wl.shape[1]:
            raise ValueError('spectral.K != wavelengths_um.shape[1]')
        t = g.knots_w
        if t.ndim != 1 or np.any(np.diff(t) < 0) or t[0] != 0.0:
            raise ValueError('geometry.knots_w must be a non-decreasing knot vector starting at 0')
        nb = len(t) - SPLINE_DEGREE - 1
        if not (np.all(t[:SPLINE_DEGREE + 1] == t[0]) and np.all(t[-SPLINE_DEGREE - 1:] == t[-1])):
            raise ValueError('geometry.knots_w must be clamped (degree + 1 end copies)')
        if g.h_coef.shape != (C, nb):
            raise ValueError(f'geometry.h_coef shape {g.h_coef.shape} != (C={C}, {nb})')
        if not np.all(np.isfinite(g.h_coef)):
            raise ValueError('geometry.h_coef not finite')
        if np.max(np.abs(g.h_coef[:, 0])) > 1e-09:
            raise ValueError('geometry: h_c(0) must be 0 (h_coef[:, 0] = 0)')
        wg = np.unique(np.concatenate([np.linspace(0.0, t[-1], int(dense)), t]))
        dh = bspline_eval(wg, t, g.h_coef, SPLINE_DEGREE, deriv=1)
        if np.min(dh) <= 0.0:
            c_bad, i_bad = np.unravel_index(int(np.argmin(dh)), dh.shape)
            raise ValueError(f'geometry: h_c not monotone (dh/dw = {dh[c_bad, i_bad]:.4g} <= 0 at channel {c_bad}, w = {wg[i_bad]:.4f})')
        if not (g.u_ref > 0 and math.isfinite(g.u_ref)):
            raise ValueError('geometry.u_ref must be > 0')
        kind = g.tilt_profile.get('kind')
        if kind not in TILT_KINDS:
            raise ValueError(f'geometry.tilt_profile.kind must be one of {sorted(TILT_KINDS)}')
        if g.tilt_profile['coef'].shape != (C, TILT_KINDS[kind]):
            raise ValueError(f'tilt_profile.coef shape {g.tilt_profile['coef'].shape} != {(C, TILT_KINDS[kind])}')
        if kind == 'cra_spec':
            ct = self.spec.get('cra_table')
            if not ct or len(ct.get('r', [])) < 2 or len(ct['r']) != len(ct.get('deg', [])):
                raise ValueError("tilt_profile 'cra_spec' needs spec['cra_table'] = {'r': (n,), 'deg': (n,)}, n >= 2")
            if np.any(np.diff(np.asarray(ct['r'], dtype=np.float64)) <= 0):
                raise ValueError('spec.cra_table.r must be strictly increasing')
        of = g.object_frame
        if not (of['scale'] > 0 and len(of['offset_u']) == 2):
            raise ValueError('geometry.object_frame: scale > 0 and offset_u (2,)')
        cov = g.coverage
        if len(cov['r_obs_max']) != C or len(cov['w_obs_max']) != C:
            raise ValueError('geometry.coverage r_obs_max / w_obs_max must have C entries')
        if cov['extrap'] not in EXTRAP_RULES:
            raise ValueError(f'geometry.coverage.extrap must be one of {EXTRAP_RULES}')
        tr = ri.knots_rho
        nr = len(tr) - SPLINE_DEGREE - 1
        if tr.ndim != 1 or np.any(np.diff(tr) < 0) or tr[0] != 0.0:
            raise ValueError('ri.knots_rho must be a non-decreasing knot vector starting at 0')
        if ri.s_coef.shape != (C, nr):
            raise ValueError(f'ri.s_coef shape {ri.s_coef.shape} != (C={C}, {nr})')
        if not 0.0 < ri.rho_obs_max <= tr[-1] + 1e-12:
            raise ValueError(f'ri.rho_obs_max must be in (0, {tr[-1]}]')
        expect = self._ri_norm()
        if ri.norm is None or np.max(np.abs(ri.norm - expect) / np.maximum(np.abs(expect), 1e-300)) > 1e-09:
            raise ValueError(f'ri.norm {ri.norm} inconsistent with RI(sensor centre) = 1 (expected {expect})')
        if np.any(expect <= 0):
            raise ValueError('ri: s_c(sensor centre) must be > 0')
        F = len(ps.field_r)
        if F < 1 or np.any(np.diff(ps.field_r) <= 0) or ps.field_r[0] < 0:
            raise ValueError('psf.field_r must be increasing, >= 0')
        if ps.zernike.shape != (F, C, self.K, N_ZERNIKE):
            raise ValueError(f'psf.zernike shape {ps.zernike.shape} != (F={F}, C={C}, K={self.K}, {N_ZERNIKE})')
        if ps.pupil_scale_xy is not None:
            if ps.pupil_scale_xy.shape != (F, C, 2) or np.any(ps.pupil_scale_xy <= 0):
                raise ValueError('psf.pupil_scale_xy must be (F, C, 2) and > 0')
        if ps.pupil_vignetting is not None:
            v = ps.pupil_vignetting
            if v.shape != (F,) or np.any(v <= 0) or np.any(v > 1.0 + 1e-12):
                raise ValueError('psf.pupil_vignetting must be (F,) in (0, 1]')
        if not ps.fno > 0:
            raise ValueError('psf.fno must be > 0')
        for k, want in PSF_CONSTANTS.items():
            if getattr(ps, k) != want:
                raise ValueError(f'psf.{k} must be {want!r} in contract v2 (got {getattr(ps, k)!r})')
        if ps.source not in PSF_SOURCES:
            raise ValueError(f'psf.source must be one of {PSF_SOURCES}')
        if self.uncertainty is not None:
            u = self.uncertainty
            if u.geometry_cov is not None and u.geometry_cov.shape != (len(u.geometry_param_names),) * 2:
                raise ValueError('uncertainty.geometry_cov must be (P, P) with P = len(geometry_param_names)')
            if u.tilt_sigma_deg is not None and u.tilt_sigma_deg.shape != (2,):
                raise ValueError('uncertainty.tilt_sigma_deg must be (2,)')
            if u.ri_cov is not None and (u.ri_cov.ndim != 3 or u.ri_cov.shape[0] != C):
                raise ValueError('uncertainty.ri_cov must be (C, Q, Q)')
            if u.psf_sigma_rel is not None and u.psf_sigma_rel.shape != (F, C, 3):
                raise ValueError('uncertainty.psf_sigma_rel must be (F, C, 3)')
        prod = self.provenance.get('producer')
        if prod is not None and prod not in PRODUCERS:
            raise ValueError(f'provenance.producer must be one of {PRODUCERS}')

    def _ch(self, c: Union[int, str]) -> int:
        if isinstance(c, str):
            return self.channels.index(c)
        c = int(c)
        if not 0 <= c < self.n_channels:
            raise IndexError(f'channel {c} out of range')
        return c

    def radial_h(self, c: Union[int, str], w: np.ndarray, deriv: int=0) -> np.ndarray:
        c = self._ch(c)
        t = self.geometry.knots_w
        coef = self.geometry.h_coef[c]
        w = np.asarray(w, dtype=np.float64)
        wm = t[-1]
        if deriv == 0:
            inside = bspline_eval(np.minimum(w, wm), t, coef)
            hm, dm = (bspline_eval(np.array([wm]), t, coef)[0], bspline_eval(np.array([wm]), t, coef, deriv=1)[0])
            return np.where(w > wm, hm + dm * (w - wm), inside)
        if deriv == 1:
            d = bspline_eval(np.minimum(w, wm), t, coef, deriv=1)
            return np.where(w > wm, bspline_eval(np.array([wm]), t, coef, deriv=1)[0], d)
        if deriv == 2:
            d = bspline_eval(np.minimum(w, wm), t, coef, deriv=2)
            return np.where(w > wm, 0.0, d)
        raise ValueError('deriv must be 0, 1 or 2')

    def tilt_t(self, c: Union[int, str], r: np.ndarray, deriv: int=0) -> np.ndarray:
        c = self._ch(c)
        tp = self.geometry.tilt_profile
        e = tp['coef'][c]
        r = np.asarray(r, dtype=np.float64)
        if tp['kind'] == 'free':
            if deriv == 0:
                return e[0] * r + e[1] * r ** 3 + e[2] * r ** 5
            return e[0] + 3 * e[1] * r ** 2 + 5 * e[2] * r ** 4
        ct = self.spec['cra_table']
        rk = np.asarray(ct['r'], dtype=np.float64)
        tk = np.tan(np.radians(np.asarray(ct['deg'], dtype=np.float64)))
        base = pchip_eval(r, rk, tk, 0)
        poly = 1.0 + e[0] * r ** 2 + e[1] * r ** 4
        if deriv == 0:
            return base * poly
        return pchip_eval(r, rk, tk, 1) * poly + base * (2 * e[0] * r + 4 * e[1] * r ** 3)

    def _tilt_row(self) -> tuple[float, float]:
        tx = math.radians(self.misalignment.tilt_x_deg)
        ty = math.radians(self.misalignment.tilt_y_deg)
        return (-math.sin(ty), math.cos(ty) * math.sin(tx))

    def z_um(self, p: np.ndarray, dz_um: float=0.0) -> np.ndarray:
        p = np.asarray(p, dtype=np.float64)
        a, b = self._tilt_row()
        xs, ys = self.sensor_centre_px
        return float(dz_um) + self.pitch_um * (a * (p[..., 0] - xs) + b * (p[..., 1] - ys))

    def _delta(self, c: int, p0: np.ndarray, dz_um: float) -> np.ndarray:
        cxy = np.array([self.geometry.cx_px, self.geometry.cy_px])
        d = p0 - cxy
        rho = np.hypot(d[..., 0], d[..., 1])
        r0 = rho / self.rho_max_px
        t = self.tilt_t(c, r0)
        ok = rho > 1e-12
        rs = np.where(ok, rho, 1.0)
        scale = np.where(ok, self.z_um(p0, dz_um) / self.pitch_um * t / rs, 0.0)
        return d * scale[..., None]

    def _delta_jac(self, c: int, p0: np.ndarray, dz_um: float) -> np.ndarray:
        cxy = np.array([self.geometry.cx_px, self.geometry.cy_px])
        d = p0 - cxy
        rho = np.hypot(d[..., 0], d[..., 1])
        L = self.rho_max_px
        r0 = rho / L
        t = self.tilt_t(c, r0)
        tp = self.tilt_t(c, r0, deriv=1)
        ok = rho > 1e-09
        rs = np.where(ok, rho, 1.0)
        dh = np.where(ok[..., None], d / rs[..., None], 0.0)
        t_over_rho = np.where(ok, t / rs, tp / L)
        I = np.eye(2)
        ddT = dh[..., :, None] * dh[..., None, :]
        dg = (tp / L)[..., None, None] * ddT + t_over_rho[..., None, None] * (I - ddT)
        g = dh * t[..., None]
        a, b = self._tilt_row()
        gradz_over_pitch = np.array([a, b])
        z_px = self.z_um(p0, dz_um) / self.pitch_um
        return g[..., :, None] * gradz_over_pitch[None, :] + z_px[..., None, None] * dg

    def _rpsi(self) -> np.ndarray:
        return _rot(-math.radians(self.geometry.psi_deg))

    def _frame(self, u: np.ndarray, object_frame: bool) -> np.ndarray:
        if not object_frame:
            return u
        of = self.geometry.object_frame
        R = _rot(math.radians(of['roll_deg']))
        return of['scale'] * (u @ R.T) + np.asarray(of['offset_u'], dtype=np.float64)

    def _frame_inv(self, Fu: np.ndarray, object_frame: bool) -> np.ndarray:
        if not object_frame:
            return Fu
        of = self.geometry.object_frame
        R = _rot(math.radians(of['roll_deg']))
        return (Fu - np.asarray(of['offset_u'], dtype=np.float64)) / of['scale'] @ R

    def _q_of_xhat(self, c: int, xh: np.ndarray) -> np.ndarray:
        w = np.hypot(xh[..., 0], xh[..., 1])
        h = self.radial_h(c, w)
        ok = w > 1e-15
        q = np.where(ok[..., None], xh * (h / np.where(ok, w, 1.0))[..., None], 0.0)
        return q + self._d2d(xh)

    def _has_2d(self) -> bool:
        return bool(np.any(self.geometry.p_tan != 0) or np.any(self.geometry.s_prism != 0))

    def _d2d(self, xh: np.ndarray) -> np.ndarray:
        if not self._has_2d():
            return np.zeros_like(xh)
        p1, p2 = self.geometry.p_tan
        s1, s2, s3, s4 = self.geometry.s_prism
        x, y = (xh[..., 0], xh[..., 1])
        w2 = x * x + y * y
        L = self.rho_max_px
        dx = 2 * p1 * x * y + p2 * (w2 + 2 * x * x) + s1 * w2 + s2 * w2 * w2
        dy = p1 * (w2 + 2 * y * y) + 2 * p2 * x * y + s3 * w2 + s4 * w2 * w2
        return L * np.stack([dx, dy], -1)

    def _dq_dxhat(self, c: int, xh: np.ndarray) -> np.ndarray:
        w = np.hypot(xh[..., 0], xh[..., 1])
        h = self.radial_h(c, w)
        hp = self.radial_h(c, w, deriv=1)
        ok = w > 1e-12
        ws = np.where(ok, w, 1.0)
        e = np.where(ok[..., None], xh / ws[..., None], 0.0)
        eeT = e[..., :, None] * e[..., None, :]
        h_over_w = np.where(ok, h / ws, hp)
        J = hp[..., None, None] * eeT + h_over_w[..., None, None] * (np.eye(2) - eeT)
        if self._has_2d():
            p1, p2 = self.geometry.p_tan
            s1, s2, s3, s4 = self.geometry.s_prism
            x, y = (xh[..., 0], xh[..., 1])
            w2 = x * x + y * y
            L = self.rho_max_px
            J2 = np.empty(xh.shape[:-1] + (2, 2))
            J2[..., 0, 0] = 2 * p1 * y + 6 * p2 * x + 2 * s1 * x + 4 * s2 * w2 * x
            J2[..., 0, 1] = 2 * p1 * x + 2 * p2 * y + 2 * s1 * y + 4 * s2 * w2 * y
            J2[..., 1, 0] = 2 * p1 * x + 2 * p2 * y + 2 * s3 * x + 4 * s4 * w2 * x
            J2[..., 1, 1] = 6 * p1 * y + 2 * p2 * x + 2 * s3 * y + 4 * s4 * w2 * y
            J = J + L * J2
        return J

    def _channels(self, c) -> list[int]:
        return list(range(self.n_channels)) if c is None else [self._ch(c)]

    def geometry_map(self, c: Union[int, str, None], u: np.ndarray, *, dz_um: float=0.0, object_frame: bool=True) -> np.ndarray:
        u = np.asarray(u, dtype=np.float64)
        if c is None:
            return np.stack([self.geometry_map(k, u, dz_um=dz_um, object_frame=object_frame) for k in range(self.n_channels)], 0)
        c = self._ch(c)
        Fu = self._frame(u, object_frame)
        xh = Fu / self.geometry.u_ref
        q = self._q_of_xhat(c, xh)
        cxy = np.array([self.geometry.cx_px, self.geometry.cy_px])
        p0 = cxy + q @ self._rpsi().T
        return p0 + self._delta(c, p0, dz_um)

    def geometry_jacobian(self, c: Union[int, str, None], u: np.ndarray, *, dz_um: float=0.0, object_frame: bool=True) -> np.ndarray:
        u = np.asarray(u, dtype=np.float64)
        if c is None:
            return np.stack([self.geometry_jacobian(k, u, dz_um=dz_um, object_frame=object_frame) for k in range(self.n_channels)], 0)
        c = self._ch(c)
        Fu = self._frame(u, object_frame)
        xh = Fu / self.geometry.u_ref
        Jq = self._dq_dxhat(c, xh)
        Rp = self._rpsi()
        if object_frame:
            of = self.geometry.object_frame
            JF = of['scale'] * _rot(math.radians(of['roll_deg']))
        else:
            JF = np.eye(2)
        J0 = Rp @ Jq @ (JF / self.geometry.u_ref)
        cxy = np.array([self.geometry.cx_px, self.geometry.cy_px])
        p0 = cxy + self._q_of_xhat(c, xh) @ Rp.T
        Jd = self._delta_jac(c, p0, dz_um)
        return (np.eye(2) + Jd) @ J0

    def _radial_inverse(self, c: int, rho: np.ndarray) -> np.ndarray:
        t = self.geometry.knots_w
        wm = t[-1]
        wg = np.linspace(0.0, wm, 4097)
        hg = self.radial_h(c, wg)
        hm = hg[-1]
        dm = float(self.radial_h(c, np.array([wm]), deriv=1)[0])
        w = np.where(rho > hm, wm + (rho - hm) / dm, np.interp(rho, hg, wg))
        for _ in range(8):
            f = self.radial_h(c, w) - rho
            d = self.radial_h(c, w, deriv=1)
            step = f / np.maximum(d, 1e-300)
            w = np.maximum(w - step, 0.0)
            if np.max(np.abs(f), initial=0.0) < 1e-11:
                break
        return w

    def geometry_inverse(self, c: Union[int, str, None], p: np.ndarray, *, dz_um: float=0.0, object_frame: bool=True, tol_px: float=1e-09, max_iter: int=50, return_residual: bool=False):
        p = np.asarray(p, dtype=np.float64)
        if c is None:
            outs = [self.geometry_inverse(k, p, dz_um=dz_um, object_frame=object_frame, tol_px=tol_px, max_iter=max_iter, return_residual=return_residual) for k in range(self.n_channels)]
            if return_residual:
                return (np.stack([o[0] for o in outs], 0), max((o[1] for o in outs)))
            return np.stack(outs, 0)
        c = self._ch(c)
        cxy = np.array([self.geometry.cx_px, self.geometry.cy_px])
        Rp = self._rpsi()
        p0 = p.copy()
        for _ in range(max_iter):
            nxt = p - self._delta(c, p0, dz_um)
            if np.max(np.abs(nxt - p0), initial=0.0) < 1e-13:
                p0 = nxt
                break
            p0 = nxt
        q = (p0 - cxy) @ Rp
        rho = np.hypot(q[..., 0], q[..., 1])
        w = self._radial_inverse(c, rho)
        ok = rho > 1e-15
        xh = np.where(ok[..., None], q * (w / np.where(ok, rho, 1.0))[..., None], 0.0)
        if self._has_2d():
            for _ in range(max_iter):
                e = self._q_of_xhat(c, xh) - q
                if np.max(np.abs(e), initial=0.0) < 1e-11:
                    break
                J = self._dq_dxhat(c, xh)
                xh = xh - np.linalg.solve(J, e[..., None])[..., 0]
        u = self._frame_inv(xh * self.geometry.u_ref, object_frame)
        for _ in range(3):
            res = self.geometry_map(c, u, dz_um=dz_um, object_frame=object_frame) - p
            err = float(np.max(np.abs(res), initial=0.0))
            if err < tol_px:
                break
            J = self.geometry_jacobian(c, u, dz_um=dz_um, object_frame=object_frame)
            u = u - np.linalg.solve(J, res[..., None])[..., 0]
        res = self.geometry_map(c, u, dz_um=dz_um, object_frame=object_frame) - p
        err = float(np.max(np.abs(res), initial=0.0))
        if err > 1e-06:
            raise RuntimeError(f'geometry_inverse did not converge (max residual {err:.3g} px)')
        return (u, err) if return_residual else u

    @property
    def plate_scale_px(self) -> float:
        g = self.channels.index('G') if 'G' in self.channels else self.n_channels // 2
        return float(self.radial_h(g, np.array([0.0]), deriv=1)[0] / self.geometry.u_ref)

    def _s_rho(self, c: int, rho: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        ri = self.ri
        t = ri.knots_rho
        ro = float(ri.rho_obs_max)
        rho = np.asarray(rho, dtype=np.float64)
        inside = bspline_eval(np.minimum(rho, ro), t, ri.s_coef[c])
        so = bspline_eval(np.array([ro]), t, ri.s_coef[c])[0]
        do = bspline_eval(np.array([ro]), t, ri.s_coef[c], deriv=1)[0]
        flag = rho > ro + 1e-12
        return (np.where(flag, so + do * (rho - ro), inside), flag)

    def _ri_raw(self, c: int, p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        L = self.rho_max_px
        d = np.asarray(p, dtype=np.float64) - self.ri.center_px
        rho = np.hypot(d[..., 0], d[..., 1]) / L
        s, flag = self._s_rho(c, rho)
        a, b = self.ri.lin_ab[c]
        return (s * (1.0 + a * d[..., 0] / L + b * d[..., 1] / L), flag)

    def _ri_norm(self) -> np.ndarray:
        sc = self.sensor_centre_px
        return np.array([float(self._ri_raw(c, sc)[0]) for c in range(self.ri.s_coef.shape[0])])

    def ri_at(self, c: Union[int, str, None], p: np.ndarray, return_flag: bool=False):
        if c is None:
            vals = [self.ri_at(k, p, return_flag=True) for k in range(self.n_channels)]
            v = np.stack([a for a, _ in vals], 0)
            f = np.stack([b for _, b in vals], 0)
            return (v, f) if return_flag else v
        c = self._ch(c)
        raw, flag = self._ri_raw(c, p)
        val = raw / self.ri.norm[c]
        return (val, flag) if return_flag else val

    def psf_node_coeffs(self, r: np.ndarray, c: Union[int, str]) -> dict:
        c = self._ch(c)
        ps = self.psf
        r = np.asarray(r, dtype=np.float64).reshape(-1)
        fr = ps.field_r
        if len(fr) == 1:
            i = np.zeros(len(r), dtype=int)
            tt = np.zeros(len(r))
            j = i
        else:
            rc = np.clip(r, fr[0], fr[-1])
            i = np.clip(np.searchsorted(fr, rc, side='right') - 1, 0, len(fr) - 2)
            j = i + 1
            tt = (rc - fr[i]) / (fr[j] - fr[i])

        def lerp(a):
            a = np.asarray(a)
            sh = (-1,) + (1,) * (a.ndim - 1)
            return a[i] * (1 - tt).reshape(sh) + a[j] * tt.reshape(sh)
        out = {'zernike': lerp(ps.zernike[:, c]), 'wavelengths_um': self.spectral['wavelengths_um'][c].copy(), 'weights': self.spectral['weights'][c].copy(), 'fno': float(ps.fno), 'pupil_scale': None if ps.pupil_scale_xy is None else lerp(ps.pupil_scale_xy[:, c]), 'vignetting': None if ps.pupil_vignetting is None else lerp(ps.pupil_vignetting)}
        return out

    def with_object_frame(self, scale: float=1.0, roll_deg: float=0.0, offset_u: Sequence[float]=(0.0, 0.0)) -> 'LensStateV2':
        st = copy.deepcopy(self)
        st.geometry.object_frame = {'scale': float(scale), 'roll_deg': float(roll_deg), 'offset_u': [float(offset_u[0]), float(offset_u[1])]}
        st.validate()
        return st

    def object_frame_is_identity(self, tol: float=0.0) -> bool:
        of = self.geometry.object_frame
        return abs(of['scale'] - 1.0) <= tol and abs(of['roll_deg']) <= tol and (max(abs(of['offset_u'][0]), abs(of['offset_u'][1])) <= tol)

    def to_dict(self, arrays: Optional[dict]=None) -> dict:

        def enc(v, key):
            if isinstance(v, np.ndarray):
                if arrays is not None and v.size > 16:
                    arrays[key] = v
                    return {'__npz__': key}
                return v.tolist()
            if isinstance(v, (np.floating,)):
                return float(v)
            if isinstance(v, (np.integer,)):
                return int(v)
            if isinstance(v, dict):
                return {str(k): enc(x, f'{key}.{k}') for k, x in v.items()}
            if isinstance(v, (list, tuple)):
                return [enc(x, f'{key}.{i}') for i, x in enumerate(v)]
            return v

        def block(obj, key):
            return {k: enc(getattr(obj, k), f'{key}.{k}') for k in obj.__dataclass_fields__ if not (k in OMIT_WHEN_NONE and getattr(obj, k) is None)}
        return {'contract_version': CONTRACT_VERSION, 'name': self.name, 'sensor': {k: getattr(self.sensor, k) for k in self.sensor.__dataclass_fields__}, 'channels': list(self.channels), 'spec': enc(self.spec, 'spec'), 'spectral': enc(self.spectral, 'spectral'), 'geometry': block(self.geometry, 'geometry'), 'ri': block(self.ri, 'ri'), 'psf': block(self.psf, 'psf'), 'misalignment': block(self.misalignment, 'misalignment'), 'uncertainty': None if self.uncertainty is None else block(self.uncertainty, 'uncertainty'), 'provenance': enc(self.provenance, 'provenance'), 'notes': self.notes}

    @classmethod
    def from_dict(cls, d: Mapping, arrays: Optional[Mapping]=None) -> 'LensStateV2':
        d = _decode(dict(d), arrays)
        if int(d.get('contract_version', 0)) != CONTRACT_VERSION:
            raise ValueError(f'not a contract v2 state (contract_version {d.get('contract_version')})')
        kw = {k: d[k] for k in ('name', 'spectral', 'channels', 'spec', 'provenance', 'notes') if k in d}
        return cls(geometry=GeometryV2(**d['geometry']), ri=RIV2(**d['ri']), psf=PSFFieldV2(**d['psf']), misalignment=MisalignmentV2(**d.get('misalignment') or {}), sensor=SensorSpec(**d.get('sensor', {})), uncertainty=None if d.get('uncertainty') is None else UncertaintyV2(**d['uncertainty']), **kw)

    def save(self, path: Union[str, Path], npz: bool=False) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        arrays: Optional[dict] = {} if npz else None
        d = self.to_dict(arrays)
        if npz:
            npz_path = path.with_suffix('.npz')
            np.savez(npz_path, **{k.replace('.', '__'): v for k, v in arrays.items()})
            d['__npz_file__'] = npz_path.name
        path.write_text(json.dumps(d, indent=1), encoding='utf-8')
        return path

    @classmethod
    def load(cls, path: Union[str, Path]) -> 'LensStateV2':
        path = Path(path)
        d = json.loads(path.read_text(encoding='utf-8'))
        arrays = None
        if d.get('__npz_file__'):
            with np.load(path.parent / d['__npz_file__']) as z:
                arrays = {k.replace('__', '.'): z[k] for k in z.files}
        return cls.from_dict(d, arrays)

def _plain_spec(spec: Mapping) -> dict:
    out = {}
    for k, v in dict(spec or {}).items():
        if isinstance(v, np.ndarray):
            out[k] = v.tolist()
        elif isinstance(v, Mapping):
            out[k] = _plain_spec(v)
        else:
            out[k] = v
    return out

def _decode(obj: Any, arrays: Optional[Mapping]) -> Any:
    if isinstance(obj, dict):
        if set(obj) == {'__npz__'}:
            if arrays is None:
                raise ValueError('state references an npz array but no npz file was loaded')
            return np.array(arrays[obj['__npz__']], dtype=np.float64)
        return {k: _decode(v, arrays) for k, v in obj.items() if k != '__npz_file__'}
    if isinstance(obj, list):
        return [_decode(v, arrays) for v in obj]
    return obj

def is_v2(state: Any) -> bool:
    return int(getattr(state, 'contract_version', 1) or 1) >= 2

def load_state(path: Union[str, Path]) -> Union[LensState, LensStateV2]:
    path = Path(path)
    d = json.loads(path.read_text(encoding='utf-8'))
    if int(d.get('contract_version', 1) or 1) >= 2:
        return LensStateV2.load(path)
    return LensState.from_dict(d)

def greville(knots: np.ndarray, degree: int=SPLINE_DEGREE) -> np.ndarray:
    t = np.asarray(knots, dtype=np.float64)
    n = len(t) - degree - 1
    return np.array([t[j + 1:j + degree + 1].mean() for j in range(n)])

def spline_fit(x: np.ndarray, y: np.ndarray, knots: np.ndarray, weights: Optional[np.ndarray]=None, *, fix_first: Optional[float]=None, smooth: float=1e-07, monotone: bool=False, min_step: float=1e-06) -> np.ndarray:
    if monotone:
        return _spline_fit_monotone(x, y, knots, weights, fix_first=fix_first, smooth=smooth, min_step=min_step)
    x = np.asarray(x, dtype=np.float64).reshape(-1)
    y = np.asarray(y, dtype=np.float64).reshape(-1)
    A = bspline_design(x, knots)
    n = A.shape[1]
    W = np.ones(len(x)) if weights is None else np.asarray(weights, dtype=np.float64).reshape(-1)
    D = _spline_penalty(knots)
    lam = float(smooth) * max(float((W[:, None] * A * A).sum(0).mean()), 1e-30) / max(float((D * D).sum(1).mean()), 1e-30)
    sw = np.sqrt(W)
    M = np.vstack([A * sw[:, None], math.sqrt(lam) * D])
    rhs = np.concatenate([y * sw, np.zeros(n - 2)])
    if fix_first is not None:
        rhs = rhs - M[:, 0] * float(fix_first)
        coef, *_ = np.linalg.lstsq(M[:, 1:], rhs, rcond=None)
        return np.concatenate([[float(fix_first)], coef])
    coef, *_ = np.linalg.lstsq(M, rhs, rcond=None)
    return coef

def _spline_penalty(knots: np.ndarray) -> np.ndarray:
    xi = greville(knots)
    n = len(xi)
    D = np.zeros((n - 2, n))
    for j in range(n - 2):
        a, b = (1.0 / max(xi[j + 1] - xi[j], 1e-12), 1.0 / max(xi[j + 2] - xi[j + 1], 1e-12))
        D[j, j], D[j, j + 1], D[j, j + 2] = (a, -(a + b), b)
    return D

def _spline_fit_monotone(x, y, knots, weights, *, fix_first, smooth, min_step) -> np.ndarray:
    from scipy.optimize import lsq_linear
    x = np.asarray(x, dtype=np.float64).reshape(-1)
    y = np.asarray(y, dtype=np.float64).reshape(-1)
    A = bspline_design(x, knots)
    n = A.shape[1]
    W = np.ones(len(x)) if weights is None else np.asarray(weights, dtype=np.float64).reshape(-1)
    D = _spline_penalty(knots)
    lam = float(smooth) * max(float((W[:, None] * A * A).sum(0).mean()), 1e-30) / max(float((D * D).sum(1).mean()), 1e-30)
    sw = np.sqrt(W)
    M = np.vstack([A * sw[:, None], math.sqrt(lam) * D])
    rhs = np.concatenate([y * sw, np.zeros(n - 2)])
    scale = max(float(np.ptp(y)), 1e-12)
    if fix_first is not None:
        Tm = np.tril(np.ones((n, n)))[:, 1:]
        Tm[0, :] = 0.0
        rhs = rhs - M[:, 0] * float(fix_first)
        res = lsq_linear(M @ Tm, rhs, bounds=(min_step * scale, np.inf), lsmr_tol='auto', method='bvls')
        return float(fix_first) + Tm @ res.x
    Tm = np.tril(np.ones((n, n)))
    lb = np.full(n, min_step * scale)
    lb[0] = -np.inf
    res = lsq_linear(M @ Tm, rhs, bounds=(lb, np.inf), method='bvls')
    return Tm @ res.x

def radial_h_coef_from_samples(w: np.ndarray, h: np.ndarray, knots: np.ndarray=GEOM_KNOTS_V2, weights: Optional[np.ndarray]=None, smooth: float=1e-07, monotone: bool=True) -> np.ndarray:
    return spline_fit(w, h, knots, weights, fix_first=0.0, smooth=smooth, monotone=monotone)

def make_state_v2(name: str, *, h_coef: np.ndarray, s_coef: Optional[np.ndarray]=None, field_r: Sequence[float]=(0.0, 1.0), zernike: Optional[np.ndarray]=None, fno: float=2.0, spectral: Optional[dict]=None, u_ref: float=0.8, cx_px: Optional[float]=None, cy_px: Optional[float]=None, psi_deg: float=0.0, tilt_x_deg: float=0.0, tilt_y_deg: float=0.0, tilt_profile: Optional[dict]=None, spec: Optional[dict]=None, sensor: Optional[SensorSpec]=None, psf_source: str='synthetic', provenance: Optional[dict]=None, **kw) -> LensStateV2:
    from lensrestore.engine.core.spectral import sub_wavelengths
    sensor = sensor or default_sensor()
    xs, ys = sensor_centre(sensor)
    sp = spectral or sub_wavelengths(3)
    C, K = np.asarray(sp['wavelengths_um']).shape
    F = len(field_r)
    z = np.zeros((F, C, K, N_ZERNIKE)) if zernike is None else np.asarray(zernike, dtype=np.float64)
    geo = GeometryV2(h_coef=h_coef, cx_px=xs if cx_px is None else cx_px, cy_px=ys if cy_px is None else cy_px, psi_deg=psi_deg, u_ref=u_ref, tilt_profile=tilt_profile or {'kind': 'free', 'coef': np.zeros((C, 3))})
    ri = RIV2(s_coef=np.ones((C, RI_N_BASIS)) if s_coef is None else s_coef, center_px=[geo.cx_px, geo.cy_px], rho_obs_max=kw.pop('rho_obs_max', RI_RHO_MAX))
    psf = PSFFieldV2(field_r=field_r, zernike=z, fno=fno, source=psf_source, pupil_scale_xy=kw.pop('pupil_scale_xy', None), pupil_vignetting=kw.pop('pupil_vignetting', None))
    mis = MisalignmentV2(tilt_x_deg=tilt_x_deg, tilt_y_deg=tilt_y_deg)
    return LensStateV2(name=name, geometry=geo, ri=ri, psf=psf, spectral=sp, misalignment=mis, sensor=sensor, spec=spec or {}, provenance=provenance or {'producer': 'synthetic', 'lossy': False}, **kw)

def ideal_state_v2(name: str='ideal_v2', *, fx_px: float=3000.0, u_ref: float=0.8, fno: float=2.0, **kw) -> LensStateV2:
    h = np.array([radial_h_coef_from_samples(np.linspace(0, GEOM_W_MAX, 200), fx_px * u_ref * np.linspace(0, GEOM_W_MAX, 200))] * 3)
    return make_state_v2(name, h_coef=h, u_ref=u_ref, fno=fno, **kw)
warnings.filterwarnings('default', category=RuntimeWarning, module=__name__)
