# -*- coding: utf-8 -*-
"""Refractive index sources: catalog files with every dispersion formula, index tables, model glasses, lookup."""
import math

import numpy as np
import pytest

import helpers as H
from lensrestore.design import build_library, read_design
from lensrestore.design.codev import parse_seq
from lensrestore.design.materials import (AGF_FORMULAS, BUILTIN_ORDER, FormulaGlass, GlassLibrary, ModelGlass, TableGlass,
                                          agf_index, builtin_catalogs, find_builtin, norm_name, parse_mil_number,
                                          read_agf, read_index_csv, two_number_model)
from lensrestore.design.model import MissingMaterialError

WL = np.array([0.4358343, 0.4861327, 0.5460740, 0.5875618, 0.6562725])


def test_catalog_file_schott_and_sellmeier_give_the_published_index(tmp_path):
    """A tiny catalog with the classic crown glass written in two formulas: n_d to 1e-5, the usual V_d."""
    p = H.save(tmp_path / "TESTCAT.AGF", H.agf_text({"BK7OLD": (1, H.BK7_SCHOTT), "N-BK7": (2, H.NBK7_SELLMEIER)}))
    cat = read_agf(p)
    assert set(cat) == {"BK7OLD", "NBK7"}
    for g in cat.values():
        assert abs(g.nd() - 1.51680) < 1e-5
        assert abs(g.vd() - 64.17) < 0.02
        assert g.ref_temperature_c == 20.0 and g.wl_min == 0.31 and g.wl_max == 2.325
    # the two formulas describe the same glass: same index over the visible range
    assert np.max(np.abs(cat["BK7OLD"].n(WL) - cat["NBK7"].n(WL))) < 2e-5
    # published indices of this glass at F and C
    assert abs(float(cat["NBK7"].n(H.F)) - 1.52238) < 1e-5
    assert abs(float(cat["NBK7"].n(H.C)) - 1.51432) < 1e-5


def test_catalog_file_in_utf16_is_read(tmp_path):
    p = H.save(tmp_path / "U16.agf", H.agf_text({"N-BK7": (2, H.NBK7_SELLMEIER)}), "utf-16")
    assert abs(read_agf(p)["NBK7"].nd() - 1.51680) < 1e-5


def test_every_dispersion_formula_against_its_definition():
    """Each of the 13 formulas, written out by hand here, at five wavelengths."""
    w = WL
    w2 = w * w
    c = [2.27, -0.0101, 0.0106, 2.1e-4, -7.6e-6, 4.9e-7, 1.3e-8, -2.0e-9, 3.0e-10]
    schott = c[0] + c[1] * w2 + c[2] / w2 + c[3] / w2 ** 2 + c[4] / w2 ** 3 + c[5] / w2 ** 4
    assert np.allclose(agf_index(1, c[:6], w), np.sqrt(schott), rtol=0, atol=1e-14)
    assert np.allclose(agf_index(10, c[:8], w), np.sqrt(schott + c[6] / w2 ** 5 + c[7] / w2 ** 6), atol=1e-14)
    assert np.allclose(agf_index(12, c[:8], w), np.sqrt(schott + c[6] * w2 ** 2 + c[7] * w2 ** 3), atol=1e-14)
    e3 = (c[0] + c[1] * w2 + c[2] * w2 ** 2 + c[3] / w2 + c[4] / w2 ** 2 + c[5] / w2 ** 3 + c[6] / w2 ** 4
          + c[7] / w2 ** 5 + c[8] / w2 ** 6)
    assert np.allclose(agf_index(13, c, w), np.sqrt(e3), atol=1e-14)
    k = [1.03961212, 0.00600069867, 0.231792344, 0.0200179144, 1.01046945, 103.560653, 0.02, 300.0, 0.01, 0.004]

    def sell(n):
        return np.sqrt(1 + sum(k[2 * i] * w2 / (w2 - k[2 * i + 1]) for i in range(n)))

    assert np.allclose(agf_index(2, k[:6], w), sell(3), atol=1e-14)
    assert np.allclose(agf_index(6, k[:8], w), sell(4), atol=1e-14)
    assert np.allclose(agf_index(11, k, w), sell(5), atol=1e-14)
    s2 = [0.3, 0.9, 0.09, 0.01, 0.12]
    assert np.allclose(agf_index(4, s2, w), np.sqrt(1 + s2[0] + s2[1] * w2 / (w2 - s2[2] ** 2) + s2[3] / (w2 - s2[4] ** 2)),
                       atol=1e-14)
    hz = [1.5, 0.004, 1e-4, -0.01, 1e-3, -1e-4]
    el = 1.0 / (w2 - 0.028)
    assert np.allclose(agf_index(3, hz, w), hz[0] + hz[1] * el + hz[2] * el ** 2 + hz[3] * w2 + hz[4] * w2 ** 2 + hz[5] * w2 ** 3,
                       atol=1e-14)
    cn = [1.5, 0.01, 0.001]
    assert np.allclose(agf_index(5, cn, w), cn[0] + cn[1] / w + cn[2] / w ** 3.5, atol=1e-14)
    hb = [2.2, 0.011, 0.012, 0.009]
    assert np.allclose(agf_index(7, hb, w), np.sqrt(hb[0] + hb[1] / (w2 - hb[2]) - hb[3] * w2), atol=1e-14)
    assert np.allclose(agf_index(8, hb, w), np.sqrt(hb[0] + hb[1] * w2 / (w2 - hb[2]) - hb[3] * w2), atol=1e-14)
    s4 = [1.3, 0.95, 0.012, 0.9, 90.0]
    assert np.allclose(agf_index(9, s4, w), np.sqrt(s4[0] + s4[1] * w2 / (w2 - s4[2]) + s4[3] * w2 / (w2 - s4[4])), atol=1e-14)
    assert sorted(AGF_FORMULAS) == list(range(1, 14))
    with pytest.raises(ValueError):
        agf_index(14, c, w)


