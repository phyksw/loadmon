from __future__ import annotations
from lensrestore.engine.core.sensor_default import PITCH_UM as _PITCH_UM, SIZE_PX as _SIZE_PX
import copy
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.core.lens_state_v2 import GEOM_KNOTS_V2, GEOM_W_MAX, LensStateV2, MisalignmentV2, _spline_penalty, bspline_design, bspline_eval, default_sensor, make_state_v2, pchip_eval, radial_h_coef_from_samples, sensor_centre
from lensrestore.engine.estimation.v1.inks import Ink, chart_to_u
NB = len(GEOM_KNOTS_V2) - 4
REF_SET_ORDER = ('micro_dot', 'dot_grid')

class _Unchecked(LensStateV2):

    def validate(self, dense: int=2001) -> None:
        return None

def spec_cra_table(spec: Mapping) -> Optional[dict]:
    r, d = (spec.get('field_r'), spec.get('cra_deg_by_field'))
    if not r or not d or len(r) != len(d) or (len(r) < 2):
        return None
    r = np.asarray(r, dtype=np.float64)
    d = np.asarray(d, dtype=np.float64)
    if np.any(np.diff(r) <= 0):
        return None
    return {'r': r.tolist(), 'deg': d.tolist()}

@dataclass
class RadialGuess:
    T: float
    framing: dict
    c: np.ndarray
    psi: float = 0.0
    a: np.ndarray = field(default_factory=lambda: np.zeros(4))
    cra: Optional[dict] = None
    pitch_um: float = _PITCH_UM
    rho_max: float = 2500.0

    def h(self, w: np.ndarray) -> np.ndarray:
        return self.a[0] * w + self.a[1] * w ** 3 + self.a[2] * w ** 5 + self.a[3] * w ** 7

    def map_u(self, u: np.ndarray, dz: float=0.0) -> np.ndarray:
        u = np.asarray(u, dtype=np.float64)
        w = np.hypot(u[..., 0], u[..., 1]) / self.T
        ok = w > 1e-15
        uh = np.where(ok[..., None], u / np.where(ok, w * self.T, 1.0)[..., None], 0.0)
        q = self.h(w)[..., None] * uh
        cs, sn = (math.cos(self.psi), math.sin(self.psi))
        R = np.array([[cs, sn], [-sn, cs]])
        p = self.c + q @ R.T
        if abs(dz) > 1e-12 and self.cra is not None:
            d = p - self.c
            rr = np.hypot(d[..., 0], d[..., 1])
            t = np.tan(np.radians(pchip_eval(rr / self.rho_max, np.asarray(self.cra['r']), np.asarray(self.cra['deg']))))
            p = p + np.where((rr > 1e-09)[..., None], d / np.maximum(rr, 1e-09)[..., None], 0.0) * (dz * t / self.pitch_um)[..., None]
        return p

    def map_cu(self, xy: np.ndarray, dz: float=0.0) -> np.ndarray:
        return self.map_u(chart_to_u(xy, self.framing), dz)

