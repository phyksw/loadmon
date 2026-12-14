from __future__ import annotations
import math
import time
from typing import Any, Mapping, Optional
import numpy as np
import torch
from lensrestore.engine.core.lens_state_v2 import is_v2
from lensrestore.engine.physics.conv import nice_fft_size
from lensrestore.engine.physics.psf_v2 import DEFAULT_HALF_PX, box_integrate, channel_psfs_fine, recentre_fourier, supersample_for
MAX_WINDOW_PX = 1024
WINDOW_KEYS = {'box', 'bin', 'dz_um', 'channels', 'noise_seed', 'name'}
SCENE_KINDS = ('flat', 'radiance', 'function', 'chart', 'dead_leaves')

def _catmull_rom_matrix(xf: np.ndarray, xc0: float, g: float, n: int) -> np.ndarray:
    t = (np.asarray(xf, dtype=np.float64) - xc0) / g
    i = np.floor(t).astype(np.int64)
    f = t - i
    w = np.stack([-0.5 * f + f * f - 0.5 * f ** 3, 1 - 2.5 * f * f + 1.5 * f ** 3, 0.5 * f + 2 * f * f - 1.5 * f ** 3, -0.5 * f * f + 0.5 * f ** 3], -1)
    A = np.zeros((len(xf), n))
    rows = np.arange(len(xf))
    for k in range(4):
        idx = i - 1 + k
        if np.any(idx < 0) or np.any(idx >= n):
            raise ValueError('Catmull-Rom grid too small for the fine points')
        np.add.at(A, (rows, idx), w[:, k])
    return A

def inverse_map_on_grid(state: Any, c: Any, xs: np.ndarray, ys: np.ndarray, *, dz_um: float=0.0, grid_px: float=2.0) -> tuple[np.ndarray, np.ndarray]:
    xs = np.asarray(xs, dtype=np.float64).reshape(-1)
    ys = np.asarray(ys, dtype=np.float64).reshape(-1)
    g = float(grid_px)
    xc = np.arange(xs.min() - 2 * g, xs.max() + 3 * g, g)
    yc = np.arange(ys.min() - 2 * g, ys.max() + 3 * g, g)
    XC, YC = np.meshgrid(xc, yc)
    uc = state.geometry_inverse(c, np.stack([XC, YC], -1), dz_um=dz_um)
    Ax = _catmull_rom_matrix(xs, xc[0], g, len(xc))
    Ay = _catmull_rom_matrix(ys, yc[0], g, len(yc))
    return (Ay @ uc[..., 0] @ Ax.T, Ay @ uc[..., 1] @ Ax.T)

def _parse_window(st: Any, ws: Mapping) -> dict:
    unknown = set(ws) - WINDOW_KEYS
    if unknown:
        raise ValueError(f'unknown window_spec keys {sorted(unknown)} (known: {sorted(WINDOW_KEYS)})')
    if 'box' not in ws:
        raise ValueError("window_spec needs 'box' [x0, y0, x1, y1] (native px, half-open)")
    x0, y0, x1, y1 = (int(v) for v in ws['box'])
    W, H = (int(st.sensor.width_px), int(st.sensor.height_px))
    if not (0 <= x0 < x1 <= W and 0 <= y0 < y1 <= H):
        raise ValueError(f'box {[x0, y0, x1, y1]} outside the {W} x {H} sensor')
    if x1 - x0 > MAX_WINDOW_PX or y1 - y0 > MAX_WINDOW_PX:
        raise ValueError(f'forward_window refuses boxes larger than {MAX_WINDOW_PX} x {MAX_WINDOW_PX} native px (got {x1 - x0} x {y1 - y0}): test mode never renders a full native frame')
    b = int(ws.get('bin', 1))
    if b < 1 or (x1 - x0) % b or (y1 - y0) % b:
        raise ValueError(f'bin {b} must divide the box size {x1 - x0} x {y1 - y0}')
    chans = ws.get('channels')
    if chans is None:
        idx = list(range(st.n_channels))
    else:
        idx = [st._ch(c) for c in chans]
    return {'box': [x0, y0, x1, y1], 'bin': b, 'dz_um': float(ws.get('dz_um', 0.0)), 'channels': idx, 'noise_seed': int(ws.get('noise_seed', 0)), 'name': ws.get('name')}

