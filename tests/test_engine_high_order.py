# -*- coding: utf-8 -*-
"""A design with aspheric terms up to the 30th order goes through the picture renderer: the export keeps the terms
and the ray trace of the engine gives the rays of the design tracer -- at the edge of the clear apertures, with the
stop plane behind the first vertex, on surfaces without a clipping aperture and in the bundles of the wave-front
tables -- and the height of such a surface is summed without loss of digits."""
import math
import sys
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

torch = pytest.importorskip("torch")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lensrestore.design import export as EX
from lensrestore.design.materials import ModelGlass
from lensrestore.design.model import ApertureSpec, FieldSpec, LensDesign, Surface
from lensrestore.design.trace import OpticalModel
from lensrestore.engine.optrender import rescue
from lensrestore.engine.optrender.lens import N_ASPH, Prescription, Tracer
from lensrestore.engine.optrender.pupil import pupil_grid as bundle_grid, trace_bundles

#: the two tracers follow the same polynomial surfaces: their image points agree to this [mm] (a pixel is about
#: 2e-3 mm)
TOL_SAME_FORM = 1.0e-6
#: the Q form (summed stably) against its power form (30th-order monomials cancel near the edge) [mm]
TOL_Q_FORM = 1.0e-5
#: a ray whose refraction is this close to total reflection (1 - sin^2 of the refracted angle) leaves the surface
#: almost along it: the last digit of the surface then moves its image point by micrometres.  Such rays are
#: compared as traced / not traced, their image points are not compared.
BRINK = 0.02
#: normalisation radii of the six lens surfaces of ``strong_lens``
NORM_RADII = [1.0, 1.1, 1.4, 1.7, 2.2, 2.5]


def q14(a0: float, decay: float, last: float) -> list[float]:
    """14 Q-con coefficients: a decaying series and a 30th-order term."""
    return [a0 * decay ** m for m in range(13)] + [last]


def strong_lens(s: float = 1.0, stop_thickness: float = 0.05, clip: bool = True,
                fields: tuple = (0.0, 20.0, 35.0)) -> LensDesign:
    """Front stop, object at infinity, three elements.  Every lens surface is a Q-con asphere of 14 terms whose
    normalisation radius is a little larger than its clear radius, the way design programs write them.  ``s``
    scales the aspheric departure; a negative ``stop_thickness`` puts the stop plane behind the vertex of the first
    lens surface; without ``clip`` no lens surface stops rays (the file then names no clear aperture)."""
    p1 = ModelGlass("P1", 1.5445, 55.98, model="buchdahl")
    p2 = ModelGlass("P2", 1.66, 20.4, model="buchdahl")
    return LensDesign(name="high order", surfaces=[
        Surface(thickness=stop_thickness, is_stop=True, semi_diameter=0.8),
        Surface(kind="qcon", curvature=1 / 2.0, conic=-0.5, q_coeffs=q14(-0.02 * s, -0.45, 2e-4 * s), norm_radius=1.0,
                thickness=0.7, material="P1", semi_diameter=0.98, clip=clip),
        Surface(kind="qcon", curvature=-1 / 8.0, q_coeffs=q14(0.03 * s, -0.4, -3e-4 * s), norm_radius=1.1,
                thickness=0.4, semi_diameter=1.08, clip=clip),
        Surface(kind="qcon", curvature=-1 / 3.0, q_coeffs=q14(-0.08 * s, -0.5, 5e-4 * s), norm_radius=1.4,
                thickness=0.5, material="P2", semi_diameter=1.38, clip=clip),
        Surface(kind="qcon", curvature=-1 / 5.0, q_coeffs=q14(-0.05 * s, -0.4, -5e-4 * s), norm_radius=1.7,
                thickness=0.6, semi_diameter=1.68, clip=clip),
        Surface(kind="qcon", curvature=1 / 4.0, conic=-2.0, q_coeffs=q14(-0.35 * s, -0.5, 1e-3 * s), norm_radius=2.2,
                thickness=0.5, material="P1", semi_diameter=2.15, clip=clip),
        Surface(kind="qcon", curvature=1 / 2.5, conic=-1.5, q_coeffs=q14(-0.45 * s, -0.45, 1e-3 * s), norm_radius=2.5,
                thickness=0.9, semi_diameter=2.45, clip=clip)],
        aperture=ApertureSpec("epd", 1.6), fields=FieldSpec("angle", [0.0] * len(fields), list(fields)),
        wavelengths_um=[0.656, 0.588, 0.486], wavelength_weights=[1.0, 1.0, 1.0], primary_index=1,
        materials={"P1": p1, "P2": p2})