def bootstrap_set(view: Any, inks: Sequence[Ink], framing: Mapping, spec: Mapping, *, pitch_um: float = _PITCH_UM, sensor_wh: tuple = _SIZE_PX, margin_px: float=40.0, log: Callable=lambda m: None) -> tuple[RadialGuess, dict]:
    T = float(framing['half_diag_tan'])
    W, H = sensor_wh
    rho_max = 0.5 * math.hypot(W, H)
    efl = float(spec.get('efl_mm') or 0.0)
    fx = efl / (pitch_um * 0.001) if efl > 0 else rho_max / T
    g = RadialGuess(T=T, framing=dict(framing), c=sensor_centre(default_sensor()).astype(np.float64), psi=0.0, a=np.array([fx * T, rho_max - fx * T, 0.0, 0.0]), cra=spec_cra_table(spec), pitch_um=pitch_um, rho_max=rho_max)
    I = np.asarray(view.img, dtype=np.float64)
    F = np.asarray(view.flat, dtype=np.float64)
    ratio = I / np.maximum(F, 1e-12)
    P0 = np.percentile(ratio[1], 90)
    D = (P0 * F - I).mean(0)
    b = int(view.b)
    xs, ys = view.centres()
    cand = [k for k in inks if k.radius / 0.0004 >= 2.0]
    if len(cand) < 6:
        cand = list(inks)
    u_c = np.array([chart_to_u(k.centroid, framing) for k in cand])
    w_c = np.hypot(u_c[:, 0], u_c[:, 1]) / T
    r_cu = np.array([k.radius for k in cand])
    rep = {'P0': float(P0), 'passes': []}
    obs = np.full((len(cand), 2), np.nan)
    for w_lim, terms in ((0.35, 2), (0.55, 2), (0.75, 3), (0.9, 4), (10.0, 4)):
        sel = np.where(w_c <= w_lim)[0]
        if len(sel) < 4:
            continue
        pred = g.map_u(u_c[sel])
        for n, i in enumerate(sel):
            r_img = r_cu[i] * g.a[0]
            Rs = r_img + 0.6 * margin_px
            cxy = pred[n].copy()
            okp = False
            for _ in range(5):
                j0 = int(max(0, math.floor((cxy[0] - Rs) / b)))
                j1 = int(min(view.W, math.ceil((cxy[0] + Rs) / b) + 1))
                i0 = int(max(0, math.floor((cxy[1] - Rs) / b)))
                i1 = int(min(view.H, math.ceil((cxy[1] + Rs) / b) + 1))
                if j1 - j0 < 2 or i1 - i0 < 2:
                    break
                X, Y = np.meshgrid(xs[j0:j1], ys[i0:i1])
                msk = np.hypot(X - cxy[0], Y - cxy[1]) <= Rs
                d = np.clip(D[i0:i1, j0:j1], 0.0, None) * msk
                s = d.sum()
                if s <= 0:
                    break
                new = np.array([(d * X).sum() / s, (d * Y).sum() / s])
                okp = True
                if np.hypot(*new - cxy) < 0.01:
                    cxy = new
                    break
                cxy = new
            if okp:
                obs[i] = cxy
        good = sel[np.isfinite(obs[sel, 0])]
        if len(good) < 4:
            continue
        g, info = _fit_radial(g, u_c[good], obs[good], terms)
        rep['passes'].append({'w_lim': w_lim, 'n': int(len(good)), **info})
        log(f'[bootstrap {view.set_id}] w <= {w_lim}: {len(good)} inks, rms {info['rms_px']:.3f} px')
    rep['c'] = g.c.tolist()
    rep['psi_deg'] = math.degrees(g.psi)
    rep['a'] = g.a.tolist()
    return (g, rep)

def _fit_radial(g: RadialGuess, u: np.ndarray, obs: np.ndarray, terms: int) -> tuple[RadialGuess, dict]:
    from scipy.optimize import least_squares
    x0 = np.concatenate([g.c, [g.psi], g.a[:terms]])

    def model(x):
        gg = copy.copy(g)
        gg.c = x[:2]
        gg.psi = x[2]
        a = np.zeros(4)
        a[:terms] = x[3:]
        gg.a = a
        return gg.map_u(u)
    keep = np.ones(len(u), dtype=bool)
    for _ in range(3):
        res = least_squares(lambda x: (model(x)[keep] - obs[keep]).ravel(), x0, method='lm')
        r = np.hypot(*(model(res.x) - obs).T)
        mad = np.median(r[keep]) + 1e-06
        new = r <= max(6.0 * mad, 2.0)
        x0 = res.x
        if np.array_equal(new, keep):
            break
        keep = new
    out = copy.copy(g)
    out.c = x0[:2].copy()
    out.psi = float(x0[2])
    a = np.zeros(4)
    a[:terms] = x0[3:]
    out.a = a
    r = np.hypot(*(out.map_u(u) - obs).T)
    return (out, {'rms_px': float(np.sqrt(np.mean(r[keep] ** 2))), 'max_px': float(r[keep].max()), 'n_out': int((~keep).sum())})

@dataclass
class FitData:
    sets: list
    ref_set: str
    framing: dict
    planes: list
    tok: np.ndarray
    ch: np.ndarray
    obs: np.ndarray
    sig: np.ndarray
    set_i: np.ndarray
    plane_i: np.ndarray
    dz_cmd: np.ndarray
    ubar: np.ndarray
    holdout: np.ndarray
    tq_u: list
    tq_a: list
    tokens: list

