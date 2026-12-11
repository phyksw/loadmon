from __future__ import annotations
import json
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
import torch
from scipy.optimize import least_squares
from lensrestore.engine.core.lens_state_v2 import PSFFieldV2
from lensrestore.engine.estimation.psf_quick import dots_v3 as DV
from lensrestore.engine.estimation.psf_quick import inband_v3 as IB
from lensrestore.engine.estimation.psf_quick import pupil_law_v3 as PL
from lensrestore.engine.physics.psf_v2 import DEFAULT_HALF_PX, channel_psfs_fine, node_coefficients, supersample_for
from lensrestore.engine.physics.zernike import rotate_fringe_coef
NSH = 13
NZ = 3 + NSH
PSF_V3_VERSION = 'psf-v3/2'
NODES_DEFAULT = np.linspace(0.0, 1.0, 21)
DEFOCUS_LAWS = ('paraxial', 'oblique')
FOCUS_ANCHORS = ('contract', 'measured')

class ThroughFocusMissing(RuntimeError):
    pass

class _OutOfTime(RuntimeError):
    pass

def make_template(state: Any, fno: float, *, nodes: Sequence[float]=NODES_DEFAULT, clip_lo: float=PL.CLIP_LO_DEFAULT, clip_hi: float=PL.CLIP_HI_DEFAULT) -> tuple[Any, dict]:
    import copy
    ps, info = PL.node_scales(state, nodes, clip_lo=clip_lo, clip_hi=clip_hi)
    C, K = np.asarray(state.spectral['wavelengths_um']).shape
    st = copy.copy(state)
    st.psf = PSFFieldV2(field_r=np.asarray(nodes, dtype=np.float64), zernike=np.zeros((len(nodes), C, K, 37)), fno=float(fno), pupil_scale_xy=ps, source='learn_v1:diffraction_limited')
    return (st, info)

def defocus_coefs(dz_um: float, lam_um: float, fno: float, *, law: str='paraxial', s_sag: float=1.0, s_tan: float=1.0, tan_chi: float=0.0) -> np.ndarray:
    out = np.zeros(37)
    if not dz_um:
        return out
    base = float(dz_um) / (16.0 * float(fno) ** 2 * float(lam_um))
    if law == 'paraxial':
        out[3] = base
        return out
    if law == 'oblique':
        cc = 1.0 / math.sqrt(1.0 + float(tan_chi) ** 2)
        a = 2.0 * base * float(s_sag) ** 2 / cc
        b = 2.0 * base * float(s_tan) ** 2 / cc ** 3
        out[3] = (a + b) / 4.0
        out[4] = (a - b) / 2.0
        return out
    raise ValueError(f'tf_defocus_law must be one of {DEFOCUS_LAWS}, got {law!r}')

class PanelModel:

    def __init__(self, tmpl: Any, p: Sequence[float], *, half_px: int=10, n_pupil: int=48, min_q: float=2.0, law: str='oblique', tan_chi: Optional[Sequence[float]]=None, ref_half_px: int=DEFAULT_HALF_PX, inband: str='off'):
        if law not in DEFOCUS_LAWS:
            raise ValueError(f'tf_defocus_law must be one of {DEFOCUS_LAWS}, got {law!r}')
        if inband not in IB.MODES:
            raise ValueError(f'psf_inband_tilt must be one of {IB.MODES}, got {inband!r}')
        if tmpl.psf.pupil_scale_xy is None:
            raise ValueError('PanelModel needs a template with pupil scales (make_template)')
        if int(ref_half_px) < int(half_px):
            raise ValueError('ref_half_px (kernel of the centroid reference) must not be smaller than half_px')
        self.tmpl = tmpl
        self.p = np.asarray(p, dtype=np.float64).reshape(1, 2)
        self.half, self.npup, self.law = (int(half_px), int(n_pupil), str(law))
        self.ref_half = int(ref_half_px)
        self.C = int(tmpl.n_channels)
        self.nc = [node_coefficients(tmpl, c, self.p, defocus=False) for c in range(self.C)]
        self.r = float(self.nc[0]['r'][0])
        self.S = [int(supersample_for(tmpl, [c], min_q=float(min_q))) for c in range(self.C)]
        self.lam = [np.asarray(self.nc[c]['wavelengths_um'], dtype=np.float64) for c in range(self.C)]
        self.wts = [np.asarray(self.nc[c]['weights'], dtype=np.float64) for c in range(self.C)]
        self.lref = [float((self.lam[c] * self.wts[c]).sum() / self.wts[c].sum()) for c in range(self.C)]
        self.fno = float(tmpl.psf.fno)
        self.z_tilt = float(np.asarray(tmpl.z_um(self.p, 0.0)).ravel()[0])
        self.ps = [np.asarray(self.nc[c]['pupil_scale'], dtype=np.float64).reshape(2) for c in range(self.C)]
        self.tan_chi = [0.0] * self.C if tan_chi is None else [float(v) for v in tan_chi]
        self.S_ref = []
        for c in range(self.C):
            need = 1.1 * max(1.0, float(self.ps[c].max())) * float(tmpl.pitch_um) / (float(self.lam[c].min()) * self.fno)
            s = max(3, int(math.ceil(need)) | 1)
            self.S_ref.append(int(min(s, self.S[c])))
        self.inband = str(inband)
        self.ib_z3 = [IB.z3_per_unit(self.lam[c], self.wts[c], self.ps[c][1], self.fno, float(tmpl.pitch_um)) for c in range(self.C)]
        self.ib_f3, self.ib_f8 = IB.split(self.inband)
        self.n_psf = 0

    def coef_local(self, X: np.ndarray, c: int, dz: Optional[float]=None, ib: Optional[Sequence[float]]=None) -> np.ndarray:
        X = np.atleast_2d(np.asarray(X, dtype=np.float64))
        a = np.zeros((len(X), 37))
        a[:, 3] = X[:, c]
        a[:, 4:4 + NSH] = X[:, 3:3 + NSH]
        out = a[:, None, :] * (self.lref[c] / self.lam[c])[None, :, None]
        if ib is not None:
            t = np.asarray(ib, dtype=np.float64).reshape(-1, 1) * self.ib_z3[c][None, :]
            out[:, :, 2] += self.ib_f3 * t
            out[:, :, 7] += self.ib_f8 * t
        if dz is not None:
            for k, lam in enumerate(self.lam[c]):
                out[:, k, 3] += self.z_tilt / (16.0 * self.fno ** 2 * lam)
                out[:, k, :] += defocus_coefs(float(dz), float(lam), self.fno, law=self.law, s_sag=self.ps[c][0], s_tan=self.ps[c][1], tan_chi=self.tan_chi[c])[None, :]
        return out

    def ref_centroid(self, c: int, Z: np.ndarray) -> np.ndarray:
        return np.asarray(self.psf_batch(c, Z, S=self.S_ref[c], half_px=self.ref_half)['centroid_px'], dtype=np.float64)

    def psf_batch(self, c: int, Z: np.ndarray, chunk: int=32, *, S: Optional[int]=None, half_px: Optional[int]=None) -> dict:
        B = len(Z)
        nc = dict(self.nc[c])
        ca, sa = nc['rotation']
        ca = np.repeat(np.asarray(ca, dtype=np.float64).reshape(1), B)
        sa = np.repeat(np.asarray(sa, dtype=np.float64).reshape(1), B)
        nc['zernike'] = rotate_fringe_coef(torch.as_tensor(Z, dtype=torch.float64), cos_sin=(torch.as_tensor(ca)[:, None], torch.as_tensor(sa)[:, None])).numpy()
        nc['pupil_scale'] = np.repeat(self.ps[c][None, :], B, 0)
        nc['rotation'] = (ca, sa)
        nc['vignetting'] = None if nc.get('vignetting') is None else np.repeat(np.asarray(nc['vignetting']).reshape(1), B)
        self.n_psf += B
        return channel_psfs_fine(self.tmpl, c, np.repeat(self.p, B, 0), S=int(S or self.S[c]), half_px=int(half_px or self.half), n_pupil=self.npup, coeffs=nc, chunk=chunk)