def plain_lens(stop_thickness: float = -0.25, clear=None, conic: float = 0.0) -> LensDesign:
    """A singlet without aspheric terms whose stop plane lies behind the vertex of its first surface."""
    p1 = ModelGlass("P1", 1.5445, 55.98, model="buchdahl")
    first = dict(curvature=1 / 2.0, conic=conic, thickness=0.9, material="P1")
    if clear is not None:
        first.update(semi_diameter=clear, clip=True)
    return LensDesign(name="plain", surfaces=[
        Surface(thickness=stop_thickness, is_stop=True, semi_diameter=0.8),
        Surface(**first),
        Surface(curvature=-1 / 6.0, thickness=2.6)],
        aperture=ApertureSpec("epd", 1.6), fields=FieldSpec("angle", [0, 0, 0], [0, 10.0, 20.0]),
        wavelengths_um=[0.656, 0.588, 0.486], wavelength_weights=[1.0, 1.0, 1.0], primary_index=1,
        materials={"P1": p1})


def pupil_grid(n: int) -> tuple[np.ndarray, np.ndarray]:
    g = np.linspace(-1.0, 1.0, n)
    px, py = np.meshgrid(g, g)
    m = px ** 2 + py ** 2 <= 1.0
    return px[m], py[m]


def both_tracers(design: LensDesign):
    doc, rep = EX.to_renderer_doc(design)
    tracer = Tracer(Prescription.from_doc(doc), doc["wavelengths_um"])
    return doc, rep, tracer, OpticalModel(EX.lens_from_renderer_doc(doc)), OpticalModel(design)


def trusted_radii(tracer) -> list:
    return [rescue.trusted_radius(tracer, s) for s in range(tracer.S)]


def traced(tracer, power_form, fields, colours=(0, 2), n: int = 41):
    """Rays through the whole stop, by the engine and by the design tracer on the same polynomial surfaces: one
    record for every field angle [deg] and colour."""
    px, py = pupil_grid(n)
    x0, y0 = px * tracer.r_stop, py * tracer.r_stop
    zero = np.zeros_like(x0)
    start = [tracer.tensor(v) for v in (x0, y0, zero, zero)]
    radii = trusted_radii(tracer)
    for deg in fields:
        th = math.radians(deg)
        m, n_ = np.full_like(x0, math.sin(th)), np.full_like(x0, math.cos(th))
        f0 = tracer._F(1, start[0], start[1], start[2], start[3], tracer.tensor(m), tracer.tensor(n_), start[2])
        for wi in colours:
            d = power_form.trace(x0, y0, zero, zero, m, n_, wi, record=True)
            margins = power_form.edge_margins(d.heights)
            e = tracer.trace_field(th, px, py, wi, record=True)
            hit = e.hit_r.numpy()
            within_d, within_e = d.ok.copy(), np.ones(len(x0), dtype=bool)
            with np.errstate(invalid="ignore"):
                for s in range(1, tracer.S):
                    if radii[s] is not None:
                        within_d &= d.heights[s] <= radii[s] * (1.0 - 1e-9)
                        within_e &= hit[s] <= radii[s] * (1.0 - 1e-9)
            valid = e.valid.numpy()
            inside = d.ok & (margins >= 0).all(0)
            yield SimpleNamespace(
                at=(deg, wi), d=d, e=e, valid=valid,
                inside=inside,                                  # the design tracer brings the ray through every aperture
                clear_of_edges=d.ok & ((np.abs(margins).min(0) > 1e-9) if margins.shape[0] else True),
                within_d=within_d, within_e=within_e,           # every crossing inside the trusted radii (either tracer)
                steady=inside & valid & (e.margins.numpy()[-(tracer.S - 1):].min(0) > BRINK),
                dev=np.hypot(e.x.numpy() - d.x, e.y.numpy() - d.y),
                behind=int((f0 > rescue.BEHIND).sum()))         # rays that start behind the first lens surface


