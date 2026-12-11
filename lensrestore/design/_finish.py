# -*- coding: utf-8 -*-
"""Steps shared by the design file readers: units, materials, image position, vignetting conversion."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Sequence

from .materials import GlassLibrary, Material, ModelGlass, TableGlass, parse_mil_number
from .model import (POLY_KINDS, Q_KINDS, DesignError, LensDesign, MissingMaterialError, OutOfScopeError, Surface)

#: lens units of design files -> millimetres
UNIT_MM = {"MM": 1.0, "CM": 10.0, "IN": 25.4, "INCH": 25.4, "METER": 1000.0, "M": 1000.0}


@dataclass
class GlassRequest:
    """What a file says about the medium after a surface."""

    kind: str                    # 'name' | 'model'
    name: str = ""
    n_d: float = 0.0
    v_d: float = 0.0
    where: str = ""              # surface label for messages


@dataclass
class ReadOptions:
    """Choices of the import (all have safe defaults).

    convert_vignetting   replace vignetting factors by clear semi-diameters (the standard conversion)
    model_glass          dispersion model of glasses given by (n_d, V_d): 'buchdahl' or 'cauchy'
    on_missing_material  'error' (default): stop and list the missing names;  'model': use the n_d / V_d printed
                         in the design file as a model glass (only where the file gives them) and say so
    """

    convert_vignetting: bool = True
    model_glass: str = "buchdahl"
    on_missing_material: str = "error"


def scale_surface(s: Surface, k: float) -> None:
    """Convert a surface from lens units to millimetres (k = millimetres per lens unit)."""
    if k == 1.0:
        return
    s.curvature /= k
    s.thickness *= k
    if s.semi_diameter is not None:
        s.semi_diameter *= k
    if s.edge_semi_diameter is not None:
        s.edge_semi_diameter *= k
    s.blocked = [(a * k, b * k) for a, b in s.blocked]
    if s.kind in ("even_asphere", "odd_asphere"):
        s.terms = {p: v * k ** (1 - p) for p, v in s.terms.items()}       # z = sum a_p r^p
    elif s.kind in ("extended_asphere", "extended_odd_asphere"):
        s.terms = {p: v * k for p, v in s.terms.items()}                  # z = sum a_p (r / Rn)^p
        s.norm_radius *= k
    elif s.kind in Q_KINDS:
        s.q_coeffs = [v * k for v in s.q_coeffs]
        s.norm_radius *= k


def resolve_materials(design: LensDesign, requests: Sequence[Optional[GlassRequest]], library: GlassLibrary,
                      catalogs: Sequence[str], options: ReadOptions,
                      printed: Optional[dict[str, tuple[float, float]]] = None) -> None:
    """Fill ``design.materials`` and the ``material`` key of every surface.

    ``requests``: one entry per surface of ``design.surfaces`` (None = air).  ``printed``: n_d / V_d the file
    prints next to a catalog name (used only with ``on_missing_material = 'model'``).
    """
    notes = design.notes
    missing: list[str] = []
    for s, rq in zip(design.surfaces, requests):
        if rq is None:
            s.material = None
            continue
        if rq.kind == "model":
            key = f"MODEL_{rq.n_d:.6f}_{rq.v_d:.4f}"
            if key not in design.materials:
                design.materials[key] = ModelGlass(key, rq.n_d, rq.v_d, model=options.model_glass)
                notes.approximation(f"{rq.where}: 굴절률과 아베수만 있는 재질 (n_d={rq.n_d:.6g}, V_d={rq.v_d:.6g}). "
                                    f"다른 파장의 굴절률은 '{options.model_glass}' 분산 근사로 계산합니다 "
                                    f"(설계 프로그램 자체 식과 1e-4~1e-3 정도 다를 수 있음).")
            s.material = key
            continue
        name = rq.name
        if name in design.materials:
            s.material = name
            continue
        mat: Optional[Material] = library.find(name, catalogs)
        if mat is None:
            mil = parse_mil_number(name)
            if mil is not None:
                mat = ModelGlass(name, mil[0], mil[1], model=options.model_glass)
                notes.approximation(f"{rq.where}: 여섯 자리 번호 재질 {name} 을 n_d={mil[0]:.3f}, V_d={mil[1]:.1f} 인 "
                                    f"모델 유리로 읽었습니다 ('{options.model_glass}' 분산 근사).")
            elif options.on_missing_material == "model" and printed and name in printed and printed[name][0] > 1.0:
                nd, vd = printed[name]
                mat = ModelGlass(name, nd, vd, model=options.model_glass)
                notes.warning(f"{rq.where}: 재질 {name} 을 찾지 못해 설계 파일에 적힌 n_d={nd:.6g}, V_d={vd:.6g} 로 "
                              f"대신했습니다 ('{options.model_glass}' 분산 근사). 실제 분산과 다릅니다.")
        if mat is None:
            if name not in missing:
                missing.append(name)
            continue
        if getattr(mat, "remark", ""):
            notes.info(f"{rq.where}: {mat.remark}")
        if getattr(mat, "caution", ""):
            notes.warning(f"{rq.where}: {mat.caution}")
        if getattr(mat, "builtin", False) and printed and name in printed:
            # the design file prints n_d / V_d next to the name: a glass of the lists must agree with them
            nd_file, vd_file = printed[name]
            if nd_file > 1.0 and not (nd_file == 1.5 and vd_file == 40.0):
                nd, vd = mat.nd(), mat.vd()
                if abs(nd - nd_file) > 5e-4 or (vd_file > 0.0 and abs(vd - vd_file) > 0.5):
                    notes.warning(f"{rq.where}: 재질 {name} 을 기본 유리 목록 {mat.catalog} 의 {mat.name} 로 읽었는데, 설계 "
                                  f"파일에 적힌 값 (n_d={nd_file:.6g}, V_d={vd_file:.6g}) 과 목록 값 (n_d={nd:.6g}, "
                                  f"V_d={vd:.6g}) 이 다릅니다. 이름만 같은 다른 유리일 수 있으니 그 유리의 카탈로그나 "
                                  f"굴절률 표를 주세요.")
        design.materials[name] = mat
        s.material = name
    if missing:
        raise MissingMaterialError(missing, library.places() + library.passed_over(missing))
    # facts about every material, and range checks
    for name, mat in design.materials.items():
        notes.info(f"재질 {name}: {mat.source_text()}")
        lo = getattr(mat, "wl_min", None)
        hi = getattr(mat, "wl_max", None)
        for w in design.wavelengths_um:
            if (lo is not None and w < lo - 1e-9) or (hi is not None and w > hi + 1e-9):
                notes.warning(f"재질 {name}: 파장 {w:g} um 가 카탈로그 식의 유효 범위 ({lo:g}~{hi:g} um) 밖입니다.")
            if isinstance(mat, TableGlass) and not mat.covers(w):
                notes.warning(f"재질 {name}: 파장 {w:g} um 가 굴절률 표의 범위 ({mat.wl_um[0]:g}~{mat.wl_um[-1]:g} um) "
                              f"밖이라 곡선을 바깥으로 늘려 썼습니다.")
        t = getattr(mat, "ref_temperature_c", None)
        if t is not None and design.temperature_c is not None and abs(t - design.temperature_c) > 1e-6:
            notes.warning(f"재질 {name}: 카탈로그 기준 온도 {t:g} °C, 설계 온도 {design.temperature_c:g} °C. "
                          f"온도에 따른 굴절률 변화는 계산하지 않습니다.")
    if design.pressure_atm is not None and abs(design.pressure_atm - 1.0) > 1e-6:
        notes.warning(f"설계 기압 {design.pressure_atm:g} atm. 공기 굴절률은 1 로 두고 기압 보정을 하지 않습니다.")


def finish(design: LensDesign, options: ReadOptions) -> LensDesign:
    """Last steps of every reader: structural checks, then the vignetting conversion if asked for."""
    design.validate()
    f = design.fields
    if any(x != 0.0 for x in f.x) or any(y < 0.0 for y in f.y):
        design.notes.conversion("화각을 축에서의 거리(반지름 방향 값)로 바꿔 읽었습니다 (회전 대칭 렌즈). "
                                "비네팅 계수도 같은 방향으로 돌렸습니다.")
    if f.frame == "entrance_pupil" and _stop_is_the_entrance_pupil(design):
        f.frame = "stop"
    if f.frame == "entrance_pupil":
        # the factors act on the entrance pupil around the chief ray of each field, as in the design program: they
        # are kept as they are (a conversion to clear apertures cannot give the beam of every field)
        if f.has_vignetting():
            design.notes.info("비네팅 계수를 설계 프로그램처럼 씁니다: 화각마다 입사동공 (지름 = 초점거리 / F수) 을 주광선 둘레에 "
                              "놓고, 계수로 위아래와 좌우를 따로 줄인 광선 다발입니다. 조리개 면과 다른 면의 유효 반지름 "
                              "(CIR) 은 그 다발 가운데 반지름 밖으로 가는 광선을 막습니다.")
    elif f.has_vignetting():
        if options.convert_vignetting:
            from .trace import convert_vignetting_to_apertures
            convert_vignetting_to_apertures(design)
        else:
            design.notes.warning("비네팅 계수를 그대로 둡니다. 계산은 계수로 줄인 동공과 파일의 조리개를 함께 씁니다.")
    return design


def _stop_is_the_entrance_pupil(design: LensDesign) -> bool:
    """Does the stop frame give the very beam of the entrance-pupil frame?  So when nothing in front of the stop bends
    a ray (the entrance pupil is the stop itself, and the chief ray aimed at its centre passes the centre of the
    pupil), the stop is a plane (the design program's entrance pupil lies in a plane across the axis: on a curved
    stop its rays land shifted by about sag x tan(field)), the file has no vignetting factor and no point for a
    chief ray, and the stop is not smaller than the pupil (a smaller one clips the beam in the design program).
    Such a lens is computed as the lenses read before the entrance-pupil frame were: the same rays, the same
    numbers."""
    f = design.fields
    k = design.stop_index
    if f.has_vignetting() or f.has_cra() or any(design.surfaces[j].material is not None for j in range(k)):
        return False
    if not (design.surfaces[k].is_plane() and design.surfaces[k].conic == 0.0):
        return False
    sd = design.surfaces[k].semi_diameter
    if sd is None or sd <= 0.0:
        return True
    if design.aperture.kind == "epd":
        r_ep = 0.5 * design.aperture.value
    else:
        from .trace import OpticalModel
        f.frame = "stop"
        try:
            r_ep = OpticalModel(design).r_ep
        except Exception:
            return False
        finally:
            f.frame = "entrance_pupil"
    return bool(sd >= r_ep * (1.0 - 1e-9))


def apply_pim(design: LensDesign, defocus: float, file_thickness: float) -> None:
    """Paraxial image solve: put the image plane at the paraxial focus of the primary wavelength + ``defocus``."""
    from .trace import OpticalModel
    design.surfaces[-1].thickness = file_thickness if math.isfinite(file_thickness) else 0.0
    model = OpticalModel(design)
    dist = model.paraxial()["image_distance"]
    if not math.isfinite(dist):
        raise DesignError("근축 상점이 무한대라 근축 상면 위치(PIM)를 정할 수 없습니다.")
    if abs(dist - file_thickness) > 1e-6 * max(1.0, abs(dist)):
        design.notes.conversion(f"근축 상면 풀이(PIM): 마지막 면에서 상면까지 거리를 근축 값 {dist:.6f} mm 로 정했습니다 "
                                f"(파일에 적힌 값 {file_thickness:.6f} mm).")
    design.surfaces[-1].thickness = float(dist + defocus)
    if defocus:
        design.notes.info(f"상면은 근축 상점에서 {defocus:+.6f} mm 옮긴 자리입니다 (파일의 디포커스 값).")


def floating_aperture_rule(design: LensDesign, user_defined: Sequence[bool], explicit: Sequence[bool]) -> None:
    """Rule of the user manual of the design program: a user-defined semi-diameter on a surface with refractive
    power and without an aperture of its own acts as a circular aperture of that radius."""
    hit = []
    prev = None
    for s, ud, ex in zip(design.surfaces, user_defined, explicit):
        powered = (s.material != prev) and not s.is_plane()
        if ud and not ex and powered and s.semi_diameter and not s.is_stop:
            s.clip = True
            hit.append(f"{s.file_index}: {s.semi_diameter:.5g}")
        prev = s.material
    if hit:
        design.notes.conversion("사용자가 정한 반지름이 있고 따로 조리개가 없는 굴절면은 그 반지름에서 광선을 막습니다 "
                                "(설계 프로그램의 규칙). 면 번호: 반지름 [mm] = " + ", ".join(hit))


def out_of_scope_surface(type_name: str) -> str:
    """Plain name of an unsupported surface type of the first format."""
    t = type_name.upper()
    if t in ("TOROIDAL", "BICONICX", "BICONIC", "CYLINDER", "XTOROID", "BICONZER"):
        return f"토로이드/원통처럼 회전 대칭이 아닌 면 ({type_name})"
    if t.startswith("BINARY") or t in ("DGRATING", "RADGRATI", "ELLGRATE", "VARLSGRT", "TOROGRAT", "HOLOGRM1",
                                        "HOLOGRM2", "TOROHOLO", "ZONEPLAT", "FZERNPHA", "SZERNPHA", "GRID_PHA"):
        return f"회절면/격자 ({type_name})"
    if t.startswith("GRINSUR") or t.startswith("GRADIENT"):
        return f"굴절률 분포 재질 (GRIN, {type_name})"
    if t == "NONSEQCO":
        return "비순차 부품 (NONSEQCO)"
    if t == "PARAXIAL":
        return "이상 렌즈 면 (PARAXIAL)"
    if t in ("XPOLYNOM", "POLYNOMI", "FZERNSAG", "SZERNSAG", "GRID_SAG", "TILTSURF", "IRREGULA", "USERSURF"):
        return f"자유곡면/회전 대칭이 아닌 면 ({type_name})"
    return f"지원하지 않는 면 종류 ({type_name})"


__all__ = ["GlassRequest", "ReadOptions", "UNIT_MM", "scale_surface", "resolve_materials", "finish", "apply_pim",
           "floating_aperture_rule", "out_of_scope_surface", "OutOfScopeError", "POLY_KINDS"]