@dataclass
class PlaneChan:
    k: int
    c: int
    dz: float
    kc: np.ndarray
    pred: np.ndarray
    jac: np.ndarray
    rad: np.ndarray
    amp: np.ndarray
    patches: np.ndarray
    shift0: np.ndarray

@dataclass
class PanelData:
    roi_id: str
    p: np.ndarray
    r: float
    planes: list
    items: list
    info: dict = field(default_factory=dict)

@dataclass
class FitConfig:
    nfev: int = 14
    nfev_screen: int = 6
    keep: int = 2
    bound: float = 2.0
    sigma_rel: float = 0.01
    ridge_sigma: float = 0.33
    amp_sigma: float = 0.5
    amp_bounds: tuple = (0.4, 1.6)
    shift_sigma_focus_px: float = 0.07
    shift_sigma_tf_px: float = 0.2
    shift_bound_px: float = 3.0
    fd_step: float = 0.001
    half_px: int = 10
    hp: int = DV.HP_DEFAULT
    n_pupil: int = 48
    min_q: float = 2.0
    law: str = 'oblique'
    focus_anchor: str = 'contract'
    focus_pin_sigma_px: float = 0.0005
    ref_half_px: int = DEFAULT_HALF_PX
    grid_z4: tuple = (-0.45, -0.3, -0.15, 0.0, 0.15, 0.3)
    grid_z9: tuple = (-0.4, 0.4)
    inband: str = 'off'
    ib_bound: float = 4.0
    ib_sigma: float = 3.0
    ib_sigma_chain: float = 0.4
    ib_step: float = 0.02
    ib_two_signs: bool = True
    ib_start: float = 0.5
    ib_sign_margin: float = 0.03
    ib_sign: str = 'global'
    ib_r_min: float = 0.05

