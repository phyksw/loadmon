# -*- coding: utf-8 -*-
"""The program's page (python -m lensrestore ui): the job file is changed line by line with its comments kept, the small server
answers only this computer with the key of the address, files stay inside the job folder, and commands run one at a time with their
output, progress and stop."""
import http.client
import json
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml

from lensrestore.ui import jobfile as JF
from lensrestore.ui import server as UI

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates" / "my_job"
KEY = "test-key-123"


# ---------------------------------------------------------------- the job file
def test_the_template_values_are_read_the_same_with_and_without_pyyaml():
    text = (TEMPLATE / "job.yaml").read_text(encoding="utf-8")
    with_yaml = JF.read_values(text, JF.JOB_FIELDS)
    small = JF._read_small(text, JF.JOB_FIELDS)
    assert with_yaml == small
    assert small["target_design"] == "designs/target.zmx" and small["slim_design"] == "designs/slim.seq"
    assert small["materials"] is None and small["device"] == "auto" and small["threads"] == 4 and small["side_lobe_clamp"] is True
    assert small["strength"] == "edge" == JF.STRENGTHS[0]
    s = (TEMPLATE / "sensor.yaml").read_text(encoding="utf-8")
    assert JF.read_values(s, JF.SENSOR_FIELDS) == JF._read_small(s, JF.SENSOR_FIELDS) == {"sensor_name": "my_sensor", "pixel_pitch_um": 2.0}


def test_changing_values_keeps_every_other_line_and_the_comments():
    text = (TEMPLATE / "job.yaml").read_text(encoding="utf-8")
    new = JF.change(text, JF.JOB_FIELDS, {"target_design": "designs/my lens #2.zmx", "materials": ["materials/a.agf", "materials/index_table.csv"],
                                          "pass_ratio": "0.92", "device": "cpu", "threads": "2", "side_lobe_clamp": False, "work": "work_02",
                                          "strength": "ramp"})
    doc = yaml.safe_load(new)
    assert doc["target"]["design"] == "designs/my lens #2.zmx"
    assert doc["materials"] == ["materials/a.agf", "materials/index_table.csv"]
    assert doc["spec"]["pass_ratio"] == 0.92 and doc["compute"]["device"] == "cpu" and doc["compute"]["threads"] == 2
    assert doc["restore"]["side_lobe_clamp"] is False and doc["work"] == "work_02" and doc["restore"]["strength"] == "ramp"
    assert doc["slim"]["design"] == "designs/slim.seq" and doc["spec"]["mtf_lp_mm"] == 60          # untouched
    old_lines, new_lines = text.splitlines(), new.splitlines()
    assert len(old_lines) == len(new_lines)                       # the commented materials line was switched on in place
    changed = [i for i, (a, b) in enumerate(zip(old_lines, new_lines)) if a != b]
    assert len(changed) == 8
    design_line = next(x for x in new_lines if x.strip().startswith("design:") and "my lens" in x)
    assert "# ← 채움: 설계 파일" in design_line                    # the comment of the line stays
    assert all("#" in new_lines[i] for i in changed if "#" in old_lines[i] and not old_lines[i].lstrip().startswith("#"))


def test_sensor_values_are_changed_in_place():
    text = (TEMPLATE / "sensor.yaml").read_text(encoding="utf-8")
    new = JF.change(text, JF.SENSOR_FIELDS, {"sensor_name": "cam_b", "pixel_pitch_um": "1.12"})
    doc = yaml.safe_load(new)
    assert doc["name"] == "cam_b" and doc["pixel_pitch_um"] == 1.12 and doc["width_px"] == 4000
    assert doc["spectral"]["cfa"]["R"]["peak"] == 0.9                           # the nested blocks are untouched
    assert sum(a != b for a, b in zip(text.splitlines(), new.splitlines())) == 2


@pytest.mark.parametrize("values, words", [
    ({"pass_ratio": "90"}, "0.90"), ({"threads": "0"}, "1 이상"), ({"minutes_per_stage": "2"}, "3 분"), ({"mtf_lp_mm": "60 lp/mm"}, "숫자"),
    ({"device": "fast"}, "계산 장치"), ({"materials": ["", "a.agf"]}, "목록"), ({"work": ""}, "비어"), ({"nope": 1}, "모르는 항목")])
def test_values_the_program_would_refuse_are_refused_with_words(values, words):
    text = (TEMPLATE / "job.yaml").read_text(encoding="utf-8")
    with pytest.raises(JF.FormError, match=words):
        JF.change(text, JF.JOB_FIELDS, values)


def test_a_block_written_on_one_line_is_left_to_the_text_editor():
    with pytest.raises(JF.FormError, match="한 줄 형식"):
        JF.change("spec: {mtf_lp_mm: 60}\n", JF.JOB_FIELDS, {"mtf_lp_mm": "50"})


