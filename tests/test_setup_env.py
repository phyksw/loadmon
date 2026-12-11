# -*- coding: utf-8 -*-
"""The installer of the missing packages (python -m lensrestore setup and the offer of the other commands): what it reads about the
graphics card, which torch builds it tries and in what order, how it checks a build right after installing it and what it does when
the card cannot run that build, what it counts as missing, that a command asks before it downloads anything, and that the small
commands run without the big packages.  Nothing is downloaded: pip, nvidia-smi and the check of torch are replaced by stand-ins."""
import argparse
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lensrestore import setup_env as S  # noqa: E402

FULL_ONLY = ("torch", "cv2", "psutil")          # the packages that only the full flow needs


def card(cuda, cc, name="x"):
    return {"name": name, "cuda": cuda, "cc": cc}


# ------------------------------------------------------------------------------------------------ what is read about the card

def test_cuda_version_from_both_nvidia_smi_headers():
    assert S.parse_smi("| NVIDIA-SMI 551.86   Driver Version: 551.86   CUDA Version: 12.4     |") == (12, 4)
    assert S.parse_smi("| NVIDIA-SMI 621.24   KMD Version: 621.24   CUDA UMD Version: 13.5     |") == (13, 5)
    assert S.parse_smi("no card here") is None


def test_compute_capability():
    assert S.parse_cc("8.6") == (8, 6) and S.parse_cc(" 12.0 ") == (12, 0)
    assert S.parse_cc("[N/A]") is None and S.parse_cc("") is None and S.parse_cc(None) is None


class Done:
    """what subprocess.run gives back"""
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


HEAD = "| NVIDIA-SMI 581.42   Driver Version: 581.42   CUDA Version: 13.0     |\n"


def _smi(monkeypatch, head, both=None, name=None):
    """nvidia-smi stand-in: head = the plain call, both = the query of name and compute capability, name = the query of the name"""
    def run(cmd, timeout=120):
        if len(cmd) == 1:
            return head
        return both if cmd[1] == "--query-gpu=name,compute_cap" else name
    monkeypatch.setattr(S, "_run", run)


def test_card_name_driver_and_compute_capability(monkeypatch):
    _smi(monkeypatch, Done(stdout=HEAD), both=Done(stdout="NVIDIA Card A, 8.9\n"))
    assert S.gpu_info("nvidia-smi") == {"name": "NVIDIA Card A", "cuda": (13, 0), "cc": (8, 9)}


def test_an_old_driver_without_compute_capability(monkeypatch):
    _smi(monkeypatch, Done(stdout=HEAD.replace("13.0", "11.4")),
         both=Done(returncode=2, stdout='Field "compute_cap" is not a valid field to query.\n'), name=Done(stdout="NVIDIA Card B\n"))
    assert S.gpu_info("nvidia-smi") == {"name": "NVIDIA Card B", "cuda": (11, 4), "cc": None}


def test_a_failing_nvidia_smi_counts_as_no_card_and_says_why(monkeypatch):
    msg = "NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver."
    _smi(monkeypatch, Done(returncode=9, stdout=msg + "\n"))
    assert S.gpu_info("nvidia-smi") is None and S.SMI_PROBLEM == [msg]
    _smi(monkeypatch, None)
    assert S.gpu_info("nvidia-smi") is None and S.SMI_PROBLEM == ["nvidia-smi 를 실행하지 못했습니다"]
    monkeypatch.setattr(S, "_find_smi", lambda: None)
    assert S.gpu_info() is None and S.SMI_PROBLEM == []


# ------------------------------------------------------------------------------------------------ the builds and their order

def _tags(plan):
    return [t for _, _, t in plan]


@pytest.mark.parametrize("gpu, tags", [
    (card((13, 5), (12, 0)), ["cu130", "cu129", "cu128", "cpu"]),                                    # newest cards: CUDA 12.8 and later
    (card((13, 0), (8, 6)), ["cu130", "cu129", "cu128", "cu126", "cu124", "cu121", "cu118", "cpu"]),
    (card((13, 0), (6, 1)), ["cu126", "cu124", "cu121", "cu118", "cpu"]),       # no code for this card in CUDA 12.8 and later
    (card((12, 9), (7, 0)), ["cu126", "cu124", "cu121", "cu118", "cpu"]),       # the same
    (card((12, 6), (8, 9)), ["cu126", "cu124", "cu121", "cu118", "cpu"]),       # the driver runs CUDA 12.6 at most
    (card((12, 4), (12, 0)), ["cpu"]),                       # the builds with code for this card need a newer driver
    (card((12, 4), (3, 5)), ["cpu"]),                        # no build has code for this card
    (card((11, 4), (7, 5)), ["cpu"]),                        # a driver older than every build
    (card(None, (8, 6)), ["cu126", "cu130", "cu129", "cu128", "cu124", "cu121", "cu118", "cpu"]),   # driver not known: widest first
    (card(None, (12, 0)), ["cu130", "cu129", "cu128", "cpu"]),
    (card(None, None), ["cu126", "cu130", "cu129", "cu128", "cu124", "cu121", "cu118", "cpu"]),
])
def test_builds_that_fit_the_driver_and_the_card_newest_first_processor_last(gpu, tags):
    assert _tags(S.torch_plan("auto", gpu, system="Windows")) == tags
    assert _tags(S.torch_plan("auto", gpu, system="Linux")) == tags


def test_processor_build_without_a_card_or_when_asked_and_the_general_index_on_macos():
    assert _tags(S.torch_plan("auto", None, system="Windows")) == ["cpu"]
    assert _tags(S.torch_plan("cpu", card((13, 0), (8, 6)), system="Linux")) == ["cpu"]
    assert _tags(S.torch_plan("auto", card((13, 0), (8, 6)), system="Darwin")) == ["pypi"]
    assert _tags(S.torch_plan("cuda", None, system="Windows")) == ["cu126", "cu130", "cu129", "cu128", "cu124", "cu121", "cu118", "cpu"]


def test_a_named_build_is_the_only_one_tried():
    assert _tags(S.torch_plan("cu124", card((13, 0), (8, 6)), system="Windows")) == ["cu124"]


def test_every_plan_asks_for_the_same_torch_and_names_its_index():
    for plan in (S.torch_plan("auto", card((13, 0), None), system="Windows"), S.torch_plan("auto", None, system="Darwin")):
        for _, args, tag in plan:
            assert args[0] == S.TORCH
            assert tag == "pypi" or args[args.index("--index-url") + 1] == S.INDEX + tag
    labels = [label for label, _, _ in S.torch_plan("auto", card((13, 0), (8, 6)), system="Windows")]
    assert "CUDA 13.0" in labels[0] and "CUDA 12.6" in labels[3] and "CUDA 11.8" in labels[-2]