class PanelFit:

    def __init__(self, tmpl: Any, data: PanelData, cfg: FitConfig, deadline: Optional[float]=None):
        self.d, self.cfg, self.deadline = (data, cfg, deadline)
        tc = data.info.get('tan_chi')
        if cfg.focus_anchor not in FOCUS_ANCHORS:
            raise ValueError(f'psf_focus_anchor must be one of {FOCUS_ANCHORS}, got {cfg.focus_anchor!r}')
        self.anchor = str(cfg.focus_anchor)
        self.pm = PanelModel(tmpl, data.p, half_px=cfg.half_px, n_pupil=cfg.n_pupil, min_q=cfg.min_q, law=cfg.law, tan_chi=tc, ref_half_px=max(int(cfg.ref_half_px), int(cfg.half_px)), inband=cfg.inband)
        self.C = self.pm.C
        self.synth = [DV.PatchSynth(self.pm.S[c], cfg.half_px, cfg.hp) for c in range(self.C)]
        self.dzs = [float(p['dz_um']) for p in data.planes]
        self.k_focus = [k for k, dz in enumerate(self.dzs) if abs(dz) < 1e-09]
        self.items = list(data.items)
        self.nq = len(self.items)
        self.fit_ib = bool(cfg.inband in ('fit', 'coma') and float(data.r) > float(cfg.ib_r_min))
        self.n = NZ + 1 + 2 * self.nq + (1 if self.fit_ib else 0)
        self.i_ib = self.n - 1 if self.fit_ib else None
        self.ib_mean, self.ib_sig = (0.0, float(cfg.ib_sigma))
        self.i_amp = NZ
        self.s_meas = np.concatenate([it.shift0 for it in self.items]) if self.items else np.zeros(0)
        pin = self.anchor == 'contract'
        self.s0 = np.concatenate([np.zeros(2) if pin and abs(it.dz) < 1e-09 else it.shift0 for it in self.items]) if self.items else np.zeros(0)
        self.rows = [len(it.kc) * (2 * cfg.hp + 1) ** 2 for it in self.items]
        s_focus = float(cfg.focus_pin_sigma_px) if pin else float(cfg.shift_sigma_focus_px)
        self.s_sig = np.concatenate([[s_focus if abs(it.dz) < 1e-09 else cfg.shift_sigma_tf_px] * 2 for it in self.items]) if self.items else np.zeros(0)
        self.n_data = int(sum(self.rows))
        self._cache: dict = {}
        self.n_fun = self.n_jac = 0

    def x0(self, z: Optional[np.ndarray]=None, ib: float=0.0) -> np.ndarray:
        x = np.zeros(self.n)
        if z is not None:
            x[:NZ] = np.asarray(z, dtype=np.float64)[:NZ]
        x[self.i_amp] = 1.0
        x[NZ + 1:NZ + 1 + 2 * self.nq] = self.s0
        if self.fit_ib:
            x[self.i_ib] = float(ib)
        return x

    def bounds(self) -> tuple[np.ndarray, np.ndarray]:
        lo, hi = (np.full(self.n, -self.cfg.bound), np.full(self.n, self.cfg.bound))
        lo[self.i_amp], hi[self.i_amp] = self.cfg.amp_bounds
        lo[NZ + 1:NZ + 1 + 2 * self.nq] = self.s0 - self.cfg.shift_bound_px
        hi[NZ + 1:NZ + 1 + 2 * self.nq] = self.s0 + self.cfg.shift_bound_px
        if self.fit_ib:
            lo[self.i_ib], hi[self.i_ib] = (-self.cfg.ib_bound, self.cfg.ib_bound)
        return (lo, hi)

    def x_scale(self) -> np.ndarray:
        s = np.full(self.n, 0.05)
        s[self.i_amp] = 0.1
        s[NZ + 1:NZ + 1 + 2 * self.nq] = 0.1
        if self.fit_ib:
            s[self.i_ib] = 0.2
        return s

    def ib_of(self, x: np.ndarray) -> float:
        return float(x[self.i_ib]) if self.fit_ib else 0.0

    def shifts_of(self, x: np.ndarray) -> np.ndarray:
        return x[NZ + 1:NZ + 1 + 2 * self.nq]

    def _spectra(self, X: np.ndarray, c: int, ib: Optional[np.ndarray]=None) -> np.ndarray:
        V = len(X)
        Z = np.concatenate([self.pm.coef_local(X, c, dz, ib) for dz in self.dzs], 0)
        res = self.pm.psf_batch(c, Z)
        cen = np.array(res['centroid_px'], dtype=np.float64, copy=True)
        if self.anchor == 'contract':
            for k in self.k_focus:
                cen[k * V:(k + 1) * V] = self.pm.ref_centroid(c, Z[k * V:(k + 1) * V])
        H = self.synth[c].psf_spectrum(res['psf'], cen)
        n = H.shape[-1]
        return H.reshape(len(self.dzs), V, n, n).transpose(1, 0, 2, 3)

    def _check_time(self) -> None:
        if self.deadline is not None and time.time() > self.deadline:
            raise _OutOfTime()

    def _base(self, x: np.ndarray) -> list:
        key = x[:NZ].tobytes() + (x[self.i_ib:self.i_ib + 1].tobytes() if self.fit_ib else b'')
        if self._cache.get('key') != key:
            self._check_time()
            ib = np.array([self.ib_of(x)]) if self.fit_ib else None
            self._cache = {'key': key, 'H': [self._spectra(x[None, :NZ], c, ib)[0] for c in range(self.C)]}
        return self._cache['H']

    def _priors(self, x: np.ndarray) -> np.ndarray:
        cfg = self.cfg
        return np.concatenate([x[8:NZ] / cfg.ridge_sigma, [(x[self.i_amp] - 1.0) / cfg.amp_sigma], (self.shifts_of(x) - self.s0) / self.s_sig, [(self.ib_of(x) - self.ib_mean) / self.ib_sig] if self.fit_ib else []])

    def fun(self, x: np.ndarray) -> np.ndarray:
        self.n_fun += 1
        H = self._base(x)
        al, sg = (float(x[self.i_amp]), self.cfg.sigma_rel)
        out = []
        for q, it in enumerate(self.items):
            sy = self.synth[it.c]
            s = x[NZ + 1 + 2 * q:NZ + 3 + 2 * q]
            Hk = H[it.c][it.k:it.k + 1]
            for j in range(len(it.kc)):
                g = sy.patches(Hk, sy.dot_kernel(it.jac[j], it.rad[j], it.pred[j] + s - it.kc[j]))[0]
                out.append(((al * it.amp[j] * g - it.patches[j]) / (sg * it.amp[j])).ravel())
        out.append(self._priors(x))
        return np.concatenate(out)

    def jac(self, x: np.ndarray) -> np.ndarray:
        self.n_jac += 1
        cfg = self.cfg
        H = self._base(x)
        al, sg, h = (float(x[self.i_amp]), cfg.sigma_rel, cfg.fd_step)
        m2 = (2 * cfg.hp + 1) ** 2
        Jm = np.zeros((self.n_data + (NZ - 8) + 1 + 2 * self.nq + (1 if self.fit_ib else 0), self.n))
        Hv, cols, steps = ([], [], [])
        for c in range(self.C):
            cc = [c] + list(range(3, NZ))
            nv = len(cc) + (1 if self.fit_ib else 0)
            X = np.repeat(x[None, :NZ], nv, 0)
            X[np.arange(len(cc)), cc] += h
            ibv = None
            if self.fit_ib:
                ibv = np.full(nv, self.ib_of(x))
                ibv[-1] += cfg.ib_step
            Hv.append(self._spectra(X, c, ibv))
            cols.append(cc + ([self.i_ib] if self.fit_ib else []))
            steps.append(np.array([h] * len(cc) + ([cfg.ib_step] if self.fit_ib else [])))
        r0 = 0
        for q, it in enumerate(self.items):
            sy = self.synth[it.c]
            s = x[NZ + 1 + 2 * q:NZ + 3 + 2 * q]
            Hall = np.concatenate([H[it.c][it.k:it.k + 1], Hv[it.c][:, it.k]], 0)
            for j in range(len(it.kc)):
                kern = sy.dot_kernel(it.jac[j], it.rad[j], it.pred[j] + s - it.kc[j])
                P, gr = sy.patches(Hall, kern, grad=True)
                rows = slice(r0, r0 + m2)
                Jm[rows, cols[it.c]] = al / sg * ((P[1:] - P[0:1]).reshape(len(cols[it.c]), m2) / steps[it.c][:, None]).T
                Jm[rows, self.i_amp] = P[0].ravel() / sg
                Jm[rows, NZ + 1 + 2 * q] = al / sg * gr[0, 0].ravel()
                Jm[rows, NZ + 2 + 2 * q] = al / sg * gr[1, 0].ravel()
                r0 += m2
        for i, j in enumerate(range(8, NZ)):
            Jm[r0 + i, j] = 1.0 / cfg.ridge_sigma
        r0 += NZ - 8
        Jm[r0, self.i_amp] = 1.0 / cfg.amp_sigma
        r0 += 1
        for i in range(2 * self.nq):
            Jm[r0 + i, NZ + 1 + i] = 1.0 / self.s_sig[i]
        if self.fit_ib:
            Jm[r0 + 2 * self.nq, self.i_ib] = 1.0 / self.ib_sig
        return Jm

    def data_rms(self, x: np.ndarray) -> tuple[float, list]:
        f = self.fun(x)[:self.n_data]
        per, r0 = ([], 0)
        for q, it in enumerate(self.items):
            per.append({'plane': int(it.k), 'dz_um': float(it.dz), 'channel': int(it.c), 'rms': float(np.sqrt(np.mean(f[r0:r0 + self.rows[q]] ** 2))) if self.rows[q] else None})
            r0 += self.rows[q]
        return (float(np.sqrt(np.mean(f ** 2))) if len(f) else float('nan'), per)

