# -*- coding: utf-8 -*-
"""The page while a run goes on and afterwards: how far a run is (from the lines of the stages, never from the clock), the signs of
life of the working process, what every step has written into the work folder, and the pictures of the comparison view."""
import ast
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path

import numpy as np
import pytest

from lensrestore import names
from lensrestore import progress as PG
from lensrestore.ui import server as UI
from lensrestore.ui import viewdata as VD
from lensrestore.ui import watch as WT
from test_ui import KEY, TEMPLATE, call, make_job, srv, wait_done  # noqa: F401  (srv is the fixture of the page tests)


# ---------------------------------------------------------------- the part of a stage that is done
# The lines below have the formats of the engine and of the pipeline (the numbers in them are made up).
def feed(stage, lines):
    t = PG.StageTracker(stage)
    seen = []
    for s in lines:
        t.feed(s)
        seen.append(t.fraction)
    return t, seen


def rising(seen):
    known = [f for f in seen if f is not None]
    return all(b >= a for a, b in zip(known, known[1:]))


SPECTRAL = ["[optrender.tables] spectral selection R: K=3 L1 max 0.0312, dMTF50 max 0.0411 -> fail",
            "[optrender.tables] spectral selection R: K=5 L1 max 0.0080, dMTF50 max 0.0090 -> pass",
            "[optrender.tables] spectral selection: counts [5, 11, 15] in 57.7 s",
            "[optrender.tables] spectral model response-gauss: counts [5, 11, 15], references [0.61, 0.53, 0.46] um"]
CHIEF = "[optrender.tables] chief+RI tables: 100.9 s; theta_max 40.000 deg"
NODES = ["[optrender.tables] node refinement round 0: 32 intervals tested, 4 split (max err/tol 2.31); nodes 37",
         "[optrender.tables] node refinement round 1: 8 intervals tested, 0 split (max err/tol 0.82); nodes 37"]
PUPIL = ["[optrender.tables] pupil grid n_p=96: Debye replica period 310.0 um < required 400.0 um -> n_p=120",
         "[optrender.tables] pupil data: 189.4 s (J = 37, L = 15); geometric r99.9 = 20.0 um -> PSF window 64 x 64 at 0.500 um (16.0 px)"]
MTF = ["[optrender.tables] MTF refinement round 0: 17 intervals (r > 0.85) tested, 9 split (max |dMTF| 0.0500, tol 0.02); nodes 46",
       "[optrender.tables] MTF refinement round 1: 18 intervals (r > 0.85) tested, 0 split (max |dMTF| 0.0100, tol 0.02); nodes 46"]
TABLES_END = ["[optrender.tables] PSF tables: 8.9 s (3x46x5 channel PSFs, dz +-20.0 um; optical MTF + energy capture at all 46 nodes)",
              "[optrender.tables] tables done in 371.2 s on cuda (GPU peak 1.50 GB)"]
KEPT_SPECTRAL = "[optrender.tables] spectral selection (cached): counts [5, 11, 15]"
KEPT_A = "[optrender.tables] continuing after phase A, kept from an earlier run"
KEPT_B = "[optrender.tables] continuing after phase B, kept from an earlier run"
READY = "%s: tables ready; F/9.999, focal length 9.999 mm, chief-ray angle at the sensor corner 9.9 deg"
SOON, QUIET = "곧 몇 분 동안 새 줄이 없는 구간이 옵니다", "이 구간은 몇 분 동안 새 줄이 없습니다"



def test_the_mtf_refinement_says_how_far_each_round_is():
    """a blurred lens spends many minutes in this part: each piece of a round moves the bar, a piece read back from an
    earlier run is marked as such, and the round's own line ends the round as before"""
    pieces = ["[optrender.tables] MTF refinement round 0: 5 of 17 intervals tested (31 s)",
              "[optrender.tables] MTF refinement round 0: 17 of 17 intervals tested (95 s)", MTF[0],
              "[optrender.tables] MTF refinement round 1: 10 of 18 intervals tested (0 s), kept from an earlier run",
              "[optrender.tables] MTF refinement round 1: 18 of 18 intervals tested (40 s)", MTF[1]]
    t, seen = feed("prepare", PUPIL + pieces)
    want = [0.36, 0.71, 0.71 + 0.13 * 5 / 17, 0.84, 0.84, 0.84 + 0.065 * 10 / 18, 0.905, 0.96]
    assert seen == [pytest.approx(f) for f in want]
    assert [kept for _f, kept in t.take()] == [False, False, False, False, True, False, False]
    t, _ = feed("prepare", PUPIL + pieces[:1])
    assert "1회차" in t.doing and "5 / 17" in t.doing

def test_the_table_stage_is_followed_by_its_own_lines():
    lines = ["loading the lens file"] + SPECTRAL + [CHIEF] + NODES + PUPIL + MTF + TABLES_END + [READY % "target"]
    t, seen = feed("prepare", lines)
    assert seen[0] is None                                  # a line that says nothing leaves the bar empty
    want = [None, 0.045, 0.045, 0.15, 0.15, 0.34, 0.36, 0.36, 0.36, 0.71, 0.84, 0.96, 0.98, 0.99, 1.0]
    assert seen[1:] == [pytest.approx(f) for f in want[1:]]
    assert all(not kept for _f, kept in t.take())           # all of it was computed now
    t, _ = feed("prepare", lines[:-1])                      # 'tables done': the file is written after it (minutes for a large lens)
    assert t.fraction < 1.0 and "파일에 쓰는 중" in t.doing
    t, seen = feed("prepare", [KEPT_SPECTRAL, "[optrender.tables] continuing after phase C, kept from an earlier run"])
    assert seen[-1] == pytest.approx(0.96) and t.take()[-1][1]
    # a lens with a very large spot says so until the step ends
    wide = ("[optrender.tables] geometric r99.9 = 207.3 um is larger than the largest kernel window (80.0 um): "
            "the grid over the stop is sized for that window; the kernels of such field positions are not exact")
    t, _ = feed("prepare", [CHIEF, wide] + NODES + PUPIL + MTF[:1])
    assert "MTF 가 빨리 변하는" in t.doing and t.doing.endswith(PG.WIDE_SPOT)
    t.feed(READY % "target")
    assert t.doing == ""
    # the words say when the long silent part comes: before it 'soon', in it 'now' (the bar does not move by itself)
    t, _ = feed("prepare", SPECTRAL + [CHIEF])
    assert SOON in t.doing
    t, _ = feed("prepare", SPECTRAL + [CHIEF, NODES[0]])
    assert SOON in t.doing                                  # this round has split intervals: another round follows
    t, _ = feed("prepare", SPECTRAL + [CHIEF] + NODES)
    assert QUIET in t.doing                                 # the last round says so itself
    t, _ = feed("prepare", SPECTRAL + [CHIEF, NODES[0], PUPIL[0]])
    assert QUIET in t.doing                                 # ...and when it does not, the first line of the silent part does


def test_the_choice_of_wavelengths_is_followed_colour_by_colour():
    """the first part of the table stage says one line per colour when the size of its grid over the stop is known"""
    grid = "[optrender.tables] spectral selection %s: grid over the stop n_p=%d, geometric r99.9 = %.1f um, kernel window +-80.0 um%s"
    wide = " (spot larger than the largest window: sized for that window)"
    kept = "[optrender.tables] spectral selection %s: 5 wavelengths, kept from an earlier run"
    t, seen = feed("prepare", [grid % ("R", 96, 20.0, ""), SPECTRAL[0], grid % ("G", 96, 21.0, ""), grid % ("B", 104, 30.0, ""), SPECTRAL[2]])
    assert seen == [pytest.approx(f) for f in (0.045, 0.045, 0.08, 0.115, 0.15)] and rising(seen)
    t, _ = feed("prepare", [grid % ("R", 96, 20.0, ""), grid % ("G", 96, 21.0, "")])
    assert "3색 가운데 2번째" in t.doing and PG.WIDE_SPOT not in t.doing
    # a lens with a field that is blurred beyond the largest window says so, and goes on saying so in this part
    t, seen = feed("prepare", [grid % ("R", 224, 207.3, wide)])
    assert seen == [pytest.approx(0.045)] and "3색 가운데 1번째" in t.doing and PG.WIDE_SPOT in t.doing and "[판독 점검]" in t.doing
    t.feed(grid % ("G", 224, 60.0, ""))
    assert "3색 가운데 2번째" in t.doing and PG.WIDE_SPOT in t.doing
    t, seen = feed("prepare", [CHIEF, "[optrender.tables] geometric r99.9 = 207.3 um is larger than the largest kernel window (80.0 um): "
                                      "the grid over the stop is sized for that window; the kernels of such field positions are not exact"])
    assert seen == [pytest.approx(0.34), pytest.approx(0.34)] and t.doing == PG.WIDE_SPOT
    # colours that an earlier pass of the stage finished are read, not computed
    t, seen = feed("prepare", [kept % "R", kept % "G", grid % ("B", 96, 20.0, "")])
    assert t.take() == [(pytest.approx(0.045), True), (pytest.approx(0.08), True), (pytest.approx(0.115), False)]