def test_the_export_keeps_terms_up_to_the_30th_order():
    assert EX.RENDERER_MAX_POWER == 2 * N_ASPH == 30           # the export and the engine hold the same powers
    doc, rep, tracer, _, _ = both_tracers(strong_lens())
    assert rep["fits"] and rep["blocking"] == []
    for e in doc["surfaces"][1:]:
        assert len(e["asphere"]) == 14 and e["asphere"][-1] != 0.0          # r^4 .. r^30, the last one is there
    # every Q-type surface names the radius its terms were made for, next to its (smaller) clear aperture
    assert [e.get("design_radius") for e in doc["surfaces"]] == [None] + NORM_RADII
    assert [e["semi_diameter"] for e in doc["surfaces"][1:]] == [0.98, 1.08, 1.38, 1.68, 2.15, 2.45]
    pres = Prescription.from_doc(doc)
    assert all(len(s.asph) == N_ASPH for s in pres.surfaces) and pres.surfaces[1].asph[14] == doc["surfaces"][1]["asphere"][13]
    # the lens file the engine writes again holds the same terms
    again = Prescription.from_doc(pres.to_doc())
    assert all(np.array_equal(a.asph, b.asph) for a, b in zip(pres.surfaces, again.surfaces))
    # a term the engine cannot hold is refused by name
    high = strong_lens()
    high.surfaces[2] = Surface(kind="even_asphere", curvature=-1 / 8.0, terms={4: 0.01, 32: 1e-9}, thickness=0.4,
                               semi_diameter=1.08, clip=True)
    text = " ".join(EX.renderer_fit_report(high)["blocking"])
    assert "r^30 보다 높은" in text and "r^32" in text


@pytest.mark.parametrize("strength", [1.0, 2.5, 4.0])
def test_the_engine_traces_the_rays_of_the_design_tracer(strength):
    """Rays through the whole stop at fields up to the edge of what the lens passes: every ray that the design
    tracer brings through all clear apertures is brought through by the engine, to the same point."""
    _, _, tracer, power_form, q_form = both_tracers(strong_lens(strength))
    assert power_form.efl == pytest.approx(q_form.efl, rel=1e-9) and tracer.r_stop == pytest.approx(power_form.r_stop, rel=1e-12)
    px, py = pupil_grid(41)
    x0, y0 = px * tracer.r_stop, py * tracer.r_stop
    zero = np.zeros_like(x0)
    seen = 0
    for deg in (0.0, 20.0, 38.0, 45.0):
        th = math.radians(deg)
        for wi in (0, 2):
            m, n = np.full_like(x0, math.sin(th)), np.full_like(x0, math.cos(th))
            d = power_form.trace(x0, y0, zero, zero, m, n, wi, record=True)
            q = q_form.trace(x0, y0, zero, zero, m, n, wi, record=True)
            margins = power_form.edge_margins(d.heights)
            inside = d.ok & (margins >= 0).all(0)
            clear_of_edges = d.ok & (np.abs(margins).min(0) > 1e-9)
            e = tracer.trace_field(th, px, py, wi, record=True)
            valid = e.valid.numpy()
            assert not ((inside != valid) & clear_of_edges).any(), (deg, wi)
            assert not (valid & ~d.ok).any(), (deg, wi)         # and it passes no ray the design tracer lost
            both = inside & valid
            refraction = e.margins.numpy()[-(tracer.S - 1):]    # one row per surface behind the stop
            steady = both & (refraction.min(0) > BRINK)
            assert steady.sum() > 100, (deg, wi)                # the comparison is not empty at any field
            seen += int(steady.sum())
            assert np.hypot(e.x.numpy() - d.x, e.y.numpy() - d.y)[steady].max() < TOL_SAME_FORM, (deg, wi)
            # the Q form (stable sum) and its power form are the same surface
            assert q.ok[both].all(), (deg, wi)
            assert np.hypot(q.x - d.x, q.y - d.y)[steady].max() < TOL_Q_FORM, (deg, wi)
    assert seen > 5000


