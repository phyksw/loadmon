from __future__ import annotations
import math
import os
import threading
from typing import Optional
import numpy as np
import torch
DEFAULT_SIGMA = 1.6
DEFAULT_W = 6
_PHI: dict = {}
_KERNEL: dict = {}
_LOCK = threading.Lock()
_CUDA_STATE = {'ok': None, 'error': None}
_SPREAD_SRC = '\nextern "C" __global__ void optrender_es_spread(const float* __restrict__ cre, const float* __restrict__ cim,\n                                               const double* __restrict__ xa, const double* __restrict__ xb,\n                                               float* __restrict__ grid, int total, int J, int n, int w,\n                                               double beta_d)\n{\n    int t = blockIdx.x * blockDim.x + threadIdx.x;\n    if (t >= total) return;\n    int b = t / J;\n    double ga = xa[t], gb = xb[t];\n    int la = (int)ceil(ga - 0.5 * w);\n    int lb = (int)ceil(gb - 0.5 * w);\n    float fa = (float)((double)la - ga), fb = (float)((double)lb - gb);\n    float beta = (float)beta_d, s = 2.0f / (float)w;\n    float pa[16], pb[16];\n    for (int k = 0; k < w; k++) {\n        float za = (fa + k) * s, zb = (fb + k) * s;\n        float ra = 1.0f - za * za, rb = 1.0f - zb * zb;\n        pa[k] = ra > 0.0f ? expf(beta * (sqrtf(ra) - 1.0f)) : 0.0f;\n        pb[k] = rb > 0.0f ? expf(beta * (sqrtf(rb) - 1.0f)) : 0.0f;\n    }\n    float cr = cre[t], ci = cim[t];\n    float* g = grid + (size_t)b * (size_t)n * (size_t)n * 2;\n    for (int q = 0; q < w; q++) {\n        int ib = lb + q;\n        ib = ib < 0 ? ib + n : (ib >= n ? ib - n : ib);\n        float vr = cr * pb[q], vi = ci * pb[q];\n        float* row = g + (size_t)ib * (size_t)n * 2;\n        for (int p = 0; p < w; p++) {\n            int ia = la + p;\n            ia = ia < 0 ? ia + n : (ia >= n ? ia - n : ia);\n            atomicAdd(row + 2 * ia, vr * pa[p]);\n            atomicAdd(row + 2 * ia + 1, vi * pa[p]);\n        }\n    }\n}\n'
_FUSED_SRC = '\ntemplate <bool Q>\n__device__ __forceinline__ float ld(const void* p, const float* q, long long rl, long long idx)\n{\n    if (Q) {\n        const short* s = (const short*)p;\n        return (float)s[idx] * q[2 * rl] + q[2 * rl + 1];\n    }\n    return ((const float*)p)[idx];\n}\n\ntemplate <bool Q>\n__device__ __forceinline__ void debye_spread(const void* pW, const void* pA, const void* pSx, const void* pSy,\n                                             const float* qW, const float* qA, const float* qSx, const float* qSy,\n                                             const int* __restrict__ i0s, const int* __restrict__ wls,\n                                             const double* __restrict__ prm, float* __restrict__ grid,\n                                             int J, int L, int n, int w, double beta_d, double delta, double Delta)\n{\n    const double TWO_PI = 6.283185307179586476925287;\n    int b = blockIdx.y;\n    int j = blockIdx.x * blockDim.x + threadIdx.x;\n    if (j >= J) return;\n    const double* P = prm + (size_t)b * 16;\n    double wt = P[0], kw = P[1];\n    long long rl0 = (long long)i0s[b] * (long long)L + (long long)wls[b];\n    long long rl1 = rl0 + (long long)L;\n    long long a0 = rl0 * (long long)J + j, a1 = rl1 * (long long)J + j;\n    double W  = (1.0 - wt) * (double)ld<Q>(pW, qW, rl0, a0) + wt * (double)ld<Q>(pW, qW, rl1, a1);\n    double A  = (1.0 - wt) * (double)ld<Q>(pA, qA, rl0, a0) + wt * (double)ld<Q>(pA, qA, rl1, a1);\n    double sx = (1.0 - wt) * (double)ld<Q>(pSx, qSx, rl0, a0) + wt * (double)ld<Q>(pSx, qSx, rl1, a1);\n    double sy = (1.0 - wt) * (double)ld<Q>(pSy, qSy, rl0, a0) + wt * (double)ld<Q>(pSy, qSy, rl1, a1);\n    double sz2 = 1.0 - sx * sx - sy * sy;\n    double sz = sz2 > 0.0 ? sqrt(sz2) : 0.0;\n    double ph = kw * (W + sx * P[2] + sy * P[3] + sz * P[4]);\n    double fl = sx * P[11] + sy * P[12] + sz * P[13];\n    fl = fl > 0.0 ? sqrt(fl) : 0.0;\n    double xa = kw * (sx * P[5] + sy * P[6] + sz * P[7]) * delta - P[14];\n    double xb = kw * (sx * P[8] + sy * P[9] + sz * P[10]) * delta - P[15];\n    xa -= TWO_PI * floor(xa / TWO_PI);\n    xb -= TWO_PI * floor(xb / TWO_PI);\n    ph -= TWO_PI * floor(ph / TWO_PI);\n    double ga = xa / Delta, gb = xb / Delta;\n    float amp = (float)(A * fl);\n    float sn, cs;\n    sincosf((float)ph, &sn, &cs);\n    float cr = amp * cs, ci = amp * sn;\n    int la = (int)ceil(ga - 0.5 * w);\n    int lb = (int)ceil(gb - 0.5 * w);\n    float fa = (float)((double)la - ga), fb = (float)((double)lb - gb);\n    float beta = (float)beta_d, s = 2.0f / (float)w;\n    float pa[16], pb[16];\n    for (int k = 0; k < w; k++) {\n        float za = (fa + k) * s, zb = (fb + k) * s;\n        float ra = 1.0f - za * za, rb = 1.0f - zb * zb;\n        pa[k] = ra > 0.0f ? expf(beta * (sqrtf(ra) - 1.0f)) : 0.0f;\n        pb[k] = rb > 0.0f ? expf(beta * (sqrtf(rb) - 1.0f)) : 0.0f;\n    }\n    float* g = grid + (size_t)b * (size_t)n * (size_t)n * 2;\n    for (int q = 0; q < w; q++) {\n        int ib = lb + q;\n        ib = ib < 0 ? ib + n : (ib >= n ? ib - n : ib);\n        float vr = cr * pb[q], vi = ci * pb[q];\n        float* row = g + (size_t)ib * (size_t)n * 2;\n        for (int p = 0; p < w; p++) {\n            int ia = la + p;\n            ia = ia < 0 ? ia + n : (ia >= n ? ia - n : ia);\n            atomicAdd(row + 2 * ia, vr * pa[p]);\n            atomicAdd(row + 2 * ia + 1, vi * pa[p]);\n        }\n    }\n}\n\nextern "C" __global__ void optrender_debye_spread_f32(const float* pW, const float* pA, const float* pSx,\n        const float* pSy, const int* i0s, const int* wls, const double* prm, float* grid, int J, int L, int n, int w,\n        double beta_d, double delta, double Delta)\n{\n    debye_spread<false>(pW, pA, pSx, pSy, 0, 0, 0, 0, i0s, wls, prm, grid, J, L, n, w, beta_d, delta, Delta);\n}\n\nextern "C" __global__ void optrender_debye_spread_q16(const short* pW, const short* pA, const short* pSx,\n        const short* pSy, const float* qW, const float* qA, const float* qSx, const float* qSy, const int* i0s,\n        const int* wls, const double* prm, float* grid, int J, int L, int n, int w, double beta_d, double delta,\n        double Delta)\n{\n    debye_spread<true>(pW, pA, pSx, pSy, qW, qA, qSx, qSy, i0s, wls, prm, grid, J, L, n, w, beta_d, delta, Delta);\n}\n'

