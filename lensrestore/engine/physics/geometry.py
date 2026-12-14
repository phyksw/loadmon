from __future__ import annotations
import math
from typing import Optional, Union
import numpy as np
import torch
import torch.nn.functional as F
from torch import Tensor
from lensrestore.engine.core.lens_state import LensState
from lensrestore.engine.physics.params import ParamsLike, dtype_for, intrinsics, resolve, scene_intrinsics

def pixel_grid(h: int, w: int, *, device=None, dtype: torch.dtype=torch.float32) -> Tensor:
    ys = torch.arange(h, device=device, dtype=dtype)
    xs = torch.arange(w, device=device, dtype=dtype)
    yy, xx = torch.meshgrid(ys, xs, indexing='ij')
    return torch.stack([xx, yy], -1)

def apply_homography(Hm: Tensor, xy: Tensor) -> Tensor:
    Hm = Hm.to(xy.dtype)
    x, y = (xy[..., 0], xy[..., 1])
    X = Hm[0, 0] * x + Hm[0, 1] * y + Hm[0, 2]
    Y = Hm[1, 0] * x + Hm[1, 1] * y + Hm[1, 2]
    Z = Hm[2, 0] * x + Hm[2, 1] * y + Hm[2, 2]
    return torch.stack([X / Z, Y / Z], -1)

def warp(img: Tensor, xy: Tensor, *, padding_mode: str='border', mode: str='bilinear') -> Tensor:
    B, C, Hin, Win = img.shape
    xy = xy.to(img.dtype)
    gx = 2.0 * xy[..., 0] / max(Win - 1, 1) - 1.0
    gy = 2.0 * xy[..., 1] / max(Hin - 1, 1) - 1.0
    grid = torch.stack([gx, gy], -1)
    if grid.dim() == 3:
        grid = grid[None]
    if grid.shape[0] == 1:
        return F.grid_sample(img, grid.expand(B, -1, -1, -1), mode=mode, padding_mode=padding_mode, align_corners=True)
    if grid.shape[0] != C:
        raise ValueError(f'per-channel grid has {grid.shape[0]} channels, image has {C}')
    out = F.grid_sample(img.transpose(0, 1), grid, mode=mode, padding_mode=padding_mode, align_corners=True)
    return out.transpose(0, 1)

def _k_terms(k: Tensor, ndim: int):
    if k.dim() == 1:
        k = k[None]
    shape = (k.shape[0],) + (1,) * ndim
    return (k[:, 0].reshape(shape), k[:, 1].reshape(shape), k[:, 2].reshape(shape))

def distort_normalized(x: Tensor, y: Tensor, k1, k2, k3, p1, p2) -> tuple[Tensor, Tensor]:
    r2 = x * x + y * y
    f = 1.0 + r2 * (k1 + r2 * (k2 + r2 * k3))
    xd = x * f + 2.0 * p1 * x * y + p2 * (r2 + 2.0 * x * x)
    yd = y * f + p1 * (r2 + 2.0 * y * y) + 2.0 * p2 * x * y
    return (xd, yd)

def _jacobian(x, y, k1, k2, k3, p1, p2):
    r2 = x * x + y * y
    f = 1.0 + r2 * (k1 + r2 * (k2 + r2 * k3))
    fp = k1 + r2 * (2.0 * k2 + 3.0 * k3 * r2)
    a = f + 2.0 * x * x * fp + 2.0 * p1 * y + 6.0 * p2 * x
    b = 2.0 * x * y * fp + 2.0 * p1 * x + 2.0 * p2 * y
    d = f + 2.0 * y * y * fp + 6.0 * p1 * y + 2.0 * p2 * x
    return (a, b, b, d)

