# -*- coding: utf-8 -*-
"""The page's choice between the whole sensor and a part of it: the request of the page as a command of the program, what the page
is told so that it can offer and list ranges, the pictures of a range as the server answers them (with the box they cover),
removing a range, a run of the command as the page follows it, and the parts of the page itself."""
import json
import re
import shutil
import subprocess
import sys

import numpy as np
import pytest

from lensrestore import names as NM
from lensrestore.ui import framedata as FD
from lensrestore.ui import server as UI
from lensrestore.ui import viewdata as VD
from test_ui import call, make_job, srv, wait_done  # noqa: F401  (srv is the fixture of the page tests)
from test_ui_frame import BOX, NAME, make_piece, shown
from test_ui_live import work  # noqa: F401  (a work folder with two test places)

SIZE = (4000, 3000)


# ------------------------------------------------------------------------------------------------------ the request of the page
def test_a_request_of_the_page_becomes_the_arguments_of_the_command():
    args, words, set_id = FD.command({"scene": "edge", "all": True}, SIZE)
    assert args == ["--scene", "edge", "--all"] and set_id == "frame:edge_0-0-4000-3000"
    assert words == "전체 복원 (4000 x 3000 화소), " + VD.SCENE_WORDS["edge"]
    args, words, set_id = FD.command({"scene": "texture", "box": [800, 600, 1305, 980]}, SIZE)       # moved outward to the grid
    assert args == ["--scene", "texture", "--box", "800,592,1312,992"] and set_id == "frame:texture_800-592-1312-992"
    assert words == "부분 복원 (512 x 400 화소), " + VD.SCENE_WORDS["texture"]
    assert FD.command({"box": [0, 0, 64, 64]}, SIZE)[0] == ["--scene", NM.PIECE_SCENES[0], "--box", "0,0,64,64"]      # no scene: the first
    assert FD.command({"box": [3990, 2990, 5000, 5000], "all": True}, SIZE)[0][-1] == "--all"       # 'all' wins over a box
    for body in ({"scene": "picture:photos/a.png", "all": True},      # without the job folder: the built-in scenes only
                 {"scene": "flat", "all": True}, {"box": [0, 0, 10, 10]}, {"box": [100, 100, 90, 400]}, {"box": "here"}, {"box": [1, 2, 3]}, {}):
        with pytest.raises(VD.ViewError):
            FD.command(body, SIZE)
    with pytest.raises(VD.ViewError):
        FD.command({"all": True}, None)                                                              # the sensor file does not say its size