def build_fit_data(tokens: Sequence[Any], inks_by_set: Mapping[str, Sequence[Ink]], framing_by_set: Mapping[str, Mapping], *, holdout: float=0.2, seed: int=0, channels: int=3) -> FitData:
    sets = sorted({t.set_id for t in tokens}, key=lambda s: (REF_SET_ORDER.index(s) if s in REF_SET_ORDER else 9, s))
    ref = sets[0] if sets else ''
    planes = sorted({(t.set_id, t.shot) for t in tokens if abs(t.dz_cmd) > 1e-09})
    pidx = {p: i for i, p in enumerate(planes)}
    key_maps = {s: {k.key: k for k in inks_by_set[s]} for s in sets}
    rng = np.random.default_rng(int(seed))
    groups = sorted({(t.set_id, t.group) for t in tokens})
    hold_g = {g for g in groups if rng.random() < float(holdout)}
    rows = {k: [] for k in ('tok', 'ch', 'obs', 'sig', 'set_i', 'plane_i', 'dz', 'ubar', 'hold')}
    tq_u, tq_a = ([], [])
    for ti, t in enumerate(tokens):
        fr = framing_by_set[t.set_id]
        ks = [key_maps[t.set_id][k] for k in t.ink_keys]
        u = np.concatenate([chart_to_u(k.pts, fr) for k in ks], 0)
        a = np.concatenate([k.wts for k in ks])
        tq_u.append(u)
        tq_a.append(a)
        ub = (a[:, None] * u).sum(0) / a.sum()
        for c in range(channels):
            if not bool(t.ok[c]) or not np.all(np.isfinite(t.m[c])):
                continue
            rows['tok'].append(ti)
            rows['ch'].append(c)
            rows['obs'].append(t.m[c])
            rows['sig'].append(t.sigma[c])
            rows['set_i'].append(sets.index(t.set_id))
            rows['plane_i'].append(pidx.get((t.set_id, t.shot), -1) if abs(t.dz_cmd) > 1e-09 else -1)
            rows['dz'].append(float(t.dz_cmd))
            rows['ubar'].append(ub)
            rows['hold'].append((t.set_id, t.group) in hold_g)
    return FitData(sets=sets, ref_set=ref, framing={s: dict(framing_by_set[s]) for s in sets}, planes=planes, tok=np.asarray(rows['tok'], dtype=np.int64), ch=np.asarray(rows['ch'], dtype=np.int64), obs=np.asarray(rows['obs'], dtype=np.float64).reshape(-1, 2), sig=np.asarray(rows['sig'], dtype=np.float64).reshape(-1, 2), set_i=np.asarray(rows['set_i'], dtype=np.int64), plane_i=np.asarray(rows['plane_i'], dtype=np.int64), dz_cmd=np.asarray(rows['dz'], dtype=np.float64), ubar=np.asarray(rows['ubar']).reshape(-1, 2), holdout=np.asarray(rows['hold'], dtype=bool), tq_u=tq_u, tq_a=tq_a, tokens=list(tokens))

@dataclass
class GeoConfig:
    tilt_kind: str = 'cra_spec'
    fit_tilt: bool = True
    fit_profile: bool = True
    fit_p: bool = False
    fit_s: bool = False
    smooth_h: float = 1e-07
    smooth_d: float = 1e-06
    prior_offset_tan: float = 0.005
    prior_scale: float = 0.01
    prior_roll_deg: float = 0.3
    prior_dz_um: float = 1.0
    prior_tilt_deg: float = 0.5
    prior_profile: float = 1.0
    prior_axis_px: float = 300.0
    prior_psi_deg: float = 3.0
    prior_p: float = 0.001
    prior_s: float = 0.001
    max_outer: int = 6
    max_inner: int = 8
    tol_px: float = 2e-05
    channels: int = 3
    ref_channel: int = 1

