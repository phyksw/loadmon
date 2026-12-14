# -*- coding: utf-8 -*-
"""Neutral description of a sequential, rotationally symmetric lens design.

Everything the readers (``zemax.py``, ``codev.py``) produce and everything the ray tracer, the metrics and the
exporters consume is defined here.  Units: millimetres, micrometres for wavelengths, degrees for angles in the
file-facing objects.

Conventions
-----------
* The optical axis is +z.  ``LensDesign.surfaces`` holds the surfaces from the FIRST surface after the object up
  to the LAST surface before the image; ``Surface.thickness`` is the axial distance to the next surface (for the
  last surface: to the image plane, any defocus term of the file already included).
* ``Surface.material`` names the medium AFTER the surface (a key of ``LensDesign.materials``); ``None`` = air.
* Sag of every surface type (r = radial distance, c = base curvature, k = conic constant, u = r / norm_radius)::

      base(r)  = c r^2 / (1 + sqrt(1 - (1 + k) c^2 r^2))

      standard                 z = base
      even_asphere             z = base + sum_p terms[p] * r^p            (p = 2, 4, 6, ...)
      odd_asphere              z = base + sum_p terms[p] * r^p            (p = 1, 2, 3, ...)
      extended_asphere         z = base + sum_p terms[p] * u^p            (p = 2, 4, 6, ...)
      extended_odd_asphere     z = base + sum_p terms[p] * u^p            (p = 1, 2, 3, ...)
      qcon                     z = base + u^4 * sum_m q_coeffs[m] * Qcon_m(u^2)
      qbfs                     z = c r^2 / (1 + sqrt(1 - c^2 r^2))
                                   + u^2 (1 - u^2) / sqrt(1 - c^2 r^2) * sum_m q_coeffs[m] * Qbfs_m(u^2)

  (Qcon / Qbfs: G. W. Forbes, Opt. Express 15, 5218 (2007) and 18, 19700 (2010).)  ``terms`` is one mapping
  ``power -> coefficient`` for all polynomial types; the plain types simply use ``norm_radius = 1``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

#: surface types of the neutral description
POLY_KINDS = ("even_asphere", "odd_asphere", "extended_asphere", "extended_odd_asphere")
Q_KINDS = ("qcon", "qbfs")
SURFACE_KINDS = ("standard",) + POLY_KINDS + Q_KINDS

#: how the fields of the file are defined
FIELD_KINDS = ("angle", "object_height", "paraxial_image_height", "real_image_height")
FIELD_FRAMES = ("stop", "entrance_pupil")

#: how the beam size of the file is defined
APERTURE_KINDS = ("epd", "image_fno", "working_fno", "object_na", "image_na", "object_cone_deg", "float_by_stop")

#: thickness values at or above this (in lens units) mean "object at infinity"
INFINITE_THICKNESS = 1.0e10


class DesignError(Exception):
    """The import or an analysis cannot continue.  The message is user facing (Korean)."""


class OutOfScopeError(DesignError):
    """The file uses a feature this package does not trace (tilt, mirror, toroid, ...)."""

    def __init__(self, where: str, feature: str):
        self.where = where
        self.feature = feature
        super().__init__(f"지원 범위 밖입니다: {where} 에 '{feature}' 가 있습니다. "
                         f"이 프로그램은 회전 대칭 굴절 렌즈(순차 광선추적)만 읽습니다.")


class MissingMaterialError(DesignError):
    """One or more materials of the file could not be resolved."""

    def __init__(self, names: list[str], searched: list[str]):
        self.names = list(names)
        self.searched = list(searched)
        places = "\n".join(f"  - {p}" for p in self.searched) or "  - (찾아본 곳 없음: 재질 폴더나 표를 주지 않았습니다)"
        super().__init__("재질을 찾지 못했습니다: " + ", ".join(self.names) + "\n찾아본 곳:\n" + places +
                         "\n이 재질의 카탈로그(.agf) 폴더나 굴절률 표(CSV: name, wavelength_um, n) 를 주거나 "
                         "설계 파일에 사설 카탈로그를 넣어 주세요.")


class RayTraceError(DesignError):
    """A ray the analysis needs (a chief ray, the rays around it) is lost in the lens as it was read.

    A design file that was read wrongly stops the same way: coefficient numbers one place off, a lost conic
    constant, another normalisation radius or length unit give another lens shape, and rays miss a surface or are
    totally reflected.  The commands therefore print ``reading_hint`` under the message."""


# ----------------------------------------------------------------------------------------------------------------
# import notes
# ----------------------------------------------------------------------------------------------------------------
#: note levels, in the order they are printed
NOTE_LEVELS = ("warning", "unverified", "approximation", "conversion", "ignored", "info")
_LEVEL_LABEL = {"warning": "주의", "unverified": "확인 안 된 키워드", "approximation": "근사", "conversion": "변환",
                "ignored": "읽지 않은 항목", "info": "참고"}


@dataclass
class Note:
    level: str
    text: str


@dataclass
class ImportNotes:
    """Everything the reader did that the user should be able to check.

    ``warning``        something may change the results (e.g. a non-circular aperture that is not applied)
    ``unverified``     a keyword whose meaning could not be confirmed from public documentation
                       (the most common reading is implemented)
    ``approximation``  a documented approximation (e.g. model glass dispersion)
    ``conversion``     a change of representation (vignetting factors -> clear apertures, units, ...)
    ``ignored``        keywords of the file that do not affect ray tracing
    ``info``           plain facts (encoding, counts)
    """

    items: list[Note] = field(default_factory=list)
    ignored_keywords: dict[str, int] = field(default_factory=dict)

    def add(self, level: str, text: str) -> None:
        if level not in NOTE_LEVELS:
            raise ValueError(f"unknown note level {level!r}")
        n = Note(level, text)
        if n not in self.items:
            self.items.append(n)

    def warning(self, text: str) -> None:
        self.add("warning", text)

    def unverified(self, keyword: str, text: str) -> None:
        self.add("unverified", f"unverified keyword {keyword}: {text}")

    def approximation(self, text: str) -> None:
        self.add("approximation", text)

    def conversion(self, text: str) -> None:
        self.add("conversion", text)

    def info(self, text: str) -> None:
        self.add("info", text)

    def ignore(self, keyword: str) -> None:
        self.ignored_keywords[keyword] = self.ignored_keywords.get(keyword, 0) + 1

    def of(self, level: str) -> list[str]:
        return [n.text for n in self.items if n.level == level]

    def lines(self) -> list[str]:
        """Plain text lines (Korean labels), most important first."""
        out = []
        for lv in NOTE_LEVELS:
            if lv == "ignored":
                if self.ignored_keywords:
                    kw = ", ".join(f"{k}×{v}" if v > 1 else k for k, v in sorted(self.ignored_keywords.items()))
                    out.append(f"[{_LEVEL_LABEL[lv]}] 광선추적에 영향이 없는 키워드: {kw}")
            for t in self.of(lv):
                out.append(f"[{_LEVEL_LABEL[lv]}] {t}")
        return out

    def as_dict(self) -> dict:
        d: dict[str, Any] = {lv: self.of(lv) for lv in NOTE_LEVELS if self.of(lv)}
        if self.ignored_keywords:
            d["ignored_keywords"] = dict(sorted(self.ignored_keywords.items()))
        return d


def attach_notes(error: BaseException, notes: ImportNotes) -> None:
    """Remember with a stop what the reader had recorded up to it (the first record stays)."""
    if getattr(error, "reading_notes", None) is None:
        error.reading_notes = notes


def reading_hint(error: BaseException, limit: int = 12) -> list[str]:
    """Lines to print under a ray-trace stop: the file may have been read differently from the design program, and
    these are its readings that are not confirmed.  Empty for every other stop."""
    if not isinstance(error, RayTraceError):
        return []
    notes = getattr(error, "reading_notes", None)
    doubt = [] if notes is None else ([f"[{_LEVEL_LABEL['unverified']}] {t}" for t in notes.of("unverified")]
                                      + [f"[{_LEVEL_LABEL['warning']}] {t}" for t in notes.of("warning")])
    out = ["[판독 점검] 설계 파일을 설계 프로그램과 다르게 읽었을 때도 광선추적이 이렇게 멈춥니다 (비구면 계수의 번호, 코닉 상수, "
           "정규화 반지름, 길이 단위를 다르게 읽으면 렌즈 모양이 달라져 광선이 면을 지나지 못합니다)."]
    if doubt:
        out.append(f"  이 파일에서 뜻을 확인하지 못하고 읽은 항목과 주의 {len(doubt)}건 (설계 프로그램의 뜻과 같은지 봐 주세요):")
        out += [f"   - {t}" for t in doubt[:limit]]
        if len(doubt) > limit:
            out.append(f"   - ... 외 {len(doubt) - limit}건")
    else:
        none = "" if notes is None else "이 파일에는 뜻을 확인하지 못하고 읽은 항목이 없습니다. "
        out.append(f"  {none}재질, 길이 단위, 화각과 광선 다발의 크기 (입사동공 지름, F수) 정의를 먼저 봐 주세요.")
    return out


# ----------------------------------------------------------------------------------------------------------------
# surfaces
# ----------------------------------------------------------------------------------------------------------------
@dataclass
class Surface:
    """One refracting (or dummy) surface.  See the module docstring for the sag of every ``kind``."""

    kind: str = "standard"
    curvature: float = 0.0                 # base curvature c [1/mm]; 0 = plane
    conic: float = 0.0
    terms: dict[int, float] = field(default_factory=dict)   # polynomial kinds: power -> coefficient
    norm_radius: float = 1.0               # extended / Q kinds: normalisation radius [mm]
    q_coeffs: list[float] = field(default_factory=list)     # Q kinds: a_0, a_1, ...
    thickness: float = 0.0                 # distance to the next surface [mm]
    material: Optional[str] = None         # medium after the surface; None = air
    semi_diameter: Optional[float] = None  # clear semi-diameter of the file [mm] (information unless ``clip``)
    clip: bool = False                     # True: rays beyond ``semi_diameter`` are blocked
    blocked: list[tuple[float, float]] = field(default_factory=list)   # annuli (r_in, r_out) that block rays
    edge_semi_diameter: Optional[float] = None   # mechanical edge (information only)
    is_stop: bool = False
    comment: str = ""
    file_index: Optional[int] = None       # surface number in the source file (for messages)

    def __post_init__(self) -> None:
        if self.kind not in SURFACE_KINDS:
            raise ValueError(f"unknown surface kind {self.kind!r}")

    @property
    def radius(self) -> float:
        """Base radius of curvature [mm]; ``inf`` for a plane."""
        return math.inf if self.curvature == 0.0 else 1.0 / self.curvature

    def label(self) -> str:
        """Short name for messages: file surface number and comment."""
        n = "?" if self.file_index is None else str(self.file_index)
        return f"면 {n}" + (f" ({self.comment})" if self.comment else "")

    def is_plane(self) -> bool:
        return (self.curvature == 0.0 and not any(v != 0.0 for v in self.terms.values())
                and not any(v != 0.0 for v in self.q_coeffs))

    def max_power(self) -> int:
        """Highest power of r in the polynomial part (0 if none)."""
        if self.kind in POLY_KINDS:
            return max([p for p, v in self.terms.items() if v != 0.0], default=0)
        if self.kind in Q_KINDS:
            return 2 * len(self.q_coeffs) + 2 if self.q_coeffs else 0
        return 0


# ----------------------------------------------------------------------------------------------------------------
# system data
# ----------------------------------------------------------------------------------------------------------------
@dataclass
class ApertureSpec:
    """Beam size as the file defines it.

    kind              value
    ``epd``             entrance pupil diameter [mm]
    ``image_fno``       paraxial image-space F-number for an object at infinity (EFL / EPD)
    ``working_fno``     paraxial working F-number 1 / (2 n' u') at the conjugates of the file
    ``object_na``       numerical aperture n sin(theta) of the marginal ray in object space
    ``image_na``        image-space numerical aperture (treated as working F-number 1 / (2 NA))
    ``object_cone_deg`` half angle of the marginal ray in object space [deg]
    ``float_by_stop``   the semi-diameter of the stop surface defines the beam (value unused)
    """

    kind: str = "epd"
    value: float = 0.0

    def __post_init__(self) -> None:
        if self.kind not in APERTURE_KINDS:
            raise ValueError(f"unknown aperture kind {self.kind!r}")


@dataclass
class FieldSpec:
    """Field points of the file (x, y in degrees or millimetres depending on ``kind``).

    Vignetting factors follow the decentre / compression form: a point (Px, Py) of the unit pupil goes to
    ``P' = (vdx + Px (1 - vcx), vdy + Py (1 - vcy))`` and is then rotated by ``van`` degrees.  Upper / lower
    factors of the other common form convert as  vd = (lower - upper) / 2,  vc = (lower + upper) / 2.

    ``frame`` says where the pupil of a field is:
      'stop'            the unit pupil is the stop (rays aimed at stop points; the map above acts on stop
                        coordinates);
      'entrance_pupil'  the way CODE V defines it: the paraxial entrance pupil (radius from the entrance pupil
                        diameter or the F-number), centred on the chief ray of the field and lying in a plane across
                        the axis; rays are not aimed at the stop.  The factors cut each half of that circle on its
                        own (upper / lower in x and y; negative factors widen it), and the stop and the clear
                        apertures of the file then block what passes outside them.
    ``cra``: per field, the point the chief ray passes as (surface index in ``LensDesign.surfaces``, x, y) [mm,
    file frame], or None for the centre of the stop (CODE V's CRA).
    """

    kind: str = "angle"
    x: list[float] = field(default_factory=lambda: [0.0])
    y: list[float] = field(default_factory=lambda: [0.0])
    weights: list[float] = field(default_factory=list)
    vdx: list[float] = field(default_factory=list)
    vdy: list[float] = field(default_factory=list)
    vcx: list[float] = field(default_factory=list)
    vcy: list[float] = field(default_factory=list)
    van: list[float] = field(default_factory=list)
    frame: str = "stop"
    cra: list = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.kind not in FIELD_KINDS:
            raise ValueError(f"unknown field kind {self.kind!r}")
        if self.frame not in FIELD_FRAMES:
            raise ValueError(f"unknown pupil frame {self.frame!r}")
        n = max(len(self.x), len(self.y))
        self.x = _pad(self.x, n, 0.0)
        self.y = _pad(self.y, n, 0.0)
        self.weights = _pad(self.weights, n, 1.0)
        for k in ("vdx", "vdy", "vcx", "vcy", "van"):
            setattr(self, k, _pad(getattr(self, k), n, 0.0))
        cra = [None if c is None else (int(c[0]), float(c[1]), float(c[2])) for c in list(self.cra)[:n]]
        self.cra = cra + [None] * (n - len(cra))

    def has_cra(self) -> bool:
        """The file names the point the chief ray passes for at least one field (other than the stop centre)."""
        return any(c is not None for c in self.cra)

    def factors(self, i: int) -> tuple[float, float, float, float]:
        """(upper x, lower x, upper y, lower y) cut-off of field ``i`` as the file frame has them (CODE V VUX, VLX,
        VUY, VLY)."""
        return (self.vcx[i] - self.vdx[i], self.vcx[i] + self.vdx[i], self.vcy[i] - self.vdy[i],
                self.vcy[i] + self.vdy[i])

    def quarter_turns(self, i: int) -> tuple[int, bool]:
        """(quarter turns 0..3 that bring the direction of field ``i`` onto +y, exact): the turn is exact when the
        field lies on an axis of the file frame (or is the axis field)."""
        fx, fy = self.x[i], self.y[i]
        if fx == 0.0 and fy >= 0.0:
            return 0, True
        b = math.atan2(fx, fy)
        q = int(round(b / (0.5 * math.pi)))
        return q % 4, abs(b - q * 0.5 * math.pi) < 1e-9

    def ep_half_axes(self, i: int) -> tuple[float, float, float, float]:
        """Entrance-pupil frame: half axes (x+, x-, y+, y-) of the vignetted pupil of field ``i`` in units of the
        entrance pupil radius, in the frame where the field lies on +y (a field between the axes of the file frame
        takes the nearest quarter turn)."""
        ux, lx, uy, ly = self.factors(i)
        q, _ = self.quarter_turns(i)
        if q == 0:
            return 1.0 - ux, 1.0 - lx, 1.0 - uy, 1.0 - ly
        if q == 1:                                     # field on +x: (x, y) -> (-y, x)
            return 1.0 - ly, 1.0 - uy, 1.0 - ux, 1.0 - lx
        if q == 2:                                     # field on -y: (x, y) -> (-x, -y)
            return 1.0 - lx, 1.0 - ux, 1.0 - ly, 1.0 - uy
        return 1.0 - uy, 1.0 - ly, 1.0 - lx, 1.0 - ux  # field on -x: (x, y) -> (y, -x)

    def cra_point(self, i: int) -> Optional[tuple[int, float, float]]:
        """The point the chief ray of field ``i`` passes (surface, x, y) in the frame where the field lies on +y;
        None: the centre of the stop."""
        c = self.cra[i]
        if c is None:
            return None
        k, x, y = c
        fx, fy = self.x[i], self.y[i]
        if fx == 0.0 and fy >= 0.0:
            return k, x, y
        b = math.atan2(fx, fy)
        cb, sb = math.cos(b), math.sin(b)
        return k, cb * x - sb * y, sb * x + cb * y

    @property
    def count(self) -> int:
        return len(self.y)

    def radial(self) -> list[float]:
        """Radial field values (the lens is rotationally symmetric)."""
        return [math.hypot(a, b) for a, b in zip(self.x, self.y)]

    def has_vignetting(self) -> bool:
        return any(abs(v) > 0.0 for k in ("vdx", "vdy", "vcx", "vcy") for v in getattr(self, k))

    def pupil_map(self, i: int) -> tuple[tuple[float, float], tuple[tuple[float, float], tuple[float, float]]]:
        """Affine map of the unit pupil of field ``i`` in the frame where the field lies on +y.

        Returns ``(d, M)`` with ``P_stop = d + M P``.  The map contains the vignetting factors, the rotation by
        ``van`` and the rotation of the field azimuth onto +y (a field on -y is the same lens turned by 180 deg).
        """
        dx, dy = self.vdx[i], self.vdy[i]
        sx, sy = 1.0 - self.vcx[i], 1.0 - self.vcy[i]
        a = math.radians(self.van[i])
        ca, sa = math.cos(a), math.sin(a)
        # P'' = R(a) (D + S P)
        d = (ca * dx - sa * dy, sa * dx + ca * dy)
        m = ((ca * sx, -sa * sy), (sa * sx, ca * sy))
        fx, fy = self.x[i], self.y[i]
        if fx == 0.0 and fy >= 0.0:
            return d, m
        # rotation that brings the field direction (fx, fy) onto (0, 1): angle b from +y towards +x
        b = math.atan2(fx, fy)
        cb, sb = math.cos(b), math.sin(b)
        rot = ((cb, -sb), (sb, cb))
        rti = ((cb, sb), (-sb, cb))
        d2 = (rot[0][0] * d[0] + rot[0][1] * d[1], rot[1][0] * d[0] + rot[1][1] * d[1])
        t = [[sum(rot[r][k] * m[k][c] for k in range(2)) for c in range(2)] for r in range(2)]
        m2 = tuple(tuple(sum(t[r][k] * rti[k][c] for k in range(2)) for c in range(2)) for r in range(2))
        return d2, m2      # type: ignore[return-value]


def _pad(v: list[float], n: int, fill: float) -> list[float]:
    v = [float(a) for a in v][:n]
    return v + [fill] * (n - len(v))


@dataclass
class LensDesign:
    """A complete, checked lens description (see the module docstring for the conventions)."""

    name: str = "lens"
    source_format: str = ""               # 'zmx' | 'seq' | 'yaml' | ''
    source_file: str = ""                 # file name only (no folder)
    surfaces: list[Surface] = field(default_factory=list)
    object_distance: float = math.inf     # object to first surface vertex [mm]; inf = object at infinity
    aperture: ApertureSpec = field(default_factory=ApertureSpec)
    fields: FieldSpec = field(default_factory=FieldSpec)
    wavelengths_um: list[float] = field(default_factory=lambda: [0.5875618])
    wavelength_weights: list[float] = field(default_factory=list)
    primary_index: int = 0
    materials: dict[str, Any] = field(default_factory=dict)   # name -> materials.Material
    notes: ImportNotes = field(default_factory=ImportNotes)
    vignetting_converted: bool = False    # vignetting factors were replaced by clear apertures
    apertures_from_vignetting: int = 0    # clear apertures that this conversion made (the file gave none there)
    ray_aiming_in_file: Optional[str] = None
    temperature_c: Optional[float] = None
    pressure_atm: Optional[float] = None

    def __post_init__(self) -> None:
        self.wavelength_weights = _pad(self.wavelength_weights, len(self.wavelengths_um), 1.0)

    # ------------------------------------------------------------------ basic facts
    @property
    def primary_um(self) -> float:
        return self.wavelengths_um[self.primary_index]

    @property
    def stop_index(self) -> int:
        idx = [i for i, s in enumerate(self.surfaces) if s.is_stop]
        if len(idx) != 1:
            raise DesignError(f"조리개 면이 정확히 1개여야 하는데 {len(idx)}개입니다.")
        return idx[0]

    @property
    def image_distance(self) -> float:
        return self.surfaces[-1].thickness

    def is_infinite_object(self) -> bool:
        return math.isinf(self.object_distance)

    def material_names(self) -> list[str]:
        out: list[str] = []
        for s in self.surfaces:
            if s.material is not None and s.material not in out:
                out.append(s.material)
        return out

    def validate(self) -> None:
        """Structural checks that every reader output must pass."""
        if not self.surfaces:
            raise DesignError("면이 하나도 없습니다.")
        _ = self.stop_index
        if not self.wavelengths_um:
            raise DesignError("파장이 없습니다.")
        if not 0 <= self.primary_index < len(self.wavelengths_um):
            raise DesignError("기준 파장 번호가 파장 목록 밖입니다.")
        if any(w <= 0 for w in self.wavelengths_um):
            raise DesignError("파장은 0보다 커야 합니다.")
        for s in self.surfaces:
            if not math.isfinite(s.thickness):
                raise DesignError(f"{s.label()} 의 두께가 유한한 값이 아닙니다.")
            if s.material is not None and s.material not in self.materials:
                raise MissingMaterialError([s.material], [])
            if (s.kind in Q_KINDS + ("extended_asphere", "extended_odd_asphere")
                    and not (math.isfinite(s.norm_radius) and s.norm_radius > 0)):
                raise DesignError(f"{s.label()} 의 정규화 반지름이 0 보다 큰 유한한 값이 아닙니다.")
        if self.surfaces[-1].material is not None:
            raise OutOfScopeError(self.surfaces[-1].label(), "상면 쪽 매질이 공기가 아님")
