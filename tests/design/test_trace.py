# -*- coding: utf-8 -*-
"""Ray tracing against cases that can be checked by hand: thick-lens and matrix formulas, ray aiming with the
stop inside the lens, finite object distance, special surfaces, failure reporting."""
import math

import numpy as np
import pytest

import helpers as H
from lensrestore.design.materials import ModelGlass
from lensrestore.design.model import ApertureSpec, DesignError, FieldSpec, LensDesign, OutOfScopeError, Surface
from lensrestore.design.surfaces import qcon_to_power_terms
from lensrestore.design.trace import FAIL_MISS, FAIL_TIR, OpticalModel, edge_coverage, reversed_design


def abcd(surfaces, n_of):
    """Independent paraxial matrix of a list of (curvature, thickness, index after) from the first surface to
    the last surface.  ``n_of``: indices after each surface (index before the first = 1)."""
    m = np.eye(2)
    n = 1.0
    for i, (c, t, n2) in enumerate(surfaces):
        m = np.array([[1.0, 0.0], [-(n2 - n) * c, 1.0]]) @ m
        if i < len(surfaces) - 1:
            m = np.array([[1.0, t / n2], [0.0, 1.0]]) @ m
        n = n2
    return m


def sphere_trace(y: float, surfaces) -> float:
    """Height at which a ray that enters parallel to the axis at height ``y`` meets the plane behind the last of
    ``surfaces`` = [(radius, thickness to the next vertex, index behind), ...]: exact meridional trace through
    spheres with the textbook formulas (sphere intersection in closed form, vector form of the law of refraction)."""
    z, m, n_dir, n0 = -1.0e3, 0.0, 1.0, 1.0          # start far in front; direction (m, n_dir) in the y-z plane
    zv = 0.0
    for radius, thick, n1 in surfaces:
        cz = zv + radius                               # centre of the sphere
        oy, oz = y, z - cz
        b = oy * m + oz * n_dir
        c = oy * oy + oz * oz - radius * radius
        disc = math.sqrt(b * b - c)
        t = -b - disc if radius > 0 else -b + disc     # the crossing on the side of the vertex
        y, z = y + t * m, z + t * n_dir
        ny, nz = (y - 0.0) / radius, (z - cz) / radius # unit normal, pointing away from the centre
        if nz > 0:                                     # against the ray
            ny, nz = -ny, -nz
        mu = n0 / n1
        cos_i = -(m * ny + n_dir * nz)
        cos_t = math.sqrt(1.0 - mu * mu * (1.0 - cos_i * cos_i))
        m, n_dir = mu * m + (mu * cos_i - cos_t) * ny, mu * n_dir + (mu * cos_i - cos_t) * nz
        n0, zv = n1, zv + thick
    return y + (zv - z) * m / n_dir


def test_singlet_focal_lengths_match_the_thick_lens_formula():
    lens = H.singlet()
    m = OpticalModel(lens)
    for wi, wl in enumerate(lens.wavelengths_um):
        n = float(H.bk7().n(wl))
        r1, r2, t = 50.0, -50.0, 5.0
        power = (n - 1) * (1 / r1 - 1 / r2 + (n - 1) * t / (n * r1 * r2))
        p = m.paraxial(wi)
        assert p["efl"] == pytest.approx(1 / power, rel=1e-13)
        assert p["bfl"] == pytest.approx((1 / power) * (1 - (n - 1) * t / (n * r1)), rel=1e-13)
    # a real ray close to the axis crosses the axis at the paraxial focus
    h = 1e-4
    r = m.trace_launch(0.0, np.array([0.0]), np.array([h]), 1, z_end=m.zv[-1])
    assert -r.y[0] / (r.M[0] / r.N[0]) == pytest.approx(m.paraxial()["bfl"], rel=1e-7)
    assert m.z_ep == 0.0 and m.r_stop == 5.0 and m.r_ep == 5.0             # stop in front: it is the entrance pupil


def test_cemented_doublet_matches_the_matrix_formulas():
    lens = H.doublet()
    m = OpticalModel(lens)
    nd1, nd2 = float(H.bk7().n(H.D)), float(H.f2().n(H.D))
    mat = abcd([(1 / 61.47, 6.0, nd1), (-1 / 44.64, 2.5, nd2), (-1 / 129.94, 0.0, 1.0)], None)
    efl, bfl = -1 / mat[1, 0], -mat[0, 0] / mat[1, 0]
    p = m.paraxial()
    assert p["efl"] == pytest.approx(efl, rel=1e-13) and p["bfl"] == pytest.approx(bfl, rel=1e-13)
    assert 80.0 < efl < 110.0                                              # a positive doublet of about 100 mm
    # crown + flint: the focal lengths at C and F differ less than those of the singlet (scaled to the same EFL)
    spread = abs(m.paraxial(0)["efl"] - m.paraxial(2)["efl"])
    s = OpticalModel(H.singlet())
    assert spread < 0.5 * abs(s.paraxial(0)["efl"] - s.paraxial(2)["efl"]) * efl / s.efl