def test_formulas_that_must_coincide():
    """Independent relations between the formulas: more terms with zero coefficients change nothing, and the
    Sellmeier forms reduce to each other."""
    w = WL
    k = H.NBK7_SELLMEIER
    assert np.array_equal(agf_index(2, k, w), agf_index(6, k + [0.0, 1.0], w))
    assert np.array_equal(agf_index(2, k, w), agf_index(11, k + [0.0, 1.0, 0.0, 1.0], w))
    c = H.BK7_SCHOTT
    assert np.allclose(agf_index(1, c, w), agf_index(10, c + [0.0, 0.0], w), atol=1e-15)
    assert np.allclose(agf_index(1, c, w), agf_index(12, c + [0.0, 0.0], w), atol=1e-15)
    assert np.allclose(agf_index(1, c, w), agf_index(13, [c[0], c[1], 0.0, c[2], c[3], c[4], c[5]], w), atol=1e-15)
    # n^2 = A + B l^2/(l^2 - C)  is Handbook 2 with D = 0 and Sellmeier 4 with D = 0
    assert np.allclose(agf_index(8, [1.4, 0.9, 0.011, 0.0], w), agf_index(9, [1.4, 0.9, 0.011, 0.0, 1.0], w), atol=1e-15)
    # Sellmeier 2 with B2 = 0 is a one-term Sellmeier 1 plus a constant
    assert np.allclose(agf_index(4, [0.0, 1.2, 0.1, 0.0, 0.2], w), agf_index(2, [1.2, 0.01, 0, 1, 0, 1], w), atol=1e-15)


def test_table_glass_passes_through_its_points_and_reports_the_fit_error():
    g = H.table_glass()
    assert np.allclose(g.n(g.wl_um), g.index, rtol=0, atol=1e-13)          # exact at the tabulated wavelengths
    assert 0.0 < g.fit_max < 5e-5 and g.fit_rms <= g.fit_max                # smooth curve: small, non-zero residual
    assert len(g.powers) == 4                                               # five points -> four terms
    mid = float(g.n(0.52))
    assert g.index[2] < mid < g.index[1]                                    # between its two neighbours (sorted by wavelength)
    assert g.covers(0.55) and not g.covers(0.40)
    # one, two and three points: constant, two-term and exact three-term curves
    assert float(TableGlass("A", [0.55], [1.5]).n(0.47)) == pytest.approx(1.5)
    two = TableGlass("B", [0.48, 0.65], [1.52, 1.51])
    assert two.fit_max < 1e-12 and float(two.n(0.56)) < 1.52
    three = TableGlass("C", [H.C, H.D, H.F], [1.51432, 1.51680, 1.52238])
    assert three.fit_max < 1e-12 and abs(three.vd() - 64.17) < 0.1
    with pytest.raises(ValueError):
        TableGlass("D", [0.5, 0.5], [1.5, 1.5])


