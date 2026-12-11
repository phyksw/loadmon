# -*- coding: utf-8 -*-
"""The two exports: the complete neutral description, and the renderer format with its limits."""
import math

import numpy as np
import pytest
import yaml

import helpers as H
from lensrestore.design import export as EX
from lensrestore.design.materials import FormulaGlass, ModelGlass, TableGlass
from lensrestore.design.model import ApertureSpec, DesignError, FieldSpec, LensDesign, Surface
from lensrestore.design.surfaces import SagFunction
from lensrestore.design.trace import OpticalModel, max_ray_heights
from test_readers import all_kinds_lens


def front_stop_lens() -> LensDesign:
    """Front stop, object at infinity, even aspheres up to r^16: fits the renderer format.  One catalog glass,
    one table glass."""
    poly = H.table_glass("POLY1")
    return LensDesign(name="front stop", surfaces=[
        Surface(thickness=0.0, is_stop=True, semi_diameter=0.9),
        Surface(kind="even_asphere", curvature=1 / 3.1, conic=-0.09, terms={4: -0.013, 6: -0.023, 16: 3e-4}, thickness=0.6,
                material="POLY1", semi_diameter=1.1, clip=True, comment="L1 front"),
        Surface(kind="even_asphere", curvature=-1 / 9.0, terms={2: 1e-3, 4: 0.01}, thickness=0.3, semi_diameter=1.2,
                clip=True),
        Surface(kind="standard", curvature=1 / 6.0, conic=-1.5, thickness=0.4, material="N-BK7", semi_diameter=1.3),
        Surface(kind="standard", thickness=3.0, edge_semi_diameter=2.0)],
        aperture=ApertureSpec("epd", 1.8), fields=FieldSpec("angle", [0, 0], [0, 15.0]),
        wavelengths_um=[H.C, H.D, H.F], wavelength_weights=[1.0, 2.0, 1.0], primary_index=1,
        materials={"POLY1": poly, "N-BK7": H.bk7()})


def test_neutral_yaml_round_trip_keeps_everything(tmp_path):
    lens = all_kinds_lens()
    lens.materials["POLY1"] = H.table_glass("POLY1")
    lens.surfaces[5].material = "POLY1"
    lens.surfaces[2].edge_semi_diameter = 1.5
    lens.notes.unverified("TEST", "a note")
    lens.notes.ignore("XYZ")
    doc = EX.write_neutral_yaml(lens, tmp_path / "lens.yaml")
    assert doc["format"] == EX.NEUTRAL_FORMAT and doc["stop_index"] == 0
    assert doc["surfaces"][3]["kind"] == "qcon" and doc["surfaces"][3]["q_coeffs"] == [-0.02, 0.004, -0.001]
    assert doc["surfaces"][4]["blocked_annuli_mm"] == [[0.0, 0.05]] and doc["surfaces"][1]["clips_rays"] is True
    mats = doc["materials"]
    assert mats["N-BK7"]["kind"] == "catalog_formula" and mats["N-BK7"]["formula"] == "Sellmeier 1"
    assert mats["POLY1"]["kind"] == "table" and mats["POLY1"]["smooth_curve"]["fit_max"] > 0
    assert len(mats["N-BK7"]["index_at_design_wavelengths"]) == 3
    assert mats["N-BK7"]["index_at_design_wavelengths"][1] == pytest.approx(float(H.bk7().n(0.55)), abs=1e-15)
    back = EX.read_neutral_yaml(tmp_path / "lens.yaml")
    H.assert_same_prescription(lens, back, rtol=1e-14)
    assert [type(m) for m in back.materials.values()] == [type(lens.materials[k]) for k in back.materials]
    assert back.surfaces[2].edge_semi_diameter == 1.5 and back.fields.weights == [1.0, 2.0, 1.0]
    assert back.notes.of("unverified") == lens.notes.of("unverified") and back.notes.ignored_keywords == {"XYZ": 1}
    a, b = OpticalModel(lens), OpticalModel(back)
    assert b.efl == pytest.approx(a.efl, rel=1e-14) and b.r_stop == pytest.approx(a.r_stop, rel=1e-14)
    with pytest.raises(DesignError):
        EX.lens_from_neutral_dict({"format": "something else"})


