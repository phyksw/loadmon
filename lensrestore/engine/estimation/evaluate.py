from __future__ import annotations
import math
from typing import Any, Optional, Sequence
import numpy as np
import torch
from lensrestore.engine.core.lens_state import LensState
from lensrestore.engine.estimation.common import ChartScene, chart_to_sensor_points, last_covered_node, median3, noise_variance, twin_zernike
from lensrestore.engine.physics import ForwardModel, distortion_percent, field_psfs, mtf50, mtf_tangential_sagittal, wavefront_rms
from lensrestore.engine.physics.psf import interp_field
__all__ = ['zernike_errors', 'field_psf_centroids', 'geometry_residual', 'ri_error', 'misalignment_error', 'mtf_curves', 'mtf_errors', 'chi2_of_state', 'corner_errors', 'observed_nodes', 'compare_states', 'flat_field_response', 'CORNER_R']
CORNER_R: float = 0.9

def _apply_h(Hm: Optional[np.ndarray], pts: np.ndarray) -> np.ndarray:
    if Hm is None:
        return pts
    Hm = np.asarray(Hm, dtype=np.float64)
    q = np.concatenate([pts, np.ones((len(pts), 1))], 1) @ Hm.T
    return q[:, :2] / q[:, 2:3]

def observed_nodes(field_r: Sequence[float], observed_r_max: Optional[float], *, min_weight: Optional[float]=None) -> np.ndarray:
    fr = np.asarray(field_r, dtype=np.float64)
    if observed_r_max is None:
        return np.ones_like(fr, dtype=bool)
    if min_weight is None:
        last = last_covered_node(fr, observed_r_max)
    else:
        last = last_covered_node(fr, observed_r_max, min_weight=min_weight)
    return np.ones_like(fr, dtype=bool) if last is None else np.arange(len(fr)) <= last

def _wfe(dz: np.ndarray, exclude: Sequence[int]) -> np.ndarray:
    d = torch.as_tensor(np.array(dz, dtype=np.float64))
    d[..., list(exclude)] = 0.0
    return wavefront_rms(d, n=64).numpy()

def zernike_errors(est: LensState, gt: LensState, *, exclude: Sequence[int]=(0, 1, 2)) -> dict[str, Any]:
    ze, zg = (np.asarray(est.zernike, dtype=np.float64), np.asarray(gt.zernike, dtype=np.float64))
    raw = _wfe(ze - zg, exclude)
    tw = _wfe(twin_zernike(ze) - zg, exclude)
    use_twin = bool(np.sqrt((tw ** 2).mean()) < np.sqrt((raw ** 2).mean()))
    best = tw if use_twin else raw
    gt_rms = _wfe(zg, exclude)
    est_rms = _wfe(ze, exclude)
    zb = twin_zernike(ze) if use_twin else ze
    per_term = np.abs(zb - zg).mean((0, 1))
    per_term[list(exclude)] = 0.0
    return {'rms_err': raw, 'rms_err_twin_resolved': best, 'twin_used': use_twin, 'gt_rms': gt_rms, 'est_rms': est_rms, 'per_term_mae': per_term, 'est_twin_resolved': zb}

def field_psf_centroids(state: LensState, psf_size: int=21, n_pupil: int=48) -> np.ndarray:
    with torch.no_grad():
        ps = field_psfs(state, psf_size, n_pupil=n_pupil).double()
    c = torch.arange(psf_size, dtype=torch.float64) - psf_size // 2
    cx = (ps.sum(-2) * c).sum(-1) / ps.sum((-2, -1))
    cy = (ps.sum(-1) * c).sum(-1) / ps.sum((-2, -1))
    return torch.stack([cx, cy], -1).numpy()

def _centroid_offsets(state: LensState, pts: np.ndarray, template_K: np.ndarray, psf_size: int) -> np.ndarray:
    from lensrestore.engine.estimation.common import ideal_radius_azimuth
    cen = torch.as_tensor(field_psf_centroids(state, psf_size))
    r, phi, _, _ = ideal_radius_azimuth(pts, state, None, template_K)
    ci = interp_field(cen, torch.as_tensor(np.asarray(state.field_r, dtype=np.float64)), torch.as_tensor(r)).numpy()
    radial = np.stack([np.cos(phi), np.sin(phi)], -1)[:, None]
    tang = np.stack([np.sin(phi), -np.cos(phi)], -1)[:, None]
    return ci[..., 1:2] * radial + ci[..., 0:1] * tang