def test_table_fit_reproduces_a_real_glass_between_the_points():
    """Seven points of the crown glass: the curve is within 2e-6 of the true index between them."""
    true = FormulaGlass("N-BK7", 2, H.NBK7_SELLMEIER)
    pts = np.array([0.4047, 0.4358, 0.4861, 0.5461, 0.5876, 0.6563, 0.7065])
    g = TableGlass("T", list(pts), [float(v) for v in true.n(pts)])
    grid = np.linspace(0.41, 0.70, 59)
    assert np.max(np.abs(g.n(grid) - true.n(grid))) < 2e-6


def test_csv_table(tmp_path):
    p = tmp_path / "glass.csv"
    p.write_text("name, wavelength_um, n\n# comment line\nPOLYA, 0.6563, 1.5415\nPOLYA, 0.5876, 1.5445\n"
                 "POLYA,0.4861,1.5518\nPOLYB, 0.5876, 1.6612\n", encoding="utf-8")
    rows = read_index_csv(p)
    assert set(rows) == {"POLYA", "POLYB"} and len(rows["POLYA"][0]) == 3
    lib = build_library(glass_csv=p)
    assert float(lib.find("polya").n(0.5876)) == pytest.approx(1.5445, abs=1e-12)
    assert lib.find("POLYB").vd() == math.inf                               # one point: no dispersion


def test_model_glass_error_against_real_glasses():
    """The two-number models against published Sellmeier curves, 0.44 - 0.66 um.  The numbers printed here are
    the ones quoted in the docstring of ``ModelGlass``."""
    wl = np.linspace(0.44, 0.66, 23)
    worst = {}
    for name, coeffs in (("crown", H.NBK7_SELLMEIER), ("flint", H.F2_SELLMEIER), ("dense flint", H.NSF11_SELLMEIER),
                         ("fused silica", H.SILICA_SELLMEIER)):
        real = FormulaGlass(name, 2, coeffs)
        for model in ("buchdahl", "cauchy"):
            mg = ModelGlass(name, real.nd(), real.vd(), model)
            assert float(mg.n(H.D)) == pytest.approx(real.nd(), abs=1e-12)  # exact at the d line
            worst[(name, model)] = float(np.max(np.abs(mg.n(wl) - real.n(wl))))
    print("model glass index error:", {k: f"{v:.1e}" for k, v in worst.items()})
    assert worst[("crown", "buchdahl")] < 1.5e-4 and worst[("fused silica", "buchdahl")] < 2.5e-4
    assert worst[("flint", "buchdahl")] < 5e-5 and worst[("dense flint", "buchdahl")] < 5e-5
    assert worst[("dense flint", "cauchy")] > 1e-3                          # why the default is not Cauchy
    # the Cauchy model has the exact Abbe number by construction
    c = ModelGlass("x", 1.6, 30.0, "cauchy")
    assert c.vd() == pytest.approx(30.0, rel=1e-12)
    assert float(ModelGlass("x", 1.6, 0.0).n(0.45)) == 1.6                  # no dispersion


def test_two_number_report():
    real = FormulaGlass("F2", 2, H.F2_SELLMEIER)
    rep = two_number_model(real, [0.62, 0.55, 0.47])
    assert rep["n_d"] == pytest.approx(1.62004, abs=1e-5) and rep["v_d"] == pytest.approx(36.37, abs=0.02)
    assert len(rep["errors"]) == 3 and rep["max_abs_error"] == max(abs(e) for e in rep["errors"]) < 5e-5