def test_renderer_export_of_a_lens_that_fits(tmp_path):
    lens = front_stop_lens()
    rep = EX.renderer_fit_report(lens)
    assert rep["fits"] and rep["blocking"] == []
    flags = " ".join(rep["flags"])
    assert "POLY1" in flags and "N-BK7" in flags and "가중치" in flags and "막지 않는 반지름" in flags and "가장자리" in flags
    by = {m["name"]: m for m in rep["materials"]}
    bk7 = H.bk7()
    assert by["N-BK7"]["n_d"] == pytest.approx(bk7.nd(), abs=1e-12) and by["N-BK7"]["v_d"] == pytest.approx(bk7.vd(), rel=1e-12)
    # the index error of the two-number model is what the report says it is
    model = ModelGlass("x", by["N-BK7"]["n_d"], by["N-BK7"]["v_d"])
    assert by["N-BK7"]["errors"] == pytest.approx(list(model.n(lens.wavelengths_um) - bk7.n(lens.wavelengths_um)), abs=1e-15)
    assert 0 < by["N-BK7"]["max_abs_error"] < 1e-4 and not by["N-BK7"]["exact"]
    report = EX.write_renderer_yaml(lens, tmp_path / "out.yaml", sensor={"width_px": 4000, "height_px": 3000,
                                                                          "pixel_pitch_um": 1.0})
    assert report["flags"] == rep["flags"]
    doc = yaml.safe_load((tmp_path / "out.yaml").read_text(encoding="utf-8"))
    assert doc["object_distance_mm"] == "inf" and doc["aperture"] == {"epd_mm": pytest.approx(1.8)}
    assert doc["fields"]["half_fov_deg"] == pytest.approx(15.0) and doc["sensor"]["width_px"] == 4000
    assert [s.get("is_stop", False) for s in doc["surfaces"]] == [True, False, False, False, False]
    assert doc["surfaces"][1]["asphere"] == [-0.013, -0.023, 0.0, 0.0, 0.0, 0.0, 3e-4]          # list starts at r^4
    assert doc["surfaces"][2]["asphere"]["A2"] == 1e-3 and doc["surfaces"][2]["asphere"]["A4"] == 0.01   # r^2 needs names
    assert "semi_diameter" in doc["surfaces"][1] and "semi_diameter" not in doc["surfaces"][3]   # only blocking ones
    assert doc["surfaces"][3]["material"]["n"] == pytest.approx(bk7.nd()) and doc["surfaces"][3]["conic"] == -1.5
    errs = doc["export_report"]["materials"]
    assert {e["name"] for e in errs} == {"POLY1", "N-BK7"} and all(len(e["index_error_at_design_wavelengths"]) == 3 for e in errs)
    # read back: same geometry; the focal length at the d line is the same (the model is exact there)
    back = EX.read_renderer_yaml(tmp_path / "out.yaml")
    for a, b in zip(lens.surfaces, back.surfaces):
        assert a.curvature == b.curvature and a.thickness == b.thickness and a.conic == b.conic
        assert {p: v for p, v in a.terms.items() if v} == b.terms
        assert b.clip == (a.clip and not a.is_stop)
    assert OpticalModel(back).efl == pytest.approx(OpticalModel(lens).efl, rel=1e-9)
    assert OpticalModel(back).r_stop == pytest.approx(0.9, rel=1e-12)


