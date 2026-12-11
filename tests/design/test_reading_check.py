# -*- coding: utf-8 -*-
"""The reading check (does the lens, as it was read, behave like a finished design?) and the hint under a ray-trace
stop (the readings of the file that are not confirmed)."""
import json
import math

import pytest

import helpers as H
from lensrestore.design import build_library
from lensrestore.design import check as CK
from lensrestore.design import metrics as MT
from lensrestore.design.codev import parse_seq
from lensrestore.design.model import (DesignError, ImportNotes, MissingMaterialError, RayTraceError, attach_notes,
                                      reading_hint)
from lensrestore.design.zemax import parse_zmx
from test_trace_robust import dome_lens

AIRY = 1.22 * 0.55 * 2.0                                         # um: diffraction radius of the made-up sheets
INSIDE = 0.25 * math.pi * 32 * 32                                # cells of their grid inside the stop
QUICK = dict(rel_fields=(0.0, 0.7, 1.0), freqs=(20.0,), n_pupil=24, n_pupil_max=32)


def made_up_sheet(spots, fno=2.0, lost=0, cells=32, notes=None, rels=None):
    """The numbers the check looks at.  ``spots``: RMS spot of the fields in units of the diffraction radius
    (None: a field without a chief ray), the first one on the axis unless ``rels`` says otherwise; ``lost``: rays
    of the first field that are not traced."""
    rels = rels or [i / max(1, len(spots) - 1) for i in range(len(spots))]
    rows = [{"error": "이 상 높이에 닿는 주광선이 없습니다."} if s is None else
            {"rel": r, "rms_spot_um": s * AIRY, "pupil_cells": cells,
             "rays": {"not_found": 0, "blocked_untraceable": lost if i == 0 else 0}}
            for i, (r, s) in enumerate(zip(rels, spots))]
    return {"first_order": {"fno_working": fno, "fno_paraxial": 2.0}, "primary_um": 0.55, "wavelengths_um": [0.55],
            "fields": rows, "notes": notes or {}}


def level(*args, **kw):
    rc = MT.reading_check(made_up_sheet(*args, **kw))
    return rc["level"], rc["why"]


def test_the_level_follows_the_median_spot_over_the_diffraction_radius():
    rc = MT.reading_check(made_up_sheet([1.0, 2.0, 2.5, 3.0]))
    assert rc["level"] == "ok" and rc["why"] == [] and rc["airy_radius_um"] == pytest.approx(AIRY)
    assert rc["n_fields"] == 4 and rc["n_left_out"] == 0 and rc["outer_fields"] == 2
    assert rc["ratio_centre"] == pytest.approx(1.0) and rc["ratio_median"] == pytest.approx(2.25)
    assert rc["ratio_worst"] == pytest.approx(3.0) and rc["worst_rel"] == pytest.approx(1.0)
    assert level([2.3, 9.0, 11.0, 9.0]) == ("compare", ["median"])              # every radius read 2 % off
    assert level([400.0, 500.0, 600.0]) == ("suspect", ["median", "worst_field"])
    # the limits themselves are still on the good side
    assert level([MT.READING_OK_RATIO] * 3) == ("ok", [])
    assert level([MT.READING_OK_RATIO * 1.01] * 3) == ("compare", ["median"])
    assert level([MT.READING_SUSPECT_RATIO] * 3)[0] == "compare"
    assert level([MT.READING_SUSPECT_RATIO * 1.01] * 3)[0] == "suspect"


def test_one_field_far_out_of_line_asks_for_a_look_and_never_more():
    """A misreading that touches the rim of one surface shows at the outer fields only: the median stays low."""
    assert level([1.8, 2.5, 1.2, 12.7, 15.4, 4.5]) == ("compare", ["worst_field"])     # one radius read 5 % off
    assert level([1.0, 1.0, 1.0, 1.0, 5000.0]) == ("compare", ["worst_field"])
    assert level([1.0, 1.0, 1.0, 1.0, MT.READING_WORST_RATIO]) == ("ok", [])
    assert level([1.0, 1.0, 1.0, 1.0, MT.READING_WORST_RATIO * 1.01]) == ("compare", ["worst_field"])
    assert level([1.0, 1.0, 1.0, 1.0, 11.0]) == ("ok", [])                             # a soft corner is a design
    text = "\n".join(CK.format_reading_check(made_up_sheet([1.8, 2.5, 1.2, 12.7, 15.4, 4.5])))
    assert "확인이 필요합니다" in text and "가장 큰 곳 15.4배 (상대 상높이 0.800)" in text
    assert "한두 곳이 크게 흐립니다" in text and "면의 가장자리 (정규화 반지름, 높은 차수의 계수)" in text
    assert "원래 흐린 설계일 수도 있고" not in text


