# -*- coding: utf-8 -*-
"""Write an imported lens (a) as the neutral YAML of this package and (b) in the YAML format of the renderer.

(a) Neutral YAML (``format: lensrestore-design/1``): complete.  Surfaces with type and all coefficients, apertures,
    stop, fields, wavelengths, image distance and, for every material, the dispersion model with its numbers and
    the index at the design wavelengths.  ``read_neutral_yaml`` reads it back.

(b) Renderer YAML.  That format only holds: an object at infinity, conic surfaces with even asphere terms
    r^2 ... r^30, hard circular clear apertures, materials as (n_d, V_d) traced with a fixed two-number
    dispersion model.  The stop may be anywhere.  A plane stop in air in front of the lens is the first entry of
    the file and the rays start on it.  With any other stop (inside the lens, or on a lens surface) the file
    begins with a launch plane in front of the first surface (``role: launch``), the stop keeps its place with
    ``is_stop`` and its radius, and ``aperture.stop_diameter_mm`` names the diameter of the stop surface (the
    renderer finds, for every ray, the starting point on the launch plane that sends it through the point of the
    stop it was asked for).  A design whose file gives the beam in the entrance pupil (CODE V: the paraxial
    entrance pupil around the chief ray of a field, cut by the vignetting factors, the chief ray through the point
    the file names) carries that as ``pupil``: the radius of the entrance pupil, per field of the file its angle,
    the half axes of the vignetted pupil and the point of its chief ray; the renderer then starts the rays of a
    field on that pupil instead of aiming them at the stop, and the stop is a clear aperture like the others
    (``stop_clips``).  ``renderer_fit_report`` lists precisely what of a design does not
    fit (``blocking``) and what changes when it is written (``flags``); ``to_renderer_doc`` refuses a design with
    blocking items.  Nothing is approximated silently: the only approximation is the two-number material model,
    and its index error at every design wavelength is written into the file and the report.
    A Q-type surface and a surface with terms above r^16 also carry ``design_radius``: the larger one of the
    radius their aspheric terms were made for (normalisation radius, semi-diameter of the file) and the height
    the rays of the file's own fields reach on the surface.  It stops no ray.  Inside it the renderer keeps the
    polynomial and looks for the first crossing of a ray; beyond it the polynomial of a surface with terms above
    r^16 is not the lens any more and the renderer continues the surface smoothly from that radius.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Optional

import yaml

from .materials import (Air, FormulaGlass, Material, ModelGlass, TableGlass, two_number_model)
from .model import (POLY_KINDS, ApertureSpec, DesignError, FieldSpec, ImportNotes, LensDesign, Surface)
from .surfaces import qcon_to_power_terms
from .trace import OpticalModel

NEUTRAL_FORMAT = "lensrestore-design/1"
RENDERER_MAX_POWER = 30                      # the engine holds 15 coefficients A2 .. A30 (engine/optrender/lens.py N_ASPH)
_WRITTEN_TO_POWER = 16                       # a file with nothing above r^16 is written as it always was
RENDERER_MATERIAL_MODEL = "buchdahl"


def _f(v: float) -> Any:
    """YAML-friendly float (``inf`` as the string the renderer format uses)."""
    if isinstance(v, float) and math.isinf(v):
        return "inf" if v > 0 else "-inf"
    return float(v)


def _num(v: Any) -> float:
    if isinstance(v, str):
        t = v.strip().lower()
        if t in ("inf", "+inf", "infinity", ".inf"):
            return math.inf
        if t in ("-inf", "-infinity", "-.inf"):
            return -math.inf
        return float(t)
    return float(v)


# ----------------------------------------------------------------------------------------------------------------
# (a) neutral YAML
# ----------------------------------------------------------------------------------------------------------------
def to_neutral_dict(design: LensDesign) -> dict:
    """The complete neutral description as a plain dictionary."""
    model = OpticalModel(design)
    surfaces = []
    for i, s in enumerate(design.surfaces):
        d: dict[str, Any] = {"index": i, "file_index": s.file_index, "kind": s.kind, "radius_mm": _f(s.radius),
                             "curvature_per_mm": float(s.curvature), "conic": float(s.conic),
                             "thickness_mm": float(s.thickness), "material": s.material or "AIR",
                             "is_stop": bool(s.is_stop)}
        if s.kind in POLY_KINDS:
            d["terms"] = {int(p): float(v) for p, v in sorted(s.terms.items())}
        if s.kind in ("extended_asphere", "extended_odd_asphere", "qcon", "qbfs"):
            d["norm_radius_mm"] = float(s.norm_radius)
        if s.kind in ("qcon", "qbfs"):
            d["q_coeffs"] = [float(v) for v in s.q_coeffs]
        d["semi_diameter_mm"] = None if s.semi_diameter is None else float(s.semi_diameter)
        d["clips_rays"] = bool(s.clip)
        if s.blocked:
            d["blocked_annuli_mm"] = [[float(a), _f(b)] for a, b in s.blocked]
        if s.edge_semi_diameter is not None:
            d["edge_semi_diameter_mm"] = float(s.edge_semi_diameter)
        if s.comment:
            d["comment"] = s.comment
        surfaces.append(d)
    materials = {}
    for name in design.material_names():
        m: Material = design.materials[name]
        e = m.describe()
        e["n_d_of_curve"] = m.nd()                     # computed from the dispersion curve (information)
        e["v_d_of_curve"] = _f(m.vd())
        e["index_at_design_wavelengths"] = [float(v) for v in m.n(design.wavelengths_um)]
        materials[name] = e
    f = design.fields
    return {
        "format": NEUTRAL_FORMAT,
        "name": design.name,
        "source": {"format": design.source_format, "file": design.source_file},
        "units": {"length": "mm", "wavelength": "um", "angle": "deg"},
        "object_distance_mm": _f(design.object_distance),
        "aperture": {"kind": design.aperture.kind, "value": float(design.aperture.value),
                     "stop_radius_mm": float(model.r_stop), "entrance_pupil_diameter_mm": float(2 * model.r_ep)},
        "stop_index": int(design.stop_index),
        "wavelengths_um": [float(w) for w in design.wavelengths_um],
        "wavelength_weights": [float(w) for w in design.wavelength_weights],
        "primary_index": int(design.primary_index),
        "fields": {"kind": f.kind, "x": list(map(float, f.x)), "y": list(map(float, f.y)),
                   "weights": list(map(float, f.weights)),
                   "vignetting": {k: list(map(float, getattr(f, k))) for k in ("vdx", "vdy", "vcx", "vcy", "van")},
                   "vignetting_converted_to_apertures": bool(design.vignetting_converted),
                   "pupil_frame": f.frame,
                   "chief_ray_points": [None if c is None else [int(c[0]), float(c[1]), float(c[2])] for c in f.cra]},
        "surfaces": surfaces,
        "image_distance_mm": float(design.image_distance),
        "materials": materials,
        "environment": {"temperature_c": design.temperature_c, "pressure_atm": design.pressure_atm},
        "notes": design.notes.as_dict(),
    }


def write_neutral_yaml(design: LensDesign, path: str | Path) -> dict:
    doc = to_neutral_dict(design)
    Path(path).write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
    return doc


def lens_from_neutral_dict(doc: dict) -> LensDesign:
    """Rebuild a ``LensDesign`` from the neutral description."""
    if doc.get("format") != NEUTRAL_FORMAT:
        raise DesignError(f"이 프로그램의 중립 형식이 아닙니다 (format: {doc.get('format')!r}).")
    mats: dict[str, Material] = {}
    for name, e in (doc.get("materials") or {}).items():
        kind = e.get("kind")
        if kind == "catalog_formula":
            lo, hi = (e.get("valid_um") or [None, None])
            mats[name] = FormulaGlass(name=name, formula=int(e["formula_number"]), coeffs=list(e["coefficients"]),
                                      catalog=e.get("catalog", ""), wl_min=lo, wl_max=hi,
                                      ref_temperature_c=e.get("reference_temperature_c"))
        elif kind == "table":
            mats[name] = TableGlass(name, list(e["table_wavelengths_um"]), list(e["table_index"]),
                                    source=e.get("source", "table"))
        elif kind == "model_nd_vd":
            mats[name] = ModelGlass(name, float(e["n_d"]), float(e["v_d"]), model=e.get("dispersion_model", "buchdahl"))
        else:
            raise DesignError(f"재질 {name}: 알 수 없는 종류 {kind!r}")
    surfaces = []
    for d in doc["surfaces"]:
        m = d.get("material")
        surfaces.append(Surface(
            kind=d["kind"], curvature=float(d["curvature_per_mm"]), conic=float(d.get("conic", 0.0)),
            terms={int(p): float(v) for p, v in (d.get("terms") or {}).items()},
            norm_radius=float(d.get("norm_radius_mm", 1.0)), q_coeffs=[float(v) for v in d.get("q_coeffs", [])],
            thickness=float(d["thickness_mm"]), material=None if m in (None, "AIR") else m,
            semi_diameter=d.get("semi_diameter_mm"), clip=bool(d.get("clips_rays", False)),
            blocked=[(float(a), _num(b)) for a, b in d.get("blocked_annuli_mm", [])],
            edge_semi_diameter=d.get("edge_semi_diameter_mm"), is_stop=bool(d.get("is_stop", False)),
            comment=d.get("comment", ""), file_index=d.get("file_index")))
    f = doc["fields"]
    v = f.get("vignetting", {})
    notes = ImportNotes()
    for level, items in (doc.get("notes") or {}).items():
        if level == "ignored_keywords":
            notes.ignored_keywords = dict(items)
        else:
            for t in items:
                notes.add(level, t)
    env = doc.get("environment") or {}
    return LensDesign(
        name=doc.get("name", "lens"), source_format=(doc.get("source") or {}).get("format", ""),
        source_file=(doc.get("source") or {}).get("file", ""), surfaces=surfaces,
        object_distance=_num(doc.get("object_distance_mm", "inf")),
        aperture=ApertureSpec(doc["aperture"]["kind"], float(doc["aperture"]["value"])),
        fields=FieldSpec(kind=f["kind"], x=f["x"], y=f["y"], weights=f.get("weights", []), vdx=v.get("vdx", []),
                         vdy=v.get("vdy", []), vcx=v.get("vcx", []), vcy=v.get("vcy", []), van=v.get("van", []),
                         frame=f.get("pupil_frame", "stop"),
                         cra=[None if c is None else (int(c[0]), float(c[1]), float(c[2]))
                              for c in f.get("chief_ray_points", [])]),
        wavelengths_um=[float(w) for w in doc["wavelengths_um"]],
        wavelength_weights=[float(w) for w in doc.get("wavelength_weights", [])],
        primary_index=int(doc.get("primary_index", 0)), materials=mats, notes=notes,
        vignetting_converted=bool(f.get("vignetting_converted_to_apertures", False)),
        temperature_c=env.get("temperature_c"), pressure_atm=env.get("pressure_atm"))


def read_neutral_yaml(path: str | Path) -> LensDesign:
    return lens_from_neutral_dict(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


# ----------------------------------------------------------------------------------------------------------------
# (b) renderer YAML
# ----------------------------------------------------------------------------------------------------------------
def _even_terms(s: Surface) -> tuple[Optional[dict[int, float]], Optional[str], Optional[str]]:
    """Plain even-power terms {power: coefficient of r^power} of a surface.

    Returns (terms, blocking reason, exact-conversion remark)."""
    if s.kind == "standard":
        return {}, None, None
    if s.kind in ("even_asphere", "odd_asphere"):
        odd = sorted(p for p, v in s.terms.items() if v != 0.0 and p % 2)
        if odd:
            return None, f"r 의 홀수 차수 항 (r^{', r^'.join(map(str, odd))})", None
        return {p: v for p, v in s.terms.items() if v != 0.0}, None, None
    if s.kind in ("extended_asphere", "extended_odd_asphere"):
        odd = sorted(p for p, v in s.terms.items() if v != 0.0 and p % 2)
        if odd:
            return None, f"r 의 홀수 차수 항 (r^{', r^'.join(map(str, odd))})", None
        return ({p: v / s.norm_radius ** p for p, v in s.terms.items() if v != 0.0}, None,
                "정규화 비구면 계수를 r 의 거듭제곱 계수로 바꿨습니다 (같은 면, 계산상 정확)")
    if s.kind == "qcon":
        return (qcon_to_power_terms(s.q_coeffs, s.norm_radius), None,
                "Q-con 계수를 r 의 짝수 거듭제곱 계수로 바꿨습니다 (같은 면, 계산상 정확)")
    return None, "Q-bfs 비구면 (짝수 다항식으로 정확히 바꿀 수 없음)", None


def _designed_radius(s: Surface) -> Optional[float]:
    """Radius the aspheric terms of a surface were designed for, as the design tracer takes it: the normalisation
    radius of a Q-type surface, the semi-diameter of the file for a polynomial asphere.  None: not known."""
    from .surfaces import SagFunction
    sf = SagFunction(s)
    if s.kind in ("qcon", "qbfs"):
        r = float(sf.rn)
    elif s.semi_diameter is not None and s.semi_diameter > 0.0:
        r = float(s.semi_diameter)
    else:
        return None                                   # the domain of the base conic alone is no designed radius
    r = min(r, float(sf.r_domain))
    return r if math.isfinite(r) and r > 0.0 else None


def _keeps_designed_radius(s: Surface, terms: Optional[dict]) -> bool:
    """The lens file names the designed radius of Q-type surfaces and of surfaces with terms above r^16 (the
    picture renderer looks for the crossing of a ray inside it); every other surface is written as it always was."""
    return s.kind in ("qcon", "qbfs") or bool(terms and max(terms) > _WRITTEN_TO_POWER)


def _ray_reach(design: LensDesign) -> Optional[list[float]]:
    """Largest height the rays of the file's own fields reach on every surface (rim and centre of the pupil, every
    wavelength; apertures do not stop them).  None when they cannot be traced."""
    from .trace import max_ray_heights
    try:
        heights = max_ray_heights(design, tolerant=True)[0]
    except Exception:  # noqa: BLE001  (a design that cannot be traced is reported elsewhere)
        return None
    return [float(h) for h in heights]


def _radius_for_file(s: Surface, reach: Optional[float]) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """(radius written as ``design_radius``, radius the terms were made for, height the design's rays use).

    The written radius is the larger one of the two others: inside it the picture renderer keeps the polynomial
    as it is, from it on it continues a surface with terms above r^16 smoothly.  A design can use a surface
    beyond its normalisation radius; those rays must meet the polynomial, as in the design program.  Rays beyond
    a clipping aperture do not count."""
    made = _designed_radius(s)
    used = reach if reach is not None and math.isfinite(reach) and reach > 0.0 else None
    if used is not None and s.clip and s.semi_diameter is not None:
        used = min(used, float(s.semi_diameter))
    both = [v for v in (made, used) if v is not None]
    return (max(both) if both else None), made, used


LAUNCH_ROLE = "launch"
_LAUNCH_CLEARANCE_MM = 0.1


def stop_in_front(design: LensDesign) -> bool:
    """The stop is a plane in air in front of every other surface: the rays of the renderer start on it."""
    stop = design.surfaces[design.stop_index]
    return design.stop_index == 0 and stop.material is None and stop.is_plane() and stop.conic == 0.0


def _launch_gap(design: LensDesign, model: OpticalModel, reach: Optional[list[float]]) -> float:
    """Distance from the launch plane to the vertex of the first surface [mm]: the rays of the design start in
    front of the lens, also where the rim of a surface comes forward of its vertex.  Looked at: the surfaces from
    the first one to the first lens surface (a file may begin with dummy planes, and a concave lens surface close
    behind them can reach in front of them), each as far out as something is known about it: its semi-diameter,
    the height the rays of the design reach on it, the radius its terms were made for.  A surface is not followed
    beyond that: the polynomial of a strong asphere means nothing out there, and it would move the plane away by
    a distance that means nothing either."""
    from .surfaces import SagFunction
    import numpy as np
    forward, z0 = 0.0, 0.0
    for j, s in enumerate(design.surfaces):
        sf = SagFunction(s)
        seen = reach[j] if reach is not None and j < len(reach) else None
        known = [float(v) for v in (s.semi_diameter, seen, _designed_radius(s))
                 if v is not None and math.isfinite(float(v)) and float(v) > 0.0]
        top = max(known) if known else 2.0 * max(model.r_ep, model.r_stop)
        if math.isfinite(float(sf.r_domain)):
            top = min(top, float(sf.r_domain))
        z = np.asarray(sf.sag(np.linspace(0.0, top, 257)), dtype=float)
        z = z[np.isfinite(z)]
        if z.size:
            forward = max(forward, -(z0 + float(z.min())))
        if s.material is not None:                        # the first lens surface: behind it the rays are inside
            break
        z0 += float(s.thickness)
    return forward + _LAUNCH_CLEARANCE_MM


def entrance_pupil_frame(design: LensDesign) -> bool:
    """The beam of a field is the file's entrance pupil around its chief ray (``FieldSpec.frame``), not the stop."""
    return design.fields.frame == "entrance_pupil" and design.aperture.kind != "float_by_stop"


def _object_space(design: LensDesign, k: int) -> bool:
    """A ray of a far object point is still a straight line from the front when it meets surface ``k``."""
    return all(design.surfaces[j].material is None for j in range(k))


def _pupil_table(design: LensDesign, model: OpticalModel, z0: float, flags: Optional[list] = None) -> dict:
    """``pupil`` of a renderer file (entrance-pupil frame): radius of the entrance pupil, per field of the file (by
    increasing angle) the angle, the half axes (x+, x-, y+, y-) of the vignetted pupil in units of that radius and
    the point the chief ray passes.  The fields and the points are the design check's own (``OpticalModel.
    _file_field_order``, ``OpticalModel.chief_table``), so that both follow the same beam.  ``chief.surface``:
    'plane' = a point of a surface in front of every refraction, with its z in the frame of the renderer file
    (``z0`` = z of the first design surface there), from which the renderer starts the chief ray along its
    direction; 'stop' = a point of the stop surface that the renderer aims the chief ray at.  ``surface_index``
    names the surface of the design (for reading the file back)."""
    import numpy as np
    from .surfaces import SagFunction
    tab = model.chief_table()
    keep = tab["keep"]
    vals = tab["values"]
    zv = [z0]
    for srf in design.surfaces[:-1]:
        zv.append(zv[-1] + float(srf.thickness))
    stop = design.stop_index
    front = stop_in_front(design)
    xs = [float(a) for a in tab["x"]]
    ys = [float(a) for a in tab["y"]]
    if tab["kind"] == "surface" and _object_space(design, tab["surface"]):
        k = int(tab["surface"])
        sag = SagFunction(design.surfaces[k])
        chief = {"surface": "plane", "surface_index": k, "x_mm": xs, "y_mm": ys,
                 "z_mm": [float(zv[k] + float(sag.sag(np.array([math.hypot(x, y)]))[0])) for x, y in zip(xs, ys)]}
    else:                                            # the stop: its centre, the file's points on it, or converted points
        chief = {"surface": "plane" if front else "stop", "surface_index": int(stop), "x_mm": xs, "y_mm": ys}
        if front:
            chief["z_mm"] = [float(zv[stop])] * len(xs)
        if tab["kind"] == "stop" and flags is not None:
            flags.append("파일이 정한 주광선 점을 조리개 면을 지나는 점으로 바꿔 적었습니다 (기준 파장; 다른 파장의 주광선은 "
                         "조리개의 같은 점을 지납니다; 설계 확인도 같은 점을 씁니다).")
    return {"frame": "entrance_pupil",
            "entrance_pupil_radius_mm": float(model.r_ep),
            "stop_clips": bool(model.stop_clips),
            "field_angle_rad": [float(v) for v in vals],
            "half_axes": [[float(a) for a in model._ep_axes_file[i]] for i in keep],
            "chief": chief,
            "note": "pupil of every field = entrance pupil around its chief ray, cut by the vignetting factors "
                    "(half axes x+, x-, y+, y- in units of the entrance pupil radius); between the angles: linear"}


def engine_ready(doc: dict, design: LensDesign) -> bool:
    """A lens file that the picture engine reads the way this side reads it, so that it can be used unchanged: the
    stop is a plane in air in front of every surface (the rays start on it), or the file begins with a launch plane
    and gives the size of its stop as ``aperture.stop_diameter_mm`` alone.  Any other lens file (the stop inside
    and no launch plane, or a pupil diameter or F-number beside a launch plane) is written again from the lens as
    it was read here."""
    ap = doc.get("aperture") or {}
    surfaces = doc.get("surfaces") or [{}]
    if (surfaces[0] or {}).get("role") == LAUNCH_ROLE:
        return "stop_diameter_mm" in ap and "epd_mm" not in ap and "image_fno" not in ap
    return stop_in_front(design)


def renderer_fit_report(design: LensDesign) -> dict:
    """What of a design fits the renderer format.

    ``blocking``  items the format cannot hold (the export is refused)
    ``flags``     items that are written differently or dropped (the export goes on, the list is in the file)
    ``materials`` per material: n_d, V_d from the real dispersion and the index error of the two-number model at
                  every design wavelength
    """
    blocking: list[str] = []
    flags: list[str] = []
    k = design.stop_index
    stop = design.surfaces[k]
    ep = entrance_pupil_frame(design)
    beam = ("광선 다발은 설계 프로그램처럼 화각마다 입사동공을 주광선 둘레에 놓고 비네팅 계수로 줄인 것입니다 (렌즈 파일의 "
            "pupil 항목; 조리개를 겨누지 않고, 조리개는 반지름이 있으면 다른 면처럼 광선을 막습니다).")
    if not stop_in_front(design):
        before = design.surfaces[k - 1].material if k > 0 else None
        on_lens = " (굴절면 위)" if before != stop.material else ""
        head = (f"조리개가 맨 앞 면이 아니라 {stop.label()} = {k + 1}번째 면{on_lens}에 있습니다." if k > 0
                else f"조리개 면 ({stop.label()}) 이 공기 중의 평면이 아닙니다.")
        if ep:
            flags.append(head + " 영상 계산은 광선을 렌즈 앞의 평면에서 출발시킵니다. " + beam)
        else:
            flags.append(head + " 영상 계산은 광선을 렌즈 앞의 평면에서 출발시키고, 광선마다 조리개의 정한 자리를 지나도록 "
                         "출발점을 찾아 맞춥니다 (조리개가 맨 앞인 렌즈보다 계산이 오래 걸립니다).")
    elif ep:
        flags.append(beam)
    if not design.is_infinite_object():
        blocking.append(f"물체가 무한대가 아닙니다 (물체 거리 {design.object_distance:g} mm).")
    if not ep and design.fields.has_vignetting() and not design.vignetting_converted:
        blocking.append("비네팅 계수가 남아 있습니다 (유효 반지름으로 바꾼 뒤 내보내야 함).")
    reach = None
    for j, s in enumerate(design.surfaces):
        terms, why, remark = _even_terms(s)
        if why:
            blocking.append(f"{s.label()}: {why}.")
            continue
        high = sorted(p for p in terms if p > RENDERER_MAX_POWER)
        if high:
            blocking.append(f"{s.label()}: r^{RENDERER_MAX_POWER} 보다 높은 차수의 비구면 항 (r^{', r^'.join(map(str, high))}).")
        if remark:
            flags.append(f"{s.label()}: {remark}.")
        if _keeps_designed_radius(s, terms) and not high and not blocking:
            # with a radius the picture renderer sums a surface with terms above r^16 without loss of digits, looks
            # for crossings inside that radius and continues the surface smoothly beyond it
            if reach is None:
                reach = _ray_reach(design) or [math.nan] * len(design.surfaces)
            written, made, used = _radius_for_file(s, reach[j])
            if made is not None and used is not None and used > made * (1.0 + 1e-6):
                flags.append(f"{s.label()}: 설계 광선이 이 면의 정규화 반지름 (유효 반지름) {made:.5g} mm 보다 바깥인 "
                             f"{used:.5g} mm 까지 닿습니다. 영상 계산은 그 높이까지 설계식을 그대로 씁니다.")
            if terms and max(terms) > _WRITTEN_TO_POWER and made is None:
                if used is not None:
                    flags.append(f"{s.label()}: r^{_WRITTEN_TO_POWER} 보다 높은 차수의 항이 있는데 유효 반지름이 없어, 설계 "
                                 f"광선이 닿는 가장 큰 높이 {used:.5g} mm 를 이 면의 설계 반지름으로 썼습니다.")
                elif not (s.clip and s.semi_diameter is not None):
                    flags.append(f"{s.label()}: r^{_WRITTEN_TO_POWER} 보다 높은 차수의 항이 있는데 유효 반지름도 정규화 "
                                 f"반지름도 없고 설계 광선도 추적하지 못했습니다. 영상 계산이 이 면의 가장자리 광선을 "
                                 f"놓치거나 설계 밖의 자리에서 만날 수 있고, 가장자리에서 면 높이의 자릿수도 줄어듭니다 "
                                 f"(설계 파일에 이 면의 유효 반지름을 적어 주십시오).")
        if s.blocked:
            blocking.append(f"{s.label()}: 가림(obscuration) 또는 고리 모양 조리개.")
        if s.semi_diameter is not None and not s.clip and not s.is_stop:
            if _keeps_designed_radius(s, terms) and s.kind not in ("qcon", "qbfs"):
                flags.append(f"{s.label()}: 광선을 막지 않는 반지름 값 {s.semi_diameter:.5g} mm 는 조리개로 쓰지 않고 "
                             f"이 면의 설계 반지름으로 적었습니다 (설계 광선이 더 멀리 닿으면 그 높이).")
            else:
                flags.append(f"{s.label()}: 광선을 막지 않는 반지름 값 {s.semi_diameter:.5g} mm 는 쓰지 않았습니다 "
                             f"(이 형식에서는 반지름이 곧 조리개).")
        if s.edge_semi_diameter is not None:
            flags.append(f"{s.label()}: 기계적 가장자리 반지름은 쓰지 않았습니다.")
    w = design.wavelength_weights
    if any(abs(a - w[0]) > 1e-12 for a in w):
        flags.append("파장 가중치는 이 형식에 없어 쓰지 않았습니다: " + ", ".join(f"{a:g}" for a in w))
    if design.fields.kind != "angle":
        flags.append("화각을 최대 반화각(도) 하나로 바꿔 썼습니다.")
    mats = []
    for name in design.material_names():
        m = design.materials[name]
        exact = isinstance(m, ModelGlass) and m.model == RENDERER_MATERIAL_MODEL
        if exact:           # already the two-number model of the format: its own two numbers, no error
            t = {"n_d": float(m.n_d), "v_d": float(m.v_d) if m.v_d else math.inf,
                 "errors": [0.0] * len(design.wavelengths_um), "max_abs_error": 0.0}
        else:
            t = two_number_model(m, design.wavelengths_um, RENDERER_MATERIAL_MODEL)
        t["name"] = name
        t["wavelengths_um"] = [float(x) for x in design.wavelengths_um]
        t["exact"] = bool(exact)
        mats.append(t)
        if not exact:
            flags.append(f"재질 {name}: (n_d={t['n_d']:.6f}, V_d={t['v_d']:.4f}) 두 숫자 모델로 바꿨습니다. 설계 파장에서 "
                         f"굴절률 오차 최대 {t['max_abs_error']:.2e} ("
                         + ", ".join(f"{x:g} um: {e:+.2e}" for x, e in zip(design.wavelengths_um, t["errors"])) + ").")
    return {"fits": not blocking, "blocking": blocking, "flags": flags, "materials": mats}


def to_renderer_doc(design: LensDesign, sensor: Optional[dict] = None, name: Optional[str] = None,
                    description: str = "") -> tuple[dict, dict]:
    """Renderer-format document of a design and the fit report.  Raises ``DesignError`` with the full list when
    the design does not fit the format."""
    rep = renderer_fit_report(design)
    if not rep["fits"]:
        raise DesignError("이 설계는 렌더러 형식으로 내보낼 수 없습니다. 맞지 않는 항목:\n"
                          + "\n".join(f"  - {b}" for b in rep["blocking"]))
    model = OpticalModel(design)
    by_name = {m["name"]: m for m in rep["materials"]}
    reach = None
    surfaces = []
    for i, s in enumerate(design.surfaces):
        terms, _, _ = _even_terms(s)
        e: dict[str, Any] = {"comment": s.comment or (("aperture stop" if s.is_stop else f"surface {i + 1}")),
                             "radius": _f(s.radius), "thickness": float(s.thickness)}
        if s.is_stop:
            e["is_stop"] = True
            e["semi_diameter"] = float(model.r_stop)
        elif s.clip and s.semi_diameter is not None:
            e["semi_diameter"] = float(s.semi_diameter)
        if _keeps_designed_radius(s, terms):
            if reach is None:
                reach = _ray_reach(design) or [math.nan] * len(design.surfaces)
            written = _radius_for_file(s, reach[i])[0]
            if written is not None:
                e["design_radius"] = written                # does not stop rays: where the surface is the designed one
        if s.conic != 0.0:
            e["conic"] = float(s.conic)
        if terms:
            top = max(_WRITTEN_TO_POWER, max(terms))
            if 2 in terms:
                e["asphere"] = {f"A{p}": float(terms.get(p, 0.0)) for p in range(2, top + 1, 2)}
            else:
                e["asphere"] = [float(terms.get(p, 0.0)) for p in range(4, top + 1, 2)]
        if s.material is not None:
            m = by_name[s.material]
            e["material"] = {"n": float(m["n_d"]), "abbe": 0.0 if math.isinf(m["v_d"]) else float(m["v_d"])}
            e["design_material"] = s.material
        surfaces.append(e)
    half = math.degrees(model.max_field()) if model.infinite else math.nan
    z0 = 0.0
    if stop_in_front(design):
        aperture = {"epd_mm": float(2.0 * model.r_stop)}
    else:
        # the stop is not where the rays start: a launch plane in front of the first surface comes first
        gap = _launch_gap(design, model, reach if reach is not None else _ray_reach(design))
        surfaces.insert(0, {"comment": "launch plane (the rays start here)", "radius": "inf", "thickness": float(gap),
                            "role": LAUNCH_ROLE})
        z0 = float(gap)
        aperture = {"stop_diameter_mm": float(2.0 * model.r_stop),
                    "entrance_pupil_diameter_mm": float(2.0 * model.r_ep)}
    doc: dict[str, Any] = {
        "name": name or design.name,
        "description": description or f"converted from a lens design file ({design.source_format or 'neutral'})",
        "object_distance_mm": "inf",
        "aperture": aperture,
        "fields": {"half_fov_deg": float(half)},
        "wavelengths_um": [float(w) for w in design.wavelengths_um],
        "primary_um": float(design.primary_um),
    }
    if sensor:
        doc["sensor"] = dict(sensor)
    doc["ray_aiming"] = "paraxial" if stop_in_front(design) else "real"   # a note for readers; the engine reads the layout
    doc["clip_semi_diameters"] = True
    doc["surfaces"] = surfaces
    if model.ep_frame:
        doc["ray_aiming"] = "entrance pupil (no aiming)"
        doc["pupil"] = _pupil_table(design, model, z0, rep["flags"])
    doc["export_report"] = {
        "flags": rep["flags"],
        "materials": [{"name": m["name"], "n_d": float(m["n_d"]), "v_d": _f(m["v_d"]),
                       "two_number_model": RENDERER_MATERIAL_MODEL, "exact": m["exact"],
                       "index_error_at_design_wavelengths": [float(x) for x in m["errors"]],
                       "max_abs_index_error": float(m["max_abs_error"])} for m in rep["materials"]],
        "sensor_note": None if sensor else "설계 파일에는 센서 정보가 없어 sensor 항목을 비워 두었습니다 (이 프로그램의 전체 실행은 작업 파일의 sensor.yaml 을 씁니다).",
    }
    return doc, rep


def write_renderer_yaml(design: LensDesign, path: str | Path, sensor: Optional[dict] = None,
                        name: Optional[str] = None, description: str = "") -> dict:
    """Write the renderer-format file.  Returns the fit report (``flags``, ``materials``)."""
    doc, rep = to_renderer_doc(design, sensor, name, description)
    head = "# lens prescription in the renderer format, written by lensrestore.design.export\n"
    Path(path).write_text(head + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120),
                          encoding="utf-8")
    return rep


