# -*- coding: utf-8 -*-
"""Sequential real and paraxial ray tracing of a ``LensDesign`` (numpy only).

Geometry: +z is the optical axis, the vertex of the first surface is z = 0, fields lie on the +y image side.
A field is one number ``fv``: the field angle in radians for an object at infinity (ray direction
(0, sin fv, cos fv)), or the object height in millimetres for a finite object (object point (0, -fv, -distance)).

What is here
------------
* ``OpticalModel``     tracing-ready form of a design: vertex positions, sag functions, index table, the stop
                       radius solved from the aperture definition, clipping edges.
* ``trace``            real rays through the surfaces.  Intersection with an aspheric surface by Newton iteration
                       started on the vertex plane and, if that does not give a crossing met from the front, on
                       the base conic; vector Snell refraction; optical path length.  Rays that cannot be traced
                       are flagged (surface number and reason), never returned as silent NaN.
* ``paraxial``         first-order data by 2 x 2 matrices.
* ray aiming           ``aim_stop`` finds the rays that hit given points of the stop surface (the stop may be
                       anywhere): chief ray first (2-D Newton from the paraxial entrance pupil, stepping the field
                       up if needed), the other rays from the chief ray outwards.
* ``stop_bundle``      the ray bundle of one field point and wavelength on a uniform grid of STOP coordinates:
                       transmitted fraction of every cell (stop rim and clear apertures, anti-aliased), solid
                       angle, energy, ray intercepts, and the pupil function of every ray (direction, amplitude,
                       path difference).  Geometric spot, forward-bundle illumination and the diffraction MTF by
                       the direct Fourier sum come from it.
* ``bundle``           the same bundle on a uniform grid of image-space RAY DIRECTION cosines (one ray per
                       direction): the pupil function for the FFT form of the diffraction MTF (``metrics.py``).
* ``image_solid_angle`` the pupil seen from an image point: rays traced backwards from the image point on a uniform
                       grid of direction cosines (the exact quantity behind the relative illumination).
* ``convert_vignetting_to_apertures``  the standard replacement of vignetting factors by clear semi-diameters.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Optional, Sequence

import numpy as np

from .materials import Air
from .model import ApertureSpec, DesignError, FieldSpec, LensDesign, OutOfScopeError, RayTraceError, Surface
from .surfaces import SagFunction

_T_TOL = 1e-12          # intersection residual [mm]
_NEWTON_MAX = 16
_AIM_TOL_MM = 1e-10     # ray aiming residual on the stop [mm]
_AIM_TOL_DIR = 1e-10    # ray aiming residual in direction cosines
_AIM_MAX = 9
_SCAN_N = 129           # samples along a ray in the fallback search of a surface crossing
_SCAN_BISECT = 60
_SCAN_ROWS = 2048       # rays of that search handled at a time (each takes _SCAN_N values of every term of the sag)
# ray aiming from the chief ray outwards (``OpticalModel._first_reach``)
_REACH_STEPS = (0.3, 0.6, 0.85, 1.0, 1.25, 1.5, 2.0)   # of the linear estimate: no next point lies beyond the next one
_REACH_AIM = 0.97       # share of the target that the next point of a line is aimed at
_REACH_FROM = 0.94      # the search for a ray starts at a point of its line with this share of the target or more
_REACH_ROUNDS = 12
_REACH_KEEP = 0.25      # a ray found farther from its start than this share of the way from the chief ray is not taken
_REACH_SLACK = 0.01     # ... plus this share of the launch parameters of the full pupil
_WALK_KEEP = 2.0        # the same for a step of the walk from the chief ray, in units of the step's linear length
_FAN_EVEN = 3.0         # the axial beam widens evenly: its spread at the stop per pupil height varies by less than this
FAIL_NONE, FAIL_MISS, FAIL_TIR, FAIL_BACK = 0, 1, 2, 3
#: a finite object farther than this [mm] is traced from a plane near the lens (launch parameters = point on that
#: plane) instead of by ray directions from the object point: ray positions at the lens then keep their full
#: precision however far the object is
FAR_OBJECT_MM = 1.0e4


@dataclass
class TraceResult:
    """Rays after ``trace``.  ``ok`` False = the ray could not be traced (``fail_surface`` / ``fail_kind``)."""

    x: np.ndarray
    y: np.ndarray
    z: np.ndarray
    L: np.ndarray
    M: np.ndarray
    N: np.ndarray
    opl: np.ndarray
    ok: np.ndarray
    fail_surface: np.ndarray        # index into design.surfaces, -1 = traced
    fail_kind: np.ndarray           # FAIL_NONE / FAIL_MISS (no intersection) / FAIL_TIR (total internal reflection)
                                    # / FAIL_BACK (refracted backwards: the surface is too steep there)
    stop_x: Optional[np.ndarray] = None
    stop_y: Optional[np.ndarray] = None
    heights: Optional[np.ndarray] = None   # (S, n) radial height on every surface


@dataclass
class StopBundle:
    """Ray bundle of one field point and wavelength on a uniform grid of STOP coordinates (every ray that passes
    the stop is there exactly once).  Used for the relative illumination, the geometric spot and the diffraction
    MTF (direct Fourier sum over the rays: plane wave of direction (L, M, N), amplitude
    cover x sqrt(e_dens x jac_dir), phase k x opd)."""

    fv: float
    wl_index: int
    wavelength_um: float
    n: int                          # grid cells across the stop diameter
    px: np.ndarray                  # (J,) cell centres in normalised stop coordinates
    py: np.ndarray
    cover: np.ndarray               # (J,) transmitted fraction of the cell (stop rim, clear apertures), 0..1
    centre_in: np.ndarray           # (J,) the ray through the cell centre itself passes (hard edge)
    jac: np.ndarray                 # (J,) |d(sphere-normal direction cosines) / d(stop coordinates)|
    jac_dir: np.ndarray             # (J,) |d(ray direction cosines) / d(stop coordinates)|
    e_dens: np.ndarray              # (J,) energy per unit stop-coordinate area (relative)
    opd: np.ndarray                 # (J,) path difference of the angular spectrum [mm]: path length to the image
                                    #      plane - ray direction . (ray intercept - chief intercept) - chief path
    x: np.ndarray                   # (J,) ray intercept on the image plane [mm]
    y: np.ndarray
    L: np.ndarray                   # (J,) ray direction in image space
    M: np.ndarray
    N: np.ndarray
    chief_y: float
    chief_M: float
    chief_N: float
    n_unaimed: int                  # cells inside the stop whose ray was not found by the ray aiming
    n_untraceable: int              # cells inside the stop without a usable ray: it misses a surface, is totally
                                    # reflected, or cannot reach the stop inside the clear apertures in front of
                                    # it (counted as blocked)
    reach: Optional[np.ndarray] = None          # (J,) largest height of the ray on a surface in units of the radius
                                                #      inside which that surface is the designed one (0: no surface
                                                #      of the lens has such a radius, or the ray is not traced)
    reach_surface: Optional[np.ndarray] = None  # (J,) index of that surface (-1: none)
    cell_size: Optional[float] = None           # side of a cell in grid units (None: 2 / n, the stop grid)
    inside: Optional[np.ndarray] = None         # (J,) cells well inside the (vignetted) pupil (None: inside the stop
                                                #      disc, the stop grid)

    @property
    def cell_area(self) -> float:
        c = (2.0 / self.n) if self.cell_size is None else self.cell_size
        return c * c

    def cells_inside(self) -> np.ndarray:
        """Cells that lie well inside the pupil (rays that should exist)."""
        if self.inside is not None:
            return self.inside
        return np.hypot(self.px, self.py) < 1.0 - 2.0 / self.n

    @property
    def solid_angle(self) -> float:
        """Projected solid angle of the transmitted exit pupil seen from the chief-ray image point
        (area in direction cosines of the reference-sphere normals)."""
        return float((self.cover * self.jac).sum() * self.cell_area)

    @property
    def energy(self) -> float:
        """Relative energy that passes the lens from this field point."""
        return float((self.cover * self.e_dens).sum() * self.cell_area)

    @property
    def transmission(self) -> float:
        """Transmitted fraction of the stop area."""
        return float(self.cover.sum() * self.cell_area / math.pi)


@dataclass
class Bundle:
    """Ray bundle of one field point and wavelength on a uniform grid of image-space RAY DIRECTION cosines.

    This is the angular spectrum of the converging wave in the geometrical-optics limit: the pupil function at
    direction s is  cover x sqrt(dens) x exp(i k opd)  with  opd = (path length to the image plane) - s . (ray
    intercept - chief-ray intercept) - (path length of the chief ray);  the field at a point d from the chief-ray
    image point is the sum of the plane waves  pupil(s) exp(i k s . d).  Used for the diffraction MTF."""

    fv: float
    wl_index: int
    wavelength_um: float
    n: int                          # grid cells across the pupil box in each direction
    ix: np.ndarray                  # (J,) column / row of every kept cell in the n x n grid
    iy: np.ndarray
    ds_x: float                     # cell size in direction cosines
    ds_y: float
    cover: np.ndarray               # (J,) transmitted fraction of the cell, 0..1
    dens: np.ndarray                # (J,) energy per unit direction-cosine area (relative)
    opd: np.ndarray                 # (J,) optical path difference [mm] (see above)
    sx: np.ndarray                  # (J,) ray direction cosines
    sy: np.ndarray
    sz: np.ndarray
    chief_y: float                  # chief-ray image height [mm]
    chief_M: float
    chief_N: float
    n_unsolved: int                 # cells inside the stop whose ray was not found (iteration did not converge)
    n_untraceable: int              # cells inside the stop without a traceable ray: counted as blocked

    @property
    def energy(self) -> float:
        """Relative energy in the pupil function (should equal ``StopBundle.energy``)."""
        return float((self.cover * self.dens).sum() * self.ds_x * self.ds_y)


def edge_coverage(dist: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Fraction of a rectangular cell on the inner side of a straight edge.

    ``dist``: signed distance of the cell centre from the edge (positive = inside); ``a``, ``b``: the extents of the
    cell projected on the edge normal (cell width x |n_x|, cell height x |n_y|).  Exact for a straight edge.
    """
    big = np.maximum(np.maximum(a, b), 1e-300)
    small = np.maximum(np.minimum(a, b), 1e-12 * big)
    s = 0.5 * (big + small)
    q_lo = (dist + s) ** 2 / (2.0 * big * small)
    lin = (dist + s - 0.5 * small) / big
    q_hi = 1.0 - (s - dist) ** 2 / (2.0 * big * small)
    out = np.where(dist <= -s, 0.0, np.where(dist <= -s + small, q_lo, np.where(dist <= s - small, lin,
                                                                               np.where(dist < s, q_hi, 1.0))))
    return np.clip(out, 0.0, 1.0)


