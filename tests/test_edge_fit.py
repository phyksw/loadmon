# -*- coding: utf-8 -*-
"""Node filters fitted on the restored edge: the filter of a node gives the target lens's edge as far as the slim lens recorded it and
leaves no ripple a few pixels away from the edge; a flat stays a flat; the two devices and neighbouring views agree."""
import numpy as np
import pytest

from lensrestore.engine.restoration import standard_settings as PS
from lensrestore.engine.restoration.v1 import edge_fit as EF, validate_config

R, N = 8, 48                                       # a small kernel keeps the tests quick
OPT = EF.options({"rays": 16, "node_step": 4, "device": "cpu"})


def gauss(sigma_px, n=1):
    """ray transfers (n, ray, f) of a round Gaussian blur followed by the pixel"""
    th, f, _end = EF.ray_plane(OPT)
    pixel = np.sinc(f[None] * np.cos(th)[:, None]) * np.sinc(f[None] * np.sin(th)[:, None])
    return np.repeat((np.exp(-2 * (np.pi * sigma_px * f) ** 2)[None] * pixel)[None], n, 0).astype(complex)


def response(k, f, angle=0.0):
    """the filter's response at a frequency along one direction"""
    y, x = np.mgrid[-R:R + 1, -R:R + 1]
    return complex((k * np.exp(-2j * np.pi * f * (x * np.cos(angle) + y * np.sin(angle)))).sum())


def edge_error(k, hs, ht):
    """what is left of the edge error along the first ray (per cent of the step) on positions from the middle of the edge"""
    _th, f, end = EF.ray_plane(OPT)
    d = np.array([response(k, v) for v in f]) * hs[0, 0] * end - ht[0, 0] * end
    t = np.arange(-30.0, 30.01, 0.5)
    return t, 100 * np.real((-1j * np.exp(2j * np.pi * t[:, None] * f[None]) * (2 * EF.DF / (2 * np.pi * f))[None]) @ d)


def test_equal_lenses_need_no_filter():
    h = gauss(0.5)
    k, _ = EF.Problem(R, N, OPT).solve(h, h)
    assert k[0].sum() == pytest.approx(1.0, abs=1e-9)
    assert max(abs(response(k[0], f) - 1.0) for f in (0.05, 0.1, 0.2, 0.3)) < 5e-3


def test_the_edge_gets_sharper_and_ends_without_ripple():
    hs, ht = gauss(1.1), gauss(0.6)
    k, steps = EF.Problem(R, N, OPT).solve(hs, ht)
    assert steps < 200
    _th, f, _ = EF.ray_plane(OPT)
    at = lambda h, v: float(np.interp(v, f, h[0, 0].real))                         # noqa: E731
    kept = abs(response(k[0], 0.12)) * at(hs, 0.12) / at(ht, 0.12)
    assert 0.93 < kept < 1.05 and at(hs, 0.12) / at(ht, 0.12) < 0.85                # most of the lost contrast is back
    t, e = edge_error(k[0], hs, ht)
    wiener = [np.conj(a) * b / (abs(a) ** 2 + 0.02 * abs(b) ** 2) for a, b in ((at(hs, v), at(ht, v)) for v in f)]
    d = np.array(wiener) / wiener[0] * hs[0, 0] - ht[0, 0]
    ew = 100 * np.real((-1j * np.exp(2j * np.pi * t[:, None] * f[None]) * (2 * EF.DF / (2 * np.pi * f))[None]) @ d)
    far = np.abs(t) >= 9
    assert np.abs(e[far]).max() < 0.15 and np.abs(e[far]).max() < np.abs(ew[far]).max()


def fold_of(scale, sigma_px=0.6):
    """folded power on the rays for a slim image sampled ``scale`` slim pixels per target pixel"""
    th, f, _ = EF.ray_plane(OPT)
    fx, fy = (f[None] * np.cos(th)[:, None]).ravel(), (f[None] * np.sin(th)[:, None]).ravel()
    look = lambda px, py: np.exp(-2 * (np.pi * sigma_px * scale) ** 2 * (px ** 2 + py ** 2)) * np.sinc(px) * np.sinc(py)          # noqa: E731
    P = EF.folded(look, fx[None] / scale, fy[None] / scale, fx, fy, np.eye(2)[None] * scale, 2 * R + 1.0)
    return P.reshape(1, len(th), len(f)), f


