# -*- coding: utf-8 -*-
"""The table 'design against learned' (compare.md of the learn stage) shows the field angle of both sides: the most direct check
that the learned lens map is the designed one.  The focal length (slope at the very centre) can differ by a few tenths of a percent
when the centre of light and the chief ray part near the centre, and then the distortion entries away from the very centre move
with it; the angles do not."""
from lensrestore import performance as PF


def _cmp(design_deg, learned_deg):
    return {"lens": "x", "focal_length_image_plane_mm": {"design": 5.0000, "learned": 5.0200}, "sensor_half_diagonal_mm": 4.0,
            "frequencies_lp_mm": ["60"],
            "rows": [{"image_height_mm": 1.2500, "field_deg": {"design": design_deg, "learned": learned_deg},
                      "distortion_pct": {"design": 2.10, "learned": 1.70}, "relative_illumination_pct": {"design": 80.0, "learned": 80.1},
                      "mtf": {"60": {"T": {"design": 0.700, "learned": 0.720}, "S": {"design": 0.650, "learned": 0.660}}}}]}


def test_the_table_shows_the_field_angle_of_both_sides():
    text = PF.compare_markdown(_cmp(12.345, 12.3412))
    head = next(line for line in text.splitlines() if line.startswith("| 상 높이"))
    row = next(line for line in text.splitlines() if line.startswith("| 1.250"))
    assert "화각 (도) 설계 / 학습" in head
    assert "12.345 / 12.341" in row
    assert head.count("|") == row.count("|")
    assert "0.03 도" in text and "0.1 도" in text
    assert "0.01 도 = 화면 가운데에서 상 높이 약 0.9 um" in text           # from the design focal length (5 mm here)


def test_a_row_without_angles_still_prints():
    c = _cmp(None, 12.3412)
    del c["rows"][0]["field_deg"]["design"]
    row = next(line for line in PF.compare_markdown(c).splitlines() if line.startswith("| 1.250"))
    assert "- / 12.341" in row


def test_no_rows_no_table():
    assert PF.compare_markdown(None) == ""


def test_without_a_design_focal_length_the_angle_note_names_no_height():
    c = _cmp(12.345, 12.3412)
    c["focal_length_image_plane_mm"]["design"] = None
    text = PF.compare_markdown(c)
    assert "0.01 도 =" not in text and "화각은 그 상 높이에 닿는 빛의 화각입니다" in text
