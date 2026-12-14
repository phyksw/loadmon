import math
import numpy as np
G_STEP, G_MAX, N_TH, BAND = (0.005, 0.5, 36, 0.01)
TAPERS = {'nyquist_taper': [0.7, 1.15], 'kernel_taper': 0.5, 'tile_margin_px': 16}
BASE = {'model': 'v1', 'node_px': 16, 'psf_supersample': 7}
RULE = {'kind': 'ramp', 'L1': 0.7, 'L2': 0.4, 'n1': 0.03, 'wmin': 0.05}
FLOOR = {'D_min': 0.91, 'gate': (0.2, 0.35), 'channels': 'RG'}
EDGE = {'lam': 0.02, 'weight': 100.0, 'start_px': 7.5, 'hp_px': 3.0, 'lens_error': 0.02, 'lens_error_f0': 0.1, 'lens_error_px': 2.0, 'wrong': 5.8, 'fold': True, 'rays': 48, 'node_step': 4}

def compute_response(state, vconf, r_nodes):
    from lensrestore.engine.restoration.v1 import transfer as TR, windows as WN
    z_axis = float(WN._tilt_span(state, 0.0)[0])
    th = np.arange(N_TH) * np.pi / N_TH
    g = np.round(np.arange(0.0, G_MAX + 1e-09, G_STEP), 6)
    gx = (g[None, :] * np.cos(th[:, None])).ravel()
    gy = (g[None, :] * np.sin(th[:, None])).ravel()
    F = len(r_nodes)
    box = np.abs(np.sinc(g))
    C = int(state.n_channels)
    H = np.empty((C, F, N_TH, len(g)), np.float32)
    for c in range(C):
        tab = TR.LocalOTFTable(state, c, r_nodes, g_max=G_MAX * 1.001 + 1e-06, z_axis=z_axis, span=0.0, n_t=1, S=int(vconf['psf_supersample']), half_px=int(vconf['psf_half_px']), n_pupil=int(vconf['n_pupil']))
        if not np.allclose(tab.r_nodes, r_nodes):
            raise RuntimeError('table radii differ from the requested radii')
        o = tab.lookup(r_nodes, np.full(F, z_axis), np.tile(gx, (F, 1)), np.tile(gy, (F, 1)))
        H[c] = (np.abs(o).reshape(F, N_TH, len(g)) * box[None, None, :]).astype(np.float32)
    return {'H': H, 'r': np.asarray(r_nodes, np.float64), 'th': th, 'g': g, 'z_axis': z_axis}

def pair_geometry(ls, lt, n=101):
    from lensrestore.engine.restoration.v1 import remap as RM, transfer as TR
    W, H = (int(ls.sensor.width_px), int(ls.sensor.height_px))
    cx, cy = ((W - 1) / 2.0, (H - 1) / 2.0)
    rho = 0.5 * math.hypot(W, H)
    out = {}
    for name, az in (('diag', math.degrees(math.atan2(H, W))), ('h', 0.0), ('v', 90.0)):
        lim = {'diag': 1.0, 'h': (W / 2.0 - 2) / rho, 'v': (H / 2.0 - 2) / rho}[name]
        rt_nom = np.linspace(0.0, lim, n)
        u = np.array([math.cos(math.radians(az)), math.sin(math.radians(az))])
        v = np.array([-u[1], u[0]])
        q = np.stack([cx + rt_nom * rho * u[0], cy + rt_nom * rho * u[1]], -1)
        rs_, rt_, mr_, mt_ = (np.empty((3, n)) for _ in range(4))
        for c in range(3):
            pk, A = RM.remap_jacobian(ls, lt, c, q)
            rs_[c] = TR.local_frame(ls, pk)['r']
            rt_[c] = TR.local_frame(lt, q)['r']
            d = pk - np.array([ls.geometry.cx_px, ls.geometry.cy_px])
            ns = np.hypot(d[:, 0], d[:, 1])
            us = np.where(ns[:, None] > 1e-09, d / np.maximum(ns, 1e-09)[:, None], u[None, :])
            vs = np.stack([-us[:, 1], us[:, 0]], -1)
            Au = np.einsum('nij,j->ni', A, u)
            Av = np.einsum('nij,j->ni', A, v)
            mr_[c] = (us * Au).sum(-1)
            mt_[c] = (vs * Av).sum(-1)
        for k, val in (('rs', rs_), ('rt', rt_), ('mr', mr_), ('mt', mt_)):
            out['%s_%s' % (k, name)] = val
    return out