def fit_panel(tmpl: Any, data: PanelData, cfg: FitConfig, *, neighbour: Optional[np.ndarray]=None, neighbour_ib: float=0.0, neighbour_ib_fitted: bool=False, deadline: Optional[float]=None, log: Callable=lambda m: None, force_sign: int=0, probe: bool=False) -> Optional[dict]:
    t0 = time.time()
    pf = PanelFit(tmpl, data, cfg, deadline)
    if pf.n_data == 0:
        raise ValueError(f'panel {data.roi_id}: no dot patches')
    if pf.fit_ib and neighbour_ib_fitted and (float(cfg.ib_sigma_chain) > 0):
        pf.ib_mean, pf.ib_sig = (float(neighbour_ib), float(cfg.ib_sigma_chain))
    lo, hi = pf.bounds()
    fs = int(np.sign(force_sign)) if pf.fit_ib and (not probe) else 0
    if fs > 0:
        lo[pf.i_ib] = 0.0
    elif fs < 0:
        hi[pf.i_ib] = 0.0
    starts: list = [('template', np.zeros(NZ))]
    for sgn in (1.0, -1.0):
        z = np.zeros(NZ)
        z[3] = 0.2 * sgn
        starts.append((f'z5{('+' if sgn > 0 else '-')}', z))
    for z4 in cfg.grid_z4:
        for z9 in cfg.grid_z9:
            z = np.zeros(NZ)
            z[:3] = z4
            z[7] = z9
            starts.append((f'grid{z4:+.2f}/{z9:+.1f}', z))
    sdat = data.info.get('z5sign_data')
    if neighbour is not None:
        starts.append(('neighbour', np.asarray(neighbour, dtype=np.float64)[:NZ].copy()))
    try:
        cost0 = []
        ib0 = float(neighbour_ib or 0.0)
        two = bool(pf.fit_ib and (probe or (cfg.ib_two_signs and (not fs))))
        a0 = max(abs(ib0), float(cfg.ib_start))
        if fs:
            ib0 = fs * abs(ib0)
        ib_starts = [a0, -a0] if two else [fs * a0] if fs else [ib0]
        for nm, z in starts:
            x = np.clip(pf.x0(z, ib0), lo + 1e-06, hi - 1e-06)
            cost0.append(0.5 * float((pf.fun(x) ** 2).sum()))
        order = np.argsort(cost0)
        cands = []
        for i in order[:max(1, int(cfg.keep))]:
            for ibs in ib_starts:
                x = np.clip(pf.x0(starts[i][1], ibs), lo + 1e-06, hi - 1e-06)
                sol = least_squares(pf.fun, x, jac=pf.jac, bounds=(lo, hi), method='trf', x_scale=pf.x_scale(), max_nfev=int(cfg.nfev_screen))
                cands.append((float(sol.cost), sol.x, starts[i][0] + (f'/A{ibs:+.2f}' if two or fs else ''), int(sol.nfev), int(sol.status)))
        b0 = min(cands, key=lambda t: t[0])
        sign_costs = {}
        if two:
            for sg, nm_ in ((1.0, 'plus'), (-1.0, 'minus')):
                cs = [c_[0] for c_ in cands if np.sign(pf.ib_of(c_[1])) == sg]
                sign_costs[nm_] = float(min(cs)) if cs else None
            if probe:
                return {'probe': True, 'roi': data.roi_id, 'r': float(data.r), 'screening_cost_by_sign': sign_costs, 'seconds': round(time.time() - t0, 2)}
            if neighbour_ib_fitted and abs(ib0) > 0.1 and (np.sign(pf.ib_of(b0[1])) != np.sign(ib0)):
                same = [c_ for c_ in cands if np.sign(pf.ib_of(c_[1])) == np.sign(ib0)]
                if same:
                    bs_ = min(same, key=lambda t: t[0])
                    if bs_[0] <= (1.0 + float(cfg.ib_sign_margin)) * b0[0]:
                        b0 = bs_
        if b0[4] > 0:
            best = b0
        else:
            sol = least_squares(pf.fun, np.clip(b0[1], lo + 1e-09, hi - 1e-09), jac=pf.jac, bounds=(lo, hi), method='trf', x_scale=pf.x_scale(), max_nfev=int(cfg.nfev))
            best = (float(sol.cost), sol.x, b0[2], b0[3] + int(sol.nfev), int(sol.status))
        rms, per = pf.data_rms(best[1])
        gap = []
        for c in range(pf.C):
            Zc = pf.pm.coef_local(best[1][None, :NZ], c, 0.0, [pf.ib_of(best[1])] if pf.fit_ib else None)
            gap.append([float(v) for v in pf.pm.ref_centroid(c, Zc)[0] - pf.pm.psf_batch(c, Zc)['centroid_px'][0]])
    except _OutOfTime:
        return None
    x = best[1]
    z = x[:NZ]
    shifts = pf.shifts_of(x).reshape(-1, 2)
    at_bound = bool(np.abs(z).max() > 0.95 * cfg.bound)
    rec = {'roi': data.roi_id, 'r': float(data.r), 'p': [float(v) for v in data.p], 'x': [float(v) for v in z], 'amp': float(x[pf.i_amp]), 'rms': rms, 'cost': best[0], 'start': best[2], 'nfev': best[3], 'lsq_status': best[4], 'lsq_converged': bool(best[4] > 0), 'at_bound': at_bound, 'z5sign_data': sdat, 'focus_anchor': pf.anchor, 'ref_minus_fit_centroid_px': gap, 'S_ref': list(pf.pm.S_ref), 'ref_half_px': int(pf.pm.ref_half), 'shift_measured_px': [[float(a), float(b)] for a, b in pf.s_meas.reshape(-1, 2)], 'shift_minus_measured_px': [[float(a), float(b)] for a, b in (pf.shifts_of(x) - pf.s_meas).reshape(-1, 2)], 'z5sign_fit': float(np.sign(z[3])) if abs(z[3]) > 1e-06 else 0.0, 'start_costs': {starts[i][0]: round(float(cost0[i]), 1) for i in order[:6]}, 'refined': [{'start': c_[2], 'cost': round(c_[0], 2), 'nfev': c_[3]} for c_ in cands], 'per_plane': per, 'n_dots': [int(len(it.kc)) for it in pf.items], 'shift_px': [[float(a), float(b)] for a, b in shifts], 'shift_plane_channel': [[int(it.k), int(it.c)] for it in pf.items], 'S': list(pf.pm.S), 'pupil_scale': [[float(v) for v in ps] for ps in pf.pm.ps], 'z_tilt_um': pf.pm.z_tilt, 'n_psf': int(pf.pm.n_psf), 'n_fun': pf.n_fun, 'n_jac': pf.n_jac, 'seconds': round(time.time() - t0, 2), 'version': PSF_V3_VERSION, 'info': {k: v for k, v in data.info.items() if k not in ('z5sign_data',)}}
    if cfg.inband != 'off':
        A = pf.ib_of(x)
        rec['ib'] = A
        rec['inband'] = {'mode': str(cfg.inband), 'fitted': bool(pf.fit_ib), 'amp_px_um2': A, 'prior': [float(pf.ib_mean), float(pf.ib_sig)], 'two_signs': bool(two), 'forced_sign': int(fs), 'screening_cost_by_sign': sign_costs, 'start': ib0 if pf.fit_ib else 0.0, 'at_bound': bool(pf.fit_ib and abs(A) > 0.95 * cfg.ib_bound), 'shift_px': [[float(v) for v in IB.shift_px(A, pf.pm.lam[c], pf.pm.wts[c])] for c in range(pf.C)]}
    log(f'panel {data.roi_id} r={data.r:.3f}: rms {rms:.3f} ({best[2]}, cost {best[0]:.1f}, amp {x[pf.i_amp]:.3f}, {rec['seconds']} s, {pf.pm.n_psf} PSFs){(' AT BOUND' if at_bound else '')}' + (f', in-band A {pf.ib_of(x):+.3f}' if cfg.inband != 'off' else ''))
    return rec