def test_renderer_export_is_exact_for_its_own_material_model():
    doc = {"name": "x", "aperture": {"image_fno": 2.4}, "fields": {"half_fov_deg": 20.0},
           "wavelengths_um": [0.62, 0.55, 0.47], "primary_um": 0.55,
           "surfaces": [{"radius": "inf", "thickness": 0.0, "is_stop": True, "semi_diameter": 0.8},
                        {"radius": 3.0, "thickness": 0.7, "conic": -0.2, "asphere": [-0.01, 0.002],
                         "material": {"n": 1.5445, "abbe": 55.98}, "semi_diameter": 1.0},
                        {"radius": -8.0, "thickness": 4.0, "asphere": {"A2": 0.001, "A6": -1e-4}}]}
    lens = EX.lens_from_renderer_doc(doc)
    assert lens.surfaces[1].terms == {4: -0.01, 6: 0.002} and lens.surfaces[2].terms == {2: 0.001, 6: -1e-4}
    assert lens.surfaces[1].clip and not lens.surfaces[0].clip and lens.aperture.kind == "image_fno"
    out, rep = EX.to_renderer_doc(lens)
    assert rep["flags"] == [] and rep["materials"][0]["exact"] and rep["materials"][0]["max_abs_error"] == 0.0
    assert out["surfaces"][1]["material"] == {"n": 1.5445, "abbe": 55.98}                 # the same two numbers
    again = EX.lens_from_renderer_doc(out)
    H.assert_same_prescription(EX.lens_from_renderer_doc(doc | {"aperture": out["aperture"]}), again, rtol=1e-13)
    assert out["aperture"]["epd_mm"] == pytest.approx(2 * OpticalModel(lens).r_stop, rel=1e-13)
    with pytest.raises(DesignError):
        EX.lens_from_renderer_doc(doc | {"object_distance_mm": 500.0})
    with pytest.raises(DesignError):
        EX.lens_from_renderer_doc(doc | {"aperture": {}})


def test_renderer_export_refuses_with_a_precise_list():
    cases = []
    finite = front_stop_lens()
    finite.object_distance = 300.0
    cases.append((finite, ["물체가 무한대가 아닙니다"]))
    odd = front_stop_lens()
    odd.surfaces[2] = Surface(kind="odd_asphere", curvature=-1 / 9.0, terms={3: 1e-3, 4: 0.01}, thickness=0.3)
    cases.append((odd, ["홀수 차수", "r^3"]))
    high = front_stop_lens()
    high.surfaces[1].terms[32] = 1e-9
    cases.append((high, ["r^30 보다 높은", "r^32"]))
    qbfs = front_stop_lens()
    qbfs.surfaces[2] = Surface(kind="qbfs", curvature=-1 / 9.0, q_coeffs=[0.01], norm_radius=1.2, thickness=0.3)
    cases.append((qbfs, ["Q-bfs"]))
    obsc = front_stop_lens()
    obsc.surfaces[1].blocked = [(0.0, 0.2)]
    cases.append((obsc, ["가림"]))
    vig = front_stop_lens()
    vig.fields = FieldSpec("angle", [0, 0], [0, 15.0], vcy=[0.0, 0.2])
    cases.append((vig, ["비네팅 계수"]))
    for lens, words in cases:
        rep = EX.renderer_fit_report(lens)
        assert not rep["fits"]
        text = " ".join(rep["blocking"])
        assert all(w in text for w in words), (words, text)
        with pytest.raises(DesignError) as e:
            EX.to_renderer_doc(lens)
        assert all(w in str(e.value) for w in words)
    # several problems are all listed
    both = front_stop_lens()
    both.object_distance = 500.0
    both.surfaces[1].blocked = [(0.0, 0.2)]
    assert len(EX.renderer_fit_report(both)["blocking"]) >= 2