def test_ray_aiming_with_the_stop_between_the_elements():
    lens = H.triplet_stop_inside()
    m = OpticalModel(lens)
    assert m.stop == 4 and not m._plain_front_stop
    # entrance pupil from an independent matrix of the front group
    g1, g2 = lens.materials[lens.surfaces[0].material], lens.materials[lens.surfaces[2].material]
    n1, n2 = float(g1.n(H.D)), float(g2.n(H.D))
    front = abcd([(1 / 22.01359, 3.25896, n1), (-1 / 435.76044, 6.00755, 1.0), (-1 / 22.21328, 0.99997, n2),
                  (1 / 20.29192, 0.0, 1.0)], None)
    front = np.array([[1.0, 2.0], [0.0, 1.0]]) @ front                    # 2.0 mm of air to the stop
    assert m.z_ep == pytest.approx(front[0, 1] / front[0, 0], rel=1e-12)
    assert m.r_stop_paraxial == pytest.approx(abs(front[0, 0]) * 5.0, rel=1e-12)    # EPD 10 mm, paraxial rim ray
    # the stop itself is as large as the real rim ray of the entrance pupil needs: a design program that is given
    # a pupil diameter lets exactly that ray pass the rim of the stop
    rim = m.trace_launch(0.0, np.array([0.0]), np.array([5.0]), m.primary, last=m.stop)
    assert m.stop_sized_by == "real marginal ray" and m.r_stop == pytest.approx(float(rim.y[0]), rel=1e-14)
    assert 1.005 < m.r_stop / m.r_stop_paraxial < 1.02 and m.r_ep == pytest.approx(5.0, rel=1e-12)
    spheres = sphere_trace(5.0, [(22.01359, 3.25896, n1), (-435.76044, 6.00755, 1.0), (-22.21328, 0.99997, n2),
                                 (20.29192, 2.0, 1.0)])
    assert m.r_stop == pytest.approx(spheres, rel=1e-12)                 # an independent trace through four spheres
    for deg in (0.0, 10.0, 14.0):
        fv = math.radians(deg)
        for wi in range(3):
            c = m.chief_launch(np.array([fv]), wi)
            assert c[2][0]
            at_stop = m.trace_launch(fv, c[0], c[1], wi, last=m.stop)
            assert abs(at_stop.x[0]) < 1e-9 and abs(at_stop.y[0]) < 1e-9   # chief ray through the stop centre
            phi = np.linspace(0, 2 * np.pi, 12, endpoint=False)
            u, v, ok = m.aim_stop(fv, m.r_stop * np.cos(phi), m.r_stop * np.sin(phi), wi)
            assert ok.all()
            rim = m.trace_launch(fv, u, v, wi, last=m.stop)
            assert np.max(np.abs(np.hypot(rim.x, rim.y) - m.r_stop)) < 1e-9  # marginal rays on the rim
    # the chief ray of a small field crosses the axis in object space at the paraxial entrance pupil
    fv = 1e-4
    c = m.chief_launch(np.array([fv]), 1)
    y_at_launch = c[1][0]                                                   # launch plane is the entrance pupil plane
    assert abs(y_at_launch) < 1e-9 and m.z_launch == pytest.approx(m.z_ep)
    # at 14 degrees the real pupil is displaced from the paraxial one (pupil aberration): the aiming found it
    c14 = m.chief_launch(np.array([math.radians(14.0)]), 1)
    assert 1e-4 < abs(c14[1][0]) < 1.0
    # field given as real image height
    lens2 = H.triplet_stop_inside()
    hmax = abs(m.chief(np.array([math.radians(14.0)])).y[0])
    lens2.fields = FieldSpec("real_image_height", [0, 0], [0, hmax])
    assert math.degrees(OpticalModel(lens2).max_field()) == pytest.approx(14.0, abs=1e-8)
    lens3 = H.triplet_stop_inside()
    lens3.fields = FieldSpec("paraxial_image_height", [0, 0], [0, m.efl * math.tan(math.radians(14.0))])
    assert math.degrees(OpticalModel(lens3).max_field()) == pytest.approx(14.0, abs=1e-9)


