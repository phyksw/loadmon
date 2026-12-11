# -*- coding: utf-8 -*-
"""Side-lobe clamp: an optional last step of the restoration, without any learned model.

A linear restoration leaves a small bump right beside a sharpened edge and a faint echo a few pixels further out (side lobes),
because the slim lens did not record the finest detail the target lens shows.  Here a value that pokes out of the range its
surroundings take is pulled back to that range, but only

  1. where the surroundings are ONE edge: the gradients of the median-filtered picture within about `sig` pixels point one way
     (in a texture, at a thin line or at a dot the gradients cancel, and nothing is touched), and
  2. where the excess is small against that edge: below `k` times the brightness step nearby (a side lobe, not a feature of its own).

The picture alone is used: no target picture, no lens data, no training.

    out = clamp(restored)          restored: (3, H, W) or (H, W) linear picture"""
import numpy as np

DEFAULTS = {"r_med": 3, "r": 3, "sig": 6.0, "k": 0.06, "margin": 0.003, "soft": 1.5}


def clamp(X, r_med=3, r=3, sig=6.0, k=0.06, margin=0.003, soft=1.5):
    from scipy import ndimage as ndi
    X = np.asarray(X, np.float64)
    planes = X[None] if X.ndim == 2 else X
    out = np.empty_like(planes)
    for c in range(planes.shape[0]):
        x = planes[c]
        m = ndi.median_filter(x, size=2 * r_med + 1, mode="nearest")
        hi = ndi.maximum_filter(m, size=2 * r + 1, mode="nearest")
        lo = ndi.minimum_filter(m, size=2 * r + 1, mode="nearest")
        big = int(round(2 * sig))
        step = ndi.maximum_filter(m, size=2 * big + 1, mode="nearest") - ndi.minimum_filter(m, size=2 * big + 1, mode="nearest")
        gy, gx = np.gradient(m)
        ax, ay = ndi.gaussian_filter(gx, sig, mode="nearest"), ndi.gaussian_filter(gy, sig, mode="nearest")
        am = ndi.gaussian_filter(np.hypot(gx, gy), sig, mode="nearest")
        one_edge = np.clip((np.hypot(ax, ay) / np.maximum(am, 1e-12) - 0.5) / 0.3, 0.0, 1.0)
        excess = np.maximum(x - hi - margin * step, 0.0) - np.maximum(lo - margin * step - x, 0.0)
        small = np.clip((soft * k * step - np.abs(excess)) / np.maximum((soft - 1.0) * k * step, 1e-12), 0.0, 1.0)
        out[c] = x - one_edge * small * excess
    return out[0] if X.ndim == 2 else out
