# -*- coding: utf-8 -*-
"""Command-sequence files without the wide-angle mode (WID) are read the way the design program reads them: the
beam of a field is the paraxial entrance pupil, centred on the chief ray of that field, each half cut on its own by
the vignetting factors (VUX, VLX, VUY, VLY); the chief ray passes the point the CRA lines give, else the centre of
the stop; the stop and the clear apertures then block what passes outside them.  The design check and the picture
engine (lens file with a ``pupil`` block) use the same beam.  A front stop without factors or chief-ray points is
the same beam in the stop frame and keeps the numbers it had."""
import math
import sys
from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import helpers as H
from lensrestore.design import export as EX
from lensrestore.design.check import format_sheet
from lensrestore.design.codev import parse_seq
from lensrestore.design.materials import ModelGlass
from lensrestore.design.metrics import SheetOptions, compute_sheet, mark_sensor
from lensrestore.design.model import ApertureSpec, FieldSpec, LensDesign, Surface
from lensrestore.design.trace import OpticalModel
from lensrestore.engine.optrender.lens import Prescription, Tracer
from lensrestore.engine.optrender.pupil import trace_bundles

#: upper / lower cut-off of the pupil in y for the three fields (0, 10, 14 degrees): half axes 1 - factor
UP, LO = [0.0, 0.1, 0.2], [0.0, 0.15, 0.3]
#: the chief rays of fields 2 and 3 pass the first lens surface this far above the ray aimed at the stop centre [mm]
SHIFT = 0.3


def bare_triplet(up=UP, lo=LO) -> LensDesign:
    """The triplet with the stop inside, without clear apertures: only the factors and the entrance pupil shape the
    beam."""
    lens = H.triplet_stop_inside()
    for s in lens.surfaces:
        s.clip, s.semi_diameter = False, None
    lens.fields = FieldSpec("angle", [0, 0, 0], [0, 10, 14],
                            vdy=[(b - a) / 2 for a, b in zip(up, lo)], vcy=[(b + a) / 2 for a, b in zip(up, lo)])
    return lens


def chief_on_first_surface(model: OpticalModel, deg: float) -> float:
    fv = np.radians([deg])
    u, v, ok = model.chief_launch(fv, model.primary)
    assert ok[0]
    return float(model.trace_launch(fv, u, v, model.primary, last=0).y[0])


@pytest.fixture(scope="module")
def files():
    text = H.write_seq(bare_triplet())
    natural = OpticalModel(parse_seq(text))
    ys = {f: chief_on_first_surface(natural, deg) for f, deg in ((2, 10.0), (3, 14.0))}
    cra = text.rstrip() + "\n" + "".join(f"CRA S1 F{f} 0.0 {ys[f] + SHIFT:.9f}\n" for f in (2, 3))
    # a point for field 2 only: the chief ray of field 3 passes the stop centre (points on two surfaces)
    mixed = text.rstrip() + "\n" + f"CRA S1 F2 0.0 {ys[2] + SHIFT:.9f}\n"
    # the axis field has factors of its own
    axis = H.write_seq(bare_triplet(up=[0.1, 0.1, 0.2], lo=[0.05, 0.15, 0.3]))
    return {"plain": text, "cra": cra, "mixed": mixed, "axis": axis, "ys": ys}


def test_the_factors_cut_each_half_of_the_entrance_pupil(files):
    lens = parse_seq(files["plain"])
    assert lens.fields.frame == "entrance_pupil" and not lens.vignetting_converted and not lens.fields.has_cra()
    m = OpticalModel(lens)
    assert m.ep_frame and m.stop_sized_by == "entrance pupil" and not m.stop_clips
    for i, deg in enumerate((0.0, 10.0, 14.0)):
        t = m.stop_bundle(math.radians(deg), m.primary, 64).transmission
        assert t == pytest.approx(0.5 * ((1 - UP[i]) + (1 - LO[i])), abs=4e-3), deg
    # negative factors widen the pupil
    wide = bare_triplet()
    wide.fields.vcy, wide.fields.vdy = [0.0, 0.0, -0.1], [0.0, 0.0, 0.0]
    w = OpticalModel(parse_seq(H.write_seq(wide)))
    assert w.stop_bundle(math.radians(14.0), w.primary, 64).transmission == pytest.approx(1.1, abs=4e-3)