def _second_moment(P: np.ndarray, u: np.ndarray) -> float:
    m = P.shape[-1]
    hh = (m - 1) // 2
    g = np.arange(-hh, hh + 1, dtype=np.float64)
    gx, gy = np.meshgrid(g, g)
    out = []
    for p_ in P:
        w = np.clip(p_, 0, None)
        s = w.sum()
        if s <= 0:
            continue
        cx, cy = ((w * gx).sum() / s, (w * gy).sum() / s)
        out.append(float((w * ((gx - cx) * u[0] + (gy - cy) * u[1]) ** 2).sum() / s))
    return float(np.mean(out)) if out else float('nan')

def measure_panel(bundle: Any, state: Any, panel: DV.Panel, pose: DV.Pose, planes: Sequence[Mapping], *, flat_id: Optional[str], hp: int=DV.HP_DEFAULT, dots_per_panel: int=6, min_dots: int=3) -> PanelData:
    layout, man = (bundle.layout, bundle.manifest)
    framing = DV.set_framing(man)
    contrast = 1.0 - float(layout['levels']['ink']) / float(layout['levels']['paper'])
    px_cu = float((layout.get('frame') or {}).get('px_cu_nominal') or 0.0004)
    want = {p['shot_id'] for p in planes} | ({flat_id} if flat_id else set())
    imgs: dict = {}
    for s, r, img, side in bundle.windows(shots=want, rois={panel.roi_id}):
        sid = str(s['shot_id'])
        cmd = (side or {}).get('dz_um_commanded')
        if cmd is not None and s.get('kind') == 'chart' and (abs(float(cmd) - float(s['dz_um'])) > 1e-06):
            raise ValueError(f'{man.get('capture_id')}/{sid}/{panel.roi_id}: sidecar dz_um_commanded {cmd} != shot record dz_um {s['dz_um']}')
        imgs[sid] = np.asarray(img, dtype=np.float64)
    missing = [p['shot_id'] for p in planes if p['shot_id'] not in imgs]
    if missing:
        raise ThroughFocusMissing(f'panel {panel.roi_id}: no window for shots {missing}')
    flat = imgs.get(flat_id) if flat_id else None
    x0, y0 = (panel.box[0], panel.box[1])
    C = int(state.n_channels)
    pred, jacs = ([], [])
    for c in range(C):
        G, J = DV.predict(state, c, panel.dots_cu, framing, pose)
        pred.append(G - np.array([x0, y0], dtype=np.float64))
        jacs.append(J)
    recs = [DV.measure_plane(imgs[p['shot_id']], flat, pred, contrast, hp=hp) for p in planes]
    common = None
    for rk in recs:
        for rc in rk:
            s_ = set((int(i) for i in rc['idx']))
            common = s_ if common is None else common & s_
    common = sorted(common or [])
    if len(common) >= min_dots:
        pick = [common[i] for i in np.unique(np.linspace(0, len(common) - 1, min(dots_per_panel, len(common))).astype(int))]
    else:
        pick = None
    items = []
    for k, (pl, rk) in enumerate(zip(planes, recs)):
        for c in range(C):
            rc = rk[c]
            idx = [int(i) for i in rc['idx']]
            if pick is not None:
                sel = [idx.index(i) for i in pick]
            else:
                sel = list(np.unique(np.linspace(0, len(idx) - 1, min(dots_per_panel, len(idx))).astype(int))) if idx else []
            if not sel:
                continue
            di = [idx[j] for j in sel]
            items.append(PlaneChan(k=k, c=c, dz=float(pl['dz_um']), kc=rc['k'][sel].astype(np.float64), pred=pred[c][di], jac=jacs[c][di], rad=panel.radius_cu[di], amp=rc['amp'][sel], patches=rc['patches'][sel], shift0=np.asarray(rc['shift0'], dtype=np.float64)))
    g = min(1, C - 1)
    p_nat = pred[g].mean(0) + np.array([x0, y0], dtype=np.float64)
    axis = np.array([state.geometry.cx_px, state.geometry.cy_px])
    dvec = p_nat - axis
    rho = float(np.hypot(*dvec))
    er = dvec / rho if rho > 1e-06 else np.array([0.0, 1.0])
    et = np.array([-er[1], er[0]])
    info: dict = {'n_dots_panel': int(len(panel.dots_cu)), 'n_common': int(len(common)), 'scatter_px': [[rc['scatter_px'] for rc in rk] for rk in recs], 'shift0_px': [[[float(v) for v in rc['shift0']] for rc in rk] for rk in recs], 'local_scale': float(math.sqrt(abs(np.linalg.det(jacs[g]).mean())) * px_cu), 'local_jacobian_px_per_nominal_px': (jacs[g].mean(0) * px_cu).tolist()}
    dzs = np.array([float(p['dz_um']) for p in planes])
    tch = []
    for c in range(C):
        sh = np.array([rk[c]['shift0'] @ er for rk in recs])
        ok = np.isfinite(sh)
        tch.append(float(np.polyfit(dzs[ok], sh[ok], 1)[0] * state.pitch_um) if ok.sum() >= 3 and np.ptp(dzs[ok]) > 0 else 0.0)
    info['tan_chi'] = tch
    try:
        sr = np.array([_second_moment(rk[g]['patches'], er) for rk in recs])
        stg = np.array([_second_moment(rk[g]['patches'], et) for rk in recs])

        def best(v):
            ok_ = np.isfinite(v)
            if ok_.sum() < 3:
                return float('nan')
            co = np.polyfit(dzs[ok_], v[ok_], 2)
            return -co[1] / (2 * co[0]) if co[0] > 0 else float('nan')
        df = best(sr) - best(stg)
        info['z5sign_data'] = float(np.sign(df)) if np.isfinite(df) and abs(df) > 1.0 else None
        info['best_focus_radial_minus_tangential_um'] = float(df) if np.isfinite(df) else None
    except Exception:
        info['z5sign_data'] = None
    return PanelData(roi_id=panel.roi_id, p=p_nat, r=rho / float(state.rho_max_px), planes=[dict(p) for p in planes], items=items, info=info)

