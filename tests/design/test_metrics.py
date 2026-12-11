# -*- coding: utf-8 -*-
"""The performance numbers against analytic results and against independent computations of the same quantity."""
import json
import math

import numpy as np
import pytest

import helpers as H
from lensrestore.design import metrics as MT
from lensrestore.design.materials import ModelGlass
from lensrestore.design.model import ApertureSpec, FieldSpec, LensDesign, Surface
from lensrestore.design.trace import OpticalModel


def ideal_mtf(nu, cutoff):
    x = np.asarray(nu, dtype=float) / cutoff
    return 2 / np.pi * (np.arccos(x) - x * np.sqrt(1 - x * x))


def test_diffraction_limited_mtf_matches_the_analytic_curve():
    """Aberration-free lens: both MTF computations against 2/pi (acos x - x sqrt(1 - x^2))."""
    m = OpticalModel(H.perfect_lens())
    fr = np.array([10.0, 20.0, 40.0, 60.0, 80.0, 100.0])
    sb = m.stop_bundle(0.0, 0, 64)
    assert np.max(np.abs(sb.opd)) < 1e-10                                    # no wavefront error at all
    sin_u = abs(m.trace_launch(0.0, np.array([0.0]), np.array([1.0]), 0).M[0])
    cutoff = 2 * sin_u / 0.55e-3                                             # 2 NA / wavelength
    ot, os_ = MT.stop_otf(sb, fr)
    err_direct = max(np.max(np.abs(np.abs(ot) - ideal_mtf(fr, cutoff))), np.max(np.abs(np.abs(os_) - ideal_mtf(fr, cutoff))))
    b = m.bundle(0.0, 0, 64)
    ft, fs = MT.bundle_otf(b, fr)
    err_fft = max(np.max(np.abs(np.abs(ft) - ideal_mtf(fr, cutoff))), np.max(np.abs(np.abs(fs) - ideal_mtf(fr, cutoff))))
    print(f"ideal lens, 64 cells: direct sum error {err_direct:.1e}, FFT error {err_fft:.1e}")
    assert err_direct < 5e-4 and err_fft < 1.5e-3
    assert MT.bundle_cutoff(b)[0] == pytest.approx(cutoff, rel=2e-3)
    assert b.energy == pytest.approx(sb.energy, rel=1e-4)                    # both grids hold the same energy
    assert sb.transmission == pytest.approx(1.0, abs=1e-4)
    assert sb.solid_angle == pytest.approx(math.pi * sin_u ** 2, rel=3e-4)   # projected solid angle of a cone
    assert m.image_solid_angle(0.0, 0, 48)["omega"] == pytest.approx(math.pi * sin_u ** 2, rel=3e-4)
    # coarser grid: still within 0.3 %
    c = MT.stop_otf(m.stop_bundle(0.0, 0, 32), fr)
    assert np.max(np.abs(np.abs(c[0]) - ideal_mtf(fr, cutoff))) < 3e-3


def test_focus_shift_equals_moving_the_image_plane():
    """MTF and spot at a focus shift dz, computed from the bundle of the nominal plane, against the lens whose
    image plane is really moved by dz."""
    lens = H.triplet_stop_inside()
    m = OpticalModel(lens)
    fr = [20.0, 40.0, 80.0]
    worst = 0.0
    for deg in (10.0,):
        fa = MT.analyse_field(m, math.radians(deg), 32, focus_shifts=(0.0, -0.04, 0.03))
        for dz in (-0.04, 0.03):
            moved = H.triplet_stop_inside()
            moved.surfaces[-1].thickness += dz
            fb = MT.analyse_field(OpticalModel(moved), math.radians(deg), fa.n_cells)
            assert fa.mtf_reliable and fb.mtf_reliable and fb.n_cells == fa.n_cells
            a, b = fa.mtf(fr, dz), fb.mtf(fr, 0.0)
            worst = max(worst, float(np.max(np.abs(a[0] - b[0]))), float(np.max(np.abs(a[1] - b[1]))))
            assert fa.spot(dz)["rms_radius_mm"] == pytest.approx(fb.spot(0.0)["rms_radius_mm"], rel=1e-6)
    print(f"focus shift from the nominal bundle vs moved image plane: largest MTF difference {worst:.1e}")
    assert worst < 2e-3
    # and the shift matters: the two planes differ clearly
    fa = MT.analyse_field(m, 0.0, 32, focus_shifts=(0.0, -0.04))
    assert abs(fa.mtf(fr, -0.04)[0][1] - fa.mtf(fr, 0.0)[0][1]) > 0.02


