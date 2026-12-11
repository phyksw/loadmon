from __future__ import annotations
import copy
import json
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.core.lens_state_v2 import PSFFieldV2
from lensrestore.engine.core.spectral import sub_wavelengths
from lensrestore.engine.estimation.psf_quick import dots_v3 as DV
from lensrestore.engine.estimation.psf_quick import pupil_law_v3 as PL
from lensrestore.engine.estimation.psf_quick import tf_v3 as TF
PSF_V4_VERSION = 'psf-v4/3'
LAM0 = 0.54
TERMS = tuple(range(3, 17))
CEN_TERMS = (7, 14)
CEN_ALL = (2, 7, 14, 23, 34)
XODD = (5, 6, 9, 12, 13)
SYM = (3, 8, 15)
ODD_M = (6, 7, 9, 10, 13, 14)
FORM_DEGREES = {'standard': {3: 2, 4: 2, 7: 2, 8: 1}, 'lighter': {3: 2, 4: 1, 7: 1, 8: 1}, 'fuller': {3: 2, 4: 2, 7: 2, 8: 2}}
FORMS = tuple(FORM_DEGREES) + ('present',)
H_Q = (0.001, 0.001, 0.0005)
NAMES42 = [f'Z{j + 1}.{'csq'[q]}' for j in TERMS for q in range(3)]
FOCUS_MODES = ('pin', 'cofit')
SLOPE_RULES = ('fd', 'dotspan', 'blend', 'zero')
INTERPS = ('hermite', 'linear')

class _OutOfTime(RuntimeError):
    pass

def xi_of(lam: Any) -> np.ndarray:
    return 1.0 / np.asarray(lam, dtype=np.float64) ** 2 - 1.0 / LAM0 ** 2

def design42(lam: np.ndarray) -> np.ndarray:
    lam = np.asarray(lam, dtype=np.float64)
    xi = xi_of(lam)
    D = np.zeros(lam.shape + (37, 42))
    for n, j in enumerate(TERMS):
        for q in range(3):
            D[..., j, 3 * n + q] = LAM0 * xi ** q / lam
            if j in CEN_TERMS:
                D[..., 2, 3 * n + q] -= D[..., j, 3 * n + q]
    return D

def form_cols(form: str, *, asbuilt: bool=False, axis: bool=False) -> list:
    if form not in FORM_DEGREES:
        raise ValueError(f'form must be one of {tuple(FORM_DEGREES)}, got {form!r}')
    deg = {j: 0 for j in TERMS}
    deg.update(FORM_DEGREES[form])
    out = []
    for j in TERMS:
        if axis and j not in SYM:
            continue
        if not asbuilt and j in XODD:
            continue
        out.extend((3 * (j - 3) + q for q in range(deg[j] + 1)))
    return out

def tilt_for(q_px: Any, lam: np.ndarray, sy: Any, fno: float, pitch: float) -> np.ndarray:
    return -np.asarray(q_px, dtype=np.float64) * float(pitch) * np.asarray(sy, dtype=np.float64)[..., None] / (2.0 * float(fno) * np.asarray(lam, dtype=np.float64))

def cen_px(Z: np.ndarray, lam: np.ndarray, sy: Any, fno: float, pitch: float) -> np.ndarray:
    return -Z[..., list(CEN_ALL)].sum(-1) * (2.0 * float(fno) / float(pitch)) * np.asarray(lam) / np.asarray(sy, dtype=np.float64)[..., None]

def recentre(Z: np.ndarray, lam: np.ndarray, w: np.ndarray, sy: Any, fno: float, pitch: float) -> np.ndarray:
    A = (np.asarray(w) * cen_px(Z, lam, sy, fno, pitch)).sum(-1) / np.asarray(w).sum(-1)
    Z[..., 2] -= tilt_for(A[..., None], lam, sy, fno, pitch)
    return A

def lens_Z(a42: Any, lam: np.ndarray, sy: Any, fno: float, pitch: float, q_px: np.ndarray) -> np.ndarray:
    A = np.atleast_2d(np.asarray(a42, dtype=np.float64))
    Z = np.einsum('ckjp,vp->vckj', design42(lam), A)
    Z[..., 2] += tilt_for(q_px, lam, sy, fno, pitch)[None]
    return Z

def geometry_law(state: Any, p: Sequence[float], lam: np.ndarray, w: np.ndarray) -> tuple[np.ndarray, dict]:
    lam = np.asarray(lam, dtype=np.float64)
    w = np.asarray(w, dtype=np.float64)
    p = np.asarray(p, dtype=np.float64).reshape(2)
    ax = np.array([state.geometry.cx_px, state.geometry.cy_px], dtype=np.float64)
    rho = float(np.hypot(*p - ax))
    if rho < 1e-06 or state.n_channels != 3:
        return (np.zeros(lam.shape), {'d_rg_px': 0.0, 'd_bg_px': 0.0, 'b': [0.0, 0.0], 'rho_px': rho})
    er = (p - ax) / rho
    g = 1
    u = state.geometry_inverse(g, p[None])
    pos = [np.asarray(state.geometry_map(c, u)[0], dtype=np.float64) for c in range(3)]
    d_rg, d_bg = (float((pos[0] - pos[1]) @ er), float((pos[2] - pos[1]) @ er))
    xi = xi_of(lam)
    m1, m2 = ((w * xi).sum(1) / w.sum(1), (w * xi ** 2).sum(1) / w.sum(1))
    M = np.array([[m1[0] - m1[1], m2[0] - m2[1]], [m1[2] - m1[1], m2[2] - m2[1]]])
    b = np.linalg.solve(M, np.array([d_rg, d_bg]))
    q = b[0] * xi + b[1] * xi ** 2
    q = q - (w * q).sum(1, keepdims=True) / w.sum(1, keepdims=True)
    return (q, {'d_rg_px': d_rg, 'd_bg_px': d_bg, 'b': [float(b[0]), float(b[1])], 'rho_px': rho, 'tangential_rg_bg_px': [float((pos[0] - pos[1]) @ np.array([-er[1], er[0]])), float((pos[2] - pos[1]) @ np.array([-er[1], er[0]]))]})

def law_shift(d_rg: float, d_bg: float, lam: np.ndarray, w: np.ndarray) -> np.ndarray:
    xi = xi_of(lam)
    m1, m2 = ((w * xi).sum(1) / w.sum(1), (w * xi ** 2).sum(1) / w.sum(1))
    M = np.array([[m1[0] - m1[1], m2[0] - m2[1]], [m1[2] - m1[1], m2[2] - m2[1]]])
    b = np.linalg.solve(M, np.array([float(d_rg), float(d_bg)]))
    q = b[0] * xi + b[1] * xi ** 2
    return q - (w * q).sum(1, keepdims=True) / w.sum(1, keepdims=True)

def template_k(state: Any, fno: float, K: int, *, nodes: Sequence[float]=TF.NODES_DEFAULT, clip_lo: float=PL.CLIP_LO_DEFAULT, clip_hi: float=PL.CLIP_HI_DEFAULT) -> tuple[Any, dict]:
    st = copy.copy(state)
    sp = sub_wavelengths(int(K))
    st.spectral = {'wavelengths_um': np.asarray(sp['wavelengths_um'], dtype=np.float64), 'weights': np.asarray(sp['weights'], dtype=np.float64), 'K': int(K), 'source': sp['source']}
    F = len(state.psf.field_r)
    st.psf = PSFFieldV2(field_r=np.asarray(state.psf.field_r, dtype=np.float64), zernike=np.zeros((F, state.n_channels, int(K), 37)), fno=float(fno), pupil_scale_xy=state.psf.pupil_scale_xy, source='learn_v1:diffraction_limited')
    return TF.make_template(st, fno, nodes=nodes, clip_lo=clip_lo, clip_hi=clip_hi)