def envelope(Hc):
    return np.minimum.accumulate(Hc.min(1), axis=-1)

def crossing(g, e, L):
    below = e < L
    if not below.any():
        return math.inf
    i = int(np.argmax(below))
    if i == 0:
        return 0.0
    h0, h1 = (float(e[i - 1]), float(e[i]))
    return float(g[i - 1] + (h0 - L) / max(h0 - h1, 1e-12) * (g[i] - g[i - 1]))

def q_env(Rs, Rt, geo, c):
    r, g, th = (Rs['r'], Rs['g'], Rs['th'])
    rsc, rtc, mrc, mtc = (np.asarray(geo['%s_diag' % k][c], np.float64) for k in ('rs', 'rt', 'mr', 'mt'))
    o = np.argsort(rsc)
    rt_of, mr_of, mt_of = (np.interp(r, rsc[o], x[o]) for x in (rtc, mrc, mtc))
    Ht, rT = (Rt['H'][c].astype(np.float64), Rt['r'])
    cos_, sin_ = (np.cos(th)[:, None], np.sin(th)[:, None])
    out = np.empty((len(r), len(g)))
    for i in range(len(r)):
        k = int(np.clip(np.searchsorted(rT, rt_of[i]) - 1, 0, len(rT) - 2))
        w = float(np.clip((rt_of[i] - rT[k]) / (rT[k + 1] - rT[k]), 0.0, 1.0))
        Hti = (1 - w) * Ht[k] + w * Ht[k + 1]
        fx, fy = (mt_of[i] * g[None, :] * cos_, mr_of[i] * g[None, :] * sin_)
        fm, tht = (np.hypot(fx, fy), np.mod(np.arctan2(fy, fx), np.pi))
        jt = tht / (np.pi / N_TH)
        j0 = np.floor(jt).astype(np.int64)
        wt = jt - j0
        j0 %= N_TH
        j1 = (j0 + 1) % N_TH
        kg = np.clip(fm / G_STEP, 0.0, len(g) - 1 - 1e-09)
        k0 = np.floor(kg).astype(np.int64)
        wg = kg - k0
        val = (1 - wt) * ((1 - wg) * Hti[j0, k0] + wg * Hti[j0, k0 + 1]) + wt * ((1 - wg) * Hti[j1, k0] + wg * Hti[j1, k0 + 1])
        Q = Rs['H'][c, i].astype(np.float64) / np.maximum(val, 0.001)
        out[i] = np.minimum.accumulate(Q.min(0))
    return out

def ramp_map(R, Rt, geo, rule, n0):
    C, F = (R['H'].shape[0], R['H'].shape[1])
    g1, g2 = (np.full((C, F), math.inf), np.full((C, F), math.inf))
    for c in range(C):
        Env = q_env(R, Rt, geo, c)
        for i in range(F):
            b = crossing(R['g'], Env[i], rule['L2'])
            if not math.isfinite(b):
                continue
            a_ = min(crossing(R['g'], Env[i], rule['L1']), b - rule['wmin'])
            g1[c, i], g2[c, i] = (max(a_, 0.0), max(b, rule['wmin']))
    edges = [round(x, 6) for x in np.arange(0.0, G_MAX + 1e-09, BAND)] + [math.inf]
    mids = np.array([0.5 * (lo + hi) if math.isfinite(hi) else lo + 0.5 * BAND for lo, hi in zip(edges[:-1], edges[1:])])
    vals = np.full((C, F, len(mids)), float(n0))
    for c in range(C):
        for i in range(F):
            if not math.isfinite(g2[c, i]):
                continue
            t = np.clip((mids - g1[c, i]) / max(g2[c, i] - g1[c, i], 1e-09), 0.0, 1.0)
            s = 0.5 * (1.0 - np.cos(np.pi * t))
            vals[c, i] = float(n0) * (float(rule['n1']) / float(n0)) ** s
    return (vals, edges, g1, g2)

def axis_safe(geo):
    g = {k: np.array(v, copy=True) for k, v in geo.items()}
    for nm in ('diag', 'h', 'v'):
        for c in range(g['rt_%s' % nm].shape[0]):
            if abs(float(g['rt_%s' % nm][c][0])) < 0.002 and g['rt_%s' % nm].shape[1] > 1:
                for k in ('mr', 'mt'):
                    g['%s_%s' % (k, nm)][c][0] = g['%s_%s' % (k, nm)][c][1]
    return g

