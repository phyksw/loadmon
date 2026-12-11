from __future__ import annotations
import copy
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Union
import numpy as np
import torch
from torch import Tensor
from lensrestore.engine.core.lens_state import N_ZERNIKE, LensState
from lensrestore.engine.estimation.classical.distortion_fit import RadialCentroidField, fit_geometry, geometry_mapping, homography_tilt, measure_dot_centroids
from lensrestore.engine.estimation.classical.phase_retrieval import LocalChartModel, PRConfig, phase_retrieval
from lensrestore.engine.estimation.classical.ri_fit import fit_ri_from_chart, fit_ri_from_flat
from lensrestore.engine.estimation.classical.sfr import measure_chart_sfr, sfr_field_summary
from lensrestore.engine.estimation.common import COVERAGE_MIN_WEIGHT, MAX_SCENE_MARGIN_FRAC, REF_WAVELENGTH_UM, ChartScene, SymmetryPrior, ZernikeField, as_image_tensor, blind_state, build_chart_scene, enforce_symmetry, geometry_from_params, is_centrosymmetric, last_covered_node, node_coverage, noise_variance, required_margin, select_terms, twin_zernike
from lensrestore.engine.physics import ForwardModel, to_params
__all__ = ['RefineConfig', 'EstimateConfig', 'estimate', 'estimate_classical', 'refine_joint', 'choose_twin', 'render_estimate']
MODES = ('classical', 'learned', 'hybrid')

@dataclass
class RefineConfig:
    iters: int = 40
    lr: float = 0.08
    zernike_lr: float = 0.01
    terms: Optional[tuple[int, ...]] = None
    fit: tuple[str, ...] = ('zernike', 'k', 'p', 'ri', 'tilt', 'rot', 'shift', 'f')
    scales: dict = field(default_factory=lambda: {'k': 0.002, 'p': 0.0001, 'ri': 0.02, 'tilt': 0.03, 'rot': 0.01, 'shift': 0.1, 'f': 0.0005})
    grid_hw: tuple[int, int] = (8, 10)
    psf_size: int = 21
    n_pupil: int = 48
    prior_weight: float = 1.0
    tilt_reg: float = 0.001
    symmetric: bool = True
    r_max_targets: Optional[float] = None
    coverage_min_weight: float = COVERAGE_MIN_WEIGHT
    symmetry: SymmetryPrior = field(default_factory=SymmetryPrior)
    verbose: bool = False

@dataclass
class EstimateConfig:
    pr: PRConfig = field(default_factory=PRConfig)
    refine: RefineConfig = field(default_factory=RefineConfig)
    init: str = 'blind'
    hybrid_init: str = 'classical'
    centroid_correction: bool = True
    centroid_field: bool = True
    centroid_field_sigma: float = 0.25
    polish_iters: int = 15
    measure_sfr: bool = True
    twin: str = 'template'
    margin_pad: int = 10
    search_frac: float = 0.45
    dot_inner_r: float = 0.8
    symmetry: Optional[Union[SymmetryPrior, str]] = None
    coverage_min_weight: Optional[float] = None
    verbose: bool = False

def _resolve_config(cfg: EstimateConfig) -> EstimateConfig:
    out = copy.deepcopy(cfg)
    if out.symmetry is None:
        out.symmetry = copy.deepcopy(out.pr.symmetry if out.pr.symmetry is not None else SymmetryPrior())
    else:
        out.symmetry = SymmetryPrior.coerce(out.symmetry)
        out.pr.symmetry = copy.deepcopy(out.symmetry)
        out.refine.symmetry = copy.deepcopy(out.symmetry)
    if out.coverage_min_weight is None:
        out.coverage_min_weight = float(out.pr.coverage_min_weight)
    else:
        out.pr.coverage_min_weight = out.refine.coverage_min_weight = float(out.coverage_min_weight)
    return out

def _log(cfg: EstimateConfig, msg: str) -> None:
    if cfg.verbose:
        print(f'[estimate] {msg}', flush=True)