def test_finite_object_distance():
    lens = H.singlet()
    lens.object_distance = 200.0
    lens.fields = FieldSpec("object_height", [0, 0], [0, 10.0])
    lens.aperture = ApertureSpec("object_na", 0.02)
    lens.surfaces[-1].thickness = 62.0
    m = OpticalModel(lens)
    n = float(H.bk7().n(H.D))
    # stop 2 mm in front of the lens: object -> first lens surface is 202 mm
    mat = abcd([(1 / 50.0, 5.0, n), (-1 / 50.0, 0.0, 1.0)], None)
    y, nu = 202.0, 1.0                                                      # axial ray of unit slope at the lens
    y2, nu2 = mat[0, 0] * y + mat[0, 1] * nu, mat[1, 0] * y + mat[1, 1] * nu
    p = m.paraxial()
    assert p["image_distance"] == pytest.approx(-y2 / nu2, rel=1e-12)
    assert p["magnification"] == pytest.approx(nu / nu2, rel=1e-12) and p["magnification"] < 0   # inverted image
    # a real chief ray of a tiny object height lands at magnification x height on the paraxial image plane
    lens.surfaces[-1].thickness = float(p["image_distance"])
    m = OpticalModel(lens)
    ch = m.chief(np.array([1e-3]))
    assert ch.y[0] == pytest.approx(-p["magnification"] * 1e-3, rel=1e-5)   # object at -fv -> image at +|m| fv
    # numerical aperture: the real marginal ray leaves the object point with sin(angle) = NA
    u, v, ok = m.aim_stop(0.0, np.array([0.0]), np.array([m.r_stop]), 1)
    r = m.launch(0.0, u, v)
    assert ok[0] and r[4][0] == pytest.approx(math.sin(math.atan(math.tan(math.asin(0.02)))), rel=1e-6)
    # angle fields with a finite object: object height = tan(angle) x distance to the entrance pupil
    lens.fields = FieldSpec("angle", [0, 0], [0, 3.0])
    assert OpticalModel(lens).max_field() == pytest.approx(math.tan(math.radians(3.0)) * 200.0, rel=1e-12)
    lens.object_distance = -5.0
    with pytest.raises(OutOfScopeError):
        OpticalModel(lens)


def test_perfect_lens_has_equal_optical_paths():
    """Fermat: every ray of the aberration-free lens has the same optical path to the focus."""
    m = OpticalModel(H.perfect_lens())
    assert m.efl == pytest.approx(30.0, rel=1e-12)
    y = np.linspace(-1.0, 1.0, 21)
    r = m.trace_launch(0.0, np.zeros(21), y, 0)
    assert r.ok.all() and np.max(np.abs(r.y)) < 1e-11
    assert np.max(np.abs(r.opl - r.opl[10])) < 1e-11


def test_qcon_surface_traces_like_its_even_asphere_form():
    q, rn = [-0.02, 0.004, -0.001, 0.0005], 1.3
    def lens_with(surface):
        g = ModelGlass("G", 1.5445, 55.98)
        return LensDesign(name="q", surfaces=[
            Surface(thickness=0.05, is_stop=True, semi_diameter=0.9),
            surface,
            Surface(curvature=-1 / 6.0, thickness=4.6)],
            aperture=ApertureSpec("epd", 1.8), fields=FieldSpec("angle", [0, 0], [0, 15.0]),
            wavelengths_um=[0.62, 0.55, 0.47], primary_index=1, materials={"G": g})
    a = OpticalModel(lens_with(Surface(kind="qcon", curvature=1 / 3.0, conic=-0.4, q_coeffs=q, norm_radius=rn,
                                       thickness=0.8, material="G")))
    b = OpticalModel(lens_with(Surface(kind="even_asphere", curvature=1 / 3.0, conic=-0.4,
                                       terms=qcon_to_power_terms(q, rn), thickness=0.8, material="G")))
    assert a.efl == pytest.approx(b.efl, rel=1e-14)
    fv = math.radians(15.0)
    sa, sb = a.stop_bundle(fv, 1, 16), b.stop_bundle(fv, 1, 16)
    assert np.max(np.abs(sa.y - sb.y)) < 1e-12 and np.max(np.abs(sa.opd - sb.opd)) < 1e-12
    assert sa.solid_angle == pytest.approx(sb.solid_angle, rel=1e-10)


