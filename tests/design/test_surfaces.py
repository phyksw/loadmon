# -*- coding: utf-8 -*-
"""Sag and slope of every surface type; Forbes Q polynomials against their explicit forms and their definition."""
import numpy as np
import pytest

from lensrestore.design import surfaces as S
from lensrestore.design.model import Surface

R = np.linspace(0.0, 1.25, 26)

CASES = [
    Surface(kind="standard", curvature=0.3, conic=-0.5),
    Surface(kind="standard", curvature=-0.25, conic=1.7),
    Surface(kind="even_asphere", curvature=0.3, conic=-0.5, terms={2: 0.01, 4: -0.02, 6: 0.003, 16: 1e-5, 22: -2e-6}),
    Surface(kind="odd_asphere", curvature=-0.2, conic=0.3, terms={1: 0.001, 2: 0.01, 3: -0.02, 5: 0.003, 8: 1e-4}),
    Surface(kind="extended_asphere", curvature=0.3, conic=-0.5, terms={2: 0.01, 4: -0.02, 80: 0.003}, norm_radius=1.5),
    Surface(kind="extended_odd_asphere", curvature=0.3, conic=-0.5, terms={1: 0.001, 3: -0.02, 7: 0.003}, norm_radius=1.5),
    Surface(kind="qcon", curvature=0.3, conic=-0.5, q_coeffs=[0.01, -0.004, 0.002, 0.001, -3e-4], norm_radius=1.4),
    Surface(kind="qbfs", curvature=0.3, q_coeffs=[0.01, -0.004, 0.002, 0.001, -3e-4], norm_radius=1.4),
]


def test_q_polynomial_self_test():
    """Recurrences against the explicit polynomials m = 0..5, the power expansion of Q-con and the defining
    property of Q-bfs (orthonormal slopes), up to m = 16."""
    res = S.self_test(16)
    print("Q polynomial self test:", {k: f"{v:.1e}" for k, v in res.items()})
    assert res["qcon_vs_direct"] < 1e-11
    assert res["qcon_at_one"] < 1e-12
    assert res["qcon_vs_powers"] < 1e-10
    assert res["qbfs_vs_direct"] < 1e-11
    assert res["qbfs_orthonormal"] < 1e-12


@pytest.mark.parametrize("surface", CASES, ids=lambda s: s.kind)
def test_slope_is_the_derivative_of_the_sag(surface):
    f = S.SagFunction(surface)
    r = R[1:]
    h = 1e-6
    z, dz = f.sag_slope(r)
    num = (f.sag(r + h) - f.sag(r - h)) / (2 * h)
    assert np.all(np.isfinite(z)) and np.max(np.abs(dz - num)) < 5e-9
    assert float(f.sag(np.zeros(1))[0]) == 0.0


def test_plain_types_against_hand_written_formulas():
    r = R
    c, k = 0.3, -0.5
    base = c * r ** 2 / (1 + np.sqrt(1 - (1 + k) * c ** 2 * r ** 2))
    assert np.allclose(S.SagFunction(CASES[0]).sag(r), base, atol=1e-15)
    even = base + 0.01 * r ** 2 - 0.02 * r ** 4 + 0.003 * r ** 6 + 1e-5 * r ** 16 - 2e-6 * r ** 22
    assert np.allclose(S.SagFunction(CASES[2]).sag(r), even, atol=1e-14)
    c2, k2 = -0.2, 0.3
    odd = (c2 * r ** 2 / (1 + np.sqrt(1 - (1 + k2) * c2 ** 2 * r ** 2)) + 0.001 * r + 0.01 * r ** 2 - 0.02 * r ** 3
           + 0.003 * r ** 5 + 1e-4 * r ** 8)
    assert np.allclose(S.SagFunction(CASES[3]).sag(r), odd, atol=1e-14)
    u = r / 1.5
    assert np.allclose(S.SagFunction(CASES[4]).sag(r), base + 0.01 * u ** 2 - 0.02 * u ** 4 + 0.003 * u ** 80, atol=1e-14)
    assert np.allclose(S.SagFunction(CASES[5]).sag(r), base + 0.001 * u - 0.02 * u ** 3 + 0.003 * u ** 7, atol=1e-14)


def test_q_surfaces_against_the_explicit_polynomials():
    r = R
    q = CASES[6].q_coeffs
    c, k, rn = 0.3, -0.5, 1.4
    x = (r / rn) ** 2
    base = c * r ** 2 / (1 + np.sqrt(1 - (1 + k) * c ** 2 * r ** 2))
    qcon = base + x ** 2 * sum(a * S.qcon_direct(m, x) for m, a in enumerate(q))
    assert np.allclose(S.SagFunction(CASES[6]).sag(r), qcon, atol=1e-14)
    root = np.sqrt(1 - c ** 2 * r ** 2)
    qbfs = c * r ** 2 / (1 + root) + x * (1 - x) / root * sum(a * S.qbfs_direct(m, x) for m, a in enumerate(q))
    assert np.allclose(S.SagFunction(CASES[7]).sag(r), qbfs, atol=1e-14)


def test_qcon_equals_its_even_asphere_form():
    s = CASES[6]
    terms = S.qcon_to_power_terms(s.q_coeffs, s.norm_radius)
    assert sorted(terms) == [4, 6, 8, 10, 12]
    even = Surface(kind="even_asphere", curvature=s.curvature, conic=s.conic, terms=terms)
    za, da = S.SagFunction(s).sag_slope(R)
    zb, db = S.SagFunction(even).sag_slope(R)
    assert np.max(np.abs(za - zb)) < 1e-14 and np.max(np.abs(da - db)) < 1e-13


def test_vertex_curvature_and_domain():
    for s in CASES:
        f = S.SagFunction(s)
        if f.has_cone_term:
            continue
        h = 1e-3
        num = 2 * float(f.sag(np.array([h]))[0]) / h ** 2
        assert abs(f.vertex_curvature - num) < 1e-5, s.kind
    f = S.SagFunction(Surface(kind="standard", curvature=1.0, conic=0.0))
    assert f.r_domain == pytest.approx(1.0) and np.isnan(f.sag(np.array([1.5]))[0])
    assert S.SagFunction(Surface(kind="standard", curvature=1.0, conic=-1.0)).r_domain == np.inf
    assert S.SagFunction(Surface(kind="qbfs", curvature=0.2)).closed_form            # no terms: a sphere
    assert S.SagFunction(Surface(kind="odd_asphere", terms={1: 0.01})).has_cone_term