def test_a_crossing_inside_the_trusted_radius_is_found_wherever_the_search_ended():
    """The rule of the rescue, on the first lens surface: whatever the search returned (nothing, a point far out,
    a point off the surface), a ray that crosses the surface inside its trusted radius gets that crossing; a ray
    that stays in front of the surface all the way through the cylinder of that radius is left alone."""
    _, _, tracer, power_form, _ = both_tracers(strong_lens(2.5))
    px, py = pupil_grid(41)
    th, wi, s = math.radians(38.0), 0, 1
    assert tracer.sd[s] == 0.98 and rescue.trusted_radius(tracer, s) == 1.0      # the larger one: the designed radius
    wide = 1.5 * tracer.r_stop                                  # start points beyond the stop as well: part of the
    x0, y0 = px * wide, py * wide                               # rays never reaches the surface inside its radius
    zero = np.zeros_like(x0)
    m, n = np.full_like(x0, math.sin(th)), np.full_like(x0, math.cos(th))
    d = power_form.trace(x0, y0, zero, zero, m, n, wi, last=s, record=True)
    crosses_inside = d.ok & (d.heights[s] < tracer.sd[s] * (1.0 - 1e-9))
    t_true = (d.y - y0) / m                                     # path length from the stop plane to the surface
    x, y, z = tracer.tensor(x0), tracer.tensor(y0), torch.zeros(len(x0), dtype=tracer.dtype)
    L, M, N = tracer.tensor(zero), tracer.tensor(m), tracer.tensor(n)
    valid = torch.ones(len(x0), dtype=torch.bool)
    # rays that are in front of the surface at every point of their way through the cylinder of the ring (1 um steps,
    # never nearer than 5 um): the rule has nothing to find for them
    ring = 1.0 * (1.0 + rescue.EDGE)
    ts = torch.linspace(0.0, 4.0, 4001, dtype=tracer.dtype)[:, None]
    rows = lambda v: v[None, :].expand(ts.shape[0], -1)
    gap = tracer._F(s, rows(x), rows(y), rows(z), rows(L), rows(M), rows(N), ts.expand(-1, len(x0)))
    in_cylinder = torch.hypot(rows(x) + ts * rows(L), rows(y) + ts * rows(M)) <= ring
    left_alone = ~(in_cylinder & ~(gap < -5e-3)).any(0)
    inside = torch.as_tensor(crosses_inside)
    assert int(inside.sum()) > 300 and int(left_alone.sum()) > 40 and not bool((inside & left_alone).any())

    def found(t) -> float:
        """largest distance of the returned crossing from the true one, over the rays that cross inside"""
        return float(np.abs(t.numpy() - t_true)[crosses_inside].max())

    # the search found nothing
    nothing = torch.full_like(x, math.nan)
    t = rescue.inside_clear_radius(tracer, s, x, y, z, L, M, N, nothing, valid)
    assert found(t) < 5e-9
    assert torch.isnan(t[left_alone]).all()
    # the search ended on a point far outside the radius (5 mm farther along the ray; 7 mm for the rays left alone)
    far = tracer.tensor(np.where(crosses_inside, t_true + 5.0, np.where(left_alone.numpy(), 7.0, math.nan)))
    t = rescue.inside_clear_radius(tracer, s, x, y, z, L, M, N, far, valid)
    assert found(t) < 5e-9
    assert torch.equal(t[left_alone], far[left_alone])          # what the search gave them stays, bit for bit
    # the search was started again and ended inside the radius, but not on the surface
    off = tracer.tensor(np.where(crosses_inside, t_true + 0.02, math.nan))
    assert found(rescue.inside_clear_radius(tracer, s, x, y, z, L, M, N, off, valid, redo=valid)) < 5e-9
    # the search of the tracer itself, which ends with this rule
    first = tracer._first_crossing(s, x, y, z, L, M, N, (tracer.zv[s] - z) / N, valid)
    assert found(first) < 5e-9
    # a crossing that was right (inside the radius, within the residual the tracer accepts) is returned as it is, bit
    # for bit
    on_surface = inside & (tracer._F(s, x, y, z, L, M, N, first).abs() < rescue.F_TOL)
    assert int(on_surface.sum()) == int(inside.sum())
    for redo in (None, valid):
        again = rescue.inside_clear_radius(tracer, s, x, y, z, L, M, N, first, valid, redo=redo)
        assert torch.equal(again[on_surface], first[on_surface])
    # rays that are not followed any more are not touched, and a surface without any radius is left as it is
    t = rescue.inside_clear_radius(tracer, s, x, y, z, L, M, N, nothing, torch.zeros_like(valid))
    assert torch.isnan(t).all()
    tracer.sd[s] = None
    assert rescue.trusted_radius(tracer, s) == 1.0              # the designed radius of the lens file alone
    assert found(rescue.inside_clear_radius(tracer, s, x, y, z, L, M, N, nothing, valid)) < 5e-9
    tracer.pres.surfaces[s].extra.pop("design_radius")
    assert rescue.trusted_radius(tracer, s) is None
    assert rescue.inside_clear_radius(tracer, s, x, y, z, L, M, N, nothing, valid) is nothing


