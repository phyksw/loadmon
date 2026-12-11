# -*- coding: utf-8 -*-
"""Sag z(r) and slope dz/dr of rotationally symmetric surfaces (numpy only).

Surface types: sphere / conic, even asphere (any number of terms), odd asphere, extended (normalised) aspheres,
Forbes Q-con and Q-bfs.  The definitions are in ``model.py``.

Q polynomials
-------------
* Q-con:  Qcon_m(x) = P_m^(0,4)(2x - 1) (Jacobi polynomial), evaluated with the three-term Jacobi recurrence
  (stable on 0 <= x <= 1).  ``qcon_direct`` holds the published explicit polynomials m = 0..5 for the self test.
* Q-bfs:  evaluated as in G. W. Forbes, Opt. Express 18, 19700 (2010): the coefficients a_m are changed to the
  basis of the auxiliary polynomials P_m (P_0 = 2, P_1 = 6 - 8x, P_{m+1} = (2 - 4x) P_m - P_{m-1}) with the
  constants f_m, g_m, h_m of that paper (eqs. A.14 - A.16), then the P series is summed with its recurrence.
  ``qbfs_direct`` holds the explicit polynomials m = 0..5; ``self_test`` also checks the defining property
  (orthonormal slopes) numerically.
"""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np

from .model import POLY_KINDS, Surface

_DENSE_MAX_POWER = 64        # above this the polynomial is summed term by term


