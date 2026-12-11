from __future__ import annotations
from lensrestore.engine.optrender import rescue as _rescue
from lensrestore.engine.optrender import aim as _aim
from lensrestore.engine.optrender import epframe as _ep
import copy
import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence
import numpy as np
import torch
import yaml
DTYPE = torch.float64
N_ASPH = 15

def _num(v: Any) -> float:
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ('inf', '+inf', 'infinity', 'infinite'):
            return math.inf
        if s in ('-inf', '-infinity'):
            return -math.inf
        return float(s)
    return float(v)

def _asph(spec: Any) -> np.ndarray:
    out = np.zeros(N_ASPH)
    if spec is None:
        return out
    if isinstance(spec, dict):
        for k, v in spec.items():
            o = int(str(k).upper().lstrip('A'))
            if o % 2 or o < 2 or o > 2 * N_ASPH:
                raise ValueError(f'bad asphere order {k}')
            out[o // 2 - 1] = float(v)
        return out
    vals = [float(v) for v in spec]
    if len(vals) > N_ASPH - 1:
        raise ValueError('asphere list longer than A4..A30')
    out[1:1 + len(vals)] = vals
    return out

@dataclass
class Surface:
    radius: float
    thickness: float
    conic: float = 0.0
    asph: np.ndarray = field(default_factory=lambda: np.zeros(N_ASPH))
    sd: Optional[float] = None
    is_stop: bool = False
    material: Optional[dict] = None
    comment: str = ''
    role: Optional[str] = None
    extra: dict = field(default_factory=dict)

    @property
    def curvature(self) -> float:
        return 0.0 if math.isinf(self.radius) else 1.0 / self.radius

    @property
    def is_plane(self) -> bool:
        return self.curvature == 0.0 and self.conic == 0.0 and (not np.any(self.asph != 0.0))

    def sag(self, r: np.ndarray) -> np.ndarray:
        r2 = np.asarray(r, dtype=np.float64) ** 2
        c, k = (self.curvature, self.conic)
        z = c * r2 / (1.0 + np.sqrt(np.clip(1.0 - (1.0 + k) * c * c * r2, 0.0, None)))
        p = np.ones_like(r2)
        for m in range(N_ASPH):
            p = p * r2
            z = z + self.asph[m] * p
        return z

@dataclass
class Prescription:
    name: str
    surfaces: list[Surface]
    fno: Optional[float] = None
    epd_mm: Optional[float] = None
    hfov_deg: float = 39.0
    wavelengths_um: list[float] = field(default_factory=lambda: [0.62, 0.55, 0.47])
    primary_um: float = 0.55
    doc: dict = field(default_factory=dict)
    source: str = ''

    @classmethod
    def from_yaml(cls, path: str | Path) -> 'Prescription':
        doc = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
        p = cls.from_doc(doc)
        p.source = str(path)
        return p

    @classmethod
    def from_doc(cls, doc: dict) -> 'Prescription':
        if not math.isinf(_num(doc.get('object_distance_mm', 'inf'))):
            raise NotImplementedError('object at infinity only')
        surfs = []
        for s in doc['surfaces']:
            mat = s.get('material')
            if mat is not None and (not isinstance(mat, dict)):
                raise NotImplementedError('optrender needs {n, abbe} materials (simplified format)')
            sd = s.get('semi_diameter')
            surfs.append(Surface(radius=_num(s.get('radius', 'inf')), thickness=_num(s.get('thickness', 0.0)), conic=float(s.get('conic', 0.0) or 0.0), asph=_asph(s.get('asphere')), sd=None if sd is None else float(sd), is_stop=bool(s.get('is_stop', False)), material=None if mat is None else {'n': float(mat['n']), 'abbe': float(mat.get('abbe', 0.0) or 0.0)}, comment=str(s.get('comment', '')), role=s.get('role'), extra={'design_radius': float(s['design_radius'])} if s.get('design_radius') is not None else {}))
        stops = [i for i, s in enumerate(surfs) if s.is_stop]
        _aim.check_layout(surfs, stops)
        ap = doc.get('aperture', {})
        return cls(name=str(doc.get('name', 'lens')), surfaces=surfs, fno=float(ap['image_fno']) if 'image_fno' in ap else None, epd_mm=_aim.stop_diameter(ap, surfs), hfov_deg=float(doc.get('fields', {}).get('half_fov_deg', 39.0)), wavelengths_um=[float(w) for w in doc.get('wavelengths_um', [0.62, 0.55, 0.47])], primary_um=float(doc.get('primary_um', 0.55)), doc=copy.deepcopy(doc))

    def copy(self) -> 'Prescription':
        return copy.deepcopy(self)

    @property
    def image_distance_mm(self) -> float:
        return self.surfaces[-1].thickness

    def z_vertices(self) -> np.ndarray:
        z = [0.0]
        for s in self.surfaces:
            z.append(z[-1] + s.thickness)
        return np.array(z)

    @property
    def z_image(self) -> float:
        return float(self.z_vertices()[-1])

    def indices(self, wavelengths_um: Sequence[float]) -> np.ndarray:
        from lensrestore.design.materials import ModelGlass
        cache: dict = {}
        out = np.ones((len(self.surfaces), len(wavelengths_um)))
        for i, s in enumerate(self.surfaces):
            if s.material is None:
                continue
            key = (s.material['n'], s.material['abbe'])
            if key not in cache:
                cache[key] = ModelGlass('', key[0], key[1], model='buchdahl')
            m = cache[key]
            out[i] = [float(np.asarray(m.n(float(w))).ravel()[0]) for w in wavelengths_um]
        return out

    def paraxial(self, wavelength_um: float) -> dict:
        n_after = self.indices([wavelength_um])[:, 0]
        zv = self.z_vertices()
        S = len(self.surfaces)

        def run(y, u, i0=0):
            n = 1.0 if i0 == 0 else float(n_after[i0 - 1])
            for i, s in enumerate(self.surfaces):
                if i < i0:
                    continue
                c_eff = s.curvature + 2.0 * s.asph[0]
                n2 = n_after[i]
                u = (n * u - y * c_eff * (n2 - n)) / n2
                n = n2
                if i < S - 1:
                    y = y + s.thickness * u
            return (y, u)
        y_m, u_m = run(1.0, 0.0)
        efl = -1.0 / u_m
        bfd = -y_m / u_m
        y_c, u_c = run(0.0, 0.01, _aim.stop_index(self.surfaces))
        z_last = zv[S - 1]
        z_xp = z_last - y_c / u_c
        return {'efl_mm': float(efl), 'bfd_mm': float(bfd), 'z_paraxial_focus': float(z_last + bfd), 'z_exit_pupil': float(z_xp), 'z_last_surface': float(z_last), 'chief_slope_ratio': float(u_c / 0.01)}

    def nominal_stop_radius(self) -> float:
        if self.epd_mm is not None:
            return 0.5 * self.epd_mm
        if self.fno is None:
            raise ValueError('aperture needs image_fno or epd_mm')
        return self.paraxial(self.primary_um)['efl_mm'] / (2.0 * self.fno)

    def ttl_mm(self) -> float:
        zv = self.z_vertices()
        return float(zv[-1] - zv[1])

    def to_doc(self, stop_radius_mm: Optional[float]=None, extra: Optional[dict]=None) -> dict:
        d = copy.deepcopy(self.doc)
        surfs = []
        for s in self.surfaces:
            e: dict[str, Any] = {'comment': s.comment, 'radius': 'inf' if math.isinf(s.radius) else float(f'{s.radius:.17g}'), 'thickness': float(f'{s.thickness:.17g}')}
            if s.is_stop:
                e['is_stop'] = True
            if s.conic != 0.0:
                e['conic'] = float(f'{s.conic:.17g}')
            if np.any(s.asph != 0.0):
                if s.asph[0] != 0.0:
                    e['asphere'] = {f'A{2 * (m + 1)}': float(f'{s.asph[m]:.17g}') for m in range(N_ASPH) if s.asph[m] != 0.0}
                else:
                    last = max((m for m in range(N_ASPH) if s.asph[m] != 0.0))
                    e['asphere'] = [float(f'{v:.17g}') for v in s.asph[1:last + 1]]
            if s.sd is not None:
                e['semi_diameter'] = float(f'{s.sd:.17g}')
            if s.extra.get('design_radius') is not None:
                e['design_radius'] = float(f"{s.extra['design_radius']:.17g}")
            if s.material is not None:
                e['material'] = {'n': float(f'{s.material['n']:.17g}'), 'abbe': float(f'{s.material['abbe']:.17g}')}
            if s.role:
                e['role'] = s.role
            surfs.append(e)
        d['surfaces'] = surfs
        if stop_radius_mm is not None:
            d['aperture'] = {_aim.aperture_key(self.surfaces): float(f'{2.0 * stop_radius_mm:.17g}')}
        for k in ('design_report', 'v2_provenance'):
            d.pop(k, None)
        if extra:
            d.update(extra)
        return d

    def optical_hash(self, stop_radius_mm: Optional[float]=None) -> str:
        rows = []
        for s in self.surfaces:
            rows.append([None if math.isinf(s.radius) else round(s.radius, 12), round(s.thickness, 12), round(s.conic, 12), [round(float(a), 15) for a in s.asph[:8]] + ([float(a).hex() for a in s.asph[8:]] if np.any(s.asph[8:] != 0.0) else []), None if s.sd is None else round(s.sd, 10), s.is_stop, None if s.material is None else [round(s.material['n'], 10), round(s.material['abbe'], 10)]])
        doc = {'surfaces': rows, 'stop_radius_mm': None if stop_radius_mm is None else round(stop_radius_mm, 12)}
        if any((s.extra.get('design_radius') is not None for s in self.surfaces)):
            doc['design_radius'] = [None if s.extra.get('design_radius') is None else round(float(s.extra['design_radius']), 10) for s in self.surfaces]
        if _ep.hashed(self.doc) is not None:
            doc['pupil'] = _ep.hashed(self.doc)
        blob = json.dumps(doc, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

@dataclass
class TraceResult:
    x: torch.Tensor
    y: torch.Tensor
    z: torch.Tensor
    L: torch.Tensor
    M: torch.Tensor
    N: torch.Tensor
    opl: torch.Tensor
    valid: torch.Tensor
    margins: Optional[torch.Tensor] = None
    hit_r: Optional[torch.Tensor] = None
    start: Optional[tuple] = None

class Tracer:

    def __init__(self, pres: Prescription, wavelengths_um: Sequence[float], stop_radius_mm: Optional[float]=None, device: str | torch.device='cpu', dtype: torch.dtype=DTYPE, newton_iters: int=30):
        self.pres = pres
        self.device = torch.device(device)
        self.dtype = dtype
        self.wavelengths_um = [float(w) for w in wavelengths_um]
        self.S = len(pres.surfaces)
        self.zv = [float(v) for v in pres.z_vertices()]
        self.z_image = self.zv[-1]
        self.r_stop = float(stop_radius_mm if stop_radius_mm is not None else pres.nominal_stop_radius())
        n_after = pres.indices(self.wavelengths_um)
        self.n_after = torch.tensor(n_after, dtype=dtype, device=self.device)
        n_before = np.vstack([np.ones((1, len(self.wavelengths_um))), n_after[:-1]])
        self.n_before = torch.tensor(n_before, dtype=dtype, device=self.device)
        self.coef = [(s.curvature, s.conic, [float(a) for a in s.asph[:int(np.max(np.nonzero(s.asph)[0], initial=-1)) + 1]], s.is_plane) for s in pres.surfaces]
        self.sd = [None if s.sd is None or s.is_stop else float(s.sd) for s in pres.surfaces]
        self.stable = [_rescue.stable_table(self, s) for s in range(self.S)]
        self.newton_iters = int(newton_iters)
        self.k_stop = _aim.stop_index(pres.surfaces)
        self.constraint_names = ['stop'] + [f'ap{s}' for s in range(1, self.S) if self.sd[s] is not None] + [f'k2_{s}' for s in range(1, self.S)]
        _ep.setup(self)

    def tensor(self, v) -> torch.Tensor:
        return torch.as_tensor(v, dtype=self.dtype, device=self.device)

    def _sag(self, s: int, r2: torch.Tensor):
        c, k, A, _ = self.coef[s]
        arg = 1.0 - (1.0 + k) * c * c * r2
        sq = torch.sqrt(torch.clamp(arg, min=1e-12))
        z = c * r2 / (1.0 + sq)
        dz = c / (2.0 * sq)
        if self.stable[s] is not None:
            pz, pdz = _rescue.series(self.stable[s], r2)
            return (z + pz, dz + pdz, arg)
        pw = torch.ones_like(r2)
        for m in range(len(A)):
            a = A[m]
            if a != 0.0:
                dz = dz + (m + 1) * a * pw
                z = z + a * pw * r2
            pw = pw * r2
        return (z, dz, arg)

    def _F(self, s: int, x, y, z, L, M, N, t):
        X = x + t * L
        Y = y + t * M
        sg, _, _ = self._sag(s, X * X + Y * Y)
        return z + t * N - self.zv[s] - sg

    def _newton(self, s: int, x, y, z, L, M, N, t, valid, iters: Optional[int]=None):
        zs = self.zv[s]
        for it in range(iters or self.newton_iters):
            X = x + t * L
            Y = y + t * M
            r2 = X * X + Y * Y
            sg, dz, _ = self._sag(s, r2)
            F = z + t * N - zs - sg
            dF = N - 2.0 * dz * (X * L + Y * M)
            dF = torch.where(dF.abs() < 1e-12, torch.full_like(dF, 1e-12), dF)
            t = t - F / dF
            if it >= 4 and it % 4 == 0:
                if not valid.any() or float(torch.nan_to_num(F[valid], nan=1.0).abs().max()) < 1e-13:
                    break
        X = x + t * L
        Y = y + t * M
        sg, dz, arg = self._sag(s, X * X + Y * Y)
        F = z + t * N - zs - sg
        ok = torch.isfinite(t) & (F.abs() < 1e-10) & (arg > 0)
        return (t, ok)

    def _first_crossing(self, s: int, x, y, z, L, M, N, t_plane, valid):
        t1, ok1 = self._newton(s, x, y, z, L, M, N, t_plane, valid, iters=12)
        early = torch.zeros_like(ok1)
        for frac in (0.2, 0.4, 0.6, 0.8):
            Ff = self._F(s, x, y, z, L, M, N, t1 * frac)
            early |= torch.nan_to_num(Ff, nan=0.0) > 1e-12
        bad = (~ok1 | early | (t1 < -1e-09)) & valid
        if not bool(bad.any()):
            return _rescue.inside_clear_radius(self, s, x, y, z, L, M, N, t1, valid)
        idx = torch.nonzero(bad).squeeze(1)
        xs, ys, zs_, Ls, Ms, Ns = (v[idx] for v in (x, y, z, L, M, N))
        seeds = [torch.zeros_like(xs)] + [t1[idx] * frac for frac in (0.2, 0.4, 0.6, 0.8)]
        c = self.coef[s][0]
        if c != 0.0:
            zc = self.zv[s] + 1.0 / c
            ox, oy, oz = (xs, ys, zs_ - zc)
            bq = ox * Ls + oy * Ms + oz * Ns
            cq = ox * ox + oy * oy + oz * oz - 1.0 / (c * c)
            sq = torch.sqrt(torch.clamp(bq * bq - cq, min=0.0))
            ta, tb = (-bq - sq, -bq + sq)
            seeds.append(torch.where(ta > 1e-09, ta, tb))
        ns = len(seeds)
        rep = lambda v: v.repeat(ns)
        tt, okk = self._newton(s, rep(xs), rep(ys), rep(zs_), rep(Ls), rep(Ms), rep(Ns), torch.cat(seeds), torch.ones(ns * xs.numel(), dtype=torch.bool, device=xs.device), iters=20)
        tt = tt.reshape(ns, -1)
        okk = okk.reshape(ns, -1)
        best = torch.where(ok1[idx] & ~early[idx] & (t1[idx] > -1e-09), t1[idx], torch.full_like(xs, float('inf')))
        for q in range(ns):
            good = okk[q] & (tt[q] > -1e-09)
            best = torch.where(good & (tt[q] < best), tt[q], best)
        t = t1.clone()
        t[idx] = torch.where(torch.isfinite(best), best, t1[idx])
        return _rescue.inside_clear_radius(self, s, x, y, z, L, M, N, t, valid, bad)

    def chief_direction(self, theta_rad, phi_rad=None):
        th = self.tensor(theta_rad)
        if phi_rad is None:
            return (torch.zeros_like(th), torch.sin(th), torch.cos(th))
        ph = self.tensor(phi_rad)
        return (torch.sin(th) * torch.cos(ph), torch.sin(th) * torch.sin(ph), torch.cos(th))

    def trace(self, x0, y0, l, m, n, wl_idx, z_end=None, apertures: bool=True, record: bool=False, stop_check: bool=True, s_end: Optional[int]=None, launch: bool=False, cells: int=0) -> TraceResult:
        x = self.tensor(x0).clone()
        y = self.tensor(y0).clone()
        L = self.tensor(l).expand_as(x).clone()
        M = self.tensor(m).expand_as(x).clone()
        N = self.tensor(n).expand_as(x).clone()
        z = torch.zeros_like(x)
        if isinstance(wl_idx, int):
            widx = torch.full(x.shape, wl_idx, dtype=torch.long, device=self.device)
        else:
            widx = torch.as_tensor(wl_idx, dtype=torch.long, device=self.device).expand_as(x)
        aimed = None
        start = None
        if self.k_stop and (not launch):
            rho_stop = torch.sqrt(x * x + y * y)
            x, y, aimed = _aim.launch(self, x, y, L, M, N, widx, cells)
            start = (x, y)
        opl = x * L + y * M
        valid = torch.ones_like(x, dtype=torch.bool)
        rho0 = torch.sqrt(x * x + y * y)
        if aimed is not None:
            rho0 = rho_stop
            valid &= aimed
        margins = [] if record else None
        hits = [] if record else None
        if record:
            margins.append(1.0 - rho0 / self.r_stop)
            hits.append(rho0)
        if apertures and stop_check and (not launch):
            valid &= rho0 <= self.r_stop * (1.0 + 1e-12)
        valid &= N > 0
        k2_list = []
        for s in range(1, self.S if s_end is None else s_end + 1):
            zs = self.zv[s]
            c, k, A, plane = self.coef[s]
            t = (zs - z) / N
            if not plane:
                t = _rescue.crossing(self, s, x, y, z, L, M, N, t, valid)
            xn = x + t * L
            yn = y + t * M
            zn = z + t * N
            r2 = xn * xn + yn * yn
            if plane:
                nx = torch.zeros_like(xn)
                ny = torch.zeros_like(xn)
                nz = torch.ones_like(xn)
                arg = torch.ones_like(xn)
                Fres = torch.zeros_like(xn)
            else:
                sg, dz, arg = self._sag(s, r2)
                Fres = zn - zs - sg
                gx = 2.0 * dz * xn
                gy = 2.0 * dz * yn
                nrm = torch.sqrt(1.0 + gx * gx + gy * gy)
                nx, ny, nz = (-gx / nrm, -gy / nrm, 1.0 / nrm)
            ok = torch.isfinite(t) & (arg > 0) & (Fres.abs() < 1e-08) & torch.isfinite(xn) & torch.isfinite(yn)
            valid &= ok
            nb = self.n_before[s][widx]
            na = self.n_after[s][widx]
            opl = opl + nb * t
            x, y, z = (xn, yn, zn)
            rr = torch.sqrt(r2)
            if self.sd[s] is not None:
                if apertures:
                    valid &= rr <= self.sd[s]
                if record:
                    margins.append(self.sd[s] - rr)
            if record:
                hits.append(rr)
            mu = nb / na
            cos_i = L * nx + M * ny + N * nz
            k2 = 1.0 - mu * mu * (1.0 - cos_i * cos_i)
            k2_list.append(k2)
            valid &= k2 > 0
            sq = torch.sqrt(torch.clamp(k2, min=0.0))
            fac = sq - mu * cos_i
            L, M, N = (mu * L + fac * nx, mu * M + fac * ny, mu * N + fac * nz)
            valid &= N > 0
        if z_end is None:
            z_end = self.z_image
        zt = self.tensor(z_end)
        t = (zt - z) / N if s_end is None else torch.zeros_like(z)
        x = x + t * L
        y = y + t * M
        z = z + t * N
        opl = opl + self.n_after[self.S - 1][widx] * t
        valid &= torch.isfinite(x) & torch.isfinite(y) & torch.isfinite(opl)
        res = TraceResult(x, y, z, L, M, N, opl, valid, start=start)
        if record:
            res.margins = torch.stack(margins + k2_list, 0)
            res.hit_r = torch.stack(hits, 0)
        return res

    def trace_field(self, theta_rad: float, px, py, wl_idx: int, **kw) -> TraceResult:
        if getattr(self, 'ep', None) is not None:
            return _ep.trace_field(self, theta_rad, px, py, wl_idx, **kw)
        px = self.tensor(px)
        py = self.tensor(py)
        l, m, n = self.chief_direction(float(theta_rad))
        return self.trace(px * self.r_stop, py * self.r_stop, l, m, n, wl_idx, **kw)

    def chief_rays(self, theta_rad, wl_idx: int, z_end=None) -> TraceResult:
        if getattr(self, 'ep', None) is not None:
            return _ep.chief(self, theta_rad, wl_idx, z_end=z_end)
        th = self.tensor(theta_rad).reshape(-1)
        zero = torch.zeros_like(th)
        return self.trace(zero, zero, zero, torch.sin(th), torch.cos(th), wl_idx, z_end=z_end, apertures=False)
