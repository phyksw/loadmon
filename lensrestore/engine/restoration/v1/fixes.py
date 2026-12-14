from __future__ import annotations
import math
import time
from collections import OrderedDict
from typing import Any, Mapping, Optional, Sequence
import numpy as np
__all__ = ['FIX_DEFAULTS', 'KernelSpillError', 'PlanFix', 'validate_fix_config', 'nyquist_weight', 'taper_to_unity', 'support_window', 'white_noise_gain', 'exposure_vector', 'edge_ring', 'context_pad', 'build_plan', 'plan_options_on']
FIX_DEFAULTS: dict = {'nyquist_taper': None, 'kernel_taper': None, 'tile_margin_auto_px': None, 'tile_margin_auto_spill': 0.05, 'kernel_spill_limit': None, 'exposure_gain': None, 'edge_context': False}
SWITCH_KEYS = ('nyquist_taper', 'kernel_taper', 'tile_margin_auto_px', 'kernel_spill_limit', 'exposure_gain', 'edge_context')
PLAN_KEYS = ('nyquist_taper', 'kernel_taper', 'tile_margin_auto_px', 'kernel_spill_limit', 'edge_context')
NYQUIST_BAND_DEFAULT = (1.0, 1.15)
KERNEL_TAPER_DEFAULT = 0.5
MARGIN_STEP_NATIVE_PX = 8.0
_FAILED: 'OrderedDict[tuple, str]' = OrderedDict()

class KernelSpillError(ValueError):
    pass

def _off(v: Any) -> bool:
    return v is None or v is False

def plan_options_on(cfg: Mapping) -> bool:
    return any((not _off(cfg.get(k)) for k in PLAN_KEYS))

def validate_fix_config(cfg: dict) -> dict:
    nt = cfg.get('nyquist_taper')
    if _off(nt):
        cfg['nyquist_taper'] = None
    else:
        try:
            lo, hi = NYQUIST_BAND_DEFAULT if nt is True else (float(nt[0]), float(nt[1]))
        except (TypeError, IndexError, ValueError):
            lo, hi = (0.0, 0.0)
        if not (0.0 < lo < hi and math.isfinite(hi)):
            raise ValueError(f'restoration v1 config nyquist_taper must be True or [lo, hi] with 0 < lo < hi, got {nt!r}')
        cfg['nyquist_taper'] = [lo, hi]
    kt = cfg.get('kernel_taper')
    if _off(kt):
        cfg['kernel_taper'] = None
    else:
        try:
            s = KERNEL_TAPER_DEFAULT if kt is True else float(kt)
        except (TypeError, ValueError):
            s = -1.0
        if not 0.0 < s < 1.0:
            raise ValueError(f'restoration v1 config kernel_taper must be True or a start fraction in (0, 1), got {kt!r}')
        cfg['kernel_taper'] = s
    cap = cfg.get('tile_margin_auto_px')
    if _off(cap):
        cfg['tile_margin_auto_px'] = None
    else:
        if isinstance(cap, bool) or not float(cap) > 0:
            raise ValueError(f'restoration v1 config tile_margin_auto_px must be > 0 [native px], got {cap!r}')
        cfg['tile_margin_auto_px'] = float(cap)
    tg = float(cfg.get('tile_margin_auto_spill', FIX_DEFAULTS['tile_margin_auto_spill']))
    if not 0.0 < tg < 1.0:
        raise ValueError(f'restoration v1 config tile_margin_auto_spill must be in (0, 1), got {tg!r}')
    cfg['tile_margin_auto_spill'] = tg
    lim = cfg.get('kernel_spill_limit')
    if _off(lim):
        cfg['kernel_spill_limit'] = None
    else:
        if isinstance(lim, bool) or not 0.0 < float(lim) <= 1.0:
            raise ValueError(f'restoration v1 config kernel_spill_limit must be in (0, 1], got {lim!r}')
        cfg['kernel_spill_limit'] = float(lim)
    eg = cfg.get('exposure_gain')
    if eg is not None:
        v = np.atleast_1d(np.asarray(eg, dtype=np.float64)).reshape(-1)
        if v.size == 0 or not np.all(np.isfinite(v)) or np.any(v <= 0):
            raise ValueError(f'restoration v1 config exposure_gain must be a positive number or one per channel, got {eg!r}')
        cfg['exposure_gain'] = float(v[0]) if v.size == 1 else [float(x) for x in v]
    cfg['edge_context'] = bool(cfg.get('edge_context'))
    return cfg