# ------------------------------------------------------------------------------------------------ what the check of torch means

def probe_for(tag, gpu=True, **kw):
    """the check of an installed torch build (the computation on the card worked unless kw says otherwise)"""
    p = {"version": "2.14.1+" + tag, "cuda": None if tag == "cpu" else "%s.%s" % (tag[2:-1], tag[-1]), "gpu": gpu}
    if gpu:
        p.update(name="x", cc=[8, 6], sum=16.0)
    p.update(kw)
    return p


NO_CODE = "RuntimeError: CUDA error: no kernel image is available for execution on the device"


@pytest.mark.parametrize("probe, gpu, verdict", [
    (probe_for("cu130"), card((13, 0), (8, 6)), "ok"),
    (probe_for("cu130", sum=0.0), card((13, 0), (8, 6)), "fail"),                       # a wrong result
    (probe_for("cu130", sum=None, error=NO_CODE), card((13, 0), None), "arch"),
    (probe_for("cu130", sum=None, error="RuntimeError: CUDA error",
               note="NVIDIA Card C with CUDA capability sm_61 is not compatible with the current PyTorch installation."),
     card((13, 0), None), "arch"),
    (probe_for("cu130", sum=None, error="RuntimeError: CUDA driver version is insufficient for CUDA runtime version"),
     card(None, None), "driver"),
    (probe_for("cu130", sum=None, error="RuntimeError: CUDA error: out of memory"), card((13, 0), (8, 6)), "fail"),
    (probe_for("cu130", gpu=False), card((13, 0), (8, 6)), "driver"),                  # a card build that does not see the card
    (probe_for("cu130", gpu=False), None, "cpu"),                                      # ... where there is no card
    (probe_for("cpu", gpu=False), card((13, 0), (8, 6)), "cpu"),
    ({"version": None, "gpu": False, "error": "OSError: [WinError 126] fbgemm.dll"}, None, "broken"),
    (None, None, "broken"),
])
def test_what_a_check_of_torch_means(probe, gpu, verdict):
    assert S.classify(probe, gpu) == verdict


def test_the_driver_version_in_the_message_of_torch():
    p = {"note": "CUDA initialization: The NVIDIA driver on your system is too old (found version 11040). Please update your GPU driver"}
    assert S.driver_cuda(p) == (11, 4) and S.driver_cuda({"note": "nothing"}) is None


# ------------------------------------------------------------------------------------------------ installing torch

class Installer:
    """stand-ins for the package index, pip and the check of torch.  probes: build -> its check once installed;
    index: build -> what the package index says (default: it has the build); fails: build -> exit code of pip"""
    def __init__(self, monkeypatch, probes, index=None, fails=None, system="Windows"):
        self.calls, self.installed = [], None
        self.probes, self.index, self.fails = probes, index or {}, fails or {}
        monkeypatch.setattr(S.platform, "system", lambda: system)
        monkeypatch.setattr(S, "_index_check", lambda args: self.index.get(self.tag(args), True))
        monkeypatch.setattr(S, "_pip", self.pip)
        monkeypatch.setattr(S, "probe_torch", lambda hide_card=False: self.probes[self.installed])
        monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)

    @staticmethod
    def tag(args):
        return args[args.index("--index-url") + 1].rsplit("/", 1)[-1] if "--index-url" in args else "pypi"

    def pip(self, args):
        self.calls.append(args)
        rc = self.fails.get(self.tag(args), 0)
        if rc == 0:
            self.installed = self.tag(args)
        return rc

    def builds(self):
        """the builds installed, in order (the second pip call of a replacement left out)"""
        return [self.tag(a) for a in self.calls if "--no-deps" not in a]


def test_the_first_build_that_computes_on_the_card_is_kept(monkeypatch):
    ins = Installer(monkeypatch, {"cu130": probe_for("cu130")})
    assert S.install_torch("auto", card((13, 0), (8, 6))) == 0
    assert [ins.tag(a) for a in ins.calls] == ["cu130"] and "--force-reinstall" not in ins.calls[0]


def test_a_build_without_code_for_the_card_leads_to_a_build_that_has_it(monkeypatch):
    no_code = probe_for("cu130", cc=[6, 1], sum=None, error=NO_CODE)              # the card's compute capability was not known
    ins = Installer(monkeypatch, {"cu130": no_code, "cu126": probe_for("cu126", cc=[6, 1])})
    assert S.install_torch("auto", card((13, 0), None)) == 0
    assert [ins.tag(a) for a in ins.calls] == ["cu130", "cu126", "cu126"]           # cu129 and cu128 have no code for 6.1 either
    assert "--force-reinstall" in ins.calls[1] and "--no-deps" in ins.calls[1] and "--force-reinstall" not in ins.calls[2]


def test_a_driver_too_old_for_the_build_leads_to_a_build_it_runs(monkeypatch):
    old = probe_for("cu126", gpu=False, note="CUDA initialization: The NVIDIA driver on your system is too old (found version 12020).")
    ins = Installer(monkeypatch, {"cu126": old, "cu121": probe_for("cu121")})
    assert S.install_torch("auto", card(None, (8, 6))) == 0                          # driver version not known: widest build first
    assert ins.builds() == ["cu126", "cu121"]


def test_at_most_two_card_builds_are_downloaded_in_one_run(monkeypatch, capsys):
    blind = {t: probe_for(t, gpu=False) for t in ("cu126", "cu124")}               # card builds that do not see the card
    ins = Installer(monkeypatch, dict(blind, cpu=probe_for("cpu", gpu=False)))
    assert S.install_torch("auto", card(None, (8, 6))) == 0                         # the driver's version is not known
    assert ins.builds() == ["cu126", "cu124", "cpu"]
    assert "cu126, cu124" in capsys.readouterr().out


def test_a_build_the_driver_runs_that_still_misses_the_card_is_kept_with_torch_s_reason(monkeypatch, capsys):
    note = "CUDA initialization: CUDA unknown error - this may be due to an incorrectly set up environment"
    ins = Installer(monkeypatch, {"cu130": probe_for("cu130", gpu=False, note=note)})
    assert S.install_torch("auto", card((13, 0), (8, 6))) == 0                       # nvidia-smi: the driver runs CUDA 13.0
    out = capsys.readouterr().out
    assert ins.builds() == ["cu130"] and "CUDA unknown error" in out and "lensrestore check" in out


