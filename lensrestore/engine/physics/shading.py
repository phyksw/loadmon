from __future__ import annotations
from typing import Optional
import torch
from torch import Tensor
from lensrestore.engine.core.lens_state import LensState
from lensrestore.engine.physics.geometry import apply_homography, pixel_grid, remap_coords, sensor_homography
from lensrestore.engine.physics.params import ParamsLike, dtype_for, resolve
RI_MIN = 0.001

def ri_curve(r2: Tensor, ri_coef: Tensor, min_value: float=RI_MIN) -> Tensor:
    a1, a2, a3 = (ri_coef[0], ri_coef[1], ri_coef[2])
    return (1.0 + r2 * (a1 + r2 * (a2 + r2 * a3))).clamp_min(min_value)

def ri_from_lens_coords(lens_xy: Tensor, params: ParamsLike, state: Optional[LensState]=None) -> Tensor:
    p, st = resolve(params, state, device=lens_xy.device, dtype=dtype_for(params, lens_xy))
    rho = float(st.sensor.rho_max_px)
    r2 = ((lens_xy[..., 0] - p['cx']) ** 2 + (lens_xy[..., 1] - p['cy']) ** 2) / rho ** 2
    return ri_curve(r2, p['ri_coef'])

def ri_map(params: ParamsLike, state: Optional[LensState]=None, *, hw: Optional[tuple[int, int]]=None, sensor_frame: bool=False, device=None, dtype: Optional[torch.dtype]=None) -> Tensor:
    p, st = resolve(params, state, device=device, dtype=dtype)
    H, W = hw or (st.sensor.height_px, st.sensor.width_px)
    xy = pixel_grid(H, W, device=p['fx'].device, dtype=p['fx'].dtype)
    if sensor_frame:
        xy = apply_homography(torch.linalg.inv(sensor_homography(p, st)), xy)
    return ri_from_lens_coords(xy, p, st)[None, None]

def apply_ri(img: Tensor, params: ParamsLike, state: Optional[LensState]=None, *, sensor_frame: bool=False) -> Tensor:
    return img * ri_map(params, state, hw=tuple(img.shape[-2:]), sensor_frame=sensor_frame, device=img.device, dtype=dtype_for(params, img)).to(img.dtype)

def ri_ratio_gain(src: ParamsLike, dst: ParamsLike, *, src_state: Optional[LensState]=None, dst_state: Optional[LensState]=None, remap: bool=True, misalign: bool=True, out_hw: Optional[tuple[int, int]]=None, max_gain: float=4.0, min_gain: float=0.0, device=None, dtype: Optional[torch.dtype]=None) -> Tensor:
    if remap:
        ps_, s_st = resolve(src, src_state, device=device, dtype=dtype)
        pd_, d_st = resolve(dst, dst_state, device=ps_['fx'].device, dtype=ps_['fx'].dtype)
        _, prt, prs = remap_coords(ps_, pd_, src_state=s_st, dst_state=d_st, out_hw=out_hw, misalign=misalign)
        ri_t = ri_from_lens_coords(prt, pd_, d_st)
        ri_s = ri_from_lens_coords(prs, ps_, s_st)
        gain = (ri_t[None] / ri_s)[None]
    else:
        ps_, s_st = resolve(src, src_state, device=device, dtype=dtype)
        pd_, d_st = resolve(dst, dst_state, device=ps_['fx'].device, dtype=ps_['fx'].dtype)
        hw = out_hw or (d_st.sensor.height_px, d_st.sensor.width_px)
        gain = ri_map(pd_, d_st, hw=hw, sensor_frame=misalign) / ri_map(ps_, s_st, hw=hw, sensor_frame=misalign)
    return gain.clamp(min_gain, max_gain)