class Model:

    def __init__(self, data: FitData, gcfg: GeoConfig, *, u_ref: float, spec: Mapping, ri: Any=None, sensor: Any=None):
        self.d = data
        self.cfg = gcfg
        self.u_ref = float(u_ref)
        self.spec = dict(spec)
        self.ri = ri
        self.sensor = sensor or default_sensor()
        self.C = gcfg.channels
        self.rc = gcfg.ref_channel
        cra = spec_cra_table(spec)
        if gcfg.tilt_kind == 'cra_spec' and cra is None:
            gcfg.tilt_kind = 'free'
        self.cra = cra
        self.kind = gcfg.tilt_kind
        self.kp = 2 if self.kind == 'cra_spec' else 3
        blocks = [('hG', NB - 1)] + [(f'd{c}', NB - 1) for c in range(self.C) if c != self.rc]
        blocks += [('axis', 2), ('psi', 1)]
        if gcfg.fit_tilt:
            blocks += [('tilt', 2)]
            if gcfg.fit_profile:
                blocks += [('prof', self.C * self.kp)]
        if gcfg.fit_p:
            blocks += [('p', 2)]
        if gcfg.fit_s:
            blocks += [('s', 4)]
        for s in data.sets:
            blocks += [(f'pose:{s}', 2 if s == data.ref_set else 4)]
        for s, shot in data.planes:
            blocks += [(f'dz:{s}:{shot}', 1)]
        self.blocks = blocks
        self.sl: dict[str, slice] = {}
        n = 0
        for name, k in blocks:
            self.sl[name] = slice(n, n + k)
            n += k
        self.n = n
        self.spline_blocks = ['hG'] + [f'd{c}' for c in range(self.C) if c != self.rc]

    def names(self) -> list[str]:
        out = []
        for name, k in self.blocks:
            if name == 'hG':
                out += [f'h{self.rc}[{j}]' for j in range(1, NB)]
            elif name.startswith('d') and name[1:].isdigit():
                out += [f'{name}[{j}]' for j in range(1, NB)]
            elif name == 'axis':
                out += ['cx_px', 'cy_px']
            elif name == 'tilt':
                out += ['tilt_x_deg', 'tilt_y_deg']
            elif name == 'prof':
                out += [f'prof[{c}][{k_}]' for c in range(self.C) for k_ in range(self.kp)]
            elif name.startswith('pose:'):
                out += [f'{name}.ox', f'{name}.oy'] if k == 2 else [f'{name}.lnscale', f'{name}.roll_deg', f'{name}.ox', f'{name}.oy']
            else:
                out += [name] if k == 1 else [f'{name}[{j}]' for j in range(k)]
        return out

    def h_coef(self, th: np.ndarray) -> np.ndarray:
        hg = np.concatenate([[0.0], th[self.sl['hG']]])
        out = np.zeros((self.C, NB))
        for c in range(self.C):
            out[c] = hg if c == self.rc else hg + np.concatenate([[0.0], th[self.sl[f'd{c}']]])
        return out

    def set_h(self, th: np.ndarray, h: np.ndarray) -> np.ndarray:
        th = th.copy()
        th[self.sl['hG']] = h[self.rc, 1:]
        for c in range(self.C):
            if c != self.rc:
                th[self.sl[f'd{c}']] = h[c, 1:] - h[self.rc, 1:]
        return th

    def pose(self, th: np.ndarray, s_i: int) -> tuple[float, float, np.ndarray]:
        s = self.d.sets[s_i]
        v = th[self.sl[f'pose:{s}']]
        if len(v) == 2:
            return (1.0, 0.0, v.copy())
        return (float(math.exp(v[0])), float(v[1]), v[2:4].copy())

    def dz(self, th: np.ndarray, plane_i: int, dz_cmd: float) -> float:
        if plane_i < 0:
            return float(dz_cmd)
        s, shot = self.d.planes[plane_i]
        return float(dz_cmd) + float(th[self.sl[f'dz:{s}:{shot}']][0])

    def state(self, th: np.ndarray, checked: bool=False, name: str='learn_v1_fit') -> LensStateV2:
        tp = {'kind': self.kind, 'coef': np.zeros((self.C, self.kp))}
        tx = ty = 0.0
        if 'tilt' in self.sl:
            tx, ty = (float(v) for v in th[self.sl['tilt']])
            if 'prof' in self.sl:
                tp['coef'] = th[self.sl['prof']].reshape(self.C, self.kp).copy()
        spec = dict(self.spec)
        if self.cra is not None:
            spec['cra_table'] = self.cra
        cls = LensStateV2 if checked else _Unchecked
        st = make_state_v2(name, h_coef=self.h_coef(th), u_ref=self.u_ref, cx_px=float(th[self.sl['axis']][0]), cy_px=float(th[self.sl['axis']][1]), psi_deg=float(th[self.sl['psi']][0]), tilt_x_deg=tx, tilt_y_deg=ty, tilt_profile=tp, spec=spec, sensor=self.sensor, provenance={'producer': 'learn_v1', 'lossy': False}) if checked else None
        if st is None:
            st = _make_unchecked(self, th, tp, tx, ty, spec)
        if 'p' in self.sl:
            st.geometry.p_tan = th[self.sl['p']].copy()
        if 's' in self.sl:
            st.geometry.s_prism = th[self.sl['s']].copy()
        return st

    def _groups(self, rows: np.ndarray):
        d = self.d
        key = np.stack([d.set_i[rows], d.plane_i[rows], d.ch[rows], np.round(d.dz_cmd[rows] * 1000).astype(np.int64)], 1)
        uk, inv = np.unique(key, axis=0, return_inverse=True)
        for gi in range(len(uk)):
            yield (uk[gi], rows[inv.reshape(-1) == gi])

    def u_of(self, th: np.ndarray, s_i: int, u_nom: np.ndarray) -> np.ndarray:
        s, a, o = self.pose(th, s_i)
        c, sn = (math.cos(math.radians(a)), math.sin(math.radians(a)))
        R = np.array([[c, -sn], [sn, c]])
        return s * (u_nom @ R.T) + o

    def point(self, th: np.ndarray, rows: Optional[np.ndarray]=None, st: Optional[LensStateV2]=None) -> np.ndarray:
        d = self.d
        rows = np.arange(len(d.tok)) if rows is None else rows
        st = st or self.state(th)
        out = np.zeros((len(rows), 2))
        pos = {r: i for i, r in enumerate(rows)}
        for (s_i, p_i, c, _), rr in self._groups(rows):
            u = self.u_of(th, int(s_i), d.ubar[rr])
            g = st.geometry_map(int(c), u, dz_um=self.dz(th, int(p_i), d.dz_cmd[rr[0]]))
            out[[pos[r] for r in rr]] = g
        return out

    def exact(self, th: np.ndarray, rows: Optional[np.ndarray]=None, st: Optional[LensStateV2]=None) -> np.ndarray:
        d = self.d
        rows = np.arange(len(d.tok)) if rows is None else rows
        st = st or self.state(th)
        out = np.zeros((len(rows), 2))
        pos = {r: i for i, r in enumerate(rows)}
        for (s_i, p_i, c, _), rr in self._groups(rows):
            toks = d.tok[rr]
            U = np.concatenate([d.tq_u[t] for t in toks], 0)
            A = np.concatenate([d.tq_a[t] for t in toks])
            idx = np.repeat(np.arange(len(toks)), [len(d.tq_a[t]) for t in toks])
            u = self.u_of(th, int(s_i), U)
            dz = self.dz(th, int(p_i), d.dz_cmd[rr[0]])
            G = st.geometry_map(int(c), u, dz_um=dz)
            J = st.geometry_jacobian(int(c), u, dz_um=dz)
            detJ = np.abs(J[:, 0, 0] * J[:, 1, 1] - J[:, 0, 1] * J[:, 1, 0])
            w = A * detJ
            if self.ri is not None:
                from lensrestore.engine.estimation.v1.ri_fit_v2 import ri_eval
                w = w * ri_eval(self.ri, int(c), G[:, 0], G[:, 1])
            sw = np.bincount(idx, weights=w, minlength=len(toks))
            mx = np.bincount(idx, weights=w * G[:, 0], minlength=len(toks)) / sw
            my = np.bincount(idx, weights=w * G[:, 1], minlength=len(toks)) / sw
            out[[pos[r] for r in rr]] = np.stack([mx, my], 1)
        return out

    def jac_point(self, th: np.ndarray, rows: np.ndarray, st: LensStateV2, g0: np.ndarray) -> np.ndarray:
        d = self.d
        R = len(rows)
        Jm = np.zeros((R, 2, self.n))
        pos = {r: i for i, r in enumerate(rows)}
        Rp = st._rpsi()
        for (s_i, p_i, c, _), rr in self._groups(rows):
            ii = [pos[r] for r in rr]
            u = self.u_of(th, int(s_i), d.ubar[rr])
            xh = st._frame(u, True) / st.geometry.u_ref
            w = np.hypot(xh[:, 0], xh[:, 1])
            uh = np.where((w > 1e-15)[:, None], xh / np.maximum(w, 1e-15)[:, None], 0.0)
            Bm = bspline_design(np.minimum(w, GEOM_KNOTS_V2[-1]), GEOM_KNOTS_V2)[:, 1:]
            beyond = w > GEOM_KNOTS_V2[-1]
            if beyond.any():
                wm = GEOM_KNOTS_V2[-1]
                B1 = bspline_design(np.array([wm]), GEOM_KNOTS_V2, deriv=1)[:, 1:]
                Bm[beyond] = bspline_design(np.array([wm]), GEOM_KNOTS_V2)[:, 1:] + (w[beyond] - wm)[:, None] * B1
            q = st._q_of_xhat(int(c), xh)
            p0 = np.array([st.geometry.cx_px, st.geometry.cy_px]) + q @ Rp.T
            Jd = st._delta_jac(int(c), p0, self.dz(th, int(p_i), d.dz_cmd[rr[0]]))
            M = np.einsum('rab,bc->rac', np.eye(2)[None] + Jd, Rp)
            v = np.einsum('rab,rb->ra', M, uh)
            blk = v[:, :, None] * Bm[:, None, :]
            Jm[ii, :, self.sl['hG']] += blk
            if int(c) != self.rc:
                Jm[ii, :, self.sl[f'd{int(c)}']] += blk
        steps = self._fd_steps()
        for name, k in self.blocks:
            if name in self.spline_blocks:
                continue
            sl = self.sl[name]
            sub = rows
            if name.startswith('pose:'):
                sub = rows[d.set_i[rows] == self.d.sets.index(name[5:])]
            elif name.startswith('dz:'):
                _, s, shot = name.split(':')
                sub = rows[d.plane_i[rows] == self.d.planes.index((s, shot))]
            if len(sub) == 0:
                continue
            si = np.array([pos[r] for r in sub])
            for j in range(k):
                h = steps[name][j] if isinstance(steps[name], (list, tuple, np.ndarray)) else steps[name]
                t2 = th.copy()
                t2[sl.start + j] += h
                st2 = st if name.startswith('pose:') or name.startswith('dz:') else self.state(t2)
                g2 = self.point(t2, sub, st2)
                Jm[si, :, sl.start + j] = (g2 - g0[si]) / h
        return Jm

    def _fd_steps(self) -> dict:
        st = {'axis': 0.01, 'psi': 0.0001, 'tilt': 0.0001, 'prof': 0.0001, 'p': 1e-07, 's': 1e-07}
        for s in self.d.sets:
            st[f'pose:{s}'] = [1e-06, 1e-06] if s == self.d.ref_set else [1e-06, 0.0001, 1e-06, 1e-06]
        for s, shot in self.d.planes:
            st[f'dz:{s}:{shot}'] = 0.001
        return st

    def prior_rows(self, th: np.ndarray, data_w: float) -> tuple[np.ndarray, np.ndarray]:
        cfg = self.cfg
        rr, JJ = ([], [])

        def add(idx, mu, sig):
            row = np.zeros(self.n)
            row[idx] = 1.0 / sig
            rr.append((th[idx] - mu) / sig)
            JJ.append(row)
        xs, ys = sensor_centre(self.sensor)
        a = self.sl['axis'].start
        add(a, xs, cfg.prior_axis_px)
        add(a + 1, ys, cfg.prior_axis_px)
        add(self.sl['psi'].start, 0.0, cfg.prior_psi_deg)
        if 'tilt' in self.sl:
            for j in range(2):
                add(self.sl['tilt'].start + j, 0.0, cfg.prior_tilt_deg)
        if 'prof' in self.sl:
            for j in range(self.sl['prof'].stop - self.sl['prof'].start):
                add(self.sl['prof'].start + j, 0.0, cfg.prior_profile)
        if 'p' in self.sl:
            for j in range(2):
                add(self.sl['p'].start + j, 0.0, cfg.prior_p)
        if 's' in self.sl:
            for j in range(4):
                add(self.sl['s'].start + j, 0.0, cfg.prior_s)
        for s in self.d.sets:
            b = self.sl[f'pose:{s}']
            if b.stop - b.start == 2:
                add(b.start, 0.0, cfg.prior_offset_tan)
                add(b.start + 1, 0.0, cfg.prior_offset_tan)
            else:
                add(b.start, 0.0, cfg.prior_scale)
                add(b.start + 1, 0.0, cfg.prior_roll_deg)
                add(b.start + 2, 0.0, cfg.prior_offset_tan)
                add(b.start + 3, 0.0, cfg.prior_offset_tan)
        for s, shot in self.d.planes:
            add(self.sl[f'dz:{s}:{shot}'].start, 0.0, cfg.prior_dz_um)
        Dp = _spline_penalty(GEOM_KNOTS_V2)[:, 1:]
        nrm = max(float((Dp * Dp).sum(1).mean()), 1e-30)
        for blk in self.spline_blocks:
            lam = (cfg.smooth_h if blk == 'hG' else cfg.smooth_d) * data_w / nrm
            sl = self.sl[blk]
            for row in Dp:
                full = np.zeros(self.n)
                full[sl] = math.sqrt(lam) * row
                rr.append(float(full[sl] @ th[sl]))
                JJ.append(full)
        return (np.asarray(rr), np.asarray(JJ))

