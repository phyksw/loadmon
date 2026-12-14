# -*- coding: utf-8 -*-
"""Performance numbers of a lens design: first-order data and the table versus field.

Definitions (all stated again in the sheet that ``check.py`` prints)
------------------------------------------------------------------
* EFL, back focal length, pupils, paraxial F-number: 2 x 2 matrix optics at the primary wavelength.
* Working F-number: 1 / (2 sin(theta')) of the real marginal ray on axis.
* Total track: first surface vertex to the image plane; lens track: first surface that changes the medium to the
  image plane (differs when the first surface is a stop in air).
* Fields are given as RELATIVE IMAGE HEIGHT: real chief-ray image height divided by the one of the largest field
  of the file (primary wavelength).
* Distortion [%] = 100 (h - h_ref) / h_ref with h the real chief-ray height on the image plane of the file and
  h_ref = f_ref tan(field angle) (object at infinity) or f_ref x object height (finite object).  f_ref is the
  image height per tan(angle) of a real chief ray at a very small field on the SAME image plane (``image_plane``,
  default; equals the EFL only if the image plane is at the paraxial focus), or the paraxial EFL / magnification
  (``efl``).  The value used is printed.
* Relative illumination (``ri``) = projected solid angle of the pupil seen from the image point, divided by the
  on-axis value; wavelengths weighted.  Rays are traced BACKWARDS from the chief-ray image point (primary
  wavelength) on a uniform grid of direction cosines; a direction counts when its ray passes the stop and every
  clear aperture.  This is the image irradiance of a scene of uniform radiance, without approximation.
  Two more values are given as checks:  ``ri_forward_bundle``, the usual estimate from the ray bundle of the
  field point (area of the pupil in direction cosines of the normals of a reference sphere centred on the
  chief-ray image point, summed over a uniform grid of the stop), and, for an object at infinity,
  ``ri_object_side``: energy conservation from the object side, transmitted beam area x sin(angle) x f_ref^2
  / (h dh/dangle), normalised on axis (h = chief-ray height).  The three agree within a few 0.1 % for a well
  corrected field; they separate where the aberrations at the pupil edge are large or where rays stop existing
  just beyond the field edge.  (With unconverted vignetting factors only the forward-bundle value exists and is
  used as ``ri``.)
* Chief-ray angle: angle between the chief ray and the axis at the image plane.
* Lateral colour: chief-ray height of the shortest minus that of the longest wavelength.
* Diffraction MTF: the pupil function (transmitted fraction x sqrt(energy density) x exp(i k OPD)) is sampled on
  a uniform grid of image-space ray direction cosines and Fourier transformed (FFT with zero padding).  The OPD
  is that of the angular spectrum of the converging wave (path length to the image plane minus the projection
  of the ray intercept, relative to the chief ray), which equals the OPD on a reference sphere centred on the
  chief-ray image point in the limit of a distant sphere.  The line spread functions give the tangential (along the
  field direction) and sagittal MTF at any frequency.  Wavelengths are added as complex transfer functions with
  their weights and their chief-ray positions (lateral colour lowers the tangential MTF).  A focus shift dz moves
  the image plane along the axis; the evaluation point follows the chief ray.
* RMS spot radius: geometric, energy weighted, all wavelengths, about the common centroid.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional, Sequence

import numpy as np

from .model import DesignError, LensDesign, RayTraceError, attach_notes
from .trace import Bundle, OpticalModel, StopBundle

DEFAULT_REL_FIELDS = (0.0, 0.3, 0.5, 0.7, 0.9, 1.0)
#: sum of the image samples of the direct sum over the energy of the bundle above which the MTF is not trusted
OTF_ENERGY_TOLERANCE = 1.02
DEFAULT_FREQS = (50.0, 100.0, 200.0)


# ----------------------------------------------------------------------------------------------------------------
# transfer function of one bundle
# ----------------------------------------------------------------------------------------------------------------
def pupil_grid(b: Bundle, dz: float = 0.0) -> np.ndarray:
    """Complex pupil function on the n x n grid of direction cosines (rows = y, columns = x).

    ``dz``: axial shift of the image plane [mm]; the evaluation point follows the chief ray."""
    k = 2.0 * math.pi / (b.wavelength_um * 1e-3)
    w = b.opd
    if dz:
        w = w + (b.sy * (b.chief_M / b.chief_N) + b.sz - 1.0 / b.chief_N) * dz
    p = np.zeros((b.n, b.n), dtype=complex)
    p[b.iy, b.ix] = b.cover * np.sqrt(b.dens) * np.exp(1j * k * w)
    return p


def bundle_otf(b: Bundle, freqs: Sequence[float], dz: float = 0.0, pad: int = 4) -> tuple[np.ndarray, np.ndarray]:
    """Complex optical transfer function (tangential, sagittal) of one bundle at ``freqs`` [cycles/mm], about the
    chief-ray point of this wavelength, normalised to 1 at zero frequency.

    The transfer function is the autocorrelation of the pupil function.  It is taken from the FFT of the pupil grid
    (line spread function = sum of the power spectra of the pupil rows / columns) and evaluated at the wanted
    frequencies by the Fourier sum of the line spread function.  Edge cells enter with their transmitted fraction
    f as amplitude, which is exact for every shift except zero (there a cell overlaps itself: f, not f^2); the
    zero-shift value is therefore set to the true pupil energy.  Without that the MTF would be high by about
    1 / (cells across the pupil).
    """
    p = pupil_grid(b, dz)
    lam = b.wavelength_um * 1e-3
    m = int(pad) * b.n
    nu = np.asarray(freqs, dtype=float)
    q = np.fft.fftfreq(m) * m                                   # signed sample index
    energy = float((b.cover * b.dens).sum())                    # true autocorrelation at zero shift
    out = []
    for axis, ds in ((0, b.ds_y), (1, b.ds_x)):
        g = np.fft.ifft(p, n=m, axis=axis)
        lsf = (g.real ** 2 + g.imag ** 2).sum(axis=1 - axis) * m    # line spread function; sum = sum |P|^2
        pitch = lam / (m * ds)                                  # its sample pitch [mm]
        if energy <= 0:
            out.append(np.full(nu.shape, np.nan, dtype=complex))
            continue
        lsf = lsf + (energy - lsf.sum()) / m                    # zero-shift correction (see docstring)
        out.append(np.exp(-2j * math.pi * np.outer(nu, q * pitch)) @ lsf / energy)
    return out[0], out[1]


def cells_across(b: StopBundle, sel: np.ndarray) -> tuple[float, float]:
    """Cells of the pupil grid that the rays ``sel`` span (x, y), counted with both end cells.  The rays of a
    regular grid are plane waves whose directions are about (pupil width in direction cosines) / (cells across - 1)
    apart, so their sum repeats the image every wavelength / that spacing = (cells across - 1) x wavelength / pupil
    width: the image window must not be longer.  Where vignetting or clear apertures leave only part of the grid
    lit (outer fields), fewer cells than the grid has are across the pupil."""
    if not sel.any():
        return 0.0, 0.0
    cell = math.sqrt(b.cell_area)
    return (float(b.px[sel].max() - b.px[sel].min()) / cell + 1.0,
            float(b.py[sel].max() - b.py[sel].min()) / cell + 1.0)


def stop_otf(b: StopBundle, freqs: Sequence[float], dz: float = 0.0, oversample: float = 1.0,
             info: Optional[dict] = None) -> tuple[np.ndarray, np.ndarray]:
    """Complex optical transfer function (tangential, sagittal) of a stop bundle at ``freqs`` [cycles/mm], about
    the chief-ray point of this wavelength.

    Direct (matrix) Fourier transform of the pupil function: every ray of the stop grid is a plane wave of its
    own direction (L, M, N) with amplitude cover x sqrt(energy density x direction Jacobian) and phase k x opd;
    the image is their sum on a grid around the chief-ray point (pitch = wavelength / (2 x pupil width in
    direction cosines), window = one repeat of that sum, (cells across the lit pupil - 1) x wavelength / pupil
    width, see ``cells_across``), and the line spread functions give the transfer function at any frequency.  All
    rays are in the sum, also where the wavefront folds.  A cell cut by an aperture enters the sum with its open
    fraction f as amplitude: right for every shift of the pupil against itself but the zero shift, where the cell
    meets itself (f, not f^2).  So the image samples sum to a little less than the energy of the bundle (about
    1 / cells across); the missing part is an even background over the repeat of the image and is put back into
    the line spread functions (as in ``bundle_otf``): the transfer function is 1 at zero frequency and unchanged
    above about 1 / window.  Where the direction map of the pupil is very uneven, a copy of part of the image can
    still reach into the window: the sum of the image samples then exceeds the energy of the bundle, and the
    transfer function is divided by that sum instead (never above 1).  ``info`` (a dict) gets ``energy_ratio``
    (sum of the image samples over the energy of the bundle, before the background is put back).
    """
    nu = np.asarray(freqs, dtype=float)
    lam = b.wavelength_um * 1e-3
    k = 2.0 * math.pi / lam
    amp = b.cover * np.sqrt(b.e_dens * b.jac_dir)
    sel = amp > 0
    if not sel.any():
        return np.full(nu.shape, np.nan, dtype=complex), np.full(nu.shape, np.nan, dtype=complex)
    sx = b.L[sel]
    sy = b.M[sel] - b.chief_M
    w = b.opd[sel]
    if dz:
        w = w + (b.M[sel] * (b.chief_M / b.chief_N) + b.N[sel] - 1.0 / b.chief_N) * dz
    c = amp[sel] * np.exp(1j * k * w)
    energy = float((b.cover * b.e_dens).sum())                 # per unit cell area
    grids = []
    for s, across in zip((sx, sy), cells_across(b, sel)):
        width = float(s.max() - s.min())
        pitch = lam / (2.0 * width * oversample)
        kk = max(int(2 * round((across - 1.0) * oversample)), 16)   # window = (cells across - 1) x wavelength / width
        grids.append((np.arange(kk) - kk // 2) * pitch)
    qx, qy = grids
    ex = np.exp(1j * k * np.outer(sx, qx))                      # (J, Kx)
    ey = np.exp(1j * k * np.outer(sy, qy))                      # (J, Ky)
    u = (ex * c[:, None]).T @ ey                                # (Kx, Ky) field
    psf = u.real ** 2 + u.imag ** 2
    # expected sum of all psf samples for the full energy:  lam^2 x energy / (cell area x pixel area)
    total = lam * lam * energy / (b.cell_area * (qx[1] - qx[0]) * (qy[1] - qy[0]))
    got = float(psf.sum())
    if info is not None:
        info["energy_ratio"] = got / total if total > 0 else math.nan
    lsf_t = psf.sum(axis=0)
    lsf_s = psf.sum(axis=1)
    if got < total:                                             # the zero-shift part of cut cells (see docstring)
        lsf_t = lsf_t + (total - got) / lsf_t.size
        lsf_s = lsf_s + (total - got) / lsf_s.size
    norm = max(total, got)                                      # never above 1
    ot = np.exp(-2j * math.pi * np.outer(nu, qy)) @ lsf_t / norm
    os_ = np.exp(-2j * math.pi * np.outer(nu, qx)) @ lsf_s / norm
    return ot, os_


def bundle_cutoff(b: Bundle) -> tuple[float, float]:
    """Diffraction cutoff frequency [cycles/mm] (tangential, sagittal) of the pupil box of a bundle."""
    lam = b.wavelength_um * 1e-3
    return b.n * b.ds_y / lam, b.n * b.ds_x / lam


def spot_points(b: StopBundle, dz: float = 0.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(weights, x, y) of the geometric spot of a stop bundle on the plane shifted by ``dz``.  Only rays that
    pass themselves are used (hard edge): a partly covered cell whose centre ray is blocked says nothing about
    where its light lands."""
    w = np.where(b.centre_in, b.e_dens, 0.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        x = b.x + np.where(w > 0, b.L / b.N, 0.0) * dz
        y = b.y + np.where(w > 0, b.M / b.N, 0.0) * dz
    return w, x, y


def required_cells(b: StopBundle, focus_shifts: Sequence[float] = (0.0,)) -> int:
    """Pupil cells needed for the diffraction image of a bundle (on the image plane and on the shifted planes).

    The image computed from m cells across the lit pupil is only valid inside a window of (m - 1) x wavelength /
    (pupil width in direction cosines) (``cells_across``); the geometric spot (largest ray aberration e) plus some
    diffraction rings must fit:  m - 1 >= 1.1 (2 e x width / wavelength + 8), and the grid has n / m times more
    cells than are across the lit pupil."""
    sel = b.centre_in
    if not sel.any():
        return 0
    lam = b.wavelength_um * 1e-3
    need = 0.0
    across = cells_across(b, sel)
    for dz in focus_shifts:
        _, x, y = spot_points(b, float(dz))
        yc = b.chief_y + (b.chief_M / b.chief_N) * float(dz)
        for s, e, m in ((b.L[sel], np.abs(x[sel]), across[0]), (b.M[sel], np.abs(y[sel] - yc), across[1])):
            scale = b.n / max(m, 1.0)
            need = max(need, scale * (1.1 * (2.0 * float(e.max()) * float(s.max() - s.min()) / lam + 8.0) + 1.0))
    return int(math.ceil(need))


@dataclass
class FieldAnalysis:
    """Everything computed for one field point (all wavelengths).

    ``stops``: bundles on the stop grid (relative illumination, energy, spot, MTF by the direct sum);
    ``bundles``: bundles on the grid of ray directions (only for the FFT method);  ``n_cells``: pupil cells
    used;  ``cells_needed``: cells the size of the spot asks for (the MTF is unreliable if it is larger)."""

    fv: float
    stops: list[StopBundle]
    bundles: list[Bundle]
    weights: np.ndarray
    primary: int
    n_cells: int = 0
    cells_needed: int = 0
    otf_check: dict = field(default_factory=dict)       # largest energy ratio of the direct sum

    @property
    def mtf_reliable(self) -> bool:
        ratio = self.otf_check.get("energy_ratio", 1.0)
        return self.cells_needed <= self.n_cells and not ratio > OTF_ENERGY_TOLERANCE

    @property
    def chief_y(self) -> float:
        return self.stops[self.primary].chief_y

    def solid_angle(self) -> float:
        """Forward-bundle estimate of the projected solid angle of the pupil (wavelengths weighted)."""
        return float(sum(w * b.solid_angle for w, b in zip(self.weights, self.stops)) / self.weights.sum())

    def solid_angle_from_image_point(self, model: OpticalModel, n_grid: int = 32) -> float:
        """Projected solid angle of the pupil seen from the chief-ray image point of the primary wavelength,
        by tracing backwards from that point (wavelengths weighted)."""
        h = abs(self.chief_y)
        tot = 0.0
        for w, b in zip(self.weights, self.stops):
            sel = b.cover > 0
            if not sel.any():
                continue
            box = (float(np.max(np.abs(b.L[sel]))), float(np.min(b.M[sel])), float(np.max(b.M[sel])))
            tot += w * model.image_solid_angle(h, b.wl_index, n_grid, box)["omega"]
        return float(tot / self.weights.sum())

    def energy(self) -> float:
        return float(sum(w * b.energy for w, b in zip(self.weights, self.stops)) / self.weights.sum())

    def mtf(self, freqs: Sequence[float], dz: float = 0.0, wavelengths: Optional[Sequence[int]] = None,
            pad: int = 4, method: str = "direct") -> tuple[np.ndarray, np.ndarray]:
        """Polychromatic MTF (tangential, sagittal) at ``freqs`` [cycles/mm].

        ``method``: 'direct' = Fourier sum over the rays of the stop grid (``stop_otf``);  'fft' = FFT of the
        pupil function on the uniform grid of ray directions (``bundle_otf``; needs ``bundles``)."""
        if method not in ("direct", "fft"):
            raise ValueError("mtf method must be 'direct' or 'fft'")
        if method == "fft" and not self.bundles:
            raise DesignError("FFT 방식 MTF 에 필요한 광선 묶음을 만들지 않았습니다.")
        nu = np.asarray(freqs, dtype=float)
        sel = range(len(self.stops)) if wavelengths is None else wavelengths
        ref = self.stops[self.primary]
        y_ref = ref.chief_y + (ref.chief_M / ref.chief_N) * dz
        tt = np.zeros(nu.shape, dtype=complex)
        ss = np.zeros(nu.shape, dtype=complex)
        tot = 0.0
        for i in sel:
            b = self.stops[i]
            g = float(self.weights[i]) * b.energy
            if g <= 0:
                continue
            if method == "direct":
                info: dict = {}
                ot, os_ = stop_otf(b, nu, dz, info=info)
                self.otf_check["energy_ratio"] = max(self.otf_check.get("energy_ratio", 0.0),
                                                     float(info.get("energy_ratio", 0.0)))
            else:
                ot, os_ = bundle_otf(self.bundles[i], nu, dz, pad)
            y_w = b.chief_y + (b.chief_M / b.chief_N) * dz
            tt += g * ot * np.exp(-2j * math.pi * nu * (y_w - y_ref))
            ss += g * os_
            tot += g
        if tot <= 0:
            return np.full(nu.shape, np.nan), np.full(nu.shape, np.nan)
        return np.abs(tt) / tot, np.abs(ss) / tot

    def spot(self, dz: float = 0.0) -> dict:
        """Geometric spot: RMS radius [mm] about the centroid of all wavelengths, and the centroid."""
        ws, xs, ys = [], [], []
        for wt, b in zip(self.weights, self.stops):
            w, x, y = spot_points(b, dz)
            ws.append(wt * w)
            xs.append(x)
            ys.append(y)
        w = np.concatenate(ws)
        x = np.concatenate(xs)
        y = np.concatenate(ys)
        tot = w.sum()
        if tot <= 0:
            return {"rms_radius_mm": math.nan, "centroid_x_mm": math.nan, "centroid_y_mm": math.nan}
        cx, cy = (w * x).sum() / tot, (w * y).sum() / tot
        return {"rms_radius_mm": float(math.sqrt((w * ((x - cx) ** 2 + (y - cy) ** 2)).sum() / tot)),
                "centroid_x_mm": float(cx), "centroid_y_mm": float(cy)}

    def ray_report(self) -> dict:
        """Rays that could not be used (cells inside the stop):  ``not_found``: the ray aiming did not converge
        (a real loss of accuracy);  ``blocked_untraceable``: the ray misses a surface or is totally reflected
        (treated as blocked);  ``energy_mismatch``: relative difference between the energy in the pupil function
        of the MTF and the energy of the stop bundle (0 when every ray is represented)."""
        out = {"not_found": int(sum(b.n_unaimed for b in self.stops) + sum(b.n_unsolved for b in self.bundles)),
               "blocked_untraceable": int(sum(b.n_untraceable for b in self.stops))}
        if self.bundles:
            e1 = sum(b.energy for b in self.bundles)
            e0 = sum(b.energy for b in self.stops)
            out["energy_mismatch"] = float(e1 / e0 - 1.0) if e0 > 0 else math.nan
        return out

    def designed_radius_report(self, labels: Optional[Sequence[str]] = None) -> dict:
        """Rays of the spot that cross a surface beyond the radius inside which that surface is the designed one (a
        Q-type surface: its normalisation radius; a polynomial asphere: the clear radius its file gives).  An
        asphere without such a radius in the file cannot be judged and is never named here (``ray_limits`` of the
        sheet says how many there are).  A ray counts once, on the surface where it is farthest out.

        ``share``: their share of the energy of the spot;  ``surfaces``: for every surface where rays are farthest
        out, the number of rays and the largest height in units of the radius (at most three, farthest first);
        ``rms_inside_um``: RMS spot radius of the rays that stay inside every such radius (about their own
        centroid; not a number without such rays);  ``rms_x_um``, ``rms_y_um``: RMS of all rays of the spot across
        and along the field direction.  A design program blocks rays out there with vignetting factors or clear
        apertures; a file read without them lets those rays into the spot."""
        ws, xs, ys, rs, ss = [], [], [], [], []
        for wt, b in zip(self.weights, self.stops):
            w, x, y = spot_points(b, 0.0)
            ws.append(wt * w)
            xs.append(x)
            ys.append(y)
            rs.append(np.zeros(w.shape) if b.reach is None else b.reach)
            ss.append(np.full(w.shape, -1, dtype=int) if b.reach_surface is None else b.reach_surface)
        w, x, y = np.concatenate(ws), np.concatenate(xs), np.concatenate(ys)
        reach, surf = np.concatenate(rs), np.concatenate(ss)
        used = w > 0
        out = {"rays": int(used.sum()), "rays_beyond": 0, "share": 0.0, "surfaces": [], "rms_inside_um": math.nan,
               "rms_x_um": math.nan, "rms_y_um": math.nan}
        tot = float(w[used].sum())
        if tot <= 0:
            return out

        def rms(sel) -> tuple[float, float, float]:
            t = float(w[sel].sum())
            if t <= 0:
                return math.nan, math.nan, math.nan
            cx, cy = (w[sel] * x[sel]).sum() / t, (w[sel] * y[sel]).sum() / t
            vx, vy = (w[sel] * (x[sel] - cx) ** 2).sum() / t, (w[sel] * (y[sel] - cy) ** 2).sum() / t
            return 1e3 * math.sqrt(vx + vy), 1e3 * math.sqrt(vx), 1e3 * math.sqrt(vy)

        _, out["rms_x_um"], out["rms_y_um"] = rms(used)
        beyond = used & (reach > 1.0 + 1e-9)
        out["rays_beyond"] = int(beyond.sum())
        out["share"] = float(w[beyond].sum()) / tot
        out["rms_inside_um"] = rms(used & ~beyond)[0]
        rows = []
        for j in np.unique(surf[beyond]):
            sel = beyond & (surf == j)
            name = labels[int(j)] if labels is not None and 0 <= int(j) < len(labels) else f"surface {int(j) + 1}"
            rows.append({"surface": int(j), "label": name, "rays": int(sel.sum()), "max_ratio": float(reach[sel].max())})
        out["surfaces"] = sorted(rows, key=lambda t: -t["max_ratio"])[:3]
        return out

    def lost_share(self) -> float:
        """Share of the cells inside the stop (all wavelengths) whose ray could not be used: not found by the ray
        aiming, or untraceable (``ray_report``).  The bundles on the stop grid only."""
        inside = sum(int(np.sum(b.cells_inside())) for b in self.stops)
        lost = sum(int(b.n_unaimed) + int(b.n_untraceable) for b in self.stops)
        return float(lost) / inside if inside > 0 else math.nan


def analyse_field(model: OpticalModel, fv: float, n_pupil: int = 64, with_fft_bundles: bool = False,
                  n_max: int = 128, focus_shifts: Sequence[float] = (0.0,)) -> FieldAnalysis:
    """Bundles of one field point at every wavelength of the model (``with_fft_bundles``: also the bundles on
    the grid of ray directions that the FFT method needs).

    If the geometric spot (on the image plane or on one of the planes ``focus_shifts`` [mm]) is too large for
    ``n_pupil`` cells (see ``required_cells``) the bundles are traced again with as many cells as needed, up to
    ``n_max``."""
    nw = model.wl.size
    n = int(n_pupil)
    shifts = tuple(focus_shifts) or (0.0,)
    stops = [model.stop_bundle(fv, wi, n) for wi in range(nw)]
    need = max(required_cells(b, shifts) for b in stops)
    for _ in range(3):                                         # a finer grid can find a slightly larger spot
        if need <= n or n >= n_max:
            break
        n = int(min(n_max, 8 * math.ceil(1.1 * need / 8)))
        stops = [model.stop_bundle(fv, wi, n) for wi in range(nw)]
        need = max(required_cells(b, shifts) for b in stops)
    bundles = [model.bundle(fv, wi, n) for wi in range(nw)] if with_fft_bundles else []
    return FieldAnalysis(float(fv), stops, bundles, np.asarray(model.weights, dtype=float), model.primary, n, need)


# ----------------------------------------------------------------------------------------------------------------
# first-order data
# ----------------------------------------------------------------------------------------------------------------
def first_order(model: OpticalModel) -> dict:
    """First-order data and system lengths (mm; primary wavelength)."""
    d = model.design
    p = model.paraxial()
    out: dict = {}
    out["efl_mm"] = float(p["efl"])
    out["bfl_mm"] = float(p["bfl"])
    out["paraxial_image_distance_mm"] = float(p["image_distance"])
    out["image_distance_mm"] = float(d.image_distance)
    out["defocus_from_paraxial_mm"] = float(d.image_distance - p["image_distance"])
    out["stop_radius_mm"] = float(model.r_stop)
    out["stop_radius_paraxial_mm"] = float(model.r_stop_paraxial)
    out["stop_sized_by"] = str(model.stop_sized_by)
    if getattr(model, "stop_radius_in_file", None) is not None:
        out["stop_radius_file_mm"] = float(model.stop_radius_in_file)
    out["epd_mm"] = float(2.0 * model.r_ep)
    out["ep_position_mm"] = float(model.z_ep)
    out["xp_diameter_mm"] = float(2.0 * model.r_stop_paraxial * abs(model.xp_mag))    # paraxial, like the entrance pupil
    out["xp_position_from_last_surface_mm"] = float(p["xp_z"])
    out["xp_position_from_image_mm"] = float(model.z_xp - model.z_image)
    sysm = p["system"]
    if model.infinite:
        up = abs(sysm[1, 0]) * model.r_ep
        out["magnification"] = 0.0
    else:
        u0 = model.r_ep / (model.obj_dist + model.z_ep)
        up = abs(sysm[1, 0] * u0 * model.obj_dist + sysm[1, 1] * u0)
        out["magnification"] = float(p["magnification"])
    out["fno_paraxial"] = float(abs(p["efl"]) / (2.0 * model.r_ep))            # EFL / entrance pupil diameter
    out["fno_paraxial_working"] = float(1.0 / (2.0 * up)) if up > 0 else math.inf
    # real marginal ray on axis (where the stop was sized by the real ray through the rim of the entrance pupil:
    # that very ray, so the number does not depend on a search)
    u, v, sol = model.axial_marginal_launch()
    r = model.trace_launch(0.0, u, v, model.primary)
    if getattr(model, "axial_beam_uneven", False):
        out["axial_beam_uneven"] = True
    if sol[0] and r.ok[0] and r.M[0] != 0:
        out["fno_working"] = float(1.0 / (2.0 * abs(r.M[0])))
    else:
        out["fno_working"] = math.nan
    out["total_track_mm"] = float(model.z_image)
    first_lens = next((j for j, s in enumerate(d.surfaces) if s.material is not None), 0)
    out["lens_track_mm"] = float(model.z_image - model.zv[first_lens])
    out["first_lens_surface"] = int(first_lens)
    out["stop_surface"] = int(model.stop)
    out["object_distance_mm"] = float(model.obj_dist)
    fmax = model.max_field()
    ch = model.chief(np.array([fmax]))
    out["image_height_mm"] = float(abs(ch.y[0])) if ch.ok[0] else math.nan
    if model.infinite:
        out["half_field_deg"] = float(math.degrees(fmax))
    else:
        out["object_height_mm"] = float(fmax)
        uc, vc, _ = model.chief_launch(np.array([fmax]), model.primary)
        ray = model.launch(fmax, uc, vc)                          # the direction of the chief ray at the object
        out["half_field_deg"] = float(math.degrees(math.atan2(math.hypot(ray[3][0], ray[4][0]), ray[5][0])))
    return out


def reference_focal_length(model: OpticalModel, kind: str = "image_plane") -> float:
    """Focal length (or magnification for a finite object) that defines the undistorted image height."""
    p = model.paraxial()
    if kind == "efl":
        return float(abs(p["efl"])) if model.infinite else float(abs(p["magnification"]))
    if kind != "image_plane":
        raise ValueError("distortion reference must be 'image_plane' or 'efl'")
    f = 1e-4 * max(model.max_field(), 1e-3)
    ch = model.chief(np.array([f]))
    if not ch.ok[0]:
        why = model.chief_failure(f)
        raise RayTraceError("축 가까이의 주광선을 추적하지 못했습니다" + (f": {why}." if why else "."))
    return float(abs(ch.y[0]) / (math.tan(f) if model.infinite else f))


# ----------------------------------------------------------------------------------------------------------------
# the table versus field
# ----------------------------------------------------------------------------------------------------------------
@dataclass
class SheetOptions:
    rel_fields: Sequence[float] = DEFAULT_REL_FIELDS
    field_angles_deg: Optional[Sequence[float]] = None        # alternative to rel_fields (object at infinity)
    freqs: Sequence[float] = DEFAULT_FREQS                    # lp/mm
    n_pupil: int = 64
    n_pupil_max: int = 128                                    # upper limit when a large spot needs more cells
                                                              # (the cost of the MTF grows with the 4th power)
    focus_shifts_mm: Sequence[float] = field(default_factory=tuple)   # extra image planes (0 is always computed)
    distortion_reference: str = "image_plane"
    mtf_pad: int = 4
    with_mtf: bool = True
    mtf_method: str = "direct"                                # 'direct' (Fourier sum over stop rays) or 'fft'
    field_values: Optional[Sequence[float]] = None            # internal field values (rad / mm); overrides the above


def field_values_for(model: OpticalModel, opt: SheetOptions) -> tuple[np.ndarray, float]:
    """(field values, image height of the largest field of the file)."""
    fmax = model.max_field()
    ch = model.chief(np.array([fmax]))
    if not ch.ok[0]:
        size = f"{math.degrees(fmax):.2f}도" if model.infinite else f"물체 높이 {fmax:.6g} mm"
        raise RayTraceError(f"파일의 가장 큰 화각 ({size}) 의 주광선이 상면에 닿지 않습니다. " + model.chief_reach_text())
    hmax = float(abs(ch.y[0]))
    if opt.field_values is not None:
        return np.asarray(opt.field_values, dtype=float), hmax
    if opt.field_angles_deg is not None:
        if not model.infinite:
            raise DesignError("화각(도)으로 지정하는 것은 물체가 무한대일 때만 됩니다.")
        return np.radians(np.asarray(opt.field_angles_deg, dtype=float)), hmax
    rel = np.asarray(opt.rel_fields, dtype=float)
    if hmax == 0:
        return np.zeros(rel.shape), hmax
    fv = model.field_for_height(rel * hmax, limit=None)
    # the largest field of the file itself, exactly
    fv = np.where(np.abs(rel - 1.0) < 1e-12, fmax, fv)
    return fv, hmax


# ----------------------------------------------------------------------------------------------------------------
# reading check
# ----------------------------------------------------------------------------------------------------------------
#: RMS spot of a field over the diffraction radius (1.22 x primary wavelength x F-number)
READING_OK_RATIO = 6.0             # median of the fields: up to this nothing points to a design file read wrongly
READING_WORST_RATIO = 12.0         # one field above this deserves a look, whatever the median says
READING_SUSPECT_RATIO = 50.0       # median above this: unlikely for a finished camera design
#: share of the on-axis rays inside the stop that cannot be traced; above this the file deserves a look
READING_LOST_OK = 0.01
#: off the axis lost rays do not change the verdict (rays that pass outside the clear apertures may be lost in a
#: lens that was read right); above this share the text says that the spot stands on the rays that are left
READING_LOST_NOTE = 0.10
#: 'ok' needs a field at least this far out (relative image height): a normalisation radius read differently
#: hardly shows in the centre of the picture
READING_OUTER_FIELD = 0.5
#: working F-number of the real marginal ray against the paraxial one, where the stop was sized by the real ray
#: through the rim of the entrance pupil.  The two then differ only by the offence against the sine condition, which
#: a finished camera lens keeps within a per cent or two; a larger gap belongs to a marginal ray that left the
#: designed surfaces, or to a file read differently
READING_FNO_GAP = 0.05


def _is_number(v) -> bool:
    return isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool) and math.isfinite(v)