def test_renderer_export_with_the_stop_inside_starts_the_rays_on_a_plane_in_front():
    """The stop may be anywhere: the file then begins with a plane where the rays start, and it holds the size of
    the stop itself (the height of the real rim ray of the entrance pupil)."""
    lens = H.triplet_stop_inside()
    m = OpticalModel(lens)
    doc, rep = EX.to_renderer_doc(lens)
    first = doc["surfaces"][0]
    assert first["role"] == EX.LAUNCH_ROLE and first["radius"] == "inf" and "material" not in first
    assert first["thickness"] >= 0.1 and "semi_diameter" not in first
    assert [s.get("is_stop", False) for s in doc["surfaces"]].index(True) == lens.stop_index + 1
    assert doc["aperture"] == {"stop_diameter_mm": pytest.approx(2 * m.r_stop, rel=1e-13),
                               "entrance_pupil_diameter_mm": pytest.approx(10.0, rel=1e-12)}
    assert doc["ray_aiming"] == "real" and m.stop_sized_by == "real marginal ray"
    flags = " ".join(rep["flags"])
    assert "조리개가 맨 앞 면이 아니라" in flags and "5번째 면에" in flags and "굴절면 위" not in flags
    back = EX.lens_from_renderer_doc(doc)                     # the plane in front is not a surface of the lens
    assert len(back.surfaces) == len(lens.surfaces) and back.stop_index == lens.stop_index
    assert back.aperture.kind == "float_by_stop"              # the file holds the stop, not a pupil to size it by
    mb = OpticalModel(back)
    assert mb.stop_sized_by == "file" and mb.r_stop == pytest.approx(m.r_stop, rel=1e-13)
    again, _ = EX.to_renderer_doc(back)                       # written again: the same stop and the same plane
    assert again["aperture"]["stop_diameter_mm"] == pytest.approx(doc["aperture"]["stop_diameter_mm"], rel=1e-13)
    assert again["surfaces"][0]["thickness"] == pytest.approx(first["thickness"], rel=1e-9)
    # a front stop keeps the old form of the file, to the letter
    front, _ = EX.to_renderer_doc(front_stop_lens())
    assert set(front["aperture"]) == {"epd_mm"} and "role" not in front["surfaces"][0] and front["ray_aiming"] == "paraxial"
    # the stop on a lens surface, and a stop surface in air that is no plane
    on_lens = H.perfect_lens()
    doc, rep = EX.to_renderer_doc(on_lens)
    assert doc["surfaces"][0]["role"] == EX.LAUNCH_ROLE and doc["surfaces"][1]["is_stop"]
    assert "공기 중의 평면이 아닙니다" in " ".join(rep["flags"])
    assert OpticalModel(on_lens).stop_sized_by == "file" or on_lens.aperture.kind != "float_by_stop"
    curved = front_stop_lens()
    curved.surfaces[0].curvature = 0.1
    doc, rep = EX.to_renderer_doc(curved)
    assert doc["surfaces"][0]["role"] == EX.LAUNCH_ROLE and doc["surfaces"][1]["is_stop"]
    assert doc["surfaces"][1]["radius"] == pytest.approx(10.0) and "공기 중의 평면이 아닙니다" in " ".join(rep["flags"])
    # the plane lies in front of every point of the first surface, also where its rim comes forward of its vertex
    hollow = H.triplet_stop_inside()
    hollow.surfaces[0].curvature = -1 / 30.0
    gap = EX.to_renderer_doc(hollow)[0]["surfaces"][0]["thickness"]
    reach = 6.0                                               # the beam is about 5 mm high on the first surface
    assert gap > 0.1 + reach ** 2 / (2 * 30.0) * 0.9
    # ... also behind dummy planes, as files of design programs begin: the plane still lies in front of that rim
    behind = H.triplet_stop_inside()
    behind.surfaces[0].curvature = -1 / 30.0
    behind.surfaces = [Surface(thickness=0.0), Surface(thickness=0.05)] + behind.surfaces
    assert EX.to_renderer_doc(behind)[0]["surfaces"][0]["thickness"] == pytest.approx(gap - 0.05, abs=1e-9)
    # a strong asphere is not followed beyond what is known of it (its polynomial means nothing far outside):
    # the plane stays near the lens
    wild = H.triplet_stop_inside()
    wild.surfaces[0] = Surface(kind="even_asphere", curvature=wild.surfaces[0].curvature, terms={30: -1.0e-28},
                               thickness=wild.surfaces[0].thickness, material=wild.surfaces[0].material,
                               semi_diameter=7.5, clip=True)
    assert SagFunction(wild.surfaces[0]).sag(np.array([10.0]))[0] < -50.0       # at twice the pupil radius: far forward
    assert 0.1 <= EX.to_renderer_doc(wild)[0]["surfaces"][0]["thickness"] < 0.5


