# -*- coding: utf-8 -*-
"""The two design file readers: every keyword family, units, apertures, vignetting, materials, and the features
that must stop the import."""
import math
import re

import numpy as np
import pytest

import helpers as H
from lensrestore.design import ReadOptions, build_library, read_design
from lensrestore.design.codev import commands, fictitious_glass, parse_seq, sco_pairs
from lensrestore.design.materials import FormulaGlass, ModelGlass, TableGlass
from lensrestore.design.model import ApertureSpec, DesignError, FieldSpec, LensDesign, OutOfScopeError, Surface
from lensrestore.design.trace import OpticalModel
from lensrestore.design.zemax import parse_zmx


def all_kinds_lens() -> LensDesign:
    """One surface of every type, catalog and model glass, a clipping aperture and an obscuration."""
    g = ModelGlass("MODEL_1.544500_55.9800", 1.5445, 55.98)
    return LensDesign(name="all kinds", surfaces=[
        Surface(thickness=0.1, is_stop=True, semi_diameter=0.9),
        Surface(kind="even_asphere", curvature=1 / 3.1, conic=-0.09, terms={4: -0.013, 6: -0.023, 16: 3e-4}, thickness=0.6,
                material=g.name, semi_diameter=1.1, clip=True, comment="L1 front"),
        Surface(kind="odd_asphere", curvature=1 / 20.0, conic=0.1, terms={3: 1e-3, 4: -0.05, 7: 2e-4}, thickness=0.2,
                semi_diameter=1.2, clip=True),
        Surface(kind="qcon", curvature=1 / 3.0, conic=-0.01, q_coeffs=[-0.02, 0.004, -0.001], norm_radius=1.3,
                thickness=0.3, material="N-BK7", semi_diameter=1.3, clip=True),
        Surface(kind="qbfs", curvature=1 / 2.1, q_coeffs=[0.01, -0.002, 0.0005, 1e-4], norm_radius=1.4, thickness=0.2,
                semi_diameter=1.4, clip=True, blocked=[(0.0, 0.05)]),
        Surface(kind="standard", curvature=-1 / 8.0, conic=-2.0, thickness=0.5, material=g.name),
        Surface(kind="standard", thickness=3.2)],
        aperture=ApertureSpec("epd", 1.6), fields=FieldSpec("angle", [0, 0, 0], [0, 8, 12], weights=[1, 2, 1]),
        wavelengths_um=[0.65, 0.55, 0.45], wavelength_weights=[1.0, 2.0, 1.0], primary_index=1,
        materials={g.name: g, "N-BK7": H.bk7()})


@pytest.fixture
def catalog(tmp_path):
    H.save(tmp_path / "TESTCAT.AGF", H.agf_text({"N-BK7": (2, H.NBK7_SELLMEIER), "F2": (2, H.F2_SELLMEIER)}))
    return build_library(materials=tmp_path)


# ----------------------------------------------------------------------------------------------------------------
# first format
# ----------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("encoding", ["utf-16", "utf-8", "cp1252"])
def test_zmx_every_surface_type_and_encoding(tmp_path, catalog, encoding):
    lens = all_kinds_lens()
    p = H.save(tmp_path / "a.zmx", H.write_zmx(lens, {"N-BK7": "N-BK7"}), encoding)
    got = read_design(p, library=catalog)
    H.assert_same_prescription(lens, got)
    assert [s.kind for s in got.surfaces] == ["standard", "even_asphere", "odd_asphere", "qcon", "qbfs", "standard",
                                              "standard"]
    assert isinstance(got.materials["N-BK7"], FormulaGlass)
    assert got.surfaces[1].comment == "L1 front" and got.surfaces[4].blocked == [(0.0, 0.05)]
    assert got.fields.weights == [1.0, 2.0, 1.0]
    assert any("QED_TYPE" in t for t in got.notes.of("unverified"))         # the Q-type keyword is flagged
    assert any(("utf-16" in t) == (encoding == "utf-16") for t in got.notes.of("info") if "인코딩" in t)
    assert {"VERS", "HIDE", "POPS", "MOFF"} <= set(got.notes.ignored_keywords)   # collected, not errors


def test_zmx_extended_aspheres_and_high_orders(tmp_path):
    lens = H.singlet()
    lens.surfaces[1] = Surface(kind="extended_asphere", curvature=1 / 50.0, conic=-0.3, terms={2: 1e-3, 4: -2e-3, 30: 1e-4},
                               norm_radius=6.0, thickness=5.0, material="N-BK7")
    lens.surfaces[2] = Surface(kind="even_asphere", curvature=-1 / 50.0, terms={4: 1e-6, 18: 1e-20, 24: -1e-27}, thickness=47.0)
    lib = build_library()
    lib.add_table("N-BK7", [H.C, H.D, H.F], [float(v) for v in H.bk7().n([H.C, H.D, H.F])], "test")
    got = parse_zmx(H.write_zmx(lens, {"N-BK7": "N-BK7"}), lib)
    assert got.surfaces[1].kind == "extended_asphere" and got.surfaces[1].norm_radius == 6.0
    assert got.surfaces[2].kind == "extended_asphere" and got.surfaces[2].norm_radius == 1.0   # r^18.. need this type
    H.assert_same_prescription(lens, got, check_materials=False)
    odd = H.singlet()
    odd.surfaces[1] = Surface(kind="extended_odd_asphere", curvature=1 / 50.0, terms={1: 1e-4, 3: -2e-3, 11: 1e-5},
                              norm_radius=5.0, thickness=5.0, material="N-BK7")
    got = parse_zmx(H.write_zmx(odd, {"N-BK7": "N-BK7"}), lib)
    assert got.surfaces[1].kind == "extended_odd_asphere"
    H.assert_same_prescription(odd, got, check_materials=False)


def test_zmx_units_are_converted_to_millimetres(tmp_path, catalog):
    lens = all_kinds_lens()
    mm = parse_zmx(H.write_zmx(lens, {"N-BK7": "N-BK7"}), catalog)
    for unit in ("IN", "CM"):
        got = parse_zmx(H.write_zmx(lens, {"N-BK7": "N-BK7"}, unit=unit), catalog)
        H.assert_same_prescription(mm, got, rtol=1e-11)
        assert any("mm 로 바꿨습니다" in t for t in got.notes.of("conversion"))
    with pytest.raises(DesignError):
        parse_zmx(H.write_zmx(lens, {"N-BK7": "N-BK7"}).replace("UNIT MM", "UNIT FURLONG"), catalog)