def _lost_share(row: dict, n_wl: int) -> float:
    """Share of the stop cells of a field whose ray could not be used: ``lost_share`` of the row, or for a sheet
    without that number an estimate from the ray counts and the grid."""
    v = row.get("lost_share")
    if _is_number(v):
        return float(v)
    ry, cells = row.get("rays"), row.get("pupil_cells")
    if not isinstance(ry, dict) or not _is_number(cells) or cells <= 0:
        return math.nan
    inside = 0.25 * math.pi * float(cells) ** 2 * max(1, n_wl)   # cells of the grid inside the stop, all wavelengths
    return float(ry.get("not_found", 0) + ry.get("blocked_untraceable", 0)) / inside


def _keyword_counts(lines) -> list:
    """[[keyword, count], ...] of the reading record's lines 'unverified keyword NAME: ...', most frequent first."""
    seen: dict[str, int] = {}
    for t in lines:
        t = str(t)
        head = "unverified keyword "
        name = t[len(head):].split(":", 1)[0].strip() if t.startswith(head) else ""
        seen[name or "?"] = seen.get(name or "?", 0) + 1
    return [[k, n] for k, n in sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))]


def reading_check(sheet: dict) -> dict:
    """Does the lens, as it was read, behave like a finished design?  A plausibility check, not a proof.

    A finished design is sharp only when its file is read right.  The number looked at is the RMS spot of a field
    in units of the diffraction radius.  Measured while the limits were set (the six fields of the sheet): finished
    fast camera designs have a median below 3 and a worst field below 4.  One of them written with Q-con surfaces
    and read wrongly on purpose (median / worst field; read right 1.9 / 2.4): coefficient numbers one place off or
    a lost conic constant stop the ray trace; polynomial orders one place off 580 / 1400; the normalisation radius
    of every surface 5 % too large 19 / 23, 2 % too large 9 / 13, 2 % too small 13 / 19, while the centre of the
    picture hardly moves (hence the fields and not the centre); the radius of the last surface alone 5 % too large
    3.5 / 15 (hence the limit on the worst field).  NOT found: an index 0.002 off (3.8 / 5.0, like a slightly
    softer design), the radius of one surface 2 % off (2.6 / 5.5), a highest-order coefficient left out.  Those
    need the numbers of the design program (``check --reference``).  The ratio grows with the size of a lens, and
    a lens that is no finished design (a plain triplet, about 10) gets 'compare' as well.

    ``level``: 'ok' nothing points to a misread file;  'compare' a soft design or a file partly read differently;
    'suspect' unlikely for a finished camera design (median above ``READING_SUSPECT_RATIO``);  'unknown' nothing
    can be said.  ``why`` names the reasons: 'median' (above ``READING_OK_RATIO``), 'worst_field' (one field above
    ``READING_WORST_RATIO``), 'marginal_ray' (the marginal ray of the axis is not traced), 'axial_rays' (more than
    ``READING_LOST_OK`` of the axial beam is not traced), 'fields_left_out' (fields of the sheet without a spot),
    'fno_gap' (the working F-number of the real marginal ray is more than ``READING_FNO_GAP`` away from the paraxial
    one although the stop was sized by that ray; the diffraction radius is then taken from the paraxial one),
    'axial_beam' (the real rays of the axial beam did not widen evenly at the stop);
    for 'unknown': 'no_spot' (no spot size or no F-number) or 'centre_only' (no judged field beyond
    ``READING_OUTER_FIELD`` of the image height, and nothing wrong where it was looked at).  Lost rays never give
    'suspect', and off the axis they do not change the level at all: rays that pass outside the clear apertures
    may be untraceable in a lens that was read right.
    """
    fo = sheet.get("first_order", {})
    listed = sheet.get("fields", [])
    rows = [r for r in listed if "error" not in r and _is_number(r.get("rms_spot_um"))]
    fno = fo.get("fno_working")
    marginal_lost = not _is_number(fno)
    paraxial = next((fo[k] for k in ("fno_paraxial_working", "fno_paraxial") if _is_number(fo.get(k))), math.nan)
    gap = (float(fno) / float(paraxial) - 1.0 if not marginal_lost and _is_number(paraxial) and float(paraxial) > 0.0
           and fo.get("stop_sized_by") == "real marginal ray" else math.nan)
    fno_gap = _is_number(gap) and abs(gap) > READING_FNO_GAP
    if marginal_lost or fno_gap:
        fno = paraxial
    primary = sheet.get("primary_um")
    airy = 1.22 * float(primary) * float(fno) if _is_number(fno) and _is_number(primary) else math.nan
    notes = sheet.get("notes", {})
    out = {"level": "unknown", "why": ["no_spot"], "airy_radius_um": airy, "fno": fno,
           "marginal_ray_lost": bool(marginal_lost), "n_fields": len(rows), "n_left_out": len(listed) - len(rows),
           "unverified_readings": len(notes.get("unverified", [])), "warnings": len(notes.get("warning", [])),
           "unverified_keywords": _keyword_counts(notes.get("unverified", []))}
    if not rows or not _is_number(airy) or airy <= 0.0:
        return out
    ratio = np.array([float(r["rms_spot_um"]) for r in rows]) / airy
    rel = [float(r["rel"]) if _is_number(r.get("rel")) else math.nan for r in rows]
    worst = int(np.argmax(ratio))
    centre = next((i for i, v in enumerate(rel) if abs(v) < 1e-6), None)
    n_wl = len(sheet.get("wavelengths_um", []))
    lost = [_lost_share(r, n_wl) for r in rows]
    lost_axis = math.nan if centre is None else lost[centre]
    off = [(v, rel[i]) for i, v in enumerate(lost) if i != centre and _is_number(v)]
    lost_off, lost_off_rel = max(off) if off else (math.nan, math.nan)
    med = float(np.median(ratio))
    why = []
    if med > READING_OK_RATIO:
        why.append("median")
    if float(ratio[worst]) > READING_WORST_RATIO:
        why.append("worst_field")
    if marginal_lost:
        why.append("marginal_ray")
    if fno_gap:
        why.append("fno_gap")
        out["fno_gap"] = {"working": float(fo["fno_working"]), "paraxial": float(paraxial), "gap": float(gap)}
    if fo.get("axial_beam_uneven"):
        why.append("axial_beam")
    if _is_number(lost_axis) and lost_axis > READING_LOST_OK:
        why.append("axial_rays")
    if out["n_left_out"]:
        why.append("fields_left_out")
    outer = sum(1 for v in rel if v >= READING_OUTER_FIELD)
    out.update(ratio_centre=None if centre is None else float(ratio[centre]), ratio_median=med,
               ratio_worst=float(ratio[worst]), worst_rel=rel[worst], lost_on_axis=lost_axis,
               lost_off_axis=lost_off, lost_off_axis_rel=lost_off_rel, outer_fields=outer)
    if isinstance(rows[worst].get("on_sensor"), bool):
        out["worst_on_sensor"] = bool(rows[worst]["on_sensor"])   # set by ``mark_sensor`` (the sensor is known)
    dr = rows[worst].get("designed_radius")
    if isinstance(dr, dict) and _is_number(dr.get("share")):
        # the worst field looked at closer: rays that cross a surface beyond its designed radius
        inside = dr.get("rms_inside_um")
        out["worst_beyond"] = {"share": float(dr["share"]), "rays": int(dr.get("rays", 0)),
                               "rays_beyond": int(dr.get("rays_beyond", 0)), "surfaces": list(dr.get("surfaces", [])),
                               "ratio_inside": float(inside) / airy if _is_number(inside) else math.nan,
                               "ratio_x": float(dr["rms_x_um"]) / airy if _is_number(dr.get("rms_x_um")) else math.nan,
                               "ratio_y": float(dr["rms_y_um"]) / airy if _is_number(dr.get("rms_y_um")) else math.nan}
    if isinstance(sheet.get("ray_limits"), dict):
        out["ray_limits"] = dict(sheet["ray_limits"])
    if med > READING_SUSPECT_RATIO:
        out["level"] = "suspect"
    elif why:
        out["level"] = "compare"
    elif outer == 0:
        why.append("centre_only")                               # sharp where it was looked at: that is not enough
    else:
        out["level"] = "ok"
    out["why"] = why
    return out


