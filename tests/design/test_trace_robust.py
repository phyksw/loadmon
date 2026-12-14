# -*- coding: utf-8 -*-
"""Ray tracing where it used to give up: edge rays of a strong asphere, image-height fields whose start value has
no chief ray, an object very far away, an image plane on a dummy plane, a material without an index; and the
messages that say how far the chief rays go and where they are lost."""
import math

import numpy as np
import pytest

import helpers as H
from lensrestore.design import build_library
from lensrestore.design import check as CK
from lensrestore.design import metrics as MT
from lensrestore.design import trace as TR
from lensrestore.design.codev import parse_seq
from lensrestore.design.materials import ModelGlass
from lensrestore.design.model import ApertureSpec, DesignError, FieldSpec, LensDesign, Surface
from lensrestore.design.trace import FAR_OBJECT_MM, OpticalModel

QUICK = dict(rel_fields=(0.0, 0.7, 1.0), freqs=(20.0, 40.0), n_pupil=24, n_pupil_max=32)


def dome_lens(fields, kind: str = "angle", back_q: float = 0.0) -> LensDesign:
    """A weak dome (index 1.02) in front of a singlet.  The centre of its spherical front is 14 mm behind the
    stop and its radius is 6 mm, so chief rays beyond asin(6 / 14) = 25.38 degrees miss it.  The image plane lies
    far behind the focus: the start value of a search by image height (atan(height / focal length)) for the
    field of 15 degrees is then beyond that end.

    ``back_q``: first Q-con coefficient of the last surface (normalisation radius 5.6 mm); it bends the outer
    chief rays outwards, so the image heights grow with it."""
    g1, g2 = ModelGlass("DOME", 1.02, 0.0), ModelGlass("CROWN", 1.5, 0.0)
    fields = [float(v) for v in fields]
    back = (Surface(kind="qcon", curvature=-1 / 50.0, q_coeffs=[back_q], norm_radius=5.6, thickness=110.0,
                    file_index=5, comment="LENS BACK") if back_q else
            Surface(curvature=-1 / 50.0, thickness=110.0, file_index=5, comment="LENS BACK"))
    return LensDesign(name="dome", surfaces=[
        Surface(thickness=8.0, is_stop=True, semi_diameter=0.5, file_index=1, comment="STOP"),
        Surface(curvature=1 / 6.0, thickness=2.0, material="DOME", file_index=2, comment="DOME FRONT"),
        Surface(thickness=1.0, file_index=3, comment="DOME BACK"),
        Surface(curvature=1 / 50.0, thickness=5.0, material="CROWN", file_index=4, comment="LENS FRONT"), back],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec(kind, [0.0] * len(fields), fields),
        wavelengths_um=[0.55], primary_index=0, materials={"DOME": g1, "CROWN": g2})


def steep_back_lens(fields) -> LensDesign:
    """Dense glass with a flat front and a steep back: chief rays beyond 52.47 degrees are totally reflected."""
    g = ModelGlass("DENSE", 1.8, 0.0)
    fields = [float(v) for v in fields]
    return LensDesign(name="steep", surfaces=[
        Surface(thickness=1.0, is_stop=True, semi_diameter=0.3, file_index=1, comment="STOP"),
        Surface(thickness=3.0, material="DENSE", file_index=2, comment="FLAT FRONT"),
        Surface(curvature=-1 / 2.5, thickness=4.0, file_index=3, comment="STEEP BACK")],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0.0] * len(fields), fields),
        wavelengths_um=[0.55], primary_index=0, materials={"DENSE": g})