def test_zmx_aperture_definitions(catalog):
    base = H.singlet()
    for ap in (ApertureSpec("epd", 10.0), ApertureSpec("image_fno", 5.0), ApertureSpec("working_fno", 5.0),
               ApertureSpec("float_by_stop", 0.0)):
        base.aperture = ap
        got = parse_zmx(H.write_zmx(base, {"N-BK7": "N-BK7"}), catalog)
        assert got.aperture.kind == ap.kind and got.aperture.value == ap.value
    efl = OpticalModel(got).efl
    base.aperture = ApertureSpec("image_fno", 5.0)
    m = OpticalModel(parse_zmx(H.write_zmx(base, {"N-BK7": "N-BK7"}), catalog))
    assert m.r_stop == pytest.approx(efl / 10.0, rel=1e-12)                 # EPD = EFL / F-number, stop in front
    base.aperture = ApertureSpec("float_by_stop", 0.0)
    assert OpticalModel(parse_zmx(H.write_zmx(base, {"N-BK7": "N-BK7"}), catalog)).r_stop == 5.0
    finite = H.singlet()
    finite.object_distance = 200.0
    finite.surfaces[-1].thickness = 62.0
    for ap in (ApertureSpec("object_na", 0.02), ApertureSpec("object_cone_deg", 1.5)):
        finite.aperture = ap
        got = parse_zmx(H.write_zmx(finite, {"N-BK7": "N-BK7"}), catalog)
        assert got.aperture.kind == ap.kind and got.object_distance == 200.0
        m = OpticalModel(got)
        u0 = math.tan(math.asin(0.02)) if ap.kind == "object_na" else math.tan(math.radians(1.5))
        assert m.r_stop == pytest.approx(u0 * 200.0, rel=1e-12)             # stop at the first surface, 200 mm away


def test_zmx_fields_wavelengths_and_counts(catalog):
    lens = H.singlet()
    text = H.write_zmx(lens, {"N-BK7": "N-BK7"})
    got = parse_zmx(text, catalog)
    assert got.fields.count == 3 and got.fields.y == [0.0, 5.0, 10.0]       # 12 slots in the file, 3 in use
    assert got.wavelengths_um == [H.C, H.D, H.F] and got.primary_index == 1  # 24 slots in the file, 3 in use
    for kind in ("object_height", "paraxial_image_height", "real_image_height"):
        lens.fields = FieldSpec(kind, [0, 0], [0, 4.0])
        assert parse_zmx(H.write_zmx(lens, {"N-BK7": "N-BK7"}), catalog).fields.kind == kind
    with pytest.raises(OutOfScopeError):
        parse_zmx(text.replace("FTYP 0 0 3 3", "FTYP 4 0 3 3"), catalog)
    old = text.replace("PWAV 2", "PWAV 3")
    assert parse_zmx(old, catalog).primary_index == 2
    with pytest.raises(DesignError):
        parse_zmx("\n".join(a for a in text.splitlines() if not a.startswith("WAVM")), catalog)


def test_zmx_which_semi_diameters_block_rays(catalog):
    """Explicit apertures always; a user-defined semi-diameter only on a surface with power (the program's rule)."""
    lens = H.singlet()
    lens.surfaces[1].semi_diameter, lens.surfaces[1].clip = 6.0, True
    lens.surfaces[2].semi_diameter, lens.surfaces[2].clip = 6.5, True
    lens.surfaces.insert(3, Surface(thickness=1.0, semi_diameter=7.0, clip=True, comment="window"))
    lens.surfaces[2].thickness = 46.0
    for style in ("clap", "flap"):
        got = parse_zmx(H.write_zmx(lens, {"N-BK7": "N-BK7"}, aperture_style=style), catalog)
        assert [s.clip for s in got.surfaces] == [False, True, True, True]
    got = parse_zmx(H.write_zmx(lens, {"N-BK7": "N-BK7"}, aperture_style="user"), catalog)
    assert [s.clip for s in got.surfaces] == [False, True, True, False]      # the plane dummy does not block
    assert any("사용자가 정한 반지름" in t for t in got.notes.of("conversion"))
    text = H.write_zmx(lens, {"N-BK7": "N-BK7"})
    ring = parse_zmx(text.replace("  CLAP 0 6.0 0", "  CLAP 1.5 6.0 0"), catalog)
    assert ring.surfaces[1].blocked == [(0.0, 1.5)] and ring.surfaces[1].semi_diameter == 6.0
    other = parse_zmx(text.replace("  CLAP 0 6.0 0", "  SQAP 3 4 0\n  OBDC 0.1 0"), catalog)
    assert not other.surfaces[1].clip and len(other.notes.of("warning")) == 2   # not applied, reported


def test_zmx_out_of_scope_features_stop_with_surface_and_feature(catalog):
    text = H.write_zmx(H.singlet(), {"N-BK7": "N-BK7"})
    cases = [
        (text.replace("MODE SEQ", "MODE NSC"), "비순차"),
        (text.replace("MNUM 1 1", "MNUM 3 1"), "다중 구성"),
        (text.replace("  GLAS N-BK7 0 0", "  GLAS MIRROR 0 0"), "거울"),
        (text.replace("SURF 2\n  TYPE STANDARD", "SURF 2\n  TYPE TOROIDAL"), "TOROIDAL"),
        (text.replace("SURF 2\n  TYPE STANDARD", "SURF 2\n  TYPE BINARY_2"), "회절"),
        (text.replace("SURF 2\n  TYPE STANDARD", "SURF 2\n  TYPE GRINSUR1"), "굴절률 분포"),
        (text.replace("SURF 2\n  TYPE STANDARD", "SURF 2\n  TYPE NONSEQCO"), "비순차"),
        (text.replace("SURF 2\n  TYPE STANDARD", "SURF 2\n  TYPE COORDBRK\n  PARM 3 2.5"), "기울기"),
    ]
    for bad, word in cases:
        with pytest.raises(OutOfScopeError) as e:
            parse_zmx(bad, catalog)
        assert word in str(e.value), (word, str(e.value))
    with pytest.raises(OutOfScopeError) as e:
        parse_zmx(text.replace("SURF 2\n  TYPE STANDARD", "SURF 2\n  TYPE TOROIDAL"), catalog)
    assert "면 2" in e.value.where and "TOROIDAL" in e.value.feature
    # a coordinate break with all values zero is only a dummy plane
    ok = parse_zmx(text.replace("SURF 1\n  STOP\n  TYPE STANDARD", "SURF 1\n  STOP\n  TYPE COORDBRK\n  PARM 1 0\n  PARM 3 0"),
                   catalog)
    assert ok.surfaces[0].kind == "standard" and ok.surfaces[0].is_stop
    with pytest.raises(DesignError):                                         # unknown parameter that could shape the surface
        parse_zmx(text.replace("SURF 2\n  TYPE STANDARD", "SURF 2\n  TYPE EVENASPH\n  PARM 9 0.1"), catalog)
    with pytest.raises(DesignError):
        parse_zmx(text.replace("  STOP\n", ""), catalog)


