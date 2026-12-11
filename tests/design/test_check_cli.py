# -*- coding: utf-8 -*-
"""The design check command: printed sheet, comparison with reference numbers, exit codes, saved files."""
import json

import pytest
import yaml

import helpers as H
from lensrestore.design import check as CK
from lensrestore.design.metrics import SheetOptions, compute_sheet
from test_export import front_stop_lens

BASE = ["--pupil", "24", "--pupil-max", "32", "--fields", "0", "0.7", "1", "--freqs", "40", "80"]
OPT = dict(rel_fields=(0.0, 0.7, 1.0), freqs=(40.0, 80.0), n_pupil=24, n_pupil_max=32)


@pytest.fixture
def files(tmp_path):
    lens = front_stop_lens()
    H.save(tmp_path / "TESTCAT.AGF", H.agf_text({"N-BK7": (2, H.NBK7_SELLMEIER)}))
    poly = lens.materials["POLY1"]
    (tmp_path / "plastics.csv").write_text("name, wavelength_um, n\n" + "\n".join(
        f"POLY1, {w}, {n}" for w, n in zip(poly.wl_um, poly.index)) + "\n", encoding="utf-8")
    H.save(tmp_path / "lens.zmx", H.write_zmx(lens, {"N-BK7": "N-BK7", "POLY1": "POLY1"}), "utf-16")
    return tmp_path, lens


def run(tmp_path, *extra):
    return CK.main([str(tmp_path / "lens.zmx"), "--materials", str(tmp_path), "--glass-csv", str(tmp_path / "plastics.csv"),
                    *BASE, *extra])


def test_sheet_is_printed_in_plain_korean_and_saved(files, capsys):
    tmp_path, lens = files
    assert run(tmp_path, "--out", str(tmp_path / "sheet.json"), "--focus-shifts", "0.01",
               "--export-neutral", str(tmp_path / "neutral.yaml"), "--export-renderer", str(tmp_path / "renderer.yaml")) == 0
    out = capsys.readouterr().out
    for label in ("초점거리 (EFL)", "유효 F수", "렌즈 길이 (첫 렌즈면 ~ 상면, TTL)", "왜곡 (%)", "주변 광량비 (RI)",
                  "주광선 각도 (CRA, 도)", "[회절 MTF]", "40 lp/mm T", "[초점 이동별 MTF]", "[읽기 기록]", "왜곡 기준",
                  "재질 N-BK7", "카탈로그 TESTCAT.AGF", "굴절률 표", "[렌더러 형식으로 내보내기]"):
        assert label in out, label
    doc = json.loads((tmp_path / "sheet.json").read_text(encoding="utf-8"))
    sheet = doc["sheet"]
    assert len(sheet["fields"]) == 3 and set(sheet["fields"][1]["mtf"]) == {"40", "80"}
    assert sheet["first_order"]["object_distance_mm"] == "inf"                # JSON-safe
    assert sheet["notes"]["info"] and sheet["source"] == {"format": "zmx", "file": "lens.zmx"}
    assert yaml.safe_load((tmp_path / "neutral.yaml").read_text(encoding="utf-8"))["format"].startswith("lensrestore-design")
    assert yaml.safe_load((tmp_path / "renderer.yaml").read_text(encoding="utf-8"))["surfaces"][0]["is_stop"] is True
    # the command computes what the library computes
    direct = compute_sheet(lens, SheetOptions(**OPT))
    assert sheet["first_order"]["efl_mm"] == pytest.approx(direct["first_order"]["efl_mm"], rel=1e-9)
    assert sheet["fields"][2]["ri"] == pytest.approx(direct["fields"][2]["ri"], abs=1e-9)


