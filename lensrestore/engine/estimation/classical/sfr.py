from __future__ import annotations
import math
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional, Sequence, Union
import numpy as np
import torch
__all__ = ['EdgeSFR', 'esfr', 'edge_sfr_from_geometry', 'measure_chart_sfr', 'psf_edge_mtf', 'sfr_field_summary', 'mtf50_from_curve']

@dataclass
class EdgeSFR:
    freq: np.ndarray
    sfr: np.ndarray
    mtf50: float
    mtf_nyquist: float
    edge_angle_deg: float
    normal_angle_deg: float
    center_xy: tuple[float, float]
    n_px: int
    ok: bool = True
    message: str = ''
    esf: np.ndarray = field(default_factory=lambda: np.zeros(0))
    lsf: np.ndarray = field(default_factory=lambda: np.zeros(0))
    r: float = float('nan')
    azimuth_deg: float = float('nan')
    normal_to_radial_deg: float = float('nan')
    direction: str = 'undefined'
    target_id: int = -1
    edge_name: str = ''
    channel: int = -1

    def summary(self) -> dict:
        return {'target_id': self.target_id, 'edge': self.edge_name, 'r': self.r, 'direction': self.direction, 'mtf50_cyc_px': self.mtf50, 'mtf_nyquist': self.mtf_nyquist, 'ok': self.ok, 'edge_angle_deg': self.edge_angle_deg, 'n_px': self.n_px}

def mtf50_from_curve(freq: np.ndarray, mtf: np.ndarray, level: float=0.5) -> float:
    m = np.asarray(mtf, dtype=np.float64)
    below = np.flatnonzero(m < level)
    if len(below) == 0:
        return float('nan')
    i = int(below[0])
    if i == 0:
        return 0.0
    f0, f1, m0, m1 = (freq[i - 1], freq[i], m[i - 1], m[i])
    return float(f0 + (m0 - level) * (f1 - f0) / max(m0 - m1, 1e-12))

def _hamming(n: int, centre: float, half: float) -> np.ndarray:
    x = (np.arange(n) - centre) / max(half, 1e-06)
    w = 0.54 + 0.46 * np.cos(np.pi * np.clip(x, -1.0, 1.0))
    return np.where(np.abs(x) <= 1.0, w, 0.08)