def _compile(src: str, name: str):
    import torch.utils.cpp_extension as ce
    old = ce.CUDA_HOME
    if old is None:
        ce.CUDA_HOME = os.path.dirname(torch.__file__)
    try:
        return torch.cuda._compile_kernel(src, name)
    finally:
        ce.CUDA_HOME = old

def fused_kernel(q16: bool):
    name = 'optrender_debye_spread_q16' if q16 else 'optrender_debye_spread_f32'
    with _LOCK:
        if _CUDA_STATE['ok'] is False:
            return None
        k = _KERNEL.get(name)
        if k is not None:
            return k
        try:
            k = _compile(_FUSED_SRC, name)
            _KERNEL[name] = k
            _CUDA_STATE['ok'] = True
            return k
        except Exception as e:
            _CUDA_STATE.update(ok=False, error=f'{type(e).__name__}: {str(e)[:300]}')
            return None

def nice_even(n: int) -> int:
    n = max(int(n), 2)
    while True:
        if n % 2 == 0:
            m = n
            for p in (2, 3, 5):
                while m % p == 0:
                    m //= p
            if m == 1:
                return n
        n += 1

def es_beta(w: int, sigma: float) -> float:
    return 0.97 * math.pi * (1.0 - 1.0 / (2.0 * float(sigma))) * int(w)

