from __future__ import annotations
import math
from typing import Optional, Sequence
import numpy as np
import torch
MFT_CHUNK_BYTES = 600000000.0

def mft_psf(phase: torch.Tensor, amp: torch.Tensor, fa: torch.Tensor, fb: torch.Tensor, grid_a: torch.Tensor, grid_b: torch.Tensor, chunk: int=8, return_sum: bool=False):
    B, J = phase.shape
    Ka, Kb = (grid_a.numel(), grid_b.numel())
    per = 8.0 * J * (Ka + Kb) + 8.0 * Ka * Kb * 2
    chunk = max(1, min(int(chunk), int(MFT_CHUNK_BYTES // max(per, 1.0))))
    out = torch.empty((B, Kb, Ka), dtype=torch.float32, device=phase.device)
    sums = torch.empty(B, dtype=torch.float64, device=phase.device) if return_sum else None
    ga = grid_a.to(torch.float32)
    gb = grid_b.to(torch.float32)
    for b0 in range(0, B, chunk):
        b1 = min(B, b0 + chunk)
        c = (amp[b0:b1] * torch.exp(1j * phase[b0:b1].to(torch.float64))).to(torch.complex64)
        Ea = torch.exp(1j * (fa[b0:b1].to(torch.float32)[:, :, None] * ga[None, None, :]))
        Eb = torch.exp(1j * (fb[b0:b1].to(torch.float32)[:, :, None] * gb[None, None, :]))
        U = torch.bmm(Eb.transpose(1, 2), c[:, :, None] * Ea)
        I = U.real ** 2 + U.imag ** 2
        s = I.sum((1, 2), keepdim=True)
        if sums is not None:
            sums[b0:b1] = I.to(torch.float64).sum((1, 2))
        out[b0:b1] = (I / torch.clamp(s, min=1e-30)).to(torch.float32)
        del Ea, Eb, U, I, c
    return (out, sums) if return_sum else out

def parseval_total(lam_mm, T, n_p: int):
    dP = 2.0 / float(n_p)
    return lam_mm ** 2 * math.pi * T / dP ** 4

def halo_kernel(half_core: float, radius: float, spacing: float, sub: int=4) -> np.ndarray:
    n = 2 * int(math.ceil(radius / spacing)) + 1
    c = (n - 1) // 2
    o = (np.arange(sub) + 0.5) / sub - 0.5
    g = (np.arange(n) - c)[:, None] + o[None, :]
    X = (g * spacing).reshape(-1)
    xx, yy = np.meshgrid(X, X)
    r = np.hypot(xx, yy)
    outside = (np.maximum(np.abs(xx), np.abs(yy)) > half_core) & (r <= radius)
    d = np.where(outside, 1.0 / np.maximum(r, 1e-12) ** 3, 0.0)
    k = d.reshape(n, sub, n, sub).sum((1, 3))
    s = k.sum()
    return k / s if s > 0 else k

def box_integrate(psf: torch.Tensor, delta_mm: float, box_mm: float, pad: Optional[int]=None, dtype: torch.dtype=torch.float64) -> torch.Tensor:
    K = psf.shape[-1]
    if pad is None:
        pad = int(math.ceil(0.5 * box_mm / delta_mm)) + 1
    x = torch.nn.functional.pad(psf, (pad, pad, pad, pad))
    n = x.shape[-1]
    if dtype == torch.float32:
        F = torch.fft.rfft2(x.to(torch.float32))
        fy = torch.fft.fftfreq(n, d=delta_mm, device=psf.device, dtype=torch.float64)
        fx = torch.fft.rfftfreq(n, d=delta_mm, device=psf.device, dtype=torch.float64)
        F = F * (torch.sinc(fy * box_mm)[:, None] * torch.sinc(fx * box_mm)[None, :]).to(torch.float32)
        y = torch.fft.irfft2(F, s=(n, n))
    else:
        F = torch.fft.fft2(x.to(torch.float64))
        f = torch.fft.fftfreq(n, d=delta_mm, device=psf.device, dtype=torch.float64)
        sinc = torch.sinc(f * box_mm)
        F = F * sinc[:, None] * sinc[None, :]
        y = torch.fft.ifft2(F).real
    y = y / torch.clamp(y.sum((-2, -1), keepdim=True), min=1e-30)
    return y.to(torch.float32)

def bin_native_kernel(k_native: torch.Tensor, k: int, Q: int) -> torch.Tensor:
    if k == 1:
        return k_native
    if (k - 1) * Q % 2:
        raise ValueError('Q must be even for even binning factors')
    h = (k - 1) * Q // 2
    x = torch.nn.functional.pad(k_native, (h, h, h, h))
    acc = torch.zeros_like(x)
    for i in range(k):
        for j in range(k):
            si = i * Q - h
            sj = j * Q - h
            acc = acc + torch.roll(x, shifts=(si, sj), dims=(-2, -1))
    acc = acc / (k * k)
    return acc / torch.clamp(acc.sum((-2, -1), keepdim=True), min=1e-30)

def decimate_centered(kernel: torch.Tensor, D: int) -> torch.Tensor:
    if D == 1:
        y = kernel
    else:
        K = kernel.shape[-1]
        c = K // 2
        start = c % D
        y = kernel[..., start::D, start::D]
        n = y.shape[-1]
        if n % 2 == 0:
            y = y[..., :n - 1, :n - 1]
    return y / torch.clamp(y.sum((-2, -1), keepdim=True), min=1e-30)

def geometric_kernel(a: torch.Tensor, b: torch.Tensor, w: torch.Tensor, spacing_mm: float, half: int, box_mm: float) -> torch.Tensor:
    S = int(round(box_mm / spacing_mm))
    assert abs(S * spacing_mm - box_mm) < 1e-09 * box_mm, 'box must be an integer number of render samples'
    B = a.shape[0]
    K = 2 * half + 1
    off = 0.5 * (S % 2)
    nh = K + S + 2
    base = half + S // 2 + 1
    ia = torch.floor(a / spacing_mm + off).long() + base
    ib = torch.floor(b / spacing_mm + off).long() + base
    keep = (ia >= 0) & (ia < nh) & (ib >= 0) & (ib < nh) & (w > 0)
    H = torch.zeros((B, nh * nh), dtype=torch.float64, device=a.device)
    idx = ib.clamp(0, nh - 1) * nh + ia.clamp(0, nh - 1)
    H.scatter_add_(1, idx, torch.where(keep, w.to(torch.float64), torch.zeros_like(w, dtype=torch.float64)))
    H = H.reshape(B, nh, nh)
    C = torch.nn.functional.pad(H.cumsum(1).cumsum(2), (1, 0, 1, 0))
    n = torch.arange(-half, half + 1, device=a.device)
    lo = n + base - S // 2
    hi = lo + S
    lo = lo.clamp(0, nh)
    hi = hi.clamp(0, nh)
    Kb = C[:, hi][:, :, hi] - C[:, lo][:, :, hi] - C[:, hi][:, :, lo] + C[:, lo][:, :, lo]
    Kb = Kb / torch.clamp(Kb.sum((1, 2), keepdim=True), min=1e-30)
    return Kb.to(torch.float32)

def mtf_from_psf(psf: np.ndarray, delta_mm: float, angle_deg: float, freqs_lpmm: np.ndarray) -> np.ndarray:
    psf = np.asarray(psf, dtype=np.float64)
    K = psf.shape[-1]
    c = (K - 1) / 2.0
    g = (np.arange(K) - c) * delta_mm
    A, Bc = np.meshgrid(g, g)
    ca, sa = (math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg)))
    proj = (A * ca + Bc * sa).ravel()
    v = psf.ravel() / psf.sum()
    ph = np.exp(-2j * np.pi * np.outer(np.asarray(freqs_lpmm, dtype=np.float64), proj))
    return np.abs(ph @ v)

def mtf50(freqs: np.ndarray, mtf: np.ndarray) -> float:
    below = np.flatnonzero(np.asarray(mtf) < 0.5)
    if below.size == 0:
        return float(freqs[-1])
    k = int(below[0])
    if k == 0:
        return float(freqs[0])
    f0, f1, m0, m1 = (freqs[k - 1], freqs[k], mtf[k - 1], mtf[k])
    return float(f0 + (m0 - 0.5) * (f1 - f0) / (m0 - m1))
