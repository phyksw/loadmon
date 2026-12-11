from lensrestore.engine.core.manifest import _rel_to_root
import copy
import json
from pathlib import Path
from typing import Any, Optional
import numpy as np
from lensrestore.engine.core.manifest import PROJECT_ROOT
from lensrestore.engine.data.chart_registry import LAYOUT_DIR, assert_trainable, layout_path, layout_sha256, load_zoo
CAPTURE_ROOT = PROJECT_ROOT / 'work' / 'captures'
CAPTURE_SCHEMA = 'capture_set/2'
SIDECAR_SCHEMA = 'capture_sidecar/2'
TRUTH_SUFFIX = '.truth.json'
LAYOUT_SNAPSHOT = 'layout.json'
PUBLIC_SIDECAR_KEYS = frozenset({'sidecar_schema', 'renderer', 'version', 'table_version', 'noise', 'bin', 'effective_pixel_um', 'window', 'units', 'spectral', 'sensor', 'created', 'created_by', 'design', 'unit_seed', 'unit_tag', 'scene', 'capture_id', 'chart_id', 'chart_split', 'layout_params_sha256', 'shot_id', 'shot_kind', 'dz_um_commanded', 'roi_id', 'roi_kind', 'window_box', 'window_r', 'window_azimuth_deg', 'rig_field_angle_deg', 'png_scale', 'shape_hwc', 'dtype_npy', 'png', 'files'})
TRUTH_SIDECAR_KEYS = ('tolerance_values', 'misalignment', 'refocus', 'truth')
GT_KEYS = frozenset({'tolerance_values', 'tolerances', 'misalignment', 'refocus', 'dz_um_actual', 'z_ref_mm', 'z_xp_mm', 'unit_dir', 'unit_json', 'unit_hash', 'prescription_hash', 'prescription_doc', 'design_path', 'focus_tables', 'focus_extension', 'render_info', 'kernel_size', 'psf_K', 'psf_window_px', 'psf_delta_mm', 'n_p', 'J', 'n_nodes', 'r999_um', 'geometric_r999_um', 'dz_unit_um', 'dz_window_um', 'tables', 'budget', 'key_static', 'capture_key', 't_preview_s', '_truth', 'truth', 'private', 'center_px_G_infocus', 'center_px_by_shot', 'jitter_px', 'target_box_px', 'target_window_margin_px', 'image_distance_mm', 'image_distance_after_mm', 'af_error', 'framing_actual', 'framing_error'})
TRUTH_NOTE = 'GROUND TRUTH / renderer internals of the simulation -- never an input of the lens learning'

def _rel(p: Path | str) -> str:
    p = Path(p).resolve()
    try:
        return _rel_to_root(p).as_posix()
    except ValueError:
        return str(p)

def _write_json(path: Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False, default=float), encoding='utf-8')
    tmp.replace(path)

def resolve_stem(stem: Path | str, root: Path=PROJECT_ROOT) -> Path:
    s = Path(stem)
    if s.suffix in ('.npy', '.png', '.json'):
        s = s.with_suffix('')
    return s if s.is_absolute() else Path(root) / s

def seed_tag(seed: Any) -> str:
    if seed is None or str(seed).lower() == 'nominal':
        return 'nominal'
    return str(int(seed))

def unit_id(design: str, tag: Any) -> str:
    return f'{Path(str(design)).stem}__{seed_tag(tag)}'

def capture_dir(design: str, tag: Any, chart_id: str, root: Path=CAPTURE_ROOT) -> Path:
    return Path(root) / unit_id(design, tag) / chart_id

def tf_shot_id(dz_um: float) -> str:
    return 'tf_' + ('m' if dz_um < 0 else 'p') + f'{abs(float(dz_um)):g}'.replace('.', 'p')

def truth_path(stem: Path | str) -> Path:
    s = Path(stem)
    if s.suffix in ('.npy', '.png', '.json'):
        s = s.with_suffix('')
    return s.with_name(s.name + TRUTH_SUFFIX)

def gt_leaks(obj: Any, path: str='') -> list[str]:
    out: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f'{path}.{k}' if path else str(k)
            if k in GT_KEYS:
                out.append(p)
            out += gt_leaks(v, p)
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            out += gt_leaks(v, f'{path}[{i}]')
    return out

def split_sidecar(prov: dict) -> tuple[dict, dict]:
    public = {k: copy.deepcopy(v) for k, v in prov.items() if k in PUBLIC_SIDECAR_KEYS}
    public['sidecar_schema'] = SIDECAR_SCHEMA
    t = dict(prov.get('truth') or {})
    t.pop('note', None)
    truth = {'tolerance_values': copy.deepcopy(prov.get('tolerance_values', {})), 'misalignment': copy.deepcopy(prov.get('misalignment', {})), 'refocus': copy.deepcopy(prov.get('refocus', {})), **t}
    private = {k: copy.deepcopy(v) for k, v in prov.items() if k not in PUBLIC_SIDECAR_KEYS and k not in TRUTH_SIDECAR_KEYS}
    return (public, {'schema': SIDECAR_SCHEMA, 'note': TRUTH_NOTE, 'truth': truth, 'private': private})

def public_view(manifest: dict) -> dict:
    pv = {k: copy.deepcopy(v) for k, v in manifest.items() if k not in ('truth', 'private')}
    leaks = gt_leaks(pv)
    if leaks:
        raise ValueError(f'{manifest.get('capture_id')}: ground truth in the public manifest: {leaks[:8]}')
    return pv

def lens_split(design: str, seed: Any=None) -> str:
    return 'reference'