def test_a_ray_that_cuts_a_thin_sliver_gets_the_place_where_it_went_in():
    """z = 0.3 + r^4 / 2 and rays at 45 degrees in the meridian: a ray that starts at the height y0 between 0.2 and
    0.2952 goes into the surface and comes out of it again inside the radius 1, and is in front of the surface when
    it leaves that radius.  Given the place where it comes out, the rule returns the place where it went in."""
    doc = {"name": "ridge", "aperture": {"epd_mm": 1.0}, "fields": {"half_fov_deg": 45.0},
           "wavelengths_um": [0.62, 0.55, 0.47], "primary_um": 0.55,
           "surfaces": [{"radius": "inf", "thickness": 0.3, "is_stop": True, "semi_diameter": 0.5},
                        {"radius": "inf", "thickness": 0.5, "asphere": [0.5], "material": {"n": 1.5, "abbe": 56.0},
                         "design_radius": 1.0},
                        {"radius": "inf", "thickness": 1.0}]}
    tracer = Tracer(Prescription.from_doc(doc), doc["wavelengths_um"])
    s, c = 1, math.sqrt(0.5)
    assert rescue.trusted_radius(tracer, s) == 1.0 and tracer.sd[s] is None and tracer.stable[s] is None
    # the last three slivers are thinner than the steps of the rule's first look along the chord
    y0 = np.array([0.21, 0.24, 0.27, 0.29, 0.295, 0.2952, 0.29527, 0.295275])
    turn = 0.5 ** (1.0 / 3.0)                                   # where the ray runs along the surface

    def root(lo, hi):
        """zero of y^4 / 2 - y + 0.3 + y0 between lo and hi (the ray is on the surface there)"""
        g = lambda v: 0.5 * v ** 4 - v + 0.3 + y0
        up = g(hi) > 0
        for _ in range(200):
            mid = 0.5 * (lo + hi)
            right = (g(mid) > 0) == up
            lo, hi = np.where(right, lo, mid), np.where(right, mid, hi)
        return 0.5 * (lo + hi)

    y_in, y_out = root(y0.copy(), np.full_like(y0, turn)), root(np.full_like(y0, turn), np.ones_like(y0))
    assert (y_in < turn).all() and (turn < y_out).all() and (y_out < 1.0).all()
    t_in, t_out = (y_in - y0) / c, (y_out - y0) / c
    zero = np.zeros_like(y0)
    x, y, z = tracer.tensor(zero), tracer.tensor(y0), tracer.tensor(zero)
    L, M, N = tracer.tensor(zero), tracer.tensor(zero + c), tracer.tensor(zero + c)
    valid = torch.ones(len(y0), dtype=torch.bool)
    given = tracer.tensor(t_out)
    assert float(tracer._F(s, x, y, z, L, M, N, given).abs().max()) < 1e-12        # the given place is on the surface
    for redo in (None, valid):
        t = rescue.inside_clear_radius(tracer, s, x, y, z, L, M, N, given, valid, redo=redo)
        assert np.abs(t.numpy() - t_in).max() < 5e-9
    # a ray that has no place where it comes out (it only touches, or stays in front) is left as the search gave it
    y_free = tracer.tensor(np.array([0.2953, 0.31, 0.4]))
    free = [v[:3] for v in (x, y_free, z, L, M, N)]
    nothing = torch.full_like(y_free, math.nan)
    assert rescue.inside_clear_radius(tracer, s, *free, nothing, valid[:3]) is nothing
    # the tracer itself: its search, and the height at which the traced ray meets the surface
    wide = slice(0, 4)                                          # slivers the search of the tracer starts in front of
    first = tracer._first_crossing(s, x, y, z, L, M, N, (tracer.zv[s] - z) / N, valid)
    assert np.abs(first.numpy() - t_in)[wide].max() < 5e-9
    res = tracer.trace(zero, y0, 0.0, c, c, 1, apertures=False, record=True)
    assert np.abs(res.hit_r.numpy()[s] - y_in)[wide].max() < 5e-9


STOP_BEHIND = [
    ("strong 2.5, stop 0.12 behind", lambda: strong_lens(2.5, -0.12), (0.0, 20.0, 38.0, 45.0)),
    ("strong 2.5, stop 0.20 behind", lambda: strong_lens(2.5, -0.20), (0.0, 20.0, 38.0, 45.0)),
    ("strong 4.0, stop 0.12 behind", lambda: strong_lens(4.0, -0.12), (0.0, 20.0, 38.0, 45.0)),
    ("plain, stop 0.25 behind", lambda: plain_lens(-0.25), (0.0, 15.0, 30.0, 40.0)),
    ("plain, conic, stop 0.25 behind", lambda: plain_lens(-0.25, None, -0.6), (0.0, 15.0, 30.0, 40.0)),
    ("plain, clear radius, stop 0.25 behind", lambda: plain_lens(-0.25, 1.2), (0.0, 15.0, 30.0, 40.0)),
    ("plain, clear radius, conic, stop 0.25 behind", lambda: plain_lens(-0.25, 1.2, -0.6), (0.0, 15.0, 30.0, 40.0)),
    ("plain, stop 0.05 behind", lambda: plain_lens(-0.05), (0.0, 15.0, 30.0, 40.0)),
]