def test_odd_asphere_and_strong_asphere_intersections_lie_on_the_surface():
    g = ModelGlass("G", 1.5445, 55.98)
    odd = Surface(kind="odd_asphere", curvature=1 / 2.5, conic=-0.8, terms={3: 0.02, 4: -0.05, 5: 0.01, 6: 0.004},
                  thickness=0.7, material="G")
    strong = Surface(kind="even_asphere", curvature=1 / 1.3, conic=-4.0,
                     terms={4: -0.3, 6: 0.25, 8: -0.12, 10: 0.03, 12: -0.004}, thickness=3.0)
    lens = LensDesign(name="odd", surfaces=[Surface(thickness=0.2, is_stop=True, semi_diameter=0.8), odd, strong],
                      aperture=ApertureSpec("epd", 1.6), fields=FieldSpec("angle", [0, 0], [0, 25.0]),
                      wavelengths_um=[0.55], primary_index=0, materials={"G": g})
    m = OpticalModel(lens)
    rng = np.random.default_rng(3)
    n = 400
    x, y = rng.uniform(-0.8, 0.8, n), rng.uniform(-0.8, 0.8, n)
    th = rng.uniform(0, math.radians(25.0), n)
    for j in (1, 2):
        r = m.trace(x, y, np.zeros(n), np.zeros(n), np.sin(th), np.cos(th), 0, last=j)
        ok = r.ok
        assert ok.mean() > 0.95
        z_local = r.z[ok] - m.zv[j]
        sag = m.sag[j].sag(np.hypot(r.x[ok], r.y[ok]))
        assert np.max(np.abs(z_local - sag)) < 1e-11                         # the points are on the surface
    # an odd asphere with even powers only is the even asphere
    e1 = Surface(kind="odd_asphere", curvature=0.3, conic=-1.0, terms={4: 0.01, 6: -0.002}, thickness=1.0, material="G")
    e2 = Surface(kind="even_asphere", curvature=0.3, conic=-1.0, terms={4: 0.01, 6: -0.002}, thickness=1.0, material="G")
    out = []
    for s in (e1, e2):
        lens.surfaces[1] = s
        out.append(OpticalModel(lens).stop_bundle(0.3, 0, 12).y)
    assert np.array_equal(out[0], out[1])


def test_failed_rays_are_reported_not_hidden():
    g = ModelGlass("G", 1.7, 0.0)
    lens = LensDesign(name="ball", surfaces=[
        Surface(curvature=1 / 2.0, thickness=4.0, material="G", is_stop=True, semi_diameter=1.0),
        Surface(curvature=-1 / 2.0, thickness=2.0)],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0], [0]),
        wavelengths_um=[0.55], primary_index=0, materials={"G": g})
    m = OpticalModel(lens)
    y = np.array([0.0, 1.0, 1.9, 2.5, 5.0])
    r = m.trace(np.zeros(5), y, np.full(5, -1.0), np.zeros(5), np.zeros(5), np.ones(5), 0)
    assert r.ok.tolist() == [True, True, True, False, False]
    assert r.fail_surface.tolist() == [-1, -1, -1, 0, 0] and r.fail_kind[3] == FAIL_MISS   # beyond the sphere
    # total internal reflection: a steep ray inside glass meeting a plane exit face
    slab = LensDesign(name="slab", surfaces=[
        Surface(thickness=1.0, material="G", is_stop=True, semi_diameter=1.0), Surface(thickness=1.0)],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0], [0]),
        wavelengths_um=[0.55], primary_index=0, materials={"G": g})
    ms = OpticalModel(slab)
    ang = np.radians([10.0, 30.0, 40.0])                                      # inside the glass; critical angle 36 deg
    r = ms.trace(np.zeros(3), np.zeros(3), np.full(3, 0.5), np.zeros(3), np.sin(ang), np.cos(ang), 0, first=1)
    assert r.ok.tolist() == [True, True, False] and r.fail_surface[2] == 1 and r.fail_kind[2] == FAIL_TIR
    assert r.M[0] == pytest.approx(1.7 * math.sin(ang[0]), rel=1e-13)        # Snell
    # a chief ray that does not exist is an error with a plain message
    with pytest.raises(DesignError) as e:
        OpticalModel(H.singlet()).stop_bundle(math.radians(89.0), 1, 8)       # 2 mm behind the stop: 114 mm off axis
    assert "주광선" in str(e.value)