def test_zmx_model_glass_and_number_glass():
    lens = H.triplet_stop_inside()
    got = parse_zmx(H.write_zmx(lens))
    assert all(isinstance(m, ModelGlass) and m.model == "buchdahl" for m in got.materials.values())
    assert len(got.notes.of("approximation")) == 2                           # one line per model glass
    cauchy = parse_zmx(H.write_zmx(lens), options=ReadOptions(model_glass="cauchy"))
    assert all(m.model == "cauchy" for m in cauchy.materials.values())
    text = H.write_zmx(lens).replace("GLAS ___BLANK 1 0 1.62041 60.32", "GLAS 620603 0 0 1.62 60.3")
    got = parse_zmx(text)
    assert got.materials["620603"].n_d == pytest.approx(1.620) and got.materials["620603"].v_d == pytest.approx(60.3)


# ----------------------------------------------------------------------------------------------------------------
# second format
# ----------------------------------------------------------------------------------------------------------------
def test_seq_text_rules():
    text = "RDM;LEN \"VERSION: 1 ; not a separator\" ! comment ; with ; semicolons\nWL 656.3 587.6 &\n   486.1\nTITLE 'a ! b'\n"
    cmds = [t for _, t in commands(text)]
    assert cmds[0] == ["RDM"] and cmds[1][0] == "LEN" and len(cmds[1]) == 2
    assert cmds[2] == ["WL", "656.3", "587.6", "486.1"]                       # continuation line joined
    assert cmds[3] == ["TITLE", "'a ! b'"]                                    # '!' inside quotes is text
    assert fictitious_glass("620.603") == (1.620, 60.3, "nnn.vvv")
    assert fictitious_glass("516800.641700")[:2] == (1.5168, 64.17)
    assert fictitious_glass("1.5445:55.98") == (1.5445, 55.98, "n:v")
    assert fictitious_glass("NBK7_SCHOTT") is None and fictitious_glass("517642") is None


@pytest.mark.parametrize("radius_mode", [True, False])
@pytest.mark.parametrize("fictitious", ["n:v", "nnn.vvv"])
def test_seq_every_surface_type(catalog, radius_mode, fictitious):
    lens = all_kinds_lens()
    lens.fields = FieldSpec("angle", [0, 0, 0], [0, 8, 12], weights=[1, 2, 1])
    got = parse_seq(H.write_seq(lens, {"N-BK7": "NBK7_TESTCAT"}, fictitious=fictitious, radius_mode=radius_mode), catalog)
    H.assert_same_prescription(lens, got, rtol=1e-11)
    assert [s.kind for s in got.surfaces] == ["standard", "even_asphere", "odd_asphere", "qcon", "qbfs", "standard",
                                              "standard"]
    assert isinstance(got.materials["NBK7_TESTCAT"], FormulaGlass)           # found under the other spelling
    assert got.surfaces[4].blocked == [(0.0, 0.05)] and got.surfaces[1].comment == "L1 front"
    notes = " ".join(got.notes.of("unverified"))
    assert "SPS ODD" in notes and "SPS QCN" in notes and "SPS QBF" in notes  # flagged, not silent
    assert ("n:v" in notes) == (fictitious == "n:v")
    assert bool(got.notes.of("warning")) == (not radius_mode)                # no RDM: curvature mode is reported
    assert {"CCY", "THC", "KC", "CC", "SCC"} <= set(got.notes.ignored_keywords)


def test_seq_a_command_of_unknown_meaning_is_reported_not_called_harmless(catalog):
    """Only commands known to leave the lens alone (variable codes, initials, ...) are listed as having no effect
    on the ray trace; one the reader does not know is a reading that is not confirmed."""
    lens = all_kinds_lens()
    text = H.write_seq(lens, {"N-BK7": "NBK7_TESTCAT"})
    assert text.count("\nSO") == 1
    got = parse_seq(text.replace("\nSO", "\nDOR   1.15 1.05\nSO"), catalog)
    H.assert_same_prescription(lens, got, rtol=1e-11)
    assert "DOR" not in got.notes.ignored_keywords
    assert any(t.startswith("unverified keyword DOR:") and "뜻을 모르는" in t for t in got.notes.of("unverified"))
    assert {"CCY", "THC", "SCC"} <= set(got.notes.ignored_keywords)


@pytest.mark.parametrize("style", H.SPS_STYLES)
def test_seq_special_surfaces_in_every_written_form(catalog, style):
    """Names (K, NRADIUS, QC4 ..., AR3 ...), several pairs on one line, the radius on the SPS line, numbers,
    number ranges and the default radius (CIR) all give the same lens."""
    lens = all_kinds_lens()
    text = H.write_seq(lens, {"N-BK7": "NBK7_TESTCAT"}, sps_style=style)
    got = parse_seq(text, catalog)
    H.assert_same_prescription(lens, got, rtol=1e-11)
    assert [s.kind for s in got.surfaces][2:5] == ["odd_asphere", "qcon", "qbfs"]
    assert got.surfaces[3].q_coeffs == pytest.approx([-0.02, 0.004, -0.001], rel=1e-14)
    assert got.surfaces[3].norm_radius == pytest.approx(1.3) and got.surfaces[4].norm_radius == pytest.approx(1.4)
    notes = " ".join(got.notes.of("unverified"))
    assert "SPS QCN" in notes and "SPS QBF" in notes
    info = " ".join(got.notes.of("info"))                                     # both Q surfaces: radius read, not CIR
    assert ("CIR 1.3" in info) == ("CIR 1.4" in info) == (style == "cir_default")
    for unit in ("C", "I"):                                                   # lengths in other lens units
        other = parse_seq(H.write_seq(lens, {"N-BK7": "NBK7_TESTCAT"}, sps_style=style, unit=unit), catalog)
        H.assert_same_prescription(lens, other, rtol=1e-10)