def test_lookup_by_name_catalog_order_and_other_spelling(tmp_path):
    H.save(tmp_path / "SCHOTT.AGF", H.agf_text({"N-BK7": (2, H.NBK7_SELLMEIER), "F2": (2, H.F2_SELLMEIER)}))
    H.save(tmp_path / "other.agf", H.agf_text({"F2": (2, H.NSF11_SELLMEIER)}))        # same name, another glass
    lib = build_library(materials=tmp_path)
    assert lib.find("N-BK7").catalog == "SCHOTT.AGF"
    assert lib.find("nbk7_schott").nd() == pytest.approx(1.5168, abs=1e-5)           # second format's spelling
    assert lib.find("F2", catalogs=["OTHER"]).nd() > 1.7 > lib.find("F2", catalogs=["SCHOTT"]).nd()
    assert lib.find("NOSUCH") is None and lib.find("NOSUCH_SCHOTT") is None
    assert norm_name("N-BK7") == norm_name("nbk7") == "NBK7"
    assert parse_mil_number("517642") == (1.517, 64.2) and parse_mil_number("N-BK7") is None
    # a child library keeps its own tables
    child = lib.child()
    child.add_table("PRIV", [0.55], [1.5], "test")
    assert child.find("PRIV") is not None and lib.find("PRIV") is None


def test_missing_material_stops_with_names_and_places(tmp_path):
    """Names that are in no list (the user's own resins, say): the import stops and says where it looked."""
    lens = H.doublet()
    H.save(tmp_path / "TESTCAT.AGF", H.agf_text({"RESIN-A": (2, H.NBK7_SELLMEIER)}))  # RESIN-B is not in it
    p = H.save(tmp_path / "d.zmx", H.write_zmx(lens, {"N-BK7": "RESIN-A", "F2": "RESIN-B"}))
    with pytest.raises(MissingMaterialError) as e:
        read_design(p, materials=tmp_path)
    assert e.value.names == ["RESIN-B"] and any("TESTCAT" in s or str(tmp_path) in s for s in e.value.searched)
    assert "RESIN-B" in str(e.value) and "찾아본 곳" in str(e.value)
    assert any("기본 유리 목록" in s and "SCHOTT" in s for s in e.value.searched)    # the lists were searched too
    with pytest.raises(MissingMaterialError) as e:                                   # no folder at all
        read_design(p)
    assert e.value.names == ["RESIN-A", "RESIN-B"]
    # explicit choice: use the n_d / V_d printed in the file, and say so
    from lensrestore.design import ReadOptions
    lens2 = read_design(p, materials=tmp_path, options=ReadOptions(on_missing_material="model"))
    assert isinstance(lens2.materials["RESIN-B"], ModelGlass) and any("RESIN-B" in t for t in lens2.notes.of("warning"))
    assert isinstance(lens2.materials["RESIN-A"], FormulaGlass)
    assert GlassLibrary(builtin=False).places() == [] and len(GlassLibrary().places()) == 1