def test_the_rays_over_the_stop_are_followed_piece_by_piece():
    """on a finer grid the rays over the stop are traced a piece of field nodes at a time: the bar moves with every piece"""
    piece = "[optrender.tables] pupil bundles: %d of 48 field nodes (%d s)%s"
    lines = [NODES[1], PUPIL[0], piece % (3, 31, ""), piece % (24, 250, ""), piece % (48, 497, ""), PUPIL[1]]
    t, seen = feed("prepare", lines)
    assert seen[2:] == [pytest.approx(f) for f in (0.36 + 0.35 * 3 / 48, 0.36 + 0.35 * 24 / 48, 0.71, 0.71)] and rising(seen)
    t, _ = feed("prepare", lines[:4])
    assert "화각 마디 24 / 48" in t.doing and PG.WIDE_SPOT not in t.doing
    # pieces of an earlier run are read, not computed; a lens with a very large spot says so here too
    wide = ("[optrender.tables] geometric r99.9 = 207.3 um is larger than the largest kernel window (80.0 um): "
            "the grid over the stop is sized for that window; the kernels of such field positions are not exact")
    t, _ = feed("prepare", [KEPT_A, wide, piece % (3, 0, ", kept from an earlier run"), piece % (6, 40, "")])
    assert [k for _f, k in t.take()][-2:] == [True, False] and PG.WIDE_SPOT in t.doing


def test_the_table_stage_says_what_it_kept_from_an_earlier_run():
    t, seen = feed("prepare", [KEPT_SPECTRAL, KEPT_B, MTF[0]])
    assert seen == [pytest.approx(0.15), pytest.approx(0.71), pytest.approx(0.84)]
    assert t.take() == [(pytest.approx(0.15), True), (pytest.approx(0.71), True), (pytest.approx(0.84), False)]
    assert t.take() == []                                   # every step forward is handed out once
    t, seen = feed("prepare", [KEPT_SPECTRAL, KEPT_A] + NODES)
    assert [k for _f, k in t.take()] == [True, True, False] and seen[-1] == pytest.approx(0.36)
    t, _ = feed("prepare", [READY % "slim"])                 # tables that were there: one line, the whole stage
    assert t.fraction == 1.0


def win(chart, dz, shots, n, seconds=20.0, unit="target__nominal"):
    return "[capture] %s/%s dz %+.2f um (%s): %.1f s, %d windows, peak RSS 1.90 GB, GPU 1.60 GB" % (unit, chart, dz, shots, seconds, n)


THROUGH = ((-20.0, "tf_m20"), (-10.0, "tf_m10"), (10.0, "tf_p10"), (20.0, "tf_p20"))
WINDOW_SETS = ([(c, 0.0, "infocus, flat") for c in ("dot_grid", "edge_grid", "checker_x", "micro_dot_x")]
               + [(c, dz, name) for c in ("edge_grid", "micro_dot_x") for dz, name in THROUGH])
OUT_OF_TIME = "[capture] target__nominal/%s: time budget 420 s reached -- run again to continue"


def test_the_chart_stage_counts_the_previews_it_shoots():
    pre = "[capture] target__nominal/%s dz +0.00: 2 preview(s) bin 4: 10.6 s"
    sets = [win(c, dz, s, 0, 0.0) for c, dz, s in WINDOW_SETS]      # the chart stage prints its window sets too (it shoots none)
    lines = ["[progress] 0/4 차트를 찍을 준비를 하는 중 (광선추적 표를 읽음)"]
    for k, c in enumerate(("dot_grid", "edge_grid", "checker_x", "micro_dot_x")):
        lines += [pre % c, sets[k]]
    lines += sets[4:] + ["target preview: complete {'dot_grid': 'partial', 'edge_grid': 'partial'}"]
    t, seen = feed("charts", lines)
    assert seen[0] == 0.0 and rising(seen) and seen[1] == seen[2] == pytest.approx(0.05 + 0.87 / 4)
    assert seen[7] == seen[-2] == pytest.approx(0.92) and seen[-1] == 1.0
    t, _ = feed("charts", lines[:2])
    assert t.doing == "차트 1장 촬영함 (모두 4장)"
    t, _ = feed("charts", [pre % "dot_grid"])                 # without the stage's own number nothing is said about the total
    assert t.doing == "차트 1장 촬영함" and t.fraction == pytest.approx(0.05 + 0.87 / 4)


def test_the_window_stage_counts_every_set_once():
    lines = [win(c, dz, s, 40) for c, dz, s in WINDOW_SETS]
    assert len(lines) == PG.N_WINDOW_SETS
    t, seen = feed("windows", lines + ["target windows: complete {'dot_grid': 'complete', 'edge_grid': 'complete'}"])
    assert seen[:12] == [pytest.approx(min(0.97, (k + 1) / 12)) for k in range(12)] and seen[12] == 1.0
    assert all(not kept for _f, kept in t.take())
    t, seen = feed("windows", [lines[0]] * 13)               # the same line again says nothing new
    assert seen == [pytest.approx(1 / 12)] * 13
    # a run started again on a work folder that has eight sets: they print at once (nothing shot), then the ninth is shot
    t, seen = feed("windows", [win(c, dz, s, 0, 0.0) for c, dz, s in WINDOW_SETS[:8]] + [win(*WINDOW_SETS[8], 45)])
    assert seen[-1] == pytest.approx(9 / 12) and [k for _f, k in t.take()] == [True] * 8 + [False]


def test_a_window_stage_that_is_continued_does_not_run_ahead():
    t = PG.StageTracker("windows", "target")
    first = [win(c, dz, s, 40) for c, dz, s in WINDOW_SETS[:5]] + [win(*WINDOW_SETS[5], 17)]      # the time runs out inside the sixth set
    for s in first + [OUT_OF_TIME % "edge_grid", "target windows: not finished yet {'dot_grid': 'complete', 'edge_grid': 'partial'}"]:
        t.feed(s)
    assert t.fraction == pytest.approx(6 / 12) and len(t._sets) == 5          # the bar stays, the count is that of the finished sets
    assert [k for _f, k in t.take()] == [False] * 6
    # the next pass prints the five finished sets again (nothing shot), then the sixth at its end, then goes on
    seen = []
    for s in [win(c, dz, s, 0, 0.0) for c, dz, s in WINDOW_SETS[:5]] + [win(*WINDOW_SETS[5], 21)]:
        t.feed(s)
        seen.append(t.fraction)
    assert seen == [pytest.approx(0.5)] * 6 and t.take() == [] and len(t._sets) == 6
    t.feed(win(*WINDOW_SETS[6], 38))
    assert t.fraction == pytest.approx(7 / 12) and t.take() == [(pytest.approx(7 / 12), False)]
    # the time running out for another chart takes nothing back
    t.feed(OUT_OF_TIME % "micro_dot_x")
    assert len(t._sets) == 7


FOUND = "%s: 차트 %s, 일치도 0.93, 표적 825개 찾음 (화면 안 825개 예상), 회전 +0.00°, 이동 (+0, +0) 화소, 크기 1.00배, 맞춤 오차 0.12 화소"
FIND_CHARTS = ("checker_x", "dot_grid", "edge_grid", "micro_dot_x")