def test_lost_axial_rays_ask_for_a_look_and_never_more():
    assert level([1.0, 2.0], lost=7) == ("ok", [])                              # 0.9 % of the cells inside the stop
    assert level([1.0, 2.0], lost=9) == ("compare", ["axial_rays"])             # 1.1 %
    many = int(0.3 * INSIDE)
    rc = MT.reading_check(made_up_sheet([1.0, 2.0], lost=many))
    assert rc["level"] == "compare" and rc["lost_on_axis"] == pytest.approx(many / INSIDE)
    text = "\n".join(CK.format_reading_check(made_up_sheet([1.0, 2.0], lost=many)))
    assert "화면 중심으로 가는 광선의 약 30 % 를 추적하지 못했습니다" in text
    assert level([1.0, 2.0], lost=int(0.9 * INSIDE))[0] == "compare"            # never 'suspect' for lost rays
    lost_edge = made_up_sheet([1.0, 2.0], fno=math.nan)          # the marginal ray of the axis is not traced
    rc = MT.reading_check(lost_edge)
    assert rc["level"] == "compare" and rc["why"] == ["marginal_ray"] and rc["marginal_ray_lost"] and rc["fno"] == 2.0
    text = "\n".join(CK.format_reading_check(lost_edge))
    assert "확인이 필요합니다" in text and "가장자리 광선을 추적하지 못했습니다" in text
    assert "유효 반지름이 화면 중심으로 가는 광선 다발보다 작게 적힌 설계에서도" in text and "원래 흐린 설계" not in text
    # the share of a computed sheet counts, when it is there, in place of the estimate from the grid
    sheet = made_up_sheet([1.0, 2.0], lost=many)
    sheet["fields"][0]["lost_share"] = 0.0
    assert MT.reading_check(sheet)["level"] == "ok"


def test_lost_rays_off_the_axis_are_told_and_do_not_change_the_level():
    sheet = made_up_sheet([1.0, 2.0, 3.0])
    sheet["fields"][2]["lost_share"] = 0.29                     # e.g. rays outside the clear apertures at the corner
    rc = MT.reading_check(sheet)
    assert rc["level"] == "ok" and rc["lost_off_axis"] == 0.29 and rc["lost_off_axis_rel"] == 1.0
    text = "\n".join(CK.format_reading_check(sheet))
    assert "상대 상높이 1.000 에서는 광선의 약 29 % 를 추적하지 못해" in text and "남은 광선만으로 잰 값" in text
    sheet["fields"][2]["lost_share"] = 0.05
    assert "남은 광선만으로" not in "\n".join(CK.format_reading_check(sheet))


def test_fields_without_a_spot_are_counted_and_ask_for_a_look():
    sheet = made_up_sheet([1.0, 2.0, None, 2.0, None, 3.0])
    rc = MT.reading_check(sheet)
    assert rc["level"] == "compare" and rc["why"] == ["fields_left_out"] and (rc["n_fields"], rc["n_left_out"]) == (4, 2)
    text = "\n".join(CK.format_reading_check(sheet))
    assert "화각 4곳의 가운데값" in text and "화각 6곳 가운데 2곳은 점 크기를 계산하지 못해 판단에서 뺐습니다" in text
    assert "점 크기를 계산한 화각은 선명합니다" in text and "원래 흐린 설계" not in text
    sheet["fields"][1]["rms_spot_um"] = math.nan                # no ray of that field arrives
    assert MT.reading_check(sheet)["n_left_out"] == 3


def test_without_a_spot_or_an_f_number_there_is_no_verdict():
    assert level([]) == ("unknown", ["no_spot"]) and level([None, None]) == ("unknown", ["no_spot"])
    sheet = made_up_sheet([1.0, 2.0])
    sheet["first_order"] = {}
    assert MT.reading_check(sheet)["level"] == "unknown"
    assert CK.format_reading_check(sheet) == ["[판독 점검] 판단하지 못했습니다 (점 크기나 F수가 계산되지 않았습니다)."]