def block_from_rows(tmpl: Any, rows: Sequence[Mapping], *, nodes: Sequence[float]=NODES_DEFAULT, bound: float=2.0, inband: str='off') -> tuple[PSFFieldV2, dict]:
    use = sorted(rows, key=lambda q: q['r'])
    if not use:
        raise ValueError('block_from_rows: no panel')
    X, rs, carried, IBA = ([], [], [], [])
    prev, prev_ib = (None, 0.0)
    for q in use:
        x = np.asarray(q['x'], dtype=np.float64)[:NZ]
        a_ib = float(q.get('ib') or 0.0)
        if np.abs(x).max() > 0.95 * bound and prev is not None:
            x, a_ib = (prev.copy(), prev_ib)
            carried.append(q['roi'])
        X.append(x)
        IBA.append(a_ib)
        rs.append(float(q['r']))
        prev, prev_ib = (x, a_ib)
    rs, X, IBA = (np.array(rs), np.array(X), np.array(IBA))
    g = np.concatenate([[0], np.where(np.diff(rs) > 0.03)[0] + 1, [len(rs)]])
    rb = np.array([rs[a:b].mean() for a, b in zip(g[:-1], g[1:])])
    Xb = np.array([X[a:b].mean(0) for a, b in zip(g[:-1], g[1:])])
    Ab = np.array([IBA[a:b].mean() for a, b in zip(g[:-1], g[1:])])
    nodes = np.asarray(nodes, dtype=np.float64)
    Xn = np.stack([np.interp(nodes, rb, Xb[:, j]) for j in range(NZ)], 1)
    An = np.interp(nodes, rb, Ab)
    pm = PanelModel(tmpl, [tmpl.geometry.cx_px + 0.3 * tmpl.rho_max_px, tmpl.geometry.cy_px])
    C, K = np.asarray(tmpl.spectral['wavelengths_um']).shape
    Z = np.zeros((len(nodes), C, K, 37))
    for c in range(C):
        Z[:, c] = pm.coef_local(Xn, c, None)
    old = tmpl.psf
    ps = np.stack([np.stack([np.interp(nodes, old.field_r, old.pupil_scale_xy[:, c, j]) for j in range(2)], -1) for c in range(C)], 1)
    ib_info: dict = {'mode': str(inband)}
    if inband != 'off':
        wl = np.asarray(tmpl.spectral['wavelengths_um'], dtype=np.float64)
        wt = np.asarray(tmpl.spectral['weights'], dtype=np.float64)
        f3, f8 = IB.split(str(inband))
        for c in range(C):
            t = An[:, None] * IB.z3_per_unit(wl[c], wt[c], ps[:, c, 1], float(old.fno), float(tmpl.pitch_um))
            Z[:, c, :, 2] += f3 * t
            Z[:, c, :, 7] += f8 * t
        ib_info.update({'amp_panels_px_um2': [float(v) for v in IBA], 'amp_nodes_px_um2': [float(v) for v in An], 'z3_abs_max_waves': float(np.abs(Z[:, :, :, 2]).max()), 'shift_px_abs_max': float(max((np.abs(IB.shift_px(An, wl[c], wt[c])).max() for c in range(C))))})
    blk = PSFFieldV2(field_r=nodes, zernike=Z, fno=old.fno, pupil_scale_xy=ps, pupil_vignetting=None, source='synthetic')
    return (blk, {'n_panels': len(use), 'panel_r': [float(v) for v in rs], 'group_r': [float(v) for v in rb], 'carried': carried, 'r_first': float(rs.min()), 'r_last': float(rs.max()), 'constant_beyond_r': float(rs.max()), 'inband': ib_info})

