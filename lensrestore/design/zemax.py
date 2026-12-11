# -*- coding: utf-8 -*-
"""Reader of sequential lens files of the first common text format (extension ``.zmx``).

The format has no official description.  What is used here was checked against the user manual of the program
(surface types and their parameters, aperture types, field types, vignetting factors, glass catalogs, the rule for
user-defined semi-diameters) and against several open-source readers and converters of the format (keyword
spellings and argument positions).  Keywords with a weaker basis are reported as "unverified keyword" in the
import notes.

File layout: one keyword per line, the first token is the keyword.  System keywords first, then one block per
surface (``SURF n`` followed by indented lines); surface 0 is the object, the last surface is the image.

System keywords read
    MODE SEQ                 anything else: out of scope
    UNIT MM|CM|IN|METER ...  lens unit (everything is converted to millimetres)
    ENPD v                   entrance pupil diameter
    FNUM v flag              flag 0: image-space F-number (object at infinity, paraxial); 1: paraxial working F-number
    OBNA v flag              flag 0: object-space numerical aperture; 1: object cone half angle [deg]
    FLOA                     beam defined by the semi-diameter of the stop surface
    ENVD temperature pressure ...
    GCAT name ...            glass catalogs to search first
    RAIM flag ...            ray aiming: 0 off, 1 paraxial, 2 real (this package always aims at the real stop)
    FTYP type tele nfields nwaves ...   type 0 angle [deg], 1 object height, 2 paraxial image height,
                                        3 real image height
    XFLN YFLN FWGN VDXN VDYN VCXN VCYN VANN     field data (one value per field); older files: XFLD YFLD FWGT
    WAVM n wavelength weight                    wavelength slot n [um];  older files: WAVL / WWGT lists
    PWAV n                   primary wavelength number
    MNUM n ...               number of configurations (more than one: out of scope)

Surface keywords read
    TYPE STANDARD | EVENASPH | ODDASPHE | XASPHERE | XOSPHERE | QED_TYPE | COORDBRK (only with all values zero)
    CURV c ...   DISZ t|INFINITY   CONI k   STOP   COMM text
    PARM i v     EVENASPH: coefficient of r^(2i), i = 1..8;  ODDASPHE: coefficient of r^i, i = 1..8;
                 COORDBRK: decentre x, y, tilt x, y, z, order
    XDAT i v ... XASPHERE: 1 = number of terms, 2 = normalisation radius, i + 2 = coefficient of (r/R)^(2i);
                 XOSPHERE: the same with (r/R)^i;
                 QED_TYPE: 1 = type (0 Q-bfs, 1 Q-con), 2 = highest term number, 3 = normalisation radius,
                           n + 4 = coefficient a_n
    GLAS name code _ nd vd dPgF ...   code 1 or name ___BLANK: model glass (nd, vd);  MIRROR: out of scope
    DIAM v flag ...   semi-diameter; flag >= 1: user defined
    CLAP rmin rmax    circular aperture;  FLAP: floating aperture (= semi-diameter);  OBSC rmin rmax: obscuration
    OBDC x y          aperture decentre (reported, not applied)
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Optional

from ._finish import (UNIT_MM, GlassRequest, ReadOptions, finish, floating_aperture_rule, out_of_scope_surface,
                      resolve_materials, scale_surface)
from ._text import is_number, read_text_auto, to_float
from .materials import GlassLibrary
from .model import (INFINITE_THICKNESS, ApertureSpec, DesignError, FieldSpec, ImportNotes, LensDesign,
                    OutOfScopeError, Surface, attach_notes)

_FIELD_KINDS = {0: "angle", 1: "object_height", 2: "paraxial_image_height", 3: "real_image_height"}
_SURFACE_KEYS = {"TYPE", "CURV", "DISZ", "CONI", "PARM", "XDAT", "GLAS", "DIAM", "STOP", "COMM", "CLAP", "FLAP",
                 "OBSC", "OBDC", "HIDE", "MIRR", "SLAB", "POPS", "COAT", "MEMA", "FIMP", "PZUP", "MAZH", "PPAR",
                 "VPAR", "EDGE", "VCON", "TCED", "TCMM", "SCBD", "SCAD", "OEMA", "PKUP", "CHZN", "TOLE", "CPIK"}
#: aperture shapes that are not circular (spellings from open-source readers; not applied, reported)
_OTHER_APERTURES = {"ELAP", "ELOB", "EOBS", "SQAP", "SQOB", "RCTA", "RCTO", "SPID", "USAP", "USOB", "UDAP", "UDOB",
                    "UDAD", "UDOD"}
_SURFACE_KEYS |= _OTHER_APERTURES


def _nums(tokens: list[str]) -> list[float]:
    out = []
    for t in tokens:
        if not is_number(t):
            break
        out.append(to_float(t))
    return out


def parse_zmx(text: str, library: Optional[GlassLibrary] = None, options: Optional[ReadOptions] = None,
              name: str = "lens", source_file: str = "") -> LensDesign:
    """Build a ``LensDesign`` from the text of a lens file."""
    notes = ImportNotes()
    try:
        return _parse_zmx(text, library, options, name, source_file, notes)
    except DesignError as e:                                    # what was read up to the stop goes with the message
        attach_notes(e, notes)
        raise


def _parse_zmx(text: str, library: Optional[GlassLibrary], options: Optional[ReadOptions], name: str,
               source_file: str, notes: ImportNotes) -> LensDesign:
    options = options or ReadOptions()
    library = library or GlassLibrary()
    unit = 1.0
    unit_name = "MM"
    aperture: Optional[ApertureSpec] = None
    aperture_seen: list[str] = []
    ftyp: list[float] = []
    fields: dict[str, list[float]] = {}
    wavm: dict[int, tuple[float, float]] = {}
    wavl: list[float] = []
    wwgt: list[float] = []
    pwav = 1
    catalogs: list[str] = []
    raim: Optional[int] = None
    title = name
    temperature = pressure = None
    surfs: list[dict] = []
    cur: Optional[dict] = None

    for raw in text.splitlines():
        tok = raw.split()
        if not tok:
            continue
        key = tok[0].upper()
        arg = tok[1:]
        if key == "SURF":
            cur = {"n": int(to_float(arg[0])) if arg and is_number(arg[0]) else len(surfs), "type": "STANDARD",
                   "curv": 0.0, "disz": 0.0, "coni": 0.0, "parm": {}, "xdat": {}, "glas": None, "diam": None,
                   "diam_flag": 0, "stop": False, "comm": "", "clap": None, "flap": False, "obsc": [],
                   "other_ap": [], "obdc": (0.0, 0.0)}
            surfs.append(cur)
            continue
        if cur is not None and (key in _SURFACE_KEYS or raw[:1].isspace()):
            if key == "TYPE":
                cur["type"] = arg[0].upper() if arg else "STANDARD"
            elif key == "CURV":
                cur["curv"] = to_float(arg[0])
            elif key == "DISZ":
                cur["disz"] = to_float(arg[0])
            elif key == "CONI":
                cur["coni"] = to_float(arg[0])
            elif key == "PARM":
                cur["parm"][int(to_float(arg[0]))] = to_float(arg[1])
            elif key == "XDAT":
                cur["xdat"][int(to_float(arg[0]))] = to_float(arg[1])
            elif key == "GLAS":
                cur["glas"] = arg
            elif key == "DIAM":
                v = _nums(arg)
                cur["diam"] = v[0] if v else None
                cur["diam_flag"] = int(v[1]) if len(v) > 1 else 0
            elif key == "STOP":
                cur["stop"] = True
            elif key == "COMM":
                cur["comm"] = raw.strip()[4:].strip()
            elif key == "CLAP":
                v = _nums(arg)
                cur["clap"] = (v[0], v[1]) if len(v) >= 2 else None
            elif key == "FLAP":
                cur["flap"] = True
            elif key == "OBSC":
                v = _nums(arg)
                if len(v) >= 2:
                    cur["obsc"].append((v[0], v[1]))
            elif key == "OBDC":
                v = _nums(arg)
                cur["obdc"] = (v[0], v[1]) if len(v) >= 2 else (0.0, 0.0)
            elif key in _OTHER_APERTURES:
                cur["other_ap"].append(key)
            else:
                notes.ignore(key)
            continue
        # ---- system keywords
        if key == "MODE":
            if arg and arg[0].upper() != "SEQ":
                raise OutOfScopeError("파일 전체", f"비순차 모드 (MODE {arg[0]})")
        elif key == "NAME":
            title = raw.strip()[4:].strip() or name
        elif key == "UNIT":
            unit_name = arg[0].upper() if arg else "MM"
            if unit_name not in UNIT_MM:
                raise DesignError(f"알 수 없는 길이 단위입니다: UNIT {unit_name}")
            unit = UNIT_MM[unit_name]
        elif key == "ENPD":
            aperture = ApertureSpec("epd", to_float(arg[0]))
            aperture_seen.append(key)
        elif key == "FNUM":
            v = _nums(arg)
            aperture = ApertureSpec("working_fno" if len(v) > 1 and int(v[1]) == 1 else "image_fno", v[0])
            aperture_seen.append(key)
        elif key == "OBNA":
            v = _nums(arg)
            aperture = ApertureSpec("object_cone_deg" if len(v) > 1 and int(v[1]) == 1 else "object_na", v[0])
            aperture_seen.append(key)
        elif key == "FLOA":
            aperture = ApertureSpec("float_by_stop", 0.0)
            aperture_seen.append(key)
        elif key == "ENVD":
            v = _nums(arg)
            temperature = v[0] if v else None
            pressure = v[1] if len(v) > 1 else None
        elif key == "GCAT":
            catalogs = [a for a in arg]
        elif key == "RAIM":
            v = _nums(arg)
            raim = int(v[0]) if v else None
        elif key == "FTYP":
            ftyp = _nums(arg)
        elif key in ("XFLN", "YFLN", "FWGN", "VDXN", "VDYN", "VCXN", "VCYN", "VANN", "XFLD", "YFLD", "FWGT"):
            fields[key[:3]] = _nums(arg)
        elif key == "WAVM":
            v = _nums(arg)
            if len(v) >= 2:
                wavm[int(v[0])] = (v[1], v[2] if len(v) > 2 else 1.0)
        elif key in ("WAVL", "WAVN"):
            wavl = _nums(arg)
            notes.unverified(key, "파장 목록으로 읽었습니다 (값 = 파장 um).")
        elif key in ("WWGT", "WWGN"):
            wwgt = _nums(arg)
            notes.unverified(key, "파장 가중치 목록으로 읽었습니다.")
        elif key == "PWAV":
            v = _nums(arg)
            pwav = int(v[0]) if v else 1
        elif key == "MNUM":
            v = _nums(arg)
            if v and int(v[0]) > 1:
                raise OutOfScopeError("파일 전체", f"다중 구성 (구성 {int(v[0])}개)")
        else:
            notes.ignore(key)

    if len(surfs) < 3:
        raise DesignError("면이 3개(물체, 렌즈면, 상면)보다 적습니다. 순차 렌즈 파일이 맞는지 확인해 주세요.")

    # ------------------------------------------------------------------ surfaces
    obj, img, mid = surfs[0], surfs[-1], surfs[1:-1]
    if obj["glas"] is not None and obj["glas"][0].upper() not in ("", "AIR"):
        raise OutOfScopeError("물체면 (면 0)", f"물체 쪽 매질이 공기가 아님 ({obj['glas'][0]})")
    if img["type"] != "STANDARD" or img["curv"] != 0.0:
        raise OutOfScopeError(f"상면 (면 {img['n']})", "평면이 아닌 상면")
    d_obj = obj["disz"]
    object_distance = math.inf if (math.isinf(d_obj) or abs(d_obj) >= INFINITE_THICKNESS) else d_obj * unit
    surfaces: list[Surface] = []
    requests: list[Optional[GlassRequest]] = []
    printed: dict[str, tuple[float, float]] = {}
    user_sd: list[bool] = []
    explicit: list[bool] = []
    for sd in mid:
        where = f"면 {sd['n']}" + (f" ({sd['comm']})" if sd["comm"] else "")
        s = _surface_from(sd, where, notes)
        s.thickness = sd["disz"]
        if not math.isfinite(s.thickness):
            raise DesignError(f"{where}: 두께가 무한대입니다 (물체면만 무한대일 수 있습니다).")
        s.comment = sd["comm"]
        s.file_index = sd["n"]
        s.is_stop = sd["stop"]
        s.semi_diameter = sd["diam"] if sd["diam"] else None
        ex = False
        if sd["clap"] is not None:
            rmin, rmax = sd["clap"]
            if rmax > 0:
                s.semi_diameter, s.clip, ex = rmax, True, True
            if rmin > 0:
                s.blocked.append((0.0, rmin))
        if sd["flap"] and s.semi_diameter:
            s.clip, ex = True, True
        for rmin, rmax in sd["obsc"]:
            if rmax > rmin:
                s.blocked.append((max(rmin, 0.0), rmax))
        if sd["other_ap"]:
            ex = True                                           # the surface has its own aperture: no floating one
            notes.unverified("/".join(sd["other_ap"]), f"{where}: 원형이 아닌 조리개 키워드로 보입니다.")
            notes.warning(f"{where}: 원형이 아닌 조리개({', '.join(sd['other_ap'])})는 적용하지 않았습니다. "
                          f"주변 광량비와 MTF 가 설계 프로그램과 다를 수 있습니다.")
        if sd["obdc"] != (0.0, 0.0):
            notes.warning(f"{where}: 조리개 중심 이동({sd['obdc'][0]:g}, {sd['obdc'][1]:g})은 적용하지 않았습니다.")
        scale_surface(s, unit)
        surfaces.append(s)
        user_sd.append(sd["diam_flag"] >= 1)
        explicit.append(ex)
        requests.append(_glass_request(sd["glas"], where, printed, notes))

    # ------------------------------------------------------------------ fields and wavelengths
    kind_code = int(ftyp[0]) if ftyp else 0
    if kind_code not in _FIELD_KINDS:
        raise OutOfScopeError("화각 정의", f"지원하지 않는 화각 종류 (FTYP {kind_code})")
    kind = _FIELD_KINDS[kind_code]
    nf = int(ftyp[2]) if len(ftyp) > 2 else None
    nw = int(ftyp[3]) if len(ftyp) > 3 else None
    if len(ftyp) > 1 and int(ftyp[1]) == 1:
        notes.warning("물체 쪽 텔레센트릭 설정(FTYP 둘째 값)은 적용하지 않았습니다.")
    fx, fy = fields.get("XFL", []), fields.get("YFL", [])
    if nf is None:
        nf = max(1, max((i + 1 for i, v in enumerate(fx) if v != 0), default=0),
                 max((i + 1 for i, v in enumerate(fy) if v != 0), default=0))
        notes.info(f"화각 개수가 파일에 없어 0이 아닌 마지막 값까지 {nf}개로 읽었습니다.")
    nf = max(1, nf)

    def col(key: str, fill: float) -> list[float]:
        v = fields.get(key, [])[:nf]
        return v + [fill] * (nf - len(v))

    length = unit if kind != "angle" else 1.0
    fspec = FieldSpec(kind=kind, x=[a * length for a in col("XFL", 0.0)], y=[a * length for a in col("YFL", 0.0)],
                      weights=col("FWG", 1.0), vdx=col("VDX", 0.0), vdy=col("VDY", 0.0), vcx=col("VCX", 0.0),
                      vcy=col("VCY", 0.0), van=col("VAN", 0.0))
    if wavm:
        slots = sorted(k for k in wavm if nw is None or k <= nw)
        if not slots:
            raise DesignError("파장이 없습니다 (WAVM).")
        wl = [wavm[k][0] for k in slots]
        ww = [wavm[k][1] for k in slots]
        primary = slots.index(pwav) if pwav in slots else 0
    elif wavl:
        wl = wavl[:nw] if nw else wavl
        ww = (wwgt + [1.0] * len(wl))[:len(wl)]
        primary = min(max(pwav - 1, 0), len(wl) - 1)
    else:
        raise DesignError("파장이 없습니다.")

    if aperture is None:
        raise DesignError("광선 다발의 크기 정의 (ENPD, FNUM, OBNA, FLOA) 가 없습니다.")
    if len(aperture_seen) > 1:
        notes.warning("광선 다발의 크기를 정하는 키워드가 여러 개 있습니다 (" + ", ".join(aperture_seen) + "). 마지막 것을 씁니다.")
    if aperture.kind == "epd":
        aperture.value *= unit

    design = LensDesign(name=title, source_format="zmx", source_file=source_file, surfaces=surfaces,
                        object_distance=object_distance, aperture=aperture, fields=fspec, wavelengths_um=wl,
                        wavelength_weights=ww, primary_index=primary, notes=notes,
                        ray_aiming_in_file={0: "off", 1: "paraxial", 2: "real"}.get(raim, None) if raim is not None
                        else None, temperature_c=temperature, pressure_atm=pressure)
    if unit != 1.0:
        notes.conversion(f"길이 단위 {unit_name} 를 mm 로 바꿨습니다 (x{unit:g}).")
    if not any(s.is_stop for s in surfaces):
        raise DesignError("조리개 면 표시(STOP)가 없습니다.")
    resolve_materials(design, requests, library, catalogs, options, printed)
    floating_aperture_rule(design, user_sd, explicit)          # needs the materials: "surface with power"
    if raim == 0 and design.stop_index != 0:
        notes.warning("파일은 광선 조준(ray aiming)을 끈 상태입니다. 이 프로그램은 항상 실제 조리개를 채우는 광선을 "
                      "쓰므로, 화각 가장자리의 주변 광량비와 MTF 가 설계 프로그램 값과 조금 다를 수 있습니다.")
    return finish(design, options)


def _surface_from(sd: dict, where: str, notes: ImportNotes) -> Surface:
    typ = sd["type"]
    parm, xdat = sd["parm"], sd["xdat"]
    c, k = sd["curv"], sd["coni"]
    if typ == "STANDARD":
        return Surface(kind="standard", curvature=c, conic=k)
    if typ == "EVENASPH":
        _only(parm, range(1, 9), where, typ, "PARM")
        return Surface(kind="even_asphere", curvature=c, conic=k,
                       terms={2 * i: v for i, v in parm.items() if v != 0.0})
    if typ in ("ODDASPHE", "ODDASPH"):
        _only(parm, range(1, 9), where, typ, "PARM")
        return Surface(kind="odd_asphere", curvature=c, conic=k, terms={i: v for i, v in parm.items() if v != 0.0})
    if typ in ("XASPHERE", "XOSPHERE"):
        _only(parm, (), where, typ, "PARM")
        nterm = int(round(xdat.get(1, 0.0)))
        rn = xdat.get(2, 0.0)
        if rn == 0.0:
            rn = 1.0
            notes.conversion(f"{where}: 정규화 반지름이 0 이라 1 로 읽었습니다.")
        step = 2 if typ == "XASPHERE" else 1
        terms = {step * (i - 2): v for i, v in xdat.items() if 3 <= i <= nterm + 2 and v != 0.0}
        dropped = [i for i, v in xdat.items() if i > nterm + 2 and v != 0.0]
        if dropped:
            notes.info(f"{where}: 항 개수({nterm}) 뒤의 계수 {len(dropped)}개는 쓰지 않습니다 (설계 프로그램과 같음).")
        return Surface(kind="extended_asphere" if typ == "XASPHERE" else "extended_odd_asphere", curvature=c,
                       conic=k, terms=terms, norm_radius=abs(rn))
    if typ == "QED_TYPE":
        _only(parm, (), where, typ, "PARM")
        notes.unverified("QED_TYPE", f"{where}: Q형 비구면. 키워드 철자는 공개 읽기 프로그램 두 곳에서, 자료 순서"
                                     "(종류, 최고 항 번호, 정규화 반지름, a0...)는 사용 설명서에서 확인했습니다.")
        qtype = int(round(xdat.get(1, 0.0)))
        if qtype not in (0, 1):
            raise DesignError(f"{where}: Q형 비구면의 종류 값이 0(Q-bfs)도 1(Q-con)도 아닙니다: {qtype}")
        nmax = int(round(xdat.get(2, 0.0)))
        rn = xdat.get(3, 0.0)
        if not rn > 0:
            raise DesignError(f"{where}: Q형 비구면의 정규화 반지름이 0 이하입니다.")
        q = [xdat.get(4 + n, 0.0) for n in range(nmax + 1)]
        if any(v != 0.0 for i, v in xdat.items() if i > nmax + 4):
            notes.info(f"{where}: 최고 항 번호({nmax}) 뒤의 계수는 쓰지 않습니다.")
        if qtype == 0 and k != 0.0:
            notes.info(f"{where}: Q-bfs 면의 코닉 상수 {k:g} 는 쓰지 않습니다 (이 면 종류는 코닉이 0).")
        return Surface(kind="qcon" if qtype == 1 else "qbfs", curvature=c, conic=k if qtype == 1 else 0.0,
                       q_coeffs=q, norm_radius=rn)
    if typ == "COORDBRK":
        if any(parm.get(i, 0.0) != 0.0 for i in range(1, 6)):
            raise OutOfScopeError(where, "기울기나 중심 이동이 있는 좌표 변환 (COORDBRK)")
        notes.info(f"{where}: 값이 모두 0 인 좌표 변환 면은 빈 평면으로 읽었습니다.")
        return Surface(kind="standard")
    raise OutOfScopeError(where, out_of_scope_surface(typ))


def _only(d: dict, allowed, where: str, typ: str, word: str) -> None:
    bad = [i for i, v in d.items() if v != 0.0 and i not in allowed]
    if bad:
        raise DesignError(f"{where}: 면 종류 {typ} 에서 뜻을 모르는 {word} {bad} 에 0 이 아닌 값이 있습니다. "
                          f"면 모양에 영향을 줄 수 있어 멈춥니다.")


def _glass_request(g: Optional[list[str]], where: str, printed: dict, notes: ImportNotes) -> Optional[GlassRequest]:
    if not g:
        return None
    name = g[0].strip('"')
    up = name.upper()
    if up in ("", "AIR"):
        return None
    if up == "MIRROR":
        raise OutOfScopeError(where, "거울 (GLAS MIRROR)")
    v = [to_float(a) if is_number(a) else math.nan for a in g[1:]]
    code = int(v[0]) if v and not math.isnan(v[0]) else 0
    nd = v[2] if len(v) > 2 else math.nan
    vd = v[3] if len(v) > 3 else math.nan
    dpgf = v[4] if len(v) > 4 else 0.0
    if code == 1 or up == "___BLANK":
        if math.isnan(nd) or math.isnan(vd):
            raise DesignError(f"{where}: 모델 유리인데 굴절률/아베수 값이 없습니다.")
        if dpgf and not math.isnan(dpgf):
            notes.approximation(f"{where}: 모델 유리의 부분 분산 차이(dPgF={dpgf:g})는 쓰지 않습니다.")
        return GlassRequest("model", n_d=nd, v_d=vd, where=where)
    if code in (2, 3, 4):
        notes.warning(f"{where}: 재질 {name} 에 픽업/대체/굴절률 보정 설정(코드 {code})이 있습니다. "
                      f"카탈로그 값을 그대로 씁니다.")
    if not math.isnan(nd) and not math.isnan(vd):
        printed[name] = (nd, vd)
    return GlassRequest("name", name=name, where=where)


def read_zmx(path: str | Path, library: Optional[GlassLibrary] = None, options: Optional[ReadOptions] = None
             ) -> LensDesign:
    """Read a lens file of the first format."""
    text, enc = read_text_auto(path)
    p = Path(path)
    design = parse_zmx(text, library, options, name=p.stem, source_file=p.name)
    design.notes.info(f"파일 문자 인코딩: {enc}")
    return design
