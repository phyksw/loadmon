# -*- coding: utf-8 -*-
"""Ray aiming from the chief ray outwards.

A strong asphere is no surface of the lens beyond the radius its terms were made for.  An aiming that tries a ray out
there can come back with a ray that has nothing to do with the lens: a marginal ray with a wrong F-number, rim rays
that make the designed part of a surface look larger than it is.  The search for a ray therefore starts just inside
the ray itself, and the size of the stop is not taken from a ray of a beam that does not widen evenly."""
import dataclasses
import math

import numpy as np
import pytest

import helpers as H
from lensrestore.design import check as CK
from lensrestore.design import metrics as MT
from lensrestore.design.materials import ModelGlass
from lensrestore.design.model import ApertureSpec, FieldSpec, LensDesign, Surface
from lensrestore.design.trace import OpticalModel, max_ray_heights

AIM = OpticalModel._first_reach
SOLVE = OpticalModel._solve


def strong_element(margin=None, order=20, coeff_mm=1e-5, epd=8.0) -> LensDesign:
    """A strong plano-convex element with the stop on its plane rear surface: the real marginal ray meets the stop
    about 3 % higher than the paraxial one, so the linear estimate of that ray lies about 3 % beyond the rim of the
    pupil.  ``margin``: the front surface is a Q-con surface whose normalisation radius lies this share beyond the
    rim of the axial beam, with one high-order term that is next to nothing inside that radius and explodes beyond
    it (None: a plain sphere)."""
    g = ModelGlass("G", 1.62, 60.0)
    front = Surface(curvature=0.1, thickness=4.0, material="G")
    if margin is not None:
        front = dataclasses.replace(front, kind="qcon", norm_radius=0.5 * epd * (1.0 + margin),
                                    q_coeffs=[0.0] * order + [coeff_mm])
    lens = LensDesign(name="strong", surfaces=[front, Surface(thickness=13.0, is_stop=True)],
                      aperture=ApertureSpec("epd", epd), fields=FieldSpec("angle", [0, 0], [0, 4.0]),
                      wavelengths_um=[0.55], primary_index=0, materials={"G": g})
    lens.surfaces[-1].thickness = float(OpticalModel(lens).paraxial()["image_distance"])
    return lens


def rim(m: OpticalModel, n: int = 32):
    phi = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    return m.r_stop * np.cos(phi), m.r_stop * np.sin(phi)


@pytest.mark.parametrize("margin, order, coeff", [(0.02, 20, 1e-5), (0.01, 20, 1e-5), (0.003, 20, 1e-5),
                                                  (0.02, 12, 2e-4), (0.02, 20, 1e-4), (0.01, 20, 1e-4)])
def test_the_marginal_ray_is_the_ray_through_the_rim_of_the_pupil(margin, order, coeff):
    """Before the search went outwards, the marginal ray of these lenses came back 1 to 3 % beyond the rim of the
    pupil, from the part of the front surface where its polynomial explodes, and the F-number of the sheet was 8 to
    21 % too small."""
    plain = OpticalModel(strong_element())
    m = OpticalModel(strong_element(margin, order, coeff))
    assert m.stop_sized_by == plain.stop_sized_by == "real marginal ray"
    assert plain.r_stop > 1.025 * plain.r_stop_paraxial               # the linear estimate overshoots by this much
    assert m.r_stop == pytest.approx(plain.r_stop, rel=2e-3)          # inside the pupil the term changes next to nothing
    u, v, ok = m.aim_stop(0.0, np.array([0.0]), np.array([m.r_stop]), m.primary)
    assert ok[0] and abs(v[0]) == pytest.approx(m.r_ep, rel=1e-8) and abs(u[0]) < 1e-9
    f_plain, fo = MT.first_order(plain)["fno_working"], MT.first_order(m)
    assert fo["fno_working"] == pytest.approx(f_plain, rel=6e-3)
    # the rim rays of the axial beam: all found, none beyond the rim of the pupil on the front surface
    xs, ys = rim(m)
    uu, vv, sol = m.aim_stop(0.0, xs, ys, m.primary)
    r = m.trace_launch(0.0, uu, vv, m.primary, record=True)
    assert sol.all() and r.ok.all()
    assert float(r.heights[0].max()) == pytest.approx(m.r_ep, rel=1e-7)
    assert np.hypot(r.stop_x, r.stop_y) == pytest.approx(m.r_stop, rel=1e-9)


