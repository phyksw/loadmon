from __future__ import annotations
import copy
from collections.abc import Iterable, Mapping
from typing import Optional, Union
import numpy as np
import torch
from torch import Tensor
from lensrestore.engine.core.lens_state import LensState, SensorSpec
PARAM_KEYS: tuple[str, ...] = ('zernike', 'distortion_k', 'ri_coef', 'tangential_p', 'tilt_x_deg', 'tilt_y_deg', 'rot_deg', 'shift_x_px', 'shift_y_px', 'fx', 'fy', 'cx', 'cy')
SCALAR_KEYS: frozenset[str] = frozenset({'tilt_x_deg', 'tilt_y_deg', 'rot_deg', 'shift_x_px', 'shift_y_px', 'fx', 'fy', 'cx', 'cy'})
OPTIONAL_PARAM_KEYS: tuple[str, ...] = ('pupil_scale_xy',)
ParamDict = dict[str, Tensor]
ParamsLike = Union[ParamDict, Mapping, LensState, None]

def _optional_default(state: LensState, key: str) -> np.ndarray:
    if key == 'pupil_scale_xy':
        return np.ones((state.n_fields, state.n_wavelengths, 2))
    raise KeyError(key)

def to_params(state: LensState, device: Union[str, torch.device]='cpu', requires_grad: Union[bool, Iterable[str]]=False, *, dtype: torch.dtype=torch.float32) -> ParamDict:
    if isinstance(requires_grad, bool):
        grad_keys = set(PARAM_KEYS) | set(OPTIONAL_PARAM_KEYS) if requires_grad else set()
        create = set()
    else:
        grad_keys = set(requires_grad)
        unknown = grad_keys - set(PARAM_KEYS) - set(OPTIONAL_PARAM_KEYS)
        if unknown:
            raise KeyError(f'unknown parameter keys: {sorted(unknown)}')
        create = grad_keys & set(OPTIONAL_PARAM_KEYS)
    out: ParamDict = {}
    for k in PARAM_KEYS:
        v = getattr(state, k)
        t = torch.as_tensor(np.asarray(v, dtype=np.float64), dtype=dtype, device=device).clone()
        if k in grad_keys:
            t.requires_grad_(True)
        out[k] = t
    for k in OPTIONAL_PARAM_KEYS:
        v = getattr(state, k, None)
        if v is None and k in create:
            v = _optional_default(state, k)
        if v is None:
            continue
        t = torch.as_tensor(np.asarray(v, dtype=np.float64), dtype=dtype, device=device).clone()
        if k in grad_keys:
            t.requires_grad_(True)
        out[k] = t
    return out

def from_params(params: Mapping[str, Tensor], template: LensState) -> LensState:
    st = copy.deepcopy(template)
    for k, v in params.items():
        if v is None:
            continue
        if k in OPTIONAL_PARAM_KEYS:
            arr = v.detach().to('cpu', torch.float64).numpy() if torch.is_tensor(v) else np.asarray(v, dtype=np.float64)
            want = (template.n_fields, template.n_wavelengths, 2)
            if arr.shape != want:
                raise ValueError(f'{k}: shape {arr.shape} != {want}')
            if not np.all(arr > 0):
                raise ValueError(f'{k} must be > 0')
            setattr(st, k, np.array(arr, dtype=np.float64, copy=True))
            continue
        if k not in PARAM_KEYS:
            continue
        arr = v.detach().to('cpu', torch.float64).numpy() if torch.is_tensor(v) else np.asarray(v, dtype=np.float64)
        if k in SCALAR_KEYS:
            setattr(st, k, float(np.asarray(arr).reshape(())))
        else:
            ref = np.asarray(getattr(template, k))
            if arr.shape != ref.shape:
                raise ValueError(f'{k}: shape {arr.shape} != template {ref.shape}')
            setattr(st, k, np.array(arr, dtype=np.float64, copy=True))
    return st

