# -*- coding: utf-8 -*-
"""The GPU mode and the CPU mode of a run: the names the job file and the command line take, which one wins, what a stage runs on
and what it says when the mode asked for cannot run here, that `run` hands the mode to every stage, that the CPU mode keeps the
graphics card closed and what `check` says about the modes.  No ray tracing and no computing on a graphics card (torch's answers
about the card are replaced by stand-ins; one test asks a new process whether a hidden card stays hidden)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lensrestore import __main__ as M  # noqa: E402
from lensrestore import pipeline as P  # noqa: E402
from lensrestore import setup_env as S  # noqa: E402

SENSOR = "name: test\nwidth_px: 4000\nheight_px: 3000\npixel_pitch_um: 2.0\nspectral: {}\n"
JOB = "work: out\nsensor: s.yaml\ntarget: {design: a.zmx}\nslim: {design: b.seq}\nspec: {mtf_lp_mm: 60}\n"
THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")


def write_job(tmp_path, extra=""):
    (tmp_path / "s.yaml").write_text(SENSOR, encoding="utf-8")
    f = tmp_path / "job.yaml"
    f.write_text(JOB + extra, encoding="utf-8")
    return f


def stand_in_card(monkeypatch, torch, usable, count=1, cuda="13.0"):
    """what torch says about the graphics card: usable or not, how many cards, which build (cuda None = the CPU build); the small
    computation of a stage on the card works (no real card is touched)"""
    monkeypatch.setattr(torch.cuda, "is_available", lambda: usable)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: count if usable else 0)
    monkeypatch.setattr(torch.cuda, "get_device_name", lambda d=None: "Card A")
    monkeypatch.setattr(torch.version, "cuda", cuda)
    monkeypatch.setattr(P, "card_fails", lambda device: "")


# ------------------------------------------------------------------------------------------------ the names and which one wins

@pytest.mark.parametrize("text, name", [
    ("auto", "auto"), ("gpu", "cuda"), ("GPU", "cuda"), ("cuda", "cuda"), ("cpu", "cpu"), (" Cpu ", "cpu"), ("gpu:1", "cuda:1"),
    ("cuda:0", "cuda:0"), ("tpu", None), ("gpu:x", None), ("gpu1", None), ("", None),
    ("gpu:01", "cuda:1"), ("gpu:00", "cuda:0"), ("gpu:١", None), ("gpu:-1", None), ("gpu:", None)])   # written as torch reads it
def test_the_names_of_the_modes(text, name):
    assert P.device_name(text) == name


def test_every_card_name_the_program_accepts_is_one_torch_accepts():
    torch = pytest.importorskip("torch")
    for text in ("gpu", "gpu:0", "gpu:01", "gpu:007", "cuda:12"):
        assert str(torch.device(P.device_name(text))) == P.device_name(text)


@pytest.mark.parametrize("extra, arg, device, origin", [
    ("", None, "auto", "기본값"),
    ("compute: {device: gpu}\n", None, "cuda", "작업 파일"),
    ("compute: {device: cpu}\n", None, "cpu", "작업 파일"),
    ("compute: {device: gpu}\n", "cpu", "cpu", "--device"),
    ("compute: {device: cpu}\n", "gpu", "cuda", "--device"),
    ("", "gpu:1", "cuda:1", "--device"),
])
def test_the_command_line_wins_over_the_job_file(tmp_path, extra, arg, device, origin):
    job = P.Job(write_job(tmp_path, extra), arg)
    assert job.compute["device"] == device and job.device_from == origin


def test_a_mode_that_is_none_of_them_is_refused(tmp_path):
    with pytest.raises(SystemExit) as e:
        P.Job(write_job(tmp_path, "compute: {device: tpu}\n"))
    assert "compute.device" in str(e.value) and "gpu" in str(e.value)
    with pytest.raises(SystemExit) as e:
        P.Job(write_job(tmp_path), "tpu")
    assert "--device" in str(e.value)


# ------------------------------------------------------------------------------------------------ what a stage runs on

@pytest.mark.parametrize("asked, usable, count, cuda, result", [
    ("auto", True, 1, "13.0", "cuda"),
    ("auto", False, 0, "13.0", "cpu"),           # a card build of torch that cannot use the card: auto falls back
    ("auto", False, 0, None, "cpu"),             # the CPU build of torch
    ("cpu", True, 1, "13.0", "cpu"),
    ("gpu", True, 1, "13.0", "cuda"),
    ("gpu:1", True, 2, "13.0", "cuda:1"),
])
def test_what_a_stage_runs_on_and_says(tmp_path, monkeypatch, capsys, asked, usable, count, cuda, result):
    torch = pytest.importorskip("torch")
    stand_in_card(monkeypatch, torch, usable, count, cuda)
    job = P.Job(write_job(tmp_path), asked)
    assert P.use_device(job) == result
    out = capsys.readouterr().out
    assert ("계산 장치: GPU, Card A" in out) == result.startswith("cuda") and ("계산 장치: CPU" in out) == (result == "cpu")


@pytest.mark.parametrize("asked, usable, count, cuda, hidden, word", [
    ("gpu", False, 0, None, None, "setup --torch gpu"),             # the CPU build of torch (an NVIDIA card is there)
    ("gpu", False, 0, "13.0", "-1", "모든 그래픽 카드를 가립니다"),   # the card hidden by the environment
    ("gpu", False, 0, "13.0", "0", "드라이버나 카드 문제"),           # a value that names a card hides nothing: not blamed alone
    ("gpu", False, 0, "13.0", None, "check"),                        # a driver or card problem
    ("gpu:2", True, 1, "13.0", None, "카드 번호 2"),                 # no such card
])
def test_the_gpu_mode_that_cannot_run_here_stops_with_what_to_do(tmp_path, monkeypatch, asked, usable, count, cuda, hidden, word):
    torch = pytest.importorskip("torch")
    stand_in_card(monkeypatch, torch, usable, count, cuda)
    monkeypatch.setattr(S, "gpu_info", lambda exe=None: {"name": "x", "cuda": (13, 0), "cc": (8, 6)})
    monkeypatch.setattr(S.platform, "system", lambda: "Windows")
    if hidden is None:
        monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    else:
        monkeypatch.setenv("CUDA_VISIBLE_DEVICES", hidden)
    job = P.Job(write_job(tmp_path), asked)
    with pytest.raises(SystemExit) as e:
        P.use_device(job)
    assert word in str(e.value) and "--device cpu" in str(e.value) and ".." not in str(e.value)


@pytest.mark.parametrize("system, found", [("Darwin", False), ("Windows", False), ("Windows", True)])
def test_the_stop_of_the_gpu_mode_reads_well_whatever_the_advice(tmp_path, monkeypatch, system, found):
    torch = pytest.importorskip("torch")
    stand_in_card(monkeypatch, torch, False, 0, None)
    monkeypatch.setattr(S, "gpu_info", lambda exe=None: {"name": "x", "cuda": (13, 0), "cc": (8, 6)} if found else None)
    monkeypatch.setattr(S, "SMI_PROBLEM", [])
    monkeypatch.setattr(S.platform, "system", lambda: system)
    with pytest.raises(SystemExit) as e:
        P.use_device(P.Job(write_job(tmp_path, "compute: {device: gpu}\n")))
    text = str(e.value)
    assert ".." not in text and "고른 곳: 작업 파일" in text and text.endswith("--device cpu 를 붙이십시오.")


def test_a_card_this_torch_cannot_compute_on(tmp_path, monkeypatch, capsys):
    torch = pytest.importorskip("torch")
    stand_in_card(monkeypatch, torch, True)
    monkeypatch.setattr(P, "card_fails", lambda device: "RuntimeError: CUDA error: no kernel image is available for execution on the device")
    assert P.use_device(P.Job(write_job(tmp_path))) == "cpu"                    # auto: the processor, with the reason
    out = capsys.readouterr().out
    assert "계산 장치: CPU" in out and "계산 장치: GPU" not in out and "no kernel image" in out
    with pytest.raises(SystemExit) as e:                                         # the GPU mode asked for: stop with what to do
        P.use_device(P.Job(write_job(tmp_path), "gpu"))
    assert "setup --reinstall-torch" in str(e.value) and "--device cpu" in str(e.value)


@pytest.mark.parametrize("error", ["RuntimeError: CUDA error: out of memory",
                                   "RuntimeError: CUDA error: CUDA-capable device(s) is/are busy or unavailable"])
def test_a_busy_card_is_not_sent_to_another_torch_download(tmp_path, monkeypatch, capsys, error):
    torch = pytest.importorskip("torch")
    stand_in_card(monkeypatch, torch, True)
    monkeypatch.setattr(P, "card_fails", lambda device: error)
    assert P.use_device(P.Job(write_job(tmp_path))) == "cpu"
    assert "lensrestore check" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        P.use_device(P.Job(write_job(tmp_path), "gpu"))
    text = str(e.value)
    assert "--reinstall-torch" not in text and "다른 프로그램" in text and "lensrestore check" in text and "--device cpu" in text


def test_card_fails_computes_on_the_device_it_is_given():
    torch = pytest.importorskip("torch")
    assert P.card_fails("cpu") == ""
    assert P.card_fails("no-such-device").startswith("RuntimeError")


def test_a_stage_on_card_n_makes_card_n_the_current_card_before_the_memory_share_is_set(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    from lensrestore.engine.core import manifest
    calls = []
    monkeypatch.setattr(P.Job, "activate", lambda self: self)
    monkeypatch.setattr(P, "use_device", lambda job: "cuda:1")
    monkeypatch.setattr(torch.cuda, "set_device", lambda d: calls.append(("set_device", str(d))))
    monkeypatch.setattr(manifest, "limit_threads", lambda *a: calls.append(("limit_threads",)))
    monkeypatch.setitem(P.STAGE_FN, "charts", lambda job, lens: calls.append(("charts", job.compute["device"])) or 0)
    assert P.run_stage(str(write_job(tmp_path)), "charts", "slim", "gpu:1") == 0
    assert calls == [("set_device", "cuda:1"), ("limit_threads",), ("charts", "cuda:1")]


@pytest.mark.parametrize("strength, on_card", [("edge", True), ("ramp", False)])
def test_the_edge_restoration_takes_the_card_check_and_card_n_too(tmp_path, monkeypatch, strength, on_card):
    torch = pytest.importorskip("torch")
    from lensrestore.engine.core import manifest
    calls = []
    monkeypatch.setattr(P.Job, "activate", lambda self: self)
    monkeypatch.setattr(P, "use_device", lambda job: calls.append(("use_device",)) or "cuda:1")
    monkeypatch.setattr(torch.cuda, "set_device", lambda d: calls.append(("set_device", str(d))))
    monkeypatch.setattr(manifest, "limit_threads", lambda *a: None)
    monkeypatch.setitem(P.STAGE_FN, "restore", lambda job, lens: calls.append(("restore", job.restore["strength"])) or 0)
    assert P.run_stage(str(write_job(tmp_path, "restore: {strength: %s}\n" % strength)), "restore", None, "gpu:1") == 0
    assert calls == ([("use_device",), ("set_device", "cuda:1")] if on_card else []) + [("restore", strength)]


@pytest.mark.parametrize("value, hidden", [
    (None, False), ("", True), ("-1", True), (" -1 ", True), ("none", True), ("0", False), ("1,0", False), ("GPU-8a1b", False),
    ("MIG-x", False)])
def test_which_values_of_cuda_visible_devices_hide_every_card(value, hidden):
    assert P.hides_every_card(value) == hidden


def test_only_the_ray_tracing_and_picture_stages_use_the_mode():
    assert set(P.DEVICE_STAGES) == {"prepare", "charts", "windows", "scenes"} and set(P.DEVICE_STAGES) <= set(P.STAGES)


def test_run_hands_the_mode_to_every_stage(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(P.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    assert P.run_all(str(tmp_path / "job.yaml"), "windows", "restore", device="cpu") == 0
    assert len(calls) == 7 and all(c[c.index("--device") + 1] == "cpu" for c in calls)
    calls.clear()
    assert P.run_all(str(tmp_path / "job.yaml"), "learn", "learn") == 0
    assert len(calls) == 2 and not any("--device" in c for c in calls)


# ------------------------------------------------------------------------------------------------ the command line

@pytest.fixture
def cli(monkeypatch):
    """main() with the package offer and the stages replaced: what reaches the pipeline (the environment is put back afterwards)"""
    seen = []
    monkeypatch.setattr(S, "ensure", lambda kind, argv, cpu=False: None)
    monkeypatch.setattr(P, "run_stage", lambda job, stage, lens=None, device=None, piece=None: seen.append(("stage", stage, lens, device)) or 0)
    monkeypatch.setattr(P, "run_all", lambda job, first, last, rest, device=None: seen.append(("run", first, last, device)) or 0)
    for k in THREAD_VARS:
        monkeypatch.setenv(k, os.environ.get(k) or "4")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "untouched")
    return seen


@pytest.mark.parametrize("argv, extra, want, hidden", [
    (["stage", "JOB", "prepare", "--lens", "slim", "--device", "gpu"], "", ("stage", "prepare", "slim", "cuda"), False),
    (["stage", "JOB", "prepare", "--lens", "slim", "--device", "cpu"], "", ("stage", "prepare", "slim", "cpu"), True),
    (["stage", "JOB", "learn", "--lens", "slim"], "compute: {device: cpu}\n", ("stage", "learn", "slim", None), True),
    (["stage", "JOB", "learn", "--lens", "slim"], "compute: {device: gpu}\n", ("stage", "learn", "slim", None), False),
    (["run", "JOB", "--device", "cpu"], "compute: {device: gpu}\n", ("run", "design", "judge", "cpu"), True),
    (["run", "JOB", "--device", "GPU"], "compute: {device: cpu}\n", ("run", "design", "judge", "cuda"), False),
    (["run", "JOB"], "", ("run", "design", "judge", None), False),
])
def test_the_command_line_hands_the_mode_on_and_the_cpu_mode_keeps_the_card_closed(tmp_path, cli, argv, extra, want, hidden):
    job = str(write_job(tmp_path, extra))
    assert M.main([job if a == "JOB" else a for a in argv]) == 0
    assert cli == [want]
    assert os.environ["CUDA_VISIBLE_DEVICES"] == ("-1" if hidden else "untouched")


def test_the_mode_is_read_from_a_job_file_saved_by_a_windows_editor(tmp_path, cli):
    f = write_job(tmp_path)
    f.write_bytes(("# 한글 설명\n" + JOB + "compute: {device: cpu}\n").encode("cp949"))
    assert M.main(["stage", str(f), "learn", "--lens", "slim"]) == 0
    assert os.environ["CUDA_VISIBLE_DEVICES"] == "-1"


def test_a_mode_the_command_line_does_not_know_is_refused(tmp_path, cli, capsys):
    with pytest.raises(SystemExit) as e:
        M.main(["run", str(write_job(tmp_path)), "--device", "tpu"])
    assert e.value.code == 2 and "--device" in capsys.readouterr().err and cli == []


def test_help_and_a_mistyped_stage_need_no_package(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(S, "ensure", lambda kind, argv, cpu=False: seen.append(kind) or 5)
    for argv in (["run", "--help"], ["stage", "--help"], ["clean", "--help"], ["layouts", "--help"]):
        with pytest.raises(SystemExit) as e:
            M.main(argv)
        assert e.value.code == 0
    with pytest.raises(SystemExit) as e:
        M.main(["stage", "job.yaml", "lern"])
    assert e.value.code == 2 and "lern" in capsys.readouterr().err
    monkeypatch.setattr(S, "missing", lambda kind="full": [("numpy", "numpy>=1.26,<3")])
    assert M.main(["design", "--help"]) == 0 and M.main(["chartfind", "-h"]) == 0
    assert seen == [] and "setup --core" in capsys.readouterr().out


@pytest.mark.parametrize("text, enc, want", [
    ("compute: {threads: 2}\n", "utf-8", "2"), ("# 한글 설명\ncompute: {threads: 2}\n", "cp949", "2"),
    ("compute: {threads: 2}\n", "utf-16", "2"), ("compute: {threads: }\n", "utf-8", "4"), ("compute:\n  threads:\n", "utf-8", "4"),
    ("work: out\n", "utf-8", "4")])
def test_the_thread_limit_is_read_from_every_job_file_the_pipeline_reads(tmp_path, monkeypatch, text, enc, want):
    for k in THREAD_VARS:
        monkeypatch.setenv(k, "64")
    f = tmp_path / "job.yaml"
    f.write_bytes(text.encode(enc))
    M._threads_first(str(f))
    assert [os.environ[k] for k in THREAD_VARS] == [want] * len(THREAD_VARS)


# main() in a new process, its two early steps watched: they must run before numpy and torch are loaded (the thread limit is read
# by numpy once, at import; the CPU mode must hide the card before torch looks).  The process stops right after them.
ORDER_CHILD = ("import json, sys\n"
               "from lensrestore import __main__ as M, setup_env as S\n"
               "S.ensure = lambda kind, argv, cpu=False: None\n"
               "seen = []\n"
               "def spy(name):\n"
               "    real = getattr(M, name)\n"
               "    def f(*a):\n"
               "        seen.append([name, 'numpy' in sys.modules, 'torch' in sys.modules])\n"
               "        out = real(*a)\n"
               "        if name == '_cpu_hides_card':\n"
               "            print(json.dumps(seen))\n"
               "            raise SystemExit(0)\n"
               "        return out\n"
               "    return f\n"
               "M._threads_first, M._cpu_hides_card = spy('_threads_first'), spy('_cpu_hides_card')\n"
               "M.main(sys.argv[1:])\n")


def test_the_thread_limit_and_the_cpu_mode_come_before_numpy_and_torch_are_loaded(tmp_path):
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-c", ORDER_CHILD, "stage", str(write_job(tmp_path)), "learn", "--lens", "slim", "--device", "cpu"],
                       cwd=str(tmp_path), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    assert r.returncode == 0, r.stderr[-1500:]
    assert json.loads(r.stdout.strip().splitlines()[-1]) == [["_threads_first", False, False], ["_cpu_hides_card", False, False]]


def test_a_hidden_card_stays_hidden_in_a_new_process():
    pytest.importorskip("torch")
    env = dict(os.environ, CUDA_VISIBLE_DEVICES="-1")
    out = subprocess.run([sys.executable, "-c", "import torch; print(torch.cuda.is_available())"], env=env, capture_output=True,
                         text=True, timeout=300)
    assert out.returncode == 0 and out.stdout.strip().splitlines()[-1] == "False"


# ------------------------------------------------------------------------------------------------ what check says

@pytest.mark.parametrize("cuda, system, found, hidden, words", [
    (None, "Windows", True, None, ("CPU 판", "cpu 만", "setup --torch gpu")),
    (None, "Windows", False, None, ("CPU 판", "cpu 만", "NVIDIA 그래픽 카드를 찾지 못했습니다")),    # no advice to download 2~4 GB
    (None, "Darwin", False, None, ("CPU 판", "cpu 만", "macOS")),
    ("13.0", "Windows", True, None, ("쓸 수 있는 카드 없음", "찾지 못함", "cpu 만")),
    ("13.0", "Windows", True, "-1", ("모든 카드를 가림", "cpu 만")),
    ("13.0", "Windows", True, "0", ("쓰지 못함", "'0' 도 확인", "cpu 만")),
])
def test_check_names_the_modes_this_computer_can_run(monkeypatch, capsys, cuda, system, found, hidden, words):
    torch = pytest.importorskip("torch")
    stand_in_card(monkeypatch, torch, False, 0, cuda)
    monkeypatch.setattr(S, "gpu_info", lambda exe=None: {"name": "x", "cuda": (13, 0), "cc": (8, 6)} if found else None)
    monkeypatch.setattr(S.platform, "system", lambda: system)
    if hidden is None:
        monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    else:
        monkeypatch.setenv("CUDA_VISIBLE_DEVICES", hidden)
    assert M._modes() == (True, "")
    out = capsys.readouterr().out
    assert all(w in out for w in words), out
    assert ("setup --torch gpu" in out) == (cuda is None and found and system != "Darwin")


class _Props:
    total_memory = 16 * 2 ** 30


@pytest.mark.parametrize("count, error, words, reinstall", [
    (1, None, ("Card A, 16.0 GB, 계산 확인", "gpu 와 cpu 모두"), False),
    (2, None, ("계산 확인, 카드 2 개 (gpu:0 ~ gpu:1)", "gpu 와 cpu 모두"), False),
    (1, "CUDA error: no kernel image is available for execution on the device", ("Card A 를 찾았지만 계산이 실패함", "no kernel image",
                                                                               "cpu 만"), True),
    (1, "CUDA error: out of memory", ("Card A 를 찾았지만 계산이 실패함", "out of memory", "cpu 만"), False),     # a busy card
])
def test_check_computes_on_a_card_torch_sees(monkeypatch, capsys, count, error, words, reinstall):
    torch = pytest.importorskip("torch")
    stand_in_card(monkeypatch, torch, True, count)
    monkeypatch.setattr(torch.cuda, "get_device_properties", lambda d=None: _Props())
    real = torch.ones

    def ones(*a, **k):                                   # the small computation of check, on the processor instead of a card
        if error:
            raise RuntimeError(error + "\nCUDA kernel errors ...")
        return real(*a)
    monkeypatch.setattr(torch, "ones", ones)
    good, why = M._modes()
    out = capsys.readouterr().out
    assert all(w in out for w in words), out
    assert good == (error is None) and ("gpu 와 cpu 모두" in out) == (error is None)
    assert ("setup --reinstall-torch" in why) == reinstall and (error is None or "--device cpu" in why)
    assert error is None or reinstall or "다른 프로그램" in why


@pytest.mark.parametrize("pair, rc, words", [
    ("", 0, ("전체 흐름: 준비됨",)),
    ("RuntimeError: Numpy is not available", 1, ("torch 와 numpy: 배열을 주고받지 못함 (RuntimeError: Numpy is not available)",
                                                   "전체 흐름: 준비 안 됨", "setup --reinstall-torch")),
])
def test_check_finds_a_torch_that_cannot_hand_arrays_to_numpy(monkeypatch, capsys, pair, rc, words):
    import importlib
    import types
    real = importlib.import_module
    names = M.CORE_PACKAGES + ("torch", "cv2", "psutil")
    monkeypatch.setattr(importlib, "import_module",
                        lambda name, package=None: types.SimpleNamespace(__version__="1.0") if name in names else real(name, package))
    monkeypatch.setattr(M, "_torch_numpy", lambda: pair)
    monkeypatch.setattr(M, "_modes", lambda: (True, ""))
    assert M._check() == rc
    out = capsys.readouterr().out
    assert all(w in out for w in words), out


def test_torch_and_numpy_of_this_computer_hand_arrays_to_each_other():
    pytest.importorskip("numpy")
    pytest.importorskip("torch")
    assert M._torch_numpy() == ""