def test_seq_q_terms_by_number_reach_the_30th_order(catalog):
    """A file the design program wrote numbers the Q terms C4 ... C17 (C17 = the 30th order) and gives the radius
    by name: all 14 terms land on their orders, as the names QC4 ... QC30 and QB4 ... QB30 do."""
    lens = all_kinds_lens()
    q14 = [(-1) ** m * 2e-3 / (m + 1) ** 2 for m in range(14)]
    lens.surfaces[3].q_coeffs = list(q14)
    lens.surfaces[4].q_coeffs = [v / 2 for v in q14]
    names = parse_seq(H.write_seq(lens, {"N-BK7": "NBK7_TESTCAT"}), catalog)
    text = H.write_seq(lens, {"N-BK7": "NBK7_TESTCAT"}, sps_style="numbers")
    assert "  SCO C17 " in text and "  SCO C2 " not in text and "  SCO C3 " not in text
    numbers = parse_seq(text, catalog)
    assert numbers.surfaces[3].q_coeffs == pytest.approx(q14, rel=1e-14)
    assert numbers.surfaces[4].q_coeffs == pytest.approx([v / 2 for v in q14], rel=1e-14)
    H.assert_same_prescription(names, numbers, rtol=1e-12)
    assert any("C4 ... C17" in t for t in numbers.notes.of("unverified"))


def test_seq_sco_pairs():
    assert sco_pairs(["K", "-0.5", "NRADIUS", "1.2", "QC4", "1e-3"], 1) == [("K", -0.5), ("NRADIUS", 1.2),
                                                                           ("QC4", 1e-3)]
    assert sco_pairs(["c3..5", "0.1", "0.2", "0.3"], 1) == [("C3", 0.1), ("C4", 0.2), ("C5", 0.3)]
    assert sco_pairs(["C3..C4", "0"], 1) == [("C3", 0.0), ("C4", 0.0)]
    assert sco_pairs(["C7", "1.5D-3", "2"], 1) == [("C7", 1.5e-3), ("C8", 2.0)]
    for bad in (["K"], ["0.5", "K"], ["K", "0.1", "0.2"], ["C3..5", "0.1", "0.2"], ["C5..3", "1"],
                ["C1..999999999", "0"], ["C0..3", "0"]):                     # ranges stay inside C1 ... C32
        with pytest.raises(DesignError):
            sco_pairs(bad, 7)


def test_seq_special_surface_mistakes_stop_clearly(catalog):
    base = H.write_seq(all_kinds_lens(), {"N-BK7": "NBK7_TESTCAT"})
    qcn = "  SPS QCN"
    assert base.count(qcn) == 1 and base.count("  CIR 1.3\n") == 1

    def parse(text):
        return parse_seq(text, catalog)

    def add(line, after=qcn):                                                 # a line just after SPS QCN (or ODD)
        return base.replace(after, after + "\n" + line)

    odd = "  SPS ODD"
    unknown = "는 뜻을 확인하지 못한 번호"                                        # Q numbers whose meaning is not known:
    errors = [(add("  SCO C2 1.3"), "C2 = 1.3 " + unknown),                   # the radius of the old reading
              (add("  SCO C3 -0.02"), "C3 = -0.02 " + unknown),               # a_0 of the old reading
              (add("  SCO C18 0.001"), "C18 = 0.001 " + unknown),             # above the 30th order
              (add("  SCO C32 2"), "C32 = 2 " + unknown),                     # no number of terms on Q surfaces
              (add("  SCO C4 -0.03"), "QC4"),                                 # a term by number differs from its name
              (add("  SCO C1 -0.5"), "코닉"),                                  # conic by number differs from K
              (add("  SCO XYZ 1.0"), "XYZ"),                                  # unknown name with a value
              (add("  SCO QB4 0.001"), "QB4"),                                # term of the other Q form
              (add("  SCO QC5 0.001"), "QC5"),                                # odd order
              (add("  SCO C32 INF", odd), "C32"), (add("  SCO C32 NAN", odd), "C32"),  # ODD number of terms:
              (add("  SCO C32 -1", odd), "C32"), (add("  SCO C32 2.5", odd), "C32"),   # a whole number
              (add("  SCO C32 0", odd), "C32")]                               # 0 with terms: no terms or no limit?
    for text, word in errors:
        with pytest.raises(DesignError) as e:
            parse(text)
        assert word in str(e.value), (word, str(e.value))
    with pytest.raises(OutOfScopeError):
        parse(base.replace("GO", "SCO S5 K 0.2\nGO"))                          # Q-bfs with a conic
    zero = parse(add("  SCO XYZ 0\n  SCO C2 0 C3 0 C18 0 C32 0"))             # unknown name or number, value 0: skipped
    assert any("XYZ" in t for t in zero.notes.of("info"))
    assert zero.surfaces[3].q_coeffs == pytest.approx([-0.02, 0.004, -0.001])
    reset = parse(base.replace("GO", "RNR S4\nGO"))                           # back to the default radius (CIR)
    assert reset.surfaces[3].norm_radius == pytest.approx(1.3)
    assert any("CIR 1.3" in t for t in reset.notes.of("info"))
    short = parse(add("  SCO C32 4", odd))                                    # ODD number of terms: up to r^4
    assert sorted(short.surfaces[2].terms) == [3, 4]
    assert any("C32" in t for t in short.notes.of("warning"))                 # a non-zero term was dropped
    many = parse(add("  SCO C32 20", odd))                                    # more than there are: no limit
    assert sorted(many.surfaces[2].terms) == [3, 4, 7]
    same = parse(add("  SCO C4 -0.02 C6 -0.001"))                             # the same term by number and name
    assert same.surfaces[3].q_coeffs == pytest.approx([-0.02, 0.004, -0.001])
    later = parse(base.replace("GO", "SCO Z1 S4 NRADIUS 2.6 QC4 -0.04\nGO"))   # qualifiers in either order
    assert later.surfaces[3].norm_radius == pytest.approx(2.6) and later.surfaces[3].q_coeffs[0] == pytest.approx(-0.04)