def resolve(params_or_state: ParamsLike, state: Optional[LensState]=None, *, device: Optional[Union[str, torch.device]]=None, dtype: Optional[torch.dtype]=None) -> tuple[ParamDict, LensState]:
    if isinstance(params_or_state, LensState):
        st = params_or_state
        return (to_params(st, device or 'cpu', dtype=dtype or torch.float32), st)
    if params_or_state is None:
        if state is None:
            raise ValueError('either params or state must be given')
        return (to_params(state, device or 'cpu', dtype=dtype or torch.float32), state)
    if not isinstance(params_or_state, Mapping):
        raise TypeError(f'params must be a dict or LensState, got {type(params_or_state)}')
    if state is None:
        raise ValueError('a LensState `state` (constants) is required when params is a dict')
    p = dict(params_or_state)
    ref = next((v for v in p.values() if torch.is_tensor(v) and v.is_floating_point()), None)
    dev = torch.device(device) if device is not None else ref.device if ref is not None else torch.device('cpu')
    dt = dtype or (ref.dtype if ref is not None else torch.float32)
    full: ParamDict = {}
    for k in PARAM_KEYS:
        v = p.get(k)
        if v is None:
            full[k] = torch.as_tensor(np.asarray(getattr(state, k), dtype=np.float64), dtype=dt, device=dev)
        else:
            v = v if torch.is_tensor(v) else torch.as_tensor(np.asarray(v, dtype=np.float64))
            if v.device != dev or v.dtype != dt:
                v = v.to(device=dev, dtype=dt)
            full[k] = v
    for k in OPTIONAL_PARAM_KEYS:
        v = p.get(k)
        if v is None:
            sv = getattr(state, k, None)
            if sv is not None:
                full[k] = torch.as_tensor(np.asarray(sv, dtype=np.float64), dtype=dt, device=dev)
        else:
            v = v if torch.is_tensor(v) else torch.as_tensor(np.asarray(v, dtype=np.float64))
            if v.device != dev or v.dtype != dt:
                v = v.to(device=dev, dtype=dt)
            full[k] = v
    return (full, state)

def dtype_for(params_or_state: ParamsLike, like: Optional[Tensor]) -> Optional[torch.dtype]:
    if like is None or not torch.is_tensor(like) or (not like.is_floating_point()):
        return None
    return like.dtype if params_or_state is None or isinstance(params_or_state, LensState) else None

def detach_params(params: Mapping[str, Tensor]) -> ParamDict:
    return {k: v.detach().clone() if torch.is_tensor(v) else v for k, v in params.items()}

def intrinsics(params: Mapping[str, Tensor]) -> Tensor:
    fx, fy, cx, cy = (params['fx'], params['fy'], params['cx'], params['cy'])
    z, o = (torch.zeros_like(fx), torch.ones_like(fx))
    return torch.stack([torch.stack([fx, z, cx]), torch.stack([z, fy, cy]), torch.stack([z, z, o])])

def scene_intrinsics(params: Mapping[str, Tensor], state: LensState, image_hw: Optional[tuple[int, int]]=None, scene_K: Optional[Union[Tensor, np.ndarray]]=None) -> Tensor:
    K = intrinsics(params)
    if scene_K is not None:
        return torch.as_tensor(scene_K, dtype=K.dtype, device=K.device).reshape(3, 3)
    if image_hw is None:
        return K
    H, W = (state.sensor.height_px, state.sensor.width_px)
    my, mx = ((image_hw[0] - H) / 2.0, (image_hw[1] - W) / 2.0)
    if mx == 0 and my == 0:
        return K
    off = torch.zeros(3, 3, dtype=K.dtype, device=K.device)
    off[0, 2], off[1, 2] = (mx, my)
    return K + off

def rescale_state(state: LensState, width_px: int, height_px: int, *, name: Optional[str]=None) -> LensState:
    sx = state.sensor.width_px / float(width_px)
    sy = state.sensor.height_px / float(height_px)
    if abs(sx - sy) > 0.001 * max(sx, sy):
        raise ValueError(f'aspect ratio change not supported (sx={sx:.4f}, sy={sy:.4f})')
    s = sx
    st = copy.deepcopy(state)
    sen = copy.deepcopy(state.sensor)
    st.sensor = SensorSpec(width_px=int(width_px), height_px=int(height_px), pixel_pitch_um=sen.pixel_pitch_um * s, cfa=sen.cfa, read_noise=sen.read_noise, shot_noise_gain=sen.shot_noise_gain)
    st.fx, st.fy = (state.fx / s, state.fy / s)
    st.cx, st.cy = ((state.cx + 0.5) / s - 0.5, (state.cy + 0.5) / s - 0.5)
    st.shift_x_px, st.shift_y_px = (state.shift_x_px / s, state.shift_y_px / s)
    if name is not None:
        st.name = name
    return st
