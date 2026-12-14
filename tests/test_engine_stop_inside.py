# -*- coding: utf-8 -*-
"""The stop inside the lens.  The picture engine is asked for a ray by the point where it passes the stop; with the
stop behind lens surfaces it starts the ray on a plane in front of the lens and finds the starting point from which
the ray meets the stop at that point.  Its rays are then the rays of the design tracer, which aims in its own way:
compared here for a plane stop in air between elements, a stop on a refracting aspheric surface, a stop on the first
surface, and with plane dummy surfaces in front, as the files of design programs have them.  The light a part of the
stop takes is compared too: a far object point lights the plane in front of the lens evenly, not the stop."""
import dataclasses
import math
import sys
from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent / "design"))

import helpers as H
import test_engine_high_order as T
from lensrestore.design import export as EX
from lensrestore.design.metrics import first_order
from lensrestore.design.model import Surface
from lensrestore.design.trace import OpticalModel
from lensrestore.engine.optrender import aim
from lensrestore.engine.optrender.lens import Prescription, Tracer
from lensrestore.engine.optrender.pupil import trace_bundles

#: a ray of the engine meets the stop this close to the point it was asked for [mm]
TOL_STOP = 1.0e-9
#: image points of the two tracers [mm] (a pixel is about 2e-3 mm): the two aim at the same stop point to 1e-10 mm
#: each, and a strongly aspheric lens turns that into this much at the image
TOL_IMAGE = 2.0e-7
#: path length relative to the chief ray [mm] (a wavelength is about 5e-4 mm)
TOL_PATH = 2.0e-7
#: energy of a whole bundle relative to the axis, engine against design tracer.  The two find the open part of a cell
#: at the edge of an aperture in different ways; on a grid of 64 cells that is this much where a bundle is cut
TOL_ENERGY = 6.0e-3
#: energy of one cell that lies well inside its bundle, relative to the whole bundle of the axis.  Both tracers take
#: it from differences of neighbouring rays, with steps of their own; where the light changes fastest over the stop
#: (the outer field of the strongest test lens) they differ by 0.05 %
TOL_CELL = 1.0e-3


def stop_between(s: float = 1.0):
    """The strongly aspheric lens of the high-order test with a plane stop in the air space behind its first element."""
    d = T.strong_lens(s)
    sf = d.surfaces
    d.surfaces = [sf[1], dataclasses.replace(sf[2], thickness=0.15),
                  Surface(thickness=sf[2].thickness - 0.15, is_stop=True, semi_diameter=0.7)] + sf[3:]
    return d


def stop_on_surface(s: float = 1.0):
    """The same lens with the stop on the rear surface of its first element (a Q-type asphere of 14 terms)."""
    d = T.strong_lens(s)
    sf = d.surfaces
    d.surfaces = [sf[1], dataclasses.replace(sf[2], is_stop=True, clip=False)] + sf[3:]
    return d


def dummies_in_front(s: float = 1.0):
    """Like a file of a design program: plane dummy surfaces in air in front of the first element (one of them of
    no thickness), the stop on the rear surface of that element."""
    d = stop_on_surface(s)
    d.surfaces = [Surface(thickness=0.3), Surface(thickness=0.0), Surface(thickness=0.05)] + d.surfaces
    return d


def curved_stop_in_air():
    """A stop surface in air that is no plane, in front of a singlet."""
    d = T.plain_lens(stop_thickness=0.3)
    d.surfaces[0].curvature = 1 / 6.0
    return d


LENSES = {
    "plane stop between the elements": (H.triplet_stop_inside, [0.0, 10.0, 14.0]),
    "stop on the first surface": (H.perfect_lens, [0.0, 5.0, 15.0]),
    "curved stop in air": (curved_stop_in_air, [0.0, 10.0, 20.0]),
    "aspheric, plane stop behind the first element": (stop_between, [0.0, 20.0, 30.0]),
    "aspheric, stop on a lens surface": (stop_on_surface, [0.0, 20.0, 30.0]),
    "aspheric, dummy planes in front": (dummies_in_front, [0.0, 20.0, 33.0]),
}