def exposure_vector(eg: Any, n_channels: int) -> np.ndarray:
    v = np.atleast_1d(np.asarray(eg, dtype=np.float64)).reshape(-1)
    if v.size == 1:
        v = np.full(int(n_channels), float(v[0]))
    if v.size != int(n_channels):
        raise ValueError(f'exposure_gain has {v.size} values, the lenses {n_channels} channels')
    return v.astype(np.float32)

def nyquist_weight(gpx: np.ndarray, gpy: np.ndarray, lo: float=NYQUIST_BAND_DEFAULT[0], hi: float=NYQUIST_BAND_DEFAULT[1]) -> np.ndarray:
    u = np.maximum(np.abs(gpx), np.abs(gpy)) / 0.5
    t = np.clip((u - float(lo)) / (float(hi) - float(lo)), 0.0, 1.0)
    return 0.5 * (1.0 + np.cos(np.pi * t))

def taper_to_unity(T: np.ndarray, w: np.ndarray) -> np.ndarray:
    out = np.where(w >= 1.0, T, T - (1.0 - w) * (T - 1.0))
    return np.where(w <= 0.0, 1.0 + 0j, out)

def support_window(N: int, R: int, start: float) -> np.ndarray:
    d = np.abs(np.fft.fftfreq(int(N)) * int(N))
    a0 = float(start) * float(R)
    t = np.clip((d - a0) / (float(R) + 1.0 - a0), 0.0, 1.0)
    w = 0.5 * (1.0 + np.cos(np.pi * t))
    w[d > R] = 0.0
    return w

