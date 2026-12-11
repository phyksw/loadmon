from lensrestore.engine.core.manifest import _rel_to_root
import functools
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional, Sequence
import numpy as np
from lensrestore.engine.core.manifest import PROJECT_ROOT
from lensrestore.engine.data.chart_registry import LAYOUT_DIR, SPLITS, _canon, layout_path, layout_sha256, load_zoo, sensor_frame
LENS_ZOO_DIR = PROJECT_ROOT / 'configs' / 'lens_library'
LAYOUT_SCHEMA = 'chart_zoo.layout/1'
LAYOUT_SCHEMA_V11 = 'chart_zoo.layout/1.1'
ZOO_VERSION = 1
_ORIENT_TOL_DEG = 22.5
FIELD_MAPPING_DOC = "planar chart at infinity, perpendicular to the optical axis: (u, v) = T_c * R(roll) * ((x, y) - offset) are the gnomonic coordinates (l/n, m/n) of the incoming ray (lensrestore.engine.optrender convention, upright read-out frame); field angle = atan(T_c * rho), azimuth = atan2(v, u); T_c = tan(theta_corner of the nominal design, G 0.540 um chief ray at the sensor corner) * (1 + overfill).  The unit's real chief rays (distortion, lateral colour, tilt, shift, defocus breathing) then place the point on the sensor (lensrestore.engine.optrender renderer)."

def field_points(spec: Sequence[dict], frame: Optional[dict]=None) -> list[tuple[float, float]]:
    frame = frame or sensor_frame()
    dg = frame['diag_az_deg']
    tokens = {'diag': [dg, 180.0 - dg, -(180.0 - dg), -dg], 'diag_a': [dg, -(180.0 - dg)], 'diag_b': [180.0 - dg, -dg]}
    out = []
    for item in spec:
        if 'xy' in item:
            out += [(float(x), float(y)) for x, y in item['xy']]
            continue
        rho = float(item['rho'])
        azs: list[float] = []
        for a in item['az']:
            if isinstance(a, str):
                azs += tokens[a]
            else:
                azs.append(float(a))
        if rho == 0.0:
            azs = azs[:1]
        for a in azs:
            out.append((rho * math.cos(math.radians(a)), rho * math.sin(math.radians(a))))
    return out

def _r6(v: Any) -> Any:
    if isinstance(v, float):
        return round(v, 9)
    if isinstance(v, (list, tuple)):
        return [_r6(x) for x in v]
    if isinstance(v, dict):
        return {k: _r6(x) for k, x in v.items()}
    if isinstance(v, np.generic):
        return _r6(v.item())
    if isinstance(v, np.ndarray):
        return _r6(v.tolist())
    return v

def _polar(x: float, y: float) -> tuple[float, float]:
    rho = math.hypot(x, y)
    return (rho, 0.0 if rho < 1e-12 else math.degrees(math.atan2(y, x)))

def _rotm(deg: float) -> np.ndarray:
    a = math.radians(deg)
    return np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])

def _edge_records(corners: np.ndarray, center: Sequence[float]) -> list[dict]:
    out = []
    c = np.asarray(center, dtype=np.float64)
    for name, i0, i1 in (('top', 0, 1), ('right', 1, 2), ('bottom', 2, 3), ('left', 3, 0)):
        p0, p1 = (corners[i0], corners[i1])
        t = (p1 - p0) / max(float(np.hypot(*p1 - p0)), 1e-15)
        n = np.array([t[1], -t[0]])
        mid = 0.5 * (p0 + p1)
        if float(n @ (mid - c)) < 0:
            n = -n
        ang = math.degrees(math.atan2(t[1], t[0])) % 180.0
        dev_v, dev_h = (ang - 90.0, ang if ang < 90.0 else ang - 180.0)
        if abs(dev_v) <= _ORIENT_TOL_DEG:
            orient, slant = ('near_vertical', dev_v)
        elif abs(dev_h) <= _ORIENT_TOL_DEG:
            orient, slant = ('near_horizontal', dev_h)
        else:
            orient, slant = ('oblique', dev_v if abs(dev_v) < abs(dev_h) else dev_h)
        rho = float(np.hypot(*mid))
        if rho < 1e-09:
            n2r, direction = (None, 'undefined')
        else:
            n2r = math.degrees(math.acos(min(1.0, abs(float(n @ mid)) / rho)))
            direction = 'tangential' if n2r <= 45.0 else 'sagittal'
        out.append({'name': name, 'p0': p0.tolist(), 'p1': p1.tolist(), 'center': mid.tolist(), 'edge_angle_deg': ang, 'normal_angle_deg': math.degrees(math.atan2(n[1], n[0])), 'orientation': orient, 'slant_deg': slant, 'normal_to_radial_deg': n2r, 'mtf_direction': direction})
    return out

def square_element(eid: int, center: Sequence[float], side: float, angle_deg: float, **extra) -> dict:
    h = 0.5 * side
    loc = np.array([[-h, -h], [h, -h], [h, h], [-h, h]])
    corners = loc @ _rotm(angle_deg).T + np.asarray(center, dtype=np.float64)
    e = {'id': eid, 'type': 'square', 'polarity': 'dark', 'center': list(map(float, center)), 'side': float(side), 'angle_deg': float(angle_deg), 'corners': corners.tolist(), 'edges': _edge_records(corners, center), 'bbox': [float(corners[:, 0].min()), float(corners[:, 1].min()), float(corners[:, 0].max()), float(corners[:, 1].max())]}
    e.update(extra)
    return e

def disc_element(eid: int, center, radius: float, **extra) -> dict:
    x, y = map(float, center)
    e = {'id': eid, 'type': 'disc', 'polarity': 'dark', 'center': [x, y], 'radius': float(radius), 'bbox': [x - radius, y - radius, x + radius, y + radius]}
    e.update(extra)
    return e

def ring_element(eid: int, center, r_in: float, r_out: float, **extra) -> dict:
    x, y = map(float, center)
    e = {'id': eid, 'type': 'ring', 'polarity': 'dark', 'center': [x, y], 'r_in': float(r_in), 'r_out': float(r_out), 'bbox': [x - r_out, y - r_out, x + r_out, y + r_out]}
    e.update(extra)
    return e

def _roi(roi_idx: int, kind: str, center, half_extent, window_px: int, *, element_ids=(), lattice_refs=(), field_point=None, measures=()) -> dict:
    rho, az = _polar(*center)
    return {'roi_id': f'roi_{roi_idx:02d}', 'kind': kind, 'element_ids': list(element_ids), 'lattice_refs': list(lattice_refs), 'center': list(map(float, center)), 'rho': rho, 'azimuth_deg': az, 'half_extent': list(map(float, half_extent)), 'window_px': int(window_px), 'field_point': None if field_point is None else list(map(float, field_point)), 'measures': list(measures)}

def _ceil_to(v: float, m: int=16) -> int:
    return int(math.ceil(v / m) * m)

def _far_points(p: dict, fr: dict) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    if p.get('far_diag_rho') is not None:
        rr = float(p['far_diag_rho'])
        a = math.radians(fr['diag_az_deg'])
        out += [(-rr * math.cos(a), -rr * math.sin(a)), (rr * math.cos(a), -rr * math.sin(a)), (rr * math.cos(a), rr * math.sin(a)), (-rr * math.cos(a), rr * math.sin(a))]
    if p.get('edge_mid') is not None:
        ex, ey = map(float, p['edge_mid'])
        out += [(-ex, 0.0), (ex, 0.0), (0.0, -ey), (0.0, ey)]
    out += [(float(x), float(y)) for x, y in p.get('extra_xy', [])]
    return out

def corner_points(rho: float, half_px: float, fr: dict, margin_px: float) -> list[tuple[str, float, float]]:
    a = math.atan2(0.5 * fr['height_px'] - margin_px - half_px, 0.5 * fr['width_px'] - margin_px - half_px)
    out = []
    for name, sx, sy in (('TL', -1, -1), ('TR', 1, -1), ('BR', 1, 1), ('BL', -1, 1)):
        out.append((name, sx * rho * math.cos(a), sy * rho * math.sin(a)))
    return out