@dataclass
class FitConfigV4:
    form: str = 'standard'
    asbuilt: bool = False
    axis_r: float = 0.03
    focus: str = 'pin'
    focus_pin_sigma_px: float = 0.0005
    cofit_gain: float = 1.0
    cofit_floor_px: float = 0.01
    breathing: str = 'predicted'
    shift_sigma_tf_px: float = 0.2
    sigma_rel: float = 0.01
    ridge_sigma: float = 0.33
    amp_sigma: float = 0.5
    continuity_mu: float = 0.001
    continuity_scale: float = 0.05
    max_iter: int = 25
    tol: float = 3e-06
    half_px: int = 10
    hp: int = DV.HP_DEFAULT
    n_pupil: int = 48
    min_q: float = 2.0
    law: str = 'oblique'
    ref_half_px: int = 24
    slope_sigma: float = 5.0
    slope_fd_floor: float = 0.02

@dataclass
class PanelMeas:
    data: Any
    roi: str
    box0: np.ndarray
    r: float
    phi: float
    ws_px: list
    tan_chi: list
    window_r: float = 0.0

def measure_v4(bundle: Any, state: Any, panel: DV.Panel, pose: DV.Pose, planes: Sequence[Mapping], *, flat_id: Optional[str], hp: int, dots_per_panel: int, min_dots: int) -> PanelMeas:
    d = TF.measure_panel(bundle, state, panel, pose, planes, flat_id=flat_id, hp=hp, dots_per_panel=dots_per_panel, min_dots=min_dots)
    C = int(state.n_channels)
    ws = [0.0] * C
    foc = [p for p in planes if abs(float(p['dz_um'])) < 1e-09]
    hs = max(int(hp) - 2, 3)
    if foc and hs < int(hp):
        want = {foc[0]['shot_id']} | ({flat_id} if flat_id else set())
        imgs = {}
        for s, r, img, side in bundle.windows(shots=want, rois={panel.roi_id}):
            imgs[str(s['shot_id'])] = np.asarray(img, dtype=np.float64)
        im = imgs.get(foc[0]['shot_id'])
        if im is not None:
            layout, man = (bundle.layout, bundle.manifest)
            framing = DV.set_framing(man)
            contrast = 1.0 - float(layout['levels']['ink']) / float(layout['levels']['paper'])
            org = np.array([panel.box[0], panel.box[1]], dtype=np.float64)
            pred = [DV.predict(state, c, panel.dots_cu, framing, pose)[0] - org for c in range(C)]
            fl = imgs.get(flat_id) if flat_id else None
            a = DV.measure_plane(im, fl, pred, contrast, hp=hp)
            b = DV.measure_plane(im, fl, pred, contrast, hp=hs)
            for c in range(C):
                ia, ib_ = ([int(i) for i in a[c]['idx']], [int(i) for i in b[c]['idx']])
                com = sorted(set(ia) & set(ib_))
                if com:
                    xa = np.array([a[c]['xy'][ia.index(i)] for i in com])
                    xb = np.array([b[c]['xy'][ib_.index(i)] for i in com])
                    ws[c] = float(np.median(np.hypot(*(xa - xb).T)))
    ax = np.array([state.geometry.cx_px, state.geometry.cy_px])
    dv = np.asarray(d.p, dtype=np.float64) - ax
    return PanelMeas(data=d, roi=panel.roi_id, box0=np.array([float(panel.box[0]), float(panel.box[1])]), r=float(d.r), phi=float(math.atan2(dv[1], dv[0])), ws_px=ws, tan_chi=[float(v) for v in d.info.get('tan_chi') or [0.0] * C])

def breathing_profile(meas: Sequence[PanelMeas], C: int=3, r_min: float=0.05) -> dict:
    rs = np.array([m.r for m in meas if m.r > r_min])
    T = np.array([m.tan_chi for m in meas if m.r > r_min]).reshape(len(rs), -1) if len(rs) else np.zeros((0, C))
    coef = np.zeros((C, 3))
    rms = [None] * C
    if len(rs) >= 1:
        deg = 3 if len(rs) >= 3 else 1
        B = np.stack([rs ** (2 * k + 1) for k in range(deg)], 1)
        for c in range(C):
            cf, *_ = np.linalg.lstsq(B, T[:, c], rcond=None)
            coef[c, :deg] = cf
            rms[c] = float(np.sqrt(np.mean((B @ cf - T[:, c]) ** 2)))
    return {'coef': coef, 'n': int(len(rs)), 'rms': rms, 'law': 'tc(r) = e1 r + e2 r^3 + e3 r^5'}

def profile_tc(prof: Mapping, c: int, r: float, deriv: int=0) -> float:
    e = np.asarray(prof['coef'], dtype=np.float64)[c]
    if deriv:
        return float(e[0] + 3 * e[1] * r ** 2 + 5 * e[2] * r ** 4)
    return float(e[0] * r + e[1] * r ** 3 + e[2] * r ** 5)

def predicted_breathing(pred: np.ndarray, dz: float, prof: Mapping, c: int, r: float, phi: float, rho_max: float, pitch: float) -> np.ndarray:
    P = np.asarray(pred, dtype=np.float64).reshape(-1, 2)
    if abs(float(dz)) < 1e-09 or float(r) < 0.001:
        return np.zeros_like(P)
    a = P - P.mean(0)
    er = np.array([math.cos(phi), math.sin(phi)])
    et = np.array([-er[1], er[0]])
    rho = float(r) * float(rho_max)
    tc = profile_tc(prof, c, float(r))
    dtc = profile_tc(prof, c, float(r), deriv=1) / float(rho_max)
    f = float(dz) / float(pitch)
    return f * (dtc * (a @ er)[:, None] * er[None] + tc / rho * (a @ et)[:, None] * et[None])