def _make_unchecked(model: Model, th: np.ndarray, tp: dict, tx: float, ty: float, spec: dict) -> LensStateV2:
    from lensrestore.engine.core.lens_state_v2 import GeometryV2, PSFFieldV2, RIV2
    from lensrestore.engine.core.spectral import sub_wavelengths
    sens = model.sensor
    geo = GeometryV2(h_coef=model.h_coef(th), cx_px=float(th[model.sl['axis']][0]), cy_px=float(th[model.sl['axis']][1]), psi_deg=float(th[model.sl['psi']][0]), u_ref=model.u_ref, tilt_profile=tp)
    sp = _SPECTRAL.get('v') or sub_wavelengths(3)
    _SPECTRAL['v'] = sp
    C, K = np.asarray(sp['wavelengths_um']).shape
    ri = RIV2(s_coef=np.ones((C, 16)), center_px=[geo.cx_px, geo.cy_px])
    psf = PSFFieldV2(field_r=[0.0, 1.0], zernike=np.zeros((2, C, K, 37)))
    st = _Unchecked.__new__(_Unchecked)
    st.name, st.geometry, st.ri, st.psf, st.spectral = ('learn_v1_fit', geo, ri, psf, sp)
    st.misalignment = MisalignmentV2(tilt_x_deg=tx, tilt_y_deg=ty)
    st.sensor, st.channels, st.spec, st.uncertainty = (sens, ['R', 'G', 'B'][:C], spec, None)
    st.provenance, st.notes, st.contract_version = ({'producer': 'learn_v1'}, '', 2)
    st.ri.norm = np.ones(C)
    return st