def mark_sensor(sheet: dict, width_px: int, height_px: int, pixel_pitch_um: float) -> dict:
    """Mark the fields of a sheet whose chief ray lands beyond the corner of the sensor (``on_sensor`` False in the
    field row; the half diagonal goes to ``sheet['sensor_half_diagonal_mm']``).  A design file may carry fields a
    little beyond the corner; they are judged like the others (the reading check is not changed by this), but the
    sheet says that the picture does not use them.  The reading check is computed again so that it can say whether
    its worst field is one of them.  Returns the sheet."""
    half = 0.5e-3 * float(pixel_pitch_um) * math.hypot(float(width_px), float(height_px))
    sheet["sensor_half_diagonal_mm"] = half
    for r in sheet.get("fields", []):
        h = r.get("image_height_mm")
        if "error" not in r and _is_number(h):
            r["on_sensor"] = bool(abs(float(h)) <= half * (1.0 + 1e-6))
    sheet["reading_check"] = reading_check(sheet)
    return sheet


def ray_limits(design: LensDesign, model: Optional[OpticalModel] = None) -> dict:
    """What stops rays in the lens as it was read, besides the stop: ``vignetting`` 'converted' (factors of the file
    were replaced by clear apertures), 'kept' (factors of the file are used as they are) or 'none';
    ``surfaces`` lens surfaces (glass on at least one side), the stop surface left out;  ``apertures`` how many of
    THOSE have a clear aperture that stops rays;  ``dummy_apertures`` surfaces in air with such an aperture (dummy
    planes; they are not among ``surfaces``);  ``apertures_from_vignetting`` how many apertures of both kinds the
    conversion made.  With ``model``: ``aspheres`` surfaces whose shape goes on changing with the height
    (polynomial terms, Q-type) and ``aspheres_with_radius`` how many of them have a radius in the file inside which
    the surface is the designed one (only for those can rays 'beyond the designed radius' be told)."""
    k = design.stop_index
    lens = [j for j, s in enumerate(design.surfaces) if j != k and (s.material is not None or (j > 0 and design.surfaces[j - 1].material is not None))]
    clip = [j for j, s in enumerate(design.surfaces) if j != k and s.clip and s.semi_diameter is not None]
    f = design.fields
    state = ("converted" if design.vignetting_converted else
             ("entrance_pupil" if f.frame == "entrance_pupil" and f.has_vignetting() else
              ("kept" if f.has_vignetting() else "none")))
    out = {"vignetting": state, "apertures": len([j for j in clip if j in lens]),
           "apertures_from_vignetting": int(design.apertures_from_vignetting), "surfaces": len(lens),
           "dummy_apertures": len([j for j in clip if j not in lens])}
    if model is not None:
        out["aspheres"], out["aspheres_with_radius"] = (int(v) for v in model.asphere_radii())
    return out