def test_polychromatic_mtf_against_a_direct_sum_of_all_wavelengths():
    """Independent check of the wavelength sum and of the lateral-colour phase: the polychromatic line spread
    function is built here ray by ray on one common grid (a singlet at F/12 with the stop 15 mm in front of it:
    strong lateral colour, small spots)."""
    lens = H.singlet()
    lens.aperture = ApertureSpec("epd", 4.0)
    lens.surfaces[0].thickness = 15.0
    lens.surfaces[-1].thickness = 47.5
    m = OpticalModel(lens)
    fv = math.radians(5.0)
    fa = MT.analyse_field(m, fv, 48)
    assert fa.mtf_reliable and fa.n_cells == 48
    fr = np.array([5.0, 10.0, 20.0, 40.0])
    mt, ms = fa.mtf(fr)
    y_ref = fa.stops[1].chief_y
    q = (np.arange(1536) - 768) * 0.25e-3                                    # 0.25 um pitch, +-0.19 mm
    qx = (np.arange(128) - 64) * 2.0e-3
    lsf = np.zeros(q.size)
    tot = 0.0
    for wt, b in zip(fa.weights, fa.stops):
        k = 2 * math.pi / (b.wavelength_um * 1e-3)
        amp = b.cover * np.sqrt(b.e_dens * b.jac_dir)
        sel = amp > 0
        c = amp[sel] * np.exp(1j * k * b.opd[sel])
        ey = np.exp(1j * k * np.outer(b.M[sel] - b.chief_M, q - (b.chief_y - y_ref)))   # position on the common grid
        ex = np.exp(1j * k * np.outer(b.L[sel], qx))
        u = (ex * c[:, None]).T @ ey
        one = (u.real ** 2 + u.imag ** 2).sum(axis=0)
        # all the energy of this wavelength in units of the samples (the far diffraction tails are outside the grid)
        full = (b.wavelength_um * 1e-3) ** 2 * (b.cover * b.e_dens).sum() / (b.cell_area * 0.25e-3 * 2.0e-3)
        lsf += wt * b.energy * one / full
        tot += wt * b.energy
    direct = np.abs(np.exp(-2j * math.pi * np.outer(fr, q)) @ lsf) / tot
    lateral = 1e3 * (fa.stops[2].chief_y - fa.stops[0].chief_y)
    print(f"singlet F/12 at 5 deg, lateral colour {lateral:+.1f} um: polychromatic tangential MTF", np.round(mt, 4),
          "direct sum on a common grid", np.round(direct, 4))
    assert abs(lateral) > 10.0
    assert np.max(np.abs(mt - direct)) < 6e-3
    # lateral colour lowers the tangential MTF below the mean of the single wavelengths (and more than the sagittal)
    single_t = np.array([fa.mtf(fr, wavelengths=[i])[0] for i in range(3)]).mean(axis=0)
    single_s = np.array([fa.mtf(fr, wavelengths=[i])[1] for i in range(3)]).mean(axis=0)
    assert mt[2] < single_t[2] - 0.03 and np.all(ms <= single_s + 1e-9)
    assert (single_t[2] - mt[2]) > (single_s[2] - ms[2]) + 0.01


