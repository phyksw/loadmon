from lensrestore.engine.core.manifest import _rel_to_root
import functools
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Optional
import yaml
from lensrestore.engine.core.manifest import PROJECT_ROOT
ZOO_CONFIG = PROJECT_ROOT / 'configs' / 'charts' / 'zoo.yaml'
LAYOUT_DIR = PROJECT_ROOT / 'configs' / 'charts' / 'layouts'
SENSOR_CONFIG = __import__('pathlib').Path(__import__('os').environ.get('LENSRESTORE_SENSOR') or PROJECT_ROOT / 'configs' / 'sensors' / 'example.yaml')
SPLITS = ('learn_set', 'check_set')
LEARN_SET_KINDS = ('slanted_square', 'dot', 'checker_x_corner', 'micro_dot')
CHECK_SET_KINDS = ('circle', 'ring', 'siemens_star', 'random_noise')
NEUTRAL_KINDS = ('fiducial', 'paper_patch')
DOT_MAX_RADIUS_PX = 32.0
CHECK_SET_FAMILIES = ('circle_ring', 'siemens_star', 'random_noise')
LEARN_SET_FAMILIES = ('slanted_edge_grid', 'dot_grid', 'checkerboard_x', 'micro_dot_panel')
LEGACY_CHART_KINDS: dict[str, tuple[str, ...]] = {'slanted_edge': ('slanted_square',), 'dot_grid': ('dot',), 'checkerboard': ('checker_x_corner',), 'flat_field': (), 'circle': ('circle',), 'disc': ('circle',), 'ring': ('ring',), 'siemens_star': ('siemens_star',), 'star': ('siemens_star',), 'random_noise': ('random_noise',), 'noise_patch': ('random_noise',), 'multi_target': ('slanted_square', 'circle', 'dot', 'fiducial', 'paper_patch')}
NEUTRAL_SCENES = ('dead_leaves', 'random_phase', 'random_phase_1f', 'flat', 'flat_scene')
ELEMENT_TYPE_KINDS = {'square': 'slanted_square', 'ring': 'ring', 'star': 'siemens_star', 'noise_patch': 'random_noise', 'fiducial': 'fiducial', 'paper_patch': 'paper_patch', 'xcorner': 'checker_x_corner'}
LATTICE_TYPE_KINDS = {'dot_lattice': 'dot', 'checkerboard': 'checker_x_corner'}

def _rel(p: Path | str) -> str:
    p = Path(p).resolve()
    try:
        return _rel_to_root(p).as_posix()
    except ValueError:
        return str(p)

def load_sensor_yaml(path: Path | str=SENSOR_CONFIG) -> dict:
    cfg = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    cfg['_path'] = _rel(path)
    return cfg

@functools.lru_cache(maxsize=1)
def sensor_frame() -> dict:
    cfg = load_sensor_yaml()
    W, H = (int(cfg['width_px']), int(cfg['height_px']))
    d = math.hypot(W, H)
    return {'width_px': W, 'height_px': H, 'half_w': W / d, 'half_h': H / d, 'rho_px': 0.5 * d, 'px_cu': 2.0 / d, 'pitch_um': float(cfg['pixel_pitch_um']), 'sensor': cfg.get('name'), 'sensor_config': cfg.get('_path'), 'diag_az_deg': math.degrees(math.atan2(H, W))}

def nominal_px_cu() -> float:
    return float(sensor_frame()['px_cu'])

def load_zoo(path: Path | str=ZOO_CONFIG) -> dict:
    cfg = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    cfg['_path'] = _rel_to_root(Path(path).resolve()).as_posix() if Path(path).resolve().is_relative_to(PROJECT_ROOT) else str(path)
    return cfg

def chart_split(chart_id: str, zoo: Optional[dict]=None) -> Optional[str]:
    zoo = zoo or load_zoo()
    spec = zoo['charts'].get(str(chart_id))
    return None if spec is None else spec['split']

def layout_path(chart_id: str, root: Path=LAYOUT_DIR) -> Path:
    return Path(root) / f'{chart_id}.json'

def read_layout(chart_id: str, root: Path=LAYOUT_DIR) -> dict:
    p = layout_path(chart_id, root)
    return json.loads(p.read_text(encoding='utf-8'))

def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), default=float)

def layout_sha256(layout: dict) -> str:
    return hashlib.sha256(_canon(layout).encode()).hexdigest()

def element_kind(e: dict, px_cu: Optional[float]=None) -> str:
    t = e['type']
    if t == 'disc':
        sub = e.get('subtype')
        if sub == 'micro_dot':
            return 'micro_dot'
        if sub == 'dot':
            return 'dot'
        if sub in ('circle', 'disc'):
            return 'circle'
        r_px = float(e['radius']) / float(px_cu or nominal_px_cu())
        return 'dot' if r_px <= DOT_MAX_RADIUS_PX else 'circle'
    return ELEMENT_TYPE_KINDS[t]

def lattice_kind(lat: dict) -> str:
    return LATTICE_TYPE_KINDS[lat['type']]

def layout_kinds(layout: dict) -> set[str]:
    px = (layout.get('frame') or {}).get('px_cu_nominal')
    return {element_kind(e, px) for e in layout['elements']} | {lattice_kind(lt) for lt in layout.get('lattices', [])}

def trainable_reason(name: str, zoo: Optional[dict]=None) -> Optional[str]:
    n = str(name).strip()
    zoo = zoo or load_zoo()
    if n in zoo['charts']:
        spec = zoo['charts'][n]
        if spec['split'] != 'learn_set':
            return f'zoo chart {n!r} is {spec['split']}'
        try:
            bad = layout_kinds(read_layout(n)) & set(CHECK_SET_KINDS)
        except Exception as ex:
            return f'zoo chart {n!r}: layout unreadable ({ex!r})'
        return f'zoo chart {n!r} contains check_set target kinds {sorted(bad)}' if bad else None
    if n in CHECK_SET_FAMILIES:
        return f'chart family {n!r} exists only in check_set'
    if n in LEARN_SET_FAMILIES or n in LEARN_SET_KINDS or n in NEUTRAL_KINDS or (n in NEUTRAL_SCENES):
        return None
    if n in CHECK_SET_KINDS:
        return f'{n!r} is a check_set target kind'
    if n in LEGACY_CHART_KINDS:
        bad = sorted(set(LEGACY_CHART_KINDS[n]) & set(CHECK_SET_KINDS))
        if bad:
            hint = "" if n == 'multi_target' else ''
            return f'legacy chart kind {n!r} contains check_set target kinds {bad}{hint}'
        return None
    return f'unknown chart / kind {n!r}: not registered in lensrestore.engine.data.chart_registry (refused; fail closed)'

def assert_trainable(name: str, zoo: Optional[dict]=None) -> str:
    why = trainable_reason(name, zoo)
    if why is not None:
        raise ValueError(f'not trainable: {why}')
    return name