def test_recognition_counts_its_charts_and_a_chart_it_cannot_tell_is_not_the_end():
    lines = ["[progress] 0/4 차트 4장에서 표적을 찾는 중"] + [FOUND % (c, c) for c in FIND_CHARTS]
    t, seen = feed("find", lines + ["target: 4 charts recognised; overlays in D:/w/find/target"])
    assert seen == [0.0] + [pytest.approx(0.2 + 0.75 * k / 4) for k in (1, 2, 3, 4)] + [1.0] and t.doing == ""
    bad = [lines[0], "checker_x: 차트를 알아보지 못했습니다 (표적이 너무 적음)", "   !! the capture plan says this picture is checker_x"] + lines[2:]
    t, seen = feed("find", bad + ["slim: 3 charts recognised (1 NOT recognised); overlays in D:/w/find/slim"])
    assert seen[-1] == pytest.approx(0.95)                   # the stage ends with a fault (exit code 1): its bar does not fill
    assert "알아보지 못한 차트" in t.doing and "끝나지 않았습니다" in t.doing


GROUPS = "15 radius groups, 15 panels measured in 4.1 s; breathing profile tc(r) coefficients [[0.7, 0.9, -0.9]] (rms [0.01])"
CACHED = "[learn_v4] geometry / shading stage read from the cache (D:/w/learn/target/cache/0123456789abcdef0123/geometry.json)"


def group(k, r, seconds=20.0):
    return "group %d r=%.3f ['roi_%02d']: rms 0.250 (in focus 0.200), converged after 6 it, start warm, %s s" % (k, r, k, seconds)


def test_the_learning_stage_follows_its_phases_and_radius_groups():
    head = ["[learn_v3] load_views: 4.04 s, RSS 0.674 GB", "[bootstrap v3 dot_grid] w <= 0.095: 9 inks, rms 0.006 px",
            "[learn_v3] ri_bootstrap: 5.8 s, RSS 0.691 GB", "[tokens] dot_grid: 780 tokens (759 preview, 21 window); groups 825, inks 829",
            "[learn_v3] tokens1: 1.61 s, RSS 0.692 GB", "[learn_v3] geometry_A: 5.37 s, RSS 0.692 GB", "[learn_v3] tokens2: 2.32 s, RSS 0.698 GB",
            "[learn_v3] micro-dot pose: scale 1.00000, roll 0.0000 deg, 556 of 556 dots measured, rms 0.040 px",
            "[learn_v3] micro_dot_tokens: 4.01 s, RSS 0.692 GB", "[learn_v3] geometry_B: 52.55 s, RSS 0.702 GB"]
    part = lambda j: 0.175 + 0.815 * j / 15  # noqa: E731
    t, seen = feed("learn", head)
    assert seen == [pytest.approx(f) for f in (0.01, 0.01, 0.025, 0.025, 0.03, 0.04, 0.045, 0.045, 0.055, 0.16)]
    t, seen = feed("learn", head + [GROUPS] + [group(k, k / 15) for k in range(11)])
    assert rising(seen) and seen[-11] == pytest.approx(part(1)) and seen[-1] == pytest.approx(part(11))
    assert t.doing == "번짐 (선명도) 학습: 화면 반경 묶음 11 / 15" and all(not kept for _f, kept in t.take())
    # out of time: the stage is not over, and its next pass goes on with the group after the last one (the same step of the run)
    for s in ["[learn_v4] status partial:psf_out_of_time (353.98 s)",
              "target: learning status partial:psf_out_of_time; not learned: [{'code': 'partial:psf_out_of_time'}]",
              CACHED, GROUPS.replace("4.1 s", "1.8 s")]:
        t.feed(s)
    assert t.fraction == pytest.approx(part(11)) and t.take() == []
    t.feed(group(11, 0.815))
    assert t.take() == [(pytest.approx(part(12)), False)]
    for s in [group(12, 0.875), group(13, 0.923), group(14, 0.963), "[learn_v4] status ok (135.56 s)"]:
        t.feed(s)
    assert t.fraction == pytest.approx(0.99)
    t.feed("target: learning status ok")
    assert t.fraction == 1.0
    # a run started again on a work folder where eleven groups were fitted: what was there is said to be kept
    t, seen = feed("learn", [CACHED, GROUPS, group(11, 0.815)])
    assert t.take() == [(pytest.approx(0.17), True), (pytest.approx(part(11)), True), (pytest.approx(part(12)), False)]


def test_a_mark_of_the_stage_moves_the_bar_and_it_never_goes_back():
    t, seen = feed("restore", ["[progress] 0/1 두 렌즈에 맞는 복원 설정을 만드는 중", "[progress] 1/4 시험 자리 2 / 4 을 복원하는 중 (반대각의 0.35)", "slim d35 restored",
                               "[progress] 2/4", "[progress] 1/4 다시", "[progress] 4/4"])
    assert seen == [0.0, 0.25, 0.25, 0.5, 0.5, 1.0]
    t, _ = feed("restore", ["[progress] 1/4 시험 자리 2 / 4 을 복원하는 중 (반대각의 0.35)", "[progress] 2/4"])
    assert t.doing == "시험 자리 2 / 4 을 복원하는 중 (반대각의 0.35)"       # a mark without words keeps the words
    # everything shot but the file not written yet is not 'all of it'
    t, seen = feed("scenes", ["[progress] 3/4 시험 자리 4 / 4 을 찍는 중 (반대각의 0.93)", "[progress] 3.97/4 찍은 장면을 저장하는 중", "[progress] 4/4"])
    assert seen == [0.75, pytest.approx(0.9925), 1.0]
    t = PG.StageTracker("judge")
    assert t.feed("anything at all") is False and t.fraction is None


def test_every_stage_has_a_weight():
    assert set(PG.WEIGHT) == set(names.STAGES) | set(names.WHOLE_STAGES)


def test_the_part_of_the_whole_run_that_is_done():
    steps = UI.plan("design", "judge")
    n, total = len(steps), sum(PG.weight(s) for s, _r in steps)
    assert PG.overall(steps, 0, None) == 0.0
    assert PG.overall(steps, 1, 0.5) == pytest.approx((8 + 255) / total)
    assert PG.overall(steps, 3, None) == pytest.approx((8 + 510 + 510) / total)
    assert PG.overall(steps, n, None) == 1.0 and PG.overall(steps, n + 3, 0.2) == 1.0
    assert PG.overall([], 0, None) is None


def test_the_time_left_is_guessed_from_what_this_run_computed():
    steps = UI.plan("design", "judge")
    rest = sum(PG.weight(s) for s, _r in steps[2:])           # the usual seconds of the steps after the first table stage
    p = PG.Pace(steps)
    p.begin(0, 0.0)
    p.point(0, 1.0, 1.0)                                      # a step that only says that it is over gives no speed
    assert p.speed() is None and p.left(1, None, 1.0) is None
    p.begin(1, 1.0)
    assert p.left(1, None, 30.0) is None
    p.point(1, 0.04, 10.0)                                    # the first sign of a step: where it stands, no speed
    assert p.speed() is None
    p.point(1, 0.15, 10.0 + 2 * 510 * 0.11)                   # this stretch took twice its usual time
    assert p.speed() == pytest.approx(2.0)
    now = 10.0 + 2 * 510 * 0.11
    assert p.left(1, 0.15, now) == pytest.approx(2 * 510 * 0.85 + 2 * rest)
    # between two signs of the step the guess only counts down, and never below what the later steps take
    assert p.left(1, 0.15, now + 100.0) == pytest.approx(2 * 510 * 0.85 + 2 * rest - 100.0)
    assert p.left(1, 0.15, now + 5000.0) == pytest.approx(2 * rest)
    assert p.left(len(steps), None, now) == 0.0


def test_parts_that_were_there_before_say_nothing_about_the_speed():
    steps = UI.plan("prepare", "judge")
    # a run started again inside a long step: what the step kept passes in seconds
    p = PG.Pace(steps)
    p.begin(0, 0.0)
    p.point(0, 0.15, 3.0, kept=True)
    p.point(0, 0.71, 3.5, kept=True)
    assert p.speed() is None and p.left(0, 0.71, 60.0) is None          # nothing is said before something was timed
    p.point(0, 0.84, 3.5 + 2 * 510 * 0.13)
    assert p.speed() == pytest.approx(2.0)
    assert p.left(0, 0.84, 3.5 + 2 * 510 * 0.13) == pytest.approx(2 * 510 * 0.16 + 2 * sum(PG.weight(s) for s, _r in steps[1:]))
    # a stretch that came more than ten times faster than usual was not computed now, whatever the stage said about it
    p = PG.Pace(steps)
    p.begin(0, 0.0)
    p.point(0, 0.2, 5.0)
    p.point(0, 0.9, 6.0)
    assert p.speed() is None
    # not before enough of the run has been timed (40 usual seconds)
    p = PG.Pace(steps)
    p.begin(0, 0.0)
    p.point(0, 0.10, 5.0)
    p.point(0, 0.15, 5.0 + 510 * 0.05)
    assert p.speed() is None
    p.point(0, 0.20, 5.0 + 510 * 0.10)
    assert p.speed() == pytest.approx(1.0)
    # steps that were done before this run pass in seconds: no speed, so no guess
    p = PG.Pace(steps)
    for i in range(3):
        p.begin(i, 4.0 * i)
        p.point(i, 1.0, 4.0 * i + 3.0)
    assert p.speed() is None and p.left(3, None, 12.0) is None


