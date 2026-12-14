# -*- coding: utf-8 -*-
"""What the chart recognition says when it cannot be sure, and the form of its result files.
Run:  python -m pytest tests/test_chartfind_flags.py -q"""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from lensrestore.chartfind import core as CF  # noqa: E402
from lensrestore.chartfind import report as RP  # noqa: E402
from lensrestore.chartfind.__main__ import bin_image, unique_names  # noqa: E402
from test_chartfind import dot_lattice_layout, marks_layout, render  # noqa: E402


def test_pictures_are_averaged_in_blocks_for_the_recognition():
    a = np.arange(9 * 10, dtype=np.float32).reshape(9, 10)
    b = bin_image(a, 4)                                           # the rows and columns beyond a multiple of 4 are dropped
    assert b.shape == (2, 2) and b[0, 0] == a[:4, :4].mean() and b[1, 1] == a[4:8, 4:8].mean()
    c = bin_image(np.stack([a, 2 * a, 3 * a], -1), 2)
    assert c.shape == (4, 5, 3) and np.allclose(c[..., 1], 2 * c[..., 0])
    assert bin_image(a, 1).shape == a.shape
    with pytest.raises(SystemExit):
        bin_image(a, 20)


def test_a_missing_picture_or_chart_file_is_named(tmp_path):
    from lensrestore.chartfind.__main__ import main
    with pytest.raises(SystemExit) as e:
        main([str(tmp_path / "none.png")])
    assert "none.png" in str(e.value)
    np.save(tmp_path / "p.npy", np.zeros((8, 8), np.float32))
    with pytest.raises(SystemExit) as e:
        main([str(tmp_path / "p.npy"), "--charts", str(tmp_path / "no_chart.json")])
    assert "no_chart.json" in str(e.value)


def test_two_charts_that_look_the_same_on_the_picture_are_flagged():
    lay = marks_layout()
    twin = dict(lay, chart_id="marks_twin")                       # another chart file with exactly the same visible marks
    img, flat = render(lay)
    r = CF.find_chart(img, [CF.Layout(lay), CF.Layout(twin)], flat=flat)
    q = r["quality"]
    assert q["ambiguous_chart"] and set([r["chart_id"]] + q["charts_alike"]) == {"marks", "marks_twin"}
    assert "구별되지 않습니다" in RP.summary_line("p", r)
    r = CF.find_chart(img, [CF.Layout(lay), CF.Layout(dot_lattice_layout())], flat=flat)
    assert r["chart_id"] == "marks" and not r["quality"]["ambiguous_chart"] and r["quality"]["charts_alike"] == []
    assert not r["quality"]["low_match"] and "주의" not in RP.summary_line("p", r)


def test_a_lattice_chart_a_quarter_turn_round_is_flagged_unless_turns_are_searched():
    lay = dot_lattice_layout()
    img, flat = render(lay, roll_deg=90.0)
    r = CF.find_chart(img, [CF.Layout(lay)], flat=flat)          # default search: no quarter turns
    assert r["chart_id"] is None or r["quality"]["low_match"]    # never a confident wrong numbering
    if r["chart_id"] is not None:
        assert "--any-turn" in RP.summary_line("p", r)
    r = CF.find_chart(img, [CF.Layout(lay)], flat=flat, quarter_turns=(0, 1, 2, 3))
    assert r["chart_id"] == "dots" and abs(abs(r["model"]["roll_deg"]) - 90.0) < 0.5 and not r["quality"]["low_match"]


def test_the_result_file_is_strict_json(tmp_path):
    lay = marks_layout()
    img, flat = render(lay)
    r = CF.find_chart(img, [CF.Layout(lay)], flat=flat)
    r["targets"][0]["residual_px"] = float("nan")               # whatever the recognition leaves undefined must not reach the file
    r["quality"]["max_px"] = np.float64("inf")
    RP.save(r, tmp_path / "shot")

    def refuse(token):
        raise AssertionError("not strict JSON: %s" % token)
    doc = json.loads((tmp_path / "shot.chart.json").read_text(encoding="utf-8"), parse_constant=refuse)
    assert doc["targets"][0]["residual_px"] is None and doc["quality"]["max_px"] is None


def test_pictures_with_the_same_file_name_keep_apart(tmp_path):
    a, b, c = tmp_path / "dots" / "infocus" / "preview.npy", tmp_path / "edges" / "infocus" / "preview.npy", tmp_path / "edges" / "flat.npy"
    names = unique_names([str(a), str(b), str(c)])
    assert len(set(names.values())) == 3
    assert names[str(a)].endswith("dots__infocus__preview") and names[str(b)].endswith("edges__infocus__preview")
    assert unique_names([str(c)]) == {str(c): "flat"}
    with pytest.raises(SystemExit):
        unique_names([str(a), str(a)])


def test_pictures_that_differ_only_in_the_ending_keep_apart_and_names_stay_plain(tmp_path):
    a, b = tmp_path / "shots" / "shot.png", tmp_path / "shots" / "shot.npy"
    names = unique_names([str(a), str(b)])
    assert names == {str(a): "shot_png", str(b): "shot_npy"}
    for n in unique_names([str(a), str(tmp_path / "other" / "shot.png")]).values():
        assert ":" not in n and "/" not in n and "\\" not in n          # a file name inside the --out folder, never a path of its own