def test_glass_lists_that_come_with_the_program_hold_the_published_glasses():
    """Every record of the lists gives a sensible index, the record's n_d / V_d agree with its formula, and three
    glasses agree with coefficients typed in here from the maker's data sheets."""
    books = builtin_catalogs()
    assert tuple(books) == BUILTIN_ORDER
    assert {c: len(b) for c, b in books.items()} == {"SCHOTT": 158, "OHARA": 410, "HOYA": 190, "HIKARI": 363,
                                                     "CDGM": 314, "SUMITA": 176}       # the counts the guides print
    for cat, book in books.items():
        for key, g in book.items():
            assert g.builtin and g.catalog == cat and key == norm_name(g.name)
            lo, hi = max(g.wl_min, 0.44), min(g.wl_max, 0.66)
            n = g.n(np.linspace(lo, hi, 5))
            assert np.all((n > 1.35) & (n < 2.3)) and np.all(np.diff(n) < 0), (cat, g.name)   # normal dispersion
            if g.nd_catalog:
                assert g.nd() == pytest.approx(g.nd_catalog, abs=2e-6) and g.vd() == pytest.approx(g.vd_catalog, abs=2e-3)
    for name, coeffs in (("N-BK7", H.NBK7_SELLMEIER), ("F2", H.F2_SELLMEIER), ("N-SF11", H.NSF11_SELLMEIER)):
        assert np.allclose(books["SCHOTT"][norm_name(name)].n(WL), agf_index(2, coeffs, WL), rtol=0, atol=1e-12)
    known = {("SCHOTT", "N-BK7"): (1.51680, 64.17), ("SCHOTT", "SF6"): (1.80518, 25.43),
             ("SCHOTT", "N-SF6"): (1.80518, 25.36), ("OHARA", "S-BSL7"): (1.51633, 64.14),
             ("HOYA", "BSC7"): (1.51680, 64.20), ("CDGM", "H-K9L"): (1.51680, 64.20),
             # the three formulas only the HIKARI list uses (numbers 12, 13, 10), and the SUMITA list
             ("HIKARI", "J-BK7A"): (1.51680, 64.13), ("HIKARI", "J-BAF12"): (1.63930, 44.83),
             ("HIKARI", "J-F2"): (1.62004, 36.40), ("SUMITA", "K-BK7"): (1.51633, 64.1)}
    for (cat, name), (nd, vd) in known.items():                               # the makers' catalog values
        g = books[cat][norm_name(name)]
        tol = 0.06 if cat == "SUMITA" else 0.02                               # that catalog prints V_d to 0.1
        assert g.nd() == pytest.approx(nd, abs=1e-5) and g.vd() == pytest.approx(vd, abs=tol), (cat, name)
    hikari = books["HIKARI"]
    assert (hikari["JBK7A"].formula, hikari["JBAF12"].formula, hikari["JF2"].formula) == (12, 13, 10)


def test_standard_glass_names_read_without_any_catalog(tmp_path):
    """The names design files use: ``GLASS_CATALOG`` (only that maker's list), a former name, a name without a
    catalog (catalog hints first; several makers: the first, with a caution), and what the user gives comes first."""
    lib = GlassLibrary()
    old = lib.find("BK7_SCHOTT")                                              # the former name of N-BK7
    assert old.name == "N-BK7" and old.catalog == "SCHOTT" and "옛 이름" in old.remark and not old.caution
    assert np.allclose(old.n(WL), agf_index(2, H.NBK7_SELLMEIER, WL), rtol=0, atol=1e-12)
    assert "기본 유리 목록 SCHOTT 의 N-BK7" in old.source_text()
    assert not builtin_catalogs()["SCHOTT"]["NBK7"].remark                    # the list itself is not changed
    for name, cat, glass in (("NBK7_SCHOTT", "SCHOTT", "N-BK7"), ("nbk7_schott", "SCHOTT", "N-BK7"),
                             ("SBSL7_OHARA", "OHARA", "S-BSL7"), ("BSC7_HOYA", "HOYA", "BSC7"),
                             ("HK9L_CDGM", "CDGM", "H-K9L"), ("JBK7A_HIKARI", "HIKARI", "J-BK7A"),
                             ("JBK7A_NIKON", "HIKARI", "J-BK7A"), ("KBK7_SUMITA", "SUMITA", "K-BK7"),
                             ("N-BK7", "SCHOTT", "N-BK7"), ("S-BSL7", "OHARA", "S-BSL7")):
        g = lib.find(name)
        assert (g.catalog, g.name) == (cat, glass) and not g.caution and not g.remark, name
    # a catalog named in the file: no other maker's glass of the same name
    assert lib.find("NBK7_OHARA") is None and lib.find("SBSL7_SCHOTT") is None and lib.find("XYZ_SCHOTT") is None
    assert lib.find("F2_HIKARI").catalog == "HIKARI" and lib.find("F2_CDGM").catalog == "CDGM"
    assert lib.find("F2_HIKARI").nd() != pytest.approx(lib.find("F2_CDGM").nd(), abs=1e-4)   # different glasses
    # no catalog in the name: hints first, then the fixed order with a caution when several makers have it
    plain = lib.find("F2")
    assert plain.catalog == "SCHOTT" and "HIKARI" in plain.caution and "F2_HIKARI" in plain.caution
    assert lib.find("F2", catalogs=["HIKARI"]).catalog == "HIKARI" and not lib.find("F2", catalogs=["HIKARI"]).caution
    assert lib.find("F2", catalogs=["CDGM_2020", "SCHOTT"]).catalog == "CDGM"
    misc = lib.find("F2", catalogs=["MISC"])
    assert misc.catalog == "SCHOTT" and "여러 회사" in misc.caution
    assert find_builtin("NOSUCH") is None and GlassLibrary(builtin=False).find("N-BK7") is None
    # what the user gives is used first: a table, then a catalog file
    H.save(tmp_path / "MINE.AGF", H.agf_text({"N-BK7": (2, H.NSF11_SELLMEIER)}))      # another glass under that name
    mine = build_library(materials=tmp_path)
    assert mine.find("NBK7_SCHOTT").catalog == "MINE.AGF" and mine.find("NBK7_SCHOTT").nd() > 1.7
    assert mine.find("SBSL7_OHARA").catalog == "OHARA"                        # not in the user's file: the list
    mine.add_table("BK7_SCHOTT", [0.45, 0.55, 0.65], [1.6, 1.59, 1.58], "test table")
    assert isinstance(mine.find("BK7_SCHOTT"), TableGlass)
    assert mine.child().find("SBSL7_OHARA").catalog == "OHARA" and GlassLibrary(builtin=False).child().find("N-BK7") is None


