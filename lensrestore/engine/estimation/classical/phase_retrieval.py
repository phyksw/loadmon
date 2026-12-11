from __future__ import annotations
import math
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional
import numpy as np
import torch
import torch.nn.functional as F
from torch import Tensor
from lensrestore.engine.core.lens_state import LensState
from lensrestore.engine.estimation.common import COVERAGE_MIN_WEIGHT, ChartScene, SymmetryPrior, ZernikeField, chart_to_sensor_points, default_curriculum, ideal_radius_azimuth, median3, node_coverage, noise_variance, sensor_to_scene_points
from lensrestore.engine.physics import conv2d_fft, psf_from_zernike, rotate_fringe_coef, sensor_defocus_um, to_params
from lensrestore.engine.physics.psf import interp_field
from lensrestore.engine.physics.shading import ri_from_lens_coords
try:
    from lensrestore.engine.physics.psf import node_psfs as _node_psfs
except ImportError:
    _node_psfs = None
__all__ = ['PRConfig', 'LocalChartModel', 'PRResult', 'phase_retrieval']
PATCH_TYPES = ('disc', 'ring', 'slanted_square', 'dot')

@dataclass
class PRConfig:
    stages: tuple[tuple[int, ...], ...] = default_curriculum(16)
    iters: tuple[int, ...] = (40, 30)
    lr: float = 0.02
    shift_lr: float = 0.03
    shift_iters: int = 12
    scan_values: tuple[float, ...] = (0.03, 0.08, 0.14, 0.2, 0.28, 0.38, 0.5, 0.65)
    psf_size: int = 15
    n_pupil: int = 48
    types: tuple[str, ...] = ('disc', 'slanted_square', 'dot')
    margin_px: float = 5.0
    per_channel_shift: bool = True
    chromatic: bool = True
    prior_weight: float = 1.0
    seed_even: float = 0.01
    irls: bool = True
    extrapolate: bool = True
    coverage_min_weight: float = COVERAGE_MIN_WEIGHT
    max_targets: Optional[int] = None
    symmetry: SymmetryPrior = field(default_factory=SymmetryPrior)
    verbose: bool = False

@dataclass
class _Group:
    ttype: str
    tids: list[int]
    ideal_xy: np.ndarray
    P: int
    S: int
    obs: Tensor
    w: Tensor
    scene: Tensor
    uv: Tensor
    ri: Tensor
    r: Tensor
    cos_a: Tensor
    sin_a: Tensor
    c4: Tensor
    vig: Optional[Tensor]
    origin_sensor: np.ndarray
    dz: Optional[Tensor] = None