def setup(design):
    doc, rep = EX.to_renderer_doc(design)
    pres = Prescription.from_doc(doc)
    tracer = Tracer(pres, doc["wavelengths_um"])
    # the design tracer on the lens of the file: the same polynomial surfaces and two-number glasses
    return doc, rep, pres, tracer, OpticalModel(EX.lens_from_renderer_doc(doc))


def grid(n: int = 17):
    g = np.linspace(-1.0, 1.0, n)
    px, py = np.meshgrid(g, g)
    m = px ** 2 + py ** 2 <= 1.0
    return px[m], py[m]


@pytest.mark.parametrize("name", list(LENSES))
def test_the_engine_traces_the_rays_of_the_design_tracer(name):
    make, fields = LENSES[name]
    design = make()
    doc, rep, pres, tr, model = setup(design)
    assert tr.k_stop == design.stop_index + 1 and doc["surfaces"][0]["role"] == "launch"
    assert tr.r_stop == pytest.approx(model.r_stop, rel=1e-13)
    px, py = grid()
    xs, ys = px * tr.r_stop, py * tr.r_stop
    colours = sorted({0, len(doc["wavelengths_um"]) - 1})
    compared = 0
    for deg in fields:
        th = math.radians(deg)
        fv = np.full(xs.shape, th)
        for wi in colours:
            w = np.full(xs.shape, wi)
            u, v, solved = model.aim_stop(fv, xs, ys, w)
            d = model.trace_launch(fv, u, v, w, record=True)
            margins = model.edge_margins(d.heights)
            inside = d.ok & solved & ((margins >= 0).all(0) if margins.shape[0] else True)
            clear = d.ok & solved & ((np.abs(margins).min(0) > 1e-9) if margins.shape[0] else True)
            e = tr.trace_field(th, px, py, wi, record=True)
            valid = e.valid.numpy()
            # the same rays pass (rays that graze the edge of an aperture may fall on either side)
            assert not ((inside != valid) & clear).any(), (name, deg, wi)
            # the rays of the engine meet the stop where they were asked to
            hit = tr.trace(xs, ys, np.zeros_like(xs), np.full_like(xs, math.sin(th)), np.full_like(xs, math.cos(th)), wi,
                           apertures=False, s_end=tr.k_stop)
            found = hit.valid.numpy()
            assert found[inside].all(), (name, deg, wi)
            assert np.hypot(hit.x.numpy() - xs, hit.y.numpy() - ys)[found].max() < TOL_STOP, (name, deg, wi)
            # chief ray: through the centre of the stop, the same image point
            uc, vc, sc = model.aim_stop(np.array([th]), np.array([0.0]), np.array([0.0]), np.array([wi]))
            dc = model.trace_launch(np.array([th]), uc, vc, np.array([wi]))
            ec = tr.chief_rays(np.array([th]), wi)
            assert bool(ec.valid[0]) and bool(dc.ok[0] and sc[0]), (name, deg, wi)
            assert abs(float(ec.y[0]) - float(dc.y[0])) < 1e-9 and abs(float(ec.x[0])) < 1e-9, (name, deg, wi)
            # image points and path lengths relative to the chief ray, away from rays about to be totally reflected
            steady = inside & valid & (e.margins.numpy()[-(tr.S - 1):].min(0) > T.BRINK)
            assert steady.sum() >= 0.5 * inside.sum() > 0, (name, deg, wi)
            dev = np.hypot(e.x.numpy() - d.x, e.y.numpy() - d.y)
            assert dev[steady].max() < TOL_IMAGE, (name, deg, wi, dev[steady].max())
            path = np.abs((e.opl.numpy() - float(ec.opl[0])) - (d.opl - float(dc.opl[0])))
            assert path[steady].max() < TOL_PATH, (name, deg, wi, path[steady].max())
            compared += int(steady.sum())
    assert compared > 500