def test_the_page_is_told_what_it_needs_to_offer_a_range(tmp_path):
    sets, w = FD.offer(tmp_path, SIZE)
    assert sets == [] and w["pieces"] == [] and w["sensor"] == [4000, 3000] and not w["learned"] and w["speed"] == {}
    assert w["middle"] == NM.piece_middle(4000, 3000) == [1488, 1104, 2512, 1872] and w["grid"] == NM.PIECE_GRID and w["min_side"] == NM.PIECE_MIN_SIDE
    assert w["scenes"] == [[s, VD.SCENE_WORDS[s], s] for s in NM.PIECE_SCENES] and w["bytes_per_pixel"] == FD.BYTES_PER_PIXEL
    assert isinstance(w["free_bytes"], int) and w["free_bytes"] > 0
    for role in ("target", "slim"):
        (tmp_path / "learn" / role).mkdir(parents=True)
        assert not FD.offer(tmp_path, SIZE)[1]["learned"]                                            # both lenses must be learned
        (tmp_path / "learn" / role / "state.json").write_text("{}", encoding="utf-8")
    assert FD.offer(tmp_path, SIZE)[1]["learned"]
    d = make_piece(tmp_path, tiles_done=(True, True))
    sets, w = FD.offer(tmp_path, SIZE)
    assert [s["id"] for s in sets] == ["frame:" + NAME] and [p["name"] for p in w["pieces"]] == [NAME]
    assert w["speed"] == {"ramp": w["pieces"][0]["speed"]} and w["speed"]["ramp"]["restore"] > 0 and not w["pieces"][0]["stale"]
    st = json.loads((d / "state.json").read_text(encoding="utf-8"))                                  # the other way to restore has its own speed
    (d / "state.json").write_text(json.dumps(dict(st, made_with={"mtf_lp_mm": 60.0, "side_lobe_clamp": True, "strength": "edge"})), encoding="utf-8")
    assert list(FD.offer(tmp_path, SIZE)[1]["speed"]) == ["edge"]
    (d / "state.json").write_text(json.dumps(st), encoding="utf-8")
    # the arrays of a piece take what the page says they will (the slim-lens picture has a larger box, so a little more)
    area = (BOX[2] - BOX[0]) * (BOX[3] - BOX[1])
    assert area * FD.BYTES_PER_PIXEL <= w["pieces"][0]["bytes"] <= 1.6 * area * FD.BYTES_PER_PIXEL
    # a piece made before the lenses were learned again says nothing about the speed, and is marked
    plan = json.loads((d / "plan.json").read_text(encoding="utf-8"))
    plan["learned"] = {"target": "an older lens", "slim": "an older lens"}
    (d / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    sets, w = FD.offer(tmp_path, SIZE)
    assert w["pieces"][0]["stale"] and w["speed"] == {} and [s["id"] for s in sets] == ["frame:" + NAME]
    none = FD.offer(tmp_path, None)[1]
    assert none["sensor"] is None and none["middle"] is None


def test_the_reduced_picture_says_which_box_it_covers():
    assert FD.covered(4000, 3000, None, 2048) == ([0, 0, 4000, 3000], 2)
    assert FD.covered(4000, 3000, None, 4000)[1] == 2                                               # never larger than the page's limit
    assert FD.covered(4000, 3000, [1861, 1403, 2195, 1653], 512) == ([1861, 1403, 2195, 1653], 1)
    assert FD.covered(4000, 3000, [10, 20, 3011, 1521], 1000) == ([10, 20, 3010, 1520], 4)           # cut to a multiple of the factor
    assert FD.covered(4000, 3000, [0, 0, 4000, 3], 512) == ([0, 0, 4000, 3], 1)                      # too thin to reduce
    assert FD.covered(512, 384, [-50, -50, 9000, 9000], 2048) == ([0, 0, 512, 384], 1)               # kept inside the set


# -------------------------------------------------------------------------------------------------------------- the server
def job_with_piece(srv, **kw):
    jid = make_job(srv)
    work = srv.jobs_dir / "pair_01" / "work"
    return jid, work, make_piece(work, **kw)


def test_the_comparison_view_lists_ranges_after_the_test_places(srv):
    jid = make_job(srv)
    st, m, _ = call(srv, "GET", "/api/view/meta?id=" + jid)
    assert st == 200 and m["sets"] == [] and m["frame"] == [4000, 3000]                              # the sensor file says the size
    w = m["whole"]
    assert w["sensor"] == [4000, 3000] and not w["learned"] and w["pieces"] == [] and w["middle"] == [1488, 1104, 2512, 1872]
    make_piece(srv.jobs_dir / "pair_01" / "work")
    st, m, _ = call(srv, "GET", "/api/view/meta?id=" + jid)
    assert [s["id"] for s in m["sets"]] == ["frame:" + NAME]
    s = m["sets"][0]
    assert s["kind"] == "frame" and s["box_native"] == BOX and not s["judged"] and s["piece"]["tiles"] == [1, 2]
    assert m["whole"]["pieces"][0]["name"] == NAME and "부분 512 x 384" in m["whole"]["pieces"][0]["place_words"]


def test_a_picture_of_a_range_comes_with_the_box_it_covers(srv):
    jid, _work, _d = job_with_piece(srv, tiles_done=(True, True))
    base = "/api/view/pic?id=%s&set=frame:%s" % (jid, NAME)
    st, body, head = call(srv, "GET", base + "&layer=target")
    assert st == 200 and head["Content-Type"] == "image/png" and shown(body).shape == (384, 512, 3)
    assert head["X-Picture-Box"] == "0,0,512,384" and head["X-Picture-Step"] == "1"
    st, body, head = call(srv, "GET", base + "&layer=after&max=128")
    assert st == 200 and shown(body).shape == (96, 128, 3) and head["X-Picture-Box"] == "0,0,512,384" and head["X-Picture-Step"] == "4"
    st, body, head = call(srv, "GET", base + "&layer=res_after&gain=8&x0=101&y0=50&x1=300.4&y1=250&max=64")
    assert st == 200 and head["X-Picture-Step"] == "4" and head["X-Picture-Box"] == "101,50,297,250" and shown(body).shape == (50, 49, 3)
    assert call(srv, "GET", base + "&layer=nothing")[0] == 400 and call(srv, "GET", base + "&layer=target&x0=a&y0=0&x1=5&y1=5")[0] == 400
    assert call(srv, "GET", "/api/view/pic?id=%s&set=frame:texture_0-0-64-64&layer=target" % jid)[0] == 400
    st, n, _ = call(srv, "GET", "/api/view/stats?id=%s&set=frame:%s&x0=0&y0=0&x1=256&y1=100" % (jid, NAME))
    assert st == 200 and n["box"] == [0, 0, 256, 100] and n["seen_pct"] == 100.0 and abs(n["left"] - 0.2) < 1e-3


def test_a_picture_of_a_test_place_has_no_box_of_its_own(srv, work):
    """the page takes an answer without the box as the whole set, unreduced (the pictures of the test places)"""
    page = UI.PAGE.read_text(encoding="utf-8")
    assert '{box: [0, 0, s.w, s.h], step: 1}' in page and 'r.headers.get("X-Picture-Box")' in page
    jid, _w = work
    st, body, head = call(srv, "GET", "/api/view/pic?id=%s&set=place:d00:texture&layer=target" % jid)
    assert st == 200 and shown(body).shape == (32, 32, 3) and "X-Picture-Box" not in head and "X-Picture-Step" not in head


def test_a_range_is_removed_on_request_but_not_while_the_job_runs(srv, monkeypatch):
    jid, work, d = job_with_piece(srv)
    assert call(srv, "POST", "/api/view/forget", {"id": jid, "piece": "../" + NAME})[0] == 400
    assert call(srv, "POST", "/api/view/forget", {"id": jid, "piece": "texture_0-0-64-64"})[1] == {"removed": False}
    assert d.is_dir()

    def fake(server, body):
        return [sys.executable, "-c", "import time; print('stage frame target', flush=True); time.sleep(60)"], "whole", "부분 복원", server.job(body["id"]), list(FD.STEPS), {"set": "frame:" + NAME}
    monkeypatch.setattr(UI, "command", fake)
    assert call(srv, "POST", "/api/run", {"kind": "whole", "id": jid})[0] == 200
    st, doc, _ = call(srv, "POST", "/api/view/forget", {"id": jid, "piece": NAME})
    assert st == 409 and "복원 범위를 지울" in doc["error"] and d.is_dir()
    assert call(srv, "POST", "/api/stop", {})[0] == 200
    assert wait_done(srv)["stopped"]
    assert call(srv, "POST", "/api/view/forget", {"id": jid, "piece": NAME})[1] == {"removed": True} and not d.exists()
    assert call(srv, "GET", "/api/view/meta?id=" + jid)[1]["sets"] == []


def test_the_request_of_the_page_starts_the_whole_command(srv):
    jid = make_job(srv)
    f = srv.job(jid)
    cmd, kind, label, job, steps, extra = UI.command(srv, {"kind": "whole", "id": jid, "scene": "edge", "box": [800, 600, 1305, 980], "device": "cpu"})
    assert cmd[3:] == ["whole", str(f), "--scene", "edge", "--box", "800,592,1312,992", "--device", "cpu"] and kind == "whole" and job == f
    assert label == "부분 복원 (512 x 400 화소), " + VD.SCENE_WORDS["edge"] and extra == {"set": "frame:edge_800-592-1312-992"}
    assert steps == [("frame", "target"), ("frame", "slim"), ("whole", None)] == list(FD.STEPS)
    assert all(s in UI.STAGE_WORDS and s in NM.WHOLE_STAGES for s, _r in steps)
    cmd = UI.command(srv, {"kind": "whole", "id": jid, "all": True})[0]
    assert cmd[3:] == ["whole", str(f), "--scene", NM.PIECE_SCENES[0], "--all"]
    for body in ({"box": [0, 0, 8, 8]}, {"all": True, "scene": "flat"}, {"all": True, "device": "fast"}):
        with pytest.raises(UI.Bad):
            UI.command(srv, dict(body, kind="whole", id=jid))
    # the command line of the program takes what the page sends
    from lensrestore import __main__ as M
    a = M._parser("whole").parse_args([str(f), "--scene", "edge", "--box", "800,592,1312,992", "--device", "cpu"])
    assert a.job == str(f) and a.scene == "edge" and a.box == [800, 592, 1312, 992] and not a.everything and a.device == NM.device_name("cpu")
    a = M._parser("whole").parse_args([str(f), "--scene", NM.PIECE_SCENES[0], "--all"])
    assert a.everything and a.box is None and a.device is None
    with pytest.raises(SystemExit):
        M._parser("whole").parse_args([str(f), "--all", "--box", "0,0,64,64"])


def test_a_run_of_the_whole_command_is_followed_step_by_step(srv, monkeypatch):
    jid = make_job(srv)
    script = ("print('[    0.0 s] stage frame target', flush=True)\n"
              "print('[progress] 2/4 타겟 렌즈: 조각 3 / 4 을 찍는 중', flush=True)\n"
              "print('[    3.0 s] stage frame slim', flush=True)\n"
              "print('[    5.0 s] stage whole', flush=True)\n"
              "print('[progress] 1/2 조각 2 / 2 을 복원하는 중', flush=True)\n"
              "print('[    9.0 s] all stages done', flush=True)\n")

    def fake(server, body):
        return [sys.executable, "-c", script], "whole", "부분 복원 (512 x 384 화소)", server.job(body["id"]), list(FD.STEPS), {"set": "frame:" + NAME}
    monkeypatch.setattr(UI, "command", fake)
    st, d, _ = call(srv, "POST", "/api/run", {"kind": "whole", "id": jid})
    assert st == 200 and d["kind"] == "whole" and d["extra"] == {"set": "frame:" + NAME}
    assert [s[2] for s in d["steps"]] == ["영상 촬영 (타겟 렌즈)", "영상 촬영 (슬림 렌즈)", "영상 복원"]
    d = wait_done(srv)
    assert d["rc"] == 0 and d["extra"] == {"set": "frame:" + NAME} and d["job"] == jid
    assert d["progress"]["at"] == d["progress"]["total"] == 3 and d["live"]["fraction"] == 1.0       # the end closes the last step
    assert not any("[progress]" in s for s in d["lines"])


def test_a_whole_command_that_stops_early_is_not_said_to_be_finished(srv, monkeypatch):
    jid = make_job(srv)
    script = ("import sys\n"
              "print('[    0.0 s] stage frame target', flush=True)\n"
              "print('[    3.0 s] stage frame slim', flush=True)\n"
              "print('the slim-lens tables are missing', flush=True)\n"
              "sys.exit(2)\n")

    def fake(server, body):
        return [sys.executable, "-c", script], "whole", "전체 복원", server.job(body["id"]), list(FD.STEPS), {"set": "frame:edge_0-0-4000-3000"}
    monkeypatch.setattr(UI, "command", fake)
    assert call(srv, "POST", "/api/run", {"kind": "whole", "id": jid})[0] == 200
    d = wait_done(srv)
    assert d["rc"] == 2 and d["progress"]["at"] == 1 and d["live"]["fraction"] < 1.0


# --------------------------------------------------------------------------------------------------------------- the page
def page_parts():
    page = UI.PAGE.read_text(encoding="utf-8")
    html, script = page.split("<script>", 1)
    return html, script


def test_the_page_has_the_parts_of_the_choice_and_both_progress_boxes():
    html, script = page_parts()
    there = set(re.findall(r'\bid="([A-Za-z0-9_\-]+)"', html))
    for name in ("whCard", "whOff", "whChoose", "whMap", "whAllSize", "whX0", "whX1", "whY0", "whY1", "whMiddle", "whFromView", "whScene", "whDevice",
                 "whGuess", "whStart", "whWhy", "whList", "wlBox", "liveBox"):
        assert name in there, name
    assert re.findall(r'name="whScope" value="(\w+)"', html) == ["part", "all"]
    # the two progress boxes are filled by one function that builds its ids: every part it asks for is there under both names
    body = script[script.index("function liveInto(pre, box, mine, st) {"):script.index("function roughly(s) {")]
    parts = set(re.findall(r'\bel\("([A-Za-z]+)"\)', body))
    assert {"Bar", "Pct", "Time", "StepLine", "StepName", "StepGauge", "Doing", "Alive", "Stuck", "Hint", "Last"} <= parts
    for pre in ("lv", "wl"):
        assert not {pre + p for p in parts} - there, sorted({pre + p for p in parts} - there)
    assert 'liveInto("lv", $("#liveBox"), isLive(st), st); liveInto("wl", $("#wlBox"), isWhole(st), st);' in script
    # the card sits in the comparison tab, above the pictures
    view = html[html.index('id="tab-view"'):]
    assert view.index('id="whCard"') < view.index('id="vwGrid"')


def test_the_page_and_the_server_agree_on_the_commands_that_go_through_steps():
    _html, script = page_parts()
    m = re.search(r"const FLOW_KINDS = (\[[^\]]*\]);", script)
    assert m and tuple(json.loads(m.group(1))) == UI.FLOW_KINDS == ("run", "whole")
    assert 'kind: "whole"' in script and '"/api/view/forget"' in script and "run.extra.set" in script
    for words in ("복원 시작", "전체 복원", "부분 복원", "지우기", "이어서", "다시 만들기"):
        assert words in _html + script, words


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_moves_a_range_to_the_grid_as_the_program_does(tmp_path):
    _html, script = page_parts()
    snap = script[script.index("function whSnap(b) {"):script.index("function whChosen()")]          # whSnap and whAround
    boxes = [[800, 600, 1305, 980], [0, 0, 64, 64], [0, 0, 63, 64], [3990, 2990, 5000, 5000], [3900, 2900, 4100, 3100], [1, 1, 3999, 2999], [100, 100, 90, 400],
             [15, 17, 1039, 800], [3936, 2936, 4000, 3000], [-40, -40, 500, 500], [2000, 1500, 2064, 1565], [0, 0, 4000, 3000]]
    around = [[2000, 1500, 1024, 768], [0, 0, 1024, 768], [4000, 3000, 1024, 768], [10, 2990, 512, 400], [2000, 1500, 8000, 8000]]
    js = ("const whInfo = () => ({sensor: [4000, 3000], grid: %d, min_side: %d});\n" % (NM.PIECE_GRID, NM.PIECE_MIN_SIDE) + snap
          + "console.log(JSON.stringify([%s.map(whSnap), %s.map(a => whAround(a[0], a[1], a[2], a[3]))]));\n" % (json.dumps(boxes), json.dumps(around)))
    f = tmp_path / "snap.js"
    f.write_text(js, encoding="utf-8")
    out = subprocess.run(["node", str(f)], capture_output=True, timeout=60)
    assert out.returncode == 0, out.stderr.decode("utf-8", "replace")
    snapped, moved = json.loads(out.stdout.decode("utf-8"))
    for box, got in zip(boxes, snapped):
        want = NM.piece_box(sorted(box[0::2])[:1] + sorted(box[1::2])[:1] + sorted(box[0::2])[1:] + sorted(box[1::2])[1:], 4000, 3000)   # the page sorts the corners
        assert got == want, (box, got, want)
        if got is not None:
            assert NM.piece_box(got, 4000, 3000) == got                                              # what the page sends is taken as it is
    for (cx, cy, bw, bh), got in zip(around, moved):
        assert got is not None and NM.piece_box(got, 4000, 3000) == got and 0 <= got[0] < got[2] <= 4000 and 0 <= got[1] < got[3] <= 3000
        assert got[2] - got[0] == min(bw, 4000) and got[3] - got[1] == min(bh // 16 * 16, 2992 if bh > 3000 else bh)


def test_every_scene_the_page_offers_is_a_scene_of_the_program():
    assert set(NM.PIECE_SCENES) <= set(VD.SCENE_WORDS)
    assert all(NM.piece_name(s, [0, 0, 64, 64]) == "%s_0-0-64-64" % s for s in NM.PIECE_SCENES)
    assert np.all([FD.NAME.match(NM.piece_name(s, [0, 0, 4000, 3000])) is not None for s in NM.PIECE_SCENES])
