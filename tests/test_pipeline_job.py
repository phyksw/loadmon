# -*- coding: utf-8 -*-
"""The job file, the order of the stages, the work-folder rules, the slim-lens windows and the verdict rule
(no learning, no graphics card: a few seconds; the design stage is run on two small test lenses)."""
import json
import os
import sys
import types
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lensrestore import pipeline as P  # noqa: E402

SENSOR = "name: test\nwidth_px: 4000\nheight_px: 3000\npixel_pitch_um: 2.0\nspectral: {}\n"
JOB = "work: out\nsensor: s.yaml\ntarget: {design: a.zmx}\nslim: {design: b.seq}\nspec: {mtf_lp_mm: 60}\n"


def built(job, *folders):
    """pretend a stage has written results there (an empty folder does not count as a result)"""
    for d in folders:
        (job.work / d).mkdir(parents=True, exist_ok=True)
        (job.work / d / "result.bin").write_text("x", encoding="utf-8")


def write_job(tmp_path, text, sensor=SENSOR):
    (tmp_path / "s.yaml").write_text(sensor, encoding="utf-8")
    f = tmp_path / "job.yaml"
    f.write_text(text, encoding="utf-8")
    return f


def test_job_reads_paths_relative_to_the_job_file(tmp_path):
    f = write_job(tmp_path, "work: out\nsensor: s.yaml\ntarget: {design: a.zmx}\nslim: {design: b.seq, spec: {efl_mm: 5.0}}\nspec: {mtf_lp_mm: 60}\n")
    job = P.Job(f)
    assert job.work == (tmp_path / "out").resolve()
    assert job.lenses["target"]["design"] == (tmp_path / "a.zmx").resolve()
    assert job.lenses["slim"]["spec"] == {"efl_mm": 5.0}
    assert job.spec["pass_ratio"] == 0.90 and job.spec["overshoot_limit_pct"] == 1.0
    assert job.lens_file("slim") == job.work / "lenses" / "slim.yaml"
    assert job.unit_dir("target") == job.work / "captures" / "target__nominal"
    job.activate()
    assert os.environ["LENSRESTORE_SENSOR"] == str((tmp_path / "s.yaml").resolve())
    assert job.work.is_dir()


@pytest.mark.parametrize("text", ["work: out\ntarget: {design: a}\nslim: {design: b}\nspec: {mtf_lp_mm: 60}\n",
                                  "sensor: s.yaml\nslim: {design: b}\nspec: {mtf_lp_mm: 60}\n",
                                  "sensor: s.yaml\ntarget: {design: a}\nslim: {design: b}\n"])
def test_job_says_what_is_missing(tmp_path, text):
    with pytest.raises(SystemExit):
        P.Job(write_job(tmp_path, text))


@pytest.mark.parametrize("text, word", [
    (JOB.replace("spec: {mtf_lp_mm: 60}", "spec: {mtf_lp_mm: 60, postion_limit_px: 0.5}"), "postion_limit_px"),
    (JOB + "compute: {thread: 2}\n", "thread"),
    (JOB + "restore: {side_lobe: false}\n", "side_lobe"),
    (JOB + "material: [x.agf]\n", "material"),
    (JOB.replace("slim: {design: b.seq}", "slim: {design: b.seq, desing: c.seq}"), "desing"),
])
def test_a_misspelled_name_in_the_job_file_is_refused(tmp_path, text, word):
    with pytest.raises(SystemExit) as e:
        P.Job(write_job(tmp_path, text))
    assert word in str(e.value) and "templates/my_job/job.yaml" in str(e.value)


@pytest.mark.parametrize("spec", ["{mtf_lp_mm: 60, pass_ratio: 90}", "{mtf_lp_mm: 60, goal_ratio: 0}", "{mtf_lp_mm: 0}",
                                  "{mtf_lp_mm: 60, overshoot_limit_pct: -1}", "{mtf_lp_mm: 60, position_limit_px: 0}"])
def test_values_of_the_wrong_kind_are_refused(tmp_path, spec):
    with pytest.raises(SystemExit):
        P.Job(write_job(tmp_path, JOB.replace("{mtf_lp_mm: 60}", spec)))


@pytest.mark.parametrize("text, word", [
    ("work: out\nsensor: s.yaml\ntarget: a.zmx\nslim: {design: b.seq}\nspec: {mtf_lp_mm: 60}\n", "target"),   # a lens as one string
    (JOB.replace("{mtf_lp_mm: 60}", "{mtf_lp_mm: 60, pass_ratio: 90%}"), "pass_ratio"),
    (JOB.replace("{mtf_lp_mm: 60}", "{mtf_lp_mm: 60 lp/mm}"), "mtf_lp_mm"),
    (JOB + "compute: {threads: four}\n", "threads"),
    (JOB + "compute: {device: tpu}\n", "device"),
    (JOB + "charts: dot_grid\n", "charts"),
    (JOB + "restore: {side_lobe_clamp: maybe}\n", "side_lobe_clamp"),
    (JOB + "restore: {strength: strong}\n", "strength"),
    (JOB + "materials: 5\n", "materials"),
    (JOB.replace("slim: {design: b.seq}", "slim: {design: b.seq, spec: [2.0]}"), "slim.spec"),
    (JOB.replace("slim: {design: b.seq}", "slim: {design: b.seq, spec: {field_r: [0, 1], cra_deg_by_field: [0, big]}}"), "cra_deg_by_field"),
    (JOB + "compute:\n\tthreads: 2\n", "줄"),                                   # a tab in the indentation
])
def test_values_and_forms_of_the_wrong_kind_stop_with_a_message(tmp_path, text, word):
    with pytest.raises(SystemExit) as e:
        P.Job(write_job(tmp_path, text))
    assert word in str(e.value)