class PanelTerm:

    def __init__(self, tmpl: Any, geo: Any, m: PanelMeas, cfg: FitConfigV4, *, form: str, cols: Sequence[int], prof: Optional[Mapping]=None, q_override: Optional[np.ndarray]=None, pm: Any=None):
        d = m.data
        self.m, self.cfg, self.form = (m, cfg, form)
        self.pm = pm or TF.PanelModel(tmpl, d.p, half_px=cfg.half_px, n_pupil=cfg.n_pupil, min_q=cfg.min_q, law=cfg.law, tan_chi=d.info.get('tan_chi'), ref_half_px=max(int(cfg.ref_half_px), int(cfg.half_px)), inband='coma' if form == 'present' else 'off')
        pm = self.pm
        self.C = int(pm.C)
        self.lam = np.array([pm.lam[c] for c in range(self.C)])
        self.w = np.array([pm.wts[c] for c in range(self.C)])
        self.sy = np.array([pm.ps[c][1] for c in range(self.C)])
        self.fno, self.pitch = (float(pm.fno), float(tmpl.pitch_um))
        self.synth = [DV.PatchSynth(pm.S[c], cfg.half_px, cfg.hp) for c in range(self.C)]
        self.dzs = [float(p['dz_um']) for p in d.planes]
        self.infocus = [abs(z) < 1e-09 for z in self.dzs]
        self.items = list(d.items)
        self.nq = len(self.items)
        self.parts = [[pm.coef_local(np.zeros((1, TF.NZ)), c, dz, None)[0] for dz in self.dzs] for c in range(self.C)]
        if form == 'present':
            self.D, self.Z0 = (present_design(pm), np.zeros((self.C, self.lam.shape[1], 37)))
            self.law_q, self.law_info = (np.zeros(self.lam.shape), {'note': 'present form: no in-channel law'})
        else:
            self.law_q, self.law_info = geometry_law(geo, d.p, self.lam, self.w)
            if q_override is not None:
                self.law_q = np.asarray(q_override, dtype=np.float64)
                self.law_info = dict(self.law_info, overridden=True)
            self.D = design42(self.lam)[..., list(cols)]
            self.Z0 = np.zeros((self.C, self.lam.shape[1], 37))
            self.Z0[..., 2] = tilt_for(self.law_q, self.lam, self.sy, self.fno, self.pitch)
        ax = np.array([tmpl.geometry.cx_px, tmpl.geometry.cy_px], dtype=np.float64)
        rho_max = float(tmpl.rho_max_px)
        self.EB, self.dr = ([], [])
        for it in self.items:
            sy_ = self.synth[it.c]
            self.EB.append([DV.ellipse_ft(it.jac[j], float(it.rad[j]), sy_.fx, sy_.fy) * sy_.box for j in range(len(it.kc))])
            pn = np.asarray(it.pred, dtype=np.float64) + m.box0[None]
            self.dr.append(np.hypot(*(pn - ax).T) / rho_max - float(m.r))
        self.br = []
        for it in self.items:
            if prof is None or cfg.breathing == 'off':
                self.br.append(np.zeros((len(it.kc), 2)))
            else:
                self.br.append(predicted_breathing(it.pred, float(it.dz), prof, int(it.c), float(m.r), float(m.phi), rho_max, self.pitch))
        s0, ss = ([], [])
        for it in self.items:
            if abs(it.dz) < 1e-09:
                s0 += [0.0, 0.0]
                if cfg.focus == 'cofit':
                    sg = math.hypot(float(cfg.cofit_floor_px), float(cfg.cofit_gain) * float(m.ws_px[it.c]))
                else:
                    sg = float(cfg.focus_pin_sigma_px)
                ss += [sg, sg]
            else:
                s0 += [float(v) for v in it.shift0]
                ss += [float(cfg.shift_sigma_tf_px)] * 2
        self.s0, self.ssig = (np.array(s0), np.array(ss))
        self.m2 = (2 * int(cfg.hp) + 1) ** 2
        self.rows = [len(it.kc) * self.m2 for it in self.items]
        self.row0 = np.concatenate([[0], np.cumsum(self.rows)[:-1]]).astype(int) if self.rows else np.zeros(0, int)
        self.nrow = int(sum(self.rows))
        self.dn = np.concatenate([(it.patches / it.amp[:, None, None]).ravel() for it in self.items]) if self.items else np.zeros(0)
        self.drow = np.concatenate([np.repeat(self.dr[q], self.m2) for q in range(self.nq)]) if self.items else np.zeros(0)

    def spectra(self, c: int, Zl: np.ndarray) -> np.ndarray:
        V = len(Zl)
        Z = np.concatenate([Zl + pl[None] for pl in self.parts[c]], 0)
        res = self.pm.psf_batch(c, Z)
        cen = np.array(res['centroid_px'], dtype=np.float64, copy=True)
        for k, f in enumerate(self.infocus):
            if f:
                cen[k * V:(k + 1) * V] = self.pm.ref_centroid(c, Z[k * V:(k + 1) * V])
        H = self.synth[c].psf_spectrum(res['psf'], cen)
        n = H.shape[-1]
        return H.reshape(len(self.parts[c]), V, n, n)

    def kern(self, q: int, j: int, s: np.ndarray) -> np.ndarray:
        it = self.items[q]
        sy_ = self.synth[it.c]
        dd = np.asarray(it.pred[j], dtype=np.float64) + s + self.br[q][j] - np.asarray(it.kc[j], dtype=np.float64)
        return self.EB[q][j] * np.exp(-2j * math.pi * (sy_.fx * float(dd[0]) + sy_.fy * float(dd[1])))

def present_design(pm: Any) -> np.ndarray:
    C, K = (int(pm.C), len(pm.lam[0]))
    D = np.zeros((C, K, 37, 17))
    for c in range(C):
        for p in range(16):
            X = np.zeros((1, TF.NZ))
            X[0, p] = 1.0
            D[c, :, :, p] = pm.coef_local(X, c, None, None)[0]
        D[c, :, :, 16] = pm.coef_local(np.zeros((1, TF.NZ)), c, None, [1.0])[0] - pm.coef_local(np.zeros((1, TF.NZ)), c, None, None)[0]
    return D

class GroupFit:

    def __init__(self, terms: Sequence[PanelTerm], cfg: FitConfigV4, *, cols: Sequence[int], steps: Sequence[float], ridge: Sequence[int], extra_priors: Sequence[tuple]=(), continuity: Optional[tuple]=None, deadline: Optional[float]=None):
        self.T, self.cfg, self.deadline = (list(terms), cfg, deadline)
        self.cols = list(cols)
        self.P = len(self.cols)
        self.h = np.asarray(steps, dtype=np.float64)
        self.ridge = list(ridge)
        self.extra = list(extra_priors)
        self.cont = continuity
        self.np_ = len(self.T)
        self.i_amp = self.P
        self.i_sh = []
        k = self.P + self.np_
        for t in self.T:
            self.i_sh.append(k)
            k += 2 * t.nq
        self.n = k
        self.nrow = int(sum((t.nrow for t in self.T)))
        self.n_fun = self.n_jac = 0
        self.last_dth = None
        ar, r0 = (np.zeros(self.nrow, dtype=int), 0)
        for ti, t in enumerate(self.T):
            ar[r0:r0 + t.nrow] = ti
            r0 += t.nrow
        self._ar = ar
        self._dn = np.concatenate([t.dn for t in self.T]) if self.T else np.zeros(0)

    def x0(self, numbers: Optional[np.ndarray]=None) -> np.ndarray:
        x = np.zeros(self.n)
        if numbers is not None:
            x[:self.P] = numbers
        x[self.i_amp:self.i_amp + self.np_] = 1.0
        for t, i in zip(self.T, self.i_sh):
            x[i:i + 2 * t.nq] = t.s0
        return x

    def _check_time(self, need: float=0.0) -> None:
        if self.deadline is not None and time.time() + need > self.deadline:
            raise _OutOfTime()

    def evaluate(self, x: np.ndarray, jac: bool=False):
        V = 1 + (self.P if jac else 0)
        A = np.repeat(x[None, :self.P], V, 0)
        if jac:
            A[1 + np.arange(self.P), np.arange(self.P)] += self.h
            self.n_jac += 1
        else:
            self.n_fun += 1
        g = np.zeros(self.nrow)
        dth = np.zeros((self.nrow, self.P)) if jac else None
        dsh = np.zeros((self.nrow, 2)) if jac else None
        r_off = 0
        for ti, t in enumerate(self.T):
            Zl = t.Z0[None] + np.einsum('ckjp,vp->vckj', t.D, A)
            sh = x[self.i_sh[ti]:self.i_sh[ti] + 2 * t.nq].reshape(-1, 2)
            for c in range(t.C):
                if not any((it.c == c for it in t.items)):
                    continue
                H = t.spectra(c, Zl[:, c])
                sy_ = t.synth[c]
                for q, it in enumerate(t.items):
                    if it.c != c:
                        continue
                    for j in range(len(it.kc)):
                        kern = t.kern(q, j, sh[q])
                        sl = slice(r_off + t.row0[q] + j * t.m2, r_off + t.row0[q] + (j + 1) * t.m2)
                        if jac:
                            Pp = sy_.patches(H[it.k], kern)
                            _, gr = sy_.patches(H[it.k][:1], kern, grad=True)
                            g[sl] = Pp[0].ravel()
                            dth[sl] = ((Pp[1:] - Pp[0:1]) / self.h[:, None, None]).reshape(self.P, -1).T
                            dsh[sl, 0] = gr[0, 0].ravel()
                            dsh[sl, 1] = gr[1, 0].ravel()
                        else:
                            g[sl] = sy_.patches(H[it.k][:1], kern)[0].ravel()
                del H
            r_off += t.nrow
        if jac:
            self.last_dth = dth
        return (g, dth, dsh) if jac else g

    def _amp_rows(self) -> np.ndarray:
        return self._ar

    def residual(self, x: np.ndarray, g: np.ndarray) -> np.ndarray:
        al = x[self.i_amp:self.i_amp + self.np_][self._ar]
        rd = (al * g - self._dn) / self.cfg.sigma_rel
        pr = [x[:self.P][self.ridge] / self.cfg.ridge_sigma, (x[self.i_amp:self.i_amp + self.np_] - 1.0) / self.cfg.amp_sigma]
        for t, i in zip(self.T, self.i_sh):
            pr.append((x[i:i + 2 * t.nq] - t.s0) / t.ssig)
        pr.append(np.array([(x[k] - m) / s for k, m, s in self.extra]))
        if self.cont is not None:
            pr.append(self.cont[1] * (x[:self.P] - self.cont[0]))
        return np.concatenate([rd] + pr)

    def jacobian(self, x: np.ndarray, g: np.ndarray, dth: np.ndarray, dsh: np.ndarray) -> np.ndarray:
        sg = self.cfg.sigma_rel
        ar = self._amp_rows()
        al = x[self.i_amp:self.i_amp + self.np_][ar]
        npr = len(self.ridge) + self.np_ + sum((2 * t.nq for t in self.T)) + len(self.extra) + (self.P if self.cont is not None else 0)
        J = np.zeros((self.nrow + npr, self.n))
        J[:self.nrow, :self.P] = (al / sg)[:, None] * dth
        J[np.arange(self.nrow), self.i_amp + ar] = g / sg
        r_off = 0
        for ti, t in enumerate(self.T):
            for q in range(t.nq):
                sl = slice(r_off + t.row0[q], r_off + t.row0[q] + t.rows[q])
                J[sl, self.i_sh[ti] + 2 * q] = al[sl] / sg * dsh[sl, 0]
                J[sl, self.i_sh[ti] + 2 * q + 1] = al[sl] / sg * dsh[sl, 1]
            r_off += t.nrow
        r0 = self.nrow
        for i, ci in enumerate(self.ridge):
            J[r0 + i, ci] = 1.0 / self.cfg.ridge_sigma
        r0 += len(self.ridge)
        for i in range(self.np_):
            J[r0 + i, self.i_amp + i] = 1.0 / self.cfg.amp_sigma
        r0 += self.np_
        for t, i0 in zip(self.T, self.i_sh):
            for i in range(2 * t.nq):
                J[r0 + i, i0 + i] = 1.0 / t.ssig[i]
            r0 += 2 * t.nq
        for i, (k, m, s) in enumerate(self.extra):
            J[r0 + i, k] = 1.0 / s
        r0 += len(self.extra)
        if self.cont is not None:
            J[r0 + np.arange(self.P), np.arange(self.P)] = self.cont[1]
        return J

    def data_rms(self, x: np.ndarray, g: np.ndarray) -> tuple[float, list]:
        al = x[self.i_amp:self.i_amp + self.np_][self._ar]
        rd = (al * g - self._dn) / self.cfg.sigma_rel
        per, r_off = ([], 0)
        for ti, t in enumerate(self.T):
            for q, it in enumerate(t.items):
                sl = slice(r_off + t.row0[q], r_off + t.row0[q] + t.rows[q])
                per.append({'panel': t.m.roi, 'plane': int(it.k), 'dz_um': float(it.dz), 'channel': int(it.c), 'rms': float(np.sqrt(np.mean(rd[sl] ** 2)))})
            r_off += t.nrow
        return (float(np.sqrt(np.mean(rd ** 2))) if len(rd) else float('nan'), per)

