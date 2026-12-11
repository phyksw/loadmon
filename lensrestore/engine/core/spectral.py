from __future__ import annotations
from lensrestore.engine.core.manifest import _rel_to_root
import functools
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping, Optional
import numpy as np
import yaml
from lensrestore.engine.core.manifest import PROJECT_ROOT
SENSOR_CONFIG = __import__('pathlib').Path(__import__('os').environ.get('LENSRESTORE_SENSOR') or PROJECT_ROOT / 'configs' / 'sensors' / 'example.yaml')
CHANNELS = ('R', 'G', 'B')
DEFAULT_K = 3
SPECTRAL_RULE_VERSION = 'gauss_rule/1'

def _sigmoid(z: np.ndarray) -> np.ndarray:
    z = np.asarray(z, dtype=np.float64)
    return 0.5 * (1.0 + np.tanh(0.5 * z))

def curve(spec: Mapping[str, Any], lam_nm: np.ndarray) -> np.ndarray:
    lam = np.asarray(lam_nm, dtype=np.float64)
    t = str(spec['type'])
    if t == 'gaussian':
        return float(spec['peak']) * np.exp(-0.5 * ((lam - float(spec['centre_nm'])) / float(spec['sigma_nm'])) ** 2)
    if t == 'asym_gaussian':
        c = float(spec['centre_nm'])
        s = np.where(lam < c, float(spec['sigma_left_nm']), float(spec['sigma_right_nm']))
        return float(spec.get('base', 0.0)) + float(spec['peak']) * np.exp(-0.5 * ((lam - c) / s) ** 2)
    if t == 'logistic_longpass':
        return float(spec.get('base', 0.0)) + float(spec['peak']) * _sigmoid((lam - float(spec['edge_nm'])) / float(spec['width_nm']))
    if t == 'logistic_bandpass':
        return float(spec['t_max']) * _sigmoid((lam - float(spec['uv_edge_nm'])) / float(spec['uv_width_nm'])) * _sigmoid(-(lam - float(spec['ir_edge_nm'])) / float(spec['ir_width_nm']))
    raise ValueError(f'unknown spectral curve type {t!r}')

def load_sensor_spectral(path: str | Path=SENSOR_CONFIG) -> tuple[dict, str]:
    cfg = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    blk = cfg.get('spectral')
    if not blk:
        raise KeyError(f"{path}: no 'spectral' block")
    sha = hashlib.sha256(json.dumps(blk, sort_keys=True, default=str).encode()).hexdigest()
    return (blk, sha)

def channel_responses(blk: Mapping[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    g = blk.get('grid_nm', [380, 720, 1])
    lam = np.arange(float(g[0]), float(g[1]) + 1e-09, float(g[2]))
    common = curve(blk['ir_cut'], lam) * curve(blk['silicon_qe'], lam)
    resp = np.stack([curve(blk['cfa'][ch], lam) * common for ch in CHANNELS], 0)
    if blk.get('photon_weighting', True):
        resp = resp * (lam / 550.0)[None]
    return (lam, resp)

def gauss_rule_discrete(x: np.ndarray, w: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    x = np.asarray(x, dtype=np.float64).reshape(-1)
    w = np.asarray(w, dtype=np.float64).reshape(-1)
    if np.any(w < 0) or not np.any(w > 0):
        raise ValueError('gauss_rule_discrete needs a non-negative, non-zero measure')
    total = float(w.sum())
    mu = float((w * x).sum() / total)
    sd = float(math.sqrt((w * (x - mu) ** 2).sum() / total)) or 1.0
    t = (x - mu) / sd
    sq = np.sqrt(w / total)
    Q = np.zeros((len(x), n))
    q = sq.copy()
    q /= np.linalg.norm(q)
    alpha, beta = (np.zeros(n), np.zeros(max(n - 1, 0)))
    for k in range(n):
        Q[:, k] = q
        v = t * q
        alpha[k] = float(q @ v)
        v = v - alpha[k] * q - (beta[k - 1] * Q[:, k - 1] if k > 0 else 0.0)
        v = v - Q[:, :k + 1] @ (Q[:, :k + 1].T @ v)
        if k == n - 1:
            break
        b = float(np.linalg.norm(v))
        if b <= 1e-14:
            raise ValueError(f'measure supports fewer than {n} nodes')
        beta[k] = b
        q = v / b
    J = np.diag(alpha) + np.diag(beta, 1) + np.diag(beta, -1)
    ev, evec = np.linalg.eigh(J)
    return (mu + sd * ev, total * evec[0, :] ** 2)

@functools.lru_cache(maxsize=8)
def _sub_cached(path: str, K: int) -> tuple:
    blk, sha = load_sensor_spectral(path)
    lam, resp = channel_responses(blk)
    wl, wt = ([], [])
    for c in range(len(CHANNELS)):
        nodes, weights = gauss_rule_discrete(lam, resp[c], K)
        wl.append(nodes * 0.001)
        wt.append(weights / weights.sum())
    return (np.array(wl), np.array(wt), sha)

def sub_wavelengths(K: int=DEFAULT_K, path: str | Path=SENSOR_CONFIG) -> dict:
    K = int(K)
    if K < 1:
        raise ValueError('K must be >= 1')
    p = Path(path)
    wl, wt, sha = _sub_cached(str(p.resolve()), K)
    try:
        rel = _rel_to_root(p.resolve()).as_posix()
    except ValueError:
        rel = str(p)
    return {'wavelengths_um': wl.copy(), 'weights': wt.copy(), 'K': K, 'source': f"{SPECTRAL_RULE_VERSION}: K={K} Gauss rule of the photon-weighted CFA x QE x IR-cut response of {rel} (spectral block sha256 {sha[:12]}); learning-side quadrature, not the renderer's"}

def channel_centroid_um(spectral: Mapping[str, Any]) -> np.ndarray:
    wl = np.asarray(spectral['wavelengths_um'], dtype=np.float64)
    wt = np.asarray(spectral['weights'], dtype=np.float64)
    return (wl * wt).sum(1) / wt.sum(1)

def replicated_spectral(wavelengths_um, K: int=1, source: Optional[str]=None) -> dict:
    wl = np.asarray(wavelengths_um, dtype=np.float64).reshape(-1, 1)
    return {'wavelengths_um': np.repeat(wl, int(K), 1), 'weights': np.full((wl.shape[0], int(K)), 1.0 / int(K)), 'K': int(K), 'source': source or 'replicated single wavelength per channel'}
