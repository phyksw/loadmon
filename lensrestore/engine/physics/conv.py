from __future__ import annotations
from functools import lru_cache
from typing import Union
import numpy as np
import torch
import torch.nn.functional as F
from torch import Tensor

def nice_fft_size(n: int) -> int:
    n = max(int(n), 1)
    while True:
        m = n
        for p in (2, 3, 5):
            while m % p == 0:
                m //= p
        if m == 1:
            return n
        n += 1

def node_coords_1d(n: int, g: int) -> np.ndarray:
    if g < 1:
        raise ValueError('need at least one node')
    if g == 1:
        return np.array([(n - 1) / 2.0])
    return np.linspace(0.0, n - 1.0, g)

def node_positions(height: int, width: int, grid_hw: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    return (node_coords_1d(height, grid_hw[0]), node_coords_1d(width, grid_hw[1]))

def hat_weights(coords: np.ndarray, nodes: np.ndarray) -> np.ndarray:
    coords = np.asarray(coords, dtype=np.float64)
    g = len(nodes)
    if g == 1:
        return np.ones((1, len(coords)))
    t = np.clip((coords - nodes[0]) / (nodes[1] - nodes[0]), 0.0, g - 1.0)
    i0 = np.minimum(np.floor(t).astype(int), g - 2)
    fr = t - i0
    w = np.zeros((g, len(coords)))
    cols = np.arange(len(coords))
    w[i0, cols] = 1.0 - fr
    w[i0 + 1, cols] += fr
    return w

@lru_cache(maxsize=64)
def _axis_plan(n: int, g: int, r: int):
    npad = n + 2 * r
    coords = np.arange(npad) - r
    w = hat_weights(coords, node_coords_1d(n, g))
    lo = np.array([np.flatnonzero(w[i] > 0).min() for i in range(g)])
    hi = np.array([np.flatnonzero(w[i] > 0).max() for i in range(g)])
    P = int(min((hi - lo + 1).max(), npad))
    starts = np.minimum(lo, npad - P)
    idx = starts[:, None] + np.arange(P)[None, :]
    wwin = np.take_along_axis(w, idx, axis=1)
    return (starts, idx, wwin, P)

def _as_kernel(psf: Tensor) -> Tensor:
    if psf.dim() == 2:
        return psf[None, None]
    if psf.dim() == 3:
        return psf[None]
    if psf.dim() == 4:
        return psf
    raise ValueError(f'psf must be (k,k), (C,k,k) or (B,C,k,k); got {tuple(psf.shape)}')

def conv2d_fft(img: Tensor, psf: Tensor, padding: str='reflect') -> Tensor:
    ker = _as_kernel(psf).to(img.dtype)
    k = ker.shape[-1]
    if k % 2 == 0 or ker.shape[-2] != k:
        raise ValueError('psf must be square with odd size')
    r = k // 2
    H, W = img.shape[-2:]
    xp = _pad(img, r, padding)
    Fh, Fw = (H + 2 * r + k - 1, W + 2 * r + k - 1)
    fh, fw = (nice_fft_size(Fh), nice_fft_size(Fw))
    full = torch.fft.irfft2(torch.fft.rfft2(xp, s=(fh, fw)) * torch.fft.rfft2(ker, s=(fh, fw)), s=(fh, fw))
    return full[..., 2 * r:2 * r + H, 2 * r:2 * r + W]

def _pad(img: Tensor, r: int, padding: str) -> Tensor:
    if r == 0:
        return img
    if padding == 'zeros':
        return F.pad(img, (r, r, r, r))
    if padding == 'reflect' and (img.shape[-1] <= r or img.shape[-2] <= r):
        padding = 'replicate'
    return F.pad(img, (r, r, r, r), mode=padding)

def sv_convolve(img: Tensor, bank: Tensor, padding: str='reflect', *, max_elems: int=2 ** 25) -> Tensor:
    if bank.dim() != 5:
        raise ValueError(f'bank must be (gh, gw, C, k, k); got {tuple(bank.shape)}')
    B, C, H, W = img.shape
    gh, gw, Cb, k, k2 = bank.shape
    if k != k2 or k % 2 == 0:
        raise ValueError('bank kernels must be square with odd size')
    if Cb not in (1, C):
        raise ValueError(f'bank has {Cb} channels, image has {C}')
    bank = bank.to(img.dtype)
    if gh == 1 and gw == 1:
        return conv2d_fft(img, bank[0, 0], padding)
    r = k // 2
    xp = _pad(img, r, padding)
    sy, iy, wy, Ph = _axis_plan(H, gh, r)
    sx, ix, wx, Pw = _axis_plan(W, gw, r)
    dev = img.device
    iy_t = torch.as_tensor(iy, device=dev)
    ix_t = torch.as_tensor(ix, device=dev)
    wy_t = torch.as_tensor(wy, dtype=img.dtype, device=dev)
    wx_t = torch.as_tensor(wx, dtype=img.dtype, device=dev)
    Fh, Fw = (Ph + k - 1, Pw + k - 1)
    fh, fw = (nice_fft_size(Fh), nice_fft_size(Fw))
    Kf_all = torch.fft.rfft2(bank.permute(2, 0, 1, 3, 4), s=(fh, fw))[None]
    Hc, Wc = (H + 4 * r, W + 4 * r)
    cols = torch.as_tensor(sx[:, None] + np.arange(Fw)[None, :], device=dev)
    canvas = torch.zeros(B, C, Hc * Wc, dtype=img.dtype, device=dev)
    per_row = max(1, B * C * gw * fh * fw)
    step = max(1, min(gh, max_elems // per_row))
    for i0 in range(0, gh, step):
        i1 = min(gh, i0 + step)
        wts = wy_t[i0:i1, None, :, None] * wx_t[None, :, None, :]
        patches = xp[:, :, iy_t[i0:i1, None, :, None], ix_t[None, :, None, :]] * wts
        out = torch.fft.irfft2(torch.fft.rfft2(patches, s=(fh, fw)) * Kf_all[:, :, i0:i1], s=(fh, fw))[..., :Fh, :Fw]
        rows = torch.as_tensor(sy[i0:i1, None] + np.arange(Fh)[None, :], device=dev)
        flat = (rows[:, None, :, None] * Wc + cols[None, :, None, :]).reshape(-1)
        canvas = canvas.index_add(2, flat, out.reshape(B, C, -1))
    canvas = canvas.view(B, C, Hc, Wc)
    return canvas[..., 2 * r:2 * r + H, 2 * r:2 * r + W]

def sv_convolve_reference(img: Tensor, bank: Tensor, padding: str='reflect') -> Tensor:
    B, C, H, W = img.shape
    gh, gw, Cb, k, _ = bank.shape
    r = k // 2
    xp = _pad(img, r, padding)
    wy = torch.as_tensor(hat_weights(np.arange(H + 2 * r) - r, node_coords_1d(H, gh)), dtype=img.dtype)
    wx = torch.as_tensor(hat_weights(np.arange(W + 2 * r) - r, node_coords_1d(W, gw)), dtype=img.dtype)
    canvas = torch.zeros(B, C, H + 4 * r, W + 4 * r, dtype=img.dtype)
    for t in range(H + 2 * r):
        for u in range(W + 2 * r):
            h = torch.einsum('i,j,ijckl->ckl', wy[:, t], wx[:, u], bank.to(img.dtype))
            canvas[:, :, t:t + k, u:u + k] += xp[:, :, t:t + 1, u:u + 1] * h[None]
    return canvas[..., 2 * r:2 * r + H, 2 * r:2 * r + W]