def lens_from_renderer_doc(doc: dict, material_model: str = RENDERER_MATERIAL_MODEL) -> LensDesign:
    """``LensDesign`` of a renderer-format document (object at infinity, (n_d, V_d) materials; the launch plane
    of a file with the stop inside is not a surface of the lens and is left out)."""
    if not math.isinf(_num(doc.get("object_distance_mm", "inf"))):
        raise DesignError("렌더러 형식은 물체가 무한대인 렌즈만 담습니다.")
    clip_all = bool(doc.get("clip_semi_diameters", True))
    surfaces: list[Surface] = []
    mats: dict[str, Material] = {}
    for i, e in enumerate(doc["surfaces"]):
        if i == 0 and e.get("role") == LAUNCH_ROLE:
            continue
        r = _num(e.get("radius", "inf"))
        spec = e.get("asphere")
        terms: dict[int, float] = {}
        if isinstance(spec, dict):
            for key, v in spec.items():
                terms[int(str(key).upper().lstrip("A"))] = float(v)
        elif spec is not None:
            for j, v in enumerate(spec):
                terms[4 + 2 * j] = float(v)
        terms = {p: v for p, v in terms.items() if v != 0.0}
        mat = e.get("material")
        key = None
        if mat is not None:
            if not isinstance(mat, dict) or "n" not in mat:
                raise DesignError(f"면 {i}: 재질이 (n, abbe) 형식이 아닙니다.")
            nd, vd = float(mat["n"]), float(mat.get("abbe", 0.0) or 0.0)
            key = f"MODEL_{nd:.6f}_{vd:.4f}"
            mats.setdefault(key, ModelGlass(key, nd, vd, model=material_model))
        sd = e.get("semi_diameter")
        stop = bool(e.get("is_stop", False))
        shown = sd if sd is not None else e.get("design_radius")     # without an aperture: the designed radius, not clipping
        surfaces.append(Surface(kind="even_asphere" if terms else "standard", curvature=0.0 if math.isinf(r) else 1.0 / r,
                                conic=float(e.get("conic", 0.0) or 0.0), terms=terms, thickness=_num(e.get("thickness", 0.0)),
                                material=key, semi_diameter=None if shown is None else float(shown),
                                clip=bool(clip_all and sd is not None and not stop), is_stop=stop,
                                comment=str(e.get("comment", "")), file_index=i))
    ap = doc.get("aperture", {})
    pupil = doc.get("pupil") or {}
    if pupil.get("frame") == "entrance_pupil":           # the file's entrance pupil around the chief ray of a field
        aperture = ApertureSpec("epd", 2.0 * float(pupil["entrance_pupil_radius_mm"]))
        for s in surfaces:
            if s.is_stop:
                d = ap.get("stop_diameter_mm", ap.get("epd_mm"))
                s.semi_diameter = 0.5 * float(d) if pupil.get("stop_clips", True) and d is not None else None
    elif "stop_diameter_mm" in ap:                         # the stop surface itself defines the beam
        aperture = ApertureSpec("float_by_stop", 0.0)
        for s in surfaces:
            if s.is_stop:
                s.semi_diameter = 0.5 * float(ap["stop_diameter_mm"])
    elif "image_fno" in ap:
        aperture = ApertureSpec("image_fno", float(ap["image_fno"]))
    elif "epd_mm" in ap:
        aperture = ApertureSpec("epd", float(ap["epd_mm"]))
    else:
        raise DesignError("aperture 항목에 image_fno, epd_mm, stop_diameter_mm 가운데 하나가 있어야 합니다.")
    fl = doc.get("fields", {})
    wl = [float(w) for w in doc.get("wavelengths_um", [0.5875618])]
    prim = float(doc.get("primary_um", wl[len(wl) // 2]))
    pi = min(range(len(wl)), key=lambda j: abs(wl[j] - prim))
    design = LensDesign(name=str(doc.get("name", "lens")), source_format="yaml", surfaces=surfaces,
                        aperture=aperture, fields=FieldSpec("angle", [0.0, 0.0], [0.0, 0.0]),
                        wavelengths_um=wl, primary_index=pi, materials=mats)
    if pupil.get("frame") == "entrance_pupil":
        th = [float(t) for t in pupil["field_angle_rad"]]
        ax = [[float(a) for a in row] for row in pupil["half_axes"]]
        ch = pupil.get("chief") or {}
        k = ch.get("surface_index")
        stop = next(j for j, s in enumerate(surfaces) if s.is_stop)
        cra = []
        for i in range(len(th)):
            x, y = float(ch.get("x_mm", [0.0] * len(th))[i]), float(ch.get("y_mm", [0.0] * len(th))[i])
            cra.append(None if k is None or (int(k) == stop and x == 0.0 and y == 0.0) else (int(k), x, y))
        u = [[1.0 - a for a in row] for row in ax]                # VUX, VLX, VUY, VLY
        design.fields = FieldSpec("angle", [0.0] * len(th), [math.degrees(t) for t in th],
                                  vdx=[(r[1] - r[0]) / 2 for r in u], vcx=[(r[0] + r[1]) / 2 for r in u],
                                  vdy=[(r[3] - r[2]) / 2 for r in u], vcy=[(r[2] + r[3]) / 2 for r in u],
                                  frame="entrance_pupil", cra=cra)
    elif "half_fov_deg" in fl:
        design.fields = FieldSpec("angle", [0.0, 0.0], [0.0, float(fl["half_fov_deg"])])
    elif "max_image_height_mm" in fl:
        design.fields = FieldSpec("real_image_height", [0.0, 0.0], [0.0, float(fl["max_image_height_mm"])])
    else:
        raise DesignError("fields 항목에 half_fov_deg 나 max_image_height_mm 가 있어야 합니다.")
    design.validate()
    return design


def read_renderer_yaml(path: str | Path) -> LensDesign:
    return lens_from_renderer_doc(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


__all__ = ["to_neutral_dict", "write_neutral_yaml", "lens_from_neutral_dict", "read_neutral_yaml",
           "renderer_fit_report", "to_renderer_doc", "write_renderer_yaml", "lens_from_renderer_doc",
           "read_renderer_yaml", "stop_in_front", "engine_ready", "entrance_pupil_frame", "LAUNCH_ROLE", "NEUTRAL_FORMAT",
           "Air"]