class _Scene:

    def __init__(self, scene: Mapping, n_channels: int):
        if not isinstance(scene, Mapping) or scene.get('kind') not in SCENE_KINDS:
            raise ValueError(f"scene must be a dict with 'kind' in {SCENE_KINDS}")
        self.kind = scene['kind']
        self.info: dict = {'kind': self.kind}
        self.level = float(scene.get('level', 1.0))
        self.C = n_channels
        self.outside = 0
        self.n = 0
        if self.kind == 'dead_leaves':
            from lensrestore.engine.data.scenes import dead_leaves
            hs, ws_ = (int(v) for v in scene.get('size_px', (512, 512)))
            kw = {k: v for k, v in scene.items() if k not in ('kind', 'seed', 'extent_u', 'size_px')}
            img, meta = dead_leaves(hs, ws_, int(scene.get('seed', 0)), **kw)
            scene = {'kind': 'radiance', 'image': np.ascontiguousarray(np.asarray(img, np.float32).transpose(2, 0, 1)), 'extent_u': scene['extent_u']}
            self.info.update({'dead_leaves': {'size_px': [hs, ws_], 'n_leaves': meta.get('n_leaves')}})
            self.kind = 'radiance'
        if self.kind == 'radiance':
            img = np.asarray(scene['image'], dtype=np.float32)
            if img.ndim == 2:
                img = img[None]
            if img.ndim != 3 or img.shape[0] not in (1, n_channels):
                raise ValueError(f'radiance image must be (1 | C, Hs, Ws), got {img.shape}')
            self.img = torch.from_numpy(np.ascontiguousarray(img))
            self.ext = [float(v) for v in scene['extent_u']]
            if not (self.ext[1] > self.ext[0] and self.ext[3] > self.ext[2]):
                raise ValueError('extent_u must be [u0, u1, v0, v1] with u1 > u0, v1 > v0')
            self.fill = scene.get('fill')
        elif self.kind == 'function':
            self.fn = scene['fn']
            if not callable(self.fn):
                raise ValueError("scene 'function' needs a callable 'fn'")
        elif self.kind == 'chart':
            from lensrestore.engine.data import chart_registry as creg
            from lensrestore.engine.estimation.io_capture import LayoutPattern
            lay = scene['layout']
            if isinstance(lay, str):
                split = creg.chart_split(lay)
                if split != 'learn_set':
                    raise ValueError(f'chart scene by id must be a learn_set chart (got {lay!r}: {split}); pass a layout dict explicitly for anything else')
                self.info['chart_id'] = lay
                lay = creg.read_layout(lay)
            self.layout = lay
            fr = dict(scene['framing'])
            self.T = float(fr['half_diag_tan'])
            self.roll = math.radians(float(fr.get('roll_deg', 0.0)))
            self.off = [float(v) for v in fr.get('offset_cu', [0.0, 0.0])]
            self.pattern = LayoutPattern(lay)
            self._all_elements = list(self.pattern.elements)
            self._all_bbox = self.pattern.bbox.copy()

    def to_chart(self, u, v):
        c, s = (math.cos(self.roll), math.sin(self.roll))
        xr, yr = (u / self.T, v / self.T)
        return (c * xr + s * yr + self.off[0], -s * xr + c * yr + self.off[1])

    def prepare_region(self, u: np.ndarray, v: np.ndarray, pad_u: float) -> None:
        if self.kind != 'chart':
            return
        cu = np.array([u.min() - pad_u, u.max() + pad_u, u.min() - pad_u, u.max() + pad_u])
        corners_u = np.array([[u.min() - pad_u, v.min() - pad_u], [u.max() + pad_u, v.min() - pad_u], [u.min() - pad_u, v.max() + pad_u], [u.max() + pad_u, v.max() + pad_u]])
        x, y = self.to_chart(corners_u[:, 0], corners_u[:, 1])
        bx = [x.min(), y.min(), x.max(), y.max()]
        bb = self._all_bbox
        keep = [e for e, b in zip(self._all_elements, bb) if not (b[2] < bx[0] or b[0] > bx[2] or b[3] < bx[1] or (b[1] > bx[3]))] if len(bb) else []
        self.pattern.elements = keep
        self.info['elements_used'] = len(keep)
        del cu

    def values(self, c: int, u: np.ndarray, v: np.ndarray, footprint_u: float) -> np.ndarray:
        shp = u.shape
        self.n += u.size
        if self.kind == 'flat':
            return np.full(shp, self.level)
        if self.kind == 'radiance':
            u0, u1, v0, v1 = self.ext
            gx = torch.from_numpy((2.0 * (u - u0) / (u1 - u0) - 1.0).astype(np.float32))
            gy = torch.from_numpy((2.0 * (v - v0) / (v1 - v0) - 1.0).astype(np.float32))
            out_mask = (gx.abs() > 1) | (gy.abs() > 1)
            self.outside += int(out_mask.sum())
            grid = torch.stack([gx, gy], -1).reshape(1, -1, 1, 2)
            im = self.img[min(c, self.img.shape[0] - 1)][None, None]
            val = torch.nn.functional.grid_sample(im, grid, mode='bilinear', padding_mode='border', align_corners=False).reshape(shp)
            if self.fill is not None:
                val = torch.where(out_mask.reshape(shp), torch.full_like(val, float(self.fill)), val)
            return val.numpy().astype(np.float64)
        if self.kind == 'function':
            r = np.asarray(self.fn(u.reshape(-1), v.reshape(-1), float(footprint_u)), dtype=np.float64)
            if r.ndim == 2:
                r = r[min(c, r.shape[0] - 1)]
            return r.reshape(shp)
        x, y = self.to_chart(u.reshape(-1), v.reshape(-1))
        return self.pattern.radiance(x, y, float(footprint_u) / self.T).reshape(shp)