class OpticalModel:
    """Tracing-ready form of a design.  ``wavelengths_um`` replaces the design wavelengths if given (the stop
    radius is always solved at the PRIMARY wavelength of the design).  ``far_launch`` False: rays of a finite
    object are always given by their directions from the object point (see ``launch``)."""

    def __init__(self, design: LensDesign, wavelengths_um: Optional[Sequence[float]] = None,
                 far_launch: bool = True):
        design.validate()
        self.design = design
        s = design.surfaces
        self.S = len(s)
        self.stop = design.stop_index
        self.infinite = design.is_infinite_object()
        self.obj_dist = design.object_distance
        if not self.infinite and not design.object_distance > 0:
            raise OutOfScopeError("물체면", "물체가 첫 면 뒤에 있음(가상 물체)")
        self._far = bool(far_launch) and not self.infinite and self.obj_dist > FAR_OBJECT_MM
        self.sag = [SagFunction(a) for a in s]
        self.zv = np.concatenate([[0.0], np.cumsum([a.thickness for a in s[:-1]])])
        self.z_image = float(self.zv[-1] + s[-1].thickness)
        self.design_wl = np.asarray(design.wavelengths_um, dtype=float)
        self.wl = self.design_wl if wavelengths_um is None else np.asarray(list(wavelengths_um), dtype=float)
        self.primary_um = float(design.primary_um)
        self.nidx = self._index_table(self.wl)
        self._n_primary = self._index_table(np.array([self.primary_um]))[:, 0]
        self._check_indices()
        if wavelengths_um is None:
            self.primary = int(design.primary_index)
        else:
            self.primary = int(np.argmin(np.abs(self.wl - self.primary_um)))
        self.weights = (np.asarray(design.wavelength_weights, dtype=float) if wavelengths_um is None
                        else np.ones(self.wl.size))
        # clipping edges: (surface, r_in, r_out) = rays with r_in < r < r_out are blocked
        self.edges: list[tuple[int, float, float]] = []
        for j, a in enumerate(s):
            if j != self.stop and a.clip and a.semi_diameter is not None:
                self.edges.append((j, float(a.semi_diameter), math.inf))
            for r_in, r_out in a.blocked:
                self.edges.append((j, float(r_in), float(r_out)))
        #: radius inside which each surface is the designed one (inf: the file does not say)
        self._r_design = [_design_radius(a, sf) for a, sf in zip(s, self.sag)]
        #: the same as far as the FILE says it (normalisation radius, clear semi-diameter; inf: the file gives none)
        self._r_file = [_file_radius(a, sf) for a, sf in zip(s, self.sag)]
        self._sag_span: dict[int, tuple[float, float]] = {}
        self._solve_first_order()
        self._chief_cache: dict[tuple, tuple[float, float]] = {}
        self._field_values: Optional[np.ndarray] = None
        self._in_field_values = False
        f = design.fields
        #: the point every chief ray passes, per field of the file, in the frame where the field lies on +y
        #: (surface, x, y), or None for the centre of the stop (the file's CRA)
        self._cra_file = [f.cra_point(i) for i in range(f.count)]
        self._chief_tab: Optional[dict] = None
        self._field_keep: Optional[list] = None
        #: the pupil is the paraxial entrance pupil around the chief ray (the design program's definition), not the
        #: stop (see ``FieldSpec``)
        self.ep_frame = f.frame == "entrance_pupil" and design.aperture.kind != "float_by_stop"
        #: the stop surface blocks rays beyond ``r_stop``
        self.stop_clips = True
        if self.ep_frame:
            self._setup_entrance_pupil()
        else:
            self._size_stop_by_real_ray()

    # ------------------------------------------------------------------ indices
    def _index_table(self, wl: np.ndarray) -> np.ndarray:
        """(S + 1, W): index in front of every surface; the last row is the image space."""
        tab = np.ones((self.S + 1, wl.size))
        air = Air()
        for j, a in enumerate(self.design.surfaces):
            mat = air if a.material is None else self.design.materials[a.material]
            tab[j + 1] = mat.n(wl)
        return tab

    def _check_indices(self) -> None:
        """Stop with the material and the wavelength when an index cannot be used (rays through such a medium
        would all be lost, and the reason would not show)."""
        for j, a in enumerate(self.design.surfaces):
            if a.material is None:
                continue
            for row, wl in ((self.nidx[j + 1], self.wl), (self._n_primary[j + 1:j + 2], [self.primary_um])):
                bad = ~np.isfinite(row) | (np.asarray(row) <= 0.0)
                if bad.any():
                    w = float(np.asarray(wl)[int(np.nonzero(bad)[0][0])])
                    raise DesignError(f"{a.label()} 뒤의 재질 {a.material} 의 굴절률을 파장 {w:g} um 에서 계산하지 "
                                      "못했습니다. 그 재질 자료(분산식이 맞는 파장 범위나 굴절률 표)가 이 파장을 "
                                      "다루는지 확인해 주세요.")

    # ------------------------------------------------------------------ paraxial
    def _matrices(self, n: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """(front, rear, system) 2 x 2 matrices acting on (y, n u) for the index column ``n`` (S + 1,).

        front: first surface -> stop plane (before the refraction of the stop surface);
        rear:  stop surface (its refraction included) -> last surface;  system = rear @ front.
        """
        front = np.eye(2)
        rear = np.eye(2)
        for j in range(self.S):
            c = self.sag[j].vertex_curvature
            refr = np.array([[1.0, 0.0], [-(n[j + 1] - n[j]) * c, 1.0]])
            tran = (np.array([[1.0, self.design.surfaces[j].thickness / n[j + 1]], [0.0, 1.0]])
                    if j < self.S - 1 else np.eye(2))
            if j < self.stop:
                front = tran @ refr @ front
            else:
                rear = tran @ refr @ rear
        return front, rear, rear @ front

    def paraxial(self, wl_index: Optional[int] = None) -> dict:
        """First-order data at one wavelength (default: the primary wavelength of the design).

        Lengths in mm.  ``efl``: effective focal length; ``bfl``: last surface to the paraxial focus of an object
        at infinity; ``image_distance``: last surface to the paraxial image of the object of the file;
        ``ep_z`` / ``xp_z``: entrance / exit pupil position from the first / last surface vertex;
        ``magnification``: paraxial (finite object only).
        """
        n = self._n_primary if wl_index is None else self.nidx[:, wl_index]
        front, rear, sysm = self._matrices(n)
        a, b, c, d = sysm[0, 0], sysm[0, 1], sysm[1, 0], sysm[1, 1]
        out: dict = {"front": front, "rear": rear, "system": sysm}
        out["efl"] = math.inf if c == 0 else -1.0 / c
        out["bfl"] = math.inf if c == 0 else -a / c
        af, bf = front[0, 0], front[0, 1]
        out["ep_z"] = math.inf if af == 0 else bf / af
        out["ep_mag"] = af                                    # stop height / entrance pupil height
        dr, br, ar, cr = rear[1, 1], rear[0, 1], rear[0, 0], rear[1, 0]
        out["xp_z"] = math.inf if dr == 0 else -br / dr
        out["xp_mag"] = math.inf if dr == 0 else ar + out["xp_z"] * cr   # exit pupil height / stop height
        if self.infinite:
            out["image_distance"] = out["bfl"]
            out["magnification"] = 0.0
        else:
            y1, nu1 = self.obj_dist, 1.0                      # axial object point, unit slope
            y2, nu2 = a * y1 + b * nu1, c * y1 + d * nu1
            out["image_distance"] = math.inf if nu2 == 0 else -y2 / nu2
            out["magnification"] = math.inf if nu2 == 0 else nu1 / nu2
        return out

    def _solve_first_order(self) -> None:
        d = self.design
        if any(f.has_cone_term for f in self.sag):
            d.notes.warning("r 의 1차 항(원뿔 꼭짓점)이 있는 면이 있습니다. 근축 값(EFL 등)은 그 항을 빼고 계산합니다.")
        p = self.paraxial()
        self.efl = p["efl"]
        self.z_ep = p["ep_z"]
        af = p["ep_mag"]
        if af == 0 or not math.isfinite(self.z_ep):
            raise DesignError("입사동공이 무한대에 있습니다(물체 쪽 텔레센트릭). 이 프로그램이 다루지 않는 경우입니다.")
        ap = d.aperture
        stop_surface = d.surfaces[self.stop]
        sysm = p["system"]
        dist_ep = (self.obj_dist + self.z_ep) if not self.infinite else math.inf

        def unit_image_slope() -> float:
            """|u'| of the marginal ray for an entrance pupil radius of 1 mm."""
            if self.infinite:
                return abs(sysm[1, 0])
            u0 = 1.0 / dist_ep
            return abs(sysm[1, 0] * u0 * self.obj_dist + sysm[1, 1] * u0)

        if ap.kind == "float_by_stop":
            if stop_surface.semi_diameter is None or not stop_surface.semi_diameter > 0:
                raise DesignError("조리개 크기로 광선 다발을 정하는 설계인데 조리개 면의 반지름이 없습니다.")
            r_stop = float(stop_surface.semi_diameter)
        else:
            if not ap.value > 0:
                raise DesignError("광선 다발의 크기 (입사동공 지름 또는 F수) 가 0 이하입니다.")
            if ap.kind == "epd":
                r_ep = 0.5 * ap.value
            elif ap.kind == "image_fno":
                r_ep = abs(self.efl) / (2.0 * ap.value)
            elif ap.kind in ("working_fno", "image_na"):
                w = ap.value if ap.kind == "working_fno" else 1.0 / (2.0 * ap.value)
                r_ep = 1.0 / (2.0 * w * unit_image_slope())
            elif ap.kind in ("object_na", "object_cone_deg"):
                if self.infinite:
                    raise DesignError("물체가 무한대인데 광선 다발이 물체 쪽 개구수/원뿔각으로 정의되어 있습니다.")
                u0 = (math.tan(math.asin(min(ap.value, 0.999999))) if ap.kind == "object_na"
                      else math.tan(math.radians(ap.value)))
                r_ep = abs(u0 * dist_ep)
            else:                                             # pragma: no cover
                raise DesignError(f"알 수 없는 광선 다발 정의: {ap.kind}")
            r_stop = abs(af) * r_ep
        self.r_stop = float(r_stop)
        self.r_ep = self.r_stop / abs(af)
        #: stop radius as the paraxial marginal ray gives it (``r_stop`` is replaced by the height of the real
        #: marginal ray in ``_size_stop_by_real_ray`` when the file defines the beam in front of the lens)
        self.r_stop_paraxial = self.r_stop
        self.stop_sized_by = "file" if ap.kind == "float_by_stop" else "paraxial ray"
        #: semi-diameter that the file gives on the stop surface while the beam is defined in front of the lens (it
        #: is not used then; the sheet shows it beside the radius that is used).  None: no such number of the file
        sd = stop_surface.semi_diameter
        self.stop_radius_in_file = (float(sd) if sd is not None and sd > 0.0 and ap.kind != "float_by_stop"
                                    and not d.vignetting_converted else None)
        self.ep_mag = af
        self.z_xp = float(self.zv[-1] + p["xp_z"]) if math.isfinite(p["xp_z"]) else math.inf
        self.xp_mag = p["xp_mag"]
        # launch plane of rays of an object at infinity: the paraxial entrance pupil (kept near the lens)
        self.z_launch = float(self.z_ep) if abs(self.z_ep) < 1.0e4 else 0.0
        self._plain_front_stop = (self.infinite and self.stop == 0 and self.sag[0].closed_form
                                  and self.sag[0].c == 0.0)
        if self._plain_front_stop:
            self.z_launch = 0.0
        if self._far and not self.z_launch + self.obj_dist > 0.5 * self.obj_dist:
            self.z_launch = 0.0                               # the launch plane stays well in front of the object

    def _size_stop_by_real_ray(self) -> None:
        """Radius of the stop from the REAL marginal ray of the axial beam.

        A file that gives the beam in front of the lens (entrance pupil diameter, F-number, numerical aperture)
        means: the axial beam fills the entrance pupil.  This program then takes as the stop radius the height at
        which the real ray through the rim of the entrance pupil meets the stop surface, and aims the rays of the
        other fields at that stop (its reading of how design programs size the stop with real ray aiming; not
        checked against one, so the sheet shows the radius to compare).  A semi-diameter that the file gives on
        the stop surface is not used then.  The paraxial height differs from it by the spherical aberration of
        the pupil (several per cent for a fast lens with the stop behind strong elements), which would make the
        lens slower than its design.  Kept paraxial: a file whose stop surface defines the beam, a file that asks
        for paraxial ray aiming, and a plane stop in front of the lens (there the two heights are the same)."""
        d = self.design
        #: the real rays of the axial beam did not widen evenly at the stop (the stop then stays paraxial)
        self.axial_beam_uneven = False
        if d.aperture.kind == "float_by_stop" or d.ray_aiming_in_file == "paraxial" or self._plain_front_stop:
            return
        share = np.array([0.5, 0.75, 0.9, 1.0])               # of the entrance pupil radius; the last one is the rim
        zero = np.zeros(share.size)
        u, v = self._launch_guess(zero, zero, share * self.ep_mag * self.r_ep)
        r = self.trace_launch(zero, u, v, np.full(share.size, self.primary), last=self.stop)
        hs = np.where(r.ok, np.hypot(r.x, r.y), np.nan)
        h = float(hs[-1])
        if not (math.isfinite(h) and h > 0.0):
            d.notes.warning("축 위 가장자리 광선(입사동공 가장자리로 들어오는 실제 광선)을 조리개 면까지 추적하지 못해, 조리개 "
                            "반지름을 근축 계산으로 정했습니다. 설계 프로그램의 조리개 반지름과 견줘 주십시오.")
            return
        # The ray through the rim has to be the outermost ray of a beam that widens evenly.  Heights at the stop
        # that do not grow with the height in the entrance pupil, or that grow in jumps, belong to rays that have
        # left the designed part of a surface (or to a file that was read differently): such a ray says nothing
        # about the stop, and a stop sized by it would make another lens.
        with np.errstate(invalid="ignore", divide="ignore"):
            spread = np.diff(np.concatenate([[0.0], hs])) / np.diff(np.concatenate([[0.0], share]))
        if not (np.isfinite(spread).all() and (spread > 0.0).all() and spread.max() < _FAN_EVEN * spread.min()):
            d.notes.warning("입사동공 가장자리로 들어오는 실제 광선이 조리개 면에서 고르게 퍼지지 않습니다 (입사동공 높이의 "
                            "0.5, 0.75, 0.9, 1 배로 들어온 광선의 조리개 면 높이 %s mm). 이 광선으로 조리개 크기를 정하지 않고 "
                            "근축 계산으로 정했습니다. 설계 프로그램의 조리개 반지름, F수와 견줘 주십시오."
                            % ", ".join("%.4f" % q if math.isfinite(q) else "추적 못 함" for q in hs))
            self.axial_beam_uneven = True
            return
        self.r_stop = h
        self.stop_sized_by = "real marginal ray"

    def _setup_entrance_pupil(self) -> None:
        """Pupil of the design program (``FieldSpec.frame`` 'entrance_pupil'): the beam of a field is the paraxial
        entrance pupil (radius ``r_ep`` from the file's entrance pupil diameter or F-number) around the chief ray of
        the field, in a plane across the axis, cut by the vignetting factors; no ray is aimed at the stop.  The
        stop surface is then a clear aperture like any other: it blocks rays beyond the radius the file gives it,
        and nothing when the file gives none."""
        d = self.design
        self.axial_beam_uneven = False
        sd = d.surfaces[self.stop].semi_diameter
        if sd is not None and sd > 0.0:
            self.r_stop = float(sd)
            self.stop_sized_by = "file aperture"
        else:
            self.stop_clips = False                          # r_stop stays the paraxial value (a scale only)
            self.stop_sized_by = "entrance pupil"
        self.stop_radius_in_file = None
        # change of the launch parameters per mm across the entrance pupil plane
        if self.infinite:
            self.ep_scale = 1.0
        elif self._far:
            self.ep_scale = (self.z_launch + self.obj_dist) / (self.z_ep + self.obj_dist)
        else:
            self.ep_scale = 1.0 / (self.z_ep + self.obj_dist)
        f = d.fields
        self._ep_axes_file = np.array([f.ep_half_axes(i) for i in range(f.count)], dtype=float)
        if any(not f.quarter_turns(i)[1] for i in range(f.count)):
            d.notes.unverified("비네팅 계수", "축 방향이 아닌 화각이 있어, 그 화각의 비네팅 계수는 가장 가까운 축 방향으로 돌려 "
                               "썼습니다.")

    def ep_half_axes_at(self, fv: float) -> tuple[float, float, float, float]:
        """Half axes (x+, x-, y+, y-) of the vignetted entrance pupil at a field value, in units of ``r_ep`` (frame
        with the field on +y; linear between the fields of the file, the end values beyond them)."""
        if not self.design.fields.has_vignetting():
            return 1.0, 1.0, 1.0, 1.0
        keep = self._file_field_order()
        x = self.field_values()[keep]
        return tuple(float(np.interp(fv, x, self._ep_axes_file[keep, k])) for k in range(4))   # type: ignore

    @staticmethod
    def ep_rho(qx, qy, axes) -> np.ndarray:
        """Radius of the points (qx, qy) [units of r_ep, relative to the chief ray] in the vignetted entrance pupil
        with half axes ``axes`` (x+, x-, y+, y-): below 1 inside.  Each half is cut on its own (a quarter of an
        ellipse in every quadrant); a half axis of 0 or less leaves nothing on that side."""
        xp, xm, yp, ym = (max(float(a), 1e-12) for a in axes)
        qx = np.asarray(qx, dtype=float)
        qy = np.asarray(qy, dtype=float)
        ax = np.where(qx >= 0.0, xp, xm)
        ay = np.where(qy >= 0.0, yp, ym)
        rho = np.hypot(qx / ax, qy / ay)
        for a, side in ((axes[0], qx > 0.0), (axes[1], qx < 0.0), (axes[2], qy > 0.0), (axes[3], qy < 0.0)):
            if a <= 0.0:
                rho = np.where(side, np.inf, rho)
        return rho

    def ep_rim(self, axes, n: int = 64) -> np.ndarray:
        """(2, n) points on the rim of the vignetted entrance pupil (units of r_ep, relative to the chief ray)."""
        phi = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
        c, s = np.cos(phi), np.sin(phi)
        xp, xm, yp, ym = (max(float(a), 0.0) for a in axes)
        return np.stack([np.where(c >= 0.0, xp, xm) * c, np.where(s >= 0.0, yp, ym) * s])

    # ------------------------------------------------------------------ real ray tracing
    def _newton(self, sf: SagFunction, x, y, z0, L, M, N, t0):
        """Newton iteration for z0 + N t = sag(r(t)).  Returns (t, converged).

        A strong asphere can cross a ray more than once (its outer part curls back).  The crossing that belongs
        to the lens is met from the front: the function z0 + N t - sag grows there.  A crossing met from the back
        is not accepted, so that the caller can try the other start value.
        Rays that leave the domain of the surface (sag not a number) stop at once; the iteration goes on only
        with the rays that still move, so a few slow rays do not cost a pass over all of them."""
        t = np.array(t0, dtype=float, copy=True)
        conv = np.zeros(t.shape, dtype=bool)
        idx = np.arange(t.size)
        xa, ya, za, la, ma, na, ta = x, y, z0, L, M, N, t.copy()
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            for _ in range(_NEWTON_MAX):
                xi = xa + la * ta
                yi = ya + ma * ta
                r = np.sqrt(xi * xi + yi * yi)
                zs, sl = sf.sag_slope(r)
                f = za + na * ta - zs
                df = na - sl * (xi * la + yi * ma) / np.maximum(r, 1e-300)
                done = np.abs(f) < _T_TOL
                t[idx] = ta
                conv[idx[done & (df > 0.0)]] = True
                keep = ~done & np.isfinite(f)
                if not keep.any():
                    break
                ta = ta - f / df
                if not keep.all():
                    idx = idx[keep]
                    xa, ya, za, la, ma, na, ta = xa[keep], ya[keep], za[keep], la[keep], ma[keep], na[keep], ta[keep]
        return t, conv & np.isfinite(t)

    def _intersect(self, j: int, x, y, z, L, M, N):
        """Path length t to surface j and a mask of rays that reach it."""
        sf = self.sag[j]
        z0 = z - self.zv[j]
        c, k = sf.c, sf.k
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            tp = -z0 / N                                            # path to the vertex plane
            if c == 0.0 and sf.closed_form:
                return tp, np.isfinite(tp)
            # The surface equation is solved from the point where the ray crosses the vertex plane, so that its
            # numbers stay small (and the result as exact) however far away the ray starts.
            moved = np.isfinite(tp)
            ts = np.where(moved, tp, 0.0)
            xs = x + L * ts
            ys = y + M * ts
            zs = np.where(moved, 0.0, z0)
            if c == 0.0:
                t_conic = -zs / N
                ok_conic = np.isfinite(t_conic)
            else:
                # conic  c (x^2 + y^2 + (1 + k) z^2) - 2 z = 0  along the ray:  a t^2 + 2 b t + d = 0
                a = c * (1.0 + k * N * N)
                b = c * (xs * L + ys * M + (1.0 + k) * zs * N) - N
                d = c * (xs * xs + ys * ys + (1.0 + k) * zs * zs) - 2.0 * zs
                sq = np.sqrt(b * b - a * d)
                q = -(b + np.where(b > 0.0, sq, -sq))               # numerically stable pair of roots
                t1 = d / q
                t2 = np.where(a != 0.0, q / np.where(a != 0.0, a, 1.0), np.nan)
                # the sag formula is the sheet of the conic that contains the vertex: 1 - (1 + k) c z >= 0
                v1 = np.isfinite(t1) & (1.0 - (1.0 + k) * c * (zs + N * t1) >= -1e-12)
                v2 = np.isfinite(t2) & (1.0 - (1.0 + k) * c * (zs + N * t2) >= -1e-12)
                t0 = -zs / N                                        # both on that sheet: the one nearer the vertex plane
                first = v1 & (~v2 | (np.abs(t1 - t0) <= np.abs(t2 - t0)))
                t_conic = np.where(first, t1, np.where(v2, t2, np.nan))
                ok_conic = np.isfinite(t_conic)
            if sf.closed_form:
                return ts + t_conic, ok_conic
            t, conv = self._newton(sf, xs, ys, zs, L, M, N, -zs / N)        # start 1: vertex plane
            if not conv.all():
                redo = ~conv & ok_conic
                if redo.any():                                              # start 2: crossing with the base conic
                    idx = np.nonzero(redo)[0]
                    t2, c2 = self._newton(sf, xs[idx], ys[idx], zs[idx], _take(L, idx), _take(M, idx),
                                          _take(N, idx), t_conic[idx])
                    t[idx] = np.where(c2, t2, t[idx])
                    conv[idx] = c2
            lim = self._r_design[j]
            if math.isfinite(lim):
                # last: look inside the designed radius, for the rays without a crossing and for the rays whose
                # crossing lies beyond that radius.  Out there a polynomial is no longer the designed surface: a
                # ray can meet it there although it has passed the designed part before.  Such a crossing is
                # kept only when the ray has none inside the radius.
                xi = xs + L * t
                yi = ys + M * t
                beyond = conv & (xi * xi + yi * yi > lim * lim)
                for rays, strict in ((~conv, False), (beyond, True)):
                    if rays.any():
                        idx = np.nonzero(rays)[0]
                        t3, c3 = self._scan(j, xs[idx], ys[idx], zs[idx], _take(L, idx), _take(M, idx),
                                            _take(N, idx), -ts[idx], strict)
                        t[idx] = np.where(c3, t3, t[idx])
                        conv[idx] |= c3
        return ts + t, conv

    def _sag_range(self, j: int) -> tuple[float, float]:
        """Smallest and largest sag of surface j inside its designed radius (with a margin)."""
        got = self._sag_span.get(j)
        if got is None:
            with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
                z = self.sag[j].sag(np.linspace(0.0, self._r_design[j], 2049))
            z = z[np.isfinite(z)]
            lo, hi = (float(z.min()), float(z.max())) if z.size else (0.0, 0.0)
            pad = 0.05 * (hi - lo) + 1e-6
            got = self._sag_span[j] = (lo - pad, hi + pad)
        return got

    def _scan(self, j: int, x, y, z0, L, M, N, t_from, strict: bool = False):
        """Fallback of ``_intersect``: the first crossing met from the front inside the designed radius of
        surface j.  ``t_from``: where each ray starts on its line.  Returns (t, found).

        Both Newton starts can lie where a strong asphere is no longer the designed surface (beyond its
        normalisation radius the polynomial grows without limit) although the ray does cross the designed part:
        an edge ray of a surface with much sag meets the vertex plane and the base conic outside that radius.
        The ray is sampled where it is inside the cylinder of the designed radius and at the depth the surface
        takes up there; the first change from 'in front of the surface' to 'behind it' is closed in by bisection.

        The sampling begins at the start of the ray, so a crossing of its line behind the start is not taken
        for one (a ray between two wings of a surface).  Only a ray that starts behind the surface inside
        the radius is sampled over the whole line: the surface then lies behind the one before it, and the
        crossing is on the line behind the start.  A ray that is behind the surface already where the
        sampling begins has no crossing from the front: a change further on would be its second one.

        ``strict``: for rays that have a crossing beyond the radius.  Only a ray that is in front of the surface
        at the first point and behind it at the last is sampled (two values decide for the others)."""
        sf = self.sag[j]
        lim = self._r_design[j]
        t = np.full(x.shape, np.nan)
        found = np.zeros(x.shape, dtype=bool)
        lo, hi = self._sag_range(j)
        L, M, N, t_from = (np.broadcast_to(np.asarray(a, dtype=float), x.shape) for a in (L, M, N, t_from))
        steps = np.linspace(0.0, 1.0, _SCAN_N)[None, :]
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            # where the ray starts: in front of the surface (or outside the radius) -> nothing before the start
            xf, yf = x + L * t_from, y + M * t_from
            ahead = np.ones(x.shape, dtype=bool)
            k = np.nonzero(xf * xf + yf * yf <= lim * lim)[0]
            if k.size:
                ahead[k] = _gap(sf, x[k], y[k], z0[k], L[k], M[k], N[k], t_from[k, None])[:, 0] < 0.0
            a = L * L + M * M
            b = x * L + y * M
            sq = np.sqrt(b * b - a * (x * x + y * y - lim * lim))
            za, zb = (lo - z0) / N, (hi - z0) / N
            t0 = np.maximum((-b - sq) / a, np.minimum(za, zb))      # inside the cylinder and at the depth of the surface
            t0 = np.where(ahead, np.maximum(t0, t_from), t0)
            t1 = np.minimum((-b + sq) / a, np.maximum(za, zb))
            todo = np.nonzero(np.isfinite(t0) & np.isfinite(t1) & (t1 > t0))[0]
            for k0 in range(0, todo.size, _SCAN_ROWS):              # in blocks: the memory does not grow with the rays
                idx = todo[k0:k0 + _SCAN_ROWS]
                ray = [v[idx] for v in (x, y, z0, L, M, N)]
                ta, tb = t0[idx], t1[idx]
                if strict:
                    ends = _gap(sf, *ray, np.stack([ta, tb], axis=1))
                    rows = np.nonzero((ends[:, 0] < 0.0) & (ends[:, 1] >= 0.0))[0]
                    if rows.size == 0:
                        continue
                    idx, ray, ta, tb = idx[rows], [v[rows] for v in ray], ta[rows], tb[rows]
                tt = ta[:, None] + (tb - ta)[:, None] * steps
                gv = _gap(sf, *ray, tt)
                up = (gv[:, :-1] < 0.0) & (gv[:, 1:] >= 0.0)
                known = np.isfinite(gv)
                lead = gv[np.arange(gv.shape[0]), np.argmax(known, axis=1)]      # the first value that is a number
                rows = np.nonzero(up.any(axis=1) & (lead < 0.0))[0]
                if rows.size == 0:
                    continue
                k = np.argmax(up[rows], axis=1)                     # the first one along the ray
                idx, ray = idx[rows], [v[rows] for v in ray]
                ta, tb = tt[rows, k], tt[rows, k + 1]
                for _ in range(_SCAN_BISECT):
                    tm = 0.5 * (ta + tb)
                    below = _gap(sf, *ray, tm[:, None])[:, 0] < 0.0
                    ta = np.where(below, tm, ta)
                    tb = np.where(below, tb, tm)
                tm = 0.5 * (ta + tb)
                xa, ya, zz, la, ma, na = ray
                xi = xa + la * tm
                yi = ya + ma * tm
                r = np.sqrt(xi * xi + yi * yi)
                zs, sl = sf.sag_slope(r)
                f = zz + na * tm - zs
                df = na - sl * (xi * la + yi * ma) / np.maximum(r, 1e-300)
                good = (np.abs(f) < 1e3 * _T_TOL) & (df > 0.0)
                t[idx] = np.where(good, tm, np.nan)
                found[idx] = good
        return t, found

    def trace(self, x, y, z, L, M, N, wl, opl=None, last: Optional[int] = None, first: int = 0,
              record: bool = False, z_end: Optional[float] = None) -> TraceResult:
        """Trace rays (arrays of equal length).  ``wl``: wavelength index (int or int array).

        ``last = j``: stop on surface j (intersection only, no refraction there).  Otherwise the rays go on to the
        plane ``z_end`` (default: the image plane).  ``record``: keep the radial height on every surface.
        Apertures do NOT stop rays here (use ``edge_margins`` on the recorded heights); only rays that miss a
        surface or are totally reflected fail.
        """
        x = np.array(x, dtype=float, ndmin=1, copy=True)
        nr = x.size
        y = np.broadcast_to(np.asarray(y, dtype=float), x.shape).copy()
        z = np.broadcast_to(np.asarray(z, dtype=float), x.shape).copy()
        L = np.broadcast_to(np.asarray(L, dtype=float), x.shape).copy()
        M = np.broadcast_to(np.asarray(M, dtype=float), x.shape).copy()
        N = np.broadcast_to(np.asarray(N, dtype=float), x.shape).copy()
        opl = np.zeros(nr) if opl is None else np.broadcast_to(np.asarray(opl, dtype=float), x.shape).copy()
        wl = np.asarray(wl)
        fail_s = np.full(nr, -1, dtype=int)
        fail_k = np.zeros(nr, dtype=np.uint8)
        heights = np.full((self.S, nr), np.nan) if record else None
        sx = sy = None
        j_last = self.S - 1 if last is None else last
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            for j in range(first, j_last + 1):
                n1 = self.nidx[j][wl]
                n2 = self.nidx[j + 1][wl]
                t, hit = self._intersect(j, x, y, z, L, M, N)
                alive = fail_s < 0
                miss = alive & ~hit
                fail_s[miss] = j
                fail_k[miss] = FAIL_MISS
                t = np.where(hit, t, np.nan)
                x = x + L * t
                y = y + M * t
                z = z + N * t
                opl = opl + n1 * t
                r = np.sqrt(x * x + y * y)
                if record:
                    heights[j] = r
                if j == self.stop:
                    sx, sy = x.copy(), y.copy()
                if last is not None and j == j_last:
                    break
                if np.ndim(n1) == 0 and n1 == n2:
                    continue
                _, sl = self.sag[j].sag_slope(r)
                rr = np.maximum(r, 1e-300)
                gx = sl * x / rr
                gy = sl * y / rr
                inv = 1.0 / np.sqrt(1.0 + sl * sl)
                nx, ny, nz = -gx * inv, -gy * inv, inv
                ci = L * nx + M * ny + N * nz
                mu = n1 / n2
                k2 = 1.0 - mu * mu * (1.0 - ci * ci)
                alive = fail_s < 0
                tir = alive & ((k2 < 0.0) | (ci <= 0.0))
                fail_s[tir] = j
                fail_k[tir] = FAIL_TIR
                g = np.sqrt(np.where(k2 > 0.0, k2, np.nan)) - mu * ci
                L = mu * L + g * nx
                M = mu * M + g * ny
                N = mu * N + g * nz
                back = (fail_s < 0) & (N <= 0.0)        # travels away from the next surface: never arrives
                fail_s[back] = j
                fail_k[back] = FAIL_BACK
            if last is None:
                ze = self.z_image if z_end is None else z_end
                t = (ze - z) / N
                x = x + L * t
                y = y + M * t
                z = z + N * t
                opl = opl + self.nidx[self.S][wl] * t
        ok = (fail_s < 0) & np.isfinite(x) & np.isfinite(y) & np.isfinite(opl)
        lost = (fail_s < 0) & ~ok
        fail_s[lost] = j_last
        fail_k[lost] = FAIL_MISS
        return TraceResult(x, y, z, L, M, N, opl, ok, fail_s, fail_k, sx, sy, heights)

    def edge_margins(self, heights: np.ndarray) -> np.ndarray:
        """(Q, n) margins of the clipping edges for recorded heights: positive = passes, in units of the edge
        radius.  Q = number of edges (may be 0)."""
        out = np.zeros((len(self.edges), heights.shape[1]))
        for q, (j, r_in, r_out) in enumerate(self.edges):
            r = heights[j]
            if math.isinf(r_out):                      # clear aperture of radius r_in
                out[q] = (r_in - r) / r_in
            elif r_in <= 0.0:                          # central obscuration of radius r_out
                out[q] = (r - r_out) / r_out
            else:                                      # blocked ring
                out[q] = np.maximum(r_in - r, r - r_out) / r_out
        return out

    # ------------------------------------------------------------------ launching and aiming
    def launch(self, fv, u, v):
        """Rays from launch parameters.  Object at infinity: (u, v) = point on the launch plane z = z_launch;
        finite object: (u, v) = direction tangents (L/N, M/N) from the object point, or, for an object farther
        than ``FAR_OBJECT_MM``, the point on the launch plane like for an object at infinity (the ray comes from
        the object point through that point).  Returns (x, y, z, L, M, N, opl0, weight) with ``weight`` the energy
        per unit (du dv) (obliquity factor; relative within one model)."""
        u = np.asarray(u, dtype=float)
        v = np.asarray(v, dtype=float)
        fv = np.broadcast_to(np.asarray(fv, dtype=float), u.shape)
        if self.infinite:
            m, n = np.sin(fv), np.cos(fv)
            z = np.full(u.shape, self.z_launch)
            return u, v, z, np.zeros(u.shape), m, n, v * m + z * n, n
        if self._far:
            dz = self.z_launch + self.obj_dist                # object plane -> launch plane
            dy = v + fv                                       # the object point is at y = -fv
            s = np.sqrt(u * u + dy * dy + dz * dz)
            n = dz / s
            # path from the object point, less the path from the object point to the first vertex (written so
            # that the two large lengths are not subtracted)
            s0 = np.sqrt(fv * fv + self.obj_dist ** 2)
            opl0 = (u * u + v * v + 2.0 * v * fv + self.z_launch * (self.z_launch + 2.0 * self.obj_dist)) / (s + s0)
            return u, v, np.full(u.shape, self.z_launch), u / s, dy / s, n, opl0, n ** 4
        n = 1.0 / np.sqrt(1.0 + u * u + v * v)
        return (np.zeros(u.shape), -fv, np.full(u.shape, -self.obj_dist), u * n, v * n, n, np.zeros(u.shape),
                n ** 4)

    def trace_launch(self, fv, u, v, wl, **kw) -> TraceResult:
        """``trace`` of the rays with launch parameters (u, v) of field ``fv`` (path length from the object
        point, or from the plane wave through the first vertex for an object at infinity)."""
        x, y, z, ll, mm, nn, opl0, _ = self.launch(fv, u, v)
        return self.trace(x, y, z, ll, mm, nn, wl, opl=opl0, **kw)

    def _launch_guess(self, fv, xs, ys):
        """Paraxial launch parameters of rays that should pass the stop at (xs, ys)."""
        fv = np.broadcast_to(np.asarray(fv, dtype=float), np.shape(xs))
        xe = np.asarray(xs, dtype=float) / self.ep_mag
        ye = np.asarray(ys, dtype=float) / self.ep_mag
        if self.infinite:
            return xe, ye - (self.z_ep - self.z_launch) * np.tan(fv)
        dist = self.z_ep + self.obj_dist
        if self._far:                                         # where the ray to (xe, ye) crosses the launch plane
            k1 = (self.z_launch - self.z_ep) / dist
            return xe * (1.0 + k1), ye * (1.0 + k1) + fv * k1
        return xe / dist, (ye + fv) / dist

    def _launch_scale(self) -> float:
        """Size of the launch parameters of the full pupil (for finite-difference steps)."""
        return self.r_ep if (self.infinite or self._far) else self.r_ep / abs(self.z_ep + self.obj_dist)

    def _solve(self, fun: Callable, u, v, tx, ty, h: float, tol: float, max_iter: int = _AIM_MAX, reach=None):
        """Per-ray 2-D Newton: find (u, v) with fun(u, v) = (tx, ty).

        ``fun(u, v) -> (a, b, ok)`` works on arrays.  Jacobian by forward differences of size ``h``; a step that
        leads to an untraceable ray is halved.  Returns (u, v, solved, dead): ``dead`` marks rays that left the
        region where rays can be traced at all (they do not exist), as opposed to rays that merely did not
        converge.

        ``reach`` (per ray): how far the iteration may go from its start.  A ray that is carried farther is given
        up (not solved, not dead): the start was put next to the ray that is looked for, so a far solution is
        another ray, and the way to it may lead through a part of a surface that is no part of the lens."""
        u = np.array(u, dtype=float, copy=True)
        v = np.array(v, dtype=float, copy=True)
        n = u.size
        ug, vg = u.copy(), v.copy()                # last traceable point
        u_start, v_start = u.copy(), v.copy()
        have_good = np.zeros(n, dtype=bool)
        solved = np.zeros(n, dtype=bool)
        dead = np.zeros(n, dtype=bool)
        left = np.zeros(n, dtype=bool)             # carried beyond ``reach``
        far_hits = np.zeros(n, dtype=int)          # steps that went beyond ``reach`` (halved back; the third gives the ray up)
        halvings = np.zeros(n, dtype=int)
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            for _ in range(max_iter):
                act = ~solved & ~dead & ~left
                if not act.any():
                    break
                idx = np.nonzero(act)[0]
                ui, vi = u[idx], v[idx]
                a, b, ok = fun(np.concatenate([ui, ui + h, ui]), np.concatenate([vi, vi, vi + h]), np.tile(idx, 3))
                m = idx.size
                a0, a1, a2 = a[:m], a[m:2 * m], a[2 * m:]
                b0, b1, b2 = b[:m], b[m:2 * m], b[2 * m:]
                good = ok[:m] & ok[m:2 * m] & ok[2 * m:] & np.isfinite(a0 + a1 + a2 + b0 + b1 + b2)
                # untraceable point: go back half way to the last traceable one (or give up)
                bad = idx[~good]
                back = bad[have_good[bad] & (halvings[bad] < 4)]
                u[back] = 0.5 * (u[back] + ug[back])
                v[back] = 0.5 * (v[back] + vg[back])
                halvings[back] += 1
                dead[np.setdiff1d(bad, back, assume_unique=True)] = True
                gi = idx[good]
                if gi.size == 0:
                    continue
                ra = a0[good] - tx[gi]
                rb = b0[good] - ty[gi]
                done = (np.abs(ra) < tol) & (np.abs(rb) < tol)
                # Newton converges quadratically: a residual below 1e4 x tol leaves less than tol after one more
                # step, so that step is taken and the ray counts as solved without another evaluation
                last = ~done & (np.abs(ra) < 1e4 * tol) & (np.abs(rb) < 1e4 * tol)
                solved[gi[done]] = True
                ug[gi], vg[gi] = u[gi], v[gi]
                have_good[gi] = True
                halvings[gi] = 0
                j11 = (a1[good] - a0[good]) / h
                j12 = (a2[good] - a0[good]) / h
                j21 = (b1[good] - b0[good]) / h
                j22 = (b2[good] - b0[good]) / h
                det = j11 * j22 - j12 * j21
                du = (j22 * ra - j12 * rb) / det
                dv = (-j21 * ra + j11 * rb) / det
                step_ok = np.isfinite(du) & np.isfinite(dv) & ~done
                dead[gi[~np.isfinite(du + dv) & ~done]] = True
                gs = gi[step_ok]
                u[gs] -= du[step_ok]
                v[gs] -= dv[step_ok]
                if reach is not None:
                    # a step that carries the ray too far is halved back towards the point before it (up to 4 times, as
                    # the picture engine does: near the rim a first step may overshoot and come back); a ray that is still
                    # too far, or that is carried too far a third time, is given up where it was traced last
                    out = gs[~(np.hypot(u[gs] - u_start[gs], v[gs] - v_start[gs]) <= reach[gs])]
                    far_hits[out] += 1
                    again = out[far_hits[out] > 2]
                    out = out[far_hits[out] <= 2]
                    shrunk = out.copy()                    # not the Newton step any more: these are looked at again
                    for _half in range(4):
                        if not out.size:
                            break
                        u[out] = 0.5 * (u[out] + ug[out])
                        v[out] = 0.5 * (v[out] + vg[out])
                        out = out[~(np.hypot(u[out] - u_start[out], v[out] - v_start[out]) <= reach[out])]
                    out = np.concatenate([out, again])
                    u[out], v[out] = ug[out], vg[out]
                    left[out] = True
                else:
                    shrunk = gs[:0]
                solved[gi[last & step_ok]] = True
                solved[shrunk] = False
                solved[left] = False
        return u, v, solved, dead & ~solved

    def _stop_point(self, fv, wl, surface: Optional[int] = None) -> Callable:
        """``fun(u, v, idx) -> (x, y, ok)``: where the rays with launch parameters (u, v) of the fields ``fv[idx]``
        and wavelengths ``wl[idx]`` meet the stop surface (or the surface ``surface``)."""
        last = self.stop if surface is None else int(surface)

        def fun(u, v, idx):
            r = self.trace_launch(fv[idx], u, v, wl[idx], last=last)
            return r.x, r.y, r.ok

        return fun

    def _launch_through(self, fv, z: float, x, y):
        """Launch parameters of the rays of field ``fv`` that pass the point (x, y) of the plane ``z`` before they
        meet any surface (exact for a plane in object space; a start value elsewhere)."""
        fv = np.broadcast_to(np.asarray(fv, dtype=float), np.shape(x))
        x = np.asarray(x, dtype=float)
        y = np.asarray(y, dtype=float)
        if self.infinite:
            return x.copy(), y - (z - self.z_launch) * np.tan(fv)
        dist = z + self.obj_dist                              # object plane -> that plane
        if self._far:
            k = (self.z_launch + self.obj_dist) / dist
            return x * k, -fv + (y + fv) * k
        return x / dist, (y + fv) / dist

    def _aim_at(self, surface: int, fv, xs, ys, wl, u0, v0, max_iter: int = _AIM_MAX, reach=None):
        """Newton ray aiming at the points (xs, ys) of a surface (the stop: ``_aim_from``)."""
        if surface == self.stop:
            return self._aim_from(fv, xs, ys, wl, u0, v0, max_iter, reach)
        return self._solve(self._stop_point(fv, wl, surface), u0, v0, xs, ys, 1e-6 * self._launch_scale(),
                           _AIM_TOL_MM, max_iter, reach)

    def _chief_guess(self, surface: int, fv, xs, ys):
        """Start values of the launch parameters of rays that should pass (xs, ys) on a surface."""
        if surface == self.stop:
            return self._launch_guess(fv, xs, ys)
        if all(self.nidx[j][self.primary] == self.nidx[0][self.primary] for j in range(surface + 1)):
            return self._launch_through(fv, float(self.zv[surface]), xs, ys)     # in object space
        return self._launch_guess(fv, np.zeros(np.shape(xs)), np.zeros(np.shape(xs)))

    def _aim_from(self, fv, xs, ys, wl, u0, v0, max_iter: int = _AIM_MAX, reach=None):
        """Newton ray aiming at the stop points (xs, ys) from the start values (u0, v0).
        Returns (u, v, solved, dead): ``dead`` = the iteration ran out of traceable rays.  ``reach``: see
        ``_solve``."""
        return self._solve(self._stop_point(fv, wl), u0, v0, xs, ys, 1e-6 * self._launch_scale(), _AIM_TOL_MM,
                           max_iter, reach)

    def _first_reach(self, fun: Callable, uc: float, vc: float, du, dv, tx, ty, tiny: float = 0.0):
        """Where the search for the rays with ``fun`` = (tx, ty) starts: on the straight line of launch parameters
        from the chief ray (uc, vc), where ``fun`` is (0, 0), towards the linear estimate (uc + du, vc + dv).
        Returns (s, found); the start of a ray is (uc + s du, vc + s dv).

        ``fun`` (the point where a ray meets the stop, or its direction behind the lens) does not grow linearly
        away from the chief ray: in a fast lens with the stop behind strong elements it is off by several per
        cent at the rim of the pupil.  The linear estimate of a ray near the rim then lies BEYOND the rim.  Out
        there a strong asphere can be past the radius its terms were made for, where its polynomial is no surface
        of the lens any more, and an iteration that starts there can settle on a ray that has nothing to do with
        the lens (a marginal ray with an absurd F-number, a stop of the wrong size, a spot of stray rays).
        So the line is followed from the chief ray outwards, and the start is put just short of the place where
        the value, measured along the direction of the target, first reaches the target.  The next point of a
        line is where the points found so far say the value comes to ``_REACH_AIM`` of the target (inverse
        interpolation), and never beyond the next step of ``_REACH_STEPS``: no ray is traced that lies noticeably
        beyond the ray that is looked for.
        Not found: a ray on the way cannot be traced, the value stops growing along the line, or the target is
        not reached within the last step of ``_REACH_STEPS``.  A target nearer to (0, 0) than ``tiny`` starts at
        the chief ray."""
        tx = np.asarray(tx, dtype=float)
        ty = np.asarray(ty, dtype=float)
        n = tx.size
        t2 = tx * tx + ty * ty
        s_out = np.zeros(n)
        found = ~(t2 > tiny * tiny)
        live = np.nonzero(~found)[0]
        # the last three points of every line, oldest first; a line begins with the chief ray, the point (0, 0)
        sa, ga, sb, gb, sc, gc = (np.zeros(n) for _ in range(6))
        npts = np.ones(n, dtype=int)
        steps = np.asarray(_REACH_STEPS, dtype=float)
        aim = _REACH_AIM
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            for _ in range(_REACH_ROUNDS):
                if live.size == 0:
                    break
                k = live
                pos = np.searchsorted(steps, sc[k] * (1.0 + 1e-9), side="right")
                nxt = np.where(pos < steps.size, steps[np.minimum(pos, steps.size - 1)], np.inf)
                lin = sb[k] + (aim - gb[k]) * (sc[k] - sb[k]) / (gc[k] - gb[k])
                quad = (sa[k] * (aim - gb[k]) * (aim - gc[k]) / ((ga[k] - gb[k]) * (ga[k] - gc[k]))
                        + sb[k] * (aim - ga[k]) * (aim - gc[k]) / ((gb[k] - ga[k]) * (gb[k] - gc[k]))
                        + sc[k] * (aim - ga[k]) * (aim - gb[k]) / ((gc[k] - ga[k]) * (gc[k] - gb[k])))
                est = np.where(npts[k] >= 3, quad, lin)
                est = np.where(np.isfinite(est) & (est > sc[k]), est, lin)
                est = np.where((npts[k] >= 2) & np.isfinite(est) & (est > sc[k]), est, np.inf)
                s_new = np.where(np.isfinite(nxt), np.minimum(nxt, est), np.inf)      # nothing is tried beyond the last step
                on = np.isfinite(s_new)                        # beyond the last step: the target is not reached
                k, s_new = k[on], s_new[on]
                if k.size == 0:
                    break
                a, b, ok = fun(uc + s_new * du[k], vc + s_new * dv[k], k)
                g = (a * tx[k] + b * ty[k]) / t2[k]
                grows = ok & np.isfinite(g) & (g > gc[k])
                over = grows & (g >= 1.0)
                near = grows & ~over & (g >= _REACH_FROM)
                w = k[over]                                    # reached within this step: a start on the chord
                s_out[w] = sc[w] + (aim - gc[w]) * (s_new[over] - sc[w]) / (g[over] - gc[w])
                found[w] = True
                w = k[near]
                s_out[w] = s_new[near]
                found[w] = True
                go = grows & ~over & ~near
                w = k[go]
                sa[w], ga[w] = sb[w], gb[w]
                sb[w], gb[w] = sc[w], gc[w]
                sc[w], gc[w] = s_new[go], g[go]
                npts[w] += 1
                live = w
        return s_out, found

    def axial_marginal_launch(self, wl_index: Optional[int] = None):
        """Launch parameters (u, v, found) of the marginal ray of the axial beam (the ray through the rim of the
        stop in the y-z plane).  Where the stop was sized by the real ray through the rim of the entrance pupil,
        that ray is taken as it was launched, at the primary wavelength: no search is needed for it.  In the
        entrance-pupil frame it is the upper rim of the beam of the axis field as traced (the entrance pupil above
        the axial chief ray, cut by that field's own factor VUY, as the picture engine takes it)."""
        wi = self.primary if wl_index is None else int(wl_index)
        if self.ep_frame:
            uc, vc, ok = self.chief_launch(np.array([0.0]), wi)
            up = float(self.ep_half_axes_at(0.0)[2])
            if not up > 0.0:
                return uc, vc, np.zeros_like(ok)             # the file closes the upper half of the axial beam
            return uc, vc + self.r_ep * self.ep_scale * up, ok
        if self.stop_sized_by == "real marginal ray" and wi == self.primary:
            u, v = self._launch_guess(np.array([0.0]), np.array([0.0]), np.array([self.ep_mag * self.r_ep]))
            return u, v, np.array([True])
        return self.aim_stop(0.0, np.array([0.0]), np.array([self.r_stop]), wi)

    def aim_stop(self, fv, xs, ys, wl):
        """Launch parameters (u, v) of rays of field ``fv`` that pass the stop surface at (xs, ys) [mm].
        Returns (u, v, solved).  See ``aim_stop_detail``."""
        return self.aim_stop_detail(fv, xs, ys, wl)[:3]

    def aim_stop_detail(self, fv, xs, ys, wl):
        """Ray aiming with the reason for unsolved rays: returns (u, v, solved, blocked).

        The stop may be anywhere in the lens: for every field the chief ray is found first (stepping the field up
        from the axis if needed).  The other rays are looked for from the chief ray outwards (``_first_reach``):
        the search of a ray starts just inside the ray itself, and a solution far from that start is not taken.
        Where that fails the stop point is moved out from the centre in steps, each ray found from the one of the
        step before.  ``blocked`` marks unsolved rays that cannot
        exist in the real lens: on the way out the ray left the clear aperture of a surface in front of the stop,
        or it could not be traced at all.  Unsolved rays that are not ``blocked`` are failures of the iteration.
        """
        xs = np.array(xs, dtype=float, ndmin=1)
        ys = np.broadcast_to(np.asarray(ys, dtype=float), xs.shape).copy()
        fv = np.broadcast_to(np.asarray(fv, dtype=float), xs.shape).copy()
        wl = np.broadcast_to(np.asarray(wl), xs.shape).copy()
        if self._plain_front_stop:
            return xs.copy(), ys.copy(), np.ones(xs.shape, dtype=bool), np.zeros(xs.shape, dtype=bool)
        u = np.zeros(xs.shape)
        v = np.zeros(xs.shape)
        solved = np.zeros(xs.shape, dtype=bool)
        blocked = np.zeros(xs.shape, dtype=bool)
        h = 1e-5 * self._launch_scale()
        front = [q for q, (j, _, _) in enumerate(self.edges) if j < self.stop]
        keys = np.stack([fv, wl.astype(float)])
        for f, w in np.unique(keys, axis=1).T:
            sel = np.nonzero((fv == f) & (wl == w))[0]
            wi = int(w)
            uc, vc, okc = self.chief_launch(np.array([f]), wi, "stop")
            if not okc[0]:
                continue
            uc, vc = float(uc[0]), float(vc[0])
            r5 = self.trace_launch(f, uc + h * np.array([1.0, -1.0, 0.0, 0.0]), vc + h * np.array([0.0, 0.0, 1.0, -1.0]),
                                   wi, last=self.stop)
            jac = np.array([[r5.x[0] - r5.x[1], r5.x[2] - r5.x[3]], [r5.y[0] - r5.y[1], r5.y[2] - r5.y[3]]]) / (2 * h)
            if not (r5.ok.all() and np.isfinite(jac).all() and abs(np.linalg.det(jac)) > 0):
                continue
            inv = np.linalg.inv(jac)
            du = inv[0, 0] * xs[sel] + inv[0, 1] * ys[sel]
            dv = inv[1, 0] * xs[sel] + inv[1, 1] * ys[sel]
            fs, ws = fv[sel], wl[sel]
            slack = _REACH_SLACK * self._launch_scale()
            s0, near = self._first_reach(self._stop_point(fs, ws), uc, vc, du, dv, xs[sel], ys[sel],
                                         1e-7 * self.r_stop)
            a, b = uc + s0 * du, vc + s0 * dv
            ok = np.zeros(sel.size, dtype=bool)
            kk = np.nonzero(near)[0]
            if kk.size:
                lim = _REACH_KEEP * s0[kk] * np.hypot(du[kk], dv[kk]) + slack
                a[kk], b[kk], ok[kk], _ = self._aim_from(fs[kk], xs[sel][kk], ys[sel][kk], ws[kk], a[kk], b[kk],
                                                         reach=lim)
            blk = np.zeros(sel.size, dtype=bool)
            if not ok.all():                                    # walk out from the chief ray
                idx = np.nonzero(~ok)[0]
                pu, pv, prev = np.full(idx.size, uc), np.full(idx.size, vc), 0.0
                alive = np.ones(idx.size, dtype=bool)
                gone = np.zeros(idx.size, dtype=bool)
                # smallest margin to the clear apertures in front of the stop at the last two solved steps
                m_old = np.full(idx.size, np.nan)
                m_new = np.full(idx.size, np.nan)
                s_old, s_new = np.zeros(idx.size), np.zeros(idx.size)
                for sc in (0.2, 0.4, 0.6, 0.8, 0.9, 1.0):
                    sub = np.nonzero(alive)[0]
                    k = idx[sub]
                    if prev > 0:
                        # from the ray of the step before, as it is: a start stretched to the new step would lie
                        # beyond the new ray where the stop point grows faster than linearly (see _first_reach)
                        ug, vg = pu[sub], pv[sub]
                        lim = _WALK_KEEP * (sc - prev) / prev * np.hypot(ug - uc, vg - vc) + slack
                    else:
                        ug, vg = uc + sc * du[k], vc + sc * dv[k]
                        lim = _WALK_KEEP * sc * np.hypot(du[k], dv[k]) + slack
                    aa, bb, ss, dd = self._aim_from(fs[k], sc * xs[sel][k], sc * ys[sel][k], ws[k], ug, vg,
                                                    4 * _AIM_MAX, lim)
                    good = sub[ss]
                    pu[good], pv[good] = aa[ss], bb[ss]
                    if front and good.size and sc < 1.0:
                        r = self.trace_launch(fs[idx[good]], pu[good], pv[good], ws[idx[good]], last=self.stop,
                                              record=True)
                        m_old[good], s_old[good] = m_new[good], s_new[good]
                        m_new[good], s_new[good] = self.edge_margins(r.heights)[front].min(axis=0), sc
                    alive[sub[~ss]] = False
                    gone[sub[dd & ~ss]] = True
                    prev = sc
                    if not alive.any():
                        break
                a[idx[alive]], b[idx[alive]] = pu[alive], pv[alive]
                ok[idx[alive]] = True
                lost = ~alive
                # a lost ray is "blocked" when no ray can be traced there at all, or when the margin to a clear
                # aperture in front of the stop, continued to the full step, is negative
                with np.errstate(invalid="ignore", divide="ignore"):
                    slope = np.where(np.isfinite(m_old) & (s_new > s_old), (m_new - m_old) / (s_new - s_old), 0.0)
                    m_full = m_new + slope * (1.0 - s_new)
                blk[idx[lost]] = (gone | (np.isfinite(m_full) & (m_full < 0.0)))[lost]
            u[sel], v[sel], solved[sel], blocked[sel] = a, b, ok, blk & ~ok
        return u, v, solved, blocked

    def chief_point(self, fv: float, defn=None) -> tuple[int, float, float]:
        """(surface, x, y) that the chief ray of the field ``fv`` passes.  ``defn``: None = the chief ray of this
        lens (the points of the file's CRA lines, linear between the fields of the file, the end values beyond
        them; the centre of the stop where the file names none), 'stop' = the centre of the stop, or a fixed point
        (surface, x, y)."""
        if defn == "stop":
            return self.stop, 0.0, 0.0
        if defn is not None:
            return int(defn[0]), float(defn[1]), float(defn[2])
        if not any(c is not None for c in self._cra_file):
            return self.stop, 0.0, 0.0
        if self._field_values is None and self._in_field_values:
            return self.stop, 0.0, 0.0                       # only while the fields of the file are being searched
        t = self.chief_table()
        return (t["surface"], float(np.interp(fv, t["values"], t["x"])),
                float(np.interp(fv, t["values"], t["y"])))

    def _chief_direct(self) -> bool:
        """The chief rays of this lens are straight lines through the points of a surface that nothing in front of
        it bends (object at infinity): each is launched through its point directly, as the picture engine does; the
        point and its z on the surface are taken linear in the field value between the fields of the file, the same
        line as the engine's."""
        if not self.infinite or not any(c is not None for c in self._cra_file):
            return False
        if self._field_values is None and self._in_field_values:
            return False
        tab = self.chief_table()
        return tab["kind"] == "surface" and "z" in tab

    def _file_field_order(self) -> list:
        """Fields of the file by increasing field value, one per value (of a field on x and one on y at the same
        value, the first in the file): the factors and the chief ray points are followed between these fields, here
        and in the lens file of the picture engine."""
        if self._field_keep is None:
            vals = self.field_values()
            keep, last = [], -math.inf
            for i in np.argsort(vals, kind="stable"):
                if vals[i] > last + 1e-12:
                    keep.append(int(i))
                    last = float(vals[i])
            self._field_keep = keep
        return list(self._field_keep)

    def _object_space(self, k: int) -> bool:
        """Nothing in front of surface ``k`` bends a ray: a ray of a far object point is still a straight line there."""
        return all(self.design.surfaces[j].material is None for j in range(k))

    def chief_table(self) -> dict:
        """The chief ray points of the file's CRA lines as this check and the picture engine both follow them
        (``export._pupil_table`` writes this table into the lens file of the engine).

        ``keep``, ``values``  the fields of the file used (``_file_field_order``) and their field values (ascending)
        ``kind``  'none': no CRA line, every chief ray passes the centre of the stop;
                  'surface': the points are on one surface ``surface`` that is the stop or has nothing in front of
                  it that bends a ray (the axis field without a line takes the centre of that surface, the axis
                  itself): the chief ray of every wavelength passes the point;
                  'stop': the points are on several surfaces, missing for a field off the axis, or on one surface
                  behind glass that is not the stop: replaced by the points where the chief rays of the primary
                  wavelength meet the stop, which the chief rays of every wavelength then pass
        ``x``, ``y``  the points on ``surface`` [mm] (between the fields: linear in the field value)"""
        if self._chief_tab is None:
            keep = self._file_field_order()
            vals = self.field_values()[keep]
            pts = [self._cra_file[i] for i in keep]
            ks = {p[0] for p in pts if p is not None}
            if len(ks) == 1:
                k1 = next(iter(ks))
                pts = [(k1, 0.0, 0.0) if p is None and (k1 == self.stop or v == 0.0) else p for p, v in zip(pts, vals)]
            if not ks:
                tab = dict(kind="none", surface=self.stop, x=np.zeros(len(keep)), y=np.zeros(len(keep)))
            elif len(ks) == 1 and None not in pts and (next(iter(ks)) == self.stop or self._object_space(next(iter(ks)))):
                k1 = next(iter(ks))
                tab = dict(kind="surface", surface=k1, x=np.array([p[1] for p in pts], dtype=float),
                           y=np.array([p[2] for p in pts], dtype=float))
                if self._object_space(k1):                   # z of the points on the surface (straight chief rays)
                    tab["z"] = self.zv[k1] + self.sag[k1].sag(np.hypot(tab["x"], tab["y"]))
            else:
                xs, ys = np.zeros(len(keep)), np.zeros(len(keep))
                for j, p in enumerate(pts):
                    u, v, ok = self.chief_launch(np.array([vals[j]]), self.primary, p if p is not None else "stop")
                    r = self.trace_launch(float(vals[j]), u, v, self.primary, last=self.stop)
                    if not (ok[0] and r.ok[0]):
                        raise RayTraceError(f"파일의 화각 {math.degrees(float(vals[j])):.4f}도의 주광선 (CRA 줄의 점) 이 "
                                            "조리개 면에 닿지 않습니다.")
                    xs[j], ys[j] = float(r.x[0]), float(r.y[0])
                why = ("화각마다 주광선이 지나는 면이 다르거나 CRA 줄이 없는 화각이 있어" if len(ks) > 1 or None in pts
                       else f"CRA 줄의 면 (면 {next(iter(ks)) + 1}) 앞에 렌즈가 있어")
                self.design.notes.unverified("CRA", why + ", 기준 파장의 주광선이 조리개 면을 지나는 점으로 바꿔 모든 파장과 "
                                             "파일의 화각 사이에 썼습니다 (다른 파장의 주광선은 설계 프로그램과 조금 다를 수 "
                                             "있습니다).")
                tab = dict(kind="stop", surface=self.stop, x=xs, y=ys)
            tab.update(keep=keep, values=np.asarray(vals, dtype=float))
            self._chief_tab = tab
        return self._chief_tab

    @staticmethod
    def _defn_key(defn):
        if defn is None or defn == "stop":
            return defn
        return (int(defn[0]), round(float(defn[1]), 12), round(float(defn[2]), 12))

    def chief_launch(self, fv, wl_index: int, defn=None):
        """Launch parameters of chief rays for an array of fields: the rays through the point ``chief_point``
        (the centre of the stop unless the file names another point; see there for ``defn``).

        Fields whose direct solution fails are reached by stepping the field up from the axis."""
        fv = np.array(fv, dtype=float, ndmin=1)
        u = np.zeros(fv.shape)
        v = np.zeros(fv.shape)
        ok = np.zeros(fv.shape, dtype=bool)
        dk = self._defn_key(defn)
        todo = []
        for i, f in enumerate(fv):
            hit = self._chief_cache.get((wl_index, round(float(f), 14), dk))
            if hit is None:
                todo.append(i)
            else:
                u[i], v[i] = hit
                ok[i] = True
        if todo and dk is None and self._chief_direct():
            ti = np.array(todo)
            tab = self.chief_table()
            px, py, pz = (np.interp(fv[ti], tab["values"], tab[c]) for c in ("x", "y", "z"))
            u[ti], v[ti], ok[ti] = px, py - (pz - self.z_launch) * np.tan(fv[ti]), True
            for i in ti:
                self._chief_cache[(wl_index, round(float(fv[i]), 14), dk)] = (float(u[i]), float(v[i]))
            todo = []
        if todo:
            ti = np.array(todo)
            tg = [self.chief_point(float(fv[i]), defn) for i in ti]
            ks = np.array([t[0] for t in tg])
            xs = np.array([t[1] for t in tg])
            ys = np.array([t[2] for t in tg])
            for k in np.unique(ks):
                sel = ks == k
                tk = ti[sel]
                k = int(k)
                if self._plain_front_stop and k == self.stop:
                    uu, vv, sol = xs[sel].copy(), ys[sel].copy(), np.ones(tk.size, dtype=bool)
                else:
                    g = self._chief_guess(k, fv[tk], xs[sel], ys[sel])
                    uu, vv, sol, _ = self._aim_at(k, fv[tk], xs[sel], ys[sel], np.full(tk.size, wl_index), g[0], g[1])
                u[tk], v[tk], ok[tk] = uu, vv, sol
            for i in ti[ok[ti]]:
                self._chief_cache[(wl_index, round(float(fv[i]), 14), dk)] = (float(u[i]), float(v[i]))
            for i in ti[~ok[ti]]:                      # continuation in the field
                a, b, good = self._chief_by_steps(float(fv[i]), wl_index, defn)
                if good:
                    u[i], v[i], ok[i] = a, b, True
                    self._chief_cache[(wl_index, round(float(fv[i]), 14), dk)] = (a, b)
        return u, v, ok

    def _chief_known_below(self, target: float, wl_index: int, defn=None) -> list[tuple[float, float, float]]:
        """Chief rays already found at fields between the axis and ``target`` (field, u, v), ascending."""
        dk = self._defn_key(defn)
        return sorted((f, uv[0], uv[1]) for (w, f, d), uv in self._chief_cache.items()
                      if w == wl_index and d == dk and 0.0 <= f < target)

    def _chief_by_steps(self, target: float, wl_index: int, defn=None) -> tuple[float, float, bool]:
        """Chief ray of the field ``target`` by stepping the field up to it: from the nearest smaller field that
        is already solved in one step, otherwise from the axis in 16 steps.  The start value of a step continues
        the line through the last two solutions; a step that fails is halved (down to 1/64 of its first size).
        The point the chief ray passes follows the field (``chief_point``).  Returns (u, v, solved)."""
        if not math.isfinite(target) or target == 0.0:
            return 0.0, 0.0, False
        known = self._chief_known_below(target, wl_index, defn) if target > 0.0 else []
        if known:
            prev = known[-2:]
            step = target - prev[-1][0]
        else:
            g = self._launch_guess(0.0, 0.0, 0.0)
            prev = [(0.0, float(g[0]), float(g[1]))]
            step = target / 16.0
        first, smallest = step, abs(step) / 64.0
        f_now = prev[-1][0]
        one = np.zeros(1)
        for _ in range(4096):
            if f_now == target:
                break
            f = target if abs(target - f_now) <= abs(step) * (1.0 + 1e-9) else f_now + step
            if len(prev) >= 2 and prev[-1][0] != prev[-2][0]:
                (f1, u1, v1), (f2, u2, v2) = prev[-2], prev[-1]
                g = (f - f2) / (f2 - f1)
                ug, vg = u2 + g * (u2 - u1), v2 + g * (v2 - v1)
            else:
                ug, vg = prev[-1][1], prev[-1][2]
            k, px_, py_ = self.chief_point(f, defn)
            a, b, s, _ = self._aim_at(k, np.array([f]), one + px_, one + py_, np.array([wl_index]),
                                      np.array([float(ug)]), np.array([float(vg)]), 4 * _AIM_MAX)
            if s[0]:
                prev.append((f, float(a[0]), float(b[0])))
                f_now = f
                step = math.copysign(min(2.0 * abs(step), abs(first)), first)
                continue
            step *= 0.5
            if abs(step) < smallest:
                return 0.0, 0.0, False
        if f_now != target:
            return 0.0, 0.0, False
        return prev[-1][1], prev[-1][2], True

    def chief(self, fv, wl_index: Optional[int] = None, z_end: Optional[float] = None, defn=None) -> TraceResult:
        """Chief rays of an array of fields traced to the image plane (``ok`` False where none exists)."""
        wi = self.primary if wl_index is None else wl_index
        fv = np.array(fv, dtype=float, ndmin=1)
        u, v, ok = self.chief_launch(fv, wi, defn)
        r = self.trace_launch(fv, u, v, wi, z_end=z_end)
        r.ok = r.ok & ok
        return r

    # ------------------------------------------------------------------ fields of the file
    def field_values(self, strict: bool = True) -> np.ndarray:
        """Canonical field value of every field of the file (radians or object height in mm, >= 0).

        Fields given as real image heights are searched with the chief ray; a height that no chief ray reaches
        stops with how far the chief rays go and where they are lost.  ``strict`` False gives 'not a number'
        for such a field instead (for a lens that is still being put together; the answer is not kept)."""
        if self._field_values is not None:
            return self._field_values.copy()
        f = self.design.fields
        rad = np.asarray(f.radial(), dtype=float)
        p = self.paraxial()
        if f.kind == "angle":
            if np.any(rad >= 90.0):
                raise OutOfScopeError("화각", "90도 이상의 화각")
            th = np.radians(rad)
            vals = th if self.infinite else np.tan(th) * (self.obj_dist + self.z_ep)
        elif f.kind == "object_height":
            if self.infinite:
                raise DesignError("물체가 무한대인데 화각이 물체 높이로 정의되어 있습니다.")
            vals = rad
        elif f.kind == "paraxial_image_height":
            vals = np.arctan(rad / abs(self.efl)) if self.infinite else rad / abs(p["magnification"])
        else:                                                      # real image height
            # each field of the file with its own chief ray (the point of its CRA line, or the stop centre)
            defns = ([c if c is not None else "stop" for c in self._cra_file]
                     if any(c is not None for c in self._cra_file) else None)
            self._in_field_values = True
            try:
                vals = self.field_for_height(rad, limit=None, defns=defns)
                lost = np.nonzero(~np.isfinite(vals))[0]
                if lost.size and not strict:
                    return np.array(vals, dtype=float)
                if lost.size:
                    raise RayTraceError(f"파일의 화각 가운데 상 높이 {rad[lost[0]]:.6g} mm 에 닿는 주광선을 찾지 못했습니다. "
                                        + self.chief_reach_text())
            finally:
                self._in_field_values = False
                if defns is not None:
                    # chief rays of this lens found meanwhile went through the centre of the stop, not the CRA points
                    self._chief_cache = {key: val for key, val in self._chief_cache.items() if key[2] is not None}
        self._field_values = np.array(vals, dtype=float)
        return self._field_values.copy()

    def max_field(self) -> float:
        return float(np.max(self.field_values()))

    # ------------------------------------------------------------------ why a chief ray is missing
    def _fail_text(self, r: TraceResult, i: int = 0) -> str:
        """Where and why ray ``i`` of a trace was lost (text for messages)."""
        j = int(r.fail_surface[i])
        where = self.design.surfaces[j].label() if 0 <= j < self.S else "상면"
        if int(r.fail_kind[i]) == FAIL_TIR:
            return f"{where} 에서 광선이 전반사됩니다"
        if int(r.fail_kind[i]) == FAIL_BACK:
            return f"{where} 에서 꺾인 광선이 뒤쪽으로 향합니다 (그 자리에서 면이 너무 가파릅니다)"
        return f"{where} 에서 광선이 면과 만나는 점을 찾지 못했습니다"

    def chief_failure(self, fv: float, wl_index: Optional[int] = None) -> str:
        """Why the field ``fv`` has no chief ray on the image plane (empty text if it has one)."""
        wi = self.primary if wl_index is None else wl_index
        fv = float(fv)
        u, v, ok = self.chief_launch(np.array([fv]), wi)
        if ok[0]:
            r = self.trace_launch(fv, u, v, wi)
            return "" if r.ok[0] else self._fail_text(r)
        # no ray through the centre of the stop: follow the ray launched like the nearest chief ray that exists
        known = self._chief_known_below(fv, wi)
        g = self._launch_guess(fv, 0.0, 0.0)
        u0, v0 = (known[-1][1], known[-1][2]) if known else (float(g[0]), float(g[1]))
        r = self.trace_launch(fv, np.array([u0]), np.array([v0]), wi)
        if not r.ok[0]:
            return self._fail_text(r)
        k, x, y = self.chief_point(fv)
        if k == self.stop and x == 0.0 and y == 0.0:
            return f"{self.design.surfaces[self.stop].label()} (조리개) 의 중심을 지나는 광선을 찾지 못했습니다"
        return (f"{self.design.surfaces[k].label()} 의 점 ({x:.6g}, {y:.6g}) mm (파일이 정한 주광선이 지나는 점) 을 지나는 "
                "광선을 찾지 못했습니다")

    def asphere_radii(self) -> tuple[int, int]:
        """(surfaces whose shape goes on changing with the height: polynomial terms or a Q-type surface, how many
        of them have a radius in the file inside which the surface is the designed one)."""
        n = sum(1 for sf in self.sag if not sf.closed_form)
        m = sum(1 for sf, r in zip(self.sag, self._r_file) if not sf.closed_form and math.isfinite(r) and r > 0.0)
        return n, m

    def chief_reach(self, wl_index: Optional[int] = None, upto: Optional[float] = None) -> tuple[float, float]:
        """(largest field value whose chief ray reaches the image plane, its image height), searched from the axis
        up to ``upto`` (default: 89 degrees, or 1e3 times the entrance pupil distance for a finite object).
        (nan, nan) when not even the axial ray can be traced."""
        wi = self.primary if wl_index is None else wl_index

        def height(f: float) -> float:
            c = self.chief(np.array([f]), wi)
            return abs(float(c.y[0])) if c.ok[0] else math.nan

        y0 = height(0.0)
        if math.isnan(y0):
            return math.nan, math.nan
        hi = float(upto) if upto is not None else (1.5533 if self.infinite else 1.0e3 * abs(self.obj_dist + self.z_ep))
        lo, y_lo = 0.0, y0
        y = height(hi)
        if not math.isnan(y):
            return hi, y
        for _ in range(60):
            if hi - lo <= 1e-9 * max(1.0, hi):
                break
            mid = 0.5 * (lo + hi)
            y = height(mid)
            if math.isnan(y):
                hi = mid
            else:
                lo, y_lo = mid, y
        return lo, y_lo

    def chief_reach_text(self, wl_index: Optional[int] = None) -> str:
        """Sentence for messages: how far the chief rays can be traced and where they are lost beyond that."""
        wi = self.primary if wl_index is None else wl_index
        f, y = self.chief_reach(wi)
        if math.isnan(f):
            why = self.chief_failure(0.0, wi)
            return "축 위의 광선도 추적되지 않습니다" + (f": {why}." if why else ".")
        why = self.chief_failure(f + max(4e-9 * max(1.0, f), 1e-9), wi)
        size = f"화각 {math.degrees(f):.2f}도" if self.infinite else f"물체 높이 {f:.6g} mm"
        # the image height need not grow up to the last chief ray: say the largest one that is reached
        c = self.chief(np.linspace(0.0, f, 65), wi)
        ys = np.abs(c.y[c.ok])
        top = max(y, float(ys.max())) if ys.size else y
        return (f"주광선은 {size} 까지만 추적됩니다 (닿는 가장 큰 상 높이 {top:.5g} mm)"
                + (f": 그 바깥에서는 {why}." if why else "."))

    def field_limit(self) -> float:
        """Largest field value used when searching by image height."""
        return 1.5533 if self.infinite else 1.0e6          # 89 degrees

    def field_for_height(self, heights, limit: Optional[float] = None, wl_index: Optional[int] = None,
                         defns=None) -> np.ndarray:
        """Field values whose real chief ray lands at the given image heights [mm] (primary wavelength).

        Newton iteration on the field, kept inside the interval between the largest field known to land below
        the height and the smallest field known to land above it or to have no chief ray (the interval is halved
        where a Newton step would leave it), so the search does not stop when a trial field cannot be traced.
        Not a number where the chief rays end before the height is reached (``chief_reach`` tells how far they
        go)."""
        h = np.abs(np.array(heights, dtype=float, ndmin=1))
        wi = self.primary if wl_index is None else wl_index
        if self.infinite:
            guess = np.arctan(h / abs(self.efl))
            cap = 1.5533
        else:
            guess = h / abs(self.paraxial()["magnification"])
            cap = math.inf
        if limit is not None:
            cap = min(cap, limit)
        out = np.full(h.shape, np.nan)
        for i in range(h.size):
            out[i] = self._field_for_one_height(float(h[i]), float(guess[i]), cap, wi,
                                                None if defns is None else defns[i])
        return out

    def _field_for_one_height(self, hv: float, guess: float, cap: float, wi: int, defn=None) -> float:
        if hv == 0.0:
            return 0.0
        if not math.isfinite(hv):
            return math.nan
        tol = 1e-11 * max(1.0, hv)

        def height(f: float) -> float:
            c = self.chief(np.array([f]), wi, defn=defn)
            return abs(float(c.y[0])) if c.ok[0] else math.nan

        unit = 0.05 if self.infinite else (guess if math.isfinite(guess) and guess > 0.0 else 1.0)
        f = min(guess, cap) if math.isfinite(guess) and guess > 0.0 else min(unit, cap)
        lo, hi = 0.0, math.inf              # the height is reached between these fields
        hi_dead = False                     # the field ``hi`` has no chief ray (the chief rays end below it)
        best_res, best_f = math.inf, math.nan
        for _ in range(120):
            y = height(f)
            newton = math.nan
            if math.isnan(y):
                if f < hi:
                    hi, hi_dead = f, True
            else:
                res = y - hv
                if abs(res) < best_res:
                    best_res, best_f = abs(res), f
                if abs(res) < tol:
                    return f
                if res < 0.0:
                    lo = max(lo, f)
                elif f < hi:
                    hi, hi_dead = f, False
                df = max(1e-6 * max(f, 1e-3), 1e-9)
                y1 = height(f + df)
                if math.isnan(y1):
                    if f + df < hi:
                        hi, hi_dead = f + df, True            # the chief rays end just above this field
                elif y1 != y:
                    newton = f - res * df / (y1 - y)
            if math.isinf(hi):                                # nothing above the height known yet: move outwards
                far = f + 0.5 * max(f, unit)
                nxt = min(newton if lo < newton <= far else far, cap)
                if not nxt > lo:
                    break                                     # the largest field allowed still lands below
            else:
                if hi - lo <= (1e-9 if hi_dead else 1e-14) * max(1.0, hi):
                    break
                # while the upper end is only 'no chief ray there', a long step could pass the height and land where
                # the lens is no longer the designed one: such a step stays in the lower half
                mid = 0.5 * (lo + hi)
                nxt = newton if lo < newton < (mid if hi_dead else hi) else mid
                if not lo < nxt < hi:
                    break
            f = nxt
        # the iteration can stall at the noise of the ray aiming just above the tolerance: that field is the answer
        return best_f if best_res < 1e-8 * max(1.0, hv) else math.nan

    def pupil_map_at(self, fv: float):
        """Vignetting map (d, M) of the pupil at a field value (linear interpolation between the fields of the
        file; identity if the file has no vignetting factors or they were converted to apertures)."""
        f = self.design.fields
        ident = (np.zeros(2), np.eye(2))
        if self.ep_frame or self.design.vignetting_converted or not f.has_vignetting():
            return ident
        vals = self.field_values()
        order = np.argsort(vals)
        ds = np.array([f.pupil_map(i)[0] for i in order], dtype=float)
        ms = np.array([f.pupil_map(i)[1] for i in order], dtype=float)
        x = vals[order]
        d = np.array([np.interp(fv, x, ds[:, k]) for k in range(2)])
        m = np.array([[np.interp(fv, x, ms[:, r, c]) for c in range(2)] for r in range(2)])
        return d, m

    # ------------------------------------------------------------------ bundles
    # ------------------------------------------------------------------ the pupil seen from an image point
    def reverse_model(self) -> "OpticalModel":
        """The same lens traced from the image side: surfaces in reverse order, the image plane as the object.
        Used to look at the pupil from a point of the image (relative illumination)."""
        if getattr(self, "_reverse", None) is None:
            self._reverse = OpticalModel(reversed_design(self.design, self.r_stop), wavelengths_um=self.wl,
                                         far_launch=False)
        return self._reverse

    def image_solid_angle(self, h: float, wl_index: Optional[int] = None, n_grid: int = 64,
                          box: Optional[tuple[float, float, float]] = None) -> dict:
        """Projected solid angle of the pupil seen from the image point at height ``h`` [mm].

        Rays are sent from the image point backwards through the lens on a uniform grid of direction cosines
        (``n_grid`` cells across the box that contains the stop); a direction counts when its ray passes the stop
        and every clear aperture and can be traced out of the first surface.  The result is the area of those
        directions (edge cells by their transmitted fraction).  For a scene of uniform radiance the image
        irradiance is proportional to it (no approximation by the aberrations of the lens).

        ``box = (max |L|, min M, max M)``: range of the direction cosines of the rays that arrive at the image
        point (from a forward bundle; the directions seen from the image point with the lens turned by 180 deg
        are the same).  Without it the range is found by aiming rays from the image point at rings of the stop.

        Returns ``{"omega", "n_cells", "untraceable_probe_rays"}``.
        """
        wi = self.primary if wl_index is None else int(wl_index)
        rev = self.reverse_model()
        h = abs(float(h))
        lost = 0
        if box is None:
            # box of the stop in direction cosines: rays aimed at rings of the stop
            phi = np.linspace(0.0, 2.0 * math.pi, 32, endpoint=False)
            rings = np.array([1.0, 0.95, 0.85, 0.0])
            px = np.outer(rings, np.cos(phi)).ravel() * rev.r_stop
            py = np.outer(rings, np.sin(phi)).ravel() * rev.r_stop
            u, v, sol = rev.aim_stop(h, px, py, wi)
            if sol.sum() < 8:
                raise RayTraceError(f"상점(높이 {h:.4g} mm)에서 조리개를 지나는 광선을 찾지 못했습니다.")
            nn = 1.0 / np.sqrt(1.0 + u[sol] ** 2 + v[sol] ** 2)
            dl, dm = u[sol] * nn, v[sol] * nn
            ax, lo, hi = float(np.max(np.abs(dl))), float(dm.min()), float(dm.max())
            lost = int((~sol).sum())
        else:
            ax, lo, hi = (float(a) for a in box)
        pad_x, pad_y = 0.06 * 2 * ax, 0.06 * (hi - lo)
        ax, lo, hi = ax + pad_x, lo - pad_y, hi + pad_y
        n = int(n_grid)
        cx, cy = 2.0 * ax / n, (hi - lo) / n
        gl = -ax + (np.arange(n) + 0.5) * cx
        gm = lo + (np.arange(n) + 0.5) * cy
        ll, mm = np.meshgrid(gl, gm)
        ll, mm = ll.ravel(), mm.ravel()
        e = 1e-5 * max(2 * ax, hi - lo)
        j = ll.size
        l5 = np.concatenate([ll, ll + e, ll - e, ll, ll])
        m5 = np.concatenate([mm, mm, mm, mm + e, mm - e])
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            n5 = np.sqrt(1.0 - l5 * l5 - m5 * m5)
            r = rev.trace_launch(h, l5 / n5, m5 / n5, wi, record=True)
            sl = [slice(k * j, (k + 1) * j) for k in range(5)]

            def dd(a):
                return (a[..., sl[1]] - a[..., sl[2]]) / (2 * e), (a[..., sl[3]] - a[..., sl[4]]) / (2 * e)

            margins = [1.0 - np.hypot(r.stop_x, r.stop_y) / rev.r_stop]
            em = rev.edge_margins(r.heights)
            margins.extend(em[q] for q in range(em.shape[0]))
            fd_ok = r.ok[sl[1]] & r.ok[sl[2]] & r.ok[sl[3]] & r.ok[sl[4]]
            cover = rev._coverage(margins, sl, dd, lambda gu, gv: (gu, gv), cx, cy, fd_ok)
            cover = np.where(r.ok[sl[0]], cover, 0.0)
        return {"omega": float(cover.sum() * cx * cy), "n_cells": int((cover > 0).sum()),
                "untraceable_probe_rays": lost}

    def _sphere(self, r: TraceResult, yc: float, radius: float, z_plane: float):
        """Reference-sphere normals for rays given on the plane ``z_plane``.

        The sphere is centred on (0, yc, z_plane) with (signed) radius ``radius``: positive = pupil in front of
        the image.  Returns the direction cosines (sx, sy, sz) of the normals (from the point where the ray
        pierces the sphere towards the centre)."""
        dx = r.x
        dy = r.y - yc
        b = r.L * dx + r.M * dy
        cc = dx * dx + dy * dy - radius * radius
        disc = b * b - cc
        sgn = 1.0 if radius >= 0 else -1.0
        tau = -b - sgn * np.sqrt(np.where(disc > 0, disc, np.nan))
        qx = r.x + tau * r.L
        qy = r.y + tau * r.M
        qz = z_plane + tau * r.N
        vx, vy, vz = -qx, yc - qy, z_plane - qz
        vn = sgn / np.sqrt(vx * vx + vy * vy + vz * vz)
        return vx * vn, vy * vn, vz * vn

    def _chief_data(self, fv: float, wi: int):
        """(u, v, y, M, N, opl) of the chief ray of a field at the image plane."""
        uc, vc, okc = self.chief_launch(np.array([fv]), wi)
        if not okc[0]:
            raise RayTraceError(f"주광선을 찾지 못했습니다 (화각 값 {fv:.6g}).")
        ch = self.trace_launch(fv, uc, vc, wi)
        if not ch.ok[0]:
            raise RayTraceError(f"주광선이 상면에 닿지 않습니다 (화각 값 {fv:.6g}, 면 {int(ch.fail_surface[0])}).")
        return float(uc[0]), float(vc[0]), float(ch.y[0]), float(ch.M[0]), float(ch.N[0]), float(ch.opl[0])

    def _five(self, fv: float, wi: int, u: np.ndarray, v: np.ndarray, h: float):
        """Trace the rays (u, v) and their four neighbours at +-h; returns the trace result (5 J rays), the
        energy weight of the centre rays, the slices of the five sets and a derivative helper."""
        j = u.size
        uu = np.concatenate([u, u + h, u - h, u, u])
        vv = np.concatenate([v, v, v, v + h, v - h])
        lx = self.launch(fv, uu, vv)
        r = self.trace(*lx[:6], wi, opl=lx[6], record=True)
        sl = [slice(k * j, (k + 1) * j) for k in range(5)]

        def dd(a):
            return (a[..., sl[1]] - a[..., sl[2]]) / (2 * h), (a[..., sl[3]] - a[..., sl[4]]) / (2 * h)

        return r, lx[7][sl[0]], sl, dd

    def _coverage(self, margins: list[np.ndarray], sl, dd, grad, cell_x: float, cell_y: float, usable: np.ndarray):
        """Transmitted fraction of every cell from the margins of the clipping edges (straight-edge approximation
        inside the cell).  ``grad(gu, gv)`` turns derivatives w.r.t. the launch parameters into the gradient in
        the coordinates of the grid."""
        cover = np.ones(margins[0][sl[0]].shape)
        for g in margins:
            g0 = g[sl[0]]
            gu, gv = dd(g)
            gx, gy = grad(gu, gv)
            gn = np.hypot(gx, gy)
            fine = usable & np.isfinite(gn) & (gn > 0)
            gn1 = np.where(fine, gn, 1.0)
            dist = np.where(fine, g0 / gn1, np.where(g0 > 0, np.inf, -np.inf))
            a = np.where(fine, cell_x * np.abs(gx) / gn1, cell_x)
            b = np.where(fine, cell_y * np.abs(gy) / gn1, cell_y)
            cover = np.minimum(cover, edge_coverage(dist, a, b))
        return cover

    def stop_bundle(self, fv: float, wl_index: Optional[int] = None, n_pupil: int = 64) -> StopBundle:
        """Ray bundle on a uniform grid of stop coordinates (see ``StopBundle``).

        Every cell of an n x n grid over the stop that can touch the stop disc gets its ray (ray aiming), the
        transmitted fraction of the cell, the Jacobian of the reference-sphere normals (projected solid angle per
        unit stop area) and the energy density.  The reference sphere is centred on the chief-ray image point and
        passes through the chief ray at the paraxial exit pupil."""
        wi = self.primary if wl_index is None else int(wl_index)
        fv = float(fv)
        if not math.isfinite(self.z_xp):
            raise DesignError("출사동공이 무한대에 있습니다(상 쪽 텔레센트릭). 이 프로그램이 다루지 않는 경우입니다.")
        if self.ep_frame:
            return self._ep_bundle(fv, wi, n_pupil)
        _, _, yc, mc, nc, opl_c = self._chief_data(fv, wi)
        radius = (self.z_image - self.z_xp) / nc
        radius = math.copysign(min(max(abs(radius), 1e-9), 1.0e7), radius if radius != 0 else 1.0)
        d_map, m_map = self.pupil_map_at(fv)
        n = int(n_pupil)
        dp = 2.0 / n
        g = -1.0 + (np.arange(n) + 0.5) * dp
        px, py = np.meshgrid(g, g)
        px, py = px.ravel(), py.ravel()
        rho = np.hypot(px, py)
        keep = rho < 1.0 + dp / math.sqrt(2.0)
        px, py, rho = px[keep], py[keep], rho[keep]
        sxp = (d_map[0] + m_map[0, 0] * px + m_map[0, 1] * py) * self.r_stop
        syp = (d_map[1] + m_map[1, 0] * px + m_map[1, 1] * py) * self.r_stop
        u, v, solved, blocked = self.aim_stop_detail(fv, sxp, syp, wi)
        h = 1e-5 * self._launch_scale()
        r, wgt, sl, dd = self._five(fv, wi, u, v, h)
        m_inv = np.linalg.inv(m_map)
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            sx, sy, _ = self._sphere(r, yc, radius, self.z_image)
            qx = r.stop_x / self.r_stop - d_map[0]
            qy = r.stop_y / self.r_stop - d_map[1]
            pnx = m_inv[0, 0] * qx + m_inv[0, 1] * qy            # nominal pupil coordinates of all 5 J rays
            pny = m_inv[1, 0] * qx + m_inv[1, 1] * qy
            pxu, pxv = dd(pnx)
            pyu, pyv = dd(pny)
            det_p = pxu * pyv - pxv * pyu                         # d(pupil coordinates) / d(launch parameters)

            def grad(gu, gv):                                     # gradient w.r.t. the pupil coordinates
                return (gu * pyv - gv * pyu) / det_p, (-gu * pxv + gv * pxu) / det_p

            sxu, sxv = dd(sx)
            syu, syv = dd(sy)
            jac = np.abs((sxu * syv - sxv * syu) / det_p)
            lu, lv = dd(r.L)
            mu, mv = dd(r.M)
            jac_dir = np.abs((lu * mv - lv * mu) / det_p)
            fd_ok = r.ok[sl[1]] & r.ok[sl[2]] & r.ok[sl[3]] & r.ok[sl[4]]
            ok0 = solved & r.ok[sl[0]] & fd_ok & np.isfinite(jac) & np.isfinite(det_p) & (det_p != 0)
            margins = [1.0 - np.hypot(pnx, pny), 1.0 - np.hypot(r.stop_x, r.stop_y) / self.r_stop]
            em = self.edge_margins(r.heights)
            margins.extend(em[q] for q in range(em.shape[0]))
            cover = self._coverage(margins, sl, dd, grad, dp, dp, fd_ok)
            cover = np.where(ok0, cover, 0.0)
            centre_in = ok0 & (np.min([g[sl[0]] for g in margins], axis=0) >= 0.0)
            e_dens = np.where(ok0, wgt / np.abs(det_p), 0.0)
            jac = np.where(ok0, jac, 0.0)
            c0 = sl[0]
            jac_dir = np.where(ok0 & np.isfinite(jac_dir), jac_dir, 0.0)
            opd = np.where(ok0, r.opl[c0] - r.L[c0] * r.x[c0] - r.M[c0] * (r.y[c0] - yc) - opl_c, 0.0)
            # how far out every ray crosses the surfaces, in units of the radius inside which a surface is the
            # designed one (a Q-type surface: its normalisation radius): beyond 1 the ray passes a zone that the
            # design program never used.  Only radii that the file gives count here: the end of the base conic is
            # no such radius (no ray can meet a surface beyond it, so it would hide a surface without a radius)
            limit = np.array(self._r_file, dtype=float)
            known = np.flatnonzero(np.isfinite(limit) & (limit > 0.0))
            reach = np.zeros(px.shape)
            reach_surface = np.full(px.shape, -1, dtype=int)
            if known.size:
                rel = r.heights[known][:, c0] / limit[known][:, None]
                rel = np.where(np.isfinite(rel) & ok0[None, :], rel, 0.0)
                top = np.argmax(rel, axis=0)
                reach = rel[top, np.arange(px.size)]
                reach_surface = np.where(reach > 0.0, known[top], -1)
        inside = rho < 1.0 - dp
        return StopBundle(fv=fv, wl_index=wi, wavelength_um=float(self.wl[wi]), n=n, px=px, py=py, cover=cover,
                          centre_in=centre_in, jac=jac, jac_dir=jac_dir, e_dens=e_dens, opd=opd,
                          x=np.where(ok0, r.x[c0], 0.0), y=np.where(ok0, r.y[c0], yc),
                          L=np.where(ok0, r.L[c0], 0.0), M=np.where(ok0, r.M[c0], mc), N=np.where(ok0, r.N[c0], nc),
                          chief_y=yc, chief_M=mc, chief_N=nc, n_unaimed=int(np.sum(inside & ~solved & ~blocked)),
                          n_untraceable=int(np.sum(inside & ((solved & ~(r.ok[c0] & fd_ok)) | blocked))),
                          reach=reach, reach_surface=reach_surface)

    def _ep_bundle(self, fv: float, wi: int, n_pupil: int) -> StopBundle:
        """``stop_bundle`` of the entrance-pupil frame: a uniform grid over the vignetted entrance pupil around the
        chief ray (the design program's pupil); every ray is launched directly, no ray aiming.  Grid coordinates are
        in units of the entrance pupil radius, relative to the chief ray.  The stop (if the file gives it a radius)
        and the clear apertures block what passes outside them."""
        _, _, yc, mc, nc, opl_c = self._chief_data(fv, wi)
        uc, vc, _ = self.chief_launch(np.array([fv]), wi)
        uc, vc = float(uc[0]), float(vc[0])
        radius = (self.z_image - self.z_xp) / nc
        radius = math.copysign(min(max(abs(radius), 1e-9), 1.0e7), radius if radius != 0 else 1.0)
        axes = self.ep_half_axes_at(fv)
        n = int(n_pupil)
        ext = max(max(axes), 1e-6)
        dp = 2.0 * ext / n
        g = -ext + (np.arange(n) + 0.5) * dp
        px, py = np.meshgrid(g, g)
        px, py = px.ravel(), py.ravel()
        grow = dp / math.sqrt(2.0)                            # cells that can touch the pupil
        keep = self.ep_rho(px, py, tuple(max(a, 0.0) + grow for a in axes)) < 1.0
        px, py = px[keep], py[keep]
        a = self.r_ep * self.ep_scale                         # launch parameters per unit grid coordinate
        u = uc + a * px
        v = vc + a * py
        h = 1e-5 * self._launch_scale()
        r, wgt, sl, dd = self._five(fv, wi, u, v, h)
        j = u.size
        uu = np.concatenate([u, u + h, u - h, u, u])
        vv = np.concatenate([v, v, v, v + h, v - h])
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            sx, sy, _ = self._sphere(r, yc, radius, self.z_image)

            def grad(gu, gv):                                     # gradient w.r.t. the grid coordinates
                return gu * a, gv * a

            sxu, sxv = dd(sx)
            syu, syv = dd(sy)
            jac = np.abs(sxu * syv - sxv * syu) * a * a
            lu, lv = dd(r.L)
            mu, mv = dd(r.M)
            jac_dir = np.abs(lu * mv - lv * mu) * a * a
            fd_ok = r.ok[sl[1]] & r.ok[sl[2]] & r.ok[sl[3]] & r.ok[sl[4]]
            ok0 = r.ok[sl[0]] & fd_ok & np.isfinite(jac)
            margins = [1.0 - self.ep_rho((uu - uc) / a, (vv - vc) / a, axes)]
            if self.stop_clips:
                margins.append(1.0 - np.hypot(r.stop_x, r.stop_y) / self.r_stop)
            em = self.edge_margins(r.heights)
            margins.extend(em[q] for q in range(em.shape[0]))
            cover = self._coverage(margins, sl, dd, grad, dp, dp, fd_ok)
            cover = np.where(ok0, cover, 0.0)
            centre_in = ok0 & (np.min([m[sl[0]] for m in margins], axis=0) >= 0.0)
            e_dens = np.where(ok0, wgt * a * a, 0.0)
            jac = np.where(ok0, jac, 0.0)
            c0 = sl[0]
            jac_dir = np.where(ok0 & np.isfinite(jac_dir), jac_dir, 0.0)
            opd = np.where(ok0, r.opl[c0] - r.L[c0] * r.x[c0] - r.M[c0] * (r.y[c0] - yc) - opl_c, 0.0)
            limit = np.array(self._r_file, dtype=float)
            known = np.flatnonzero(np.isfinite(limit) & (limit > 0.0))
            reach = np.zeros(j)
            reach_surface = np.full(j, -1, dtype=int)
            if known.size:
                rel = r.heights[known][:, c0] / limit[known][:, None]
                rel = np.where(np.isfinite(rel) & ok0[None, :], rel, 0.0)
                top = np.argmax(rel, axis=0)
                reach = rel[top, np.arange(j)]
                reach_surface = np.where(reach > 0.0, known[top], -1)
        # cells well inside the vignetted pupil: their rays should exist
        inside = self.ep_rho(px, py, tuple(a_ - dp for a_ in axes)) < 1.0
        return StopBundle(fv=fv, wl_index=wi, wavelength_um=float(self.wl[wi]), n=n, px=px, py=py, cover=cover,
                          centre_in=centre_in, jac=jac, jac_dir=jac_dir, e_dens=e_dens, opd=opd,
                          x=np.where(ok0, r.x[c0], 0.0), y=np.where(ok0, r.y[c0], yc),
                          L=np.where(ok0, r.L[c0], 0.0), M=np.where(ok0, r.M[c0], mc), N=np.where(ok0, r.N[c0], nc),
                          chief_y=yc, chief_M=mc, chief_N=nc, n_unaimed=0,
                          n_untraceable=int(np.sum(inside & ~(r.ok[c0] & fd_ok))),
                          reach=reach, reach_surface=reach_surface, cell_size=dp, inside=inside)

    def bundle(self, fv: float, wl_index: Optional[int] = None, n_pupil: int = 64) -> Bundle:
        """Ray bundle on a uniform grid of image-space ray direction cosines (see ``Bundle``).

        ``n_pupil`` cells span the box that contains the directions of all rays through the stop.  Every cell
        gets the ray that leaves in its direction (2-D Newton ray aiming on the launch parameters), the
        transmitted fraction of the cell (stop edge, clear apertures and obscurations) and the energy density.
        """
        wi = self.primary if wl_index is None else int(wl_index)
        fv = float(fv)
        if self.ep_frame:
            raise DesignError("FFT 방식 MTF 는 입사동공에서 광선 다발을 정하는 설계 파일 (CODE V 파일) 에서는 아직 쓸 수 없습니다. "
                              "기본 방식 (direct) 을 써 주세요.")
        uc, vc, yc, mc, nc, opl_c = self._chief_data(fv, wi)
        h = 1e-5 * self._launch_scale()
        d_map, m_map = self.pupil_map_at(fv)
        m_inv = np.linalg.inv(m_map)

        def fun(u, v, idx):
            r = self.trace_launch(fv, u, v, wi)
            return r.L, r.M - mc, r.ok

        # ---- linear map at the chief ray: launch parameters -> ray directions, and -> stop coordinates
        r5, _, s5, d5 = self._five(fv, wi, np.array([uc]), np.array([vc]), h)
        if not r5.ok.all():
            raise RayTraceError(f"주광선 둘레의 광선을 추적하지 못했습니다 (화각 값 {fv:.6g}).")
        t_u = np.array([[d5(r5.L)[0][0], d5(r5.L)[1][0]], [d5(r5.M)[0][0], d5(r5.M)[1][0]]])
        p_u = np.array([[d5(r5.stop_x)[0][0], d5(r5.stop_x)[1][0]],
                        [d5(r5.stop_y)[0][0], d5(r5.stop_y)[1][0]]]) / self.r_stop
        u_t = np.linalg.inv(t_u)
        t_p = t_u @ np.linalg.inv(p_u)                        # ray direction per unit stop coordinate
        # ---- box of the pupil in ray directions: rays on rings of the (vignetted) stop.  The extreme
        #      directions can belong to rays inside the rim, so inner rings are sampled as well.
        phi = np.linspace(0.0, 2.0 * math.pi, 48, endpoint=False)
        rings = np.array([1.0, 0.97, 0.94, 0.9, 0.8])
        circ = np.stack([np.outer(rings, np.cos(phi)).ravel(), np.outer(rings, np.sin(phi)).ravel()])
        pts = d_map[:, None] + m_map @ circ
        ur, vr, solr = self.aim_stop(fv, pts[0] * self.r_stop, pts[1] * self.r_stop, wi)
        rr = self.trace_launch(fv, ur, vr, wi)
        okr = solr & rr.ok
        lin = t_p @ pts[:, :phi.size]
        few = okr[:phi.size].sum() < phi.size // 2
        tx_all = np.concatenate([rr.L[okr], lin[0] if few else []])
        ty_all = np.concatenate([rr.M[okr] - mc, lin[1] if few else []])
        ax = float(np.max(np.abs(tx_all)))
        y_lo, y_hi = float(np.min(ty_all)), float(np.max(ty_all))
        n = int(n_pupil)
        ds_x = 2.0 * ax / n
        ds_y = (y_hi - y_lo) / n
        gx = -ax + (np.arange(n) + 0.5) * ds_x
        gy = y_lo + (np.arange(n) + 0.5) * ds_y
        ix, iy = np.meshgrid(np.arange(n), np.arange(n))
        ix, iy = ix.ravel(), iy.ravel()
        tx, ty = gx[ix], gy[iy]
        # ---- cells worth tracing: nominal pupil radius (linear estimate) below 1.3
        p_lin = np.linalg.inv(t_p) @ np.stack([tx, ty])
        p_nom = m_inv @ (p_lin - d_map[:, None])
        rho_lin = np.hypot(p_nom[0], p_nom[1])
        keep = rho_lin < 1.3
        ix, iy, tx, ty, rho_lin = ix[keep], iy[keep], tx[keep], ty[keep], rho_lin[keep]
        u0 = uc + u_t[0, 0] * tx + u_t[0, 1] * ty
        v0 = vc + u_t[1, 0] * tx + u_t[1, 1] * ty
        slack = _REACH_SLACK * self._launch_scale()
        s0, near = self._first_reach(fun, uc, vc, u0 - uc, v0 - vc, tx, ty)      # from the chief ray outwards
        u, v = uc + s0 * (u0 - uc), vc + s0 * (v0 - vc)
        solved = np.zeros(tx.size, dtype=bool)
        gone = np.zeros(tx.size, dtype=bool)
        kk = np.nonzero(near)[0]
        if kk.size:
            lim = _REACH_KEEP * s0[kk] * np.hypot(u0[kk] - uc, v0[kk] - vc) + slack
            u[kk], v[kk], solved[kk], gone[kk] = self._solve(fun, u[kk], v[kk], tx[kk], ty[kk], h, _AIM_TOL_DIR,
                                                             reach=lim)
        retry = ~solved & (rho_lin < 1.02)                    # cells well outside the pupil are simply dark
        if retry.any():                                       # second try: walk out from the chief ray
            idx = np.nonzero(retry)[0]
            gone[idx] = False
            prev_u, prev_v, prev_s = np.full(idx.size, uc), np.full(idx.size, vc), 0.0
            alive = np.ones(idx.size, dtype=bool)
            for sc in (0.25, 0.5, 0.75, 0.9, 1.0):
                sub = np.nonzero(alive)[0]
                if prev_s > 0:                                # from the ray of the step before (see aim_stop_detail)
                    ug, vg = prev_u[sub], prev_v[sub]
                    lim = _WALK_KEEP * (sc - prev_s) / prev_s * np.hypot(ug - uc, vg - vc) + slack
                else:
                    ug = uc + sc * (u0[idx][sub] - uc)
                    vg = vc + sc * (v0[idx][sub] - vc)
                    lim = _WALK_KEEP * sc * np.hypot(u0[idx][sub] - uc, v0[idx][sub] - vc) + slack
                a, b, ss, dd_ = self._solve(fun, ug, vg, sc * tx[idx][sub], sc * ty[idx][sub], h, _AIM_TOL_DIR,
                                            max_iter=4 * _AIM_MAX, reach=lim)
                prev_u[sub], prev_v[sub] = a, b
                alive[sub[~ss]] = False
                gone[idx[sub[dd_]]] = True                    # no ray exists in that direction
                prev_s = sc
                if not alive.any():
                    break
            u[idx[alive]], v[idx[alive]] = prev_u[alive], prev_v[alive]
            solved[idx[alive]] = True
        # ---- final evaluation with central differences: Jacobians and margins
        r, wgt, sl, dd = self._five(fv, wi, u, v, h)
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            sxu, sxv = dd(r.L)
            syu, syv = dd(r.M)
            det = sxu * syv - sxv * syu                       # d(ray direction) / d(launch parameters)

            def grad(gu, gv):                                 # gradient w.r.t. the ray direction
                return (gu * syv - gv * syu) / det, (-gu * sxv + gv * sxu) / det

            c0 = sl[0]
            fd_ok = r.ok[sl[1]] & r.ok[sl[2]] & r.ok[sl[3]] & r.ok[sl[4]]
            ok0 = solved & r.ok[c0] & np.isfinite(r.opl[c0]) & np.isfinite(det) & (det != 0)
            qx = r.stop_x / self.r_stop - d_map[0]
            qy = r.stop_y / self.r_stop - d_map[1]
            margins = [1.0 - np.hypot(m_inv[0, 0] * qx + m_inv[0, 1] * qy, m_inv[1, 0] * qx + m_inv[1, 1] * qy),
                       1.0 - np.hypot(r.stop_x, r.stop_y) / self.r_stop]
            em = self.edge_margins(r.heights)
            margins.extend(em[q] for q in range(em.shape[0]))
            cover = np.where(ok0, self._coverage(margins, sl, dd, grad, ds_x, ds_y, fd_ok), 0.0)
            dens = np.where(ok0, wgt / np.abs(det), 0.0)
            opd = r.opl[c0] - r.L[c0] * r.x[c0] - r.M[c0] * (r.y[c0] - yc) - opl_c
        inside = rho_lin < 0.98
        return Bundle(fv=fv, wl_index=wi, wavelength_um=float(self.wl[wi]), n=n, ix=ix, iy=iy, ds_x=ds_x, ds_y=ds_y,
                      cover=cover, dens=dens, opd=np.where(ok0, opd, 0.0), sx=np.where(ok0, r.L[c0], 0.0),
                      sy=np.where(ok0, r.M[c0], mc), sz=np.where(ok0, r.N[c0], nc), chief_y=yc, chief_M=mc,
                      chief_N=nc, n_unsolved=int(np.sum(inside & ~solved & ~gone)),
                      n_untraceable=int(np.sum(inside & ((solved & ~ok0) | (gone & ~solved)))))


def reversed_design(design: LensDesign, r_stop: float) -> LensDesign:
    """The lens as seen from the image side: surfaces in reverse order with mirrored shapes, the image plane of
    the design as (finite) object, the beam defined by the stop radius ``r_stop``.

    Design files often end with a plane in air that only marks the image (zero thickness, or a small negative
    one for a focus shift).  Such planes at the end do not bend rays; they are left out until the image plane
    lies behind the last surface that is kept."""
    src = design.surfaces
    last = len(src) - 1
    dist = src[last].thickness
    while not dist > 0 and last > 0 and _is_dummy_plane(src, last):
        last -= 1
        dist += src[last].thickness
    if not dist > 0:
        raise OutOfScopeError("상면", "마지막 면 안쪽(또는 면 위)에 있는 상면")
    out: list[Surface] = []
    for j in range(last, -1, -1):
        s = src[j]
        out.append(Surface(kind=s.kind, curvature=-s.curvature, conic=s.conic,
                           terms={p: -v for p, v in s.terms.items()}, norm_radius=s.norm_radius,
                           q_coeffs=[-v for v in s.q_coeffs], thickness=src[j - 1].thickness if j > 0 else 0.0,
                           material=src[j - 1].material if j > 0 else None,
                           semi_diameter=r_stop if s.is_stop else s.semi_diameter, clip=s.clip,
                           blocked=list(s.blocked), is_stop=s.is_stop, comment=s.comment, file_index=s.file_index))
    return LensDesign(name=design.name + " (reversed)", surfaces=out, object_distance=float(dist),
                      aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("object_height", [0.0], [0.0]),
                      wavelengths_um=list(design.wavelengths_um), wavelength_weights=list(design.wavelength_weights),
                      primary_index=design.primary_index, materials=design.materials)


def _file_radius(a: Surface, sf: SagFunction) -> float:
    """Radius inside which a surface is the designed one, as far as the file says: the normalisation radius of a
    Q-type surface, the clear semi-diameter the file gives for a polynomial asphere (inf: the file gives none, or
    the surface is a sphere or conic, which is the same surface at every height)."""
    if sf.closed_form:
        return math.inf
    if sf.kind in ("qcon", "qbfs"):
        return float(sf.rn)
    if a.semi_diameter is not None and a.semi_diameter > 0.0:
        return float(a.semi_diameter)
    return math.inf


def _design_radius(a: Surface, sf: SagFunction) -> float:
    """Radius inside which the ray search of a surface looks: the radius of the file (``_file_radius``), never
    beyond the domain of the base conic (inf: nothing is known, or the surface needs no search)."""
    if sf.closed_form:
        return math.inf
    return float(min(_file_radius(a, sf), sf.r_domain))


def _is_dummy_plane(surfaces: Sequence[Surface], j: int) -> bool:
    """Surface j is a plane with the same medium on both sides that is not the stop (rays pass it unchanged)."""
    s = surfaces[j]
    before = surfaces[j - 1].material if j > 0 else None
    return s.is_plane() and not s.is_stop and s.material == before and not s.blocked


def _take(a, idx):
    return a[idx] if np.ndim(a) else a


def _gap(sf: SagFunction, x, y, z0, L, M, N, tv):
    """Depth of rays behind a surface at the path lengths ``tv`` (rays x samples): negative = the ray is still in
    front of the surface there."""
    return z0[:, None] + N[:, None] * tv - sf.sag(np.hypot(x[:, None] + L[:, None] * tv, y[:, None] + M[:, None] * tv))


# ----------------------------------------------------------------------------------------------------------------
# vignetting factors -> clear apertures
# ----------------------------------------------------------------------------------------------------------------
def max_ray_heights(design: LensDesign, n_rim: int = 64,
                    tolerant: bool = False) -> tuple[np.ndarray, int, "OpticalModel"]:
    """Largest ray height on every surface for the rim (``n_rim`` points) and centre of the vignetted pupil of every
    field of the file at every wavelength (how default clear apertures are found); also the number of those rays
    that could not be traced and the optical model used.

    ``tolerant``: a field given as an image height that no chief ray reaches is left out (its rays count as not
    traced) instead of stopping.  For a lens that is still being put together: the caller checks the finished
    lens with ``model.field_values()``."""
    model = OpticalModel(design)
    fvs = model.field_values(strict=not tolerant)
    phi = np.linspace(0.0, 2.0 * math.pi, n_rim, endpoint=False)
    circle = np.stack([np.cos(phi), np.sin(phi)])
    hmax = np.zeros(model.S)
    lost = 0
    if model.ep_frame:
        a = model.r_ep * model.ep_scale
        for i, fv in enumerate(fvs):
            pts = model.ep_rim(model._ep_axes_file[i], n_rim)
            pts = np.concatenate([pts, np.zeros((2, 1))], axis=1)
            if not math.isfinite(fv):
                lost += pts.shape[1] * model.wl.size
                continue
            defn = model._cra_file[i] if model._cra_file[i] is not None else "stop"
            for wi in range(model.wl.size):
                uc, vc, okc = model.chief_launch(np.array([fv]), wi, defn)
                if not okc[0]:
                    lost += pts.shape[1]
                    continue
                r = model.trace_launch(fv, uc[0] + a * pts[0], vc[0] + a * pts[1], wi, record=True)
                lost += int((~r.ok).sum())
                if r.ok.any():
                    hmax = np.maximum(hmax, np.nanmax(r.heights[:, r.ok], axis=1))
        return hmax, lost, model
    for i, fv in enumerate(fvs):
        d, m = design.fields.pupil_map(i)
        pts = np.asarray(d, dtype=float)[:, None] + np.asarray(m, dtype=float) @ circle
        pts = np.concatenate([pts, np.asarray(d, dtype=float)[:, None]], axis=1)
        if not math.isfinite(fv):
            lost += pts.shape[1] * model.wl.size
            continue
        for wi in range(model.wl.size):
            u, v, sol = model.aim_stop(fv, pts[0] * model.r_stop, pts[1] * model.r_stop, wi)
            r = model.trace_launch(fv, u, v, wi, record=True)
            good = sol & r.ok
            lost += int((~good).sum())
            if good.any():
                hmax = np.maximum(hmax, np.nanmax(r.heights[:, good], axis=1))
    return hmax, lost, model


def convert_vignetting_to_apertures(design: LensDesign, n_rim: int = 64) -> list[str]:
    """Replace the vignetting factors of the file by clear semi-diameters (the standard conversion).

    The vignetted beam (rim of the compressed / shifted pupil) of every field of the file is traced at every
    wavelength; each surface without an aperture of its own gets the largest ray height as a clear semi-diameter.
    Surfaces that already have a clear aperture keep it.  The factors are then set to zero and
    ``design.vignetting_converted`` is set.  Returns the lines written to the import notes.
    """
    if not design.fields.has_vignetting():
        return []
    hmax, lost, model = max_ray_heights(design, n_rim)
    need = [j for j, s in enumerate(design.surfaces)
            if j != model.stop and not (s.clip and s.semi_diameter is not None)]
    if need and not any(hmax[j] > 0.0 for j in need):
        # nothing is changed: without a single ray the factors would only be dropped and the lens computed
        # with its full beam as if they had been converted
        raise RayTraceError("비네팅 계수를 유효 반지름으로 바꾸지 못했습니다: 계수로 줄인 광선 다발의 가장자리 광선이 하나도 "
                            f"상면까지 추적되지 않습니다 (광선 {lost}개). " + model.chief_reach_text())
    lines = []
    f = design.fields
    lines.append("비네팅 계수를 유효 반지름(광선을 막는 조리개)으로 바꿨습니다: 파일의 모든 화각에서 줄어든 광선 다발의 "
                 "가장자리 광선을 추적해, 각 면의 가장 큰 광선 높이를 그 면의 유효 반지름으로 정했습니다.")
    lines.append("원래 비네팅 계수 (화각 순서): "
                 + "; ".join(f"VDX {a:g} VDY {b:g} VCX {c:g} VCY {e:g} VAN {g:g}"
                             for a, b, c, e, g in zip(f.vdx, f.vdy, f.vcx, f.vcy, f.van)))
    changed = []
    for j, s in enumerate(design.surfaces):
        if j == model.stop:
            s.semi_diameter = model.r_stop
            s.clip = True
            continue
        if s.clip and s.semi_diameter is not None:
            if hmax[j] > s.semi_diameter * (1.0 + 1e-9):
                lines.append(f"{s.label()}: 파일의 유효 반지름 {s.semi_diameter:.6g} mm 가 비네팅 계수로 정한 광선 다발 "
                             f"({hmax[j]:.6g} mm) 보다 작습니다. 파일 값을 그대로 씁니다.")
            continue
        if not hmax[j] > 0.0:                                  # every ray passes the vertex here: no aperture
            continue
        s.semi_diameter = float(hmax[j])
        s.clip = True
        changed.append(f"{s.file_index if s.file_index is not None else j}: {hmax[j]:.5f}")
    lines.append("새로 정한 유효 반지름 [mm] (면 번호: 값): " + ", ".join(changed))
    if lost:
        lines.append(f"가장자리 광선 {lost}개는 추적하지 못해 뺐습니다.")
    n = f.count
    f.vdx, f.vdy, f.vcx, f.vcy, f.van = ([0.0] * n for _ in range(5))
    design.vignetting_converted = True
    design.apertures_from_vignetting = len(changed)
    for t in lines:
        design.notes.conversion(t)
    return lines