def es_deconv(h: int, n: int, w: int, beta: float, device) -> torch.Tensor:
    key = (int(h), int(n), int(w), round(float(beta), 12), str(device))
    v = _PHI.get(key)
    if v is None:
        x, wq = np.polynomial.legendre.leggauss(4 * int(w) + 48)
        phi = np.exp(beta * (np.sqrt(np.maximum(1.0 - x * x, 0.0)) - 1.0))
        Delta = 2.0 * math.pi / n
        half = int(w) * Delta / 2.0
        m = np.arange(-h, h + 1, dtype=np.float64)
        Phi = half * (np.cos(np.outer(m, x) * half) * (phi * wq)[None, :]).sum(1)
        v = torch.as_tensor(Delta / Phi, dtype=torch.float64, device=device)
        _PHI[key] = v
    return v

def _cuda_spread_kernel():
    with _LOCK:
        if _CUDA_STATE['ok'] is False:
            return None
        k = _KERNEL.get('spread')
        if k is not None:
            return k
        try:
            k = _compile(_SPREAD_SRC, 'optrender_es_spread')
            _KERNEL['spread'] = k
            _CUDA_STATE['ok'] = True
            return k
        except Exception as e:
            _CUDA_STATE.update(ok=False, error=f'{type(e).__name__}: {str(e)[:300]}')
            return None

def backend_info() -> dict:
    return {'cuda_kernel': _CUDA_STATE['ok'], 'error': _CUDA_STATE['error']}

def _spread_torch(cr, ci, xa, xb, n: int, w: int, beta: float) -> torch.Tensor:
    nb, J = cr.shape
    dev = cr.device
    tap = torch.arange(w, device=dev, dtype=torch.float32)
    tapi = torch.arange(w, device=dev, dtype=torch.int64)
    la = torch.ceil(xa - 0.5 * w)
    lb = torch.ceil(xb - 0.5 * w)
    za = ((la - xa).to(torch.float32)[..., None] + tap) * (2.0 / w)
    zb = ((lb - xb).to(torch.float32)[..., None] + tap) * (2.0 / w)
    pa = torch.exp(beta * (torch.sqrt(torch.clamp(1.0 - za * za, min=0.0)) - 1.0))
    pb = torch.exp(beta * (torch.sqrt(torch.clamp(1.0 - zb * zb, min=0.0)) - 1.0))
    ia = torch.remainder(la.to(torch.int64)[..., None] + tapi, n)
    ib = torch.remainder(lb.to(torch.int64)[..., None] + tapi, n)
    off = (torch.arange(nb, device=dev, dtype=torch.int64) * (n * n))[:, None, None, None]
    idx = (off + ib[..., :, None] * n + ia[..., None, :]).reshape(-1)
    wgt = pb[..., :, None] * pa[..., None, :]
    g = torch.zeros((nb * n * n, 2), dtype=torch.float32, device=dev)
    vals = torch.stack([(cr[..., None, None] * wgt).reshape(-1), (ci[..., None, None] * wgt).reshape(-1)], -1)
    g.index_add_(0, idx, vals)
    return g.reshape(nb, n, n, 2)