def test_snell_and_optical_path_at_a_plane_surface():
    g = ModelGlass("G", 1.5, 0.0)
    lens = LensDesign(name="plate", surfaces=[
        Surface(thickness=3.0, material="G", is_stop=True, semi_diameter=5.0), Surface(thickness=2.0)],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0], [0]),
        wavelengths_um=[0.55], primary_index=0, materials={"G": g})
    m = OpticalModel(lens)
    th = math.radians(30.0)
    r = m.trace(np.zeros(1), np.zeros(1), np.zeros(1), np.zeros(1), [math.sin(th)], [math.cos(th)], 0)
    thg = math.asin(math.sin(th) / 1.5)
    assert r.y[0] == pytest.approx(3.0 * math.tan(thg) + 2.0 * math.tan(th), rel=1e-13)
    assert r.opl[0] == pytest.approx(1.5 * 3.0 / math.cos(thg) + 2.0 / math.cos(th), rel=1e-13)
    assert r.M[0] == pytest.approx(math.sin(th), rel=1e-13)


def test_edge_coverage_of_a_cell():
    d = np.array([-2.0, -0.5, 0.0, 0.25, 0.5, 2.0])
    assert np.allclose(edge_coverage(d, np.ones(6), np.zeros(6)), [0, 0, 0.5, 0.75, 1, 1])     # edge parallel to a side
    diag = edge_coverage(np.array([0.0, 0.5, 1.0]), np.ones(3), np.ones(3))                    # edge along the diagonal
    assert np.allclose(diag, [0.5, 0.875, 1.0])


def test_reversed_lens_images_back_to_the_object_side():
    lens = H.triplet_stop_inside()
    m = OpticalModel(lens)
    rev = OpticalModel(reversed_design(lens, m.r_stop))
    assert rev.efl == pytest.approx(m.efl, rel=1e-12)                        # same focal length from both sides
    assert rev.r_stop == m.r_stop and rev.stop == len(lens.surfaces) - 1 - m.stop
    # a ray traced forward and then backwards along itself returns to its start direction
    fv = math.radians(10.0)
    c = m.chief(np.array([fv]))
    back = rev.trace(np.zeros(1), -c.y, np.full(1, -lens.surfaces[-1].thickness), np.zeros(1), c.M, c.N, 1)
    assert back.ok[0] and math.degrees(math.asin(abs(back.M[0]))) == pytest.approx(10.0, abs=1e-9)


def test_how_large_the_stop_is():
    """A file gives the size of the beam (a pupil diameter or an F-number) or the size of the stop itself.  With the
    stop inside the lens the stop is as large as the REAL rim ray of the entrance pupil needs, the way design
    programs size it; a file that says its rays are aimed paraxially keeps the paraxial size."""
    front = OpticalModel(H.singlet())                             # a plane stop in front: the stop is the pupil
    assert front._plain_front_stop and front.stop_sized_by == "paraxial ray"
    assert front.r_stop == front.r_stop_paraxial == front.r_ep
    for mode in (None, "off", "real"):
        lens = H.triplet_stop_inside()
        lens.ray_aiming_in_file = mode
        m = OpticalModel(lens)
        assert m.stop_sized_by == "real marginal ray" and m.r_stop > m.r_stop_paraxial and m.r_ep == pytest.approx(5.0)
    lens = H.triplet_stop_inside()
    lens.ray_aiming_in_file = "paraxial"
    p = OpticalModel(lens)
    assert p.stop_sized_by == "paraxial ray" and p.r_stop == p.r_stop_paraxial
    lens = H.triplet_stop_inside()
    lens.aperture = ApertureSpec("float_by_stop", 0.0)            # the file gives the stop
    f = OpticalModel(lens)
    assert f.stop_sized_by == "file" and f.r_stop == f.r_stop_paraxial == 3.6
    lens = H.triplet_stop_inside()
    lens.aperture = ApertureSpec("image_fno", 5.0)                # an F-number: the pupil is EFL / F-number
    g = OpticalModel(lens)
    assert g.r_ep == pytest.approx(g.efl / 10.0, rel=1e-12) and g.stop_sized_by == "real marginal ray"
    rim = g.trace_launch(0.0, np.array([0.0]), np.array([g.r_ep]), g.primary, last=g.stop)
    assert g.r_stop == pytest.approx(float(rim.y[0]), rel=1e-14) and g.r_stop > g.r_stop_paraxial
    # the rim ray of the stop then has a slightly smaller F-number than the paraxial one
    u, v, ok = g.aim_stop(0.0, np.array([0.0]), np.array([g.r_stop]), g.primary)
    assert ok[0] and abs(v[0]) == pytest.approx(g.r_ep, rel=1e-9)