def test_a_card_hidden_by_cuda_visible_devices_ends_the_search(monkeypatch, capsys):
    ins = Installer(monkeypatch, {"cu130": probe_for("cu130", gpu=False)})
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    assert S.install_torch("auto", card((13, 0), (8, 6))) == 0
    assert ins.builds() == ["cu130"] and "CUDA_VISIBLE_DEVICES" in capsys.readouterr().out


def test_a_driver_too_old_is_not_blamed_on_a_cuda_visible_devices_that_names_a_card(monkeypatch, capsys):
    old = probe_for("cu126", gpu=False, note="CUDA initialization: The NVIDIA driver on your system is too old (found version 11080).")
    ins = Installer(monkeypatch, {"cu126": old, "cu118": probe_for("cu118")})
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")                                 # common on shared machines; it hides nothing
    assert S.install_torch("auto", card(None, (8, 6))) == 0
    assert ins.builds() == ["cu126", "cu118"] and "CUDA_VISIBLE_DEVICES" not in capsys.readouterr().out


def test_the_last_build_without_a_file_for_this_python_says_so(monkeypatch, capsys):
    ins = Installer(monkeypatch, {}, index={"cpu": False}, fails={"cpu": 1})
    assert S.install_torch("cpu", None) == 1
    out = capsys.readouterr().out
    assert ins.builds() == ["cpu"] and "찾지 못했습니다" in out and "방화벽" in out and "디스크" not in out


def test_pip_lines_on_the_screen_can_be_pasted_into_a_shell(monkeypatch, capsys):
    assert (S.shown(["install", "numpy>=1.26,<3", "torch>=2.2", "--index-url", "https://x/cu130"])
            == 'install "numpy>=1.26,<3" "torch>=2.2" --index-url https://x/cu130')
    Installer(monkeypatch, {})
    assert S.install_torch("auto", card((13, 0), (8, 6)), dry=True) == 0
    assert 'python -m pip install "torch>=2.2" --index-url %scu130' % S.INDEX in capsys.readouterr().out


def test_a_failed_download_of_a_build_the_index_has_stops(monkeypatch, capsys):
    ins = Installer(monkeypatch, {}, fails={"cu130": 1})
    assert S.install_torch("auto", card((13, 0), (8, 6))) == 1
    assert ins.builds() == ["cu130"] and "디스크" in capsys.readouterr().out


def test_an_index_that_cannot_be_reached_stops_with_advice(monkeypatch, capsys):
    ins = Installer(monkeypatch, {}, index={"cu130": "net"})
    assert S.install_torch("auto", card((13, 0), (8, 6))) == 1
    assert ins.calls == [] and "프록시" in capsys.readouterr().out


def test_a_build_the_index_has_no_file_for_is_passed_over(monkeypatch):
    ins = Installer(monkeypatch, {"cu129": probe_for("cu129")}, index={"cu130": False})
    assert S.install_torch("auto", card((13, 0), (8, 6))) == 0
    assert ins.builds() == ["cu129"]


def test_a_named_build_that_cannot_run_on_the_card_is_not_swapped_for_another(monkeypatch):
    ins = Installer(monkeypatch, {"cu130": probe_for("cu130", cc=[6, 1], sum=None, error=NO_CODE)})
    assert S.install_torch("cu130", card((13, 0), (6, 1))) == 1
    assert ins.builds() == ["cu130"]


def test_a_card_that_fails_for_another_reason_stops_with_advice(monkeypatch, capsys):
    Installer(monkeypatch, {"cu130": probe_for("cu130", sum=None, error="RuntimeError: CUDA error: out of memory")})
    assert S.install_torch("auto", card((13, 0), (8, 6))) == 1
    out = capsys.readouterr().out
    assert "out of memory" in out and "--torch cpu" in out


def test_a_dry_run_only_shows_the_build(monkeypatch, capsys):
    ins = Installer(monkeypatch, {})
    assert S.install_torch("auto", card((13, 0), (8, 6)), dry=True) == 0
    assert ins.calls == [] and S.INDEX + "cu130" in capsys.readouterr().out


def test_a_dry_run_says_when_the_last_build_has_no_file(monkeypatch, capsys):
    ins = Installer(monkeypatch, {}, index={"cpu": False})
    assert S.install_torch("cpu", None, dry=True) == 1
    out = capsys.readouterr().out
    assert ins.calls == [] and "찾지 못했습니다" in out and "pip install" not in out


NO_CARD_FILE_INDEX = {t: False for t in ("cu130", "cu129", "cu128", "cu126", "cu124", "cu121", "cu118")}


def test_when_no_gpu_build_has_a_file_here_the_cpu_build_is_not_followed_by_advice_to_get_the_gpu_build(monkeypatch, capsys):
    ins = Installer(monkeypatch, {"cpu": probe_for("cpu", gpu=False)}, index=NO_CARD_FILE_INDEX)
    assert S.install_torch("auto", card((13, 0), (8, 6))) == 0 and ins.builds() == ["cpu"]
    out = capsys.readouterr().out
    assert "--torch gpu" not in out and "파일이 없어" in out


def test_asking_for_the_gpu_build_where_none_has_a_file_keeps_the_cpu_build_that_is_there(monkeypatch, capsys):
    ins = Installer(monkeypatch, {"cpu": probe_for("cpu", gpu=False)}, index=NO_CARD_FILE_INDEX)
    assert S.install_torch("cuda", card((13, 0), (8, 6)), replace=True, keep_cpu=True) == 0
    out = capsys.readouterr().out
    assert ins.calls == [] and "그대로 둡니다" in out and "--torch gpu" not in out
    assert S.install_torch("cuda", card((13, 0), (8, 6)), replace=True) == 0 and ins.builds() == ["cpu"]   # a torch to mend: installed


def test_a_card_build_that_failed_is_followed_by_the_driver_before_the_gpu_build(monkeypatch, capsys):
    blind = {t: probe_for(t, gpu=False) for t in ("cu126", "cu124")}
    Installer(monkeypatch, dict(blind, cpu=probe_for("cpu", gpu=False)))
    assert S.install_torch("auto", card(None, (8, 6))) == 0
    out = capsys.readouterr().out
    assert out.index("고친 뒤") < out.index("--torch gpu") and "같은 판을 다시 받기만" in out


# ------------------------------------------------------------------------------------------------ a torch that is there already