def inner_stop_lens(fields) -> LensDesign:
    """The dense element of ``steep_back_lens`` in front of the stop: beyond 15.38 degrees the ray that would go
    through the centre of the stop misses the steep back inside the glass."""
    g = ModelGlass("DENSE", 1.8, 0.0)
    fields = [float(v) for v in fields]
    return LensDesign(name="inner", surfaces=[
        Surface(thickness=3.0, material="DENSE", file_index=1, comment="FLAT FRONT"),
        Surface(curvature=-1 / 2.5, thickness=1.0, file_index=2, comment="STEEP BACK"),
        Surface(thickness=4.0, is_stop=True, semi_diameter=0.3, file_index=3, comment="STOP")],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0.0] * len(fields), fields),
        wavelengths_um=[0.55], primary_index=0, materials={"DENSE": g})


def wavy_lens(radius: float) -> LensDesign:
    """A surface that falls, rises and falls again:  z = -0.25 r^2 + 0.0529515 r^4 - 0.0028935 r^6  (lowest at
    r = 1.79, highest again at r = 3.0).  The line of ``on_the_line`` crosses it from the front at y = 1.4925, from
    the back at y = 2.619 and from the front again at y = 3.1125.  ``radius``: its clear semi-diameter."""
    return LensDesign(name="wavy", surfaces=[
        Surface(thickness=1.0, is_stop=True, semi_diameter=0.5),
        Surface(kind="even_asphere", terms={2: -0.25, 4: 0.0529515, 6: -0.0028935}, semi_diameter=radius,
                thickness=2.0, material="G"),
        Surface(thickness=5.0)],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0.0, 0.0], [0.0, 5.0]),
        wavelengths_um=[0.55], primary_index=0, materials={"G": ModelGlass("G", 1.5, 0.0)})


def on_the_line(heights):
    """Rays on the line  z = -0.10 + 0.15 (y - 3)  (z from the vertex of the surface of ``wavy_lens``) that start at
    the given heights y: (x, y, z, L, M, N)."""
    y = np.array(heights, dtype=float, ndmin=1)
    n = 0.15 / math.hypot(1.0, 0.15)
    return (np.zeros(y.size), y, -0.10 + 0.15 * (y - 3.0), np.zeros(y.size), np.full(y.size, math.sqrt(1.0 - n * n)),
            np.full(y.size, n))


def without_nradius(text: str) -> str:
    """A command file without its normalisation radius lines (the design program's default is then used)."""
    return "\n".join(line for line in text.splitlines() if "NRADIUS" not in line)


def aspheric_front_lens(object_distance: float) -> LensDesign:
    """A singlet whose first surface is an asphere (no plane in front of it), stop behind the lens."""
    g = ModelGlass("CROWN", 1.5, 0.0)
    return LensDesign(name="far", surfaces=[
        Surface(kind="even_asphere", curvature=1 / 20.0, terms={4: -2.0e-5, 6: 1.0e-7}, thickness=4.0,
                material="CROWN", file_index=1, comment="LENS FRONT"),
        Surface(curvature=-1 / 60.0, thickness=1.0, file_index=2, comment="LENS BACK"),
        Surface(thickness=27.0, is_stop=True, semi_diameter=3.0, file_index=3, comment="STOP")],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0.0] * 3, [0.0, 5.0, 10.0]),
        wavelengths_um=[0.55], primary_index=0, materials={"CROWN": g}, object_distance=object_distance)