def test_a_missing_block_and_key_are_added():
    new = JF.change("work: work\n", JF.JOB_FIELDS, {"threads": "3", "mtf_lp_mm": "45"})
    doc = yaml.safe_load(new)
    assert doc == {"work": "work", "compute": {"threads": 3}, "spec": {"mtf_lp_mm": 45}}


def test_comments_are_found_outside_quotes_only():
    assert JF.comment_at(' "a #b.zmx"  # note') == 13
    assert JF.comment_at(" it's #1  # note") == 6                 # a plain value: ' does not open a quote, ' #' starts the comment
    assert JF.comment_at(' [ "x #", y ] # c') == 14
    assert JF.comment_at(" plain") == -1


# ---------------------------------------------------------------- the server
@pytest.fixture()
def srv(tmp_path):
    s = UI.Server(0, tmp_path / "jobs", token=KEY)
    t = threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    yield s
    s.runner.stop()
    s.shutdown()
    s.server_close()


def call(s, method, path, body=None, raw=None, key=KEY, host=None, origin=None, ctype=None, length=None):
    c = http.client.HTTPConnection("127.0.0.1", s.port, timeout=20)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    c.putheader("Host", host or "127.0.0.1:%d" % s.port)
    if key:
        c.putheader("X-Key", key)
    if origin:
        c.putheader("Origin", origin)
    data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else b"")
    if ctype:
        c.putheader("Content-Type", ctype)
    c.putheader("Content-Length", length if length is not None else str(len(data)))
    c.endheaders()
    if data:
        c.send(data)
    r = c.getresponse()
    out = r.read()
    headers = dict(r.getheaders())
    c.close()
    try:
        doc = json.loads(out.decode("utf-8"))
    except ValueError:
        doc = out
    return r.status, doc, headers


def test_the_page_needs_the_key_and_this_computer(srv):
    st, page, h = call(srv, "GET", "/?t=" + KEY, key=None)
    assert st == 200 and "렌즈 복원 프로그램".encode("utf-8") in page
    assert "frame-ancestors 'none'" in h["Content-Security-Policy"]
    assert call(srv, "GET", "/", key=None)[0] == 403
    assert call(srv, "GET", "/?t=wrong", key=None)[0] == 403
    assert call(srv, "GET", "/?t=" + KEY, key=None, host="evil.example:%d" % srv.port)[0] == 403     # another host name (DNS rebinding)
    assert call(srv, "GET", "/api/info", key=None)[0] == 403
    assert call(srv, "GET", "/api/info", key="wrong")[0] == 403
    assert call(srv, "POST", "/api/jobs/new", {"name": "a"}, key=None)[0] == 403
    assert call(srv, "POST", "/api/jobs/new", {"name": "a"}, origin="http://evil.example")[0] == 403
    st, d, _ = call(srv, "GET", "/api/info")
    assert st == 200 and {p["module"] for p in d["packages"]} >= {"numpy", "torch", "yaml"} and d["python_ok"]


def test_the_page_loads_nothing_from_the_internet():
    page = UI.PAGE.read_text(encoding="utf-8")
    assert "http://" not in page and "https://" not in page and "<link" not in page and "src=\"http" not in page


def make_job(srv, name="pair_01"):
    st, d, _ = call(srv, "POST", "/api/jobs/new", {"name": name})
    assert st == 200, d
    return d["id"]


def test_a_new_job_is_the_template_and_its_files_are_listed(srv):
    jid = make_job(srv)
    st, d, _ = call(srv, "GET", "/api/jobs")
    assert [j["name"] for j in d["jobs"]] == ["pair_01"]
    st, job, _ = call(srv, "GET", "/api/job?id=" + jid)
    assert st == 200 and job["values"]["target_design"] == "designs/target.zmx" and job["values"]["pixel_pitch_um"] == 2.0
    assert job["files"]["materials"] == ["index_table.csv"] and job["files"]["designs"] == []      # README.txt is not listed
    assert "job.yaml" in job["editable"] and "sensor.yaml" in job["editable"] and "reference/target.yaml" in job["editable"]
    assert job["results"]["verdict"] is None and job["results"]["work_exists"] is False
    for bad in ("../x", "a b", "", "x" * 61, "가나"):
        assert call(srv, "POST", "/api/jobs/new", {"name": bad})[0] == 400
    assert call(srv, "POST", "/api/jobs/new", {"name": "pair_01"})[0] == 400                       # already there