def _with_torch(monkeypatch, have, probe, gpu=card((13, 0), (8, 6))):
    monkeypatch.setattr(S, "_have_pip", lambda: True)
    monkeypatch.setattr(S, "_intel_mac", lambda *a: False)
    monkeypatch.setattr(S, "missing", lambda kind="full": [])
    monkeypatch.setattr(S, "_pip", lambda args: 0)
    monkeypatch.setattr(S, "import_problems", lambda mods: {})
    monkeypatch.setattr(S, "gpu_info", lambda exe=None: gpu)
    monkeypatch.setattr(S, "torch_installed", lambda: (have, S._version_tuple(have)))
    monkeypatch.setattr(S, "probe_torch", lambda hide_card=False: probe)
    monkeypatch.setattr(S.platform, "system", lambda: "Windows")
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    asked = []
    monkeypatch.setattr(S, "install_torch", lambda mode="auto", gpu=None, dry=False, replace=False, keep_cpu=False, run=False:
                        asked.append((mode, replace)) or 0)
    return asked


def test_a_torch_that_computes_on_the_card_is_kept(monkeypatch):
    asked = _with_torch(monkeypatch, "2.14.1+cu130", probe_for("cu130"))
    assert S.install("full") == 0 and asked == []
    assert S.install("full", torch_mode="cu130") == 0 and asked == []


@pytest.mark.parametrize("mode, have, probe", [
    ("cpu", "2.14.1+cu130", probe_for("cu130")),               # the processor build asked for, a card build there
    ("cuda", "2.14.1+cpu", probe_for("cpu", gpu=False)),       # and the other way round
    ("cu126", "2.14.1+cu130", probe_for("cu130")),             # another named build
])
def test_a_build_other_than_the_one_asked_for_is_replaced(monkeypatch, mode, have, probe):
    asked = _with_torch(monkeypatch, have, probe)
    assert S.install("full", torch_mode=mode) == 0 and asked == [(mode, True)]


@pytest.mark.parametrize("gpu, system, have, modes", [
    (card((11, 4), (7, 5)), "Windows", "2.14.1+cpu", ("cuda",)),          # the driver is too old for every card build
    (None, "Darwin", "2.14.1", ("cuda", "cu126")),                         # macOS has no card builds at all
])
def test_a_card_build_asked_where_none_fits_keeps_the_cpu_build_instead_of_installing_it_again(monkeypatch, capsys, gpu, system, have,
                                                                                               modes):
    asked = _with_torch(monkeypatch, have, probe_for("cpu", gpu=False), gpu=gpu)
    monkeypatch.setattr(S.platform, "system", lambda: system)
    for mode in modes:
        assert S.install("full", torch_mode=mode) == 0 and asked == []
    if gpu is not None:
        out = capsys.readouterr().out
        assert "맞는 GPU 판이 없습니다" in out and "드라이버를 새로 올린 뒤" in out


def test_reinstall_chooses_the_build_again(monkeypatch):
    asked = _with_torch(monkeypatch, "2.14.1+cu130", probe_for("cu130"))
    assert S.install("full", reinstall_torch=True) == 0 and asked == [("auto", True)]


@pytest.mark.parametrize("have, probe, word", [
    ("2.14.1+cu130", {"version": None, "gpu": False, "error": "OSError: [WinError 126] fbgemm.dll"}, "--reinstall-torch"),
    ("2.14.1+cu130", probe_for("cu130", cc=[6, 1], sum=None, error=NO_CODE), "--torch cpu"),
    ("2.1.0+cu121", probe_for("cu121"), "--reinstall-torch"),                                     # older than the program needs
    ("2.3.1+cu121", probe_for("cu121"), "2.4"),                    # built against NumPy 1: no arrays to and from NumPy 2
])
def test_a_torch_that_cannot_serve_is_reported_and_left_alone(monkeypatch, capsys, have, probe, word):
    asked = _with_torch(monkeypatch, have, probe)
    assert S.install("full") == 1 and asked == []
    assert word in capsys.readouterr().out


def test_the_last_torch_of_intel_macs_is_kept_there(monkeypatch, capsys):
    asked = _with_torch(monkeypatch, "2.2.2", probe_for("cpu", gpu=False), gpu=None)
    monkeypatch.setattr(S, "_intel_mac", lambda *a: True)
    monkeypatch.setattr(S.platform, "system", lambda: "Darwin")
    if sys.version_info >= (3, 13):                  # there is no torch for Intel Macs past Python 3.12: setup says so first
        assert S.install("full") == 1 and asked == [] and "3.12" in capsys.readouterr().out
    else:
        assert S.install("full") == 0 and asked == []


@pytest.mark.parametrize("system, found, word", [
    ("Windows", True, "setup --torch gpu"), ("Linux", False, "NVIDIA 그래픽 카드를 찾지 못했습니다"), ("Darwin", True, "macOS")])
def test_the_advice_for_the_gpu_mode_names_what_it_needs(monkeypatch, system, found, word):
    monkeypatch.setattr(S, "gpu_info", lambda exe=None: card((13, 0), (8, 6)) if found else None)
    monkeypatch.setattr(S, "SMI_PROBLEM", [])
    monkeypatch.setattr(S.platform, "system", lambda: system)
    advice = S.card_build_advice()
    assert word in advice and ("setup --torch gpu" in advice) == (system != "Darwin" and found)


def test_the_advice_for_the_gpu_mode_says_why_nvidia_smi_failed(monkeypatch):
    monkeypatch.setattr(S, "SMI_PROBLEM", [])
    msg = "NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver."
    _smi(monkeypatch, Done(returncode=9, stdout=msg + "\n"))
    monkeypatch.setattr(S, "_find_smi", lambda: "nvidia-smi")
    monkeypatch.setattr(S.platform, "system", lambda: "Linux")
    advice = S.card_build_advice()
    assert msg in advice and "lensrestore check" in advice and "setup --torch gpu" not in advice     # no download while the driver fails


@pytest.mark.parametrize("gpu, gpu_mode, word", [
    (card((12, 4), (3, 7)), False, "지원하지 않아"),            # no torch GPU build has code for this card: no GPU mode at all
    (card((11, 4), (7, 5)), True, "드라이버를 새로 올린 뒤"),    # the driver is older than every GPU build
    (card(None, (8, 6)), True, "드라이버를 새로 올린 뒤"),       # nvidia-smi shows no CUDA version: the driver first
    (card((13, 0), (8, 6)), True, "setup --torch gpu"),
])
def test_the_way_to_the_gpu_mode_fits_the_card_and_the_driver(monkeypatch, gpu, gpu_mode, word):
    monkeypatch.setattr(S, "gpu_info", lambda exe=None: gpu)
    monkeypatch.setattr(S.platform, "system", lambda: "Windows")
    for advice in (S.gpu_way(gpu), S.card_build_advice()):
        assert word in advice and ("--torch gpu" in advice) == gpu_mode
        if word.startswith("드라이버"):              # the driver comes first: the GPU build alone would not run
            assert advice.index("드라이버") < advice.index("--torch gpu")