def test_the_stop_is_as_large_as_the_real_rim_ray_of_the_entrance_pupil():
    """A file that gives a pupil diameter: the ray that enters at the rim of that pupil passes the rim of the stop,
    in the design tracer and in the engine, and the F-number of that ray is the working F-number of the sheet."""
    for make in (H.triplet_stop_inside, stop_between, stop_on_surface):
        design = make()
        own = OpticalModel(design)
        assert own.stop_sized_by == "real marginal ray" and own.r_stop > own.r_stop_paraxial * 1.005
        doc, rep, pres, tr, model = setup(design)
        assert doc["aperture"]["stop_diameter_mm"] == pytest.approx(2 * own.r_stop, rel=1e-13)
        assert doc["aperture"]["entrance_pupil_diameter_mm"] == pytest.approx(design.aperture.value, rel=1e-12)
        wi = design.primary_index
        e = tr.trace_field(0.0, np.array([0.0]), np.array([1.0]), wi, apertures=False)
        fno = 1.0 / (2.0 * math.hypot(float(e.L[0]), float(e.M[0])))
        assert fno == pytest.approx(first_order(model)["fno_working"], rel=1e-8)
        # the starting point of that ray is the rim of the entrance pupil the file gives
        z = np.zeros(1)
        lx, ly, found = aim.launch(tr, tr.tensor(z), tr.tensor(np.array([tr.r_stop])), tr.tensor(z), tr.tensor(z),
                                   tr.tensor(np.ones(1)), torch.full((1,), wi, dtype=torch.long))
        assert bool(found[0]) and abs(float(ly[0])) == pytest.approx(0.5 * design.aperture.value, rel=1e-8)


def test_the_engine_is_not_led_astray_by_a_surface_that_means_nothing_beyond_the_beam():
    """A strong element in front of the stop whose front surface has a high-order term that is next to nothing inside
    the beam and explodes just beyond it.  The first guess for the ray through the rim of the stop lies a few per
    cent beyond the rim of the pupil, out there: the ray that comes back is still the ray of the design tracer,
    so the tables are made for the lens of the sheet."""
    import test_aim_from_inside as TA
    plain = first_order(OpticalModel(TA.strong_element()))["fno_working"]
    for margin, order, coeff in ((0.02, 13, 2e-4), (0.003, 13, 2e-4), (0.02, 12, 2e-4), (0.01, 13, 2e-4)):
        design = TA.strong_element(margin, order, coeff)
        doc, rep, pres, tr, model = setup(design)
        wi = design.primary_index
        want = first_order(model)["fno_working"]
        assert want == pytest.approx(plain, rel=3e-2), (margin, order, coeff)     # still about the lens without the term
        e = tr.trace_field(0.0, np.array([0.0]), np.array([1.0]), wi, apertures=False)
        assert bool(e.valid[0]), (margin, order, coeff)
        fno = 1.0 / (2.0 * math.hypot(float(e.L[0]), float(e.M[0])))
        assert fno == pytest.approx(want, rel=1e-6), (margin, order, coeff)
        z = np.zeros(1)
        lx, ly, found = aim.launch(tr, tr.tensor(z), tr.tensor(np.array([tr.r_stop])), tr.tensor(z), tr.tensor(z),
                                   tr.tensor(np.ones(1)), torch.full((1,), wi, dtype=torch.long))
        # ... which starts at the rim of the entrance pupil of the file (where the term has changed the rim itself, the
        # first ray from the axis outwards that reaches the rim of the stop starts a little inside it, in both tracers)
        assert bool(found[0]) and abs(float(ly[0])) == pytest.approx(0.5 * design.aperture.value, rel=1e-7 if margin >= 0.01 else 1e-3),             (margin, order, coeff)
        # the whole axial beam and a beam off the axis: the image points of the design tracer
        px, py = grid(13)
        xs, ys = px * tr.r_stop, py * tr.r_stop
        for deg in (0.0, 4.0):
            th = math.radians(deg)
            fv = np.full(xs.shape, th)
            u, v, solved = model.aim_stop(fv, xs, ys, np.full(xs.shape, wi))
            d = model.trace_launch(fv, u, v, np.full(xs.shape, wi))
            ev = tr.trace_field(th, px, py, wi, apertures=False)
            both = d.ok & solved & ev.valid.numpy()
            assert both.sum() >= (0.97 if margin >= 0.01 else 0.9) * xs.size, (margin, order, coeff, deg, int(both.sum()), xs.size)
            assert np.hypot(ev.x.numpy() - d.x, ev.y.numpy() - d.y)[both].max() < TOL_IMAGE, (margin, order, coeff, deg)