def test_the_chief_ray_passes_the_point_of_the_cra_lines(files):
    lens = parse_seq(files["cra"])
    assert lens.fields.has_cra() and lens.fields.cra[0] is None and lens.fields.cra[1][0] == 0
    m = OpticalModel(lens)
    for f, deg in ((2, 10.0), (3, 14.0)):
        assert chief_on_first_surface(m, deg) == pytest.approx(files["ys"][f] + SHIFT, abs=1e-7)
    # between the fields of the file the point goes smoothly from one field to the next
    y12 = chief_on_first_surface(m, 12.0)
    assert min(files["ys"][2], files["ys"][3]) + SHIFT - 0.05 < y12 < max(files["ys"][2], files["ys"][3]) + SHIFT + 0.05
    # the pupil follows the chief ray: the same area, now cut around another ray
    t = m.stop_bundle(math.radians(14.0), m.primary, 64).transmission
    assert t == pytest.approx(0.5 * ((1 - UP[2]) + (1 - LO[2])), abs=4e-3)


@pytest.mark.parametrize("key, kind", [("plain", "stop"), ("cra", "plane"), ("mixed", "stop"), ("axis", "stop")])
def test_the_engine_traces_the_beam_of_the_design_check(files, key, kind):
    lens = parse_seq(files[key])
    m = OpticalModel(lens)
    doc, rep = EX.to_renderer_doc(lens, name="t")
    pupil = doc["pupil"]
    assert pupil["frame"] == "entrance_pupil" and pupil["chief"]["surface"] == kind
    assert doc["surfaces"][0]["role"] == "launch" and doc["ray_aiming"] == "entrance pupil (no aiming)"
    assert pupil["entrance_pupil_radius_mm"] == pytest.approx(m.r_ep, rel=1e-12) and pupil["stop_clips"] is False
    tr = Tracer(Prescription.from_doc(doc), doc["wavelengths_um"])
    assert tr.ep is not None
    th = np.asarray(pupil["field_angle_rad"], dtype=float)
    wi = m.primary
    eng = tr.chief_rays(th, wi, z_end=tr.z_image)
    des = m.chief(th, wi)
    assert np.abs(eng.y.cpu().numpy() - des.y).max() < 1e-7
    # also between the fields of the file and at every wavelength (one table of chief ray points for both)
    mid = np.concatenate([0.5 * (th[:-1] + th[1:]), [0.3 * th[-1]]])
    for w in range(len(doc["wavelengths_um"])):
        e = tr.chief_rays(mid, w, z_end=tr.z_image).y.cpu().numpy()
        assert np.abs(e - m.chief(mid, w).y).max() < 1e-7, w
    zxp = Prescription.from_doc(doc).paraxial(doc["wavelengths_um"][wi])["z_exit_pupil"]
    b = trace_bundles(tr, th, [wi] * th.size, tr.z_image, zxp, n_p=64, geometric=True)
    for i, t in enumerate(th):
        sb = m.stop_bundle(float(t), wi, 64)
        assert float(b["T"][i]) == pytest.approx(sb.transmission, abs=6e-3)
    # the working F-number of the axial beam
    r = tr.trace_field(0.0, np.array([0.0]), np.array([1.0]), wi, apertures=False)
    L, M, N = (float(v.cpu().numpy()[0]) for v in (r.L, r.M, r.N))
    fno = math.sqrt(L * L + M * M + N * N) / (2.0 * math.hypot(L, M))
    sheet = compute_sheet(lens, SheetOptions(rel_fields=(0.0,), n_pupil=16, with_mtf=False), m)
    assert fno == pytest.approx(sheet["first_order"]["fno_working"], rel=1e-6)
    # the lens file read back is the same lens in the same frame
    back = EX.lens_from_renderer_doc(doc)
    assert back.fields.frame == "entrance_pupil"
    mb = OpticalModel(back)
    assert np.abs(mb.chief(th, wi).y - des.y).max() < 1e-7
    assert mb.stop_bundle(float(th[-1]), wi, 64).transmission == pytest.approx(
        m.stop_bundle(float(th[-1]), wi, 64).transmission, abs=1e-9)


