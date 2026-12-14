# -*- coding: utf-8 -*-
"""The engine option nsr_rel: the noise term of a node is lam |Ht|^2, so the filter is a Wiener filter on the relative transfer Hs / Ht
and its gain is never above 1 / (2 sqrt lam)."""
import numpy as np
import pytest

from lensrestore.engine.restoration.v1 import transfer as TR, validate_config, windows as WN


def test_the_gain_is_capped_where_the_slim_lens_keeps_little():
    a = np.array([1.0, 0.5, np.sqrt(0.02), 0.01])                 # the part of the target response the slim lens keeps
    Ht = np.full((1, 4), 0.8 + 0.0j)
    Hs = Ht * a
    nsr = WN.rel_nsr({"lam": 0.02}, Ht, np.zeros(4), np.zeros(4), 1)
    gain = np.abs(TR.wiener_transfer(Ht[..., None], Hs[..., None], nsr[..., None], normalise_dc=False))[0, :, 0]
    assert gain == pytest.approx(a / (a ** 2 + 0.02))
    assert gain.max() == pytest.approx(0.5 / np.sqrt(0.02)) and gain[0] == pytest.approx(1 / 1.02)


def test_a_frequency_power_weakens_the_rule_below_f0():
    Ht = np.ones((1, 3))
    fx = np.array([0.0, 0.1, 0.2])
    nsr = WN.rel_nsr({"lam": 0.02, "f0": 0.2, "p": 2.0}, Ht, fx, np.zeros(3), 1)
    assert nsr[0] == pytest.approx([1e-12, 0.005, 0.02], abs=1e-11)
    assert WN.rel_nsr({"lam": 0.02, "f0": 0.2, "p": 2.0}, Ht, 2 * fx, np.zeros(3), 2)[0] == pytest.approx(nsr[0])   # binned view grid


@pytest.mark.parametrize("bad", [{"lam": 0}, {"lam": 0.02, "q": 1}, {"f0": 1.0}, 0.02, {"lam": 0.02, "p": -1}, {"lam": 0.02, "f0": 0}])
def test_a_wrong_rule_is_refused(bad):
    with pytest.raises(ValueError):
        validate_config({"nsr_rel": bad})