def test_first_order_data_of_the_engine_with_the_stop_inside():
    for name in ("plane stop between the elements", "aspheric, stop on a lens surface", "aspheric, dummy planes in front"):
        design = LENSES[name][0]()
        doc, rep, pres, tr, model = setup(design)
        gap = float(doc["surfaces"][0]["thickness"])            # the engine counts from the plane where the rays start
        par = pres.paraxial(pres.primary_um)
        assert par["efl_mm"] == pytest.approx(model.efl, rel=1e-10)
        assert par["z_exit_pupil"] == pytest.approx(model.z_xp + gap, rel=1e-9, abs=1e-9)
        ep = aim.entrance_pupil(tr)
        wi = design.primary_index
        assert ep["distance_mm"][wi] == pytest.approx(model.z_ep + gap, rel=1e-7, abs=1e-7)
        assert ep["radius_mm"][wi] == pytest.approx(model.r_ep, rel=1e-7)


def test_bundles_stay_finite_where_part_of_the_pupil_has_no_ray():
    """Far out in the field some stop points have no ray (it would have to pass outside the lens in front of the
    stop).  The bundles of the wave-front tables then cover less, and every number in them is still a number."""
    design = stop_between()
    doc, rep, pres, tr, model = setup(design)
    zxp = pres.paraxial(pres.primary_um)["z_exit_pupil"]
    angles = [math.radians(v) for v in (0.0, 20.0, 38.0)]
    wi = design.primary_index
    b = trace_bundles(tr, angles, [wi] * len(angles), tr.z_image, zxp, n_p=32)
    for key, val in b.items():
        if isinstance(val, np.ndarray) and val.dtype != bool:
            assert np.isfinite(val).all(), key
    share = [float(o.mean()) for o in b["ok"]]
    assert share[0] == 1.0 and share[1] > 0.9 and 0.0 < share[2] < 0.3
    # on the axis the stop takes the light of the entrance pupil the file gives (the energy of a bundle is counted
    # in units of the entrance pupil of the rays near the axis)
    near = aim.table(tr)["r_ep"]
    assert b["T"][0] * near ** 2 == pytest.approx((0.5 * design.aperture.value) ** 2, rel=3e-3)
    assert 0.0 < b["T"][2] < 0.5 * b["T"][0] and b["Oz"][2] > 0.0
    # a ray that has no starting point is not valid, and nothing of it is a number
    th = math.radians(38.0)
    px, py = grid()
    e = tr.trace_field(th, px, py, 0)
    lost = ~e.valid.numpy()
    assert lost.any() and e.valid.numpy().any()
    xs, ys = px * tr.r_stop, py * tr.r_stop
    z = np.zeros_like(xs)
    lx, ly, found = aim.launch(tr, tr.tensor(xs), tr.tensor(ys), tr.tensor(z), tr.tensor(np.full_like(xs, math.sin(th))),
                               tr.tensor(np.full_like(xs, math.cos(th))), torch.zeros(len(xs), dtype=torch.long))
    assert (~found).any() and torch.isnan(lx[~found]).all() and torch.isfinite(lx[found]).all()
    assert not e.valid.numpy()[~found.numpy()].any()


def on_grid(px, py, val, n: int):
    """Values of the cells of a bundle on the full n x n grid over the stop (not a number where there is no cell)."""
    dp = 2.0 / n
    g = np.full((n, n), np.nan)
    g[np.rint((py + 1.0) / dp - 0.5).astype(int), np.rint((px + 1.0) / dp - 0.5).astype(int)] = val
    return g


