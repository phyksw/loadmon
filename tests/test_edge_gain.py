# -*- coding: utf-8 -*-
"""The MTF correction read from slanted edges: the square finder, the edge reading, the fit, the factor the OTF tables use and the
lens description file."""
import json
import math

import numpy as np
import pytest
from scipy.special import erf

from lensrestore.engine.estimation.classical import edge_gain as EG
from lensrestore.engine.restoration.v1.transfer import EDGE_GAIN_LOG_LIMITS, edge_gain_factor


def square_window(n=144, side=56.0, angle_deg=5.0, sigma=0.9, S=6):
    """a dark square (ink 0.2, paper 0.8) blurred by a Gaussian of sigma pixels and integrated over unit pixels"""
    yy, xx = (np.mgrid[0:n * S, 0:n * S] + 0.5) / S
    a = math.radians(angle_deg)
    u = (xx - n / 2) * math.cos(a) + (yy - n / 2) * math.sin(a)
    v = -(xx - n / 2) * math.sin(a) + (yy - n / 2) * math.cos(a)
    h = side / 2.0
    k = math.sqrt(2.0) * sigma
    inside = 0.25 * (erf((h - u) / k) + erf((h + u) / k)) * (erf((h - v) / k) + erf((h + v) / k))   # separable box blurred
    fine = 0.8 - 0.6 * inside
    return fine.reshape(n, S, n, S).mean(axis=(1, 3))


def test_the_square_finder_finds_centre_side_and_angle():
    img = square_window(angle_deg=5.0)
    cx, cy, side, phi = EG.find_square(img)
    assert abs(cx - 71.5) < 0.3 and abs(cy - 71.5) < 0.3                       # pixel centres at index + 0.5 of the drawing
    assert abs(side - 56.0) < 1.5
    assert abs(((math.degrees(phi) - 5.0) + 45.0) % 90.0 - 45.0) < 0.5


def test_a_square_cut_by_the_window_or_too_small_is_not_read():
    assert EG.find_square(square_window(side=16.0)) is None                   # a corner mark
    img = square_window()
    assert EG.find_square(img[:, 30:]) is None or EG.find_square(img[:, 30:])[2] > 30   # cut: refused, or the whole square still seen
    assert EG.find_square(np.full((64, 64), 0.5)) is None


def test_the_edges_of_a_blurred_square_read_the_gaussian_mtf(tmp_path):
    sigma = 0.9
    img = square_window(sigma=sigma)
    np.save(tmp_path / "roi_00.npy", np.stack([img] * 3, -1).astype(np.float32))
    (tmp_path / "roi_00.json").write_text(json.dumps({"window": [1000, 800, 1144, 944], "spectral": {"channels": ["R", "G", "B"]}}))
    recs = EG.read_edges(tmp_path, ["R", "G", "B"], np.array([1999.5, 1499.5]), 2500.0)
    assert len(recs) == 12                                                     # four edges in three colours
    f = EG.F_GRID
    exact = np.exp(-2 * (math.pi * sigma * f) ** 2) * np.abs(np.sinc(f))
    for r in recs:
        sel = f <= 0.3
        assert np.max(np.abs(r["mtf"][sel] / exact[sel] - 1.0)) < 0.03
        assert r["cls"] in ("S", "T", "D")


def test_the_fit_recovers_both_cumulants():
    f = EG.F_GRID
    learned = np.exp(-2 * (math.pi * 0.8 * f) ** 2)
    a, b = 0.35, 2.0
    rows = [{"mtf": learned * np.exp(-(a * f ** 2 + b * f ** 4)), "learned": learned}]
    fa, fb, n = EG.fit_one(rows)
    assert abs(fa - a) < 1e-6 and abs(fb - b) < 1e-5 and n == len(f)


def eg_block(a_s=0.0, b_s=0.0, a_t=0.0, b_t=0.0):
    one = lambda v: [[v, v], [v, v], [v, v]]                                   # noqa: E731  (three colours, two rings)
    return {"version": 1, "rings": [0.2, 0.6], "channels": ["R", "G", "B"], "f_max": 0.4,
            "a": {"S": one(a_s), "T": one(a_t)}, "b": {"S": one(b_s), "T": one(b_t)}}


def test_the_factor_is_one_without_a_correction_and_per_local_axis_with_one():
    g = np.linspace(-0.6, 0.6, 13)
    r = np.array([0.0, 0.4, 0.9])
    assert np.allclose(edge_gain_factor(eg_block(), "G", r, g, g), 1.0)
    assert np.allclose(edge_gain_factor(eg_block(0.5), "W", r, g, g), 1.0)          # a colour the block does not know
    fac = edge_gain_factor(eg_block(a_s=0.5), "G", r, g, g)
    assert fac.shape == (3, 13, 13)
    gy0 = 6                                                                          # gy = 0: only the S axis (x) acts
    assert np.allclose(fac[1, gy0, :], np.exp(-0.5 * np.minimum(np.abs(g), 0.4) ** 2))
    assert np.allclose(fac[1, :, 6], 1.0)                                            # gx = 0: the T axis is untouched


def test_the_factor_is_held_beyond_the_band_and_bounded():
    g = np.array([0.4, 0.5, 0.9])
    fac = edge_gain_factor(eg_block(a_t=2.0, b_t=40.0), "B", np.array([0.5]), np.array([0.0]), g)[0, :, 0]
    assert np.allclose(fac, fac[0])                                                  # held at f_max
    assert fac[0] >= math.exp(-EDGE_GAIN_LOG_LIMITS[1]) - 1e-12
    big = edge_gain_factor(eg_block(a_t=-50.0), "B", np.array([0.5]), np.array([0.0]), g)[0, :, 0]
    assert np.all(big <= math.exp(-EDGE_GAIN_LOG_LIMITS[0]) + 1e-12)


def test_the_lens_file_keeps_the_correction_and_leaves_it_out_when_there_is_none():
    from lensrestore.engine.core.lens_state_v2 import PSFFieldV2, OMIT_WHEN_NONE
    assert "edge_gain" in OMIT_WHEN_NONE
    ps = PSFFieldV2(field_r=np.array([0.0, 1.0]), zernike=np.zeros((2, 1, 1, 37)))
    assert ps.edge_gain is None
    ps2 = PSFFieldV2(field_r=np.array([0.0, 1.0]), zernike=np.zeros((2, 1, 1, 37)), edge_gain=eg_block(0.1))
    assert ps2.edge_gain["rings"] == [0.2, 0.6]

