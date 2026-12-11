from __future__ import annotations
import math
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence
import numpy as np
import torch
from lensrestore.engine.optrender.nufft import nufft_params, nufft_psf
from lensrestore.engine.optrender.psf import bin_native_kernel, box_integrate, decimate_centered, geometric_kernel, halo_kernel, mft_psf, parseval_total
from lensrestore.engine.optrender.scenes import ImageScene, Scene
from lensrestore.engine.optrender.sensor import SensorGeometry, load_sensor_config, native_window_fields, window_box
from lensrestore.engine.optrender.tables import UnitTables, _pick_device
PUPIL_KEYS = ('W', 'amp', 'sx', 'sy')

def _interp(x: torch.Tensor, xp: torch.Tensor, fp: torch.Tensor) -> torch.Tensor:
    idx = torch.searchsorted(xp, x.contiguous()).clamp(1, xp.numel() - 1)
    x0, x1 = (xp[idx - 1], xp[idx])
    t = ((x - x0) / torch.clamp(x1 - x0, min=1e-30)).clamp(0.0, 1.0)
    return fp[..., idx - 1] * (1 - t) + fp[..., idx] * t

class _DevPupil(dict):
    __slots__ = ('__weakref__',)
_PUPIL_DEV: dict = {}

@dataclass
class RenderResult:
    image: np.ndarray
    box: list
    bin: int
    info: dict = field(default_factory=dict)