def choose_twin(zernike: np.ndarray, prior: Optional[np.ndarray]) -> tuple[np.ndarray, bool]:
    if prior is None:
        return (zernike, False)
    z = np.asarray(zernike, dtype=np.float64)
    pz = np.asarray(prior, dtype=np.float64)
    even = np.array([is_centrosymmetric(j) and j > 0 for j in range(N_ZERNIKE)])
    if np.abs(pz[..., even]).max() < 1e-09:
        return (z, False)
    tw = twin_zernike(z)
    d0 = float(((z - pz)[..., even] ** 2).sum())
    d1 = float(((tw - pz)[..., even] ** 2).sum())
    return (tw, True) if d1 < d0 else (z, False)

def _dot_targets(meta: Mapping) -> list[dict]:
    return [t for t in meta['targets'] if t['type'] == 'dot']
PSF_TARGET_TYPES = ('slanted_square', 'disc', 'ring', 'dot', 'star')

def _targets_r(meta: Mapping, state: LensState, K0: np.ndarray) -> np.ndarray:
    from lensrestore.engine.estimation.common import ideal_radius_azimuth
    xy = [t['center_px'] for t in meta['targets'] if t['type'] in PSF_TARGET_TYPES]
    if not xy:
        return np.zeros(0)
    r, _, _, _ = ideal_radius_azimuth(np.asarray(xy, dtype=np.float64), state, None, K0)
    return np.asarray(r, dtype=np.float64)

def _targets_r_max(meta: Mapping, state: LensState, K0: np.ndarray) -> Optional[float]:
    r = _targets_r(meta, state, K0)
    return float(r.max()) if r.size else None

def field_coverage(meta: Mapping, state: LensState, K0: np.ndarray, *, min_weight: float=COVERAGE_MIN_WEIGHT) -> dict[str, Any]:
    r = _targets_r(meta, state, K0)
    fr = np.asarray(state.field_r, dtype=np.float64)
    near = node_coverage(fr, r, min_weight=min_weight)
    r_max = float(r.max()) if r.size else None
    last = last_covered_node(fr, r_max, min_weight=min_weight)
    extrap = [False] * len(fr) if last is None else [bool(f > last) for f in range(len(fr))]
    return {'field_r': fr.tolist(), 'covered': [not e for e in extrap], 'extrapolated': extrap, 'node_near_target': near.tolist(), 'targets_r_max': r_max, 'n_targets_r_gt_0p95': int((r > 0.95).sum()), 'n_psf_targets': int(r.size), 'min_weight': float(min_weight)}

def _subcell(meta: Mapping) -> float:
    if 'subcell_px' in meta:
        return float(meta['subcell_px'])
    if 'pitch_px' in meta:
        return float(meta['pitch_px'])
    return 0.1 * min(float(meta['H']), float(meta['W']))

def _apply_geometry(state: LensState, params: Mapping[str, Any]) -> LensState:
    st = copy.deepcopy(state)
    for k, v in params.items():
        if k in ('distortion_k', 'tangential_p', 'ri_coef'):
            setattr(st, k, np.asarray(v, dtype=np.float64))
        elif k in ('fx', 'fy', 'tilt_x_deg', 'tilt_y_deg', 'rot_deg', 'shift_x_px', 'shift_y_px'):
            setattr(st, k, float(v))
    return st

def render_estimate(state: LensState, scene: ChartScene, *, grid_hw: tuple[int, int]=(8, 10), psf_size: int=21, n_pupil: int=48) -> Tensor:
    fm = ForwardModel(grid_hw=grid_hw, psf_size=psf_size, n_pupil=n_pupil)
    with torch.no_grad():
        return fm(scene.scene, state, scene_K=scene.scene_K_tensor(), mosaic=False)

