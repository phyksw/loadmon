from __future__ import annotations
import hashlib
import json
import math
import os
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.physics.conv import nice_fft_size
from lensrestore.engine.restoration.v1 import edge_fit as EFIT
from lensrestore.engine.restoration.v1 import gain as G
from lensrestore.engine.restoration.v1 import remap as RM
from lensrestore.engine.restoration.v1 import transfer as TR
__all__ = ['ViewLayout', 'ViewPlan', 'view_layout', 'build_view_plan', 'get_view_plan', 'state_fingerprint', 'clear_cache', 'cache_info', 'radial_nodes']
CACHE_BYTES = int(float(os.environ.get('RESTORE_V1_CACHE_MB', '1200')) * 2 ** 20)
_CACHE: 'OrderedDict[tuple, ViewPlan]' = OrderedDict()
_STATS = {'hits': 0, 'misses': 0, 'evictions': 0}

@dataclass
class ViewLayout:
    box: tuple
    b: int
    H: int
    W: int
    ex: np.ndarray
    ey: np.ndarray
    xn: np.ndarray
    yn: np.ndarray
    R: int
    N: int

    @property
    def n_nodes(self) -> int:
        return len(self.ex) * len(self.ey)

def view_layout(box: Sequence[int], b: int, shape_hw: Sequence[int], node_native: float, margin_native: float) -> ViewLayout:
    H, W = (int(shape_hw[0]), int(shape_hw[1]))
    b = int(b)
    s = max(float(node_native) / b, 1.0)
    ncx, ncy = (max(1, int(math.ceil(W / s - 1e-09))), max(1, int(math.ceil(H / s - 1e-09))))
    ex = np.round(np.arange(ncx + 1) * W / ncx).astype(np.int64)
    ey = np.round(np.arange(ncy + 1) * H / ncy).astype(np.int64)
    xn = box[0] - 0.5 + b * ex.astype(np.float64)
    yn = box[1] - 0.5 + b * ey.astype(np.float64)
    R = max(2, int(math.ceil(float(margin_native) / b)))
    cell = int(max(np.max(np.diff(ex)), np.max(np.diff(ey))))
    N = nice_fft_size(max(2 * cell + 2 * R, cell + 3 * R))
    return ViewLayout(tuple((int(v) for v in box)), b, H, W, ex, ey, xn, yn, R, N)

def radial_nodes(r_lo: float, r_hi: float, field_r: Sequence[float], dr_max: float) -> np.ndarray:
    lo, hi = (float(r_lo), float(r_hi))
    if hi - lo < 1e-09:
        return np.array([lo])
    pts = sorted({lo, hi} | {float(f) for f in field_r if lo < f < hi})
    out = [pts[0]]
    for a, bb in zip(pts[:-1], pts[1:]):
        n = int(math.ceil((bb - a) / dr_max - 1e-09))
        for k in range(1, n + 1):
            out.append(a + (bb - a) * k / n)
    r = np.array(out)
    keep = np.concatenate([[True], np.diff(r) > 1e-05])
    return r[keep]

@dataclass
class ViewPlan:
    layout: ViewLayout
    col: np.ndarray
    row: np.ndarray
    ri_s: np.ndarray
    ri_t: np.ndarray
    T: np.ndarray
    info: dict = field(default_factory=dict)
    gnorm: Optional[np.ndarray] = None
    ext: Optional[dict] = None

    @property
    def nbytes(self) -> int:
        return int(self.col.nbytes + self.row.nbytes + self.ri_s.nbytes + self.ri_t.nbytes + self.T.nbytes + (0 if self.gnorm is None else self.gnorm.nbytes) + (0 if self.ext is None else int(self.ext.get('nbytes', 0))))

def _n_t(span_um_at_rmax: float) -> int:
    if span_um_at_rmax < 0.2:
        return 1
    if span_um_at_rmax < 3.0:
        return 3
    return 5

def _tilt_span(state: Any, dz_plane: float) -> tuple[float, float]:
    a, b = state._tilt_row()
    z_axis = float(state.z_um(np.array([state.geometry.cx_px, state.geometry.cy_px]), dz_plane))
    return (z_axis, float(state.pitch_um) * float(state.rho_max_px) * math.hypot(a, b))

