# -*- coding: utf-8 -*-
"""Side-lobe clamp: lobes beside a step edge are cut, thin lines, dots and texture are left alone."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lensrestore import sidelobe  # noqa: E402


def edge_with_lobes(n=96, amp=0.02, angle_deg=5.0):
    """a slanted step from 0.2 to 0.8 with a narrow bump right beside it on both sides (what a band-limited sharpening leaves:
    over on the bright side, under on the dark side, about 2 px from the edge)"""
    y, x = np.mgrid[0:n, 0:n].astype(float)
    a = np.radians(angle_deg)
    d = (x - n / 2) * np.cos(a) + (y - n / 2) * np.sin(a)                   # signed distance from the edge [px]
    step = 0.2 + 0.6 / (1.0 + np.exp(-d / 0.5))
    ripple = amp * 0.6 * np.sign(d) * np.exp(-((np.abs(d) - 2.5) / 0.9) ** 2)
    return step, step + ripple, d


def test_lobes_beside_a_step_are_cut():
    clean, rip, d = edge_with_lobes()
    out = sidelobe.clamp(rip)
    inner = np.zeros(d.shape, bool)
    inner[12:-12, 12:-12] = True

    def spill(a):                                                            # above the bright level and below the dark level, % of the step
        return 100 * max(float((a[inner] - 0.8).max()), float((0.2 - a[inner]).max())) / 0.6
    before, after = spill(rip), spill(out)
    assert before > 1.0 and after < 0.4, (before, after)
    core = np.abs(d) < 1.0                                                   # the edge itself keeps its place and slope
    assert np.abs(out - rip)[core & inner].max() < 0.01 * 0.6


def test_line_dot_and_texture_are_left_alone():
    n = 96
    flat = np.full((n, n), 0.8)
    line = flat.copy()
    line[:, 47:49] = 0.3                                                     # a thin dark line
    dot = flat.copy()
    yy, xx = np.mgrid[0:n, 0:n]
    dot[(yy - 48) ** 2 + (xx - 48) ** 2 <= 2.0 ** 2] = 0.3                   # a small dark dot
    for img in (line, dot):
        out = sidelobe.clamp(img)
        assert np.abs(out - img).max() < 1e-9
    tex = 0.5 + 0.1 * np.random.default_rng(1).standard_normal((n, n))
    out = sidelobe.clamp(tex)
    assert np.sqrt(np.mean((out - tex) ** 2)) < 0.02 * tex.std()


def test_colour_planes_and_shapes():
    _, rip, _ = edge_with_lobes(64)
    rgb = np.stack([rip, rip * 0.9, rip * 1.1])
    out = sidelobe.clamp(rgb)
    assert out.shape == rgb.shape
    assert np.allclose(out[0], sidelobe.clamp(rip))