# ----------------------------------------------------------------------------------------------------------------
# crossing of a ray with a strong asphere
# ----------------------------------------------------------------------------------------------------------------
def test_edge_rays_of_a_strong_q_surface_are_found_inside_its_radius():
    """An edge ray meets the vertex plane and the base conic of this surface outside the normalisation radius,
    where the polynomial is no longer the surface (it grows without limit): both Newton starts fail there, the
    crossing inside the radius is found all the same."""
    rn = 2.0
    lens = LensDesign(name="q", surfaces=[
        Surface(thickness=1.0, is_stop=True, semi_diameter=0.5),
        Surface(kind="qcon", curvature=-1 / 3.0, q_coeffs=[-0.5] + [0.0] * 12 + [1.0e-3], norm_radius=rn,
                thickness=2.0, material="G"),
        Surface(thickness=5.0)],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0.0, 0.0], [0.0, 5.0]),
        wavelengths_um=[0.55], primary_index=0, materials={"G": ModelGlass("G", 1.5, 0.0)})
    m = OpticalModel(lens)
    newton_only = OpticalModel(lens)
    newton_only._r_design[1] = math.inf                       # no search inside the designed radius
    assert m._r_design[1] == rn and math.isinf(m._r_design[0]) and math.isinf(m._r_design[2])
    rr = rn * np.linspace(0.90, 0.9999, 41)
    zz, slope = m.sag[1].sag_slope(rr)
    rescued = 0
    for deg in (20.0, 30.0, 40.0, 50.0):                      # rays that run outwards
        n = rr.size
        ll, mm, nn = np.zeros(n), np.full(n, math.sin(math.radians(deg))), np.full(n, math.cos(math.radians(deg)))
        front = (nn - slope * mm) > 0.0                       # the surface is met from the front at these points
        start = (np.zeros(n), rr - 3.0 * mm, m.zv[1] + zz - 3.0 * nn)       # 3 mm before the point on the surface
        r = m.trace(*start, ll, mm, nn, 0, first=1, last=1)
        old = newton_only.trace(*start, ll, mm, nn, 0, first=1, last=1)
        right = old.ok & (np.abs(old.y - rr) < 1e-9)           # the Newton starts found the aimed point
        rescued += int((front & ~right).sum())
        assert r.ok[front].all()
        assert np.abs(r.y[front] - rr[front]).max(initial=0.0) < 1e-9
        assert np.abs(r.z[front] - (m.zv[1] + zz[front])).max(initial=0.0) < 1e-9
        assert np.abs(r.opl[front] - 3.0).max(initial=0.0) < 1e-9
        assert np.array_equal(r.y[right], old.y[right])        # those rays are left as they were
    assert rescued > 50                                       # the case does need the search


def test_a_crossing_beyond_the_designed_radius_gives_way_to_the_one_inside(monkeypatch):
    """The Newton search settles on the outer crossing of these rays (y = 3.11, where the polynomial is no longer
    the surface) although they have passed the designed part at y = 1.49: the crossing inside the radius is taken.
    A ray that has no crossing inside the radius keeps the one it has."""
    m = OpticalModel(wavy_lens(2.0))
    newton_only = OpticalModel(wavy_lens(2.0))
    newton_only._r_design[1] = math.inf
    x, y, z, ll, mm, nn = on_the_line([0.5, 1.0, 1.3, 2.9])
    old = newton_only.trace(x, y, m.zv[1] + z, ll, mm, nn, 0, first=1, last=1)
    assert old.ok.all() and old.y == pytest.approx([3.112487] * 4, abs=1e-6)    # the outer crossing, for all four
    r = m.trace(x, y, m.zv[1] + z, ll, mm, nn, 0, first=1, last=1)
    assert r.ok.all() and r.y[:3] == pytest.approx([1.492498] * 3, abs=1e-6)
    assert r.opl[:3] == pytest.approx((r.y[:3] - y[:3]) / mm[:3], abs=1e-9)
    assert r.z[:3] - m.zv[1] == pytest.approx(m.sag[1].sag(r.y[:3]), abs=1e-9)
    assert r.y[3] == old.y[3]                 # starts beyond the radius and runs outwards: left as it was
    # many rays at once give what each gives alone, whatever the size of the blocks they are handled in
    x, y, z, ll, mm, nn = on_the_line(np.linspace(0.2, 1.4, 500))
    whole = m.trace(x, y, m.zv[1] + z, ll, mm, nn, 0, first=1, last=1)
    monkeypatch.setattr(TR, "_SCAN_ROWS", 7)
    parts = m.trace(x, y, m.zv[1] + z, ll, mm, nn, 0, first=1, last=1)
    assert whole.ok.all() and np.array_equal(whole.y, parts.y) and np.array_equal(whole.opl, parts.opl)
    assert whole.y == pytest.approx(np.full(500, 1.492498), abs=1e-6)