def test_the_centre_of_the_picture_alone_gives_no_all_clear():
    """A normalisation radius read differently hardly shows in the centre: without an outer field there is no 'ok'."""
    for spots, rels in (([1.8], None), ([1.8, 2.0], [0.0, 0.3]), ([1.8] * 6, [0.0] * 6)):
        rc = MT.reading_check(made_up_sheet(spots, rels=rels))
        assert rc["level"] == "unknown" and rc["why"] == ["centre_only"] and rc["outer_fields"] == 0
    lines = CK.format_reading_check(made_up_sheet([1.8]))
    assert lines[0].startswith("[판독 점검] 판단하지 못했습니다 (화면 중심 쪽 화각만 계산했습니다). 점 크기 (RMS)")
    assert "화면 중심 1.8배" in lines[0] and "상대 상높이 0.5 바깥의 화각을 넣어 다시 계산해 주세요" in lines[1]
    assert level([1.8, 2.0], rels=[0.0, 0.5]) == ("ok", [])
    assert level([80.0]) == ("suspect", ["median", "worst_field"])               # blur in the centre is blur
    # fields that leave the axis out: judged, and the line has no centre
    rc = MT.reading_check(made_up_sheet([2.0, 2.5, 3.0], rels=[0.3, 0.7, 1.0]))
    assert rc["level"] == "ok" and rc["ratio_centre"] is None and math.isnan(rc["lost_on_axis"])
    first = CK.format_reading_check(made_up_sheet([2.0, 2.5, 3.0], rels=[0.3, 0.7, 1.0]))[0]
    assert "화면 중심" not in first and "화각 3곳의 가운데값 2.5배" in first


def test_the_lines_say_the_verdict_and_what_it_cannot_tell():
    ok = CK.format_reading_check(made_up_sheet([1.0, 2.0, 3.0]))
    assert ok[0].startswith("[판독 점검] 크게 잘못 읽은 흔적이 없습니다.")
    assert f"회절 한계 반지름 {AIRY:.2f} um" in ok[0] and "화면 중심 1.0배" in ok[0] and "화각 3곳의 가운데값 2.0배" in ok[0]
    assert "가장 큰 곳 3.0배 (상대 상높이 1.000)" in ok[0]
    assert any("면 하나의 작은 차이" in t and "이 점검으로 가려지지 않습니다" in t for t in ok)
    soft_sheet = made_up_sheet([2.3, 9.0, 11.0], notes={"unverified": ["a", "b"]})
    soft = CK.format_reading_check(soft_sheet)
    assert soft[0].startswith("[판독 점검] 확인이 필요합니다.")
    assert any("원래 흐린 설계일 수도 있고" in t and "설계 프로그램이 계산한 값" in t for t in soft)
    assert any("항목 2건은 아래 [읽기 기록] 의 '확인 안 된 키워드' 줄에 있습니다" in t for t in soft)
    named = CK.format_reading_check(soft_sheet, records="확인표 slim.sheet.txt 의 [읽기 기록]")
    assert any("항목 2건은 확인표 slim.sheet.txt 의 [읽기 기록] 의" in t for t in named)
    bad = CK.format_reading_check(made_up_sheet([400.0, 500.0, 600.0]))
    assert bad[0].startswith("[판독 점검] 설계 파일을 잘못 읽었을 가능성이 큽니다.") and "화각 3곳의 가운데값 500배" in bad[0]
    assert any("크기가 큰 렌즈나 설계 중인 렌즈라면 나올 수 있습니다" in t for t in bad)
    assert any("뜻을 확인하지 못하고 읽은 항목이 없습니다" in t for t in bad)


def test_a_computed_sheet_carries_the_check_and_prints_it_above_the_numbers():
    sheet = MT.compute_sheet(H.perfect_lens(), MT.SheetOptions(**QUICK))       # aberration-free on the axis
    rc = sheet["reading_check"]
    airy = 1.22 * sheet["primary_um"] * sheet["first_order"]["fno_working"]
    assert rc["level"] == "ok" and rc["why"] == [] and rc["airy_radius_um"] == pytest.approx(airy)
    assert (rc["n_fields"], rc["n_left_out"], rc["outer_fields"]) == (3, 0, 2)
    assert rc["ratio_centre"] == pytest.approx(sheet["fields"][0]["rms_spot_um"] / airy, abs=1e-12) and rc["ratio_centre"] < 1e-6
    assert rc["ratio_worst"] == pytest.approx(max(r["rms_spot_um"] for r in sheet["fields"]) / airy)
    assert rc["lost_on_axis"] == 0.0 and not rc["marginal_ray_lost"] and rc["unverified_readings"] == 0
    assert [r["lost_share"] for r in sheet["fields"]] == [0.0, 0.0, 0.0] and rc["lost_off_axis"] == 0.0
    lines = CK.format_sheet(sheet)
    at = [i for i, t in enumerate(lines) if t.startswith("[판독 점검]")]
    assert len(at) == 1 and at[0] < lines.index("[기본 값]")
    before = {k: v for k, v in sheet.items() if k != "reading_check"}        # a sheet that does not carry the check
    assert CK.format_sheet(before) == lines
    saved = json.loads(json.dumps(CK._clean(sheet), ensure_ascii=False))      # the sheet as the command saves it
    assert CK.format_reading_check(saved) == CK.format_reading_check(sheet)
    # a lens that is no finished design (a plain singlet at F/5) is asked about, as a design that may simply be soft
    soft = MT.compute_sheet(H.singlet(), MT.SheetOptions(**QUICK))
    assert soft["reading_check"]["level"] == "compare" and "median" in soft["reading_check"]["why"]
    assert any("원래 흐린 설계일 수도 있고" in t for t in CK.format_reading_check(soft))


