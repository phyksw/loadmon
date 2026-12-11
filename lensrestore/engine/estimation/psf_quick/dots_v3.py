from __future__ import annotations
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from scipy.optimize import least_squares
from scipy.special import j1
from lensrestore.engine.estimation.v1.inks import chart_to_u
HP_DEFAULT = 8

def chart_planes(manifest: Mapping) -> list[dict]:
    out = []
    for s in manifest.get('shots', []):
        if s.get('kind') != 'chart' or not s.get('files'):
            continue
        dz = s.get('dz_um')
        if not isinstance(dz, (int, float)) or not math.isfinite(float(dz)):
            raise ValueError(f'{manifest.get('capture_id')}: shot {s.get('shot_id')!r} has no commanded dz_um in its public record')
        out.append({'shot_id': str(s['shot_id']), 'dz_um': float(dz), 'rois': sorted(s.get('files', {}))})
    out.sort(key=lambda p: (abs(p['dz_um']) > 1e-09, p['dz_um']))
    return out

def flat_shot(manifest: Mapping) -> Optional[str]:
    for s in manifest.get('shots', []):
        if s.get('kind') == 'flat' and s.get('files'):
            return str(s['shot_id'])
    return None

def set_framing(manifest: Mapping) -> dict:
    fr = dict(manifest['framing'])
    return {'half_diag_tan': float(fr['half_diag_tan']), 'roll_deg': float(fr.get('roll_deg') or 0.0), 'offset_cu': [float(v) for v in fr.get('offset_cu') or (0.0, 0.0)]}

@dataclass
class Panel:
    roi_id: str
    box: tuple
    centre_cu: np.ndarray
    dots_cu: np.ndarray
    radius_cu: np.ndarray
    element_ids: list
    window_centre_px: np.ndarray
    window_shifted: bool

def panels_of(manifest: Mapping, layout: Mapping) -> list[Panel]:
    els = {int(e['id']): e for e in layout['elements']}
    lroi = {r['roi_id']: r for r in layout['rois']}
    out = []
    for r in manifest.get('rois', []):
        lr = lroi.get(r['roi_id'])
        if lr is None:
            continue
        ids = [int(i) for i in lr.get('element_ids', []) if els.get(int(i), {}).get('type') == 'disc' and els[int(i)].get('subtype', 'micro_dot') == 'micro_dot']
        if not ids:
            continue
        sh = r.get('window_shifted_px') or [0, 0]
        out.append(Panel(roi_id=str(r['roi_id']), box=tuple((int(v) for v in r['window_box'])), centre_cu=np.asarray(lr['center'], dtype=np.float64), dots_cu=np.array([els[i]['center'] for i in ids], dtype=np.float64), radius_cu=np.array([float(els[i]['radius']) for i in ids]), element_ids=ids, window_centre_px=np.asarray(r['window_center_px'], dtype=np.float64), window_shifted=bool(sh[0] or sh[1])))
    return out

@dataclass
class Pose:
    scale: float = 1.0
    roll_deg: float = 0.0
    offset_u: tuple = (0.0, 0.0)

    def matrix(self) -> np.ndarray:
        c, s = (math.cos(math.radians(self.roll_deg)), math.sin(math.radians(self.roll_deg)))
        return self.scale * np.array([[c, -s], [s, c]])

    def apply(self, u_nom: np.ndarray) -> np.ndarray:
        return np.asarray(u_nom, dtype=np.float64) @ self.matrix().T + np.asarray(self.offset_u, dtype=np.float64)

    def to_json(self) -> dict:
        return {'scale': float(self.scale), 'roll_deg': float(self.roll_deg), 'offset_u': [float(v) for v in self.offset_u]}

def predict(state: Any, c: int, xy_cu: np.ndarray, framing: Mapping, pose: Pose, dz_um: float=0.0) -> tuple[np.ndarray, np.ndarray]:
    xy = np.asarray(xy_cu, dtype=np.float64).reshape(-1, 2)
    u = pose.apply(chart_to_u(xy, framing))
    G = state.geometry_map(c, u, dz_um=dz_um)
    Ju = state.geometry_jacobian(c, u, dz_um=dz_um)
    T = float(framing['half_diag_tan'])
    a = math.radians(float(framing.get('roll_deg', 0.0) or 0.0))
    Rf = T * np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
    return (G, Ju @ (pose.matrix() @ Rf))