def test_empty_values_take_the_defaults(tmp_path):
    text = ("work:\nsensor: s.yaml\ntarget: {design: a.zmx, spec: {efl_mm: }}\nslim: {design: b.seq}\nspec: {mtf_lp_mm: 60, pass_ratio: }\n"
            "restore: {side_lobe_clamp: , strength: }\ncompute: {threads: , device: , minutes_per_stage: }\n")
    job = P.Job(write_job(tmp_path, text))
    assert job.work == (tmp_path / "work").resolve() and job.spec["pass_ratio"] == 0.90
    assert job.restore["side_lobe_clamp"] is True and job.restore["strength"] == "edge" and job.lenses["target"]["spec"] == {}
    assert job.compute["threads"] == 4 and job.compute["device"] == "auto" and job.compute["minutes_per_stage"] == 7.0


def test_files_saved_by_a_windows_editor(tmp_path):
    f = write_job(tmp_path, JOB)
    f.write_bytes(("# 한글 설명\n" + JOB).encode("cp949"))           # the Korean code page
    assert P.Job(f).spec["mtf_lp_mm"] == 60.0
    f.write_bytes(b"\xff\xfe" + ("# 한글 설명\n" + JOB).encode("utf-16-le"))
    assert P.Job(f).spec["mtf_lp_mm"] == 60.0
    (tmp_path / "s.yaml").write_bytes(("# 한글 설명\n" + SENSOR).encode("cp949"))
    with pytest.raises(SystemExit) as e:                               # the sensor file is also read by other parts as UTF-8
        P.Job(f).activate()
    assert "UTF-8" in str(e.value)
    with pytest.raises(SystemExit) as e:
        P.Job(tmp_path / "no_such_job.yaml")
    assert "no_such_job.yaml" in str(e.value)


def test_the_design_stage_names_a_missing_material(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "design"))
    import helpers as H
    from test_export import front_stop_lens
    lens = front_stop_lens()                                           # named glasses N-BK7 and POLY1, no catalog given
    H.save(tmp_path / "a.zmx", H.write_zmx(lens, {"N-BK7": "N-BK7", "POLY1": "POLY1"}), "utf-16")
    job = P.Job(write_job(tmp_path, JOB))
    with pytest.raises(SystemExit) as e:
        P.stage_design(job, "target")
    assert "재질" in str(e.value) and "materials" in str(e.value) and "a.zmx" in str(e.value)


def test_the_design_stage_says_how_the_lens_reads_and_what_to_doubt_at_a_ray_trace_stop(tmp_path, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "design"))
    import helpers as H
    from test_trace_robust import dome_lens
    job = P.Job(write_job(tmp_path, JOB))
    # a lens the trace cannot follow to its largest field: the stop comes with the readings that are not confirmed
    H.save(tmp_path / "b.seq", H.write_seq(dome_lens([0.0, 10.0, 20.0, 28.0], back_q=0.5), sps_style="numbers"))
    with pytest.raises(SystemExit) as e:
        P.stage_design(job, "slim")
    text = str(e.value)
    assert text.startswith("멈춤 (slim 렌즈 설계 파일 b.seq): 파일의 가장 큰 화각 (28.00도) 의 주광선이 상면에 닿지 않습니다")
    assert "\n[판독 점검] 설계 파일을 설계 프로그램과 다르게 읽었을 때도 광선추적이 이렇게 멈춥니다" in text
    assert "항목과 주의 3건" in text and "unverified keyword SPS QCN: 면 5 (LENS BACK)" in text
    assert not (tmp_path / "out" / "lenses" / "slim.sheet.txt").exists()
    # a lens that is read and traced: one verdict line on the screen, the same block at the head of the sheet
    H.save(tmp_path / "a.zmx", H.write_zmx(H.perfect_lens()), "utf-16")
    capsys.readouterr()
    P.stage_design(job, "target")
    said = [t for t in capsys.readouterr().out.splitlines() if "[판독 점검]" in t]
    assert len(said) == 1 and "target: [판독 점검] 크게 잘못 읽은 흔적이 없습니다." in said[0]
    sheet = (tmp_path / "out" / "lenses" / "target.sheet.txt").read_text(encoding="utf-8").splitlines()
    assert sum(t.startswith("[판독 점검]") for t in sheet) == 1
    assert said[0].endswith(next(t for t in sheet if t.startswith("[판독 점검]")))
    import json
    saved = tmp_path / "out" / "lenses" / "target.sheet.json"
    assert json.loads(saved.read_text(encoding="utf-8"))["reading_check"]["level"] == "ok"
    # a lens to look at: the screen has no reading record, so the line names the sheet file that has it
    H.save(tmp_path / "a.zmx", H.write_zmx(dome_lens([0.0, 10.0, 20.0], back_q=0.5)), "utf-16")
    P.stage_design(job, "target")
    said = capsys.readouterr().out
    assert "target: [판독 점검] 확인이 필요합니다." in said
    assert "확인표 target.sheet.txt 의 [읽기 기록] 의 '확인 안 된 키워드' 줄" in said
    assert json.loads(saved.read_text(encoding="utf-8"))["reading_check"]["level"] == "compare"


