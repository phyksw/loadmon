from __future__ import annotations
import math
from typing import Any, Mapping, Optional
import numpy as np
DEFAULT = {'lam': 0.02, 'weight': 100.0, 'start_px': 7.5, 'hp_px': 3.0, 'lens_error': 0.02, 'lens_error_f0': 0.1, 'lens_error_px': 2.0, 'wrong': 5.8, 'fold': True, 'rays': 48, 'node_step': 4, 'device': 'auto'}
BLOCK = 4
TOL = 0.0001
DF = 1.0 / 96.0
F_FULL, F_MAX = (0.8, 1.1)
T_MAX, DT = (40.0, 0.5)

def options(opt: Any) -> Optional[dict]:
    if opt is None or opt is False:
        return None
    d = dict(DEFAULT)
    if isinstance(opt, Mapping):
        bad = sorted(set(opt) - set(DEFAULT))
        if bad:
            raise ValueError(f'edge_fit: unknown keys {bad} (known: {sorted(DEFAULT)})')
        d.update({k: type(DEFAULT[k])(v) for k, v in opt.items()})
    elif opt is not True:
        raise ValueError('edge_fit must be true, null or a dict')
    if not (d['lam'] > 0 and d['weight'] > 0 and (d['start_px'] > 0) and (d['hp_px'] > 0) and (d['lens_error'] >= 0) and (d['lens_error_f0'] > 0) and (d['lens_error_px'] > 0) and (d['wrong'] >= 1) and (d['rays'] >= 8) and (d['node_step'] >= 1) and (d['device'] in ('auto', 'cpu', 'cuda'))):
        raise ValueError(f'edge_fit: value out of range in {d}')
    return d

def knots(n: int, step: int, first: int=0) -> np.ndarray:
    i = np.arange(n)
    return np.unique(np.r_[0, i[(i + int(first)) % max(1, int(step)) == 0], n - 1])

def spread(K: np.ndarray, iy: np.ndarray, ix: np.ndarray, ny: int, nx: int) -> np.ndarray:

    def line(ii: np.ndarray, n: int) -> tuple:
        if len(ii) == 1:
            return (np.zeros(n, int), np.zeros(n, int), np.zeros(n))
        a = np.clip(np.searchsorted(ii, np.arange(n), side='right') - 1, 0, len(ii) - 2)
        return (a, a + 1, (np.arange(n) - ii[a]) / (ii[a + 1] - ii[a]))
    a, b, q = line(iy, ny)
    q = q.astype(np.float32)[:, None, None, None]
    K = K[a] * (1 - q) + K[b] * q
    a, b, q = line(ix, nx)
    q = q.astype(np.float32)[None, :, None, None]
    return (K[:, a] * (1 - q) + K[:, b] * q).astype(np.complex64)

def ray_plane(opt: Mapping) -> tuple:
    J = int(opt['rays'])
    f = (np.arange(int(round(F_MAX / DF))) + 0.5) * DF
    x = np.clip((f - F_FULL) / (F_MAX - F_FULL), 0.0, 1.0)
    return (np.arange(J) * math.pi / J, f, np.cos(0.5 * math.pi * x) ** 2)

def folded(look: Any, gx: np.ndarray, gy: np.ndarray, fx: np.ndarray, fy: np.ndarray, A: np.ndarray, width: float) -> np.ndarray:
    h = lambda v: np.sinc(v) ** 4 * 3.0 / (2.0 + np.cos(2 * np.pi * v))
    out = np.zeros(gx.shape)
    q2 = (fx ** 2 + fy ** 2)[None]
    for kx in (-1, 0, 1):
        for ky in (-1, 0, 1):
            if kx == 0 and ky == 0:
                continue
            k = np.array([kx, ky], float)
            d = np.einsum('nji,j->ni', A, k) - k
            own = 1.0 - (np.sinc(width * d[:, 0]) * np.sinc(width * d[:, 1])) ** 2
            px, py = (gx - kx, gy - ky)
            tx, ty = (A[:, 0, 0, None] * px + A[:, 1, 0, None] * py, A[:, 0, 1, None] * px + A[:, 1, 1, None] * py)
            out += own[:, None] * np.abs(look(px, py)) ** 2 * q2 / np.maximum(tx ** 2 + ty ** 2, 1e-06)
    inside = (np.abs(fx) <= 0.5) & (np.abs(fy) <= 0.5)
    return out * (h(gx) * h(gy)) ** 2 * inside[None]