def test_rim_rays_do_not_make_the_designed_part_of_a_surface_look_larger():
    """The heights the rays of the design reach on a surface are written to the lens file of the picture engine as
    the part of the surface that is the designed one: rays from beyond the rim must not be among them."""
    lens = strong_element(0.02)
    lens.fields = FieldSpec("angle", [0], [0])
    heights, lost, m = max_ray_heights(lens)
    assert lost == 0 and heights[0] == pytest.approx(m.r_ep, rel=1e-7) and heights[0] < lens.surfaces[0].norm_radius


def test_no_ray_is_tried_noticeably_beyond_the_ray_that_is_looked_for(monkeypatch):
    m = OpticalModel(strong_element(0.003))
    tried = []
    plain = m.trace_launch

    def spy(fv, u, v, wl, **kw):
        tried.append(float(np.max(np.hypot(u, v))))
        return plain(fv, u, v, wl, **kw)

    monkeypatch.setattr(m, "trace_launch", spy)
    xs, ys = rim(m)
    _, _, sol = m.aim_stop(0.0, xs, ys, m.primary)
    assert sol.all() and len(tried) > 4
    assert max(tried) < 1.001 * m.r_ep                                # the old start was 1.028 x the pupil radius


def radial(shape):
    """fun(u, v, idx) of a made-up lens: the stop point is shape(p) along the launch point, p its distance from the
    chief ray; ``far`` collects the largest p that was tried."""
    far = [0.0]

    def fun(u, v, idx):
        p = np.hypot(u, v)
        far[0] = max(far[0], float(np.max(p)) if p.size else 0.0)
        with np.errstate(invalid="ignore", divide="ignore"):
            g = shape(p)
            k = np.where(p > 0.0, g / p, 0.0)
        ok = np.isfinite(g)
        return np.where(ok, k * u, np.nan), np.where(ok, k * v, np.nan), ok

    return fun, far


def directions(n=12, size=1.0):
    phi = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False) + 0.1
    return size * np.cos(phi), size * np.sin(phi)


@pytest.mark.parametrize("bend, root", [(0.0, 1.0), (0.06, None), (0.288, None), (-0.08, None)])
def test_the_start_of_a_search_lies_just_inside_the_ray(bend, root):
    """A stop point that grows faster (or slower) than linearly: the start is short of the ray, by at most a few per
    cent of the target, and nothing beyond the ray is tried."""
    shape = lambda p: p * (1.0 + bend * p * p)
    if root is None:                                                  # the first p where shape(p) = 1
        root = min(float(z.real) for z in np.roots([bend, 0.0, 1.0, -1.0]) if abs(z.imag) < 1e-12 and z.real > 0)
    fun, far = radial(shape)
    tx, ty = directions()                                             # targets of size 1: the linear estimate is the target
    s, found = AIM(None, fun, 0.0, 0.0, tx, ty, tx, ty)
    assert found.all() and far[0] <= root * (1.0 + 1e-9)
    reached = shape(s)                                                # share of the target at the start
    assert (reached >= 0.94).all() and (reached < 1.0).all()
    # the search itself then ends on the ray, still without a try noticeably beyond it
    u, v, solved, dead = SOLVE(None, fun, s * tx, s * ty, tx, ty, 1e-7, 1e-12, reach=np.full(tx.size, 0.26))
    assert solved.all() and not dead.any()
    assert np.hypot(u, v) == pytest.approx(root, rel=1e-9) and far[0] < root * 1.002


def test_a_surface_that_means_nothing_beyond_the_ray_is_never_met():
    """Beyond 1.005 x the ray nothing can be traced (and what could be traced there would be nonsense): the linear
    estimate lies at 1.2 x the ray."""
    shape = lambda p: np.where(p <= 0.8333 * 1.005 + 1e-4, p * (1.0 + 0.288 * p * p), np.nan)
    fun, far = radial(shape)
    tx, ty = directions()
    s, found = AIM(None, fun, 0.0, 0.0, tx, ty, tx, ty)
    assert found.all() and far[0] < 0.8334
    u, v, solved, _ = SOLVE(None, fun, s * tx, s * ty, tx, ty, 1e-7, 1e-12, reach=np.full(tx.size, 0.26))
    assert solved.all() and np.hypot(u, v) == pytest.approx(0.83334, abs=2e-5)