@pytest.mark.parametrize("name", list(LENSES))
def test_the_stop_takes_the_light_of_its_entrance_pupil(name):
    """A cell of the stop carries the light of the patch of the plane in front of the lens whose rays pass through
    it.  The design tracer counts the same from its own rays (energy per stop area of a bundle).  Compared: the
    energy of whole bundles relative to the axis, and cell by cell well inside the bundles.  The energy is what the
    relative illumination and the weights of the wave front are made of."""
    make, fields = LENSES[name]
    design = make()
    doc, rep, pres, tr, model = setup(design)
    n = 64
    th = [math.radians(v) for v in fields]
    assert th[0] == 0.0
    compared, spread = 0, 1.0
    colours = sorted({0, len(doc["wavelengths_um"]) - 1})
    for wi, k in [(w, k) for w in colours for k in range(len(th))]:
        t = th[k]
        if k == 0:                                               # a new colour: its bundles, its axis
            zxp = pres.paraxial(float(doc["wavelengths_um"][wi]))["z_exit_pupil"]
            b = trace_bundles(tr, th, [wi] * len(th), tr.z_image, zxp, n_p=n)
            sb0 = model.stop_bundle(0.0, wi, n_pupil=n)
        sb = sb0 if k == 0 else model.stop_bundle(t, wi, n_pupil=n)
        whole = b["T"][k] * math.cos(t) / b["T"][0]
        assert whole == pytest.approx(sb.energy / sb0.energy, rel=TOL_ENERGY), (name, fields[k])
        eng = on_grid(b["Px"], b["Py"], b["f"][k] * math.cos(t) / (math.pi * b["T"][0]), n)
        des = on_grid(sb.px, sb.py, sb.e_dens / sb0.energy, n)
        full = np.nan_to_num(on_grid(sb.px, sb.py, sb.cover, n)) > 0.999
        inner = full.copy()                                      # cells whose neighbours are open too
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                inner &= np.roll(np.roll(full, di, 0), dj, 1)
        inner[[0, -1], :] = False
        inner[:, [0, -1]] = False
        assert inner.sum() > 20, (name, fields[k])
        dev = np.abs(eng[inner] / des[inner] - 1.0)
        assert dev.max() < TOL_CELL, (name, fields[k], wi, float(dev.max()))
        # the amplitude of the wave front carries the square root of that light (the blur is made of the amplitude)
        power = b["amp"][k].astype(float) ** 2 * b["sz"][k] / np.maximum(b["jac"][k].astype(float), 1e-300)
        dev = np.abs(on_grid(b["Px"], b["Py"], power, n)[inner] / on_grid(b["Px"], b["Py"], b["f"][k], n)[inner] - 1.0)
        assert dev.max() < 1e-4, (name, fields[k], wi, float(dev.max()))
        compared += int(inner.sum())
        spread = max(spread, float(des[inner].max() / des[inner].min()))
    assert compared > 1500 * len(colours)
    if tr.k_stop > 1:                                             # surfaces of the lens in front of the stop
        assert spread > 1.05, (name, spread)                      # ... light the stop unevenly
    if name == "aspheric, plane stop behind the first element":
        # the open area of the stop alone is not the light it takes: here they are 0.76 and 0.87 of the axis
        t, wi = th[-1], 0
        sb0 = model.stop_bundle(0.0, wi, n_pupil=n)
        sb = model.stop_bundle(t, wi, n_pupil=n)
        area = sb.transmission / sb0.transmission * math.cos(t)
        assert area < 0.8 < 0.85 < sb.energy / sb0.energy


def test_the_steps_before_the_tables_take_a_stop_inside():
    """What the table build asks of the tracer first: how far out chief rays go, the field angle of an image height,
    the table of chief rays, the wave-front error over focus.  With the stop inside every one of these rays is aimed."""
    from lensrestore.engine.optrender.pupil import chief_fail_angle, chief_table, corner_angle, rms_wavefront_metric
    doc, rep, pres, tr, model = setup(dummies_in_front())
    z = tr.z_image
    t33 = math.radians(33.0)
    far = chief_fail_angle(tr, 0, z)
    assert t33 < far <= math.radians(60.0)
    h33 = float(tr.chief_rays(np.array([t33]), 0).y[0])
    assert corner_angle(tr, h33, 0, z, hi_deg=min(60.0, math.degrees(far))) == pytest.approx(t33, abs=1e-6)
    ct = chief_table(tr, np.linspace(0.0, t33, 12), z)
    assert ct.valid.all() and (np.diff(ct.h, axis=1) > 0).all() and ct.h[0, -1] == pytest.approx(h33, rel=1e-9)
    for w in range(len(doc["wavelengths_um"])):                  # the chief rays of the design tracer, every colour
        uc, vc, sc = model.aim_stop(np.array([t33]), np.array([0.0]), np.array([0.0]), np.array([w]))
        dc = model.trace_launch(np.array([t33]), uc, vc, np.array([w]))
        assert bool(sc[0] and dc.ok[0]) and ct.h[w, -1] == pytest.approx(float(dc.y[0]), abs=1e-9)
    zxp = pres.paraxial(pres.primary_um)["z_exit_pupil"]
    m = rms_wavefront_metric(tr, [0.0, 0.5 * t33], [0, 0], [0.5, 0.5], [z - 0.03, z, z + 0.03], zxp, n_p=16)
    assert np.shape(m) == (3,) and np.isfinite(m).all() and (np.asarray(m) > 0).all()