class Problem:

    def __init__(self, R: int, N: int, opt: Mapping, b: int=1):
        import torch as t
        self.t, self.R, self.N, self.opt = (t, int(R), int(N), dict(opt))
        dev = opt['device']
        self.dev = ('cuda' if t.cuda.is_available() else 'cpu') if dev == 'auto' else dev
        th, f, end = ray_plane(opt)
        W, start, sw = (float(opt['weight']), float(opt['start_px']) / b, float(opt['lens_error_px']) / b)
        tt = np.arange(-T_MAX, T_MAX + 1e-09, DT)
        u = np.clip((np.abs(tt) - (start - 1.0)) / 2.0, 0.0, 1.0)
        s = u * u * (3 - 2 * u)
        hp = 1.0 - np.exp(-2.0 * math.pi ** 2 * (float(opt['hp_px']) / b) ** 2 * f ** 2)
        C = -1j * np.exp(2j * np.pi * tt[:, None] * f[None]) * (2 * DF / (2 * np.pi * f))[None]
        Ch = C * hp
        g = np.exp(-0.5 * ((tt[:, None] - tt[None]) / sw) ** 2) / (sw * math.sqrt(2 * math.pi)) * DT
        sq = g @ s
        sq[np.abs(tt) > T_MAX - 10] = 1.0
        sig = float(opt['lens_error']) * np.minimum(1.0, f / (float(opt['lens_error_f0']) * b)) * np.exp(-(np.maximum(0.0, f - 0.4) / 0.2) ** 2)
        E = np.concatenate([C * math.sqrt(DT), Ch * np.sqrt(W * DT * s)[:, None]])
        Q = Ch * sig * np.sqrt(W * DT * sq)[:, None]
        y, x = np.mgrid[-R:R + 1, -R:R + 1]
        xy = np.stack([x.ravel(), y.ravel()], 1).astype(np.float64)
        self.J, self.K, self.P = (len(th), len(f), len(xy))
        self.end = end
        self.vden = float(opt['lam']) / (2 * np.pi * f) ** 2 * 2 * DF
        self.wim = (float(opt['wrong']) - 1.0) / (2 * np.pi * f) ** 2 * 2 * DF
        self.werr = self.wim * 0.5 * sig ** 2
        self.wfold = 1.0 / (2 * np.pi * f) ** 2 * 2 * DF
        T = lambda a, d=t.float64: t.as_tensor(np.ascontiguousarray(a), dtype=d, device=self.dev)
        self.T = T
        pair = lambda A: (T(A.conj().T @ A / 2, t.complex128), T(A.conj().T @ A.conj() / 2, t.complex128))
        self.me, self.mq = (pair(E), pair(Q))
        ph = T(2 * math.pi * (f[None, :, None] * (np.stack([np.cos(th), np.sin(th)], 1) @ xy.T)[:, None, :]).reshape(self.J * self.K, self.P))
        self.Z = t.cat([t.cos(ph), -t.sin(ph)])

    def solve(self, hs: np.ndarray, ht: np.ndarray, fold: Optional[np.ndarray]=None, tol: float=TOL, max_iter: int=400) -> tuple:
        t, J, K, P, Z = (self.t, self.J, self.K, self.P, self.Z)
        F, n, c128, f64 = (J * K, hs.shape[0], t.complex128, t.float64)
        h, g0 = (self.T(np.moveaxis(np.asarray(a, np.complex128) * self.end, 0, 2), c128) for a in (hs, ht))
        v = (g0.real ** 2 + g0.imag ** 2) * self.T(self.vden)[None, :, None]
        hc = h.conj()
        wi = self.T(self.wim)[None, :, None]
        we = self.T(self.werr)[None, :, None] + t.zeros_like(v)
        if fold is not None:
            we = we + self.T(np.moveaxis(np.asarray(fold, np.float64), 0, 2)) * self.T(self.wfold)[None, :, None]
        A = h * g0.conj() / g0.abs().clamp_min(1e-09)
        ac = 1j * A.conj()

        def mid(m: tuple, D: Any) -> Any:
            return m[0] @ D + m[1] @ D.conj()

        def back(Y: Any) -> Any:
            Y = Y.reshape(F, -1)
            return Z.T @ t.cat([Y.real, Y.imag])
        B = t.cat([back(hc * mid(self.me, g0) + v), t.ones((P, n), dtype=f64, device=self.dev)], 1)
        p1 = self.me[0] * (hc @ h.transpose(1, 2)) / n + self.mq[0]
        p2 = self.me[1] * (hc @ hc.transpose(1, 2)) / n + self.mq[1]
        a, c = (p1 + p2, 1j * (p1 - p2))
        M = t.cat([t.cat([a.real, c.real], 2), t.cat([a.imag, c.imag], 2)], 1)
        M = M + t.diag_embed(t.cat([v.mean(2), v.mean(2)], 1))
        q11, q12, q22 = ((wi * x).mean(2) for x in (A.imag ** 2, A.imag * A.real, A.real ** 2))
        M = M + t.diag_embed(t.cat([q11, q22], 1) + t.cat([we.mean(2), we.mean(2)], 1))
        i = t.arange(K, device=self.dev)
        M[:, i, K + i] += q12
        M[:, K + i, i] += q12
        Zj = t.cat([Z[:F].reshape(J, K, P), Z[F:].reshape(J, K, P)], 1)
        G = Zj.reshape(-1, P).T @ (M @ Zj).reshape(-1, P)
        del Zj, M
        G = 0.5 * (G + G.T)
        L = t.linalg.cholesky(G + 1e-12 * G.diagonal().mean() * t.eye(P, dtype=f64, device=self.dev))
        h2, hc2, v2, A2, ac2 = (t.cat([x, x], 2) for x in (h, hc, v + we, A, ac))

        def mul(X: Any) -> Any:
            q = Z @ X
            Y = t.complex(q[:F], q[F:]).reshape(J, K, -1)
            return back(hc2 * mid(self.me, h2 * Y) + mid(self.mq, Y) + v2 * Y + ac2 * (wi * (A2 * Y).imag))
        X, r = (t.zeros_like(B), B.clone())
        z = t.cholesky_solve(r, L)
        p, rz = (z.clone(), (r * z).sum(0))
        r0, it = (rz.clone(), 0)
        for it in range(1, max_iter + 1):
            Ap = mul(p)
            al = rz / (p * Ap).sum(0).clamp_min(1e-300)
            X += al * p
            r -= al * Ap
            z = t.cholesky_solve(r, L)
            rn = (r * z).sum(0)
            if float((rn / r0).max()) < tol ** 2:
                break
            p = z + rn / rz.clamp_min(1e-300) * p
            rz = rn
        k = X[:, :n] + (1.0 - X[:, :n].sum(0)) / X[:, n:].sum(0) * X[:, n:]
        return (k.T.reshape(n, 2 * self.R + 1, 2 * self.R + 1).cpu().numpy(), it)