def esfr(img: np.ndarray, center: Sequence[float], tangent: Sequence[float], normal: Sequence[float], half_length: float, half_width: float, *, oversample: int=4, n_fft: Optional[int]=None, refine: bool=True) -> EdgeSFR:
    img = np.asarray(img, dtype=np.float64)
    H, W = img.shape
    m = np.asarray(center, dtype=np.float64)
    t = np.asarray(tangent, dtype=np.float64)
    t = t / max(np.hypot(*t), 1e-12)
    n = np.asarray(normal, dtype=np.float64)
    n = n - n @ t * t
    n = n / max(np.hypot(*n), 1e-12)
    ext = abs(half_length * t) + abs(half_width * n)
    x0, x1 = (max(int(math.floor(m[0] - ext[0])), 0), min(int(math.ceil(m[0] + ext[0])) + 1, W))
    y0, y1 = (max(int(math.floor(m[1] - ext[1])), 0), min(int(math.ceil(m[1] + ext[1])) + 1, H))
    fail = EdgeSFR(np.zeros(0), np.zeros(0), float('nan'), float('nan'), float('nan'), float('nan'), (float(m[0]), float(m[1])), 0, ok=False)
    if x1 - x0 < 4 or y1 - y0 < 4:
        fail.message = 'ROI outside the image'
        return fail
    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float64)
    du = (xx - m[0]) * t[0] + (yy - m[1]) * t[1]
    dv = (xx - m[0]) * n[0] + (yy - m[1]) * n[1]
    mask = (np.abs(du) <= half_length) & (np.abs(dv) <= half_width)
    sub = img[y0:y1, x0:x1]
    if mask.sum() < 30:
        fail.message = 'too few ROI pixels'
        return fail
    p_line, n_fit = (m.copy(), n.copy())
    if refine:
        vertical = abs(n[0]) >= abs(n[1])
        A = sub if vertical else sub.T
        Mk = mask if vertical else mask.T
        sgn = np.sign(n[0] if vertical else n[1]) or 1.0
        off_scan = x0 if vertical else y0
        off_line = y0 if vertical else x0
        cs, ws, ls = ([], [], [])
        for i in range(A.shape[0]):
            row = Mk[i]
            if row.sum() < 6:
                continue
            idx = np.flatnonzero(row)
            seg = A[i, idx[0]:idx[-1] + 1]
            d = np.diff(seg) * sgn
            if d.size < 4:
                continue
            line_c = off_line + i
            if vertical:
                pred = m[0] - (line_c - m[1]) * n[1] / n[0]
            else:
                pred = m[1] - (line_c - m[0]) * n[0] / n[1]
            pos = off_scan + idx[0] + np.arange(d.size) + 0.5
            win = _hamming(d.size, pred - off_scan - idx[0] - 0.5, 0.5 * d.size)
            dw = np.clip(d, 0.0, None) * win
            s = dw.sum()
            if s <= 1e-12:
                continue
            cs.append(float((dw * pos).sum() / s))
            ws.append(s)
            ls.append(line_c)
        if len(cs) >= 3:
            ls_a, cs_a, ws_a = (np.asarray(ls), np.asarray(cs), np.asarray(ws))
            Amat = np.stack([np.ones_like(ls_a), ls_a], 1) * np.sqrt(ws_a)[:, None]
            coef, *_ = np.linalg.lstsq(Amat, cs_a * np.sqrt(ws_a), rcond=None)
            a, b = (float(coef[0]), float(coef[1]))
            lc = float(np.mean(ls_a))
            if vertical:
                p_line = np.array([a + b * lc, lc])
                tv = np.array([b, 1.0])
            else:
                p_line = np.array([lc, a + b * lc])
                tv = np.array([1.0, b])
            tv /= np.hypot(*tv)
            nv = np.array([tv[1], -tv[0]])
            n_fit = nv if nv @ n >= 0 else -nv
    s_all = (xx - p_line[0]) * n_fit[0] + (yy - p_line[1]) * n_fit[1]
    s = s_all[mask]
    v = sub[mask]
    delta = 1.0 / oversample
    lo = -half_width
    nb = int(math.ceil(2 * half_width / delta))
    bi = np.floor((s - lo) / delta).astype(int)
    ok = (bi >= 0) & (bi < nb)
    cnt = np.bincount(bi[ok], minlength=nb).astype(np.float64)
    tot = np.bincount(bi[ok], weights=v[ok], minlength=nb)
    have = cnt > 0
    if have.sum() < nb // 3:
        fail.message = 'ESF too sparse'
        return fail
    centres = lo + (np.arange(nb) + 0.5) * delta
    esf = np.interp(centres, centres[have], tot[have] / cnt[have])
    first, last = np.flatnonzero(have)[[0, -1]]
    esf = esf[first:last + 1]
    if esf.size < 8:
        fail.message = 'ESF too short'
        return fail
    lsf = np.gradient(esf)
    if np.abs(lsf).sum() <= 1e-12:
        fail.message = 'flat ROI'
        return fail
    lsf_pos = np.clip(lsf, 0.0, None)
    c = float((lsf_pos * np.arange(lsf.size)).sum() / max(lsf_pos.sum(), 1e-12))
    lw = lsf * _hamming(lsf.size, c, 0.5 * lsf.size)
    nf = n_fft or max(256, 1 << int(math.ceil(math.log2(lsf.size * 2))))
    spec = np.abs(np.fft.rfft(lw, n=nf))
    freq = np.fft.rfftfreq(nf, d=delta)
    corr = np.abs(np.sinc(2.0 * freq * delta))
    sfr = spec / max(spec[0], 1e-12) / np.clip(corr, 0.1, None)
    keep = freq <= 1.0 + 1e-09
    freq, sfr = (freq[keep], sfr[keep])
    edge_ang = math.degrees(math.atan2(n_fit[0], -n_fit[1])) % 180.0
    return EdgeSFR(freq=freq, sfr=sfr, mtf50=mtf50_from_curve(freq, sfr), mtf_nyquist=float(np.interp(0.5, freq, sfr)), edge_angle_deg=float(edge_ang), normal_angle_deg=float(math.degrees(math.atan2(n_fit[1], n_fit[0]))), center_xy=(float(p_line[0]), float(p_line[1])), n_px=int(mask.sum()), ok=True, esf=esf, lsf=lsf)