def test_a_card_no_gpu_build_supports_is_not_sent_to_the_gpu_build_when_the_cpu_build_is_there(monkeypatch, capsys):
    _with_torch(monkeypatch, "2.14.1+cpu", probe_for("cpu", gpu=False), gpu=card((12, 4), (3, 7)))
    for mode in ("auto", "cuda"):
        assert S.install("full", torch_mode=mode) == 0
    out = capsys.readouterr().out
    assert "--torch gpu" not in out and "지원하지 않아" in out


@pytest.mark.parametrize("mode", ["auto", "cpu"])
def test_a_card_no_gpu_build_supports_is_not_sent_to_the_gpu_build_when_the_cpu_build_is_installed(monkeypatch, capsys, mode):
    ins = Installer(monkeypatch, {"cpu": probe_for("cpu", gpu=False)})
    assert S.install_torch(mode, card((12, 4), (3, 7))) == 0 and ins.builds() == ["cpu"]
    assert "--torch gpu" not in capsys.readouterr().out


def test_a_card_build_the_driver_runs_that_misses_the_card_is_not_sent_to_another_download(monkeypatch, capsys):
    note = "CUDA initialization: CUDA unknown error - this may be due to an incorrectly set up environment"
    asked = _with_torch(monkeypatch, "2.14.1+cu130", probe_for("cu130", gpu=False, note=note))       # nvidia-smi: CUDA 13.0
    assert S.install("full") == 0 and asked == []
    out = capsys.readouterr().out
    assert "--reinstall-torch" not in out and "드라이버를 새로" not in out and "lensrestore check" in out and "CUDA unknown error" in out
    old = probe_for("cu130", gpu=False, note="CUDA initialization: The NVIDIA driver on your system is too old (found version 12040).")
    _with_torch(monkeypatch, "2.14.1+cu130", old, gpu=card((12, 4), (8, 6)))
    assert S.install("full") == 0 and "--reinstall-torch" in capsys.readouterr().out            # here another build fits


def test_a_card_blind_for_another_reason_is_not_blamed_on_a_cuda_visible_devices_that_names_a_card(monkeypatch, capsys):
    note = "CUDA initialization: CUDA unknown error - this may be due to an incorrectly set up environment"
    ins = Installer(monkeypatch, {"cu130": probe_for("cu130", gpu=False, note=note)})
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    assert S.install_torch("auto", card((13, 0), (8, 6))) == 0
    out = capsys.readouterr().out
    assert ins.builds() == ["cu130"] and "nvidia_uvm" in out and "지운 뒤" not in out and "'0'" in out
    _with_torch(monkeypatch, "2.14.1+cu130", probe_for("cu130", gpu=False, note=note))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    assert S.install("full") == 0
    out = capsys.readouterr().out
    assert "CUDA unknown error" in out and "nvidia_uvm" in out and "지운 뒤" not in out


@pytest.mark.parametrize("mode", ["cpu", "cuda", "cu126"])
def test_a_named_build_replaces_a_torch_that_is_too_old(monkeypatch, mode):
    asked = _with_torch(monkeypatch, "2.3.1+cu121", probe_for("cu121"))
    assert S.install("full", torch_mode=mode) == 0 and asked == [(mode, True)]


@pytest.mark.parametrize("mode, flag", [("cpu", "--torch cpu"), ("cuda", "--torch gpu"), ("cu126", "--torch cu126")])
def test_the_advice_for_a_torch_that_does_not_load_keeps_the_build_asked_for(monkeypatch, capsys, mode, flag):
    asked = _with_torch(monkeypatch, "2.14.1+cu130", {"version": None, "gpu": False, "error": "OSError: x"})
    assert S.install("full", torch_mode=mode) == 1 and asked == []
    assert "setup --reinstall-torch " + flag in capsys.readouterr().out


@pytest.mark.parametrize("mode, have, probe, keep", [
    ("cuda", "2.14.1+cpu", probe_for("cpu", gpu=False), True),      # a CPU build that loads: kept when no GPU build has a file
    ("cpu", "2.14.1+cu130", probe_for("cu130"), False),
    ("cu126", "2.14.1+cu130", probe_for("cu130"), False),
])
def test_a_replacement_tells_the_installer_whether_a_cpu_build_that_loads_is_there(monkeypatch, mode, have, probe, keep):
    _with_torch(monkeypatch, have, probe)
    seen = []
    monkeypatch.setattr(S, "install_torch", lambda mode="auto", gpu=None, dry=False, replace=False, keep_cpu=False, run=False:
                        seen.append(keep_cpu) or 0)
    assert S.install("full", torch_mode=mode) == 0 and seen == [keep]


def test_a_blind_card_build_with_no_driver_version_anywhere_is_sent_to_the_driver_not_to_more_downloads(monkeypatch, capsys):
    note = "CUDA initialization: Found no NVIDIA driver on your system."
    asked = _with_torch(monkeypatch, "2.9.1+cu128", probe_for("cu128", gpu=False, note=note), gpu=card(None, (8, 6)))
    assert S.install("full") == 0 and asked == []
    out = capsys.readouterr().out
    assert "드라이버를 새로 올린 뒤" in out and "두 개" in out and "Found no NVIDIA driver" in out
    assert "로 카드에 맞는 판을 다시 고릅니다" not in out


@pytest.mark.parametrize("err, reinstall", [
    (NO_CODE, True), ("RuntimeError: CUDA error: invalid device function", True),
    ("RuntimeError: The NVIDIA driver on your system is too old (found version 11040).", True),
    ("RuntimeError: CUDA error: out of memory", False), ("RuntimeError: CUDA error: CUDA-capable device(s) is/are busy or unavailable", False),
    ("계산 결과가 틀림", False), ("", False)])
def test_another_torch_build_is_named_only_for_the_card_errors_it_mends(err, reinstall):
    fix = S.card_fix(err)
    assert ("--reinstall-torch" in fix) == reinstall and (reinstall or "lensrestore check" in fix)


# ------------------------------------------------------------------------------------------------ installing for a command that runs next

def test_a_command_in_the_cpu_mode_checks_the_torch_that_is_there_without_opening_the_card(monkeypatch, capsys):
    _with_torch(monkeypatch, "2.14.1+cu130", None)
    hidden = []
    monkeypatch.setattr(S, "probe_torch", lambda hide_card=False: hidden.append(hide_card) or probe_for("cu130", gpu=False))
    assert S.install("full", cpu=True, run=True) == 0 and hidden == [True]
    out = capsys.readouterr().out
    assert "보지 않았습니다" in out and "--device cpu" not in out and "--reinstall-torch" not in out
    monkeypatch.setattr(S, "probe_torch", lambda hide_card=False: hidden.append(hide_card) or {"version": None, "gpu": False,
                                                                                               "error": "OSError: x"})
    assert S.install("full", cpu=True, run=True) == 1 and hidden == [True, True]
    assert "setup --reinstall-torch --torch cpu" in capsys.readouterr().out          # the advice keeps the command's CPU build