def test_a_target_that_is_not_reached_from_the_chief_ray_is_not_found():
    tx, ty = directions()
    fold = lambda p: p * (1.0 - 0.6 * p * p)                          # turns back at 0.745, where it is 0.50
    fun, far = radial(fold)
    s, found = AIM(None, fun, 0.0, 0.0, tx, ty, tx, ty)
    assert not found.any() and far[0] <= 1.0                          # given up where the value stops growing
    slow = lambda p: 0.3 * p                                          # would be reached at 3.3 x the linear estimate
    fun, far = radial(slow)
    s, found = AIM(None, fun, 0.0, 0.0, tx, ty, tx, ty)
    assert not found.any() and far[0] <= 2.0 + 1e-9
    wall = lambda p: np.where(p < 0.5, p, np.nan)                     # no ray beyond half the way
    fun, far = radial(wall)
    s, found = AIM(None, fun, 0.0, 0.0, tx, ty, tx, ty)
    assert not found.any()
    # the chief ray itself needs no search; a target beside it starts at the chief ray
    fun, far = radial(lambda p: p)
    s, found = AIM(None, fun, 0.0, 0.0, np.zeros(3), np.zeros(3), np.array([0.0, 1e-9, 1.0]), np.zeros(3), 1e-6)
    assert found.tolist() == [True, True, False] and s.tolist() == [0.0, 0.0, 0.0]


def test_a_ray_carried_far_from_its_start_is_given_up():
    fun, far = radial(lambda p: p)
    tx, ty = directions(4)
    start = 0.3 * tx, 0.3 * ty                                        # 0.7 away from the ray
    u, v, solved, dead = SOLVE(None, fun, *start, tx, ty, 1e-7, 1e-12)
    assert solved.all()
    u, v, solved, dead = SOLVE(None, fun, *start, tx, ty, 1e-7, 1e-12, reach=np.full(4, 0.1))
    assert not solved.any() and not dead.any()                        # not the ray that was looked for: no ray at all
    # left where it was traced last: the start, or a step halved back to within the reach of the start
    assert np.all(np.hypot(u - start[0], v - start[1]) <= 0.1 + 1e-12)
    u, v, solved, dead = SOLVE(None, fun, *start, tx, ty, 1e-7, 1e-12, reach=np.array([0.1, 0.8, 0.1, 0.8]))
    assert solved.tolist() == [False, True, False, True]


def wild_triplet() -> LensDesign:
    """The triplet with a front surface that is wild INSIDE the pupil as well (a term fifty times too large): the
    real ray through the rim of the entrance pupil meets the stop a third higher than the paraxial one."""
    lens = H.triplet_stop_inside()
    lens.surfaces[0] = dataclasses.replace(lens.surfaces[0], kind="qcon", norm_radius=5.1, q_coeffs=[0.0] * 12 + [0.02],
                                           semi_diameter=None, clip=False)
    return lens


def test_a_stop_is_not_sized_by_a_beam_that_does_not_widen_evenly():
    good = OpticalModel(H.triplet_stop_inside())
    assert good.stop_sized_by == "real marginal ray" and good.axial_beam_uneven is False
    assert "axial_beam_uneven" not in MT.first_order(good)
    lens = wild_triplet()
    m = OpticalModel(lens)
    assert m.stop_sized_by == "paraxial ray" and m.r_stop == m.r_stop_paraxial == pytest.approx(good.r_stop_paraxial)
    assert m.axial_beam_uneven is True and MT.first_order(m)["axial_beam_uneven"] is True
    said = [t for t in lens.notes.of("warning") if "고르게 퍼지지 않습니다" in t]
    assert len(said) == 1 and "근축 계산으로 정했습니다" in said[0] and "mm" in said[0]
    # a plane stop in front and a stop given by the file are not looked at
    assert OpticalModel(H.singlet()).axial_beam_uneven is False


def sheet(fno, paraxial, sized="real marginal ray", **more):
    fo = {"fno_working": fno, "fno_paraxial": paraxial, "fno_paraxial_working": paraxial, "stop_sized_by": sized}
    fo.update(more)
    rows = [{"rel": r, "rms_spot_um": 2.0 * 1.22 * 0.55 * paraxial, "pupil_cells": 32,
             "rays": {"not_found": 0, "blocked_untraceable": 0}} for r in (0.0, 0.5, 1.0)]
    return {"first_order": fo, "primary_um": 0.55, "wavelengths_um": [0.55], "fields": rows, "notes": {}}