@pytest.mark.parametrize("label, make, fields", STOP_BEHIND, ids=[c[0] for c in STOP_BEHIND])
def test_the_stop_plane_can_lie_behind_the_first_vertex(label, make, fields):
    """A negative thickness after the stop: the rays are launched from the stop plane, behind the first lens surface
    (inside its glass, as the numbers go).  Each of them is traced back to the place where it came through that
    surface, and from there the engine gives the rays of the design tracer."""
    _, _, tracer, power_form, _ = both_tracers(make())
    assert tracer.zv[1] < 0.0
    seen = behind = 0
    for r in traced(tracer, power_form, fields):
        assert not ((r.inside != r.valid) & r.clear_of_edges).any(), r.at
        assert not (r.valid & ~r.d.ok).any(), r.at              # and it passes no ray the design tracer lost
        if r.steady.any():
            assert r.dev[r.steady].max() < TOL_SAME_FORM, r.at
        seen += int(r.steady.sum())
        behind += r.behind
    assert seen > 3000 and behind > 2000                        # rays were compared, and they did start behind


def test_chief_rays_with_the_stop_plane_behind_the_first_vertex():
    _, _, tracer, power_form, _ = both_tracers(strong_lens(2.5, -0.12))
    th = np.radians(np.linspace(0.0, 45.0, 91))
    zero = np.zeros_like(th)
    for wi in (0, 1, 2):
        c = tracer.chief_rays(th, wi)
        d = power_form.trace(zero, zero, zero, zero, np.sin(th), np.cos(th), wi)
        v = c.valid.numpy()
        assert (v == d.ok).all() and v.sum() > 70 and v[:71].all()          # every field of the design (to 35 deg)
        assert np.abs(c.y.numpy() - d.y)[v].max() < TOL_SAME_FORM


@pytest.mark.parametrize("strength, stop_thickness", [(1.0, 0.05), (2.5, 0.05), (2.5, -0.12)])
def test_surfaces_without_a_clipping_aperture_keep_their_designed_radius(strength, stop_thickness):
    """A lens file that names no clear aperture: the surfaces carry the radius their terms were made for.  Inside
    those radii the engine gives the rays of the design tracer -- it loses none and passes none that the design
    tracer lost (a very oblique ray can cut a thin sliver at the rim of a strong surface; its crossing is where it
    goes into the surface)."""
    doc, rep, tracer, power_form, _ = both_tracers(strong_lens(strength, stop_thickness, clip=False, fields=(0.0, 10.0, 20.0)))
    assert all("semi_diameter" not in e for e in doc["surfaces"][1:])
    assert [e.get("design_radius") for e in doc["surfaces"]] == [None] + NORM_RADII
    assert all(v is None for v in tracer.sd[1:]) and trusted_radii(tracer)[1:] == NORM_RADII
    seen = 0
    for r in traced(tracer, power_form, (0.0, 20.0, 38.0, 45.0)):
        assert not (r.within_d & r.inside & ~r.valid).any(), r.at            # inside the radii the engine loses no ray
        assert not (r.valid & r.within_e & ~r.d.ok).any(), r.at               # and passes none the design tracer lost
        same = r.steady & r.within_d & r.within_e
        if same.any():
            assert r.dev[same].max() < TOL_SAME_FORM, r.at
        seen += int(same.sum())
    assert seen > 3000