def undistort_normalized(xd: Tensor, yd: Tensor, k1, k2, k3, p1, p2, n_iter: int=8) -> tuple[Tensor, Tensor]:

    def det_safe(a, b, c, d):
        det = a * d - b * c
        return torch.where(det.abs() < 1e-08, torch.full_like(det, 1e-08), det)
    kd = [t.detach() if torch.is_tensor(t) else t for t in (k1, k2, k3, p1, p2)]
    with torch.no_grad():
        tx, ty = (xd.detach(), yd.detach())
        r2 = tx * tx + ty * ty
        f0 = 1.0 + r2 * (kd[0] + r2 * (kd[1] + r2 * kd[2]))
        f0 = torch.where(f0.abs() < 0.1, torch.full_like(f0, 0.1), f0)
        x, y = (tx / f0, ty / f0)
        for _ in range(n_iter):
            ex, ey = distort_normalized(x, y, *kd)
            ex, ey = (ex - tx, ey - ty)
            a, b, c, d = _jacobian(x, y, *kd)
            det = det_safe(a, b, c, d)
            x = (x - (d * ex - b * ey) / det).clamp(-4.0, 4.0)
            y = (y - (-c * ex + a * ey) / det).clamp(-4.0, 4.0)
    x0, y0 = (x.detach(), y.detach())
    ex, ey = distort_normalized(x0, y0, k1, k2, k3, p1, p2)
    ex, ey = (ex - xd, ey - yd)
    a, b, c, d = _jacobian(x0, y0, *kd)
    det = det_safe(a, b, c, d)
    return (x0 - (d * ex - b * ey) / det, y0 - (-c * ex + a * ey) / det)

def _norm_frame(p: dict, state: LensState):
    rho = float(state.sensor.rho_max_px)
    return (p['cx'], p['cy'], rho)

def distort_points(xy: Tensor, params: ParamsLike, state: Optional[LensState]=None, *, wl: Optional[int]=None) -> Tensor:
    p, st = resolve(params, state, device=xy.device, dtype=dtype_for(params, xy))
    cx, cy, rho = _norm_frame(p, st)
    k = p['distortion_k'] if wl is None else p['distortion_k'][wl:wl + 1]
    nd = xy.dim() - 1
    k1, k2, k3 = _k_terms(k, nd)
    x = ((xy[..., 0] - cx) / rho)[None]
    y = ((xy[..., 1] - cy) / rho)[None]
    xd, yd = distort_normalized(x, y, k1, k2, k3, p['tangential_p'][0], p['tangential_p'][1])
    out = torch.stack([cx + rho * xd, cy + rho * yd], -1)
    return out[0] if wl is not None else out

def undistort_points(xy: Tensor, params: ParamsLike, state: Optional[LensState]=None, *, wl: Optional[int]=None, n_iter: int=8) -> Tensor:
    p, st = resolve(params, state, device=xy.device, dtype=dtype_for(params, xy))
    cx, cy, rho = _norm_frame(p, st)
    k = p['distortion_k'] if wl is None else p['distortion_k'][wl:wl + 1]
    nd = xy.dim() - 1
    k1, k2, k3 = _k_terms(k, nd)
    L = k1.shape[0]
    x = ((xy[..., 0] - cx) / rho)[None].expand((L,) + xy.shape[:-1])
    y = ((xy[..., 1] - cy) / rho)[None].expand((L,) + xy.shape[:-1])
    xi, yi = undistort_normalized(x, y, k1, k2, k3, p['tangential_p'][0], p['tangential_p'][1], n_iter)
    out = torch.stack([cx + rho * xi, cy + rho * yi], -1)
    return out[0] if wl is not None else out

def distortion_percent(r: Union[float, Tensor, np.ndarray], distortion_k) -> Tensor:
    k = torch.as_tensor(np.asarray(distortion_k, dtype=np.float64)) if not torch.is_tensor(distortion_k) else distortion_k
    r = torch.as_tensor(r, dtype=k.dtype, device=k.device)
    k1, k2, k3 = _k_terms(k, r.dim())
    r2 = r * r
    return 100.0 * r2 * (k1 + r2 * (k2 + r2 * k3))

def rotation_matrix(tilt_x_deg: Tensor, tilt_y_deg: Tensor, rot_deg: Tensor) -> Tensor:
    a, b, c = (torch.deg2rad(torch.as_tensor(t)) for t in (tilt_x_deg, tilt_y_deg, rot_deg))
    o, z = (torch.ones_like(a), torch.zeros_like(a))
    ca, sa, cb, sb, cc, sc = (torch.cos(a), torch.sin(a), torch.cos(b), torch.sin(b), torch.cos(c), torch.sin(c))
    Rx = torch.stack([torch.stack([o, z, z]), torch.stack([z, ca, -sa]), torch.stack([z, sa, ca])])
    Ry = torch.stack([torch.stack([cb, z, sb]), torch.stack([z, o, z]), torch.stack([-sb, z, cb])])
    Rz = torch.stack([torch.stack([cc, -sc, z]), torch.stack([sc, cc, z]), torch.stack([z, z, o])])
    return Rz @ Ry @ Rx