def test_how_far_the_chief_ray_goes_does_not_depend_on_the_size_of_the_stop():
    """The chief ray passes the centre of the stop, whatever the size of the stop.  The table of chief rays follows
    it from one field angle to the next, so a small stop (whose chief rays start many pupil radii away from the
    paraxial ones far out in the field) reaches as far as a large one: to where the design tracer loses the chief
    ray as well."""
    from lensrestore.engine.optrender.pupil import chief_fail_angle
    ends = {}
    for epd in (10.0, 2.0, 0.6):
        design = H.triplet_stop_inside()
        design.aperture = dataclasses.replace(design.aperture, value=epd)
        doc, rep, pres, tr, model = setup(design)
        tab = aim.table(tr)
        ends[epd] = [int(tab["ok"][w].sum()) for w in range(tab["ok"].shape[0])]
        for w in range(len(doc["wavelengths_um"])):
            reach = model.chief_reach(w)[0]                       # the design tracer: to the image plane
            last = chief_fail_angle(tr, w, tr.z_image)            # the engine: the last chief ray that is valid
            assert math.radians(20.0) < reach < math.radians(60.0)
            assert reach - tab["step"] - 1e-9 <= last <= reach + 1e-9, (epd, w, math.degrees(reach), math.degrees(last))
    assert ends[10.0] == ends[2.0] == ends[0.6] and min(ends[10.0]) > 80


def test_field_angles_beyond_the_table_give_no_rays():
    doc, rep, pres, tr, model = setup(H.triplet_stop_inside())
    px, py = grid(9)
    for deg in (75.0, 89.0):                                     # no chief ray out there
        e = tr.trace_field(math.radians(deg), px, py, 0)
        assert not e.valid.any()
    tab = aim.table(tr)
    assert tab is aim.table(tr) and len(aim._CACHE) <= aim._CACHE_MAX
    assert bool(tab["ok"][:, 0].all()) and not bool(tab["ok"][:, -1].any())      # the chief rays end inside the table


def test_a_front_stop_lens_never_comes_to_the_aiming(monkeypatch):
    design = T.strong_lens()
    doc, rep = EX.to_renderer_doc(design)
    assert set(doc["aperture"]) == {"epd_mm"} and "role" not in doc["surfaces"][0]
    tr = Tracer(Prescription.from_doc(doc), doc["wavelengths_um"])
    assert tr.k_stop == 0

    def boom(*a, **k):
        raise AssertionError("a lens with the stop in front must not be aimed")
    monkeypatch.setattr(aim, "launch", boom)
    monkeypatch.setattr(aim, "table", boom)
    px, py = grid(9)
    e = tr.trace_field(math.radians(20.0), px, py, 0)
    assert e.valid.any() and e.start is None                     # the rays start where they were asked for
    zxp = tr.pres.paraxial(tr.pres.primary_um)["z_exit_pupil"]
    b = trace_bundles(tr, [0.0, 0.3], [0, 0], tr.z_image, zxp, n_p=16)
    assert b["ok"].any()
    # every cell of a stop in front is lit alike: the weight of a ray is the open part of its cell, at most 1
    assert aim.cell_energy(tr, None, (5, 2, 1), 0.002) is None and float(b["f"].max()) == 1.0


def test_the_lens_file_of_the_engine_is_the_same_lens_again():
    for name in ("plane stop between the elements", "aspheric, dummy planes in front"):
        doc, rep, pres, tr, model = setup(LENSES[name][0]())
        out = pres.to_doc(stop_radius_mm=tr.r_stop)
        assert set(out["aperture"]) == {"stop_diameter_mm"} and out["surfaces"][0]["role"] == "launch"
        again = Prescription.from_doc(out)
        assert again.optical_hash(tr.r_stop) == pres.optical_hash(tr.r_stop)
        assert aim.stop_index(again.surfaces) == tr.k_stop
    front = Prescription.from_doc(EX.to_renderer_doc(T.strong_lens())[0])
    assert set(front.to_doc(stop_radius_mm=0.8)["aperture"]) == {"epd_mm"}