def test_the_search_inside_the_radius_begins_where_the_ray_starts():
    """The search itself.  A crossing of the line behind the start of the ray is not taken; a ray that is behind
    the surface already where the search begins has no crossing from the front; a ray that starts behind the
    surface inside the radius (a surface placed behind the one before it) is searched along its whole line."""
    m = OpticalModel(wavy_lens(3.5))                           # both crossings from the front are inside this radius
    x, y, z, ll, mm, nn = on_the_line([0.5, 2.9, 2.0])
    t, found = m._scan(1, x, y, z, ll, mm, nn, np.zeros(3))
    assert found.all() and y + mm * t == pytest.approx([1.492498, 3.112487, 1.492498], abs=1e-6)
    assert t[0] > 0.0 and t[1] > 0.0 and t[2] < 0.0           # the third ray starts behind the surface
    # a surface that is highest in the middle (sag -0.764 at its clear radius 2), rays that come in from the side
    hill = wavy_lens(2.0)
    hill.surfaces[1] = Surface(kind="even_asphere", curvature=-1 / 3.0, terms={4: 1.0e-6}, semi_diameter=2.0,
                               thickness=2.0, material="G")
    h = OpticalModel(hill)
    cases = [(-0.60, 0.02, None),       # enters the radius behind the surface (it goes in front, then behind again)
             (-1.00, 0.02, None),       # in front of the surface all the way through the radius
             (-1.00, 0.20, 1.191056)]   # crosses inside the radius
    for z0, n, want in cases:
        one = np.ones(1)
        t, found = h._scan(1, 0.0 * one, -2.5 * one, z0 * one, 0.0 * one, math.sqrt(1.0 - n * n) * one, n * one,
                           0.0 * one)
        assert bool(found[0]) == (want is not None), (z0, n)
        if want is not None:
            y_hit = -2.5 + math.sqrt(1.0 - n * n) * t[0]
            assert y_hit == pytest.approx(want, abs=1e-6)
            assert z0 + n * t[0] == pytest.approx(h.sag[1].sag(np.array([y_hit]))[0], abs=1e-9)


# ----------------------------------------------------------------------------------------------------------------
# fields given as image heights
# ----------------------------------------------------------------------------------------------------------------
def test_image_height_fields_are_found_when_the_start_value_has_no_chief_ray():
    angles = [0.0, 5.0, 10.0, 15.0]
    m = OpticalModel(dome_lens(angles))
    heights = np.abs(m.chief(np.radians(angles)).y)
    start = math.atan(heights[-1] / abs(m.efl))               # where the search for the largest height starts
    assert math.degrees(start) > 26.0 and not m.chief(np.array([start])).ok[0]
    by_height = OpticalModel(dome_lens(heights, "real_image_height"))
    assert np.degrees(by_height.field_values()) == pytest.approx(angles, abs=1e-8)
    # the same through a file of the design program (fields as YRI)
    got = parse_seq(H.write_seq(dome_lens(heights, "real_image_height")), build_library())
    assert got.fields.kind == "real_image_height"
    assert np.degrees(OpticalModel(got).field_values()) == pytest.approx(angles, abs=1e-8)


