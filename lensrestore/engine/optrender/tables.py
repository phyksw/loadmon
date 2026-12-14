from __future__ import annotations
from lensrestore.engine.optrender import stash as _stash
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
import numpy as np
import torch
from lensrestore.engine.optrender.lens import Prescription, Tracer
from lensrestore.engine.optrender.psf import box_integrate, mft_psf, mtf50, parseval_total
from lensrestore.engine.optrender.pupil import chief_fail_angle, chief_table, corner_angle, pupil_grid, trace_bundles
from lensrestore.engine.optrender.sensor import Misalignment, load_sensor_config
from lensrestore.engine.optrender.spectral import SpectralModel, channel_responses, channel_rule, channel_stats, default_spectral, response_spectral, sensor_spectral_config, spectral_config_sha
from lensrestore.engine.optrender.units import OpticalUnit, load_tolerance_config
TABLE_VERSION = 3
TABLES_IMPL = '1.2.0'
PSF_NATIVE_MAX_K = 481
DEFAULTS = dict(n_chief=1025, n_ri=129, n_psf_nodes=33, n_p=96, n_p_ri=64, Q=6, r_table_max=1.02, n_dz=3, n_mtf=83, n_p_refine=64, refine_tol_waves=0.01, refine_tol_amp=0.02, refine_dr_min=0.001, refine_max_nodes=160, focus_range_um=0.0, spectral_counts='auto', mtf_refine_r=0.85, mtf_refine_tol=0.005)
PSF_HALF_MAX = 280

def _pick_device(device: Optional[str]) -> torch.device:
    if device in (None, 'auto'):
        return torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    if str(device).startswith('cuda') and (not torch.cuda.is_available()):
        return torch.device('cpu')
    return torch.device(device)
PUPIL_Q16_KEYS = ('pupil_W', 'pupil_amp', 'pupil_sx', 'pupil_sy', 'pupil_sz')
PUPIL_STORAGES = ('float32', 'q16')