def _map_both(est: LensState, gt: LensState, pts: np.ndarray, template_K: np.ndarray, est_chart_H: Optional[np.ndarray], template_K_est: Optional[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    Ke = template_K if template_K_est is None else template_K_est
    with torch.no_grad():
        pg = chart_to_sensor_points(pts, gt, None, template_K).numpy()
        pe = chart_to_sensor_points(_apply_h(est_chart_H, pts), est, None, Ke).numpy()
    return (pg, pe)

def geometry_residual(est: LensState, gt: LensState, template_K: np.ndarray, *, step: int=16, psf_size: int=21, centroid: bool=True, observed_r_max: Optional[float]=None, est_chart_H: Optional[np.ndarray]=None, template_K_est: Optional[np.ndarray]=None) -> dict[str, Any]:
    H, W = (gt.sensor.height_px, gt.sensor.width_px)
    ys = np.arange(step / 2.0, H, step)
    xs = np.arange(step / 2.0, W, step)
    yy, xx = np.meshgrid(ys, xs, indexing='ij')
    pts = np.stack([xx.ravel(), yy.ravel()], 1)
    pg, pe = _map_both(est, gt, pts, template_K, est_chart_H, template_K_est)
    Ke = template_K if template_K_est is None else template_K_est
    out: dict[str, Any] = {'pts': pts, 'grid_hw': (len(ys), len(xs))}
    d = pe - pg
    inside = (pg[..., 0] >= 0) & (pg[..., 0] <= W - 1) & (pg[..., 1] >= 0) & (pg[..., 1] <= H - 1)
    mag = np.hypot(d[..., 0], d[..., 1])
    out['chief'] = d
    out['inside'] = inside
    out['chief_rms'] = [float(np.sqrt(np.nanmean(np.where(inside[l], mag[l] ** 2, np.nan)))) for l in range(d.shape[0])]
    out['chief_max'] = [float(np.nanmax(np.where(inside[l], mag[l], np.nan))) for l in range(d.shape[0])]
    if centroid:
        cg = _centroid_offsets(gt, pts, template_K, psf_size).transpose(1, 0, 2)
        ce = _centroid_offsets(est, _apply_h(est_chart_H, pts), Ke, psf_size).transpose(1, 0, 2)
        dc = pe + ce - (pg + cg)
        mc = np.hypot(dc[..., 0], dc[..., 1])
        out['centroid'] = dc
        out['centroid_rms'] = [float(np.sqrt(np.nanmean(np.where(inside[l], mc[l] ** 2, np.nan)))) for l in range(dc.shape[0])]
        out['centroid_max'] = [float(np.nanmax(np.where(inside[l], mc[l], np.nan))) for l in range(dc.shape[0])]
        out['gt_centroid_shift_rms'] = [float(np.sqrt(np.mean((cg[l] ** 2).sum(-1)))) for l in range(cg.shape[0])]
        if observed_r_max is not None:
            cx, cy = ((W - 1) / 2.0, (H - 1) / 2.0)
            rp = np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) / gt.sensor.rho_max_px
            ok = inside & (rp <= observed_r_max + 0.02)[None]
            out['centroid_rms_observed'] = [float(np.sqrt(np.nanmean(np.where(ok[l], mc[l] ** 2, np.nan)))) for l in range(dc.shape[0])]
            out['centroid_max_observed'] = [float(np.nanmax(np.where(ok[l], mc[l], np.nan))) for l in range(dc.shape[0])]
    return out

def ri_error(est: LensState, gt: LensState, n: int=101) -> dict[str, Any]:
    r = np.linspace(0.0, 1.0, n)
    a, b = (np.asarray(est.ri(r)), np.asarray(gt.ri(r)))
    return {'r': r, 'est': a, 'gt': b, 'max_abs': float(np.abs(a - b).max()), 'rms': float(np.sqrt(((a - b) ** 2).mean())), 'corner_est': float(a[-1]), 'corner_gt': float(b[-1])}

def corner_errors(est: LensState, gt: LensState, template_K: np.ndarray, *, r_zone: float=CORNER_R, step: float=3.0, psf_size: int=21, est_chart_H: Optional[np.ndarray]=None, template_K_est: Optional[np.ndarray]=None) -> dict[str, Any]:
    H, W = (gt.sensor.height_px, gt.sensor.width_px)
    rho = float(gt.sensor.rho_max_px)
    cxi, cyi = ((W - 1) / 2.0, (H - 1) / 2.0)
    xs = np.arange(-0.12 * W, 1.12 * W, step)
    ys = np.arange(-0.12 * H, 1.12 * H, step)
    yy, xx = np.meshgrid(ys, xs, indexing='ij')
    pts = np.stack([xx.ravel(), yy.ravel()], 1)
    pts = pts[np.hypot(pts[:, 0] - cxi, pts[:, 1] - cyi) / rho >= r_zone - 0.15]
    pg, pe = _map_both(est, gt, pts, template_K, est_chart_H, template_K_est)
    Ke = template_K if template_K_est is None else template_K_est
    cg = _centroid_offsets(gt, pts, template_K, psf_size).transpose(1, 0, 2)
    ce = _centroid_offsets(est, _apply_h(est_chart_H, pts), Ke, psf_size).transpose(1, 0, 2)
    og, oe = (pg + cg, pe + ce)
    L = pg.shape[0]
    g = L // 2
    ins = (og[g, :, 0] >= 0) & (og[g, :, 0] <= W - 1) & (og[g, :, 1] >= 0) & (og[g, :, 1] <= H - 1)
    rs = np.hypot(og[g, :, 0] - cxi, og[g, :, 1] - cyi) / rho
    sel = ins & (rs >= r_zone)
    out: dict[str, Any] = {'r_zone': float(r_zone), 'n_points': int(sel.sum())}
    if sel.sum() == 0:
        return out
    dc = (oe - og)[:, sel]
    dh = (pe - pg)[:, sel]
    mc = np.hypot(dc[..., 0], dc[..., 1])
    mh = np.hypot(dh[..., 0], dh[..., 1])
    u = og[:, sel] - np.array([cxi, cyi])
    rr = np.hypot(u[..., 0], u[..., 1]).clip(1e-09)
    radial = (dc * u).sum(-1) / rr
    pct = 100.0 * radial / rr
    out.update(centroid_rms_px=np.sqrt((mc ** 2).mean(1)).tolist(), centroid_max_px=mc.max(1).tolist(), chief_rms_px=np.sqrt((mh ** 2).mean(1)).tolist(), chief_max_px=mh.max(1).tolist(), radial_err_pct=np.median(pct, 1).tolist(), radial_err_pct_maxabs=np.abs(pct).max(1).tolist())
    rs_sel = rs[sel]
    for lo_, hi_, key in ((r_zone, 0.95, 'inner'), (0.95, 1.0 + 1e-09, 'outer')):
        z = (rs_sel >= lo_) & (rs_sel < hi_)
        if z.any():
            out[f'centroid_rms_px_{key}'] = np.sqrt((mc[:, z] ** 2).mean(1)).tolist()
            out[f'centroid_max_px_{key}'] = mc[:, z].max(1).tolist()
    one = np.array([1.0])
    de = distortion_percent(one, np.asarray(est.distortion_k, dtype=np.float64)).numpy()[:, 0]
    dg = distortion_percent(one, np.asarray(gt.distortion_k, dtype=np.float64)).numpy()[:, 0]
    out['distortion_pct_err_r1'] = (de - dg).tolist()
    out['distortion_pct_gt_r1'] = dg.tolist()
    r = np.linspace(r_zone, 1.0, 41)
    a, b = (np.asarray(est.ri(r)), np.asarray(gt.ri(r)))
    out['ri_abs_err_r1'] = float(abs(a[-1] - b[-1]))
    out['ri_max_abs_err'] = float(np.abs(a - b).max())
    return out

def flat_field_response(est: LensState, gt: LensState, *, grid_hw: tuple[int, int]=(8, 10), psf_size: int=21, n_pupil: int=48, corner_r: float=CORNER_R) -> dict[str, Any]:
    import copy
    from lensrestore.engine.data.pairs import scene_frame
    H, W = (gt.sensor.height_px, gt.sensor.width_px)
    fr = scene_frame(gt, others=[est], psf_size=psf_size)
    level = 0.8
    scene = torch.full((1, gt.n_wavelengths) + tuple(fr.scene_hw), level, dtype=torch.float32)
    fm = ForwardModel(grid_hw=tuple(grid_hw), psf_size=psf_size, n_pupil=n_pupil)
    g = gt.n_wavelengths // 2
    gt0 = copy.deepcopy(gt)
    gt0.ri_coef = np.zeros(3)
    with torch.no_grad():
        fg, fe, mg = (fm(scene, s, scene_K=fr.scene_K_tensor(), mosaic=False)[0, g].double().numpy() / level for s in (gt, est, gt0))
    ratio = fe / np.maximum(fg, 1e-09)
    yy, xx = np.mgrid[0:H, 0:W]
    rr = np.hypot(xx - (W - 1) / 2.0, yy - (H - 1) / 2.0) / float(gt.sensor.rho_max_px)
    rel = ratio / float(ratio[rr < 0.1].mean()) - 1.0
    c = rr >= corner_r
    return {'rel_err_max': float(np.abs(rel).max()), 'rel_err_mean': float(np.abs(rel).mean()), 'corner_rel_err_max': float(np.abs(rel[c]).max()) if c.any() else float('nan'), 'corner_rel_err_mean': float(np.abs(rel[c]).mean()) if c.any() else float('nan'), 'gt_modulation_min': float(mg.min()), 'gt_modulation_max': float(mg.max()), 'grid_hw': list(grid_hw), 'psf_size': int(psf_size)}

def misalignment_error(est: LensState, gt: LensState) -> dict[str, float]:
    out = {k: float(getattr(est, k) - getattr(gt, k)) for k in ('tilt_x_deg', 'tilt_y_deg', 'rot_deg', 'shift_x_px', 'shift_y_px')}
    out['fx_rel_pct'] = 100.0 * (float(est.fx) / float(gt.fx) - 1.0)
    out['tilt_abs_deg'] = float(math.hypot(out['tilt_x_deg'], out['tilt_y_deg']))
    out['shift_abs_px'] = float(math.hypot(out['shift_x_px'], out['shift_y_px']))
    return out

def mtf_curves(state: LensState, *, psf_size: int=21, wl: Optional[int]=None, n_pupil: int=48, pad_to: int=64) -> dict[str, np.ndarray]:
    w = state.n_wavelengths // 2 if wl is None else int(wl)
    with torch.no_grad():
        ps = field_psfs(state, psf_size, n_pupil=n_pupil)[:, w].double()
    f, t, s = mtf_tangential_sagittal(ps, pad_to=pad_to)
    return {'freq': f, 'T': t.numpy(), 'S': s.numpy(), 'psf': ps.numpy()}

def mtf_errors(est: LensState, gt: LensState, *, psf_size: int=21, wl: Optional[int]=None, f_max: float=0.5) -> dict[str, Any]:
    ce, cg = (mtf_curves(est, psf_size=psf_size, wl=wl), mtf_curves(gt, psf_size=psf_size, wl=wl))
    f = cg['freq']
    keep = f <= f_max + 1e-09
    out: dict[str, Any] = {'freq': f, 'est': ce, 'gt': cg}
    for d in ('T', 'S'):
        m_g = np.array([mtf50(f, cg[d][i]) for i in range(len(gt.field_r))])
        m_e = np.array([mtf50(f, ce[d][i]) for i in range(len(gt.field_r))])
        out[f'mtf50_{d}_gt'], out[f'mtf50_{d}_est'] = (m_g, m_e)
        out[f'mtf50_{d}_rel_err'] = (m_e - m_g) / np.maximum(m_g, 1e-06)
        out[f'mtf_{d}_rms_err'] = np.sqrt(((ce[d] - cg[d])[:, keep] ** 2).mean(1))
    return out

def chi2_of_state(obs: torch.Tensor, scene: ChartScene, state: LensState, *, grid_hw=(8, 10), psf_size: int=21, n_pupil: int=48) -> float:
    fm = ForwardModel(grid_hw=grid_hw, psf_size=psf_size, n_pupil=n_pupil)
    o = obs.detach().float()
    with torch.no_grad():
        img = fm(scene.scene.float(), state, scene_K=scene.scene_K_tensor(), mosaic=False)
        w = 1.0 / noise_variance(median3(o), state.sensor)
        g = (w * img * o).sum((0, 2, 3)) / (w * img * img).sum((0, 2, 3)).clamp_min(1e-12)
        res = o - g[None, :, None, None] * img
        return float((w * res * res).mean())

def compare_states(est: LensState, gt: LensState, template_K: np.ndarray, *, psf_size: int=21, observed_r_max: Optional[float]=None, est_chart_H: Optional[np.ndarray]=None, template_K_est: Optional[np.ndarray]=None, corner_r: float=CORNER_R, coverage_min_weight: Optional[float]=None, flat: bool=True, flat_grid_hw: tuple[int, int]=(8, 10)) -> dict[str, Any]:
    z = zernike_errors(est, gt)
    g = geometry_residual(est, gt, template_K, psf_size=psf_size, observed_r_max=observed_r_max, est_chart_H=est_chart_H, template_K_est=template_K_est)
    ri = ri_error(est, gt)
    mis = misalignment_error(est, gt)
    mt = mtf_errors(est, gt, psf_size=psf_size)
    cn = corner_errors(est, gt, template_K, r_zone=corner_r, psf_size=psf_size, est_chart_H=est_chart_H, template_K_est=template_K_est)
    fr = np.asarray(gt.field_r, dtype=np.float64)
    observed = observed_nodes(fr, observed_r_max, min_weight=coverage_min_weight)
    w = gt.n_wavelengths // 2
    summary = {'zernike_rms_err_waves': z['rms_err_twin_resolved'][:, w].tolist(), 'zernike_rms_err_raw_waves': z['rms_err'][:, w].tolist(), 'zernike_gt_rms_waves': z['gt_rms'][:, w].tolist(), 'zernike_twin_used': z['twin_used'], 'zernike_rms_err_mean_observed': float(np.mean(z['rms_err_twin_resolved'][observed])), 'distortion_residual_chief_rms_px': g['chief_rms'], 'distortion_residual_chief_max_px': g['chief_max'], 'distortion_residual_centroid_rms_px': g.get('centroid_rms'), 'distortion_residual_centroid_max_px': g.get('centroid_max'), 'distortion_residual_centroid_rms_px_observed': g.get('centroid_rms_observed'), 'distortion_residual_centroid_max_px_observed': g.get('centroid_max_observed'), 'ri_max_abs_err': ri['max_abs'], 'ri_rms_err': ri['rms'], 'ri_corner_est': ri['corner_est'], 'ri_corner_gt': ri['corner_gt'], **{f'err_{k}': v for k, v in mis.items()}, 'mtf50_T_gt': mt['mtf50_T_gt'].tolist(), 'mtf50_T_est': mt['mtf50_T_est'].tolist(), 'mtf50_S_gt': mt['mtf50_S_gt'].tolist(), 'mtf50_S_est': mt['mtf50_S_est'].tolist(), 'mtf50_T_rel_err': mt['mtf50_T_rel_err'].tolist(), 'mtf50_S_rel_err': mt['mtf50_S_rel_err'].tolist(), 'mtf_T_rms_err': mt['mtf_T_rms_err'].tolist(), 'mtf_S_rms_err': mt['mtf_S_rms_err'].tolist(), 'mtf50_abs_rel_err_mean_observed': float(np.mean(np.abs(np.concatenate([mt['mtf50_T_rel_err'][observed], mt['mtf50_S_rel_err'][observed]])))), 'mtf_rms_err_mean_observed': float(np.mean(np.concatenate([mt['mtf_T_rms_err'][observed], mt['mtf_S_rms_err'][observed]]))), 'field_observed': observed.tolist(), 'corner_r_zone': cn.get('r_zone'), 'corner_n_points': cn.get('n_points'), 'corner_geom_centroid_rms_px': cn.get('centroid_rms_px'), 'corner_geom_centroid_max_px': cn.get('centroid_max_px'), 'corner_geom_chief_rms_px': cn.get('chief_rms_px'), 'corner_geom_centroid_rms_px_r090_095': cn.get('centroid_rms_px_inner'), 'corner_geom_centroid_rms_px_r095_100': cn.get('centroid_rms_px_outer'), 'corner_radial_err_pct': cn.get('radial_err_pct'), 'corner_radial_err_pct_maxabs': cn.get('radial_err_pct_maxabs'), 'corner_distortion_pct_err_r1': cn.get('distortion_pct_err_r1'), 'corner_distortion_pct_gt_r1': cn.get('distortion_pct_gt_r1'), 'corner_ri_abs_err_r1': cn.get('ri_abs_err_r1'), 'corner_ri_max_abs_err': cn.get('ri_max_abs_err'), 'zernike_axis_m_nonzero_max_abs_est': float(_axis_nonzero_m(est)), 'zernike_axis_m_nonzero_max_abs_gt': float(_axis_nonzero_m(gt))}
    ff = None
    if flat:
        ff = flat_field_response(est, gt, grid_hw=flat_grid_hw, psf_size=psf_size, corner_r=corner_r)
        summary.update(flat_obs_rel_err_max=ff['rel_err_max'], flat_obs_rel_err_mean=ff['rel_err_mean'], flat_obs_corner_rel_err_max=ff['corner_rel_err_max'], flat_obs_corner_rel_err_mean=ff['corner_rel_err_mean'], flat_gt_modulation_range=[ff['gt_modulation_min'], ff['gt_modulation_max']])
    return {'summary': summary, 'zernike': z, 'geometry': g, 'ri': ri, 'misalignment': mis, 'mtf': mt, 'corner': cn, 'flat': ff}

def _axis_nonzero_m(state: LensState) -> float:
    from lensrestore.engine.estimation.common import azimuthal_order
    fr = np.asarray(state.field_r, dtype=np.float64)
    ax = fr <= 1e-06
    if not ax.any():
        return 0.0
    js = [j for j in range(np.asarray(state.zernike).shape[-1]) if azimuthal_order(j) != 0]
    return float(np.abs(np.asarray(state.zernike)[ax][..., js]).max())