def test_a_default_normalisation_radius_does_not_need_the_fields_of_the_lens_without_q_terms():
    """The search for a default normalisation radius begins with the surface without its Q terms.  That lens
    need not reach the largest image height of the file (its chief rays end at 34.57 mm, the file asks for
    35.5 mm): the field is left out for that round, and the lens with the radius found is the one that counts."""
    lib = build_library()
    heights = [0.0, 8.0, 16.0, 35.5]
    with pytest.raises(DesignError):                         # the lens of the first round: a strict call stops
        TR.max_ray_heights(dome_lens(heights, "real_image_height"))
    got = parse_seq(without_nradius(H.write_seq(dome_lens(heights, "real_image_height", back_q=0.1))), lib)
    rn = got.surfaces[4].norm_radius
    assert 5.0 < rn < 6.0 and rn == pytest.approx(TR.max_ray_heights(got)[0][4], rel=1e-9)
    assert np.abs(OpticalModel(got).chief(OpticalModel(got).field_values()).y) == pytest.approx(heights, abs=1e-8)
    assert any("가장 큰 광선 높이" in t for t in got.notes.of("warning"))
    # a height the lens with that radius does not reach either: the message is about that lens
    far = dome_lens([0.0, 8.0, 16.0, 200.0], "real_image_height", back_q=0.02)
    with pytest.raises(DesignError) as e:
        parse_seq(without_nradius(H.write_seq(far)), lib)
    text = str(e.value)
    assert "면 5 (LENS BACK): 정규화 반지름(NRADIUS)도 유효 반지름(CIR)도 없어" in text
    assert "상 높이 200 mm 에 닿는 주광선을 찾지 못했습니다" in text and "NRADIUS 값을 파일에 넣으면" in text
    # it is a lost ray: the stop comes with the readings of the file that are not confirmed
    from lensrestore.design.model import RayTraceError, reading_hint
    hint = reading_hint(e.value)
    assert isinstance(e.value, RayTraceError) and hint[0].startswith("[판독 점검]")
    assert any("unverified keyword SPS QCN" in t for t in hint)
    # the pieces: a field that is not reached is 'not a number' (and not kept), its rays count as not traced
    hmax, lost, model = TR.max_ray_heights(dome_lens(heights, "real_image_height"), tolerant=True)
    assert lost == 65 and hmax[4] == TR.max_ray_heights(dome_lens(heights[:3], "real_image_height"))[0][4]
    values = model.field_values(strict=False)
    assert np.isfinite(values[:3]).all() and math.isnan(values[3])
    with pytest.raises(DesignError):
        model.field_values()


def test_a_height_no_chief_ray_reaches_says_how_far_they_go_and_where_they_end(tmp_path, capsys):
    lens = dome_lens([0.0, 8.0, 16.0, 36.0], "real_image_height")           # the heights end at 34.57 mm
    for run in (lambda: OpticalModel(lens).field_values(), lambda: MT.compute_sheet(lens, MT.SheetOptions(**QUICK))):
        with pytest.raises(DesignError) as e:
            run()
        text = str(e.value)
        assert "상 높이 36 mm 에 닿는 주광선을 찾지 못했습니다" in text
        assert "화각 25.38도 까지만 추적됩니다 (닿는 가장 큰 상 높이 34.571 mm)" in text
        assert "면 2 (DOME FRONT) 에서 광선이 면과 만나는 점을 찾지 못했습니다" in text
    # the check command prints the same sentence instead of a bare 'no chief ray'
    H.save(tmp_path / "dome.seq", H.write_seq(lens))
    assert CK.main([str(tmp_path / "dome.seq"), "--pupil", "16", "--pupil-max", "16", "--fields", "0", "1",
                    "--freqs", "20"]) == 2
    err = capsys.readouterr().err
    assert "멈춤: 파일의 화각 가운데 상 높이 36 mm" in err and "면 2 (DOME FRONT)" in err


def test_a_field_beyond_the_last_chief_ray_says_so():
    with pytest.raises(DesignError) as e:
        MT.compute_sheet(dome_lens([0.0, 10.0, 20.0, 28.0]), MT.SheetOptions(**QUICK))
    text = str(e.value)
    assert "가장 큰 화각 (28.00도) 의 주광선이 상면에 닿지 않습니다" in text
    assert "화각 25.38도 까지만 추적됩니다" in text and "면 2 (DOME FRONT)" in text
    with pytest.raises(DesignError) as e:
        MT.compute_sheet(steep_back_lens([0.0, 20.0, 60.0]), MT.SheetOptions(**QUICK))
    text = str(e.value)
    assert "가장 큰 화각 (60.00도)" in text and "화각 52.47도 까지만 추적됩니다" in text
    assert "면 3 (STEEP BACK) 에서 광선이 전반사됩니다" in text