def test_uploads_land_in_the_chosen_folder_only(srv):
    jid = make_job(srv)
    folder = srv.jobs_dir / "pair_01"
    st, d, _ = call(srv, "POST", "/api/upload?id=%s&dir=designs&name=%s" % (jid, "t%20lens.zmx"), raw=b"SURF 0\n")
    assert st == 200 and (folder / "designs" / "t lens.zmx").read_bytes() == b"SURF 0\n"
    st, d, _ = call(srv, "POST", "/api/upload?id=%s&dir=designs&name=%s" % (jid, "..%2F..%2Fescape.zmx"), raw=b"x")
    assert st == 200 and (folder / "designs" / "escape.zmx").is_file() and not (srv.jobs_dir / "escape.zmx").exists()
    for name in ("..", ".hidden", "a%3Ab", "x.part", "con.txt", "NUL", "com1.zmx", "LPT9"):      # the last four: names Windows keeps
        assert call(srv, "POST", "/api/upload?id=%s&dir=designs&name=%s" % (jid, name), raw=b"x")[0] == 400
    assert call(srv, "POST", "/api/upload?id=%s&dir=work&name=a.txt" % jid, raw=b"x")[0] == 400
    assert call(srv, "POST", "/api/upload?id=%s&dir=designs&name=b.zmx" % jid, length="many")[0] == 400       # a size that is not a number
    assert call(srv, "POST", "/api/jobs/new", length="many")[0] == 400
    assert not list(folder.rglob("*.part")) and not (folder / "designs" / "b.zmx").exists()


def test_the_form_values_are_written_and_read_back(srv):
    jid = make_job(srv)
    st, job, _ = call(srv, "POST", "/api/job/values", {"id": jid, "values": {"target_design": "designs/t.zmx", "pass_ratio": "0.92",
                                                                              "device": "gpu", "pixel_pitch_um": "1.4", "materials": ["materials/index_table.csv"]}})
    assert st == 200, job
    v = job["values"]
    assert v["target_design"] == "designs/t.zmx" and v["pass_ratio"] == 0.92 and v["device"] == "gpu" and v["pixel_pitch_um"] == 1.4
    assert v["materials"] == ["materials/index_table.csv"]
    folder = srv.jobs_dir / "pair_01"
    assert (folder / "job.yaml.bak").is_file() and (folder / "sensor.yaml.bak").is_file()
    st, d, _ = call(srv, "POST", "/api/job/values", {"id": jid, "values": {"pass_ratio": "90"}})
    assert st == 400 and "0.90" in d["error"]
    assert call(srv, "POST", "/api/job/values", {"id": jid, "values": {"sensor": "other.yaml"}})[0] == 400


def test_text_files_can_be_changed_only_when_they_read(srv):
    jid = make_job(srv)
    st, d, _ = call(srv, "GET", "/api/text?id=%s&p=job.yaml" % jid)
    assert st == 200 and "work: work" in d["text"] and len(d["hash"]) == 40
    st, e, _ = call(srv, "POST", "/api/text", {"id": jid, "path": "job.yaml", "text": "work: [unclosed\n", "hash": d["hash"]})
    assert st == 400 and "YAML" in e["error"]
    slim = srv.jobs_dir / "pair_01" / "reference" / "slim.yaml"
    h = call(srv, "GET", "/api/text?id=%s&p=reference/slim.yaml" % jid)[1]["hash"]
    st, e, _ = call(srv, "POST", "/api/text", {"id": jid, "path": "reference/slim.yaml", "text": "efl_mm: 4.0\n", "hash": h})
    assert st == 200 and slim.read_text(encoding="utf-8") == "efl_mm: 4.0\n" and e["hash"] != h
    st, e2, _ = call(srv, "POST", "/api/text", {"id": jid, "path": "reference/slim.yaml", "text": "efl_mm: 5.0\n", "hash": h})
    assert st == 409 and "바뀌었습니다" in e2["error"]                       # the page read the file before the last save
    assert call(srv, "POST", "/api/text", {"id": jid, "path": "reference/slim.yaml", "text": "efl_mm: 5.0\n"})[0] == 400     # never read
    assert slim.read_text(encoding="utf-8") == "efl_mm: 4.0\n"
    assert call(srv, "POST", "/api/text", {"id": jid, "path": "reference/slim.yaml", "text": "efl_mm: 5.0\n", "hash": e["hash"]})[0] == 200
    for p in ("../job.yaml", "designs/x.zmx", "C:/Windows/win.ini", "/etc/passwd"):
        assert call(srv, "POST", "/api/text", {"id": jid, "path": p, "text": "a: 1\n", "hash": ""})[0] == 400