class PanelCache:

    def __init__(self, path: Optional[Path]):
        self.path = None if path is None else Path(path)
        self.rows: dict = {}
        self.meta: dict = {}
        if self.path is not None and self.path.exists():
            try:
                doc = json.loads(self.path.read_text(encoding='utf-8'))
                if doc.get('version') == PSF_V3_VERSION:
                    self.rows = dict(doc.get('panels') or {})
                    self.meta = dict(doc.get('meta') or {})
            except Exception:
                self.rows, self.meta = ({}, {})

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + '.tmp')
        tmp.write_text(json.dumps({'version': PSF_V3_VERSION, 'panels': self.rows, 'meta': self.meta}), encoding='utf-8')
        os.replace(tmp, self.path)

    def put(self, rec: Mapping) -> None:
        self.rows[str(rec['roi'])] = dict(rec)
        self.save()

def select_panels(panels: Sequence[DV.Panel], state: Any, planes: Sequence[Mapping], *, max_panels: int, min_dots: int=3, r_cap: float=0.97) -> tuple[list, dict]:
    axis = np.array([state.geometry.cx_px, state.geometry.cy_px])
    have = set.intersection(*[set(p['rois']) for p in planes]) if planes else set()
    cand = []
    skipped = {'few_dots': 0, 'beyond_r_cap': 0, 'missing_plane': 0}
    for pn in panels:
        r = float(np.hypot(*pn.window_centre_px - axis) / state.rho_max_px)
        if len(pn.dots_cu) < min_dots:
            skipped['few_dots'] += 1
        elif r >= r_cap:
            skipped['beyond_r_cap'] += 1
        elif pn.roi_id not in have:
            skipped['missing_plane'] += 1
        else:
            cand.append((r, pn))
    cand.sort(key=lambda t: (t[0], t[1].roi_id))
    n_cand = len(cand)
    order: list = []
    if cand:
        rs = np.array([c[0] for c in cand])
        order = [0] if len(cand) == 1 else [0, len(cand) - 1]
        while len(order) < min(int(max_panels), len(cand)):
            dmin = np.min(np.abs(rs[:, None] - rs[order][None, :]), axis=1)
            dmin[order] = -1.0
            order.append(int(np.argmax(dmin)))
        order = order[:int(max_panels)]
    sel = sorted((cand[i] for i in order), key=lambda t: (t[0], t[1].roi_id))
    return ([c[1] for c in sel], {'n_candidates': n_cand, 'skipped': skipped, 'rule': 'farthest point in r (nested)', 'selected': [{'roi': c[1].roi_id, 'r_window': round(c[0], 4)} for c in sel], 'priority': [cand[i][1].roi_id for i in order]})

