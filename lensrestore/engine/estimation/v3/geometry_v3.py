from __future__ import annotations
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence
import numpy as np
from scipy.interpolate import BSpline
from scipy.sparse import csr_matrix
from lensrestore.engine.core.lens_state_v2 import GEOM_KNOTS_V2, GEOM_W_MAX, _spline_penalty, bspline_eval, greville, pchip_eval, radial_h_coef_from_samples, sensor_centre
from lensrestore.engine.estimation.v1 import geometry_fit as GF
NB = GF.NB
_BS = BSpline(GEOM_KNOTS_V2, np.eye(NB), 3, extrapolate=True)
_BS1 = _BS.derivative(1)
DEG = math.pi / 180.0
FREE_E1_DEFAULT = 0.6

def spline_basis(w: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    w = np.asarray(w, dtype=np.float64)
    wm = float(GEOM_KNOTS_V2[-1])
    wc = np.clip(w, 0.0, wm)
    B = np.array(_BS(wc), dtype=np.float64)
    B1 = np.array(_BS1(wc), dtype=np.float64)
    bey = w > wm
    if bey.any():
        B[bey] = B[bey] + (w[bey] - wm)[:, None] * B1[bey]
    return (B, B1)

def _ri_val_grad(ri: Any, c: int, G: np.ndarray, L: float=2500.0) -> tuple[np.ndarray, np.ndarray]:
    dx = (G[:, 0] - ri.center_px[0]) / L
    dy = (G[:, 1] - ri.center_px[1]) / L
    rr = np.hypot(dx, dy)
    top = float(ri.knots_rho[-1])
    rho = np.minimum(rr, top)
    a, b = ri.lin_ab[c]
    s = bspline_eval(rho, ri.knots_rho, ri.s_coef[c])
    s1 = np.where(rr < top, bspline_eval(rho, ri.knots_rho, ri.s_coef[c], deriv=1), 0.0)
    lin = 1.0 + a * dx + b * dy
    ok = rr > 1e-12
    rs = np.where(ok, rr, 1.0)
    rh = np.stack([np.where(ok, dx / rs, 0.0), np.where(ok, dy / rs, 0.0)], -1)
    grad = (s1 * lin)[:, None] * rh / L + s[:, None] * np.array([a, b])[None, :] / L
    return (s * lin, grad)

class ModelV3(GF.Model):

    def __init__(self, data: GF.FitData, gcfg: GF.GeoConfig, *, u_ref: float, spec: Mapping, ri: Any=None, sensor: Any=None, prof_mu: Optional[np.ndarray]=None, prof_sigma: Optional[np.ndarray]=None):
        super().__init__(data, gcfg, u_ref=u_ref, spec=spec, ri=ri, sensor=sensor)
        npf = self.C * self.kp
        mu0, sg0, _ = profile_start(self.kind, spec, self.C)
        self.prof_mu = mu0 if prof_mu is None else np.asarray(prof_mu, dtype=np.float64).reshape(npf)
        self.prof_sigma = sg0 if prof_sigma is None else np.asarray(prof_sigma, dtype=np.float64).reshape(npf)
        self._cra = None
        if self.kind == 'cra_spec' and self.cra is not None:
            self._cra = (np.asarray(self.cra['r'], dtype=np.float64), np.tan(np.radians(np.asarray(self.cra['deg'], dtype=np.float64))))

    def exact_jac(self, th: np.ndarray, rows: Optional[np.ndarray]=None, jac: bool=True) -> tuple[np.ndarray, Optional[np.ndarray]]:
        d = self.d
        rows = np.arange(len(d.tok)) if rows is None else np.asarray(rows)
        st = self.state(th)
        geo = st.geometry
        u_ref = float(geo.u_ref)
        Lr = float(st.rho_max_px)
        pitch = float(st.pitch_um)
        Rp = st._rpsi()
        cxy = np.array([geo.cx_px, geo.cy_px])
        xs, ys = st.sensor_centre_px
        ta, tb = st._tilt_row()
        tx = math.radians(st.misalignment.tilt_x_deg)
        ty = math.radians(st.misalignment.tilt_y_deg)
        out = np.zeros((len(rows), 2))
        Jm = np.zeros((len(rows), 2, self.n)) if jac else None
        where = np.full(len(d.tok), -1, dtype=np.int64)
        where[rows] = np.arange(len(rows))
        I2 = np.eye(2)
        for (s_i, p_i, c, _), rr in self._groups(rows):
            s_i, p_i, c = (int(s_i), int(p_i), int(c))
            ii = where[rr]
            toks = d.tok[rr]
            cnt = np.array([len(d.tq_a[t]) for t in toks])
            U = np.concatenate([d.tq_u[t] for t in toks], 0)
            A = np.concatenate([d.tq_a[t] for t in toks])
            N, T = (len(A), len(toks))
            idx = np.repeat(np.arange(T), cnt)
            sc, a_deg, off = self.pose(th, s_i)
            ca, sa = (math.cos(a_deg * DEG), math.sin(a_deg * DEG))
            v0 = sc * (U @ np.array([[ca, -sa], [sa, ca]]).T)
            u = v0 + off
            dz = self.dz(th, p_i, d.dz_cmd[rr[0]])
            xh = u / u_ref
            w = np.hypot(xh[:, 0], xh[:, 1])
            ok = w > 1e-12
            ws = np.where(ok, w, 1.0)
            uh = np.where(ok[:, None], xh / ws[:, None], 0.0)
            q = st._q_of_xhat(c, xh)
            Jq = st._dq_dxhat(c, xh)
            dv = q @ Rp.T
            p0 = cxy + dv
            G = p0 + st._delta(c, p0, dz)
            JD = st._delta_jac(c, p0, dz)
            Mm = (I2[None] + JD) @ Rp
            JG = Mm @ Jq / u_ref
            detJ = np.abs(JG[:, 0, 0] * JG[:, 1, 1] - JG[:, 0, 1] * JG[:, 1, 0])
            if self.ri is not None:
                rv, rg = _ri_val_grad(self.ri, c, G, Lr)
            else:
                rv, rg = (np.ones(N), np.zeros((N, 2)))
            wq = A * detJ * rv
            sw = np.bincount(idx, weights=wq, minlength=T)
            m = np.stack([np.bincount(idx, weights=wq * G[:, 0], minlength=T), np.bincount(idx, weights=wq * G[:, 1], minlength=T)], 1) / sw[:, None]
            out[ii] = m
            if not jac:
                continue
            gri = rg / np.maximum(rv, 1e-300)[:, None]
            P = csr_matrix((wq / sw[idx], (idx, np.arange(N))), shape=(T, N))
            dGm = G - m[idx]

            def agg(E: np.ndarray, Lw: Optional[np.ndarray]) -> np.ndarray:
                Lt = np.einsum('na,nak->nk', gri, E)
                if Lw is not None:
                    Lt = Lt + Lw
                X = E + dGm[:, :, None] * Lt[:, None, :]
                K = E.shape[2]
                return np.asarray(P @ X.reshape(N, 2 * K)).reshape(T, 2, K)
            B, B1 = spline_basis(w)
            h = st.radial_h(c, w)
            h1 = st.radial_h(c, w, deriv=1)
            h2 = st.radial_h(c, w, deriv=2)
            h1s = np.where(np.abs(h1) > 1e-09, h1, 1e-09)
            small = w < 1e-09
            hs = np.where(small, 1.0, np.where(np.abs(h) > 1e-12, h, 1e-12))
            vv = np.einsum('nab,nb->na', Mm, uh)
            Es = vv[:, :, None] * B[:, None, 1:]
            Ls = B1[:, 1:] / h1s[:, None] + np.where(small[:, None], B1[:, 1:] / h1s[:, None], B[:, 1:] / hs[:, None])
            js = agg(Es, Ls)
            Jm[ii, :, self.sl['hG']] += js
            if c != self.rc:
                Jm[ii, :, self.sl[f'd{c}']] += js
            rho_px = np.hypot(dv[:, 0], dv[:, 1])
            r0 = rho_px / Lr
            okd = rho_px > 1e-09
            dh = np.where(okd[:, None], dv / np.where(okd, rho_px, 1.0)[:, None], 0.0)
            t = st.tilt_t(c, r0)
            t1 = st.tilt_t(c, r0, deriv=1)
            kk = dh * t[:, None]
            zpx = st.z_um(p0, dz) / pitch
            gt = t1 / Lr + np.where(okd, t / np.where(okd, rho_px, 1.0), t1 / Lr)
            dab = dh[:, 0] * ta + dh[:, 1] * tb
            Ea = np.zeros((N, 2, 2))
            Ea[:, 0, 0] = 1.0 + kk[:, 0] * ta
            Ea[:, 1, 0] = kk[:, 1] * ta
            Ea[:, 0, 1] = kk[:, 0] * tb
            Ea[:, 1, 1] = 1.0 + kk[:, 1] * tb
            Jm[ii, :, self.sl['axis']] += agg(Ea, np.stack([ta * gt, tb * gt], -1))
            dp = np.stack([dv[:, 1], -dv[:, 0]], -1)
            Ep = (np.einsum('nab,nb->na', I2[None] + JD, dp) * DEG)[:, :, None]
            Lpsi = (t * (dh[:, 1] * ta - dh[:, 0] * tb) + (ta * dv[:, 1] - tb * dv[:, 0]) * gt) * DEG
            Jm[ii, :, self.sl['psi']] += agg(Ep, Lpsi[:, None])
            if 'tilt' in self.sl:
                X_, Y_ = (p0[:, 0] - xs, p0[:, 1] - ys)
                dz_tx = math.cos(ty) * math.cos(tx) * Y_
                dz_ty = -math.cos(ty) * X_ - math.sin(ty) * math.sin(tx) * Y_
                Et = np.stack([kk * dz_tx[:, None], kk * dz_ty[:, None]], -1) * DEG
                Lt_ = np.stack([t * dh[:, 1] * math.cos(ty) * math.cos(tx) + dz_tx * gt, t * (-dh[:, 0] * math.cos(ty) - dh[:, 1] * math.sin(ty) * math.sin(tx)) + dz_ty * gt], -1) * DEG
                Jm[ii, :, self.sl['tilt']] += agg(Et, Lt_)
                if 'prof' in self.sl:
                    if self.kind == 'free':
                        fj = np.stack([r0, r0 ** 3, r0 ** 5], -1)
                        gj = np.stack([2.0 * np.ones(N), 4.0 * r0 ** 2, 6.0 * r0 ** 4], -1) / Lr
                    else:
                        base = pchip_eval(r0, self._cra[0], self._cra[1])
                        bas1 = pchip_eval(r0, self._cra[0], self._cra[1], deriv=1)
                        fj = np.stack([base * r0 ** 2, base * r0 ** 4], -1)
                        gj = np.stack([bas1 * r0 ** 2 + 3.0 * base * r0, bas1 * r0 ** 4 + 5.0 * base * r0 ** 3], -1) / Lr
                    Epf = zpx[:, None, None] * dh[:, :, None] * fj[:, None, :]
                    a0 = self.sl['prof'].start + c * self.kp
                    Jm[ii, :, a0:a0 + self.kp] += agg(Epf, fj * dab[:, None] + zpx[:, None] * gj)
            if 'p' in self.sl or 's' in self.sl:
                x_, y_ = (xh[:, 0], xh[:, 1])
                w2 = x_ * x_ + y_ * y_
                if 'p' in self.sl:
                    dq = np.stack([np.stack([2 * x_ * y_, w2 + 2 * y_ * y_], -1), np.stack([w2 + 2 * x_ * x_, 2 * x_ * y_], -1)], -1) * Lr
                    dq_det = Jq[:, 0, 0] * Jq[:, 1, 1] - Jq[:, 0, 1] * Jq[:, 1, 0]
                    dq_det = np.where(np.abs(dq_det) > 1e-12, dq_det, 1e-12)
                    inv = np.stack([np.stack([Jq[:, 1, 1], -Jq[:, 0, 1]], -1), np.stack([-Jq[:, 1, 0], Jq[:, 0, 0]], -1)], -2) / dq_det[:, None, None]
                    d1 = np.stack([np.stack([2 * y_, 2 * x_], -1), np.stack([2 * x_, 6 * y_], -1)], -2) * Lr
                    d2 = np.stack([np.stack([6 * x_, 2 * y_], -1), np.stack([2 * y_, 2 * x_], -1)], -2) * Lr
                    Lpp = np.stack([np.einsum('nab,nba->n', inv, d1), np.einsum('nab,nba->n', inv, d2)], -1)
                    Jm[ii, :, self.sl['p']] += agg(np.einsum('nab,nbk->nak', Mm, dq), Lpp)
                if 's' in self.sl:
                    z0 = np.zeros(N)
                    dq = np.stack([np.stack([w2, z0], -1), np.stack([w2 * w2, z0], -1), np.stack([z0, w2], -1), np.stack([z0, w2 * w2], -1)], -1) * Lr
                    Jm[ii, :, self.sl['s']] += agg(np.einsum('nab,nbk->nak', Mm, dq), None)
            psl = self.sl[f'pose:{d.sets[s_i]}']
            if psl.stop - psl.start == 2:
                du = np.zeros((N, 2, 2))
                du[:, 0, 0] = 1.0
                du[:, 1, 1] = 1.0
                lead = np.zeros(2)
            else:
                du = np.zeros((N, 2, 4))
                du[:, :, 0] = v0
                du[:, 0, 1] = -v0[:, 1] * DEG
                du[:, 1, 1] = v0[:, 0] * DEG
                du[:, 0, 2] = 1.0
                du[:, 1, 3] = 1.0
                lead = np.array([2.0, 0.0, 0.0, 0.0])
            kap = np.where(small, 0.0, h2 / h1s + h1s / hs - 1.0 / np.where(small, 1.0, w))
            Lp = (kap / u_ref)[:, None] * np.einsum('na,nak->nk', uh, du) + lead[None, :]
            Jm[ii, :, psl] += agg(np.einsum('nab,nbk->nak', JG, du), Lp)
            if p_i >= 0:
                s_, shot = d.planes[p_i]
                Jm[ii, :, self.sl[f'dz:{s_}:{shot}']] += agg((kk / pitch)[:, :, None], (gt / pitch)[:, None])
        return (out, Jm)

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
                add(self.sl['prof'].start + j, float(self.prof_mu[j]), float(self.prof_sigma[j]))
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

@dataclass
class SolveConfig:
    max_iter: int = 60
    tol_px: float = 2e-05
    ftol: float = 1e-10
    loss: str = 'cauchy'
    loss_c: float = 2.385
    scale_floor: float = 1.0
    reject_k: float = 8.0
    reject_floor_px: float = 0.15
    max_reject_rounds: int = 3
    accept_rms_px: float = 0.05
    max_reject_frac: float = 0.2
    agree_px: float = 0.01
    min_agree: int = 2

@dataclass
class SolveResult:
    theta: np.ndarray
    converged: bool
    reason: str
    n_iter: int
    cost: float
    chi2: float
    rms_px: float
    rms_all_px: float
    scale: float
    active: np.ndarray
    rejected_tokens: list
    resid: np.ndarray
    pred: np.ndarray
    history: list = field(default_factory=list)
    cov: Optional[np.ndarray] = None
    seconds: float = 0.0
    name: str = ''

def _rho_w(z: np.ndarray, c: float, loss: str) -> tuple[np.ndarray, np.ndarray]:
    if loss == 'l2':
        return (z * z, np.ones_like(z))
    if loss == 'huber':
        q = z <= c
        return (np.where(q, z * z, 2.0 * c * z - c * c), np.where(q, 1.0, c / np.maximum(z, 1e-300)))
    if loss == 'cauchy':
        return (c * c * np.log1p((z / c) ** 2), 1.0 / (1.0 + (z / c) ** 2))
    raise ValueError(f'unknown loss {loss!r}')

def robust_scale(z: np.ndarray, floor: float) -> float:
    if not len(z):
        return float(floor)
    return float(max(np.median(z) / 1.1774, floor))

def solve(model: ModelV3, th0: np.ndarray, *, rows: Optional[np.ndarray]=None, cfg: Optional[SolveConfig]=None, log: Callable=lambda m: None, name: str='', active0: Optional[np.ndarray]=None, reject: bool=True) -> SolveResult:
    cfg = cfg or SolveConfig()
    t0 = time.time()
    d = model.d
    rows = np.arange(len(d.tok)) if rows is None else np.asarray(rows)
    obs = d.obs[rows]
    W = 1.0 / np.maximum(d.sig[rows], 1e-09)
    tok = d.tok[rows]
    active = np.ones(len(rows), dtype=bool) if active0 is None else np.asarray(active0, dtype=bool).copy()
    th = np.asarray(th0, dtype=np.float64).copy()
    hist: list = []
    mu = 0.001
    data_w = None
    conv, reason, n_it = (False, 'max_iter', 0)
    for rnd in range(int(cfg.max_reject_rounds) + 1):
        conv, reason = (False, 'max_iter')
        it = -1
        for it in range(int(cfg.max_iter)):
            n_it += 1
            ex, J = model.exact_jac(th, rows)
            res = (obs - ex) * W
            z = np.hypot(res[:, 0], res[:, 1])
            s = robust_scale(z[active], cfg.scale_floor)
            rho, wgt = _rho_w(z / s, cfg.loss_c, cfg.loss)
            wgt = wgt * active
            Jw = (J * W[:, :, None]).reshape(-1, model.n)
            if data_w is None:
                data_w = max(float(np.mean((Jw[:, model.sl['hG']] ** 2).sum(0))), 1e-30)
            pr, pJ = model.prior_rows(th, data_w)
            cost0 = float(s * s * (rho * active).sum() + pr @ pr)
            sq = np.repeat(np.sqrt(wgt), 2)
            Js = Jw * sq[:, None]
            A = Js.T @ Js + pJ.T @ pJ
            g = Js.T @ (res.ravel() * sq) - pJ.T @ pr
            hist.append({'round': rnd, 'iter': it, 'chi2': float(((res ** 2).sum(1) * active).sum()), 'cost': cost0, 'rms_px': float(np.sqrt(np.mean((obs - ex)[active] ** 2))) if active.any() else float('nan'), 'scale': s, 'mu': mu, 'n_active': int(active.sum()), 't': round(time.time() - t0, 2)})
            dA = np.maximum(np.diag(A), 1e-12)
            accepted, moved, cost = (False, 0.0, cost0)
            for _ in range(12):
                try:
                    step = np.linalg.solve(A + mu * np.diag(dA), g)
                except np.linalg.LinAlgError:
                    step = np.linalg.lstsq(A + mu * np.diag(dA), g, rcond=None)[0]
                t2 = th + step
                ex2, _ = model.exact_jac(t2, rows, jac=False)
                if not np.all(np.isfinite(ex2)):
                    mu *= 4.0
                    continue
                r2 = (obs - ex2) * W
                rho2, _ = _rho_w(np.hypot(r2[:, 0], r2[:, 1]) / s, cfg.loss_c, cfg.loss)
                pr2, _ = model.prior_rows(t2, data_w)
                cost = float(s * s * (rho2 * active).sum() + pr2 @ pr2)
                if cost <= cost0:
                    moved = float(np.max(np.abs(ex2 - ex)[active])) if active.any() else 0.0
                    th = t2
                    mu = max(mu / 3.0, 1e-09)
                    accepted = True
                    break
                mu *= 4.0
            if not accepted:
                gs = float(np.max(np.abs(g) / np.sqrt(dA)))
                conv = gs <= 1e-06 * math.sqrt(max(cost0, 1e-30)) + 1e-09
                reason = 'stationary' if conv else 'stalled'
                break
            if moved < cfg.tol_px or cost0 - cost <= cfg.ftol * max(cost0, 1e-30):
                conv, reason = (True, 'tol_px' if moved < cfg.tol_px else 'ftol')
                break
        log(f'[geometry v3{(' ' + name if name else '')}] round {rnd}: {reason} after {it + 1} it, rms {hist[-1]['rms_px']:.4f} px, active {int(active.sum())}/{len(active)}')
        if not reject or rnd >= int(cfg.max_reject_rounds):
            break
        ex, _ = model.exact_jac(th, rows, jac=False)
        rpx = obs - ex
        res = rpx * W
        z = np.hypot(res[:, 0], res[:, 1])
        s = robust_scale(z[active], cfg.scale_floor)
        bad = active & (z > cfg.reject_k * s) & (np.hypot(rpx[:, 0], rpx[:, 1]) > cfg.reject_floor_px)
        if not bad.any():
            break
        new = active & ~np.isin(tok, np.unique(tok[bad]))
        n_tok = len(np.unique(tok))
        n_rej = n_tok - len(np.unique(tok[new]))
        if new.sum() < max(model.n // 2, 8):
            reason = 'too_many_outliers'
            conv = False
            break
        active = new
        if n_rej > cfg.max_reject_frac * n_tok:
            reason = 'too_many_outliers'
            conv = False
            break
    ex, J = model.exact_jac(th, rows)
    rpx = obs - ex
    res = rpx * W
    z = np.hypot(res[:, 0], res[:, 1])
    s = robust_scale(z[active], cfg.scale_floor)
    rho, wgt = _rho_w(z / s, cfg.loss_c, cfg.loss)
    Jw = (J * W[:, :, None]).reshape(-1, model.n)
    if data_w is None:
        data_w = max(float(np.mean((Jw[:, model.sl['hG']] ** 2).sum(0))), 1e-30)
    pr, pJ = model.prior_rows(th, data_w)
    cost = float(s * s * (rho * active).sum() + pr @ pr)
    chi2 = float(((res ** 2).sum(1) * active).sum())
    sq = np.repeat(np.sqrt(wgt * active), 2)
    JJ = np.vstack([Jw * sq[:, None], pJ])
    dof = max(2 * int(active.sum()) - model.n, 1)
    try:
        cov = np.linalg.inv(JJ.T @ JJ) * max(float((wgt * active * (res ** 2).sum(1)).sum()) / dof, 1e-12)
    except np.linalg.LinAlgError:
        cov = None
    rms = float(np.sqrt(np.mean(rpx[active] ** 2))) if active.any() else float('nan')
    hist.append({'final': True, 'chi2': chi2, 'cost': cost, 'rms_px': rms, 'scale': s, 'n_active': int(active.sum()), 't': round(time.time() - t0, 2)})
    rej = sorted((int(v) for v in np.unique(tok[~active])))
    return SolveResult(theta=th, converged=bool(conv), reason=reason, n_iter=n_it, cost=cost, chi2=chi2, rms_px=rms, rms_all_px=float(np.sqrt(np.mean(rpx ** 2))), scale=s, active=active, rejected_tokens=rej, resid=rpx, pred=ex, history=hist, cov=cov, seconds=time.time() - t0, name=name)

def solve_multistart(model: ModelV3, starts: Sequence[tuple[str, np.ndarray]], *, rows: Optional[np.ndarray]=None, cfg: Optional[SolveConfig]=None, log: Callable=lambda m: None) -> tuple[SolveResult, dict]:
    cfg = cfg or SolveConfig()
    runs = [solve(model, th0, rows=rows, cfg=cfg, log=log, name=nm) for nm, th0 in starts]
    best = min(runs, key=lambda r: (not np.isfinite(r.cost), r.cost))
    n_tok = len(np.unique(model.d.tok if rows is None else model.d.tok[np.asarray(rows)]))
    per = []
    n_agree = 0
    for r in runs:
        both = best.active & r.active
        dd = float(np.sqrt(np.mean((r.pred[both] - best.pred[both]) ** 2))) if both.any() else float('inf')
        same = bool(dd <= cfg.agree_px)
        n_agree += int(same)
        per.append({'start': r.name, 'converged': r.converged, 'reason': r.reason, 'n_iter': r.n_iter, 'cost': r.cost, 'rms_px': r.rms_px, 'n_rejected_tokens': len(r.rejected_tokens), 'diff_to_best_px': dd, 'agrees': same, 'seconds': round(r.seconds, 2)})
    need = min(int(cfg.min_agree), len(runs))
    rej_frac = len(best.rejected_tokens) / max(n_tok, 1)
    why = []
    if not best.converged:
        why.append(f'solver_{best.reason}')
    if not (np.isfinite(best.rms_px) and best.rms_px <= cfg.accept_rms_px):
        why.append(f'rms_{best.rms_px:.4f}_px_above_{cfg.accept_rms_px}')
    if rej_frac > cfg.max_reject_frac:
        why.append(f'rejected_{rej_frac:.3f}_above_{cfg.max_reject_frac}')
    if n_agree < need:
        why.append(f'starts_agree_{n_agree}_of_{len(runs)}_need_{need}')
    rep = {'converged': not why, 'why_not': why, 'best': best.name, 'rms_px': best.rms_px, 'rms_all_px': best.rms_all_px, 'chi2': best.chi2, 'cost': best.cost, 'n_tokens': n_tok, 'n_rows': int(len(best.active)), 'n_rejected_tokens': len(best.rejected_tokens), 'rejected_tokens': best.rejected_tokens[:200], 'rejected_frac': rej_frac, 'robust_scale': best.scale, 'n_starts': len(runs), 'n_starts_agree': n_agree, 'starts': per, 'chi2_history': [{k: round(v, 6) if isinstance(v, float) else v for k, v in h.items()} for h in best.history[-40:]], 'accept': {'rms_px': cfg.accept_rms_px, 'max_reject_frac': cfg.max_reject_frac, 'agree_px': cfg.agree_px, 'min_agree': need}}
    return (best, rep)

def profile_start(kind: str, spec: Mapping, channels: int=3) -> tuple[np.ndarray, np.ndarray, dict]:
    if kind == 'cra_spec':
        return (np.zeros(channels * 2), np.ones(channels * 2), {'kind': kind, 'source': 'spec CRA table'})
    cm = spec.get('cra_max_deg')
    if cm is not None and 5.0 < float(cm) < 60.0:
        e1, src = (math.tan(math.radians(float(cm))), 'hint cra_max_deg')
    else:
        e1, src = (FREE_E1_DEFAULT, 'default (no chief-ray angle in the hint)')
    mu = np.tile([e1, 0.0, 0.0], channels)
    sg = np.tile([0.3 * e1, 0.3, 0.3], channels)
    return (mu, sg, {'kind': kind, 'source': src, 'e1': e1})

def theta_from_radial(model: ModelV3, hfun: Callable[[np.ndarray], np.ndarray], *, T: float, w_fit_max: float, c: Optional[np.ndarray]=None, psi_deg: float=0.0) -> np.ndarray:
    th = np.zeros(model.n)
    w = np.linspace(0.0, GEOM_W_MAX, 400)
    wg = w * model.u_ref / float(T)
    lim = float(max(w_fit_max, 0.001))
    e = 0.0001 * lim
    h_end = float(hfun(np.array([lim]))[0])
    s_end = float((h_end - hfun(np.array([lim - e]))[0]) / e)
    s_0 = float(hfun(np.array([e]))[0] / e)
    s_end = max(s_end, 0.2 * max(s_0, 1e-09))
    hw = np.where(wg <= lim, hfun(np.minimum(wg, lim)), h_end + s_end * (wg - lim))
    hc = radial_h_coef_from_samples(w, hw, monotone=True)
    th[model.sl['hG']] = hc[1:]
    th[model.sl['axis']] = sensor_centre(model.sensor) if c is None else np.asarray(c, dtype=np.float64)
    th[model.sl['psi']] = float(psi_deg)
    if 'prof' in model.sl:
        th[model.sl['prof']] = model.prof_mu
    return th

def theta_from_guess(model: ModelV3, guess: GF.RadialGuess, w_fit_max: float) -> np.ndarray:
    return theta_from_radial(model, guess.h, T=guess.T, w_fit_max=w_fit_max, c=guess.c, psi_deg=math.degrees(guess.psi))

def framing_starts(model: ModelV3, T: float, rho_max_px: float=2500.0, distortions: Sequence[float]=(0.0, 0.2)) -> list[tuple[str, np.ndarray]]:
    out = []
    for D in distortions:
        out.append((f'framing_D{D:+.2f}', theta_from_radial(model, lambda x, D=D: rho_max_px * x * (1.0 + D * x * x) / (1.0 + D), T=T, w_fit_max=1.0)))
    return out

def transfer_theta(src: ModelV3, th_src: np.ndarray, dst: ModelV3, th_default: Optional[np.ndarray]=None) -> np.ndarray:
    th = np.zeros(dst.n) if th_default is None else np.asarray(th_default, dtype=np.float64).copy()
    if th_default is None and 'prof' in dst.sl:
        th[dst.sl['prof']] = dst.prof_mu
    for name, k in dst.blocks:
        if name in src.sl and src.sl[name].stop - src.sl[name].start == k:
            if name == 'prof' and src.kind != dst.kind:
                continue
            th[dst.sl[name]] = th_src[src.sl[name]]
    return th

def _dmin(h: np.ndarray, knots: np.ndarray) -> tuple[float, float, float]:
    wg = np.unique(np.concatenate([np.linspace(0.0, knots[-1], 4001), knots]))
    dh = bspline_eval(wg, knots, h, deriv=1)
    i = int(np.argmin(dh))
    return (float(dh[i]), float(wg[i]), float(np.median(dh)))

def monotone_tail(h: np.ndarray, w_obs: float, knots: np.ndarray=GEOM_KNOTS_V2) -> tuple[np.ndarray, dict]:
    d0 = _dmin(h, knots)
    info = {'before': d0, 'w_obs': float(w_obs), 'stage': 'none'}
    floor_rel = 0.01
    if d0[0] > floor_rel * max(d0[2], 1e-09):
        return (h, info)
    g = greville(knots)
    j0 = int(np.searchsorted(knots[:len(h) + 1], w_obs, side='left'))
    j0 = max(2, min(j0, len(h) - 1))
    slope = max((h[j0] - h[j0 - 2]) / (g[j0] - g[j0 - 2]), 1e-06)
    out = h.copy()
    out[j0:] = h[j0] + slope * (g[j0:] - g[j0])
    info['stage'] = 'tail_linear'
    d1 = _dmin(out, knots)
    if d1[0] <= floor_rel * max(d1[2], 1e-09):
        sl_floor = 0.2 * slope
        out = h.copy()
        for j in range(len(h) - 1):
            inc = sl_floor * (knots[j + 4] - knots[j + 1]) / 3.0
            if out[j + 1] < out[j] + inc:
                out[j + 1] = out[j] + inc
        info['stage'] = 'coef_floor'
    ws = np.linspace(0.05, max(w_obs, 0.06), 60)
    info['after'] = _dmin(out, knots)
    info['max_change_obs_px'] = float(np.max(np.abs(bspline_eval(ws, knots, out) - bspline_eval(ws, knots, h))))
    return (out, info)

def row_w(model: ModelV3, th: np.ndarray) -> np.ndarray:
    d = model.d
    w = np.zeros(len(d.tok))
    for i_s in range(len(d.sets)):
        sel = d.set_i == i_s
        if sel.any():
            w[sel] = np.hypot(*model.u_of(th, i_s, d.ubar[sel]).T) / model.u_ref
    return w