def edge_sfr_from_geometry(img: np.ndarray, p0: Sequence[float], p1: Sequence[float], normal_hint: Sequence[float], *, length_px: float, half_width_px: float, cx: float, cy: float, oversample: int=4) -> EdgeSFR:
    p0, p1 = (np.asarray(p0, dtype=np.float64), np.asarray(p1, dtype=np.float64))
    t = p1 - p0
    t /= max(np.hypot(*t), 1e-12)
    n = np.array([t[1], -t[0]])
    if n @ np.asarray(normal_hint, dtype=np.float64) < 0:
        n = -n
    mid = 0.5 * (p0 + p1)
    res = esfr(img, mid, t, n, 0.5 * length_px, half_width_px, oversample=oversample)
    H, W = np.asarray(img).shape
    rv = np.asarray(res.center_xy if res.ok else mid) - np.array([cx, cy])
    rn = float(np.hypot(*rv))
    res.r = rn / (0.5 * math.hypot(W, H))
    res.azimuth_deg = float(math.degrees(math.atan2(rv[1], rv[0]))) if rn > 1e-09 else 0.0
    if rn > 1e-09:
        nn = np.array([math.cos(math.radians(res.normal_angle_deg)), math.sin(math.radians(res.normal_angle_deg))]) if res.ok else n
        ang = math.degrees(math.acos(min(1.0, abs(float(nn @ rv)) / rn)))
        res.normal_to_radial_deg = ang
        res.direction = 'tangential' if ang <= 45.0 else 'sagittal'
    return res

def measure_chart_sfr(img: Union[np.ndarray, torch.Tensor], chart_meta: Mapping, mapping: Callable[[np.ndarray], np.ndarray], *, cx: float, cy: float, channel: Optional[int]=None, oversample: int=4, types: Sequence[str]=('slanted_square',)) -> list[EdgeSFR]:
    a = img.detach().cpu().numpy() if torch.is_tensor(img) else np.asarray(img)
    if a.ndim == 4:
        a = a[0]
    if a.ndim == 3:
        ch = a.shape[0] // 2 if channel is None else int(channel)
        plane = a[ch]
    else:
        ch, plane = (0, a)
    out: list[EdgeSFR] = []
    for tgt in chart_meta['targets']:
        if tgt['type'] not in types:
            continue
        for e in tgt.get('edges', []):
            pts = mapping(np.asarray([e['p0_px'], e['p1_px'], e['center_px']], dtype=np.float64))
            th = math.radians(float(e['normal_angle_deg']))
            rr = e.get('roi_rect', {})
            L = float(rr.get('length_px', 0.6 * tgt.get('side_px', 10.0)))
            hw = 0.5 * float(rr.get('width_px', 0.8 * tgt.get('side_px', 10.0)))
            mid = pts[2]
            t = pts[1] - pts[0]
            t /= max(np.hypot(*t), 1e-12)
            q0, q1 = (mid - 0.5 * L * t, mid + 0.5 * L * t)
            res = edge_sfr_from_geometry(plane, q0, q1, (math.cos(th), math.sin(th)), length_px=L, half_width_px=hw, cx=cx, cy=cy, oversample=oversample)
            res.target_id, res.edge_name, res.channel = (int(tgt['id']), str(e['name']), int(ch))
            out.append(res)
    return out

def psf_edge_mtf(psf: Union[np.ndarray, torch.Tensor], normal_angle_rad: float, freqs: np.ndarray, *, chart_prefilter: bool=True) -> np.ndarray:
    h = psf.detach().cpu().double().numpy() if torch.is_tensor(psf) else np.asarray(psf, dtype=np.float64)
    k = h.shape[-1]
    c = (np.arange(k) - k // 2).astype(np.float64)
    yy, xx = np.meshgrid(c, c, indexing='ij')
    nx, ny = (math.cos(normal_angle_rad), math.sin(normal_angle_rad))
    proj = (xx * nx + yy * ny).reshape(-1)
    f = np.asarray(freqs, dtype=np.float64)
    otf = (h.reshape(-1)[None, :] * np.exp(-2j * np.pi * f[:, None] * proj[None, :])).sum(1)
    mtf = np.abs(otf) / max(abs(h.sum()), 1e-12)
    if chart_prefilter:
        mtf = mtf * np.abs(np.sinc(f * nx) * np.sinc(f * ny))
    return mtf

def sfr_field_summary(sfrs: Sequence[EdgeSFR], field_r: Sequence[float]) -> dict:
    fr = np.asarray(field_r, dtype=np.float64)
    T = [[] for _ in fr]
    S = [[] for _ in fr]
    for s in sfrs:
        if not s.ok or not np.isfinite(s.mtf50) or (not np.isfinite(s.r)):
            continue
        i = int(np.argmin(np.abs(fr - s.r)))
        (T if s.direction == 'tangential' else S)[i].append(s.mtf50)
    med = lambda v: float(np.median(v)) if v else float('nan')
    return {'field_r': fr.tolist(), 'mtf50_T': [med(v) for v in T], 'mtf50_S': [med(v) for v in S], 'n_T': [len(v) for v in T], 'n_S': [len(v) for v in S]}
