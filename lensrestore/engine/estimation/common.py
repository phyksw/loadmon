from __future__ import annotations
import copy
import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence, Union
import numpy as np
import torch
from torch import Tensor, nn
from lensrestore.engine.core.lens_state import N_ZERNIKE, LensState, SensorSpec
from lensrestore.engine.data import charts as C
from lensrestore.engine.physics import PARAM_KEYS, apply_homography, distort_points, fringe_nm, intrinsics, sensor_homography, to_params, undistort_points
from lensrestore.engine.physics.params import resolve
REF_WAVELENGTH_UM: float = 0.55
ArrayLike = Union[np.ndarray, Tensor, Sequence[float]]
__all__ = ['REF_WAVELENGTH_UM', 'FRINGE_NM', 'zernike_names', 'is_centrosymmetric', 'is_x_even', 'twin_zernike', 'select_terms', 'default_curriculum', 'radial_order', 'azimuthal_order', 'SymmetryPrior', 'symmetry_mask', 'enforce_symmetry', 'COVERAGE_MIN_WEIGHT', 'node_coverage', 'last_covered_node', 'as_image_tensor', 'noise_variance', 'median3', 'blind_state', 'finalize_state', 'chart_to_sensor_points', 'sensor_to_scene_points', 'sensor_to_lens_points', 'ideal_radius_azimuth', 'ChartScene', 'render_ideal_chart', 'build_chart_scene', 'required_margin', 'SceneMarginError', 'MAX_SCENE_MARGIN_FRAC', 'MAX_SCENE_BYTES', 'ZernikeField', 'param_dict', 'geometry_from_params']
FRINGE_NM: tuple[tuple[int, int], ...] = fringe_nm(N_ZERNIKE, 'zemax')

def zernike_names(n_terms: int=N_ZERNIKE) -> list[str]:
    from lensrestore.engine.physics import FRINGE_NAMES
    return [FRINGE_NAMES[j] if j < len(FRINGE_NAMES) else f'Z{j + 1}' for j in range(n_terms)]

def radial_order(j: int) -> int:
    return FRINGE_NM[j][0]

def azimuthal_order(j: int) -> int:
    return abs(FRINGE_NM[j][1])

def is_centrosymmetric(j: int) -> bool:
    return FRINGE_NM[j][1] % 2 == 0

def is_x_even(j: int) -> bool:
    m = FRINGE_NM[j][1]
    return m >= 0 and m % 2 == 0 or (m < 0 and -m % 2 == 1)

def twin_zernike(z: Union[np.ndarray, Tensor]) -> Union[np.ndarray, Tensor]:
    sign = np.array([-1.0 if is_centrosymmetric(j) else 1.0 for j in range(N_ZERNIKE)])
    if torch.is_tensor(z):
        return z * torch.as_tensor(sign[:z.shape[-1]], dtype=z.dtype, device=z.device)
    return np.asarray(z) * sign[:np.asarray(z).shape[-1]]

def select_terms(max_fringe: int=16, *, symmetric: bool=True, include_tilt: bool=False, min_fringe: int=4) -> list[int]:
    out = []
    if include_tilt:
        out += [j for j in (1, 2) if not symmetric or is_x_even(j)]
    out += [j for j in range(min_fringe - 1, min(max_fringe, N_ZERNIKE)) if not symmetric or is_x_even(j)]
    return out

def default_curriculum(max_fringe: int=16, *, symmetric: bool=True) -> tuple[tuple[int, ...], ...]:
    stage1 = tuple(select_terms(9, symmetric=symmetric))
    stages = [stage1]
    if max_fringe > 9:
        stages.append(tuple(select_terms(min(max_fringe, 16), symmetric=symmetric)))
    if max_fringe > 16:
        stages.append(tuple(select_terms(max_fringe, symmetric=symmetric)))
    return tuple(stages)