_SPECTRAL: dict = {}

@dataclass
class FitResult:
    theta: np.ndarray
    model: Model
    chi2: float
    rms_px: float
    n_rows: int
    resid: np.ndarray
    delta: np.ndarray
    history: list
    cov: Optional[np.ndarray] = None
    seconds: float = 0.0

def fit(model: Model, th0: np.ndarray, *, rows: Optional[np.ndarray]=None, log: Callable=lambda m: None, max_outer: Optional[int]=None, max_inner: Optional[int]=None) -> FitResult:
    t0 = time.time()
    d = model.d
    cfg = model.cfg
    rows = np.arange(len(d.tok)) if rows is None else np.asarray(rows)
    th = th0.copy()
    W = 1.0 / np.maximum(d.sig[rows], 1e-09)
    data_w = None
    hist = []
    mu = 0.001
    delta = np.zeros((len(rows), 2))
    best_chi, best_th = (float('inf'), th.copy())
    for outer in range(int(max_outer or cfg.max_outer)):
        st = model.state(th)
        ex = model.exact(th, rows, st)
        g0 = model.point(th, rows, st)
        delta = ex - g0
        res_ex = (d.obs[rows] - ex) * W
        chi_ex = float((res_ex ** 2).sum())
        hist.append({'outer': outer, 'chi2_exact': chi_ex, 'rms_px': float(np.sqrt(np.mean((d.obs[rows] - ex) ** 2))), 't': round(time.time() - t0, 2)})
        log(f'[geometry fit] outer {outer}: chi2 {chi_ex:.4g}, rms {hist[-1]['rms_px']:.4f} px')
        if chi_ex < best_chi:
            best_chi, best_th = (chi_ex, th.copy())
        elif outer > 0 and chi_ex > 1.02 * best_chi:
            th = best_th.copy()
            break
        moved = 0.0
        for inner in range(int(max_inner or cfg.max_inner)):
            st = model.state(th)
            g0 = model.point(th, rows, st)
            r = ((d.obs[rows] - g0 - delta) * W).ravel()
            J = (model.jac_point(th, rows, st, g0) * W[:, :, None]).reshape(-1, model.n)
            if data_w is None:
                data_w = max(float(np.mean((J[:, model.sl['hG']] ** 2).sum(0))), 1e-30)
            pr, pJ = model.prior_rows(th, data_w)
            rr = np.concatenate([r, -pr])
            JJ = np.vstack([J, pJ])
            cost0 = float(rr @ rr)
            A = JJ.T @ JJ
            gvec = JJ.T @ rr
            accepted = False
            for _ in range(8):
                Ad = A + mu * np.diag(np.maximum(np.diag(A), 1e-12))
                try:
                    step = np.linalg.solve(Ad, gvec)
                except np.linalg.LinAlgError:
                    step = np.linalg.lstsq(Ad, gvec, rcond=None)[0]
                t2 = th + step
                g2 = model.point(t2, rows)
                r2 = ((d.obs[rows] - g2 - delta) * W).ravel()
                pr2, _ = model.prior_rows(t2, data_w)
                cost = float(r2 @ r2 + pr2 @ pr2)
                if cost <= cost0:
                    moved = max(moved, float(np.max(np.abs(g2 - g0))))
                    th = t2
                    mu = max(mu / 3.0, 1e-09)
                    accepted = True
                    break
                mu *= 4.0
            if not accepted or cost0 - cost <= 1e-10 * max(cost0, 1e-30):
                break
            if float(np.max(np.abs(g2 - g0))) < cfg.tol_px:
                break
        if outer > 0 and moved < cfg.tol_px:
            break
    st = model.state(th)
    ex = model.exact(th, rows, st)
    resid = d.obs[rows] - ex
    chi2 = float(((resid * W) ** 2).sum())
    if best_chi < chi2:
        th = best_th.copy()
        st = model.state(th)
        ex = model.exact(th, rows, st)
        resid = d.obs[rows] - ex
        chi2 = float(((resid * W) ** 2).sum())
    g0 = model.point(th, rows, st)
    J = (model.jac_point(th, rows, st, g0) * W[:, :, None]).reshape(-1, model.n)
    if data_w is None:
        data_w = max(float(np.mean((J[:, model.sl['hG']] ** 2).sum(0))), 1e-30)
    pr, pJ = model.prior_rows(th, data_w)
    JJ = np.vstack([J, pJ])
    dof = max(J.shape[0] - model.n, 1)
    s2 = max(chi2 / dof, 1e-12)
    try:
        cov = np.linalg.inv(JJ.T @ JJ) * s2
    except np.linalg.LinAlgError:
        cov = None
    hist.append({'final': True, 'chi2_exact': chi2, 'rms_px': float(np.sqrt(np.mean(resid ** 2))), 't': round(time.time() - t0, 2)})
    return FitResult(theta=th, model=model, chi2=chi2, rms_px=float(np.sqrt(np.mean(resid ** 2))), n_rows=len(rows), resid=resid, delta=ex - g0, history=hist, cov=cov, seconds=time.time() - t0)

def initial_theta(model: Model, guess: RadialGuess) -> np.ndarray:
    th = np.zeros(model.n)
    w = np.linspace(0.0, GEOM_W_MAX, 300)
    T = guess.T
    hw = guess.h(w * model.u_ref / T)
    hc = radial_h_coef_from_samples(w, hw, monotone=False)
    th[model.sl['hG']] = hc[1:]
    th[model.sl['axis']] = guess.c
    th[model.sl['psi']] = math.degrees(guess.psi)
    return th