def test_reach_and_reason_of_a_lost_chief_ray():
    m = OpticalModel(dome_lens([0.0, 5.0, 10.0, 15.0]))
    reach, height = m.chief_reach()
    assert math.degrees(reach) == pytest.approx(math.degrees(math.asin(6.0 / 14.0)), abs=1e-5)
    assert m.chief(np.array([reach])).ok[0] and height == pytest.approx(abs(m.chief(np.array([reach])).y[0]))
    assert m.chief_failure(math.radians(15.0)) == ""                       # that chief ray exists
    assert m.chief_failure(math.radians(26.0)) == "면 2 (DOME FRONT) 에서 광선이 면과 만나는 점을 찾지 못했습니다"
    s = OpticalModel(steep_back_lens([0.0, 10.0, 20.0]))
    assert s.chief_failure(math.radians(55.0)) == "면 3 (STEEP BACK) 에서 광선이 전반사됩니다"
    # a search by height above everything the chief rays reach returns 'not found', below it the field
    assert math.isnan(m.field_for_height(np.array([40.0]))[0])
    f = m.field_for_height(np.array([20.0]))[0]
    assert abs(m.chief(np.array([f])).y[0]) == pytest.approx(20.0, abs=1e-9) and math.degrees(f) < 15.0


def test_chief_rays_are_found_by_steps_when_the_direct_aim_fails(monkeypatch):
    """The chief ray of a field is aimed directly first.  Where that fails the field is stepped up from the axis
    (16 steps), or in one step from the nearest smaller field that is known; both give the ray of the direct aim."""
    lens = H.triplet_stop_inside()
    fv = np.radians([10.0, 14.0])
    plain = OpticalModel(lens)
    u0, v0, ok0 = plain.chief_launch(fv, plain.primary)
    assert ok0.all()
    m = OpticalModel(lens)
    real, calls = m._aim_from, []

    def direct_aim_fails(f, xs, ys, wl, ua, va, max_iter=TR._AIM_MAX, reach=None):
        u, v, solved, dead = real(f, xs, ys, wl, ua, va, max_iter, reach)
        calls.append(max_iter)
        return u, v, (np.zeros_like(solved) if max_iter == TR._AIM_MAX else solved), dead

    monkeypatch.setattr(m, "_aim_from", direct_aim_fails)
    u, v, ok = m.chief_launch(fv, m.primary)
    assert ok.all() and np.abs(u - u0).max() < 1e-8 and np.abs(v - v0).max() < 1e-8
    assert calls.count(TR._AIM_MAX) == 1 and len(calls) == 1 + 16 + 1     # 10 degrees from the axis, 14 from 10
    assert np.degrees([f for f, _, _ in m._chief_known_below(1.0, m.primary)]) == pytest.approx([10.0, 14.0])
    assert np.abs(m.chief(fv).y - plain.chief(fv).y).max() < 1e-8


def test_a_chief_ray_lost_in_front_of_an_inner_stop_says_where():
    """No ray reaches the centre of the stop beyond 15.38 degrees.  The reason is found by following the ray that
    is launched like the last chief ray there is."""
    s = OpticalModel(inner_stop_lens([0.0, 5.0, 10.0]))
    reach, height = s.chief_reach()
    assert math.degrees(reach) == pytest.approx(15.3808, abs=1e-3) and height == pytest.approx(2.4926, abs=1e-3)
    for deg in (15.5, 30.0, 60.0):
        assert not s.chief_launch(np.array([math.radians(deg)]), s.primary)[2][0]
        assert s.chief_failure(math.radians(deg)) == "면 2 (STEEP BACK) 에서 광선이 면과 만나는 점을 찾지 못했습니다"
    assert s.chief_failure(math.radians(15.0)) == ""
    text = s.chief_reach_text()
    assert "화각 15.38도 까지만 추적됩니다 (닿는 가장 큰 상 높이 2.4926 mm)" in text and "면 2 (STEEP BACK)" in text