@dataclass
class SymmetryPrior:
    mode: str = 'rotational'
    axis_hard_zero: bool = True
    axis_r: float = 1e-06
    near_axis_r: float = 0.5
    zero_x_odd: bool = True

    def __post_init__(self) -> None:
        if self.mode not in ('rotational', 'none'):
            raise ValueError(f"SymmetryPrior.mode must be 'rotational' or 'none', got {self.mode!r}")

    @property
    def enabled(self) -> bool:
        return self.mode == 'rotational'

    def summary(self) -> dict:
        return {'mode': self.mode, 'axis_hard_zero': self.axis_hard_zero, 'axis_r': self.axis_r, 'near_axis_r': self.near_axis_r, 'zero_x_odd': self.zero_x_odd}

    @classmethod
    def coerce(cls, v: Union['SymmetryPrior', str, bool, None]) -> 'SymmetryPrior':
        if isinstance(v, SymmetryPrior):
            return v
        if v is None or v is True:
            return cls()
        if v is False:
            return cls(mode='none')
        return cls(mode=str(v))

def symmetry_mask(field_r: Sequence[float], sym: Optional[SymmetryPrior], n_terms: int=N_ZERNIKE) -> np.ndarray:
    fr = np.asarray(field_r, dtype=np.float64)
    mask = np.ones((len(fr), n_terms))
    if sym is None or not sym.enabled:
        return mask
    for j in range(n_terms):
        if sym.zero_x_odd and (not is_x_even(j)):
            mask[:, j] = 0.0
        elif sym.axis_hard_zero and azimuthal_order(j) != 0:
            mask[fr <= sym.axis_r, j] = 0.0
    return mask

def enforce_symmetry(zernike: Union[np.ndarray, Tensor], field_r: Sequence[float], sym: Optional[SymmetryPrior]) -> Union[np.ndarray, Tensor]:
    m = symmetry_mask(field_r, sym, int(zernike.shape[-1]))[:, None, :]
    if torch.is_tensor(zernike):
        return zernike * torch.as_tensor(m, dtype=zernike.dtype, device=zernike.device)
    return np.asarray(zernike, dtype=np.float64) * m
COVERAGE_MIN_WEIGHT: float = 2.0 / 3.0

def node_coverage(field_r: Sequence[float], target_r: Sequence[float], *, min_weight: float=COVERAGE_MIN_WEIGHT) -> np.ndarray:
    fr = np.asarray(field_r, dtype=np.float64)
    r = np.asarray(target_r, dtype=np.float64).reshape(-1)
    r = r[np.isfinite(r)]
    F_ = len(fr)
    cov = np.zeros(F_, dtype=bool)
    if F_ == 0 or r.size == 0:
        return cov
    if F_ == 1:
        cov[0] = True
        return cov
    for f in range(F_):
        w = np.zeros_like(r)
        if f > 0:
            sel = (r >= fr[f - 1]) & (r <= fr[f])
            w[sel] = (r[sel] - fr[f - 1]) / max(fr[f] - fr[f - 1], 1e-12)
        else:
            w[r <= fr[0]] = 1.0
        if f < F_ - 1:
            sel = (r >= fr[f]) & (r <= fr[f + 1])
            w[sel] = np.maximum(w[sel], (fr[f + 1] - r[sel]) / max(fr[f + 1] - fr[f], 1e-12))
        else:
            w[r >= fr[-1]] = 1.0
        cov[f] = bool((w >= min_weight - 1e-12).any())
    return cov

def last_covered_node(field_r: Sequence[float], r_max: Optional[float], *, min_weight: float=COVERAGE_MIN_WEIGHT) -> Optional[int]:
    if r_max is None:
        return None
    fr = np.asarray(field_r, dtype=np.float64)
    cov = node_coverage(fr, [float(r_max)], min_weight=min_weight)
    inner = fr <= float(r_max)
    idx = np.flatnonzero(cov | inner)
    if len(idx) == 0 or idx[-1] >= len(fr) - 1:
        return None
    return int(idx[-1])

