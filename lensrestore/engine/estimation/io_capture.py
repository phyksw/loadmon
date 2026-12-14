from __future__ import annotations
import copy
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Sequence
import numpy as np
from lensrestore.engine.core.lens_state import LensState, SensorSpec
from lensrestore.engine.core.manifest import PROJECT_ROOT
from lensrestore.engine.data import capture_io as cio
__all__ = ['CaptureBundle', 'load_capture_sets', 'template_from_hint', 'LayoutPattern', 'noise_values', 'chart_meta_from_layout', 'rasterize_ideal', 'chart_inputs', 'state_to_native', 'state_to_scale', 'choose_primary', 'DEFAULT_LIKELIHOOD_NOISE', 'INPUT_NOTE']
DEFAULT_LIKELIHOOD_NOISE = {'read_noise': 0.002, 'shot_noise_gain': 0.002}
INPUT_NOTE = 'lens learning inputs: public capture manifests + public sidecars via lensrestore.engine.data.capture_io only (no truth / private sections, no ground-truth sidecar files), public design hint, chart layout (known pattern)'
PSF_TYPES = ('slanted_square', 'disc', 'ring', 'dot', 'star')
CHART_PREFERENCE = ('dot_grid', 'micro_dot', 'edge_grid', 'checker_x', 'ring_chart', 'siemens_chart', 'noise_chart')
DOT_MAX_RADIUS_PX = 32.0

@dataclass
class CaptureBundle:
    capture_dir: Path
    manifest: dict
    layout: dict
    previews: dict = field(default_factory=dict)
    preview_sidecars: dict = field(default_factory=dict)
    purpose: str = 'eval'

    @property
    def chart_id(self) -> str:
        return str(self.manifest['chart']['chart_id'])

    @property
    def chart_split(self) -> str:
        return str(self.manifest['chart'].get('split', '?'))

    @property
    def framing(self) -> dict:
        return dict(self.manifest['framing'])

    @property
    def sensor(self) -> dict:
        return dict(self.manifest['sensor'])

    @property
    def unit(self) -> dict:
        return dict(self.manifest.get('unit') or {})

    @property
    def preview_bin(self) -> int:
        for s in self.preview_sidecars.values():
            return int(s.get('bin', 1))
        return int((self.manifest.get('render') or {}).get('preview_bin') or 4)

    def windows(self, *, shots: Optional[set]=None, rois: Optional[set]=None) -> Iterator[tuple]:
        for s, r, img, side in cio.iter_windows_public(self.manifest, purpose=self.purpose, shots=shots, rois=rois):
            _check_public(side, f'{self.manifest.get('capture_id')}/{s['shot_id']}/{(r or {}).get('roi_id')}')
            yield (s, r, img, side)

    def window_summary(self) -> dict:
        rois = {r['roi_id']: r for r in self.manifest.get('rois', [])}
        out = {}
        for s in self.manifest.get('shots', []):
            ids = sorted(s.get('files', {}))
            rr = [float(rois[i]['window_r']) for i in ids if i in rois]
            out[s['shot_id']] = {'n_windows': len(ids), 'dz_um_commanded': s.get('dz_um'), 'window_r_max': max(rr) if rr else None, 'has_preview': bool(s.get('preview'))}
        return out

def _check_public(rec: Any, what: str) -> None:
    leaks = cio.gt_leaks(rec)
    if leaks:
        raise ValueError(f'{what}: ground-truth keys reached the lens learning input: {leaks[:6]}')
    if isinstance(rec, dict) and 'renderer' in rec and (rec.get('renderer') != 'optrender' or rec.get('noise') is not False):
        raise ValueError(f"{what}: lens image provenance must be renderer 'optrender' with noise false (got renderer={rec.get('renderer')!r}, noise={rec.get('noise')!r})")