def test_a_form_save_after_the_editor_read_the_file_stops_the_editor_save(srv):
    """the form and the text editor change the same job.yaml: the later save of an older reading is refused, not written over"""
    jid = make_job(srv)
    h = call(srv, "GET", "/api/text?id=%s&p=job.yaml" % jid)[1]["hash"]
    assert call(srv, "POST", "/api/job/values", {"id": jid, "values": {"threads": "2"}})[0] == 200
    text = (srv.jobs_dir / "pair_01" / "job.yaml").read_text(encoding="utf-8")
    assert call(srv, "POST", "/api/text", {"id": jid, "path": "job.yaml", "text": "work: x\n", "hash": h})[0] == 409
    assert (srv.jobs_dir / "pair_01" / "job.yaml").read_text(encoding="utf-8") == text


def test_a_sensor_file_that_is_not_yaml_is_not_offered(srv):
    jid = make_job(srv)
    folder = srv.jobs_dir / "pair_01"
    (folder / "sensor.txt").write_text("name: s\n", encoding="utf-8")
    assert call(srv, "POST", "/api/text", {"id": jid, "path": "job.yaml", "hash": call(srv, "GET", "/api/text?id=%s&p=job.yaml" % jid)[1]["hash"],
                                           "text": (folder / "job.yaml").read_text(encoding="utf-8").replace("sensor: sensor.yaml", "sensor: sensor.txt")})[0] == 200
    job = call(srv, "GET", "/api/job?id=" + jid)[1]
    assert "sensor.txt" not in job["editable"]
    st, d, _ = call(srv, "POST", "/api/job/values", {"id": jid, "values": {"pixel_pitch_um": "1.4"}})
    assert st == 400 and ".yaml" in d["error"] and (folder / "sensor.txt").read_text(encoding="utf-8") == "name: s\n"


def test_files_are_served_from_the_job_folder_only(srv):
    jid = make_job(srv)
    st, body, h = call(srv, "GET", "/files?id=%s&p=job.yaml&t=%s" % (jid, KEY), key=None)
    assert st == 200 and h["Content-Type"].startswith("text/plain") and b"work:" in body
    (srv.jobs_dir / "secret.txt").write_text("no", encoding="utf-8")
    for p in ("../secret.txt", "..%2Fsecret.txt", str(srv.jobs_dir / "secret.txt"), ""):
        assert call(srv, "GET", "/files?id=%s&p=%s&t=%s" % (jid, p, KEY), key=None)[0] == 404
    assert call(srv, "GET", "/files?id=%s&p=job.yaml" % jid, key=None)[0] == 403


def test_result_pictures_come_from_the_work_folder(srv):
    """the work folder can sit anywhere (work: ../elsewhere); its pictures are read against it, and nothing outside it"""
    jid = make_job(srv)
    folder = srv.jobs_dir / "pair_01"
    elsewhere = srv.jobs_dir / "elsewhere"
    assert call(srv, "POST", "/api/job/values", {"id": jid, "values": {"work": "../elsewhere"}})[0] == 200
    (elsewhere / "result").mkdir(parents=True)
    (elsewhere / "find" / "slim").mkdir(parents=True)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    (elsewhere / "result" / "p1_edge.png").write_bytes(png)
    (elsewhere / "find" / "slim" / "dot_grid.chart.png").write_bytes(png)
    (folder / "secret.txt").write_text("no", encoding="utf-8")
    st, body, h = call(srv, "GET", "/files?id=%s&p=result/p1_edge.png&b=work&t=%s" % (jid, KEY), key=None)
    assert st == 200 and body == png and h["Content-Type"] == "image/png"
    assert call(srv, "GET", "/files?id=%s&p=result/p1_edge.png&t=%s" % (jid, KEY), key=None)[0] == 404
    for p in ("../pair_01/secret.txt", "../pair_01/job.yaml"):
        assert call(srv, "GET", "/files?id=%s&p=%s&b=work&t=%s" % (jid, p, KEY), key=None)[0] == 404
    d = call(srv, "GET", "/api/job?id=" + jid)[1]
    assert d["results"]["pictures"] == ["p1_edge.png"]
    assert d["results"]["lenses"]["slim"]["find_pictures"] == ["dot_grid.chart.png"]


def test_a_job_elsewhere_can_be_listed_and_forgotten(srv, tmp_path):
    other = tmp_path / "elsewhere" / "job_b"
    shutil.copytree(TEMPLATE, other)
    st, d, _ = call(srv, "POST", "/api/jobs/add", {"path": str(other)})
    assert st == 200
    st, lst, _ = call(srv, "GET", "/api/jobs")
    assert [(j["name"], j["listed"]) for j in lst["jobs"]] == [("job_b", True)]
    assert call(srv, "POST", "/api/jobs/add", {"path": str(tmp_path / "nothing")})[0] == 400
    assert call(srv, "POST", "/api/jobs/forget", {"id": d["id"]})[0] == 200
    assert call(srv, "GET", "/api/jobs")[1]["jobs"] == []
    assert other.is_dir()                                          # forgotten, not removed