def test_seq_normalisation_radius_rules(catalog):
    """A later radius replaces an earlier one (as the design program does), the radius has a name only (C2 stops),
    a surface without Q terms needs no radius, RNR before the type, NRADIUS on an ODD surface, and the default radius
    without CIR (the largest ray height, found by tracing)."""
    from lensrestore.design.trace import max_ray_heights
    base = H.write_seq(all_kinds_lens(), {"N-BK7": "NBK7_TESTCAT"})
    qcn, nr, cir, odd = "  SPS QCN", "  SCO NRADIUS 1.3\n", "  CIR 1.3\n", "  SPS ODD"
    assert base.count(qcn) == 1 and base.count(nr) == 1 and base.count(cir) == 1 and base.count(odd) == 1

    def parse(text):
        return parse_seq(text, catalog)

    later = parse(base.replace(qcn, qcn + " 1.2"))                           # SPS line 1.2, then SCO NRADIUS 1.3
    assert later.surfaces[3].norm_radius == pytest.approx(1.3)
    assert any("SPS 줄의 값" in t for t in later.notes.of("info"))
    alias = parse(base.replace(nr, nr + "  SCO NRAD 1.5\n"))                 # another name of the same quantity
    assert alias.surfaces[3].norm_radius == pytest.approx(1.5)
    last = parse(base.replace("GO", "SPS S4 QCN 1.2\nGO"))                    # the SPS line after NRADIUS: 1.2
    assert last.surfaces[3].norm_radius == pytest.approx(1.2)
    tail = parse(base.replace(qcn, qcn + " 1.3 0"))                           # a further 0 on the SPS line: fine
    assert tail.surfaces[3].norm_radius == pytest.approx(1.3)
    bad_cases = [(base.replace(qcn, qcn + " 1.3 2"), "SPS QCN 뒤의 값 1.3 2"),  # a further value: meaning unknown
                 (base.replace(odd, odd + " 2"), "SPS 줄의 값"),               # ODD: a radius other than 1
                 (base.replace(nr, "  SCO NRADIUS INF\n"), "유한한"),          # the radius: finite and above 0
                 (base.replace(nr, "  SCO NRADIUS 0\n"), "유한한"),
                 (base.replace(nr, "  SCO NRADIUS -1\n"), "유한한")]
    for text, word in bad_cases:
        with pytest.raises(DesignError) as e:
            parse(text)
        assert word in str(e.value), (word, str(e.value))
    assert parse(base.replace(odd, odd + " 1")).surfaces[2].kind == "odd_asphere"   # ODD: radius 1 on the SPS line
    with pytest.raises(DesignError) as e:                                     # C2 is not read as the radius
        parse(base.replace(nr, "  SCO C2 1.3\n"))
    assert "C2 = 1.3" in str(e.value) and "NRADIUS" in str(e.value)
    flat = re.sub(r"(  SCO QC\d+ )\S+", r"\g<1>0", base.replace(nr, "").replace(cir, ""))
    plain = parse(flat)                                                       # no Q terms: the radius does nothing
    assert plain.surfaces[3].norm_radius == 1.0 and any("모두 0" in t for t in plain.notes.of("info"))
    early = parse(base.replace(qcn, "  SCO NRADIUS 1.5\n  RNR\n" + qcn).replace(nr, ""))
    assert early.surfaces[3].norm_radius == pytest.approx(1.3)                # RNR before the type: back to CIR
    one = parse(base.replace(odd, odd + "\n  SCO NRADIUS 1"))                  # ODD: a radius of 1 changes nothing
    H.assert_same_prescription(all_kinds_lens(), one, rtol=1e-11)
    with pytest.raises(DesignError) as e:
        parse(base.replace(odd, odd + "\n  SCO NRADIUS 2"))
    assert "ODD" in str(e.value)
    # neither NRADIUS nor CIR: the largest ray height on the surface, like default clear apertures
    nocir = base.replace(nr, "").replace(cir, "")
    got = parse(nocir)
    rn = got.surfaces[3].norm_radius
    assert 0.5 < rn < 2.0 and rn == pytest.approx(max_ray_heights(got)[0][3], rel=1e-9)
    assert any("가장 큰 광선 높이" in t for t in got.notes.of("warning"))
    assert any("NRADIUS 기본값" in t for t in got.notes.of("unverified"))
    again = parse(nocir.replace(qcn, f"{qcn} {rn!r}"))                       # that radius written in the file
    H.assert_same_prescription(got, again, rtol=1e-12)
    pim_text = H.write_seq(all_kinds_lens(), {"N-BK7": "NBK7_TESTCAT"}, pim=True)
    solved = parse(pim_text.replace(nr, "").replace(cir, ""))                # with the paraxial image solve
    assert solved.surfaces[3].norm_radius == pytest.approx(rn, rel=1e-9)
    assert solved.image_distance == pytest.approx(parse(pim_text).image_distance, rel=1e-12)
    written = parse(pim_text)
    assert solved.notes.of("info") == written.notes.of("info")                # no repeated image notes
    assert solved.notes.of("conversion") == written.notes.of("conversion")