_LAST: dict = {}

def problem(R: int, N: int, opt: Mapping, b: int=1) -> Problem:
    key = (int(R), int(N), int(b), tuple(sorted(((k, str(v)) for k, v in opt.items()))))
    if key not in _LAST:
        _LAST.clear()
        _LAST[key] = Problem(R, N, opt, b)
    return _LAST[key]

def node_filters(hs: np.ndarray, ht: np.ndarray, iy: np.ndarray, ix: np.ndarray, ny: int, nx: int, R: int, N: int, opt: Mapping, b: int=1, info: Optional[dict]=None, fold: Optional[np.ndarray]=None) -> np.ndarray:
    pr = problem(R, N, opt, b)
    my, mx = (len(iy), len(ix))
    k = np.zeros((my, mx, 2 * R + 1, 2 * R + 1))
    steps = []
    for i in range(0, my, BLOCK):
        for j in range(0, mx, BLOCK):
            ii, jj = (np.arange(i, min(my, i + BLOCK)), np.arange(j, min(mx, j + BLOCK)))
            sel = (ii[:, None] * mx + jj[None]).ravel()
            kk, it = pr.solve(hs[sel], ht[sel], None if fold is None else fold[sel])
            k[np.ix_(ii, jj)] = kk.reshape(len(ii), len(jj), 2 * R + 1, 2 * R + 1)
            steps.append(it)
    if info is not None:
        info.update(nodes=my * mx, device=pr.dev, steps_max=int(max(steps)), steps_mean=float(np.mean(steps)))
    q = np.arange(-R, R + 1) % N
    full = np.zeros((my, mx, N, N))
    full[np.ix_(np.arange(my), np.arange(mx), q, q)] = k
    return spread(np.fft.rfft2(full).astype(np.complex64), iy, ix, ny, nx)