def compute_sheet(design: LensDesign, options: Optional[SheetOptions] = None,
                  model: Optional[OpticalModel] = None) -> dict:
    """All numbers of the design sheet as a plain dictionary (JSON / YAML friendly)."""
    try:
        return _compute_sheet(design, options, model)
    except DesignError as e:                                    # the reading record of the lens goes with the stop
        attach_notes(e, design.notes)
        raise


def _compute_sheet(design: LensDesign, options: Optional[SheetOptions], model: Optional[OpticalModel]) -> dict:
    opt = options or SheetOptions()
    model = model or OpticalModel(design)
    fo = first_order(model)
    f_ref = reference_focal_length(model, opt.distortion_reference)
    fvs, hmax = field_values_for(model, opt)
    i_short, i_long = int(np.argmin(model.wl)), int(np.argmax(model.wl))
    shifts = [0.0] + [float(z) for z in opt.focus_shifts_mm if float(z) != 0.0]
    rows = []
    fft = opt.with_mtf and opt.mtf_method == "fft"
    n_max = opt.n_pupil_max if opt.with_mtf else opt.n_pupil     # more cells are only needed for the MTF
    axis = analyse_field(model, 0.0, opt.n_pupil, fft, n_max, shifts)
    omega0, energy0 = axis.solid_angle(), axis.energy()
    n_ri = int(min(opt.n_pupil, 40))
    exact_ri = not model.ep_frame and (not model.design.fields.has_vignetting() or model.design.vignetting_converted)
    omega0_img = axis.solid_angle_from_image_point(model, n_ri) if exact_ri else math.nan
    s0 = reference_focal_length(model, "image_plane") if model.infinite else math.nan
    labels = [s.label() for s in design.surfaces]
    for fv in fvs:
        fv = float(fv)
        row: dict = {}
        if not math.isfinite(fv):
            rows.append({"error": "이 상 높이에 닿는 주광선이 없습니다."})
            continue
        fa = axis if fv == 0.0 else analyse_field(model, fv, opt.n_pupil, fft, n_max, shifts)
        h = abs(fa.chief_y)
        row["rel"] = float(h / hmax) if hmax > 0 else 0.0
        if model.infinite:
            row["field_deg"] = math.degrees(fv)
            h_ref = f_ref * math.tan(fv)
        else:
            row["object_height_mm"] = fv
            h_ref = f_ref * fv
        row["image_height_mm"] = h
        row["distortion_pct"] = 0.0 if h_ref == 0 else 100.0 * (h - h_ref) / h_ref
        row["ri_forward_bundle"] = fa.solid_angle() / omega0
        if exact_ri:
            row["ri"] = (1.0 if fv == 0.0 else fa.solid_angle_from_image_point(model, n_ri) / omega0_img)
        else:
            row["ri"] = row["ri_forward_bundle"]
        if model.infinite:
            row["ri_object_side"] = _ri_object_side(model, fa, fv, h, s0, energy0)
        b0 = fa.stops[fa.primary]
        row["cra_deg"] = math.degrees(math.atan2(abs(b0.chief_M), b0.chief_N))
        row["lateral_colour_um"] = 1e3 * (abs(fa.stops[i_short].chief_y) - abs(fa.stops[i_long].chief_y))
        row["transmission"] = float(b0.transmission)
        sp = fa.spot(0.0)
        row["rms_spot_um"] = 1e3 * sp["rms_radius_mm"]
        row["pupil_cells"] = int(fa.n_cells)
        if opt.with_mtf:
            mt, ms = fa.mtf(opt.freqs, 0.0, pad=opt.mtf_pad, method=opt.mtf_method)
            row["mtf"] = {_fkey(f): [float(a), float(b)] for f, a, b in zip(opt.freqs, mt, ms)}
            row["mtf_reliable"] = bool(fa.mtf_reliable)
            row["mtf_check"] = {"cells_needed": int(fa.cells_needed),
                                "energy_ratio": float(fa.otf_check.get("energy_ratio", math.nan))}
            if len(shifts) > 1:
                tf = []
                for dz in shifts:
                    mt, ms = fa.mtf(opt.freqs, dz, pad=opt.mtf_pad, method=opt.mtf_method)
                    tf.append({"dz_mm": dz, "rms_spot_um": 1e3 * fa.spot(dz)["rms_radius_mm"],
                               "mtf": {_fkey(f): [float(a), float(b)] for f, a, b in zip(opt.freqs, mt, ms)}})
                row["through_focus"] = tf
        row["rays"] = fa.ray_report()
        row["lost_share"] = fa.lost_share()
        row["designed_radius"] = fa.designed_radius_report(labels)
        rows.append(row)
    sheet = {
        "name": design.name,
        "source": {"format": design.source_format, "file": design.source_file},
        "wavelengths_um": [float(w) for w in model.wl],
        "wavelength_weights": [float(w) for w in model.weights],
        "primary_um": float(model.wl[model.primary]),
        "first_order": fo,
        "distortion_reference": {"kind": opt.distortion_reference, "focal_length_mm": f_ref},
        "max_image_height_mm": hmax,
        "fields": rows,
        "settings": {"n_pupil": int(opt.n_pupil), "freqs_lpmm": [float(f) for f in opt.freqs],
                     "focus_shifts_mm": shifts, "mtf_method": opt.mtf_method,
                     "distortion_reference": opt.distortion_reference},
        "ray_limits": ray_limits(design, model),
        "notes": design.notes.as_dict(),
    }
    sheet["reading_check"] = reading_check(sheet)
    return sheet


def _fkey(f: float) -> str:
    return f"{f:g}"


def _ri_object_side(model: OpticalModel, fa: FieldAnalysis, fv: float, h: float, f_ref: float,
                    energy0: float) -> float:
    """Independent relative illumination from the object side (object at infinity): energy through the pupil
    x sin(angle) x f_ref^2 / (h dh/dangle), normalised on axis."""
    if fv == 0.0:
        return 1.0
    df = 1e-5 * max(fv, 1e-3)
    c = model.chief(np.array([fv - df, fv + df]))
    if not c.ok.all():
        return math.nan
    dh = (abs(c.y[1]) - abs(c.y[0])) / (2 * df)
    if h == 0 or dh == 0:
        return math.nan
    return float(fa.energy() / energy0 * math.sin(fv) * f_ref ** 2 / (h * dh))
