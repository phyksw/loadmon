from __future__ import annotations
import hashlib
from collections import OrderedDict
from typing import Optional, Union
import numpy as np
import torch
from torch import Tensor, nn
from lensrestore.engine.core.lens_state import LensState
from lensrestore.engine.physics.conv import sv_convolve
from lensrestore.engine.physics.geometry import sensor_to_scene_coords, warp
from lensrestore.engine.physics.params import ParamsLike, dtype_for, resolve
from lensrestore.engine.physics.psf import psf_bank as _psf_bank
from lensrestore.engine.physics.sensor import add_noise
from lensrestore.engine.physics.sensor import mosaic as _mosaic
from lensrestore.engine.physics.shading import ri_from_lens_coords
_BANK_KEYS = ('zernike', 'cx', 'cy', 'fx', 'fy', 'tilt_x_deg', 'tilt_y_deg', 'rot_deg')
_OPTIONAL_BANK_KEYS = ('pupil_scale_xy',)

class ForwardModel(nn.Module):

    def __init__(self, grid_hw: tuple[int, int]=(6, 8), psf_size: int=21, *, psf_method: str='zernike', oversample: Optional[int]=None, n_pupil: int=64, tilt_defocus: bool=True, warp_padding: str='border', conv_padding: str='reflect', cache_size: int=8) -> None:
        super().__init__()
        self.grid_hw = (int(grid_hw[0]), int(grid_hw[1]))
        self.psf_size = int(psf_size)
        self.psf_method = psf_method
        self.oversample = oversample
        self.n_pupil = n_pupil
        self.tilt_defocus = tilt_defocus
        self.warp_padding = warp_padding
        self.conv_padding = conv_padding
        self.cache_size = cache_size
        self._cache: 'OrderedDict[str, Tensor]' = OrderedDict()
        self.cache_hits = 0

    def clear_cache(self) -> None:
        self._cache.clear()

    def _bank_key(self, p: dict, st: LensState, image_hw, scene_K) -> Optional[str]:
        keys = _BANK_KEYS + tuple((k for k in _OPTIONAL_BANK_KEYS if p.get(k) is not None))
        if any((p[k].requires_grad for k in keys)):
            return None
        if scene_K is not None and torch.is_tensor(scene_K) and scene_K.requires_grad:
            return None
        h = hashlib.sha1()
        for k in keys:
            h.update(k.encode())
            h.update(p[k].detach().to('cpu', torch.float64).numpy().tobytes())
        h.update(repr((st.wavelengths_um, float(st.fno), st.sensor.width_px, st.sensor.height_px, float(st.sensor.pixel_pitch_um), np.asarray(st.field_r).tolist(), None if st.pupil_vignetting is None else np.asarray(st.pupil_vignetting).tolist(), tuple(image_hw), self.grid_hw, self.psf_size, self.psf_method, self.oversample, self.n_pupil, self.tilt_defocus, str(p['zernike'].device), str(p['zernike'].dtype))).encode())
        if scene_K is not None:
            h.update(np.asarray(torch.as_tensor(scene_K).detach().cpu(), dtype=np.float64).tobytes())
        return h.hexdigest()

    def psf_bank(self, params: ParamsLike, state: Optional[LensState]=None, *, image_hw: Optional[tuple[int, int]]=None, scene_K: Optional[Tensor]=None) -> Tensor:
        p, st = resolve(params, state)
        hw = tuple(image_hw or (st.sensor.height_px, st.sensor.width_px))
        key = self._bank_key(p, st, hw, scene_K)
        if key is not None and key in self._cache:
            self._cache.move_to_end(key)
            self.cache_hits += 1
            return self._cache[key]
        bank = _psf_bank(p, self.grid_hw, self.psf_size, state=st, image_hw=hw, scene_K=scene_K, method=self.psf_method, tilt_defocus=self.tilt_defocus, oversample=self.oversample, n_pupil=self.n_pupil)
        if key is not None:
            self._cache[key] = bank
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
        return bank

    def forward(self, scene: Tensor, params: ParamsLike=None, state: Optional[LensState]=None, noise: bool=False, generator: Optional[torch.Generator]=None, return_intermediates: bool=False, *, mosaic: Optional[bool]=None, scene_K: Optional[Tensor]=None, noise_mode: str='gaussian'):
        p, st = resolve(params, state, device=scene.device, dtype=dtype_for(params, scene))
        if scene.shape[1] != st.n_wavelengths:
            raise ValueError(f'scene has {scene.shape[1]} channels, lens has {st.n_wavelengths} wavelengths')
        H, W = (st.sensor.height_px, st.sensor.width_px)
        shw = tuple(scene.shape[-2:])
        if scene_K is None and (shw[0] < H or shw[1] < W):
            raise ValueError(f'scene {shw} smaller than the sensor {(H, W)}; give scene_K or a larger scene')
        inter: dict[str, Tensor] = {}
        bank = self.psf_bank(p, st, image_hw=shw, scene_K=scene_K).to(scene.dtype)
        blurred = sv_convolve(scene, bank, padding=self.conv_padding)
        q, p_lens = sensor_to_scene_coords(p, st, out_hw=(H, W), scene_hw=shw, scene_K=scene_K, misalign=True)
        warped = warp(blurred, q, padding_mode=self.warp_padding)
        ri = ri_from_lens_coords(p_lens, p, st).to(scene.dtype)[None, None]
        out = warped * ri
        if return_intermediates:
            inter['scene'] = scene
            inter['psf_bank'] = bank
            inter['blurred'] = blurred
            q_d, _ = sensor_to_scene_coords(p, st, out_hw=(H, W), scene_hw=shw, scene_K=scene_K, misalign=False)
            inter['distorted'] = warp(blurred, q_d, padding_mode=self.warp_padding)
            inter['misaligned'] = warped
            inter['ri_map'] = ri
            inter['shaded'] = out
        if noise:
            out = add_noise(out, st.sensor, generator=generator, mode=noise_mode)
            if return_intermediates:
                inter['noisy'] = out
        do_mosaic = st.sensor.cfa is not None if mosaic is None else bool(mosaic)
        if do_mosaic:
            if not st.sensor.cfa:
                raise ValueError('mosaic requested but state.sensor.cfa is None')
            out = _mosaic(out, st.sensor.cfa)
            if return_intermediates:
                inter['raw'] = out
        return (out, inter) if return_intermediates else out
from lensrestore.engine.physics.window_v2 import MAX_WINDOW_PX, forward_window