def test_seq_qualifier_order_and_glass_names(catalog):
    """Field / wavelength / zoom qualifiers in any order and number, glass names that look like a qualifier, a
    qualifier the command does not use, and messages that name the surface a command points to."""
    base = H.write_seq(H.singlet(), {"N-BK7": "NBK7_TESTCAT"})
    s2 = "S     50.0 5.0 NBK7_TESTCAT"
    assert s2 in base
    for text in (base.replace("GO", "GLA S2 F2\nGO"), base.replace("GO", "GLA Z1 S2 F2\nGO"),
                 base.replace(s2, s2 + "\n  GLA F2")):                         # the glass F2, not field 2
        got = parse_seq(text, catalog)
        assert got.surfaces[1].material == "F2" and not any("F2" in t for t in got.notes.of("warning"))
    yan = parse_seq(base.replace("GO", "YAN Z1 F2 4.5\nGO"), catalog)         # two qualifiers: only field 2 changes
    assert yan.fields.y == pytest.approx([0.0, 4.5, 10.0])
    wl = parse_seq(base.replace("GO", "WL Z1 W1 640.0\nGO"), catalog)
    assert wl.wavelengths_um[0] == pytest.approx(0.640) and len(wl.wavelengths_um) == 3
    thi = parse_seq(base.replace("GO", "THI F1 S3 46.5\nGO"), catalog)       # F1 means nothing for a thickness
    assert thi.surfaces[2].thickness == 46.5 and any("F1" in t for t in thi.notes.of("warning"))
    for bad in ("YAN F0 3.0", "YAN F1 F2 3.0"):
        with pytest.raises(DesignError):
            parse_seq(base.replace("GO", bad + "\nGO"), catalog)
    with pytest.raises(OutOfScopeError) as e:                                 # the message names surface 2
        parse_seq(base.replace("GO", "SPS S2 XYP\nGO"), catalog)
    assert "면 2 (" in str(e.value)


def test_seq_asphere_letters_units_and_separate_lines(catalog):
    lens = H.singlet()
    lens.surfaces[1] = Surface(kind="even_asphere", curvature=1 / 50.0, conic=-0.3, thickness=5.0, material="N-BK7",
                               terms={4: 1e-5, 6: -2e-7, 8: 3e-9, 10: -4e-11, 12: 5e-13, 14: -6e-15, 16: 7e-17, 18: -8e-19,
                                      20: 9e-21})
    mm = parse_seq(H.write_seq(lens, {"N-BK7": "'N-BK7'"}), catalog)
    H.assert_same_prescription(lens, mm, rtol=1e-11)                          # A..J = r^4..r^20, no letter I
    lines = parse_seq(H.write_seq(lens, {"N-BK7": "'N-BK7'"}, one_line_asphere=False), catalog)
    H.assert_same_prescription(lens, lines, rtol=1e-11)
    for unit in ("C", "I"):
        got = parse_seq(H.write_seq(lens, {"N-BK7": "'N-BK7'"}, unit=unit), catalog)
        H.assert_same_prescription(mm, got, rtol=1e-10)


def test_seq_private_catalog_and_paraxial_image_solve():
    g = H.table_glass("POLY1")
    lens = H.singlet()
    lens.materials = {"POLY1": g}
    lens.surfaces[1].material = "POLY1"
    lens.wavelengths_um = [0.6562725, 0.5875618, 0.4861327]
    text = H.write_seq(lens, {"POLY1": "'POLY1'"}, private={"POLY1": (g.wl_um, g.index)})
    got = parse_seq(text)
    m = got.materials["POLY1"]
    assert isinstance(m, TableGlass) and np.allclose(m.n(g.wl_um), g.index, atol=1e-12)
    assert any("POLY1" in t for t in got.notes.of("info"))
    H.assert_same_prescription(lens, got, rtol=1e-11)
    # paraxial image solve: the image distance is rebuilt from the paraxial focus + the defocus of the image line
    solved = parse_seq(H.write_seq(lens, {"POLY1": "'POLY1'"}, private={"POLY1": (g.wl_um, g.index)}, pim=True))
    assert solved.surfaces[-1].thickness == pytest.approx(lens.surfaces[-1].thickness, abs=1e-9)
    assert any("근축" in t for t in solved.notes.of("info"))
    # a private glass given by a formula keyword is refused
    bad = text.replace("'POLY1' " + " ".join(H.num(v) for v in g.index), "'POLY1' LAU 1.0 0.0 0.0")
    with pytest.raises(OutOfScopeError):
        parse_seq(bad)
    short = text.replace("'POLY1' " + " ".join(H.num(v) for v in g.index), "'POLY1' 1.54 1.55")
    with pytest.raises(DesignError):
        parse_seq(short)


def test_seq_qualifiers_on_later_commands(catalog):
    base = H.write_seq(H.singlet(), {"N-BK7": "NBK7_TESTCAT"})
    text = base.replace("GO", "CIR S2 6.0; CIR S3 EDG 7.5\nTHI S3 46.5\nRDY S2 40.0; K S2 -0.5\nGLA S2 F2_TESTCAT\n"
                              "CIR SI-1 6.2\nTHI SO 500.0\nYAN F3 12.0; WL W1 640.0\nGO")
    got = parse_seq(text, catalog)
    s = got.surfaces
    assert s[1].clip and s[1].semi_diameter == 6.0 and s[1].curvature == pytest.approx(1 / 40.0) and s[1].conic == -0.5
    assert s[2].thickness == 46.5 and s[2].edge_semi_diameter == 7.5 and s[2].clip and s[2].semi_diameter == 6.2
    assert got.surfaces[1].material == "F2_TESTCAT" and got.object_distance == 500.0
    assert got.fields.y[2] == 12.0 and got.wavelengths_um[0] == pytest.approx(0.640)
    assert any("CIR EDG" in t for t in got.notes.of("unverified"))
    stop = parse_seq(base.replace("GO", "STO S2\nGO"), catalog)
    assert stop.stop_index == 1
    obs = parse_seq(base.replace("GO", "CIR S2 OBS 0.4\nGO"), catalog)
    assert obs.surfaces[1].blocked == [(0.0, 0.4)]
    with pytest.raises(DesignError):
        parse_seq(base.replace("GO", "THI S9 1.0\nGO"), catalog)