class LocalChartModel:

    def __init__(self, obs: Tensor, scene: ChartScene, chart_meta: Mapping, state: LensState, template_K: np.ndarray, cfg: Optional[PRConfig]=None, *, dtype: torch.dtype=torch.float32) -> None:
        self.cfg = cfg or PRConfig()
        self.state = state
        self.dtype = dtype
        self.template_K = np.asarray(template_K, dtype=np.float64)
        self.k = int(self.cfg.psf_size)
        L = state.n_wavelengths
        self.L = L
        self.field_r = torch.as_tensor(np.asarray(state.field_r, dtype=np.float64), dtype=dtype)
        o = obs.detach().to(dtype)
        if o.dim() == 3:
            o = o[None]
        self.obs = o
        self.var = noise_variance(median3(o), state.sensor)
        H, W = o.shape[-2:]
        p64 = to_params(state, dtype=torch.float64)
        sc = scene.scene.to(dtype)
        sK = scene.scene_K_tensor(torch.float64)
        self.groups: list[_Group] = []
        for ttype in self.cfg.types:
            tg = [t for t in chart_meta['targets'] if t['type'] == ttype]
            if self.cfg.max_targets:
                tg = tg[:self.cfg.max_targets]
            if not tg:
                continue
            if ttype in ('disc', 'ring'):
                half = max((float(t['radius_px']) for t in tg))
            elif ttype == 'slanted_square':
                half = max((0.5 * float(t['side_px']) * (abs(math.cos(math.radians(t['angle_deg']))) + abs(math.sin(math.radians(t['angle_deg'])))) for t in tg))
            else:
                half = max((float(t.get('radius_px', 2.0)) for t in tg))
            P = 2 * int(math.ceil(half + self.cfg.margin_px)) + 1
            ideal = np.asarray([t['center_px'] for t in tg], dtype=np.float64)
            with torch.no_grad():
                pred = chart_to_sensor_points(ideal, p64, state, self.template_K, wl=L // 2).numpy()
            X0 = np.round(pred[:, 0]).astype(int) - P // 2
            Y0 = np.round(pred[:, 1]).astype(int) - P // 2
            ar = np.arange(P)
            gx = X0[:, None, None] + ar[None, None, :]
            gy = Y0[:, None, None] + ar[None, :, None]
            gx, gy = np.broadcast_arrays(gx, gy)
            grid = torch.as_tensor(np.stack([gx, gy], -1), dtype=torch.float64)
            valid = torch.as_tensor((gx >= 0) & (gx <= W - 1) & (gy >= 0) & (gy <= H - 1))
            with torch.no_grad():
                q, pr = sensor_to_scene_points(grid, p64, state, sK)
                ri = ri_from_lens_coords(pr, p64, state)
            pad = self.k // 2 + 5
            qn = q.permute(1, 0, 2, 3, 4).numpy()
            vn = valid.numpy()[:, None].repeat(L, 1)
            centre = np.stack([np.nanmedian(np.where(vn, qn[..., c], np.nan).reshape(len(tg), -1), 1) for c in range(2)], 1)
            centre = np.where(np.isfinite(centre), centre, 0.0)
            bad = ~vn | ~np.isfinite(qn).all(-1) | (np.abs(qn - centre[:, None, None, None, :]).max(-1) > 2.0 * P)
            qn = np.where(bad[..., None], centre[:, None, None, None, :], qn)
            q = torch.as_tensor(qn).permute(1, 0, 2, 3, 4)
            valid = valid & ~torch.as_tensor(bad.any(1))
            qf = qn.reshape(len(tg), -1, 2)
            ox = np.floor(qf[..., 0].min(1)).astype(int) - pad
            oy = np.floor(qf[..., 1].min(1)).astype(int) - pad
            ext = max(int(np.ceil(qf[..., 0].max(1) - ox).max()), int(np.ceil(qf[..., 1].max(1) - oy).max())) + pad + 1
            S = int(ext)
            Hs, Ws = sc.shape[-2:]
            scp = F.pad(sc, (S, S, S, S), mode='replicate')
            patches = torch.stack([scp[0, :, oy[i] + S:oy[i] + 2 * S, ox[i] + S:ox[i] + 2 * S] for i in range(len(tg))])
            uv = q.permute(1, 0, 2, 3, 4) - torch.as_tensor(np.stack([ox, oy], 1), dtype=torch.float64)[:, None, None, None, :]
            cxg = torch.as_tensor(np.clip(gx, 0, W - 1))
            cyg = torch.as_tensor(np.clip(gy, 0, H - 1))
            ob = o[0][:, cyg, cxg].permute(1, 0, 2, 3)
            vr = self.var[0][:, cyg, cxg].permute(1, 0, 2, 3)
            w = valid[:, None].to(dtype) / vr
            r, phi, dx, dy = ideal_radius_azimuth(ideal, p64, state, self.template_K)
            with torch.no_grad():
                dz = sensor_defocus_um(p64, state, torch.as_tensor(dx), torch.as_tensor(dy)).numpy()
            lam = np.asarray(state.wavelengths_um, dtype=np.float64)
            c4 = dz[:, None] / (16.0 * state.fno ** 2 * lam[None, :])
            vig = None
            if state.pupil_vignetting is not None:
                vig = interp_field(torch.as_tensor(np.asarray(state.pupil_vignetting, dtype=np.float64)), torch.as_tensor(np.asarray(state.field_r, dtype=np.float64)), torch.as_tensor(r)).to(dtype)
            self.groups.append(_Group(ttype=ttype, tids=[int(t['id']) for t in tg], ideal_xy=ideal, P=P, S=S, obs=ob.to(dtype), w=w.to(dtype), scene=patches.to(dtype), uv=uv.to(dtype), ri=ri[:, None].to(dtype), r=torch.as_tensor(r, dtype=dtype), cos_a=torch.as_tensor(np.sin(phi), dtype=dtype), sin_a=torch.as_tensor(-np.cos(phi), dtype=dtype), c4=torch.as_tensor(c4, dtype=dtype), vig=vig, origin_sensor=np.stack([X0, Y0], 1), dz=torch.as_tensor(dz, dtype=dtype)))
        self.n_pixels = float(sum((float((g.w > 0).sum()) for g in self.groups)))

    def new_shifts(self) -> dict[str, Tensor]:
        c = self.L if self.cfg.per_channel_shift else 1
        return {g.ttype: torch.zeros(len(g.tids), c, 2, dtype=self.dtype, requires_grad=True) for g in self.groups}

    def target_psfs(self, g: _Group, zernike: Tensor) -> Tensor:
        if _node_psfs is not None and g.dz is not None:
            return _node_psfs({'zernike': zernike.to(self.dtype)}, self.state, g.r, -g.sin_a, g.cos_a, self.k, dz_um=g.dz, n_pupil=self.cfg.n_pupil)
        z = interp_field(zernike.to(self.dtype), self.field_r, g.r)
        z = rotate_fringe_coef(z, cos_sin=(g.cos_a[:, None], g.sin_a[:, None]))
        onehot = torch.zeros(z.shape[-1], dtype=self.dtype)
        onehot[3] = 1.0
        z = z + g.c4[..., None] * onehot
        st = self.state
        out = [psf_from_zernike(z[:, l], wl, st.fno, st.sensor.pixel_pitch_um, self.k, n_pupil=self.cfg.n_pupil, pupil_amp=g.vig) for l, wl in enumerate(st.wavelengths_um)]
        return torch.stack(out, 1)

    def render_group(self, g: _Group, psf: Tensor, shift: Optional[Tensor]) -> Tensor:
        N, L, S = (len(g.tids), self.L, g.S)
        blurred = conv2d_fft(g.scene, psf, padding='replicate')
        uv = g.uv if shift is None else g.uv - shift[:, :, None, None, :]
        gx = 2.0 * uv[..., 0] / (S - 1) - 1.0
        gy = 2.0 * uv[..., 1] / (S - 1) - 1.0
        grid = torch.stack([gx, gy], -1).reshape(N * L, g.P, g.P, 2)
        out = F.grid_sample(blurred.reshape(N * L, 1, S, S), grid, mode='bilinear', padding_mode='border', align_corners=True).reshape(N, L, g.P, g.P)
        return out * g.ri

    @staticmethod
    def _chi2(g: _Group, m: Tensor) -> tuple[Tensor, Tensor, Tensor]:
        num = (g.w * m * g.obs).sum((-2, -1))
        den = (g.w * m * m).sum((-2, -1)).clamp_min(1e-12)
        gain = (num / den).detach()
        res = g.obs - gain[..., None, None] * m
        per = (g.w * res * res).sum((-2, -1))
        return (per.sum(), per, gain)

    def chi2(self, zernike: Tensor, shifts: Optional[Mapping[str, Tensor]]=None, psfs: Optional[Mapping[str, Tensor]]=None) -> tuple[Tensor, dict[str, Tensor]]:
        total = zernike.new_zeros(()) if torch.is_tensor(zernike) else torch.zeros(())
        per: dict[str, Tensor] = {}
        for g in self.groups:
            psf = psfs[g.ttype] if psfs is not None else self.target_psfs(g, zernike)
            m = self.render_group(g, psf, None if shifts is None else shifts[g.ttype])
            t, pt, _ = self._chi2(g, m)
            total = total + t
            per[g.ttype] = pt
        return (total, per)

    def predicted_patches(self, zernike: Tensor, shifts: Optional[Mapping[str, Tensor]]=None) -> dict[str, Tensor]:
        out = {}
        with torch.no_grad():
            for g in self.groups:
                m = self.render_group(g, self.target_psfs(g, zernike), None if shifts is None else shifts[g.ttype])
                _, _, gain = self._chi2(g, m)
                out[g.ttype] = gain[..., None, None] * m
        return out

    def reweight(self, zernike: Tensor, shifts: Optional[Mapping[str, Tensor]]=None) -> None:
        sen = self.state.sensor
        pred = self.predicted_patches(zernike, shifts)
        for g in self.groups:
            var = (float(sen.shot_noise_gain) * pred[g.ttype].clamp_min(0.0) + float(sen.read_noise) ** 2).clamp_min(1e-08)
            g.w = (g.w > 0).to(g.w.dtype) / var

@dataclass
class PRResult:
    zernike: np.ndarray
    shifts: dict[str, np.ndarray]
    tids: dict[str, list[int]]
    ideal_xy: dict[str, np.ndarray]
    history: list[dict] = field(default_factory=list)
    scan: dict = field(default_factory=dict)
    chi2_per_px: float = float('nan')
    n_pixels: float = 0.0
    seconds: float = 0.0

    def target_offsets(self, L: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        xy, off, ids = ([], [], [])
        for k, s in self.shifts.items():
            xy.append(self.ideal_xy[k])
            off.append(np.broadcast_to(s, (s.shape[0], L, 2)))
            ids += list(self.tids[k])
        return (np.concatenate(xy), np.concatenate(off), np.asarray(ids))

    def summary(self) -> dict:
        return {'chi2_per_px': self.chi2_per_px, 'n_pixels': self.n_pixels, 'seconds': self.seconds, 'scan': self.scan, 'n_iters': len(self.history), 'final_loss': self.history[-1]['loss'] if self.history else float('nan')}

def _field_hat(field_r: np.ndarray, r: np.ndarray) -> np.ndarray:
    Fn = len(field_r)
    w = np.zeros((Fn, len(r)))
    rc = np.clip(r, field_r[0], field_r[-1])
    i = np.clip(np.searchsorted(field_r, rc, side='right') - 1, 0, Fn - 2)
    t = (rc - field_r[i]) / (field_r[i + 1] - field_r[i])
    w[i, np.arange(len(r))] = 1 - t
    w[i + 1, np.arange(len(r))] += t
    return w

def phase_retrieval(model: LocalChartModel, init_zernike: Optional[np.ndarray]=None, *, cfg: Optional[PRConfig]=None, scan: bool=True, shifts: Optional[dict[str, Tensor]]=None) -> PRResult:
    cfg = cfg or model.cfg
    t0 = time.time()
    st = model.state
    dt = model.dtype
    Fn, L = (st.n_fields, st.n_wavelengths)
    lam = np.asarray(st.wavelengths_um, dtype=np.float64)
    wv = 0.55 / lam
    z0 = np.zeros((Fn, L, 37)) if init_zernike is None else np.array(init_zernike, dtype=np.float64)
    shifts = shifts if shifts is not None else model.new_shifts()
    hist: list[dict] = []
    scan_info: dict[str, Any] = {}
    norm = max(model.n_pixels, 1.0)
    if cfg.shift_iters > 0:
        zw = torch.as_tensor(z0, dtype=dt).clone()
        if scan:
            zw[:, :, 3] = torch.as_tensor(0.2 * wv, dtype=dt)[None, :]
        with torch.no_grad():
            psfs = {g.ttype: model.target_psfs(g, zw) for g in model.groups}
        opt = torch.optim.Adam(list(shifts.values()), lr=cfg.shift_lr)
        for it in range(cfg.shift_iters):
            opt.zero_grad()
            tot, _ = model.chi2(zw, shifts, psfs=psfs)
            loss = tot / norm
            loss.backward()
            opt.step()
            hist.append({'stage': 'shift', 'it': it, 'loss': float(loss.detach())})
    if scan and cfg.scan_values:
        vals = list(cfg.scan_values)
        score = np.zeros((len(vals), Fn))
        rr = np.concatenate([g.r.numpy() for g in model.groups])
        hat = _field_hat(np.asarray(st.field_r, dtype=np.float64), rr)
        with torch.no_grad():
            for i, v in enumerate(vals):
                zs = torch.as_tensor(z0, dtype=dt).clone()
                zs[:, :, 3] = torch.as_tensor(v * wv, dtype=dt)[None, :]
                _, per = model.chi2(zs, shifts)
                pt = torch.cat([per[g.ttype].sum(1) for g in model.groups]).numpy()
                score[i] = hat @ pt
        best = np.argmin(score, axis=0)
        z0 = z0.copy()
        z0[:, :, 3] = np.asarray(vals)[best][:, None] * wv[None, :]
        scan_info = {'values': vals, 'best_per_field': np.asarray(vals)[best].tolist(), 'score': (score / norm).tolist()}
    for j in cfg.stages[0] if cfg.stages else ():
        if j != 3 and abs(z0[:, :, j]).max() == 0 and cfg.seed_even:
            z0[:, :, j] = cfg.seed_even * wv[None, :]
    r_max = float(max((float(g.r.max()) for g in model.groups))) if model.groups else None
    last = ZernikeField.last_observed_node(st.field_r, r_max, min_weight=cfg.coverage_min_weight) if cfg.extrapolate else None
    zf = ZernikeField(z0, cfg.stages[0] if cfg.stages else (), st.wavelengths_um, chromatic=cfg.chromatic, dtype=dt, field_r=st.field_r, last_observed=last, symmetry=cfg.symmetry)
    scan_info['last_observed_node'] = last
    scan_info['targets_r_max'] = r_max
    rr_all = np.concatenate([g.r.numpy() for g in model.groups]) if model.groups else np.zeros(0)
    scan_info['node_covered'] = node_coverage(st.field_r, rr_all, min_weight=cfg.coverage_min_weight).tolist()
    scan_info['symmetry'] = cfg.symmetry.summary() if cfg.symmetry is not None else None
    iters = list(cfg.iters) + [cfg.iters[-1]] * max(0, len(cfg.stages) - len(cfg.iters))
    for si, terms in enumerate(cfg.stages):
        zf.set_terms(terms)
        if cfg.irls:
            model.reweight(zf().detach(), shifts)
        groups = [{'params': [zf.opd] + ([zf.dopd] if cfg.chromatic else []), 'lr': cfg.lr}, {'params': list(shifts.values()), 'lr': cfg.shift_lr}]
        opt = torch.optim.Adam(groups)
        n_it = int(iters[si])
        sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(n_it, 1), eta_min=0.2 * cfg.lr)
        for it in range(n_it):
            opt.zero_grad()
            z = zf()
            tot, _ = model.chi2(z, shifts)
            prior = zf.prior(field_r=st.field_r)
            loss = tot / norm + cfg.prior_weight * prior / norm
            loss.backward()
            opt.step()
            sched.step()
            hist.append({'stage': f'Z{len(terms)}', 'it': it, 'loss': float(loss.detach()), 'chi2_px': float(tot.detach()) / norm})
            if cfg.verbose and (it % 10 == 0 or it == n_it - 1):
                print(f'[phase_retrieval] stage {si} it {it} loss {float(loss):.4f}', flush=True)
    with torch.no_grad():
        zfin = zf().detach()
        tot, _ = model.chi2(zfin, shifts)
    return PRResult(zernike=zfin.double().numpy(), shifts={k: v.detach().double().numpy() for k, v in shifts.items()}, tids={g.ttype: g.tids for g in model.groups}, ideal_xy={g.ttype: g.ideal_xy for g in model.groups}, history=hist, scan=scan_info, chi2_per_px=float(tot) / norm, n_pixels=norm, seconds=time.time() - t0)