def _otf_table(state: Any, c: int, r: np.ndarray, g_max: float, cfg: Mapping, dz_plane: float) -> TR.LocalOTFTable:
    z_axis, span = _tilt_span(state, dz_plane)
    r_lo, r_hi = (float(np.min(r)), float(np.max(r)))
    rn = radial_nodes(r_lo, r_hi, state.psf.field_r, float(cfg['table_dr']))
    return TR.LocalOTFTable(state, c, rn, g_max=g_max * 1.001 + 1e-06, z_axis=z_axis, span=span, n_t=_n_t(span * r_hi), S=int(cfg['psf_supersample']), half_px=int(cfg['psf_half_px']), n_pupil=int(cfg['n_pupil']))

def _node_kint(col: np.ndarray, row: np.ndarray, lay: ViewLayout, g1: np.ndarray, Kd: np.ndarray, nd: int) -> tuple[np.ndarray, np.ndarray]:
    dx = np.rint(np.mod(col, 1.0) * nd).astype(np.int64) % nd
    dy = np.rint(np.mod(row, 1.0) * nd).astype(np.int64) % nd
    ny, nx = (len(lay.ey), len(lay.ex))
    Ex = np.empty((ny, nx, len(g1)), dtype=np.complex128)
    Ey = np.empty_like(Ex)
    for i in range(ny):
        r0 = int(lay.ey[max(i - 1, 0)])
        r1 = int(lay.ey[min(i + 1, ny - 1)])
        r1 = max(r1, r0 + 1)
        for j in range(nx):
            c0 = int(lay.ex[max(j - 1, 0)])
            c1 = int(lay.ex[min(j + 1, nx - 1)])
            c1 = max(c1, c0 + 1)
            hx = np.bincount(dx[r0:r1, c0:c1].ravel(), minlength=nd).astype(np.float64)
            hy = np.bincount(dy[r0:r1, c0:c1].ravel(), minlength=nd).astype(np.float64)
            Ex[i, j] = hx / hx.sum() @ Kd
            Ey[i, j] = hy / hy.sum() @ Kd
    return (Ex, Ey)

def _interp_complex(x: np.ndarray, xp: np.ndarray, fp: np.ndarray) -> np.ndarray:
    return np.interp(x, xp, fp.real) + 1j * np.interp(x, xp, fp.imag)
_FIX_PLAN_KEYS = ('nyquist_taper', 'kernel_taper', 'tile_margin_auto_px', 'kernel_spill_limit', 'edge_context')

def _fix_on(cfg: Mapping) -> bool:
    return any((cfg.get(k) is not None and cfg.get(k) is not False for k in _FIX_PLAN_KEYS))

