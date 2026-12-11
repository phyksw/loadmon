from __future__ import annotations
import math
import warnings
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional, Union
import numpy as np
import torch
import torch.nn.functional as F
from torch import Tensor
from lensrestore.engine.core.lens_state import LensState
from lensrestore.engine.physics.conv import nice_fft_size, node_positions
from lensrestore.engine.physics.geometry import scene_to_ideal, sensor_defocus_um
from lensrestore.engine.physics.params import ParamsLike, resolve
from lensrestore.engine.physics.zernike import N_TERMS, fringe_monomial_matrix, fringe_zernike_eval, linear_map_monomial_coef, monomial_basis, rotate_fringe_coef

def choose_oversampling(wavelength_um: float, fno: float, pixel_pitch_um: float, min_q: float=2.0) -> int:
    q1 = wavelength_um * fno / pixel_pitch_um
    s = max(1, math.ceil(min_q / q1 - 1e-09))
    return s if s % 2 == 1 else s + 1

@dataclass(frozen=True)
class PupilSampling:
    fft_size: int
    oversample: int
    q: float
    delta: float
    dx_fine_um: float
    n_across: float

def pupil_sampling(wavelength_um: float, fno: float, pixel_pitch_um: float, psf_size: int, *, oversample: Optional[int]=None, n_pupil: int=64, fft_size: Optional[int]=None, min_q: float=2.0) -> PupilSampling:
    s = int(oversample) if oversample is not None else choose_oversampling(wavelength_um, fno, pixel_pitch_um, min_q)
    if s < 1 or s % 2 == 0:
        raise ValueError('oversample must be a positive odd integer (keeps the PSF centred)')
    dx = pixel_pitch_um / s
    q = wavelength_um * fno / dx
    if q < 2.0 - 1e-09:
        warnings.warn(f'fine PSF undersampled (Q={q:.2f} < 2): OTF aliasing in the fine grid')
    if fft_size is None:
        M = nice_fft_size(max(math.ceil(q * n_pupil), 2 * psf_size * s, psf_size * s + 2))
    else:
        M = int(fft_size)
        if M < psf_size * s:
            raise ValueError('fft_size must be >= psf_size * oversample')
    return PupilSampling(M, s, q, 2.0 * q / M, dx, M / q)
_PUPIL_CACHE: 'OrderedDict[tuple, tuple]' = OrderedDict()