def lm_solve(F: GroupFit, x: np.ndarray, *, max_iter: int, tol: float, mu: float=0.01, log: Callable=lambda m: None) -> tuple[np.ndarray, str, Optional[np.ndarray], list]:
    g = F.evaluate(x)
    r = F.residual(x, g)
    cost = float(r @ r)
    rm, _ = F.data_rms(x, g)
    path = [{'it': 0, 'cost': cost, 'data_rms': rm, 'mu': mu}]
    t_jac, status, J, it, rel = (8.0, 'max_iter', None, 0, None)
    while it < int(max_iter):
        F._check_time(1.6 * t_jac + 12.0)
        t1 = time.time()
        g, dth, dsh = F.evaluate(x, jac=True)
        J = F.jacobian(x, g, dth, dsh)
        t_jac = time.time() - t1
        r = F.residual(x, g)
        A, b = (J.T @ J, J.T @ r)
        Dg = np.diag(A).copy()
        Dg[Dg <= 0] = 1.0
        ok, tries, cn, xn, gn = (False, 0, cost, x, g)
        while tries < 10:
            tries += 1
            try:
                step = -np.linalg.solve(A + mu * np.diag(Dg), b)
            except np.linalg.LinAlgError:
                mu *= 10.0
                continue
            xn = x + step
            F._check_time(3.0)
            gn = F.evaluate(xn)
            rn = F.residual(xn, gn)
            cn = float(rn @ rn)
            if np.isfinite(cn) and cn < cost:
                ok = True
                break
            mu *= 6.0
        if not ok:
            status = 'converged (no further decrease)' if rel is not None and rel < 0.0001 else 'stalled'
            break
        rel = (cost - cn) / max(cost, 1e-300)
        x, cost, g = (xn, cn, gn)
        mu = max(mu / 6.0, 1e-09)
        it += 1
        rm, _ = F.data_rms(x, g)
        path.append({'it': it, 'cost': cost, 'data_rms': rm, 'mu': mu, 'rel': rel, 'max_step_numbers': float(np.abs(step[:F.P]).max()) if F.P else 0.0, 't_jac': round(t_jac, 2)})
        log(f'it {it}: cost {cost:.6g} (rel {rel:.2e}), data rms {rm:.4f}, jac {t_jac:.1f} s')
        if rel < tol:
            status = 'converged'
            break
    return (x, status, J, path)

def select_groups(panels: Sequence[DV.Panel], state: Any, planes: Sequence[Mapping], *, min_dots: int=3, r_cap: float=0.97, gap: float=0.006, per_group: int=1, prefer: Sequence[str]=()) -> tuple[list, dict]:
    axis = np.array([state.geometry.cx_px, state.geometry.cy_px])
    have = set.intersection(*[set(p['rois']) for p in planes]) if planes else set()
    cand, skipped = ([], {'few_dots': [], 'beyond_r_cap': [], 'missing_plane': []})
    for pn in panels:
        r = float(np.hypot(*pn.window_centre_px - axis) / state.rho_max_px)
        if len(pn.dots_cu) < min_dots:
            skipped['few_dots'].append(pn.roi_id)
        elif r >= r_cap:
            skipped['beyond_r_cap'].append(pn.roi_id)
        elif pn.roi_id not in have:
            skipped['missing_plane'].append(pn.roi_id)
        else:
            cand.append((r, pn))
    cand.sort(key=lambda t: (t[0], t[1].roi_id))
    groups, cur = ([], [])
    for r, pn in cand:
        if cur and r - cur[-1][0] > gap:
            groups.append(cur)
            cur = []
        cur.append((r, pn))
    if cur:
        groups.append(cur)
    pref = {str(p): i for i, p in enumerate(prefer)}
    out = []
    for g in groups:
        rm = float(np.mean([t[0] for t in g]))
        order = sorted(g, key=lambda t: (pref.get(t[1].roi_id, 10 ** 6), -len(t[1].dots_cu), abs(t[0] - rm), t[1].roi_id))
        out.append({'r_window': rm, 'panels': [t[1] for t in order[:max(1, int(per_group))]], 'all_panels': [f'{t[1].roi_id}@{t[0]:.4f}' for t in g], 'n_dots': [len(t[1].dots_cu) for t in g]})
    return (out, {'n_candidates': len(cand), 'n_groups': len(out), 'gap': gap, 'skipped': skipped, 'groups': [{'r_window': round(g['r_window'], 4), 'panels': [p.roi_id for p in g['panels']], 'all': g['all_panels']} for g in out]})

