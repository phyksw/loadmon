from __future__ import annotations
import math
from typing import Any, Mapping, Optional, Sequence
import numpy as np
__all__ = ['LocalOTFTable', 'keys_weights', 'local_frame', 'wiener_transfer', 'nsr_values', 'validate_nsr_map', 'alias_nsr', 'diffraction_mtf', 'apply_sv_transfer', 'kernel_spill', 'NSR_BANDS_DEFAULT']
NSR_BANDS_DEFAULT = (0.0, 0.125, 0.25, math.inf)

def keys_weights(t: np.ndarray) -> np.ndarray:
    t = np.asarray(t)
    t2, t3 = (t * t, t * t * t)
    return np.stack([-0.5 * t + t2 - 0.5 * t3, 1.0 - 2.5 * t2 + 1.5 * t3, 0.5 * t + 2.0 * t2 - 1.5 * t3, -0.5 * t2 + 0.5 * t3], -1)

def local_frame(state: Any, p: np.ndarray, dz_um: float=0.0) -> dict:
    p = np.asarray(p, dtype=np.float64).reshape(-1, 2)
    c = np.array([state.geometry.cx_px, state.geometry.cy_px])
    d = p - c
    rho = np.hypot(d[:, 0], d[:, 1])
    ok = rho > 1e-09
    cphi = np.where(ok, d[:, 0] / np.where(ok, rho, 1.0), 0.0)
    sphi = np.where(ok, d[:, 1] / np.where(ok, rho, 1.0), 1.0)
    return {'r': rho / state.rho_max_px, 'ca': sphi, 'sa': -cphi, 'dz': state.z_um(p, dz_um)}

def diffraction_mtf(nu: np.ndarray) -> np.ndarray:
    nu = np.clip(np.asarray(nu, dtype=np.float64), 0.0, 1.0)
    return 2.0 / math.pi * (np.arccos(nu) - nu * np.sqrt(1.0 - nu * nu))
EDGE_GAIN_LOG_LIMITS = (-math.log(1.5), math.log(4.0))

def edge_gain_factor(eg: Mapping, ch: str, r: np.ndarray, gx: np.ndarray, gy: np.ndarray) -> np.ndarray:
    r = np.asarray(r, dtype=np.float64).reshape(-1)
    gx = np.asarray(gx, dtype=np.float64).reshape(-1)
    gy = np.asarray(gy, dtype=np.float64).reshape(-1)
    names = [str(v) for v in eg['channels']]
    if ch not in names:
        return np.ones((len(r), len(gy), len(gx)))
    k = names.index(ch)
    rings = np.asarray(eg['rings'], dtype=np.float64)
    fm = float(eg['f_max'])

    def q(d: str, g: np.ndarray) -> np.ndarray:
        a = np.interp(r, rings, np.asarray(eg['a'][d][k], dtype=np.float64))[:, None]
        b = np.interp(r, rings, np.asarray(eg['b'][d][k], dtype=np.float64))[:, None]
        f = np.minimum(np.abs(g), fm)[None, :]
        return np.clip(a * f ** 2 + b * f ** 4, *EDGE_GAIN_LOG_LIMITS)
    return np.exp(-q('T', gy))[:, :, None] * np.exp(-q('S', gx))[:, None, :]

