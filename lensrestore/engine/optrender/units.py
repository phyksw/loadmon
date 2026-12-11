from __future__ import annotations
from lensrestore.engine.core.manifest import _rel_to_root
import hashlib
import json
import math
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
import numpy as np
import yaml
from lensrestore.engine.core.manifest import PROJECT_ROOT
from lensrestore.engine.optrender.lens import Prescription, Surface, Tracer
from lensrestore.engine.optrender.sensor import Misalignment, load_sensor_config
from lensrestore.engine.optrender.spectral import SpectralModel, default_spectral
UNITS_ROOT = PROJECT_ROOT / 'work' / 'optical_units'
TOL_DEFAULT = PROJECT_ROOT / 'configs' / 'tolerances' / 'phone_default.yaml'
LENSES_DIR = PROJECT_ROOT / 'configs' / 'lenses'

def _rel(p: Path) -> str:
    p = Path(p).resolve()
    try:
        return _rel_to_root(p).as_posix()
    except ValueError:
        return str(p)

def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def load_tolerance_config(path: str | Path=TOL_DEFAULT) -> dict:
    cfg = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    cfg['_path'] = _rel(Path(path))
    cfg['_sha256'] = file_sha256(Path(path))
    return cfg
LENS_ZOO = PROJECT_ROOT / 'configs' / 'lens_library'

def resolve_design(design: str | Path) -> Path:
    p = Path(design)
    if p.suffix.lower() in ('.yaml', '.yml'):
        return p if p.is_absolute() else PROJECT_ROOT / p
    if p.name.startswith('zoo_'):
        return LENS_ZOO / f'{p.name}.yaml'
    return LENSES_DIR / f'{p.name}.yaml'

def seed_tag(seed: Any) -> str:
    if seed is None or str(seed).lower() == 'nominal':
        return 'nominal'
    return str(int(seed))