def test_a_saved_sheet_with_missing_numbers_is_still_put_into_words():
    """A sheet saved as JSON holds the text 'nan' for a number that is not one."""
    sheet = made_up_sheet([2.0, 2.5, 3.0], rels=[0.3, 0.7, 1.0])               # no axis: its lost share is not a number
    sheet["reading_check"] = MT.reading_check(sheet)
    saved = json.loads(json.dumps(CK._clean(sheet), ensure_ascii=False))
    assert saved["reading_check"]["lost_on_axis"] == "nan"
    assert CK.format_reading_check(saved) == CK.format_reading_check(sheet)
    saved["reading_check"] = {"level": "ok"}                                  # a record of another shape: judged afresh
    assert CK.format_reading_check(saved) == CK.format_reading_check(sheet)


def test_the_lost_share_counts_the_rays_of_the_stop_grid_only():
    """With the FFT method the sheet also traces bundles on another grid; their unsolved rays are not axial loss."""
    opts = dict(rel_fields=(0.0, 1.0), freqs=(20.0,), n_pupil=24, n_pupil_max=24)
    direct = MT.compute_sheet(H.singlet(), MT.SheetOptions(**opts))
    fft = MT.compute_sheet(H.singlet(), MT.SheetOptions(mtf_method="fft", **opts))
    assert [r["lost_share"] for r in fft["fields"]] == [r["lost_share"] for r in direct["fields"]] == [0.0, 0.0]
    fa = MT.analyse_field(MT.OpticalModel(H.singlet()), 0.0, 24, True, 24)
    assert fa.lost_share() == 0.0 and fa.stops and fa.bundles
    fa.stops[0].n_untraceable = 5
    fa.bundles[0].n_unsolved = 400
    cells = sum(int(((b.px ** 2 + b.py ** 2) ** 0.5 < 1.0 - 2.0 / b.n).sum()) for b in fa.stops)
    assert fa.lost_share() == pytest.approx(5 / cells) and fa.ray_report()["not_found"] == 400


def test_only_a_ray_trace_stop_gets_the_hint():
    assert reading_hint(DesignError("x")) == [] and reading_hint(ValueError("x")) == []
    assert reading_hint(MissingMaterialError(["A"], [])) == []
    plain = reading_hint(RayTraceError("x"))                     # nothing is known about the file
    assert len(plain) == 2 and plain[0].startswith("[판독 점검] 설계 파일을 설계 프로그램과 다르게 읽었을 때도 광선추적이 이렇게 멈춥니다")
    assert "항목이 없습니다" not in plain[1] and "재질, 길이 단위" in plain[1]
    e, notes = RayTraceError("x"), ImportNotes()
    attach_notes(e, notes)
    assert "이 파일에는 뜻을 확인하지 못하고 읽은 항목이 없습니다" in reading_hint(e)[1]
    notes.unverified("SPS QCN", "면 3: 계수 번호")
    notes.warning("면 5: 원형이 아닌 조리개")
    notes.info("참고일 뿐")
    lines = reading_hint(e)
    assert "항목과 주의 2건" in lines[1]
    assert lines[2:] == ["   - [확인 안 된 키워드] unverified keyword SPS QCN: 면 3: 계수 번호", "   - [주의] 면 5: 원형이 아닌 조리개"]
    for i in range(20):
        notes.unverified("K", f"줄 {i}")
    lines = reading_hint(e, limit=5)
    assert len(lines) == 2 + 5 + 1 and lines[-1] == "   - ... 외 17건"
    attach_notes(e, ImportNotes())                               # the first record stays
    assert e.reading_notes is notes