def wait_done(srv, seconds=60):
    t0 = time.time()
    while time.time() - t0 < seconds:
        st, d, _ = call(srv, "GET", "/api/run?since=0")
        if not d["running"]:
            return d
        time.sleep(0.2)
    raise AssertionError("the command did not end")


def test_a_run_shows_its_output_progress_and_log(srv, monkeypatch):
    jid = make_job(srv)
    script = ("print('[    0.0 s] stage design'); print('[    1.0 s] stage prepare target'); print('한글 출력');"
              "print('[    2.0 s] stage prepare slim (continued, 2)'); print('[    3.0 s] all stages done')")

    def fake(server, body):
        f = server.job(body["id"])
        return [sys.executable, "-c", script], "run", "시험 흐름", f, UI.plan("design", "prepare")
    monkeypatch.setattr(UI, "command", fake)
    st, d, _ = call(srv, "POST", "/api/run", {"kind": "run", "id": jid})
    assert st == 200 and d["steps"][1][2] == "광선추적 표 (타겟 렌즈)"
    d = wait_done(srv)
    assert d["rc"] == 0 and "한글 출력" in d["lines"] and d["progress"]["at"] == d["progress"]["total"] == 3
    log = Path(d["log"])
    assert log.parent == srv.jobs_dir / "pair_01" / "ui_logs" and "한글 출력" in log.read_text(encoding="utf-8")
    st, d2, _ = call(srv, "GET", "/api/run?since=%d" % d["next"])
    assert d2["lines"] == []


def test_progress_follows_the_stage_lines():
    r = UI.Runner()
    r.steps = UI.plan("design", "judge")
    r.progress = {"at": 0, "total": len(r.steps), "repeat": 1}
    r._follow("[   12.3 s] stage learn slim (continued, 3)")
    assert r.progress == {"at": r.steps.index(("learn", "slim")), "total": 15, "repeat": 3}
    r._follow("[    0.1 s] 계산 장치: CPU")
    assert r.progress["at"] == r.steps.index(("learn", "slim"))


def test_the_page_plan_is_the_program_plan():
    from lensrestore import pipeline as P
    for first, last in (("design", "judge"), ("charts", "learn"), ("restore", "restore")):
        assert UI.plan(first, last) == P.plan(first, last)


def test_one_command_at_a_time_and_stop_ends_it(srv, monkeypatch):
    jid = make_job(srv)

    def slow(server, body):
        return [sys.executable, "-c", "import time; print('start', flush=True); time.sleep(60)"], "check", "느린 명령", None, None
    monkeypatch.setattr(UI, "command", slow)
    assert call(srv, "POST", "/api/run", {"kind": "check"})[0] == 200
    st, d, _ = call(srv, "POST", "/api/run", {"kind": "design", "id": jid})
    assert st == 409 and "다른 명령" in d["error"]
    assert call(srv, "POST", "/api/stop", {})[1]["stopped"] is True
    d = wait_done(srv, 20)
    assert d["stopped"] and d["rc"] is not None


def test_the_commands_the_page_can_start(srv):
    jid = make_job(srv)
    f = srv.job(jid)
    cmd, kind, label, job, steps = UI.command(srv, {"kind": "run", "id": jid, "first": "learn", "last": "judge", "device": "cpu"})
    assert cmd[1:] == ["-m", "lensrestore", "run", str(f), "--from", "learn", "--to", "judge", "--device", "cpu"]
    assert steps == [("learn", "target"), ("learn", "slim"), ("scenes", "target"), ("scenes", "slim"), ("restore", None), ("judge", None)]
    assert UI.command(srv, {"kind": "design", "id": jid})[0][3:] == ["stage", str(f), "design"]
    assert UI.command(srv, {"kind": "setup", "torch": "cpu"})[0][3:] == ["setup", "--torch", "cpu"]
    assert UI.command(srv, {"kind": "setup", "torch": "gpu", "reinstall": True})[0][3:] == ["setup", "--torch", "gpu", "--reinstall-torch"]
    assert UI.command(srv, {"kind": "clean", "id": jid, "what": "slim"})[0][3:] == ["clean", str(f), "--lens", "slim"]
    (f.parent / "chart_photos" / "a.tif").write_bytes(b"x")
    (f.parent / "chart_photos" / "flat.tif").write_bytes(b"x")
    cmd = UI.command(srv, {"kind": "chartfind", "id": jid, "photos": ["a.tif"], "flat": "flat.tif", "size": "full"})[0]
    assert cmd[3:-1] == ["chartfind", str(f.parent / "chart_photos" / "a.tif"), "--flat", str(f.parent / "chart_photos" / "flat.tif"),
                         "--bin", "4", "--out"]
    out = Path(cmd[-1])                                            # each recognition gets its own folder: chart_find/<date_time>
    assert out.parent == f.parent / "chart_find" and len(out.name) == 15 and out.name[8] == "_" and out.name.replace("_", "").isdigit()
    for body in ({"kind": "run", "id": jid, "first": "judge", "last": "design"}, {"kind": "run", "id": jid, "device": "tpu"},
                 {"kind": "setup", "torch": "cu999"}, {"kind": "chartfind", "id": jid, "photos": ["../job.yaml"]},
                 {"kind": "chartfind", "id": jid, "photos": ["a.tif"], "flat": "a.tif"}, {"kind": "clean", "id": jid, "what": "x"},
                 {"kind": "nope"}, {"kind": "design", "id": "no-such-job"}):
        with pytest.raises(UI.Bad):
            UI.command(srv, body)