def build_view_plan(ls: Any, lt: Any, box: Sequence[int], b: int, shape_hw: Sequence[int], cfg: Mapping, nsr_map: Optional[dict]=None, log=None) -> ViewPlan:
    t_all = time.perf_counter()
    H, W = (int(shape_hw[0]), int(shape_hw[1]))
    b = int(b)
    preview = b > 1
    node_native = float(cfg['preview_node_px'] if preview else cfg['node_px'])
    margin_native = float(cfg['preview_tile_margin_px'] if preview else cfg['tile_margin_px'])
    lay = view_layout(box, b, (H, W), node_native, margin_native)
    grid_px = float(cfg['preview_remap_grid_px'] if preview else cfg['remap_grid_px'])
    dz_plane = 0.0
    C = lt.n_channels
    xs, ys = RM.view_pixel_coords(box, b, (H, W))
    col = np.empty((C, H, W), np.float32)
    row = np.empty((C, H, W), np.float32)
    ri_s = np.empty((C, H, W), np.float32)
    ri_t = np.empty((C, H, W), np.float32)
    N, R = (lay.N, lay.R)
    fy = np.fft.fftfreq(N)
    fx = np.fft.rfftfreq(N)
    FY, FX = np.meshgrid(fy, fx, indexing='ij')
    FXf, FYf = (FX.ravel(), FY.ravel())
    Q = FXf.size
    nyn, nxn = (len(lay.ey), len(lay.ex))
    T = np.empty((C, nyn, nxn, N, N // 2 + 1), np.complex64)
    XN, YN = np.meshgrid(lay.xn, lay.yn)
    qn = np.stack([XN.ravel(), YN.ravel()], -1)
    nd = 128
    g1 = np.linspace(-2.0, 2.0, 801)
    Kd = RM.interp_response(np.arange(nd)[:, None] / nd, g1[None, :])
    timing = {'remap': 0.0, 'ri': 0.0, 'tables': 0.0, 'nodes': 0.0}
    info: dict = {'box': list(lay.box), 'bin': b, 'shape': [H, W], 'node_grid': [nyn, nxn], 'n_nodes': lay.n_nodes, 'node_spacing_native': [float(np.max(np.diff(lay.yn))), float(np.max(np.diff(lay.xn)))], 'tile': {'N': N, 'R_view_px': R}, 'channels': {}}
    fx = None
    if _fix_on(cfg):
        from lensrestore.engine.restoration.v1 import fixes as FX
        fx = FX.PlanFix(cfg, N, R, b, (nyn, nxn))
    efit = EFIT.options(cfg.get('edge_fit')) if b == 1 else None
    if efit is not None:
        eth, ef_, _ = EFIT.ray_plane(efit)
        eFX, eFY = ((ef_[None] * np.cos(eth)[:, None]).ravel(), (ef_[None] * np.sin(eth)[:, None]).ravel())
        iy, ix = (EFIT.knots(n_, efit['node_step'], int(round(float(box[k_]) / node_native))) for n_, k_ in ((nyn, 1), (nxn, 0)))
        kn = (iy[:, None] * nxn + ix[None]).ravel()
    for c in range(C):
        ci: dict = {}
        t0 = time.perf_counter()
        px, py, st = RM.remap_positions(ls, lt, c, xs, ys, dz_um=dz_plane, grid_px=grid_px, return_stats=True)
        cc, rr = RM.native_to_index(px, py, box, b)
        col[c], row[c] = (cc, rr)
        shift = np.hypot(px - xs[None, :], py - ys[:, None])
        ci['remap'] = {'shift_px_max': float(shift.max()), 'shift_px_mean': float(shift.mean()), 'source_outside_view_frac': float(np.mean((cc < 0) | (cc > W - 1) | (rr < 0) | (rr > H - 1))), **st}
        timing['remap'] += time.perf_counter() - t0
        t0 = time.perf_counter()
        a, fa = G.ri_view(ls, c, box, b, (H, W))
        bt, fb = G.ri_view(lt, c, box, b, (H, W))
        ri_s[c], ri_t[c] = (a, bt)
        ci['ri'] = {'slim_beyond_obs_frac': fa, 'target_beyond_obs_frac': fb, 'slim_min': float(a.min()), 'target_min': float(bt.min()), 'gain_max': float((bt / np.maximum(a, 1e-12)).max())}
        timing['ri'] += time.perf_counter() - t0
        t0 = time.perf_counter()
        pk, A = RM.remap_jacobian(ls, lt, c, qn, dz_um=dz_plane)
        loc_t = TR.local_frame(lt, qn, dz_plane)
        loc_s = TR.local_frame(ls, pk, dz_plane)
        AiT = np.linalg.inv(A).transpose(0, 2, 1)
        gpx = AiT[:, 0, 0, None] * FXf[None] + AiT[:, 0, 1, None] * FYf[None]
        gpy = AiT[:, 1, 0, None] * FXf[None] + AiT[:, 1, 1, None] * FYf[None]
        gtx = (loc_t['ca'][:, None] * FXf[None] + loc_t['sa'][:, None] * FYf[None]) / b
        gty = (-loc_t['sa'][:, None] * FXf[None] + loc_t['ca'][:, None] * FYf[None]) / b
        gsx = (loc_s['ca'][:, None] * gpx + loc_s['sa'][:, None] * gpy) / b
        gsy = (-loc_s['sa'][:, None] * gpx + loc_s['ca'][:, None] * gpy) / b
        sv = np.linalg.svd(A, compute_uv=False)
        ci['jacobian'] = {'sv_min': float(sv.min()), 'sv_max': float(sv.max())}
        timing['nodes'] += time.perf_counter() - t0
        t0 = time.perf_counter()
        if efit is not None:
            loc_t, loc_s = ({k: v[kn] if isinstance(v, np.ndarray) and v.ndim and (len(v) == len(qn)) else v for k, v in d.items()} for d in (loc_t, loc_s))
            Ak = AiT[kn]
            gpx = Ak[:, 0, 0, None] * eFX[None] + Ak[:, 0, 1, None] * eFY[None]
            gpy = Ak[:, 1, 0, None] * eFX[None] + Ak[:, 1, 1, None] * eFY[None]
            gtx = (loc_t['ca'][:, None] * eFX[None] + loc_t['sa'][:, None] * eFY[None]) / b
            gty = (-loc_t['sa'][:, None] * eFX[None] + loc_t['ca'][:, None] * eFY[None]) / b
            gsx = (loc_s['ca'][:, None] * gpx + loc_s['sa'][:, None] * gpy) / b
            gsy = (-loc_s['sa'][:, None] * gpx + loc_s['ca'][:, None] * gpy) / b
        tab_t = _otf_table(lt, c, loc_t['r'], float(np.sqrt(gtx ** 2 + gty ** 2).max()), cfg, dz_plane)
        tab_s = _otf_table(ls, c, loc_s['r'], float(np.sqrt(gsx ** 2 + gsy ** 2).max()), cfg, dz_plane)
        ci['tables'] = {'target': {'n_r': tab_t.n_r, 'n_t': tab_t.n_t, 'K': tab_t.K, 'mb': tab_t.nbytes / 2 ** 20, 'lost_frac_max': float(np.max(tab_t.lost_frac))}, 'slim': {'n_r': tab_s.n_r, 'n_t': tab_s.n_t, 'K': tab_s.K, 'mb': tab_s.nbytes / 2 ** 20, 'lost_frac_max': float(np.max(tab_s.lost_frac))}}
        timing['tables'] += time.perf_counter() - t0
        t0 = time.perf_counter()
        Ex, Ey = _node_kint(col[c], row[c], lay, g1, Kd, nd)
        Ex, Ey = (Ex.reshape(-1, len(g1)), Ey.reshape(-1, len(g1)))
        sinc_t = (np.sinc(FXf) * np.sinc(FYf)).astype(np.float64)
        lam_c = float(np.sum(ls.spectral['wavelengths_um'][c] * ls.spectral['weights'][c]))
        kmax_spill = 0.0
        Tc = T[c].reshape(-1, N, N // 2 + 1)
        chunk = max(1, int(600000 // max(Q, 1)))
        if fx is not None:
            fx.begin_channel()
        if efit is not None:
            sh = (len(eth), len(ef_))
            hs_k, ht_k = (np.empty((len(kn),) + sh, np.complex128) for _ in range(2))
            fold = np.zeros((len(kn),) + sh) if efit['fold'] else None
            f_top = float(np.sqrt(gsx ** 2 + gsy ** 2).max())
            e_sinc = np.sinc(eFX) * np.sinc(eFY)
            for n0 in range(0, len(kn), 32):
                o = slice(n0, min(len(kn), n0 + 32))
                ht_k[o] = (tab_t.lookup(loc_t['r'][o], loc_t['dz'][o], gtx[o], gty[o]) * e_sinc[None]).reshape((-1,) + sh)
                kint = np.stack([_interp_complex(gpx[k], g1, Ex[kn[k]]) * _interp_complex(gpy[k], g1, Ey[kn[k]]) for k in range(o.start, o.stop)])
                hs_k[o] = (tab_s.lookup(loc_s['r'][o], loc_s['dz'][o], gsx[o], gsy[o]) * (np.sinc(gpx[o]) * np.sinc(gpy[o])) * kint).reshape((-1,) + sh)

                def optics(qx: np.ndarray, qy: np.ndarray) -> np.ndarray:
                    u, v = ((loc_s['ca'][o][:, None] * qx + loc_s['sa'][o][:, None] * qy) / b, (-loc_s['sa'][o][:, None] * qx + loc_s['ca'][o][:, None] * qy) / b)
                    ok = np.hypot(u, v) <= f_top
                    return np.where(ok, tab_s.lookup(loc_s['r'][o], loc_s['dz'][o], np.where(ok, u, 0.0), np.where(ok, v, 0.0)), 0.0) * np.sinc(qx) * np.sinc(qy)
                if fold is not None:
                    fold[o] = EFIT.folded(optics, gpx[o], gpy[o], eFX, eFY, A[kn][o], 2.0 * R + 1.0).reshape((-1,) + sh)
            ei: dict = {}
            Tc[:] = EFIT.node_filters(hs_k, ht_k, iy, ix, nyn, nxn, R, N, efit, b, info=ei, fold=fold).reshape(Tc.shape)
            ci['edge_fit'] = ei
            if fx is not None:
                fx.record(Tc)
        for n0 in range(0, len(qn) if efit is None else 0, chunk):
            sl = slice(n0, min(len(qn), n0 + chunk))
            Ht = tab_t.lookup(loc_t['r'][sl], loc_t['dz'][sl], gtx[sl], gty[sl]) * sinc_t[None]
            Hso = tab_s.lookup(loc_s['r'][sl], loc_s['dz'][sl], gsx[sl], gsy[sl])
            kx = np.stack([_interp_complex(gpx[k], g1, Ex[k]) for k in range(sl.start, sl.stop)])
            ky = np.stack([_interp_complex(gpy[k], g1, Ey[k]) for k in range(sl.start, sl.stop)])
            kint = kx * ky
            Hs = Hso * (np.sinc(gpx[sl]) * np.sinc(gpy[sl])) * kint
            if cfg.get('nsr_rel'):
                nsr = rel_nsr(cfg['nsr_rel'], Ht, FXf, FYf, b)
            else:
                nsr = np.stack([TR.nsr_values(float(cfg['nsr']), nsr_map, c, float(loc_s['r'][k]), np.hypot(gpx[k], gpy[k]) / b) for k in range(sl.start, sl.stop)])
            if cfg.get('alias_nsr'):
                nsr = nsr + np.stack([TR.alias_nsr(FXf, FYf, A[k], np.abs(kint[k - sl.start]) ** 2, b=b, lam_um=lam_c, fno=float(ls.psf.fno), pitch_um=float(ls.pitch_um)) for k in range(sl.start, sl.stop)])
            Tk = TR.wiener_transfer(Ht.reshape(-1, N, N // 2 + 1), Hs.reshape(-1, N, N // 2 + 1), nsr.reshape(-1, N, N // 2 + 1))
            if fx is not None:
                Tk = fx.node_transfers(Tk, sl, gpx[sl], gpy[sl])
            Tc[sl] = Tk.astype(np.complex64)
        T[c] = Tc.reshape(nyn, nxn, N, N // 2 + 1)
        sample = Tc[::max(1, len(Tc) // 64)]
        kmax_spill = TR.kernel_spill(sample, R, N)
        ci['transfer'] = {'abs_max': float(np.abs(Tc).max()), 'kernel_spill_max': kmax_spill}
        if fx is not None:
            ci['transfer']['fix'] = fx.channel_info()
        timing['nodes'] += time.perf_counter() - t0
        info['channels'][lt.channels[c]] = ci
        del tab_t, tab_s
    info['timing_s'] = {k: round(v, 3) for k, v in timing.items()}
    info['timing_s']['total'] = round(time.perf_counter() - t_all, 3)
    if fx is not None:
        info['fix'] = fx.summary()
    plan = ViewPlan(lay, col, row, ri_s, ri_t, T, info)
    info['mb'] = round(plan.nbytes / 2 ** 20, 2)
    if log:
        log(f'[restore_v1] plan {list(lay.box)} bin {b}: {lay.n_nodes} nodes, N {N}, {info['timing_s']['total']:.1f} s')
    return plan

def state_fingerprint(state: Any) -> str:
    d = state.to_dict()
    return hashlib.sha1(json.dumps(d, sort_keys=True, default=str).encode('utf-8')).hexdigest()

def rel_nsr(rel: Mapping, Ht: np.ndarray, FXf: np.ndarray, FYf: np.ndarray, b: int) -> np.ndarray:
    w = float(rel['lam'])
    p = float(rel.get('p', 0.0))
    if p:
        w = w * (np.hypot(FXf, FYf) / float(b) / float(rel.get('f0', 1.0))) ** p
    return w * np.abs(Ht) ** 2 + 1e-12

def _cfg_key(cfg: Mapping, nsr_map: Optional[dict]) -> tuple:
    keys = ('node_px', 'preview_node_px', 'nsr', 'alias_nsr', 'psf_half_px', 'psf_supersample', 'n_pupil', 'tile_margin_px', 'preview_tile_margin_px', 'remap_grid_px', 'preview_remap_grid_px', 'table_dr')
    nm = None
    if nsr_map is not None:
        h = hashlib.sha1()
        for k in ('nsr', 'field_r', 'band_edges'):
            h.update(np.ascontiguousarray(nsr_map[k], dtype=np.float64).tobytes())
        nm = h.hexdigest()
    base = tuple((str(cfg.get(k)) for k in keys)) + (nm,)
    base += tuple((f'{k}={cfg.get(k)}' for k in ('nsr_rel', 'edge_fit') if cfg.get(k) is not None))
    if _fix_on(cfg):
        base += tuple((f'{k}={cfg.get(k)}' for k in _FIX_PLAN_KEYS + ('tile_margin_auto_spill',)))
    return base

def get_view_plan(ls: Any, lt: Any, fp_s: str, fp_t: str, box: Sequence[int], b: int, shape_hw: Sequence[int], cfg: Mapping, nsr_map: Optional[dict]=None, use_cache: bool=True, log=None) -> tuple[ViewPlan, bool]:
    if cfg.get('node_transfer') is not None:
        return _hooked_view_plan(cfg['node_transfer'], ls, lt, fp_s, fp_t, box, b, shape_hw, cfg, nsr_map, use_cache, log)
    key = (fp_s, fp_t, tuple((int(v) for v in box)), int(b), int(shape_hw[0]), int(shape_hw[1]), _cfg_key(cfg, nsr_map))
    if use_cache and key in _CACHE:
        _CACHE.move_to_end(key)
        _STATS['hits'] += 1
        return (_CACHE[key], True)
    _STATS['misses'] += 1
    if _fix_on(cfg):
        from lensrestore.engine.restoration.v1 import fixes as FX
        plan = FX.build_plan(build_view_plan, ls, lt, box, b, shape_hw, cfg, nsr_map=nsr_map, log=log, key=key)
    else:
        plan = build_view_plan(ls, lt, box, b, shape_hw, cfg, nsr_map=nsr_map, log=log)
    if use_cache:
        _CACHE[key] = plan
        while len(_CACHE) > 1 and sum((p.nbytes for p in _CACHE.values())) > CACHE_BYTES:
            _CACHE.popitem(last=False)
            _STATS['evictions'] += 1
    return (plan, False)

def _hooked_view_plan(hook: Any, ls: Any, lt: Any, fp_s: str, fp_t: str, box: Sequence[int], b: int, shape_hw: Sequence[int], cfg: Mapping, nsr_map: Optional[dict], use_cache: bool, log) -> tuple[ViewPlan, bool]:
    base_cfg = dict(cfg)
    base_cfg['node_transfer'] = None
    key = (fp_s, fp_t, tuple((int(v) for v in box)), int(b), int(shape_hw[0]), int(shape_hw[1]), _cfg_key(cfg, nsr_map), 'node_transfer', str(hook.fingerprint()))
    if use_cache and key in _CACHE:
        _CACHE.move_to_end(key)
        _STATS['hits'] += 1
        return (_CACHE[key], True)
    base, _ = get_view_plan(ls, lt, fp_s, fp_t, box, b, shape_hw, base_cfg, nsr_map=nsr_map, use_cache=use_cache, log=log)
    lay = base.layout
    ctx = {'box': list(lay.box), 'bin': int(lay.b), 'shape': [lay.H, lay.W], 'N': int(lay.N), 'R': int(lay.R), 'xn': lay.xn.copy(), 'yn': lay.yn.copy(), 'channels': list(lt.channels)}
    T = np.asarray(hook.node_transfers(base.T, ctx))
    if T.shape != base.T.shape:
        raise ValueError(f'node_transfer hook returned shape {T.shape}, expected {base.T.shape}')
    T = np.ascontiguousarray(T, dtype=np.complex64)
    info = dict(base.info)
    info['node_transfer'] = {'fingerprint': str(hook.fingerprint())[:16], 'abs_max': float(np.abs(T).max()), 'changed': bool(T is not base.T and (not np.array_equal(T, base.T)))}
    plan = ViewPlan(lay, base.col, base.row, base.ri_s, base.ri_t, T, info, None, getattr(base, 'ext', None))
    if use_cache:
        _CACHE[key] = plan
        while len(_CACHE) > 1 and sum((p.nbytes for p in _CACHE.values())) > CACHE_BYTES:
            _CACHE.popitem(last=False)
            _STATS['evictions'] += 1
    return (plan, False)

def clear_cache() -> None:
    _CACHE.clear()

def cache_info() -> dict:
    return {'n_plans': len(_CACHE), 'mb': round(sum((p.nbytes for p in _CACHE.values())) / 2 ** 20, 1), 'budget_mb': round(CACHE_BYTES / 2 ** 20, 1), **_STATS}