def test_a_stop_after_reading_shows_the_unconfirmed_readings_of_the_file(tmp_path, capsys):
    lens = dome_lens([0.0, 10.0, 20.0, 28.0], back_q=0.5)       # the chief ray of 28 degrees misses the dome
    H.save(tmp_path / "dome.seq", H.write_seq(lens, sps_style="numbers"))
    args = ["--pupil", "16", "--pupil-max", "16", "--fields", "0", "1", "--freqs", "20"]
    assert CK.main([str(tmp_path / "dome.seq")] + args) == 2
    err = capsys.readouterr().err
    assert "멈춤: 파일의 가장 큰 화각 (28.00도) 의 주광선이 상면에 닿지 않습니다" in err
    assert "[판독 점검] 설계 파일을 설계 프로그램과 다르게 읽었을 때도 광선추적이 이렇게 멈춥니다" in err
    assert "항목과 주의 3건" in err and "unverified keyword SPS QCN: 면 5 (LENS BACK)" in err and "C4 = 4차" in err
    # the function a program calls has the record too
    with pytest.raises(RayTraceError) as e:
        MT.compute_sheet(parse_seq(H.write_seq(lens, sps_style="numbers"), build_library()), MT.SheetOptions(**QUICK))
    assert len(e.value.reading_notes.of("unverified")) == 3
    # the same lens with fields it reaches: no stop, the sheet opens with a verdict
    H.save(tmp_path / "fine.seq", H.write_seq(dome_lens([0.0, 10.0, 20.0], back_q=0.5), sps_style="numbers"))
    assert CK.main([str(tmp_path / "fine.seq")] + args) == 0
    out = capsys.readouterr()
    assert "[판독 점검]" in out.out and "[판독 점검]" not in out.err