def reference_from(sheet: dict) -> dict:
    fo = sheet["first_order"]
    ref = {"program": "test numbers", "efl_mm": fo["efl_mm"], "fno": fo["fno_paraxial"], "working_fno": fo["fno_working"],
           "total_track_mm": fo["total_track_mm"], "lens_track_mm": fo["lens_track_mm"], "bfl_mm": fo["bfl_mm"],
           "image_height_mm": fo["image_height_mm"], "half_field_deg": fo["half_field_deg"], "epd_mm": fo["epd_mm"],
           "fields": []}
    for row in sheet["fields"][1:]:
        ref["fields"].append({"rel": row["rel"], "angle_deg": row["field_deg"], "image_height_mm": row["image_height_mm"],
                              "distortion_pct": row["distortion_pct"], "ri": row["ri"], "cra_deg": row["cra_deg"],
                              "lateral_colour_um": row["lateral_colour_um"],
                              "mtf": {40: row["mtf"]["40"], 80: {"t": row["mtf"]["80"][0], "s": row["mtf"]["80"][1]}}})
    return ref


def test_comparison_with_reference_numbers(files, capsys):
    tmp_path, lens = files
    sheet = compute_sheet(lens, SheetOptions(**OPT))
    ref = reference_from(sheet)
    (tmp_path / "ref.yaml").write_text(yaml.safe_dump(ref, sort_keys=False), encoding="utf-8")
    assert run(tmp_path, "--reference", str(tmp_path / "ref.yaml"), "--out", str(tmp_path / "s.json")) == 0
    out = capsys.readouterr().out
    assert "[설계 프로그램 값과 비교]" in out and "불일치" not in out and "일치: 초점거리 (EFL)" in out
    lines = out.splitlines()                                 # one summary line after the reading check, the table at the end
    head = lines.index("[설계 프로그램 값] ref.yaml 의 값 29개가 모두 일치합니다 (허용 오차 안).")
    assert head < lines.index("[기본 값]") < next(i for i, t in enumerate(lines) if t.startswith("[설계 프로그램 값과 비교]"))
    cmp = json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["comparison"]
    assert cmp["all_ok"] and len(cmp["items"]) == 9 + 2 * 10                   # every number of the file has a verdict
    assert max(abs(i["difference"]) for i in cmp["items"]) < 1e-6
    # numbers that are off: each beyond its default tolerance
    bad = reference_from(sheet)
    bad["efl_mm"] *= 1.002                       # 0.2 % (tolerance 0.1 %)
    bad["fno"] *= 0.99                           # 1 % (0.5 %)
    bad["lens_track_mm"] += 0.02                 # 0.02 mm (0.01 mm)
    bad["fields"][1]["distortion_pct"] += 0.15   # 0.15 points (0.1)
    bad["fields"][1]["ri"] -= 0.03               # 3 points (1) - further than the other two computations
    bad["fields"][1]["cra_deg"] += 0.3           # 0.3 deg (0.2)
    bad["fields"][0]["mtf"][40] = [bad["fields"][0]["mtf"][40][0] + 0.03, bad["fields"][0]["mtf"][40][1]]   # 0.03 (0.02)
    (tmp_path / "bad.yaml").write_text(yaml.safe_dump(bad, sort_keys=False), encoding="utf-8")
    assert run(tmp_path, "--reference", str(tmp_path / "bad.yaml")) == 1
    out = capsys.readouterr().out
    wrong = [line for line in out.splitlines() if line.startswith("불일치:")]
    assert len(wrong) == 7, wrong
    assert "[설계 프로그램 값] bad.yaml 의 값 29개 가운데 7개가 허용 오차 밖입니다." in out
    assert "  초점거리 (EFL): 설계 프로그램 " in out and "(차이 -0.1996 %, 허용 0.1 %)" in out
    assert "  그 밖에 1개와 항목별 표: 아래 [설계 프로그램 값과 비교]" in out          # six are named, the seventh is counted
    for word in ("초점거리 (EFL)", "F수 (근축)", "렌즈 길이", "왜곡", "주변 광량비", "주광선 각도", "MTF T 40"):
        assert any(word in line for line in wrong), word
    assert "전체: 29개 가운데 22개 일치" in out
    # wider tolerances in the file accept them again
    bad["tolerances"] = {"efl_pct": 0.5, "fno_pct": 2.0, "track_mm": 0.05, "distortion_pp": 0.3, "ri_pp": 5.0,
                         "cra_deg": 0.5, "mtf": 0.05}
    (tmp_path / "wide.yaml").write_text(yaml.safe_dump(bad, sort_keys=False), encoding="utf-8")
    assert run(tmp_path, "--reference", str(tmp_path / "wide.yaml")) == 0
    capsys.readouterr()
    assert CK.DEFAULT_TOLERANCES["efl_pct"] == 0.1 and CK.DEFAULT_TOLERANCES["fno_pct"] == 0.5
    assert CK.DEFAULT_TOLERANCES["track_mm"] == 0.01 and CK.DEFAULT_TOLERANCES["distortion_pp"] == 0.1
    assert CK.DEFAULT_TOLERANCES["ri_pp"] == 1.0 and CK.DEFAULT_TOLERANCES["cra_deg"] == 0.2
    assert CK.DEFAULT_TOLERANCES["mtf"] == 0.02