def test_relative_illumination_of_a_thin_lens_follows_cos4():
    """Stop at a thin weak lens, flat image plane: the classic cos^4 law (all three computations)."""
    g = ModelGlass("G", 1.5, 0.0)
    lens = LensDesign(name="thin", surfaces=[
        Surface(curvature=1 / 100.0, thickness=0.2, material="G", is_stop=True, semi_diameter=2.0),
        Surface(curvature=-1 / 100.0, thickness=99.9)],
        aperture=ApertureSpec("float_by_stop", 0.0), fields=FieldSpec("angle", [0, 0, 0], [0, 10, 20]),
        wavelengths_um=[0.55], primary_index=0, materials={"G": g})
    sheet = MT.compute_sheet(lens, MT.SheetOptions(field_angles_deg=[0.0, 10.0, 20.0], n_pupil=32, with_mtf=False))
    for row, deg in zip(sheet["fields"], (0.0, 10.0, 20.0)):
        c4 = math.cos(math.radians(deg)) ** 4
        print(f"thin lens {deg:4.1f} deg: cos^4 {c4:.4f}  RI {row['ri']:.4f}  bundle {row['ri_forward_bundle']:.4f}  "
              f"object side {row['ri_object_side']:.4f}")
        assert row["ri"] == pytest.approx(c4, abs=4e-3)
        assert row["ri_forward_bundle"] == pytest.approx(c4, abs=4e-3)
        assert row["ri_object_side"] == pytest.approx(c4, abs=4e-3)


def test_three_relative_illumination_computations_agree_for_a_corrected_lens():
    lens = H.triplet_stop_inside()
    sheet = MT.compute_sheet(lens, MT.SheetOptions(field_angles_deg=[0.0, 5.0, 10.0, 14.0], n_pupil=32, with_mtf=False))
    for row in sheet["fields"]:
        vals = [row["ri"], row["ri_forward_bundle"], row["ri_object_side"]]
        print("triplet field %5.2f deg: RI image point %.4f, bundle %.4f, object side %.4f, stop area passed %.3f" % (
            row["field_deg"], *vals, row["transmission"]))
        assert max(vals) - min(vals) < 6e-3
    assert sheet["fields"][-1]["transmission"] < 0.95                         # the clear apertures cut the 14 deg beam
    assert sheet["fields"][0]["ri"] == 1.0 and sheet["fields"][-1]["ri"] < 0.9


def test_sheet_of_the_triplet_and_its_definitions():
    lens = H.triplet_stop_inside()
    m = OpticalModel(lens)
    opt = MT.SheetOptions(rel_fields=(0.0, 0.5, 1.0), freqs=(20.0, 40.0), n_pupil=24, n_pupil_max=48,
                          focus_shifts_mm=(0.02,))
    sheet = MT.compute_sheet(lens, opt, m)
    json.dumps(sheet, default=float)                                         # plain numbers only
    fo = sheet["first_order"]
    assert fo["efl_mm"] == pytest.approx(m.efl) and fo["fno_paraxial"] == pytest.approx(m.efl / 10.0, rel=1e-12)
    assert fo["epd_mm"] == pytest.approx(10.0, rel=1e-12)
    assert fo["total_track_mm"] == pytest.approx(sum(s.thickness for s in lens.surfaces), rel=1e-13)
    assert fo["lens_track_mm"] == fo["total_track_mm"] and fo["first_lens_surface"] == 0 and fo["stop_surface"] == 4
    assert fo["half_field_deg"] == pytest.approx(14.0) and fo["fno_working"] == pytest.approx(fo["fno_paraxial"], rel=0.03)
    assert fo["xp_position_from_image_mm"] < 0 and fo["image_distance_mm"] == lens.surfaces[-1].thickness
    rows = sheet["fields"]
    assert [round(r["rel"], 9) for r in rows] == [0.0, 0.5, 1.0]
    assert rows[2]["field_deg"] == pytest.approx(14.0, abs=1e-9)
    assert rows[1]["image_height_mm"] == pytest.approx(0.5 * sheet["max_image_height_mm"], rel=1e-9)
    # definitions, recomputed here from single chief rays
    f_ref = sheet["distortion_reference"]["focal_length_mm"]
    th = math.radians(rows[2]["field_deg"])
    ch = [m.chief(np.array([th]), wi) for wi in range(3)]
    h = abs(ch[1].y[0])
    assert rows[2]["distortion_pct"] == pytest.approx(100 * (h - f_ref * math.tan(th)) / (f_ref * math.tan(th)), abs=1e-9)
    assert rows[2]["cra_deg"] == pytest.approx(math.degrees(math.atan2(abs(ch[1].M[0]), ch[1].N[0])), abs=1e-9)
    assert rows[2]["lateral_colour_um"] == pytest.approx(1e3 * (abs(ch[2].y[0]) - abs(ch[0].y[0])), abs=1e-9)
    tiny = m.chief(np.array([1e-6]))
    assert f_ref == pytest.approx(abs(tiny.y[0]) / math.tan(1e-6), rel=1e-6)
    assert rows[0]["distortion_pct"] == 0.0 and rows[0]["cra_deg"] == pytest.approx(0.0, abs=1e-12)
    # through focus rows: the first is the nominal plane
    tf = rows[1]["through_focus"]
    assert [t["dz_mm"] for t in tf] == [0.0, 0.02] and tf[0]["mtf"] == rows[1]["mtf"]
    assert set(rows[1]["mtf"]) == {"20", "40"} and all(0.0 <= v <= 1.0 for v in rows[1]["mtf"]["20"])
    assert rows[1]["rays"] == {"not_found": 0, "blocked_untraceable": 0}
    # the other distortion reference uses the EFL
    efl_ref = MT.compute_sheet(lens, MT.SheetOptions(rel_fields=(1.0,), with_mtf=False, n_pupil=16,
                                                     distortion_reference="efl"), m)
    assert efl_ref["distortion_reference"]["focal_length_mm"] == pytest.approx(m.efl)
    with pytest.raises(ValueError):
        MT.reference_focal_length(m, "other")