def test_seq_vignetting_factors_become_clear_apertures(catalog):
    lens = H.triplet_stop_inside()
    for s in lens.surfaces:
        s.clip, s.semi_diameter = False, None
    lens.fields = FieldSpec("angle", [0, 0, 0], [0, 10, 14], vdy=[0.0, 0.02, 0.05], vcy=[0.0, 0.1, 0.25],
                            vcx=[0.0, 0.01, 0.03])
    text = H.write_seq(lens)
    assert "VUY" in text and "VLY" in text
    # without WID the factors cut the entrance pupil around the chief ray, as in the design program: they are kept
    ep = parse_seq(text)
    assert ep.fields.frame == "entrance_pupil" and not ep.vignetting_converted
    assert ep.fields.vcy == pytest.approx([0.0, 0.1, 0.25]) and not any(s.clip for s in ep.surfaces)
    m = OpticalModel(ep)
    assert m.stop_bundle(0.0, 1, 24).transmission == pytest.approx(1.0, abs=2e-3)
    assert m.stop_bundle(math.radians(14.0), 1, 48).transmission == pytest.approx(0.5 * (0.8 + 0.7) * 0.97, abs=0.01)
    text = H.write_seq(lens, wide=True)                                       # the wide-angle mode: stop coordinates
    kept = parse_seq(text, options=ReadOptions(convert_vignetting=False))
    assert kept.fields.vcy == pytest.approx([0.0, 0.1, 0.25]) and kept.fields.vdy == pytest.approx([0.0, 0.02, 0.05])
    assert not kept.vignetting_converted and not any(s.clip for s in kept.surfaces)
    got = parse_seq(text)                                                     # default: converted
    assert got.vignetting_converted and not got.fields.has_vignetting()
    assert all(s.clip and s.semi_diameter > 0 for s in got.surfaces)
    assert any("비네팅 계수를 유효 반지름" in t for t in got.notes.of("conversion"))
    # the converted apertures pass the on-axis beam completely and cut the outer field
    m = OpticalModel(got)
    assert m.stop_bundle(0.0, 1, 24).transmission == pytest.approx(1.0, abs=2e-3)
    t14 = m.stop_bundle(math.radians(14.0), 1, 24).transmission
    assert 0.6 < t14 < 0.8                                                    # vignetted pupil area (1-.25)(1-.03) = 0.73
    # the same through the first format
    z = parse_zmx(H.write_zmx(lens))
    assert z.vignetting_converted
    assert [s.semi_diameter for s in z.surfaces] == pytest.approx([s.semi_diameter for s in got.surfaces], rel=1e-9)


def test_seq_out_of_scope_features_stop(catalog):
    base = H.write_seq(H.singlet(), {"N-BK7": "NBK7_TESTCAT"})
    s2 = "S     50.0 5.0 NBK7_TESTCAT"
    assert s2 in base
    cases = [
        (base.replace(s2, "S     50.0 5.0 REFL"), "거울"),
        (base.replace(s2, s2 + "\n  XDE 0.0; ADE 1.5"), "기울기"),
        (base.replace(s2, s2 + "\n  SPS XYP"), "SPS XYP"),
        (base.replace(s2, s2 + "\n  CYL"), "원통"),
        (base.replace(s2, s2 + "\n  DIF GRT"), "회절"),
        (base.replace("GO", "ZOO 3\nGO"), "줌"),
        (base.replace("GO", "THI S2 Z2 4.0\nGO"), "줌"),
        (base.replace(s2, s2 + "\n  RMD REFL"), "거울"),
    ]
    for bad, word in cases:
        with pytest.raises(OutOfScopeError) as e:
            parse_seq(bad, catalog)
        assert word in str(e.value), (word, str(e.value))
    ok = parse_seq(base.replace(s2, s2 + "\n  XDE 0.0; YDE 0.0; ADE 0.0; DAR"), catalog)   # zero decentre is nothing
    assert len(ok.surfaces) == 3
    with pytest.raises(DesignError):
        parse_seq(base.replace("WL ", "!WL "), catalog)
    with pytest.raises(DesignError):
        parse_seq(base.replace("EPD ", "!EPD "), catalog)


def test_seq_numbered_surface_style(catalog):
    text = ("LEN NEW\nRDM\nEPD 33.3\nWL 656.2725 587.5618 486.1327\nYAN 0 2 3\nINS S1..2\nS1 61.0722 10.3456 NBK7_TESTCAT\n"
            "S2 -42.1754 2.3513 F2_TESTCAT\nS3 -316.1385 0\nPIM\nSTO S1\nGO\nMTF; GO\n")
    got = parse_seq(text, catalog)
    assert len(got.surfaces) == 3 and got.stop_index == 0 and got.is_infinite_object()
    assert [s.material for s in got.surfaces] == ["NBK7_TESTCAT", "F2_TESTCAT", None]
    m = OpticalModel(got)
    assert got.image_distance == pytest.approx(m.paraxial()["bfl"], rel=1e-12)   # paraxial image solve
    assert 50.0 < m.efl < 300.0                                                  # a positive doublet
    assert any("대화형" in t for t in got.notes.of("unverified"))
    assert "MTF" not in got.notes.ignored_keywords                               # nothing is read after GO


def test_reader_dispatch_and_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_design(tmp_path / "nothing.zmx")
    p = tmp_path / "lens.len"
    p.write_text("x", encoding="utf-8")
    with pytest.raises(DesignError):
        read_design(p)
    with pytest.raises(FileNotFoundError):
        build_library(materials=tmp_path / "no_such_folder")
    p = H.save(tmp_path / "t.seq", H.write_seq(H.triplet_stop_inside()), "utf-16")
    assert read_design(p).source_format == "seq"