def _geometry_from_dots(obs_np: np.ndarray, meta: Mapping, state: LensState, K0: np.ndarray, cfg: EstimateConfig, report: dict) -> LensState:
    dots = _dot_targets(meta)
    if len(dots) < 8:
        report['geometry'] = {'skipped': f'only {len(dots)} dots in the chart'}
        return state
    ideal = np.asarray([t['center_px'] for t in dots], dtype=np.float64)
    ids = np.asarray([int(t['id']) for t in dots])
    R = float(meta.get('dot_radius_px', dots[0].get('radius_px', 3.0)))
    sub = _subcell(meta)
    sen = state.sensor
    L = state.n_wavelengths
    st = state
    passes = []
    rc = np.hypot(ideal[:, 0] - float(state.cx), ideal[:, 1] - float(state.cy)) / float(sen.rho_max_px)
    inner = rc <= cfg.dot_inner_r
    if inner.sum() < 8:
        inner = np.ones_like(inner)
    full = np.ones_like(inner)
    full_fit = ('k', 'p', 'f', 'tilt', 'rot', 'shift')
    plan = ((inner, cfg.search_frac * sub, ('k', 'f', 'rot', 'shift'), False, 1), (full, 0.3 * sub, full_fit, True, 3), (full, 0.25 * sub, full_fit, True, 3))
    for ip, (sel, search, fit, perwl, kt) in enumerate(plan):
        pred = geometry_mapping(st, K0)(ideal[sel], wl=L // 2)
        m = measure_dot_centroids(obs_np, ideal[sel], pred, dot_radius_px=R, search_px=search, read_noise=sen.read_noise, shot_gain=sen.shot_noise_gain, target_ids=ids[sel], edge_margin_px=1.0)
        gf = fit_geometry(ideal[sel], m.obs_xy, st, K0, sigma=m.sigma_px, valid=m.valid, fit=fit, per_wavelength_k=perwl, k_terms=kt)
        st = gf.apply_to(st)
        passes.append({'pass': ip, 'n_dots': int(sel.sum()), 'n_valid': int(m.valid.all(1).sum()), **gf.summary()})
    ht = homography_tilt(ideal, m.obs_xy[:, L // 2], st, K0)
    report['geometry'] = {'passes': passes, 'homography_tilt': {k: v for k, v in ht.items() if k != 'H'}, 'dots': {'ideal_xy': ideal.tolist(), 'obs_xy': np.nan_to_num(m.obs_xy[:, L // 2]).tolist(), 'sigma_px_median': float(np.nanmedian(m.sigma_px)), 'residual_px': np.nan_to_num(gf.residuals[:, L // 2]).tolist()}}
    return st

def _symmetry_of(cfg: EstimateConfig) -> SymmetryPrior:
    if isinstance(cfg.symmetry, SymmetryPrior):
        return cfg.symmetry
    if cfg.symmetry is None:
        return cfg.pr.symmetry if cfg.pr.symmetry is not None else SymmetryPrior()
    return SymmetryPrior.coerce(cfg.symmetry)

def z3_px_per_wave(state: LensState, psf_size: int=21, *, n_pupil: int=48, dz: float=0.25) -> np.ndarray:
    from lensrestore.engine.estimation.evaluate import field_psf_centroids
    lam = np.asarray(state.wavelengths_um, dtype=np.float64)
    g = state.n_wavelengths // 2
    st1 = copy.deepcopy(state)
    st1.zernike = np.asarray(state.zernike, dtype=np.float64).copy()
    st1.zernike[:, :, 2] += dz * REF_WAVELENGTH_UM / lam[None, :]
    c0 = field_psf_centroids(state, psf_size, n_pupil)[:, g, 1]
    c1 = field_psf_centroids(st1, psf_size, n_pupil)[:, g, 1]
    return (c1 - c0) / dz

def _radial_field(st: LensState, K0: np.ndarray, cfg: EstimateConfig, r_max: Optional[float]) -> RadialCentroidField:
    fr = np.asarray(st.field_r, dtype=np.float64)
    lam = np.asarray(st.wavelengths_um, dtype=np.float64)
    z0 = (np.asarray(st.zernike, dtype=np.float64)[:, :, 2] * lam[None, :] / REF_WAVELENGTH_UM).mean(1)
    sig = np.full(len(fr), float(cfg.centroid_field_sigma))
    sym = _symmetry_of(cfg)
    if sym.enabled:
        if sym.near_axis_r > 0:
            sig = sig * np.clip(fr / float(sym.near_axis_r), 0.0, 1.0)
        if sym.axis_hard_zero:
            sig[fr <= sym.axis_r] = 0.0
            z0 = np.where(fr <= sym.axis_r, 0.0, z0)
    last = last_covered_node(fr, r_max, min_weight=cfg.coverage_min_weight)
    tie = [] if last is None or last < 1 else [(f, float((fr[f] - fr[last]) / max(fr[last] - fr[last - 1], 1e-06))) for f in range(last + 1, len(fr))]
    return RadialCentroidField(fr, z3_px_per_wave(st, cfg.refine.psf_size), z0, sig, tie, center_xy=(float(K0[0, 2]), float(K0[1, 2])), rho_px=float(st.sensor.rho_max_px))

def _refit_geometry_from_targets(st: LensState, pr_res, K0: np.ndarray, report: dict, cfg: Optional[EstimateConfig]=None, r_max: Optional[float]=None) -> LensState:
    L = st.n_wavelengths
    ideal, off, ids = pr_res.target_offsets(L)
    gm = geometry_mapping(st, K0)
    obs = np.stack([gm(ideal, wl=l, offsets=off[:, l]) for l in range(L)], 1)
    sig_type = {'disc': 0.05, 'ring': 0.05, 'slanted_square': 0.05, 'dot': 0.12}
    sig = np.concatenate([np.full((len(pr_res.tids[k]), L), sig_type.get(k, 0.1)) for k in pr_res.shifts])
    rfld = _radial_field(st, K0, cfg, r_max) if cfg is not None and cfg.centroid_field else None
    gf = fit_geometry(ideal, obs, st, K0, sigma=sig, fit=('k', 'p', 'f', 'tilt', 'rot', 'shift'), radial_field=rfld)
    report['geometry_refit'] = {**gf.summary(), 'n_targets': int(len(ids)), 'mean_abs_shift_px': float(np.abs(off).mean()), 'centroid_field': rfld is not None}
    out = gf.apply_to(st)
    if gf.z3 is not None:
        lam = np.asarray(st.wavelengths_um, dtype=np.float64)
        z = np.asarray(out.zernike, dtype=np.float64).copy()
        z[:, :, 2] += (gf.z3 - rfld.z0)[:, None] * REF_WAVELENGTH_UM / lam[None, :]
        out.zernike = enforce_symmetry(z, out.field_r, _symmetry_of(cfg))
        report['geometry_refit']['z3_px_per_wave'] = rfld.px_per_wave.tolist()
    return out

def _fit_ri(obs_np: np.ndarray, chart_meta: Mapping, st: LensState, K0: np.ndarray, flat_np: Optional[np.ndarray]):
    if flat_np is not None:
        return (fit_ri_from_flat(flat_np, st), 'flat_field')
    return (fit_ri_from_chart(obs_np, chart_meta, st, K0), 'chart_paper_patches')

def estimate_classical(obs: Tensor, chart_meta: Mapping, template: LensState, cfg: EstimateConfig, *, ideal_chart: Optional[np.ndarray]=None, report: Optional[dict]=None, flat_img: Optional[Union[np.ndarray, Tensor]]=None) -> tuple[LensState, dict]:
    report = {} if report is None else report
    t0 = time.time()
    K0 = np.asarray(template.intrinsics_matrix(), dtype=np.float64)
    st = blind_state(template) if cfg.init == 'blind' else copy.deepcopy(template)
    obs_np = obs[0].detach().double().cpu().numpy()
    flat_np = None
    if flat_img is not None:
        flat_np = as_image_tensor(flat_img, template.n_wavelengths)[0].double().numpy()
        if flat_np.shape[-2:] != obs_np.shape[-2:]:
            raise ValueError(f'flat field {flat_np.shape[-2:]} does not match the chart image {obs_np.shape[-2:]}')
    tim: dict[str, float] = {}
    t = time.time()
    st = _geometry_from_dots(obs_np, chart_meta, st, K0, cfg, report)
    tim['geometry_s'] = time.time() - t
    t = time.time()
    rf, ri_src = _fit_ri(obs_np, chart_meta, st, K0, flat_np)
    if rf.ok:
        st.ri_coef = rf.ri_coef
    report['ri'] = rf.summary()
    report['ri']['source'] = ri_src
    report['ri']['r'] = rf.r.tolist()
    report['ri']['values'] = (rf.values / max(rf.level, 1e-12)).tolist()
    tim['ri_s'] = time.time() - t
    t = time.time()
    psz = max(cfg.pr.psf_size, cfg.refine.psf_size)
    margin = required_margin([st], template, psf_size=psz, pad_px=cfg.margin_pad)
    report['scene_margin_px'] = {'phase_retrieval': list(margin), 'cap_frac': MAX_SCENE_MARGIN_FRAC, 'frame_wh': [int(template.sensor.width_px), int(template.sensor.height_px)]}
    scene = build_chart_scene(chart_meta, template, chart_img=ideal_chart, margin_xy=margin)
    model = LocalChartModel(obs, scene, chart_meta, st, K0, cfg.pr)
    init_z = None if cfg.init == 'blind' else np.asarray(template.zernike)
    pr = phase_retrieval(model, init_z, cfg=cfg.pr, scan=cfg.init == 'blind')
    st.zernike = pr.zernike
    report['phase_retrieval'] = pr.summary()
    report['phase_retrieval']['history'] = [h['loss'] for h in pr.history]
    tim['phase_retrieval_s'] = time.time() - t
    _log(cfg, f'phase retrieval chi2/px {pr.chi2_per_px:.3f} ({pr.seconds:.1f}s)')
    if cfg.centroid_correction:
        t = time.time()
        st = _refit_geometry_from_targets(st, pr, K0, report, cfg, _targets_r_max(chart_meta, st, K0))
        rf, ri_src = _fit_ri(obs_np, chart_meta, st, K0, flat_np)
        if rf.ok:
            st.ri_coef = rf.ri_coef
            report['ri_refit'] = {**rf.summary(), 'source': ri_src}
        if cfg.polish_iters > 0 and cfg.pr.stages:
            margin = required_margin([st], template, psf_size=psz, pad_px=cfg.margin_pad)
            report['scene_margin_px']['polish'] = list(margin)
            scene = build_chart_scene(chart_meta, template, chart_img=ideal_chart, margin_xy=margin)
            pcfg = copy.deepcopy(cfg.pr)
            pcfg.stages = (cfg.pr.stages[-1],)
            pcfg.iters = (int(cfg.polish_iters),)
            pcfg.shift_iters = 6
            model = LocalChartModel(obs, scene, chart_meta, st, K0, pcfg)
            pr2 = phase_retrieval(model, st.zernike, cfg=pcfg, scan=False)
            st.zernike = pr2.zernike
            report['phase_retrieval_polish'] = pr2.summary()
            report['phase_retrieval']['history'] += [h['loss'] for h in pr2.history]
        tim['correction_s'] = time.time() - t
    if cfg.measure_sfr:
        t = time.time()
        gm = geometry_mapping(st, K0)
        sfrs = measure_chart_sfr(obs_np, chart_meta, lambda xy: gm(xy, wl=st.n_wavelengths // 2), cx=float(st.cx + st.shift_x_px), cy=float(st.cy + st.shift_y_px))
        report['sfr'] = {'edges': [s.summary() for s in sfrs], 'field': sfr_field_summary(sfrs, st.field_r), 'n_ok': int(sum((s.ok for s in sfrs)))}
        report['_sfr_objects'] = sfrs
        tim['sfr_s'] = time.time() - t
    report['_scene'] = scene
    report.setdefault('timings', {}).update(tim)
    report['timings']['classical_total_s'] = time.time() - t0
    return (st, report)

def refine_joint(obs: Tensor, scene: ChartScene, init: LensState, cfg: Optional[RefineConfig]=None) -> tuple[LensState, dict]:
    cfg = cfg or RefineConfig()
    t0 = time.time()
    dt = torch.float32
    o = obs.detach().to(dt)
    npx = float(o.numel())
    p0 = to_params(init, dtype=dt)
    fm = ForwardModel(grid_hw=cfg.grid_hw, psf_size=cfg.psf_size, n_pupil=cfg.n_pupil)
    sK = scene.scene_K_tensor(torch.float64)
    with torch.no_grad():
        img0 = fm(scene.scene.to(dt), init, scene_K=sK, mosaic=False)
        g0 = (img0 * o).sum((0, 2, 3)) / (img0 * img0).sum((0, 2, 3)).clamp_min(1e-12)
        w = 1.0 / noise_variance(g0[None, :, None, None] * img0, init.sensor)
    terms = list(cfg.terms) if cfg.terms is not None else select_terms(16, symmetric=cfg.symmetric, include_tilt=True)
    if 'zernike' not in cfg.fit:
        terms = []
    zf = ZernikeField(p0['zernike'], terms, init.wavelengths_um, dtype=dt, field_r=init.field_r, last_observed=ZernikeField.last_observed_node(init.field_r, cfg.r_max_targets, min_weight=cfg.coverage_min_weight), symmetry=cfg.symmetry)
    L = init.n_wavelengths
    sc = dict(cfg.scales)
    shapes = {'k': (L, 3), 'p': (2,), 'ri': (3,), 'tilt': (2,), 'rot': (1,), 'shift': (2,), 'f': (1,)}
    u = {k: torch.zeros(shapes[k], dtype=dt, requires_grad=True) for k in shapes if k in cfg.fit}
    fx0, fy0 = (p0['fx'].clone(), p0['fy'].clone())

    def build() -> dict[str, Tensor]:
        p = dict(p0)
        p['zernike'] = zf()
        if 'k' in u:
            p['distortion_k'] = p0['distortion_k'] + sc['k'] * u['k']
        if 'p' in u:
            p['tangential_p'] = p0['tangential_p'] + sc['p'] * u['p']
        if 'ri' in u:
            p['ri_coef'] = p0['ri_coef'] + sc['ri'] * u['ri']
        if 'tilt' in u:
            p['tilt_x_deg'] = p0['tilt_x_deg'] + sc['tilt'] * u['tilt'][0]
            p['tilt_y_deg'] = p0['tilt_y_deg'] + sc['tilt'] * u['tilt'][1]
        if 'rot' in u:
            p['rot_deg'] = p0['rot_deg'] + sc['rot'] * u['rot'][0]
        if 'shift' in u:
            p['shift_x_px'] = p0['shift_x_px'] + sc['shift'] * u['shift'][0]
            p['shift_y_px'] = p0['shift_y_px'] + sc['shift'] * u['shift'][1]
        if 'f' in u:
            s = torch.exp(sc['f'] * u['f'][0])
            p['fx'], p['fy'] = (fx0 * s, fy0 * s)
        return p
    groups = []
    if terms:
        groups.append({'params': [zf.opd, zf.dopd], 'lr': cfg.zernike_lr})
    if u:
        groups.append({'params': list(u.values()), 'lr': cfg.lr})
    opt = torch.optim.Adam(groups)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=max(cfg.iters, 1), eta_min=0.15 * cfg.lr)
    tilt_idx = [i for i, j in enumerate(terms) if j in (1, 2)]
    if tilt_idx:
        tilt_sig = 0.5 * zf.axis_sigma_scale(init.field_r)[:, tilt_idx]
        tilt_mask = zf.term_mask()[:, tilt_idx]
    hist = []
    best = (float('inf'), None)
    for it in range(max(cfg.iters, 0)):
        opt.zero_grad()
        p = build()
        img = fm(scene.scene.to(dt), p, init, scene_K=sK, mosaic=False)
        num = (w * img * o).sum((0, 2, 3))
        den = (w * img * img).sum((0, 2, 3)).clamp_min(1e-12)
        gain = (num / den).detach()
        res = o - gain[None, :, None, None] * img
        chi2 = (w * res * res).sum() / npx
        prior = zf.prior(field_r=init.field_r) * cfg.prior_weight / npx if terms else chi2.new_zeros(())
        if tilt_idx:
            prior = prior + cfg.tilt_reg * 0.5 * ((zf.opd[:, tilt_idx] * tilt_mask / tilt_sig) ** 2).sum()
        loss = chi2 + prior
        loss.backward()
        opt.step()
        sched.step()
        lv = float(loss.detach())
        hist.append({'it': it, 'loss': lv, 'chi2_px': float(chi2.detach()), 'gain': gain.tolist()})
        if lv < best[0]:
            best = (lv, {k: v.detach().clone() for k, v in p.items()})
        if cfg.verbose and (it % 10 == 0 or it == cfg.iters - 1):
            print(f'[refine] it {it} chi2/px {float(chi2):.4f} loss {lv:.4f}', flush=True)
    with torch.no_grad():
        p = build()
        img = fm(scene.scene.to(dt), p, init, scene_K=sK, mosaic=False)
        num = (w * img * o).sum((0, 2, 3))
        den = (w * img * img).sum((0, 2, 3)).clamp_min(1e-12)
        gain = num / den
        res = o - gain[None, :, None, None] * img
        chi2 = float((w * res * res).sum() / npx)
    final = {k: v.detach().clone() for k, v in p.items()}
    if hist and best[1] is not None and (best[0] < chi2):
        final = best[1]
    from lensrestore.engine.physics import from_params
    st = from_params(final, init)
    st.efl_mm = float(init.efl_mm) * float(st.fx) / float(init.fx)
    rep = {'history': [h['loss'] for h in hist], 'chi2_px_start': hist[0]['chi2_px'] if hist else float('nan'), 'chi2_px_end': chi2, 'gain': gain.tolist(), 'iters': cfg.iters, 'seconds': time.time() - t0, 'terms': terms}
    return (st, rep)

def _load_net(net: Any, template: LensState):
    from lensrestore.engine.estimation.learned.lens_param_net import LensParamNet
    if isinstance(net, torch.nn.Module):
        return (net, 'given')
    model = LensParamNet(n_fields=template.n_fields, n_wavelengths=template.n_wavelengths)
    if net is not None:
        sd = torch.load(str(net), map_location='cpu')
        model.load_state_dict(sd.get('model', sd) if isinstance(sd, dict) else sd)
        return (model, f'checkpoint:{net}')
    torch.manual_seed(0)
    return (LensParamNet(n_fields=template.n_fields, n_wavelengths=template.n_wavelengths), 'untrained(seed 0)')

def estimate(chart_img: Union[np.ndarray, Tensor], chart_meta: Mapping, template_state: LensState, mode: str='classical', *, ideal_chart: Optional[np.ndarray]=None, config: Optional[EstimateConfig]=None, net: Any=None, flat_img: Optional[Union[np.ndarray, Tensor]]=None) -> tuple[LensState, dict]:
    if mode not in MODES:
        raise ValueError(f'mode must be one of {MODES}')
    cfg = _resolve_config(config or EstimateConfig())
    t0 = time.time()
    obs = as_image_tensor(chart_img, template_state.n_wavelengths)
    if tuple(obs.shape[-2:]) != (template_state.sensor.height_px, template_state.sensor.width_px):
        raise ValueError(f'image {tuple(obs.shape[-2:])} does not match the template sensor')
    report: dict[str, Any] = {'mode': mode, 'init': cfg.init, 'timings': {}}
    K0 = np.asarray(template_state.intrinsics_matrix(), dtype=np.float64)
    st: LensState
    if mode == 'classical' or (mode == 'hybrid' and cfg.hybrid_init == 'classical'):
        st, report = estimate_classical(obs, chart_meta, template_state, cfg, ideal_chart=ideal_chart, report=report, flat_img=flat_img)
        report['classical_state'] = copy.deepcopy(st)
    else:
        from lensrestore.engine.estimation.learned.lens_param_net import extract_roi_tokens
        t = time.time()
        model, src = _load_net(net, template_state)
        base = blind_state(template_state) if cfg.init == 'blind' else copy.deepcopy(template_state)
        tok = extract_roi_tokens(obs, chart_meta, base)
        model.eval()
        with torch.no_grad():
            out = model(tok.batch(), torch.as_tensor(np.asarray(base.field_r), dtype=torch.float32))
        params = model.predict_params(out, base)
        from lensrestore.engine.physics import from_params
        st = from_params(params, base)
        st.efl_mm = float(base.efl_mm) * float(st.fx) / float(base.fx)
        report['learned'] = {'net': src, 'n_tokens': int(tok.patches.shape[0]), 'trained': not src.startswith('untrained')}
        report['timings']['learned_s'] = time.time() - t
        if flat_img is not None:
            fl = as_image_tensor(flat_img, template_state.n_wavelengths)[0].double().numpy()
            rf = fit_ri_from_flat(fl, st)
            if rf.ok:
                st.ri_coef = rf.ri_coef
            report['ri'] = {**rf.summary(), 'source': 'flat_field', 'r': rf.r.tolist(), 'values': (rf.values / max(rf.level, 1e-12)).tolist()}
        margin = required_margin([st, template_state], template_state, psf_size=cfg.refine.psf_size, pad_px=cfg.margin_pad)
        report['_scene'] = build_chart_scene(chart_meta, template_state, chart_img=ideal_chart, margin_xy=margin)
    if mode == 'hybrid':
        scene = report['_scene']
        rcfg = copy.deepcopy(cfg.refine)
        if rcfg.r_max_targets is None:
            rcfg.r_max_targets = _targets_r_max(chart_meta, st, K0)
        if flat_img is not None:
            rcfg.fit = tuple((k for k in rcfg.fit if k != 'ri'))
        st, rr = refine_joint(obs, scene, st, rcfg)
        report['refine'] = rr
        report['timings']['refine_s'] = rr['seconds']
    flipped = False
    if cfg.twin == 'template':
        z, flipped = choose_twin(st.zernike, np.asarray(template_state.zernike))
        st.zernike = z
    report['twin'] = {'policy': cfg.twin, 'flipped': bool(flipped)}
    sym = cfg.symmetry
    zb = np.asarray(st.zernike, dtype=np.float64)
    st.zernike = enforce_symmetry(zb, st.field_r, sym)
    report['symmetry'] = {**sym.summary(), 'max_abs_removed_waves': float(np.abs(zb - st.zernike).max()) if zb.size else 0.0}
    report['field_coverage'] = field_coverage(chart_meta, st, K0, min_weight=cfg.coverage_min_weight)
    st.name = f'est_{template_state.name}_{mode}'
    st.notes = f'Estimated by lensrestore.engine.estimation (mode={mode}, init={cfg.init}) from one chart image. Chart assumed fronto-parallel and registered to the template camera. Z2/Z3 (wavefront tilt) are degenerate with distortion; centrosymmetric Zernike sign from the {('template design prior' if cfg.twin == 'template' else 'scan start')} (twin ambiguity, identical PSF). Symmetry prior: {sym.mode}. RI from {report.get('ri', {}).get('source', 'chart_paper_patches')}. Template: {template_state.name}.'
    report['params'] = geometry_from_params(to_params(st, dtype=torch.float64))
    report['timings']['total_s'] = time.time() - t0
    return (st, report)
import sys as _sys
import types as _types

class _CallableModule(_types.ModuleType):

    def __call__(self, *args: Any, **kwargs: Any):
        return estimate(*args, **kwargs)
_sys.modules[__name__].__class__ = _CallableModule