def test_the_advice_for_a_torch_too_old_keeps_the_cpu_build_of_a_command_in_the_cpu_mode(monkeypatch, capsys):
    asked = _with_torch(monkeypatch, "2.3.1+cu121", probe_for("cu121"))
    assert S.install("full", cpu=True, run=True) == 1 and asked == []
    assert "setup --reinstall-torch --torch cpu" in capsys.readouterr().out
    assert S.install("full", run=True) == 1 and "setup --reinstall-torch --torch" not in capsys.readouterr().out


@pytest.mark.parametrize("error, reinstall", [(NO_CODE, True), ("RuntimeError: CUDA error: out of memory", False)])
def test_a_command_that_needed_packages_runs_again_whatever_the_card_can_do(monkeypatch, capsys, error, reinstall):
    _with_torch(monkeypatch, "2.14.1+cu130", probe_for("cu130", cc=[6, 1], sum=None, error=error))
    assert S.install("full") == 1                                  # setup itself says that the card cannot compute
    capsys.readouterr()
    assert S.install("full", run=True) == 0                        # for a command: it runs, and its own mode decides
    out = capsys.readouterr().out
    assert "그대로 실행합니다" in out and ("--reinstall-torch" in out) == reinstall


def test_a_new_build_on_a_busy_card_does_not_stop_the_command_it_was_installed_for(monkeypatch, capsys):
    ins = Installer(monkeypatch, {"cu130": probe_for("cu130", sum=None, error="RuntimeError: CUDA error: out of memory")})
    assert S.install_torch("auto", card((13, 0), (8, 6)), run=True) == 0 and ins.builds() == ["cu130"]
    out = capsys.readouterr().out
    assert "그대로 실행합니다" in out and "--reinstall-torch" not in out


# ------------------------------------------------------------------------------------------------ what is missing

def _hide(monkeypatch, *mods):
    real = S.importlib.util.find_spec
    monkeypatch.setattr(S.importlib.util, "find_spec", lambda name, *a, **k: None if name in mods else real(name, *a, **k))


def test_missing_lists_only_what_the_command_needs(monkeypatch):
    _hide(monkeypatch, "torch", "psutil")
    assert [m for m, _ in S.missing("full")] == ["psutil", "torch"]
    assert S.missing("core") == []


def test_the_requirements_of_an_intel_mac_keep_numpy_1():
    assert dict(S.requirements("core", "Darwin", "x86_64"))["numpy"] == "numpy>=1.26,<2"
    assert dict(S.requirements("core", "Darwin", "arm64"))["numpy"] == "numpy>=1.26,<3"
    assert dict(S.requirements("core", "Linux", "x86_64"))["numpy"] == "numpy>=1.26,<3"
    assert len(S.requirements("core", "Windows", "AMD64")) == 4 and len(S.requirements("full", "Windows", "AMD64")) == 6


def test_an_opencv_build_that_is_there_is_kept(monkeypatch):
    real = S.importlib.metadata.version

    def version(name):
        if name == "opencv-python":
            return "4.12.0"
        if name.startswith("opencv"):
            raise S.importlib.metadata.PackageNotFoundError(name)
        return real(name)
    monkeypatch.setattr(S.importlib.metadata, "version", version)
    assert dict(S.requirements("full", "Windows", "AMD64"))["cv2"] == "opencv-python>=4.8"
    monkeypatch.setattr(S, "_dist_there", lambda name: False)
    assert dict(S.requirements("full", "Windows", "AMD64"))["cv2"] == "opencv-python-headless>=4.8"


def test_requirements_txt_lists_what_setup_installs():
    lines = [x.split("#")[0].strip() for x in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()]
    reqs = {x.split(";")[0].strip() for x in lines if x}
    assert {r for _, r in S.CORE[1:] + S.FULL} | {S.TORCH, "numpy>=1.26,<3", "numpy>=1.26,<2"} <= reqs


def test_a_package_that_is_installed_but_does_not_load_is_found_in_a_new_process():
    bad = S.import_problems(["json", "lensrestore_no_such_module"])
    assert list(bad) == ["lensrestore_no_such_module"] and bad["lensrestore_no_such_module"].startswith("ModuleNotFoundError")


# ------------------------------------------------------------------------------------------------ the offer of the other commands

class Tty(io.StringIO):
    def isatty(self):
        return True


class NoTty(io.StringIO):
    def isatty(self):
        return False


def _offer(monkeypatch, miss=(("torch", S.TORCH),), stdin=Tty, stdout=Tty, venv=True, answer=None, auto=None):
    monkeypatch.setattr(S, "missing", lambda kind="full": list(miss))
    if auto is None:
        monkeypatch.delenv(S.AUTO_ENV, raising=False)
    else:
        monkeypatch.setenv(S.AUTO_ENV, auto)
    out = stdout()
    monkeypatch.setattr(sys, "stdin", stdin())
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(S, "in_venv", lambda: venv)
    prompts, installs, runs = [], [], []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts.append(prompt) or answer)
    monkeypatch.setattr(S, "install", lambda kind="full", *a, **k: installs.append(kind) or 0)
    monkeypatch.setattr(S.subprocess, "call", lambda cmd: runs.append(cmd) or 7)
    return out, prompts, installs, runs


def test_nothing_to_do_when_everything_is_there(monkeypatch):
    monkeypatch.setattr(S, "missing", lambda kind="full": [])
    assert S.ensure("full", ["run", "job.yaml"]) is None


@pytest.mark.parametrize("stdin, stdout", [(NoTty, Tty), (Tty, NoTty)])     # no keyboard, or the question would go into a file
def test_without_someone_to_answer_nothing_is_downloaded(monkeypatch, stdin, stdout):
    out, prompts, installs, runs = _offer(monkeypatch, stdin=stdin, stdout=stdout)
    assert S.ensure("full", ["run", "job.yaml"]) == 1
    assert prompts == [] and installs == [] and runs == []
    text = out.getvalue()
    assert "python -m lensrestore setup" in text and '$env:%s = "1"' % S.AUTO_ENV in text and "export %s=1" % S.AUTO_ENV in text