@pytest.mark.parametrize("strength, n_p", [(2.5, 48), (4.0, 96)])
def test_the_bundles_weigh_the_cells_at_an_aperture_as_the_design_tracer_does(strength, n_p):
    """The wave-front tables trace five rays per pupil cell without apertures, also in the cells an aperture cuts:
    part of those rays crosses a surface just outside its clear radius.  At a vignetted field every covered cell
    whose rays stay inside the trusted radii has the weight (the area it takes on the reference sphere) and the
    image point of the design tracer."""
    eps = 0.002                                                 # the offsets of trace_bundles
    offs = [(0.0, 0.0), (eps, 0.0), (-eps, 0.0), (0.0, eps), (0.0, -eps)]
    _, _, tracer, _, q_form = both_tracers(strong_lens(strength))
    radii = trusted_radii(tracer)
    z_ref = tracer.z_image
    z_xp = tracer.pres.paraxial(tracer.wavelengths_um[1])["z_exit_pupil"]
    Px, Py, _ = bundle_grid(n_p)
    th, wi = math.radians(38.0), 0
    out = trace_bundles(tracer, [th], [wi], z_ref, z_xp, n_p=n_p)
    f, amp, jac_e = out["f"][0], out["amp"][0], out["jac"][0].astype(np.float64)
    covered = f > 0
    assert 0.5 * len(Px) < covered.sum() < len(Px)              # the field is vignetted
    assert np.isfinite(amp[covered]).all() and (amp[covered] >= 0).all()
    one = np.ones(1)
    chief = q_form.trace(0 * one, 0 * one, 0 * one, 0 * one, one * math.sin(th), one * math.cos(th), wi, z_end=z_ref)
    pcy, rq = float(chief.y[0]), (z_ref - z_xp) / float(chief.N[0])        # centre and radius of the reference sphere
    sx, sy, traced_q, rel, moved = [], [], [], [], []
    for ox, oy in offs:
        x0, y0 = (Px + ox) * tracer.r_stop, (Py + oy) * tracer.r_stop
        zero = np.zeros_like(x0)
        m, n = np.full_like(x0, math.sin(th)), np.full_like(x0, math.cos(th))
        q = q_form.trace(x0, y0, zero, zero, m, n, wi, record=True, z_end=z_ref)
        e = tracer.trace(x0, y0, zero, m, n, wi, z_end=z_ref, apertures=False, record=True)
        dx, dy = q.x, q.y - pcy                                 # the ray back to the reference sphere
        b = q.L * dx + q.M * dy
        tau = -b - np.sqrt(np.maximum(b * b - (dx * dx + dy * dy - rq * rq), 0.0))
        vx, vy, vz = -(q.x + tau * q.L), pcy - (q.y + tau * q.M), -tau * q.N
        vn = np.sqrt(vx * vx + vy * vy + vz * vz)
        sx.append(vx / vn)
        sy.append(vy / vn)
        traced_q.append(q.ok)
        with np.errstate(invalid="ignore"):
            rel.append(np.max([e.hit_r.numpy()[s] / radii[s] for s in range(1, tracer.S)], axis=0))
        moved.append(np.hypot(e.x.numpy() - q.x, e.y.numpy() - q.y))
    jac_q = np.abs((sx[1] - sx[2]) * (sy[3] - sy[4]) - (sx[3] - sx[4]) * (sy[1] - sy[2])) / (2 * eps) ** 2
    with np.errstate(invalid="ignore"):
        inside = (covered & np.all(traced_q, axis=0) & np.isfinite(jac_q) & (jac_q > 0)
                  & (np.max(rel, axis=0) <= 1.0))               # all five rays inside the trusted radii
    assert inside.sum() > 0.97 * covered.sum()
    assert np.abs(jac_e / jac_q - 1.0)[inside].max() < 1e-4     # (the table is single precision)
    assert np.max(moved, axis=0)[inside].max() < TOL_SAME_FORM