@pytest.mark.parametrize("text, word", [
    ("eff_mm: 3.0\n", "eff_mm"),                                                  # a misspelled name is not skipped
    ("efl_mm: 3.0 mm\n", "efl_mm"),                                               # a unit after the number
    ("distortion_reference: EFL\n", "distortion_reference"),
    ("fields:\n  - rel: 0.5\n    distortion: -1.0\n", "distortion"),
    ("fields:\n  - rel: 0.5\n    mtf: {40: [0.5, high]}\n", "40 lp/mm"),
    ("fields:\n  - rel: 0.5\n    ri: \"45 %\"\n", "ri"),                           # a unit inside quotes
    ("efl_mm: 3.0\n  fno: 2.0\n", "줄"),                                         # broken indentation
    ("tolerances: {efl: 0.5}\n", "tolerances"),                                    # a tolerance name the comparison does not know
])
def test_a_reference_file_with_a_wrong_name_or_value_stops_before_the_long_part(files, capsys, text, word):
    tmp_path, _ = files
    (tmp_path / "ref.yaml").write_text(text, encoding="utf-8")
    assert run(tmp_path, "--reference", str(tmp_path / "ref.yaml")) == 2
    err = capsys.readouterr().err
    assert "멈춤" in err and word in err


def test_numbers_written_as_text_empty_values_and_a_windows_code_page(files, capsys):
    tmp_path, _ = files
    text = "# 한글 설명\nprogram: 예\nefl_mm: '5e-2'\nfno:\nfields:\n  - rel: 0.7\n    ri:\n    mtf: {'40': {t: 0.5}}\n"
    (tmp_path / "ref.yaml").write_bytes(text.encode("cp949"))
    assert run(tmp_path, "--reference", str(tmp_path / "ref.yaml")) == 1      # read and compared (the numbers are off on purpose)
    out = capsys.readouterr().out
    assert "불일치: 초점거리 (EFL)" in out and "전체: 2개 가운데" in out          # empty fno and ri count as not given
    assert "[설계 프로그램 값과 비교]  (예)" in out                                  # the Korean code page is read as such


