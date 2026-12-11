from __future__ import annotations
import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence
import numpy as np
import torch
from scipy.ndimage import uniform_filter
from lensrestore.engine.core.lens_state import LensState
from lensrestore.engine.estimation.common import chart_to_sensor_points
from lensrestore.engine.physics import apply_homography, distort_points, intrinsics, sensor_homography, to_params
__all__ = ['DotMeasurements', 'measure_dot_centroids', 'GeometryFit', 'fit_geometry', 'geometry_mapping', 'homography_tilt', 'ZhangResult', 'zhang_calibration', 'opencv_to_lensstate_distortion', 'RadialCentroidField']
GEOMETRY_KEYS = ('k', 'p', 'f', 'tilt', 'rot', 'shift')

@dataclass
class RadialCentroidField:
    field_r: np.ndarray
    px_per_wave: np.ndarray
    z0: np.ndarray
    sigma: np.ndarray
    tie: list = field(default_factory=list)
    center_xy: tuple = (0.0, 0.0)
    rho_px: float = 1.0

    def __post_init__(self) -> None:
        self.field_r = np.asarray(self.field_r, dtype=np.float64)
        self.px_per_wave = np.asarray(self.px_per_wave, dtype=np.float64)
        self.z0 = np.asarray(self.z0, dtype=np.float64)
        self.sigma = np.asarray(self.sigma, dtype=np.float64)
        tied = {int(f) for f, _ in self.tie}
        self.free = np.array([self.sigma[f] > 0 and f not in tied for f in range(len(self.field_r))])

    def hats(self, xy: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        from lensrestore.engine.physics.conv import hat_weights
        d = np.asarray(xy, dtype=np.float64) - np.asarray(self.center_xy, dtype=np.float64)[None]
        rad = np.hypot(d[:, 0], d[:, 1])
        u = np.where(rad[:, None] > 1e-09, d / np.maximum(rad, 1e-09)[:, None], 0.0)
        fr = self.field_r
        if len(fr) == 1:
            return (np.ones((len(d), 1)), u)
        t = np.interp(rad / float(self.rho_px), fr, np.arange(len(fr), dtype=np.float64))
        return (hat_weights(t, np.arange(len(fr), dtype=np.float64)).T, u)

    def expand(self, z_free: np.ndarray) -> np.ndarray:
        z = self.z0.copy()
        z[self.free] = np.asarray(z_free, dtype=np.float64)
        if self.tie:
            o = min((int(f) for f, _ in self.tie)) - 1
            if o >= 1:
                for f, t in self.tie:
                    z[int(f)] = z[o] + float(t) * (z[o] - z[o - 1])
        return z

@dataclass
class DotMeasurements:
    target_ids: np.ndarray
    ideal_xy: np.ndarray
    obs_xy: np.ndarray
    sigma_px: np.ndarray
    valid: np.ndarray
    bg: np.ndarray
    depth: np.ndarray

    @property
    def n_valid(self) -> int:
        return int(self.valid.all(1).sum())

def measure_dot_centroids(img: np.ndarray, ideal_xy: np.ndarray, predicted_xy: np.ndarray, *, dot_radius_px: float, search_px: float, aperture_px: Optional[float]=None, read_noise: float=0.002, shot_gain: float=0.01, n_iter: int=4, target_ids: Optional[Sequence[int]]=None, polarity: str='dark', edge_margin_px: Optional[float]=None, edge_sigma_factor: float=3.0) -> DotMeasurements:
    a = np.asarray(img, dtype=np.float64)
    if a.ndim == 2:
        a = a[None]
    L, H, W = a.shape
    N = len(predicted_xy)
    sgn = 1.0 if polarity == 'dark' else -1.0
    rad = float(aperture_px if aperture_px is not None else dot_radius_px + 3.0)
    hs = int(math.ceil(search_px))
    box = max(3, 2 * int(round(dot_radius_px)) + 1)
    obs = np.full((N, L, 2), np.nan)
    sig = np.full((N, L), np.inf)
    valid = np.zeros((N, L), dtype=bool)
    bgs = np.full((N, L), np.nan)
    depth = np.zeros((N, L))
    for i in range(N):
        px, py = (float(predicted_xy[i][0]), float(predicted_xy[i][1]))
        if not (np.isfinite(px) and np.isfinite(py)):
            continue
        cx0 = int(np.clip(round(px), min(hs, (W - 1) // 2), max(W - 1 - hs, (W - 1) // 2)))
        cy0 = int(np.clip(round(py), min(hs, (H - 1) // 2), max(H - 1 - hs, (H - 1) // 2)))
        x0, x1 = (max(cx0 - hs, 0), min(cx0 + hs + 1, W))
        y0, y1 = (max(cy0 - hs, 0), min(cy0 + hs + 1, H))
        if x1 - x0 < box + 2 or y1 - y0 < box + 2:
            continue
        win = a[:, y0:y1, x0:x1]
        yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float64)
        bgp = np.broadcast_to(np.median(win.reshape(L, -1), axis=1)[:, None, None], win.shape)
        dark = sgn * (1.0 - win / np.maximum(bgp, 1e-06))
        sm = uniform_filter(dark.sum(0), size=box, mode='nearest')
        iy, ix = np.unravel_index(int(np.argmax(sm)), sm.shape)
        c = np.array([x0 + ix, y0 + iy], dtype=np.float64)
        for _ in range(n_iter):
            d = np.hypot(xx - c[0], yy - c[1])
            ann = (d >= rad + 1.0) & (d <= rad + 4.0)
            if ann.sum() >= 12:
                A = np.stack([np.ones(ann.sum()), xx[ann] - c[0], yy[ann] - c[1]], 1)
                coef, *_ = np.linalg.lstsq(A, win[:, ann].T, rcond=None)
                bgp = coef[0][:, None, None] + coef[1][:, None, None] * (xx - c[0]) + coef[2][:, None, None] * (yy - c[1])
            dark = sgn * (1.0 - win / np.maximum(bgp, 1e-06))
            ap = np.clip(rad + 0.5 - d, 0.0, 1.0)
            wsum = ap * dark.sum(0)
            s = wsum.sum()
            if s <= 1e-09:
                break
            c_new = np.array([(wsum * xx).sum() / s, (wsum * yy).sum() / s])
            if np.hypot(*c_new - c) > hs:
                break
            c = c_new
        d = np.hypot(xx - c[0], yy - c[1])
        ap = np.clip(rad + 0.5 - d, 0.0, 1.0)
        bgc = bgp[:, int(round(c[1])) - y0 if y0 <= round(c[1]) < y1 else 0, int(round(c[0])) - x0 if x0 <= round(c[0]) < x1 else 0]
        for l in range(L):
            wl = ap * dark[l]
            s = wl.sum()
            sp = math.sqrt(shot_gain * max(bgc[l], 0.0) + read_noise ** 2) / max(bgc[l], 1e-06)
            if s <= 0:
                continue
            cxl = (wl * xx).sum() / s
            cyl = (wl * yy).sum() / s
            spread = math.sqrt(float((ap ** 2 * ((xx - cxl) ** 2 + (yy - cyl) ** 2)).sum()) / 2.0)
            sig[i, l] = sp * spread / s
            obs[i, l] = (cxl, cyl)
            bgs[i, l] = bgc[l]
            depth[i, l] = s
            snr = s / max(sp * math.sqrt(float((ap ** 2).sum())), 1e-12)
            valid[i, l] = bool(snr > 5.0 and x0 + 1 <= cxl <= x1 - 2 and (y0 + 1 <= cyl <= y1 - 2))
            if edge_margin_px is not None:
                m_e = float(dot_radius_px) + float(edge_margin_px)
                if not (m_e - 0.5 <= cxl <= W - 0.5 - m_e and m_e - 0.5 <= cyl <= H - 0.5 - m_e):
                    sig[i, l] *= float(edge_sigma_factor)
    ids = np.arange(N) if target_ids is None else np.asarray(target_ids)
    return DotMeasurements(ids, np.asarray(ideal_xy, dtype=np.float64), obs, sig, valid, bgs, depth)

@dataclass
class GeometryFit:
    distortion_k: np.ndarray
    tangential_p: np.ndarray
    fx: float
    fy: float
    tilt_x_deg: float
    tilt_y_deg: float
    rot_deg: float
    shift_x_px: float
    shift_y_px: float
    rms_px: float
    rms_per_wl: np.ndarray
    residuals: np.ndarray
    n_points: int
    success: bool
    message: str = ''
    fitted: tuple[str, ...] = ()
    std: dict = field(default_factory=dict)
    z3: Optional[np.ndarray] = None

    def params(self) -> dict[str, Any]:
        return {'distortion_k': np.asarray(self.distortion_k, dtype=np.float64), 'tangential_p': np.asarray(self.tangential_p, dtype=np.float64), 'fx': float(self.fx), 'fy': float(self.fy), 'tilt_x_deg': float(self.tilt_x_deg), 'tilt_y_deg': float(self.tilt_y_deg), 'rot_deg': float(self.rot_deg), 'shift_x_px': float(self.shift_x_px), 'shift_y_px': float(self.shift_y_px)}

    def apply_to(self, state: LensState) -> LensState:
        import copy
        st = copy.deepcopy(state)
        for k, v in self.params().items():
            setattr(st, k, v)
        st.efl_mm = float(state.efl_mm) * float(self.fx) / float(state.fx)
        return st

    def summary(self) -> dict:
        out = {'rms_px': self.rms_px, 'rms_per_wl': np.asarray(self.rms_per_wl).tolist(), 'n_points': self.n_points, 'success': self.success, 'fitted': list(self.fitted), 'tilt_x_deg': self.tilt_x_deg, 'tilt_y_deg': self.tilt_y_deg, 'rot_deg': self.rot_deg, 'shift_x_px': self.shift_x_px, 'shift_y_px': self.shift_y_px, 'fx': self.fx, 'distortion_k': np.asarray(self.distortion_k).tolist(), 'tangential_p': np.asarray(self.tangential_p).tolist(), 'std': self.std}
        if self.z3 is not None:
            out['z3_opd_waves'] = np.asarray(self.z3).tolist()
        return out
DEFAULT_PRIORS: dict[str, float] = {'tilt': 0.5, 'rot': 3.0, 'shift': 60.0, 'p': 0.002, 'k': 0.3, 'f': 0.1}

def _unpack(theta: np.ndarray, layout: list[tuple[str, int]], base: dict) -> dict:
    vals = dict(base)
    i = 0
    for name, n in layout:
        v = theta[i:i + n]
        i += n
        vals[name] = v
    return vals

def geometry_mapping(state: LensState, template_K: np.ndarray, params: Optional[Mapping[str, Any]]=None):
    p = to_params(state, dtype=torch.float64)
    if params:
        for k, v in params.items():
            if k in p:
                p[k] = torch.as_tensor(np.asarray(v, dtype=np.float64), dtype=torch.float64)

    def f(xy: np.ndarray, wl: Optional[int]=None, offsets: Optional[np.ndarray]=None) -> np.ndarray:
        with torch.no_grad():
            return chart_to_sensor_points(np.asarray(xy, dtype=np.float64), p, state, template_K, offsets=offsets, wl=wl).numpy()
    return f

def fit_geometry(ideal_xy: np.ndarray, obs_xy: np.ndarray, state: LensState, template_K: np.ndarray, *, sigma: Optional[np.ndarray]=None, valid: Optional[np.ndarray]=None, offsets: Optional[np.ndarray]=None, fit: Sequence[str]=GEOMETRY_KEYS, per_wavelength_k: bool=True, k_terms: int=3, priors: Optional[Mapping[str, float]]=None, loss: str='soft_l1', f_scale: float=3.0, sigma_floor: float=0.02, max_nfev: int=200, monotonic_r: float=1.1, min_slope: float=0.3, radial_field: Optional[RadialCentroidField]=None) -> GeometryFit:
    from scipy.optimize import least_squares
    pr = dict(DEFAULT_PRIORS)
    pr.update(priors or {})
    L = state.n_wavelengths
    obs = np.asarray(obs_xy, dtype=np.float64)
    N = obs.shape[0]
    val = np.isfinite(obs).all(-1) if valid is None else np.asarray(valid, bool) & np.isfinite(obs).all(-1)
    sg = np.ones((N, L)) if sigma is None else np.where(np.isfinite(sigma), np.maximum(sigma, sigma_floor), 1000000.0)
    p0 = to_params(state, dtype=torch.float64)
    fx0, fy0 = (float(state.fx), float(state.fy))
    k0 = np.asarray(state.distortion_k, dtype=np.float64)
    layout: list[tuple[str, int]] = []
    x0: list[float] = []
    fit = tuple(fit)
    if 'k' in fit:
        if per_wavelength_k:
            layout.append(('k', L * k_terms))
            x0 += k0[:, :k_terms].reshape(-1).tolist()
        else:
            layout.append(('k', k_terms))
            x0 += k0.mean(0)[:k_terms].tolist()
    if 'p' in fit:
        layout.append(('p', 2))
        x0 += list(np.asarray(state.tangential_p, dtype=np.float64))
    if 'f' in fit:
        layout.append(('f', 1))
        x0 += [0.0]
    if 'tilt' in fit:
        layout.append(('tilt', 2))
        x0 += [float(state.tilt_x_deg), float(state.tilt_y_deg)]
    if 'rot' in fit:
        layout.append(('rot', 1))
        x0 += [float(state.rot_deg)]
    if 'shift' in fit:
        layout.append(('shift', 2))
        x0 += [float(state.shift_x_px), float(state.shift_y_px)]
    rfld = radial_field
    if rfld is not None and int(rfld.free.sum()) > 0:
        layout.append(('z3', int(rfld.free.sum())))
        x0 += rfld.z0[rfld.free].tolist()
    else:
        rfld = None
    Kt = torch.as_tensor(np.asarray(template_K, dtype=np.float64))
    pts = torch.as_tensor(np.asarray(ideal_xy, dtype=np.float64))
    off = None if offsets is None else torch.as_tensor(np.asarray(offsets, dtype=np.float64))
    if rfld is not None:
        hat, unit = rfld.hats(np.asarray(ideal_xy, dtype=np.float64))

    def offsets_of(theta: np.ndarray) -> Optional[torch.Tensor]:
        if rfld is None:
            return off
        z = rfld.expand(_unpack(np.asarray(theta, dtype=np.float64), layout, {})['z3'])
        shift = hat @ (rfld.px_per_wave * (z - rfld.z0))
        ro = torch.as_tensor(shift[:, None] * unit)
        if off is None:
            return ro
        return off + (ro[:, None, :] if off.dim() == 3 else ro)

    def build(theta: np.ndarray) -> dict[str, torch.Tensor]:
        v = _unpack(np.asarray(theta, dtype=np.float64), layout, {})
        p = dict(p0)
        if 'k' in v:
            k = k0.copy()
            if per_wavelength_k:
                k[:, :k_terms] = v['k'].reshape(L, k_terms)
            else:
                k[:, :k_terms] = k0[:, :k_terms] - k0[:, :k_terms].mean(0, keepdims=True) + v['k'][None, :]
            p['distortion_k'] = torch.as_tensor(k)
        if 'p' in v:
            p['tangential_p'] = torch.as_tensor(v['p'])
        if 'f' in v:
            s = math.exp(float(v['f'][0]))
            p['fx'] = torch.tensor(fx0 * s, dtype=torch.float64)
            p['fy'] = torch.tensor(fy0 * s, dtype=torch.float64)
        if 'tilt' in v:
            p['tilt_x_deg'] = torch.tensor(float(v['tilt'][0]), dtype=torch.float64)
            p['tilt_y_deg'] = torch.tensor(float(v['tilt'][1]), dtype=torch.float64)
        if 'rot' in v:
            p['rot_deg'] = torch.tensor(float(v['rot'][0]), dtype=torch.float64)
        if 'shift' in v:
            p['shift_x_px'] = torch.tensor(float(v['shift'][0]), dtype=torch.float64)
            p['shift_y_px'] = torch.tensor(float(v['shift'][1]), dtype=torch.float64)
        return p

    def predict(theta: np.ndarray) -> np.ndarray:
        with torch.no_grad():
            return chart_to_sensor_points(pts, build(theta), state, Kt, offsets=offsets_of(theta)).numpy()
    vmask = val.T
    sgT = sg.T
    r2m = np.linspace(0.0, float(monotonic_r), 23) ** 2

    def residuals(theta: np.ndarray) -> np.ndarray:
        pred = predict(theta)
        r = (pred - obs.transpose(1, 0, 2)) / sgT[..., None]
        r = r[vmask].reshape(-1)
        v = _unpack(np.asarray(theta), layout, {})
        prior = []
        if 'k' in v:
            kk = build(theta)['distortion_k'].numpy()
            slope = 1.0 + 3 * kk[:, :1] * r2m + 5 * kk[:, 1:2] * r2m ** 2 + 7 * kk[:, 2:3] * r2m ** 3
            prior += list((np.clip(min_slope - slope, 0.0, None) / 0.01).reshape(-1))
        if 'tilt' in v:
            prior += list(v['tilt'] / pr['tilt'])
        if 'rot' in v:
            prior += [v['rot'][0] / pr['rot']]
        if 'shift' in v:
            prior += list(v['shift'] / pr['shift'])
        if 'p' in v:
            prior += list(v['p'] / pr['p'])
        if 'k' in v:
            prior += list(v['k'] / pr['k'])
        if 'f' in v:
            prior += [v['f'][0] / pr['f']]
        if 'z3' in v:
            prior += list(v['z3'] / rfld.sigma[rfld.free])
        return np.concatenate([r, np.asarray(prior, dtype=np.float64)])
    n_pts = int(vmask.sum())
    if n_pts < max(6, len(x0) // 2 + 3):
        theta = np.asarray(x0)
        ok, msg = (False, f'too few valid points ({n_pts})')
        std: dict = {}
    else:
        res = least_squares(residuals, np.asarray(x0, dtype=np.float64), method='trf', loss=loss, f_scale=f_scale, x_scale='jac', max_nfev=max_nfev)
        theta, ok, msg = (res.x, bool(res.success), str(res.message))
        std = {}
        try:
            J = res.jac
            cov = np.linalg.pinv(J.T @ J)
            sd = np.sqrt(np.clip(np.diag(cov), 0.0, None))
            i = 0
            for name, n in layout:
                std[name] = sd[i:i + n].tolist()
                i += n
        except Exception:
            std = {}
    p = build(theta)
    pred = predict(theta)
    resid = pred - obs.transpose(1, 0, 2)
    d = np.where(vmask[..., None], resid, np.nan)
    rms_wl = np.sqrt(np.nanmean((d ** 2).sum(-1), axis=1))
    rms = float(np.sqrt(np.nanmean((d ** 2).sum(-1))))
    z3 = None if rfld is None else rfld.expand(_unpack(np.asarray(theta), layout, {})['z3'])
    return GeometryFit(distortion_k=p['distortion_k'].numpy().copy(), tangential_p=p['tangential_p'].numpy().copy(), fx=float(p['fx']), fy=float(p['fy']), tilt_x_deg=float(p['tilt_x_deg']), tilt_y_deg=float(p['tilt_y_deg']), rot_deg=float(p['rot_deg']), shift_x_px=float(p['shift_x_px']), shift_y_px=float(p['shift_y_px']), rms_px=rms, rms_per_wl=rms_wl, residuals=resid.transpose(1, 0, 2), n_points=n_pts, success=ok, message=msg, fitted=fit, std=std, z3=z3)

def homography_tilt(ideal_xy: np.ndarray, obs_xy: np.ndarray, state: LensState, template_K: np.ndarray) -> dict:
    import cv2
    from scipy.optimize import least_squares
    p = to_params(state, dtype=torch.float64)
    Kt = torch.as_tensor(np.asarray(template_K, dtype=np.float64))
    with torch.no_grad():
        pi = apply_homography(intrinsics(p) @ torch.linalg.inv(Kt), torch.as_tensor(np.asarray(ideal_xy, np.float64)))
        L = state.n_wavelengths
        pr = distort_points(pi, p, state, wl=L // 2).numpy()
    ob = np.asarray(obs_xy, dtype=np.float64)
    ok = np.isfinite(ob).all(1)
    if ok.sum() < 6:
        return {'ok': False}
    Hm, _ = cv2.findHomography(pr[ok].astype(np.float64), ob[ok].astype(np.float64), 0)
    if Hm is None:
        return {'ok': False}

    def res(th: np.ndarray) -> np.ndarray:
        q = dict(p)
        q['tilt_x_deg'], q['tilt_y_deg'], q['rot_deg'], q['shift_x_px'], q['shift_y_px'] = (torch.tensor(float(v), dtype=torch.float64) for v in th)
        with torch.no_grad():
            Hp = sensor_homography(q, state).numpy()
        a = cv2.perspectiveTransform(pr[ok][None], Hp)[0]
        b = cv2.perspectiveTransform(pr[ok][None], Hm)[0]
        return (a - b).reshape(-1)
    sol = least_squares(res, np.zeros(5), method='lm')
    resid = cv2.perspectiveTransform(pr[ok][None], Hm)[0] - ob[ok]
    return {'ok': True, 'H': Hm.tolist(), 'tilt_x_deg': float(sol.x[0]), 'tilt_y_deg': float(sol.x[1]), 'rot_deg': float(sol.x[2]), 'shift_x_px': float(sol.x[3]), 'shift_y_px': float(sol.x[4]), 'rms_px': float(np.sqrt((resid ** 2).sum(1).mean()))}

def opencv_to_lensstate_distortion(dist: Sequence[float], fx: float, rho_max: float) -> tuple[np.ndarray, np.ndarray]:
    d = np.zeros(14)
    dd = np.asarray(dist, dtype=np.float64).reshape(-1)
    d[:len(dd)] = dd
    s = rho_max / fx
    k = np.array([d[0] * s ** 2, d[1] * s ** 4, d[4] * s ** 6])
    p = np.array([d[2] * s, d[3] * s])
    return (k, p)

@dataclass
class ZhangResult:
    ok: bool
    rms_px: float = float('nan')
    K: Optional[np.ndarray] = None
    dist: Optional[np.ndarray] = None
    fx: float = float('nan')
    fy: float = float('nan')
    cx: float = float('nan')
    cy: float = float('nan')
    distortion_k: Optional[np.ndarray] = None
    tangential_p: Optional[np.ndarray] = None
    tilt_x_deg: float = float('nan')
    tilt_y_deg: float = float('nan')
    n_views: int = 0
    detected: list = field(default_factory=list)
    message: str = ''
    r_cover: float = float('nan')

    def summary(self) -> dict:
        return {'ok': self.ok, 'rms_px': self.rms_px, 'fx': self.fx, 'fy': self.fy, 'cx': self.cx, 'cy': self.cy, 'distortion_k': None if self.distortion_k is None else self.distortion_k.tolist(), 'tangential_p': None if self.tangential_p is None else self.tangential_p.tolist(), 'tilt_x_deg': self.tilt_x_deg, 'tilt_y_deg': self.tilt_y_deg, 'n_views': self.n_views, 'detected': self.detected, 'message': self.message, 'r_cover': self.r_cover}

def _to_u8(plane: np.ndarray) -> np.ndarray:
    import cv2
    a = np.asarray(plane, dtype=np.float64)
    a = cv2.GaussianBlur(a, (0, 0), 1.0)
    lo, hi = (np.percentile(a, 1), np.percentile(a, 99))
    return np.clip((a - lo) / max(hi - lo, 1e-09) * 255.0, 0, 255).astype(np.uint8)

def zhang_calibration(images: Sequence[np.ndarray], metas: Sequence[Mapping], *, template: Optional[LensState]=None, guess_mapping=None, tilted_model: bool=False, fix_aspect: bool=True, fix_k3: bool=True) -> ZhangResult:
    import cv2
    obj_pts, img_pts, detected = ([], [], [])
    size = None
    for img, meta in zip(images, metas):
        a = np.asarray(img, dtype=np.float64)
        plane = a[a.shape[0] // 2] if a.ndim == 3 else a
        H, W = plane.shape
        size = (W, H)
        u8 = _to_u8(plane)
        pattern = tuple((int(v) for v in meta['pattern_size']))
        corners = [t for t in meta['targets'] if t['type'] == 'corner']
        sq = float(meta['square_px'])
        ok, pts = (False, None)
        if len(corners) == pattern[0] * pattern[1]:
            try:
                ok, pts = cv2.findChessboardCornersSB(u8, pattern, flags=cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_EXHAUSTIVE | cv2.CALIB_CB_ACCURACY)
            except cv2.error:
                ok = False
        if ok:
            objp = np.zeros((pattern[0] * pattern[1], 3), np.float32)
            objp[:, :2] = (np.mgrid[0:pattern[0], 0:pattern[1]].T.reshape(-1, 2) + 1.0) * sq
            obj_pts.append(objp)
            img_pts.append(np.asarray(pts, np.float32).reshape(-1, 1, 2))
            detected.append('sb')
            continue
        if guess_mapping is None or len(corners) < 8:
            detected.append('failed')
            continue
        guess = guess_mapping(np.asarray([c['center_px'] for c in corners], dtype=np.float64))
        guess = np.asarray(guess, np.float32).reshape(-1, 1, 2)
        inside = (guess[:, 0, 0] > 6) & (guess[:, 0, 0] < W - 7) & (guess[:, 0, 1] > 6) & (guess[:, 0, 1] < H - 7)
        if inside.sum() < 8:
            detected.append('failed')
            continue
        g = guess[inside].copy()
        cv2.cornerSubPix(u8, g, (5, 5), (-1, -1), (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 40, 0.01))
        objp = np.asarray([[c['object_xy'][0] * sq, c['object_xy'][1] * sq, 0.0] for c in corners], np.float32)[inside]
        obj_pts.append(objp)
        img_pts.append(g)
        detected.append('meta+subpix')
    if len(obj_pts) < 3:
        return ZhangResult(False, detected=detected, n_views=len(obj_pts), message='fewer than 3 usable views')
    flags = 0
    K0 = None
    if template is not None:
        K0 = np.asarray(template.intrinsics_matrix(), dtype=np.float64)
        flags |= cv2.CALIB_USE_INTRINSIC_GUESS
    if fix_aspect:
        flags |= cv2.CALIB_FIX_ASPECT_RATIO
        if K0 is None:
            K0 = np.array([[size[0], 0, (size[0] - 1) / 2], [0, size[0], (size[1] - 1) / 2], [0, 0, 1.0]])
            flags |= cv2.CALIB_USE_INTRINSIC_GUESS
    n_dist = 5
    if fix_k3:
        flags |= cv2.CALIB_FIX_K3
    if tilted_model:
        flags |= cv2.CALIB_TILTED_MODEL
        n_dist = 14
    try:
        rms, K, dist, _, _ = cv2.calibrateCamera(obj_pts, img_pts, size, K0, np.zeros(n_dist), flags=flags)
    except cv2.error as e:
        return ZhangResult(False, detected=detected, n_views=len(obj_pts), message=f'calibrateCamera: {e}')
    dist = np.asarray(dist, dtype=np.float64).reshape(-1)
    rho = 0.5 * math.hypot(*size)
    k, p = opencv_to_lensstate_distortion(dist, float(K[0, 0]), rho)
    tx = ty = float('nan')
    if tilted_model and dist.size >= 14:
        tx, ty = (-math.degrees(float(dist[12])), -math.degrees(float(dist[13])))
    allp = np.concatenate([np.asarray(q, np.float64).reshape(-1, 2) for q in img_pts])
    r_cover = float(np.hypot(allp[:, 0] - K[0, 2], allp[:, 1] - K[1, 2]).max() / rho)
    return ZhangResult(True, float(rms), np.asarray(K), dist, float(K[0, 0]), float(K[1, 1]), float(K[0, 2]), float(K[1, 2]), k, p, tx, ty, len(obj_pts), detected, r_cover=r_cover)