def spec_floor(R, geo, D, f_spec):
    C, F = (R['H'].shape[0], R['H'].shape[1])
    out, gspec = (np.zeros((C, F)), np.zeros((C, F)))
    for c in range(C):
        rsc = np.asarray(geo['rs_diag'][c], np.float64)
        m = np.minimum(np.abs(np.asarray(geo['mr_diag'][c], np.float64)), np.abs(np.asarray(geo['mt_diag'][c], np.float64)))
        o = np.argsort(rsc)
        m_of = np.interp(R['r'], rsc[o], m[o])
        Env = envelope(R['H'][c].astype(np.float64))
        for i in range(F):
            gs = f_spec / max(m_of[i], 0.3)
            e = float(np.interp(gs, R['g'], Env[i]))
            out[c, i] = e * e * (1.0 / D - 1.0)
            gspec[c, i] = gs
    return (out, gspec)

def gated_floor(R, Rt, geo, Dmin, i_lo, i_hi, f_spec):
    fl1, gsp = spec_floor(R, geo, 0.5, f_spec)
    C, F = fl1.shape
    I = np.zeros((C, F))
    for c in range(C):
        Qe = q_env(R, Rt, geo, c)
        EnvT = envelope(Rt['H'][c].astype(np.float64))
        rsc, rtc = (np.asarray(geo['%s_diag' % k][c], np.float64) for k in ('rs', 'rt'))
        o = np.argsort(rsc)
        rt_of = np.interp(R['r'], rsc[o], rtc[o])
        for i in range(F):
            q = float(np.clip(np.interp(2.0 * gsp[c, i], R['g'], Qe[i]), 0.0, 1.0))
            k = int(np.clip(np.searchsorted(Rt['r'], rt_of[i]) - 1, 0, len(Rt['r']) - 2))
            w = float(np.clip((rt_of[i] - Rt['r'][k]) / (Rt['r'][k + 1] - Rt['r'][k]), 0.0, 1.0))
            ht = (1 - w) * float(np.interp(2.0 * f_spec, Rt['g'], EnvT[k])) + w * float(np.interp(2.0 * f_spec, Rt['g'], EnvT[k + 1]))
            I[c, i] = ht * (1.0 - q)
    frac = np.clip((I - i_lo) / (i_hi - i_lo), 0.0, 1.0)
    D = 1.0 - (1.0 - Dmin) * frac
    return (fl1 * (1.0 / D - 1.0), gsp, D, I)

def standard_conf(ls, lt, f_spec, dr=0.02):
    from lensrestore.engine.restoration.v1 import validate_config
    base = dict(BASE)
    base.update(TAPERS)
    vconf = validate_config({k: v for k, v in base.items() if k != 'model'})
    r_nodes = np.round(np.arange(0.0, 1.0 + 1e-09, float(dr)), 6)
    R, Rt = (compute_response(ls, vconf, r_nodes), compute_response(lt, vconf, r_nodes))
    geo = pair_geometry(ls, lt)
    n0 = float(vconf.get('nsr', 0.003))
    vals, edges, g1, g2 = ramp_map(R, Rt, geo, RULE, n0)
    fl, gsp, D, I = gated_floor(R, Rt, axis_safe(geo), FLOOR['D_min'], FLOOR['gate'][0], FLOOR['gate'][1], f_spec)
    keep = np.array([ch in FLOOR['channels'] for ch in 'RGB'][:fl.shape[0]], bool)
    fl = np.where(keep[:, None], fl, 0.0)
    arr = np.maximum(vals, fl[:, :, None])
    conf = dict(base)
    conf['nsr_map'] = {'nsr': arr.tolist(), 'field_r': [float(x) for x in R['r']], 'band_edges': [float(x) for x in edges]}
    fin = np.isfinite(g2)
    info = {'rule': dict(RULE), 'floor': {k: list(v) if isinstance(v, tuple) else v for k, v in FLOOR.items()}, 'f_spec_cy_px': float(f_spec), 'radii_with_ramp_frac_by_channel': [float(fin[c].mean()) for c in range(fin.shape[0])], 'floor_by_channel_min_median_max': [[float(fl[c].min()), float(np.median(fl[c])), float(fl[c].max())] for c in range(fl.shape[0])]}
    return (conf, info)

def edge_conf(f_spec):
    base = dict(BASE)
    base.update(TAPERS)
    conf = dict(base)
    conf['edge_fit'] = dict(EDGE)
    return (conf, {'strength': 'edge', 'edge_fit': dict(EDGE), 'f_spec_cy_px': float(f_spec)})