def test_layouts_the_engine_does_not_take():
    doc = EX.to_renderer_doc(H.triplet_stop_inside())[0]

    def changed(edit):
        import copy
        d = copy.deepcopy(doc)
        edit(d)
        return d

    def build(d):
        return Tracer(Prescription.from_doc(d), d["wavelengths_um"])

    build(doc)                                                    # the file as written is taken
    with pytest.raises(NotImplementedError, match="launch"):      # the stop inside and no plane to start from
        build(changed(lambda d: d["surfaces"].pop(0)))
    with pytest.raises(NotImplementedError, match="launch"):      # the first entry is no plane in air
        build(changed(lambda d: d["surfaces"][0].update(radius=50.0)))
    with pytest.raises(NotImplementedError, match="launch"):
        build(changed(lambda d: d["surfaces"][0].update(semi_diameter=9.0)))
    with pytest.raises(NotImplementedError, match="exactly one stop"):
        build(changed(lambda d: d["surfaces"][2].update(is_stop=True, semi_diameter=7.0)))
    with pytest.raises(NotImplementedError, match="negative"):
        build(changed(lambda d: d["surfaces"][0].update(thickness=-0.5)))
    # with the stop inside, a pupil diameter or an F-number is not the size of the stop surface: such a file is not
    # taken (the part that reads design files would take them for the beam in front of the lens: two lenses)
    assert set(doc["aperture"]) == {"stop_diameter_mm", "entrance_pupil_diameter_mm"}
    for block in ({"epd_mm": 10.0}, {"image_fno": 5.0}, {"epd_mm": 10.0, "stop_diameter_mm": 8.0},
                  {"image_fno": 5.0, "stop_diameter_mm": 8.0}, {}):
        with pytest.raises(NotImplementedError, match="stop_diameter_mm"):
            build(changed(lambda d: d.update(aperture=dict(block))))
    # the design side reads such blocks its own way, and the pipeline then writes the lens again (engine_ready)
    assert EX.engine_ready(doc, EX.lens_from_renderer_doc(doc))
    for block in ({"epd_mm": 10.0}, {"epd_mm": 10.0, "stop_diameter_mm": 8.0}):
        d = changed(lambda d: d.update(aperture=dict(block)))
        assert not EX.engine_ready(d, EX.lens_from_renderer_doc(d))
    bare = changed(lambda d: (d["surfaces"].pop(0), d.update(aperture={"epd_mm": 10.0})))
    assert not EX.engine_ready(bare, EX.lens_from_renderer_doc(bare))
    front = EX.to_renderer_doc(T.strong_lens())[0]
    assert EX.engine_ready(front, EX.lens_from_renderer_doc(front))


def test_the_rays_over_the_stop_continue_from_the_pieces_an_earlier_run_kept(tmp_path):
    """the table build traces the rays over the stop a piece of field nodes at a time, says each piece, and keeps it: a
    run that was stopped goes on from the kept pieces, and the arrays are the same as those of one uninterrupted run"""
    from lensrestore.engine.optrender import stash
    from lensrestore.engine.optrender import tables as TB
    design = stop_between()
    doc, rep, pres, tr, model = setup(design)
    zxp = pres.paraxial(pres.primary_um)["z_exit_pupil"]
    theta = np.radians([0.0, 8.0, 16.0, 24.0, 30.0])
    L, n_p = len(doc["wavelengths_um"]), 24
    J = int(TB.pupil_grid(n_p)[0].size)
    small = 2 * L * J * 4 * 10                                    # two field nodes per piece
    plain = TB._trace_pupil(tr, theta, L, tr.z_image, zxp, n_p, budget_bytes=small)
    said = []
    st = stash.Stash(tmp_path, "k", log=said.append)
    first = TB._trace_pupil(tr, theta, L, tr.z_image, zxp, n_p, budget_bytes=small, keep=st, log=said.append)
    assert [s.split(" (")[0] for s in said] == ["pupil bundles: %d of 5 field nodes" % k for k in (2, 4, 5)]
    assert len(list((tmp_path / "build_phases").glob("*_piece_*.npz"))) == 3
    next((tmp_path / "build_phases").glob("*_piece_2.npz")).unlink()     # the run stopped before its second piece was kept
    said.clear()
    again = TB._trace_pupil(tr, theta, L, tr.z_image, zxp, n_p, budget_bytes=small, keep=st, log=said.append)
    assert ["kept from an earlier run" in s for s in said] == [True, False, True]
    for a, b, c in ((plain, first, again),):
        for x, y, z in zip(a[1:], b[1:], c[1:]):
            assert np.array_equal(x, y) and np.array_equal(x, z)
        for k in a[0]:
            assert np.array_equal(a[0][k], b[0][k]) and np.array_equal(a[0][k], c[0][k])