def _wrap180(a: float) -> float:
    return (float(a) + 180.0) % 360.0 - 180.0

def _lattice_dev(angle_deg: float) -> float:
    m = float(angle_deg) % 45.0
    return min(m, 45.0 - m)

def _dir4_rotation(az_deg: float, min_dev_deg: float) -> tuple[float, float]:
    for k in range(0, 46):
        for d in (0.0,) if k == 0 else (0.5 * k, -0.5 * k):
            if _lattice_dev(az_deg + d) >= min_dev_deg - 1e-09:
                return (float(az_deg + d), float(d))
    raise ValueError(f'no rotation for azimuth {az_deg} with lattice deviation >= {min_dev_deg}')
DIR4_LABELS = ((0.0, 'radial'), (45.0, 'p45'), (90.0, 'tangential'), (135.0, 'm45'))

def _edge_dir_records(e: dict, px: float, esf_half_width_px: float, esf_half_length_px: float, ref_azimuth_deg: float, limited: bool=False, near_axis: bool=False) -> list[dict]:
    out = []
    for ed in e['edges']:
        c = np.asarray(ed['center'], dtype=np.float64)
        rho = float(np.hypot(*c))
        az = math.degrees(math.atan2(c[1], c[0])) if rho > 1e-09 and (not near_axis) else float(ref_azimuth_deg)
        nrm = float(ed['normal_angle_deg'])
        rel = _wrap180(nrm - az)
        o = rel % 180.0
        lab = min(DIR4_LABELS, key=lambda t: min(abs(o - t[0]), 180.0 - abs(o - t[0])))
        n = np.array([math.cos(math.radians(nrm)), math.sin(math.radians(nrm))])
        t = np.array([-n[1], n[0]])
        hw, hl = (esf_half_width_px * px, esf_half_length_px * px)
        box = [(c + sn * hw * n + st * hl * t).tolist() for sn, st in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        out.append({'edge': ed['name'], 'center': c.tolist(), 'normal_angle_deg': nrm, 'normal_rel_radial_deg': rel, 'direction': lab[1], 'direction_offset_deg': (o - lab[0] + 90.0) % 180.0 - 90.0, 'lattice_dev_deg': _lattice_dev(nrm), 'esf_half_width_px': float(esf_half_width_px), 'esf_half_length_px': float(esf_half_length_px), 'esf_roi_corners_cu': box, 'esf_limited': bool(limited)})
    return out

def _build_edge_dir4(p: dict, fr: dict, zoo: dict) -> tuple[list, list, list, dict]:
    px = fr['px_cu']
    s = float(p['side_px']) * px
    hw = float(p['esf_half_width_px'])
    hl = 0.5 * float(p['side_px']) - float(p['esf_corner_clear_px'])
    sep = float(p['pair_sep_px']) * px
    mind = float(p['min_lattice_dev_deg'])
    win = int(p['window_px'])
    els, rois = ([], [])
    meas = ['esf_mtf_dir4', 'psf', 'centroid', 'ri_ratio']
    for k, (fx, fy) in enumerate(field_points(zoo['field_point_sets'][p['field_points']], fr)):
        rho, az = _polar(fx, fy)
        th, delta = _dir4_rotation(az, mind)
        tdir = np.array([-math.sin(math.radians(az)), math.cos(math.radians(az))])
        f = np.array([fx, fy])
        for role, sgn, ang in (('A_radial_tangential', -1.0, th), ('B_diagonal_45', 1.0, th + 45.0)):
            c = f + sgn * 0.5 * sep * tdir
            e = square_element(len(els), c.tolist(), s, ang, field_point_id=k, role=role)
            els.append(e)
            hx = 0.5 * (e['bbox'][2] - e['bbox'][0])
            hy = 0.5 * (e['bbox'][3] - e['bbox'][1])
            r = _roi(len(rois), 'slanted_square', c, (hx, hy), win, element_ids=[e['id']], field_point=(fx, fy), measures=meas)
            r.update({'group': f'fp_{k:02d}', 'role': role, 'rotation_delta_deg': delta, 'radial_reference': 'field azimuth' if rho < 0.1 else 'edge centre', 'edge_rois': _edge_dir_records(e, px, hw, hl, az, near_axis=rho < 0.1)})
            rois.append(r)
    cp = p.get('corner')
    if cp:
        sc = float(cp['side_px']) * px
        for name, x, y in corner_points(float(cp['rho']), 0.5 * float(cp['side_px']) * math.sqrt(2.0), fr, float(cp['margin_px'])):
            rho, az = _polar(x, y)
            th, delta = _dir4_rotation(az, mind)
            e = square_element(len(els), [x, y], sc, th, corner=name, role='corner_radial_tangential')
            els.append(e)
            hx = 0.5 * (e['bbox'][2] - e['bbox'][0])
            hy = 0.5 * (e['bbox'][3] - e['bbox'][1])
            r = _roi(len(rois), 'slanted_square', (x, y), (hx, hy), int(cp['window_px']), element_ids=[e['id']], measures=['centroid', 'esf_mtf_short', 'ri_ratio'])
            half = 0.5 * float(cp['side_px'])
            r.update({'corner': name, 'role': 'corner_radial_tangential', 'rotation_delta_deg': delta, 'edge_rois': _edge_dir_records(e, px, half, max(half - 4.0, 2.0), az, limited=True)})
            rois.append(r)
    return (els, [], rois, {})

def _build_edge_grid(p: dict, fr: dict, zoo: dict) -> tuple[list, list, list, dict]:
    if p.get('layout', 'grid5') == 'dir4':
        return _build_edge_dir4(p, fr, zoo)
    px = fr['px_cu']
    side = float(p['side_px']) * px
    pts = [(float(x), float(y)) for y in p['rows_y'] for x in p['cols_x']]
    cx, cy = p.get('corner_xy', [None, None])
    if cx is not None:
        pts += [(-cx, -cy), (cx, -cy), (cx, cy), (-cx, cy)]
    pts += _far_points(p, fr)
    els, rois = ([], [])
    for k, c in enumerate(pts):
        e = square_element(k, c, side, float(p['angle_deg']))
        els.append(e)
        hx = 0.5 * (e['bbox'][2] - e['bbox'][0])
        hy = 0.5 * (e['bbox'][3] - e['bbox'][1])
        rois.append(_roi(k, 'slanted_square', c, (hx, hy), p['window_px'], element_ids=[k], measures=['esf_mtf', 'psf', 'centroid', 'ri_ratio']))
    return (els, [], rois, {})

def _build_dot_grid(p: dict, fr: dict, zoo: dict) -> tuple[list, list, list, dict]:
    px = fr['px_cu']
    pitch, R = (float(p['pitch_px']) * px, float(p['radius_px']) * px)
    ex, ey = map(float, p['extent_cu'])
    ni, nj = (int(math.floor(ex / pitch + 1e-09)), int(math.floor(ey / pitch + 1e-09)))
    members = [[i, j, i * pitch, j * pitch] for j in range(-nj, nj + 1) for i in range(-ni, ni + 1)]
    lat = {'id': 0, 'type': 'dot_lattice', 'polarity': 'dark', 'origin': [0.0, 0.0], 'pitch': pitch, 'radius': R, 'extent': [ex, ey], 'index_range': [[-ni, ni], [-nj, nj]], 'n_members': len(members), 'members': members, 'member_format': '[i, j, x, y] (cu); dot (i, j) at origin + pitch * (i, j)'}
    rois, used = ([], set())
    for k, (fx, fy) in enumerate(field_points(zoo['field_point_sets'][p['roi_points']], fr)):
        i = int(np.clip(round(fx / pitch), -ni, ni))
        j = int(np.clip(round(fy / pitch), -nj, nj))
        if (i, j) in used:
            continue
        used.add((i, j))
        rois.append(_roi(len(rois), 'dot', (i * pitch, j * pitch), (R, R), p['window_px'], lattice_refs=[{'lattice_id': 0, 'index': [i, j]}], field_point=(fx, fy), measures=['psf', 'centroid', 'ri_ratio']))
    els = []
    cp = p.get('corner')
    if cp:
        rc = float(cp['radius_px']) * px
        for name, x, y in corner_points(float(cp['rho']), float(cp['radius_px']), fr, float(cp['margin_px'])):
            e = disc_element(len(els), (x, y), rc, subtype='dot', corner=name)
            els.append(e)
            r = _roi(len(rois), 'dot', (x, y), (rc, rc), int(cp['window_px']), element_ids=[e['id']], measures=['psf', 'centroid', 'ri_ratio'])
            r['corner'] = name
            rois.append(r)
    return (els, [lat], rois, {})

def _build_checker(p: dict, fr: dict, zoo: dict) -> tuple[list, list, list, dict]:
    px = fr['px_cu']
    s = float(p['square_px']) * px
    a = float(p['angle_deg'])
    ex, ey = map(float, p['extent_cu'])
    Rm = _rotm(a)
    win = int(p['window_px'])
    hw = 0.5 * win * px
    ht = float(p.get('target_half_px', 0.5 * win)) * px
    mm = float(p.get('member_margin_sq', 1.0)) * s
    n = int(math.ceil(math.hypot(ex, ey) / s)) + 1
    cp = p.get('corner')
    xc_pts, knock = ([], [])
    if cp:
        xh = float(cp['half_px']) * px
        xc_half_px = float(cp['half_px']) * (abs(math.cos(math.radians(a))) + abs(math.sin(math.radians(a))))
        xc_pts = corner_points(float(cp['rho']), xc_half_px, fr, float(cp['margin_px']))
        kh = float(cp['knockout_half_px']) * px
        knock = [[x - kh, y - kh, x + kh, y + kh] for _, x, y in xc_pts]

    def near_knockout(x: float, y: float) -> bool:
        return any((k[0] - mm < x < k[2] + mm and k[1] - mm < y < k[3] + mm for k in knock))
    members = []
    for j in range(-n, n + 1):
        for i in range(-n, n + 1):
            xy = Rm @ np.array([i * s, j * s])
            if abs(xy[0]) <= ex - mm and abs(xy[1]) <= ey - mm and (not near_knockout(xy[0], xy[1])):
                members.append([i, j, float(xy[0]), float(xy[1])])
    lat = {'id': 0, 'type': 'checkerboard', 'origin': [0.0, 0.0], 'square': s, 'angle_deg': a, 'extent': [ex, ey], 'dark_parity': int(p.get('dark_parity', 0)), 'dark_rule': "board coords (x', y') = R(-angle) (x, y); cell (i, j) = (floor(x'/square), floor(y'/square)) is dark when (i + j) % 2 == dark_parity; paper outside |x| <= ex, |y| <= ey", 'members': members, 'n_members': len(members), 'member_format': '[i, j, x, y] (cu): inner X-corner at board point (i, j) * square'}
    if knock:
        lat['knockouts'] = knock
        lat['dark_rule'] += '; paper inside every knockouts rectangle [x0, y0, x1, y1]'
    pts = np.array([[m[2], m[3]] for m in members])
    rois, used = ([], set())
    for fx, fy in field_points(zoo['field_point_sets'][p['roi_points']], fr):
        k = int(np.argmin(np.hypot(pts[:, 0] - fx, pts[:, 1] - fy)))
        if k in used:
            continue
        used.add(k)
        i, j, x, y = members[k]
        rois.append(_roi(len(rois), 'checker_corner', (x, y), (ht, ht), win, lattice_refs=[{'lattice_id': 0, 'index': [i, j]}], field_point=(fx, fy), measures=['psf', 'corner_position', 'esf_mtf']))
    els = []
    for name, x, y in xc_pts:
        h = xh * (abs(math.cos(math.radians(a))) + abs(math.sin(math.radians(a))))
        e = {'id': len(els), 'type': 'xcorner', 'center': [x, y], 'half_size': xh, 'angle_deg': a, 'phase': str(cp.get('phase', 'A')), 'corner': name, 'bbox': [x - h, y - h, x + h, y + h], 'pattern': '2 x 2 checker of side 2*half_size rotated by angle_deg (local frame = R(-angle)(p - center)); phase A = dark top-left + bottom-right local quadrants, B = the other two; the X-corner (saddle point) is the centre; paper around (board knocked out)'}
        els.append(e)
        r = _roi(len(rois), 'checker_corner', (x, y), (h, h), int(cp['window_px']), element_ids=[e['id']], measures=['psf', 'corner_position'])
        r['corner'] = name
        rois.append(r)
    return (els, [lat], rois, {})

def _build_circles(p: dict, fr: dict, zoo: dict) -> tuple[list, list, list, dict]:
    px = fr['px_cu']
    Ro = float(p['r_out_px']) * px
    Ri = Ro * (1.0 - float(p['ring_width_frac']))
    kinds = list(p.get('kinds', ['ring']))
    els, rois = ([], [])
    for k, c in enumerate(field_points(zoo['field_point_sets'][p['roi_points']], fr)):
        kind = kinds[k % len(kinds)]
        e = ring_element(k, c, Ri, Ro) if kind == 'ring' else disc_element(k, c, Ro, subtype='circle')
        els.append(e)
        rois.append(_roi(k, kind, c, (Ro, Ro), p['window_px'], element_ids=[k], field_point=c, measures=['psf', 'centroid', 'edge_mtf_all_orientations']))
    return (els, [], rois, {})

def _build_siemens(p: dict, fr: dict, zoo: dict) -> tuple[list, list, list, dict]:
    px = fr['px_cu']
    R = float(p['radius_px']) * px
    n = int(p['n_cycles'])
    r_in = n / math.pi * px
    els, rois = ([], [])
    for k, c in enumerate(field_points(zoo['field_point_sets'][p['roi_points']], fr)):
        x, y = c
        els.append({'id': k, 'type': 'star', 'center': [x, y], 'radius': R, 'r_in': r_in, 'n_cycles': n, 'profile': p.get('profile', 'sine'), 'bbox': [x - R, y - R, x + R, y + R], 'pattern': 'I = mid + amp cos(n phi) for r_in <= r <= radius (mid = (ink + paper)/2, amp = (paper - ink)/2), mid for r < r_in, paper outside; local frequency n / (2 pi r) cycles per cu'})
        rois.append(_roi(k, 'star', c, (R, R), p['window_px'], element_ids=[k], field_point=c, measures=['s_sfr_mtf', 'psf']))
    return (els, [], rois, {})

def noise_values(seed: int, patch_id: int, n: int, kind: str, ink: float, paper: float) -> np.ndarray:
    rng = np.random.Generator(np.random.PCG64(np.random.SeedSequence([int(seed), int(patch_id)])))
    if kind == 'bernoulli':
        return np.where(rng.random((n, n)) < 0.5, ink, paper).astype(np.float64)
    if kind == 'white':
        return ink + (paper - ink) * rng.random((n, n))
    raise ValueError(f'noise kind {kind!r}')

def _build_noise(p: dict, fr: dict, zoo: dict) -> tuple[list, list, list, dict]:
    px = fr['px_cu']
    cell = float(p['cell_px']) * px
    n = int(round(float(p['side_px']) / float(p['cell_px'])))
    side = n * cell
    kinds = list(p.get('kinds', ['bernoulli']))
    if p.get('roi_points'):
        pts = field_points(zoo['field_point_sets'][p['roi_points']], fr)
    else:
        pts = [(float(x), float(y)) for y in p['rows_y'] for x in p['cols_x']]
        cx, cy = p.get('corner_xy', [None, None])
        if cx is not None:
            pts += [(-cx, -cy), (cx, -cy), (cx, cy), (-cx, cy)]
    pts += _far_points(p, fr)
    els, rois = ([], [])
    for k, (x, y) in enumerate(pts):
        kind = kinds[k % len(kinds)]
        h = 0.5 * side
        els.append({'id': k, 'type': 'noise_patch', 'center': [x, y], 'side': side, 'cell': cell, 'n': n, 'kind': kind, 'seed': int(p['seed']), 'patch_id': k, 'bbox': [x - h, y - h, x + h, y + h], 'pattern': 'axis-aligned n x n cells, cell (i, j) covers [x0 + i cell, x0 + (i+1) cell) x [y0 + j cell, ...), x0 = center - side/2; values = lensrestore.engine.data.chart_zoo.noise_values(seed, patch_id, n, kind, ink, paper)[j, i]'})
        rois.append(_roi(k, f'noise_{kind}', (x, y), (h, h), p['window_px'], element_ids=[k], measures=['psf_nonblind', 'mtf_white_spectrum']))
    return (els, [], rois, {})

def _build_multi_target(p: dict, fr: dict, zoo: dict) -> tuple[list, list, list, dict]:
    from lensrestore.engine.data.charts import multi_target_layout
    W, H, rho_px, px = (fr['width_px'], fr['height_px'], fr['rho_px'], fr['px_cu'])
    gen = dict(p.get('generator', {}))
    grid = tuple(gen.pop('grid', (5, 7)))
    ang = float(gen.pop('angle_deg', 5.0))
    if 'corner_apex' in gen and isinstance(gen['corner_apex'], list):
        gen['corner_apex'] = tuple(gen['corner_apex'])
    meta = multi_target_layout(H, W, grid=grid, angle_deg=ang, **gen)
    cxp, cyp = ((W - 1) / 2.0, (H - 1) / 2.0)

    def cu(pt):
        return [(float(pt[0]) - cxp) / rho_px, (float(pt[1]) - cyp) / rho_px]
    els = []
    src_of: dict[int, int] = {}
    excl = {str(k) for k in p.get('exclude_kinds', [])}
    removed: list[dict] = []
    for t in meta['targets']:
        tag = {k: t[k] for k in ('cell', 'sub', 'corner', 'tier', 'apex') if k in t}
        tag['source_target_id'] = int(t['id'])
        c = cu(t['center_px'])
        eid = len(els)
        if 'circle' in excl and t['type'] in ('disc', 'ring'):
            removed.append({'source_target_id': int(t['id']), 'type': t['type'], 'center': c, 'radius_px': float(t['radius_px']), 'cell': t.get('cell'), 'sub': t.get('sub')})
            continue
        if t['type'] == 'slanted_square':
            els.append(square_element(eid, c, float(t['side_px']) * px, float(t['angle_deg']), **tag))
        elif t['type'] in ('disc', 'dot'):
            els.append(disc_element(eid, c, float(t['radius_px']) * px, subtype='dot' if t['type'] == 'dot' else 'circle', **tag))
        elif t['type'] == 'ring':
            els.append(ring_element(eid, c, float(t['radius_in_px']) * px, float(t['radius_px']) * px, **tag))
        elif t['type'] == 'bg_patch':
            x0, y0, x1, y1 = t['roi']
            a, b = (cu((x0 - 0.5, y0 - 0.5)), cu((x1 - 0.5, y1 - 0.5)))
            els.append({'id': eid, 'type': 'paper_patch', 'center': c, 'bbox': [a[0], a[1], b[0], b[1]], 'level': 'paper', **tag})
        else:
            raise ValueError(f'unexpected multi_target type {t['type']}')
        src_of[int(t['id'])] = eid
    for f in meta.get('fiducials', []):
        c = cu(f['center_px'])
        hs = float(f['half_size_px']) * px
        els.append({'id': len(els), 'type': 'fiducial', 'center': c, 'half_size': hs, 'phase': f['phase'], 'name': f['name'], 'bbox': [c[0] - hs, c[1] - hs, c[0] + hs, c[1] + hs], 'pattern': '2x2 checker of side 2*half_size; phase A = dark top-left + bottom-right quadrants, B = dark top-right + bottom-left; saddle point at the centre'})
    kinds = {'slanted_square': 'square', 'ring': 'ring', 'disc': 'disc', 'circle': 'disc'}
    want = [kinds[k] for k in p.get('roi_kinds', ['slanted_square'])]
    cand = [e for e in els if e['type'] in want and (e['type'] != 'disc' or e.get('subtype') == 'circle')]
    cxy = np.array([e['center'] for e in cand])
    chosen: list[tuple[dict, Optional[tuple]]] = []
    seen = set()
    for fx, fy in field_points(zoo['field_point_sets'][p['roi_points']], fr):
        k = int(np.argmin(np.hypot(cxy[:, 0] - fx, cxy[:, 1] - fy)))
        if cand[k]['id'] in seen:
            continue
        seen.add(cand[k]['id'])
        chosen.append((cand[k], (fx, fy)))
    if p.get('include_apex', True):
        for e in els:
            if e.get('apex') and e['id'] not in seen:
                seen.add(e['id'])
                chosen.append((e, None))
    marg = float(p.get('window_margin_px', 32)) * px
    rois = []
    for e, fp in chosen:
        c = e['center']
        hx = max(abs(e['bbox'][0] - c[0]), abs(e['bbox'][2] - c[0]))
        hy = max(abs(e['bbox'][1] - c[1]), abs(e['bbox'][3] - c[1]))
        kind = {'square': 'slanted_square'}.get(e['type'], e.get('subtype', e['type']))
        win = _ceil_to(2.0 * (max(hx, hy) + marg) / px, 16)
        meas = {'slanted_square': ['esf_mtf', 'psf', 'centroid'], 'dot': ['psf', 'centroid']}.get(kind, ['psf', 'centroid', 'edge_mtf_all_orientations'])
        rois.append(_roi(len(rois), kind, c, (hx, hy), win, element_ids=[e['id']], field_point=fp, measures=meas))
    extra = {'source_meta': {'generator': 'lensrestore.engine.data.charts.multi_target_layout', 'frame_hw': [H, W], 'grid': list(grid), 'angle_deg': ang, 'kwargs': _r6(dict(p.get('generator', {}))), 'layout_name': meta.get('layout_name'), 'layout_note': meta.get('layout_note'), 'field_reach': meta.get('field_reach'), 'by_type': meta.get('by_type'), 'corner_apex': meta.get('corner_apex'), 'corner_clusters': [{k: v for k, v in c.items() if k in ('corner', 'apex', 'apex_r')} for c in meta.get('corner_clusters', [])], 'pixel_to_cu': 'x_cu = (x_px - (W-1)/2) / rho_px, y_cu = (y_px - (H-1)/2) / rho_px, rho_px = hypot(W, H)/2'}}
    if excl:
        extra['source_meta']['excluded_kinds'] = sorted(excl)
        extra['source_meta']['removed_targets'] = removed
        extra['source_meta']['removed_note'] = 'targets of the generator that this chart leaves out (paper there)'
    return (els, [], rois, extra)

def micro_dot_zone(rho: float, zones: Sequence[Sequence[float]]) -> tuple[int, float]:
    for z in zones:
        if rho <= float(z[0]) + 1e-12:
            return (int(z[1]), float(z[2]))
    raise ValueError(f'no micro-dot zone for rho {rho}')

def _build_micro_dot(p: dict, fr: dict, zoo: dict) -> tuple[list, list, list, dict]:
    px = fr['px_cu']
    R_px = float(p['dot_radius_px'])
    R = R_px * px
    ang = float(p['angle_deg'])
    Rm = _rotm(ang)
    zones = p['zones']
    pseed = p.get('phase_seed')
    els, rois = ([], [])

    def add_panel(center, n: int, pitch_px: float, window_px: int, extra: dict, fp=None):
        c0 = np.asarray(center, dtype=np.float64)
        ids, xy = ([], [])
        if n > 1 and pseed is not None:
            rng = np.random.Generator(np.random.PCG64(np.random.SeedSequence([int(pseed), len(rois)])))
            permx, permy = (rng.permutation(n * n), rng.permutation(n * n))
        else:
            permx = permy = None
        for j in range(n):
            for i in range(n):
                k = j * n + i
                o = [0.0, 0.0] if permx is None else [(int(permx[k]) + 0.5) / (n * n) - 0.5, (int(permy[k]) + 0.5) / (n * n) - 0.5]
                loc = np.array([(i - 0.5 * (n - 1)) * pitch_px + o[0], (j - 0.5 * (n - 1)) * pitch_px + o[1]]) * px
                c = Rm @ loc + c0
                e = disc_element(len(els), c.tolist(), R, subtype='micro_dot', panel=len(rois), index=[i, j], phase_offset_px=o)
                els.append(e)
                ids.append(e['id'])
                xy.append(c)
        xy = np.array(xy)
        hx = float(np.abs(xy[:, 0] - c0[0]).max()) + R
        hy = float(np.abs(xy[:, 1] - c0[1]).max()) + R
        r = _roi(len(rois), 'micro_dot_panel', c0.tolist(), (hx, hy), window_px, element_ids=ids, field_point=fp, measures=['psf_2d_nonblind', 'centroid', 'registration', 'phase_diversity'])
        r['panel'] = {'n': n, 'pitch_px': pitch_px, 'angle_deg': ang, 'dot_radius_px': R_px, 'n_dots': n * n, 'phase_offsets': None if permx is None else f'stratified sub-pixel offsets (+-0.5 px, n^2 bins per axis; PCG64 seed [{pseed}, panel])', **extra}
        rois.append(r)
    for fx, fy in field_points(zoo['field_point_sets'][p['panel_points']], fr):
        rho, _ = _polar(fx, fy)
        n, pitch = micro_dot_zone(rho, zones)
        half_px = 0.5 * (n - 1) * pitch * (abs(math.cos(math.radians(ang))) + abs(math.sin(math.radians(ang)))) + R_px
        win = _ceil_to(2.0 * (half_px + pitch + 8.0), 16)
        add_panel((fx, fy), n, pitch, win, {'zone_pitch_px': pitch}, fp=(fx, fy))
    cp = p.get('corner')
    if cp:
        for name, x, y in corner_points(float(cp['rho']), R_px, fr, float(cp['margin_px'])):
            add_panel((x, y), 1, 0.0, int(cp['window_px']), {'corner': name})
            rois[-1]['corner'] = name
    fd = p.get('fiducials')
    if fd:
        hs = float(fd['half_size_px']) * px
        k = 0
        for item in fd['points']:
            for x, y in field_points([item], fr):
                els.append({'id': len(els), 'type': 'fiducial', 'center': [x, y], 'half_size': hs, 'phase': 'A' if k == 0 else 'B', 'name': f'fid_{k}', 'bbox': [x - hs, y - hs, x + hs, y + hs], 'pattern': '2x2 checker of side 2*half_size; phase A = dark top-left + bottom-right quadrants, B = dark top-right + bottom-left; saddle point at the centre'})
                k += 1
    return (els, [], rois, {})
_BUILDERS = {'slanted_edge_grid': _build_edge_grid, 'dot_grid': _build_dot_grid, 'checkerboard_x': _build_checker, 'multi_target': _build_multi_target, 'circle_ring': _build_circles, 'siemens_star': _build_siemens, 'random_noise': _build_noise, 'micro_dot_panel': _build_micro_dot}
_FIELD_SET_KEYS = ('roi_points', 'field_points', 'panel_points')

def layout_uses_v11(lay: dict) -> bool:
    if any((e['type'] == 'xcorner' or e.get('subtype') == 'micro_dot' for e in lay['elements'])):
        return True
    if any(('knockouts' in lt for lt in lay.get('lattices', []))):
        return True
    return any(('edge_rois' in r or 'corner' in r or 'panel' in r for r in lay['rois']))

def spec_sha256(chart_id: str, zoo: Optional[dict]=None) -> str:
    zoo = zoo or load_zoo()
    spec = zoo['charts'][chart_id]
    fr = sensor_frame()
    blob = {'zoo_version': ZOO_VERSION, 'chart_id': chart_id, 'family': spec['family'], 'split': spec['split'], 'params': spec['params'], 'levels': zoo['levels'], 'field_point_sets': {k: zoo['field_point_sets'][k] for k in sorted(zoo['field_point_sets']) if k in {spec['params'].get(n) for n in _FIELD_SET_KEYS}}, 'frame': {k: fr[k] for k in ('width_px', 'height_px')}}
    return hashlib.sha256(_canon(blob).encode()).hexdigest()

def build_layout(chart_id: str, zoo: Optional[dict]=None) -> dict:
    zoo = zoo or load_zoo()
    if chart_id not in zoo['charts']:
        raise KeyError(f'unknown chart {chart_id!r}; zoo has {sorted(zoo['charts'])}')
    spec = zoo['charts'][chart_id]
    fam = spec['family']
    if fam not in _BUILDERS:
        raise ValueError(f'unknown family {fam!r}')
    if spec['split'] not in SPLITS:
        raise ValueError(f'split must be one of {SPLITS}')
    fr = sensor_frame()
    els, lats, rois, extra = _BUILDERS[fam](spec['params'], fr, zoo)
    by_type: dict[str, int] = {}
    for e in els:
        by_type[e['type']] = by_type.get(e['type'], 0) + 1
    for lt in lats:
        by_type[lt['type'] + '_members'] = lt['n_members']
    rhos = [r['rho'] for r in rois]
    lay = {'schema': LAYOUT_SCHEMA, 'chart_id': chart_id, 'split': spec['split'], 'family': fam, 'title': spec.get('title', chart_id), 'params': _r6(spec['params']), 'params_sha256': spec_sha256(chart_id, zoo), 'frame': {'aspect': f'{fr['width_px']}:{fr['height_px']}', 'half_width': fr['half_w'], 'half_height': fr['half_h'], 'px_cu_nominal': fr['px_cu'], 'sensor': fr['sensor'], 'sensor_config': fr['sensor_config']}, 'coords': {'unit': 'cu = half diagonal of the active area (sensor aspect)', 'origin': 'chart centre = optical axis', 'x': 'right', 'y': 'down (upright read-out image)', 'angles': 'deg, 0 = +x, positive = clockwise on screen; azimuth = atan2(y, x)', 'px_nominal': '1 nominal native pixel = px_cu_nominal cu (sensor half diagonal in px = 1 cu)'}, 'levels': dict(zoo['levels']), 'background': 'paper (the chart plane beyond the active area is paper too)', 'field_mapping': FIELD_MAPPING_DOC, 'elements': els, 'lattices': lats, 'rois': rois, 'summary': {'n_elements': len(els), 'n_lattices': len(lats), 'n_rois': len(rois), 'by_type': by_type, 'roi_rho_min': min(rhos) if rhos else None, 'roi_rho_max': max(rhos) if rhos else None, 'roi_window_px': sorted({r['window_px'] for r in rois})}, 'generator': {'module': 'lensrestore.engine.data.chart_zoo', 'version': ZOO_VERSION, 'source': zoo.get('_path')}}
    lay.update(extra)
    if layout_uses_v11(lay):
        lay['schema'] = LAYOUT_SCHEMA_V11
    return _r6(lay)

def write_layouts(root: Path=LAYOUT_DIR, zoo: Optional[dict]=None) -> dict[str, Path]:
    zoo = zoo or load_zoo()
    Path(root).mkdir(parents=True, exist_ok=True)
    out = {}
    for cid in zoo['charts']:
        lay = build_layout(cid, zoo)
        p = layout_path(cid, root)
        p.write_text(json.dumps(lay, indent=1, ensure_ascii=False), encoding='utf-8')
        out[cid] = p
    return out

def load_layout(chart_id: str, root: Path=LAYOUT_DIR, check: bool=True) -> dict:
    p = layout_path(chart_id, root)
    if not p.exists():
        return build_layout(chart_id)
    lay = json.loads(p.read_text(encoding='utf-8'))
    if check and lay.get('params_sha256') != spec_sha256(chart_id):
        raise RuntimeError(f'{p} is stale (zoo.yaml changed): write the layouts again (python -m lensrestore layouts <sensor.yaml> <folder>)')
    return lay

def _t():
    import torch
    return torch

class ChartPattern:

    def __init__(self, layout: dict):
        self.layout = layout
        self.paper = float(layout['levels']['paper'])
        self.ink = float(layout['levels']['ink'])
        self.elements = [e for e in layout['elements'] if e['type'] != 'paper_patch']
        self.bbox = np.array([e['bbox'] for e in self.elements], dtype=np.float64).reshape(-1, 4)
        self.lattices = list(layout.get('lattices', []))
        self._noise: dict = {}
        self._dev_cache: dict = {}

    def noise_array(self, e: dict) -> np.ndarray:
        key = e['id']
        if key not in self._noise:
            self._noise[key] = noise_values(e['seed'], e['patch_id'], e['n'], e['kind'], self.ink, self.paper)
        return self._noise[key]

    @staticmethod
    def _ramp(d, w):
        torch = _t()
        if w <= 1e-15:
            return (d < 0).to(d.dtype)
        return torch.clamp(0.5 - d / w, 0.0, 1.0)

    @staticmethod
    def _box1d(lo, hi, a, w):
        torch = _t()
        if w <= 1e-15:
            return ((a >= lo) & (a < hi)).to(a.dtype)
        return torch.clamp(torch.minimum(a + 0.5 * w, torch.full_like(a, hi)) - torch.maximum(a - 0.5 * w, torch.full_like(a, lo)), min=0.0) / w

    @staticmethod
    def _tri(u):
        torch = _t()
        m = torch.remainder(u, 2.0)
        return 1.0 - torch.abs(m - 1.0)

    def _sq_avg(self, u, h):
        torch = _t()
        if h <= 1e-15:
            return 1.0 - 2.0 * torch.remainder(torch.floor(u), 2.0)
        return (self._tri(u + h) - self._tri(u - h)) / (2.0 * h)

    def _square_ink(self, x, y, w, e):
        torch = _t()
        a = math.radians(e['angle_deg'])
        dx, dy = (x - e['center'][0], y - e['center'][1])
        lx = (math.cos(a) * dx + math.sin(a) * dy).abs()
        ly = (-math.sin(a) * dx + math.cos(a) * dy).abs()
        h = 0.5 * e['side']
        qx, qy = (lx - h, ly - h)
        out = torch.sqrt(torch.clamp(qx, min=0.0) ** 2 + torch.clamp(qy, min=0.0) ** 2)
        d = out + torch.clamp(torch.maximum(qx, qy), max=0.0)
        return self._ramp(d, w)

    def _disc_ink(self, x, y, w, e):
        torch = _t()
        d = torch.hypot(x - e['center'][0], y - e['center'][1]) - e['radius']
        return self._ramp(d, w)

    def _ring_ink(self, x, y, w, e):
        torch = _t()
        rr = torch.hypot(x - e['center'][0], y - e['center'][1])
        rc, hw = (0.5 * (e['r_in'] + e['r_out']), 0.5 * (e['r_out'] - e['r_in']))
        return self._ramp(torch.abs(rr - rc) - hw, w)

    def _fiducial_ink(self, x, y, w, e):
        hs = e['half_size']
        u = (x - e['center'][0]) / hs
        v = (y - e['center'][1]) / hs
        wn = w / hs
        Iu = self._box1d(-1.0, 1.0, u, wn)
        Iv = self._box1d(-1.0, 1.0, v, wn)
        Su = self._box1d(0.0, 1.0, u, wn) - self._box1d(-1.0, 0.0, u, wn)
        Sv = self._box1d(0.0, 1.0, v, wn) - self._box1d(-1.0, 0.0, v, wn)
        sig = 1.0 if e['phase'] == 'A' else -1.0
        return 0.5 * (Iu * Iv + sig * Su * Sv)

    def _xcorner_ink(self, x, y, w, e):
        a = math.radians(float(e.get('angle_deg', 0.0)))
        dx, dy = (x - e['center'][0], y - e['center'][1])
        hs = e['half_size']
        u = (math.cos(a) * dx + math.sin(a) * dy) / hs
        v = (-math.sin(a) * dx + math.cos(a) * dy) / hs
        wn = w / hs
        Iu = self._box1d(-1.0, 1.0, u, wn)
        Iv = self._box1d(-1.0, 1.0, v, wn)
        Su = self._box1d(0.0, 1.0, u, wn) - self._box1d(-1.0, 0.0, u, wn)
        Sv = self._box1d(0.0, 1.0, v, wn) - self._box1d(-1.0, 0.0, v, wn)
        sig = 1.0 if e['phase'] == 'A' else -1.0
        return 0.5 * (Iu * Iv + sig * Su * Sv)

    def _star_delta(self, x, y, w, e):
        torch = _t()
        dx, dy = (x - e['center'][0], y - e['center'][1])
        r = torch.hypot(dx, dy)
        phi = torch.atan2(dy, dx)
        n = float(e['n_cycles'])
        mid, amp = (0.5 * (self.ink + self.paper), 0.5 * (self.paper - self.ink))
        rs = torch.clamp(r, min=1e-12)
        if e.get('profile', 'sine') == 'sine':
            if w > 1e-15:
                arg = torch.clamp(n * w / (2.0 * rs), max=math.pi)
                att = torch.where(arg > 1e-09, torch.sin(arg) / torch.clamp(arg, min=1e-09), torch.ones_like(arg))
            else:
                att = torch.ones_like(r)
            sv = mid + amp * torch.cos(n * phi) * att
        else:
            k = n / math.pi
            t = phi * k
            frac = t - torch.floor(t)
            dist = torch.minimum(frac, 1.0 - frac) / k * rs
            par = torch.remainder(torch.floor(t), 2.0) < 0.5
            cov = torch.clamp(0.5 + dist / max(w, 1e-15), 0.0, 1.0)
            inkf = torch.where(par, cov, 1.0 - cov)
            sv = self.paper + (self.ink - self.paper) * inkf
        sv = torch.where(r < e['r_in'], torch.full_like(sv, mid), sv)
        disc = self._ramp(r - e['radius'], w)
        return (sv - self.paper) * disc

    def _noise_delta(self, x, y, w, e):
        torch = _t()
        c, n = (float(e['cell']), int(e['n']))
        x0 = e['center'][0] - 0.5 * n * c
        y0 = e['center'][1] - 0.5 * n * c
        u, v = ((x - x0) / c, (y - y0) / c)
        wn = w / c
        dev = x.device
        key = ('noise', e['id'], str(dev))
        if key not in self._dev_cache:
            self._dev_cache[key] = torch.as_tensor(self.noise_array(e) - self.paper, dtype=torch.float64, device=dev)
        vals = self._dev_cache[key].reshape(-1)
        if wn <= 1e-15:
            i, j = (torch.floor(u), torch.floor(v))
            ok = (i >= 0) & (i < n) & (j >= 0) & (j < n)
            idx = (j.clamp(0, n - 1) * n + i.clamp(0, n - 1)).long()
            return torch.where(ok, vals[idx], torch.zeros_like(u))
        h = 0.5 * wn
        K = int(math.ceil(wn)) + 1
        i0, j0 = (torch.floor(u - h), torch.floor(v - h))
        acc = torch.zeros_like(u)
        for a in range(K):
            ia = i0 + a
            ox = torch.clamp(torch.minimum(u + h, ia + 1.0) - torch.maximum(u - h, ia), min=0.0) / wn
            okx = (ia >= 0) & (ia < n)
            for b in range(K):
                jb = j0 + b
                oy = torch.clamp(torch.minimum(v + h, jb + 1.0) - torch.maximum(v - h, jb), min=0.0) / wn
                ok = okx & (jb >= 0) & (jb < n)
                idx = (jb.clamp(0, n - 1) * n + ia.clamp(0, n - 1)).long()
                acc = acc + torch.where(ok, vals[idx], torch.zeros_like(u)) * ox * oy
        return acc

    def _dot_lattice_ink(self, x, y, w, L):
        torch = _t()
        p = float(L['pitch'])
        ox, oy = L['origin']
        (i_lo, i_hi), (j_lo, j_hi) = L['index_range']
        i = torch.clamp(torch.round((x - ox) / p), i_lo, i_hi)
        j = torch.clamp(torch.round((y - oy) / p), j_lo, j_hi)
        d = torch.hypot(x - (ox + i * p), y - (oy + j * p)) - float(L['radius'])
        return self._ramp(d, w)

    def _checker_ink(self, x, y, w, L):
        s = float(L['square'])
        a = math.radians(L['angle_deg'])
        ox, oy = L['origin']
        dx, dy = (x - ox, y - oy)
        xb = (math.cos(a) * dx + math.sin(a) * dy) / s
        yb = (-math.sin(a) * dx + math.cos(a) * dy) / s
        h = 0.5 * w / s
        sig = 1.0 if int(L.get('dark_parity', 0)) == 0 else -1.0
        dark = 0.5 * (1.0 + sig * self._sq_avg(xb, h) * self._sq_avg(yb, h))
        ex, ey = L['extent']
        inside = self._box1d(-ex, ex, x, w) * self._box1d(-ey, ey, y, w)
        for k0, k1, k2, k3 in L.get('knockouts', []):
            inside = inside * (1.0 - self._box1d(k0, k2, x, w) * self._box1d(k1, k3, y, w))
        return dark * inside

    def radiance(self, x, y, w: float=0.0):
        torch = _t()
        x = torch.as_tensor(x, dtype=torch.float64)
        y = torch.as_tensor(y, dtype=torch.float64, device=x.device)
        w = float(max(w, 0.0))
        ink = torch.zeros_like(x)
        delta = torch.zeros_like(x)
        if x.numel() == 0:
            return delta + self.paper
        if self.bbox.size:
            pad = w + 1e-09
            xmin, xmax = (float(x.min()) - pad, float(x.max()) + pad)
            ymin, ymax = (float(y.min()) - pad, float(y.max()) + pad)
            b = self.bbox
            sel = np.flatnonzero((b[:, 2] >= xmin) & (b[:, 0] <= xmax) & (b[:, 3] >= ymin) & (b[:, 1] <= ymax))
            for k in sel:
                e = self.elements[int(k)]
                t = e['type']
                if t == 'square':
                    ink = ink + self._square_ink(x, y, w, e)
                elif t == 'disc':
                    ink = ink + self._disc_ink(x, y, w, e)
                elif t == 'ring':
                    ink = ink + self._ring_ink(x, y, w, e)
                elif t == 'fiducial':
                    ink = ink + self._fiducial_ink(x, y, w, e)
                elif t == 'xcorner':
                    ink = ink + self._xcorner_ink(x, y, w, e)
                elif t == 'star':
                    delta = delta + self._star_delta(x, y, w, e)
                elif t == 'noise_patch':
                    delta = delta + self._noise_delta(x, y, w, e)
        for L in self.lattices:
            if L['type'] == 'dot_lattice':
                ink = ink + self._dot_lattice_ink(x, y, w, L)
            elif L['type'] == 'checkerboard':
                ink = ink + self._checker_ink(x, y, w, L)
        return self.paper + (self.ink - self.paper) * torch.clamp(ink, 0.0, 1.0) + delta

@dataclass
class Framing:
    half_diag_tan: float
    roll_deg: float = 0.0
    offset_cu: tuple = (0.0, 0.0)
    overfill: float = 0.0
    theta_corner_deg: Optional[float] = None
    design: Optional[str] = None
    source: str = ''

    def chart_to_uv(self, x, y):
        c, s = (math.cos(math.radians(self.roll_deg)), math.sin(math.radians(self.roll_deg)))
        xs, ys = (np.asarray(x, dtype=np.float64) - self.offset_cu[0], np.asarray(y, dtype=np.float64) - self.offset_cu[1])
        return (self.half_diag_tan * (c * xs - s * ys), self.half_diag_tan * (s * xs + c * ys))

    def uv_to_chart(self, u, v):
        c, s = (math.cos(math.radians(self.roll_deg)), math.sin(math.radians(self.roll_deg)))
        xr, yr = (u / self.half_diag_tan, v / self.half_diag_tan)
        return (c * xr + s * yr + self.offset_cu[0], -s * xr + c * yr + self.offset_cu[1])

    def to_dict(self) -> dict:
        d = asdict(self)
        d['offset_cu'] = list(self.offset_cu)
        d['mapping'] = FIELD_MAPPING_DOC
        return d

    @classmethod
    def from_dict(cls, d: dict) -> 'Framing':
        return cls(**{k: tuple(v) if k == 'offset_cu' else v for k, v in d.items() if k in cls.__dataclass_fields__})

@functools.lru_cache(maxsize=32)
def _corner_angle_cached(path: str, sha: str, wl_um: float, rho_mm: float) -> float:
    from lensrestore.engine.optrender.lens import Prescription, Tracer
    from lensrestore.engine.optrender.pupil import corner_angle
    pres = Prescription.from_yaml(path)
    tr = Tracer(pres, [wl_um], device='cpu')
    return float(corner_angle(tr, rho_mm, 0, tr.z_image))

def resolve_design_path(design: str | Path) -> Path:
    from lensrestore.engine.optrender.units import resolve_design
    p = Path(str(design))
    if p.suffix.lower() in ('.yaml', '.yml'):
        path = resolve_design(p)
    elif p.name.startswith('zoo_'):
        path = LENS_ZOO_DIR / f'{p.name}.yaml'
    else:
        path = resolve_design(p.name)
    if not Path(path).exists():
        raise FileNotFoundError(f'design {design!r}: {path} does not exist (give the path of a lens YAML file; in a job, run the design stage first)')
    return Path(path)

def nominal_corner_angle(design: str) -> dict:
    from lensrestore.engine.optrender.spectral import default_spectral
    from lensrestore.engine.optrender.units import file_sha256
    fr = sensor_frame()
    path = resolve_design_path(design)
    wl = float(default_spectral().ref_wavelength(1))
    rho_mm = fr['rho_px'] * fr['pitch_um'] * 0.001
    sha = file_sha256(path)
    th = _corner_angle_cached(str(path), sha, wl, rho_mm)
    return {'theta_corner_rad': th, 'theta_corner_deg': math.degrees(th), 'wavelength_um': wl, 'rho_max_mm': rho_mm, 'design_path': _rel_to_root(Path(path).resolve()).as_posix(), 'design_sha256': sha}

@functools.lru_cache(maxsize=32)
def _working_fno_cached(path: str, sha: str, wl_um: float) -> tuple[float, float]:
    from lensrestore.engine.optrender.lens import Prescription, Tracer
    pres = Prescription.from_yaml(path)
    tr = Tracer(pres, [wl_um], device='cpu')
    r = tr.trace_field(0.0, np.array([0.0]), np.array([1.0]), 0, apertures=False)
    if not bool(r.valid.cpu().numpy()[0]):
        raise RuntimeError(f'{path}: on-axis marginal ray fails')
    L, M, N = (float(v.cpu().numpy()[0]) for v in (r.L, r.M, r.N))
    sin_u = math.hypot(L, M) / math.sqrt(L * L + M * M + N * N)
    return (1.0 / (2.0 * sin_u), sin_u)

def nominal_working_fno(design: str | Path) -> dict:
    from lensrestore.engine.optrender.spectral import default_spectral
    from lensrestore.engine.optrender.units import file_sha256
    path = resolve_design_path(design)
    wl = float(default_spectral().ref_wavelength(1))
    n, sin_u = _working_fno_cached(str(path), file_sha256(path), wl)
    return {'fno_working': n, 'sin_u_image': sin_u, 'wavelength_um': wl, 'design_path': _rel_to_root(Path(path).resolve()).as_posix(), 'method': "real on-axis marginal ray (stop edge) of the nominal design, N = 1 / (2 sin u'), G reference"}

def nominal_framing(design: str, overfill: Optional[float]=None, roll_deg: Optional[float]=None, offset_cu: Optional[Sequence[float]]=None, zoo: Optional[dict]=None) -> Framing:
    zoo = zoo or load_zoo()
    fz = zoo.get('framing', {})
    ov = float(fz.get('overfill', 0.0) if overfill is None else overfill)
    roll = float(fz.get('roll_deg', 0.0) if roll_deg is None else roll_deg)
    off = tuple((float(v) for v in (fz.get('offset_cu', [0.0, 0.0]) if offset_cu is None else offset_cu)))
    nc = nominal_corner_angle(design)
    return Framing(half_diag_tan=math.tan(nc['theta_corner_rad']) * (1.0 + ov), roll_deg=roll, offset_cu=off, overfill=ov, theta_corner_deg=nc['theta_corner_deg'], design=Path(str(design)).stem, source=f'nominal design {nc['design_path']} (sha256 {nc['design_sha256'][:12]}), G {nc['wavelength_um']:.3f} um chief ray at the sensor corner ({nc['rho_max_mm']:.3f} mm)')

def fitted_framing(layout: dict, design: str, zoo: Optional[dict]=None, margin_px: Optional[float]=None, step: Optional[float]=None, max_steps: int=80) -> Framing:
    zoo = zoo or load_zoo()
    fz = zoo.get('framing', {})
    m = float(fz.get('fit_margin_px', 16.0) if margin_px is None else margin_px)
    st = float(fz.get('fit_step', 0.0025) if step is None else step)
    ov0 = float(fz.get('overfill', 0.0))
    fr = nominal_framing(design, zoo=zoo)
    worst0 = min((r['target_edge_margin_px'] for r in project_rois_nominal(layout, design, fr)))
    k = 0
    worst = worst0
    while worst < m and k < max_steps:
        k += 1
        fr = nominal_framing(design, overfill=ov0 - k * st, zoo=zoo)
        worst = min((r['target_edge_margin_px'] for r in project_rois_nominal(layout, design, fr)))
    if worst < m:
        raise RuntimeError(f'{layout['chart_id']} cannot be framed on {design} with {m} px target margin')
    if k:
        fr.source += f'; backed off from overfill {ov0:+.4f} to {fr.overfill:+.4f} so that every ROI target is >= {m:g} px inside the sensor (nominal design; worst margin {worst0:.1f} -> {worst:.1f} px)'
    return fr

def jittered_framing(framing: Framing, d_roll_deg: float=0.0, d_offset_cu: Sequence[float]=(0.0, 0.0), d_overfill: float=0.0, note: str='') -> Framing:
    ov = float(framing.overfill) + float(d_overfill)
    hdt = float(framing.half_diag_tan) if float(d_overfill) == 0.0 else float(framing.half_diag_tan) * (1.0 + ov) / (1.0 + float(framing.overfill))
    return Framing(half_diag_tan=hdt, roll_deg=float(framing.roll_deg) + float(d_roll_deg), offset_cu=(float(framing.offset_cu[0]) + float(d_offset_cu[0]), float(framing.offset_cu[1]) + float(d_offset_cu[1])), overfill=ov, theta_corner_deg=framing.theta_corner_deg, design=framing.design, source=framing.source + f'; ACTUAL placement of one capture = rig + error (roll {d_roll_deg:+.4f} deg, offset ({d_offset_cu[0]:+.5f}, {d_offset_cu[1]:+.5f}) cu, overfill {d_overfill:+.5f}){note}')

@functools.lru_cache(maxsize=1)
def _scene_class():
    from lensrestore.engine.optrender.scenes import Scene

    class ChartScene(Scene):

        def __init__(self, layout: dict, framing: Framing, public_framing: Optional[Framing]=None):
            self.layout = layout
            self.framing = framing
            self.public_framing = public_framing or framing
            self.pattern = ChartPattern(layout)
            self.name = f'chart_zoo:{layout['chart_id']}'
            self.calls = 0

        def radiance(self, u, v, footprint: float=0.0):
            import torch
            x, y = self.framing.uv_to_chart(u.to(torch.float64), v.to(torch.float64))
            g = self.pattern.radiance(x, y, float(footprint) / self.framing.half_diag_tan).to(torch.float32)
            self.calls += 1
            return g[None].expand(3, *g.shape).clone()

        def describe(self) -> dict:
            return {'name': self.name, 'chart_id': self.layout['chart_id'], 'split': self.layout['split'], 'family': self.layout['family'], 'layout_params_sha256': self.layout['params_sha256'], 'framing': self.public_framing.to_dict(), 'levels': self.layout['levels'], 'generator': 'lensrestore.engine.data.chart_zoo.ChartPattern (analytic, any resolution)'}
    return ChartScene

def chart_scene(layout: dict | str, framing: Framing, public_framing: Optional[Framing]=None):
    lay = load_layout(layout) if isinstance(layout, str) else layout
    return _scene_class()(lay, framing, public_framing)

def nominal_chief_map(design: str, n: int=2049) -> dict:
    nc = nominal_corner_angle(design)
    t, h = _chief_map_cached(str(PROJECT_ROOT / nc['design_path']), nc['design_sha256'], nc['wavelength_um'], nc['theta_corner_rad'], int(n))
    return {'tan': t, 'h_mm': h, **nc}

@functools.lru_cache(maxsize=16)
def _chief_map_cached(path: str, sha: str, wl_um: float, th_corner: float, n: int) -> tuple[np.ndarray, np.ndarray]:
    from lensrestore.engine.optrender.lens import Prescription, Tracer
    pres = Prescription.from_yaml(path)
    tr = Tracer(pres, [wl_um], device='cpu')
    th = np.linspace(0.0, min(1.02 * th_corner, math.radians(80)), n)
    r = tr.chief_rays(th, 0, z_end=tr.z_image)
    h = r.y.cpu().numpy()
    ok = r.valid.cpu().numpy() & np.isfinite(h)
    return (np.tan(th[ok]), h[ok])

def project_rois_nominal(layout: dict, design: str, framing: Optional[Framing]=None) -> list[dict]:
    fr = sensor_frame()
    framing = framing or nominal_framing(design)
    cm = nominal_chief_map(design)
    pitch_mm = fr['pitch_um'] * 0.001
    W, H = (fr['width_px'], fr['height_px'])
    cx, cy = ((W - 1) / 2.0, (H - 1) / 2.0)
    out = []
    for r in layout['rois']:
        hx, hy = r['half_extent']
        pts = [tuple(r['center'])] + [(r['center'][0] + sx * hx, r['center'][1] + sy * hy) for sx in (-1, 1) for sy in (-1, 1)]
        pix = []
        for x, y in pts:
            u, v = framing.chart_to_uv(x, y)
            t = math.hypot(float(u), float(v))
            hmm = float(np.interp(t, cm['tan'], cm['h_mm']))
            phi = math.atan2(float(v), float(u))
            pix.append((cx + hmm * math.cos(phi) / pitch_mm, cy + hmm * math.sin(phi) / pitch_mm))
        px_, py_ = pix[0]
        n = int(r['window_px'])
        box = [px_ - n / 2.0, py_ - n / 2.0, px_ + n / 2.0, py_ + n / 2.0]
        tx = [p[0] for p in pix[1:]]
        ty = [p[1] for p in pix[1:]]
        out.append({'roi_id': r['roi_id'], 'center_px': [px_, py_], 'r': math.hypot(px_ - cx, py_ - cy) / fr['rho_px'], 'azimuth_deg': math.degrees(math.atan2(py_ - cy, px_ - cx)), 'box': box, 'target_box_px': [min(tx), min(ty), max(tx), max(ty)], 'window_edge_margin_px': min(box[0] + 0.5, box[1] + 0.5, W - 0.5 - box[2], H - 0.5 - box[3]), 'target_edge_margin_px': min(min(tx) + 0.5, min(ty) + 0.5, W - 0.5 - max(tx), H - 0.5 - max(ty))})
    return out