def nufft_psf(phase: torch.Tensor, amp: torch.Tensor, fa: torch.Tensor, fb: torch.Tensor, grid_a: torch.Tensor, grid_b: torch.Tensor, chunk: int=0, return_sum: bool=False, w: int=DEFAULT_W, sigma: float=DEFAULT_SIGMA, budget_bytes: float=400000000.0, backend: str='auto'):
    B, J = phase.shape
    K = grid_a.numel()
    if grid_b.numel() != K or K % 2 == 0:
        raise ValueError('nufft_psf needs equal odd observation grids (use mft_psf otherwise)')
    h = (K - 1) // 2
    dev = phase.device
    g64 = grid_a.detach().to('cpu', torch.float64)
    delta = float(g64[1] - g64[0])
    if not torch.allclose(grid_b.detach().to('cpu', torch.float64), g64) or abs(float(g64[h])) > 1e-12 * abs(delta) * K:
        raise ValueError('nufft_psf needs grid_a == grid_b = (k - h) delta')
    n = nice_even(int(math.ceil(float(sigma) * K)))
    Delta = 2.0 * math.pi / n
    beta = es_beta(int(w), float(sigma))
    dc = es_deconv(h, n, int(w), beta, dev).to(torch.float32)
    dc2 = dc[:, None] * dc[None, :]
    out = torch.empty((B, K, K), dtype=torch.float32, device=dev)
    sums = torch.empty(B, dtype=torch.float64, device=dev) if return_sum else None
    kern = _cuda_spread_kernel() if backend == 'auto' and dev.type == 'cuda' and (int(w) <= 16) else None
    per = n * n * 8.0 * 3 + J * (40.0 if kern is not None else 40.0 + 24.0 * w * w)
    ch = max(1, min(B, int(budget_bytes // per))) if int(chunk) <= 0 else int(chunk)
    midx = torch.remainder(torch.arange(-h, h + 1, device=dev), n)
    two_pi = 2.0 * math.pi
    for b0 in range(0, B, ch):
        b1 = min(B, b0 + ch)
        nb = b1 - b0
        ph = torch.remainder(phase[b0:b1].to(torch.float64), two_pi).to(torch.float32)
        a32 = amp[b0:b1].to(torch.float32)
        cr = (a32 * torch.cos(ph)).contiguous()
        ci = (a32 * torch.sin(ph)).contiguous()
        xa = (torch.remainder(fa[b0:b1].to(torch.float64) * delta, two_pi) / Delta).contiguous()
        xb = (torch.remainder(fb[b0:b1].to(torch.float64) * delta, two_pi) / Delta).contiguous()
        if kern is not None:
            G2 = torch.zeros((nb, n, n, 2), dtype=torch.float32, device=dev)
            total = nb * J
            kern(grid=((total + 255) // 256, 1, 1), block=(256, 1, 1), args=[cr, ci, xa, xb, G2, int(total), int(J), int(n), int(w), float(beta)])
        else:
            G2 = _spread_torch(cr, ci, xa, xb, n, int(w), beta)
        del cr, ci, xa, xb, ph, a32
        G = torch.view_as_complex(G2)
        F1 = torch.fft.ifft(G, dim=-1, norm='forward').index_select(-1, midx)
        del G, G2
        U = torch.fft.ifft(F1, dim=-2, norm='forward').index_select(-2, midx)
        del F1
        U = U * dc2
        I = U.real * U.real + U.imag * U.imag
        del U
        s = I.sum((1, 2), dtype=torch.float64)
        if sums is not None:
            sums[b0:b1] = s
        out[b0:b1] = I / torch.clamp(s, min=1e-300).to(torch.float32)[:, None, None]
        del I
    return (out, sums) if return_sum else out

def _finish(G2: torch.Tensor, midx: torch.Tensor, dc2: torch.Tensor):
    G = torch.view_as_complex(G2)
    F1 = torch.fft.ifft(G, dim=-1, norm='forward').index_select(-1, midx)
    del G
    U = torch.fft.ifft(F1, dim=-2, norm='forward').index_select(-2, midx)
    del F1
    U = U * dc2
    I = U.real * U.real + U.imag * U.imag
    del U
    s = I.sum((1, 2), dtype=torch.float64)
    return (I / torch.clamp(s, min=1e-300).to(torch.float32)[:, None, None], s)

def fused_debye_psfs(pup: dict, i0: torch.Tensor, wl: torch.Tensor, prm: torch.Tensor, K: int, delta: float, w: int=DEFAULT_W, sigma: float=DEFAULT_SIGMA, chunk: int=8):
    q16 = 'W_q' in pup
    kern = fused_kernel(q16)
    if kern is None:
        return None
    B = int(i0.numel())
    J = int(pup['W'].shape[-1])
    L = int(pup['W'].shape[1])
    h = (K - 1) // 2
    dev = prm.device
    n = nice_even(int(math.ceil(float(sigma) * K)))
    Delta = 2.0 * math.pi / n
    beta = es_beta(int(w), float(sigma))
    dc = es_deconv(h, n, int(w), beta, dev).to(torch.float32)
    dc2 = dc[:, None] * dc[None, :]
    midx = torch.remainder(torch.arange(-h, h + 1, device=dev), n)
    out = torch.empty((B, K, K), dtype=torch.float32, device=dev)
    sums = torch.empty(B, dtype=torch.float64, device=dev)
    i0 = i0.to(torch.int32).contiguous()
    wl = wl.to(torch.int32).contiguous()
    prm = prm.to(torch.float64).contiguous()
    gx = (J + 255) // 256
    for b0 in range(0, B, int(chunk)):
        b1 = min(B, b0 + int(chunk))
        nb = b1 - b0
        G2 = torch.zeros((nb, n, n, 2), dtype=torch.float32, device=dev)
        common = [i0[b0:b1], wl[b0:b1], prm[b0:b1], G2, J, L, int(n), int(w), float(beta), float(delta), float(Delta)]
        if q16:
            args = [pup['W'], pup['amp'], pup['sx'], pup['sy'], pup['W_q'], pup['amp_q'], pup['sx_q'], pup['sy_q']]
        else:
            args = [pup['W'], pup['amp'], pup['sx'], pup['sy']]
        kern(grid=(gx, nb, 1), block=(256, 1, 1), args=args + common)
        out[b0:b1], sums[b0:b1] = _finish(G2, midx, dc2)
        del G2
    return (out, sums)

def nufft_params(w: Optional[int]=None, sigma: Optional[float]=None) -> dict:
    w = int(w or DEFAULT_W)
    sigma = float(sigma or DEFAULT_SIGMA)
    return {'engine': 'nufft', 'w': w, 'sigma': sigma, 'beta': es_beta(w, sigma), 'kernel': 'exponential of semicircle exp(beta (sqrt(1 - z^2) - 1))', 'aliasing_error_estimate': math.exp(-math.pi * w * math.sqrt(1.0 - 1.0 / sigma))}