def test_the_job_of_a_running_command_is_not_changed_meanwhile(srv, monkeypatch):
    """while a stage of a job runs, its files stay as the stage found them; another job can still be changed"""
    jid = make_job(srv)
    other = make_job(srv, "pair_02")
    f = srv.job(jid)
    h = call(srv, "GET", "/api/text?id=%s&p=job.yaml" % jid)[1]["hash"]

    def slow(server, body):
        return [sys.executable, "-c", "import time; print('start', flush=True); time.sleep(60)"], "run", "느린 흐름", f, None
    monkeypatch.setattr(UI, "command", slow)
    assert call(srv, "POST", "/api/run", {"kind": "run", "id": jid})[0] == 200
    try:
        st, d, _ = call(srv, "POST", "/api/upload?id=%s&dir=designs&name=a.zmx" % jid, raw=b"x")
        assert st == 409 and "이 작업의 명령" in d["error"]
        assert call(srv, "POST", "/api/job/values", {"id": jid, "values": {"threads": "2"}})[0] == 409
        assert call(srv, "POST", "/api/text", {"id": jid, "path": "job.yaml", "text": "work: x\n", "hash": h})[0] == 409
        assert not (f.parent / "designs" / "a.zmx").exists() and "work: work" in f.read_text(encoding="utf-8")
        assert call(srv, "POST", "/api/upload?id=%s&dir=designs&name=a.zmx" % other, raw=b"x")[0] == 200
        assert call(srv, "POST", "/api/job/values", {"id": other, "values": {"threads": "2"}})[0] == 200
    finally:
        call(srv, "POST", "/api/stop", {})
        wait_done(srv, 20)
    assert call(srv, "POST", "/api/job/values", {"id": jid, "values": {"threads": "2"}})[0] == 200


def test_every_command_gets_a_new_number(srv, monkeypatch):
    """the page tells a new command from the one it showed (and its lines) by this number"""
    assert call(srv, "GET", "/api/run?since=0")[1]["run_id"] == 0
    monkeypatch.setattr(UI, "command", lambda server, body: ([sys.executable, "-c", "print('a')"], "check", "빠른 명령", None, None))
    ids = []
    for _ in range(2):
        st, d, _ = call(srv, "POST", "/api/run", {"kind": "check"})
        assert st == 200
        ids.append(d["run_id"])
        assert wait_done(srv)["run_id"] == ids[-1]
    assert 0 < ids[0] < ids[1]
    logs = srv.jobs_dir / "ui_logs"
    assert len(list(logs.glob("*.log"))) >= 1                     # setup and check write to the jobs folder's logs