def assert_trainable_capture(rec: dict) -> None:
    chart_id = rec.get('chart_id') or (rec.get('chart') or {}).get('chart_id')
    split = rec.get('chart_split') or (rec.get('chart') or {}).get('split')
    zoo = load_zoo()
    if chart_id in zoo['charts']:
        assert_trainable(chart_id, zoo)
    elif split != 'learn_set':
        raise ValueError(f'not trainable: chart {chart_id!r} split {split!r} (only learn_set charts train)')
    design = rec.get('design') or (rec.get('unit') or {}).get('design')
    seed = rec.get('unit_seed') if 'unit_seed' in rec else (rec.get('unit') or {}).get('seed')
    ls = lens_split(design, seed)
    if ls != 'train':
        raise ValueError(f'not trainable: lens unit {design}/{seed} is in split {ls!r}')

def read_image(stem: Path | str, prefer: str='npy', root: Path=PROJECT_ROOT) -> tuple[np.ndarray, dict]:
    s = resolve_stem(stem, root)
    side = json.loads(s.with_suffix('.json').read_text(encoding='utf-8'))
    if prefer == 'png':
        import cv2
        q = cv2.imdecode(np.frombuffer(s.with_suffix('.png').read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
        if q.ndim == 3:
            q = q[:, :, ::-1]
        hwc = q.astype(np.float32) / 65535.0 * float(side.get('png_scale', 1.0))
    else:
        hwc = np.load(s.with_suffix('.npy'))
    if hwc.ndim == 2:
        hwc = hwc[..., None]
    return (np.ascontiguousarray(hwc.transpose(2, 0, 1)), side)

def load_window_public(stem: Path | str, *, purpose: str, prefer: str='npy', root: Path=PROJECT_ROOT) -> tuple[np.ndarray, dict]:
    if purpose not in ('train', 'eval'):
        raise ValueError("purpose must be 'train' or 'eval'")
    img, side = read_image(stem, prefer=prefer, root=root)
    extra = sorted(set(side) - PUBLIC_SIDECAR_KEYS)
    leaks = gt_leaks(side)
    if extra or leaks:
        raise ValueError(f'{stem}: sidecar is not a public capture sidecar (extra keys {extra}, GT keys {leaks}); it was written by another version: use a new work folder')
    if purpose == 'train':
        assert_trainable_capture(side)
    return (img, side)

def manifest_path(design: str, tag: Any, chart_id: str, root: Path=CAPTURE_ROOT) -> Path:
    return capture_dir(design, tag, chart_id, root) / 'manifest.json'

def capture_layout(m: dict, root: Path=PROJECT_ROOT, layouts_root: Path=LAYOUT_DIR) -> dict:
    ch = m.get('chart') or {}
    want = ch.get('layout_sha256')
    snap = ch.get('layout_snapshot')
    if snap:
        p = Path(snap) if Path(snap).is_absolute() else Path(root) / snap
        if p.exists():
            lay = json.loads(p.read_text(encoding='utf-8'))
            if want and layout_sha256(lay) != want:
                raise ValueError(f'{m.get('capture_id')}: layout snapshot {snap} does not match chart.layout_sha256')
            return lay
    p = layout_path(ch.get('chart_id', ''), layouts_root)
    if not p.exists():
        raise FileNotFoundError(f'{m.get('capture_id')}: no layout snapshot and no layout file {p}')
    lay = json.loads(p.read_text(encoding='utf-8'))
    if want and layout_sha256(lay) != want:
        raise ValueError(f'{m.get('capture_id')}: STALE -- the chart layout changed since this capture set was rendered (layout sha {want[:12]} != current {layout_sha256(lay)[:12]}); re-render it')
    return lay

def capture_staleness(m: dict, layouts_root: Path=LAYOUT_DIR) -> list[str]:
    why = []
    if m.get('status') == 'stale':
        why.append(f'marked stale: {(m.get('stale') or {}).get('reason', '?')}')
    ch = m.get('chart') or {}
    want = ch.get('layout_sha256')
    p = layout_path(ch.get('chart_id', ''), layouts_root)
    if want and p.exists():
        cur = layout_sha256(json.loads(p.read_text(encoding='utf-8')))
        if cur != want:
            why.append(f'layout changed: rendered with layout sha {want[:16]}, current {p.name} is {cur[:16]}')
    return why

def load_manifest_public(src: Any, tag: Any=None, chart_id: Optional[str]=None, *, root: Path=CAPTURE_ROOT, allow_stale: bool=False, purpose: Optional[str]=None) -> dict:
    if purpose not in (None, 'train', 'eval'):
        raise ValueError("purpose must be None, 'train' or 'eval'")
    if tag is not None or chart_id is not None:
        p = manifest_path(str(src), tag, str(chart_id), root)
    else:
        p = Path(src)
        if p.is_dir():
            p = p / 'manifest.json'
    m = json.loads(Path(p).read_text(encoding='utf-8'))
    why = capture_staleness(m)
    if why and (not allow_stale):
        raise ValueError(f'{m.get('capture_id')}: stale capture set ({'; '.join(why)}) -- shoot it again (run the charts and windows stages in a new work folder)')
    pv = public_view(m)
    if purpose == 'train':
        assert_trainable_capture(pv)
    return pv

def iter_windows_public(m_public: dict, *, purpose: str, shots: Optional[set]=None, rois: Optional[set]=None, root: Path=PROJECT_ROOT):
    rmap = {r['roi_id']: r for r in m_public.get('rois', [])}
    for s in m_public.get('shots', []):
        if shots and s['shot_id'] not in shots:
            continue
        for rid, stem in sorted(s.get('files', {}).items()):
            if rois and rid not in rois:
                continue
            img, side = load_window_public(stem, purpose=purpose, root=root)
            yield (s, rmap.get(rid), img, side)