def as_image_tensor(img: Union[np.ndarray, Tensor], n_channels: Optional[int]=None, dtype: torch.dtype=torch.float32) -> Tensor:
    if isinstance(img, np.ndarray):
        t = C.chart_to_tensor(img, n_channels=n_channels)
    else:
        t = img if img.dim() == 4 else img[None]
        if t.shape[0] != 1:
            raise ValueError('batch size must be 1 (one chart image)')
        if n_channels is not None and t.shape[1] != n_channels:
            if t.shape[1] != 1:
                raise ValueError(f'image has {t.shape[1]} channels, lens has {n_channels} wavelengths')
            t = t.expand(-1, n_channels, -1, -1)
    return t.detach().to(dtype=dtype).contiguous()

def noise_variance(obs: Tensor, sensor: SensorSpec, floor: float=1e-08) -> Tensor:
    var = float(sensor.shot_noise_gain) * obs.clamp_min(0.0) + float(sensor.read_noise) ** 2
    return var.clamp_min(floor)

def median3(x: Tensor) -> Tensor:
    B, C_, H, W = x.shape
    xp = torch.nn.functional.pad(x, (1, 1, 1, 1), mode='replicate')
    return xp.unfold(2, 3, 1).unfold(3, 3, 1).reshape(B, C_, H, W, 9).median(-1).values

def blind_state(template: LensState, *, name: Optional[str]=None, seed_even: float=0.0) -> LensState:
    st = copy.deepcopy(template)
    st.name = name or f'{template.name}_blind'
    st.zernike = np.zeros_like(np.asarray(template.zernike, dtype=np.float64))
    if seed_even:
        st.zernike[:, :, 3] = seed_even
    st.distortion_k = np.zeros_like(np.asarray(template.distortion_k, dtype=np.float64))
    st.ri_coef = np.zeros(3)
    st.tangential_p = np.zeros(2)
    st.tilt_x_deg = st.tilt_y_deg = st.rot_deg = 0.0
    st.shift_x_px = st.shift_y_px = 0.0
    return st

def finalize_state(params: Mapping[str, Any], template: LensState, *, name: str, notes: str) -> LensState:
    from lensrestore.engine.physics import from_params
    st = from_params({k: v if torch.is_tensor(v) else torch.as_tensor(np.asarray(v, dtype=np.float64)) for k, v in params.items() if k in PARAM_KEYS}, template)
    st.name = name
    st.efl_mm = float(template.efl_mm) * float(st.fx) / float(template.fx)
    st.notes = notes
    return st

def param_dict(state: LensState, dtype: torch.dtype=torch.float64) -> dict[str, Tensor]:
    return to_params(state, dtype=dtype)