def number_setup(form: str, cfg: FitConfigV4, axis: bool) -> tuple[list, list, list]:
    if form == 'present':
        cols = list(range(17))
        return (cols, [0.001] * 16 + [0.02], list(range(8, 16)))
    cols = form_cols(form, asbuilt=cfg.asbuilt, axis=axis)
    steps = [H_Q[p % 3] for p in cols]
    ridge = [i for i, p in enumerate(cols) if p % 3 == 0 and 9 <= 3 + p // 3 <= 16]
    return (cols, steps, ridge)

def fit_group(terms: Sequence[PanelTerm], cfg: FitConfigV4, *, gi: int, prev: Optional[Mapping], deadline: Optional[float], log: Callable=lambda m: None, start: Optional[Sequence[float]]=None) -> Optional[dict]:
    t0 = time.time()
    r = float(np.mean([t.m.r for t in terms]))
    axis = r < float(cfg.axis_r)
    cols, steps, ridge = number_setup(cfg.form, cfg, axis)
    a_prev = np.zeros(42) if prev is None else np.asarray(prev['a42'], dtype=np.float64)
    free_prev = set() if prev is None else set((int(c) for c in prev['cols']))
    x_pred = a_prev[cols]
    F = GroupFit(terms, cfg, cols=cols, steps=steps, ridge=ridge, deadline=deadline)
    try:
        starts = [('warm' if prev is not None else 'template', F.x0(x_pred))]
        if prev is not None:
            starts.append(('template', F.x0(np.zeros(len(cols)))))
        if start is not None:
            starts.append(('given', F.x0(np.asarray(start, dtype=np.float64)[cols])))
        costs = []
        for nm, xs in starts:
            F._check_time(30.0)
            g = F.evaluate(xs)
            rr = F.residual(xs, g)
            costs.append(float(rr @ rr))
        b = int(np.argmin(costs))
        cont, c_ref = (None, None)
        both = [i for i, p in enumerate(cols) if p in free_prev]
        if prev is not None and float(cfg.continuity_mu) > 0 and both:
            rms_ref = max(float(prev.get('data_rms') or 0.4), 0.3)
            c_ref = 0.5 * F.nrow * rms_ref ** 2
            wv = np.zeros(len(cols))
            wv[both] = math.sqrt(2.0 * float(cfg.continuity_mu) * c_ref) / float(cfg.continuity_scale)
            cont = (x_pred.copy(), wv)
            F.cont = cont
        x, status, J, path = lm_solve(F, starts[b][1], max_iter=cfg.max_iter, tol=cfg.tol, log=log)
        F._check_time(20.0)
        g, dth, dsh = F.evaluate(x, jac=True)
        J = F.jacobian(x, g, dth, dsh)
    except _OutOfTime:
        return None
    rm, per = F.data_rms(x, g)
    res = F.residual(x, g)
    a42 = np.zeros(42)
    a42[cols] = x[:F.P]
    sd = {}
    try:
        Ci = np.linalg.inv(J.T @ J)
        sdv = np.sqrt(np.clip(np.diag(Ci)[:F.P], 0, None)) * rm
        sd = {NAMES42[p]: float(v) for p, v in zip(cols, sdv)}
    except np.linalg.LinAlgError:
        Ci = None
    sl42, slsd42 = (np.zeros(42), np.full(42, np.nan))
    try:
        ar = F._amp_rows()
        al = x[F.i_amp:F.i_amp + F.np_][ar]
        drow = np.concatenate([t.drow for t in terms])
        Js = (al / cfg.sigma_rel * drow)[:, None] * dth
        rd = res[:F.nrow]
        A_ = Js.T @ Js + np.eye(F.P) / float(cfg.slope_sigma) ** 2
        s = -np.linalg.solve(A_, Js.T @ rd)
        ssd = np.sqrt(np.clip(np.diag(np.linalg.inv(A_)), 0, None)) * rm
        if not axis:
            sl42[cols], slsd42[cols] = (s, ssd)
    except np.linalg.LinAlgError:
        pass
    shifts = []
    for t, i0 in zip(terms, F.i_sh):
        shifts.append(x[i0:i0 + 2 * t.nq].reshape(-1, 2).tolist())
    rec = {'group': int(gi), 'r': r, 'rois': [t.m.roi for t in terms], 'panel_r': [t.m.r for t in terms], 'window_r': [t.m.window_r for t in terms], 'phi': [t.m.phi for t in terms], 'form': cfg.form, 'axis': bool(axis), 'cols': [int(c) for c in cols], 'names': [NAMES42[p] for p in cols] if cfg.form != 'present' else None, 'a42': a42.tolist(), 'x': [float(v) for v in x], 'amp': [float(v) for v in x[F.i_amp:F.i_amp + F.np_]], 'shifts': shifts, 'data_rms': rm, 'per_item': per, 'rms_infocus': float(np.sqrt(np.mean([q['rms'] ** 2 for q in per if abs(q['dz_um']) < 1e-09] or [np.nan]))), 'rms_defocus': float(np.sqrt(np.mean([q['rms'] ** 2 for q in per if abs(q['dz_um']) > 1e-09] or [np.nan]))), 'cost': float(res @ res), 'status': status, 'iterations': len(path) - 1, 'path': path, 'start': starts[b][0], 'start_costs': {nm: c_ for (nm, _), c_ in zip(starts, costs)}, 'sd_numbers': sd, 'slope_dotspan': sl42.tolist(), 'slope_dotspan_sd': [None if not np.isfinite(v) else float(v) for v in slsd42], 'dot_dr_span': [float(min((t.drow.min() for t in terms))), float(max((t.drow.max() for t in terms)))], 'continuity': None if cont is None else {'mu': float(cfg.continuity_mu), 'scale': float(cfg.continuity_scale), 'c_ref': c_ref, 'sigma_eff_waves': float(1.0 / cont[1][both[0]]), 'numbers': [NAMES42[cols[i]] for i in both]}, 'focus': cfg.focus, 'ws_px': [t.m.ws_px for t in terms], 'tan_chi_measured': [t.m.tan_chi for t in terms], 'focus_shift_px': [[s_ for q, s_ in enumerate(sh) if abs(t.items[q].dz) < 1e-09] for t, sh in zip(terms, shifts)], 'focus_shift_channel': [[int(t.items[q].c) for q in range(t.nq) if abs(t.items[q].dz) < 1e-09] for t in terms], 'focus_sigma_px': [[float(t.ssig[2 * q]) for q in range(t.nq) if abs(t.items[q].dz) < 1e-09] for t in terms], 'law': [t.law_info for t in terms], 'law_q_px': [t.law_q.tolist() for t in terms], 'pupil_scale': [[[float(v) for v in t.pm.ps[c]] for c in range(t.C)] for t in terms], 'S': [list(t.pm.S) for t in terms], 'S_ref': [list(t.pm.S_ref) for t in terms], 'breathing_max_px': float(max((np.abs(b_).max() if b_.size else 0.0 for t in terms for b_ in t.br))), 'n_dots': [[int(len(it.kc)) for it in t.items] for t in terms], 'n_psf': int(sum((t.pm.n_psf for t in terms))), 'n_fun': F.n_fun, 'n_jac': F.n_jac, 'seconds': round(time.time() - t0, 2), 'version': PSF_V4_VERSION}
    log(f'group {gi} r={r:.3f} {rec['rois']}: rms {rm:.3f} (in focus {rec['rms_infocus']:.3f}), {status} after {rec['iterations']} it, start {rec['start']}, {rec['seconds']} s')
    return rec

class GroupCache:

    def __init__(self, path: Optional[Path], key: str=''):
        self.path = None if path is None else Path(path)
        self.key = str(key)
        self.rows: dict = {}
        self.meta: dict = {}
        if self.path is not None and self.path.exists():
            try:
                doc = json.loads(self.path.read_text(encoding='utf-8'))
                if doc.get('version') == PSF_V4_VERSION and doc.get('key') == self.key:
                    self.rows = dict(doc.get('groups') or {})
                    self.meta = dict(doc.get('meta') or {})
            except Exception:
                self.rows, self.meta = ({}, {})

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + '.tmp')
        tmp.write_text(json.dumps({'version': PSF_V4_VERSION, 'key': self.key, 'groups': self.rows, 'meta': self.meta}), encoding='utf-8')
        os.replace(tmp, self.path)

    def put(self, k: str, rec: Mapping) -> None:
        self.rows[str(k)] = dict(rec)
        self.save()