def quantize_q16(a: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    q = np.empty(a.shape, dtype=np.int16)
    so = np.empty(a.shape[:-1] + (2,), dtype=np.float32)
    err = 0.0
    for i in range(a.shape[0]):
        r = np.asarray(a[i], dtype=np.float64)
        lo = r.min(axis=-1, keepdims=True)
        hi = r.max(axis=-1, keepdims=True)
        sc = np.maximum(hi - lo, 1e-300) / 65534.0
        code = np.clip(np.round((r - lo) / sc) - 32767.0, -32767, 32767)
        sc32 = sc.astype(np.float32).astype(np.float64)
        off32 = (lo + 32767.0 * sc).astype(np.float32).astype(np.float64)
        q[i] = code.astype(np.int16)
        so[i, ..., 0] = sc32[..., 0]
        so[i, ..., 1] = off32[..., 0]
        err = max(err, float(np.abs(code * sc32 + off32 - r).max()))
    return (q, so, err)

def dequantize_q16(q: np.ndarray, so: np.ndarray) -> np.ndarray:
    return (q.astype(np.float32) * so[..., 0:1] + so[..., 1:2]).astype(np.float32)

@dataclass
class UnitTables:
    meta: dict
    arrays: dict = field(default_factory=dict)

    def __getattr__(self, k: str) -> Any:
        a = self.__dict__.get('arrays', {})
        if k in a:
            v = a[k]
            if k in PUPIL_Q16_KEYS and getattr(v, 'dtype', None) == np.int16 and (f'{k}_q16' in a):
                cache = self.__dict__.setdefault('_deq', {})
                if k not in cache:
                    cache[k] = dequantize_q16(v, a[f'{k}_q16'])
                return cache[k]
            return v
        raise AttributeError(k)

    @property
    def pupil_storage(self) -> str:
        return str(self.meta.get('pupil_storage', 'float32'))

    def quantize_pupil(self) -> 'UnitTables':
        if self.pupil_storage == 'q16':
            return self
        errs = {}
        for k in PUPIL_Q16_KEYS:
            if k not in self.arrays:
                continue
            q, so, err = quantize_q16(np.asarray(self.arrays[k]))
            self.arrays[k] = q
            self.arrays[f'{k}_q16'] = so
            errs[k] = err
        self.__dict__.pop('_deq', None)
        self.meta['pupil_storage'] = 'q16'
        self.meta['pupil_q16'] = {'format': 'int16 code x scale + offset per (node, wavelength) row ([scale, offset] in <key>_q16, float32)', 'max_abs_error': errs}
        return self

    def save(self, path: Path, compressed: bool=True) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp.npz')
        (np.savez_compressed if compressed else np.savez)(tmp, meta_json=np.array(json.dumps(self.meta, default=float)), **self.arrays)
        tmp.replace(path)
        return path

    @classmethod
    def load(cls, path: Path) -> 'UnitTables':
        with np.load(path, allow_pickle=False) as z:
            meta = json.loads(str(z['meta_json']))
            arrays = {k: z[k] for k in z.files if k != 'meta_json'}
        return cls(meta, arrays)

    @property
    def spectral(self) -> SpectralModel:
        return SpectralModel.from_dict(self.meta['spectral'])

    @property
    def misalignment(self) -> Misalignment:
        return Misalignment.from_dict(self.meta['misalignment'])

    def prescription(self) -> Prescription:
        return Prescription.from_doc(self.meta['prescription_doc'])

    def tracer(self, device='cpu') -> Tracer:
        return Tracer(self.prescription(), self.spectral.wavelengths_um, stop_radius_mm=self.meta['r_stop_mm'], device=device)

    def theta_of_height(self, h_mm: np.ndarray, w: int) -> np.ndarray:
        h = self.chief_h[w]
        return np.interp(np.asarray(h_mm), h, self.chief_theta)

    def ri_curve(self, c: int) -> tuple[np.ndarray, np.ndarray]:
        sp = self.spectral
        m = sp.channel_members(c)
        num = sum((sp.weights[w] * self.ri_Oz[w] for w in m))
        rr = np.interp(self.ri_theta, self.chief_theta, self.chief_h[sp.ref_index[1]]) / self.meta['rho_max_mm']
        return (rr, num / self.ri_norm[c])

    def capture_curve(self, c: int) -> tuple[np.ndarray, np.ndarray]:
        nt = np.asarray(self.node_theta, dtype=np.float64)
        if 'psf_capture' not in self.arrays:
            return (nt, np.ones_like(nt))
        sp = self.spectral
        mem = sp.channel_members(c)
        Tw = np.asarray(self.pupil_T, dtype=np.float64)[:, mem]
        rho = sp.weights[mem][None] * Tw
        rho = rho / np.maximum(rho.sum(1, keepdims=True), 1e-30)
        return (nt, (rho * np.asarray(self.psf_capture, dtype=np.float64)[:, mem]).sum(1))

def refine_nodes(tr: Tracer, base_r: np.ndarray, theta_of_r, wl_idx: int, z_ref: float, z_xp: float, n_p: int, tol_waves: float, tol_amp: float, dr_min: float, max_nodes: int, log=print) -> tuple[np.ndarray, list]:
    lam = tr.wavelengths_um[wl_idx] * 0.001
    cache: dict = {}

    def bundles(rs):
        need = [r for r in rs if r not in cache]
        if need:
            b = trace_bundles(tr, theta_of_r(np.array(need)), [wl_idx] * len(need), z_ref, z_xp, n_p=n_p)
            for k, r in enumerate(need):
                cache[r] = (b['W'][k] / lam, b['amp'][k])
        return [cache[r] for r in rs]
    nodes = sorted((float(r) for r in base_r))
    todo = list(zip(nodes[:-1], nodes[1:]))
    hist = []
    rnd = 0
    while todo and len(nodes) < max_nodes:
        mids = [0.5 * (a + b) for a, b in todo]
        ends = bundles([a for a, _ in todo] + [b for _, b in todo] + mids)
        n = len(todo)
        new_todo = []
        errs = []
        for k, (a, b) in enumerate(todo):
            (Wa, Aa), (Wb, Ab), (Wm, Am) = (ends[k], ends[n + k], ends[2 * n + k])
            Wi, Ai = (0.5 * (Wa + Wb), 0.5 * (Aa + Ab))
            wgt = np.minimum(Am, Ai)
            ew = float(np.sqrt(np.sum(wgt * (Wm - Wi) ** 2) / max(np.sum(wgt), 1e-30)))
            ea = float(np.sqrt(np.sum((Am - Ai) ** 2) / max(np.sum(Am ** 2), 1e-30)))
            errs.append(max(ew / tol_waves, ea / tol_amp))
            if (ew > tol_waves or ea > tol_amp) and (b - a) / 2 >= dr_min and (len(nodes) < max_nodes):
                nodes.append(mids[k])
                new_todo += [(a, mids[k]), (mids[k], b)]
        nodes.sort()
        kw_ = int(np.argmax(errs))
        hist.append({'round': rnd, 'tested': n, 'split': len(new_todo) // 2, 'max_err_over_tol': max(errs), 'worst_interval_r': [todo[kw_][0], todo[kw_][1]]})
        log(f'node refinement round {rnd}: {n} intervals tested, {len(new_todo) // 2} split (max err/tol {max(errs):.2f}); nodes {len(nodes)}')
        todo = new_todo
        rnd += 1
    return (np.array(nodes), hist)

def _spot_r999(sp, rs, nb, node_h, node_M, node_N, dz_max_um, R) -> float:
    f = rs(nb['f'])
    dx, dy = (rs(nb['dx']), rs(nb['dy']))
    Lr, Mr, Nr = (rs(nb['Lr']), rs(nb['Mr']), rs(nb['Nr']))
    T = np.asarray(nb['T'], dtype=np.float64).reshape(R, -1) if 'T' in nb else None
    r999 = 0.0
    for c in range(sp.n_channels):
        ref = int(sp.ref_index[c])
        mem = sp.channel_members(c)
        for dz in (-dz_max_um * 0.001, 0.0, dz_max_um * 0.001):
            rads, wts = ([], [])
            for w in mem:
                ax = dx[:, w] + dz * Lr[:, w] / Nr[:, w]
                ay = dy[:, w] + dz * Mr[:, w] / Nr[:, w] + (node_h[w] - node_h[ref])[:, None] - dz * (node_M[ref] / node_N[ref])[:, None]
                rads.append(np.hypot(ax, ay))
                fw = f[:, w].astype(np.float64)
                sw = float(sp.weights[w]) * (T[:, w][:, None] if T is not None else 1.0)
                wts.append(fw / np.maximum(fw.sum(1, keepdims=True), 1e-30) * sw)
            rad = np.concatenate(rads, 1)
            wt = np.concatenate(wts, 1)
            for i in range(R):
                m = wt[i] > 0
                if m.sum() < 10:
                    continue
                ri_ = rad[i][m]
                o = np.argsort(ri_)
                cw = np.cumsum(wt[i][m][o])
                k = int(np.searchsorted(cw, 0.999 * cw[-1]))
                r999 = max(r999, float(ri_[o][min(k, o.size - 1)]))
    return r999

def _dz_range_um(tol: dict, rho_max_mm: float) -> float:
    s = tol.get('sensor', {})
    tmax = math.radians(math.sqrt(2.0) * float(tol.get('truncate_sigma', 3.0)) * float(s.get('tilt_deg_sigma', 0.03)))
    return math.ceil(2.0 * rho_max_mm * math.tan(tmax) * 1000.0) / 2.0

def _r999_rel(b: dict, idx, href: float, weights, frac: float=0.999) -> float:
    rads, wts = ([], [])
    for k, s in zip(idx, weights):
        f = b['f'][k].astype(np.float64)
        m = f > 0
        if m.sum() < 10:
            continue
        rads.append(np.hypot(b['dx'][k][m], b['dy'][k][m] + (b['h'][k] - href)))
        wts.append(f[m] / f[m].sum() * float(s) * float(b['T'][k]))
    if not rads:
        return 0.0
    rad, wt = (np.concatenate(rads), np.concatenate(wts))
    o = np.argsort(rad)
    cw = np.cumsum(wt[o])
    return float(rad[o][min(int(np.searchsorted(cw, frac * cw[-1])), o.size - 1)])

def _ray_centroids_of(b: dict, n: int, L: int) -> np.ndarray:
    f = np.asarray(b['f'], dtype=np.float64)
    s_ = np.maximum(f.sum(1), 1e-30)
    out = np.zeros((n, L, 2))
    out[:, :, 0] = ((f * np.asarray(b['dx'], dtype=np.float64)).sum(1) / s_).reshape(n, L)
    out[:, :, 1] = ((f * np.asarray(b['dy'], dtype=np.float64)).sum(1) / s_).reshape(n, L)
    return out

def _ray_centroids(tr: Tracer, thetas: np.ndarray, L: int, z_ref: float, z_xp: float, n_p: int, budget_bytes: float=250000000.0) -> np.ndarray:
    thetas = np.asarray(thetas, dtype=np.float64)
    out = np.zeros((thetas.size, L, 2))
    J_ = int(pupil_grid(n_p)[0].size)
    step = max(1, int(budget_bytes // (L * J_ * 4 * 12)))
    for i0 in range(0, thetas.size, step):
        ids = np.arange(i0, min(thetas.size, i0 + step))
        b = trace_bundles(tr, np.repeat(thetas[ids], L), np.tile(np.arange(L), ids.size), z_ref, z_xp, n_p=n_p, geometric=True)
        out[ids] = _ray_centroids_of(b, ids.size, L)
        del b
    return out

def _beam_extent(b: dict) -> float:
    fcov = b['f'] > 0
    sxm = np.where(fcov, b['sx'], np.nan)
    sym = np.where(fcov, b['sy'], np.nan)
    return float(np.nanmax(np.maximum(np.nanmax(sxm, 1) - np.nanmin(sxm, 1), np.nanmax(sym, 1) - np.nanmin(sym, 1))))

def _lsf_mtf_torch(psf: torch.Tensor, E: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
    lt = psf.sum(-1).to(torch.complex128)
    ls = psf.sum(-2).to(torch.complex128)
    nt = lt.real.sum(-1, keepdim=True).clamp(min=1e-30)
    ns = ls.real.sum(-1, keepdim=True).clamp(min=1e-30)
    return ((lt @ E.T).abs() / nt, (ls @ E.T).abs() / ns)

def select_spectral_counts(unit: OpticalUnit, sensor_cfg: dict, dev: torch.device, P: dict, log=print, psf_half_max: int=PSF_HALF_MAX) -> tuple[list[int], dict]:
    blk = sensor_spectral_config(sensor_cfg)
    q = blk.get('quadrature', {})
    n_ref = int(q.get('reference_points', 15))
    cands = [int(k) for k in q.get('candidates', [3, 5, 7, 9, 11, 13]) if int(k) < n_ref]
    l1_max = None if q.get('psf_l1_max', 0.01) is None else float(q.get('psf_l1_max', 0.01))
    m50_max = float(q.get('mtf50_rel_max', 0.01))
    fields = [float(r) for r in q.get('test_fields_r', [0.0, 0.6, 0.85, 0.95, 1.0])]
    Q = int(P['Q'])
    key = {'unit_hash': unit.unit_hash, 'spectral_sha256': spectral_config_sha(blk), 'n_ref': n_ref, 'candidates': cands, 'psf_l1_max': l1_max, 'mtf50_rel_max': m50_max, 'fields': fields, 'Q': Q, 'n_p': int(P['n_p']), 'method': 'v1.1-flux-pixel-pooled', 'psf_half_max': int(psf_half_max), 'impl': TABLES_IMPL}
    cache = Path(unit.dir) / 'spectral_selection.json' if unit.dir is not None else None
    if cache is not None and cache.exists():
        try:
            d = json.loads(cache.read_text(encoding='utf-8'))
            if d.get('key') == key:
                log(f'spectral selection (cached): counts {d['counts']}')
                return ([int(k) for k in d['counts']], d)
        except Exception:
            pass
    t0 = time.time()
    lam, resp, _ = channel_responses(blk)
    stats = channel_stats(lam, resp)
    pitch_mm = float(sensor_cfg['pixel_pitch_um']) * 0.001
    rho_max_mm = 0.5 * math.hypot(sensor_cfg['width_px'], sensor_cfg['height_px']) * pitch_mm
    wl_g = stats[1]['centroid_nm'] * 0.001
    trg = Tracer(unit.pres, [wl_g], stop_radius_mm=unit.stop_radius_mm, device=dev)
    z_ref = trg.z_image
    z_xp = unit.pres.paraxial(wl_g)['z_exit_pupil']
    hi_deg = min(60.0, 1.25 * unit.pres.hfov_deg)
    thetas = [corner_angle(trg, r * rho_max_mm, 0, z_ref, hi_deg=hi_deg) if r > 0 else 0.0 for r in fields]
    delta = pitch_mm / Q
    nyq = 1.0 / (2.0 * pitch_mm)
    f_lp = np.linspace(0.0, 2.0 * nyq, 241)
    counts, rep_ch = ([], [])
    _parts = _stash.Parts(cache, key, log)
    _done = _parts.load()
    for c in range(len(stats)):
        if c < len(_done):
            counts.append(int(_done[c][0]))
            rep_ch.append(_done[c][1])
            log(f"spectral selection {stats[c]['channel']}: {counts[-1]} wavelengths, kept from an earlier run")
            continue
        rules = {K: channel_rule(lam, resp[c], K) for K in [n_ref] + cands}
        x_ref = rules[n_ref][0]
        anchor = float(x_ref[int(np.argmin(np.abs(x_ref * 1000.0 - stats[c]['centroid_nm'])))])
        wl_all = [anchor] + [float(x) for K in [n_ref] + cands for x in rules[K][0]]
        tr = Tracer(unit.pres, wl_all, stop_radius_mm=unit.stop_radius_mm, device=dev)
        offs, o = ({}, 1)
        for K in [n_ref] + cands:
            offs[K] = list(range(o, o + K))
            o += K
        nf = len(thetas)
        idx_ref = [0] + offs[n_ref]
        th_all = np.repeat(np.array(thetas), len(idx_ref))
        wi_all = np.tile(np.array(idx_ref), nf)
        n_p = int(P['n_p'])
        bg = trace_bundles(tr, th_all, wi_all, z_ref, z_xp, n_p=n_p, geometric=True)
        r999 = 0.0
        for fi in range(nf):
            base = fi * len(idx_ref)
            r999 = max(r999, _r999_rel(bg, range(base + 1, base + len(idx_ref)), float(bg['h'][base]), rules[n_ref][1]))
        ext = _beam_extent(bg)
        lam_min, lam_max = (min(wl_all) * 0.001, max(wl_all) * 0.001)
        half = int(min(max(int(math.ceil((r999 + 6.0 * lam_max / max(ext, 0.001)) / delta)), 30), int(psf_half_max)))
        need = (half * delta + min(r999, psf_half_max * delta)) * 1.05
        period = lam_min / (ext / n_p)
        if period < need:
            n_p = int(math.ceil(n_p * need / period / 8.0) * 8)
        log(f"spectral selection {stats[c]['channel']}: grid over the stop n_p={n_p}, geometric r99.9 = {r999 * 1000.0:.1f} um, kernel window +-{half * delta * 1000.0:.1f} um" + (' (spot larger than the largest window: sized for that window)' if r999 > psf_half_max * delta else ''))
        del bg
        grid = torch.as_tensor((np.arange(2 * half + 1) - half) * delta, dtype=torch.float64, device=dev)
        pad = int(math.ceil(0.5 * Q)) + 1
        g_pad = (np.arange(2 * half + 1 + 2 * pad) - (half + pad)) * delta
        E = torch.as_tensor(np.exp(-2j * np.pi * np.outer(f_lp, g_pad)), device=dev)

        def kernels(K):
            ids = [0] + offs[K]
            th_ = np.repeat(np.array(thetas), len(ids))
            wi_ = np.tile(np.array(ids), nf)
            b = trace_bundles(tr, th_, wi_, z_ref, z_xp, n_p=n_p)
            wts = rules[K][1]
            out = []
            for fi in range(nf):
                base = fi * len(ids)
                ha = float(b['h'][base])
                ph, am, fa, fb, rw = ([], [], [], [], [])
                for j in range(1, len(ids)):
                    q_ = base + j
                    kk = 2.0 * math.pi / (wl_all[ids[j]] * 0.001)
                    sx, sy, sz = (b[k_][q_].astype(np.float64) for k_ in ('sx', 'sy', 'sz'))
                    ph.append(kk * (b['W'][q_].astype(np.float64) + sy * (ha - float(b['h'][q_]))))
                    am.append(b['amp'][q_].astype(np.float64) * np.sqrt(np.maximum(sz, 0.0)))
                    fa.append(kk * sx)
                    fb.append(kk * sy)
                    rw.append(float(wts[j - 1]) * float(b['T'][q_]))
                Tt = lambda a: torch.as_tensor(np.stack(a), dtype=torch.float64, device=dev)
                psf = mft_psf(Tt(ph), Tt(am), Tt(fa), Tt(fb), grid, grid)
                rwt = torch.as_tensor(np.array(rw) / max(sum(rw), 1e-30), dtype=torch.float32, device=dev)
                chan = (psf * rwt[:, None, None]).sum(0, keepdim=True)
                out.append(box_integrate(chan, delta, pitch_mm, pad=pad)[0])
            return (torch.stack(out, 0), b)

        def mtf50s(kst):
            mt, ms = _lsf_mtf_torch(kst.to(torch.float64), E)
            mt, ms = (mt.cpu().numpy(), ms.cpu().numpy())
            return [(mtf50(f_lp, mt[i]), mtf50(f_lp, ms[i])) for i in range(mt.shape[0])]
        k_ref, b_ref = kernels(n_ref)
        m_ref = mtf50s(k_ref)
        zf = np.array([unit.pres.paraxial(float(x))['z_paraxial_focus'] for x in x_ref]) * 1000.0
        wr = rules[n_ref][1]
        zbar = float((wr * zf).sum())
        hl = np.array([float(b_ref['h'][(nf - 1) * (n_ref + 1) + 1 + j]) for j in range(n_ref)])
        ha = float(b_ref['h'][(nf - 1) * (n_ref + 1)])
        lat = (hl - ha) / pitch_mm
        rows = []
        chosen = n_ref
        for K in cands:
            kK, _ = kernels(K)
            mK = mtf50s(kK)
            l1 = (kK - k_ref).abs().sum((-1, -2)).cpu().numpy()
            dm = [max(abs(a[0] / r[0] - 1.0), abs(a[1] / r[1] - 1.0)) for a, r in zip(mK, m_ref)]
            ok = bool((l1_max is None or np.max(l1) <= l1_max) and max(dm) <= m50_max)
            rows.append({'K': K, 'psf_l1_by_field': [float(v) for v in l1], 'mtf50_rel_by_field': [float(v) for v in dm], 'psf_l1_max': float(np.max(l1)), 'mtf50_rel_max': float(max(dm)), 'pass': ok})
            log(f'spectral selection {stats[c]['channel']}: K={K} L1 max {np.max(l1):.4f}, dMTF50 max {max(dm):.4f} -> {('pass' if ok else 'fail')}')
            if ok:
                chosen = K
                break
        counts.append(chosen)
        rep_ch.append({'channel': stats[c]['channel'], 'chosen': chosen, 'anchor_um': anchor, 'tests': rows, 'reference_mtf50_lpmm_TS_by_field': [[float(a), float(b_)] for a, b_ in m_ref], 'focus_shift_paraxial_um': {'range_5_95': float(np.ptp(zf[(np.cumsum(wr) > 0.05) & (np.cumsum(wr) < 0.95)])) if np.any((np.cumsum(wr) > 0.05) & (np.cumsum(wr) < 0.95)) else 0.0, 'weighted_std': float(math.sqrt((wr * (zf - zbar) ** 2).sum())), 'range_all_nodes': float(np.ptp(zf))}, 'lateral_colour_last_field_px': {'weighted_std': float(math.sqrt((wr * (lat - (wr * lat).sum()) ** 2).sum())), 'range_all_nodes': float(np.ptp(lat))}, 'window_half_um': half * delta * 1000.0, 'n_p': n_p})
        del k_ref, b_ref
        _parts.save([[counts[i], rep_ch[i]] for i in range(len(counts))], last=c == len(stats) - 1)
    rep = {'key': key, 'counts': counts, 'channels': rep_ch, 'fields_r': fields, 'time_s': time.time() - t0, 'criterion': f'pixel-integrated channel PSF L1 <= {l1_max} (None = not used) and |dMTF50|/MTF50 <= {m50_max} (T, S) vs the {n_ref}-point Gauss rule at r = {fields} (dz = 0, meridional, flux-weighted Debye PSFs)'}
    log(f'spectral selection: counts {counts} in {rep['time_s']:.1f} s')
    if cache is not None:
        try:
            cache.write_text(json.dumps(rep, indent=1, default=float), encoding='utf-8')
        except OSError:
            pass
    _parts.clear()
    return (counts, rep)

def _counts_key(v) -> str:
    if isinstance(v, (list, tuple, np.ndarray)):
        return ','.join((str(int(x)) for x in v))
    return str(v).strip().lower().replace(' ', '')

def _spectral_for(unit: OpticalUnit, sensor_cfg: dict, spectral: Optional[SpectralModel], dev, P: dict, log, psf_half_max: int) -> tuple[SpectralModel, dict]:
    if spectral is not None:
        return (spectral, {'explicit_model': True})
    sc = str(P.get('spectral_counts', 'auto')).strip().lower()
    if sc == 'legacy':
        return (default_spectral(), {'legacy': True})
    if sc == 'auto':
        counts, rep = select_spectral_counts(unit, sensor_cfg, dev, P, log=log, psf_half_max=psf_half_max)
        return (response_spectral(counts, sensor_cfg), {k: v for k, v in rep.items() if k != 'key'})
    counts = [int(v) for v in sc.replace(' ', '').split(',')]
    if len(counts) != 3:
        raise ValueError("spectral_counts: 'auto', 'legacy' or 'kR,kG,kB'")
    return (response_spectral(counts, sensor_cfg), {'fixed_counts': counts})

def _trace_pupil(tr: Tracer, node_theta: np.ndarray, L: int, z_ref: float, z_xp: float, n_p: int, budget_bytes: float=250000000.0, keep=None, log=None) -> tuple[dict, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    J = int(pupil_grid(n_p)[0].size)
    R = int(node_theta.size)
    arrs = {k: np.zeros((R, L, J), dtype=np.float32) for k in ('W', 'amp', 'sx', 'sy', 'sz')}
    T = np.zeros((R, L))
    h, Mc, Nc = (np.zeros((L, R)) for _ in range(3))
    per_node = float(L * J * 4 * 10)
    step = max(1, int(budget_bytes // per_node))
    chunks = None if keep is None else _stash.Chunks(keep, ('pupil', [float(x) for x in node_theta], int(L), float(z_ref), float(z_xp), int(n_p), int(step)))
    t_c = time.time()
    for i0 in range(0, R, step):
        ids = np.arange(i0, min(R, i0 + step))
        b = None if chunks is None else chunks.load(i0)
        kept = b is not None
        if b is None:
            b = trace_bundles(tr, np.repeat(node_theta[ids], L), np.tile(np.arange(L), ids.size), z_ref, z_xp, n_p=n_p)
            b = {k: b[k] for k in ('W', 'amp', 'sx', 'sy', 'sz', 'T', 'h', 'Mc', 'Nc')}
            if chunks is not None:
                chunks.save(i0, b)
        for k in arrs:
            arrs[k][ids] = b[k].reshape(ids.size, L, J)
        T[ids] = b['T'].reshape(ids.size, L)
        h[:, ids] = b['h'].reshape(ids.size, L).T
        Mc[:, ids] = b['Mc'].reshape(ids.size, L).T
        Nc[:, ids] = b['Nc'].reshape(ids.size, L).T
        del b
        if log is not None:
            log(f'pupil bundles: {int(ids[-1]) + 1} of {R} field nodes ({time.time() - t_c:.0f} s)' + (', kept from an earlier run' if kept else ''))
    return (arrs, T, h, Mc, Nc)

def _mtf_refine(tr: Tracer, sp: SpectralModel, node_r, node_theta, pupil, pupil_T, node_h, node_M, node_N, z_ref, z_xp, n_p, grid, delta, pitch_mm, rho_max_mm, r_eff, r_min, tol, dr_min, max_nodes, dev, log, keep=None):
    L = sp.n_wavelengths
    J = pupil['W'].shape[2]
    K = grid.numel()
    nyq = 1.0 / (2.0 * pitch_mm)
    f = np.linspace(0.0, nyq, 41)
    g = (np.arange(K) - (K - 1) // 2) * delta
    E = torch.as_tensor(np.exp(-2j * np.pi * np.outer(f, g)), device=dev)
    wls = sp.wavelengths_um
    gref = int(sp.ref_index[1])
    hist = []
    node_r = list(map(float, node_r))
    node_theta = list(map(float, node_theta))
    data = {k: [pupil[k][i] for i in range(len(node_r))] for k in pupil}
    T = [pupil_T[i] for i in range(len(node_r))]
    h = [node_h[:, i] for i in range(len(node_r))]
    M_ = [node_M[:, i] for i in range(len(node_r))]
    N_ = [node_N[:, i] for i in range(len(node_r))]
    todo = [(node_r[i], node_r[i + 1]) for i in range(len(node_r) - 1) if 0.5 * (node_r[i] + node_r[i + 1]) > r_min and node_r[i] < r_eff]
    rnd = 0
    chunk_int = max(1, min(int(300000000.0 // (2.0 * L * K * K * 4.0)), int(500000000.0 // (L * J * 8.0 * 14.0))))
    while todo and len(node_r) < max_nodes:
        new_todo, worst = ([], [])
        t_round = time.time()
        for c0 in range(0, len(todo), chunk_int):
            part = todo[c0:c0 + chunk_int]
            ia = [node_r.index(a) for a, _ in part]
            thm = np.array([0.5 * (node_theta[i] + node_theta[i + 1]) for i in ia])
            piece = None if keep is None else _stash.Chunks(keep, ('mtf refinement', rnd, [float(x) for x in thm], [[float(x) for x in ab] for ab in part], int(L), int(n_p), float(z_ref), float(z_xp), float(tol), float(dr_min)))
            got = None if piece is None else piece.load(0)
            if got is None:
                b = trace_bundles(tr, np.repeat(thm, L), np.tile(np.arange(L), len(part)), z_ref, z_xp, n_p=n_p)
                ph, am, fa, fb = ([], [], [], [])
                for p_, i in enumerate(ia):
                    for interp in (False, True):
                        for w in range(L):
                            ref = int(sp.ref_index[int(sp.channel_of[w])])
                            q_ = p_ * L + w
                            kk = 2.0 * math.pi / (wls[w] * 0.001)
                            if interp:
                                li = lambda a, w=w, i=i: 0.5 * (a[i][w].astype(np.float64) + a[i + 1][w].astype(np.float64))
                                Wv, Av, sx, sy = (li(data['W']), li(data['amp']), li(data['sx']), li(data['sy']))
                                sz = np.sqrt(np.maximum(1.0 - sx * sx - sy * sy, 0.0))
                                dlat = 0.5 * (h[i][ref] + h[i + 1][ref]) - 0.5 * (h[i][w] + h[i + 1][w])
                            else:
                                Wv, Av = (b['W'][q_].astype(np.float64), b['amp'][q_].astype(np.float64))
                                sx, sy, sz = (b[k_][q_].astype(np.float64) for k_ in ('sx', 'sy', 'sz'))
                                dlat = float(b['h'][p_ * L + ref] - b['h'][q_])
                            ph.append(kk * (Wv + sy * dlat))
                            am.append(Av * np.sqrt(np.maximum(sz, 0.0)))
                            fa.append(kk * sx)
                            fb.append(kk * sy)
                Tt = lambda a: torch.as_tensor(np.stack(a), dtype=torch.float64, device=dev)
                psf = mft_psf(Tt(ph), Tt(am), Tt(fa), Tt(fb), grid, grid).reshape(len(part), 2, L, K, K)
                mt, ms = _lsf_mtf_torch(psf.reshape(-1, K, K).to(torch.float64), E)
                mt = mt.reshape(len(part), 2, L, -1)
                ms = ms.reshape(len(part), 2, L, -1)
                err_w = torch.maximum((mt[:, 0] - mt[:, 1]).abs().amax(-1), (ms[:, 0] - ms[:, 1]).abs().amax(-1))
                err = np.nan_to_num(err_w.amax(-1).cpu().numpy(), nan=0.0)
                for p_, i in enumerate(ia):
                    for c in range(sp.n_channels):
                        mem = sp.channel_members(c)
                        te = np.array([float(b['T'][p_ * L + w]) for w in mem]) * sp.weights[mem]
                        ti = np.array([0.5 * (T[i][w] + T[i + 1][w]) for w in mem]) * sp.weights[mem]
                        if te.sum() <= 1e-12 or ti.sum() <= 1e-12:
                            continue
                        ke = (psf[p_, 0, mem] * torch.as_tensor(te / te.sum(), dtype=torch.float32, device=dev)[:, None, None]).sum(0)
                        ki = (psf[p_, 1, mem] * torch.as_tensor(ti / ti.sum(), dtype=torch.float32, device=dev)[:, None, None]).sum(0)
                        a_t, a_s = _lsf_mtf_torch(torch.stack([ke, ki]).to(torch.float64), E)
                        err[p_] = max(err[p_], float((a_t[0] - a_t[1]).abs().max()), float((a_s[0] - a_s[1]).abs().max()))
                if piece is not None:
                    piece.save(0, _stash.refine_pack(err, b, [p_ for p_, (ra, rb) in enumerate(part) if err[p_] > tol and (rb - ra) / 2.0 >= dr_min], L))
            else:
                err, b, psf = _stash.refine_unpack(got, len(part), L)
            for p_, (ra, rb) in enumerate(part):
                worst.append((float(err[p_]), ra, rb))
                if err[p_] > tol and (rb - ra) / 2.0 >= dr_min and (len(node_r) < max_nodes):
                    rm = float(b['h'][p_ * L + gref]) / rho_max_mm
                    j = node_r.index(ra) + 1
                    node_r.insert(j, rm)
                    node_theta.insert(j, float(thm[p_]))
                    for k_ in data:
                        data[k_].insert(j, b[k_][p_ * L:(p_ + 1) * L].astype(np.float32))
                    T.insert(j, b['T'][p_ * L:(p_ + 1) * L].copy())
                    h.insert(j, b['h'][p_ * L:(p_ + 1) * L].copy())
                    M_.insert(j, b['Mc'][p_ * L:(p_ + 1) * L].copy())
                    N_.insert(j, b['Nc'][p_ * L:(p_ + 1) * L].copy())
                    new_todo += [(ra, rm), (rm, rb)]
            del psf, b
            log(f'MTF refinement round {rnd}: {min(c0 + chunk_int, len(todo))} of {len(todo)} intervals tested ({time.time() - t_round:.0f} s)' + (', kept from an earlier run' if got is not None else ''))
        w_ = max(worst) if worst else (0.0, 0.0, 0.0)
        hist.append({'round': rnd, 'tested': len(todo), 'split': len(new_todo) // 2, 'max_abs_dmtf': w_[0], 'worst_interval_r': [w_[1], w_[2]]})
        log(f'MTF refinement round {rnd}: {len(todo)} intervals (r > {r_min}) tested, {len(new_todo) // 2} split (max |dMTF| {w_[0]:.4f}, tol {tol}); nodes {len(node_r)}')
        todo = new_todo
        rnd += 1
    order = np.argsort(np.array(node_r))
    out_pupil = {}
    for k in list(data):
        rows = [data[k][i] for i in order]
        data[k] = None
        if k in pupil:
            pupil[k] = None
        out_pupil[k] = np.stack(rows, 0)
        del rows
    return (np.array(node_r)[order], np.array(node_theta)[order], out_pupil, np.stack([T[i] for i in order], 0), np.stack([h[i] for i in order], 1), np.stack([M_[i] for i in order], 1), np.stack([N_[i] for i in order], 1), hist)

def build_tables(unit: OpticalUnit, sensor_cfg: Optional[dict]=None, spectral: Optional[SpectralModel]=None, device: Optional[str]='auto', tolerance_cfg: Optional[dict]=None, verbose: bool=True, focus_range_um: Optional[float]=None, **kw) -> UnitTables:
    P = dict(DEFAULTS)
    P.update({k: v for k, v in kw.items() if v is not None})
    if focus_range_um is not None:
        P['focus_range_um'] = float(focus_range_um)
    P['focus_range_um'] = float(P['focus_range_um'])
    P['spectral_counts'] = _counts_key(P['spectral_counts'])
    psf_half_max = int(P.pop('psf_half_max', PSF_HALF_MAX))
    dev = _pick_device(device)
    if dev.type == 'cuda':
        torch.cuda.reset_peak_memory_stats()
    t_all = time.time()
    timings: dict[str, float] = {}
    log = (lambda *a: print('[optrender.tables]', *a, flush=True)) if verbose else lambda *a: None
    sensor_cfg = sensor_cfg or load_sensor_config()
    tol = tolerance_cfg or load_tolerance_config()
    t0 = time.time()
    sp, sel_report = _spectral_for(unit, sensor_cfg, spectral, dev, P, log, psf_half_max)
    timings['spectral_select_s'] = time.time() - t0
    pitch_mm = float(sensor_cfg['pixel_pitch_um']) * 0.001
    rho_max_mm = 0.5 * math.hypot(sensor_cfg['width_px'], sensor_cfg['height_px']) * pitch_mm
    wls = list(sp.wavelengths_um)
    L, C = (len(wls), sp.n_channels)
    tr = Tracer(unit.pres, wls, stop_radius_mm=unit.stop_radius_mm, device=dev)
    gref = int(sp.ref_index[1])
    z_ref = tr.z_image
    z_xp = unit.pres.paraxial(wls[gref])['z_exit_pupil']
    log(f'spectral model {sp.rule}: counts {sp.counts()}, references {[round(sp.ref_wavelength(c), 4) for c in range(C)]} um')
    _st = _stash.Stash(unit.dir, _stash.key_of(unit.unit_hash, unit.prescription_hash, unit.mis.to_dict(), unit.refocus, sensor_cfg, P, tol, psf_half_max, str(dev), TABLE_VERSION, TABLES_IMPL, [float(x) for x in wls], [float(x) for x in sp.weights]), log)
    _ph, _kept = _st.latest(('A', 'B', 'C'))
    if _ph in (None,):
        t0 = time.time()
        h_max = P['r_table_max'] * rho_max_mm
        hi_deg = min(60.0, 1.25 * unit.pres.hfov_deg)
        th_req = corner_angle(tr, h_max, gref, z_ref, hi_deg=hi_deg)
        th_fail = min((chief_fail_angle(tr, w, z_ref, hi_deg=hi_deg) for w in range(L)))
        th_max = min(th_req, th_fail * (1.0 - 1e-06))
        theta = np.linspace(0.0, th_max, int(P['n_chief']))
        ct = chief_table(tr, theta, z_ref)
        if not ct.valid.all():
            raise RuntimeError('chief rays fail inside the table range')
        r_eff = float(ct.h[gref, -1]) / rho_max_mm
        if th_max < th_req:
            log(f'chief-ray TIR cliff at {math.degrees(th_fail):.4f} deg (G image height r = {r_eff:.4f}): tables end there; beyond it the lens transmits no direct light')
        P['r_table_max_eff'] = r_eff
        th_s = 0.0001
        s0 = float(tr.chief_rays(np.array([th_s]), gref, z_end=z_ref).y[0]) / math.tan(th_s)
        timings['chief_s'] = time.time() - t0
        t0 = time.time()
        rr = np.linspace(0.0, r_eff, int(P['n_ri']))
        ri_theta = np.interp(rr * rho_max_mm, ct.h[gref], theta)
        th_all = np.repeat(ri_theta, L)
        wi_all = np.tile(np.arange(L), ri_theta.size)
        b = trace_bundles(tr, th_all, wi_all, z_ref, z_xp, n_p=int(P['n_p_ri']))
        ri_T = b['T'].reshape(ri_theta.size, L).T.copy()
        ri_Oz = b['Oz'].reshape(ri_theta.size, L).T.copy()
        ri_Oy = b['Oy'].reshape(ri_theta.size, L).T.copy()
        del b
        ri_norm = np.array([sum((sp.weights[w] * ri_Oz[w, 0] for w in sp.channel_members(c))) for c in range(C)])
        ri_norm_obj = np.array([sum((sp.weights[w] * ri_T[w, 0] for w in sp.channel_members(c))) for c in range(C)])
        from scipy.interpolate import CubicSpline
        ri_obj = np.zeros((L, ri_theta.size))
        for w in range(L):
            cs = CubicSpline(theta, ct.h[w])
            hh = cs(ri_theta)
            dh = cs(ri_theta, 1)
            s0w = float(cs(0.0, 1))
            with np.errstate(divide='ignore', invalid='ignore'):
                v = ri_T[w] * s0w ** 2 * np.cos(ri_theta) * np.sin(ri_theta) / (hh * dh)
            v[0] = ri_T[w, 0]
            ri_obj[w] = v
        ri_J = np.zeros((C, ri_theta.size))
        for c in range(C):
            cs = CubicSpline(theta, ct.h[int(sp.ref_index[c])])
            hh, dh, s0c = (cs(ri_theta), cs(ri_theta, 1), float(cs(0.0, 1)))
            with np.errstate(divide='ignore', invalid='ignore'):
                v = s0c ** 2 * np.cos(ri_theta) * np.sin(ri_theta) / (hh * dh)
            v[0] = 1.0
            ri_J[c] = v
        timings['ri_s'] = time.time() - t0
        log(f'chief+RI tables: {timings['chief_s'] + timings['ri_s']:.1f} s; theta_max {math.degrees(th_max):.3f} deg')
        _st.save('A', _stash.pick(locals(), ('P', 'c', 'ct', 'r_eff', 'ri_J', 'ri_Oy', 'ri_Oz', 'ri_T', 'ri_norm', 'ri_norm_obj', 'ri_obj', 'ri_theta', 's0', 't0', 'th_all', 'th_fail', 'th_max', 'th_req', 'theta', 'timings', 'v', 'w', 'wi_all')), ())
    elif _ph == 'A':
        if 'c' in _kept:
            c = _kept['c']
        if 'ct' in _kept:
            ct = _kept['ct']
        if 'r_eff' in _kept:
            r_eff = _kept['r_eff']
        if 'ri_J' in _kept:
            ri_J = _kept['ri_J']
        if 'ri_Oy' in _kept:
            ri_Oy = _kept['ri_Oy']
        if 'ri_Oz' in _kept:
            ri_Oz = _kept['ri_Oz']
        if 'ri_T' in _kept:
            ri_T = _kept['ri_T']
        if 'ri_norm' in _kept:
            ri_norm = _kept['ri_norm']
        if 'ri_norm_obj' in _kept:
            ri_norm_obj = _kept['ri_norm_obj']
        if 'ri_obj' in _kept:
            ri_obj = _kept['ri_obj']
        if 'ri_theta' in _kept:
            ri_theta = _kept['ri_theta']
        if 's0' in _kept:
            s0 = _kept['s0']
        if 't0' in _kept:
            t0 = _kept['t0']
        if 'th_all' in _kept:
            th_all = _kept['th_all']
        if 'th_fail' in _kept:
            th_fail = _kept['th_fail']
        if 'th_max' in _kept:
            th_max = _kept['th_max']
        if 'th_req' in _kept:
            th_req = _kept['th_req']
        if 'theta' in _kept:
            theta = _kept['theta']
        if 'v' in _kept:
            v = _kept['v']
        if 'w' in _kept:
            w = _kept['w']
        if 'wi_all' in _kept:
            wi_all = _kept['wi_all']
        P.update(_kept['P'])
        timings.update(_kept['timings'])
    if _ph in (None, 'A'):
        t0 = time.time()
        base_r = np.linspace(0.0, r_eff, int(P['n_psf_nodes']))
        theta_of_r = lambda rr_: np.interp(rr_ * rho_max_mm, ct.h[gref], theta)
        node_r, refine_log = refine_nodes(tr, base_r, theta_of_r, gref, z_ref, z_xp, n_p=int(P['n_p_refine']), tol_waves=float(P['refine_tol_waves']), tol_amp=float(P['refine_tol_amp']), dr_min=float(P['refine_dr_min']), max_nodes=int(P['refine_max_nodes']), log=log)
        node_theta = theta_of_r(node_r)
        R = node_r.size
        dz_max_um = _dz_range_um(tol, rho_max_mm)
        dz_um = np.linspace(-dz_max_um, dz_max_um, int(P['n_dz']))
        Q = int(P['Q'])
        delta = pitch_mm / Q
        lam_min, lam_max = (min(wls) * 0.001, max(wls) * 0.001)
        from lensrestore.engine.optrender.sensor import SensorGeometry
        sg = SensorGeometry.from_config(sensor_cfg, z_img_mm=z_ref, mis=unit.mis)
        O_, ea_, eb_, _ = sg.frame()
        hw_, hh_ = (0.5 * sensor_cfg['width_px'] * pitch_mm, 0.5 * sensor_cfg['height_px'] * pitch_mm)
        dzc = [abs((O_ + a_ * ea_ + b_ * eb_)[2] - z_ref) for a_ in (-hw_, hw_) for b_ in (-hh_, hh_)]
        dz_tilt_um = 1000.0 * max(dzc) / math.cos(math.radians(39.0)) + 2.0
        dz_unit_um = dz_tilt_um + float(P['focus_range_um'])
        n_p0 = int(P['n_p'])
        th_all = np.repeat(node_theta, L)
        wi_all = np.tile(np.arange(L), R)
        nb = trace_bundles(tr, th_all, wi_all, z_ref, z_xp, n_p=n_p0, geometric=True)
        J0 = nb['W'].shape[1]
        rs = lambda a, J=J0: a.reshape(R, L, J)
        node_h0 = nb['h'].reshape(R, L).T.copy()
        node_M0 = nb['Mc'].reshape(R, L).T.copy()
        node_N0 = nb['Nc'].reshape(R, L).T.copy()
        r999 = _spot_r999(sp, rs, nb, node_h0, node_M0, node_N0, dz_unit_um, R)
        ray_cen0 = _ray_centroids_of(nb, R, L)
        probe_theta = node_theta.copy()
        ext = _beam_extent(nb)
        N_eff = 1.0 / max(ext, 0.001)
        half_need = int(math.ceil((r999 + 6.0 * lam_max * N_eff) / delta))
        half = int(min(max(half_need, 30), psf_half_max))
        capped = half_need > psf_half_max
        if r999 > psf_half_max * delta:
            log(f'geometric r99.9 = {r999 * 1000.0:.1f} um is larger than the largest kernel window ({psf_half_max * delta * 1000.0:.1f} um): the grid over the stop is sized for that window; the kernels of such field positions are not exact')
        need = (half * delta + min(r999, psf_half_max * delta)) * 1.05
        period0 = lam_min / (ext / n_p0)
        n_p = n_p0 if period0 >= need else int(math.ceil(n_p0 * need / period0 / 8.0) * 8)
        if n_p != n_p0:
            log(f'pupil grid n_p={n_p0}: Debye replica period {period0 * 1000.0:.1f} um < required {need * 1000.0:.1f} um -> n_p={n_p}')
        if capped:
            log(f"PSF window capped at {half} samples ({half * delta * 1000.0:.1f} um) < needed {half_need} ({half_need * delta * 1000.0:.1f} um): the energy outside is reported (meta['capture']) and re-added as halo")
        if n_p == n_p0:
            pupil = {k: rs(nb[k]).astype(np.float32) for k in ('W', 'amp', 'sx', 'sy', 'sz')}
            pupil_T = nb['T'].reshape(R, L).copy()
            node_h, node_M, node_N = (node_h0, node_M0, node_N0)
            del nb
        else:
            del nb
            pupil, pupil_T, node_h, node_M, node_N = _trace_pupil(tr, node_theta, L, z_ref, z_xp, n_p, keep=_st, log=log)
        J = pupil['W'].shape[2]
        timings['pupil_s'] = time.time() - t0
        K = 2 * half + 1
        log(f'pupil data: {timings['pupil_s']:.1f} s (J = {J}, L = {L}); geometric r99.9 = {r999 * 1000.0:.1f} um -> PSF window {K} x {K} at {delta * 1000.0:.3f} um ({K * delta / pitch_mm:.1f} px)')
        _st.save('B', _stash.pick(locals(), ('J', 'K', 'P', 'Q', 'R', 'base_r', 'c', 'capped', 'ct', 'delta', 'dz_max_um', 'dz_tilt_um', 'dz_um', 'dz_unit_um', 'half', 'half_need', 'n_p', 'n_p0', 'node_M', 'node_N', 'node_h', 'node_r', 'node_theta', 'probe_theta', 'pupil', 'pupil_T', 'r999', 'r_eff', 'ray_cen0', 'refine_log', 'ri_J', 'ri_Oy', 'ri_Oz', 'ri_T', 'ri_norm', 'ri_norm_obj', 'ri_obj', 'ri_theta', 's0', 't0', 'th_fail', 'th_max', 'th_req', 'theta', 'timings', 'v', 'w')), ('A',))
    elif _ph == 'B':
        if 'J' in _kept:
            J = _kept['J']
        if 'K' in _kept:
            K = _kept['K']
        if 'Q' in _kept:
            Q = _kept['Q']
        if 'R' in _kept:
            R = _kept['R']
        if 'base_r' in _kept:
            base_r = _kept['base_r']
        if 'c' in _kept:
            c = _kept['c']
        if 'capped' in _kept:
            capped = _kept['capped']
        if 'ct' in _kept:
            ct = _kept['ct']
        if 'delta' in _kept:
            delta = _kept['delta']
        if 'dz_max_um' in _kept:
            dz_max_um = _kept['dz_max_um']
        if 'dz_tilt_um' in _kept:
            dz_tilt_um = _kept['dz_tilt_um']
        if 'dz_um' in _kept:
            dz_um = _kept['dz_um']
        if 'dz_unit_um' in _kept:
            dz_unit_um = _kept['dz_unit_um']
        if 'half' in _kept:
            half = _kept['half']
        if 'half_need' in _kept:
            half_need = _kept['half_need']
        if 'n_p' in _kept:
            n_p = _kept['n_p']
        if 'n_p0' in _kept:
            n_p0 = _kept['n_p0']
        if 'node_M' in _kept:
            node_M = _kept['node_M']
        if 'node_N' in _kept:
            node_N = _kept['node_N']
        if 'node_h' in _kept:
            node_h = _kept['node_h']
        if 'node_r' in _kept:
            node_r = _kept['node_r']
        if 'node_theta' in _kept:
            node_theta = _kept['node_theta']
        if 'probe_theta' in _kept:
            probe_theta = _kept['probe_theta']
        if 'pupil' in _kept:
            pupil = _kept['pupil']
        if 'pupil_T' in _kept:
            pupil_T = _kept['pupil_T']
        if 'r999' in _kept:
            r999 = _kept['r999']
        if 'r_eff' in _kept:
            r_eff = _kept['r_eff']
        if 'ray_cen0' in _kept:
            ray_cen0 = _kept['ray_cen0']
        if 'refine_log' in _kept:
            refine_log = _kept['refine_log']
        if 'ri_J' in _kept:
            ri_J = _kept['ri_J']
        if 'ri_Oy' in _kept:
            ri_Oy = _kept['ri_Oy']
        if 'ri_Oz' in _kept:
            ri_Oz = _kept['ri_Oz']
        if 'ri_T' in _kept:
            ri_T = _kept['ri_T']
        if 'ri_norm' in _kept:
            ri_norm = _kept['ri_norm']
        if 'ri_norm_obj' in _kept:
            ri_norm_obj = _kept['ri_norm_obj']
        if 'ri_obj' in _kept:
            ri_obj = _kept['ri_obj']
        if 'ri_theta' in _kept:
            ri_theta = _kept['ri_theta']
        if 's0' in _kept:
            s0 = _kept['s0']
        if 't0' in _kept:
            t0 = _kept['t0']
        if 'th_fail' in _kept:
            th_fail = _kept['th_fail']
        if 'th_max' in _kept:
            th_max = _kept['th_max']
        if 'th_req' in _kept:
            th_req = _kept['th_req']
        if 'theta' in _kept:
            theta = _kept['theta']
        if 'v' in _kept:
            v = _kept['v']
        if 'w' in _kept:
            w = _kept['w']
        P.update(_kept['P'])
        timings.update(_kept['timings'])
    if _ph in (None, 'A', 'B'):
        t0 = time.time()
        grid = torch.as_tensor((np.arange(K) - half) * delta, dtype=torch.float64, device=dev)
        node_r, node_theta, pupil, pupil_T, node_h, node_M, node_N, mtf_refine_log = _mtf_refine(tr, sp, node_r, node_theta, pupil, pupil_T, node_h, node_M, node_N, z_ref, z_xp, n_p, grid, delta, pitch_mm, rho_max_mm, r_eff, float(P['mtf_refine_r']), float(P['mtf_refine_tol']), float(P['refine_dr_min']), int(P['refine_max_nodes']), dev, log, keep=_st)
        R = node_r.size
        base_idx = np.array([int(np.argmin(np.abs(node_r - r))) for r in base_r])
        ray_cen = np.zeros((R, L, 2))
        j_ = np.clip(np.searchsorted(probe_theta, node_theta), 0, probe_theta.size - 1)
        j_lo = np.clip(j_ - 1, 0, probe_theta.size - 1)
        pick = np.where(np.abs(probe_theta[j_] - node_theta) <= np.abs(probe_theta[j_lo] - node_theta), j_, j_lo)
        same = np.abs(probe_theta[pick] - node_theta) <= 1e-12
        ray_cen[same] = ray_cen0[pick[same]]
        if (~same).any():
            ray_cen[~same] = _ray_centroids(tr, node_theta[~same], L, z_ref, z_xp, n_p0)
        del ray_cen0
        timings['mtf_refine_s'] = time.time() - t0
        _st.save('C', _stash.pick(locals(), ('J', 'K', 'P', 'Q', 'R', 'base_idx', 'base_r', 'c', 'capped', 'ct', 'delta', 'dz_max_um', 'dz_tilt_um', 'dz_um', 'dz_unit_um', 'grid', 'half', 'half_need', 'mtf_refine_log', 'n_p', 'n_p0', 'node_M', 'node_N', 'node_h', 'node_r', 'node_theta', 'pupil', 'pupil_T', 'r999', 'r_eff', 'ray_cen', 'refine_log', 'ri_J', 'ri_Oy', 'ri_Oz', 'ri_T', 'ri_norm', 'ri_norm_obj', 'ri_obj', 'ri_theta', 's0', 't0', 'th_fail', 'th_max', 'th_req', 'theta', 'timings', 'v', 'w')), ('A', 'B'))
    elif _ph == 'C':
        if 'J' in _kept:
            J = _kept['J']
        if 'K' in _kept:
            K = _kept['K']
        if 'Q' in _kept:
            Q = _kept['Q']
        if 'R' in _kept:
            R = _kept['R']
        if 'base_idx' in _kept:
            base_idx = _kept['base_idx']
        if 'base_r' in _kept:
            base_r = _kept['base_r']
        if 'c' in _kept:
            c = _kept['c']
        if 'capped' in _kept:
            capped = _kept['capped']
        if 'ct' in _kept:
            ct = _kept['ct']
        if 'delta' in _kept:
            delta = _kept['delta']
        if 'dz_max_um' in _kept:
            dz_max_um = _kept['dz_max_um']
        if 'dz_tilt_um' in _kept:
            dz_tilt_um = _kept['dz_tilt_um']
        if 'dz_um' in _kept:
            dz_um = _kept['dz_um']
        if 'dz_unit_um' in _kept:
            dz_unit_um = _kept['dz_unit_um']
        if 'grid' in _kept:
            grid = _kept['grid']
        if 'half' in _kept:
            half = _kept['half']
        if 'half_need' in _kept:
            half_need = _kept['half_need']
        if 'mtf_refine_log' in _kept:
            mtf_refine_log = _kept['mtf_refine_log']
        if 'n_p' in _kept:
            n_p = _kept['n_p']
        if 'n_p0' in _kept:
            n_p0 = _kept['n_p0']
        if 'node_M' in _kept:
            node_M = _kept['node_M']
        if 'node_N' in _kept:
            node_N = _kept['node_N']
        if 'node_h' in _kept:
            node_h = _kept['node_h']
        if 'node_r' in _kept:
            node_r = _kept['node_r']
        if 'node_theta' in _kept:
            node_theta = _kept['node_theta']
        if 'pupil' in _kept:
            pupil = _kept['pupil']
        if 'pupil_T' in _kept:
            pupil_T = _kept['pupil_T']
        if 'r999' in _kept:
            r999 = _kept['r999']
        if 'r_eff' in _kept:
            r_eff = _kept['r_eff']
        if 'ray_cen' in _kept:
            ray_cen = _kept['ray_cen']
        if 'refine_log' in _kept:
            refine_log = _kept['refine_log']
        if 'ri_J' in _kept:
            ri_J = _kept['ri_J']
        if 'ri_Oy' in _kept:
            ri_Oy = _kept['ri_Oy']
        if 'ri_Oz' in _kept:
            ri_Oz = _kept['ri_Oz']
        if 'ri_T' in _kept:
            ri_T = _kept['ri_T']
        if 'ri_norm' in _kept:
            ri_norm = _kept['ri_norm']
        if 'ri_norm_obj' in _kept:
            ri_norm_obj = _kept['ri_norm_obj']
        if 'ri_obj' in _kept:
            ri_obj = _kept['ri_obj']
        if 'ri_theta' in _kept:
            ri_theta = _kept['ri_theta']
        if 's0' in _kept:
            s0 = _kept['s0']
        if 't0' in _kept:
            t0 = _kept['t0']
        if 'th_fail' in _kept:
            th_fail = _kept['th_fail']
        if 'th_max' in _kept:
            th_max = _kept['th_max']
        if 'th_req' in _kept:
            th_req = _kept['th_req']
        if 'theta' in _kept:
            theta = _kept['theta']
        if 'v' in _kept:
            v = _kept['v']
        if 'w' in _kept:
            w = _kept['w']
        P.update(_kept['P'])
        timings.update(_kept['timings'])
    t0 = time.time()
    ex = np.array([1.0, 0.0, 0.0])
    ey = np.array([0.0, 1.0, 0.0])
    T_nodes = pupil_T.T
    pad = int(math.ceil(0.5 * Q)) + 1
    Kp = K + 2 * pad
    qs = 2 if Q % 2 == 0 else 1
    c_ = Kp // 2
    keep = np.arange(c_ % qs, Kp, qs)
    if keep.size % 2 == 0:
        keep = keep[:-1]
    Ks = keep.size
    Rb = base_idx.size
    psf_native = np.zeros((C, Rb, dz_um.size, Ks, Ks), dtype=np.float32)
    mtf_freq = np.linspace(0.0, 2.0 / (2.0 * pitch_mm), int(P['n_mtf']))
    mtf_t = np.zeros((R, L, mtf_freq.size))
    mtf_s = np.zeros((R, L, mtf_freq.size))
    psf_capture = np.zeros((R, L))
    psf_cen = np.zeros((R, L, 2))
    g = (np.arange(K) - half) * delta
    E = np.exp(-2j * np.pi * np.outer(mtf_freq, g))
    Tt = lambda a: torch.as_tensor(np.stack(a), dtype=torch.float64, device=dev)
    corr_now = np.zeros((R, L))

    def jobs_for(nodes_i, mem, ref, dzv):
        ph, am, fa, fb, wts = ([], [], [], [], [])
        for i in nodes_i:
            sref = np.array([0.0, node_M[ref, i], node_N[ref, i]])
            tc = sum((sp.weights[w] * T_nodes[w, i] for w in mem))
            for w in mem:
                k_wave = 2.0 * math.pi / (wls[w] * 0.001)
                D = dzv / node_N[ref, i] * sref + np.array([0.0, node_h[ref, i] - node_h[w, i] - corr_now[i, w], 0.0])
                sx_, sy_, sz_ = (pupil[k][i, w].astype(np.float64) for k in ('sx', 'sy', 'sz'))
                ph.append(k_wave * (pupil['W'][i, w].astype(np.float64) + sx_ * D[0] + sy_ * D[1] + sz_ * D[2]))
                am.append(pupil['amp'][i, w].astype(np.float64) * np.sqrt(np.maximum(sz_, 0.0)))
                fa.append(k_wave * (sx_ * ex[0] + sy_ * ex[1] + sz_ * ex[2]))
                fb.append(k_wave * (sx_ * ey[0] + sy_ * ey[1] + sz_ * ey[2]))
                wts.append(sp.weights[w] * T_nodes[w, i] / max(tc, 1e-30))
        return (ph, am, fa, fb, wts)
    nb_chunk = max(1, int(400000000.0 // (K * K * 4 * max(L // C, 1))))
    for c in range(C):
        ref = int(sp.ref_index[c])
        mem = sp.channel_members(c)
        nstep = max(1, min(16, nb_chunk, int(300000000.0 // (len(mem) * J * 8.0 * 8.0))))
        for i0 in range(0, R, nstep):
            ids = list(range(i0, min(R, i0 + nstep)))
            ph, am, fa, fb, _ = jobs_for(ids, mem, ref, 0.0)
            psf_t, sums = mft_psf(Tt(ph), Tt(am), Tt(fa), Tt(fb), grid, grid, return_sum=True)
            psf = psf_t.cpu().numpy().astype(np.float64)
            sums = sums.cpu().numpy()
            for q, (i, w) in enumerate([(i, w) for i in ids for w in mem]):
                p = psf[q]
                lsf_t, lsf_s = (p.sum(1), p.sum(0))
                mtf_t[i, w] = np.abs(E @ lsf_t) / lsf_t.sum()
                mtf_s[i, w] = np.abs(E @ lsf_s) / lsf_s.sum()
                psf_cen[i, w] = [(lsf_s * g).sum() / max(lsf_s.sum(), 1e-30), (lsf_t * g).sum() / max(lsf_t.sum(), 1e-30)]
                psf_capture[i, w] = sums[q] * delta ** 2 / parseval_total(wls[w] * 0.001, max(T_nodes[w, i], 1e-30), n_p)
            del psf_t, psf
    chan_of = np.asarray(sp.channel_of, dtype=np.int64)
    cen_corr_dy = np.zeros((R, L))
    for w in range(L):
        refw = int(sp.ref_index[int(chan_of[w])])
        cen_corr_dy[:, w] = ray_cen[:, w, 1] + node_h[w] - node_h[refw] - psf_cen[:, w, 1]
    psf_cen[:, :, 1] += cen_corr_dy
    corr_now[:] = cen_corr_dy
    in_f = node_r <= 1.0 + 1e-09
    corr_info = {'definition': "per node and wavelength: geometric energy-flux centroid of the ray bundle (stop grid n_p_ray, coverage-weighted) minus the first moment of the in-window flux-weighted Debye PSF (meridional, dz = 0, perpendicular plane); the renderer shifts each wavelength's PSF by it", 'n_p_ray': int(n_p0), 'max_abs_px_r_le_1': float(np.abs(cen_corr_dy[in_f]).max() / pitch_mm) if in_f.any() else 0.0, 'max_abs_px': float(np.abs(cen_corr_dy).max() / pitch_mm)}
    log(f'first-moment correction (ray flux centroid - Debye centroid): max {corr_info['max_abs_px_r_le_1']:.4f} px (r <= 1), {corr_info['max_abs_px']:.4f} px (all nodes)')
    psf_native_skipped = K > PSF_NATIVE_MAX_K
    if psf_native_skipped:
        psf_native = np.zeros((C, 0, dz_um.size, 1, 1), dtype=np.float32)
        log(f'psf_native skipped (window {K} > {PSF_NATIVE_MAX_K} samples; reference table only)')
    for c in range(C) if not psf_native_skipped else []:
        ref = int(sp.ref_index[c])
        mem = sp.channel_members(c)
        for k_dz, dzv in enumerate(dz_um * 0.001):
            for j0 in range(0, Rb, 11):
                bids = list(base_idx[j0:j0 + 11])
                ph, am, fa, fb, wts = jobs_for(bids, mem, ref, dzv)
                psf = mft_psf(Tt(ph), Tt(am), Tt(fa), Tt(fb), grid, grid).reshape(len(bids), len(mem), K, K)
                wt = torch.as_tensor(np.array(wts).reshape(len(bids), len(mem)), dtype=torch.float32, device=dev)
                chan = (psf * wt[:, :, None, None]).sum(1)
                nat_ = box_integrate(chan, delta, pitch_mm, pad=pad)[:, keep][:, :, keep]
                psf_native[c, j0:j0 + len(bids), k_dz] = (nat_ / nat_.sum((1, 2), keepdim=True)).cpu().numpy()
                del psf, chan, nat_
    timings['psf_s'] = time.time() - t0
    log(f'PSF tables: {timings['psf_s']:.1f} s ({C}x{Rb}x{dz_um.size} channel PSFs, dz +-{dz_max_um} um; optical MTF + energy capture at all {R} nodes)')
    in_field = node_r <= 1.0 + 1e-09
    cap_ch = []
    for c in range(C):
        mem = sp.channel_members(c)
        rho_ = sp.weights[mem][None] * pupil_T[:, mem]
        rho_ = rho_ / np.maximum(rho_.sum(1, keepdims=True), 1e-30)
        cap_ch.append((rho_ * psf_capture[:, mem]).sum(1))
    cap_ch = np.array(cap_ch)
    node_cen = np.zeros((C, R, 2))
    for c in range(C):
        mem = sp.channel_members(c)
        rho_ = sp.weights[mem][None] * pupil_T[:, mem]
        rho_ = rho_ / np.maximum(rho_.sum(1, keepdims=True), 1e-30)
        node_cen[c] = (rho_[:, :, None] * psf_cen[:, mem, :]).sum(1)
    flat_r = np.zeros((C, ri_theta.size))
    flat_v = np.zeros((C, ri_theta.size))
    for c in range(C):
        ref = int(sp.ref_index[c])
        rs_ = np.interp(ri_theta, theta, ct.h[ref])
        rl_ = rs_ + np.interp(ri_theta, node_theta, node_cen[c, :, 1])
        ric = ri_J[c] * sum((sp.weights[w] * ri_T[w] for w in sp.channel_members(c))) / ri_norm_obj[c]
        drs, drl = (np.gradient(rs_, ri_theta), np.gradient(rl_, ri_theta))
        with np.errstate(divide='ignore', invalid='ignore'):
            jac = rs_ / rl_ * (drs / drl)
        jac[0] = (drs[0] / drl[0]) ** 2
        fv = ric * jac
        flat_r[c] = rl_ / rho_max_mm
        flat_v[c] = fv / fv[0]
    capture = {'definition': 'energy of the flux-weighted Debye PSF inside the PSF window / physical Parseval total lambda^2 pi T / dP^4 (dz = 0, perpendicular plane); the renderer keeps the in-window kernel at this energy and re-adds 1 - capture as a smooth r^-3 halo outside the window', 'window_half_um': half * delta * 1000.0, 'window_half_needed_um': half_need * delta * 1000.0, 'window_capped': bool(capped), 'psf_half_max': int(psf_half_max), 'channel_min_r_le_1': [float(cap_ch[c][in_field].min()) for c in range(C)], 'channel_max_r_le_1': [float(cap_ch[c][in_field].max()) for c in range(C)], 'lost_by_node_rgb': [[round(float(1.0 - v), 6) for v in cap_ch[c]] for c in range(C)], 'node_r': [round(float(v), 6) for v in node_r]}
    log(f'energy capture in the PSF window (r <= 1): ' + ', '.join((f'{sp.channels[c]} {capture['channel_min_r_le_1'][c]:.4f}-{capture['channel_max_r_le_1'][c]:.4f}' for c in range(C))))
    timings['total_s'] = time.time() - t_all
    gpu_peak = torch.cuda.max_memory_allocated() / 1000000000.0 if dev.type == 'cuda' else 0.0
    from lensrestore.engine.optrender import VERSION
    blk = sensor_cfg.get('spectral') or {}
    meta = {'version': TABLE_VERSION, 'impl': TABLES_IMPL, 'optrender_version': VERSION, 'design': unit.design, 'seed': unit.seed, 'tag': unit.tag, 'unit_hash': unit.unit_hash, 'prescription_hash': unit.prescription_hash, 'misalignment': unit.mis.to_dict(), 'tolerance_values': unit.tolerances, 'refocus': unit.refocus, 'prescription_doc': unit.pres.to_doc(stop_radius_mm=unit.stop_radius_mm), 'spectral': sp.to_dict(), 'spectral_config_sha256': spectral_config_sha(blk) if blk else None, 'spectral_selection': sel_report, 'sensor': {k: sensor_cfg[k] for k in ('name', 'width_px', 'height_px', 'pixel_pitch_um')}, 'sensor_config': sensor_cfg.get('_path'), 'z_ref_mm': z_ref, 'z_xp_mm': z_xp, 'r_stop_mm': unit.stop_radius_mm, 'plate_scale_mm': s0, 'rho_max_mm': rho_max_mm, 'pitch_mm': pitch_mm, 'r_table_max': P['r_table_max'], 'r_table_max_eff': r_eff, 'chief_tir_cliff_deg': math.degrees(th_fail) if th_fail < th_req else None, 'theta_max_deg': math.degrees(th_max), 'Q': Q, 'psf_delta_mm': delta, 'psf_K': K, 'psf_pad': pad, 'psf_native_delta_mm': delta * qs, 'psf_native_K': int(Ks), 'dz_unit_um': dz_unit_um, 'dz_tilt_um': dz_tilt_um, 'focus_range_um': float(P['focus_range_um']), 'psf_half_max': int(psf_half_max), 'psf_window_note': "PSF window / pupil grid sized for the unit's sensor-defocus range dz_unit_um (corner tilt + 2 um + focus_range_um); energy outside the window is not renormalised away: it is reported in 'capture' and re-added by the renderer as a smooth halo", 'capture': capture, 'flux_weighting': 'a_j sqrt(s_j . n) (detector flux S.n)', 'centroid_correction': corr_info, 'psf_native_skipped': bool(psf_native_skipped), 'n_p': int(n_p), 'n_p_requested': int(n_p0), 'n_p_ri': int(P['n_p_ri']), 'J': J, 'geometric_r999_um': r999 * 1000.0, 'dz_um': dz_um.tolist(), 'timings': timings, 'node_refinement': refine_log, 'node_refinement_mtf': mtf_refine_log, 'n_nodes': int(R), 'device': str(dev), 'gpu_peak_gb': gpu_peak, 'params': {k: P[k] for k in DEFAULTS}, 'created': time.strftime('%Y-%m-%d %H:%M:%S'), 'reference_sphere': 'centre = chief-ray intercept on z_ref (per wavelength); radius = |P_c - E|, E = chief ray at the paraxial exit pupil plane z_xp (G)', 'psf_table_frame': 'meridional (field along +Y = rows), sensor perpendicular to the axis at z_ref + dz'}
    arrays = {'chief_theta': theta, 'chief_h': ct.h, 'chief_M': ct.M, 'chief_N': ct.N, 'ri_theta': ri_theta, 'ri_T': ri_T, 'ri_Oz': ri_Oz, 'ri_Oy': ri_Oy, 'ri_norm': ri_norm, 'ri_obj': ri_obj, 'ri_J': ri_J, 'ri_norm_obj': ri_norm_obj, 'node_r': node_r, 'node_theta': node_theta, 'node_base_idx': base_idx, 'base_r': base_r, 'node_h': node_h, 'node_M': node_M, 'node_N': node_N, 'pupil_W': pupil['W'], 'pupil_amp': pupil['amp'], 'pupil_sx': pupil['sx'], 'pupil_sy': pupil['sy'], 'pupil_sz': pupil['sz'], 'pupil_T': pupil_T, 'psf_capture': psf_capture, 'dz_um': dz_um, 'node_centroid_dx': node_cen[:, :, 0], 'node_centroid_dy': node_cen[:, :, 1], 'node_cen_corr_dy': cen_corr_dy, 'flat_ri_model_r': flat_r, 'flat_ri_model': flat_v, 'psf_native': psf_native, 'mtf_freq': mtf_freq, 'mtf_t': mtf_t, 'mtf_s': mtf_s}
    log(f'tables done in {timings['total_s']:.1f} s on {dev} (GPU peak {gpu_peak:.2f} GB)')
    return UnitTables(meta, arrays)

def size_tables(unit: OpticalUnit, sensor_cfg: Optional[dict]=None, device: Optional[str]='auto', focus_range_um: Optional[float]=None, tolerance_cfg: Optional[dict]=None, verbose: bool=False, **kw) -> dict:
    P = dict(DEFAULTS)
    P.update({k: v for k, v in kw.items() if v is not None})
    if focus_range_um is not None:
        P['focus_range_um'] = float(focus_range_um)
    P['focus_range_um'] = float(P['focus_range_um'])
    P['spectral_counts'] = _counts_key(P['spectral_counts'])
    psf_half_max = int(P.pop('psf_half_max', PSF_HALF_MAX))
    dev = _pick_device(device)
    t_all = time.time()
    log = (lambda *a: print('[optrender.tables]', *a, flush=True)) if verbose else lambda *a: None
    sensor_cfg = sensor_cfg or load_sensor_config()
    tol = tolerance_cfg or load_tolerance_config()
    sp, _ = _spectral_for(unit, sensor_cfg, None, dev, P, log, psf_half_max)
    pitch_mm = float(sensor_cfg['pixel_pitch_um']) * 0.001
    rho_max_mm = 0.5 * math.hypot(sensor_cfg['width_px'], sensor_cfg['height_px']) * pitch_mm
    wls = list(sp.wavelengths_um)
    L = len(wls)
    tr = Tracer(unit.pres, wls, stop_radius_mm=unit.stop_radius_mm, device=dev)
    gref = int(sp.ref_index[1])
    z_ref = tr.z_image
    z_xp = unit.pres.paraxial(wls[gref])['z_exit_pupil']
    h_max = P['r_table_max'] * rho_max_mm
    hi_deg = min(60.0, 1.25 * unit.pres.hfov_deg)
    th_req = corner_angle(tr, h_max, gref, z_ref, hi_deg=hi_deg)
    th_fail = min((chief_fail_angle(tr, w, z_ref, hi_deg=hi_deg) for w in range(L)))
    th_max = min(th_req, th_fail * (1.0 - 1e-06))
    theta = np.linspace(0.0, th_max, int(P['n_chief']))
    ct = chief_table(tr, theta, z_ref)
    r_eff = float(ct.h[gref, -1]) / rho_max_mm
    base_r = np.linspace(0.0, r_eff, int(P['n_psf_nodes']))
    theta_of_r = lambda rr_: np.interp(rr_ * rho_max_mm, ct.h[gref], theta)
    node_r, _ = refine_nodes(tr, base_r, theta_of_r, gref, z_ref, z_xp, n_p=int(P['n_p_refine']), tol_waves=float(P['refine_tol_waves']), tol_amp=float(P['refine_tol_amp']), dr_min=float(P['refine_dr_min']), max_nodes=int(P['refine_max_nodes']), log=log)
    node_theta = theta_of_r(node_r)
    R = node_r.size
    Q = int(P['Q'])
    delta = pitch_mm / Q
    lam_min, lam_max = (min(wls) * 0.001, max(wls) * 0.001)
    from lensrestore.engine.optrender.sensor import SensorGeometry
    sg = SensorGeometry.from_config(sensor_cfg, z_img_mm=z_ref, mis=unit.mis)
    O_, ea_, eb_, _ = sg.frame()
    hw_, hh_ = (0.5 * sensor_cfg['width_px'] * pitch_mm, 0.5 * sensor_cfg['height_px'] * pitch_mm)
    dzc = [abs((O_ + a_ * ea_ + b_ * eb_)[2] - z_ref) for a_ in (-hw_, hw_) for b_ in (-hh_, hh_)]
    dz_unit_um = 1000.0 * max(dzc) / math.cos(math.radians(39.0)) + 2.0 + float(P['focus_range_um'])
    n_p0 = int(P['n_p'])
    nb = trace_bundles(tr, np.repeat(node_theta, L), np.tile(np.arange(L), R), z_ref, z_xp, n_p=n_p0, geometric=True)
    J0 = nb['W'].shape[1]
    rs = lambda a, J=J0: a.reshape(R, L, J)
    r999 = _spot_r999(sp, rs, nb, nb['h'].reshape(R, L).T.copy(), nb['Mc'].reshape(R, L).T.copy(), nb['Nc'].reshape(R, L).T.copy(), dz_unit_um, R)
    ext = _beam_extent(nb)
    del nb
    N_eff = 1.0 / max(ext, 0.001)
    half_need = int(math.ceil((r999 + 6.0 * lam_max * N_eff) / delta))
    half = int(min(max(half_need, 30), psf_half_max))
    need = (half * delta + min(r999, psf_half_max * delta)) * 1.05
    period0 = lam_min / (ext / n_p0)
    n_p = n_p0 if period0 >= need else int(math.ceil(n_p0 * need / period0 / 8.0) * 8)
    return {'counts': sp.counts(), 'L': L, 'psf_K': 2 * half + 1, 'half_needed': half_need, 'window_capped': half_need > psf_half_max, 'n_p': int(n_p), 'J': int(pupil_grid(int(n_p))[0].size), 'R_opd': int(R), 'r999_um': r999 * 1000.0, 'window_half_um': half * delta * 1000.0, 'dz_unit_um': dz_unit_um, 'focus_range_um': float(P['focus_range_um']), 't_s': time.time() - t_all}

def tables_path(unit: OpticalUnit) -> Path:
    if unit.dir is None:
        raise ValueError('unit has no directory (save it first)')
    return Path(unit.dir) / 'tables.npz'

def load_or_build_tables(unit: OpticalUnit, device: Optional[str]='auto', force: bool=False, path: Optional[Path]=None, focus_range_um: Optional[float]=None, pupil_storage: Optional[str]=None, **kw) -> UnitTables:
    if pupil_storage not in (None,) + PUPIL_STORAGES:
        raise ValueError(f'pupil_storage {pupil_storage!r}: one of {PUPIL_STORAGES}')
    t = _load_or_build_tables(unit, device=device, force=force, path=path, focus_range_um=focus_range_um, pupil_storage=pupil_storage, **kw)
    return t

def _load_or_build_tables(unit: OpticalUnit, device: Optional[str]='auto', force: bool=False, path: Optional[Path]=None, focus_range_um: Optional[float]=None, pupil_storage: Optional[str]=None, **kw) -> UnitTables:
    path = Path(path) if path is not None else tables_path(unit)
    want = dict(DEFAULTS)
    want.update({k: v for k, v in kw.items() if k in DEFAULTS and v is not None})
    want['spectral_counts'] = _counts_key(want['spectral_counts'])
    F = float(focus_range_um if focus_range_um is not None else want.get('focus_range_um', 0.0))
    want.pop('focus_range_um', None)
    if path.exists() and (not force):
        try:
            with np.load(path, allow_pickle=False) as z:
                meta = json.loads(str(z['meta_json']))
            sp_ok = True
            try:
                blk = load_sensor_config().get('spectral')
                sp_ok = meta.get('spectral_config_sha256') == (spectral_config_sha(blk) if blk else None) or str(want.get('spectral_counts', 'auto')).lower() == 'legacy'
            except Exception:
                pass
            if meta.get('version') == TABLE_VERSION and meta.get('impl') == TABLES_IMPL and (meta.get('unit_hash') == unit.unit_hash) and sp_ok and (float(meta.get('focus_range_um', 0.0)) >= F - 1e-09) and all((meta['params'].get(k) == v for k, v in want.items())) and ('psf_half_max' not in kw or int(meta.get('psf_half_max', -1)) == int(kw['psf_half_max'])) and (pupil_storage is None or meta.get('pupil_storage', 'float32') == pupil_storage):
                return UnitTables.load(path)
        except Exception:
            pass
    t = build_tables(unit, device=device, focus_range_um=F, **kw)
    if pupil_storage == 'q16':
        t.quantize_pupil()
    t.meta['cache_path'] = str(path)
    t.save(path)
    _stash.Stash(unit.dir, 'written').clear()
    return t