def test_detail_folded_by_the_slim_sensor_is_not_sharpened():
    same, f = fold_of(1.0)
    assert np.abs(same).max() < 1e-12                                                # equal pixel grids: the target folds the same detail
    P, f = fold_of(0.88)
    at = lambda v: float(np.interp(v, f, P[0, 0]))                                   # noqa: E731
    assert at(0.1) < 1e-4 < at(0.3) < at(0.45) and at(0.55) == 0.0
    pr, hs, ht = EF.Problem(R, N, OPT), gauss(0.8), gauss(0.45)
    (a, _), (b, _) = pr.solve(hs, ht), pr.solve(hs, ht, P)
    assert abs(response(b[0], 0.46)) < 0.8 * abs(response(a[0], 0.46))               # near the pixel limit the folded detail stays low
    assert abs(response(b[0], 0.12)) > 0.97 * abs(response(a[0], 0.12))              # and the detail below it keeps its gain


def test_a_wrong_pattern_costs_more_than_a_lost_one():
    """a slim transfer whose phase turns quickly past 0.25: a short kernel cannot follow it there, and the costlier a pattern out of
    phase is, the less of it is left"""
    _th, f, end = EF.ray_plane(OPT)
    turn = np.exp(1j * 2.5 * np.clip((f - 0.2) / 0.15, 0, 1) ** 2)
    hs, ht = gauss(1.1) * turn[None, None], gauss(0.6)
    left = []
    for w in (1.0, 20.0):
        k, _ = EF.Problem(R, N, dict(OPT, wrong=w)).solve(hs, ht)
        rho = np.array([response(k[0], v) for v in f]) * hs[0, 0] / ht[0, 0]
        left.append(float(np.sqrt(np.mean(rho.imag[(f > 0.25) & (f < 0.4)] ** 2))))
    assert left[1] < 0.8 * left[0]


def test_nodes_between_the_solved_ones_are_linear_and_flats_stay_flat():
    iy, ix = EF.knots(9, 4), EF.knots(6, 4)
    assert iy.tolist() == [0, 4, 8] and ix.tolist() == [0, 4, 5]
    assert EF.knots(9, 4, first=3).tolist() == [0, 1, 5, 8]                          # counted from the corner of the sensor
    sig = 0.8 + 0.05 * np.arange(len(iy) * len(ix))
    hs = np.concatenate([gauss(s) for s in sig])
    T = EF.node_filters(hs, gauss(0.6, len(sig)), iy, ix, 9, 6, R, N, OPT)
    assert T.shape == (9, 6, N, N // 2 + 1) and T.dtype == np.complex64
    assert np.abs(T[:, :, 0, 0] - 1.0).max() < 1e-6
    assert np.abs(T[2, 4] - 0.5 * (T[0, 4] + T[4, 4])).max() < 1e-5


def test_the_devices_agree():
    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available():
        pytest.skip("no graphics card")
    hs, ht = np.concatenate([gauss(0.9), gauss(1.2)]), gauss(0.6, 2)
    a, _ = EF.Problem(R, N, OPT).solve(hs, ht)
    b, _ = EF.Problem(R, N, dict(OPT, device="cuda")).solve(hs, ht)
    assert np.abs(a - b).max() < 1e-6


@pytest.mark.parametrize("bad", [0.02, {"lam": 0}, {"weight": -1}, {"rays": 4}, {"wrong": 0.5}, {"device": "tpu"}, {"window": 3}])
def test_a_wrong_option_is_refused(bad):
    with pytest.raises(ValueError):
        validate_config({"edge_fit": bad})


def test_the_edge_settings_are_one_rule_for_every_pair():
    conf, info = PS.edge_conf(0.12)
    assert info["strength"] == "edge" and "nsr_map" not in conf and "nsr_rel" not in conf
    opt = EF.options(validate_config({k: v for k, v in conf.items() if k != "model"})["edge_fit"])
    assert {k: v for k, v in opt.items() if k != "device"} == {k: v for k, v in EF.DEFAULT.items() if k != "device"}
    assert EF.options(None) is None and EF.options(False) is None and validate_config({})["edge_fit"] is None