def test_a_lens_file_with_the_stop_inside_reaches_the_engine_in_the_form_it_reads(tmp_path, capsys):
    """A lens file of this program is used unchanged.  One written by hand with the stop inside (no plane for the
    rays to start from, the beam given as a pupil diameter) is written again from the lens as it was read, so the
    picture engine traces the lens of the check sheet."""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "design"))
    import copy
    import yaml
    import helpers as H
    from lensrestore.design import export as EX
    from lensrestore.design.trace import OpticalModel
    lens = H.triplet_stop_inside()
    doc = EX.to_renderer_doc(lens)[0]
    job = P.Job(write_job(tmp_path, JOB.replace("a.zmx", "a.yaml")))
    src = tmp_path / "a.yaml"

    def run(d):
        src.write_text(yaml.safe_dump(d, sort_keys=False, allow_unicode=True), encoding="utf-8")
        capsys.readouterr()
        assert P.stage_design(job, "target") == 0
        return capsys.readouterr().out, yaml.safe_load(job.lens_file("target").read_text(encoding="utf-8"))

    said, out = run(doc)                                               # as this program writes it: unchanged
    assert job.lens_file("target").read_bytes() == src.read_bytes() and "다시 써서" not in said
    hand = copy.deepcopy(doc)
    hand["surfaces"].pop(0)
    hand["aperture"] = {"epd_mm": 10.0}
    said, out = run(hand)
    assert "다시 써서 씁니다" in said and out["surfaces"][0]["role"] == EX.LAUNCH_ROLE
    assert set(out["aperture"]) == {"stop_diameter_mm", "entrance_pupil_diameter_mm"}
    assert out["aperture"]["stop_diameter_mm"] == pytest.approx(2.0 * OpticalModel(lens).r_stop, rel=1e-9)
    both = copy.deepcopy(doc)                                          # a pupil diameter beside the plane: two readings
    both["aperture"]["epd_mm"] = 10.0
    said, out = run(both)
    assert "다시 써서 씁니다" in said and "epd_mm" not in out["aperture"]
    assert out["aperture"]["stop_diameter_mm"] == pytest.approx(doc["aperture"]["stop_diameter_mm"], rel=1e-12)


def test_stage_order():
    full = P.plan()
    assert full[0] == ("design", None) and full[-1] == ("judge", None)
    assert [s for s, _ in full].count("prepare") == 2
    assert full.index(("find", "slim")) < full.index(("windows", "target"))
    assert P.plan("learn", "restore") == [("learn", "target"), ("learn", "slim"), ("scenes", "target"), ("scenes", "slim"), ("restore", None)]


def test_a_sensor_file_with_a_missing_entry_or_another_pixel_count_is_refused_at_once(tmp_path):
    with pytest.raises(SystemExit) as e:
        P.Job(write_job(tmp_path, JOB, "width_px: 4000\nheight_px: 3000\npixel_pitch_um: 2.0\n")).activate()
    assert "name" in str(e.value) and "spectral" in str(e.value)
    with pytest.raises(SystemExit) as e:
        P.Job(write_job(tmp_path, JOB, SENSOR.replace("4000", "8000"))).activate()
    assert "4000 x 3000" in str(e.value)


def test_inputs_may_be_corrected_until_something_is_built_from_them(tmp_path):
    f = write_job(tmp_path, JOB)
    P.Job(f).activate()                                              # the design files are not there yet: nothing is recorded for them
    (tmp_path / "a.zmx").write_text("lens A", encoding="utf-8")
    (tmp_path / "b.seq").write_text("lens B, first try", encoding="utf-8")
    job = P.Job(f).activate()
    (job.work / "lenses").mkdir()
    (job.work / "lenses" / "slim.yaml").write_text("made from the first try", encoding="utf-8")
    (tmp_path / "b.seq").write_text("lens B, corrected", encoding="utf-8")
    P.Job(f).activate()                                              # only the design stage has run: accepted ...
    assert not (job.work / "lenses" / "slim.yaml").exists()         # ... and the lens file of the first try is gone
    f.write_text(JOB.replace("mtf_lp_mm: 60", "mtf_lp_mm: 80") + "restore: {side_lobe_clamp: false}\n", encoding="utf-8")
    P.Job(f).activate()                                              # another spec or option is never an 'other input'