# ---------------------------------------------------------------- signs of life
def test_marks_and_beats_are_only_printed_for_the_page(capsys, monkeypatch):
    monkeypatch.delenv(PG.PAGE_ENV, raising=False)
    PG.mark(1, 2, "말")
    assert PG.start_beat() is None and PG.interval() == 0.0
    assert capsys.readouterr().out == ""
    monkeypatch.setenv(PG.PAGE_ENV, "0.05")
    PG.mark(1, 2, "말")
    PG.mark(2, 2)
    th = PG.start_beat()
    time.sleep(0.3)
    monkeypatch.delenv(PG.PAGE_ENV)                           # the thread ends by itself when the page is no longer there
    th.join(2.0)
    assert not th.is_alive()
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "[progress] 1/2 말" and out[1] == "[progress] 2/2"
    beats = [PG.split_beat(s)[1] for s in out[2:]]
    assert len(beats) >= 2 and all(b is not None for b in beats) and beats[-1][1] > beats[0][1]
    monkeypatch.setenv(PG.PAGE_ENV, "soon")
    assert PG.interval() == 0.0


def test_a_beat_at_the_end_of_another_line_is_taken_off():
    assert PG.split_beat("[beat] 4321 12.0 3.25") == ("", (4321, 12.0, 3.25))
    assert PG.split_beat("half a line[beat] 4321 12.0 3.25") == ("half a line", (4321, 12.0, 3.25))
    assert PG.split_beat("the word [beat] in a line") == ("the word [beat] in a line", None)
    assert PG.MARK.match("[progress] 3/5 말 두 마디").groups() == ("3", "5", "말 두 마디")
    assert PG.MARK.match("[progress] 4.97/5 저장").groups() == ("4.97", "5", "저장")        # all parts computed, the file not written yet
    assert PG.MARK.match("say [progress] 3/5") is None


def run_script(srv, monkeypatch, script, first="design", last="prepare"):
    jid = make_job(srv)

    def fake(server, body):
        return [sys.executable, "-c", script], "run", "시험 흐름", server.job(body["id"]), UI.plan(first, last)
    monkeypatch.setattr(UI, "command", fake)
    st, d, _ = call(srv, "POST", "/api/run", {"kind": "run", "id": jid})
    assert st == 200, d
    return jid


def test_the_page_is_told_how_far_the_run_is_and_that_it_is_alive(srv, monkeypatch):
    script = ("import time\n"
              "print('[    0.0 s] stage design', flush=True)\n"
              "print('[    1.0 s] stage prepare target', flush=True)\n"
              "print('[optrender.tables] chief+RI tables: 100.9 s; theta_max 40.000 deg', flush=True)\n"
              "print('[beat] 77 1.0 0.50', flush=True)\n"
              "print('half a line[beat] 77 3.0 2.50', flush=True)\n"
              "time.sleep(60)\n")
    run_script(srv, monkeypatch, script)
    t0 = time.time()
    while True:
        st, d, _ = call(srv, "GET", "/api/run?since=0")
        if d["live"].get("step_fraction") is not None and d["live"]["cpu"] is not None:
            break
        assert time.time() - t0 < 20, d
        time.sleep(0.1)
    live = d["live"]
    assert d["running"] and d["progress"]["at"] == 1 and live["step_fraction"] == pytest.approx(0.34)
    total = sum(PG.weight(s) for s, _r in UI.plan("design", "prepare"))
    assert live["fraction"] == pytest.approx((8 + 0.34 * 510) / total, abs=1e-3) and live["left_s"] is None
    assert live["doing"] == "화각 마디를 다듬는 중 (곧 몇 분 동안 새 줄이 없는 구간이 옵니다)" and live["beats"] is True and live["cpu"] == pytest.approx(1.0)
    assert live["idle_s"] is not None and live["idle_s"] < 15 and "fault" not in live        # it used the processor between its beats
    assert live["sign_s"] < 15 and live["last_line"] == "half a line"
    assert live["durations"][0] is not None and live["durations"][1] is None
    assert "half a line" in d["lines"] and not any("[beat]" in s for s in d["lines"])
    assert call(srv, "POST", "/api/stop", {})[0] == 200
    d = wait_done(srv)
    assert d["stopped"] and d["live"]["left_s"] is None and d["live"]["fraction"] < 1.0


def test_beats_and_marks_stay_out_of_the_output_and_the_log(srv, monkeypatch):
    script = ("print('[    0.0 s] stage design'); print('[beat] 5 0.0 0.01'); print('[    1.0 s] stage prepare target');"
              "print('[progress] 1/2 반쯤'); print('보이는 줄'); print('끊긴 줄[beat] 5 1.0 0.02'); print(); print('빈 줄 앞'); print(); print('빈 줄 뒤');"
              "print('[    2.0 s] stage prepare slim'); print('[    3.0 s] all stages done')")
    run_script(srv, monkeypatch, script)
    d = wait_done(srv)
    assert d["rc"] == 0 and "보이는 줄" in d["lines"]
    at = d["lines"].index("끊긴 줄")
    assert d["lines"][at:at + 4] == ["끊긴 줄", "빈 줄 앞", "", "빈 줄 뒤"]      # the line end left behind by a beat is dropped, an empty line of the command is kept
    assert not any("[beat]" in s or "[progress]" in s for s in d["lines"])
    text = [s for s in Path(d["log"]).read_text(encoding="utf-8").splitlines() if not s.startswith("#")]       # (the head names the command)
    assert "보이는 줄" in text and not any("[beat]" in s or "[progress]" in s for s in text)
    live = d["live"]
    assert live["fraction"] == 1.0 and live["left_s"] == 0 and all(x is not None for x in live["durations"]) and live["doing"] == ""


def test_a_command_without_steps_still_says_that_it_is_alive(srv, monkeypatch):
    def fake(server, body):
        return [sys.executable, "-c", "print('[beat] 9 0.0 0.0', flush=True); print('읽는 중', flush=True)"], "check", "준비 확인", None, None
    monkeypatch.setattr(UI, "command", fake)
    assert call(srv, "POST", "/api/run", {"kind": "check"})[0] == 200
    d = wait_done(srv)
    assert d["lines"] == ["읽는 중"] and d["live"]["beats"] is True and d["live"]["last_line"] == "읽는 중" and "fraction" not in d["live"]


def test_the_commands_of_the_program_start_the_beat_but_run_does_not():
    text = (Path(UI.PROGRAM) / "lensrestore" / "__main__.py").read_text(encoding="utf-8")
    at = text.index("progress.start_beat()")
    assert 'if cmd not in ("run", "whole"):' in text[at - 400:at]                             # these two only wait for their stages
    assert text.index('if cmd == "setup"') < at and text.index('if cmd == "ui"') < at        # the page itself and the installer print their own lines


# ---------------------------------------------------------------- the run as the page server follows it (its own clock given)
def runner(first, last):
    r = UI.Runner()
    r.steps = [tuple(s) for s in UI.plan(first, last)]
    r.progress = {"at": 0, "total": len(r.steps), "repeat": 1}
    r.durations = [None] * len(r.steps)
    r.pace = PG.Pace(r.steps)
    r.sign_at = r.busy_at = 0.0
    return r