def pose_from_points(state: Any, framing: Mapping, xy_cu: np.ndarray, target_px: np.ndarray, *, c: int=1, pose0: Optional[Pose]=None, loss_px: float=1.0) -> tuple[Pose, dict]:
    p0 = pose0 or Pose()
    xy = np.asarray(xy_cu, dtype=np.float64).reshape(-1, 2)
    tg = np.asarray(target_px, dtype=np.float64).reshape(-1, 2)
    un = chart_to_u(xy, framing)

    def mk(v):
        return Pose(math.exp(v[0]), float(v[1]), (float(v[2]), float(v[3])))

    def res(v):
        return (state.geometry_map(c, mk(v).apply(un)) - tg).ravel()
    v0 = np.array([math.log(p0.scale), p0.roll_deg, p0.offset_u[0], p0.offset_u[1]])
    sol = least_squares(res, v0, x_scale=np.array([0.001, 0.05, 0.001, 0.001]), loss='soft_l1', f_scale=float(loss_px))
    r = res(sol.x).reshape(-1, 2)
    return (mk(sol.x), {'n': int(len(xy)), 'rms_px': float(np.sqrt(np.mean(r ** 2))), 'median_abs_px': float(np.median(np.abs(r))), 'max_px': float(np.abs(r).max())})

def _plane_fit(v: np.ndarray, mask: np.ndarray) -> np.ndarray:
    H, W = v.shape
    yy, xx = np.mgrid[0:H, 0:W]
    A = np.stack([np.ones(int(mask.sum())), xx[mask] - W / 2.0, yy[mask] - H / 2.0], 1)
    co = np.linalg.lstsq(A, v[mask], rcond=None)[0]
    return co[0] + co[1] * (xx - W / 2.0) + co[2] * (yy - H / 2.0)

def background(img: np.ndarray, flat: Optional[np.ndarray], pos: np.ndarray, clear_px: float) -> np.ndarray:
    H, W = img.shape
    yy, xx = np.mgrid[0:H, 0:W]
    mk = np.ones((H, W), dtype=bool)
    for x, y in pos:
        mk &= (xx - x) ** 2 + (yy - y) ** 2 > clear_px ** 2
    if mk.sum() < 200:
        mk = np.ones((H, W), dtype=bool)
    if flat is None:
        return _plane_fit(img, mk)
    F = np.maximum(flat, 1e-12)
    return F * _plane_fit(img / F, mk)

def centroids(D: np.ndarray, pos: np.ndarray, h: int=HP_DEFAULT, iters: int=4) -> tuple[np.ndarray, np.ndarray]:
    out = np.array(pos, dtype=np.float64).reshape(-1, 2).copy()
    ok = np.zeros(len(out), dtype=bool)
    gy, gx = np.mgrid[-h:h + 1, -h:h + 1]
    disc = gx ** 2 + gy ** 2 <= h * h
    for n in range(len(out)):
        x, y = out[n]
        good = False
        for _ in range(int(iters)):
            ix, iy = (int(round(x)), int(round(y)))
            if ix - h < 0 or iy - h < 0 or ix + h + 1 > D.shape[1] or (iy + h + 1 > D.shape[0]):
                good = False
                break
            w = D[iy - h:iy + h + 1, ix - h:ix + h + 1] * disc
            s = w.sum()
            if s <= 0:
                good = False
                break
            x, y = (ix + (w * gx).sum() / s, iy + (w * gy).sum() / s)
            good = True
        out[n] = (x, y)
        ok[n] = good
    return (out, ok)

