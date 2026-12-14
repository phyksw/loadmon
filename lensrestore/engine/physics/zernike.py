from __future__ import annotations
import math
from functools import lru_cache
from typing import Optional, Sequence, Union
import numpy as np
import torch
from torch import Tensor
N_TERMS = 37
FRINGE_NAMES: tuple[str, ...] = ('Z1 piston', 'Z2 tilt x', 'Z3 tilt y', 'Z4 defocus', 'Z5 astig 0', 'Z6 astig 45', 'Z7 coma x', 'Z8 coma y', 'Z9 spherical', 'Z10 trefoil x', 'Z11 trefoil y', 'Z12 astig2 0', 'Z13 astig2 45', 'Z14 coma2 x', 'Z15 coma2 y', 'Z16 spherical2')

def _ua_number(n: int, m: int) -> int:
    return (1 + (n + abs(m)) // 2) ** 2 - 2 * abs(m) + (1 if m < 0 else 0)

@lru_cache(maxsize=None)
def fringe_nm(n_terms: int=N_TERMS, convention: str='zemax') -> tuple[tuple[int, int], ...]:
    if convention not in ('zemax', 'optiland', 'ua'):
        raise ValueError(f'unknown convention {convention!r}')
    pmax = int(math.isqrt(max(n_terms, 1))) + 2
    by_num: dict[int, tuple[int, int]] = {}
    for n in range(0, 2 * pmax + 1):
        for m in range(-n, n + 1):
            if (n - abs(m)) % 2 == 0:
                by_num[_ua_number(n, m)] = (n, m)
    if convention == 'zemax':
        if n_terms > N_TERMS:
            raise ValueError('the Zemax/CODE V Fringe set has 37 terms')
        table = [by_num[j] for j in range(1, 37)] + [(12, 0)]
    else:
        table = [by_num[j] for j in range(1, n_terms + 1)]
    return tuple(table[:n_terms])

@lru_cache(maxsize=None)
def _radial_coeffs(n: int, m: int) -> tuple[tuple[int, int], ...]:
    out = []
    for k in range((n - m) // 2 + 1):
        c = (-1) ** k * math.factorial(n - k) // (math.factorial(k) * math.factorial((n + m) // 2 - k) * math.factorial((n - m) // 2 - k))
        out.append((n - 2 * k, c))
    return tuple(out)

def zernike_radial(n: int, m: int, rho: Tensor) -> Tensor:
    m = abs(m)
    val = torch.zeros_like(rho)
    for p, c in _radial_coeffs(n, m):
        val = val + c * rho ** p
    return val

def fringe_zernike_eval(rho: Tensor, theta: Tensor, n_terms: int=N_TERMS, convention: str='zemax') -> Tensor:
    table = fringe_nm(n_terms, convention)
    nmax = max((n for n, _ in table))
    pows = [torch.ones_like(rho)]
    for _ in range(nmax):
        pows.append(pows[-1] * rho)
    terms = []
    for n, m in table:
        R = torch.zeros_like(rho)
        for p, c in _radial_coeffs(n, abs(m)):
            R = R + c * pows[p]
        if m > 0:
            R = R * torch.cos(m * theta)
        elif m < 0:
            R = R * torch.sin(-m * theta)
        terms.append(R)
    return torch.stack(terms, 0)

def pupil_grid(n: int, *, device=None, dtype: torch.dtype=torch.float32) -> tuple[Tensor, Tensor]:
    c = (torch.arange(n, dtype=torch.float64) + 0.5) * (2.0 / n) - 1.0
    y, x = torch.meshgrid(c, c, indexing='ij')
    return (x.to(device=device, dtype=dtype), y.to(device=device, dtype=dtype))

def fringe_zernike_basis(n: int, n_terms: int=N_TERMS, *, convention: str='zemax', device=None, dtype: torch.dtype=torch.float32, mask: bool=True) -> Tensor:
    x, y = pupil_grid(n, dtype=torch.float64)
    rho = torch.sqrt(x * x + y * y)
    theta = torch.atan2(y, x)
    basis = fringe_zernike_eval(rho, theta, n_terms, convention)
    if mask:
        basis = basis * (rho <= 1.0)
    return basis.to(device=device, dtype=dtype)

def zernike_to_wavefront(coef: Tensor, basis: Tensor) -> Tensor:
    return torch.tensordot(coef, basis.to(coef.dtype), dims=([-1], [0]))

def _pmul(p: dict, q: dict) -> dict:
    out: dict = {}
    for (a1, b1), c1 in p.items():
        for (a2, b2), c2 in q.items():
            k = (a1 + a2, b1 + b2)
            out[k] = out.get(k, 0) + c1 * c2
    return {k: v for k, v in out.items() if v != 0}

def _xy_power_complex(m: int) -> tuple[dict, dict]:
    re: dict = {}
    im: dict = {}
    for j in range(m + 1):
        c = math.comb(m, j)
        if j % 2 == 0:
            re[m - j, j] = re.get((m - j, j), 0) + c * (-1) ** (j // 2)
        else:
            im[m - j, j] = im.get((m - j, j), 0) + c * (-1) ** ((j - 1) // 2)
    return (re, im)

def _r2_power(p: int) -> dict:
    return {(2 * i, 2 * (p - i)): math.comb(p, i) for i in range(p + 1)}

@lru_cache(maxsize=None)
def monomial_exponents(degree: int) -> tuple[tuple[int, int], ...]:
    return tuple(((a, d - a) for d in range(degree + 1) for a in range(d, -1, -1)))

@lru_cache(maxsize=None)
def fringe_monomial_matrix(n_terms: int=N_TERMS, convention: str='zemax') -> tuple[np.ndarray, int]:
    table = fringe_nm(n_terms, convention)
    D = max((n for n, _ in table))
    mons = monomial_exponents(D)
    pos = {ab: i for i, ab in enumerate(mons)}
    C = np.zeros((n_terms, len(mons)), dtype=np.float64)
    for j, (n, m) in enumerate(table):
        am = abs(m)
        re, im = _xy_power_complex(am)
        ang = {(0, 0): 1} if m == 0 else re if m > 0 else im
        poly: dict = {}
        for p, c in _radial_coeffs(n, am):
            for k, v in _pmul(_r2_power((p - am) // 2), ang).items():
                poly[k] = poly.get(k, 0) + c * v
        for k, v in poly.items():
            if v != 0:
                C[j, pos[k]] = float(v)
    return (C, D)

def monomial_basis(x: Tensor, y: Tensor, degree: int) -> Tensor:
    px = [torch.ones_like(x)]
    py = [torch.ones_like(y)]
    for _ in range(degree):
        px.append(px[-1] * x)
        py.append(py[-1] * y)
    return torch.stack([px[a] * py[b] for a, b in monomial_exponents(degree)], 0)

def fringe_zernike_eval_xy(x: Tensor, y: Tensor, n_terms: int=N_TERMS, convention: str='zemax') -> Tensor:
    C, D = fringe_monomial_matrix(n_terms, convention)
    mono = monomial_basis(x, y, D)
    Ct = torch.as_tensor(C, dtype=x.dtype, device=x.device)
    return torch.tensordot(Ct, mono, dims=([1], [0]))

@lru_cache(maxsize=None)
def _linear_map_tables(degree: int):
    mons = monomial_exponents(degree)
    pos = {ab: i for i, ab in enumerate(mons)}
    rows, cols, coef, e00, e01, e10, e11 = ([], [], [], [], [], [], [])
    for a, b in mons:
        d = a + b
        for j1 in range(a + 1):
            for j2 in range(b + 1):
                rows.append(pos[a, b])
                cols.append(pos[j1 + j2, d - j1 - j2])
                coef.append(math.comb(a, j1) * math.comb(b, j2))
                e00.append(j1)
                e01.append(a - j1)
                e10.append(j2)
                e11.append(b - j2)
    as_t = lambda v: torch.as_tensor(v, dtype=torch.long)
    return (as_t(rows), as_t(cols), torch.as_tensor(coef, dtype=torch.float64), as_t(e00), as_t(e01), as_t(e10), as_t(e11), len(mons))

def linear_map_monomial_coef(coef_n: Tensor, A: Tensor, degree: int) -> Tensor:
    rows, cols, cnt, e00, e01, e10, e11, n_mono = _linear_map_tables(degree)
    dev, dt = (coef_n.device, coef_n.dtype)
    B = coef_n.shape[0]

    def powers(x: Tensor) -> Tensor:
        out = [torch.ones_like(x)]
        for _ in range(degree):
            out.append(out[-1] * x)
        return torch.stack(out, -1)
    A = A.to(dt)
    p00, p01, p10, p11 = (powers(A[:, i, j]) for i, j in ((0, 0), (0, 1), (1, 0), (1, 1)))
    rows, cols, e00, e01, e10, e11 = (t.to(dev) for t in (rows, cols, e00, e01, e10, e11))
    term = cnt.to(device=dev, dtype=dt)[None, :] * p00[:, e00] * p01[:, e01] * p10[:, e10] * p11[:, e11] * coef_n[:, rows]
    return torch.zeros(B, n_mono, dtype=dt, device=dev).index_add(1, cols, term)

@lru_cache(maxsize=None)
def _rotation_pairs(n_terms: int, convention: str):
    table = fringe_nm(n_terms, convention)
    pos = {nm: j for j, nm in enumerate(table)}
    pairs, unpaired = ([], [])
    for j, (n, m) in enumerate(table):
        if m > 0:
            js = pos.get((n, -m))
            if js is None:
                unpaired.append((j, m))
            else:
                pairs.append((j, js, m))
        elif m < 0 and (n, -m) not in pos:
            unpaired.append((j, -m))
    return (tuple(pairs), tuple(unpaired))

def rotate_fringe_coef(coef: Tensor, alpha: Optional[Tensor]=None, *, cos_sin: Optional[tuple[Tensor, Tensor]]=None, convention: str='zemax') -> Tensor:
    if cos_sin is None:
        if alpha is None:
            raise ValueError('give alpha or cos_sin')
        alpha = torch.as_tensor(alpha, dtype=coef.dtype, device=coef.device)
        c1, s1 = (torch.cos(alpha), torch.sin(alpha))
    else:
        c1, s1 = cos_sin
    n_terms = coef.shape[-1]
    pairs, unpaired = _rotation_pairs(n_terms, convention)
    mmax = max([m for _, _, m in pairs] + [m for _, m in unpaired] + [1])
    cm, sm = ({1: c1}, {1: s1})
    for m in range(2, mmax + 1):
        cm[m] = cm[m - 1] * c1 - sm[m - 1] * s1
        sm[m] = sm[m - 1] * c1 + cm[m - 1] * s1
    cols = list(coef.unbind(-1))
    for jc, js, m in pairs:
        a, b = (coef[..., jc], coef[..., js])
        cols[jc] = a * cm[m] - b * sm[m]
        cols[js] = a * sm[m] + b * cm[m]
    for j, m in unpaired:
        cols[j] = coef[..., j] * cm[m]
    shape = torch.broadcast_shapes(coef.shape[:-1], torch.as_tensor(c1).shape)
    cols = [c.expand(shape) for c in cols]
    return torch.stack(cols, -1)

def wavefront_rms(coef: Tensor, n: int=64, convention: str='zemax') -> Tensor:
    basis = fringe_zernike_basis(n, coef.shape[-1], convention=convention, device=coef.device, dtype=coef.dtype, mask=False)
    x, y = pupil_grid(n, device=coef.device, dtype=coef.dtype)
    m = (x * x + y * y <= 1.0).to(coef.dtype)
    W = zernike_to_wavefront(coef, basis)
    npts = m.sum()
    mean = (W * m).sum((-2, -1), keepdim=True) / npts
    return torch.sqrt((((W - mean) * m) ** 2).sum((-2, -1)) / npts)

def strehl_ratio(coef: Tensor, *, n: int=128, pupil_amp: Optional[Union[float, Tensor]]=None, convention: str='zemax') -> Tensor:
    basis = fringe_zernike_basis(n, coef.shape[-1], convention=convention, device=coef.device, dtype=coef.dtype, mask=False)
    x, y = pupil_grid(n, device=coef.device, dtype=coef.dtype)
    rho2 = x * x + y * y
    A = (rho2 <= 1.0).to(coef.dtype)
    if pupil_amp is not None:
        pa = torch.as_tensor(pupil_amp, dtype=coef.dtype, device=coef.device)
        A = A * torch.exp(torch.log(pa.clamp_min(1e-06))[..., None, None] * rho2)
    W = zernike_to_wavefront(coef, basis)
    ph = -2.0 * math.pi * W
    re = (A * torch.cos(ph)).sum((-2, -1))
    im = (A * torch.sin(ph)).sum((-2, -1))
    return (re ** 2 + im ** 2) / A.sum((-2, -1)) ** 2