def forward_window(state: Any, window_spec: Mapping, scene: Mapping, *, return_psf: bool=False, supersample: Optional[int]=None, node_px: int=32, noise: bool=False, device: str='cpu', psf_half_px: Optional[int]=None, n_pupil: int=64, inverse_grid_px: int=2):
    t_all = time.time()
    info: dict = {'contract': 2, 'noise': bool(noise), 'device': device}
    if not is_v2(state):
        from lensrestore.engine.core.lens_state_convert import to_v2
        state, rep = to_v2(state)
        info['converted'] = {'from': 'v1', 'accepted': rep.get('accepted'), 'lossy': rep.get('lossy'), 'geometry_max_px': rep.get('geometry', {}).get('max_px'), 'ri_max_pct': rep.get('ri', {}).get('max_pct')}
    st = state
    win = _parse_window(st, window_spec)
    x0, y0, x1, y1 = win['box']
    b, dz, chans = (win['bin'], win['dz_um'], win['channels'])
    S = int(supersample) if supersample else supersample_for(st, chans)
    if S % 2 == 0:
        S += 1
        info['supersample_note'] = 'even supersample increased to the next odd value'
    R = int(psf_half_px or DEFAULT_HALF_PX)
    Rf = R * S
    Wn, Hn = (x1 - x0, y1 - y0)
    Wf, Hf = (Wn * S, Hn * S)
    if node_px < 1:
        raise ValueError('node_px must be >= 1')
    ncx, ncy = (max(1, int(math.ceil(Wn / node_px))), max(1, int(math.ceil(Hn / node_px))))
    ex = np.round(np.arange(ncx + 1) * Wf / ncx).astype(np.int64)
    ey = np.round(np.arange(ncy + 1) * Hf / ncy).astype(np.int64)
    xn = x0 - 0.5 + ex / S
    yn = y0 - 0.5 + ey / S
    sc = _Scene(scene, st.n_channels)
    info.update({'window': win, 'S': S, 'psf_half_px': R, 'node_grid': [ncy + 1, ncx + 1], 'node_spacing_px': [float(np.max(np.diff(yn))) if ncy else 0.0, float(np.max(np.diff(xn)))], 'scene': sc.info})
    fx_all = x0 - 0.5 + (np.arange(-Rf, Wf + Rf) + 0.5) / S
    fy_all = y0 - 0.5 + (np.arange(-Rf, Hf + Rf) + 0.5) / S
    fx_w, fy_w = (fx_all[Rf:Rf + Wf], fy_all[Rf:Rf + Hf])
    out = np.zeros((len(chans), Hn // b, Wn // b), np.float32)
    ffty = nice_fft_size(int(np.max(np.diff(ey))) + 2 * Rf)
    fftx = nice_fft_size(int(np.max(np.diff(ex))) + 2 * Rf)
    dev = torch.device(device)
    fy_freq = torch.fft.fftfreq(ffty, dtype=torch.float64)
    fx_freq = torch.fft.rfftfreq(fftx, dtype=torch.float64)
    halo, cen_max, t_psf, t_conv, t_warp = ([], 0.0, 0.0, 0.0, 0.0)
    ri_flag_frac = []
    for ci, c in enumerate(chans):
        t0 = time.time()
        if sc.kind == 'flat':
            Lt = None
        else:
            u, v = inverse_map_on_grid(st, c, fx_all, fy_all, dz_um=dz, grid_px=inverse_grid_px)
            pad = 4.0 * R / max(st.plate_scale_px, 1e-09)
            sc.prepare_region(u, v, pad)
            foot = 1.0 / (S * st.plate_scale_px)
            Lt = np.empty(u.shape, np.float32)
            step = max(1, int(2000000 // max(u.shape[1], 1)))
            for r0 in range(0, u.shape[0], step):
                Lt[r0:r0 + step] = sc.values(c, u[r0:r0 + step], v[r0:r0 + step], foot)
            del u, v
        t_warp += time.time() - t0
        if Lt is None:
            acc = np.full((Hf, Wf), sc.level, np.float64)
        else:
            acc = np.zeros((Hf, Wf), np.float64)
            Lt_t = torch.from_numpy(Lt).to(dev)
            kcache: dict = {}

            def node_ffts(i: int):
                tp = time.time()
                pts = np.stack([xn, np.full_like(xn, yn[i])], -1)
                res = channel_psfs_fine(st, c, pts, S=S, half_px=R, dz_um=dz, n_pupil=n_pupil)
                halo.extend(res['lost_frac'].tolist())
                n = res['psf'].shape[-1]
                ks = []
                for j in range(len(xn)):
                    k = torch.zeros(ffty, fftx, dtype=torch.float64)
                    k[:n, :n] = torch.from_numpy(res['psf'][j])
                    k = torch.roll(k, shifts=(-(n // 2), -(n // 2)), dims=(0, 1))
                    K = torch.fft.rfft2(k)
                    cxs, cys = res['centroid_px'][j] * S
                    ph = torch.exp(2j * math.pi * (fy_freq[:, None] * cys + fx_freq[None, :] * cxs))
                    ks.append((K * ph).to(torch.complex64).to(dev))
                nonlocal t_psf, cen_max
                cen_max = max(cen_max, float(np.max(np.hypot(res['centroid_px'][:, 0], res['centroid_px'][:, 1]))))
                t_psf += time.time() - tp
                return ks
            for i in range(ncy):
                for key in list(kcache):
                    if key < i:
                        del kcache[key]
                for key in (i, i + 1):
                    if key not in kcache:
                        kcache[key] = node_ffts(key)
                tc = time.time()
                r0, r1 = (int(ey[i]), int(ey[i + 1]))
                ty = (np.arange(r0, r1) + 0.5 - ey[i]) / (ey[i + 1] - ey[i])
                for j in range(ncx):
                    c0_, c1_ = (int(ex[j]), int(ex[j + 1]))
                    tile = Lt_t[r0:r1 + 2 * Rf, c0_:c1_ + 2 * Rf]
                    T = torch.fft.rfft2(tile, s=(ffty, fftx))
                    tx = (np.arange(c0_, c1_) + 0.5 - ex[j]) / (ex[j + 1] - ex[j])
                    blk = np.zeros((r1 - r0, c1_ - c0_))
                    for ii, jj, wgt in ((i, j, np.outer(1 - ty, 1 - tx)), (i, j + 1, np.outer(1 - ty, tx)), (i + 1, j, np.outer(ty, 1 - tx)), (i + 1, j + 1, np.outer(ty, tx))):
                        conv = torch.fft.irfft2(T * kcache[ii][jj], s=(ffty, fftx))
                        blk += wgt * conv[Rf:Rf + (r1 - r0), Rf:Rf + (c1_ - c0_)].cpu().numpy()
                    acc[r0:r1, c0_:c1_] = blk
                t_conv += time.time() - tc
            del Lt_t, Lt, kcache
        cxy = st.ri.center_px
        L = st.rho_max_px
        dxs = (fx_w - cxy[0])[None, :]
        dys = (fy_w - cxy[1])[:, None]
        rho = np.sqrt(dxs * dxs + dys * dys) / L
        rt = np.linspace(0.0, float(rho.max()) + 1e-06, 20001)
        s_tab, flag_tab = st._s_rho(c, rt)
        a_, b_ = st.ri.lin_ab[c]
        ri = np.interp(rho, rt, s_tab) * (1.0 + a_ * dxs / L + b_ * dys / L) / st.ri.norm[c]
        ri_flag_frac.append(float(np.mean(rho > st.ri.rho_obs_max)))
        acc *= ri
        k = b * S
        out[ci] = acc.reshape(Hn // b, k, Wn // b, k).mean((1, 3)).astype(np.float32)
        del acc, ri, rho
    if noise:
        rn, gn = (float(st.sensor.read_noise), float(st.sensor.shot_noise_gain))
        if rn == 0.0 and gn == 0.0:
            info['noise_note'] = 'noise=True but the sensor model has zero read / shot noise: no noise added'
        else:
            rng = np.random.default_rng(win['noise_seed'])
            var = (gn * np.clip(out, 0, None) + rn ** 2) / (b * b)
            out = (out + rng.standard_normal(out.shape) * np.sqrt(var)).astype(np.float32)
    if halo and float(np.max(halo)) > 0.01:
        info['psf_half_px_note'] = f'{100 * float(np.max(halo)):.2f} % of the channel PSF flux lies beyond psf_half_px = {R} px (renormalised): pass psf_half_px >= 40 for wide PSFs'
    info.update({'halo_lost_frac': {'mean': float(np.mean(halo)) if halo else 0.0, 'max': float(np.max(halo)) if halo else 0.0}, 'raw_psf_centroid_max_px': cen_max, 'ri_beyond_obs_frac': ri_flag_frac, 'scene_outside_extent_frac': sc.outside / sc.n if sc.n else 0.0, 'timing_s': {'warp': round(t_warp, 3), 'psf': round(t_psf, 3), 'conv': round(t_conv, 3), 'total': round(time.time() - t_all, 3)}, 'fft_tile': [ffty, fftx]})
    if not return_psf:
        return out
    pc = np.array([[0.5 * (x0 + x1) - 0.5, 0.5 * (y0 + y1) - 0.5]])
    psfs = {}
    for ci, c in enumerate(chans):
        res = channel_psfs_fine(st, c, pc, S=S, half_px=R, dz_um=dz, n_pupil=n_pupil)
        fine = recentre_fourier(res['psf'], res['centroid_px'], S)[0]
        pix = box_integrate(fine[None], S, b)[0]
        otf = np.fft.fft2(np.fft.ifftshift(pix))
        psfs[st.channels[c]] = {'fine': fine.astype(np.float32), 'S': S, 'pixel': pix, 'otf_pixel': otf / otf[0, 0], 'freq_cy_per_px': np.fft.fftfreq(pix.shape[0]), 'centroid_removed_px': res['centroid_px'][0].tolist(), 'position_px': pc[0].tolist()}
    info['psf'] = psfs
    return (out, info)