def measure_plane(img: np.ndarray, flat: Optional[np.ndarray], pred_local: Sequence[np.ndarray], contrast: float, *, hp: int=HP_DEFAULT, max_dev_px: float=2.5) -> list[dict]:
    C, H, W = img.shape
    m = 2 * hp + 1
    out = []
    for c in range(C):
        pr = np.asarray(pred_local[c], dtype=np.float64).reshape(-1, 2)
        im = img[c].astype(np.float64)
        fl = None if flat is None else flat[c].astype(np.float64)
        shift = np.zeros(2)
        pos = pr.copy()
        D = None
        for _ in range(2):
            B = background(im, fl, pos, hp + 2.0)
            D = B - im
            pos, ok = centroids(D, pr + shift, hp)
            if ok.any():
                shift = np.median((pos - pr)[ok], axis=0)
        dev = np.hypot(*(pos - pr - shift).T)
        keep = ok & (dev <= max_dev_px)
        P, K = ([], [])
        for n in range(len(pr)):
            ix, iy = (int(round(pos[n, 0])), int(round(pos[n, 1])))
            if not keep[n] or ix - hp < 0 or iy - hp < 0 or (ix + hp + 1 > W) or (iy + hp + 1 > H):
                keep[n] = False
                P.append(np.zeros((m, m)))
                K.append((0, 0))
                continue
            P.append(D[iy - hp:iy + hp + 1, ix - hp:ix + hp + 1])
            K.append((ix, iy))
        P = np.array(P).reshape(-1, m, m)
        K = np.array(K, dtype=np.int64).reshape(-1, 2)
        tot = P.sum((1, 2))
        if keep.any():
            keep &= tot > 0.4 * np.median(tot[keep])
        amp = np.array([contrast * B[K[n, 1], K[n, 0]] if keep[n] else 0.0 for n in range(len(pr))])
        idx = np.where(keep)[0]
        out.append({'idx': idx, 'xy': pos[idx], 'k': K[idx], 'patches': P[idx], 'amp': amp[idx], 'shift0': shift, 'scatter_px': float(np.sqrt(np.mean(dev[idx] ** 2))) if len(idx) else float('nan'), 'n_pred': int(len(pr))})
    return out

def ellipse_ft(J: np.ndarray, R_cu: float, fx: np.ndarray, fy: np.ndarray) -> np.ndarray:
    gx = J[0, 0] * fx + J[1, 0] * fy
    gy = J[0, 1] * fx + J[1, 1] * fy
    x = 2.0 * math.pi * float(R_cu) * np.hypot(gx, gy)
    area = math.pi * float(R_cu) ** 2 * abs(float(J[0, 0] * J[1, 1] - J[0, 1] * J[1, 0]))
    small = x < 1e-06
    xs = np.where(small, 1.0, x)
    return area * np.where(small, 1.0 - x * x / 8.0, 2.0 * j1(xs) / xs)

class PatchSynth:

    def __init__(self, S: int, half_px: int, hp: int=HP_DEFAULT):
        if S % 2 == 0:
            raise ValueError('S must be odd')
        if hp > half_px:
            raise ValueError('patch half size must not exceed the PSF half size')
        self.S, self.half, self.hp = (int(S), int(half_px), int(hp))
        self.Kp = 2 * self.half + 1
        self.n = self.S * self.Kp
        f = np.fft.fftfreq(self.n) * self.S
        self.fx = f[None, :].repeat(self.n, 0)
        self.fy = f[:, None].repeat(self.n, 1)
        self.box = np.sinc(self.fx) * np.sinc(self.fy)

    def psf_spectrum(self, psf: np.ndarray, centroid_px: np.ndarray) -> np.ndarray:
        Hf = np.fft.fft2(np.fft.ifftshift(psf, axes=(-2, -1)))
        c = np.asarray(centroid_px, dtype=np.float64).reshape(-1, 2)
        ph = np.exp(2j * math.pi * (self.fx[None] * c[:, 0, None, None] + self.fy[None] * c[:, 1, None, None]))
        return Hf * ph

    def dot_kernel(self, J: np.ndarray, R_cu: float, delta: np.ndarray) -> np.ndarray:
        ph = np.exp(-2j * math.pi * (self.fx * float(delta[0]) + self.fy * float(delta[1])))
        return ellipse_ft(J, R_cu, self.fx, self.fy) * self.box * ph

    def _fold(self, X: np.ndarray) -> np.ndarray:
        V = X.shape[0]
        S, Kp = (self.S, self.Kp)
        g = np.fft.ifft2(X.reshape(V, S, Kp, S, Kp).sum(axis=(1, 3))).real
        g = np.fft.fftshift(g, axes=(-2, -1))
        a = self.half - self.hp
        return g[:, a:a + 2 * self.hp + 1, a:a + 2 * self.hp + 1]

    def patches(self, Hc: np.ndarray, kern: np.ndarray, grad: bool=False):
        X = Hc * kern[None]
        P = self._fold(X)
        if not grad:
            return P
        gx = self._fold(X * (-2j * math.pi * self.fx)[None])
        gy = self._fold(X * (-2j * math.pi * self.fy)[None])
        return (P, np.stack([gx, gy], 0))