def load_capture_sets(capture_dirs: Sequence[str | Path], *, purpose: str='eval', allow_stale: bool=False, previews: Sequence[str]=('infocus', 'flat')) -> list[CaptureBundle]:
    out = []
    for d in capture_dirs:
        p = Path(d)
        p = p if p.is_absolute() else PROJECT_ROOT / p
        m = cio.load_manifest_public(p, allow_stale=allow_stale)
        _check_public(m, str(m.get('capture_id')))
        if (m.get('render') or {}).get('renderer') != 'optrender' or (m.get('render') or {}).get('noise') is not False:
            raise ValueError(f'{m.get('capture_id')}: capture set not rendered by optrender with noise off')
        lay = cio.capture_layout(m)
        b = CaptureBundle(capture_dir=p if p.is_dir() else p.parent, manifest=m, layout=lay, purpose=purpose)
        for s in m.get('shots', []):
            if s.get('preview') and s['shot_id'] in previews:
                img, side = cio.load_window_public(s['preview'], purpose=purpose)
                _check_public(side, f'{m.get('capture_id')}/{s['shot_id']}/preview')
                b.previews[s['shot_id']] = np.ascontiguousarray(img, dtype=np.float32)
                b.preview_sidecars[s['shot_id']] = side
        out.append(b)
    return out

def choose_primary(bundles: Sequence[CaptureBundle], prefer: Optional[str | Sequence[str]]=None) -> CaptureBundle:
    order = ([prefer] if isinstance(prefer, str) else list(prefer or [])) + list(CHART_PREFERENCE)
    usable = [b for b in bundles if 'infocus' in b.previews]
    if not usable:
        raise ValueError('no capture set with an in-focus preview')
    for cid in order:
        for b in usable:
            if b.chart_id == cid:
                return b
    return usable[0]

def _hint_spec(design_hint: Optional[Mapping]) -> dict:
    return dict((design_hint or {}).get('spec') or {})