def sensor_homography(params: ParamsLike, state: Optional[LensState]=None, *, recenter: bool=True) -> Tensor:
    p, _ = resolve(params, state)
    K = intrinsics(p)
    Kinv = torch.linalg.inv(K)
    M = rotation_matrix(p['tilt_x_deg'], p['tilt_y_deg'], p['rot_deg']).to(K.dtype)
    if recenter:
        z, o = (torch.zeros_like(M[2, 2]), torch.ones_like(M[2, 2]))
        A = torch.stack([torch.stack([M[2, 2], z, -M[0, 2]]), torch.stack([z, M[2, 2], -M[1, 2]]), torch.stack([z, z, o])])
        Hm = K @ A @ M @ Kinv
    else:
        Hm = K @ M @ Kinv
    sx, sy = (p['shift_x_px'], p['shift_y_px'])
    z, o = (torch.zeros_like(sx), torch.ones_like(sx))
    T = torch.stack([torch.stack([o, z, sx]), torch.stack([z, o, sy]), torch.stack([z, z, o])]).to(K.dtype)
    Hm = T @ Hm
    return Hm / Hm[2, 2]

def sensor_defocus_um(params: ParamsLike, state: Optional[LensState], dx_px: Tensor, dy_px: Tensor) -> Tensor:
    p, st = resolve(params, state)
    M = rotation_matrix(p['tilt_x_deg'], p['tilt_y_deg'], p['rot_deg'])
    pitch = float(st.sensor.pixel_pitch_um)
    return -(M[2, 0] * dx_px + M[2, 1] * dy_px) * pitch / M[2, 2]

def sensor_to_scene_coords(params: ParamsLike, state: Optional[LensState]=None, *, out_hw: Optional[tuple[int, int]]=None, scene_hw: Optional[tuple[int, int]]=None, scene_K: Optional[Tensor]=None, misalign: bool=True, distortion: bool=True, n_iter: int=8, device=None, dtype: Optional[torch.dtype]=None) -> tuple[Tensor, Tensor]:
    p, st = resolve(params, state, device=device, dtype=dtype)
    dev, dt = (p['fx'].device, p['fx'].dtype)
    H, W = out_hw or (st.sensor.height_px, st.sensor.width_px)
    ps = pixel_grid(H, W, device=dev, dtype=dt)
    pr = apply_homography(torch.linalg.inv(sensor_homography(p, st)), ps) if misalign else ps
    if distortion:
        pi = undistort_points(pr, p, st, n_iter=n_iter)
    else:
        pi = pr[None]
    return (ideal_to_scene(pi, p, st, scene_hw=scene_hw, scene_K=scene_K), pr)

def ideal_to_scene(pi: Tensor, params: ParamsLike, state: Optional[LensState]=None, *, scene_hw: Optional[tuple[int, int]]=None, scene_K: Optional[Tensor]=None) -> Tensor:
    p, st = resolve(params, state, device=pi.device, dtype=dtype_for(params, pi))
    if scene_K is None:
        if scene_hw is None:
            return pi
        my = (scene_hw[0] - st.sensor.height_px) / 2.0
        mx = (scene_hw[1] - st.sensor.width_px) / 2.0
        if mx == 0 and my == 0:
            return pi
        return pi + torch.tensor([mx, my], dtype=pi.dtype, device=pi.device)
    T = scene_intrinsics(p, st, scene_hw, scene_K) @ torch.linalg.inv(intrinsics(p))
    return apply_homography(T, pi)

def scene_to_ideal(q: Tensor, params: ParamsLike, state: Optional[LensState]=None, *, scene_hw: Optional[tuple[int, int]]=None, scene_K: Optional[Tensor]=None) -> Tensor:
    p, st = resolve(params, state, device=q.device, dtype=dtype_for(params, q))
    if scene_K is None:
        if scene_hw is None:
            return q
        my = (scene_hw[0] - st.sensor.height_px) / 2.0
        mx = (scene_hw[1] - st.sensor.width_px) / 2.0
        if mx == 0 and my == 0:
            return q
        return q - torch.tensor([mx, my], dtype=q.dtype, device=q.device)
    T = intrinsics(p) @ torch.linalg.inv(scene_intrinsics(p, st, scene_hw, scene_K))
    return apply_homography(T, q)