def test_a_work_folder_never_mixes_two_lenses(tmp_path):
    f = write_job(tmp_path, JOB)
    (tmp_path / "a.zmx").write_text("lens A", encoding="utf-8")
    (tmp_path / "b.seq").write_text("lens B", encoding="utf-8")
    job = P.Job(f).activate()
    built(job, "tables/slim", "tables/target", "learn/target")
    P.Job(f).activate()                                              # the same inputs again: fine
    (tmp_path / "b.seq").write_text("another lens", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        P.Job(f).activate()
    assert "얇은 렌즈" in str(e.value) and "--lens slim" in str(e.value)
    P.clean(f, lens="slim")
    assert not (job.work / "tables" / "slim").exists() and (job.work / "tables" / "target").exists()
    P.Job(f).activate()                                              # the slim lens is free, the target lens kept its results
    (tmp_path / "s.yaml").write_text(SENSOR.replace("2.0", "1.6"), encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        P.Job(f).activate()
    assert "센서" in str(e.value)
    P.clean(f, everything=True)
    P.Job(f).activate()


def test_a_folder_of_results_without_a_record_is_not_trusted(tmp_path):
    f = write_job(tmp_path, JOB)
    (tmp_path / "out" / "captures").mkdir(parents=True)             # results of some earlier program version
    (tmp_path / "out" / "captures" / "shot.npy").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        P.Job(f).activate()
    assert "프로그램 판" in str(e.value)


def test_a_catalog_folder_is_known_by_its_contents(tmp_path):
    cat = tmp_path / "cat"
    cat.mkdir()
    (cat / "x.agf").write_text("NM GLASS_A 1.50", encoding="utf-8")
    f = write_job(tmp_path, JOB + "materials: [cat]\n")
    (tmp_path / "a.zmx").write_text("lens A", encoding="utf-8")
    (tmp_path / "b.seq").write_text("lens B", encoding="utf-8")
    job = P.Job(f).activate()
    built(job, "tables/slim")
    (cat / "notes.txt").write_text("not a catalog", encoding="utf-8")
    P.Job(f).activate()                                              # a file that is no catalog changes nothing
    (cat / "x.agf").write_text("NM GLASS_A 1.60", encoding="utf-8")  # same length, other glass
    with pytest.raises(SystemExit):
        P.Job(f).activate()


def test_too_short_a_stage_time_is_refused(tmp_path):
    with pytest.raises(SystemExit):
        P.Job(write_job(tmp_path, JOB + "compute: {minutes_per_stage: 1}\n"))


def test_stage_memory_survives_a_cut_file_and_other_inputs(tmp_path):
    f = tmp_path / "m.npz"
    P._save_npz(f, {"a": np.arange(3)}, "k1")
    assert list(P._load_npz(f, "k1")) == ["a"]
    assert P._load_npz(f, "k2") == {}                                # made from other inputs: done again
    f.write_bytes(f.read_bytes()[:40])
    assert P._load_npz(f, "k1") == {}                                # cut off by a stop: done again
    assert not (tmp_path / "m.tmp.npz").exists()


def test_files_are_strict_json(tmp_path):
    import json
    P._write_json(tmp_path / "x.json", {"a": float("nan"), "b": [np.float32(1.5), float("inf")], "c": np.int64(3), "d": np.bool_(True)})

    def refuse(token):
        raise AssertionError(token)
    assert json.loads((tmp_path / "x.json").read_text(encoding="utf-8"), parse_constant=refuse) == {"a": None, "b": [1.5, None], "c": 3, "d": True}


def test_place_names_carry_the_real_radius():
    assert P.place_text("d00", 0.0) == "화면 중심"
    assert P.place_text("d95", 0.9284) == "반대각의 0.93"
    assert P.place_text("v80", 0.48) == "세로 0.80 (반대각의 0.48)"


# ------------------------------------------------------------------------------------------------- the slim-lens windows
SENSOR_CFG = {"width_px": 4000, "height_px": 3000, "test_mode": {"native_window_px": 256, "native_window_fields": [0.0, 0.35, 0.6, 0.8, 0.95]}}


def slim_views_for(monkeypatch, scale):
    """slim_views with the two learned lens descriptions replaced by a plain magnification of the slim image per colour"""
    from lensrestore.engine.restoration.v1 import remap as RM
    lens = types.SimpleNamespace(sensor=types.SimpleNamespace(width_px=4000, height_px=3000), n_channels=3)

    def remap(ls, lt, c, xs, ys, **kw):
        X, Y = np.meshgrid(np.asarray(xs, float), np.asarray(ys, float))
        return 1999.5 + scale[c] * (X - 1999.5), 1499.5 + scale[c] * (Y - 1499.5)
    monkeypatch.setattr(P, "_states", lambda job: (lens, lens))
    monkeypatch.setattr(RM, "remap_positions", remap)
    vs = P.views_of(SENSOR_CFG)
    return vs, P.slim_views(None, vs), remap


@pytest.mark.parametrize("scale", [(1.0, 1.0, 1.0), (0.7, 0.7, 0.7), (0.7, 0.701, 0.699), (1.1, 1.1, 1.1)])
def test_the_slim_window_holds_the_source_of_the_scored_box(monkeypatch, scale):
    vs, sv, remap = slim_views_for(monkeypatch, scale)
    assert [v["view"] for v in sv] == [v["view"] for v in vs] and len(sv) == 5
    for v, s in zip(vs, sv):
        n0, box = v["score_box_native"], s["box"]
        assert [box[0] + s["score_box"][0], box[1] + s["score_box"][1], box[0] + s["score_box"][2], box[1] + s["score_box"][3]] == n0
        assert 0 <= box[0] < box[2] <= 4000 and 0 <= box[1] < box[3] <= 3000 and max(box[2] - box[0], box[3] - box[1]) <= P.MAX_WINDOW_PX
        if s["skip"]:
            continue
        for c in range(3):                                            # every source of the scored box (+ surround) that is on the sensor
            px, py = remap(None, None, c, np.arange(n0[0] - 32, n0[2] + 32), np.arange(n0[1] - 32, n0[3] + 32))
            on = (px >= 0) & (px <= 3999) & (py >= 0) & (py <= 2999)
            assert (px[on] >= box[0]).all() and (px[on] <= box[2] - 1).all() and (py[on] >= box[1]).all() and (py[on] <= box[3] - 1).all()
    if max(scale) <= 1.0:
        assert all(s["skip"] is None and s["seen"] == 1.0 for s in sv)      # a slim image that is not larger loses nothing
    if min(scale) == 1.0:                                                   # equal lenses: the windows of before, a few pixels wider
        for v, s in zip(vs, sv):
            assert s["box"][0] <= v["box"][0] and s["box"][1] <= v["box"][1] and s["box"][2] >= v["box"][2] and s["box"][3] >= v["box"][3]
            assert all(abs(a - b) <= 9 for a, b in zip(s["box"], v["box"]))


def test_a_place_the_slim_lens_does_not_show_is_left_out(monkeypatch):
    _, sv, _ = slim_views_for(monkeypatch, (1.05, 1.05, 1.05))              # slim image 5 % larger: the corner falls off its sensor
    corner = [s for s in sv if s["view"] == "d95"][0]
    assert corner["skip"] == "outside" and corner["seen"] < P.SEEN_MIN
    assert all(s["skip"] is None for s in sv if s["view"] in ("d00", "d35"))


def test_a_place_the_two_lenses_put_too_far_apart_is_left_out(monkeypatch):
    _, sv, _ = slim_views_for(monkeypatch, (0.5, 0.5, 0.5))                 # far beyond any real pair
    assert any(s["skip"] == "apart" for s in sv) and [s for s in sv if s["view"] == "d00"][0]["skip"] is None


# ------------------------------------------------------------------------------------------------------- the verdict rule
def row(**kw):
    r = {"mtf_mark": "P", "overshoot_pct": {"R": 0.3, "G": 0.2, "B": 0.4}, "ripple_vs_limit": {"R": 0.5, "G": 0.4, "B": 0.6},
         "position_shift_px": 0.2, "brightness_vs_centre_pct": [0.1, -0.2, 0.1]}
    r.update(kw)
    return r


def test_the_verdict_rule():
    spec = {"position_limit_px": None, "brightness_limit_pct": None}
    assert P.verdict_reasons(row(), spec, 1.0) == []
    assert P.verdict_reasons(row(mtf_mark="F"), spec, 1.0) == ["MTF"]
    assert P.verdict_reasons(row(mtf_mark="?"), spec, 1.0)[0].startswith("MTF 불확실")      # within the spread of the limit: no pass
    assert P.verdict_reasons(row(overshoot_pct={"R": 1.2, "G": 0.2, "B": 0.4}), spec, 1.0) == ["넘침"]
    assert P.verdict_reasons(row(overshoot_pct={"R": 1.2, "G": 0.2, "B": 0.4}), spec, 2.0) == []
    assert P.verdict_reasons(row(ripple_vs_limit={"R": 1.01, "G": 0.4, "B": 0.6}), spec, 1.0) == ["물결"]
    assert P.verdict_reasons(row(overshoot_pct={}, ripple_vs_limit={}), spec, 1.0) == ["경계를 읽지 못함"]      # no edge found is never a pass
    assert P.verdict_reasons(row(position_shift_px=0.9), spec, 1.0) == []                 # shown only ...
    lim = {"position_limit_px": 0.5, "brightness_limit_pct": 1.0}
    assert P.verdict_reasons(row(position_shift_px=0.9), lim, 1.0) == ["위치"]              # ... unless the job gives a limit
    assert P.verdict_reasons(row(brightness_vs_centre_pct=[0.1, -1.4, 0.2]), lim, 1.0) == ["밝기"]


# ------------------------------------------------------------------------------------------------------- the whole run
def test_run_repeats_a_stage_that_ran_out_of_time_and_stops_at_a_failure(monkeypatch):
    calls = []
    script = {"prepare:target": [3, 3, 0], "learn:slim": [1]}

    def fake(cmd):
        assert cmd[1:5] == ["-m", "lensrestore", "stage", "job.yaml"]
        key = cmd[5] + (":" + cmd[7] if len(cmd) > 6 else "")
        calls.append(key)
        seq = script.get(key, [0])
        return seq.pop(0) if len(seq) > 1 else seq[0]
    monkeypatch.setattr(P.subprocess, "call", fake)
    assert P.run_all("job.yaml") == 1                               # the failure of a stage is the result of the run
    assert calls[0] == "design" and calls.count("prepare:target") == 3 and calls[-1] == "learn:slim"
    assert not any(c.startswith(("scenes", "restore", "judge")) for c in calls)
    monkeypatch.setattr(P.subprocess, "call", lambda cmd: 3)        # a stage that never finishes: not 'run again' for ever
    assert P.run_all("job.yaml", max_repeats=4) == 2
    monkeypatch.setattr(P.subprocess, "call", lambda cmd: 0)
    assert P.run_all("job.yaml", first="restore") == 0


def test_a_design_file_that_is_away_for_a_moment_does_not_open_the_door(tmp_path):
    f = write_job(tmp_path, JOB)
    (tmp_path / "a.zmx").write_text("lens A", encoding="utf-8")
    (tmp_path / "b.seq").write_text("lens B", encoding="utf-8")
    job = P.Job(f).activate()
    built(job, "tables/slim")
    (tmp_path / "b.seq").unlink()
    P.Job(f).activate()                                              # the file is away: nothing can be said, nothing is forgotten
    (tmp_path / "b.seq").write_text("another lens", encoding="utf-8")
    with pytest.raises(SystemExit):
        P.Job(f).activate()                                          # it comes back as another lens: refused as before


def test_what_the_job_says_about_a_lens_is_checked_when_it_is_read(tmp_path):
    ok = "slim: {design: b.seq, spec: {fno_working: 2.0, field_r: [0, 0.5, 1.0], cra_deg_by_field: [0, 15, 28]}}\n"
    P.Job(write_job(tmp_path, JOB.replace("slim: {design: b.seq}\n", ok)))
    for bad in ("spec: {fnumber: 2.0}", "spec: {cra_deg_by_field: [0, 15, 28]}", "spec: {field_r: [0, 0.5], cra_deg_by_field: [0, 15, 28]}",
                "spec: {field_r: [0, 0.5, 0.4], cra_deg_by_field: [0, 15, 28]}", "spec: {field_r: [0, 2.5, 5.0], cra_deg_by_field: [0, 15, 28]}"):
        with pytest.raises(SystemExit):
            P.Job(write_job(tmp_path, JOB.replace("slim: {design: b.seq}\n", "slim: {design: b.seq, %s}\n" % bad)))
    with pytest.raises(SystemExit):                                  # a design inside the folder the program writes and clears
        P.Job(write_job(tmp_path, JOB.replace("b.seq", "out/lenses/slim.yaml")))
    with pytest.raises(SystemExit):
        P.Job(write_job(tmp_path, JOB + "compute: {gpu_fraction: 40}\n"))


def test_an_emptied_folder_and_a_changed_chart_list(tmp_path):
    f = write_job(tmp_path, JOB)
    (tmp_path / "a.zmx").write_text("lens A", encoding="utf-8")
    (tmp_path / "b.seq").write_text("lens B", encoding="utf-8")
    job = P.Job(f).activate()
    built(job, "captures/slim__nominal", "tables/slim")
    f.write_text(JOB + "charts: [dot_grid, edge_grid]\n", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        P.Job(f).activate()
    assert "차트 목록" in str(e.value) and "--all" in str(e.value) and "렌즈 표는 남습니다" in str(e.value)
    P.clean(f)                                                       # the plain clean keeps the tables and frees the chart list
    P.Job(f).activate()
    assert (job.work / "tables" / "slim" / "result.bin").exists()
    P.clean(f, lens="slim")
    (job.work / "tables").mkdir(exist_ok=True)                       # empty folders left behind are not results
    (tmp_path / "s.yaml").write_text(SENSOR.replace("2.0", "1.6"), encoding="utf-8")
    P.Job(f).activate()


def sheet_beside(folder, first_order=None):
    """a job whose work folder holds the check sheet of the target lens with these first-order numbers (None: no sheet)"""
    (folder / "lenses").mkdir(parents=True, exist_ok=True)
    if first_order is not None:
        (folder / "lenses" / "target.sheet.json").write_text(json.dumps({"first_order": first_order}), encoding="utf-8")
    return types.SimpleNamespace(work=folder, lens_file=lambda r: folder / "lenses" / (r + ".yaml"))


def test_the_tables_are_not_built_for_another_lens_than_the_one_of_the_sheet(tmp_path):
    """the design check and the picture engine follow the marginal ray of the same lens file each on its own: an
    F-number that differs means the engine would compute another lens, for an hour"""
    job = sheet_beside(tmp_path, {"fno_working": 1.9, "fno_paraxial": 2.0, "fno_paraxial_working": 2.0})
    near = 1.9 * (1.0 + 0.9 * P.SAME_LENS_FNO)
    assert P.same_lens_check(job, "target", engine_fno=near) == near
    with pytest.raises(SystemExit) as e:
        P.same_lens_check(job, "target", engine_fno=1.05)
    text = str(e.value)
    assert "F수 (1.05)" in text and "F수 (1.9, 근축 2)" in text and "프로그램의 한계" in text and "target.sheet.txt" in text
    with pytest.raises(SystemExit) as e:
        P.same_lens_check(job, "target", engine_fno=float("nan"))
    assert "계산 못 함" in str(e.value)
    # the design check lost its own marginal ray: the paraxial number is what is left, and the real F-number may differ
    # from it by the aberration of the pupil (a fast lens: several per cent), so only a gross difference stops
    job = sheet_beside(tmp_path, {"fno_working": "nan", "fno_paraxial": 2.0})
    assert P.same_lens_check(job, "target", engine_fno=2.02) == 2.02
    assert P.same_lens_check(job, "target", engine_fno=2.2) == 2.2
    with pytest.raises(SystemExit) as e:
        P.same_lens_check(job, "target", engine_fno=1.0)
    assert "근축 F수 (2;" in str(e.value) and "15 %" in str(e.value)
    # no sheet beside the lens file, or one without the numbers: nothing to compare with, but a number is needed
    assert P.same_lens_check(sheet_beside(tmp_path / "x"), "target", engine_fno=0.5) == 0.5
    assert P.same_lens_check(sheet_beside(tmp_path / "y", {"efl_mm": 5.0}), "target", engine_fno=0.5) == 0.5
    with pytest.raises(SystemExit) as e:
        P.same_lens_check(sheet_beside(tmp_path / "x"), "target", engine_fno=float("nan"))
    assert "F수를 정하지 못했습니다" in str(e.value)


def test_a_lens_file_the_engine_does_not_take_is_said_as_such(tmp_path, monkeypatch):
    from lensrestore.engine.data import chart_zoo as CZ

    def refuse(path):
        raise NotImplementedError("a surface of a kind the engine does not trace")

    monkeypatch.setattr(CZ, "nominal_working_fno", refuse)
    with pytest.raises(SystemExit) as e:
        P.same_lens_check(sheet_beside(tmp_path, {"fno_working": 2.0}), "target")
    assert "받지 않습니다 (a surface of a kind the engine does not trace)" in str(e.value) and "target.sheet.txt" in str(e.value)


def test_a_lens_file_left_by_another_version_is_read_again_before_the_step_stops():
    """sheet and engine do not agree: the design file is read once more, and only a difference that stays stops the step"""
    calls = {"check": 0, "read": 0}

    def check_then_fine(job, role):
        calls["check"] += 1
        if calls["check"] == 1:
            raise SystemExit("first look")
        return 2.0

    def read(job, role):
        calls["read"] += 1
        return 0

    now = P.LENS_READING
    assert P.lens_of_the_sheet(None, "target", check=check_then_fine, read=read, reading=now) == 2.0
    assert calls == {"check": 2, "read": 1}
    calls.update(check=1, read=0)                                # the two agree at once: nothing is read again
    assert P.lens_of_the_sheet(None, "target", check=check_then_fine, read=read, reading=now) == 2.0 and calls["read"] == 0
    calls.update(check=1, read=0)                                # no sheet beside the lens file: nothing to go by
    assert P.lens_of_the_sheet(None, "target", check=check_then_fine, read=read, reading=None) == 2.0 and calls["read"] == 0
    # a sheet another version wrote (also when sheet and engine agree): the design file is read first, then checked once
    calls.update(check=1, read=0)
    assert P.lens_of_the_sheet(None, "target", check=check_then_fine, read=read, reading=0) == 2.0
    assert calls == {"check": 2, "read": 1}
    with pytest.raises(SystemExit) as e:
        P.lens_of_the_sheet(None, "target", check=check_then_fine, read=lambda job, role: 1, reading=now - 1)
    assert str(e.value) == P.REREAD_FAILED % "target"

    def never(job, role):
        calls["check"] += 1
        raise SystemExit("look %d" % calls["check"])

    calls.update(check=0, read=0)
    with pytest.raises(SystemExit) as e:
        P.lens_of_the_sheet(None, "target", check=never, read=read, reading=now)
    assert str(e.value) == "look 2" and calls["read"] == 1          # the difference stayed: the second look speaks
    calls.update(check=0, read=0)
    with pytest.raises(SystemExit) as e:
        P.lens_of_the_sheet(None, "target", check=never, read=lambda job, role: 1, reading=now)
    assert str(e.value) == P.REREAD_FAILED % "target" and calls["check"] == 1     # the design stage said why: no blame on the F-number


def test_the_sheet_says_which_reading_wrote_it_and_a_refused_design_leaves_no_old_lens_file(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "design"))
    import helpers as H
    from lensrestore.design import export as EX
    H.save(tmp_path / "a.zmx", H.write_zmx(H.perfect_lens()), "utf-16")
    job = P.Job(write_job(tmp_path, JOB))
    assert P.sheet_reading(job, "target") is None
    assert P.stage_design(job, "target") == 0 and job.lens_file("target").exists()
    assert P.sheet_reading(job, "target") == P.LENS_READING
    monkeypatch.setattr(EX, "renderer_fit_report", lambda des: {"fits": False, "blocking": ["a kind of surface"], "flags": []})
    assert P.stage_design(job, "target") == 1
    assert not job.lens_file("target").exists()                     # 'stage prepare' now says: run the design stage first


def test_running_out_of_card_memory_is_said_as_it_is():
    """the table build needs a few GB: running out says something about the lens, and a limit that is not set cannot be raised"""
    text = P.out_of_card_memory("prepare", "target", None)
    assert "gpu_fraction" not in text and "geometric r99.9" in text and "target.sheet.txt" in text and "[판독 점검]" in text
    assert "단계 prepare, target 렌즈" in text and "--device cpu" in text
    assert "compute.gpu_fraction (지금 0.4)" in P.out_of_card_memory("prepare", "slim", 0.4)
    text = P.out_of_card_memory("restore", None, None)
    assert "단계 restore" in text and "gpu_fraction" not in text and "--device cpu" in text
    assert "compute.gpu_fraction (지금 0.5)" in P.out_of_card_memory("restore", None, 0.5)


class FakeCard:
    """torch.cuda as far as the numbers of a memory failure go (bytes)"""

    def __init__(self, total, free, held, peak, broken=False):
        self.total, self.free, self.held, self.peak, self.broken = total, free, held, peak, broken

    def mem_get_info(self):
        if self.broken:
            raise RuntimeError("no card")
        return self.free, self.total

    def max_memory_reserved(self):
        return self.peak

    def max_memory_allocated(self):
        return self.peak // 2

    def memory_reserved(self):
        return self.held


def test_a_memory_failure_comes_with_the_numbers_of_the_card():
    """who held the memory and what was asked for is said in numbers"""
    gb = 2 ** 30
    got = P.card_memory_numbers(FakeCard(16 * gb, 1 * gb, 12 * gb, 13 * gb))
    assert got == pytest.approx((16.0, 13.0, 3.0))
    assert P.card_memory_numbers(FakeCard(16 * gb, 1 * gb, 12 * gb, 13 * gb, broken=True)) is None
    assert P.card_memory_numbers(FakeCard(0, 0, 0, 0)) is None
    assert P.asked_gb(RuntimeError("CUDA out of memory. Tried to allocate 30.52 GiB. GPU 0 has a total capacity of 23.99 GiB")) == pytest.approx(30.52)
    assert P.asked_gb("CUDA out of memory. Tried to allocate 512.00 MiB.") == pytest.approx(0.5)
    assert P.asked_gb("CUDA error: out of memory") is None
    plain = P.out_of_card_memory("prepare", "target", None)
    assert P.out_of_card_memory("prepare", "target", None, None, None) == plain
    # a calculation that asked for more than the whole card: not a small card
    text = P.out_of_card_memory("prepare", "target", None, (24.0, 2.0, 0.5), 30.5)
    assert text.startswith(plain) and "한 번에 요청한 양 30.5 GB" in text and "메모리 24.0 GB" in text and "약 0.5 GB" in text
    assert "카드가 작은 것이 아니라" in text
    # the program itself filled the card
    text = P.out_of_card_memory("prepare", "target", None, got, 0.5)
    assert "카드가 작은 것이 아니라" not in text and "절반도" not in text and "다른 프로그램이 그래픽 카드 메모리를 많이" not in text
    # stopped with most of the card free: another program
    assert "절반도" in P.out_of_card_memory("restore", None, None, (16.0, 1.0, 1.0), 0.2)
    assert "절반도" not in P.out_of_card_memory("restore", None, 0.25, (16.0, 3.5, 1.0), 0.2)       # a quarter of the card was allowed
    assert "다른 프로그램이 그래픽 카드 메모리를 많이" in P.out_of_card_memory("restore", None, None, (16.0, 6.0, 9.0), 1.0)
    # no card numbers, only the size asked for
    assert "아주 큽니다" in P.out_of_card_memory("prepare", "slim", None, None, 300.0)
    assert "한 번에 요청한 양 2.0 GB" in P.out_of_card_memory("prepare", "slim", None, None, 2.0)


def test_the_design_stage_compares_with_the_design_programs_values(tmp_path, capsys):
    """reference/<lens>.yaml beside the job file is compared in the design stage: a summary on the screen and at the head of
    the sheet, the table at its end; a difference never stops the run; a broken values file stops before the design is read"""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "design"))
    import helpers as H
    import json
    import yaml
    H.save(tmp_path / "a.zmx", H.write_zmx(H.perfect_lens()), "utf-16")
    job = P.Job(write_job(tmp_path, JOB))
    saved = tmp_path / "out" / "lenses" / "target.sheet.json"
    text = tmp_path / "out" / "lenses" / "target.sheet.txt"

    def run():
        capsys.readouterr()
        assert P.stage_design(job, "target") == 0
        return capsys.readouterr().out, json.loads(saved.read_text(encoding="utf-8")), text.read_text(encoding="utf-8").splitlines()

    said, doc, _ = run()                                      # no values file: the screen says where they go
    assert "target: [설계 프로그램 값] 비교하지 않았습니다: 작업 파일 옆 reference 폴더에 target.yaml 이 없습니다." in said
    assert doc["reference_check"]["state"] == "none" and "reference_comparison" not in doc
    # the design program's numbers: here the sheet's own, one of them off by 5 %
    row = min(doc["fields"], key=lambda r: abs(r["rel"] - 0.5))
    ref = {"program": "test", "efl_mm": doc["first_order"]["efl_mm"], "fno": doc["first_order"]["fno_paraxial"] * 1.05,
           "fields": [{"rel": 0.5, "distortion_pct": row["distortion_pct"], "cra_deg": row["cra_deg"], "mtf": {60: row["mtf"]["60"]}}]}
    (tmp_path / "reference").mkdir()
    f = tmp_path / "reference" / "target.yaml"
    f.write_text(yaml.safe_dump(ref, sort_keys=False), encoding="utf-8")
    said, doc, lines = run()
    assert "target: [설계 프로그램 값] reference/target.yaml 의 값 6개 가운데 1개가 허용 오차 밖입니다." in said
    assert "   F수 (근축): 설계 프로그램 " in said and "(차이 -4.762 %, 허용 0.5 %)" in said
    assert "   항목별 표: 확인표 target.sheet.txt 의 [설계 프로그램 값과 비교]" in said
    rc = doc["reference_check"]
    assert (rc["state"], rc["file"], rc["n"], rc["n_off"]) == ("differs", "reference/target.yaml", 6, 1)
    assert len(doc["reference_comparison"]["items"]) == 6
    head = next(i for i, t in enumerate(lines) if t.startswith("[설계 프로그램 값] reference/target.yaml"))
    assert lines.index("[기본 값]") > head > next(i for i, t in enumerate(lines) if t.startswith("[판독 점검]"))
    assert next(i for i, t in enumerate(lines) if t.startswith("[설계 프로그램 값과 비교]")) > lines.index("[기본 값]") and "전체: 6개 가운데 5개 일치 - 불일치 항목을 확인해 주세요." in lines
    ref["fno"] = doc["first_order"]["fno_paraxial"]           # all agree
    f.write_text(yaml.safe_dump(ref, sort_keys=False), encoding="utf-8")
    said, doc, _ = run()
    assert "target: [설계 프로그램 값] reference/target.yaml 의 값 6개가 모두 일치합니다 (허용 오차 안)." in said
    assert doc["reference_check"]["state"] == "agrees"
    # the template before it is filled: nothing to compare
    tpl = Path(__file__).resolve().parents[1] / "templates" / "my_job" / "reference" / "target.yaml"
    f.write_bytes(tpl.read_bytes())
    said, doc, lines = run()
    assert "target: [설계 프로그램 값] reference/target.yaml 에 적힌 값이 없어 비교하지 않았습니다." in said
    assert doc["reference_check"]["state"] == "empty" and "[설계 프로그램 값과 비교]" not in lines
    # a field the comparison cannot place: said by its row, and the run goes on
    f.write_text("fields:\n  - object_height_mm: 1.0\n    cra_deg: 10.0\n", encoding="utf-8")
    said, doc, lines = run()
    assert "target: [설계 프로그램 값] reference/target.yaml 의 화각 줄을 하나도 비교하지 못했습니다." in said
    assert "   비교하지 못함: fields 1번째 줄 (object_height_mm 1): object_height_mm 는 물체가 유한 거리인 설계에서만" in said
    assert (doc["reference_check"]["state"], doc["reference_check"]["n_missed"]) == ("failed", 1)
    assert any(t.startswith("비교하지 못함: fields 1번째 줄") for t in lines)
    # a name the values file may not hold: stops before the design file is read (here broken as well), and the sheet of
    # the earlier reading goes, so that its comparison does not stay on the page
    good = (tmp_path / "a.zmx").read_bytes()
    (tmp_path / "a.zmx").write_text("not a design\n", encoding="utf-8")
    f.write_text("eff_mm: 3.0\n", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        P.stage_design(job, "target")
    assert str(e.value).startswith("멈춤 (target 렌즈의 설계 프로그램 값 파일 reference/target.yaml): ") and "eff_mm" in str(e.value)
    assert not saved.exists() and not text.exists()
    (tmp_path / "a.zmx").write_bytes(good)
    # when the table step reads the design again, the broken file is said on the sheet and the step goes on
    capsys.readouterr()
    assert P._read_again(job, "target") == 0
    rc = json.loads(saved.read_text(encoding="utf-8"))["reference_check"]
    assert rc["state"] == "failed" and rc["lines"][0].startswith(
        "[설계 프로그램 값] 값 파일을 읽지 못해 비교하지 않았습니다 (reference/target.yaml): ") and "eff_mm" in rc["lines"][0]
    # an empty values file: nothing to compare, no stop; a filled .json beside it is named, and read once the .yaml goes
    f.write_text("", encoding="utf-8")
    said, doc, _ = run()
    assert doc["reference_check"]["state"] == "empty"
    (tmp_path / "reference" / "target.json").write_text(json.dumps(ref), encoding="utf-8")
    said, doc, _ = run()
    assert "   reference 폴더에 target.json 도 있지만 target.yaml 만 읽었습니다." in said
    f.unlink()
    said, doc, _ = run()
    assert "target: [설계 프로그램 값] reference/target.json 의 값 6개가 모두 일치합니다 (허용 오차 안)." in said
    # a file named in the job file: it has to be there
    job = P.Job(write_job(tmp_path, JOB.replace("{design: a.zmx}", "{design: a.zmx, reference: values/a.yaml}")))
    with pytest.raises(SystemExit) as e:
        P.stage_design(job, "target")
    assert "작업 파일의 target.reference 에 적은 설계 프로그램 값 파일이 없습니다" in str(e.value)
    (tmp_path / "values").mkdir()
    (tmp_path / "values" / "a.yaml").write_text(yaml.safe_dump(ref, sort_keys=False), encoding="utf-8")
    said, doc, _ = run()
    assert "target: [설계 프로그램 값] values/a.yaml 의 값 6개가 모두 일치합니다" in said
    with pytest.raises(SystemExit) as e:
        P.Job(write_job(tmp_path, JOB.replace("{design: a.zmx}", "{design: a.zmx, reference: [a, b]}")))
    assert "target.reference" in str(e.value)

def test_the_strength_rule_is_part_of_the_settings_key(tmp_path):
    job = P.Job(write_job(tmp_path, JOB))
    assert job.restore["strength"] == "edge" == P.STRENGTHS[0]               # no line in the job file: the default
    job.restore["strength"] = "ramp"
    old = P._settings_key(job, "s", "t", 0.1)
    assert old == P._sha("settings 2", "s", "t", 0.1)                       # a work folder made before the choice stays valid with ramp
    job.restore["strength"] = "edge"
    assert P._settings_key(job, "s", "t", 0.1) != old