class OpticalRenderer:

    def __init__(self, tables: UnitTables, sensor_cfg: Optional[dict]=None, device: Optional[str]='auto', psf_mode: str='wave', node_px: Optional[int]=None, S: Optional[int]=None, verbose: bool=False, mft_chunk: int=8, ri_mode: str='energy', focus_shift_um: float=0.0, halo: bool=True, halo_radius: float=32.0, psf_engine: str='nufft', nufft_w: int=6, nufft_sigma: float=1.6, kernel_cache_gb: float=0.6, tilt_dz: str='node', batch_conv: bool=True, share_symmetric: bool=True):
        self.t = tables
        self.cfg = sensor_cfg or load_sensor_config()
        self.dev = _pick_device(device)
        self.psf_mode = psf_mode
        if ri_mode not in ('energy', 'image'):
            raise ValueError("ri_mode: 'energy' (default, flux-exact) or 'image' (projected solid angle, check)")
        if psf_engine not in ('nufft', 'mft'):
            raise ValueError("psf_engine: 'nufft' (default, renderer 1.2) or 'mft' (dense reference)")
        if tilt_dz not in ('node', 'window'):
            raise ValueError("tilt_dz: 'node' (exact local defocus per node) or 'window' (validation study)")
        self.ri_mode = ri_mode
        self.psf_engine = psf_engine
        self.nufft_w = int(nufft_w)
        self.nufft_sigma = float(nufft_sigma)
        self.kernel_cache_bytes = float(kernel_cache_gb) * 1000000000.0
        self.tilt_dz = tilt_dz
        self.batch_conv = bool(batch_conv)
        self.node_px = node_px
        self.S = S
        self.verbose = verbose
        self.mft_chunk = mft_chunk
        m = tables.meta
        self.sp = tables.spectral
        self.C = self.sp.n_channels
        self.focus_shift_um = float(focus_shift_um)
        rng = float(m.get('focus_range_um', 0.0) or 0.0) + float(m.get('focus_extension', {}).get('focus_range_um', 0.0) or 0.0)
        self.focus_window_ok = abs(self.focus_shift_um) <= rng + 1e-09
        self.geom = SensorGeometry.from_config(self.cfg, z_img_mm=m['z_ref_mm'] + self.focus_shift_um * 0.001, mis=tables.misalignment)
        O, ea, eb, n = self.geom.frame()
        self.O, self.ea, self.eb, self.n = (O, ea, eb, n)
        self.halo = bool(halo)
        self.halo_radius = float(halo_radius)
        self._eps_tab = None
        self.p = self.geom.pitch_mm
        self.Q = int(m['Q'])
        self.delta = float(m['psf_delta_mm'])
        self.K = int(m['psf_K'])
        self.z_ref = float(m['z_ref_mm'])
        d = self.dev
        f64 = lambda a: torch.as_tensor(np.asarray(a), dtype=torch.float64, device=d)
        self.theta = f64(tables.chief_theta)
        self.h = f64(tables.chief_h)
        self.cM = f64(tables.chief_M)
        self.cN = f64(tables.chief_N)
        self.ri_theta = f64(tables.ri_theta)
        self.ri_Oz = f64(tables.ri_Oz)
        self.ri_Oy = f64(tables.ri_Oy)
        self.ri_norm = f64(tables.ri_norm)
        self.ri_T = f64(tables.ri_T)
        self.ri_J = f64(tables.ri_J)
        self.ri_norm_obj = f64(tables.ri_norm_obj)
        self.node_theta = np.asarray(tables.node_theta, dtype=np.float64)
        self.pupil = None
        self._kcache: dict = {}
        self._pcache: dict = {}
        self._ecache: dict = {}
        self._kbytes = 0.0
        self._pbytes = 0.0
        self.preview_cache_bytes = 500000000.0
        self._geo_cache: dict = {}
        self.stats = {'mft_psfs': 0, 'kernels': 0, 'psfs': 0, 't_psf_s': 0.0, 't_jobs_s': 0.0, 't_box_s': 0.0}
        self._fused_ok = None
        self.sync_timing = False
        self.share_symmetric = bool(share_symmetric)

    def set_focus_shift(self, focus_shift_um: float) -> None:
        dz = float(focus_shift_um)
        if abs(dz - self.focus_shift_um) < 1e-12:
            return
        m = self.t.meta
        rng = float(m.get('focus_range_um', 0.0) or 0.0) + float(m.get('focus_extension', {}).get('focus_range_um', 0.0) or 0.0)
        self.focus_shift_um = dz
        self.focus_window_ok = abs(dz) <= rng + 1e-09
        self.geom = SensorGeometry.from_config(self.cfg, z_img_mm=m['z_ref_mm'] + dz * 0.001, mis=self.t.misalignment)
        self.O, self.ea, self.eb, self.n = self.geom.frame()
        self.clear_kernel_cache()

    def _now(self) -> float:
        if self.sync_timing and self.dev.type == 'cuda':
            torch.cuda.synchronize(self.dev)
        return time.time()

    def clear_kernel_cache(self) -> None:
        self._kcache.clear()
        self._pcache.clear()
        self._ecache.clear()
        self._kbytes = 0.0
        self._pbytes = 0.0

    def engine_info(self) -> dict:
        if self.psf_mode != 'wave':
            return {'engine': 'geometric'}
        if self.psf_engine == 'mft':
            return {'engine': 'mft', 'mft_chunk': int(self.mft_chunk)}
        from lensrestore.engine.optrender.nufft import backend_info
        path = 'fused NVRTC kernel (pupil interpolation + phase + spreading) + pruned FFT' if self._fused_ok else 'torch spreading (index_add_) + pruned FFT' if self._fused_ok is False or self.dev.type != 'cuda' else 'fused NVRTC kernel on CUDA (compiled at first use)'
        return {**nufft_params(self.nufft_w, self.nufft_sigma), **backend_info(), 'path': path}

    @property
    def has_capture(self) -> bool:
        try:
            return 'psf_capture' in self.t.arrays
        except AttributeError:
            return False

    def capture_model(self, th: torch.Tensor, c: int) -> torch.Tensor:
        if self.psf_mode != 'wave' or not self.has_capture:
            return torch.ones_like(th)
        if self._eps_tab is None:
            tabs = []
            for cc in range(self.C):
                nt, e = self.t.capture_curve(cc)
                tabs.append((torch.as_tensor(nt, dtype=torch.float64, device=self.dev), torch.as_tensor(e, dtype=torch.float64, device=self.dev)))
            self._eps_tab = tabs
        nt, e = self._eps_tab[c]
        return _interp(th, nt, e)

    def window_half_native_px(self) -> float:
        return (self.K - 1) / 2.0 * self.delta / self.p

    def _ref(self, c: int) -> int:
        return int(self.sp.ref_index[c])

    def inverse_map(self, a: torch.Tensor, b: torch.Tensor, c: int, iters: int=6):
        w = self._ref(c)
        O = torch.as_tensor(self.O, dtype=torch.float64, device=self.dev)
        ea = torch.as_tensor(self.ea, dtype=torch.float64, device=self.dev)
        eb = torch.as_tensor(self.eb, dtype=torch.float64, device=self.dev)
        n = torch.as_tensor(self.n, dtype=torch.float64, device=self.dev)
        Qx = O[0] + a * ea[0] + b * eb[0]
        Qy = O[1] + a * ea[1] + b * eb[1]
        Qz = O[2] + a * ea[2] + b * eb[2]
        Yx, Yy = (Qx.clone(), Qy.clone())
        hw = self.h[w]
        for _ in range(iters):
            rho = torch.sqrt(Yx * Yx + Yy * Yy)
            th = _interp(rho, hw, self.theta)
            cph = torch.where(rho > 0, Yx / torch.clamp(rho, min=1e-30), torch.ones_like(rho))
            sph = torch.where(rho > 0, Yy / torch.clamp(rho, min=1e-30), torch.zeros_like(rho))
            M = _interp(th, self.theta, self.cM[w])
            N = _interp(th, self.theta, self.cN[w])
            sx, sy, sz = (M * cph, M * sph, N)
            num = n[0] * (O[0] - Yx) + n[1] * (O[1] - Yy) + n[2] * (O[2] - self.z_ref)
            tau = num / (n[0] * sx + n[1] * sy + n[2] * sz)
            Px = Yx + tau * sx
            Py = Yy + tau * sy
            Yx = Yx + (Qx - Px)
            Yy = Yy + (Qy - Py)
        rho = torch.sqrt(Yx * Yx + Yy * Yy)
        th = _interp(rho, hw, self.theta)
        phi = torch.atan2(Yy, Yx)
        self._last_inside = rho <= hw[-1] * (1.0 + 1e-09)
        self._last_Y = (Yx, Yy)
        return (th, phi, tau)

    def forward_map(self, uv: np.ndarray, c: int=1) -> np.ndarray:
        w = self._ref(c)
        uv = np.asarray(uv, dtype=np.float64)
        th = np.arctan(np.hypot(uv[:, 0], uv[:, 1]))
        ph = np.arctan2(uv[:, 1], uv[:, 0])
        hh = np.interp(th, self.t.chief_theta, self.t.chief_h[w])
        M = np.interp(th, self.t.chief_theta, self.t.chief_M[w])
        N = np.interp(th, self.t.chief_theta, self.t.chief_N[w])
        P = np.stack([hh * np.cos(ph), hh * np.sin(ph), np.full_like(hh, self.z_ref)], 1)
        s = np.stack([M * np.cos(ph), M * np.sin(ph), N], 1)
        tau = (self.O - P) @ self.n / (s @ self.n)
        Qp = P + tau[:, None] * s - self.O
        a, b = (Qp @ self.ea, Qp @ self.eb)
        return np.column_stack(self.geom.ab_to_pixel(a, b))

    def inverse_map_px(self, xy: np.ndarray, c: int=1) -> np.ndarray:
        a, b = self.geom.pixel_to_ab(xy[:, 0], xy[:, 1])
        th, ph, _ = self.inverse_map(torch.as_tensor(a, device=self.dev), torch.as_tensor(b, device=self.dev), c)
        th, ph = (th.cpu().numpy(), ph.cpu().numpy())
        return np.column_stack([np.tan(th) * np.cos(ph), np.tan(th) * np.sin(ph)])

    def _meridional(self, v: np.ndarray, phi: float) -> np.ndarray:
        xm = np.array([math.sin(phi), -math.cos(phi), 0.0])
        ym = np.array([math.cos(phi), math.sin(phi), 0.0])
        return np.array([v @ xm, v @ ym, v[2]])

    @staticmethod
    def _meridional_v(v: np.ndarray, phi: np.ndarray) -> np.ndarray:
        s, c = (np.sin(phi), np.cos(phi))
        return np.stack([v[0] * s - v[1] * c, v[0] * c + v[1] * s, np.full_like(phi, v[2])], -1)

    def ri(self, th: torch.Tensor, phi: torch.Tensor, c: int, j_tilt: Optional[torch.Tensor]=None) -> torch.Tensor:
        mem = self.sp.channel_members(c)
        if self.ri_mode == 'energy':
            num = torch.zeros_like(th)
            for w in mem:
                num = num + float(self.sp.weights[w]) * _interp(th, self.ri_theta, self.ri_T[w])
            out = _interp(th, self.ri_theta, self.ri_J[c]) * num / self.ri_norm_obj[c]
            return out if j_tilt is None else out * j_tilt
        n = self.n
        nz = float(n[2])
        nym = n[0] * torch.cos(phi) + n[1] * torch.sin(phi)
        num = torch.zeros_like(th)
        for w in mem:
            Oz = _interp(th, self.ri_theta, self.ri_Oz[w])
            Oy = _interp(th, self.ri_theta, self.ri_Oy[w])
            num = num + float(self.sp.weights[w]) * (nz * Oz + nym * Oy)
        return num / self.ri_norm[c]

    def _pupil_dev(self):
        if self.pupil is None:
            arrays = getattr(self.t, 'arrays', None)
            get = (lambda k: arrays[k]) if isinstance(arrays, dict) else lambda k: getattr(self.t, k)
            src = {k: get(f'pupil_{k}') for k in PUPIL_KEYS}
            qk = {k: f'pupil_{k}_q16' for k in PUPIL_KEYS}
            q = {k: get(qk[k]) if isinstance(arrays, dict) and qk[k] in arrays else None for k in PUPIL_KEYS}
            W = src['W']
            key = (tuple((id(v) for v in src.values())) + tuple((id(v) for v in q.values() if v is not None)), str(self.dev))
            ent = _PUPIL_DEV.get(key)
            pup = ent[1]() if ent is not None and ent[0]() is W else None
            if pup is None:
                pup = _DevPupil()
                for k in PUPIL_KEYS:
                    pup[k] = torch.as_tensor(src[k], device=self.dev)
                    if q[k] is not None:
                        pup[k + '_q'] = torch.as_tensor(np.asarray(q[k], dtype=np.float32), device=self.dev)
                for k_ in [k_ for k_, e_ in _PUPIL_DEV.items() if e_[0]() is None or e_[1]() is None]:
                    _PUPIL_DEV.pop(k_, None)
                try:
                    _PUPIL_DEV[key] = (weakref.ref(W), weakref.ref(pup))
                except TypeError:
                    pass
            self.pupil = pup
        return self.pupil

    def _gather_pupil(self, pup: dict, k: str, i0: torch.Tensor, w: torch.Tensor, wt: torch.Tensor) -> torch.Tensor:
        a0 = pup[k][i0, w]
        a1 = pup[k][i0 + 1, w]
        if k + '_q' in pup:
            q = pup[k + '_q']
            s0, o0 = (q[i0, w, 0:1].double(), q[i0, w, 1:2].double())
            s1, o1 = (q[i0 + 1, w, 0:1].double(), q[i0 + 1, w, 1:2].double())
            v0 = a0.double() * s0 + o0
            v1 = a1.double() * s1 + o1
        else:
            v0, v1 = (a0.double(), a1.double())
        return (1.0 - wt) * v0 + wt * v1

    def kernel_geometry(self, u_px: float, v_px: float, c: int) -> dict:
        a, b = self.geom.pixel_to_ab(np.array([u_px]), np.array([v_px]))
        th, ph, tau = self.inverse_map(torch.as_tensor(a, device=self.dev), torch.as_tensor(b, device=self.dev), c)
        return {'theta': float(th[0]), 'phi': float(ph[0]), 'tau': float(tau[0])}

    def _brackets(self, theta: float):
        nt = self.node_theta
        i0 = int(np.clip(np.searchsorted(nt, theta) - 1, 0, nt.size - 2))
        wt = float(np.clip((theta - nt[i0]) / (nt[i0 + 1] - nt[i0]), 0.0, 1.0))
        return (i0, wt)

    def _key(self, u: float, v: float, bin: int, S: int, tag=None):
        k = (round(u, 6), round(v, 6), bin, S, self.psf_mode)
        return k if tag is None else k + (tag,)

    @property
    def symmetric(self) -> bool:
        return bool(self.share_symmetric and self.t.misalignment.is_zero() and (self.tilt_dz == 'node'))

    def _canon(self, u: float, v: float):
        du, dv = (u - self.geom.cx, v - self.geom.cy)
        A, B = (abs(du), abs(dv))
        swap = B > A
        a, b = (B, A) if swap else (A, B)
        return (self.geom.cx + a, self.geom.cy + b, (swap, du < 0, dv < 0))

    @staticmethod
    def _apply_tr(k: torch.Tensor, tr) -> torch.Tensor:
        if tr is None or not (tr[0] or tr[1] or tr[2]):
            return k
        if tr[0]:
            k = k.transpose(-1, -2)
        dims = ([-1] if tr[1] else []) + ([-2] if tr[2] else [])
        if dims:
            k = torch.flip(k, dims)
        return k.contiguous()

    def node_kernels(self, nodes: list[tuple[float, float]], bin: int, S: int, tau_override: Optional[Sequence[float]]=None) -> list[torch.Tensor]:
        tag = None if tau_override is None else ('tau',) + tuple((round(float(v), 9) for v in tau_override))
        cache = self._kcache if bin == 1 else self._pcache
        sym = self.symmetric and tau_override is None
        out = [None] * len(nodes)
        todo = {}
        req = []
        for i, (u, v) in enumerate(nodes):
            cu, cv, tr = self._canon(u, v) if sym else (u, v, None)
            key = self._key(cu, cv, bin, S, tag)
            req.append((i, key, tr, self._key(u, v, bin, S, tag)))
            if key in cache:
                out[i] = self._apply_tr(cache[key], tr)
            elif key not in todo:
                todo[key] = (cu, cv)
        if todo:
            plan = self._kernel_plan(bin, S)
            Km = plan['K']
            chunk = max(1, int(600000000.0 // (self.C * (Km + 2 * plan.get('pad', 4) + 8) ** 2 * 4 * 6)))
            if self.psf_mode != 'wave':
                chunk = max(1, int(4000000.0 // (self.K * self.K)) * (4 if bin >= 2 else 1))
            items = list(todo.items())
            fresh = {}
            for c0 in range(0, len(items), chunk):
                part = items[c0:c0 + chunk]
                ks = self._compute_kernels([uv for _, uv in part], bin, S, plan, tau_override)
                for (key, _), (k, e) in zip(part, ks):
                    self._cache_put(key, k, binned=bin != 1)
                    self._ecache[key] = e
                    fresh[key] = k
                self.stats['kernels'] += len(part)
            for i, key, tr, akey in req:
                if out[i] is None:
                    k = fresh.get(key, cache.get(key))
                    out[i] = self._apply_tr(k, tr) if k is not None else None
        for i, key, tr, akey in req:
            if akey != key and key in self._ecache:
                self._ecache[akey] = self._ecache[key]
            if out[i] is None:
                out[i] = self.node_kernels([nodes[i]], bin, S, tau_override)[0]
        if sym:
            self.stats['kernels_shared_sym'] = self.stats.get('kernels_shared_sym', 0) + (len(nodes) - len(todo))
        return out

    def window_order_key(self, box: Sequence[int], step: float=128.0):
        xc, yc = ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
        du, dv = (xc - self.geom.cx, yc - self.geom.cy)
        if self.symmetric:
            a, b = sorted((abs(du), abs(dv)), reverse=True)
            return (int(a // step), b)
        row = int(dv // (4 * step))
        return (row, du if row % 2 == 0 else -du)

    def _compute_kernels(self, nodes: list[tuple[float, float]], bin: int, S: int, plan: dict, tau_override=None) -> list[tuple[torch.Tensor, np.ndarray]]:
        ua = np.array([u for u, _ in nodes])
        va = np.array([v for _, v in nodes])
        a_all, b_all = self.geom.pixel_to_ab(ua, va)
        maps = []
        for c in range(self.C):
            th_, ph_, tau_ = self.inverse_map(torch.as_tensor(a_all, device=self.dev), torch.as_tensor(b_all, device=self.dev), c)
            tau_np = tau_.cpu().numpy()
            if tau_override is not None:
                tau_np = np.full_like(tau_np, float(tau_override[c]))
            maps.append((th_.cpu().numpy(), ph_.cpu().numpy(), tau_np))
        if self.psf_mode == 'geometric':
            res = []
            for slot in range(len(nodes)):
                flds = [tuple((float(maps[c][q][slot]) for q in range(3))) for c in range(self.C)]
                res.append((self._geometric_node_kernel(flds, bin, S), np.ones(self.C)))
            return res
        t0 = time.time()
        jobs = self._wave_jobs(maps, len(nodes))
        self.stats['t_jobs_s'] += time.time() - t0
        pup = self._pupil_dev()
        Km, dm = (plan['K'], plan['delta'])
        half = (Km - 1) // 2
        grid = torch.as_tensor((np.arange(Km) - half) * dm, dtype=torch.float64, device=self.dev)
        Nn = len(nodes)
        acc = torch.zeros((Nn * self.C, Km, Km), dtype=torch.float32, device=self.dev)
        eps = np.zeros((Nn, self.C))
        J = int(pup['W'].shape[-1])
        nB = jobs['w'].size
        t1 = time.time()
        fused = self.psf_engine == 'nufft' and self.dev.type == 'cuda' and (self._fused_ok is not False)
        if fused:
            from lensrestore.engine.optrender.nufft import fused_debye_psfs
            dev = self.dev
            prm_t = torch.as_tensor(self._fused_params(jobs, dm), dtype=torch.float64, device=dev)
            i0_t = torch.as_tensor(jobs['i0'], dtype=torch.int32, device=dev)
            w_t = torch.as_tensor(jobs['w'], dtype=torch.int32, device=dev)
            rho_t = torch.as_tensor(jobs['rho'], dtype=torch.float32, device=dev)
            erho_t = torch.as_tensor(jobs['rho'] * dm * dm / jobs['P'], dtype=torch.float64, device=dev)
            dst_t = torch.as_tensor(jobs['slot'] * self.C + jobs['c'], dtype=torch.int64, device=dev)
            eps_t = torch.zeros(Nn * self.C, dtype=torch.float64, device=dev)
            Bf = 64
            done = True
            for j0 in range(0, nB, Bf):
                sl = slice(j0, min(nB, j0 + Bf))
                r = fused_debye_psfs(pup, i0_t[sl], w_t[sl], prm_t[sl], Km, dm, w=self.nufft_w, sigma=self.nufft_sigma)
                if r is None:
                    self._fused_ok = False
                    done = False
                    acc.zero_()
                    break
                psf, sums = r
                self._fused_ok = True
                self.stats['psfs'] += psf.shape[0]
                acc.index_add_(0, dst_t[sl], psf * rho_t[sl, None, None])
                eps_t.index_add_(0, dst_t[sl], sums * erho_t[sl])
                del psf, sums
            if done:
                eps = eps_t.reshape(Nn, self.C).cpu().numpy()
            fused = done
        Bj = int(max(8, min(256, 300000000.0 // (J * 96.0))))
        for j0 in range(0, nB, Bj) if not fused else []:
            sl = slice(j0, min(nB, j0 + Bj))
            T = lambda a, dt=torch.float64: torch.as_tensor(a[sl], dtype=dt, device=self.dev)
            i0_t, w_t = (T(jobs['i0'], torch.int64), T(jobs['w'], torch.int64))
            wt_t = T(jobs['wt'])[:, None]
            Wj = self._gather_pupil(pup, 'W', i0_t, w_t, wt_t)
            amp = self._gather_pupil(pup, 'amp', i0_t, w_t, wt_t)
            sx = self._gather_pupil(pup, 'sx', i0_t, w_t, wt_t)
            sy = self._gather_pupil(pup, 'sy', i0_t, w_t, wt_t)
            sz = torch.sqrt(torch.clamp(1.0 - sx * sx - sy * sy, min=0.0))
            kw = T(jobs['kw'])[:, None]
            D, EA, EB, NM = (T(jobs['D']), T(jobs['EA']), T(jobs['EB']), T(jobs['NM']))
            phase = kw * (Wj + sx * D[:, 0:1] + sy * D[:, 1:2] + sz * D[:, 2:3])
            fa = kw * (sx * EA[:, 0:1] + sy * EA[:, 1:2] + sz * EA[:, 2:3])
            fb = kw * (sx * EB[:, 0:1] + sy * EB[:, 1:2] + sz * EB[:, 2:3])
            flux = torch.sqrt(torch.clamp(sx * NM[:, 0:1] + sy * NM[:, 1:2] + sz * NM[:, 2:3], min=0.0))
            del Wj, sx, sy, sz
            if self.psf_engine == 'mft':
                psf, sums = mft_psf(phase, amp * flux, fa, fb, grid, grid, chunk=self.mft_chunk, return_sum=True)
                self.stats['mft_psfs'] += psf.shape[0]
            else:
                psf, sums = nufft_psf(phase, amp * flux, fa, fb, grid, grid, return_sum=True, w=self.nufft_w, sigma=self.nufft_sigma)
            del phase, fa, fb, flux, amp
            self.stats['psfs'] += psf.shape[0]
            rho = T(jobs['rho'], torch.float32)
            dst = T(jobs['slot'] * self.C + jobs['c'], torch.int64)
            acc.index_add_(0, dst, psf * rho[:, None, None])
            del psf
            s_np = sums.cpu().numpy()
            np.add.at(eps, (jobs['slot'][sl], jobs['c'][sl]), jobs['rho'][sl] * s_np * dm * dm / jobs['P'][sl])
        if self.dev.type == 'cuda':
            torch.cuda.synchronize(self.dev)
        self.stats['t_psf_s'] += time.time() - t1
        t2 = self._now()
        if plan['mode'] == 'native+kxk':
            nat = box_integrate(acc, dm, self.p, dtype=torch.float32)
            kb = bin_native_kernel(nat, bin, self.Q) if bin > 1 else nat
        else:
            kb = box_integrate(acc, dm, bin * self.p, pad=plan['pad'], dtype=torch.float32)
        del acc
        kr = decimate_centered(kb, plan['D'])
        kr = kr.reshape(Nn, self.C, kr.shape[-2], kr.shape[-1])
        if not kr.is_contiguous():
            kr = kr.contiguous()
        self.stats['t_box_s'] += self._now() - t2
        return [(kr[s], eps[s].copy()) for s in range(Nn)]

    @staticmethod
    def _fused_params(jobs: dict, delta: float) -> np.ndarray:
        B = jobs['w'].size
        prm = np.empty((B, 16), dtype=np.float64)
        prm[:, 0] = jobs['wt']
        prm[:, 1] = jobs['kw']
        prm[:, 2:5] = jobs['D']
        prm[:, 5:8] = jobs['EA']
        prm[:, 8:11] = jobs['EB']
        prm[:, 11:14] = jobs['NM']
        sref = jobs['SREF']
        prm[:, 14] = jobs['kw'] * delta * (sref * jobs['EA']).sum(1) - math.pi
        prm[:, 15] = jobs['kw'] * delta * (sref * jobs['EB']).sum(1) - math.pi
        return prm

    def _wave_jobs(self, maps: list, Nn: int) -> dict:
        t, sp = (self.t, self.sp)
        C = self.C
        L = int(sp.n_wavelengths)
        chan = np.asarray(sp.channel_of, dtype=np.int64)
        refc = np.asarray(sp.ref_index, dtype=np.int64)
        wls = np.asarray(sp.wavelengths_um, dtype=np.float64)
        TH = np.stack([maps[c][0] for c in range(C)])
        PH = np.stack([maps[c][1] for c in range(C)])
        TAU = np.stack([maps[c][2] for c in range(C)])
        nt = self.node_theta
        I0 = np.clip(np.searchsorted(nt, TH) - 1, 0, nt.size - 2)
        WT = np.clip((TH - nt[I0]) / (nt[I0 + 1] - nt[I0]), 0.0, 1.0)
        node_M, node_N, node_h = (np.asarray(x, dtype=np.float64) for x in (t.node_M, t.node_N, t.node_h))
        rC = refc[:, None]
        M_ref = node_M[rC, I0] * (1 - WT) + node_M[rC, I0 + 1] * WT
        N_ref = node_N[rC, I0] * (1 - WT) + node_N[rC, I0 + 1] * WT
        h_ref = node_h[rC, I0] * (1 - WT) + node_h[rC, I0 + 1] * WT
        I0w, WTw = (I0[chan], WT[chan])
        aw = np.arange(L)[:, None]
        h_w = node_h[aw, I0w] * (1 - WTw) + node_h[aw, I0w + 1] * WTw
        ccorr = getattr(t, 'node_cen_corr_dy', None)
        if ccorr is not None:
            cc_ = np.asarray(ccorr, dtype=np.float64)
            cw = cc_[I0w, aw] * (1 - WTw) + cc_[I0w + 1, aw] * WTw
        else:
            cw = np.zeros((L, Nn))
        pT = np.asarray(t.pupil_T, dtype=np.float64)
        PT = pT[I0w, aw] * (1 - WTw) + pT[I0w + 1, aw] * WTw
        riT = np.asarray(t.ri_T, dtype=np.float64)
        rth = np.asarray(t.ri_theta, dtype=np.float64)
        THw = TH[chan]
        Tw = np.stack([np.interp(THw[w], rth, riT[w]) for w in range(L)])
        swT = np.asarray(sp.weights, dtype=np.float64)[:, None] * Tw
        den = np.zeros((C, Nn))
        np.add.at(den, chan, swT)
        rho = swT / np.maximum(den[chan], 1e-30)
        tauw = TAU[chan]
        SREF = np.zeros((L, Nn, 3))
        SREF[..., 1] = M_ref[chan]
        SREF[..., 2] = N_ref[chan]
        D = np.zeros((L, Nn, 3))
        D[..., 1] = tauw * M_ref[chan] + (h_ref[chan] - h_w - cw)
        D[..., 2] = tauw * N_ref[chan]
        EA = self._meridional_v(np.asarray(self.ea, dtype=np.float64), PH)[chan]
        EB = self._meridional_v(np.asarray(self.eb, dtype=np.float64), PH)[chan]
        NM = self._meridional_v(np.asarray(self.n, dtype=np.float64), PH)[chan]
        n_p = int(t.meta['n_p'])
        P = parseval_total(wls[:, None] * 0.001, np.maximum(PT, 1e-30), n_p)
        kw = 2.0 * math.pi / (wls * 0.001)
        tr = lambda a: np.ascontiguousarray(np.swapaxes(a, 0, 1)).reshape((Nn * L,) + a.shape[2:])
        return {'slot': np.repeat(np.arange(Nn), L), 'w': np.tile(np.arange(L), Nn), 'c': np.tile(chan, Nn), 'i0': tr(I0w), 'wt': tr(WTw), 'rho': tr(rho), 'P': tr(P), 'D': tr(D), 'EA': tr(EA), 'EB': tr(EB), 'NM': tr(NM), 'kw': np.tile(kw, Nn), 'SREF': tr(SREF)}

    def node_capture(self, nodes: list[tuple[float, float]], bin: int=1, S: int=6) -> list[np.ndarray]:
        self.node_kernels(nodes, bin, S)
        keys = [self._key(u, v, bin, S) for u, v in nodes]
        return [self._ecache.get(k, np.ones(self.C)) for k in keys]

    def kernel_centroids(self, kernels: list, S: int) -> np.ndarray:
        if not kernels:
            return np.zeros((0, self.C, 2))
        return self._centroids_t(torch.stack([k for k in kernels]), S).cpu().numpy()

    @staticmethod
    def _centroids_t(kst: torch.Tensor, S: int) -> torch.Tensor:
        n = kst.shape[-1]
        mx = kst.sum(-2).to(torch.float64)
        my = kst.sum(-1).to(torch.float64)
        g = (torch.arange(n, dtype=torch.float64, device=kst.device) - (n - 1) / 2.0) / S
        s = mx.sum(-1).clamp(min=1e-30)
        return torch.stack([(mx * g).sum(-1) / s, (my * g).sum(-1) / s], -1)

    def _cache_put(self, key, k: torch.Tensor, limit_bytes: Optional[float]=None, binned: bool=False) -> None:
        cache = self._pcache if binned else self._kcache
        attr = '_pbytes' if binned else '_kbytes'
        limit = (self.preview_cache_bytes if binned else self.kernel_cache_bytes) if limit_bytes is None else float(limit_bytes)
        nb = k.numel() * k.element_size()
        used = getattr(self, attr)
        while cache and used + nb > limit:
            old = next(iter(cache))
            used -= cache[old].numel() * cache[old].element_size()
            del cache[old]
        cache[key] = k
        setattr(self, attr, used + nb)

    def _geometric_node_kernel(self, fields: list, bin: int, S: int) -> torch.Tensor:
        from lensrestore.engine.optrender.pupil import trace_bundles
        sp = self.sp
        if getattr(self, '_tracer', None) is None:
            self._tracer = self.t.tracer(device=self.dev)
        tr = self._tracer
        spacing = bin * self.p / S
        half = self._render_half(bin, S)
        ks = []
        for c, (th, ph, tau) in enumerate(fields):
            n_m = self._meridional(self.n, ph)
            ea_m = self._meridional(self.ea, ph)
            eb_m = self._meridional(self.eb, ph)
            ref = self._ref(c)
            mem = [int(w) for w in sp.channel_members(c)]
            nb = trace_bundles(tr, [th] * len(mem), mem, self.z_ref, self.t.meta['z_xp_mm'], n_p=int(self.t.meta['n_p']), geometric=True)
            k_ref = mem.index(ref)
            Qref = np.array([0.0, nb['h'][k_ref], self.z_ref]) + tau * np.array([0.0, nb['Mc'][k_ref], nb['Nc'][k_ref]])
            Tw = nb['T']
            rho_w = sp.weights[mem] * Tw / max(np.sum(sp.weights[mem] * Tw), 1e-30)
            aa, bb, ww = ([], [], [])
            for jj in range(len(mem)):
                X = np.stack([nb['dx'][jj], nb['h'][jj] + nb['dy'][jj], np.full_like(nb['dx'][jj], self.z_ref)], 1)
                s = np.stack([nb['Lr'][jj], nb['Mr'][jj], nb['Nr'][jj]], 1)
                lam = (Qref - X) @ n_m / (s @ n_m)
                Pt = X + lam[:, None] * s - Qref
                aa.append(Pt @ ea_m)
                bb.append(Pt @ eb_m)
                fw = nb['f'][jj]
                ww.append(fw / max(fw.sum(), 1e-30) * rho_w[jj])
            A = torch.as_tensor(np.concatenate(aa)[None], device=self.dev)
            Bt = torch.as_tensor(np.concatenate(bb)[None], device=self.dev)
            Wt = torch.as_tensor(np.concatenate(ww)[None], device=self.dev)
            ks.append(geometric_kernel(A, Bt, Wt, spacing, half, bin * self.p)[0])
        return torch.stack(ks, 0)

    def _kernel_plan(self, bin: int, S: int) -> dict:
        Q = self.Q
        Qc = 4
        if bin >= 2 and bin * Qc % S == 0:
            dc = self.p / Qc
            hc = int(math.ceil((self.K - 1) / 2 * self.delta / dc))
            K = 2 * hc + 1
            pad = int(math.ceil(0.5 * bin * Qc)) + 1
            return {'mode': 'coarse', 'delta': dc, 'K': K, 'D': bin * Qc // S, 'Kp': K + 2 * pad, 'pad': pad}
        if bin * Q % S:
            raise ValueError(f'S={S} must divide bin*Q={bin * Q}')
        pad = int(math.ceil(0.5 * Q)) + 1
        return {'mode': 'native+kxk', 'delta': self.delta, 'K': self.K, 'D': bin * Q // S, 'Kp': self.K + 2 * pad + (bin - 1) * Q, 'pad': pad}

    def _render_half(self, bin: int, S: int) -> int:
        plan = self._kernel_plan(bin, S)
        Kp, D = (plan['Kp'], plan['D'])
        c = Kp // 2
        n = len(range(c % D, Kp, D))
        if n % 2 == 0:
            n -= 1
        return (n - 1) // 2

    def _needs_jacobian(self) -> bool:
        return self.ri_mode == 'energy' and (not self.t.misalignment.is_zero() or abs(self.focus_shift_um) > 0.0)

    def _source_geometry(self, a2: torch.Tensor, b2: torch.Tensor, c: int, spacing_mm: float) -> dict:
        ny, nx = a2.shape
        th, ph, _ = self.inverse_map(a2.reshape(-1), b2.reshape(-1), c)
        us = (torch.tan(th) * torch.cos(ph)).reshape(ny, nx)
        vs = (torch.tan(th) * torch.sin(ph)).reshape(ny, nx)
        inside = self._last_inside.reshape(ny, nx)
        jt = None
        if self._needs_jacobian():
            Yx, Yy = (v.reshape(ny, nx) for v in self._last_Y)
            dYx_db, dYx_da = torch.gradient(Yx, spacing=spacing_mm)
            dYy_db, dYy_da = torch.gradient(Yy, spacing=spacing_mm)
            jt = (dYx_da * dYy_db - dYx_db * dYy_da).abs().reshape(-1)
        riw = torch.where(inside, self.ri(th, ph, c, j_tilt=jt).reshape(ny, nx), torch.zeros((ny, nx), dtype=th.dtype, device=th.device))
        return {'us': us, 'vs': vs, 'inside': inside, 'riw': riw, 'th': th}

    def _scene_irradiance(self, scene: Scene, a2: torch.Tensor, b2: torch.Tensor, c: int, foot: float, spacing_mm: float):
        g = self._source_geometry(a2, b2, c, spacing_mm)
        rad = scene.radiance(g['us'], g['vs'], footprint=foot)[c]
        return (rad.to(torch.float64) * g['riw'], g['th'], g['inside'])

    def _halo(self, scene, box: Sequence[int], bin: int, cent: Optional[torch.Tensor]):
        scenes = scene if isinstance(scene, (list, tuple)) else [scene]
        x0, y0, x1, y1 = (int(v) for v in box)
        Wo, Ho = (x1 - x0, y1 - y0)
        hc = self.window_half_native_px() / bin
        Rh = self.halo_radius * hc
        sh = max(1, int(hc // 3))
        kx0, kx1 = (int(math.floor((x0 - Rh) / sh)) - 1, int(math.ceil((x1 - 1 + Rh) / sh)) + 1)
        ky0, ky1 = (int(math.floor((y0 - Rh) / sh)) - 1, int(math.ceil((y1 - 1 + Rh) / sh)) + 1)
        dev = self.dev
        X = torch.arange(kx0, kx1 + 1, dtype=torch.float64, device=dev) * sh
        Y = torch.arange(ky0, ky1 + 1, dtype=torch.float64, device=dev) * sh
        un = bin * X + (bin - 1) / 2.0
        vn = bin * Y + (bin - 1) / 2.0
        Bm, Am = torch.meshgrid((vn - self.geom.cy) * self.p, (un - self.geom.cx) * self.p, indexing='ij')
        foot = sh * bin * self.p / float(self.t.meta['plate_scale_mm'])
        ker = torch.as_tensor(halo_kernel(hc, Rh, sh), dtype=torch.float64, device=dev)
        nk = ker.shape[-1]
        ny, nx = (Y.numel(), X.numel())
        Fh, Fw = (_nice(ny + nk - 1), _nice(nx + nk - 1))
        Kf = torch.fft.rfft2(ker, s=(Fh, Fw))
        outs = [torch.zeros((self.C, Ho, Wo), dtype=torch.float64, device=dev) for _ in scenes]
        lost_rng = [1.0, 0.0]
        xs = torch.arange(x0, x1, dtype=torch.float64, device=dev)
        ys = torch.arange(y0, y1, dtype=torch.float64, device=dev)
        hk = (nk - 1) // 2
        for c in range(self.C):
            geo = self._source_geometry(Am, Bm, c, sh * bin * self.p)
            lost = (1.0 - self.capture_model(geo['th'], c)).reshape(ny, nx)
            inside = geo['inside']
            if bool(inside.any()):
                lv = lost[inside]
                lost_rng = [min(lost_rng[0], float(lv.min())), max(lost_rng[1], float(lv.max()))]
            qx = xs[None, :].expand(Ho, Wo)
            qy = ys[:, None].expand(Ho, Wo)
            if cent is not None:
                qx = qx - cent[c, 0]
                qy = qy - cent[c, 1]
            fxq = ((qx - X[0]) / sh).clamp(0, nx - 1.000001)
            fyq = ((qy - Y[0]) / sh).clamp(0, ny - 1.000001)
            ix, iy = (fxq.floor().long(), fyq.floor().long())
            tx, ty = (fxq - ix, fyq - iy)
            for s_i, sc in enumerate(scenes):
                rad = sc.radiance(geo['us'], geo['vs'], footprint=foot)[c].to(torch.float64)
                src = rad * geo['riw'] * lost
                Hc = torch.fft.irfft2(torch.fft.rfft2(src, s=(Fh, Fw)) * Kf, s=(Fh, Fw))
                Hc = Hc[hk:hk + ny, hk:hk + nx]
                v00 = Hc[iy, ix]
                v01 = Hc[iy, ix + 1]
                v10 = Hc[iy + 1, ix]
                v11 = Hc[iy + 1, ix + 1]
                outs[s_i][c] = v00 * (1 - tx) * (1 - ty) + v01 * tx * (1 - ty) + v10 * (1 - tx) * ty + v11 * tx * ty
        info = {'model': 'r^-3 outside the kernel window square, unit energy inside r <= halo_radius x half width; amplitude 1 - eps_c(theta) (tables psf_capture); centred on the core centroid', 'window_half_out_px': hc, 'radius_out_px': Rh, 'coarse_spacing_out_px': sh, 'coarse_grid': [ny, nx], 'lost_fraction_range': lost_rng}
        return (outs if isinstance(scene, (list, tuple)) else outs[0], info)

    def _lattice(self, x0: int, y0: int, Wo: int, Ho: int, bin: int, S: int, node_px: int):
        half = self._render_half(bin, S)
        M = int(math.ceil(half / S)) + 1
        nfx = (Wo + 2 * M) * S
        nfy = (Ho + 2 * M) * S
        dev = self.dev
        fx = torch.arange(nfx, dtype=torch.float64, device=dev)
        fy = torch.arange(nfy, dtype=torch.float64, device=dev)
        xo = x0 - M + fx / S
        yo = y0 - M + fy / S
        un = bin * xo + (bin - 1) / 2.0
        vn = bin * yo + (bin - 1) / 2.0
        cx, cy = (self.geom.cx, self.geom.cy)
        iu = range(int(math.floor((float(un[0]) - cx) / node_px)), int(math.ceil((float(un[-1]) - cx) / node_px)) + 1)
        iv = range(int(math.floor((float(vn[0]) - cy) / node_px)), int(math.ceil((float(vn[-1]) - cy) / node_px)) + 1)
        nodes = [(cx + i * node_px, cy + j * node_px) for j in iv for i in iu]
        return {'M': M, 'nfx': nfx, 'nfy': nfy, 'un': un, 'vn': vn, 'iu': iu, 'iv': iv, 'nodes': nodes, 'half': half}

    def _conv_loop(self, Gs: torch.Tensor, lat: dict, kernels: list, x0: int, y0: int, Wo: int, Ho: int, bin: int, S: int, node_px: int) -> torch.Tensor:
        dev = self.dev
        nsc = Gs.shape[0]
        M, nfx, nfy, un, vn = (lat['M'], lat['nfx'], lat['nfy'], lat['un'], lat['vn'])
        Kr = kernels[0].shape[-1]
        hk = (Kr - 1) // 2
        out = torch.zeros((nsc, self.C, Ho, Wo), dtype=torch.float64, device=dev)
        pix_fx0 = M * S
        for (u_n, v_n), K in zip(lat['nodes'], kernels):
            lo_u = (u_n - node_px - (bin - 1) / 2.0) / bin
            hi_u = (u_n + node_px - (bin - 1) / 2.0) / bin
            lo_v = (v_n - node_px - (bin - 1) / 2.0) / bin
            hi_v = (v_n + node_px - (bin - 1) / 2.0) / bin
            i0 = max(int(math.floor((lo_u - (x0 - M)) * S)), 0)
            i1 = min(int(math.ceil((hi_u - (x0 - M)) * S)) + 1, nfx)
            j0 = max(int(math.floor((lo_v - (y0 - M)) * S)), 0)
            j1 = min(int(math.ceil((hi_v - (y0 - M)) * S)) + 1, nfy)
            if i1 <= i0 or j1 <= j0:
                continue
            wu = torch.clamp(1.0 - (un[i0:i1] - u_n).abs() / node_px, min=0.0)
            wv = torch.clamp(1.0 - (vn[j0:j1] - v_n).abs() / node_px, min=0.0)
            X = Gs[:, :, j0:j1, i0:i1].to(torch.float64) * (wv[:, None] * wu[None, :])[None, None]
            th_, tw_ = (j1 - j0, i1 - i0)
            nh, nw = (th_ + Kr - 1, tw_ + Kr - 1)
            Fh, Fw = (_nice(nh), _nice(nw))
            Y = torch.fft.irfft2(torch.fft.rfft2(X, s=(Fh, Fw)) * torch.fft.rfft2(K.to(torch.float64), s=(Fh, Fw))[None], s=(Fh, Fw))[..., :nh, :nw]
            fr0 = j0 - hk
            fc0 = i0 - hk
            m_lo = max(int(math.ceil((fr0 - pix_fx0) / S)), 0)
            m_hi = min(int(math.floor((fr0 + nh - 1 - pix_fx0) / S)), Ho - 1)
            n_lo = max(int(math.ceil((fc0 - pix_fx0) / S)), 0)
            n_hi = min(int(math.floor((fc0 + nw - 1 - pix_fx0) / S)), Wo - 1)
            if m_hi < m_lo or n_hi < n_lo:
                continue
            rr = pix_fx0 + torch.arange(m_lo, m_hi + 1, device=dev) * S - fr0
            cc = pix_fx0 + torch.arange(n_lo, n_hi + 1, device=dev) * S - fc0
            out[:, :, m_lo:m_hi + 1, n_lo:n_hi + 1] += Y[:, :, rr][:, :, :, cc]
        return out

    def _conv_batched(self, Gs: torch.Tensor, lat: dict, kernels: list, x0: int, y0: int, Wo: int, Ho: int, bin: int, S: int, node_px: int) -> Optional[torch.Tensor]:
        dev = self.dev
        getk = kernels if callable(kernels) else lambda a, b: kernels[a:b]
        M, nfx, nfy = (lat['M'], lat['nfx'], lat['nfy'])
        Lf = node_px * S / bin
        st = node_px / bin
        u0n, v0n = lat['nodes'][0]
        fu0 = ((u0n - (bin - 1) / 2.0) / bin - (x0 - M)) * S
        fv0 = ((v0n - (bin - 1) / 2.0) / bin - (y0 - M)) * S
        if abs(Lf - round(Lf)) > 1e-09 or abs(st - round(st)) > 1e-09 or abs(fu0 - round(fu0)) > 1e-06 or (abs(fv0 - round(fv0)) > 1e-06) or int(round(Lf)) % S:
            return None
        Lf, st, fu0, fv0 = (int(round(Lf)), int(round(st)), int(round(fu0)), int(round(fv0)))
        nu, nv = (len(lat['iu']), len(lat['iv']))
        nsc = Gs.shape[0]
        C = self.C
        Kr = 2 * self._render_half(bin, S) + 1
        hk = (Kr - 1) // 2
        P = 2 * Lf - 1
        hat = 1.0 - torch.abs(torch.arange(-(Lf - 1), Lf, dtype=torch.float32, device=dev)) / Lf
        hat2 = hat[:, None] * hat[None, :]
        pad_lo_u = max(0, Lf - 1 - fu0)
        pad_lo_v = max(0, Lf - 1 - fv0)
        end_u = fu0 + (nu - 1) * Lf + Lf
        end_v = fv0 + (nv - 1) * Lf + Lf
        pad_hi_u = max(0, end_u - nfx)
        pad_hi_v = max(0, end_v - nfy)
        Gp = torch.nn.functional.pad(Gs.reshape(nsc * C, nfy, nfx), (pad_lo_u, pad_hi_u, pad_lo_v, pad_hi_v))
        su = fu0 - Lf + 1 + pad_lo_u
        sv = fv0 - Lf + 1 + pad_lo_v
        Gp = Gp[:, sv:, su:]
        patches = Gp.unfold(1, P, Lf).unfold(2, P, Lf)
        patches = patches[:, :nv, :nu]
        if patches.shape[1] != nv or patches.shape[2] != nu:
            return None
        nh = P + Kr - 1
        Fh = _nice(nh)
        ps0 = fv0 - Lf + 1
        r0 = (hk - ps0) % S
        r0u = (hk - (fu0 - Lf + 1)) % S
        rows = torch.arange(r0, nh, S, device=dev)
        cols = torch.arange(r0u, nh, S, device=dev)
        nd_r, nd_c = (rows.numel(), cols.numel())
        m0v = (ps0 + r0 - hk) // S - M
        m0u = (fu0 - Lf + 1 + r0u - hk) // S - M
        Nn = nu * nv
        blocks = torch.empty((nsc * C, nd_r, nd_c, Nn), dtype=torch.float32, device=dev)
        per_node = C * (nsc + 1) * Fh * (Fh // 2 + 1) * 8 * 3
        ch = max(1, int(600000000.0 // per_node))
        pt = patches.reshape(nsc, C, Nn, P, P)
        for k0 in range(0, Nn, ch):
            k1 = min(Nn, k0 + ch)
            X = pt[:, :, k0:k1].permute(2, 0, 1, 3, 4).float() * hat2
            Xf = torch.fft.rfft2(X, s=(Fh, Fh))
            del X
            Kf = torch.fft.rfft2(torch.stack(getk(k0, k1)).float(), s=(Fh, Fh))[:, None]
            Y = torch.fft.irfft2(Xf * Kf, s=(Fh, Fh))
            del Xf, Kf
            Yd = Y[..., rows[:, None], cols[None, :]]
            del Y
            blocks[..., k0:k1] = Yd.permute(1, 2, 3, 4, 0).reshape(nsc * C, nd_r, nd_c, k1 - k0)
        Hf = (nv - 1) * st + nd_r
        Wf = (nu - 1) * st + nd_c
        folded = torch.nn.functional.fold(blocks.reshape(nsc * C, nd_r * nd_c, Nn), output_size=(Hf, Wf), kernel_size=(nd_r, nd_c), stride=(st, st))[:, 0]
        out = torch.zeros((nsc * C, Ho, Wo), dtype=torch.float32, device=dev)
        r_lo, r_hi = (max(0, -m0v), min(Hf, Ho - m0v))
        q_lo, q_hi = (max(0, -m0u), min(Wf, Wo - m0u))
        if r_hi > r_lo and q_hi > q_lo:
            out[:, m0v + r_lo:m0v + r_hi, m0u + q_lo:m0u + q_hi] = folded[:, r_lo:r_hi, q_lo:q_hi]
        return out.reshape(nsc, C, Ho, Wo).to(torch.float64)

    def render_region(self, scene, box: Sequence[int], bin: int=1, S: Optional[int]=None, node_px: Optional[int]=None, halo: Optional[bool]=None):
        many = isinstance(scene, (list, tuple))
        res = self._render_box(list(scene) if many else [scene], box, bin=bin, S=S, node_px=node_px, halo=halo)
        return res if many else res[0]

    def render_windows(self, scenes, boxes: Sequence[Sequence[int]], bin: int=1, S: Optional[int]=None, node_px: Optional[int]=None, halo: Optional[bool]=None, order: str='given') -> list:
        many = isinstance(scenes, (list, tuple))
        sl = list(scenes) if many else [scenes]
        idx = list(range(len(boxes)))
        if order == 'spatial':
            idx.sort(key=lambda i: self.window_order_key(boxes[i]))
        out = [[None] * len(boxes) for _ in sl]
        for i in idx:
            r = self._render_box(sl, boxes[i], bin=bin, S=S, node_px=node_px, halo=halo)
            for s_i in range(len(sl)):
                out[s_i][i] = r[s_i]
        return out if many else out[0]

    def _render_box(self, scenes: list, box: Sequence[int], bin: int=1, S: Optional[int]=None, node_px: Optional[int]=None, halo: Optional[bool]=None) -> list:
        t0 = self._now()
        S = int(S or self.S or (6 if bin == 1 else 4))
        node_px = int(node_px or self.node_px or (16 if bin == 1 else 64))
        x0, y0, x1, y1 = (int(v) for v in box)
        Wo, Ho = (x1 - x0, y1 - y0)
        lat = self._lattice(x0, y0, Wo, Ho, bin, S, node_px)
        M, nfx, nfy, un, vn = (lat['M'], lat['nfx'], lat['nfy'], lat['un'], lat['vn'])
        dev = self.dev
        cx, cy = (self.geom.cx, self.geom.cy)
        a1 = (un - cx) * self.p
        b1 = (vn - cy) * self.p
        A, B = torch.meshgrid(b1, a1, indexing='ij')
        a2, b2 = (B, A)
        nsc = len(scenes)
        Gs = torch.empty((nsc, self.C, nfy, nfx), dtype=torch.float32, device=dev)
        foot = bin * self.p / S / float(self.t.meta['plate_scale_mm'])
        use_halo = (self.halo if halo is None else bool(halo)) and self.psf_mode == 'wave' and self.has_capture
        dark = 0
        eps_rng = [1.0, 0.0]
        for c in range(self.C):
            geo = self._source_geometry(a2, b2, c, bin * self.p / S)
            e = None
            inside = geo['inside']
            if use_halo:
                e = self.capture_model(geo['th'], c).reshape(nfy, nfx)
                if bool(inside.any()):
                    ev = e[inside]
                    eps_rng = [min(eps_rng[0], float(ev.min())), max(eps_rng[1], float(ev.max()))]
            w = geo['riw'] if e is None else geo['riw'] * e
            for s_i, sc in enumerate(scenes):
                Gs[s_i, c] = (sc.radiance(geo['us'], geo['vs'], footprint=foot)[c].to(torch.float64) * w).to(torch.float32)
            n_out = int((~inside).sum())
            if n_out:
                dark = dark + n_out
            del geo
        t_scene = self._now() - t0
        tau_override = None
        if self.tilt_dz == 'window' and self.psf_mode == 'wave':
            uc, vc = (bin * (x0 + x1 - 1) / 2.0 + (bin - 1) / 2.0, bin * (y0 + y1 - 1) / 2.0 + (bin - 1) / 2.0)
            tau_override = [self.kernel_geometry(uc, vc, c)['tau'] for c in range(self.C)]
        nodes = lat['nodes']
        Kr = 2 * self._render_half(bin, S) + 1
        t_k = [0.0]
        cen_parts: dict = {}
        hold = {'blk': -1, 'ks': None}
        NB = 64

        def getk(a: int, b: int) -> list:
            res_ = []
            for i_ in range(a, b):
                blk = i_ // NB
                if hold['blk'] != blk:
                    tk0 = self._now()
                    hold['ks'] = self.node_kernels(nodes[blk * NB:(blk + 1) * NB], bin, S, tau_override=tau_override)
                    hold['blk'] = blk
                    if use_halo and blk not in cen_parts:
                        cen_parts[blk] = self._centroids_t(torch.stack(hold['ks']), S)
                    t_k[0] += self._now() - tk0
                res_.append(hold['ks'][i_ - blk * NB])
            return res_
        t2 = self._now()
        out = None
        conv_mode = 'loop'
        if self.batch_conv:
            out = self._conv_batched(Gs, lat, getk, x0, y0, Wo, Ho, bin, S, node_px)
            conv_mode = 'batched' if out is not None else 'loop'
        if out is None:
            tk0 = self._now()
            kernels = self.node_kernels(nodes, bin, S, tau_override=tau_override)
            if use_halo:
                cen_parts = {0: torch.cat([self._centroids_t(torch.stack(kernels[k0:k0 + NB]), S) for k0 in range(0, len(kernels), NB)])}
            t_k[0] += self._now() - tk0
            out = self._conv_loop(Gs, lat, kernels, x0, y0, Wo, Ho, bin, S, node_px)
            del kernels
        hold['ks'] = None
        t_kern = t_k[0]
        t_conv = self._now() - t2 - t_kern
        info = {'S': S, 'node_px': node_px, 'n_nodes': len(nodes), 'kernel_size': Kr, 'margin_px': M, 'fine_grid': [nfy, nfx], 't_scene_s': t_scene, 't_kernels_s': t_kern, 't_conv_s': t_conv, 'conv_mode': conv_mode, 'samples_beyond_table': dark, 'psf_mode': self.psf_mode, 'psf_engine': self.psf_engine if self.psf_mode == 'wave' else 'geometric', 'focus_shift_um': self.focus_shift_um, 'tilt_dz': self.tilt_dz, 'n_scenes': nsc}
        if self.psf_mode == 'wave' and abs(self.focus_shift_um) > 0 and (not self.focus_window_ok):
            info['focus_window_warning'] = f"focus shift {self.focus_shift_um} um beyond the tables' focus range: PSF windows may truncate (energy reported in capture / halo)"
        t_cap0 = self._now()
        if self.psf_mode == 'wave':
            tag = None if tau_override is None else ('tau',) + tuple((round(float(v), 9) for v in tau_override))
            ea = np.array([self._ecache.get(self._key(u, v, bin, S, tag), np.ones(self.C)) for u, v in nodes])
            info['capture'] = {'kernel_eps_min': float(ea.min()), 'kernel_eps_max': float(ea.max())}
            if use_halo:
                a_n, b_n = self.geom.pixel_to_ab(np.array([u for u, _ in nodes]), np.array([v for _, v in nodes]))
                dev_max = 0.0
                for c in range(self.C):
                    th_n, _, _ = self.inverse_map(torch.as_tensor(a_n, device=dev), torch.as_tensor(b_n, device=dev), c)
                    em = self.capture_model(th_n, c).cpu().numpy()
                    dev_max = max(dev_max, float(np.max(np.abs(em - ea[:, c]))))
                info['capture'].update({'model_eps_range': eps_rng, 'kernel_vs_model_max_abs': dev_max, 'policy': 'core scaled by the table model eps_c(theta); 1 - eps re-added as halo'})
            else:
                info['capture']['policy'] = 'kernels normalised to 1 in the window (halo off)'
        info['t_capture_info_s'] = self._now() - t_cap0
        infos = [dict(info) for _ in scenes]
        if use_halo:
            t3 = self._now()
            iu, iv = (lat['iu'], lat['iv'])
            nu, nv = (len(iu), len(iv))
            cen = torch.cat([cen_parts[b_] for b_ in sorted(cen_parts)]).reshape(nv, nu, self.C, 2)
            pu = (bin * torch.arange(x0, x1, dtype=torch.float64, device=dev) + (bin - 1) / 2.0 - cx) / node_px - iu[0]
            pv = (bin * torch.arange(y0, y1, dtype=torch.float64, device=dev) + (bin - 1) / 2.0 - cy) / node_px - iv[0]
            pu = pu.clamp(0, nu - 1.000001)
            pv = pv.clamp(0, nv - 1.000001)
            iu0, iv0 = (pu.floor().long(), pv.floor().long())
            tu, tv = ((pu - iu0)[None, :, None], (pv - iv0)[:, None, None])
            c00 = cen[iv0][:, iu0]
            c01 = cen[iv0][:, iu0 + 1]
            c10 = cen[iv0 + 1][:, iu0]
            c11 = cen[iv0 + 1][:, iu0 + 1]
            cpix = c00 * (1 - tu)[..., None] * (1 - tv)[..., None] + c01 * tu[..., None] * (1 - tv)[..., None] + c10 * (1 - tu)[..., None] * tv[..., None] + c11 * tu[..., None] * tv[..., None]
            hals, hinfo = self._halo(list(scenes), [x0, y0, x1, y1], bin, cpix.permute(2, 3, 0, 1))
            for s_i in range(nsc):
                out[s_i] = out[s_i] + hals[s_i]
            hinfo['t_s'] = self._now() - t3
            for inf in infos:
                inf['halo'] = dict(hinfo)
        t_tot = self._now() - t0
        res = []
        img = out.to(torch.float32).cpu().numpy()
        for s_i in range(nsc):
            infos[s_i]['t_total_s'] = t_tot / nsc if nsc > 1 else t_tot
            infos[s_i]['t_box_total_s'] = t_tot
            res.append(RenderResult(img[s_i], [x0, y0, x1, y1], bin, infos[s_i]))
        return res

    def render(self, scene: Any, scene_fov: Optional[float]=None, window: Optional[Sequence[int]]=None, bin: int=1, allow_full_frame: bool=False, **kw) -> RenderResult:
        if not isinstance(scene, (Scene, list, tuple)):
            from lensrestore.engine.optrender.scenes import default_half_diag_tan
            scene = ImageScene(image=np.asarray(scene), half_diag_tan=scene_fov or default_half_diag_tan(self.t))
        W, H = (int(self.cfg['width_px']) // bin, int(self.cfg['height_px']) // bin)
        if window is None:
            if bin == 1 and (not allow_full_frame):
                raise RuntimeError('refusing to render a NATIVE 4000x3000 frame (test mode); use render_window / render_preview or pass allow_full_frame=True explicitly')
            return self._tiled(scene, bin, **kw)
        return self.render_region(scene, window, bin=bin, **kw)

    def _tiled(self, scene, bin: int, tile: int=250, **kw):
        many = isinstance(scene, (list, tuple))
        sl = list(scene) if many else [scene]
        W, H = (int(self.cfg['width_px']) // bin, int(self.cfg['height_px']) // bin)
        imgs = [np.zeros((self.C, H, W), dtype=np.float32) for _ in sl]
        info = {'tiles': 0, 't_total_s': 0.0}
        t0 = time.time()
        for y0 in range(0, H, tile):
            for x0 in range(0, W, tile):
                rs = self._render_box(sl, [x0, y0, min(x0 + tile, W), min(y0 + tile, H)], bin=bin, **kw)
                for s_i, r in enumerate(rs):
                    imgs[s_i][:, y0:y0 + r.image.shape[1], x0:x0 + r.image.shape[2]] = r.image
                info['tiles'] += 1
                info.update({k: v for k, v in rs[0].info.items() if k in ('S', 'node_px', 'kernel_size', 'psf_mode', 'psf_engine', 'conv_mode')})
        info['t_total_s'] = time.time() - t0
        info['kernels'] = self.stats['kernels']
        res = [RenderResult(im, [0, 0, W, H], bin, dict(info)) for im in imgs]
        return res if many else res[0]

    def render_preview(self, scene, bin: Optional[int]=None, **kw):
        bin = int(bin or self.cfg.get('test_mode', {}).get('preview_bin', 4))
        if bin < 2:
            raise ValueError('preview needs bin >= 2 (native full frames are refused in test mode)')
        return self.render(scene, bin=bin, **kw)

    def render_window(self, scene: Scene, field: Optional[Sequence[float]]=None, box: Optional[Sequence[int]]=None, size: int=256, bin: int=1, **kw) -> RenderResult:
        nb = window_box(self.cfg, field=field if box is None else None, box=box, size=size)
        if bin > 1:
            nb = [nb[0] // bin, nb[1] // bin, nb[2] // bin, nb[3] // bin]
        return self.render_region(scene, nb, bin=bin, **kw)

def _nice(n: int) -> int:
    n = max(int(n), 1)
    while True:
        m = n
        for p in (2, 3, 5):
            while m % p == 0:
                m //= p
        if m == 1:
            return n
        n += 1
_CTOR_KW = ('device', 'psf_mode', 'focus_shift_um', 'sensor_cfg', 'ri_mode', 'mft_chunk', 'psf_engine', 'nufft_w', 'nufft_sigma', 'kernel_cache_gb', 'tilt_dz', 'batch_conv', 'halo', 'halo_radius', 'share_symmetric')

def render_preview(tables: UnitTables, scene: Scene, bin: int=4, **kw) -> RenderResult:
    return OpticalRenderer(tables, **{k: v for k, v in kw.items() if k in _CTOR_KW}).render_preview(scene, bin=bin, **{k: v for k, v in kw.items() if k not in _CTOR_KW})

def render_window(tables: UnitTables, scene: Scene, field=None, box=None, size: int=256, **kw) -> RenderResult:
    return OpticalRenderer(tables, **{k: v for k, v in kw.items() if k in _CTOR_KW}).render_window(scene, field=field, box=box, size=size, **{k: v for k, v in kw.items() if k not in _CTOR_KW})