def test_the_page_shows_the_last_chart_photo_recognition(srv):
    jid = make_job(srv)
    folder = srv.jobs_dir / "pair_01"
    assert UI.last_chart_find(folder) is None
    cf = folder / "chart_find"
    cf.mkdir()
    (cf / "old.chart.json").write_text('{"chart_id": "dots"}', encoding="utf-8")          # a program of before: files in chart_find
    assert UI.last_chart_find(folder) == cf
    for t, chart in (("20261207_100000", "dots"), ("20261207_110000", "edges")):
        (cf / t).mkdir()
        (cf / t / "a.chart.json").write_text(json.dumps({"chart_id": chart, "targets": [{"found": True}, {"found": False}]}), encoding="utf-8")
    (cf / "20261207_110000" / "a.chart.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (cf / "20261207_120000").mkdir()                               # a recognition that wrote nothing (stopped)
    assert UI.last_chart_find(folder) == cf / "20261207_110000"
    shots = call(srv, "GET", "/api/job?id=" + jid)[1]["results"]["chart_find"]
    assert [(s["name"], s["chart"], s["found"], s["targets"]) for s in shots] == [("a", "edges", 1, 2)]
    assert shots[0]["picture"] == "chart_find/20261207_110000/a.chart.png"
    assert call(srv, "GET", "/files?id=%s&p=%s&t=%s" % (jid, shots[0]["picture"], KEY), key=None)[0] == 200


@pytest.mark.parametrize("without_pyyaml", [False, True])
def test_a_lens_with_its_own_materials_is_told(monkeypatch, without_pyyaml):
    """the page edits the common materials list; a lens block with its own list does not use it, and the page says so"""
    if without_pyyaml:
        monkeypatch.setitem(sys.modules, "yaml", None)            # import yaml fails: the lines are read
    text = (TEMPLATE / "job.yaml").read_text(encoding="utf-8")
    assert JF.own_materials(text) == []
    lines = text.splitlines()
    at = next(i for i, x in enumerate(lines) if x.startswith("slim:")) + 1
    own = "\n".join(lines[:at] + ["  materials: [materials/b.agf]    # 이 렌즈만"] + lines[at:]) + "\n"
    assert JF.own_materials(own) == ["slim"]
    assert JF.own_materials("target: {design: a.zmx, materials: [m.agf]}\nslim:\n  design: b.seq\n") == ["target"]
    assert JF.own_materials("materials: [m.agf]\ntarget:\n  design: a.zmx\n") == []


def test_the_ratios_the_program_takes():
    text = (TEMPLATE / "job.yaml").read_text(encoding="utf-8")
    assert yaml.safe_load(JF.change(text, JF.JOB_FIELDS, {"goal_ratio": "1.2"}))["spec"]["goal_ratio"] == 1.2
    for bad in ("1.6", "0", "-0.5"):
        with pytest.raises(JF.FormError, match="1.5 이하"):
            JF.change(text, JF.JOB_FIELDS, {"pass_ratio": bad})


def test_the_page_takes_its_stage_names_from_the_program(srv):
    from lensrestore import names as N
    d = call(srv, "GET", "/api/info")[1]
    assert d["stages"] == list(N.STAGES) and d["per_lens"] == list(N.PER_LENS)
    assert set(d["stage_words"]) >= set(N.STAGES) and isinstance(d["nvidia_driver"], bool)


def test_a_second_start_finds_the_open_page(srv, tmp_path):
    """started twice (a double-click more): the page that is open is opened again instead of a second server"""
    jobs = srv.jobs_dir
    assert UI.already_open(jobs) is None                          # no state file
    UI._write_private(jobs / UI.STATE_FILE, "not json")
    assert UI.already_open(jobs) is None
    UI._write_private(jobs / UI.STATE_FILE, json.dumps({"port": srv.port, "token": KEY, "pid": 1}))
    assert UI.already_open(jobs) == "http://127.0.0.1:%d/?t=%s" % (srv.port, KEY)
    UI._forget_state(jobs, "another-key")                          # a page that is not this one leaves the file alone
    assert (jobs / UI.STATE_FILE).is_file()
    UI._forget_state(jobs, KEY)
    assert not (jobs / UI.STATE_FILE).exists()
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    free = s.getsockname()[1]
    s.close()
    UI._write_private(jobs / UI.STATE_FILE, json.dumps({"port": free, "token": KEY, "pid": 1}))
    assert UI.already_open(jobs) is None                          # nothing answers there: a page left by a closed window


def test_quit_ends_the_server(tmp_path):
    s = UI.Server(0, tmp_path / "jobs", token=KEY)
    t = threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    assert call(s, "POST", "/api/quit", {})[0] == 200
    t.join(10)
    assert not t.is_alive()
    s.server_close()


def test_the_command_line_knows_the_page():
    from lensrestore import __main__ as M
    assert "ui" in M.COMMANDS and "python -m lensrestore ui" in M.__doc__
    with pytest.raises(SystemExit) as ex:
        M.main(["ui", "--help"])
    assert ex.value.code == 0


def test_the_launchers_make_the_environment_and_open_the_page():
    bat = (ROOT / "START_UI.bat").read_bytes()
    assert bat.count(b"\r\n") == bat.count(b"\n") and all(c < 128 for c in bat) and b"-m lensrestore ui" in bat and b"-m venv .venv" in bat
    for name in ("START_UI.command", "start_ui.sh"):
        sh = (ROOT / name).read_bytes()
        assert b"\r" not in sh and sh.startswith(b"#!/bin/sh\n") and b"-m lensrestore ui" in sh and b"-m venv .venv" in sh
    assert (ROOT / "START_UI.command").read_bytes() == (ROOT / "start_ui.sh").read_bytes()


def test_windows_starter_unpacks_the_python_that_comes_with_the_program():
    """Windows: the program carries python.org's Windows package; the starter checks its SHA-256 and unpacks it (no question, no download)"""
    import hashlib
    import re
    bat = (ROOT / "START_UI.bat").read_text(encoding="ascii")
    ver = re.search(r'set "PYV=(3\.12\.\d+)"', bat).group(1)
    sha = re.search(r'set "PYSHA=([0-9a-f]{64})"', bat).group(1)
    assert 'set "PYZIP=runtime\\python-%s-amd64.zip"' % ver in bat and ".python\\python.exe" in bat
    assert 'System32\\certutil.exe" -hashfile "%PYZIP%" SHA256' in bat and 'System32\\tar.exe" -xf "%PYZIP%"' in bat
    assert "set /p" not in bat and "powershell" not in bat.lower() and "Invoke-WebRequest" not in bat
    # one window at a time while setting up, the program next to the starter, the unpacked Python test-run before use
    assert '9>>".setup.lock"' in bat and 'if not exist "lensrestore\\__main__.py" goto notall' in bat
    assert '".python.part\\python\\python.exe" -c "%NEED%"' in bat and "setlocal EnableExtensions DisableDelayedExpansion" in bat
    if (ROOT / ".gitignore").is_file():                            # the upload copy carries python.org's file, unchanged
        zf = ROOT / "runtime" / ("python-%s-amd64.zip" % ver)
        assert hashlib.sha256(zf.read_bytes()).hexdigest() == sha


def test_without_python_macos_and_linux_download_a_checked_one():
    """macOS, Linux without Python 3.12+: the starter asks, then downloads Python into the program folder and checks its SHA-256"""
    import re
    sh = (ROOT / "start_ui.sh").read_text(encoding="ascii")
    builds = re.findall(r'\) echo "([a-z0-9_]+-[a-z0-9_-]+) ([0-9a-f]{64})" ;;', sh)
    assert {b for b, _ in builds} == {"aarch64-apple-darwin", "x86_64-apple-darwin", "x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu"}
    assert len({h for _, h in builds}) == 4 and re.search(r"PBS_PY=3\.12\.\d+\+\d{8}\n", sh) and 'read -r answer' in sh
    # Intel Macs: the packages exist for 3.12 only; Apple's python3 stub would open a system install window
    assert "Darwin-x86_64 ] && NEED=" in sh and "sys.version_info[:2] == (3, 12)" in sh and "xcode-select -p" in sh
    assert "mkdir .setup.lock" in sh and "[ -f lensrestore/__main__.py ]" in sh
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split() if (ROOT / ".gitignore").is_file() else None
    if ignored is not None:                                        # the upload copy: the downloaded Python never goes into a commit
        assert {".python/", ".python.part/", ".venv/", ".venv.broken/", ".setup.lock"} <= set(ignored)


def test_the_sheet_card_says_how_the_design_programs_values_agree(srv):
    """the design stage writes the agreement with the design program's values into the sheet file; the page shows its lines"""
    jid = make_job(srv)
    lenses = srv.jobs_dir / "pair_01" / "work" / "lenses"
    lenses.mkdir(parents=True)
    (lenses / "target.sheet.txt").write_text("sheet\n", encoding="utf-8")
    said = {"state": "differs", "file": "reference/target.yaml", "n": 6, "n_off": 1, "n_missed": 0,
            "lines": ["[설계 프로그램 값] reference/target.yaml 의 값 6개 가운데 1개가 허용 오차 밖입니다.", "  F수 (근축): ..."]}
    (lenses / "target.sheet.json").write_text(json.dumps({"reference_check": said}), encoding="utf-8")
    (lenses / "slim.sheet.txt").write_text("sheet\n", encoding="utf-8")
    d = call(srv, "GET", "/api/job?id=" + jid)[1]
    assert d["results"]["lenses"]["target"]["reference"] == said
    assert d["results"]["lenses"]["slim"]["reference"] is None           # a sheet of an earlier version has no comparison
    page = (Path(UI.__file__).parent / "page.html").read_text(encoding="utf-8")
    assert "명령 줄의 design 명령을 쓰십시오" not in page and 'rc.state === "differs"' in page


def test_the_progress_view_keeps_the_design_programs_values_in_sight(tmp_path):
    """while '전체 실행' goes on into the long steps, the design step of the progress view keeps the first line of the
    comparison (red when values are off or could not be compared); no line when no values file was found"""
    from lensrestore.ui import watch as W
    lenses = tmp_path / "lenses"
    lenses.mkdir()
    for r, state in (("target", "differs"), ("slim", "none")):
        (lenses / (r + ".sheet.txt")).write_text("[판독 점검] 크게 잘못 읽은 흔적이 없습니다.\n", encoding="utf-8")
        (lenses / (r + ".sheet.json")).write_text(json.dumps({"reference_check": {"state": state, "lines": ["[설계 프로그램 값] " + state]}}),
                                                  encoding="utf-8")
    notes = W._design(tmp_path)["notes"]
    assert {"lens": "target", "what": "[설계 프로그램 값] differs", "bad": True} in notes
    assert [n["lens"] for n in notes if n["what"].startswith("[설계 프로그램 값]")] == ["target"]