def fd_slopes(rg: np.ndarray, X: np.ndarray) -> np.ndarray:
    G = len(rg)
    S = np.zeros_like(X)
    if G < 2:
        return S
    for i in range(G):
        if 0 < i < G - 1:
            hl, hr = (rg[i] - rg[i - 1], rg[i + 1] - rg[i])
            dl, dr = ((X[i] - X[i - 1]) / hl, (X[i + 1] - X[i]) / hr)
            S[i] = (hr * dl + hl * dr) / (hl + hr)
        elif i == 0:
            S[i] = (X[1] - X[0]) / (rg[1] - rg[0])
        else:
            S[i] = (X[-1] - X[-2]) / (rg[-1] - rg[-2])
    if rg[0] < 0.001:
        S[0] = 0.0
        for p in range(X.shape[1]):
            j = 3 + p // 3
            if j in ODD_M:
                S[0, p] = (X[1, p] - X[0, p]) / (rg[1] - rg[0])
    return S

def group_slopes(groups: Sequence[Mapping], rule: str='blend', *, fd_floor: float=0.02) -> tuple[np.ndarray, np.ndarray, dict]:
    if rule not in SLOPE_RULES:
        raise ValueError(f'slope rule must be one of {SLOPE_RULES}')
    gs = sorted(groups, key=lambda g: float(g['r']))
    rg = np.array([float(g['r']) for g in gs])
    X = np.array([np.asarray(g['a42'], dtype=np.float64) for g in gs])
    Sf = fd_slopes(rg, X)
    Sd = np.array([np.asarray(g.get('slope_dotspan') or np.zeros(42), dtype=np.float64) for g in gs])
    Sdsd = np.array([[np.nan if v is None else float(v) for v in g.get('slope_dotspan_sd') or [None] * 42] for g in gs])
    G = len(gs)
    sf_sd = np.full_like(X, np.inf)
    for i in range(G):
        if 0 < i < G - 1:
            dl = (X[i] - X[i - 1]) / (rg[i] - rg[i - 1])
            dr = (X[i + 1] - X[i]) / (rg[i + 1] - rg[i])
            sf_sd[i] = np.maximum(0.5 * np.abs(dr - dl), fd_floor)
        else:
            sf_sd[i] = np.maximum(np.abs(Sf[i]), fd_floor)
    has_d = np.isfinite(Sdsd) & (Sdsd > 0)
    if rule == 'zero':
        S = np.zeros_like(X)
    elif rule == 'fd':
        S = Sf
    elif rule == 'dotspan':
        S = np.where(has_d, Sd, Sf)
    else:
        wd = np.where(has_d, 1.0 / np.where(has_d, Sdsd, 1.0) ** 2, 0.0)
        wf = 1.0 / sf_sd ** 2
        S = (wd * Sd + wf * Sf) / (wd + wf)
    if rg[0] < 0.001 and rule != 'dotspan':
        S[0] = Sf[0]
    return (rg, X, S, {'rule': rule, 'fd_floor': fd_floor, 'fd': Sf.tolist(), 'dotspan': Sd.tolist(), 'dotspan_sd': np.where(np.isfinite(Sdsd), Sdsd, -1.0).tolist()})

def field_numbers(rg: np.ndarray, X: np.ndarray, S: np.ndarray, r: Sequence[float], interp: str='hermite') -> np.ndarray:
    from scipy.interpolate import CubicHermiteSpline
    rc = np.clip(np.asarray(r, dtype=np.float64), rg[0], rg[-1])
    if len(rg) == 1:
        return np.repeat(X[:1], len(rc), 0)
    if interp == 'linear':
        return np.stack([np.interp(rc, rg, X[:, p]) for p in range(X.shape[1])], 1)
    if interp != 'hermite':
        raise ValueError(f'interp must be one of {INTERPS}')
    return CubicHermiteSpline(rg, X, S, axis=0)(rc)

def dense_nodes(rg: Sequence[float], step: float=0.0125) -> np.ndarray:
    return np.unique(np.round(np.concatenate([np.arange(0.0, 1.0 + 1e-09, float(step)), np.asarray(rg, float), [1.0]]), 9))

def block_from_groups(tmpl: Any, geo: Any, groups: Sequence[Mapping], *, interp: str='hermite', slopes: str='dotspan', node_step: float=0.0125, fd_floor: float=0.02, law: bool=True) -> tuple[PSFFieldV2, dict]:
    rg, X, S, sinfo = group_slopes(groups, slopes, fd_floor=fd_floor)
    nodes = dense_nodes(rg, node_step)
    Xn = field_numbers(rg, X, S, nodes, interp)
    lam = np.asarray(tmpl.spectral['wavelengths_um'], dtype=np.float64)
    w = np.asarray(tmpl.spectral['weights'], dtype=np.float64)
    fno, pitch = (float(tmpl.psf.fno), float(tmpl.pitch_um))
    ps, pinfo = PL.node_scales(tmpl, nodes, clip_lo=PL.CLIP_LO_DEFAULT, clip_hi=PL.CLIP_HI_DEFAULT)
    ax = np.array([tmpl.geometry.cx_px, tmpl.geometry.cy_px], dtype=np.float64)
    W_, H_ = (float(tmpl.sensor.width_px), float(tmpl.sensor.height_px))
    dg = np.array([W_, H_]) / math.hypot(W_, H_)
    D = design42(lam)
    Z = np.einsum('ckjp,fp->fckj', D, Xn)
    laws = []
    for i, rn in enumerate(nodes):
        if law:
            q, li = geometry_law(geo, ax + rn * float(tmpl.rho_max_px) * dg, lam, w)
        else:
            q, li = (np.zeros(lam.shape), {'d_rg_px': 0.0, 'd_bg_px': 0.0})
        Z[i, :, :, 2] += tilt_for(q, lam, ps[i, :, 1], fno, pitch)
        laws.append([li.get('d_rg_px', 0.0), li.get('d_bg_px', 0.0)])
    A_ = recentre(Z, lam, w, ps[:, :, 1], fno, pitch)
    blk = PSFFieldV2(field_r=nodes, zernike=Z, fno=fno, pupil_scale_xy=ps, pupil_vignetting=None, source='synthetic')
    return (blk, {'n_groups': len(rg), 'group_r': rg.tolist(), 'n_nodes': int(len(nodes)), 'interp': interp, 'slopes': sinfo, 'constant_beyond_r': float(rg[-1]), 'r_first': float(rg[0]), 'recentre_px_max': float(np.abs(A_).max()), 'law_rg_bg_px_at_nodes': laws, 'pupil_law_clips': pinfo.get('n_clipped'), 'numbers_at_nodes': Xn.tolist()})
BD_HP = 17
BD_HALF = 18