def test_the_zero_frequency_of_the_mtf_is_one_in_a_cut_pupil(files):
    """The image of the direct sum repeats with the spacing of the lit cells, so its window is one repeat of the
    lit part of the grid, and the zero-shift part of the cells cut by an aperture is put back: the MTF of a cut
    pupil is 1 at zero frequency and never exceeds 1."""
    lens = parse_seq(files["cra"])
    sheet = compute_sheet(lens, SheetOptions(rel_fields=(0.0, 1.0), n_pupil=32, freqs=(1e-3, 20.0)))
    for row in sheet["fields"]:
        mtf = row["mtf"]
        t0, s0 = mtf[sorted(mtf, key=float)[0]]
        assert t0 == pytest.approx(1.0, abs=2e-3) and s0 == pytest.approx(1.0, abs=2e-3)
        assert all(v <= 1.0 + 1e-6 for pair in mtf.values() for v in pair)


def model_singlet() -> LensDesign:
    g = ModelGlass("MODEL_1.516800_64.1700", 1.5168, 64.17)
    return LensDesign(name="front", surfaces=[
        Surface(thickness=2.0, is_stop=True, semi_diameter=5.0, clip=True),
        Surface(curvature=1 / 50.0, thickness=5.0, material=g.name),
        Surface(curvature=-1 / 50.0, thickness=47.0)],
        aperture=ApertureSpec("epd", 10.0), fields=FieldSpec("angle", [0, 0, 0], [0, 5, 10]),
        wavelengths_um=list(H.triplet_stop_inside().wavelengths_um), primary_index=1, materials={g.name: g})


def test_a_front_stop_without_factors_keeps_the_stop_frame():
    lens = model_singlet()
    plain = parse_seq(H.write_seq(lens))
    assert plain.fields.frame == "stop"                         # the entrance pupil is the stop: the same beam
    cut = model_singlet()
    cut.fields.vcy = [0.0, 0.0, 0.1]
    assert parse_seq(H.write_seq(cut)).fields.frame == "entrance_pupil"
    moved = H.write_seq(lens).rstrip() + "\nCRA S1 F3 0.0 0.2\n"   # the chief ray of field 3 off the stop centre
    assert parse_seq(moved).fields.frame == "entrance_pupil"
    small = model_singlet()
    small.surfaces[0].semi_diameter = 4.0                       # a stop smaller than the pupil clips the beam
    got = parse_seq(H.write_seq(small))
    assert got.fields.frame == "entrance_pupil"
    m = OpticalModel(got)
    share = (4.0 / 5.0) ** 2                                    # stop radius 4 mm of a 5 mm pupil radius
    assert m.stop_clips and m.stop_bundle(0.0, m.primary, 64).transmission == pytest.approx(share, abs=4e-3)


def test_a_curved_stop_keeps_the_entrance_pupil_frame():
    """The design program's entrance pupil lies in a plane across the axis; on a curved stop its rays land shifted
    by about sag x tan(field), so the stop frame is not the same beam there."""
    lens = model_singlet()
    first = lens.surfaces[1]
    lens.surfaces = [Surface(curvature=first.curvature, thickness=first.thickness, material=first.material,
                             is_stop=True, semi_diameter=5.0, clip=True), lens.surfaces[2]]
    got = parse_seq(H.write_seq(lens))
    assert got.fields.frame == "entrance_pupil"
    assert OpticalModel(got).ep_frame