def test_errors_stop_with_a_clear_message(files, capsys):
    tmp_path, lens = files
    text = (tmp_path / "lens.zmx").read_bytes().decode("utf-16")
    H.save(tmp_path / "mirror.zmx", text.replace("GLAS N-BK7 0 0", "GLAS MIRROR 0 0"), "utf-16")
    assert CK.main([str(tmp_path / "mirror.zmx"), "--materials", str(tmp_path), *BASE]) == 2
    err = capsys.readouterr().err
    assert "멈춤" in err and "거울" in err and "면 4" in err
    assert CK.main([str(tmp_path / "lens.zmx"), *BASE]) == 2                    # no materials given
    err = capsys.readouterr().err
    assert "재질을 찾지 못했습니다" in err and "POLY1" in err and "기본 유리 목록" in err
    assert "N-BK7" not in err                                                  # a standard glass: found in the lists
    (tmp_path / "ref.yaml").write_text("efl_mm: 3.0\ntolerances: {efl: 1}\n", encoding="utf-8")
    assert run(tmp_path, "--reference", str(tmp_path / "ref.yaml")) == 2
    assert "tolerances" in capsys.readouterr().err
    assert CK.main([str(tmp_path / "missing.zmx")]) == 2
    capsys.readouterr()
    # a lens that does not fit the renderer format: the sheet is still printed, the export explains why not
    lens2 = H.triplet_stop_inside()
    lens2.object_distance = 3000.0
    H.save(tmp_path / "t.seq", H.write_seq(lens2))
    assert CK.main([str(tmp_path / "t.seq"), "--pupil", "16", "--no-mtf", "--fields", "0", "1",
                    "--export-renderer", str(tmp_path / "no.yaml")]) == 0
    out = capsys.readouterr().out
    assert "내보낼 수 없습니다" in out and "물체가 무한대가 아닙니다" in out and not (tmp_path / "no.yaml").exists()
    assert "[회절 MTF]" not in out
    # the stop inside the lens, in the wide-angle mode (rays aimed at the stop): the file is written with a plane in
    # front where the rays start, and the sheet says how the stop was sized
    H.save(tmp_path / "in.seq", H.write_seq(H.triplet_stop_inside(), wide=True))
    assert CK.main([str(tmp_path / "in.seq"), "--pupil", "16", "--no-mtf", "--fields", "0", "1",
                    "--export-renderer", str(tmp_path / "in.yaml")]) == 0
    out = capsys.readouterr().out
    assert "내보낼 수 없습니다" not in out and "조리개가 맨 앞 면이 아니라" in out and "출발점을 찾아 맞춥니다" in out
    assert "실제 광선이 조리개 면에서 닿는 높이로 정했습니다" in out
    doc = yaml.safe_load((tmp_path / "in.yaml").read_text(encoding="utf-8"))
    assert doc["surfaces"][0]["role"] == "launch" and [s.get("is_stop", False) for s in doc["surfaces"]].index(True) == 5
    assert set(doc["aperture"]) == {"stop_diameter_mm", "entrance_pupil_diameter_mm"} and "pupil" not in doc
    # without WID the design program's own frame: the entrance pupil around the chief ray, written as the pupil block
    H.save(tmp_path / "ep.seq", H.write_seq(H.triplet_stop_inside()))
    assert CK.main([str(tmp_path / "ep.seq"), "--pupil", "16", "--no-mtf", "--fields", "0", "1",
                    "--export-renderer", str(tmp_path / "ep.yaml")]) == 0
    out = capsys.readouterr().out
    assert "내보낼 수 없습니다" not in out and "조리개가 맨 앞 면이 아니라" in out and "출발점을 찾아 맞춥니다" not in out
    assert "입사동공을 주광선 둘레에 놓고" in out
    doc = yaml.safe_load((tmp_path / "ep.yaml").read_text(encoding="utf-8"))
    assert doc["surfaces"][0]["role"] == "launch" and doc["pupil"]["frame"] == "entrance_pupil"
    assert doc["pupil"]["chief"]["surface"] == "stop" and doc["ray_aiming"] == "entrance pupil (no aiming)"


def test_rows_left_blank_are_not_traced(files):
    """a row of the reference file with nothing to compare (the template's rows before they are filled, also an mtf whose
    T and S are left empty) is skipped: here a field the lens cannot reach would be named as not compared if it were traced"""
    _, lens = files
    rows = [{"rel": 5.0}, {"rel": 0.5, "mtf": {40: None}}, {"rel": 5.0, "mtf": {40: [None, None]}},
            {"rel": 5.0, "mtf": {40: {"t": None, "s": None}}}]
    cmp = CK.compare(lens, CK.check_reference({"fields": rows}), n_pupil=24)
    assert cmp["items"] == [] and cmp["not_compared"] == [] and cmp["all_ok"]
    assert CK.format_comparison_summary(cmp, "x.yaml") == [
        "[설계 프로그램 값] x.yaml 에 적힌 값이 없어 비교하지 않았습니다. 설계 프로그램이 계산한 값을 적으면 비교합니다."]