def bigdot_panels(bundle: Any, state: Any, pose: DV.Pose, r_lo: float, r_hi: float, *, hp: int=BD_HP, ring_gap: float=0.03) -> tuple[list, dict]:
    man, lay = (bundle.manifest, bundle.layout)
    framing = DV.set_framing(man)
    ax = np.array([state.geometry.cx_px, state.geometry.cy_px])
    lat = [L for L in lay.get('lattices', []) if L.get('type') == 'dot_lattice']
    if not lat:
        return ([], {'note': 'no dot lattice in the layout'})
    L0 = lat[0]
    xy = np.array([[m_[2], m_[3]] for m_ in L0['members']], dtype=np.float64)
    R = float(L0['radius'])
    G, _ = DV.predict(state, 1, xy, framing, pose)
    rois = []
    for r in man.get('rois', []):
        wr = float(np.hypot(*np.asarray(r['window_center_px'], dtype=np.float64) - ax) / state.rho_max_px)
        if r_lo < wr < r_hi:
            rois.append((wr, r))
    if not rois:
        return ([], {'note': f'no window with r in ({r_lo:.3f}, {r_hi:.3f})'})
    mid = 0.5 * (r_lo + r_hi)
    ring = min(rois, key=lambda t: abs(t[0] - mid))[0]
    out = []
    for wr, r in rois:
        if abs(wr - ring) > ring_gap:
            continue
        x0, y0, x1, y1 = (int(v) for v in r['window_box'])
        inside = [i for i in range(len(xy)) if x0 + hp + 1 <= G[i, 0] <= x1 - hp - 2 and y0 + hp + 1 <= G[i, 1] <= y1 - hp - 2]
        if not inside:
            continue
        out.append(DV.Panel(roi_id=str(r['roi_id']), box=(x0, y0, x1, y1), centre_cu=xy[inside].mean(0), dots_cu=xy[inside], radius_cu=np.full(len(inside), R), element_ids=[int(i) for i in inside], window_centre_px=np.asarray(r['window_center_px'], dtype=np.float64), window_shifted=bool(any(r.get('window_shifted_px') or [0, 0]))))
    return (out, {'ring_r': ring, 'interval': [r_lo, r_hi], 'radius_cu': R, 'rois': [p.roi_id for p in out]})

def measure_bigdot(bundle: Any, state: Any, panel: DV.Panel, pose: DV.Pose, *, hp: int=BD_HP) -> Optional[PanelMeas]:
    man, lay = (bundle.manifest, bundle.layout)
    planes = [p for p in DV.chart_planes(man) if abs(float(p['dz_um'])) < 1e-09]
    if not planes:
        return None
    flat_id = DV.flat_shot(man)
    want = {planes[0]['shot_id']} | ({flat_id} if flat_id else set())
    imgs = {}
    for s, r, img, side in bundle.windows(shots=want, rois={panel.roi_id}):
        imgs[str(s['shot_id'])] = np.asarray(img, dtype=np.float64)
    im = imgs.get(planes[0]['shot_id'])
    if im is None:
        return None
    framing = DV.set_framing(man)
    contrast = 1.0 - float(lay['levels']['ink']) / float(lay['levels']['paper'])
    org = np.array([panel.box[0], panel.box[1]], dtype=np.float64)
    C = int(state.n_channels)
    pred, jacs = ([], [])
    for c in range(C):
        G, J = DV.predict(state, c, panel.dots_cu, framing, pose)
        pred.append(G - org)
        jacs.append(J)
    rec = DV.measure_plane(im, imgs.get(flat_id) if flat_id else None, pred, contrast, hp=hp, max_dev_px=3.0)
    items = []
    for c in range(C):
        rc = rec[c]
        idx = [int(i) for i in rc['idx']]
        if not idx:
            return None
        items.append(TF.PlaneChan(k=0, c=c, dz=0.0, kc=rc['k'].astype(np.float64), pred=pred[c][idx], jac=jacs[c][idx], rad=panel.radius_cu[idx], amp=rc['amp'], patches=rc['patches'], shift0=np.asarray(rc['shift0'], dtype=np.float64)))
    ax = np.array([state.geometry.cx_px, state.geometry.cy_px])
    p_nat = pred[1].mean(0) + org
    dv = p_nat - ax
    d = TF.PanelData(roi_id=panel.roi_id, p=p_nat, r=float(np.hypot(*dv) / state.rho_max_px), planes=[{'shot_id': planes[0]['shot_id'], 'dz_um': 0.0}], items=items, info={'tan_chi': [0.0] * C, 'kind': 'big dot (in focus)', 'shift0_px': [[float(v) for v in rec[c]['shift0']] for c in range(C)]})
    return PanelMeas(data=d, roi=panel.roi_id, box0=org, r=float(d.r), phi=float(math.atan2(dv[1], dv[0])), ws_px=[0.0] * C, tan_chi=[0.0] * C)

def bigdot_gap(groups: Sequence[Mapping], lo: float=0.08, hi: float=0.55) -> Optional[tuple]:
    rg = sorted((float(g['r']) for g in groups))
    best = None
    for a, b in zip(rg[:-1], rg[1:]):
        if a >= lo and b <= hi and (best is None or b - a > best[1] - best[0]):
            best = (float(a), float(b))
    return best

def fit_bigdot(tmpl: Any, geo: Any, bundle: Any, pose: DV.Pose, groups: Sequence[Mapping], cfg: FitConfigV4, *, interp: str='hermite', slopes: str='dotspan', fd_floor: float=0.02, deadline: Optional[float]=None, log: Callable=lambda m: None) -> tuple[Optional[dict], str]:
    gs = sorted(groups, key=lambda g: float(g['r']))
    best = bigdot_gap(gs)
    if best is None:
        return (None, 'no gap between the radius groups inside r 0.08-0.55')
    pans, binfo = bigdot_panels(bundle, tmpl, pose, best[0] + 0.02, best[1] - 0.02)
    meas = [m for m in (measure_bigdot(bundle, tmpl, p, pose) for p in pans) if m is not None]
    if not meas:
        log(f'big dots: nothing usable in the gap {best} ({binfo})')
        return (None, f'no measurable big dot in the gap {best[0]:.3f}-{best[1]:.3f} ({binfo.get('note') or str(len(pans)) + ' window(s), no dot measured'})')
    rec = fit_bigdot_meas(tmpl, geo, meas, gs, cfg, interp=interp, slopes=slopes, fd_floor=fd_floor, deadline=deadline, log=log, gap=best, binfo=binfo)
    return (rec, '') if rec is not None else (None, 'out of time')