def test_a_ray_refracted_backwards_is_lost_and_says_so():
    """Where the back surface is steep (its normal leans 53 degrees away from the axis at this height), a ray that
    arrives on the outer side of the normal can leave the glass without total reflection and still travel back
    towards the lens.  It never reaches the image plane: it is lost on that surface, with its own reason."""
    m = OpticalModel(steep_back_lens([0.0, 10.0, 20.0]))
    radius, h = 2.5, 2.0
    depth = math.sqrt(radius ** 2 - h ** 2)                   # the point of the surface at height h, from its centre
    lean = math.atan2(h, depth)
    seen = {}
    for inc in (10.0, 25.0, 35.0):                            # angle of incidence (total reflection from 33.75)
        a = lean + math.radians(inc)
        mm, nn = math.sin(a), math.cos(a)
        assert nn > 0.0                                       # the ray arrives travelling forwards
        r = m.trace([0.0], [h - mm], [m.zv[2] - radius + depth - nn], [0.0], [mm], [nn], 0, first=2)   # 1 mm before
        seen[inc] = (bool(r.ok[0]), int(r.fail_surface[0]), int(r.fail_kind[0]))
        if inc == 25.0:
            assert r.N[0] < 0.0                               # refracted, and heading back
            assert m._fail_text(r) == "면 3 (STEEP BACK) 에서 꺾인 광선이 뒤쪽으로 향합니다 (그 자리에서 면이 너무 가파릅니다)"
    assert seen[10.0] == (True, -1, TR.FAIL_NONE)
    assert seen[25.0] == (False, 2, TR.FAIL_BACK)
    assert seen[35.0] == (False, 2, TR.FAIL_TIR)


# ----------------------------------------------------------------------------------------------------------------
# object far away
# ----------------------------------------------------------------------------------------------------------------
def test_an_object_far_away_is_traced_like_an_object_at_infinity():
    inf = OpticalModel(aspheric_front_lens(math.inf))
    heights = inf.chief(inf.field_values()).y
    f_ref = MT.reference_focal_length(inf)
    for dist in (1.0e6, 1.0e8, 9.9e9):
        m = OpticalModel(aspheric_front_lens(dist))
        assert m._far
        c = m.chief(m.field_values())
        assert c.ok.all() and np.abs(c.y - heights).max() < 50.0 / dist + 1e-7    # the image moves by about f^2 / dist
        # magnification x distance to the entrance pupil -> the focal length that defines the distortion
        assert MT.reference_focal_length(m) * (dist + m.z_ep) == pytest.approx(f_ref, rel=1e-6)
        fo = MT.first_order(m)
        assert fo["half_field_deg"] == pytest.approx(10.0, abs=1e-6) and fo["image_height_mm"] == pytest.approx(
            abs(heights[-1]), abs=1e-4)


def test_far_launch_gives_the_rays_of_the_launch_by_directions():
    dist = 2.0 * FAR_OBJECT_MM
    a, b = OpticalModel(aspheric_front_lens(dist)), OpticalModel(aspheric_front_lens(dist), far_launch=False)
    assert a._far and not b._far and not OpticalModel(aspheric_front_lens(0.5 * FAR_OBJECT_MM))._far
    fv = a.field_values()
    assert np.array_equal(fv, b.field_values())
    assert a.chief(fv).y == pytest.approx(b.chief(fv).y, abs=1e-8)
    xs, ys = np.array([0.0, 2.0, -1.0, 0.0]), np.array([2.5, 0.0, 1.5, -2.9])       # points in the stop
    rays = []
    for m in (a, b):
        u, v, solved = m.aim_stop(fv[2], xs, ys, 0)
        r = m.trace_launch(fv[2], u, v, 0)
        assert solved.all() and r.ok.all()
        rays.append(r)
    assert rays[0].x == pytest.approx(rays[1].x, abs=1e-8) and rays[0].y == pytest.approx(rays[1].y, abs=1e-8)
    # path lengths are counted from another origin: their differences between rays are the same
    assert rays[0].opl - rays[0].opl[0] == pytest.approx(rays[1].opl - rays[1].opl[0], abs=1e-8)


