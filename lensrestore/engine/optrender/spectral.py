from __future__ import annotations
import hashlib
import json
import math
from typing import Optional, Sequence
import numpy as np
CHANNELS = ('R', 'G', 'B')
GH3_NODES = (-math.sqrt(3.0), 0.0, math.sqrt(3.0))
GH3_WEIGHTS = (1.0 / 6.0, 2.0 / 3.0, 1.0 / 6.0)
DEFAULT_CHANNELS = {'R': (0.605, 0.022), 'G': (0.54, 0.03), 'B': (0.465, 0.022)}
LEGACY_REFERENCE_UM = (0.605, 0.54, 0.465)

def gauss_hermite_rule(n: int) -> tuple[np.ndarray, np.ndarray]:
    if n == 3:
        return (np.array(GH3_NODES), np.array(GH3_WEIGHTS))
    x, w = np.polynomial.hermite_e.hermegauss(int(n))
    return (x, w / w.sum())

def gauss_rule(x: np.ndarray, w: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    x = np.asarray(x, dtype=np.float64)
    w = np.asarray(w, dtype=np.float64)
    W = w.sum()
    if W <= 0 or n < 1:
        raise ValueError('gauss_rule needs a positive measure and n >= 1')
    mu = float((w * x).sum() / W)
    sd = float(math.sqrt((w * (x - mu) ** 2).sum() / W)) or 1.0
    t = (x - mu) / sd
    a, b = ([], [])
    p_prev = np.zeros_like(t)
    p = np.full_like(t, 1.0 / math.sqrt(W))
    b_k = 0.0
    for k in range(n):
        a_k = float((w * t * p * p).sum())
        a.append(a_k)
        if k == n - 1:
            break
        q = (t - a_k) * p - b_k * p_prev
        b_k = float(math.sqrt((w * q * q).sum()))
        if b_k <= 1e-300:
            raise ValueError(f'measure supports fewer than {n} nodes')
        b.append(b_k)
        p_prev, p = (p, q / b_k)
    J = np.diag(a) + np.diag(b, 1) + np.diag(b, -1)
    ev, evec = np.linalg.eigh(J)
    return (mu + sd * ev, W * evec[0, :] ** 2)

def _logistic(z):
    return 1.0 / (1.0 + np.exp(-np.asarray(z, dtype=np.float64)))

def _curve(spec: dict, lam_nm: np.ndarray) -> np.ndarray:
    t = spec['type']
    if t == 'gaussian':
        return float(spec['peak']) * np.exp(-0.5 * ((lam_nm - spec['centre_nm']) / spec['sigma_nm']) ** 2)
    if t == 'asym_gaussian':
        s = np.where(lam_nm < spec['centre_nm'], spec['sigma_left_nm'], spec['sigma_right_nm'])
        return float(spec.get('base', 0.0)) + float(spec['peak']) * np.exp(-0.5 * ((lam_nm - spec['centre_nm']) / s) ** 2)
    if t == 'logistic_longpass':
        return float(spec.get('base', 0.0)) + float(spec['peak']) * _logistic((lam_nm - spec['edge_nm']) / spec['width_nm'])
    if t == 'logistic_bandpass':
        return float(spec['t_max']) * _logistic((lam_nm - spec['uv_edge_nm']) / spec['uv_width_nm']) * _logistic(-(lam_nm - spec['ir_edge_nm']) / spec['ir_width_nm'])
    raise ValueError(f'unknown spectral curve type {t!r}')

def sensor_spectral_config(sensor_cfg: Optional[dict]=None) -> dict:
    if sensor_cfg is None:
        from lensrestore.engine.optrender.sensor import load_sensor_config
        sensor_cfg = load_sensor_config()
    blk = sensor_cfg.get('spectral')
    if not blk:
        raise KeyError("sensor config has no 'spectral' block (renderer 1.1 needs the representative curves)")
    return blk

def spectral_config_sha(blk: dict) -> str:
    return hashlib.sha256(json.dumps(blk, sort_keys=True, default=str).encode()).hexdigest()

def channel_responses(blk: dict) -> tuple[np.ndarray, np.ndarray, dict]:
    g = blk.get('grid_nm', [380, 720, 1])
    lam = np.arange(float(g[0]), float(g[1]) + 1e-09, float(g[2]))
    ir = _curve(blk['ir_cut'], lam)
    qe = _curve(blk['silicon_qe'], lam)
    cfa = np.stack([_curve(blk['cfa'][ch], lam) for ch in CHANNELS], 0)
    resp = cfa * (qe * ir)[None]
    if blk.get('photon_weighting', True):
        resp = resp * (lam / 550.0)[None]
    return (lam, resp, {'ir_cut': ir, 'silicon_qe': qe, 'cfa': cfa})

def channel_stats(lam_nm: np.ndarray, resp: np.ndarray) -> list[dict]:
    out = []
    for c in range(resp.shape[0]):
        w = resp[c] / resp[c].sum()
        mu = float((w * lam_nm).sum())
        sd = float(math.sqrt((w * (lam_nm - mu) ** 2).sum()))
        cdf = np.cumsum(w)
        q = [float(np.interp(p, cdf, lam_nm)) for p in (0.01, 0.05, 0.5, 0.95, 0.99)]
        out.append({'channel': CHANNELS[c], 'centroid_nm': mu, 'sigma_nm': sd, 'q01_q05_q50_q95_q99_nm': q})
    return out

class SpectralModel:

    def __init__(self, channels: Sequence[str]=CHANNELS, centres_um: Sequence[float]=(0.605, 0.54, 0.465), sigmas_um: Sequence[float]=(0.022, 0.03, 0.022), rule: str='gauss-hermite-3', wavelengths_um=None, channel_of=None, weights=None, ref_index=None, info: Optional[dict]=None):
        self.channels = tuple(channels)
        self.centres_um = tuple((float(v) for v in centres_um))
        self.sigmas_um = tuple((float(v) for v in sigmas_um))
        self.rule = str(rule)
        self.info = dict(info or {})
        if wavelengths_um is None:
            if not self.rule.startswith('gauss-hermite-'):
                raise ValueError(f'rule {self.rule!r} needs explicit wavelengths / weights')
            n = int(self.rule.rsplit('-', 1)[1])
            xn, wn = gauss_hermite_rule(n)
            wl, ch, w, ref = ([], [], [], [])
            for c, (mu, sg) in enumerate(zip(self.centres_um, self.sigmas_um)):
                j0 = len(wl)
                for x, a in zip(xn, wn):
                    wl.append(mu + sg * x)
                    ch.append(c)
                    w.append(a)
                ref.append(j0 + int(np.argmin(np.abs(xn))))
            self.wavelengths_um = np.round(np.array(wl, dtype=np.float64), 6)
            self.channel_of = np.array(ch, dtype=np.int64)
            self.weights = np.array(w, dtype=np.float64)
            self.ref_index = np.array(ref, dtype=np.int64)
        else:
            self.wavelengths_um = np.asarray(wavelengths_um, dtype=np.float64)
            self.channel_of = np.asarray(channel_of, dtype=np.int64)
            self.weights = np.asarray(weights, dtype=np.float64)
            self.ref_index = np.asarray(ref_index, dtype=np.int64)
        for c in range(len(self.channels)):
            m = self.channel_of == c
            if not m.any() or abs(self.weights[m].sum() - 1.0) > 1e-09:
                raise ValueError(f'channel {c}: weights must sum to 1')
            if self.channel_of[self.ref_index[c]] != c:
                raise ValueError(f'channel {c}: reference wavelength belongs to another channel')

    @property
    def n_channels(self) -> int:
        return len(self.channels)

    @property
    def n_wavelengths(self) -> int:
        return len(self.wavelengths_um)

    def channel_members(self, c: int) -> np.ndarray:
        return np.flatnonzero(self.channel_of == c)

    def ref_wavelength(self, c: int) -> float:
        return float(self.wavelengths_um[self.ref_index[c]])

    def counts(self) -> list[int]:
        return [int((self.channel_of == c).sum()) for c in range(self.n_channels)]

    def to_dict(self) -> dict:
        d = {'channels': list(self.channels), 'centres_um': list(self.centres_um), 'sigmas_um': list(self.sigmas_um), 'rule': self.rule, 'wavelengths_um': self.wavelengths_um.tolist(), 'channel_of': self.channel_of.tolist(), 'weights': self.weights.tolist(), 'ref_index': self.ref_index.tolist(), 'counts': self.counts(), 'scene_assumption': 'spectrally flat (grey) radiance within each channel band' + ('; equal-energy grey, photon-weighted response' if self.rule == 'response-gauss' else '')}
        if self.info:
            d['info'] = self.info
        return d

    @classmethod
    def from_dict(cls, d: dict) -> 'SpectralModel':
        rule = d.get('rule', 'gauss-hermite-3')
        if rule.startswith('gauss-hermite-'):
            return cls(channels=tuple(d['channels']), centres_um=tuple(d['centres_um']), sigmas_um=tuple(d['sigmas_um']), rule=rule)
        return cls(channels=tuple(d['channels']), centres_um=tuple(d.get('centres_um', ())), sigmas_um=tuple(d.get('sigmas_um', ())), rule=rule, wavelengths_um=d['wavelengths_um'], channel_of=d['channel_of'], weights=d['weights'], ref_index=d['ref_index'], info=d.get('info'))

    def __repr__(self) -> str:
        return f'SpectralModel({self.rule}, counts={self.counts()}, refs={[round(self.ref_wavelength(c), 4) for c in range(self.n_channels)]})'

def default_spectral() -> SpectralModel:
    return SpectralModel()

def legacy_spectral(n: int=3) -> SpectralModel:
    return SpectralModel(rule=f'gauss-hermite-{int(n)}')

def channel_rule(lam_nm: np.ndarray, resp_c: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    x, w = gauss_rule(lam_nm, resp_c, int(n))
    return (x * 0.001, w / w.sum())

def response_spectral(counts: Sequence[int], sensor_cfg: Optional[dict]=None, info: Optional[dict]=None) -> SpectralModel:
    blk = sensor_spectral_config(sensor_cfg)
    lam, resp, _ = channel_responses(blk)
    stats = channel_stats(lam, resp)
    wl, ch, w, ref = ([], [], [], [])
    for c, K in enumerate(counts):
        x, a = channel_rule(lam, resp[c], int(K))
        j0 = len(wl)
        wl += list(x)
        ch += [c] * len(x)
        w += list(a)
        ref.append(j0 + int(np.argmin(np.abs(x * 1000.0 - stats[c]['centroid_nm']))))
    inf = {'status': blk.get('status', 'REPRESENTATIVE'), 'config_sha256': spectral_config_sha(blk), 'channel_stats': stats, 'photon_weighting': bool(blk.get('photon_weighting', True))}
    inf.update(info or {})
    return SpectralModel(channels=CHANNELS, centres_um=tuple((s['centroid_nm'] * 0.001 for s in stats)), sigmas_um=tuple((s['sigma_nm'] * 0.001 for s in stats)), rule='response-gauss', wavelengths_um=np.round(np.array(wl), 7), channel_of=ch, weights=w, ref_index=ref, info=inf)