def test_the_mtf_refinement_continues_from_the_pieces_an_earlier_run_kept(tmp_path, monkeypatch):
    """the MTF refinement of the table build tests a piece of intervals at a time, says each piece and keeps it: a run
    that was stopped goes on from the kept pieces and makes the same nodes and arrays as one uninterrupted run"""
    from lensrestore.engine.optrender import stash
    from lensrestore.engine.optrender import tables as TB
    from lensrestore.engine.optrender.spectral import SpectralModel
    sp = SpectralModel(wavelengths_um=[0.6, 0.54, 0.47], channel_of=[0, 1, 2], weights=[1.0, 1.0, 1.0], ref_index=[0, 1, 2])
    pres = Prescription.from_doc(EX.to_renderer_doc(stop_between())[0])
    tr = Tracer(pres, list(sp.wavelengths_um))
    zxp = pres.paraxial(pres.primary_um)["z_exit_pupil"]
    theta = np.radians([0.0, 12.0, 20.0, 26.0, 30.0])
    L, n_p, dev = sp.n_wavelengths, 24, torch.device("cpu")
    pupil, T, h, M, N = TB._trace_pupil(tr, theta, L, tr.z_image, zxp, n_p)
    rho = 1.02 * float(h[1, -1])
    delta, K = 0.5e-3, 65
    grid = torch.as_tensor((np.arange(K) - K // 2) * delta, dtype=torch.float64, device=dev)

    def refine(keep, said):
        return TB._mtf_refine(tr, sp, h[1] / rho, theta, {k: v.copy() for k, v in pupil.items()}, T.copy(), h.copy(), M.copy(),
                              N.copy(), tr.z_image, zxp, n_p, grid, delta, 0.002, rho, float(h[1, -1]) / rho, 0.3, 1.0e-4, 1.0e-3,
                              10, dev, said.append, keep=keep)

    plain = refine(None, [])
    st, said, files = stash.Stash(tmp_path, "k", log=print), [], []
    save = stash.Chunks.save

    def save_and_note(self, i, arrays):                                  # the pieces in the order they were kept (not by file time)
        save(self, i, arrays)
        files.append(self._file(i))

    monkeypatch.setattr(stash.Chunks, "save", save_and_note)
    first = refine(st, said)
    monkeypatch.setattr(stash.Chunks, "save", save)
    pieces = [s for s in said if " intervals tested (" in s]
    assert all(f.exists() for f in files) and sorted(files) == sorted((tmp_path / "build_phases").glob("*_piece_*.npz"))
    assert len(pieces) == len(files) >= 2 and not any("kept from" in s for s in pieces)
    assert len(first[-1]) >= 2 and len(first[0]) > len(theta)           # two rounds or more, new nodes
    files[-1].unlink()                                                  # the run stopped before its last piece was kept
    said.clear()
    again = refine(st, said)
    assert ["kept from an earlier run" in s for s in said if " intervals tested (" in s] == [True] * (len(files) - 1) + [False]
    for a in (first, again):
        assert a[-1] == plain[-1]
        for x, y in zip(plain[:-1], a[:-1]):
            if isinstance(x, dict):
                assert sorted(x) == sorted(y) and all(np.array_equal(x[k], y[k]) for k in x)
            else:
                assert np.array_equal(x, y)