def test_renderer_export_converts_other_even_forms_exactly():
    lens = front_stop_lens()
    q = Surface(kind="qcon", curvature=1 / 3.1, conic=-0.09, q_coeffs=[-0.02, 0.004, -0.001], norm_radius=1.2,
                thickness=0.6, material="POLY1", semi_diameter=1.1, clip=True)
    ext = Surface(kind="extended_asphere", curvature=-1 / 9.0, terms={2: 1e-3, 4: 0.02, 8: -0.004}, norm_radius=1.3,
                  thickness=0.3)
    lens.surfaces[1], lens.surfaces[2] = q, ext
    doc, rep = EX.to_renderer_doc(lens)
    assert sum("계산상 정확" in f for f in rep["flags"]) == 2
    back = EX.lens_from_renderer_doc(doc)
    r = np.linspace(0, 1.1, 12)
    for j in (1, 2):
        assert np.max(np.abs(SagFunction(back.surfaces[j]).sag(r) - SagFunction(lens.surfaces[j]).sag(r))) < 1e-14
    assert max(back.surfaces[1].terms) == 8 and back.surfaces[1].kind == "even_asphere"      # three Q terms: r^4, r^6, r^8
    # a Q-con surface of 8 terms needs r^18: the list grows with it (up to r^16 it keeps its old length of 7)
    q.q_coeffs = [1e-3] * 8
    doc, rep = EX.to_renderer_doc(lens)
    assert len(doc["surfaces"][1]["asphere"]) == 8 and doc["surfaces"][1]["asphere"][-1] != 0.0     # r^4 .. r^18
    back = EX.lens_from_renderer_doc(doc)
    assert max(back.surfaces[1].terms) == 18
    assert np.max(np.abs(SagFunction(back.surfaces[1]).sag(r) - SagFunction(lens.surfaces[1]).sag(r))) < 1e-12
    # 14 terms reach r^30, the highest power the renderer holds; a 15th term (r^32) does not fit
    q.q_coeffs = [1e-3] * 14
    doc, rep = EX.to_renderer_doc(lens)
    assert len(doc["surfaces"][1]["asphere"]) == 14 and EX.RENDERER_MAX_POWER == 30
    back = EX.lens_from_renderer_doc(doc)
    assert np.max(np.abs(SagFunction(back.surfaces[1]).sag(r) - SagFunction(lens.surfaces[1]).sag(r))) < 1e-10
    q.q_coeffs = [1e-3] * 15
    rep = EX.renderer_fit_report(lens)
    assert not rep["fits"] and "r^30 보다 높은" in " ".join(rep["blocking"]) and "r^32" in " ".join(rep["blocking"])
    assert math.isinf(EX._num("inf")) and EX._f(math.inf) == "inf"
    assert isinstance(lens.materials["POLY1"], TableGlass) and isinstance(lens.materials["N-BK7"], FormulaGlass)