def white_noise_gain(T: np.ndarray, N: int) -> np.ndarray:
    wgt = np.full(N // 2 + 1, 2.0)
    wgt[0] = 1.0
    if N % 2 == 0:
        wgt[-1] = 1.0
    p = (np.abs(T) ** 2 * wgt).sum((-2, -1)) / float(N * N)
    return np.sqrt(p)

class PlanFix:

    def __init__(self, cfg: Mapping, N: int, R: int, b: int, node_grid: Sequence[int]):
        self.N, self.R, self.b = (int(N), int(R), int(b))
        self.grid = (int(node_grid[0]), int(node_grid[1]))
        nt, kt = (cfg.get('nyquist_taper'), cfg.get('kernel_taper'))
        self.nyq = None if _off(nt) else NYQUIST_BAND_DEFAULT if nt is True else (float(nt[0]), float(nt[1]))
        self.ktap = None if _off(kt) else KERNEL_TAPER_DEFAULT if kt is True else float(kt)
        self.auto = not _off(cfg.get('tile_margin_auto_px'))
        self.limit = None if _off(cfg.get('kernel_spill_limit')) else float(cfg['kernel_spill_limit'])
        self.need_kernel = True
        step = max(1, int(round(MARGIN_STEP_NATIVE_PX / self.b)))
        self.cands = [r for r in range(self.R, self.N // 2, step)]
        if self.ktap is not None:
            w1 = support_window(self.N, self.R, self.ktap)
            self.win2 = np.outer(w1, w1)
            d = np.fft.fftfreq(self.N) * self.N
            self.dx, self.dy = (d[None, None, :], d[None, :, None])
        self.seconds = 0.0
        self._st: Optional[dict] = None
        self.channels: list = []

    def begin_channel(self) -> None:
        n = self.grid[0] * self.grid[1]
        self._st = {'l2_raw': np.zeros(n), 'l2': np.zeros(n), 'abs_max_raw': 0.0, 'abs_max': 0.0, 'spill': {r: 0.0 for r in self.cands}, 'cut_max': 0.0, 'shift_max': 0.0, 'nyq_changed': 0.0}

    def node_transfers(self, Tk: np.ndarray, sl: slice, gpx: np.ndarray, gpy: np.ndarray) -> np.ndarray:
        t0 = time.perf_counter()
        st, N = (self._st, self.N)
        st['l2_raw'][sl] = white_noise_gain(Tk, N)
        st['abs_max_raw'] = max(st['abs_max_raw'], float(np.abs(Tk).max()))
        if self.nyq is not None:
            w = nyquist_weight(gpx, gpy, *self.nyq).reshape(Tk.shape)
            st['nyq_changed'] = max(st['nyq_changed'], float(np.mean(w < 1.0, axis=(-2, -1)).max()))
            Tk = taper_to_unity(Tk, w)
        if self.need_kernel:
            k = np.fft.irfft2(Tk, s=(N, N))
            ak = np.abs(k)
            tot = np.maximum(ak.sum((-2, -1)), 1e-30)
            aks = np.fft.fftshift(ak, axes=(-2, -1))
            c = N // 2
            for r in self.cands:
                inner = aks[:, c - r:c + r + 1, c - r:c + r + 1].sum((-2, -1))
                st['spill'][r] = max(st['spill'][r], float(np.max(1.0 - inner / tot)))
            if self.ktap is not None:
                kw = k * self.win2
                s = kw.sum((-2, -1))
                st['cut_max'] = max(st['cut_max'], float(np.max(1.0 - np.abs(kw).sum((-2, -1)) / tot)))
                mx = (kw * self.dx).sum((-2, -1)) / s - (k * self.dx).sum((-2, -1)) / k.sum((-2, -1))
                my = (kw * self.dy).sum((-2, -1)) / s - (k * self.dy).sum((-2, -1)) / k.sum((-2, -1))
                st['shift_max'] = max(st['shift_max'], float(np.max(np.hypot(mx, my))))
                Tk = np.fft.rfft2(kw / s[:, None, None], s=(N, N))
                Tk = Tk / np.real(Tk[:, :1, :1])
        st['l2'][sl] = white_noise_gain(Tk, N)
        st['abs_max'] = max(st['abs_max'], float(np.abs(Tk).max()))
        self.seconds += time.perf_counter() - t0
        return Tk

    def record(self, T: np.ndarray) -> None:
        st = self._st
        for a in range(0, len(T), 256):
            g = white_noise_gain(T[a:a + 256].astype(np.complex128), self.N)
            st['l2_raw'][a:a + 256] = st['l2'][a:a + 256] = g
        st['abs_max_raw'] = st['abs_max'] = float(np.abs(T).max())

    def channel_info(self) -> dict:
        st = self._st
        ic = self.grid[0] // 2 * self.grid[1] + self.grid[1] // 2
        out = {'noise_gain_centre_raw': float(st['l2_raw'][ic]), 'noise_gain_centre': float(st['l2'][ic]), 'noise_gain_max_raw': float(st['l2_raw'].max()), 'noise_gain_max': float(st['l2'].max()), 'noise_gain_mean_raw': float(st['l2_raw'].mean()), 'noise_gain_mean': float(st['l2'].mean()), 'abs_max_raw': st['abs_max_raw'], 'abs_max': st['abs_max']}
        if self.nyq is not None:
            out['nyquist_changed_plane_frac_max'] = st['nyq_changed']
        if self.need_kernel:
            out['kernel_spill_raw_max'] = st['spill'][self.R]
            out['spill_raw_by_margin_px'] = {str(int(r * self.b)): v for r, v in st['spill'].items()}
        if self.ktap is not None:
            out['kernel_cut_max'] = st['cut_max']
            out['centroid_shift_px_max'] = st['shift_max'] * self.b
        self.channels.append(out)
        return out

    def summary(self) -> dict:
        ch = self.channels
        out: dict = {'options': {'nyquist_taper': None if self.nyq is None else list(self.nyq), 'kernel_taper': self.ktap, 'tile_margin_auto': self.auto, 'kernel_spill_limit': self.limit}, 'tile': {'N': self.N, 'R_view_px': self.R, 'margin_native_px': self.R * self.b}, 'noise_gain_centre_raw': [c['noise_gain_centre_raw'] for c in ch], 'noise_gain_centre': [c['noise_gain_centre'] for c in ch], 'noise_gain_max_raw': max((c['noise_gain_max_raw'] for c in ch)) if ch else None, 'noise_gain_max': max((c['noise_gain_max'] for c in ch)) if ch else None, 'abs_max_raw': max((c['abs_max_raw'] for c in ch)) if ch else None, 'abs_max': max((c['abs_max'] for c in ch)) if ch else None, 'seconds': round(self.seconds, 3)}
        if self.need_kernel and ch:
            out['kernel_spill_raw_max'] = max((c['kernel_spill_raw_max'] for c in ch))
            keys = list(ch[0]['spill_raw_by_margin_px'])
            out['spill_raw_by_margin_px'] = {k: max((c['spill_raw_by_margin_px'][k] for c in ch)) for k in keys}
        if self.ktap is not None and ch:
            out['kernel_cut_max'] = max((c['kernel_cut_max'] for c in ch))
            out['centroid_shift_px_max'] = max((c['centroid_shift_px_max'] for c in ch))
        return out

def edge_ring(ls: Any, lt: Any, lay: Any, cfg: Mapping, dz_um: float=0.0) -> dict:
    from lensrestore.engine.restoration.v1 import remap as RM
    b, R, H, W = (int(lay.b), int(lay.R), int(lay.H), int(lay.W))
    box = lay.box
    xs, ys = RM.view_pixel_coords(box, b, (H, W))
    xe = xs[0] + b * (np.arange(W + 2 * R) - R).astype(np.float64)
    ye = ys[0] + b * (np.arange(H + 2 * R) - R).astype(np.float64)
    grid_px = float(cfg['preview_remap_grid_px'] if b > 1 else cfg['remap_grid_px'])
    ring = np.ones((H + 2 * R, W + 2 * R), dtype=bool)
    ring[R:R + H, R:R + W] = False
    idx = np.flatnonzero(ring)
    out: dict = {'R': R, 'shape': (H + 2 * R, W + 2 * R), 'idx': [], 'col': [], 'row': [], 'valid_frac': [], 'inverse_residual_px': [], 'notes': []}
    nb = 0
    for c in range(lt.n_channels):
        try:
            px, py, st = RM.remap_positions(ls, lt, c, xe, ye, dz_um=dz_um, grid_px=grid_px, return_stats=True)
            out['inverse_residual_px'].append(float(st.get('inverse_residual_px', float('nan'))))
            cc, rr = RM.native_to_index(px, py, box, b)
            cc, rr = (cc.reshape(-1)[idx], rr.reshape(-1)[idx])
            ok = np.isfinite(cc) & np.isfinite(rr)
            ok &= (np.nan_to_num(cc, nan=-1.0) >= 0) & (np.nan_to_num(cc, nan=-1.0) <= W - 1)
            ok &= (np.nan_to_num(rr, nan=-1.0) >= 0) & (np.nan_to_num(rr, nan=-1.0) <= H - 1)
        except Exception as e:
            out['notes'].append(f'channel {c}: ring not mapped ({e!r})')
            cc = rr = np.zeros(0)
            ok = np.zeros(0, dtype=bool)
        i_c = idx[ok] if ok.size else np.zeros(0, dtype=np.int64)
        out['idx'].append(i_c.astype(np.int64))
        out['col'].append(cc[ok].astype(np.float32))
        out['row'].append(rr[ok].astype(np.float32))
        out['valid_frac'].append(float(ok.mean()) if ok.size else 0.0)
        nb += out['idx'][-1].nbytes + out['col'][-1].nbytes + out['row'][-1].nbytes
    out['nbytes'] = int(nb)
    return out

def context_pad(J: np.ndarray, coef: np.ndarray, ext: Mapping, c: int) -> np.ndarray:
    from lensrestore.engine.restoration.v1.remap import resample
    pad = np.pad(np.asarray(J, dtype=np.float64), int(ext['R']), mode='symmetric')
    idx = ext['idx'][c]
    if idx.size:
        pad.reshape(-1)[idx] = resample(coef, ext['col'][c], ext['row'][c])
    return pad

def build_plan(build: Any, ls: Any, lt: Any, box: Sequence[int], b: int, shape_hw: Sequence[int], cfg: Mapping, nsr_map: Optional[dict]=None, log=None, key: Optional[tuple]=None) -> Any:
    if key is not None and key in _FAILED:
        raise KernelSpillError(_FAILED[key])
    b = int(b)
    mkey = 'preview_tile_margin_px' if b > 1 else 'tile_margin_px'
    plan = build(ls, lt, box, b, shape_hw, cfg, nsr_map=nsr_map, log=log)
    fix = plan.info.setdefault('fix', {})
    cap = cfg.get('tile_margin_auto_px')
    if not _off(cap):
        base = float(plan.layout.R * b)
        target = float(cfg.get('tile_margin_auto_spill', FIX_DEFAULTS['tile_margin_auto_spill']))
        by_m = {float(k): float(v) for k, v in (fix.get('spill_raw_by_margin_px') or {}).items()}
        rec = {'base_px': base, 'cap_px': float(cap), 'target_spill': target, 'spill_by_margin_px_first_pass': by_m, 'chosen_px': base, 'rebuilt': False}
        if by_m.get(base, 0.0) > target and float(cap) > base:
            ok = sorted((m for m, v in by_m.items() if base < m <= float(cap) and v <= target))
            chosen = ok[0] if ok else float(cap)
            rec.update({'chosen_px': chosen, 'rebuilt': True, 'estimated_spill_at_chosen': by_m.get(chosen), 'first_pass_seconds': plan.info.get('timing_s', {}).get('total')})
            cfg2 = dict(cfg)
            cfg2[mkey] = chosen
            del plan, fix
            plan = build(ls, lt, box, b, shape_hw, cfg2, nsr_map=nsr_map, log=log)
            fix = plan.info.setdefault('fix', {})
        rec['spill_raw_final'] = fix.get('kernel_spill_raw_max')
        rec['target_met'] = bool(rec['spill_raw_final'] is not None and rec['spill_raw_final'] <= target)
        fix['margin_auto'] = rec
        if log:
            log(f'[restore_v1 fix] auto margin {list(box)} bin {b}: {rec['base_px']:.0f} -> {rec['chosen_px']:.0f} px, raw spill {by_m.get(base, float('nan')):.3f} -> {rec['spill_raw_final']}')
    if cfg.get('edge_context'):
        t0 = time.perf_counter()
        plan.ext = edge_ring(ls, lt, plan.layout, cfg)
        fix['edge_context'] = {'ring_px': int(plan.ext['shape'][0] * plan.ext['shape'][1] - plan.layout.H * plan.layout.W), 'valid_frac': plan.ext['valid_frac'], 'notes': plan.ext['notes'], 'inverse_residual_px': plan.ext['inverse_residual_px'], 'seconds': round(time.perf_counter() - t0, 3)}
    lim = cfg.get('kernel_spill_limit')
    if not _off(lim):
        raw = fix.get('kernel_spill_raw_max')
        fix['kernel_spill_limit'] = float(lim)
        if raw is not None and float(raw) > float(lim):
            msg = f'restoration v1 view {[int(v) for v in box]} bin {b}: node kernels do not fit the tile margin ({plan.layout.R * b} native px): raw kernel spill {float(raw):.3f} > kernel_spill_limit {float(lim):.3f} -- failed view (raise tile_margin_px / tile_margin_auto_px, or the limit)'
            if key is not None:
                _FAILED[key] = msg
                while len(_FAILED) > 256:
                    _FAILED.popitem(last=False)
            raise KernelSpillError(msg)
    return plan