def template_from_hint(design_hint: Optional[Mapping], sensor: Mapping, bin_: int, *, likelihood_noise: Optional[Mapping]=None, wavelengths_um: Sequence[float]=(0.62, 0.55, 0.47), field_r: Sequence[float]=(0.0, 0.3, 0.5, 0.7, 0.85, 1.0), tier: Optional[int]=None, cache_dir: Path=PROJECT_ROOT / 'work' / 'cache' / 'design_hint') -> tuple[LensState, dict]:
    nz = dict(DEFAULT_LIKELIHOOD_NOISE, **dict(likelihood_noise or {}))
    W, H = (int(sensor['width_px']), int(sensor['height_px']))
    pitch = float(sensor['pixel_pitch_um'])
    b = max(1, int(bin_))
    if W % b or H % b:
        raise ValueError(f'sensor {W}x{H} is not divisible by the preview bin {b}')
    t = int((design_hint or {}).get('tier', 2) if tier is None else tier)
    spec = _hint_spec(design_hint)
    name = str((design_hint or {}).get('design') or 'unknown_design')
    info: dict[str, Any] = {'tier': t, 'design': name, 'spec_keys': sorted(spec), 'bin': b, 'likelihood_noise': nz, 'noise_note': 'chi^2 weights only (noise-free captures)'}
    if t == 1 and (design_hint or {}).get('prescription'):
        raise ValueError('tier 1 (a template traced from the design prescription) is not available in this program: use tier 2')
    fno = spec.get('fno_working') or spec.get('fno_paraxial') or 2.0
    efl = spec.get('efl_mm')
    if efl is None:
        raise ValueError('design hint without spec.efl_mm: lens learning v0 needs the nominal EFL')
    sen = SensorSpec(width_px=W // b, height_px=H // b, pixel_pitch_um=pitch * b, cfa=None, read_noise=float(nz['read_noise']), shot_noise_gain=float(nz['shot_noise_gain']))
    st = LensState.ideal(name=f'template_hint_{name}', wavelengths_um=tuple((float(w) for w in wavelengths_um)), field_r=tuple((float(r) for r in field_r)), fno=float(fno), efl_mm=float(efl), ttl_mm=float(spec.get('ttl_mm') or 0.0), sensor=sen, notes='lens learning v0 template from the public design hint: F#, EFL only')
    info['source'] = 'design hint: fno_working, efl_mm'
    info['fno'], info['efl_mm'] = (float(fno), float(efl))
    return (st, info)

def state_to_scale(state: LensState, width_px: int, height_px: int) -> LensState:
    from lensrestore.engine.physics import rescale_state
    if (state.sensor.width_px, state.sensor.height_px) == (int(width_px), int(height_px)):
        return copy.deepcopy(state)
    return rescale_state(state, int(width_px), int(height_px))

def state_to_native(state: LensState, sensor: Mapping, *, noise: Optional[Mapping]=None) -> LensState:
    st = state_to_scale(state, int(sensor['width_px']), int(sensor['height_px']))
    st.sensor.pixel_pitch_um = float(sensor['pixel_pitch_um'])
    nz = dict(noise or {'read_noise': 0.0, 'shot_noise_gain': 0.0})
    st.sensor.read_noise = float(nz.get('read_noise', 0.0))
    st.sensor.shot_noise_gain = float(nz.get('shot_noise_gain', 0.0))
    return st

def noise_values(seed: int, patch_id: int, n: int, kind: str, ink: float, paper: float) -> np.ndarray:
    rng = np.random.Generator(np.random.PCG64(np.random.SeedSequence([int(seed), int(patch_id)])))
    if kind == 'bernoulli':
        return np.where(rng.random((n, n)) < 0.5, ink, paper).astype(np.float64)
    if kind == 'white':
        return ink + (paper - ink) * rng.random((n, n))
    raise ValueError(f'noise kind {kind!r}')

def _ramp(d: np.ndarray, w: float) -> np.ndarray:
    if w <= 1e-15:
        return (d < 0).astype(np.float64)
    return np.clip(0.5 - d / w, 0.0, 1.0)

def _box1d(lo: float, hi: float, a: np.ndarray, w: float) -> np.ndarray:
    if w <= 1e-15:
        return ((a >= lo) & (a < hi)).astype(np.float64)
    return np.clip(np.minimum(a + 0.5 * w, hi) - np.maximum(a - 0.5 * w, lo), 0.0, None) / w

def _tri(u: np.ndarray) -> np.ndarray:
    return 1.0 - np.abs(np.remainder(u, 2.0) - 1.0)

def _sq_avg(u: np.ndarray, h: float) -> np.ndarray:
    if h <= 1e-15:
        return 1.0 - 2.0 * np.remainder(np.floor(u), 2.0)
    return (_tri(u + h) - _tri(u - h)) / (2.0 * h)

class LayoutPattern:

    def __init__(self, layout: Mapping):
        self.layout = layout
        self.paper = float(layout['levels']['paper'])
        self.ink = float(layout['levels']['ink'])
        self.elements = [e for e in layout['elements'] if e['type'] != 'paper_patch']
        self.bbox = np.array([e['bbox'] for e in self.elements], dtype=np.float64).reshape(-1, 4)
        self.lattices = list(layout.get('lattices', []))
        self._noise: dict = {}

    def ink_of(self, e: Mapping, x: np.ndarray, y: np.ndarray, w: float) -> tuple[np.ndarray, np.ndarray]:
        t = e['type']
        z = np.zeros_like(x)
        if t == 'square':
            a = math.radians(e['angle_deg'])
            dx, dy = (x - e['center'][0], y - e['center'][1])
            lx = np.abs(math.cos(a) * dx + math.sin(a) * dy)
            ly = np.abs(-math.sin(a) * dx + math.cos(a) * dy)
            h = 0.5 * e['side']
            qx, qy = (lx - h, ly - h)
            d = np.hypot(np.clip(qx, 0, None), np.clip(qy, 0, None)) + np.clip(np.maximum(qx, qy), None, 0.0)
            return (_ramp(d, w), z)
        if t == 'disc':
            return (_ramp(np.hypot(x - e['center'][0], y - e['center'][1]) - e['radius'], w), z)
        if t == 'ring':
            rr = np.hypot(x - e['center'][0], y - e['center'][1])
            rc, hw = (0.5 * (e['r_in'] + e['r_out']), 0.5 * (e['r_out'] - e['r_in']))
            return (_ramp(np.abs(rr - rc) - hw, w), z)
        if t in ('fiducial', 'xcorner'):
            a = math.radians(float(e.get('angle_deg', 0.0))) if t == 'xcorner' else 0.0
            dx, dy = (x - e['center'][0], y - e['center'][1])
            hs = float(e['half_size'])
            u = (math.cos(a) * dx + math.sin(a) * dy) / hs
            v = (-math.sin(a) * dx + math.cos(a) * dy) / hs
            wn = w / hs
            Iu, Iv = (_box1d(-1.0, 1.0, u, wn), _box1d(-1.0, 1.0, v, wn))
            Su = _box1d(0.0, 1.0, u, wn) - _box1d(-1.0, 0.0, u, wn)
            Sv = _box1d(0.0, 1.0, v, wn) - _box1d(-1.0, 0.0, v, wn)
            sig = 1.0 if e['phase'] == 'A' else -1.0
            return (0.5 * (Iu * Iv + sig * Su * Sv), z)
        if t == 'star':
            dx, dy = (x - e['center'][0], y - e['center'][1])
            r = np.hypot(dx, dy)
            phi = np.arctan2(dy, dx)
            n = float(e['n_cycles'])
            mid, amp = (0.5 * (self.ink + self.paper), 0.5 * (self.paper - self.ink))
            rs = np.clip(r, 1e-12, None)
            if e.get('profile', 'sine') == 'sine':
                if w > 1e-15:
                    arg = np.clip(n * w / (2.0 * rs), None, math.pi)
                    att = np.where(arg > 1e-09, np.sin(arg) / np.clip(arg, 1e-09, None), 1.0)
                else:
                    att = np.ones_like(r)
                sv = mid + amp * np.cos(n * phi) * att
            else:
                k = n / math.pi
                tt = phi * k
                frac = tt - np.floor(tt)
                dist = np.minimum(frac, 1.0 - frac) / k * rs
                par = np.remainder(np.floor(tt), 2.0) < 0.5
                cov = np.clip(0.5 + dist / max(w, 1e-15), 0.0, 1.0)
                sv = self.paper + (self.ink - self.paper) * np.where(par, cov, 1.0 - cov)
            sv = np.where(r < e['r_in'], mid, sv)
            return (z, (sv - self.paper) * _ramp(r - e['radius'], w))
        if t == 'noise_patch':
            return (z, self._noise_delta(e, x, y, w))
        return (z, z)

    def _noise_delta(self, e: Mapping, x: np.ndarray, y: np.ndarray, w: float) -> np.ndarray:
        c, n = (float(e['cell']), int(e['n']))
        key = int(e['id'])
        if key not in self._noise:
            self._noise[key] = noise_values(e['seed'], e['patch_id'], n, e['kind'], self.ink, self.paper) - self.paper
        vals = self._noise[key].reshape(-1)
        x0, y0 = (e['center'][0] - 0.5 * n * c, e['center'][1] - 0.5 * n * c)
        u, v = ((x - x0) / c, (y - y0) / c)
        wn = w / c
        if wn <= 1e-15:
            i, j = (np.floor(u), np.floor(v))
            ok = (i >= 0) & (i < n) & (j >= 0) & (j < n)
            idx = (np.clip(j, 0, n - 1) * n + np.clip(i, 0, n - 1)).astype(np.int64)
            return np.where(ok, vals[idx], 0.0)
        h = 0.5 * wn
        K = int(math.ceil(wn)) + 1
        i0, j0 = (np.floor(u - h), np.floor(v - h))
        acc = np.zeros_like(u)
        for a in range(K):
            ia = i0 + a
            ox = np.clip(np.minimum(u + h, ia + 1.0) - np.maximum(u - h, ia), 0.0, None) / wn
            okx = (ia >= 0) & (ia < n)
            for bb in range(K):
                jb = j0 + bb
                oy = np.clip(np.minimum(v + h, jb + 1.0) - np.maximum(v - h, jb), 0.0, None) / wn
                ok = okx & (jb >= 0) & (jb < n)
                idx = (np.clip(jb, 0, n - 1) * n + np.clip(ia, 0, n - 1)).astype(np.int64)
                acc = acc + np.where(ok, vals[idx], 0.0) * ox * oy
        return acc

    def lattice_ink(self, L: Mapping, x: np.ndarray, y: np.ndarray, w: float) -> np.ndarray:
        if L['type'] == 'dot_lattice':
            p = float(L['pitch'])
            ox, oy = L['origin']
            (i_lo, i_hi), (j_lo, j_hi) = L['index_range']
            i = np.clip(np.round((x - ox) / p), i_lo, i_hi)
            j = np.clip(np.round((y - oy) / p), j_lo, j_hi)
            return _ramp(np.hypot(x - (ox + i * p), y - (oy + j * p)) - float(L['radius']), w)
        if L['type'] == 'checkerboard':
            s = float(L['square'])
            a = math.radians(L['angle_deg'])
            ox, oy = L['origin']
            dx, dy = (x - ox, y - oy)
            xb = (math.cos(a) * dx + math.sin(a) * dy) / s
            yb = (-math.sin(a) * dx + math.cos(a) * dy) / s
            h = 0.5 * w / s
            sig = 1.0 if int(L.get('dark_parity', 0)) == 0 else -1.0
            dark = 0.5 * (1.0 + sig * _sq_avg(xb, h) * _sq_avg(yb, h))
            ex, ey = L['extent']
            inside = _box1d(-ex, ex, x, w) * _box1d(-ey, ey, y, w)
            for k0, k1, k2, k3 in L.get('knockouts', []):
                inside = inside * (1.0 - _box1d(k0, k2, x, w) * _box1d(k1, k3, y, w))
            return dark * inside
        return np.zeros_like(x)

    def radiance(self, x: np.ndarray, y: np.ndarray, w: float=0.0) -> np.ndarray:
        x = np.asarray(x, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        ink, delta = (np.zeros_like(x), np.zeros_like(x))
        for e in self.elements:
            a, d = self.ink_of(e, x, y, w)
            ink, delta = (ink + a, delta + d)
        for L in self.lattices:
            ink = ink + self.lattice_ink(L, x, y, w)
        return self.paper + (self.ink - self.paper) * np.clip(ink, 0.0, 1.0) + delta

@dataclass
class IdealFrame:
    fx: float
    fy: float
    cx: float
    cy: float
    T: float
    roll_deg: float = 0.0
    offset: tuple = (0.0, 0.0)

    @classmethod
    def of(cls, template: LensState, framing: Mapping) -> 'IdealFrame':
        return cls(float(template.fx), float(template.fy), float(template.cx), float(template.cy), float(framing['half_diag_tan']), float(framing.get('roll_deg', 0.0)), tuple((float(v) for v in framing.get('offset_cu') or (0.0, 0.0))))

    def to_px(self, xy: np.ndarray) -> np.ndarray:
        xy = np.asarray(xy, dtype=np.float64).reshape(-1, 2)
        c, s = (math.cos(math.radians(self.roll_deg)), math.sin(math.radians(self.roll_deg)))
        xs, ys = (xy[:, 0] - self.offset[0], xy[:, 1] - self.offset[1])
        u, v = (self.T * (c * xs - s * ys), self.T * (s * xs + c * ys))
        return np.stack([self.cx + self.fx * u, self.cy + self.fy * v], 1)

    def to_cu(self, x_px: np.ndarray, y_px: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        u, v = ((np.asarray(x_px, np.float64) - self.cx) / self.fx, (np.asarray(y_px, np.float64) - self.cy) / self.fy)
        c, s = (math.cos(math.radians(self.roll_deg)), math.sin(math.radians(self.roll_deg)))
        xr, yr = (u / self.T, v / self.T)
        return (c * xr + s * yr + self.offset[0], -s * xr + c * yr + self.offset[1])

    @property
    def px_per_cu(self) -> float:
        return 0.5 * (self.fx + self.fy) * self.T

def rasterize_ideal(layout: Mapping, frame: IdealFrame, H: int, W: int, *, supersample: int=4) -> np.ndarray:
    pat = LayoutPattern(layout)
    ss = int(supersample)
    off = (np.arange(ss) + 0.5) / ss - 0.5
    w = 1.0 / (frame.px_per_cu * ss)
    ink = np.zeros((H * ss, W * ss), dtype=np.float32)
    delta = np.zeros_like(ink)
    xs_all = (np.arange(W)[:, None] + off[None, :]).reshape(-1)
    ys_all = (np.arange(H)[:, None] + off[None, :]).reshape(-1)
    if pat.bbox.size:
        for k, e in enumerate(pat.elements):
            x0, y0, x1, y1 = pat.bbox[k]
            pad = 2.0 * w
            cps = frame.to_px(np.array([[x0 - pad, y0 - pad], [x1 + pad, y0 - pad], [x1 + pad, y1 + pad], [x0 - pad, y1 + pad]]))
            i0 = int(np.clip(np.floor((cps[:, 0].min() + 0.5) * ss) - 1, 0, W * ss))
            i1 = int(np.clip(np.ceil((cps[:, 0].max() + 0.5) * ss) + 1, 0, W * ss))
            j0 = int(np.clip(np.floor((cps[:, 1].min() + 0.5) * ss) - 1, 0, H * ss))
            j1 = int(np.clip(np.ceil((cps[:, 1].max() + 0.5) * ss) + 1, 0, H * ss))
            if i1 <= i0 or j1 <= j0:
                continue
            X, Y = np.meshgrid(xs_all[i0:i1], ys_all[j0:j1])
            xc, yc = frame.to_cu(X, Y)
            a, d = pat.ink_of(e, xc, yc, w)
            ink[j0:j1, i0:i1] += a.astype(np.float32)
            delta[j0:j1, i0:i1] += d.astype(np.float32)
    if pat.lattices:
        rows = max(1, int(2000000 // max(1, W * ss)))
        for j0 in range(0, H * ss, rows):
            j1 = min(H * ss, j0 + rows)
            X, Y = np.meshgrid(xs_all, ys_all[j0:j1])
            xc, yc = frame.to_cu(X, Y)
            for L in pat.lattices:
                ink[j0:j1] += pat.lattice_ink(L, xc, yc, w).astype(np.float32)
    val = pat.paper + (pat.ink - pat.paper) * np.clip(ink, 0.0, 1.0) + delta
    return val.reshape(H, ss, W, ss).mean(axis=(1, 3)).astype(np.float32)

def _ideal_r_az(p: np.ndarray, template: LensState) -> tuple[float, float]:
    dx, dy = (float(p[0] - template.cx), float(p[1] - template.cy))
    return (math.hypot(dx, dy) / float(template.sensor.rho_max_px), math.degrees(math.atan2(dy, dx)))

def _roi_box(cx: float, cy: float, hx: float, hy: float, W: int, H: int) -> list[int]:
    return [int(max(0, math.floor(cx - hx))), int(max(0, math.floor(cy - hy))), int(min(W, math.ceil(cx + hx) + 1)), int(min(H, math.ceil(cy + hy) + 1))]

def chart_meta_from_layout(layout: Mapping, framing: Mapping, template: LensState, *, frame_margin_px: float=2.0) -> tuple[dict, dict]:
    H, W = (int(template.sensor.height_px), int(template.sensor.width_px))
    fr = IdealFrame.of(template, framing)
    s = fr.px_per_cu
    roll = fr.roll_deg
    px_nom = float(layout['frame']['px_cu_nominal'])
    targets: list[dict] = []
    dropped: dict[str, int] = {}

    def inside(c: np.ndarray, half: float) -> bool:
        return c[0] - half >= frame_margin_px and c[1] - half >= frame_margin_px and (c[0] + half <= W - 1 - frame_margin_px) and (c[1] + half <= H - 1 - frame_margin_px)

    def add(t: dict, half: float) -> None:
        c = np.asarray(t['center_px'], dtype=np.float64)
        if not inside(c, half):
            dropped[t['type']] = dropped.get(t['type'], 0) + 1
            return
        r, az = _ideal_r_az(c, template)
        t.update(id=len(targets), r=r, azimuth_deg=az, roi=_roi_box(c[0], c[1], half, half, W, H))
        targets.append(t)
    for e in layout['elements']:
        typ = e['type']
        c = fr.to_px(np.asarray(e['center']))[0]
        if typ == 'disc':
            rad_nom = float(e['radius']) / px_nom
            sub = e.get('subtype') or ('dot' if rad_nom <= DOT_MAX_RADIUS_PX else 'circle')
            kind = 'dot' if sub in ('dot', 'micro_dot') and rad_nom <= DOT_MAX_RADIUS_PX else 'disc'
            rp = float(e['radius']) * s
            add({'type': kind, 'center_px': c.tolist(), 'radius_px': rp, 'polarity': e.get('polarity', 'dark'), 'sub': sub, 'layout_id': e['id'], 'corner': e.get('corner')}, rp + 2.0)
        elif typ == 'ring':
            ro, ri = (float(e['r_out']) * s, float(e['r_in']) * s)
            add({'type': 'ring', 'center_px': c.tolist(), 'radius_px': ro, 'r_in_px': ri, 'r_out_px': ro, 'layout_id': e['id']}, ro + 2.0)
        elif typ == 'square':
            side = float(e['side']) * s
            ang = float(e['angle_deg']) + roll
            corners = fr.to_px(np.asarray(e['corners']))
            edges = []
            for ed in e.get('edges', []):
                p0, p1, ce = fr.to_px(np.asarray([ed['p0'], ed['p1'], ed['center']]))
                er, eaz = _ideal_r_az(ce, template)
                edges.append({'name': ed['name'], 'p0_px': p0.tolist(), 'p1_px': p1.tolist(), 'center_px': ce.tolist(), 'edge_angle_deg': float(ed['edge_angle_deg']) + roll, 'normal_angle_deg': float(ed['normal_angle_deg']) + roll, 'orientation': ed.get('orientation'), 'slant_deg': ed.get('slant_deg'), 'mtf_direction': ed.get('mtf_direction'), 'r': er, 'azimuth_deg': eaz, 'roi_rect': {'center_px': ce.tolist(), 'length_px': 0.6 * side, 'width_px': 0.8 * side, 'angle_deg': float(ed['edge_angle_deg']) + roll}, 'roi': _roi_box(ce[0], ce[1], 0.5 * side, 0.5 * side, W, H)})
            half = 0.5 * side * (abs(math.cos(math.radians(ang))) + abs(math.sin(math.radians(ang))))
            add({'type': 'slanted_square', 'center_px': c.tolist(), 'side_px': side, 'angle_deg': ang, 'corners_px': corners.tolist(), 'edges': edges, 'layout_id': e['id'], 'corner': e.get('corner')}, half + 2.0)
        elif typ == 'star':
            rp = float(e['radius']) * s
            add({'type': 'star', 'center_px': c.tolist(), 'radius_px': rp, 'r_in_px': float(e['r_in']) * s, 'n_cycles': int(e['n_cycles']), 'layout_id': e['id']}, rp + 2.0)
        elif typ == 'paper_patch':
            b = e['bbox']
            cs = fr.to_px(np.array([[b[0], b[1]], [b[2], b[3]]]))
            hx, hy = (0.5 * abs(cs[1, 0] - cs[0, 0]), 0.5 * abs(cs[1, 1] - cs[0, 1]))
            t = {'type': 'bg_patch', 'center_px': c.tolist(), 'level': float(layout['levels']['paper']), 'layout_id': e['id']}
            cc = np.asarray(t['center_px'])
            if inside(cc, max(hx, hy)):
                r, az = _ideal_r_az(cc, template)
                t.update(id=len(targets), r=r, azimuth_deg=az, roi=_roi_box(cc[0], cc[1], hx, hy, W, H))
                targets.append(t)
            else:
                dropped['bg_patch'] = dropped.get('bg_patch', 0) + 1
        elif typ in ('fiducial', 'xcorner'):
            hs = float(e['half_size']) * s
            add({'type': typ, 'center_px': c.tolist(), 'half_size_px': hs, 'phase': e.get('phase'), 'angle_deg': float(e.get('angle_deg', 0.0)) + roll, 'layout_id': e['id']}, hs + 2.0)
        elif typ == 'noise_patch':
            hs = 0.5 * float(e['side']) * s
            add({'type': 'noise_patch', 'center_px': c.tolist(), 'half_size_px': hs, 'layout_id': e['id']}, hs + 2.0)
    for L in layout.get('lattices', []):
        if L['type'] == 'dot_lattice':
            rp = float(L['radius']) * s
            for i, j, x, y in L['members']:
                c = fr.to_px(np.array([x, y]))[0]
                add({'type': 'dot', 'center_px': c.tolist(), 'radius_px': rp, 'polarity': L.get('polarity', 'dark'), 'sub': 'dot', 'lattice': [int(i), int(j)]}, rp + 2.0)
        elif L['type'] == 'checkerboard':
            for i, j, x, y in L['members']:
                c = fr.to_px(np.array([x, y]))[0]
                add({'type': 'xcorner', 'center_px': c.tolist(), 'half_size_px': 0.5 * float(L['square']) * s, 'lattice': [int(i), int(j)]}, 2.0)
    dots = np.asarray([t['center_px'] for t in targets if t['type'] == 'dot'], dtype=np.float64).reshape(-1, 2)
    meta: dict[str, Any] = {'chart': str(layout['chart_id']), 'source': 'chart_zoo layout (capture set) -> v0 chart meta, ideal frame', 'H': H, 'W': W, 'channels': 1, 'cx': float(template.cx), 'cy': float(template.cy), 'rho_max': float(template.sensor.rho_max_px), 'lo': float(layout['levels']['ink']), 'hi': float(layout['levels']['paper']), 'background': float(layout['levels']['paper']), 'targets': targets, 'px_per_cu': s, 'framing': {k: framing.get(k) for k in ('half_diag_tan', 'roll_deg', 'offset_cu', 'overfill')}}
    if len(dots):
        rad = [t['radius_px'] for t in targets if t['type'] == 'dot']
        meta['dot_radius_px'] = float(np.median(rad))
        if len(dots) >= 2:
            d2 = ((dots[:, None, :] - dots[None, :, :]) ** 2).sum(-1) if len(dots) <= 3000 else None
            if d2 is not None:
                np.fill_diagonal(d2, np.inf)
                meta['subcell_px'] = float(np.median(np.sqrt(d2.min(1))))
    by = {}
    for t in targets:
        by[t['type']] = by.get(t['type'], 0) + 1
    meta['by_type'] = by
    rr = [t['r'] for t in targets if t['type'] in PSF_TYPES]
    info = {'n_targets': len(targets), 'by_type': by, 'dropped_outside_ideal_frame': dropped, 'targets_r_max_ideal': float(max(rr)) if rr else None, 'px_per_cu': s, 'note': "targets beyond the template's ideal H x W frame are dropped (v0 pastes an H x W chart on paper)"}
    return (meta, info)

def chart_inputs(bundle: CaptureBundle, template: LensState, *, supersample: int=4) -> tuple[dict, np.ndarray, dict]:
    meta, info = chart_meta_from_layout(bundle.layout, bundle.framing, template)
    H, W = (int(template.sensor.height_px), int(template.sensor.width_px))
    ideal = rasterize_ideal(bundle.layout, IdealFrame.of(template, bundle.framing), H, W, supersample=supersample)
    info['ideal_raster'] = {'supersample': int(supersample), 'min': float(ideal.min()), 'max': float(ideal.max())}
    return (meta, ideal[..., None], info)

def summary_json(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=lambda o: o.tolist() if hasattr(o, 'tolist') else str(o)))