def test_distortion_sign_and_both_mtf_methods_on_a_real_lens():
    """Stop in front of a positive singlet: barrel (negative) distortion.  The direct sum and the FFT agree."""
    lens = H.singlet()
    lens.aperture = ApertureSpec("epd", 6.0)
    lens.surfaces[-1].thickness = 47.4
    m = OpticalModel(lens)
    opt = dict(field_angles_deg=[0.0, 3.0], freqs=(5.0, 10.0, 20.0), n_pupil=32, n_pupil_max=96)
    a = MT.compute_sheet(lens, MT.SheetOptions(**opt), m)
    b = MT.compute_sheet(lens, MT.SheetOptions(mtf_method="fft", **opt), m)
    assert a["fields"][1]["distortion_pct"] < -0.01
    assert all(r["mtf_reliable"] for r in a["fields"])
    worst = max(abs(x - y) for ra, rb in zip(a["fields"], b["fields"]) for f in ra["mtf"]
                for x, y in zip(ra["mtf"][f], rb["mtf"][f]))
    print(f"singlet: direct sum vs FFT, largest MTF difference {worst:.1e} (cells used: "
          f"{[r['pupil_cells'] for r in a['fields']]})")
    assert worst < 6e-3
    assert a["settings"]["mtf_method"] == "direct" and b["settings"]["mtf_method"] == "fft"
    # field search by image height
    h = a["fields"][1]["image_height_mm"]
    assert math.degrees(m.field_for_height([h])[0]) == pytest.approx(3.0, abs=1e-8)
    assert m.field_for_height([0.0])[0] == 0.0


def test_large_spots_get_more_pupil_cells_or_a_warning():
    """The diffraction image needs enough pupil cells for the size of the spot: more are used automatically, and
    a spot beyond the limit is marked unreliable instead of returning a wrong number."""
    lens = H.singlet()
    lens.surfaces[-1].thickness = 47.3
    m = OpticalModel(lens)
    fa = MT.analyse_field(m, math.radians(2.0), 16, n_max=192)
    assert fa.n_cells > 16 and fa.n_cells % 8 == 0 and fa.cells_needed <= fa.n_cells and fa.mtf_reliable
    assert MT.required_cells(fa.stops[1]) <= fa.n_cells
    far = MT.analyse_field(m, math.radians(10.0), 16, n_max=24)                 # huge spot, small limit
    assert far.n_cells == 24 and not far.mtf_reliable
    sheet = MT.compute_sheet(lens, MT.SheetOptions(field_angles_deg=[10.0], freqs=(5.0,), n_pupil=16, n_pupil_max=24), m)
    assert sheet["fields"][0]["mtf_reliable"] is False and sheet["fields"][0]["pupil_cells"] == 24