def geometry_from_params(params: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in ('distortion_k', 'tangential_p', 'fx', 'fy', 'cx', 'cy', 'tilt_x_deg', 'tilt_y_deg', 'rot_deg', 'shift_x_px', 'shift_y_px', 'ri_coef'):
        if k in params:
            v = params[k]
            v = v.detach().cpu().double().numpy() if torch.is_tensor(v) else np.asarray(v, dtype=np.float64)
            out[k] = float(v) if v.ndim == 0 else v.tolist()
    return out

def _as_t(x: ArrayLike, dtype: torch.dtype) -> Tensor:
    return x.to(dtype) if torch.is_tensor(x) else torch.as_tensor(np.asarray(x, dtype=np.float64), dtype=dtype)

def chart_to_sensor_points(xy: ArrayLike, params: Any, state: Optional[LensState], template_K: ArrayLike, *, offsets: Optional[ArrayLike]=None, wl: Optional[int]=None, dtype: torch.dtype=torch.float64) -> Tensor:
    p, st = resolve(params, state, dtype=dtype) if not isinstance(params, LensState) else (to_params(params, dtype=dtype), params)
    pts = _as_t(xy, p['fx'].dtype).to(p['fx'].device)
    T = intrinsics(p) @ torch.linalg.inv(_as_t(template_K, p['fx'].dtype).to(p['fx'].device))
    Hm = sensor_homography(p, st)
    L = st.n_wavelengths
    off = None if offsets is None else _as_t(offsets, p['fx'].dtype).to(p['fx'].device)
    if off is not None and off.dim() == 3:
        out = []
        wls = range(L) if wl is None else [wl]
        for l in wls:
            pi = apply_homography(T, pts + off[:, l])
            out.append(apply_homography(Hm, distort_points(pi, p, st, wl=l)))
        res = torch.stack(out, 0)
        return res[0] if wl is not None else res
    q = pts if off is None else pts + off
    pi = apply_homography(T, q)
    pr = distort_points(pi, p, st, wl=wl)
    return apply_homography(Hm, pr)

def sensor_to_lens_points(xy: Tensor, params: Any, state: Optional[LensState]=None) -> Tensor:
    p, st = resolve(params, state, dtype=xy.dtype) if not isinstance(params, LensState) else (to_params(params, dtype=xy.dtype), params)
    return apply_homography(torch.linalg.inv(sensor_homography(p, st)), xy)

def sensor_to_scene_points(xy: Tensor, params: Any, state: Optional[LensState], scene_K: ArrayLike, n_iter: int=8) -> tuple[Tensor, Tensor]:
    p, st = resolve(params, state, dtype=xy.dtype) if not isinstance(params, LensState) else (to_params(params, dtype=xy.dtype), params)
    pr = apply_homography(torch.linalg.inv(sensor_homography(p, st)), xy)
    pi = undistort_points(pr, p, st, n_iter=n_iter)
    T = _as_t(scene_K, xy.dtype).to(xy.device) @ torch.linalg.inv(intrinsics(p))
    return (apply_homography(T, pi), pr)

def ideal_radius_azimuth(xy: ArrayLike, params: Any, state: Optional[LensState], template_K: ArrayLike) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    p, st = resolve(params, state, dtype=torch.float64) if not isinstance(params, LensState) else (to_params(params, dtype=torch.float64), params)
    with torch.no_grad():
        T = intrinsics(p) @ torch.linalg.inv(_as_t(template_K, torch.float64))
        pi = apply_homography(T, _as_t(xy, torch.float64)).numpy()
        cx, cy = (float(p['cx']), float(p['cy']))
    dx, dy = (pi[:, 0] - cx, pi[:, 1] - cy)
    r = np.hypot(dx, dy) / float(st.sensor.rho_max_px)
    phi = np.where(np.hypot(dx, dy) < 1e-09, 0.0, np.arctan2(dy, dx))
    return (r, phi, dx, dy)

@dataclass
class ChartScene:
    scene: Tensor
    scene_K: np.ndarray
    margin_xy: tuple[int, int]
    chart_hw: tuple[int, int]

    @property
    def scene_hw(self) -> tuple[int, int]:
        return (int(self.scene.shape[-2]), int(self.scene.shape[-1]))

    def scene_K_tensor(self, dtype: torch.dtype=torch.float64) -> Tensor:
        return torch.as_tensor(np.asarray(self.scene_K, dtype=np.float64), dtype=dtype)

def render_ideal_chart(meta: Mapping[str, Any]) -> np.ndarray:
    kind = str(meta['chart'])
    kw = dict(meta.get('params', {}))
    if kind in ('circle', 'ring'):
        if isinstance(kw.get('grid'), list):
            kw['grid'] = tuple(kw['grid'])
        img, _ = C.circle_chart(int(meta['H']), int(meta['W']), lo=float(meta['lo']), hi=float(meta['hi']), channels=1, **kw)
        return img
    if kind == 'flat_field':
        kw.pop('level', None)
        img, _ = C.flat_field(int(meta['H']), int(meta['W']), level=float(meta['lo']), channels=1, patch_grid=tuple(kw.get('patch_grid', (7, 9))), patch_frac=float(kw.get('patch_frac', 0.5)))
        return img
    if kind == 'siemens_star':
        kw['background'] = float(meta['background'])
    for key in ('grid', 'squares', 'patch_grid'):
        if key in kw and isinstance(kw[key], list):
            kw[key] = tuple(kw[key])
    if kw.get('homography') is not None:
        kw['homography'] = np.asarray(kw['homography'], dtype=np.float64)
    elif 'homography' in kw:
        kw.pop('homography')
    img, _ = C.make_chart(kind, int(meta['H']), int(meta['W']), lo=float(meta['lo']), hi=float(meta['hi']), channels=1, **kw)
    return img
MAX_SCENE_MARGIN_FRAC: float = 0.15
MAX_SCENE_BYTES: int = 512 * 2 ** 20

class SceneMarginError(ValueError):
    pass

def build_chart_scene(meta: Mapping[str, Any], template: LensState, *, chart_img: Optional[np.ndarray]=None, margin_xy: tuple[int, int]=(32, 32), dtype: torch.dtype=torch.float32, max_bytes: Optional[int]=MAX_SCENE_BYTES) -> ChartScene:
    img = render_ideal_chart(meta) if chart_img is None else np.asarray(chart_img, dtype=np.float32)
    if img.ndim == 2:
        img = img[..., None]
    H, W = img.shape[:2]
    if (H, W) != (template.sensor.height_px, template.sensor.width_px):
        raise ValueError(f'chart {H}x{W} does not match the template sensor {template.sensor.height_px}x{template.sensor.width_px}')
    mx, my = (int(margin_xy[0]), int(margin_xy[1]))
    if mx < 0 or my < 0:
        raise ValueError(f'negative scene margin {margin_xy}')
    L = int(template.n_wavelengths)
    if img.shape[2] not in (1, L):
        raise ValueError(f'cannot map {img.shape[2]} channels to {L}')
    Hs, Ws = (H + 2 * my, W + 2 * mx)
    nbytes = 4 * L * Hs * Ws
    if max_bytes is not None and nbytes > int(max_bytes):
        raise SceneMarginError(f'chart scene {Ws}x{Hs}x{L} (margin {mx}, {my} px) needs {nbytes / 2 ** 20:.0f} MB > {int(max_bytes) / 2 ** 20:.0f} MB: the estimate is pathological')
    img32 = np.asarray(img, dtype=np.float32)
    scene = torch.empty((1, L, Hs, Ws), dtype=torch.float32)
    bg = float(meta['background'])
    for c in range(L):
        plane = scene[0, c]
        plane.fill_(bg)
        plane[my:my + H, mx:mx + W] = torch.from_numpy(np.ascontiguousarray(img32[..., c if img32.shape[2] == L else 0]))
    scene = scene.to(dtype)
    sK = np.asarray(template.intrinsics_matrix(), dtype=np.float64).copy()
    sK[0, 2] += mx
    sK[1, 2] += my
    return ChartScene(scene, sK, (mx, my), (H, W))

def required_margin(states: Sequence[LensState], template: LensState, psf_size: int=21, pad_px: int=8, max_frac: Optional[float]=MAX_SCENE_MARGIN_FRAC) -> tuple[int, int]:
    from lensrestore.engine.data.pairs import sampling_bbox
    H, W = (template.sensor.height_px, template.sensor.width_px)
    K0 = np.asarray(template.intrinsics_matrix(), dtype=np.float64)
    need_x = need_y = 0.0
    for st in states:
        x0, y0, x1, y1 = sampling_bbox(st, K0)
        need_x = max(need_x, -x0, x1 - (W - 1.0))
        need_y = max(need_y, -y0, y1 - (H - 1.0))
    half = int(psf_size) // 2
    if max_frac is not None:
        cap_x, cap_y = (float(max_frac) * W, float(max_frac) * H)
        if not (need_x <= cap_x and need_y <= cap_y):
            raise SceneMarginError(f"scene margin needed ({need_x:.4g}, {need_y:.4g}) px (+ {half + int(pad_px)} px PSF / pad) exceeds the cap {float(max_frac):.0%} of the {W}x{H} frame ({cap_x:.0f}, {cap_y:.0f}) px: the estimate's sampling bbox is pathological (nothing allocated)")
    return (int(math.ceil(max(need_x, 0.0))) + half + int(pad_px), int(math.ceil(max(need_y, 0.0))) + half + int(pad_px))

class ZernikeField(nn.Module):

    def __init__(self, base: Union[np.ndarray, Tensor], terms: Sequence[int], wavelengths_um: Sequence[float], *, ref_um: float=REF_WAVELENGTH_UM, chromatic: bool=True, dtype: torch.dtype=torch.float32, field_r: Optional[Sequence[float]]=None, last_observed: Optional[int]=None, symmetry: Optional[SymmetryPrior]=None) -> None:
        super().__init__()
        b = _as_t(base, dtype).detach().clone()
        if b.dim() != 3 or b.shape[-1] != N_ZERNIKE:
            raise ValueError(f'base must be (F, L, {N_ZERNIKE}), got {tuple(b.shape)}')
        F_ = b.shape[0]
        self.symmetry = symmetry if symmetry is not None and symmetry.enabled else None
        if self.symmetry is not None and field_r is None:
            raise ValueError('ZernikeField(symmetry=...) needs field_r')
        self.field_r_np = None if field_r is None else np.asarray(field_r, dtype=np.float64)
        mask = symmetry_mask(self.field_r_np if field_r is not None else np.linspace(0.0, 1.0, F_), self.symmetry)
        self.register_buffer('sym_mask', torch.as_tensor(mask[:, None, :], dtype=dtype))
        self.register_buffer('base', b * self.sym_mask)
        self.register_buffer('w', torch.as_tensor([ref_um / float(l) for l in wavelengths_um], dtype=dtype))
        self.ref_um = float(ref_um)
        self.chromatic = bool(chromatic)
        self.extrap: list[tuple[int, float]] = []
        self.last_observed = None
        if field_r is not None and last_observed is not None and (1 <= int(last_observed) < F_ - 1):
            fr = np.asarray(field_r, dtype=np.float64)
            o = int(last_observed)
            self.last_observed = o
            self.extrap = [(f, float((fr[f] - fr[o]) / max(fr[o] - fr[o - 1], 1e-06))) for f in range(o + 1, F_)]
        self.terms: list[int] = []
        self.opd = nn.Parameter(torch.zeros(b.shape[0], 0, dtype=dtype))
        self.dopd = nn.Parameter(torch.zeros(b.shape[0], b.shape[1], 0, dtype=dtype), requires_grad=self.chromatic)
        self.set_terms(terms)

    @property
    def n_fields(self) -> int:
        return int(self.base.shape[0])

    def term_mask(self) -> Tensor:
        return self.sym_mask[:, 0, self.terms]

    def set_terms(self, terms: Sequence[int]) -> None:
        with torch.no_grad():
            cur = self.forward().detach().clone() if self.terms else self.base.clone()
            self.base.copy_(cur)
            t = [int(j) for j in terms]
            sel = cur[:, :, t] / self.w[None, :, None]
            opd = sel.mean(1)
            dopd = sel - opd[:, None, :]
        self.terms = t
        self.opd = nn.Parameter(opd.clone())
        self.dopd = nn.Parameter(dopd.clone(), requires_grad=self.chromatic)

    def forward(self) -> Tensor:
        if not self.terms:
            return self.base
        sel = (self.opd[:, None, :] + self.dopd) * self.w[None, :, None]
        if self.symmetry is not None:
            sel = sel * self.term_mask()[:, None, :]
        if self.extrap:
            o = self.last_observed
            rows = list(sel[:o + 1].unbind(0))
            for _, t in self.extrap:
                rows.append(sel[o] + t * (sel[o] - sel[o - 1]))
            sel = torch.stack(rows, 0)
        z = self.base.clone()
        z[:, :, self.terms] = sel
        if self.symmetry is not None:
            z = z * self.sym_mask
        return z

    @staticmethod
    def last_observed_node(field_r: Sequence[float], r_max: Optional[float], tol: Optional[float]=None, *, min_weight: float=COVERAGE_MIN_WEIGHT) -> Optional[int]:
        if r_max is None:
            return None
        if tol is None:
            return last_covered_node(field_r, r_max, min_weight=min_weight)
        fr = np.asarray(field_r, dtype=np.float64)
        idx = np.flatnonzero(fr <= r_max + tol)
        if len(idx) == 0 or idx[-1] >= len(fr) - 1:
            return None
        return int(idx[-1])

    def axis_sigma_scale(self, field_r: Optional[Sequence[float]]=None, nf: Optional[int]=None) -> Tensor:
        nf = self.opd.shape[0] if nf is None else int(nf)
        one = torch.ones(nf, len(self.terms), dtype=self.opd.dtype, device=self.opd.device)
        sym = self.symmetry
        if sym is None or sym.near_axis_r <= 0 or (not self.terms):
            return one
        fr_src = field_r if field_r is not None else self.field_r_np
        fr = torch.as_tensor(np.asarray(fr_src, dtype=np.float64)[:nf], dtype=self.opd.dtype, device=self.opd.device)
        m = torch.as_tensor([azimuthal_order(j) for j in self.terms], dtype=self.opd.dtype, device=self.opd.device)
        s = (fr[:, None] / float(sym.near_axis_r)).clamp(max=1.0) ** m[None, :]
        return s.clamp_min(0.001)

    def prior(self, *, sigma2: float=0.5, decay: float=0.6, chroma_sigma: float=0.05, loca_sigma: float=0.15, smooth_sigma: float=0.15, tilt_sigma: float=0.5, field_r: Optional[Sequence[float]]=None) -> Tensor:
        if not self.terms:
            return self.base.new_zeros(())
        nf = self.last_observed + 1 if self.extrap else self.opd.shape[0]
        opd, dopd = (self.opd[:nf], self.dopd[:nf])
        if self.symmetry is not None:
            tm = self.term_mask()[:nf]
            opd, dopd = (opd * tm, dopd * tm[:, None, :])
        n = torch.as_tensor([radial_order(j) for j in self.terms], dtype=opd.dtype, device=opd.device)
        sig = sigma2 * decay ** (n - 2).clamp_min(0)
        is_tilt = torch.as_tensor([j in (1, 2) for j in self.terms], device=opd.device)
        sig = torch.where(is_tilt, torch.full_like(sig, tilt_sigma), sig)
        sig = sig[None, :] * self.axis_sigma_scale(field_r, nf)
        e = 0.5 * ((opd / sig) ** 2).sum()
        cs = torch.as_tensor([loca_sigma if j == 3 else chroma_sigma for j in self.terms], dtype=opd.dtype, device=opd.device)
        e = e + 0.5 * ((dopd / cs) ** 2).sum()
        if nf >= 3 and smooth_sigma > 0:
            fr = torch.as_tensor(np.asarray(field_r if field_r is not None else self.field_r_np if self.field_r_np is not None else np.linspace(0, 1, self.opd.shape[0]), dtype=np.float64)[:nf], dtype=opd.dtype, device=opd.device)
            h = (fr[1:] - fr[:-1]).clamp_min(0.001)
            slope = (opd[1:] - opd[:-1]) / h[:, None]
            curv = (slope[1:] - slope[:-1]) * (0.5 * (h[1:] + h[:-1]))[:, None]
            e = e + 0.5 * ((curv / smooth_sigma) ** 2).sum()
        return e