def test_a_glass_of_another_maker_is_not_read_silently(tmp_path):
    """A name that only another maker's list holds, and a catalog file of another maker that the user gave."""
    lib = GlassLibrary()
    # the file names catalogs, the glass is in none of them: used, with a caution that names both
    for hints in (["SCHOTT"], ["INFRARED"], ["TESTCAT", "MISC"]):
        g = lib.find("F4", catalogs=hints)                                    # only the CDGM list has this name
        assert g.catalog == "CDGM" and "CDGM" in g.caution and ", ".join(hints) in g.caution, hints
    assert "MISC" in lib.find("N-BK7", catalogs=["MISC"]).caution
    for hints in ([], ["CDGM"], ["CDGM_2022", "SCHOTT"]):
        assert not lib.find("F4", catalogs=hints).caution, hints
    assert not lib.find("N-BK7", catalogs=["SCHOTT_2017", "MISC"]).caution
    # dated catalog words, also of the other name of the HIKARI list
    for word in ("HIKARI_2017", "NIKON_2017", "NIKON-HIKARI_201911"):
        g = lib.find("F2", catalogs=[word])
        assert g.catalog == "HIKARI" and not g.caution, word
    # a catalog file named after one maker is that maker's catalog: not searched for GLASS_OTHERMAKER
    H.save(tmp_path / "CDGM.AGF", H.agf_text({"F2": (2, H.NSF11_SELLMEIER), "F5": (2, H.NSF11_SELLMEIER),
                                              "H-K9L": (2, H.NBK7_SELLMEIER)}))
    mine = build_library(materials=tmp_path)
    for name, nd in (("F2_SCHOTT", 1.62004), ("F5_SCHOTT", 1.60342)):
        g = mine.find(name)
        assert g.builtin and g.catalog == "SCHOTT" and g.nd() == pytest.approx(nd, abs=1e-5), name
    assert mine.find("F2_CDGM").catalog == "CDGM.AGF" and mine.find("HK9L_CDGM").catalog == "CDGM.AGF"
    assert mine.find("XYZ_SCHOTT") is None and mine.find("HK9L_SCHOTT") is None
    # ... and a name that is found nowhere says that the user's file holds the glass under another maker
    assert mine.passed_over(["XYZ_SCHOTT"]) == [] and len(mine.passed_over(["XYZ_SCHOTT", "HK9L_SCHOTT"])) == 1
    line = mine.passed_over(["HK9L_SCHOTT"])[0]
    assert "CDGM.AGF" in line and "H-K9L_CDGM" in line and "HK9L_SCHOTT" in line
    with pytest.raises(MissingMaterialError) as e:
        parse_seq(H.write_seq(H.singlet(), {"N-BK7": "HK9L_SCHOTT"}), mine)
    assert e.value.names == ["HK9L_SCHOTT"] and line in e.value.searched and "H-K9L_CDGM" in str(e.value)
    # a name without a maker: the catalog order of the design file, the user's file for its own maker
    for hints in (["SCHOTT", "CDGM"], ["SCHOTT"]):                          # the list first: both sources are named
        g = mine.find("F2", catalogs=hints)
        assert g.catalog == "SCHOTT" and g.builtin, hints
        assert "CDGM.AGF" in g.caution and "F2_CDGM" in g.caution and ", ".join(hints) in g.caution, hints
    assert not builtin_catalogs()["SCHOTT"]["F2"].caution                    # the list itself is not touched
    p = H.save(tmp_path / "f2.zmx", H.write_zmx(H.singlet(), {"N-BK7": "F2"}).replace("GCAT TESTCAT MISC",
                                                                                  "GCAT SCHOTT CDGM"))
    got = read_design(p, materials=tmp_path)                                  # ... and the import warns
    assert got.materials["F2"].builtin
    assert any("CDGM.AGF" in t and "F2_CDGM" in t for t in got.notes.of("warning"))
    assert mine.find("F2", catalogs=["CDGM", "SCHOTT"]).catalog == "CDGM.AGF"
    assert not mine.find("F2", catalogs=["CDGM", "SCHOTT"]).caution and not mine.find("F2").caution
    assert mine.find("F2").catalog == "CDGM.AGF" and mine.find("H-K9L", catalogs=["SCHOTT"]).catalog == "CDGM.AGF"
    # ... unless the user also gave that maker's catalog, or the file has a name that names no maker
    H.save(tmp_path / "schott_old.agf", H.agf_text({"F4": (2, H.F2_SELLMEIER)}))
    both = build_library(materials=tmp_path)
    assert both.find("F2", catalogs=["SCHOTT", "CDGM"]).catalog == "CDGM.AGF"
    assert both.find("F4_SCHOTT").catalog == "schott_old.agf"
    assert both.find("F4", catalogs=["SCHOTT"]).catalog == "schott_old.agf"
    other = tmp_path / "other"
    other.mkdir()
    H.save(other / "MINE.AGF", H.agf_text({"F2": (2, H.NSF11_SELLMEIER)}))
    neutral = build_library(materials=other)
    assert neutral.find("F2", catalogs=["SCHOTT"]).catalog == "MINE.AGF"
    assert neutral.find("F2_SCHOTT").catalog == "MINE.AGF"
    # without the lists nothing changes: every catalog file is searched for every name
    plain = GlassLibrary(builtin=False)
    plain.add_folder(tmp_path)
    assert plain.find("F2_SCHOTT").catalog == "CDGM.AGF" and plain.find("F2", catalogs=["SCHOTT"]).catalog == "CDGM.AGF"


def test_a_missing_list_file_is_named(tmp_path, monkeypatch):
    import shutil

    from lensrestore.design import materials as MA
    for cat in ("OHARA", "HOYA"):
        shutil.copyfile(MA.BUILTIN_DIR / f"{cat}.agf", tmp_path / f"{cat}.agf")
    monkeypatch.setattr(MA, "_BUILTIN", None)                                 # put back (and read again) afterwards
    monkeypatch.setattr(MA, "BUILTIN_DIR", tmp_path)
    places = " / ".join(GlassLibrary().places())
    assert "OHARA 410종" in places
    assert "기본 유리 목록 파일이 없음: SCHOTT.agf, HIKARI.agf, CDGM.agf, SUMITA.agf" in places
    assert GlassLibrary().find("NBK7_SCHOTT") is None and GlassLibrary().find("S-BSL7").catalog == "OHARA"
    MA._BUILTIN = None
    monkeypatch.setattr(MA, "BUILTIN_DIR", tmp_path / "nothing")
    assert "기본 유리 목록 파일이 없음: SCHOTT.agf, OHARA.agf" in " / ".join(GlassLibrary().places())
    assert GlassLibrary().find("N-BK7") is None