# ----------------------------------------------------------------------------------------------------------------
# image plane on a dummy plane, material without an index, apertures from vignetting factors
# ----------------------------------------------------------------------------------------------------------------
def test_image_plane_on_a_dummy_plane_gives_the_same_sheet():
    opt = MT.SheetOptions(**QUICK)
    plain = H.sheet_numbers(MT.compute_sheet(H.singlet(), opt))
    one = H.singlet()
    one.surfaces.append(Surface(thickness=0.0, comment="IMAGE DUMMY"))
    two = H.singlet()
    two.surfaces[-1].thickness = 40.0
    two.surfaces += [Surface(thickness=7.0, comment="DUMMY"), Surface(thickness=0.0, comment="IMAGE DUMMY")]
    # these four are measured from the last surface of the file, which is now the dummy plane
    by_definition = {"first_order.bfl_mm", "first_order.paraxial_image_distance_mm", "first_order.image_distance_mm",
                     "first_order.xp_position_from_last_surface_mm"}
    for lens in (one, two):
        got = H.sheet_numbers(MT.compute_sheet(lens, opt))
        assert set(got) == set(plain)
        for key, value in plain.items():
            if key not in by_definition:
                assert got[key] == pytest.approx(value, rel=1e-9, abs=1e-9), key
        assert got["first_order.image_distance_mm"] == 0.0
    assert plain["field2.ri"] < 0.99                          # the relative illumination is a real number here


def test_a_material_without_an_index_is_named_with_the_wavelength():
    class NoIndexBelow(ModelGlass):
        def n(self, wl):
            v = np.asarray(super().n(wl), dtype=float)
            return np.where(np.asarray(wl, dtype=float) < 0.5, np.nan, v)

    lens = H.singlet()
    lens.surfaces[1].file_index = 2
    lens.materials["N-BK7"] = NoIndexBelow("N-BK7", 1.5168, 64.17)
    with pytest.raises(DesignError) as e:
        OpticalModel(lens)
    text = str(e.value)
    assert "면 2 뒤의 재질 N-BK7 의 굴절률을 파장 0.486133 um 에서 계산하지 못했습니다" in text


def test_vignetting_conversion_without_a_single_ray_stops_and_changes_nothing():
    """Every field of this lens lies beyond its last chief ray, so no ray of the vignetted beams reaches the
    image.  The factors are not dropped as if they had been converted: the read stops and says why."""
    lens = dome_lens([28.0, 30.0])
    lens.fields.vcy = [0.1, 0.2]
    with pytest.raises(DesignError) as e:
        TR.convert_vignetting_to_apertures(lens)
    text = str(e.value)
    assert "비네팅 계수를 유효 반지름으로 바꾸지 못했습니다" in text and "(광선 130개)" in text
    assert "화각 25.38도 까지만 추적됩니다" in text and "면 2 (DOME FRONT)" in text
    assert lens.fields.vcy == [0.1, 0.2] and not lens.vignetting_converted and not lens.notes.of("conversion")
    assert all(s.semi_diameter is None and not s.clip for s in lens.surfaces[1:])
    with pytest.raises(DesignError) as e:                    # the same when the lens comes from a file
        parse_seq(H.write_seq(lens, wide=True), build_library())
    assert "비네팅 계수를 유효 반지름으로 바꾸지 못했습니다" in str(e.value)
    # fields the lens does reach: the conversion goes through
    fine = dome_lens([0.0, 10.0, 20.0])
    fine.fields.vcy = [0.0, 0.1, 0.2]
    TR.convert_vignetting_to_apertures(fine)
    assert fine.vignetting_converted and not fine.fields.has_vignetting()
    assert all(s.clip and s.semi_diameter > 0.0 for s in fine.surfaces)