def test_a_30th_order_surface_is_summed_without_loss_of_digits():
    """Powers of r up to 30 cancel to the departure of the surface; summed as powers, the height is rough by more
    than the residual the tracer accepts for a crossing.  The engine sums the same polynomial as a series whose
    terms are as small as the departure, and goes on beyond the trusted radius with the height and the slope the
    surface has there."""
    tracer = both_tracers(strong_lens(4.0))[2]
    assert [None if t is None else len(t[1]) for t in tracer.stable] == [None] + [N_ASPH + 1] * 6
    for s in (1, 6):
        A = tracer.coef[s][2]
        R = rescue.trusted_radius(tracer, s)
        assert len(A) == N_ASPH and A[-1] != 0.0 and R == NORM_RADII[s - 1]
        worst = worst_powers = 0.0
        for r in np.linspace(0.3 * R, R, 60):
            r2 = float(r) * float(r)
            exact = sum(Fraction(a) * Fraction(r2) ** (m + 1) for m, a in enumerate(A))
            part, slope = rescue.series(tracer.stable[s], tracer.tensor([r2]))
            worst = max(worst, abs(float(Fraction(float(part[0])) - exact)))
            exact_slope = sum((m + 1) * Fraction(a) * Fraction(r2) ** m for m, a in enumerate(A))
            assert abs(float(Fraction(float(slope[0])) - exact_slope)) < 1e-12
            power, summed = 1.0, 0.0
            for a in A:
                summed = summed + a * power * r2
                power = power * r2
            worst_powers = max(worst_powers, abs(float(Fraction(summed) - exact)))
        assert worst < 2e-15 < 1e-11 < worst_powers             # [mm]
        # the height the tracer uses is the conic base plus that series
        r2 = tracer.tensor([0.49 * R * R])
        c, k = tracer.coef[s][0], tracer.coef[s][1]
        base = c * r2 / (1.0 + torch.sqrt(1.0 - (1.0 + k) * c * c * r2))
        assert float((tracer._sag(s, r2)[0] - base - rescue.series(tracer.stable[s], r2)[0]).abs()) < 1e-15
        # beyond the trusted radius: the height and the slope of the edge, in r^2
        x1 = R * R
        beyond = tracer.tensor([x1, x1 * (1.0 + 1e-12), x1 * 1.02, x1 * 1.1, x1 * 1.5])
        part, slope = rescue.series(tracer.stable[s], beyond)
        assert torch.equal(slope, slope[0].expand(5))
        assert float((part - (part[0] + slope[0] * (beyond - x1))).abs().max()) < 1e-15
    # a surface with nothing above r^16, with or without a radius, is summed in powers as it always was
    plain = both_tracers(plain_lens(-0.25, 1.2))[2]
    assert plain.stable == [None, None, None]
    gentle = strong_lens()
    for surface in gentle.surfaces[1:]:
        surface.q_coeffs = surface.q_coeffs[:7]                 # r^4 .. r^16
    assert both_tracers(gentle)[2].stable == [None] * 7


def test_higher_terms_count_in_the_hash_and_lower_lenses_keep_theirs():
    low = {"name": "x", "aperture": {"epd_mm": 1.6}, "fields": {"half_fov_deg": 20.0},
           "wavelengths_um": [0.62, 0.55, 0.47], "primary_um": 0.55,
           "surfaces": [{"radius": "inf", "thickness": 0.0, "is_stop": True, "semi_diameter": 0.8},
                        {"radius": 3.0, "thickness": 0.7, "conic": -0.2, "asphere": [-0.01, 0.002, 0.0, 0.0, 0.0, 0.0, 3e-4],
                         "material": {"n": 1.5445, "abbe": 55.98}, "semi_diameter": 1.0},
                        {"radius": -8.0, "thickness": 4.0, "asphere": {"A2": 0.001, "A6": -1e-4}}]}

    def with_list(values):
        doc = {**low, "surfaces": [dict(e) for e in low["surfaces"]]}
        doc["surfaces"][1]["asphere"] = values
        return Prescription.from_doc(doc).optical_hash()

    base = Prescription.from_doc(low).optical_hash()
    # a lens up to r^16 keeps the hash it had before the engine held higher terms (the two values are those of the
    # renderer as it was): tables made for such a lens are found again
    assert base == "f84aa3f1c5f3ff0de9e413905e932a602846b8e3ff0ff01964ec0d6e70cbee25"
    assert Prescription.from_doc(low).optical_hash(0.8) == "eef90a9ef5d2c98224718bff1f9b5521b688fdf92162139374b7c6403497c7a1"
    seven = low["surfaces"][1]["asphere"]
    assert with_list(seven + [0.0] * 7) == base                 # zeros above r^16 are not part of the hash
    assert with_list(seven + [0.0] * 6 + [1e-18]) != base       # a 30th-order term is, however small
    assert with_list(seven + [0.0] * 6 + [1e-18]) != with_list(seven + [0.0] * 6 + [2e-18])
    with pytest.raises(ValueError):
        with_list(seven + [0.0] * 8)                            # r^32 does not exist in the format
    # the designed radius of a surface is part of the lens: it is read, written again and counted in the hash
    doc = both_tracers(strong_lens())[0]
    pres = Prescription.from_doc(doc)
    assert [s.extra.get("design_radius") for s in pres.surfaces] == [None] + NORM_RADII
    again = Prescription.from_doc(pres.to_doc())
    assert [s.extra.get("design_radius") for s in again.surfaces] == [None] + NORM_RADII
    assert again.optical_hash() == pres.optical_hash()
    bare = {**doc, "surfaces": [{k: v for k, v in e.items() if k != "design_radius"} for e in doc["surfaces"]]}
    other = {**doc, "surfaces": [dict(e) for e in doc["surfaces"]]}
    other["surfaces"][1]["design_radius"] = 1.01
    assert Prescription.from_doc(bare).optical_hash() != pres.optical_hash()
    assert Prescription.from_doc(other).optical_hash() != pres.optical_hash()