class LocalOTFTable:

    def __init__(self, state: Any, c: int, r_nodes: Sequence[float], *, g_max: float, z_axis: float=0.0, span: float=0.0, n_t: int=1, S: int=5, half_px: int=24, n_pupil: int=64, chunk: int=16):
        from lensrestore.engine.physics.psf_v2 import channel_psfs_fine
        self.c = int(c)
        self.r_nodes = np.asarray(sorted(set((float(v) for v in r_nodes))), dtype=np.float64)
        self.n_r = len(self.r_nodes)
        self.n_t = int(n_t) if span > 0 else 1
        self.t_nodes = np.linspace(-1.0, 1.0, self.n_t) if self.n_t > 1 else np.zeros(1)
        self.z_axis, self.span = (float(z_axis), float(span))
        self.half_px, self.S = (int(half_px), int(S))
        E = 2 * self.half_px + 1
        self.dg = 1.0 / (2.0 * E)
        self.K = int(math.ceil(float(g_max) / self.dg)) + 3
        self.g_max = float(g_max)
        n_g = 2 * self.K + 1
        rr = np.repeat(self.r_nodes, self.n_t)
        tt = np.tile(self.t_nodes, self.n_r)
        dz = self.z_axis + self.span * rr * tt
        nc = state.psf_node_coeffs(rr, self.c)
        lam = nc['wavelengths_um']
        z = nc['zernike'].copy()
        z[:, :, 3] += dz[:, None] / (16.0 * float(nc['fno']) ** 2 * lam[None, :])
        coeffs = {'zernike': z, 'pupil_scale': nc['pupil_scale'], 'rotation': None, 'vignetting': nc['vignetting'], 'wavelengths_um': lam, 'weights': nc['weights'], 'fno': nc['fno']}
        dummy = np.zeros((len(rr), 2))
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            res = channel_psfs_fine(state, self.c, dummy, S=self.S, half_px=self.half_px, n_pupil=n_pupil, coeffs=coeffs, chunk=chunk)
        cutoff = float(state.pitch_um) / (float(np.min(lam)) * float(nc['fno']))
        if self.S - cutoff * (1.0 + 1e-09) < self.g_max and self.S < 99:
            raise ValueError(f'supersample S={self.S} aliases the OTF below g_max={self.g_max:.3f} (cutoff {cutoff:.2f} cy/px): use S >= {math.ceil(self.g_max + cutoff)}')
        psf = res['psf']
        cen = res['centroid_px']
        n = psf.shape[-1]
        ax = (np.arange(n) - (n - 1) / 2.0) / self.S
        g = np.arange(-self.K, self.K + 1) * self.dg
        self.lost_frac = res['lost_frac']
        self.centroid_px = cen
        data = np.empty((len(rr), n_g, n_g), dtype=np.complex64)
        for e in range(len(rr)):
            Ex = np.exp(-2j * math.pi * np.outer(g, ax - cen[e, 0]))
            Ey = np.exp(-2j * math.pi * np.outer(g, ax - cen[e, 1]))
            o = Ey @ psf[e] @ Ex.T
            data[e] = (o / o[self.K, self.K]).astype(np.complex64)
        eg = getattr(getattr(state, 'psf', None), 'edge_gain', None)
        if eg:
            data *= edge_gain_factor(eg, str(state.channels[self.c]), rr, g, g).astype(np.float32)
        self.data = data.reshape(self.n_r, self.n_t, n_g, n_g)
        self.n_g = n_g

    @property
    def nbytes(self) -> int:
        return int(self.data.nbytes)

    def _rt_index(self, r: np.ndarray, dz: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        r = np.asarray(r, dtype=np.float64).reshape(-1)
        rn = self.r_nodes
        if self.n_r == 1:
            i0 = np.zeros(len(r), dtype=np.int64)
            wr = np.zeros(len(r))
        else:
            rc = np.clip(r, rn[0], rn[-1])
            i0 = np.clip(np.searchsorted(rn, rc, side='right') - 1, 0, self.n_r - 2)
            wr = (rc - rn[i0]) / (rn[i0 + 1] - rn[i0])
        if self.n_t == 1:
            j0 = np.zeros(len(r), dtype=np.int64)
            wt = np.zeros(len(r))
        else:
            den = self.span * r
            t = np.where(den > 1e-12, (np.asarray(dz, dtype=np.float64).reshape(-1) - self.z_axis) / np.where(den > 1e-12, den, 1.0), 0.0)
            t = np.clip(t, -1.0, 1.0)
            u = (t + 1.0) / 2.0 * (self.n_t - 1)
            j0 = np.clip(np.floor(u).astype(np.int64), 0, self.n_t - 2)
            wt = u - j0
        return (i0, wr, j0, wt)

    def lookup(self, r: np.ndarray, dz: np.ndarray, gx: np.ndarray, gy: np.ndarray) -> np.ndarray:
        gx = np.asarray(gx, dtype=np.float64)
        gy = np.asarray(gy, dtype=np.float64)
        N, Q = gx.shape
        lim = (self.K - 2) * self.dg
        if gx.size and (float(np.abs(gx).max()) > lim or float(np.abs(gy).max()) > lim):
            raise ValueError(f'OTF table queried beyond its band ({max(np.abs(gx).max(), np.abs(gy).max()):.4f} > {lim:.4f} cy/px)')
        i0, wr, j0, wt = self._rt_index(r, dz)
        xg = gx / self.dg + self.K
        yg = gy / self.dg + self.K
        ix = np.floor(xg).astype(np.int64)
        iy = np.floor(yg).astype(np.int64)
        wx = keys_weights(xg - ix).astype(np.float32)
        wy = keys_weights(yg - iy).astype(np.float32)
        ng = self.n_g
        flat = self.data.reshape(-1)
        base_pix = (iy - 1)[..., None, None] * ng + (ix - 1)[..., None, None] + (np.arange(4)[:, None] * ng + np.arange(4)[None, :])[None, None]
        out = np.zeros((N, Q), dtype=np.complex64)
        corners = [(0, 0, (1 - wr) * (1 - wt)), (1, 0, wr * (1 - wt)), (0, 1, (1 - wr) * wt), (1, 1, wr * wt)]
        for di, dj, w in corners:
            if self.n_r == 1 and di == 1:
                continue
            if self.n_t == 1 and dj == 1:
                continue
            if not np.any(w > 0):
                continue
            e = (np.minimum(i0 + di, self.n_r - 1) * self.n_t + np.minimum(j0 + dj, self.n_t - 1)) * (ng * ng)
            vals = flat[e[:, None, None, None] + base_pix]
            v = ((vals * wx[:, :, None, :]).sum(-1) * wy).sum(-1)
            out += (w.astype(np.float32)[:, None] * v).astype(np.complex64)
        return out

def validate_nsr_map(nsr_map: Any, n_channels: int, field_r_default: Optional[np.ndarray]=None) -> Optional[dict]:
    if nsr_map is None:
        return None
    if isinstance(nsr_map, Mapping):
        arr = np.asarray(nsr_map['nsr'], dtype=np.float64)
        fr = nsr_map.get('field_r')
        edges = nsr_map.get('band_edges')
    else:
        arr = np.asarray(nsr_map, dtype=np.float64)
        fr, edges = (None, None)
    if arr.ndim != 3 or arr.shape[0] != int(n_channels):
        raise ValueError(f'nsr_map must be (C={n_channels}, F, n_f), got {arr.shape}')
    if not np.all(np.isfinite(arr)) or np.any(arr <= 0):
        raise ValueError('nsr_map values must be finite and > 0')
    C, F, nf = arr.shape
    if fr is None:
        if field_r_default is not None and len(field_r_default) == F:
            fr = np.asarray(field_r_default, dtype=np.float64)
        else:
            fr = np.linspace(0.0, 1.0, F) if F > 1 else np.zeros(1)
    fr = np.asarray(fr, dtype=np.float64).reshape(-1)
    if len(fr) != F or (F > 1 and np.any(np.diff(fr) <= 0)):
        raise ValueError('nsr_map field_r must be increasing with F entries')
    if edges is None:
        edges = list(NSR_BANDS_DEFAULT) if nf == 3 else list(np.linspace(0.0, 0.5, nf + 1)[:-1]) + [math.inf]
    edges = np.asarray(edges, dtype=np.float64).reshape(-1)
    if len(edges) != nf + 1 or np.any(np.diff(edges) <= 0) or edges[0] != 0.0:
        raise ValueError('nsr_map band_edges must be increasing from 0 with n_f + 1 entries')
    return {'nsr': arr, 'field_r': fr, 'band_edges': edges}

def nsr_values(nsr: float, nsr_map: Optional[dict], c: int, r_slim: float, g_native_abs: np.ndarray) -> np.ndarray:
    g = np.asarray(g_native_abs, dtype=np.float64)
    if nsr_map is None:
        return np.full(g.shape, float(nsr))
    arr, fr, edges = (nsr_map['nsr'][c], nsr_map['field_r'], nsr_map['band_edges'])
    if len(fr) == 1:
        per_band = arr[0]
    else:
        rc = float(np.clip(r_slim, fr[0], fr[-1]))
        i = int(np.clip(np.searchsorted(fr, rc, side='right') - 1, 0, len(fr) - 2))
        w = (rc - fr[i]) / (fr[i + 1] - fr[i])
        per_band = arr[i] * (1.0 - w) + arr[i + 1] * w
    band = np.clip(np.searchsorted(edges, g, side='right') - 1, 0, len(per_band) - 1)
    return per_band[band]

def alias_nsr(f_x: np.ndarray, f_y: np.ndarray, A: np.ndarray, kint_abs2: np.ndarray, *, b: int, lam_um: float, fno: float, pitch_um: float) -> np.ndarray:
    AiT = np.linalg.inv(A).T
    gx = AiT[0, 0] * f_x + AiT[0, 1] * f_y
    gy = AiT[1, 0] * f_x + AiT[1, 1] * f_y
    f2 = f_x * f_x + f_y * f_y
    acc = np.zeros(np.shape(f_x))
    for nx in (-1, 0, 1):
        for ny in (-1, 0, 1):
            if nx == 0 and ny == 0:
                continue
            hx, hy = (gx + nx, gy + ny)
            gn = np.hypot(hx, hy) / b
            mtf = diffraction_mtf(gn * lam_um * fno / pitch_um)
            h2 = (mtf * np.sinc(hx) * np.sinc(hy)) ** 2
            ft_x = f_x + A[0, 0] * nx + A[1, 0] * ny
            ft_y = f_y + A[0, 1] * nx + A[1, 1] * ny
            acc += h2 * f2 / np.maximum(ft_x * ft_x + ft_y * ft_y, 1e-12)
    return kint_abs2 * acc

def wiener_transfer(Ht: np.ndarray, Hs: np.ndarray, nsr: np.ndarray, *, dc_index: Optional[tuple]=(0, 0), normalise_dc: bool=True) -> np.ndarray:
    T = Ht * np.conj(Hs) / (np.abs(Hs) ** 2 + nsr)
    if normalise_dc and dc_index is not None:
        dc = T[..., dc_index[0], dc_index[1]]
        T = T / np.real(dc)[..., None, None]
    return T

def _hat(edges: np.ndarray, k: int, lo: int, hi: int) -> np.ndarray:
    x = np.arange(lo, hi) + 0.5
    n = len(edges) - 1
    if n == 0:
        return np.ones(hi - lo)
    if k == 0:
        return np.interp(x, [edges[0], edges[1]], [1.0, 0.0])
    if k == n:
        return np.interp(x, [edges[-2], edges[-1]], [0.0, 1.0])
    return np.interp(x, [edges[k - 1], edges[k], edges[k + 1]], [0.0, 1.0, 0.0])

def apply_sv_transfer(img: np.ndarray, T: np.ndarray, ex: np.ndarray, ey: np.ndarray, R: int, N: int, pad: Optional[np.ndarray]=None) -> np.ndarray:
    H, W = img.shape
    if pad is None:
        pad = np.pad(np.asarray(img, dtype=np.float64), int(R), mode='symmetric')
    elif pad.shape != (H + 2 * int(R), W + 2 * int(R)):
        raise ValueError(f'pad shape {pad.shape} does not match the image {(H, W)} + 2 R (R = {R})')
    out = np.zeros((H, W), dtype=np.float64)
    ny, nx = (len(ey) - 1, len(ex) - 1)
    for i in range(ny + 1):
        ylo = int(ey[i - 1]) if i > 0 else -R
        yhi = int(ey[i + 1]) if i < ny else H + R
        wy = _hat(ey, i, ylo, yhi)
        ya, yb = (max(0, ylo - R), min(H, yhi + R))
        for j in range(nx + 1):
            xlo = int(ex[j - 1]) if j > 0 else -R
            xhi = int(ex[j + 1]) if j < nx else W + R
            wx = _hat(ex, j, xlo, xhi)
            hy, hx = (yhi - ylo, xhi - xlo)
            if hy + 2 * R > N or hx + 2 * R > N:
                raise ValueError(f'tile support {hy} x {hx} + 2 R = {2 * R} exceeds the FFT size {N}')
            tile = np.zeros((N, N))
            tile[:hy, :hx] = pad[ylo + R:yhi + R, xlo + R:xhi + R] * np.outer(wy, wx)
            conv = np.fft.irfft2(np.fft.rfft2(tile) * T[i, j], s=(N, N))
            xa, xb = (max(0, xlo - R), min(W, xhi + R))
            u = (np.arange(ya, yb) - ylo) % N
            v = (np.arange(xa, xb) - xlo) % N
            out[ya:yb, xa:xb] += conv[u[:, None], v[None, :]]
    return out

def kernel_spill(T: np.ndarray, R: int, N: int) -> float:
    k = np.fft.irfft2(T.reshape((-1,) + T.shape[-2:]), s=(N, N))
    k = np.fft.fftshift(k, axes=(-2, -1))
    c = N // 2
    tot = np.abs(k).sum((-2, -1))
    inner = np.abs(k[:, c - R:c + R + 1, c - R:c + R + 1]).sum((-2, -1))
    return float(np.max(1.0 - inner / np.maximum(tot, 1e-30))) if len(tot) else 0.0
