from __future__ import annotations
from lensrestore.engine.core.sensor_default import PITCH_UM as _PITCH_UM, SIZE_PX as _SIZE_PX
import hashlib
import math
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence
import numpy as np
import torch

class Scene:
    name = 'scene'
    channels = 3

    def radiance(self, u: torch.Tensor, v: torch.Tensor, footprint: float=0.0) -> torch.Tensor:
        raise NotImplementedError

    def describe(self) -> dict:
        return {'name': self.name}

@dataclass
class FlatScene(Scene):
    level: Sequence[float] = (1.0, 1.0, 1.0)
    name: str = 'flat'

    def radiance(self, u, v, footprint=0.0):
        lv = torch.as_tensor(self.level, dtype=torch.float32, device=u.device)
        return lv.view(-1, *[1] * u.dim()).expand(len(self.level), *u.shape).clone()

    def describe(self):
        return {'name': self.name, 'level': list(self.level)}

def _aa(d: torch.Tensor, w: float) -> torch.Tensor:
    if w <= 0:
        return (d < 0).to(torch.float32)
    return torch.clamp(0.5 - d / w, 0.0, 1.0).to(torch.float32)

@dataclass
class SlantedSquareScene(Scene):
    period: float = 0.051
    side_frac: float = 0.6
    slant_deg: float = 5.0
    lo: float = 0.2
    hi: float = 0.8
    name: str = 'chart'
    antialias: bool = True

    def radiance(self, u, v, footprint=0.0):
        P = self.period
        i = torch.round(u / P)
        j = torch.round(v / P)
        x = u - i * P
        y = v - j * P
        c, s = (math.cos(math.radians(self.slant_deg)), math.sin(math.radians(self.slant_deg)))
        xr = c * x + s * y
        yr = -s * x + c * y
        h = 0.5 * self.side_frac * P
        d = torch.maximum(xr.abs() - h, yr.abs() - h)
        ink = _aa(d, footprint if self.antialias else 0.0)
        val = self.hi + (self.lo - self.hi) * ink
        return val[None].expand(3, *val.shape).clone()

    def squares_near(self, u0, u1, v0, v1) -> list[dict]:
        P = self.period
        out = []
        c, s = (math.cos(math.radians(self.slant_deg)), math.sin(math.radians(self.slant_deg)))
        h = 0.5 * self.side_frac * P
        for i in range(int(math.floor(u0 / P)) - 1, int(math.ceil(u1 / P)) + 2):
            for j in range(int(math.floor(v0 / P)) - 1, int(math.ceil(v1 / P)) + 2):
                uc, vc = (i * P, j * P)
                if not (u0 <= uc <= u1 and v0 <= vc <= v1):
                    continue
                loc = [(-h, -h), (h, -h), (h, h), (-h, h)]
                corners = [(uc + c * a - s * b, vc + s * a + c * b) for a, b in loc]
                out.append({'center': (uc, vc), 'corners': corners})
        return out

    def describe(self):
        return {'name': self.name, 'period': self.period, 'side_frac': self.side_frac, 'slant_deg': self.slant_deg, 'lo': self.lo, 'hi': self.hi}

@dataclass
class SiemensStarScene(Scene):
    period: float = 0.08
    n_spokes: int = 36
    lo: float = 0.2
    hi: float = 0.8
    name: str = 'siemens'

    def radiance(self, u, v, footprint=0.0):
        P = self.period
        x = u - torch.round(u / P) * P
        y = v - torch.round(v / P) * P
        r = torch.sqrt(x * x + y * y)
        ang = torch.atan2(y, x)
        R = 0.45 * P
        k = self.n_spokes / (2 * math.pi) * 2.0
        t = ang * k
        frac = t - torch.floor(t)
        dist_edge = torch.minimum(frac, 1 - frac) / k * torch.clamp(r, min=1e-12)
        par = torch.floor(t).to(torch.int64) % 2 == 0
        w = max(footprint, 1e-12)
        cov = torch.clamp(0.5 + dist_edge / w, 0.0, 1.0)
        ink = torch.where(par, cov, 1.0 - cov)
        val = self.hi + (self.lo - self.hi) * ink
        inside = _aa(r - R, footprint)
        centre = r < 0.04 * R
        val = torch.where(centre, torch.full_like(val, 0.5 * (self.lo + self.hi)), val)
        val = self.hi + (val - self.hi) * inside
        return val[None].expand(3, *val.shape).clone()

    def describe(self):
        return {'name': self.name, 'period': self.period, 'n_spokes': self.n_spokes}