def test_the_runner_times_only_what_this_run_computed():
    r = runner("prepare", "prepare")                          # the table stage of the two lenses
    r._follow("[    0.0 s] stage prepare target", 0.0)
    r._follow(KEPT_SPECTRAL, 2.0)
    r._follow(KEPT_B, 2.5)                                    # a run started again inside the long stage: 71 % was there
    live = r._live(60.0)
    assert live["step_fraction"] == pytest.approx(0.71) and live["left_s"] is None       # nothing of this run has been timed yet
    t = 2.5 + 2 * 510 * 0.13
    r._follow(MTF[0], t)                                      # the first stretch computed now: twice as slow as usual
    assert r._live(t)["left_s"] == pytest.approx(2 * 510 * 0.16 + 2 * 510, abs=1.0)
    assert r._live(t + 100.0)["left_s"] == pytest.approx(2 * 510 * 0.16 + 2 * 510 - 100.0, abs=1.0)     # no new line: it counts down
    r._follow(MTF[1], t + 2 * 510 * 0.12)
    r._follow("[  400.0 s] stage prepare slim", t + 2 * 510 * 0.16)
    assert r.durations[0] == pytest.approx(t + 2 * 510 * 0.16, abs=0.1) and r.pace.speed() == pytest.approx(2.0, rel=1e-3)
    r._follow(READY % "slim", t + 2 * 510 * 0.16 + 3.0)       # the other lens had its tables: over in seconds, and the speed stays
    assert r._live(t + 2 * 510 * 0.16 + 3.0)["step_fraction"] == 1.0 and r.pace.speed() == pytest.approx(2.0, rel=1e-3)
    r._follow("[  403.0 s] all stages done", t + 2 * 510 * 0.16 + 3.0)
    live = r._live(t + 2 * 510 * 0.16 + 3.0)
    assert live["fraction"] == 1.0 and live["left_s"] == 0 and "fault" not in live


def test_a_stage_that_is_continued_keeps_its_place_in_the_run():
    r = runner("windows", "windows")
    r._follow("[    0.0 s] stage windows target", 0.0)
    for k, (c, dz, s) in enumerate(WINDOW_SETS[:6]):
        r._follow(win(c, dz, s, 40), 30.0 * (k + 1))
    r._follow(OUT_OF_TIME % "edge_grid", 181.0)
    r._follow("[  182.0 s] stage windows target (continued, 2)", 182.0)
    assert r.progress == {"at": 0, "total": 2, "repeat": 2}
    for c, dz, s in WINDOW_SETS[:5]:
        r._follow(win(c, dz, s, 0, 0.0), 190.0)               # the finished sets print again
    assert r._live(190.0)["step_fraction"] == pytest.approx(0.5)
    r._follow(win(*WINDOW_SETS[5], 21), 200.0)
    r._follow(win(*WINDOW_SETS[6], 38), 230.0)
    assert r._live(230.0)["step_fraction"] == pytest.approx(7 / 12, abs=1e-3)
    assert r.pace.speed() == pytest.approx(30.0 / (354 / 12), rel=0.25)      # sets of this run only (one of them across the two passes)


def test_a_process_that_only_answers_is_not_counted_as_working():
    r = runner("design", "prepare")
    r._beat(7, 0.0, 0.0, now=1000.0)                          # a new process is a sign of work
    r._beat(7, 5.0, 4.0, now=1005.0)                          # 0.8 processor cores since its last beat
    live = r._live(1006.0)
    assert live["cpu"] == pytest.approx(0.8) and live["idle_s"] == pytest.approx(1.0) and live["beats"] is True
    for k in range(1, 31):                                    # beats go on for two and a half minutes without any processor use
        r._beat(7, 5.0 + 5.0 * k, 4.0, now=1005.0 + 5.0 * k)
    live = r._live(1156.0)
    assert live["cpu"] == 0.0 and live["idle_s"] == pytest.approx(151.0)
    r._beat(7, 160.0, 4.5, now=1160.0)                        # it works again
    assert r._live(1161.0)["idle_s"] == pytest.approx(1.0)
    r._beat(8, 0.0, 0.0, now=1300.0)                          # the next stage is another process
    assert r._live(1301.0)["idle_s"] == pytest.approx(1.0) and r._live(1301.0)["cpu"] is None
    assert UI.Runner()._live(5.0)["idle_s"] is None           # without beats nothing is said about work


def test_a_fault_in_the_following_does_not_stop_the_reading(srv, monkeypatch):
    def broken(self, line):
        raise RuntimeError("no")
    monkeypatch.setattr(PG.StageTracker, "feed", broken)
    run_script(srv, monkeypatch, "print('[    0.0 s] stage design'); print('a line'); print('[    1.0 s] stage prepare target'); print('another')")
    d = wait_done(srv)
    assert d["rc"] == 0 and "a line" in d["lines"] and "another" in d["lines"] and d["live"]["fault"].startswith("RuntimeError")


def test_a_warning_of_a_library_is_not_the_last_line_of_the_page(srv, monkeypatch):
    script = ("print('[    0.0 s] stage design'); print('reading the design'); "
              "print('C:/x/site-packages/lib/mod.py:123: UserWarning: fine PSF undersampled'); print('  warnings.warn(text)')")
    run_script(srv, monkeypatch, script)
    d = wait_done(srv)
    assert d["live"]["last_line"] == "reading the design" and any("UserWarning" in s for s in d["lines"])      # still in the output


# ---------------------------------------------------------------- what the steps have written, and the comparison pictures
def png_pixels(data):
    """(width, height, rows of RGB bytes) of a PNG as the page server writes it"""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h, depth, colour = struct.unpack(">IIBB", data[16:26])
    assert (depth, colour) == (8, 2)
    at, body = 8, b""
    while at < len(data):
        n, tag = struct.unpack(">I", data[at:at + 4])[0], data[at + 4:at + 8]
        chunk = data[at + 8:at + 8 + n]
        assert struct.unpack(">I", data[at + 8 + n:at + 12 + n])[0] == zlib.crc32(tag + chunk) & 0xFFFFFFFF
        if tag == b"IDAT":
            body += chunk
        at += 12 + n
    raw = zlib.decompress(body)
    rows = np.frombuffer(raw, np.uint8).reshape(h, 1 + 3 * w)
    assert not rows[:, 0].any()
    return w, h, rows[:, 1:].reshape(h, w, 3)


def save(path, arrays):
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(path, __key__=np.array("k"), **arrays)


@pytest.fixture()
def work(srv):
    """a small work folder as the stages leave it: two test places (the second one outside the slim lens's sensor)"""
    jid = make_job(srv)
    w = srv.jobs_dir / "pair_01" / "work"
    views = [{"view": "d00", "box": [1968, 1468, 2032, 1532], "score_box": [16, 16, 48, 48], "score_box_native": [1984, 1484, 2016, 1516], "r": 0.0, "azimuth_deg": 0.0},
             {"view": "d35", "box": [2600, 1900, 2664, 1964], "score_box": [16, 16, 48, 48], "score_box_native": [2616, 1916, 2648, 1948], "r": 0.35, "azimuth_deg": 36.9}]
    (w / "scenes").mkdir(parents=True)
    (w / "scenes" / "views.json").write_text(json.dumps(views), encoding="utf-8")
    (w / "scenes" / "slim_views.json").write_text(json.dumps([dict(views[0], skip=None, seen=1.0), dict(views[1], skip="outside", seen=0.4)]), encoding="utf-8")
    rng = np.random.default_rng(3)
    target, slim, rest = {}, {}, {}
    for s in ("edge", "texture", "flat"):
        for v in ("d00", "d35"):
            target["%s|%s" % (s, v)] = rng.uniform(0.2, 0.7, (3, 64, 64)).astype(np.float32)
        slim["%s|d00" % s] = rng.uniform(0.2, 0.7, (3, 64, 64)).astype(np.float32)
        t = target["%s|d00" % s][:, 16:48, 16:48]
        rest["%s|d00|restored" % s] = (t + 0.01).astype(np.float32)
        rest["%s|d00|remap" % s] = (t - 0.02).astype(np.float32)
        rest["%s|d00|restored_plain" % s] = (t + 0.03).astype(np.float32)
    rest["texture|d00|restored"][:, :8, :8] = target["texture|d00"][:, 16:24, 16:24]        # a corner where the restoration is exact
    save(w / "scenes" / "target.npz", target)
    save(w / "scenes" / "slim.npz", slim)
    save(w / "restore" / "slim.npz", rest)
    (w / "result").mkdir()
    (w / "result" / "verdict.json").write_text(json.dumps({"of": 1, "passed": 1, "not_judged": 1, "places": [
        {"place": "d00", "place_text": "화면 중심", "judged": True, "pass": True, "why": []},
        {"place": "d35", "place_text": "반대각의 0.35", "judged": False, "pass": False, "why": ["슬림 렌즈의 센서 밖"]}]}), encoding="utf-8")
    (w / "result" / "verdict.md").write_text("| 자리 | 판정 |\n|---|---|\n| 화면 중심 | 합격 |\n", encoding="utf-8")
    return jid, w