def check_planes(planes: Sequence[Mapping], min_planes: int=3) -> None:
    dz = sorted({round(float(p['dz_um']), 6) for p in planes})
    if not any((abs(v) < 1e-09 for v in dz)):
        raise ThroughFocusMissing('no in-focus chart shot (dz 0) in the micro-dot capture')
    if len(dz) < int(min_planes):
        raise ThroughFocusMissing(f'micro-dot capture has {len(dz)} focus plane(s) {dz}; the through-focus fit needs at least {int(min_planes)}')

def run_stage(tmpl: Any, bundle: Any, pose: DV.Pose, *, cfg: FitConfig, max_panels: int=6, min_dots: int=3, dots_per_panel: int=6, min_planes: int=3, cache: Optional[PanelCache]=None, deadline: Optional[float]=None, est_panel_s: float=45.0, log: Callable=lambda m: None) -> dict:
    man = bundle.manifest
    planes = DV.chart_planes(man)
    check_planes(planes, min_planes)
    panels = DV.panels_of(man, bundle.layout)
    if not panels:
        raise ThroughFocusMissing('the capture set has no micro-dot panel')
    sel, sinfo = select_panels(panels, tmpl, planes, max_panels=max_panels, min_dots=min_dots)
    if not sel:
        raise ThroughFocusMissing(f'no micro-dot panel is usable ({sinfo['skipped']})')
    cache = cache or PanelCache(None)
    flat_id = DV.flat_shot(man)
    rows: dict = {}
    pending: list = []
    times: list = []
    n_cache = 0
    stopped = False
    gsign, probe_info = (0, None)
    if cfg.inband in ('fit', 'coma') and cfg.ib_sign == 'global':
        gsign = int(cache.meta.get('ib_sign') or 0)
        probe_info = cache.meta.get('ib_sign_probe')
        if not gsign:
            axis = np.array([tmpl.geometry.cx_px, tmpl.geometry.cy_px])
            rr = [(float(np.hypot(*pn.window_centre_px - axis) / tmpl.rho_max_px), pn) for pn in sel]
            rr = [t_ for t_ in rr if t_[0] > float(cfg.ib_r_min)]
            pick: list = []
            for want in (0.5, 0.75):
                if rr:
                    t_ = min(rr, key=lambda q: abs(q[0] - want))
                    if t_[1].roi_id not in [p_.roi_id for p_ in pick]:
                        pick.append(t_[1])
            tot, per = ({'plus': 0.0, 'minus': 0.0}, [])
            for pn in pick:
                if deadline is not None and time.time() + float(est_panel_s) > deadline:
                    stopped = True
                    break
                data = measure_panel(bundle, tmpl, pn, pose, planes, flat_id=flat_id, hp=cfg.hp, dots_per_panel=dots_per_panel, min_dots=min_dots)
                pc = fit_panel(tmpl, data, cfg, deadline=deadline, log=log, probe=True)
                if pc is None:
                    stopped = True
                    break
                per.append(pc)
                sc = pc.get('screening_cost_by_sign') or {}
                if sc.get('plus') is not None and sc.get('minus') is not None:
                    tot['plus'] += float(sc['plus'])
                    tot['minus'] += float(sc['minus'])
            if not stopped:
                gsign = 1 if tot['plus'] <= tot['minus'] else -1
                probe_info = {'total': tot, 'panels': per}
                cache.meta.update(ib_sign=gsign, ib_sign_probe=probe_info)
                cache.save()
                log(f'in-band sign probe ({[p_['roi'] for p_ in per]}): cost plus {tot['plus']:.0f} / minus {tot['minus']:.0f} -> sign {gsign:+d}')
    for pn in sel:
        if pn.roi_id in cache.rows:
            rows[pn.roi_id] = cache.rows[pn.roi_id]
            n_cache += 1
            continue
        est = float(np.mean(times)) if times else float(est_panel_s)
        if stopped or (deadline is not None and time.time() + est > deadline):
            stopped = True
            pending.append(pn.roi_id)
            continue
        t0 = time.time()
        data = measure_panel(bundle, tmpl, pn, pose, planes, flat_id=flat_id, hp=cfg.hp, dots_per_panel=dots_per_panel, min_dots=min_dots)
        inner = [v for v in rows.values() if v['r'] < data.r - 0.001]
        nbr = max(inner, key=lambda v: v['r']) if inner else None
        nb = np.asarray(nbr['x']) if nbr else None
        rec = fit_panel(tmpl, data, cfg, neighbour=nb, neighbour_ib=float((nbr or {}).get('ib') or 0.0), neighbour_ib_fitted=bool(((nbr or {}).get('inband') or {}).get('fitted')), deadline=deadline, log=log, force_sign=gsign)
        if rec is None:
            stopped = True
            pending.append(pn.roi_id)
            continue
        cache.put(rec)
        rows[pn.roi_id] = rec
        times.append(time.time() - t0)
    blk, binfo = (None, {})
    if rows:
        blk, binfo = block_from_rows(tmpl, list(rows.values()), bound=cfg.bound, inband=cfg.inband)
        if gsign:
            binfo.setdefault('inband', {}).update(global_sign=int(gsign), sign_probe=probe_info)
    return {'block': blk, 'block_info': binfo, 'rows': rows, 'selected': [p.roi_id for p in sel], 'pending': pending, 'complete': not pending, 'planes': [{'shot_id': p['shot_id'], 'dz_um': p['dz_um']} for p in planes], 'select': sinfo, 't_panels_s': [round(t, 1) for t in times], 'n_from_cache': n_cache}