# ----------------------------------------------------------------------------------------------------------------
# Q polynomials
# ----------------------------------------------------------------------------------------------------------------
def jacobi_04(m_max: int, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """P_m^(0,4)(y) and d/dy for m = 0..m_max.  Returns arrays of shape (m_max + 1,) + y.shape."""
    y = np.asarray(y, dtype=float)
    p = np.zeros((m_max + 1,) + y.shape)
    d = np.zeros_like(p)
    p[0] = 1.0
    if m_max >= 1:
        p[1] = 3.0 * y - 2.0                      # (alpha - beta)/2 + (alpha + beta + 2)/2 y  with alpha, beta = 0, 4
        d[1] = 3.0
    a, b = 0.0, 4.0
    for n in range(2, m_max + 1):
        s = 2.0 * n + a + b
        a1 = 2.0 * n * (n + a + b) * (s - 2.0)
        a2 = (s - 1.0) * (a * a - b * b)
        a3 = (s - 2.0) * (s - 1.0) * s
        a4 = 2.0 * (n + a - 1.0) * (n + b - 1.0) * s
        p[n] = ((a2 + a3 * y) * p[n - 1] - a4 * p[n - 2]) / a1
        d[n] = (a3 * p[n - 1] + (a2 + a3 * y) * d[n - 1] - a4 * d[n - 2]) / a1
    return p, d


def qcon_sum(coeffs: Sequence[float], x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """S(x) = sum_m a_m Qcon_m(x) and dS/dx."""
    x = np.asarray(x, dtype=float)
    if len(coeffs) == 0:
        return np.zeros_like(x), np.zeros_like(x)
    p, d = jacobi_04(len(coeffs) - 1, 2.0 * x - 1.0)
    a = np.asarray(coeffs, dtype=float).reshape((-1,) + (1,) * x.ndim)
    return (a * p).sum(0), 2.0 * (a * d).sum(0)


def qbfs_constants(m_max: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """f_m, g_m, h_m (m = 0..m_max) of Forbes 2010, eqs. (A.14) - (A.16)."""
    n = max(m_max + 1, 2)
    f = np.zeros(n)
    g = np.zeros(n)
    h = np.zeros(n)
    f[0] = 2.0
    f[1] = math.sqrt(19.0) / 2.0
    g[0] = -0.5
    for m in range(2, n):
        h[m - 2] = -m * (m - 1) / (2.0 * f[m - 2])
        g[m - 1] = -(1.0 + g[m - 2] * h[m - 2]) / f[m - 1]
        f[m] = math.sqrt(m * (m + 1) + 3.0 - g[m - 1] ** 2 - h[m - 2] ** 2)
    return f, g, h


def qbfs_to_p_basis(coeffs: Sequence[float]) -> np.ndarray:
    """Coefficients b_m with  sum a_m Qbfs_m = sum b_m P_m  (Forbes 2010, eqs. 3.4 - 3.5)."""
    a = np.asarray(coeffs, dtype=float)
    mm = a.size - 1
    b = np.zeros(a.size)
    if a.size == 0:
        return b
    f, g, h = qbfs_constants(mm + 2)
    b[mm] = a[mm] / f[mm]
    if mm >= 1:
        b[mm - 1] = (a[mm - 1] - g[mm - 1] * b[mm]) / f[mm - 1]
    for m in range(mm - 2, -1, -1):
        b[m] = (a[m] - g[m] * b[m + 1] - h[m] * b[m + 2]) / f[m]
    return b


def qbfs_sum(coeffs: Sequence[float], x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """S(x) = sum_m a_m Qbfs_m(x) and dS/dx."""
    x = np.asarray(x, dtype=float)
    b = qbfs_to_p_basis(coeffs)
    s = np.zeros_like(x)
    ds = np.zeros_like(x)
    if b.size == 0:
        return s, ds
    p0, d0 = np.full_like(x, 2.0), np.zeros_like(x)
    s = s + b[0] * p0
    if b.size == 1:
        return s, ds
    p1, d1 = 6.0 - 8.0 * x, np.full_like(x, -8.0)
    s = s + b[1] * p1
    ds = ds + b[1] * d1
    t = 2.0 - 4.0 * x
    for m in range(2, b.size):
        p2 = t * p1 - p0
        d2 = -4.0 * p1 + t * d1 - d0
        s = s + b[m] * p2
        ds = ds + b[m] * d2
        p0, d0, p1, d1 = p1, d1, p2, d2
    return s, ds


def qcon_direct(m: int, x: np.ndarray) -> np.ndarray:
    """Published explicit Qcon_m(x), m = 0..5 (Forbes, Opt. Express 15, 5218 (2007))."""
    x = np.asarray(x, dtype=float)
    if m == 0:
        return np.ones_like(x)
    if m == 1:
        return -(5.0 - 6.0 * x)
    if m == 2:
        return 15.0 - 14.0 * x * (3.0 - 2.0 * x)
    if m == 3:
        return -(35.0 - 12.0 * x * (14.0 - x * (21.0 - 10.0 * x)))
    if m == 4:
        return 70.0 - 3.0 * x * (168.0 - 5.0 * x * (84.0 - 11.0 * x * (8.0 - 3.0 * x)))
    if m == 5:
        return -(126.0 - x * (1260.0 - 11.0 * x * (420.0 - x * (720.0 - 13.0 * x * (45.0 - 14.0 * x)))))
    raise ValueError("explicit Q-con polynomials are tabulated for m = 0..5")


def qbfs_direct(m: int, x: np.ndarray) -> np.ndarray:
    """Published explicit Qbfs_m(x), m = 0..5 (Forbes, Opt. Express 15, 5218 (2007))."""
    x = np.asarray(x, dtype=float)
    if m == 0:
        return np.ones_like(x)
    if m == 1:
        return (13.0 - 16.0 * x) / math.sqrt(19.0)
    if m == 2:
        return 2.0 * (29.0 - 4.0 * x * (25.0 - 19.0 * x)) / math.sqrt(190.0)
    if m == 3:
        return math.sqrt(2.0 / 2545.0) * (207.0 - 4.0 * x * (315.0 - x * (577.0 - 320.0 * x)))
    if m == 4:
        return (7737.0 - 16.0 * x * (4653.0 - 2.0 * x * (7381.0 - 8.0 * x * (1168.0 - 509.0 * x)))) / (
            3.0 * math.sqrt(131831.0))
    if m == 5:
        return (66657.0 - 32.0 * x * (28338.0 - x * (135325.0 - 8.0 * x * (35884.0 - x * (34661.0 - 12432.0 * x))))) / (
            3.0 * math.sqrt(6632213.0))
    raise ValueError("explicit Q-bfs polynomials are tabulated for m = 0..5")


def qcon_to_power_terms(q_coeffs: Sequence[float], norm_radius: float) -> dict[int, float]:
    """Even-asphere terms ``{power: coefficient of r^power}`` equal to the Q-con departure u^4 sum a_m Qcon_m(u^2).

    Exact change of basis (the Jacobi polynomials are expanded in powers of x with the same recurrence); the
    monomial form loses digits for many terms, which is the reason the Q form exists.
    """
    from numpy.polynomial import polynomial as npoly

    if len(q_coeffs) == 0:
        return {}
    yx = np.array([-1.0, 2.0])                         # y = 2x - 1 as a polynomial in x
    polys = [np.array([1.0])]
    if len(q_coeffs) > 1:
        polys.append(npoly.polysub(3.0 * yx, [2.0]))
    a, b = 0.0, 4.0
    for n in range(2, len(q_coeffs)):
        s = 2.0 * n + a + b
        a1 = 2.0 * n * (n + a + b) * (s - 2.0)
        a2 = (s - 1.0) * (a * a - b * b)
        a3 = (s - 2.0) * (s - 1.0) * s
        a4 = 2.0 * (n + a - 1.0) * (n + b - 1.0) * s
        t = npoly.polymul(npoly.polyadd([a2], a3 * yx), polys[n - 1])
        polys.append(npoly.polysub(t, a4 * polys[n - 2]) / a1)
    total = np.zeros(1)
    for am, pm in zip(q_coeffs, polys):
        total = npoly.polyadd(total, am * pm)
    out: dict[int, float] = {}
    for i, c in enumerate(total):                      # term c x^i u^4 = c u^(2i + 4)
        p = 2 * i + 4
        if c != 0.0:
            out[p] = float(c) / norm_radius ** p
    return out


def self_test(m_max: int = 12) -> dict:
    """Numerical self check of the Q polynomial code.  Returns the largest deviations found:

    ``qcon_vs_direct``   recurrence against the explicit polynomials m = 0..5
    ``qcon_vs_powers``   Q-con sum against its expansion in powers of r (random coefficients, m <= 7)
    ``qcon_at_one``      |Qcon_m(1) - 1|   (normalisation of the basis)
    ``qbfs_vs_direct``   Q-bfs series against the explicit polynomials m = 0..5
    ``qbfs_orthonormal`` deviation of the Gram matrix of the slopes d/du [u^2 (1 - u^2) Qbfs_m(u^2)] from the
                         unit matrix under the weight (2/pi) (1 - u^2)^-1/2  (the definition of the basis)
    """
    x = np.linspace(0.0, 1.0, 201)
    out: dict[str, float] = {}
    p, _ = jacobi_04(max(m_max, 5), 2.0 * x - 1.0)
    out["qcon_vs_direct"] = float(max(np.max(np.abs(p[m] - qcon_direct(m, x)) / (1.0 + np.abs(qcon_direct(m, x))))
                                      for m in range(6)))
    out["qcon_at_one"] = float(np.max(np.abs(p[:, -1] - 1.0)))
    rng = np.random.default_rng(7)
    a = rng.normal(size=8) * 1e-2
    rn = 1.7
    r = np.linspace(0.0, rn, 101)
    u2 = (r / rn) ** 2
    s, _ = qcon_sum(a, u2)
    direct = np.zeros_like(r)
    for pw, c in qcon_to_power_terms(a, rn).items():
        direct = direct + c * r ** pw
    out["qcon_vs_powers"] = float(np.max(np.abs(u2 * u2 * s - direct)))
    dev = 0.0
    for m in range(6):
        e = np.zeros(m + 1)
        e[m] = 1.0
        s, _ = qbfs_sum(e, x)
        ref = qbfs_direct(m, x)
        dev = max(dev, float(np.max(np.abs(s - ref) / (1.0 + np.abs(ref)))))
    out["qbfs_vs_direct"] = dev
    # Gauss-Chebyshev nodes integrate f(u) / sqrt(1 - u^2) over (-1, 1) exactly for polynomials
    k = 4 * (2 * m_max + 6)
    u = np.cos((2.0 * np.arange(1, k + 1) - 1.0) * math.pi / (2.0 * k))
    slopes = []
    for m in range(m_max + 1):
        e = np.zeros(m + 1)
        e[m] = 1.0
        s, ds = qbfs_sum(e, u * u)
        slopes.append((2.0 * u - 4.0 * u ** 3) * s + u * u * (1.0 - u * u) * ds * 2.0 * u)
    sl = np.array(slopes)
    gram = sl @ sl.T / k                               # mean over (-1, 1) with the Chebyshev weight = (2/pi) int_0^1
    out["qbfs_orthonormal"] = float(np.max(np.abs(gram - np.eye(m_max + 1))))
    return out


# ----------------------------------------------------------------------------------------------------------------
# sag of one surface
# ----------------------------------------------------------------------------------------------------------------
class SagFunction:
    """Sag and slope of one ``Surface`` for arrays of r >= 0.  Values outside the domain of the square root of
    the base conic are NaN (the tracer treats that as "no intersection there")."""

    def __init__(self, surface: Surface):
        s = surface
        self.kind = s.kind
        self.c = float(s.curvature)
        self.k = float(s.conic) if s.kind != "qbfs" else 0.0
        self.rn = float(s.norm_radius) if s.norm_radius else 1.0
        self.q = [float(a) for a in s.q_coeffs]
        while self.q and self.q[-1] == 0.0:
            self.q.pop()
        terms = {int(p): float(v) for p, v in s.terms.items() if v != 0.0} if s.kind in POLY_KINDS else {}
        if any(p < 1 for p in terms):
            raise ValueError("polynomial powers must be >= 1")
        self.terms = terms
        self._mode = "none"
        if terms:
            pmax = max(terms)
            if pmax <= _DENSE_MAX_POWER and all(p % 2 == 0 for p in terms):
                self._mode = "even"
                self._b = np.zeros(pmax // 2 + 1)          # coefficient of v^i, v = u^2
                for p, v in terms.items():
                    self._b[p // 2] = v
                self._bd = self._b * np.arange(self._b.size)
            elif pmax <= _DENSE_MAX_POWER:
                self._mode = "dense"
                self._b = np.zeros(pmax + 1)               # coefficient of u^i
                for p, v in terms.items():
                    self._b[p] = v
                self._bd = self._b * np.arange(self._b.size)
            else:
                self._mode = "sparse"
                self._pw = np.array(sorted(terms), dtype=float)
                self._cf = np.array([terms[int(p)] for p in self._pw])
        if self.kind in ("qcon", "qbfs") and not self.q:
            self.kind = "standard"                     # no departure terms: plain conic (qbfs: sphere, k = 0)
        self.closed_form = self.kind == "standard" or (self.kind in POLY_KINDS and not terms)
        #: largest r where the base conic is real (inf if there is no limit)
        q = (1.0 + self.k) * self.c * self.c
        self.r_domain = math.inf if q <= 0.0 else 1.0 / math.sqrt(q)

    # ------------------------------------------------------------------ paraxial
    @property
    def vertex_curvature(self) -> float:
        """d2z/dr2 at the vertex (the curvature paraxial rays see)."""
        c = self.c
        if self.kind in POLY_KINDS:
            return c + 2.0 * self.terms.get(2, 0.0) / self.rn ** 2
        if self.kind == "qbfs" and self.q:
            s0, _ = qbfs_sum(self.q, np.zeros(1))
            return c + 2.0 * float(s0[0]) / self.rn ** 2
        return c

    @property
    def has_cone_term(self) -> bool:
        """A term in r^1 makes the vertex a cone tip (no paraxial meaning)."""
        return self.terms.get(1, 0.0) != 0.0

    # ------------------------------------------------------------------ evaluation
    def _poly(self, r: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Polynomial part and its derivative with respect to r."""
        if self._mode == "none":
            z = np.zeros_like(r)
            return z, z
        u = r / self.rn
        if self._mode == "even":
            v = u * u
            b, bd = self._b, self._bd
            z = np.full_like(r, b[-1])
            dz = np.full_like(r, bd[-1])
            for i in range(b.size - 2, 0, -1):
                z = z * v + b[i]
                dz = dz * v + bd[i]
            return z * v, dz * (2.0 * u / self.rn)       # dz/dv * dv/dr
        if self._mode == "dense":
            b, bd = self._b, self._bd
            z = np.full_like(r, b[-1])
            dz = np.full_like(r, bd[-1])
            for i in range(b.size - 2, 0, -1):
                z = z * u + b[i]
                dz = dz * u + bd[i]
            return z * u, dz / self.rn
        z = np.zeros_like(r)
        dz = np.zeros_like(r)
        for p, c in zip(self._pw, self._cf):
            z = z + c * u ** p
            dz = dz + c * p * u ** (p - 1.0)
        return z, dz / self.rn

    def sag_slope(self, r: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(z, dz/dr) at radial distance ``r`` (array, r >= 0)."""
        r = np.asarray(r, dtype=float)
        c, k = self.c, self.k
        r2 = r * r
        with np.errstate(invalid="ignore", divide="ignore"):
            if c != 0.0:
                root = np.sqrt(1.0 - (1.0 + k) * c * c * r2)
                z = c * r2 / (1.0 + root)
                dz = c * r / root
            else:
                root = np.ones_like(r)
                z = np.zeros_like(r)
                dz = np.zeros_like(r)
            if self.kind in POLY_KINDS:
                pz, pdz = self._poly(r)
                return z + pz, dz + pdz
            if self.kind == "qcon":
                x = r2 / (self.rn * self.rn)
                s, ds = qcon_sum(self.q, x)
                dxdr = 2.0 * r / (self.rn * self.rn)
                return z + x * x * s, dz + (2.0 * x * s + x * x * ds) * dxdr
            if self.kind == "qbfs" and self.q:
                x = r2 / (self.rn * self.rn)
                s, ds = qbfs_sum(self.q, x)
                dxdr = 2.0 * r / (self.rn * self.rn)
                w = x * (1.0 - x)
                dep = w * s / root
                ddep = ((1.0 - 2.0 * x) * s + w * ds) * dxdr / root + w * s * c * c * r / root ** 3
                return z + dep, dz + ddep
            return z, dz

    def sag(self, r: np.ndarray) -> np.ndarray:
        return self.sag_slope(r)[0]

    def slope(self, r: np.ndarray) -> np.ndarray:
        return self.sag_slope(r)[1]