@dataclass
class DeadLeavesScene(Scene):
    seed: int = 0
    r_min: float = 0.0012
    r_max: float = 0.06
    depth: float = 6.0
    tile: float = 0.06
    name: str = 'dead_leaves'
    background: float = 0.5
    sample_chunk: int = 2000000
    _cache: dict = field(default_factory=dict, repr=False)

    def _mean_area(self) -> float:
        a, b = (self.r_min, self.r_max)
        return 2.0 * math.log(b / a) / (1.0 / a ** 2 - 1.0 / b ** 2) * math.pi

    def _tile_discs(self, ti: int, tj: int) -> np.ndarray:
        key = (ti, tj)
        if key in self._cache:
            return self._cache[key]
        h = hashlib.sha256(f'{self.seed}:{ti}:{tj}'.encode()).digest()
        rng = np.random.default_rng(int.from_bytes(h[:8], 'little'))
        lam = self.depth / self._mean_area()
        n = rng.poisson(lam * self.tile ** 2)
        u = (ti + rng.random(n)) * self.tile
        v = (tj + rng.random(n)) * self.tile
        a, b = (self.r_min, self.r_max)
        q = rng.random(n)
        r = 1.0 / np.sqrt(1.0 / a ** 2 - q * (1.0 / a ** 2 - 1.0 / b ** 2))
        t = rng.random(n)
        col = 0.05 + 0.85 * rng.random((n, 3))
        arr = np.column_stack([u, v, r, t, col]).astype(np.float64)
        if len(self._cache) > 4096:
            self._cache.clear()
        self._cache[key] = arr
        return arr

    def discs(self, u0, u1, v0, v1) -> np.ndarray:
        m = self.r_max
        out = [self._tile_discs(i, j) for i in range(int(math.floor((u0 - m) / self.tile)), int(math.floor((u1 + m) / self.tile)) + 1) for j in range(int(math.floor((v0 - m) / self.tile)), int(math.floor((v1 + m) / self.tile)) + 1)]
        d = np.concatenate(out, 0) if out else np.zeros((0, 7))
        keep = (d[:, 0] + d[:, 2] >= u0) & (d[:, 0] - d[:, 2] <= u1) & (d[:, 1] + d[:, 2] >= v0) & (d[:, 1] - d[:, 2] <= v1)
        d = d[keep]
        return d[np.argsort(d[:, 3], kind='stable')]

    def raster(self, u0, u1, v0, v1, step: float) -> np.ndarray:
        nu = int(math.ceil((u1 - u0) / step)) + 1
        nv = int(math.ceil((v1 - v0) / step)) + 1
        if nu * nv > 40000000.0:
            raise MemoryError(f'dead-leaves raster {nv}x{nu} too large; render smaller regions')
        gu = torch.as_tensor(u0 + np.arange(nu) * step)
        gv = torch.as_tensor(v0 + np.arange(nv) * step)
        V, U = torch.meshgrid(gv, gu, indexing='ij')
        return self.radiance(U, V, footprint=step).permute(1, 2, 0).numpy()

    def radiance(self, u, v, footprint=0.0):
        shape = u.shape
        dev = u.device
        uu = u.reshape(-1).to(torch.float64)
        vv = v.reshape(-1).to(torch.float64)
        n = uu.numel()
        w = float(footprint) if footprint > 0 else 1e-12
        out = torch.full((3, n), float(self.background), dtype=torch.float64, device=dev)
        if n == 0:
            return out.reshape(3, *shape).to(torch.float32)
        e = 0.5 * w
        u0, u1 = (float(uu.min()) - e, float(uu.max()) + e)
        v0, v1 = (float(vv.min()) - e, float(vv.max()) + e)
        d = self.discs(u0, u1, v0, v1)
        if d.shape[0] == 0:
            return out.reshape(3, *shape).to(torch.float32)
        D = torch.as_tensor(d, dtype=torch.float64, device=dev)
        N = D.shape[0]
        cs = max(2.0 * self.r_min, 4.0 * w)
        ci0, cj0 = (int(math.floor(u0 / cs)), int(math.floor(v0 / cs)))
        NX = int(math.floor(u1 / cs)) - ci0 + 1
        NY = int(math.floor(v1 / cs)) - cj0 + 1
        rr = D[:, 2] + e
        i_lo = (torch.floor((D[:, 0] - rr) / cs).long() - ci0).clamp(0, NX - 1)
        i_hi = (torch.floor((D[:, 0] + rr) / cs).long() - ci0).clamp(0, NX - 1)
        j_lo = (torch.floor((D[:, 1] - rr) / cs).long() - cj0).clamp(0, NY - 1)
        j_hi = (torch.floor((D[:, 1] + rr) / cs).long() - cj0).clamp(0, NY - 1)
        nxs = i_hi - i_lo + 1
        cnt = nxs * (j_hi - j_lo + 1)
        disc = torch.repeat_interleave(torch.arange(N, device=dev), cnt)
        start = torch.cumsum(cnt, 0) - cnt
        k = torch.arange(int(cnt.sum()), device=dev) - start[disc]
        cell = (j_lo[disc] + k // nxs[disc]) * NX + (i_lo[disc] + k % nxs[disc])
        order = torch.argsort(cell * N + (N - 1 - disc))
        cell, disc = (cell[order], disc[order])
        ncell = NX * NY
        counts = torch.bincount(cell, minlength=ncell)
        first = torch.cumsum(counts, 0) - counts
        Mmax = int(counts.max())
        table = torch.full((ncell, Mmax), -1, dtype=torch.long, device=dev)
        table[cell, torch.arange(cell.numel(), device=dev) - first[cell]] = disc
        sc = torch.clamp(torch.floor(vv / cs).long() - cj0, 0, NY - 1) * NX + torch.clamp(torch.floor(uu / cs).long() - ci0, 0, NX - 1)
        cx, cy, rad, col = (D[:, 0], D[:, 1], D[:, 2], D[:, 4:7])
        step = max(1, int(self.sample_chunk // max(Mmax, 1)))
        for s0 in range(0, n, step):
            s1 = min(n, s0 + step)
            idx = table[sc[s0:s1]]
            valid = idx >= 0
            ii = idx.clamp(min=0)
            dist = torch.sqrt((uu[s0:s1, None] - cx[ii]) ** 2 + (vv[s0:s1, None] - cy[ii]) ** 2) - rad[ii]
            a = torch.where(valid, torch.clamp(0.5 - dist / w, 0.0, 1.0), torch.zeros_like(dist))
            trans = torch.cumprod(1.0 - a, dim=1)
            before = torch.cat([torch.ones_like(trans[:, :1]), trans[:, :-1]], 1)
            wgt = a * before
            out[:, s0:s1] = torch.einsum('mk,mkc->cm', wgt, col[ii]) + trans[:, -1][None] * float(self.background)
        return out.reshape(3, *shape).to(torch.float32)

    def describe(self):
        return {'name': self.name, 'seed': self.seed, 'r_min': self.r_min, 'r_max': self.r_max, 'depth': self.depth, 'law': 'p(r) ~ r^-3, occluding, uniform random RGB in [0.05, 0.9]', 'evaluation': 'analytic per-sample disc coverage (signed distance, footprint ramp), front-to-back compositing'}

def _bilinear(img: torch.Tensor, u, v, u0: float, v0: float, du: float, dv: float) -> torch.Tensor:
    H, W, C = img.shape
    x = (u - u0) / du
    y = (v - v0) / dv
    x = torch.clamp(x, 0.0, W - 1.0)
    y = torch.clamp(y, 0.0, H - 1.0)
    x0 = torch.clamp(torch.floor(x).long(), 0, W - 2) if W > 1 else torch.zeros_like(x, dtype=torch.long)
    y0 = torch.clamp(torch.floor(y).long(), 0, H - 2) if H > 1 else torch.zeros_like(y, dtype=torch.long)
    fx = (x - x0).to(img.dtype)
    fy = (y - y0).to(img.dtype)
    x1 = torch.clamp(x0 + 1, max=W - 1)
    y1 = torch.clamp(y0 + 1, max=H - 1)
    flat = img.reshape(-1, C)
    g = lambda yy, xx: flat[(yy * W + xx).reshape(-1)].reshape(*u.shape, C)
    out = g(y0, x0) * ((1 - fx) * (1 - fy))[..., None] + g(y0, x1) * (fx * (1 - fy))[..., None] + g(y1, x0) * ((1 - fx) * fy)[..., None] + g(y1, x1) * (fx * fy)[..., None]
    return out.permute(-1, *range(u.dim())).contiguous()

@dataclass
class ImageScene(Scene):
    image: np.ndarray = None
    half_diag_tan: float = 0.85
    name: str = 'image'
    info: dict = field(default_factory=dict)
    _t: Any = field(default=None, repr=False)

    def __post_init__(self):
        a = np.asarray(self.image, dtype=np.float32)
        if a.ndim == 2:
            a = np.repeat(a[..., None], 3, 2)
        self.image = a

    def geometry(self) -> tuple[float, float, float]:
        H, W = self.image.shape[:2]
        step = self.half_diag_tan / (0.5 * math.hypot(W, H))
        return (step, -(W - 1) / 2.0 * step, -(H - 1) / 2.0 * step)

    def radiance(self, u, v, footprint=0.0):
        if self._t is None or self._t.device != u.device:
            self._t = torch.as_tensor(self.image, device=u.device)
        step, u0, v0 = self.geometry()
        return _bilinear(self._t, u, v, u0, v0, step, step)

    def pixel_to_uv(self, x, y):
        step, u0, v0 = self.geometry()
        return (u0 + np.asarray(x) * step, v0 + np.asarray(y) * step)

    def describe(self):
        H, W = self.image.shape[:2]
        return {'name': self.name, 'image_hw': [H, W], 'half_diag_tan': self.half_diag_tan, **self.info}

def default_half_diag_tan(tables=None, margin: float=0.03) -> float:
    if tables is None:
        return math.tan(math.radians(39.0)) * (1 + margin)
    th = float(tables.theta_of_height(np.array([tables.meta['rho_max_mm']]), int(tables.spectral.ref_index[1]))[0])
    return math.tan(th) * (1 + margin)

def chart_scene(kind: str='multi_target', height: int=1536, width: int=2048, half_diag_tan: Optional[float]=None, **kw) -> ImageScene:
    from lensrestore.engine.data.charts import make_chart
    img, meta = make_chart(kind, height, width, channels=3, **kw)
    sc = ImageScene(image=img, half_diag_tan=half_diag_tan or default_half_diag_tan(), name=f'chart:{kind}', info={'chart_kind': kind, 'chart_hw': [height, width], 'n_targets': len(meta.get('targets', []))})
    sc.chart_meta = meta
    return sc

def photo_scene(name: str, half_diag_tan: Optional[float]=None) -> ImageScene:
    import skimage.data as skd
    from lensrestore.engine.data.scenes import srgb_to_linear
    img = getattr(skd, name)()
    if img.ndim == 2:
        img = np.repeat(img[..., None], 3, 2)
    lin = srgb_to_linear(img[..., :3].astype(np.float32) / 255.0)
    return ImageScene(image=lin, half_diag_tan=half_diag_tan or default_half_diag_tan(), name=f'photo:{name}', info={'source': f'skimage.data.{name}', 'decode': 'sRGB -> linear (IEC 61966-2-1)'})

def grassland_scene(seed: int=0, height: int=1536, width: int=2048, half_diag_tan: Optional[float]=None) -> ImageScene:
    from lensrestore.engine.data.scenes import make_scene as mk
    img, meta = mk('grassland', height, width, seed=seed)
    return ImageScene(image=img, half_diag_tan=half_diag_tan or default_half_diag_tan(), name='grassland', info={'source': 'lensrestore.engine.data.scenes.grassland_scene (PROCEDURAL)', 'seed': seed, 'hw': [height, width]})

def make_scene(spec: str, tables=None, seed: int=0, **kw) -> Scene:
    hd = default_half_diag_tan(tables)
    if tables is None:
        raise ValueError('make_scene needs the ray-trace tables of the lens (their plate scale)')
    s0 = tables.meta['plate_scale_mm']
    px = (tables.meta['pitch_mm'] if tables is not None else _PITCH_UM * 0.001) / s0
    if spec == 'chart':
        return SlantedSquareScene(period=160 * px, **kw)
    if spec == 'siemens':
        return SiemensStarScene(period=240 * px, **kw)
    if spec == 'dead_leaves':
        return DeadLeavesScene(seed=seed, r_min=4 * px, r_max=150 * px, tile=150 * px, **kw)
    if spec == 'flat':
        return FlatScene(**kw)
    if spec == 'grassland':
        return grassland_scene(seed=seed, half_diag_tan=hd)
    if spec.startswith('photo:'):
        return photo_scene(spec.split(':', 1)[1], half_diag_tan=hd)
    if spec.startswith('chart:'):
        return chart_scene(spec.split(':', 1)[1], half_diag_tan=hd, **kw)
    raise ValueError(f'unknown scene {spec!r}')

def chart_to_scene_uv(scene: ImageScene, xy_chart: np.ndarray) -> np.ndarray:
    xy = np.asarray(xy_chart, dtype=np.float64).reshape(-1, 2)
    u, v = scene.pixel_to_uv(xy[:, 0], xy[:, 1])
    return np.column_stack([u, v])

def scene_uv_to_sensor(renderer, uv: np.ndarray, channel: int=1) -> np.ndarray:
    return renderer.forward_map(np.asarray(uv, dtype=np.float64).reshape(-1, 2), channel)

def sensor_to_scene_uv(renderer, xy_px: np.ndarray, channel: int=1) -> np.ndarray:
    return renderer.inverse_map_px(np.asarray(xy_px, dtype=np.float64).reshape(-1, 2), channel)
