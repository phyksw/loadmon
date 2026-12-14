from __future__ import annotations
import math
from typing import Any, Optional
import numpy as np
import torch
from lensrestore.engine.physics.conv import nice_fft_size
from lensrestore.engine.physics.psf import psf_from_zernike
from lensrestore.engine.physics.zernike import rotate_fringe_coef
DEFAULT_HALF_PX = 24

def supersample_for(state: Any, channels: Optional[list]=None, min_q: float=2.0, minimum: int=3) -> int:
    wl = np.asarray(state.spectral['wavelengths_um'], dtype=np.float64)
    if channels is not None:
        wl = wl[[state._ch(c) for c in channels]]
    smax = 1.0
    if state.psf.pupil_scale_xy is not None:
        smax = max(1.0, float(np.max(state.psf.pupil_scale_xy)))
    q1 = float(wl.min()) * float(state.psf.fno) / float(state.pitch_um)
    s = max(int(minimum), int(math.ceil(min_q * smax / q1 - 1e-09)))
    return s if s % 2 == 1 else s + 1

def _azimuth(state: Any, p: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    c = np.array([state.geometry.cx_px, state.geometry.cy_px])
    d = np.asarray(p, dtype=np.float64).reshape(-1, 2) - c
    rho = np.hypot(d[:, 0], d[:, 1])
    ok = rho > 1e-09
    cphi = np.where(ok, d[:, 0] / np.where(ok, rho, 1.0), 0.0)
    sphi = np.where(ok, d[:, 1] / np.where(ok, rho, 1.0), 1.0)
    return (rho / state.rho_max_px, sphi, -cphi)

def node_coefficients(state: Any, c: Any, p: np.ndarray, *, dz_um: float=0.0, defocus: bool=True) -> dict:
    p = np.asarray(p, dtype=np.float64).reshape(-1, 2)
    r, ca, sa = _azimuth(state, p)
    nc = state.psf_node_coeffs(r, c)
    z = nc['zernike'].copy()
    lam = nc['wavelengths_um']
    dzt = state.z_um(p, dz_um) if defocus else np.zeros(len(p))
    if defocus:
        z[:, :, 3] += dzt[:, None] / (16.0 * nc['fno'] ** 2 * lam[None, :])
    zt = rotate_fringe_coef(torch.as_tensor(z, dtype=torch.float64), cos_sin=(torch.as_tensor(ca, dtype=torch.float64)[:, None], torch.as_tensor(sa, dtype=torch.float64)[:, None])).numpy()
    return {'zernike': zt, 'pupil_scale': nc['pupil_scale'], 'rotation': (ca, sa) if nc['pupil_scale'] is not None else None, 'vignetting': nc['vignetting'], 'wavelengths_um': lam, 'weights': nc['weights'], 'fno': nc['fno'], 'r': r, 'dz_total_um': dzt}

def channel_psfs_fine(state: Any, c: Any, p: np.ndarray, *, S: Optional[int]=None, half_px: int=DEFAULT_HALF_PX, dz_um: float=0.0, n_pupil: int=64, defocus: bool=True, chunk: int=16, fft_size: Optional[int]=None, coeffs: Optional[dict]=None) -> dict:
    p = np.asarray(p, dtype=np.float64).reshape(-1, 2)
    S = int(S or supersample_for(state, [c]))
    if S % 2 == 0:
        raise ValueError('S must be odd')
    k = 2 * int(half_px) + 1
    n = k * S
    nc = coeffs or node_coefficients(state, c, p, dz_um=dz_um, defocus=defocus)
    lam, wts, fno = (nc['wavelengths_um'], nc['weights'], float(nc['fno']))
    pitch = float(state.pitch_um)
    N = len(p)
    out = np.zeros((N, n, n))
    lost = np.zeros(N)
    for i0 in range(0, N, chunk):
        sl = slice(i0, min(N, i0 + chunk))
        acc = np.zeros((sl.stop - sl.start, n, n))
        tot = np.zeros(sl.stop - sl.start)
        for kk in range(len(lam)):
            q = S * lam[kk] * fno / pitch
            M = int(fft_size) if fft_size else nice_fft_size(max(int(math.ceil(1.25 * n)), int(math.ceil(q * n_pupil)), n + 2))
            ps = None if nc['pupil_scale'] is None else torch.as_tensor(nc['pupil_scale'][sl], dtype=torch.float64)
            rot = None
            if nc['rotation'] is not None:
                rot = (torch.as_tensor(nc['rotation'][0][sl], dtype=torch.float64), torch.as_tensor(nc['rotation'][1][sl], dtype=torch.float64))
            vig = None if nc['vignetting'] is None else torch.as_tensor(nc['vignetting'][sl], dtype=torch.float64)
            with torch.no_grad():
                _, fine, _samp = psf_from_zernike(torch.as_tensor(nc['zernike'][sl, kk], dtype=torch.float64), float(lam[kk]), fno, pitch, k, oversample=S, n_pupil=n_pupil, fft_size=M, pupil_amp=vig, pixel_integrate=True, return_fine=True, chunk=chunk, pupil_scale=ps, pupil_rotation=rot)
            f = fine.numpy()
            c0 = M // 2 - (n - 1) // 2
            crop = f[:, c0:c0 + n, c0:c0 + n]
            acc += wts[kk] * crop
            tot += wts[kk] * crop.sum((1, 2))
        lost[sl] = 1.0 - tot
        out[sl] = acc / np.maximum(acc.sum((1, 2), keepdims=True), 1e-300)
    ax = (np.arange(n) - (n - 1) / 2.0) / S
    cen = np.stack([(out.sum(1) * ax).sum(1), (out.sum(2) * ax).sum(1)], -1)
    return {'psf': out, 'centroid_px': cen, 'lost_frac': lost, 'S': S, 'half_px': int(half_px)}

def recentre_fourier(psf: np.ndarray, shift_px: np.ndarray, S: int) -> np.ndarray:
    N, n, _ = psf.shape
    f = np.fft.fftfreq(n)
    ph = np.exp(2j * np.pi * (f[None, None, :] * (shift_px[:, 0, None, None] * S) + f[None, :, None] * (shift_px[:, 1, None, None] * S)))
    out = np.fft.ifft2(np.fft.fft2(psf) * ph).real
    return out / out.sum((1, 2), keepdims=True)

def box_integrate(psf_fine: np.ndarray, S: int, b: int=1) -> np.ndarray:
    n = psf_fine.shape[-1]
    half = (n - 1) // 2
    w1 = np.ones(b * S + 1)
    w1[0] = w1[-1] = 0.5
    if b * S % 2 == 1:
        w1 = np.ones(b * S)
    kern = np.outer(w1, w1)
    kern /= kern.sum()
    kh = (kern.shape[0] - 1) // 2
    m = 2 * ((half - kh) // (b * S)) + 1
    out = np.zeros(psf_fine.shape[:-2] + (m, m))
    mh = (m - 1) // 2
    for i in range(m):
        for j in range(m):
            ci, cj = (half + (i - mh) * b * S, half + (j - mh) * b * S)
            blk = psf_fine[..., ci - kh:ci - kh + kern.shape[0], cj - kh:cj - kh + kern.shape[1]]
            out[..., i, j] = (blk * kern).sum((-2, -1))
    return out / np.maximum(out.sum((-2, -1), keepdims=True), 1e-300)

def pixel_box_transfer(fx: np.ndarray, fy: np.ndarray, b: int=1) -> np.ndarray:
    return np.sinc(b * np.asarray(fx, dtype=np.float64)) * np.sinc(b * np.asarray(fy, dtype=np.float64))

def optical_otf(psf_fine: np.ndarray, S: int, fx: np.ndarray, fy: np.ndarray, centroid_px: Optional[np.ndarray]=None) -> np.ndarray:
    N, n, _ = psf_fine.shape
    ax = (np.arange(n) - (n - 1) / 2.0) / S
    fx = np.asarray(fx, dtype=np.float64).reshape(-1)
    fy = np.asarray(fy, dtype=np.float64).reshape(-1)
    out = np.zeros((N, len(fx)), dtype=complex)
    for i in range(N):
        cx, cy = (0.0, 0.0) if centroid_px is None else centroid_px[i]
        Ex = np.exp(-2j * np.pi * np.outer(fx, ax - cx))
        Ey = np.exp(-2j * np.pi * np.outer(fy, ax - cy))
        row = psf_fine[i] @ Ex.T
        out[i] = np.einsum('yf,fy->f', row, Ey) / max(float(psf_fine[i].sum()), 1e-300)
    return out

def directional_mtf(psf_fine: np.ndarray, S: int, freqs: np.ndarray, angle_rad: np.ndarray, b: int=1, pixel: bool=True) -> np.ndarray:
    N = psf_fine.shape[0]
    out = np.zeros((N, len(freqs)))
    for i in range(N):
        fx, fy = (freqs * math.cos(float(angle_rad[i])), freqs * math.sin(float(angle_rad[i])))
        o = optical_otf(psf_fine[i:i + 1], S, fx, fy)[0]
        if pixel:
            o = o * pixel_box_transfer(fx, fy, b)
        out[i] = np.abs(o)
    return out

def centroid_reference_check(state: Any, c: Any=None, *, S: Optional[int]=None, half_px: int=16, n_pupil: int=64) -> dict:
    chans = range(state.n_channels) if c is None else [state._ch(c)]
    fr = state.psf.field_r
    cxy = np.array([state.geometry.cx_px, state.geometry.cy_px])
    p = cxy + np.stack([np.zeros_like(fr), fr * state.rho_max_px], -1)
    per = np.zeros((len(fr), state.n_channels))
    for ch in chans:
        nc = node_coefficients(state, ch, p, dz_um=0.0, defocus=False)
        res = channel_psfs_fine(state, ch, p, S=S, half_px=half_px, n_pupil=n_pupil, coeffs=nc)
        per[:, ch] = np.hypot(res['centroid_px'][:, 0], res['centroid_px'][:, 1])
    return {'max_px': float(per.max()), 'per_node': per}