def test_the_steps_tab_lists_what_every_step_has_written(srv, work):
    jid, w = work
    st, d, _ = call(srv, "GET", "/api/watch?id=" + jid)
    assert st == 200 and d["there"] is True and Path(d["work"]) == w
    steps = {(s["stage"], s["lens"]): s for s in d["steps"]}
    assert list(steps) == [tuple(x) for x in UI.plan(names.STAGES[0], names.STAGES[-1])]
    assert steps[("design", None)]["state"] == "none" and not any(s["now"] for s in d["steps"])
    sc = steps[("scenes", "slim")]
    assert sc["state"] == "done" and "1곳 가운데 1곳" in sc["summary"] and "센서 밖" in sc["notes"][0]["what"]
    assert sc["pictures"][0] == {"src": "view", "set": "place:d00:texture", "layer": "raw", "title": "화면 중심, 무늬 장면"}
    assert steps[("scenes", "target")]["state"] == "done" and len(steps[("scenes", "target")]["pictures"]) == 4
    rs = steps[("restore", None)]
    assert rs["state"] == "done" and rs["pictures"][0]["layer"] == "after" and rs["when"]
    jd = steps[("judge", None)]
    assert jd["state"] == "done" and "1곳 가운데 1곳 합격" in jd["summary"] and jd["texts"] == [{"lens": None, "title": "판정표", "p": "result/verdict.md", "md": True}]
    st, text, _ = call(srv, "GET", "/files?id=%s&p=result/verdict.md&b=work" % jid)
    assert st == 200 and "화면 중심".encode("utf-8") in text
    assert call(srv, "GET", "/api/watch?id=" + jid, key=None)[0] == 403
    assert call(srv, "GET", "/api/watch?id=nope")[0] == 404


def test_a_job_that_has_not_run_yet_has_empty_steps(srv):
    jid = make_job(srv)
    st, d, _ = call(srv, "GET", "/api/watch?id=" + jid)
    assert st == 200 and d["there"] is False and {s["state"] for s in d["steps"]} == {"none"}
    st, m, _ = call(srv, "GET", "/api/view/meta?id=" + jid)
    assert st == 200 and m["sets"] == [] and m["frame"] == [4000, 3000]                      # the size the sensor file says


def test_the_step_a_run_is_at_is_marked(srv, monkeypatch):
    jid = run_script(srv, monkeypatch, "import time; print('[    0.0 s] stage design', flush=True); print('[    1.0 s] stage prepare slim', flush=True); time.sleep(60)")
    t0 = time.time()
    while True:
        st, d, _ = call(srv, "GET", "/api/watch?id=" + jid)
        now = [(s["stage"], s["lens"]) for s in d["steps"] if s["now"]]
        if now == [("prepare", "slim")]:
            break
        assert time.time() - t0 < 20, now
        time.sleep(0.1)


def test_the_comparison_view_lists_the_layers_on_one_grid(srv, work):
    jid, w = work
    st, m, _ = call(srv, "GET", "/api/view/meta?id=" + jid)
    assert st == 200 and m["frame"] == [4000, 3000] and m["gains"] == [2, 4, 8, 16, 32, 64]
    sets = {s["id"]: s for s in m["sets"]}
    assert list(sets) == ["place:%s:%s" % (v, s) for v in ("d00", "d35") for s in ("texture", "edge", "flat")]
    a = sets["place:d00:texture"]
    assert a["layers"] == ["raw", "before", "after", "plain", "target", "res_after", "res_before"] and (a["w"], a["h"]) == (32, 32)
    assert a["place_words"] == "화면 중심" and a["judged"] and a["pass"] and a["box_native"] == [1984, 1484, 2016, 1516] and re.fullmatch(r"[0-9a-f]{8}", a["stamp"])
    b = sets["place:d35:texture"]
    assert b["layers"] == ["target"] and b["place_words"] == "반대각의 0.35" and not b["judged"] and b["why"] == ["슬림 렌즈의 센서 밖"]
    assert m["layers"] == ["raw", "before", "after", "plain", "target", "res_after", "res_before"] and set(m["layer_words"]) == set(m["layers"])
    assert set(m["residuals"]) == {"res_after", "res_before"}
    # the stamp changes when a file of the set does, and only then
    st, m2, _ = call(srv, "GET", "/api/view/meta?id=" + jid)
    assert m2["sets"] == m["sets"]
    time.sleep(0.05)
    with np.load(w / "restore" / "slim.npz") as z:
        rest = {k: z[k] for k in z.files if k != "__key__"}
    rest["flat|d00|restored"] = rest["flat|d00|restored"] * 0.5
    save(w / "restore" / "slim.npz", rest)
    st, m3, _ = call(srv, "GET", "/api/view/meta?id=" + jid)
    s3 = {s["id"]: s for s in m3["sets"]}
    assert s3["place:d00:texture"]["stamp"] != a["stamp"] and s3["place:d35:texture"]["stamp"] == b["stamp"]


def test_pictures_are_cut_from_the_stored_arrays(srv, work):
    jid, w = work
    base = "/api/view/pic?id=%s&set=place:d00:texture" % jid
    with np.load(w / "scenes" / "target.npz") as z:
        target = z["texture|d00"][:, 16:48, 16:48]
    st, data, h = call(srv, "GET", base + "&layer=target")
    assert st == 200 and h["Content-Type"] == "image/png" and h["Cache-Control"] == "no-store"
    pw, ph, px = png_pixels(data)
    want = (255.0 * np.clip(target, 0, 1) ** (1 / 2.2) + 0.5).astype(np.uint8).transpose(1, 2, 0)
    assert (pw, ph) == (32, 32) and np.array_equal(px, want)                   # the scored box, with the display curve of the verdict pictures
    st, data, _ = call(srv, "GET", base + "&layer=target&x0=8&y0=4&x1=24&y1=12")
    pw, ph, px = png_pixels(data)
    assert (pw, ph) == (16, 8) and np.array_equal(px, want[4:12, 8:24])         # a crop box means the same pixels in every layer
    st, data, _ = call(srv, "GET", base + "&layer=target&max=16")
    assert png_pixels(data)[:2] == (16, 16)                                    # a smaller picture is the mean of whole blocks
    st, data, _ = call(srv, "GET", base + "&layer=res_after&gain=16")
    pw, ph, px = png_pixels(data)
    assert (px[:8, :8] == 128).all()                                            # no difference = mid grey
    assert abs(int(px[20, 20, 0]) - round(255 * (0.5 + 16 * 0.01))) <= 1        # the difference in linear light, times the gain
    st, data, _ = call(srv, "GET", base + "&layer=res_before&gain=8")
    assert abs(int(png_pixels(data)[2][20, 20, 1]) - round(255 * (0.5 - 8 * 0.02))) <= 1
    st, data, _ = call(srv, "GET", base + "&layer=raw")
    assert st == 200 and png_pixels(data)[:2] == (32, 32)
    # the address reaches only the pictures of the work folder
    for bad in ("&layer=nope", "&layer=after&x0=a&y0=0&x1=4&y1=4", "&layer=after&x0=9&y0=0&x1=9&y1=4", "&layer=after&gain=x"):
        st, d, _ = call(srv, "GET", base + bad)
        assert st == 400 and d["error"], bad
    for bad_set in ("place:d35:texture", "place:../../x:texture", "place:d00:nope", "frame", "place:d00"):
        st, d, _ = call(srv, "GET", "/api/view/pic?id=%s&set=%s&layer=after" % (jid, bad_set))
        assert st == 400 and d["error"], bad_set
    assert call(srv, "GET", base + "&layer=target", key=None)[0] == 403
    assert call(srv, "GET", base + "&layer=target&t=" + KEY, key=None)[0] == 200       # a picture element cannot send the key header
    assert call(srv, "GET", "/api/view/nope?id=" + jid)[0] == 404