def test_an_f_number_far_from_the_paraxial_one_is_named():
    """With the stop sized by the real ray through the rim of the entrance pupil the two F-numbers differ by the
    offence against the sine condition only."""
    rc = MT.reading_check(sheet(1.1, 2.0))
    assert rc["level"] == "compare" and rc["why"] == ["fno_gap"]
    assert rc["fno_gap"] == {"working": 1.1, "paraxial": 2.0, "gap": pytest.approx(1.1 / 2.0 - 1.0)}
    assert rc["fno"] == 2.0 and rc["airy_radius_um"] == pytest.approx(1.22 * 0.55 * 2.0)     # not from the odd number
    assert rc["ratio_median"] == pytest.approx(2.0)
    lines = CK.format_reading_check(sheet(1.1, 2.0))
    assert lines[0].startswith("[판독 점검] 확인이 필요합니다.")
    text = "\n".join(lines)
    assert "유효 F수 1.100" in text and "근축 F수 2.000" in text and "45 % 다릅니다" in text
    assert "가장자리 광선이 설계대로 지나가지 않는 것은" in text and "빠진 화각" not in text
    # within the limit, or a stop that was not sized by that ray (the gap is then the aberration of the pupil)
    for s in (sheet(2.0 * (1.0 + 0.9 * MT.READING_FNO_GAP), 2.0), sheet(2.0 * (1.0 - 0.9 * MT.READING_FNO_GAP), 2.0),
              sheet(2.14, 2.0, sized="paraxial ray"), sheet(2.3, 2.0, sized="file")):
        rc = MT.reading_check(s)
        assert rc["level"] == "ok" and rc["why"] == [] and "fno_gap" not in rc
    rc = MT.reading_check(sheet(2.0 * (1.0 + 1.1 * MT.READING_FNO_GAP), 2.0))
    assert rc["why"] == ["fno_gap"]


def test_a_beam_that_does_not_widen_evenly_asks_for_a_look():
    s = sheet(2.05, 2.0, sized="paraxial ray", axial_beam_uneven=True)
    rc = MT.reading_check(s)
    assert rc["level"] == "compare" and rc["why"] == ["axial_beam"]
    text = "\n".join(CK.format_reading_check(s))
    assert "고르게 퍼지지 않아" in text and "가장자리 광선이 설계대로 지나가지 않는 것은" in text


def test_the_sheet_of_the_strong_element_takes_its_f_number_from_the_ray_that_sized_the_stop():
    m = OpticalModel(strong_element(0.02))
    u, v, ok = m.axial_marginal_launch()
    assert ok[0] and u[0] == 0.0 and v[0] == pytest.approx(m.r_ep, rel=1e-14)       # launched, not searched for
    r = m.trace_launch(0.0, u, v, m.primary)
    assert MT.first_order(m)["fno_working"] == pytest.approx(1.0 / (2.0 * abs(r.M[0])), rel=1e-14)
    assert r.stop_y[0] == pytest.approx(m.r_stop, rel=1e-14)
    # a stop that the file gives: the ray is searched for, and it is the ray through the rim of that stop
    lens = strong_element(0.02)
    lens.surfaces[1] = dataclasses.replace(lens.surfaces[1], semi_diameter=3.2)
    lens.aperture = ApertureSpec("float_by_stop", 0.0)
    f = OpticalModel(lens)
    u, v, ok = f.axial_marginal_launch()
    assert ok[0] and f.stop_sized_by == "file"
    assert f.trace_launch(0.0, u, v, f.primary, last=f.stop).y[0] == pytest.approx(3.2, rel=1e-9)


def test_a_step_that_carries_a_ray_too_far_is_halved_before_the_ray_is_given_up():
    """the design check halves a Newton step that leaves the reach of its start (as the picture engine does), so the two
    tracers lose the same rays; only a ray still too far after four halvings is given up"""
    from lensrestore.design.trace import OpticalModel

    def cubic(u, v, idx):                     # from 0.1 the first step of u**3 = 1 jumps to about 33
        return u ** 3, v, np.ones(u.shape, dtype=bool)

    one = lambda x: np.array([x], dtype=float)
    u, v, solved, dead = OpticalModel._solve(None, cubic, one(0.1), one(0.0), one(1.0), one(0.0), 1e-7, 1e-10, reach=one(3.0))
    assert solved[0] and not dead[0] and u[0] == pytest.approx(1.0, abs=1e-8)
    u, v, solved, dead = OpticalModel._solve(None, cubic, one(0.1), one(0.0), one(1.0), one(0.0), 1e-7, 1e-10, reach=one(1.0))
    assert not solved[0] and not dead[0] and u[0] == pytest.approx(0.1)          # still too far after halving: given up