def test_a_row_the_lens_does_not_reach_is_named_and_the_rest_is_compared(files):
    """a field row the trace cannot reach (likely when the file was read differently from the design program) is named by
    its row and place; the other values are compared all the same, and the verdict is not 'all agree'"""
    _, lens = files
    cra = compute_sheet(lens, SheetOptions(rel_fields=(0.0, 0.5), n_pupil=24, with_mtf=False))["fields"][1]["cra_deg"]
    ref = CK.check_reference({"fields": [{"rel": 5.0, "distortion_pct": 1.0}, {"rel": 0.5, "cra_deg": cra},
                                         {"angle_deg": 89.0, "cra_deg": 1.0}]})
    cmp = CK.compare(lens, ref, n_pupil=24)
    assert [(i["name"], i["ok"]) for i in cmp["items"]] == [("주광선 각도 (CRA) @ 상대 상높이 0.500", True)]
    assert cmp["not_compared"][0] == "fields 1번째 줄 (rel 5): 이 상 높이에 닿는 주광선이 없습니다."
    assert len(cmp["not_compared"]) == 2 and cmp["not_compared"][1].startswith("fields 3번째 줄 (angle_deg 89): ")
    assert not cmp["all_ok"]
    said = CK.format_comparison_summary(cmp, "x.yaml")
    assert said[0].startswith("[설계 프로그램 값] x.yaml 의 값 1개는 모두 일치하지만 (허용 오차 안), 비교하지 못한 화각 줄이 2개 있습니다.")
    assert said[1] == "  비교하지 못함: fields 1번째 줄 (rel 5): 이 상 높이에 닿는 주광선이 없습니다."
    table = CK.format_comparison(cmp)
    assert "비교하지 못함: fields 1번째 줄 (rel 5): 이 상 높이에 닿는 주광선이 없습니다." in table
    assert table[-1] == "전체: 1개 가운데 1개 일치, 비교하지 못한 화각 줄 2개 - 불일치 항목과 비교하지 못한 줄을 확인해 주세요."
    # a lens whose object is at a finite distance: a field given as an angle can be neither placed nor compared
    near = H.triplet_stop_inside()
    near.object_distance = 3000.0
    cmp = CK.compare(near, CK.check_reference({"fields": [{"angle_deg": 5.0, "cra_deg": 1.0}, {"rel": 0.5, "angle_deg": 5.0}]}),
                     n_pupil=16)
    assert cmp["items"] == [] and cmp["not_compared"] == [
        "fields 1번째 줄 (angle_deg 5): angle_deg 는 물체가 무한대인 설계에서만 쓸 수 있습니다 (이 설계는 물체가 유한 거리입니다).",
        "fields 2번째 줄 (rel 0.5): angle_deg 는 물체가 무한대인 설계에서만 비교합니다 (이 설계는 물체가 유한 거리입니다)."]
    assert CK.format_comparison_summary(cmp, "x.yaml")[0].startswith("[설계 프로그램 값] x.yaml 의 화각 줄을 하나도 비교하지 못했습니다.")


def test_a_values_file_that_is_empty_json_odd_typed_or_in_the_korean_code_page_is_read(tmp_path):
    """an empty or comment-only file holds no values (no stop), a .json file is read as JSON (tabs allowed), the free text of
    program stays text, a file a Korean Windows editor saved keeps its letters, and a row with values but no place stops"""
    p = tmp_path / "ref.yaml"
    for text in ("", "# 나중에 채움\n", "\n\n"):
        p.write_text(text, encoding="utf-8")
        assert CK.load_reference(p) == {}
    j = tmp_path / "ref.json"
    j.write_text('{\n\t"program": "x",\n\t"efl_mm": 5.0\n}\n', encoding="utf-8")
    assert CK.load_reference(j) == {"program": "x", "efl_mm": 5.0}
    j.write_text('{"efl_mm": 5.0,,}', encoding="utf-8")
    with pytest.raises(CK.DesignError, match="JSON"):
        CK.load_reference(j)
    p.write_text("program: !!binary aGVsbG8=\n", encoding="utf-8")         # read as bytes (a date would be read as a date)
    assert CK.load_reference(p)["program"] == "b'hello'"
    assert json.loads(json.dumps(CK._clean({"b": b"x"}))) == {"b": "b'x'"}
    p.write_bytes("# 갂 설명\nprogram: 갂 렌즈\nefl_mm: 5.0\n".encode("cp949"))
    assert CK.load_reference(p) == {"program": "갂 렌즈", "efl_mm": 5.0}
    p.write_text("fields:\n  - distortion_pct: 1.0\n", encoding="utf-8")
    with pytest.raises(CK.DesignError, match="1번째 항목에 값은 있지만 화각 위치"):
        CK.load_reference(p)