def test_a_stop_while_reading_carries_what_was_read_up_to_it(tmp_path, capsys):
    lens = dome_lens([28.0, 30.0], back_q=0.5)                   # no ray of the vignetted beams reaches the image
    lens.fields.vcy = [0.1, 0.2]
    with pytest.raises(RayTraceError) as e:
        parse_seq(H.write_seq(lens, sps_style="numbers", wide=True), build_library())
    assert isinstance(e.value.reading_notes, ImportNotes)
    assert any("SPS QCN" in t for t in e.value.reading_notes.of("unverified"))
    assert any("unverified keyword SPS QCN" in t for t in reading_hint(e.value))
    with pytest.raises(RayTraceError) as e:
        parse_zmx(H.write_zmx(lens), build_library())
    assert isinstance(e.value.reading_notes, ImportNotes) and len(reading_hint(e.value)) >= 3
    # the command shows it as well
    H.save(tmp_path / "cut.seq", H.write_seq(lens, sps_style="numbers", wide=True))
    assert CK.main([str(tmp_path / "cut.seq"), "--pupil", "16", "--pupil-max", "16", "--freqs", "20"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("멈춤: ") and "[판독 점검]" in err and "unverified keyword SPS QCN" in err
    # another kind of stop keeps the record as well, and gets no hint
    with pytest.raises(MissingMaterialError) as e:
        parse_seq(H.write_seq(H.singlet(), {"N-BK7": "NOSUCHGLASS"}), build_library())
    assert isinstance(e.value.reading_notes, ImportNotes) and reading_hint(e.value) == []


def test_the_blurred_field_is_looked_at_closer():
    """One field far above the others: the text says whether its rays cross a surface beyond the radius inside
    which that surface is the designed one, how large the spot is without those rays, and what stops rays in the
    lens as it was read."""
    sheet = made_up_sheet([1.0, 2.0, 2.0, 140.0])
    sheet["fields"][3]["designed_radius"] = {
        "rays": 900, "rays_beyond": 300, "share": 0.38, "rms_inside_um": 3.0 * AIRY, "rms_x_um": 100.0 * AIRY,
        "rms_y_um": 98.0 * AIRY,
        "surfaces": [{"surface": 12, "label": "면 13 (S7)", "rays": 200, "max_ratio": 1.12},
                     {"surface": 14, "label": "면 15 (S9)", "rays": 100, "max_ratio": 1.05}]}
    sheet["ray_limits"] = {"vignetting": "none", "apertures": 0, "apertures_from_vignetting": 0, "surfaces": 14,
                           "dummy_apertures": 0, "aspheres": 12, "aspheres_with_radius": 12}
    rc = MT.reading_check(sheet)
    assert rc["level"] == "compare" and rc["why"] == ["worst_field"]
    wb = rc["worst_beyond"]
    assert wb["share"] == 0.38 and wb["ratio_inside"] == pytest.approx(3.0) and wb["rays_beyond"] == 300
    assert wb["ratio_x"] == pytest.approx(100.0) and rc["ray_limits"]["surfaces"] == 14
    text = "\n".join(CK.format_reading_check(sheet))
    assert "가장 흐린 화각 (상대 상높이 1.000) 을 자세히 보면" in text and "약 38 % 가 면의 설계 반지름" in text
    assert "면 13 (S7) (반지름의 1.12배까지, 광선 200개), 면 15 (S9) (반지름의 1.05배까지, 광선 100개)" in text
    assert "설계 반지름 안으로만 지난 광선으로 잰 점 크기는 3.0배 입니다 (모든 광선으로는 140배)" in text
    # one cause among several, said as such
    assert "설계 프로그램이 막는 광선" in text and "흐린 것일 수 있습니다" in text and "정규화 반지름을 작게 읽었거나" in text
    assert "화각 방향 98.0배, 그에 수직인 방향 100배" in text
    assert "파일에 비네팅 계수가 없습니다" in text and "조리개 면을 뺀 렌즈 면 14곳 가운데 0곳입니다." in text
    assert "판단하지 못했습니다" not in text
    # every ray inside, and every asphere has a radius in the file: the blur has another cause
    sheet["fields"][3]["designed_radius"].update(rays_beyond=0, share=0.0, surfaces=[], rms_inside_um=140.0 * AIRY)
    sheet["ray_limits"].update(vignetting="converted", apertures=14, apertures_from_vignetting=9, dummy_apertures=2)
    text = "\n".join(CK.format_reading_check(sheet))
    assert "모두 면의 설계 반지름" in text and "밖의 광선 때문에 흐린 것이 아닙니다" in text and "안으로만 지난" not in text
    assert "비네팅 계수를 유효 반지름으로 바꿨습니다 (새로 정한 면 9곳)" in text
    assert "렌즈 면 14곳 가운데 14곳입니다 (그 밖에 공기 중의 더미 면 2곳에도 있습니다)." in text
    # aspheres without a radius in the file cannot be judged: no ray can be 'beyond' there, and the text says so
    # instead of clearing the rim rays
    sheet["ray_limits"].update(aspheres_with_radius=9)
    text = "\n".join(CK.format_reading_check(sheet))
    assert "자세히 보면: 비구면 12곳 가운데 3곳은 파일에 설계 반지름" in text and "판단하지 못했습니다" in text
    assert "반지름이 있는 9곳에서는 광선이 모두 그 안을 지납니다" in text and "흐린 것이 아닙니다" not in text
    sheet["ray_limits"].update(aspheres_with_radius=0)
    text = "\n".join(CK.format_reading_check(sheet))
    assert "비구면 12곳 가운데 12곳은" in text and "곳에서는 광선이 모두" not in text and "흐린 것이 아닙니다" not in text
    # a lens of spheres, or a sheet without the counts: nothing is said about designed radii
    for change in ({"aspheres": 0, "aspheres_with_radius": 0}, None):
        if change is None:
            sheet["ray_limits"].pop("aspheres"), sheet["ray_limits"].pop("aspheres_with_radius")
        else:
            sheet["ray_limits"].update(change)
        text = "\n".join(CK.format_reading_check(sheet))
        assert "자세히 보면: 그 화각의 점 크기를 방향으로 나누면" in text and "설계 반지름" not in text
    sheet["ray_limits"].update(aspheres=12, aspheres_with_radius=12)
    # a lens whose fields are all alike is not looked at closer, and a sheet without the numbers says nothing
    calm = made_up_sheet([1.0, 2.0, 2.0, 3.0])
    calm["fields"][3]["designed_radius"] = dict(sheet["fields"][3]["designed_radius"])
    assert "자세히 보면" not in "\n".join(CK.format_reading_check(calm))
    assert "자세히 보면" not in "\n".join(CK.format_reading_check(made_up_sheet([1.0, 2.0, 2.0, 140.0])))


def test_rays_beyond_the_designed_radius_are_counted_per_field():
    """A Q-type rear surface whose normalisation radius is smaller than the beam of the outer field: those rays
    pass a zone the design never used.  The sheet counts them, names the surface and gives the spot without them."""
    from lensrestore.design.materials import ModelGlass
    from lensrestore.design.model import ApertureSpec, FieldSpec, LensDesign, Surface

    def singlet(norm_radius: float) -> LensDesign:
        return LensDesign(name="q", surfaces=[
            Surface(thickness=0.1, is_stop=True, semi_diameter=0.6),
            Surface(curvature=1 / 2.5, thickness=0.8, material="P1"),
            Surface(kind="qcon", curvature=-1 / 6.0, q_coeffs=[0.01, -0.002], norm_radius=norm_radius, thickness=3.2,
                    comment="rear")],
            aperture=ApertureSpec("epd", 1.2), fields=FieldSpec("angle", [0, 0, 0], [0, 10.0, 20.0]),
            wavelengths_um=[0.55], primary_index=0, materials={"P1": ModelGlass("P1", 1.5445, 55.98)})

    opt = MT.SheetOptions(rel_fields=(0.0, 1.0), n_pupil=24, with_mtf=False)
    sheet = MT.compute_sheet(singlet(0.7), opt)
    axis, corner = (r["designed_radius"] for r in sheet["fields"])
    assert axis["rays"] > 300 and axis["rays_beyond"] == 0 and axis["share"] == 0.0 and axis["surfaces"] == []
    assert axis["rms_inside_um"] == pytest.approx(sheet["fields"][0]["rms_spot_um"], rel=1e-12)
    assert 0 < corner["rays_beyond"] < corner["rays"] and 0.0 < corner["share"] < 1.0
    assert [s["surface"] for s in corner["surfaces"]] == [2] and "rear" in corner["surfaces"][0]["label"]
    assert 1.0 < corner["surfaces"][0]["max_ratio"] < 1.4 and corner["surfaces"][0]["rays"] == corner["rays_beyond"]
    assert 0.0 < corner["rms_inside_um"] and math.hypot(corner["rms_x_um"], corner["rms_y_um"]) == pytest.approx(
        sheet["fields"][1]["rms_spot_um"], rel=1e-9)
    json.dumps(sheet["fields"][1]["designed_radius"])           # plain numbers and text
    wide = MT.compute_sheet(singlet(1.2), opt)                    # the radius beyond every ray: none is counted
    assert all(r["designed_radius"]["rays_beyond"] == 0 for r in wide["fields"])
    assert all(r["designed_radius"]["rms_inside_um"] == pytest.approx(r["rms_spot_um"], rel=1e-12) for r in wide["fields"])
    # what stops rays in this lens besides the stop: nothing
    assert sheet["ray_limits"] == {"vignetting": "none", "apertures": 0, "apertures_from_vignetting": 0, "surfaces": 2,
                                   "dummy_apertures": 0, "aspheres": 1, "aspheres_with_radius": 1}


def test_what_stops_rays_is_counted_on_lens_surfaces_and_an_asphere_without_a_radius_is_not_cleared():
    """Dummy planes with an aperture are no lens surfaces; a stop on a lens surface is left out of both counts.  A
    polynomial asphere without a semi-diameter in the file has no radius to judge by: the sheet does not say that
    its rim rays are not the cause of a blur."""
    import dataclasses
    from lensrestore.design.model import Surface
    from lensrestore.design.trace import OpticalModel
    lens = H.triplet_stop_inside()
    lens.surfaces = [Surface(thickness=0.5, semi_diameter=9.0, clip=True), Surface(thickness=0.0, semi_diameter=9.0, clip=True)] + lens.surfaces
    rl = MT.ray_limits(lens, OpticalModel(lens))
    assert (rl["surfaces"], rl["apertures"], rl["dummy_apertures"]) == (6, 6, 2) and (rl["aspheres"], rl["aspheres_with_radius"]) == (0, 0)
    on = H.triplet_stop_inside()
    sf = on.surfaces
    on.surfaces = [sf[0], dataclasses.replace(sf[1], is_stop=True, clip=False, semi_diameter=5.0), sf[2],
                   dataclasses.replace(sf[3], thickness=sf[3].thickness + sf[4].thickness), sf[5], sf[6]]
    rl = MT.ray_limits(on)
    assert (rl["surfaces"], rl["apertures"], rl["dummy_apertures"]) == (5, 5, 0) and "aspheres" not in rl
    # the last surface with a rim term and no semi-diameter: strongly blurred far out, and no radius to judge by
    rim = H.triplet_stop_inside()
    rim.surfaces[6] = dataclasses.replace(rim.surfaces[6], kind="even_asphere", terms={8: 2.0e-7}, semi_diameter=None, clip=False)
    model = OpticalModel(rim)
    assert model.asphere_radii() == (1, 0) and not math.isfinite(model._r_file[6]) and math.isfinite(model._r_design[6])
    sheet = MT.compute_sheet(rim, MT.SheetOptions(field_angles_deg=[0.0, 5.0, 10.0, 14.0, 22.0, 27.5], with_mtf=False, n_pupil=32))
    rc = sheet["reading_check"]
    assert "worst_field" in rc["why"] and rc["worst_beyond"]["rays_beyond"] == 0
    assert (rc["ray_limits"]["aspheres"], rc["ray_limits"]["aspheres_with_radius"]) == (1, 0)
    text = "\n".join(CK.format_reading_check(sheet))
    assert "비구면 1곳 가운데 1곳은 파일에 설계 반지름" in text and "판단하지 못했습니다" in text
    assert "흐린 것이 아닙니다" not in text and "렌즈 면 6곳 가운데 5곳" in text
    # with a semi-diameter in the file the same surface has a radius, and the rays beyond it are counted
    rim.surfaces[6] = dataclasses.replace(rim.surfaces[6], semi_diameter=5.0)
    assert OpticalModel(rim).asphere_radii() == (1, 1)


def test_the_stop_radius_of_the_file_is_shown_when_it_is_not_used():
    """A file that gives the beam in front of the lens and a semi-diameter on the stop surface: the stop is sized by
    the beam, and the sheet shows the number of the file beside it.  The exit pupil diameter stays paraxial."""
    from lensrestore.design.trace import OpticalModel
    lens = H.triplet_stop_inside()                                 # EPD 10 and 3.6 mm on the stop surface
    model = OpticalModel(lens)
    fo = MT.first_order(model)
    assert fo["stop_sized_by"] == "real marginal ray" and fo["stop_radius_file_mm"] == 3.6
    assert fo["stop_radius_mm"] == pytest.approx(3.9943, abs=2e-4)
    assert fo["xp_diameter_mm"] == pytest.approx(2.0 * fo["stop_radius_paraxial_mm"] * abs(model.xp_mag), rel=1e-12)
    assert fo["xp_diameter_mm"] < 2.0 * fo["stop_radius_mm"] * abs(model.xp_mag) * 0.995
    sheet = MT.compute_sheet(lens, MT.SheetOptions(rel_fields=(0.0, 1.0), n_pupil=16, with_mtf=False))
    text = "\n".join(CK.format_sheet(sheet))
    assert "설계 파일의 조리개 면에는 반지름 3.60000 mm 가 적혀 있습니다 (이 프로그램이 정한 값보다 -9.87 %)" in text
    assert "근축 F수와 동공 지름은 파일이 준 광선 다발 (입사동공 지름이나 F수) 그대로" in text
    # the number of the file agrees with the stop of this program: one short line says so
    import dataclasses
    same = H.triplet_stop_inside()
    same.surfaces[model.stop] = dataclasses.replace(same.surfaces[model.stop], semi_diameter=round(model.r_stop, 5))
    agree = "\n".join(CK.format_sheet(MT.compute_sheet(same, MT.SheetOptions(rel_fields=(0.0, 1.0), n_pupil=16, with_mtf=False))))
    assert "는 이 프로그램이 정한 조리개 반지름과 같습니다 (차이 " in agree
    assert "가 적혀 있습니다 (이 프로그램이 정한 값보다" not in agree
    # a file whose stop surface defines the beam: that number is the stop, and there is nothing to show beside it
    from lensrestore.design import export as EX
    back = EX.lens_from_renderer_doc(EX.to_renderer_doc(lens)[0])
    assert "stop_radius_file_mm" not in MT.first_order(OpticalModel(back))


def test_the_names_of_the_unverified_keywords_are_counted():
    notes = {"unverified": ["unverified keyword SPS QCN: 면 3 ..."] * 3 + ["unverified keyword GLB: 면 9 ...", "다른 줄"]}
    sheet = made_up_sheet([8.0, 9.0, 9.5], notes=notes)
    rc = MT.reading_check(sheet)
    assert rc["unverified_readings"] == 5 and rc["unverified_keywords"] == [["SPS QCN", 3], ["?", 1], ["GLB", 1]]
    text = "\n".join(CK.format_reading_check(sheet))
    assert "읽은 항목 5건 (SPS QCN 3건, GLB 1건) 은 아래 [읽기 기록] 의 '확인 안 된 키워드' 줄에 있습니다." in text
    plain = "\n".join(CK.format_reading_check(made_up_sheet([8.0, 9.0, 9.5], notes={"unverified": ["다른 줄"]})))
    assert "읽은 항목 1건은 아래 [읽기 기록]" in plain


def test_the_sheet_says_how_the_stop_was_sized():
    opt = MT.SheetOptions(rel_fields=(0.0, 1.0), n_pupil=16, with_mtf=False)
    inside = MT.compute_sheet(H.triplet_stop_inside(), opt)
    fo = inside["first_order"]
    assert fo["stop_sized_by"] == "real marginal ray" and fo["stop_radius_mm"] > fo["stop_radius_paraxial_mm"] * 1.005
    assert fo["epd_mm"] == pytest.approx(10.0, rel=1e-12) and fo["fno_paraxial"] == pytest.approx(fo["efl_mm"] / 10.0, rel=1e-12)
    assert fo["fno_working"] < fo["fno_paraxial_working"] if "fno_paraxial_working" in fo else True
    text = "\n".join(CK.format_sheet(inside))
    assert "실제 광선이 조리개 면에서 닿는 높이로 정했습니다" in text and "근축 계산으로는" in text
    front = MT.compute_sheet(H.singlet(), opt)
    assert front["first_order"]["stop_sized_by"] == "paraxial ray"
    assert "조리개 반지름:" not in "\n".join(CK.format_sheet(front))
    given = H.perfect_lens()                                      # the file gives the size of the stop itself
    sheet = MT.compute_sheet(given, MT.SheetOptions(rel_fields=(0.0,), n_pupil=16, with_mtf=False))
    assert sheet["first_order"]["stop_sized_by"] == "file"
    assert "설계 파일의 조리개 면 반지름을 그대로 썼습니다" in "\n".join(CK.format_sheet(sheet))