def test_the_numbers_of_the_residuals_are_those_of_the_crop(srv, work):
    jid, _w = work
    st, d, _ = call(srv, "GET", "/api/view/stats?id=%s&set=place:d00:edge" % jid)
    assert st == 200 and d["box"] == [0, 0, 32, 32]
    assert d["after"]["rms_pct"] == pytest.approx([1.0, 1.0, 1.0], abs=1e-3) and d["before"]["max_pct"] == pytest.approx([2.0, 2.0, 2.0], abs=1e-3)
    assert d["left"] == pytest.approx(0.5, abs=1e-3)
    st, d, _ = call(srv, "GET", "/api/view/stats?id=%s&set=place:d00:texture&x0=0&y0=0&x1=8&y1=8" % jid)
    assert d["box"] == [0, 0, 8, 8] and d["after"]["rms_all_pct"] == 0.0 and d["left"] == 0.0
    st, d, _ = call(srv, "GET", "/api/view/stats?id=%s&set=place:d35:edge" % jid)
    assert st == 200 and d["after"] is None and d["before"] is None and d["left"] is None        # only the target lens has this place


def test_a_file_that_is_cut_off_is_said_in_words(srv, work):
    jid, w = work
    (w / "restore" / "slim.npz").write_bytes(b"not an archive")
    st, m, _ = call(srv, "GET", "/api/view/meta?id=" + jid)
    assert st == 200 and {s["id"]: s for s in m["sets"]}["place:d00:texture"]["layers"] == ["raw", "target"]
    assert m["unreadable"] == ["restore/slim.npz"]                              # the page says which file, beside the sets
    st, d, _ = call(srv, "GET", "/api/view/pic?id=%s&set=place:d00:texture&layer=after" % jid)
    assert st == 400 and "restore/slim.npz 를 읽지 못했습니다" in d["error"] and "아직 없습니다" not in d["error"]
    st, d, _ = call(srv, "GET", "/api/view/stats?id=%s&set=place:d00:texture" % jid)
    assert st == 200 and d["after"] is None and d["left"] is None
    (w / "restore" / "slim.npz").unlink()                                       # a file that is not there yet is only 'not yet'
    st, m, _ = call(srv, "GET", "/api/view/meta?id=" + jid)
    assert m["unreadable"] == []
    st, d, _ = call(srv, "GET", "/api/view/pic?id=%s&set=place:d00:texture&layer=after" % jid)
    assert st == 400 and "아직 없습니다" in d["error"]


def test_the_page_names_a_place_as_the_verdict_table_does():
    from lensrestore import pipeline as P
    for code, r in (("d00", 0.0), ("d35", 0.35), ("v80", 0.4812), ("h60", 0.6), ("d95", 0.931)):
        assert WT.place_words({"view": code, "r": r}) == P.place_text(code, r)
    assert set(VD.SCENES) == set(P.SCENES) == set(VD.SCENE_WORDS) == set(WT.SCENE_WORDS)


# ---------------------------------------------------------------- the steps tab does not call a failed step done
def chart_folder(w, lens, chart, previews=2):
    d = w / "captures" / (lens + "__nominal") / chart
    for sub in ("infocus", "flat")[:previews]:
        (d / sub).mkdir(parents=True, exist_ok=True)
        (d / sub / "preview_bin4.png").write_bytes(b"png")
    (d / "manifest.json").write_text(json.dumps({"status": "partial"}), encoding="utf-8")
    return d


def test_a_chart_that_was_not_recognised_is_not_a_finished_step(srv):
    jid = make_job(srv)
    w = srv.jobs_dir / "pair_01" / "work"
    w.mkdir(parents=True)
    (w / "job_inputs.json").write_text(json.dumps({"format": 1, "charts": ["dot_grid", "edge_grid", "checker_x", "micro_dot_x"]}), encoding="utf-8")
    for c in ("dot_grid", "edge_grid"):
        chart_folder(w, "slim", c)
    steps = {(s["stage"], s["lens"]): s for s in call(srv, "GET", "/api/watch?id=" + jid)[1]["steps"]}
    ch = steps[("charts", "slim")]
    assert ch["state"] == "part" and "차트 4장 가운데 2장" in ch["summary"]          # two charts of the job have no folder yet
    for c in ("checker_x", "micro_dot_x"):
        chart_folder(w, "slim", c)
    (w / "find" / "slim").mkdir(parents=True)
    for c in ("dot_grid", "edge_grid", "checker_x", "micro_dot_x"):
        (w / "find" / "slim" / (c + ".chart.png")).write_bytes(b"png")
    det = w / "captures" / "slim__nominal" / "detect.json"
    det.write_text(json.dumps({"lens": "slim", "charts": {c: {"rois": {}} for c in ("dot_grid", "edge_grid", "micro_dot_x")}}), encoding="utf-8")
    steps = {(s["stage"], s["lens"]): s for s in call(srv, "GET", "/api/watch?id=" + jid)[1]["steps"]}
    assert steps[("charts", "slim")]["state"] == "done"
    fd = steps[("find", "slim")]                                # the stage wrote its file, and one chart is not in it
    assert fd["state"] == "part" and "4장 가운데 3장만" in fd["summary"]
    assert [n for n in fd["notes"] if n.get("bad")][0]["what"].startswith("알아보지 못한 차트: checker_x.")
    det.write_text(json.dumps({"lens": "slim", "charts": {c: {"rois": {}} for c in ("dot_grid", "edge_grid", "checker_x", "micro_dot_x")}}), encoding="utf-8")
    fd = {(s["stage"], s["lens"]): s for s in call(srv, "GET", "/api/watch?id=" + jid)[1]["steps"]}[("find", "slim")]
    assert fd["state"] == "done" and not fd["notes"] and "차트 4장에서" in fd["summary"]


def test_learning_that_failed_is_not_said_to_go_on_by_itself(srv):
    jid = make_job(srv)
    d = srv.jobs_dir / "pair_01" / "work" / "learn" / "target"
    d.mkdir(parents=True)
    (d / "state.json").write_text("{}", encoding="utf-8")
    words = {}
    for status in ("partial:psf_out_of_time", "failed_returned_template", "ok"):
        (d / "diagnostics.json").write_text(json.dumps({"status": status}), encoding="utf-8")
        words[status] = {(s["stage"], s["lens"]): s for s in call(srv, "GET", "/api/watch?id=" + jid)[1]["steps"]}[("learn", "target")]
    part, failed, ok = words["partial:psf_out_of_time"], words["failed_returned_template"], words["ok"]
    assert part["state"] == "part" and "다시 실행하면 이어서 배웁니다" in part["summary"] and not part["notes"]
    assert failed["state"] == "part" and "이어서" not in failed["summary"] and failed["notes"][0]["bad"] and "failed_returned_template" in failed["notes"][0]["what"]
    assert ok["state"] == "done" and not ok["notes"]


# ---------------------------------------------------------------- the comparison view says only what holds for the pictures it shows
def test_a_verdict_older_than_the_pictures_is_not_shown(srv, work):
    jid, w = work
    m = call(srv, "GET", "/api/view/meta?id=" + jid)[1]
    a = {s["id"]: s for s in m["sets"]}["place:d00:texture"]
    assert a["judged"] and a["pass"] and a["verdict_old"] is False and m["verdict_old"] is False and m["unreadable"] == []
    old = time.time() - 3600.0
    os.utime(w / "result" / "verdict.json", (old, old))       # the restore stage was run again after the judge stage
    m = call(srv, "GET", "/api/view/meta?id=" + jid)[1]
    a = {s["id"]: s for s in m["sets"]}["place:d00:texture"]
    assert not a["judged"] and not a["pass"] and a["why"] == [] and a["verdict_old"] is True and m["verdict_old"] is True


def test_a_place_the_slim_lens_does_not_show_is_said_to_be_left_out(srv, work):
    jid, _w = work
    sets = {s["id"]: s for s in call(srv, "GET", "/api/view/meta?id=" + jid)[1]["sets"]}
    a, b = sets["place:d00:texture"], sets["place:d35:texture"]
    assert a["skip"] is None and a["seen"] == 1.0
    assert b["skip"] == "outside" and b["seen"] == pytest.approx(0.4) and b["layers"] == ["target"]


