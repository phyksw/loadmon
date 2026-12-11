import math
import numpy as np
PHASES = ((0, 0), (0, 1), (1, 0), (1, 1))
CH = 'RGB'
HALO_LIMIT_PCT = 1.0
RIPPLE_LIMIT = 1.0
SCALES = {'out': {'sigma': 3.0, 'zones': ((6, 12), (12, 24), (24, 64)), 'dark_from': 6, 'margin': 4}, 'phys': {'sigma': 1.5, 'zones': ((3, 6), (6, 12), (12, 32)), 'dark_from': 3, 'margin': 3}}

def bin2(a):
    a = np.asarray(a, np.float64)
    h, w = (a.shape[-2] // 2 * 2, a.shape[-1] // 2 * 2)
    a = a[..., :h, :w]
    return a.reshape(*a.shape[:-2], h // 2, 2, w // 2, 2).mean((-3, -1))

def ls_gain(a, b):
    return (a * b).sum((1, 2)) / np.maximum((a * a).sum((1, 2)), 1e-30)

def halo(x, t):
    from scipy.ndimage import distance_transform_edt
    gy, gx = np.gradient(t)
    gm = np.hypot(gx, gy)
    dist = distance_transform_edt(gm < 0.25 * gm.max())
    lo, hi = (float(np.percentile(t, 1)), float(np.percentile(t, 99)))
    step = hi - lo
    dark = t < 0.5 * (lo + hi)
    inner = np.zeros(t.shape, bool)
    inner[3:-3, 3:-3] = True
    band = inner & (dist >= 1.5) & (dist < 6)
    mb, md = (band & ~dark, band & dark)
    if step < 1e-06 or mb.sum() < 50 or md.sum() < 50:
        return None
    e = x - t
    return {'over_pct': float(100 * np.percentile(e[mb], 99.5) / step), 'under_pct': float(100 * np.percentile(-e[md], 99.5) / step), 'bright_mean_pct': float(100 * e[mb].mean() / step), 'dark_mean_pct': float(100 * e[md].mean() / step)}

def zone_stats(e, t, *, sigma, zones, dark_from, margin):
    from scipy.ndimage import distance_transform_edt, gaussian_filter
    gy, gx = np.gradient(t)
    gm = np.hypot(gx, gy)
    dist = distance_transform_edt(gm < 0.25 * gm.max())
    lo, hi = (float(np.percentile(t, 1)), float(np.percentile(t, 99)))
    step = hi - lo
    dark = t < 0.5 * (lo + hi)
    hp2 = (e - gaussian_filter(e, sigma)) ** 2
    inner = np.zeros(e.shape, bool)
    inner[margin:-margin, margin:-margin] = True
    rms = lambda m: float(100.0 * math.sqrt(np.mean(hp2[m])) / step) if m.sum() > 50 and step > 1e-06 else None
    out = {f'{a_}-{b_}': rms(inner & (dist >= a_) & (dist < b_)) for a_, b_ in zones}
    out['dark'] = rms(inner & dark & (dist >= dark_from))
    return out

def strict(sets):
    res = {'halo': {}, 'ripple': {}, 'ripple_at': {}, 'n_sets': len(sets)}
    for X, T, B in sets:
        g = ls_gain(X, T)
        gb = None if B is None else ls_gain(B, T)
        for c, ch in enumerate(CH):
            x = X[c] * g[c]
            h = halo(x, T[c])
            if h is not None:
                res['halo'][ch] = max(res['halo'].get(ch, 0.0), h['over_pct'], h['under_pct'])
            for sn, sc in SCALES.items():
                zs = zone_stats(x - T[c], T[c], **sc)
                zb = {} if B is None else zone_stats(B[c] * gb[c] - T[c], T[c], **sc)
                for k, v in zs.items():
                    if v is None:
                        continue
                    r = v / max(1.5 * (zb.get(k) or 0.0), 0.1)
                    if r > res['ripple'].get(ch, 0.0):
                        res['ripple'][ch], res['ripple_at'][ch] = (r, f'{sn} {k} {v:.3f}')
    fails = [f'halo {ch} {v:.2f} %' for ch, v in res['halo'].items() if v > HALO_LIMIT_PCT]
    fails += [f'ripple {ch} x{v:.2f} at {res['ripple_at'][ch]}' for ch, v in res['ripple'].items() if v > RIPPLE_LIMIT]
    res['fails'] = fails
    res['verdict'] = '-' if not res['halo'] else 'pass' if not fails else 'FAIL (' + '; '.join(fails) + ')'
    return res

def grid_sets(Xn, Tn, Bn=None):
    return [(bin2(Xn[..., i:, j:]), bin2(Tn[..., i:, j:]), None if Bn is None else bin2(Bn[..., i:, j:])) for i, j in PHASES]