def fit_bigdot_meas(tmpl: Any, geo: Any, meas: Sequence[PanelMeas], groups: Sequence[Mapping], cfg: FitConfigV4, *, interp: str='hermite', slopes: str='dotspan', fd_floor: float=0.02, deadline: Optional[float]=None, log: Callable=lambda m: None, gap: Optional[Sequence[float]]=None, binfo: Optional[Mapping]=None) -> Optional[dict]:
    t0 = time.time()
    gs = sorted(groups, key=lambda g: float(g['r']))
    best = tuple(gap) if gap is not None else bigdot_gap(gs)
    r_bd = float(np.mean([m.r for m in meas]))
    rg_, X, S, _ = group_slopes(gs, slopes, fd_floor=fd_floor)
    x_interp = field_numbers(rg_, X, S, [r_bd], interp)[0]
    cfg_bd = copy.copy(cfg)
    cfg_bd.half_px, cfg_bd.hp = (BD_HALF, BD_HP)
    cols, steps, ridge = number_setup(cfg.form, cfg, False)
    terms = [PanelTerm(tmpl, geo, m, cfg_bd, form=cfg.form, cols=cols, prof=None) for m in meas]
    F = GroupFit(terms, cfg_bd, cols=cols, steps=steps, ridge=ridge, deadline=deadline)
    x_pred = x_interp[cols]
    c_ref = 0.5 * F.nrow * 0.3 ** 2
    mu_bd = 10.0 * float(cfg.continuity_mu)
    wv = np.full(len(cols), math.sqrt(2.0 * mu_bd * c_ref) / float(cfg.continuity_scale))
    try:
        F._check_time(60.0)
        x0 = F.x0(x_pred)
        F.cont = (x_pred.copy(), wv)
        x, status, J, path = lm_solve(F, x0, max_iter=cfg.max_iter, tol=cfg.tol, log=log)
        g, dth, dsh = F.evaluate(x, jac=True)
        J = F.jacobian(x, g, dth, dsh)
    except _OutOfTime:
        return None
    rm, per = F.data_rms(x, g)
    a42 = np.zeros(42)
    a42[cols] = x[:F.P]
    try:
        Jd = J[:F.nrow, :F.P]
        sd_data = np.sqrt(np.clip(np.diag(np.linalg.pinv(Jd.T @ Jd)), 0, None)) * rm
    except np.linalg.LinAlgError:
        sd_data = np.full(F.P, np.nan)
    rec = {'kind': 'bigdot', 'group': -1, 'r': r_bd, 'rois': [m.roi for m in meas], 'panel_r': [m.r for m in meas], 'gap': None if best is None else list(best), 'windows': dict(binfo or {}), 'cols': [int(c) for c in cols], 'a42': a42.tolist(), 'a42_prior': x_interp.tolist(), 'x': [float(v) for v in x], 'amp': [float(v) for v in x[F.i_amp:F.i_amp + F.np_]], 'data_rms': rm, 'rms_infocus': rm, 'rms_defocus': float('nan'), 'per_item': per, 'status': status, 'iterations': len(path) - 1, 'path': path, 'start': 'field model of the groups', 'slope_dotspan': np.zeros(42).tolist(), 'slope_dotspan_sd': [None] * 42, 'continuity': {'mu': mu_bd, 'scale': float(cfg.continuity_scale), 'c_ref': c_ref, 'sigma_eff_waves': float(1.0 / wv[0]), 'numbers': 'all free'}, 'sd_numbers_data_only': {NAMES42[p]: float(v) for p, v in zip(cols, sd_data)}, 'law': [t.law_info for t in terms], 'n_psf': int(sum((t.pm.n_psf for t in terms))), 'n_fun': F.n_fun, 'n_jac': F.n_jac, 'seconds': round(time.time() - t0, 2), 'version': PSF_V4_VERSION}
    log(f'big dots {rec['rois']} r={r_bd:.3f} (gap {rec['gap']}): rms {rm:.3f}, {status} after {rec['iterations']} it, {rec['seconds']} s; max |change from the field model| {np.abs(a42 - x_interp).max():.4f}')
    return rec

def stage_key(cfg: FitConfigV4, extra: Mapping) -> str:
    import hashlib
    doc = {'v': PSF_V4_VERSION, 'cfg': {k: getattr(cfg, k) for k in sorted(cfg.__dataclass_fields__)}, **dict(extra)}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()[:20]

def run_stage_v4(tmpl: Any, geo: Any, bundle: Any, pose: DV.Pose, *, cfg: FitConfigV4, min_dots: int=3, dots_per_panel: int=6, min_planes: int=3, per_group: int=1, prefer: Sequence[str]=(), cache: Optional[GroupCache]=None, deadline: Optional[float]=None, est_group_s: float=60.0, interp: str='hermite', slopes: str='dotspan', node_step: float=0.0125, fd_floor: float=0.02, gap: float=0.006, bigdot_bundle: Any=None, bigdot_pose: Optional[DV.Pose]=None, log: Callable=lambda m: None) -> dict:
    man = bundle.manifest
    planes = DV.chart_planes(man)
    TF.check_planes(planes, min_planes)
    panels = DV.panels_of(man, bundle.layout)
    if not panels:
        raise TF.ThroughFocusMissing('the capture set has no micro-dot panel')
    groups, sinfo = select_groups(panels, tmpl, planes, min_dots=min_dots, gap=float(gap), per_group=per_group, prefer=prefer)
    if not groups:
        raise TF.ThroughFocusMissing(f'no micro-dot panel is usable ({sinfo['skipped']})')
    cache = cache or GroupCache(None)
    flat_id = DV.flat_shot(man)
    ax = np.array([tmpl.geometry.cx_px, tmpl.geometry.cy_px])
    meas = {}
    t_m = time.time()
    for g in groups:
        for pn in g['panels']:
            m = measure_v4(bundle, tmpl, pn, pose, planes, flat_id=flat_id, hp=cfg.hp, dots_per_panel=dots_per_panel, min_dots=min_dots)
            m.window_r = float(np.hypot(*pn.window_centre_px - ax) / tmpl.rho_max_px)
            meas[pn.roi_id] = m
    prof = breathing_profile(list(meas.values()), int(tmpl.n_channels))
    log(f'{len(groups)} radius groups, {len(meas)} panels measured in {time.time() - t_m:.1f} s; breathing profile tc(r) coefficients {np.round(prof['coef'], 4).tolist()} (rms {prof['rms']})')
    recs, pending, times = ([], [], [])
    n_cache, stopped, prev = (0, False, None)
    for gi, g in enumerate(groups):
        k = f'g{gi:02d}:' + '+'.join((p.roi_id for p in g['panels']))
        if k in cache.rows and (not stopped):
            prev = cache.rows[k]
            recs.append(prev)
            n_cache += 1
            continue
        est = float(np.mean(times)) if times else float(est_group_s)
        if stopped or (deadline is not None and time.time() + est > deadline):
            stopped = True
            pending.append(k)
            continue
        t0 = time.time()
        r_g = float(np.mean([meas[p.roi_id].r for p in g['panels']]))
        cols = number_setup(cfg.form, cfg, r_g < float(cfg.axis_r))[0]
        terms = [PanelTerm(tmpl, geo, meas[pn.roi_id], cfg, form=cfg.form, cols=cols, prof=prof) for pn in g['panels']]
        rec = fit_group(terms, cfg, gi=gi, prev=prev, deadline=deadline, log=log)
        if rec is None:
            stopped = True
            pending.append(k)
            continue
        rec['key'] = k
        rec['group_window_r'] = float(g['r_window'])
        rec['group_all_panels'] = g['all_panels']
        cache.put(k, rec)
        recs.append(rec)
        prev = rec
        times.append(time.time() - t0)
    bd, bd_missing = (None, None)
    if bigdot_bundle is not None and (not pending):
        kb = f'bigdot:{getattr(bigdot_bundle, 'chart_id', 'dots')}:{interp}:{slopes}:fd{float(fd_floor):g}'
        if kb in cache.rows:
            bd = cache.rows[kb]
            n_cache += 1
        elif deadline is not None and time.time() + 120.0 > deadline:
            pending.append(kb)
        else:
            bd, why = fit_bigdot(tmpl, geo, bigdot_bundle, bigdot_pose or DV.Pose(), recs, cfg, interp=interp, slopes=slopes, fd_floor=fd_floor, deadline=deadline, log=log)
            if bd is None and (why == 'out of time' or (deadline is not None and time.time() > deadline - 5.0)):
                pending.append(kb)
            elif bd is None:
                bd_missing = why
            else:
                bd['key'] = kb
                cache.put(kb, bd)
    blk, binfo = (None, {})
    if recs:
        blk, binfo = block_from_groups(tmpl, geo, recs + ([bd] if bd is not None else []), interp=interp, slopes=slopes, node_step=node_step, fd_floor=fd_floor)
        binfo['bigdot'] = None if bd is None else {k_: bd.get(k_) for k_ in ('r', 'rois', 'gap', 'data_rms', 'status', 'iterations', 'seconds', 'windows')}
    return {'block': blk, 'block_info': binfo, 'groups': recs, 'bigdot': bd, 'bigdot_missing': bd_missing, 'pending': pending, 'complete': not pending, 'planes': [{'shot_id': p['shot_id'], 'dz_um': p['dz_um']} for p in planes], 'select': sinfo, 'breathing': {'coef': prof['coef'].tolist(), 'n': prof['n'], 'rms': prof['rms'], 'law': prof['law'], 'tan_chi_measured': {k_: m.tan_chi for k_, m in meas.items()}, 'panel_r': {k_: m.r for k_, m in meas.items()}}, 'ws_px': {k_: m.ws_px for k_, m in meas.items()}, 't_groups_s': [round(t, 1) for t in times], 'n_from_cache': n_cache}