def test_standard_glass_names_read_without_a_catalog_file():
    """A design file that names catalog glasses reads with nothing else given: the second format's GLASS_CATALOG
    names (a former name too), the first format's plain names (its catalog line decides between makers)."""
    wl = np.array([0.4358343, 0.4861327, 0.5875618, 0.6562725])
    lens = H.doublet()
    seq = parse_seq(H.write_seq(lens, {"N-BK7": "BK7_SCHOTT", "F2": "F2_SCHOTT"}))
    H.assert_same_prescription(lens, seq, rtol=1e-11, check_materials=False)
    crown, flint = seq.materials["BK7_SCHOTT"], seq.materials["F2_SCHOTT"]
    assert crown.builtin and crown.name == "N-BK7" and flint.builtin and flint.catalog == "SCHOTT"
    assert np.allclose(crown.n(wl), lens.materials["N-BK7"].n(wl), rtol=0, atol=1e-12)
    assert np.allclose(flint.n(wl), lens.materials["F2"].n(wl), rtol=0, atol=1e-12)
    info = " ".join(seq.notes.of("info"))
    assert "옛 이름" in info and "기본 유리 목록 SCHOTT 의 N-BK7" in info
    assert not any("여러 회사" in w for w in seq.notes.of("warning"))
    with pytest.raises(DesignError) as e:                                     # that maker has no such glass
        parse_seq(H.write_seq(lens, {"N-BK7": "NBK7_OHARA", "F2": "F2_SCHOTT"}))
    assert "NBK7_OHARA" in str(e.value) and "기본 유리 목록" in str(e.value)
    text = H.write_zmx(lens, {"N-BK7": "N-BK7", "F2": "F2"})
    assert text.count("GCAT TESTCAT MISC") == 1
    plain = parse_zmx(text)                                                   # the catalogs of the file are not here
    assert plain.materials["F2"].catalog == "SCHOTT" and any("여러 회사" in w for w in plain.notes.of("warning"))
    assert any("N-BK7" in w and "TESTCAT, MISC" in w for w in plain.notes.of("warning"))     # not from the file's catalogs
    assert not any("적힌 값" in w for w in plain.notes.of("warning"))         # ... but the printed n_d / V_d agree
    named = parse_zmx(text.replace("GCAT TESTCAT MISC", "GCAT HIKARI SCHOTT"))
    assert named.materials["F2"].catalog == "HIKARI" and named.materials["N-BK7"].catalog == "SCHOTT"
    assert not any("여러 회사" in w for w in named.notes.of("warning"))
    # the name of another glass: the n_d / V_d the file prints next to it do not agree with the list
    wrong = H.write_zmx(lens, {"N-BK7": "N-BK7", "F2": "F6"})                 # F6 is only in the CDGM list (1.62495)
    for body in (wrong, wrong.replace("GCAT TESTCAT MISC", "GCAT CDGM SCHOTT")):
        got = parse_zmx(body)
        assert got.materials["F6"].catalog == "CDGM"
        warned = [w for w in got.notes.of("warning") if "적힌 값" in w]
        assert len(warned) == 1 and "F6" in warned[0] and "n_d=1.62004" in warned[0] and "n_d=1.62495" in warned[0]
    schott = parse_zmx(text.replace("GCAT TESTCAT MISC", "GCAT SCHOTT"))
    assert not schott.notes.of("warning")                                     # the usual file: nothing to warn about


def test_seq_readings_taken_from_the_command_list_of_another_importer(catalog):
    """DDM is the unit of a file without DIM (DIM decides when both stand), SPH makes a surface a sphere again,
    GLB / RET are reported and not applied (the thicknesses are read in file order)."""
    lens = H.singlet()
    names = {"N-BK7": "NBK7_TESTCAT"}
    base = H.write_seq(lens, names)
    mm = parse_seq(base, catalog)
    inch = H.write_seq(lens, names, unit="I")
    assert "DIM   I" in inch and "DIM   M" in base
    by_default = parse_seq(inch.replace("DIM   I", "DDM   I"), catalog)      # no DIM: the default unit counts
    H.assert_same_prescription(mm, by_default, rtol=1e-10)
    assert any("DDM I" in t for t in by_default.notes.of("unverified"))
    assert any("DDM I" in t for t in by_default.notes.of("conversion"))
    for text in (base.replace("DIM   M", "DDM   I\nDIM   M"), base.replace("DIM   M", "DIM   M\nDDM   I"),
                 base.replace("DIM   M", "DDM   M")):                        # DIM decides; mm needs no report
        got = parse_seq(text, catalog)
        H.assert_same_prescription(mm, got, rtol=1e-12)
        assert not any("DDM" in t for t in got.notes.of("unverified") + got.notes.of("conversion"))
    with pytest.raises(DesignError):                                         # no DIM and a unit nobody knows
        parse_seq(base.replace("DIM   M", "DDM   X"), catalog)
    for text in (base.replace("DIM   M", "DDM   X\nDIM   M"), base.replace("DIM   M", "DIM   M\nDDM   X")):
        got = parse_seq(text, catalog)                                       # DIM decides: the odd word is reported
        H.assert_same_prescription(mm, got, rtol=1e-12)
        assert sum("DDM X" in t and "DIM" in t for t in got.notes.of("warning")) == 1

    s2 = "S     50.0 5.0 NBK7_TESTCAT"
    assert s2 in base
    data = "\n  ASP\n  K -0.5\n  A 1.0E-05; B -2.0E-07"
    asph = parse_seq(base.replace(s2, s2 + data), catalog)
    assert asph.surfaces[1].kind == "even_asphere" and asph.surfaces[1].conic == -0.5
    again = parse_seq(base.replace(s2, s2 + data + "\n  SPH"), catalog)       # the later command decides the profile
    H.assert_same_prescription(mm, again, rtol=1e-12)
    assert any("코닉 상수" in t and "비구면 계수" in t for t in again.notes.of("unverified") if "SPH" in t)
    by_number = parse_seq(base.replace("GO", "SPH S2\nGO").replace(s2, s2 + data), catalog)
    H.assert_same_prescription(mm, by_number, rtol=1e-12)
    special = parse_seq(base.replace(s2, s2 + "\n  SPS QCN\n  SCO NRADIUS 10.0; SCO QC4 1.0E-03\n  SPH"), catalog)
    H.assert_same_prescription(mm, special, rtol=1e-12)
    assert any("특수 면 자료" in t for t in special.notes.of("unverified") if "SPH" in t)
    quiet = parse_seq(base.replace(s2, s2 + "\n  SPH"), catalog)             # nothing to drop: nothing to report
    assert not any("SPH" in t for t in quiet.notes.of("unverified"))
    later = parse_seq(base.replace(s2, s2 + "\n  SPH" + data), catalog)       # data after SPH counts
    assert later.surfaces[1].kind == "even_asphere" and later.surfaces[1].conic == -0.5
    assert later.surfaces[1].terms == asph.surfaces[1].terms

    placed = parse_seq(base.replace(s2, s2 + "\n  XDE 0.0; YDE 0.0; ZDE 0.0; GLB G1\n  RET S1"), catalog)
    H.assert_same_prescription(mm, placed, rtol=1e-12)                       # read in file order, as without them
    warned = [t for t in placed.notes.of("warning") if "(GLB)" in t or "(RET)" in t]
    assert sum("(GLB)" in t for t in warned) == 1 and sum("(RET)" in t for t in warned) == 1
    # the surface that carries the command is named, and no promise is made about where the design program puts it
    assert all(t.startswith("면 2 (") and "전체 길이와 초점거리를 설계 프로그램의 값과 견줘 주세요" in t for t in warned)
    assert not any("달라지는 것이 없" in t for t in warned)
    assert not any("(GLB)" in t or "(RET)" in t for t in mm.notes.of("warning"))