@dataclass
class OpticalUnit:
    design: str
    design_path: str
    seed: Optional[int]
    pres: Prescription
    stop_radius_mm: float
    mis: Misalignment
    tolerances: dict = field(default_factory=dict)
    refocus: dict = field(default_factory=dict)
    provenance: dict = field(default_factory=dict)
    dir: Optional[Path] = None

    @property
    def tag(self) -> str:
        return seed_tag(self.seed)

    @property
    def prescription_hash(self) -> str:
        return self.pres.optical_hash(self.stop_radius_mm)

    @property
    def unit_hash(self) -> str:
        blob = json.dumps({'p': self.prescription_hash, 'm': self.mis.to_dict()}, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def tracer(self, wavelengths_um, device='cpu') -> Tracer:
        return Tracer(self.pres, wavelengths_um, stop_radius_mm=self.stop_radius_mm, device=device)

    def save(self, root: Path=UNITS_ROOT) -> Path:
        d = Path(root) / self.design / self.tag
        d.mkdir(parents=True, exist_ok=True)
        doc = self.pres.to_doc(stop_radius_mm=self.stop_radius_mm, extra={'name': f'{self.design}__{self.tag}', 'description': f'as-built optical unit {self.design} / {self.tag} (lensrestore.engine.optrender.units); aperture = physical stop of the nominal design', 'optical_unit': {'design': self.design, 'seed': self.seed, 'prescription_hash': self.prescription_hash, 'misalignment': self.mis.to_dict()}})
        header = '# optical unit prescription written by lensrestore.engine.optrender.units -- do not hand-edit\n# misalignment / tolerance values: unit.json\n'
        (d / 'prescription.yaml').write_text(header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding='utf-8')
        meta = {'design': self.design, 'design_path': self.design_path, 'seed': self.seed, 'tag': self.tag, 'stop_radius_mm': self.stop_radius_mm, 'image_distance_mm': self.pres.image_distance_mm, 'misalignment': self.mis.to_dict(), 'tolerance_values': self.tolerances, 'refocus': self.refocus, 'prescription_hash': self.prescription_hash, 'unit_hash': self.unit_hash, 'provenance': self.provenance}
        (d / 'unit.json').write_text(json.dumps(meta, indent=1, default=float), encoding='utf-8')
        (d / 'misalignment.json').write_text(json.dumps(self.mis.to_dict(), indent=1), encoding='utf-8')
        self.dir = d
        return d

    @classmethod
    def load(cls, d: Path) -> 'OpticalUnit':
        d = Path(d)
        meta = json.loads((d / 'unit.json').read_text(encoding='utf-8'))
        pres = Prescription.from_yaml(d / 'prescription.yaml')
        u = cls(design=meta['design'], design_path=meta['design_path'], seed=meta['seed'], pres=pres, stop_radius_mm=float(meta['stop_radius_mm']), mis=Misalignment.from_dict(meta['misalignment']), tolerances=meta.get('tolerance_values', {}), refocus=meta.get('refocus', {}), provenance=meta.get('provenance', {}), dir=d)
        if u.prescription_hash != meta['prescription_hash']:
            raise RuntimeError(f'prescription hash mismatch in {d} (file edited?)')
        return u

class _TN:

    def __init__(self, rng: np.random.Generator, trunc: float):
        self.rng = rng
        self.trunc = float(trunc)

    def __call__(self, sigma: float) -> float:
        while True:
            z = float(self.rng.standard_normal())
            if abs(z) <= self.trunc:
                return float(sigma) * z

def _sag_at(c: float, k: float, A: np.ndarray, r: float) -> float:
    s = Surface(radius=math.inf if c == 0 else 1.0 / c, thickness=0.0, conic=k, asph=A)
    return float(s.sag(np.array([r]))[0])

def _lens_layout(pres: Prescription) -> dict:
    surfs = pres.surfaces
    lens = [i for i, s in enumerate(surfs) if not s.is_stop and s.role is None]
    elements = []
    for i in lens:
        if surfs[i].material is not None:
            elements.append((i, i + 1))
    ir = [i for i, s in enumerate(surfs) if s.role == 'ir_front']
    return {'lens_surfaces': lens, 'elements': elements, 'ir_front': ir[0] if ir else None}

def sample_tolerances(pres: Prescription, design: str, seed: int, cfg: dict) -> tuple[Prescription, dict, Misalignment]:
    ss = np.random.SeedSequence([int(seed), zlib.crc32(design.encode())])
    rng = np.random.Generator(np.random.PCG64(ss))
    tn = _TN(rng, cfg.get('truncate_sigma', 3.0))
    sc, ec, ac, fc, sens = (cfg['surface'], cfg['element'], cfg['airgap'], cfg.get('filter', {}), cfg['sensor'])
    p = pres.copy()
    lay = _lens_layout(p)
    vals: dict[str, Any] = {'elements': [], 'surfaces': [], 'airgaps': [], 'filter': {}}
    for f, b in lay['elements']:
        m = p.surfaces[f].material
        dn, dv = (tn(ec['index_sigma']), tn(ec['abbe_sigma']))
        vals['elements'].append({'front_surface': f, 'n_d': m['n'] + dn, 'dn': dn, 'abbe': m['abbe'] + dv, 'dabbe': dv})
        m['n'] += dn
        m['abbe'] += dv
    lam_f = float(sc.get('fringe_wavelength_um', 0.6328)) * 0.001
    for i in lay['lens_surfaces']:
        s = p.surfaces[i]
        sd = float(s.sd)
        c0, k0 = (s.curvature, s.conic)
        A0 = s.asph.copy()
        h = 1e-07
        dsag_dc = (_sag_at(c0 + h, k0, A0, sd) - _sag_at(c0 - h, k0, A0, sd)) / (2 * h)
        dsag_dk = (_sag_at(c0, k0 + 0.0001, A0, sd) - _sag_at(c0, k0 - 0.0001, A0, sd)) / 0.0002
        n_fr = tn(sc['power_fringes_sigma'])
        dsag_p = n_fr * lam_f / 2.0
        dc = dsag_p / dsag_dc
        c1 = c0 + dc
        dsag_k = tn(sc['conic_sag_um_sigma']) * 0.001
        dk = dsag_k / dsag_dk if abs(dsag_dk) > 1e-06 else 0.0
        dk = float(np.clip(dk, -0.05, 0.05))
        coef = rng.standard_normal(3)
        rho = np.linspace(0.0, 1.0, 201)
        P = coef[0] * rho ** 4 + coef[1] * rho ** 6 + coef[2] * rho ** 8
        pmax = float(np.max(np.abs(P))) or 1.0
        eps = tn(sc['asphere_form_um_sigma']) * 0.001
        dA = np.zeros_like(A0)
        for j, order in enumerate((4, 6, 8)):
            dA[order // 2 - 1] = eps * coef[j] / pmax / sd ** order
        R_old = s.radius
        s.radius = math.inf if c1 == 0 else 1.0 / c1
        s.conic = k0 + dk
        s.asph = A0 + dA
        vals['surfaces'].append({'index': i, 'comment': s.comment, 'power_fringes': n_fr, 'sag_change_power_um': dsag_p * 1000.0, 'radius_old': R_old, 'radius_new': s.radius, 'radius_change_pct': 100.0 * (s.radius / R_old - 1.0) if math.isfinite(R_old) and math.isfinite(s.radius) else 0.0, 'conic_sag_um': dsag_k * 1000.0, 'dk': dk, 'form_eps_um': eps * 1000.0, 'form_coef': coef.tolist(), 'form_pv_um': float(eps * 1000.0 * (P.max() - P.min()) / pmax)})
    for f, b in lay['elements']:
        d = tn(ec['center_thickness_um_sigma']) * 0.001
        vals['elements'][[e['front_surface'] for e in vals['elements']].index(f)]['dct_um'] = d * 1000.0
        p.surfaces[f].thickness += d
    for f, b in lay['elements']:
        d = tn(ac['thickness_um_sigma']) * 0.001
        vals['airgaps'].append({'after_surface': b, 'comment': p.surfaces[b].comment, 'dt_um': d * 1000.0})
        p.surfaces[b].thickness += d
    if lay['ir_front'] is not None and fc:
        i = lay['ir_front']
        dt = tn(fc.get('thickness_um_sigma', 0.0)) * 0.001
        dn = tn(fc.get('index_sigma', 0.0))
        p.surfaces[i].thickness += dt
        p.surfaces[i].material['n'] += dn
        vals['filter'] = {'dt_um': dt * 1000.0, 'dn': dn}
    mis = Misalignment(tilt_x_deg=tn(sens['tilt_deg_sigma']), tilt_y_deg=tn(sens['tilt_deg_sigma']), rot_deg=tn(sens['rot_deg_sigma']), shift_x_um=tn(sens['shift_um_sigma']), shift_y_um=tn(sens['shift_um_sigma']))
    return (p, vals, mis)

def best_focus(pres: Prescription, stop_radius_mm: float, cfg: dict, spectral: SpectralModel, rho_max_mm: float, device: str='cpu', n_p: int=32) -> dict:
    from lensrestore.engine.optrender.pupil import corner_angle, rms_wavefront_metric
    comp = cfg['compensator']
    wls = [spectral.ref_wavelength(c) for c in range(spectral.n_channels)]
    tr = Tracer(pres, wls, stop_radius_mm=stop_radius_mm, device=device)
    z_last = tr.zv[tr.S - 1]
    z0 = tr.z_image
    zxp = pres.paraxial(wls[1])['z_exit_pupil']
    thetas, widx, wts = ([], [], [])
    for r, fw in zip(comp['fields_r'], comp['field_weights']):
        th = corner_angle(tr, float(r) * rho_max_mm, 1, z0) if r > 0 else 0.0
        for c, cw in enumerate(comp['channel_weights']):
            thetas.append(th)
            widx.append(c)
            wts.append(float(fw) * float(cw))
    rng_mm = float(comp.get('range_um', 60.0)) * 0.001

    def metric(zs):
        return rms_wavefront_metric(tr, thetas, widx, wts, zs, zxp, n_p=n_p)

    def fit_min(zs, ms):
        a, b, c = np.polyfit(zs - z0, ms, 2)
        return z0 + (-b / (2 * a) if a > 0 else zs[int(np.argmin(ms))] - z0)
    zs = z0 + np.array([-30, -15, 0, 15, 30]) * 0.001
    ms = metric(zs)
    z1 = float(np.clip(fit_min(zs, ms), z0 - rng_mm, z0 + rng_mm))
    zs2 = z1 + np.array([-6, -3, 0, 3, 6]) * 0.001
    ms2 = metric(zs2)
    z2 = float(np.clip(fit_min(zs2, ms2), z0 - rng_mm, z0 + rng_mm))
    m0, m2 = metric([z0, z2])
    return {'image_distance_before_mm': z0 - z_last, 'image_distance_after_mm': z2 - z_last, 'delta_um': (z2 - z0) * 1000.0, 'metric_before_waves2': float(m0), 'metric_after_waves2': float(m2), 'rms_before_waves': math.sqrt(m0 / sum(wts)), 'rms_after_waves': math.sqrt(m2 / sum(wts)), 'fields_r': comp['fields_r'], 'metric': comp.get('metric', '')}

def make_unit(design: str | Path, seed: Any=None, tolerance_cfg: Optional[dict | str | Path]=None, out_root: Path=UNITS_ROOT, save: bool=True, force: bool=False, device: str='cpu', sensor_cfg: Optional[dict]=None) -> OpticalUnit:
    path = resolve_design(design)
    name = path.stem
    tag = seed_tag(seed)
    d = Path(out_root) / name / tag
    tol = tolerance_cfg if isinstance(tolerance_cfg, dict) else load_tolerance_config(tolerance_cfg or TOL_DEFAULT)
    dsha = file_sha256(path)
    if (d / 'unit.json').exists() and (not force):
        try:
            u = OpticalUnit.load(d)
            if u.provenance.get('design_sha256') == dsha and (tag == 'nominal' or u.provenance.get('tolerance_sha256') == tol.get('_sha256')):
                return u
        except Exception:
            pass
    sensor_cfg = sensor_cfg or load_sensor_config()
    rho_max_mm = 0.5 * math.hypot(sensor_cfg['width_px'], sensor_cfg['height_px']) * sensor_cfg['pixel_pitch_um'] * 0.001
    nominal = Prescription.from_yaml(path)
    r_stop = nominal.nominal_stop_radius()
    spectral = default_spectral()
    t0 = time.time()
    if tag == 'nominal':
        pres, vals, mis = (nominal, {}, Misalignment())
        info = best_focus(pres, r_stop, tol, spectral, rho_max_mm, device=device)
        refocus = {'applied': False, 'note': 'nominal design kept as designed; compensator suggestion only', 'suggested_delta_um': info['delta_um'], 'rms_design_focus_waves': info['rms_before_waves'], 'rms_suggested_focus_waves': info['rms_after_waves']}
    else:
        pres, vals, mis = sample_tolerances(nominal, name, int(seed), tol)
        info = best_focus(pres, r_stop, tol, spectral, rho_max_mm, device=device)
        pres.surfaces[-1].thickness = info['image_distance_after_mm']
        refocus = dict(info, applied=True)
    prov = {'design_path': _rel(path), 'design_sha256': dsha, 'tolerance_config': tol.get('_path'), 'tolerance_sha256': tol.get('_sha256'), 'tolerance_name': tol.get('name'), 'rng': 'numpy PCG64(SeedSequence([seed, crc32(design)]))', 'created': time.strftime('%Y-%m-%d %H:%M:%S'), 'build_s': time.time() - t0, 'spectral': spectral.to_dict()}
    from lensrestore.engine.optrender import VERSION
    prov['optrender_version'] = VERSION
    pres = Prescription.from_doc(pres.to_doc(stop_radius_mm=r_stop))
    u = OpticalUnit(design=name, design_path=_rel(path), seed=None if tag == 'nominal' else int(seed), pres=pres, stop_radius_mm=r_stop, mis=mis, tolerances=vals, refocus=refocus, provenance=prov)
    if save:
        u.save(out_root)
    return u

def load_unit(design: str, seed: Any=None, root: Path=UNITS_ROOT) -> OpticalUnit:
    return OpticalUnit.load(Path(root) / Path(design).stem / seed_tag(seed))