def test_renderer_export_names_the_designed_radius_of_q_type_and_high_order_surfaces():
    """``design_radius``: where a surface is the designed one.  The larger one of the radius its terms were made for
    and the height the rays of the file's own fields reach on it; it stops no ray."""
    # nothing above r^16 and no Q type: the file is written as it always was
    doc, _ = EX.to_renderer_doc(front_stop_lens())
    assert all("design_radius" not in e for e in doc["surfaces"])

    def q_surface(norm_radius, **more):
        return Surface(kind="qcon", curvature=1 / 3.1, conic=-0.09, q_coeffs=[-0.02, 0.004, -0.001],
                       norm_radius=norm_radius, thickness=0.6, material="POLY1", **more)

    def reach(lens):
        """largest height of the rays of the file's fields on the first lens surface"""
        return float(max_ray_heights(lens, tolerant=True)[0][1])

    # a Q-con surface with a clipping aperture inside its normalisation radius: both radii are written
    lens = front_stop_lens()
    lens.surfaces[1] = q_surface(1.2, semi_diameter=1.1, clip=True)
    assert 0.9 <= reach(lens) < 1.1
    doc, rep = EX.to_renderer_doc(lens)
    assert doc["surfaces"][1]["semi_diameter"] == 1.1 and doc["surfaces"][1]["design_radius"] == 1.2
    back = EX.lens_from_renderer_doc(doc)
    assert back.surfaces[1].clip and back.surfaces[1].semi_diameter == 1.1
    assert "바깥" not in " ".join(rep["flags"])
    # the same radius without a clipping aperture: the designed radius alone, read back as a radius that stops no ray
    lens.surfaces[1] = q_surface(1.2, semi_diameter=1.1)
    doc, rep = EX.to_renderer_doc(lens)
    assert "semi_diameter" not in doc["surfaces"][1] and doc["surfaces"][1]["design_radius"] == 1.2
    back = EX.lens_from_renderer_doc(doc)
    assert not back.surfaces[1].clip and back.surfaces[1].semi_diameter == 1.2
    assert "막지 않는 반지름 값 1.1 mm 는 쓰지 않았습니다" in " ".join(rep["flags"])
    # a design that uses a Q surface beyond its normalisation radius: the height its rays reach, and a remark
    lens.surfaces[1] = q_surface(0.8)
    used = reach(lens)
    assert used > 0.9
    doc, rep = EX.to_renderer_doc(lens)
    assert doc["surfaces"][1]["design_radius"] == used and "semi_diameter" not in doc["surfaces"][1]
    text = " ".join(rep["flags"])
    assert "정규화 반지름 (유효 반지름) 0.8 mm 보다 바깥" in text and "그 높이까지 설계식을 그대로" in text
    # rays beyond a clipping aperture do not count
    lens.surfaces[1] = q_surface(0.8, semi_diameter=0.92, clip=True)
    assert reach(lens) > 0.92
    doc, rep = EX.to_renderer_doc(lens)
    assert doc["surfaces"][1]["design_radius"] == 0.92 and doc["surfaces"][1]["semi_diameter"] == 0.92

    def high_surface(**more):
        return Surface(kind="even_asphere", curvature=1 / 3.1, conic=-0.09, terms={4: -0.013, 6: -0.023, 20: 1e-7},
                       thickness=0.6, material="POLY1", **more)

    # an even asphere with a term above r^16 and no radius at all: the height the rays reach, and a remark
    lens.surfaces[1] = high_surface()
    used = reach(lens)
    doc, rep = EX.to_renderer_doc(lens)
    assert doc["surfaces"][1]["design_radius"] == used and "semi_diameter" not in doc["surfaces"][1]
    assert len(doc["surfaces"][1]["asphere"]) == 9 and doc["surfaces"][1]["asphere"][-1] == 1e-7     # r^4 .. r^20
    assert "유효 반지름이 없어" in " ".join(rep["flags"])
    back = EX.lens_from_renderer_doc(doc)
    assert not back.surfaces[1].clip and back.surfaces[1].semi_diameter == used
    # with a radius of the file that stops no ray: that radius is the designed one (the rays stay inside it) ...
    lens.surfaces[1] = high_surface(semi_diameter=1.25)
    doc, rep = EX.to_renderer_doc(lens)
    assert doc["surfaces"][1]["design_radius"] == 1.25 and "semi_diameter" not in doc["surfaces"][1]
    text = " ".join(rep["flags"])
    assert "반지름 값 1.25 mm 는 조리개로 쓰지 않고 이 면의 설계 반지름으로 적었습니다" in text and "유효 반지름이 없어" not in text
    # ... and the height the rays reach when they go beyond it
    lens.surfaces[1] = high_surface(semi_diameter=0.7)
    used = reach(lens)
    doc, rep = EX.to_renderer_doc(lens)
    assert used > 0.9 and doc["surfaces"][1]["design_radius"] == used
    assert "(유효 반지름) 0.7 mm 보다 바깥" in " ".join(rep["flags"])
    # a surface up to r^16 with such a radius is written as it always was
    lens.surfaces[1] = Surface(kind="even_asphere", curvature=1 / 3.1, conic=-0.09, terms={4: -0.013, 16: 3e-4},
                               thickness=0.6, material="POLY1", semi_diameter=1.25)
    doc, rep = EX.to_renderer_doc(lens)
    assert "design_radius" not in doc["surfaces"][1] and "semi_diameter" not in doc["surfaces"][1]
    assert "반지름 값 1.25 mm 는 쓰지 않았습니다" in " ".join(rep["flags"])