def apply_distortion(img: Tensor, params: ParamsLike, state: Optional[LensState]=None, *, misalign: bool=False, scene_K: Optional[Tensor]=None, out_hw: Optional[tuple[int, int]]=None, padding_mode: str='border', mode: str='bilinear', n_iter: int=8) -> Tensor:
    p, st = resolve(params, state, device=img.device, dtype=dtype_for(params, img))
    q, _ = sensor_to_scene_coords(p, st, out_hw=out_hw, scene_hw=tuple(img.shape[-2:]), scene_K=scene_K, misalign=misalign, n_iter=n_iter)
    return warp(img, q, padding_mode=padding_mode, mode=mode)

def undistort(img: Tensor, params: ParamsLike, state: Optional[LensState]=None, *, out_K: Optional[Tensor]=None, out_hw: Optional[tuple[int, int]]=None, misaligned_input: bool=False, padding_mode: str='border', mode: str='bilinear') -> Tensor:
    p, st = resolve(params, state, device=img.device, dtype=dtype_for(params, img))
    dev, dt = (p['fx'].device, p['fx'].dtype)
    H, W = out_hw or (st.sensor.height_px, st.sensor.width_px)
    q = pixel_grid(H, W, device=dev, dtype=dt)
    pi = apply_homography(intrinsics(p) @ torch.linalg.inv(torch.as_tensor(out_K, dtype=dt, device=dev)), q) if out_K is not None else q
    pr = distort_points(pi, p, st)
    if misaligned_input:
        pr = apply_homography(sensor_homography(p, st), pr)
    return warp(img, pr, padding_mode=padding_mode, mode=mode)

def apply_sensor_misalignment(img: Tensor, params: ParamsLike, state: Optional[LensState]=None, *, inverse: bool=False, padding_mode: str='border', mode: str='bilinear') -> Tensor:
    p, st = resolve(params, state, device=img.device, dtype=dtype_for(params, img))
    H, W = img.shape[-2:]
    Hm = sensor_homography(p, st)
    xy = pixel_grid(H, W, device=img.device, dtype=p['fx'].dtype)
    src = apply_homography(Hm if inverse else torch.linalg.inv(Hm), xy)
    return warp(img, src, padding_mode=padding_mode, mode=mode)

def remap_coords(src: ParamsLike, dst: ParamsLike, *, src_state: Optional[LensState]=None, dst_state: Optional[LensState]=None, out_hw: Optional[tuple[int, int]]=None, misalign: bool=True, n_iter: int=8, device=None, dtype: Optional[torch.dtype]=None) -> tuple[Tensor, Tensor, Tensor]:
    ps_, s_st = resolve(src, src_state, device=device, dtype=dtype)
    pd_, d_st = resolve(dst, dst_state, device=ps_['fx'].device, dtype=ps_['fx'].dtype)
    if s_st.n_wavelengths != d_st.n_wavelengths:
        raise ValueError('src and dst must use the same number of wavelengths')
    dev, dt = (ps_['fx'].device, ps_['fx'].dtype)
    H, W = out_hw or (d_st.sensor.height_px, d_st.sensor.width_px)
    pt = pixel_grid(H, W, device=dev, dtype=dt)
    prt = apply_homography(torch.linalg.inv(sensor_homography(pd_, d_st)), pt) if misalign else pt
    pit = undistort_points(prt, pd_, d_st, n_iter=n_iter)
    pis = apply_homography(intrinsics(ps_) @ torch.linalg.inv(intrinsics(pd_)), pit)
    cx, cy, rho = _norm_frame(ps_, s_st)
    k1, k2, k3 = _k_terms(ps_['distortion_k'], 2)
    xd, yd = distort_normalized((pis[..., 0] - cx) / rho, (pis[..., 1] - cy) / rho, k1, k2, k3, ps_['tangential_p'][0], ps_['tangential_p'][1])
    prs = torch.stack([cx + rho * xd, cy + rho * yd], -1)
    pss = apply_homography(sensor_homography(ps_, s_st), prs) if misalign else prs
    return (pss, prt, prs)

def remap_distortion(img: Tensor, src: ParamsLike, dst: ParamsLike, *, src_state: Optional[LensState]=None, dst_state: Optional[LensState]=None, misalign: bool=True, out_hw: Optional[tuple[int, int]]=None, padding_mode: str='border', mode: str='bilinear') -> Tensor:
    pss, _, _ = remap_coords(src, dst, src_state=src_state, dst_state=dst_state, out_hw=out_hw, misalign=misalign, device=img.device, dtype=dtype_for(src, img))
    return warp(img, pss, padding_mode=padding_mode, mode=mode)