def test_the_environment_variable_installs_without_asking_and_runs_the_command_again(monkeypatch):
    out, prompts, installs, runs = _offer(monkeypatch, stdin=NoTty, stdout=NoTty, auto="1")
    assert S.ensure("full", ["stage", "job.yaml", "learn"]) == 7
    assert prompts == [] and installs == ["full"]
    assert runs == [[sys.executable, "-m", "lensrestore", "stage", "job.yaml", "learn"]]


@pytest.mark.parametrize("venv, answer, installs", [
    (True, "", True), (True, "y", True), (True, "네", True), (True, "n", False), (True, "아니요", False),
    (False, "", False), (False, "y", True), (False, "예", True)])
def test_the_question_takes_either_language_and_outside_a_virtual_environment_no_is_the_default(monkeypatch, venv, answer, installs):
    out, prompts, done, runs = _offer(monkeypatch, venv=venv, answer=answer)
    rc = S.ensure("full", ["run", "job.yaml"])
    assert bool(done) == installs and rc == (7 if installs else 1)
    assert ("[Y/n]" if venv else "[y/N]") in out.getvalue() and prompts == [""]      # the question is on the screen, not in input()
    assert ("가상 환경이 켜져 있지 않습니다" in out.getvalue()) == (not venv)


def test_the_question_names_the_size_only_when_torch_is_missing(monkeypatch):
    with_torch, _, _, _ = _offer(monkeypatch, answer="n")
    S.ensure("full", ["run", "job.yaml"])
    without, _, _, _ = _offer(monkeypatch, miss=(("psutil", "psutil>=5.9"),), answer="n")
    S.ensure("full", ["run", "job.yaml"])
    assert "GB" in with_torch.getvalue() and "GB" not in without.getvalue()


# ------------------------------------------------------------------------------------------------ choosing the GPU or the CPU build

def test_gpu_is_the_name_of_the_card_build():
    assert S._torch_mode("gpu") == "cuda" and S._torch_mode("GPU") == "cuda" and S._torch_mode("cuda") == "cuda"
    assert S._torch_mode("cpu") == "cpu" and S._torch_mode("cu126") == "cu126"
    with pytest.raises(argparse.ArgumentTypeError):
        S._torch_mode("tpu")


def _answers(monkeypatch, *answers):
    left, prompts = list(answers), []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts.append(prompt) or (left.pop(0) if left else ""))
    return prompts


@pytest.mark.parametrize("answers, mode", [(("",), "auto"), (("1",), "auto"), (("gpu",), "auto"), (("2",), "cpu"),
                                           (("CPU",), "cpu"), (("x", "2"), "cpu")])
def test_the_question_of_the_build(monkeypatch, answers, mode):
    prompts = _answers(monkeypatch, *answers)
    assert S.ask_build() == mode and len(prompts) == len(answers)


def test_the_question_of_the_build_for_a_command_in_the_cpu_mode_takes_the_cpu_build_on_enter(monkeypatch, capsys):
    prompts = _answers(monkeypatch, "")
    assert S.ask_build("2") == "cpu" and len(prompts) == 1 and "[2]" in capsys.readouterr().out
    _answers(monkeypatch, *(["x"] * 5))
    assert S.ask_build("2") == "cpu" and "CPU 판으로" in capsys.readouterr().out


@pytest.mark.parametrize("have, ask, answers, want", [
    (None, False, (), [("cpu", False)]),             # nobody to ask: a command in the CPU mode gets the CPU build
    (None, True, ("",), [("cpu", False)]),           # asked: Enter takes the CPU build
    (None, True, ("1",), [("auto", False)]),         # the GPU build can still be chosen
    ("2.14.1+cu130", False, (), []),                 # a torch that is there is never replaced for that
])
def test_a_command_in_the_cpu_mode_installs_the_cpu_build_of_torch(monkeypatch, capsys, have, ask, answers, want):
    asked = _with_torch(monkeypatch, have, probe_for("cu130"))
    prompts = _answers(monkeypatch, *answers)
    assert S.install("full", ask=ask, cpu=True) == 0
    assert asked == want and len(prompts) == len(answers)
    assert ("[2]" in capsys.readouterr().out) == bool(answers)


def test_the_offer_of_a_command_in_the_cpu_mode_passes_the_mode_to_the_installer(monkeypatch):
    _offer(monkeypatch, answer="y")
    seen = []
    monkeypatch.setattr(S, "install", lambda kind="full", **k: seen.append((k.get("cpu"), k.get("run"))) or 0)
    assert S.ensure("full", ["run", "job.yaml", "--device", "cpu"], cpu=True) == 7 and seen == [(True, True)]


@pytest.mark.parametrize("miss, cpu, keeps_cpu", [
    ((("torch", S.TORCH),), True, True),
    ((("torch", S.TORCH), ("psutil", "psutil>=5.9")), True, True),
    ((("psutil", "psutil>=5.9"),), True, False),                   # torch is there: plain setup keeps it
    ((("torch", S.TORCH),), False, False),
])
def test_the_setup_line_shown_to_a_command_in_the_cpu_mode_keeps_the_cpu_build(monkeypatch, miss, cpu, keeps_cpu):
    for stdin, answer, said in ((NoTty, None, "설치하려면: "), (Tty, "n", "나중에: ")):    # nobody to answer, or the answer no
        out, prompts, installs, runs = _offer(monkeypatch, miss=miss, stdin=stdin, answer=answer)
        assert S.ensure("full", ["run", "job.yaml"], cpu=cpu) == 1 and installs == [] and runs == []
        text = out.getvalue()
        line = text[text.index(said) + len(said):].splitlines()[0]
        assert line == "python -m lensrestore setup" + (" --torch cpu" if keeps_cpu else "")


@pytest.mark.parametrize("have, gpu, mode, ask, reinstall, question, want", [
    (None, card((13, 0), (8, 6)), "auto", True, False, True, [("cpu", False)]),                # a card, no torch: asked (answer 2)
    (None, None, "auto", True, False, False, [("auto", False)]),                              # no card: nothing to choose
    (None, card((11, 4), (7, 5)), "auto", True, False, False, [("auto", False)]),             # no GPU build fits: nothing to choose
    (None, card((13, 0), (8, 6)), "cuda", True, False, False, [("cuda", False)]),             # a build named
    (None, card((13, 0), (8, 6)), "auto", False, False, False, [("auto", False)]),            # nobody to answer
    ("2.14.1+cu130", card((13, 0), (8, 6)), "auto", True, False, False, []),                  # a torch there is kept
    ("2.14.1+cu130", card((13, 0), (8, 6)), "auto", True, True, True, [("cpu", True)]),       # chosen again
])
def test_the_build_is_asked_only_when_a_card_is_found_and_none_was_named(monkeypatch, have, gpu, mode, ask, reinstall, question,
                                                                         want):
    asked = _with_torch(monkeypatch, have, probe_for("cu130"), gpu=gpu)
    monkeypatch.setattr(S.platform, "system", lambda: "Windows")
    prompts = _answers(monkeypatch, "2")
    assert S.install("full", torch_mode=mode, reinstall_torch=reinstall, ask=ask) == 0
    assert asked == want and bool(prompts) == question