def _pupil_samples(M: int, delta: float, n_terms: int, convention: str, device, dtype):
    key = (M, round(delta, 12), n_terms, convention, str(device), dtype)
    hit = _PUPIL_CACHE.get(key)
    if hit is not None:
        _PUPIL_CACHE.move_to_end(key)
        return hit
    j = (torch.arange(M, dtype=torch.float64) - M // 2) * delta
    v, u = torch.meshgrid(j, j, indexing='ij')
    rho = torch.sqrt(u * u + v * v)
    edge = torch.clamp(0.5 + (1.0 - rho) / delta, 0.0, 1.0)
    inside = edge.reshape(-1) > 0
    idx = torch.nonzero(inside).reshape(-1)
    rho_i = rho.reshape(-1)[idx]
    th_i = torch.atan2(v.reshape(-1)[idx], u.reshape(-1)[idx])
    basis = fringe_zernike_eval(rho_i, th_i, n_terms, convention)
    out = (idx.to(device), basis.to(device=device, dtype=dtype), edge.reshape(-1)[idx].to(device=device, dtype=dtype), (rho_i ** 2).to(device=device, dtype=dtype), v.reshape(-1)[idx].to(device=device, dtype=dtype))
    _PUPIL_CACHE[key] = out
    if len(_PUPIL_CACHE) > 48:
        _PUPIL_CACHE.popitem(last=False)
    return out

def _per_batch(x, B: int, dtype, device) -> Tensor:
    t = torch.as_tensor(x, dtype=dtype, device=device).reshape(-1)
    if t.numel() == 1:
        return t.expand(B)
    if t.numel() != B:
        raise ValueError(f'per-PSF parameter has {t.numel()} values, expected 1 or {B}')
    return t
_ANA_CACHE: 'OrderedDict[tuple, tuple]' = OrderedDict()

def _anamorphic_support(M: int, delta: float, nr: int, degree: int, device):
    key = (M, round(delta, 12), nr, degree, str(device))
    hit = _ANA_CACHE.get(key)
    if hit is not None:
        _ANA_CACHE.move_to_end(key)
        return hit
    j = (torch.arange(M, dtype=torch.float64) - M // 2) * delta
    v, u = torch.meshgrid(j, j, indexing='ij')
    inside = (u * u + v * v).reshape(-1) <= (nr * delta) ** 2 + 1e-12
    idx = torch.nonzero(inside).reshape(-1)
    ui, vi = (u.reshape(-1)[idx], v.reshape(-1)[idx])
    out = (idx.to(device), ui.to(device), vi.to(device), monomial_basis(ui, vi, degree).to(device))
    _ANA_CACHE[key] = out
    if len(_ANA_CACHE) > 8:
        _ANA_CACHE.popitem(last=False)
    return out

def _fft_to_psf(fb: Tensor, idx: Tensor, M: int, s: int, k: int, c0: int, pixel_integrate: bool, return_fine: bool) -> tuple[Tensor, Optional[Tensor]]:
    nb = fb.shape[0]
    grid = torch.zeros(nb, M * M, dtype=fb.dtype, device=fb.device).index_copy(1, idx, fb)
    E = torch.fft.fft2(grid.view(nb, M, M))
    I = torch.fft.fftshift(E.real ** 2 + E.imag ** 2, dim=(-2, -1))
    fine = I / I.sum((-2, -1), keepdim=True) if return_fine else None
    crop = I[:, c0:c0 + k * s, c0:c0 + k * s]
    if pixel_integrate:
        pix = crop.reshape(nb, k, s, k, s).sum((2, 4))
    else:
        pix = crop[:, s // 2::s, s // 2::s]
    return (pix / pix.sum((-2, -1), keepdim=True).clamp_min(1e-30), fine)

def pupil_map_matrix(pupil_scale: Tensor, cos_a: Optional[Tensor]=None, sin_a: Optional[Tensor]=None) -> Tensor:
    ia, ib = (1.0 / pupil_scale[:, 0], 1.0 / pupil_scale[:, 1])
    if cos_a is None:
        z = torch.zeros_like(ia)
        return torch.stack([torch.stack([ia, z], -1), torch.stack([z, ib], -1)], -2)
    c2, s2, cs = (cos_a * cos_a, sin_a * sin_a, cos_a * sin_a)
    a00, a11, a01 = (ia * c2 + ib * s2, ia * s2 + ib * c2, (ia - ib) * cs)
    return torch.stack([torch.stack([a00, a01], -1), torch.stack([a01, a11], -1)], -2)

def psf_from_zernike(coef: Tensor, wavelength_um: float, fno: float, pixel_pitch_um: float, psf_size: int=21, *, oversample: Optional[int]=None, n_pupil: int=64, fft_size: Optional[int]=None, pupil_amp: Optional[Union[float, Tensor]]=None, tangential_clip: Optional[Union[float, Tensor]]=None, pixel_integrate: bool=True, convention: str='zemax', return_fine: bool=False, chunk: int=64, pupil_scale: Optional[Union[Tensor, np.ndarray, tuple]]=None, pupil_rotation: Optional[tuple]=None):
    if psf_size % 2 == 0:
        raise ValueError('psf_size must be odd')
    coef = torch.as_tensor(coef)
    if not coef.is_floating_point():
        coef = coef.float()
    if pupil_scale is not None:
        return _psf_from_zernike_anamorphic(coef, wavelength_um, fno, pixel_pitch_um, psf_size, oversample=oversample, n_pupil=n_pupil, fft_size=fft_size, pupil_amp=pupil_amp, tangential_clip=tangential_clip, pixel_integrate=pixel_integrate, convention=convention, return_fine=return_fine, chunk=chunk, pupil_scale=pupil_scale, pupil_rotation=pupil_rotation)
    dev, dt = (coef.device, coef.dtype)
    n_terms = coef.shape[-1]
    bshape = coef.shape[:-1]
    c2 = coef.reshape(-1, n_terms)
    B = c2.shape[0]
    samp = pupil_sampling(wavelength_um, fno, pixel_pitch_um, psf_size, oversample=oversample, n_pupil=n_pupil, fft_size=fft_size)
    M, s, k = (samp.fft_size, samp.oversample, psf_size)
    idx, basis, edge, rho2, vv = _pupil_samples(M, samp.delta, n_terms, convention, dev, dt)
    amp = edge[None, :].expand(B, -1)
    if pupil_amp is not None:
        v = _per_batch(pupil_amp, B, dt, dev).clamp(1e-06, 1.0)
        amp = amp * torch.exp(torch.log(v)[:, None] * rho2[None, :])
    if tangential_clip is not None:
        c = _per_batch(tangential_clip, B, dt, dev)
        amp = amp * torch.clamp(0.5 + (c[:, None] - vv.abs()[None, :]) / samp.delta, 0.0, 1.0)
    phase = -2.0 * math.pi * (c2 @ basis)
    field = torch.polar(amp, phase)
    c0 = M // 2 - (k * s - 1) // 2
    psf_out, fine_out = ([], [])
    for b0 in range(0, B, chunk):
        pix, fine = _fft_to_psf(field[b0:b0 + chunk], idx, M, s, k, c0, pixel_integrate, return_fine)
        psf_out.append(pix)
        if return_fine:
            fine_out.append(fine)
    psf = torch.cat(psf_out, 0).reshape(*bshape, k, k)
    if return_fine:
        return (psf, torch.cat(fine_out, 0).reshape(*bshape, M, M), samp)
    return psf

def _psf_from_zernike_anamorphic(coef: Tensor, wavelength_um: float, fno: float, pixel_pitch_um: float, psf_size: int, *, oversample, n_pupil, fft_size, pupil_amp, tangential_clip, pixel_integrate, convention, return_fine, chunk, pupil_scale, pupil_rotation):
    dev, dt = (coef.device, coef.dtype)
    f64 = torch.float64
    n_terms = coef.shape[-1]
    bshape = coef.shape[:-1]
    c2 = coef.reshape(-1, n_terms)
    B = c2.shape[0]
    sc = pupil_scale if torch.is_tensor(pupil_scale) else torch.as_tensor(np.asarray(pupil_scale, dtype=np.float64))
    sc = sc.to(device=dev, dtype=f64)
    if sc.shape[-1] != 2:
        raise ValueError(f'pupil_scale must end with a dimension of 2 (s_x, s_y), got {tuple(sc.shape)}')
    sc = sc.reshape(-1, 2)
    if sc.shape[0] == 1:
        sc = sc.expand(B, 2)
    elif sc.shape[0] != B:
        raise ValueError(f'pupil_scale has {sc.shape[0]} entries, expected 1 or {B}')
    smin, smax = (float(sc.detach().min()), float(sc.detach().max()))
    if not smin > 0.05:
        raise ValueError(f'pupil_scale must be > 0.05 (got min {smin:.4g})')
    if pupil_rotation is None:
        A = pupil_map_matrix(sc)
        ca = sa = None
    else:
        ca, sa = (_per_batch(t, B, f64, dev) for t in pupil_rotation)
        A = pupil_map_matrix(sc, ca, sa)
    min_q = 2.0 * max(1.0, smax)
    samp = pupil_sampling(wavelength_um, fno, pixel_pitch_um, psf_size, oversample=oversample, n_pupil=n_pupil, fft_size=fft_size, min_q=min_q)
    if smax > 1.0 and samp.q < min_q - 1e-09:
        warnings.warn(f'fine PSF undersampled for pupil_scale up to {smax:.3f} (Q={samp.q:.2f} < {min_q:.2f})')
    M, s, k, delta = (samp.fft_size, samp.oversample, psf_size, samp.delta)
    nr = 4 * int(math.ceil((math.ceil(smax / delta) + 2) / 4.0))
    if nr > M // 2 - 1:
        raise ValueError('pupil_scale too large for the FFT grid (increase oversample / fft_size)')
    C, D = fringe_monomial_matrix(n_terms, convention)
    Ct = torch.as_tensor(C, dtype=f64, device=dev)
    idx, u, v, mono = _anamorphic_support(M, delta, nr, D, dev)
    vamp = None if pupil_amp is None else _per_batch(pupil_amp, B, f64, dev).clamp(1e-06, 1.0)
    clip = None if tangential_clip is None else _per_batch(tangential_clip, B, f64, dev)
    c0 = M // 2 - (k * s - 1) // 2
    psf_out, fine_out = ([], [])
    for b0 in range(0, B, chunk):
        sl = slice(b0, b0 + chunk)
        Ab = A[sl]
        a00, a01, a10, a11 = (Ab[:, 0, 0, None], Ab[:, 0, 1, None], Ab[:, 1, 0, None], Ab[:, 1, 1, None])
        coef_w = linear_map_monomial_coef(c2[sl].to(f64) @ Ct, Ab, D)
        phase = -2.0 * math.pi * (coef_w @ mono)
        nx, ny = (a00 * u + a01 * v, a10 * u + a11 * v)
        rn2 = nx * nx + ny * ny
        gx, gy = (a00 * nx + a01 * ny, a10 * nx + a11 * ny)
        far = rn2 > 0.25
        rn = torch.sqrt(torch.where(far, rn2, torch.ones_like(rn2)))
        g = torch.sqrt(torch.where(far, gx * gx + gy * gy, torch.ones_like(rn2)))
        amp = torch.where(far, torch.clamp(0.5 + (1.0 - rn) * rn / (delta * g), 0.0, 1.0), torch.ones_like(rn2))
        if vamp is not None:
            amp = amp * torch.exp(torch.log(vamp[sl])[:, None] * rn2)
        if clip is not None:
            yt = ny if ca is None else -sa[sl, None] * nx + ca[sl, None] * ny
            amp = amp * torch.clamp(0.5 + (clip[sl, None] - yt.abs()) * sc[sl, 1:2] / delta, 0.0, 1.0)
        field = torch.polar(amp.to(dt), phase.to(dt))
        pix, fine = _fft_to_psf(field, idx, M, s, k, c0, pixel_integrate, return_fine)
        psf_out.append(pix)
        if return_fine:
            fine_out.append(fine)
    psf = torch.cat(psf_out, 0).reshape(*bshape, k, k)
    if return_fine:
        return (psf, torch.cat(fine_out, 0).reshape(*bshape, M, M), samp)
    return psf

def mtf_from_psf(psf: Tensor, pad_to: Optional[int]=None, centered: bool=True) -> Tensor:
    n = pad_to or psf.shape[-1]
    otf = torch.fft.fft2(psf, s=(n, n))
    mtf = otf.abs() / otf[..., :1, :1].abs().clamp_min(1e-30)
    return torch.fft.fftshift(mtf, dim=(-2, -1)) if centered else mtf

def mtf_freqs(n: int, centered: bool=True) -> np.ndarray:
    f = np.fft.fftfreq(n)
    return np.fft.fftshift(f) if centered else f

def mtf_tangential_sagittal(psf: Tensor, pad_to: Optional[int]=None) -> tuple[np.ndarray, Tensor, Tensor]:
    n = pad_to or psf.shape[-1]
    lsf_t = psf.sum(-1)
    lsf_s = psf.sum(-2)
    mt = torch.fft.rfft(lsf_t, n=n).abs()
    ms = torch.fft.rfft(lsf_s, n=n).abs()
    return (np.fft.rfftfreq(n), mt / mt[..., :1].clamp_min(1e-30), ms / ms[..., :1].clamp_min(1e-30))

def diffraction_mtf(nu: Union[np.ndarray, Tensor, float]):
    if torch.is_tensor(nu):
        v = nu.abs().clamp(0.0, 1.0)
        return 2.0 / math.pi * (torch.acos(v) - v * torch.sqrt(1.0 - v * v))
    v = np.clip(np.abs(np.asarray(nu, dtype=np.float64)), 0.0, 1.0)
    return 2.0 / np.pi * (np.arccos(v) - v * np.sqrt(1.0 - v * v))

def pixel_mtf(f_cyc_per_px: Union[np.ndarray, float]) -> np.ndarray:
    return np.abs(np.sinc(np.asarray(f_cyc_per_px, dtype=np.float64)))

def mtf50(freqs: np.ndarray, mtf: Union[np.ndarray, Tensor]) -> float:
    m = mtf.detach().cpu().numpy() if torch.is_tensor(mtf) else np.asarray(mtf)
    below = np.flatnonzero(m < 0.5)
    if len(below) == 0:
        return float(freqs[-1])
    i = below[0]
    if i == 0:
        return 0.0
    f0, f1, m0, m1 = (freqs[i - 1], freqs[i], m[i - 1], m[i])
    return float(f0 + (m0 - 0.5) * (f1 - f0) / max(m0 - m1, 1e-12))

def _safe_norm(dx: Tensor, dy: Tensor, eps: float=1e-09) -> tuple[Tensor, Tensor, Tensor]:
    r2 = dx * dx + dy * dy
    ok = r2 > eps * eps
    safe = torch.where(ok, r2, torch.ones_like(r2))
    r = torch.where(ok, torch.sqrt(safe), torch.zeros_like(r2))
    rs = torch.where(ok, torch.sqrt(safe), torch.ones_like(r2))
    return (r, torch.where(ok, dx / rs, torch.ones_like(dx)), torch.where(ok, dy / rs, torch.zeros_like(dy)))

def node_field_coords(params: ParamsLike, state: Optional[LensState]=None, *, image_hw: Optional[tuple[int, int]]=None, grid_hw: tuple[int, int]=(6, 8), scene_K: Optional[Tensor]=None) -> dict[str, Tensor]:
    p, st = resolve(params, state)
    dev, dt = (p['fx'].device, p['fx'].dtype)
    H, W = image_hw or (st.sensor.height_px, st.sensor.width_px)
    ys, xs = node_positions(H, W, grid_hw)
    yy, xx = torch.meshgrid(torch.as_tensor(ys, dtype=dt, device=dev), torch.as_tensor(xs, dtype=dt, device=dev), indexing='ij')
    q = torch.stack([xx, yy], -1)
    pi = scene_to_ideal(q, p, st, scene_hw=(H, W), scene_K=scene_K)
    dx, dy = (pi[..., 0] - p['cx'], pi[..., 1] - p['cy'])
    r, cphi, sphi = _safe_norm(dx, dy)
    return {'x': xx, 'y': yy, 'dx': dx, 'dy': dy, 'r': r / float(st.sensor.rho_max_px), 'cos_phi': cphi, 'sin_phi': sphi}

def interp_field(values: Tensor, field_r: Tensor, r: Tensor) -> Tensor:
    F_ = values.shape[0]
    if F_ == 1:
        return values[0].expand((r.shape[0],) + values.shape[1:])
    fr = field_r.to(r.dtype)
    rc = torch.minimum(torch.maximum(r, fr[0]), fr[-1])
    i = (torch.searchsorted(fr.detach().contiguous(), rc.detach().contiguous(), right=True) - 1).clamp(0, F_ - 2)
    t = (rc - fr[i]) / (fr[i + 1] - fr[i])
    t = t.reshape((-1,) + (1,) * (values.dim() - 1))
    return values[i] * (1.0 - t) + values[i + 1] * t

def pupil_scale_at(params: ParamsLike, r: Tensor, *, state: Optional[LensState]=None) -> Optional[Tensor]:
    p, st = resolve(params, state)
    ps = p.get('pupil_scale_xy')
    if ps is None:
        return None
    fr = torch.as_tensor(np.asarray(st.field_r, dtype=np.float64), dtype=ps.dtype, device=ps.device)
    return interp_field(ps, fr, r.reshape(-1).to(ps.dtype))

def tilt_defocus_terms(dz_um: Tensor, wavelengths_um, fno: float, pupil_scale: Optional[Tensor]=None) -> tuple[Tensor, Optional[Tensor]]:
    wl = torch.as_tensor(list(wavelengths_um), dtype=dz_um.dtype, device=dz_um.device)
    if pupil_scale is None:
        return (dz_um[:, None] / (16.0 * fno ** 2 * wl[None, :]), None)
    sx, sy = (pupil_scale[..., 0].to(dz_um.dtype), pupil_scale[..., 1].to(dz_um.dtype))
    c4 = dz_um[:, None] * (sx + sy) / (32.0 * fno ** 2 * wl[None, :])
    c5 = dz_um[:, None] * (sx - sy) / (16.0 * fno ** 2 * wl[None, :])
    return (c4, c5)

def node_psfs(params: ParamsLike, state: Optional[LensState], r: Tensor, cos_phi: Tensor, sin_phi: Tensor, psf_size: int=21, *, dz_um: Optional[Tensor]=None, oversample: Optional[int]=None, n_pupil: int=64, pixel_integrate: bool=True, chunk: int=64) -> Tensor:
    p, st = resolve(params, state)
    zer = p['zernike']
    dev, dt = (zer.device, zer.dtype)
    fr = torch.as_tensor(np.asarray(st.field_r, dtype=np.float64), dtype=dt, device=dev)
    r = r.reshape(-1).to(dt)
    cos_a, sin_a = (sin_phi.reshape(-1).to(dt), -cos_phi.reshape(-1).to(dt))
    z = interp_field(zer, fr, r)
    ps = p.get('pupil_scale_xy')
    s_n = None if ps is None else interp_field(ps, fr, r)
    if s_n is None:
        z = rotate_fringe_coef(z, cos_sin=(cos_a[:, None], sin_a[:, None]))
        if dz_um is not None:
            c4, _ = tilt_defocus_terms(dz_um.reshape(-1).to(dt), st.wavelengths_um, st.fno)
            onehot = torch.zeros(z.shape[-1], dtype=dt, device=dev)
            onehot[3] = 1.0
            z = z + c4[..., None] * onehot
    else:
        if dz_um is not None:
            c4, c5 = tilt_defocus_terms(dz_um.reshape(-1).to(dt), st.wavelengths_um, st.fno, s_n)
            e4 = torch.zeros(z.shape[-1], dtype=dt, device=dev)
            e5 = torch.zeros(z.shape[-1], dtype=dt, device=dev)
            e4[3], e5[4] = (1.0, 1.0)
            z = z + c4[..., None] * e4 + c5[..., None] * e5
        z = rotate_fringe_coef(z, cos_sin=(cos_a[:, None], sin_a[:, None]))
    vig = None
    if st.pupil_vignetting is not None:
        vig = interp_field(torch.as_tensor(np.asarray(st.pupil_vignetting, dtype=np.float64), dtype=dt, device=dev), fr, r)
    pitch = float(st.sensor.pixel_pitch_um)
    out = [psf_from_zernike(z[:, l], wl_um, st.fno, pitch, psf_size, oversample=oversample, n_pupil=n_pupil, pupil_amp=vig, pixel_integrate=pixel_integrate, chunk=chunk, pupil_scale=None if s_n is None else s_n[:, l], pupil_rotation=None if s_n is None else (cos_a, sin_a)) for l, wl_um in enumerate(st.wavelengths_um)]
    return torch.stack(out, 1)

def field_psfs(params: ParamsLike, psf_size: int=21, *, state: Optional[LensState]=None, oversample: Optional[int]=None, n_pupil: int=64, pixel_integrate: bool=True) -> Tensor:
    p, st = resolve(params, state)
    vig = None if st.pupil_vignetting is None else torch.as_tensor(np.asarray(st.pupil_vignetting, dtype=np.float64), dtype=p['zernike'].dtype, device=p['zernike'].device)
    ps = p.get('pupil_scale_xy')
    out = []
    for l, wl in enumerate(st.wavelengths_um):
        out.append(psf_from_zernike(p['zernike'][:, l], wl, st.fno, st.sensor.pixel_pitch_um, psf_size, oversample=oversample, n_pupil=n_pupil, pupil_amp=vig, pixel_integrate=pixel_integrate, pupil_scale=None if ps is None else ps[:, l]))
    return torch.stack(out, 1)

def rotate_psf(psf: Tensor, cos_a: Tensor, sin_a: Tensor) -> Tensor:
    N = psf.shape[0]
    z = torch.zeros_like(cos_a)
    theta = torch.stack([torch.stack([cos_a, sin_a, z], -1), torch.stack([-sin_a, cos_a, z], -1)], -2)
    grid = F.affine_grid(theta.to(psf.dtype), list(psf.shape), align_corners=True)
    out = F.grid_sample(psf, grid, mode='bilinear', padding_mode='zeros', align_corners=True).clamp_min(0.0)
    return out / out.sum((-2, -1), keepdim=True).clamp_min(1e-30)

def psf_bank_from_field_psfs(fpsfs: Tensor, field_r: Union[Tensor, np.ndarray], r: Tensor, cos_phi: Tensor, sin_phi: Tensor) -> Tensor:
    S = r.shape
    fr = torch.as_tensor(field_r, dtype=fpsfs.dtype, device=fpsfs.device)
    rf = r.reshape(-1).to(fpsfs.dtype)
    ps = interp_field(fpsfs, fr, rf)
    cos_a, sin_a = (sin_phi.reshape(-1).to(fpsfs.dtype), -cos_phi.reshape(-1).to(fpsfs.dtype))
    out = rotate_psf(ps, cos_a, sin_a)
    return out.reshape(*S, *fpsfs.shape[1:])

def psf_bank(params_or_state: ParamsLike, grid_hw: tuple[int, int]=(6, 8), psf_size: int=21, *, state: Optional[LensState]=None, image_hw: Optional[tuple[int, int]]=None, scene_K: Optional[Tensor]=None, method: str='zernike', tilt_defocus: bool=True, oversample: Optional[int]=None, n_pupil: int=64, pixel_integrate: bool=True, chunk: int=64) -> Tensor:
    if isinstance(grid_hw, LensState):
        raise TypeError('signature is psf_bank(params_or_state, grid_hw, psf_size, *, state=...)')
    p, st = resolve(params_or_state, state)
    gh, gw = (int(grid_hw[0]), int(grid_hw[1]))
    nc = node_field_coords(p, st, image_hw=image_hw, grid_hw=(gh, gw), scene_K=scene_K)
    zer = p['zernike']
    dev, dt = (zer.device, zer.dtype)
    fr = torch.as_tensor(np.asarray(st.field_r, dtype=np.float64), dtype=dt, device=dev)
    if method == 'image':
        fp = field_psfs(p, psf_size, state=st, oversample=oversample, n_pupil=n_pupil, pixel_integrate=pixel_integrate)
        return psf_bank_from_field_psfs(fp, fr, nc['r'], nc['cos_phi'], nc['sin_phi'])
    if method != 'zernike':
        raise ValueError(f'unknown method {method!r}')
    dz = sensor_defocus_um(p, st, nc['dx'].reshape(-1), nc['dy'].reshape(-1)) if tilt_defocus else None
    out = node_psfs(p, st, nc['r'], nc['cos_phi'], nc['sin_phi'], psf_size, dz_um=dz, oversample=oversample, n_pupil=n_pupil, pixel_integrate=pixel_integrate, chunk=chunk)
    return out.reshape(gh, gw, st.n_wavelengths, psf_size, psf_size)