# ---------------------------------------------------------------- files are moved into place, also while somebody reads them
def test_a_file_move_waits_for_a_reader(tmp_path):
    from lensrestore import pipeline as P
    dst, tmp = tmp_path / "state.json", tmp_path / "state.json.tmp"
    dst.write_text("old", encoding="utf-8")
    tmp.write_text("new", encoding="utf-8")
    reader = open(dst, "rb")                                   # somebody looks at the file (the page, a virus scanner)
    try:
        if os.name == "nt":
            with pytest.raises(PermissionError):
                P._PLAIN_REPLACE(tmp, dst)                     # what Windows does to a plain move
        threading.Timer(0.3, reader.close).start()
        P._replace(tmp, dst)                                   # ...the program's own move waits until the reader is gone
    finally:
        reader.close()
    assert dst.read_text(encoding="utf-8") == "new" and not tmp.exists()
    P._write_text(dst, "newer")
    assert dst.read_text(encoding="utf-8") == "newer"


def test_the_engine_moves_its_files_the_same_way_on_windows(monkeypatch):
    from lensrestore import pipeline as P
    monkeypatch.setattr(os, "replace", P._PLAIN_REPLACE)
    P.patient_replace()
    assert (os.replace is P._replace) == (os.name == "nt")     # elsewhere a file that is read can be moved over as it is
    monkeypatch.setattr(os, "replace", P._replace)
    P.patient_replace()                                        # a second call changes nothing
    assert os.replace is P._replace


def stage_body(name):
    from lensrestore import pipeline as P
    tree = ast.parse(Path(P.__file__).read_text(encoding="utf-8"))
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)


def called(node):
    """the names of the functions a statement calls ('PG.mark' for an attribute)"""
    out = []
    for c in ast.walk(node):
        if isinstance(c, ast.Call):
            f = c.func
            out.append(f.id if isinstance(f, ast.Name) else "%s.%s" % (getattr(f.value, "id", "?"), f.attr) if isinstance(f, ast.Attribute) else "?")
    return out


def saves(stmt, fn):
    """a statement that writes the stage's files: _save_npz itself, or the stage's own save() (which must call it)"""
    own = next((n for n in fn.body if isinstance(n, ast.FunctionDef) and n.name == "save"), None)
    c = called(stmt)
    return "_save_npz" in c or (own is not None and "_save_npz" in called(own) and "save" in c)


def test_the_restore_stage_keeps_every_place_at_once_and_writes_its_file_once():
    fn = stage_body("stage_restore")
    loop = next(n for n in fn.body if isinstance(n, ast.For) and getattr(n.iter, "id", "") == "vs")
    last = [called(s) for s in loop.body[-3:]]                 # the end of the work on one place: said, saved, marked
    assert "say" in last[0] and len(last[1]) == 1 and saves(loop.body[-2], fn) and last[2] == ["PG.mark"]
    after = fn.body[fn.body.index(loop) + 1:]
    assert not any(isinstance(s, ast.Expr) and saves(s, fn) for s in after)                    # no second save of the same arrays
    assert any(isinstance(s, ast.If) and saves(s, fn) for s in after)                          # an empty file only when there is none


def test_the_scene_stage_saves_on_the_way_and_is_not_done_before_its_file_is_written():
    fn = stage_body("stage_scenes")
    block = next(n for n in fn.body if isinstance(n, ast.If) and getattr(n.test, "id", "") == "todo")
    loop = next(n for n in block.body if isinstance(n, ast.For))
    kept = [s for s in loop.body if isinstance(s, ast.If) and saves(s, fn)]
    assert len(kept) == 2                                      # out of time, and every half minute
    marks = [s for s in block.body if isinstance(s, ast.Expr) and called(s)[:1] == ["PG.mark"]]
    first = marks[-1].value.args[0]                            # the mark after the last window names a part below the whole
    assert isinstance(first, ast.BinOp) and isinstance(first.op, ast.Sub) and 0 < first.right.value < 1
    tail = fn.body[fn.body.index(block) + 1:]
    assert isinstance(tail[0], ast.If) and saves(tail[0], fn) and called(tail[1]) == ["PG.mark"]


# ---------------------------------------------------------------- the page itself
def test_every_part_the_page_script_asks_for_is_on_the_page():
    page = UI.PAGE.read_text(encoding="utf-8")
    html, script = page.split("<script>", 1)
    there = set(re.findall(r'\bid="([A-Za-z0-9_\-]+)"', html)) | set(re.findall(r'id="([A-Za-z0-9_\-]+)"', script))      # the second: parts the script builds
    asked = set(re.findall(r'\$\("#([A-Za-z0-9_\-]+)"', script))
    assert asked and not (asked - there), sorted(asked - there)
    for name in ("btnRun", "btnRunPart", "liveBox", "lvBar", "lvStepGauge", "runBar", "runAlive", "watchBody", "vwGrid", "vwMap", "vwMini", "vwStats"):
        assert name in there, name
    tabs = re.findall(r'data-tab="(\w+)"', html)
    assert tabs.index("run") < tabs.index("watch") < tabs.index("result") < tabs.index("view")
    assert all('id="tab-%s"' % t in html for t in tabs)


def test_the_page_runs_the_whole_flow_with_one_button():
    script = UI.PAGE.read_text(encoding="utf-8").split("<script>", 1)[1]
    assert '$("#btnRun").onclick = () => runFlow(STAGES[0], STAGES[STAGES.length - 1]);' in script
    assert "/api/watch?id=" in script and "/api/view/meta?id=" in script and "/api/view/stats?id=" in script and "/api/view/pic?id=" in script


def test_two_job_files_of_one_folder_are_told_apart(srv, tmp_path):
    other = tmp_path / "elsewhere" / "pair_x"
    shutil.copytree(TEMPLATE, other)
    (other / "job_b.yaml").write_text((other / "job.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    assert call(srv, "POST", "/api/jobs/add", {"path": str(other)})[0] == 200
    st, d, _ = call(srv, "POST", "/api/jobs/add", {"path": str(other / "job_b.yaml")})
    assert st == 200
    assert sorted(j["name"] for j in call(srv, "GET", "/api/jobs")[1]["jobs"]) == ["pair_x", "pair_x (job_b.yaml)"]
    assert call(srv, "GET", "/api/job?id=" + d["id"])[1]["name"] == "pair_x (job_b.yaml)"


# ---------------------------------------------------------------- the words of the page for the sign of life (run in node when it is there)
def page_function(script, start, end):
    return script[script.index(start):script.index(end)]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_tells_alive_from_working(tmp_path):
    script = UI.PAGE.read_text(encoding="utf-8").split("<script>", 1)[1]
    js = (page_function(script, "function clock(s) {", "function applyRun(st) {") + page_function(script, "function alive(st) {", "const STUCK_WORDS")
          + "const run = (live, kind) => alive({running: true, kind: kind || 'run', live: live});\n"
          + "console.log(JSON.stringify(["
          + "run({sign_s: 3, idle_s: 2, cpu: 0.8, beats: true}), run({sign_s: 3, idle_s: 2, cpu: 0.0, beats: true}),"
          + "run({sign_s: 4, idle_s: 75, cpu: 0.0, beats: true}), run({sign_s: 4, idle_s: 400, cpu: 0.0, beats: true}),"
          + "run({sign_s: 30, idle_s: 30, cpu: null, beats: true}), run({sign_s: 120, idle_s: 120, cpu: null, beats: true}),"
          + "run({sign_s: 5, idle_s: null, cpu: null, beats: false}), run({sign_s: 5, quiet_s: 200, idle_s: 200, cpu: 0.0, beats: true}, 'setup'),"
          + "alive({running: false, live: {sign_s: 1}})]));\n")
    f = tmp_path / "alive.js"
    f.write_text(js, encoding="utf-8")
    out = subprocess.run(["node", str(f)], capture_output=True, timeout=60)
    assert out.returncode == 0, out.stderr.decode("utf-8", "replace")
    busy, lazy, amber, red, waiting, silent, plain, setup, over = json.loads(out.stdout.decode("utf-8"))
    assert busy[0] == "ok" and busy[1].startswith("계산 중") and "0.8 코어" in busy[1]
    assert lazy[0] == "ok" and lazy[1].startswith("살아 있음")            # it answers and uses no processor: not called working
    assert amber[0] == "warn" and "프로세서를 거의 쓰지 않고" in amber[1]
    assert red[0] == "bad" and red[2] == "idle"
    assert waiting[0] == "warn" and silent[0] == "bad" and silent[2] == "quiet"
    assert plain[0] == "ok" and plain[1].startswith("살아 있음")          # no beats to tell by: alive is all that is said
    assert setup[0] == "ok" and "큰 파일" in setup[1]                     # the installer waits for its downloads
    assert over == ["", "", ""]
