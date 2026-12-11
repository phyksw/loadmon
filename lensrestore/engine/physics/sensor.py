from __future__ import annotations
from typing import Optional, Union
import torch
import torch.nn.functional as F
from torch import Tensor
from lensrestore.engine.core.lens_state import LensState, SensorSpec
_CH = {'R': 0, 'G': 1, 'B': 2}
CFA_PATTERNS = ('RGGB', 'BGGR', 'GRBG', 'GBRG')

def _sensor_of(sensor: Union[SensorSpec, LensState, None]) -> Optional[SensorSpec]:
    if isinstance(sensor, LensState):
        return sensor.sensor
    return sensor

def add_noise(img: Tensor, sensor: Union[SensorSpec, LensState, None]=None, *, read_noise: Optional[float]=None, shot_noise_gain: Optional[float]=None, generator: Optional[torch.Generator]=None, mode: str='gaussian', clip: bool=False) -> Tensor:
    sen = _sensor_of(sensor)
    rn = read_noise if read_noise is not None else sen.read_noise if sen is not None else 0.0
    g = shot_noise_gain if shot_noise_gain is not None else sen.shot_noise_gain if sen is not None else 0.0
    gen_dev = generator.device if generator is not None else img.device

    def randn():
        return torch.randn(img.shape, generator=generator, device=gen_dev, dtype=img.dtype).to(img.device)
    if mode == 'gaussian':
        var = g * img.clamp_min(0.0) + rn ** 2
        out = img + torch.sqrt(var) * randn()
    elif mode == 'poisson':
        if g > 0:
            lam = (img.detach().clamp_min(0.0) / g).to(gen_dev)
            shot = torch.poisson(lam, generator=generator).to(img.device, img.dtype) * g
            out = img + (shot - img.detach())
        else:
            out = img
        out = out + rn * randn()
    else:
        raise ValueError(f'unknown noise mode {mode!r}')
    return out.clamp(0.0, 1.0) if clip else out

def cfa_masks(cfa: str, h: int, w: int, *, device=None, dtype: torch.dtype=torch.float32) -> Tensor:
    cfa = cfa.upper()
    if cfa not in CFA_PATTERNS:
        raise ValueError(f'unsupported CFA {cfa!r}; use one of {CFA_PATTERNS}')
    m = torch.zeros(1, 3, h, w, device=device, dtype=dtype)
    for i, ch in enumerate(cfa):
        dy, dx = divmod(i, 2)
        m[0, _CH[ch], dy::2, dx::2] = 1.0
    return m

def mosaic(img: Tensor, cfa: str) -> Tensor:
    if img.shape[1] != 3:
        raise ValueError('mosaic needs a 3-channel RGB image')
    m = cfa_masks(cfa, img.shape[-2], img.shape[-1], device=img.device, dtype=img.dtype)
    return (img * m).sum(1, keepdim=True)

def demosaic_bilinear(raw: Tensor, cfa: str) -> Tensor:
    if raw.dim() == 3:
        raw = raw[:, None]
    B, _, H, W = raw.shape
    m = cfa_masks(cfa, H, W, device=raw.device, dtype=raw.dtype)
    k_rb = torch.tensor([[1.0, 2.0, 1.0], [2.0, 4.0, 2.0], [1.0, 2.0, 1.0]], dtype=raw.dtype, device=raw.device) / 4.0
    k_g = torch.tensor([[0.0, 1.0, 0.0], [1.0, 4.0, 1.0], [0.0, 1.0, 0.0]], dtype=raw.dtype, device=raw.device) / 4.0
    ker = torch.stack([k_rb, k_g, k_rb])[:, None]
    num = F.conv2d(raw * m, ker, padding=1, groups=3)
    den = F.conv2d(m.expand(B, -1, -1, -1), ker, padding=1, groups=3)
    return num / den.clamp_min(1e-08)