@pytest.mark.parametrize("argv, tty, mode, ask", [
    ([], True, "auto", True), ([], False, "auto", False), (["--torch", "gpu"], True, "cuda", False),
    (["--torch", "cpu"], True, "cpu", False), (["--torch", "auto"], True, "auto", False)])
def test_setup_asks_only_when_no_build_is_named_and_somebody_can_answer(monkeypatch, argv, tty, mode, ask):
    seen = []
    monkeypatch.setattr(S, "install", lambda kind="full", torch_mode="auto", reinstall_torch=False, dry=False, ask=False:
                        seen.append((torch_mode, ask)) or 0)
    monkeypatch.setattr(sys, "stdin", (Tty if tty else NoTty)())
    monkeypatch.setattr(sys, "stdout", (Tty if tty else NoTty)())
    assert S.main(argv) == 0 and seen == [(mode, ask)]


@pytest.mark.parametrize("auto, ask", [(None, True), ("1", False)])
def test_the_offer_of_a_command_lets_the_build_be_chosen_when_somebody_answered(monkeypatch, auto, ask):
    _offer(monkeypatch, answer="y", auto=auto)
    seen = []
    monkeypatch.setattr(S, "install", lambda kind="full", **k: seen.append(k.get("ask")) or 0)
    assert S.ensure("full", ["run", "job.yaml"]) == 7 and seen == [ask]


# ------------------------------------------------------------------------------------------------ the command line

@pytest.mark.parametrize("argv, kind, cpu", [
    (["run", "job.yaml"], "full", False), (["stage", "job.yaml", "learn"], "full", False),
    (["stage", "job.yaml", "restore", "--lens", "slim"], "full", False), (["run", "job.yaml", "--device", "cpu"], "full", True),
    (["stage", "job.yaml", "charts", "--lens", "slim", "--device", "cpu"], "full", True), (["run", "job.yaml", "--device", "gpu"], "full", False),
    (["chartfind", "a.png"], "core", False), (["design", "a.zmx"], "core", False), (["layouts", "s.yaml", "out"], "core", False),
    (["clean", "job.yaml"], "core", False), (["stage", "job.yaml", "design"], "core", False)])
def test_the_command_line_offers_the_packages_of_the_command_before_loading_it(monkeypatch, tmp_path, argv, kind, cpu):
    from lensrestore import __main__ as M
    monkeypatch.chdir(tmp_path)                                  # job.yaml does not exist here: the mode comes from --device only
    seen = []
    monkeypatch.setattr(S, "ensure", lambda k, a, cpu=False: seen.append((k, list(a), cpu)) or 5)
    assert M.main(argv) == 5 and seen == [(kind, argv, cpu)]


@pytest.mark.parametrize("text, enc", [
    ("compute: {device: cpu}\n", "utf-8"), ("compute:\n  threads: 2\n  device: cpu   # 프로세서\n", "cp949"),
    ("compute:\n  device: 'cpu'\n", "utf-16")])
def test_a_job_file_in_the_cpu_mode_gets_the_cpu_build_also_before_pyyaml_is_installed(monkeypatch, tmp_path, text, enc):
    from lensrestore import __main__ as M
    f = tmp_path / "job.yaml"
    f.write_bytes(("# 작업\n" + text).encode(enc))
    for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        monkeypatch.setenv(k, os.environ.get(k) or "4")
    seen = []
    monkeypatch.setattr(S, "ensure", lambda k, a, cpu=False: seen.append(cpu) or 5)
    assert M.main(["run", str(f)]) == 5
    monkeypatch.setattr(M, "_threads_first", lambda job_file: {})          # what it gives while pyyaml is not installed yet
    assert M.main(["run", str(f)]) == 5 and M.main(["run", str(f), "--device", "gpu"]) == 5
    assert seen == [True, True, False]
    assert M._device_word(str(f)) == "cpu" and M._device_word(str(tmp_path / "none.yaml")) is None


CHILD = ("import sys\n"
         "for m in sys.argv[1].split(','):\n"
         "    sys.modules[m] = None\n"                         # these packages cannot be loaded in this process
         "from lensrestore.__main__ import main\n"
         "sys.exit(main(sys.argv[2:]))\n")


def _cli(args, cwd, blocked=FULL_ONLY):
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    env.pop(S.AUTO_ENV, None)
    return subprocess.run([sys.executable, "-c", CHILD, ",".join(blocked), *args], cwd=str(cwd), env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=600)


def test_a_misspelled_command_is_named_before_any_package_is_loaded(tmp_path):
    r = _cli(["lern", "job.yaml"], tmp_path, blocked=FULL_ONLY + ("numpy", "scipy", "yaml", "PIL"))
    assert r.returncode == 2 and "unknown command 'lern'" in r.stdout


def test_the_small_commands_run_without_the_big_packages(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "design"))
    import helpers as H
    from test_export import front_stop_lens
    from lensrestore.design.materials import ModelGlass
    lens = front_stop_lens()
    lens.materials = {"POLY1": ModelGlass("POLY1", 1.53, 56.0), "N-BK7": ModelGlass("N-BK7", 1.517, 64.2)}
    H.save(tmp_path / "a.zmx", H.write_zmx(lens))                               # model glasses: no catalog needed
    (tmp_path / "s.yaml").write_text("name: test\nwidth_px: 4000\nheight_px: 3000\npixel_pitch_um: 2.0\nspectral: {}\n", encoding="utf-8")
    (tmp_path / "job.yaml").write_text("work: out\nsensor: s.yaml\ntarget: {design: a.zmx}\nslim: {design: a.zmx}\nspec: {mtf_lp_mm: 60}\n",
                                       encoding="utf-8")
    for args in (["design", "a.zmx"], ["stage", "job.yaml", "design"], ["layouts", "s.yaml", "layouts"], ["clean", "job.yaml"]):
        r = _cli(args, tmp_path)
        assert r.returncode == 0, (args, r.stdout[-1500:], r.stderr[-1500:])
    assert (tmp_path / "out" / "lenses" / "target.yaml").is_file() and any((tmp_path / "layouts").iterdir())