def test_the_working_f_number_follows_the_factors_of_the_axis_field(files):
    plain = compute_sheet(parse_seq(files["plain"]), SheetOptions(rel_fields=(0.0,), n_pupil=16, with_mtf=False))
    axis = compute_sheet(parse_seq(files["axis"]), SheetOptions(rel_fields=(0.0,), n_pupil=16, with_mtf=False))
    f0, f1 = plain["first_order"]["fno_working"], axis["first_order"]["fno_working"]
    assert f1 == pytest.approx(f0 / 0.9, rel=2e-2)               # the upper rim at 1 - VUY = 0.9 of the pupil
    assert axis["first_order"]["fno_paraxial"] == pytest.approx(plain["first_order"]["fno_paraxial"], rel=1e-12)


def test_a_later_cra_line_replaces_an_earlier_one(files):
    base = files["plain"].rstrip() + "\n"
    a = parse_seq(base + "CRA S1 W2 F2 0.0 0.1\nCRA S1 F2 0.0 0.2\n")     # REF is 2
    assert a.fields.cra[1] == pytest.approx((0, 0.0, 0.2))
    b = parse_seq(base + "CRA S1 F2 0.0 0.2\nCRA S1 W2 F2 0.0 0.1\n")
    assert b.fields.cra[1] == pytest.approx((0, 0.0, 0.1))


def test_cra_lines_of_a_wide_angle_file_are_not_followed():
    text = H.write_seq(bare_triplet(), wide=True).rstrip() + "\nCRA S1 F3 0.0 0.5\n"
    lens = parse_seq(text)
    assert lens.fields.frame == "stop" and not lens.fields.has_cra()
    assert any("WID" in n.text and "CRA" in n.text for n in lens.notes.items)
    doc, _ = EX.to_renderer_doc(lens, name="t")
    assert "pupil" not in doc


def test_a_field_on_x_and_one_on_y_at_the_same_angle_use_the_first():
    lens = bare_triplet()
    lens.fields = FieldSpec("angle", [0, 10, 0], [0, 0, 10], vdx=[0, 0, 0], vcx=[0, 0.2, 0], vdy=[0, 0, 0],
                            vcy=[0, 0, 0.3])
    got = parse_seq(H.write_seq(lens))
    m = OpticalModel(got)
    assert m._file_field_order() == [0, 1]
    first = m._ep_axes_file[1]
    assert not np.allclose(first, m._ep_axes_file[2])
    assert np.allclose(m.ep_half_axes_at(math.radians(10.0)), first)
    doc, _ = EX.to_renderer_doc(got, name="t")
    assert np.allclose(doc["pupil"]["half_axes"][1], first) and len(doc["pupil"]["half_axes"]) == 2


def test_fields_beyond_the_sensor_corner_are_marked(files):
    lens = parse_seq(files["plain"])
    sheet = compute_sheet(lens, SheetOptions(rel_fields=(0.0, 0.5, 1.0), n_pupil=16, with_mtf=False))
    h = [r["image_height_mm"] for r in sheet["fields"]]
    half = 0.5 * (h[1] + h[2])
    mark_sensor(sheet, 4000, 3000, 2e3 * half / 5000.0)
    assert sheet["sensor_half_diagonal_mm"] == pytest.approx(half, rel=1e-12)
    assert [r["on_sensor"] for r in sheet["fields"]] == [True, True, False]
    rc = sheet["reading_check"]
    worst = [r["rel"] for r in sheet["fields"]].index(rc["worst_rel"])
    assert rc["worst_on_sensor"] is sheet["fields"][worst]["on_sensor"]
    text = "\n".join(format_sheet(sheet))
    assert "센서 밖: 상대 상높이 1.000" in text and "영상에는 쓰이지 않습니다" in text
    assert ("센서 밖의 화각" in text) == (not sheet["fields"][worst]["on_sensor"])
    inside = compute_sheet(lens, SheetOptions(rel_fields=(0.0, 0.5), n_pupil=16, with_mtf=False))
    mark_sensor(inside, 4000, 3000, 2e3 * h[2] / 5000.0)
    assert "모든 화각이 센서 모서리" in "\n".join(format_sheet(inside))
