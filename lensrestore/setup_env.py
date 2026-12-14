# -*- coding: utf-8 -*-
"""Install the packages the program needs, only those that are missing.

The program is handed out as code only.  The packages (torch and the others, several GB with a graphics card build of torch) are
downloaded the first time they are needed.  This module uses the standard library only, so it runs on a bare Python.

  python -m lensrestore setup                    install what is missing (torch: the build that fits the graphics card)
  python -m lensrestore setup --dry-run          only show what would be installed
  python -m lensrestore setup --torch cpu        processor build of torch (also replaces a graphics card build that is there)
  python -m lensrestore setup --torch gpu        a graphics card build of torch, even when nvidia-smi is not found (cuda: the same)
  python -m lensrestore setup --torch cu126      this graphics card build (an index name of download.pytorch.org)
  python -m lensrestore setup --reinstall-torch  choose the torch build again (the torch that is there is removed once the new torch
                                                 is downloaded; on Linux a graphics card build gets its CUDA libraries in a second
                                                 step: when that step fails, run setup --reinstall-torch again)
  python -m lensrestore setup --core             only the four packages of the chart recognition and the design check

A graphics card build is checked by a small computation on the card right after it is installed.  When the card cannot run it (a
driver too old for the build, or a card the build has no code for) the next build is tried, the processor build last.  When torch
does not see the card although nvidia-smi says the driver runs the build, or CUDA_VISIBLE_DEVICES is set, the build is kept and the
reason shown: another build would not see the card either.

The other commands call ensure() first: when a package is missing they say which, ask whether to install it now and then run the
command again (with the environment variable LENSRESTORE_AUTO_INSTALL=1 they install without asking)."""
import argparse
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys

from lensrestore.names import hides_every_card   # standard library only, like this module

# (module to import, pip requirement).  opencv: the build without the screen parts (the program only computes with it; the desktop
# build needs graphics libraries that servers, WSL and containers often lack)
CORE = (("numpy", "numpy>=1.26,<3"), ("scipy", "scipy>=1.11"), ("PIL", "pillow>=10"), ("yaml", "pyyaml>=6"))
FULL = (("cv2", "opencv-python-headless>=4.8"), ("psutil", "psutil>=5.9"))
TORCH = "torch>=2.2"
TORCH_MIN = (2, 4)              # a torch before 2.4 is built against NumPy 1: next to NumPy 2 it cannot hand arrays to numpy
TORCH_MIN_INTEL_MAC = (2, 2)    # the last torch for Intel Macs, kept with NumPy 1 there (requirements())
TESTED_PYTHON = (3, 12)
# graphics card (CUDA) builds of torch on the PyTorch package index, newest first:
#   (index name, CUDA version the driver must support, lowest compute capability with code, compute capability from which there is none)
# From the PyTorch build notices: the CUDA 12.8 and 12.9 builds dropped Maxwell and Pascal and then Volta, the CUDA 13 builds start at
# Turing (7.5), Blackwell (10.0, 12.0) needs CUDA 12.8 or newer, the CUDA 12.6 builds keep Maxwell to Hopper (their last torch is 2.14).
CUDA_TAGS = (("cu130", (13, 0), (7, 5), None), ("cu129", (12, 9), (7, 5), None), ("cu128", (12, 8), (7, 5), None),
             ("cu126", (12, 6), (5, 0), (10, 0)), ("cu124", (12, 4), (5, 0), (10, 0)), ("cu121", (12, 1), (5, 0), (10, 0)),
             ("cu118", (11, 8), (5, 0), (10, 0)))
WIDE = "cu126"                  # tried first when the driver's CUDA version is not known: it runs on the widest range of cards
INDEX = "https://download.pytorch.org/whl/"
YES = ("y", "yes", "ㅛ", "예", "네", "응")
AUTO_ENV = "LENSRESTORE_AUTO_INSTALL"
# no graphics card build that fits the driver has a file for this Python and system on the package index
NO_CARD_FILE = ("이 드라이버에 맞는 GPU 판에는 이 Python (%d.%d) 과 운영체제용 파일이 없어 (서버가 요청을 거절해도 이렇게 보입니다) "
                "CPU 판을 씁니다. GPU 판을 쓰려면 그래픽 카드 드라이버를 새로 올리거나 Python %d.%d 가상 환경에서 setup 을 실행합니다.")
# words of pip's messages when a package server cannot be reached (as opposed to a server that has no file for this Python)
NET_WORDS = ("could not fetch url", "connection", "max retries", "proxy", "ssl", "timed out", "name resolution", "getaddrinfo",
             "network is unreachable", "forbidden", "403", "407")
SMI_PROBLEM = []                # the last message of an nvidia-smi that failed (filled by gpu_info)
IMPORT_HINTS = {
    "cv2": "opencv 의 화면용 판 (opencv-python) 이 그래픽 라이브러리 (libGL) 를 찾지 못하면 이렇게 됩니다. "
           "python -m pip uninstall -y opencv-python opencv-python-headless 를 실행한 뒤 python -m lensrestore setup 을 다시 실행하면 "
           "화면 없는 판을 설치합니다.",
}


def _say(text=""):
    print(text, flush=True)


def _run(cmd, timeout=120, env=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


def _again(mode="auto"):
    """the setup line that installs torch again, keeping the build asked for (mode: auto | cuda | cpu | a build name)"""
    return "python -m lensrestore setup --reinstall-torch" + {"auto": "", "cuda": " --torch gpu"}.get(mode, " --torch " + mode)


def _replace_note(mode="auto"):
    """replacing a torch: pip removes the old one once the new torch is downloaded; a Linux graphics card build then gets its CUDA
    libraries in a second pip step, so a failure there leaves a torch that does not load (installing again mends it)"""
    return "지금 판은 새 torch 를 내려받은 뒤에 지워집니다. 그 뒤 단계가 실패하면 %s 로 다시 설치합니다" % _again(mode)


# ---------------------------------------------------------------- what is there

def in_venv():
    """True inside a virtual environment (venv, virtualenv) or a named conda environment"""
    if sys.prefix != getattr(sys, "base_prefix", sys.prefix):
        return True
    conda = os.environ.get("CONDA_PREFIX")
    return (bool(conda) and os.path.normcase(os.path.abspath(conda)) == os.path.normcase(os.path.abspath(sys.prefix))
            and os.environ.get("CONDA_DEFAULT_ENV", "base") != "base")


def _intel_mac(system=None, machine=None):
    return (system or platform.system()) == "Darwin" and (machine or platform.machine()).lower() in ("x86_64", "amd64", "i386")


def _dist_there(name):
    try:
        importlib.metadata.version(name)
        return True
    except importlib.metadata.PackageNotFoundError:
        return False


def requirements(kind="full", system=None, machine=None):
    """[(module, pip requirement)] of a command of `kind` ('core' or 'full'), torch apart"""
    core = list(CORE)
    if _intel_mac(system, machine):              # the last torch for Intel Macs (2.2) was built against NumPy 1
        core[0] = ("numpy", "numpy>=1.26,<2")
    full = list(FULL)
    for dist in ("opencv-python", "opencv-contrib-python", "opencv-contrib-python-headless"):
        if _dist_there(dist):                    # another build of opencv is there: keep it (two builds would share one cv2 folder)
            full[0] = ("cv2", dist + ">=4.8")
            break
    return core + (full if kind == "full" else [])


def missing(kind="full"):
    """[(module, requirement)] of the packages a command of `kind` needs and that cannot be found.  A quick look for the files only:
    whether they also load is checked by setup (import_problems)."""
    need = requirements(kind) + ([("torch", TORCH)] if kind == "full" else [])
    out = []
    for mod, req in need:
        try:
            found = importlib.util.find_spec(mod) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            out.append((mod, req))
    return out


IMPORT_PROBE = ("import importlib, json, sys\n"
                "bad = {}\n"
                "for m in sys.argv[1:]:\n"
                "    try:\n"
                "        importlib.import_module(m)\n"
                "    except BaseException as ex:\n"
                "        t = str(ex).strip().splitlines()\n"
                "        bad[m] = '%s: %s' % (type(ex).__name__, t[0][:200] if t else '')\n"
                "print(json.dumps(bad))\n")


def import_problems(mods):
    """{module: error} of the modules that are installed but do not load (checked in a new process)"""
    r = _run([sys.executable, "-c", IMPORT_PROBE, *mods], timeout=900)
    if r is None:
        return {"python": "새 프로세스를 띄우지 못했습니다"}
    for line in reversed(r.stdout.strip().splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    tail = (r.stderr or "").strip().splitlines()[-2:]
    return {"python": " / ".join(tail) or "이유 모름"}


def _version_tuple(text):
    nums = re.findall(r"\d+", (text or "").split("+")[0])[:2]
    return tuple(int(x) for x in nums) if nums else None


def torch_installed():
    """(version text, version tuple) of the installed torch, or (None, None)"""
    try:
        v = importlib.metadata.version("torch")
    except importlib.metadata.PackageNotFoundError:
        return None, None
    return v, _version_tuple(v)


def parse_smi(text):
    """CUDA version the driver supports, from the header of nvidia-smi (older drivers print 'CUDA Version: 12.4', newer ones
    'CUDA UMD Version: 13.5'); None when it is not there"""
    m = re.search(r"CUDA(?:\s+UMD)?\s+Version\s*:\s*(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def parse_cc(text):
    """compute capability '8.6' -> (8, 6); None when it is not a pair of numbers"""
    m = re.fullmatch(r"\s*(\d+)\.(\d+)\s*", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def _find_smi():
    exe = shutil.which("nvidia-smi")
    if exe is None and os.name == "nt":
        for p in (os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe"),
                  r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"):
            if os.path.isfile(p):
                return p
    return exe


def gpu_info(exe=None):
    """{'name', 'cuda', 'cc'} of the first NVIDIA graphics card ('cuda': the CUDA version its driver supports, 'cc': its compute
    capability; either may be None), or None when nvidia-smi is not found or does not work (SMI_PROBLEM then holds its message)"""
    del SMI_PROBLEM[:]
    exe = exe or _find_smi()
    if exe is None:
        return None
    head = _run([exe], timeout=60)
    if head is None or head.returncode != 0:
        lines = [] if head is None else [s.strip() for s in (head.stdout + "\n" + head.stderr).splitlines() if s.strip()]
        SMI_PROBLEM.append(lines[-1][:200] if lines else "nvidia-smi 를 실행하지 못했습니다")
        return None
    name, cc = None, None
    q = _run([exe, "--query-gpu=name,compute_cap", "--format=csv,noheader"], timeout=60)
    if q is not None and q.returncode == 0 and q.stdout.strip():
        first = q.stdout.strip().splitlines()[0]
        if "," in first:
            name, cap = first.rsplit(",", 1)
            name, cc = name.strip(), parse_cc(cap)
    if name is None:                             # older drivers do not know compute_cap
        q = _run([exe, "--query-gpu=name", "--format=csv,noheader"], timeout=60)
        if q is not None and q.returncode == 0 and q.stdout.strip():
            name = q.stdout.strip().splitlines()[0].strip()
    return {"name": name or "NVIDIA", "cuda": parse_smi(head.stdout), "cc": cc}


def _fits(row, cuda, cc):
    """can the build of this CUDA_TAGS row run with this driver (CUDA version) on this card (compute capability)?  None = not known"""
    _, need, lo, hi = row
    if cuda is not None and need > cuda:
        return False
    return cc is None or (cc >= lo and (hi is None or cc < hi))


def _label(tag):
    return "GPU 판 (CUDA %s.%s)" % (tag[2:-1], tag[-1])


def torch_plan(mode, gpu, system=None):
    """builds of torch to try, in order: [(label, pip arguments, index name)].
    mode: 'auto' | 'cuda' | 'cpu' | an index name of CUDA_TAGS (then only that build)"""
    system = system or platform.system()
    if system == "Darwin":                       # no CUDA there; the build on the general package index runs on the processor
        return [("CPU 판 (macOS)", [TORCH], "pypi")]
    cpu = ("CPU 판", [TORCH, "--index-url", INDEX + "cpu"], "cpu")
    if mode in [row[0] for row in CUDA_TAGS]:
        return [(_label(mode), [TORCH, "--index-url", INDEX + mode], mode)]
    if mode == "cpu" or (mode == "auto" and gpu is None):
        return [cpu]
    cuda = gpu.get("cuda") if gpu else None
    cc = gpu.get("cc") if gpu else None
    fit = [row[0] for row in CUDA_TAGS if _fits(row, cuda, cc)]
    if cuda is None and WIDE in fit:
        fit = [WIDE] + [t for t in fit if t != WIDE]
    return [(_label(t), [TORCH, "--index-url", INDEX + t], t) for t in fit] + [cpu]


# ---------------------------------------------------------------- installing

def shown(args):
    """pip arguments as one line that can be pasted into PowerShell, the command prompt, bash and zsh: an argument with < or > in
    double quotes (unquoted, those shells read them as redirections)"""
    return " ".join('"%s"' % a if re.search(r"[<>]", a) else a for a in args)


def _pip(args):
    _say("  python -m pip " + shown(args))
    try:
        return subprocess.call([sys.executable, "-m", "pip", *args])
    except OSError as ex:
        _say("  pip 을 실행하지 못했습니다: %s" % ex)
        return 1


def _have_pip():
    if importlib.util.find_spec("pip") is not None:
        return True
    _say("pip 이 없어 먼저 설치합니다 (python -m ensurepip).")
    return subprocess.call([sys.executable, "-m", "ensurepip", "--upgrade"]) == 0


def _host(args):
    url = args[args.index("--index-url") + 1] if "--index-url" in args else "https://pypi.org"
    return re.sub(r"^[a-z]+://([^/]+).*$", r"\1", url)


def _index_check(args):
    """True / False: the package index of these pip arguments has a torch for this Python and system or not;
    'net': the index cannot be reached; None: cannot tell (an old pip without 'pip index')"""
    if "--index-url" not in args:
        return None
    url = args[args.index("--index-url") + 1]
    r = _run([sys.executable, "-m", "pip", "index", "versions", "torch", "--index-url", url, "--disable-pip-version-check",
              "--retries", "1", "--timeout", "30"], timeout=300)
    if r is None:
        return None
    if r.returncode == 0 and "torch" in r.stdout:
        return True
    text = (r.stdout + "\n" + r.stderr).lower()
    if "unknown command" in text or "no such option" in text:
        return None
    if any(w in text for w in NET_WORDS):
        return "net"
    return False


TORCH_PROBE = ("import json, warnings\n"
               "with warnings.catch_warnings(record=True) as seen:\n"
               "    warnings.simplefilter('always')\n"
               "    import torch\n"
               "    r = {'version': torch.__version__, 'cuda': torch.version.cuda, 'gpu': bool(torch.cuda.is_available())}\n"
               "    if r['gpu']:\n"
               "        try:\n"
               "            r['name'] = torch.cuda.get_device_name(0)\n"
               "            r['cc'] = list(torch.cuda.get_device_capability(0))\n"
               "            r['sum'] = float((torch.ones(8, device='cuda') * 2).sum().item())\n"
               "        except Exception as ex:\n"
               "            r['error'] = '%s: %s' % (type(ex).__name__, str(ex).strip()[:300])\n"
               "r['note'] = ' / '.join(str(w.message).strip() for w in seen)[:800]\n"
               "print(json.dumps(r))\n")
MAX_CARD_BUILDS = 2             # graphics card builds installed in one run at most (each is 2~4 GB) before the processor build


def probe_torch(hide_card=False):
    """what the installed torch can do, checked in a new process: {'version', 'cuda', 'gpu', 'name', 'cc', 'sum' or 'error',
    'note' (its warnings), 'warning' (the end of its error output)}; 'version' is None when torch does not load.  hide_card: the
    graphics card is not opened (for a command in the CPU mode: only whether torch loads counts)"""
    env = dict(os.environ, CUDA_VISIBLE_DEVICES="-1") if hide_card else None
    r = _run([sys.executable, "-c", TORCH_PROBE], timeout=900, env=env)
    if r is None:
        return {"version": None, "gpu": False, "error": "새 프로세스를 띄우지 못했습니다"}
    for line in reversed(r.stdout.strip().splitlines()):
        try:
            p = json.loads(line)
        except ValueError:
            continue
        warn = [s.strip() for s in (r.stderr or "").splitlines() if s.strip()]
        if warn:
            p["warning"] = " / ".join(warn[-2:])[:400]
        return p
    tail = (r.stderr or "").strip().splitlines()[-3:]
    return {"version": None, "gpu": False, "error": " / ".join(tail) or "torch 를 불러오지 못했습니다"}


def classify(p, gpu):
    """what a probe means: 'ok' (computed on the card), 'cpu' (a processor build, or no card), 'driver' (a graphics card build that
    does not see the card: the driver does not run this build), 'arch' (the build has no code for this card), 'fail' (the card was
    found but computing on it failed for another reason), 'broken' (torch does not load)"""
    if not p or p.get("version") is None:
        return "broken"
    if p.get("gpu"):
        if not p.get("error"):
            return "ok" if p.get("sum") == 16.0 else "fail"
        e = _said(p).lower()
        if any(w in e for w in ARCH_WORDS):
            return "arch"
        if "driver" in e and ("too old" in e or "insufficient" in e):
            return "driver"
        return "fail"
    if p.get("cuda") and gpu is not None:
        return "driver"
    return "cpu"


def _said(p):
    return " ".join(str(p.get(k) or "") for k in ("error", "warning", "note"))


ARCH_WORDS = ("no kernel image", "not compatible", "invalid device function")   # torch's words for a build without code for the card
RUN_ANYWAY = ("이번 명령은 그대로 실행합니다. 명령의 모드가 정합니다: auto 는 프로세서로 계산하고, GPU 모드는 그래픽 카드를 쓰는 "
              "단계에서 이 까닭으로 멈추고, CPU 모드는 그래픽 카드를 쓰지 않습니다.")


def card_fix(err):
    """what to do when torch sees the graphics card but a computation on it fails (err: the error).  Only a build without code for
    the card, or one the driver is too old for, is mended by another download; a busy card, a lack of memory or a driver fault is not."""
    e = (err or "").lower()
    if any(w in e for w in ARCH_WORDS):
        return "이 torch 판에는 이 카드용 코드가 없습니다. 카드에 맞는 판으로 바꾸려면: python -m lensrestore setup --reinstall-torch"
    if "driver" in e and ("too old" in e or "insufficient" in e):
        return ("그래픽 카드 드라이버가 이 torch 판에 비해 오래되었습니다. 드라이버를 새로 올리거나 python -m lensrestore setup "
                "--reinstall-torch 로 드라이버에 맞는 판을 고릅니다")
    return ("다른 프로그램이 그래픽 카드를 쓰고 있지 않은지 (메모리, 독점 모드), 드라이버가 정상인지 확인한 뒤 python -m lensrestore "
            "check 로 다시 봅니다 (torch 를 다시 받아도 고쳐지지 않습니다)")


def driver_cuda(p):
    """CUDA version of the driver from torch's message 'The NVIDIA driver on your system is too old (found version 11040)'; or None"""
    m = re.search(r"found version (\d{4,6})", _said(p))
    return (int(m.group(1)) // 1000, int(m.group(1)) % 1000 // 10) if m else None


def _hidden():
    """the value of CUDA_VISIBLE_DEVICES when it is set (it can hide the card from torch, while nvidia-smi still shows it)"""
    return os.environ.get("CUDA_VISIBLE_DEVICES")


def _driver_runs(p, gpu):
    """the driver's CUDA version when nvidia-smi says the driver runs this graphics card build of torch (and torch gave no driver
    version of its own); None otherwise"""
    smi, need = (gpu or {}).get("cuda"), _version_tuple(p.get("cuda"))
    return smi if driver_cuda(p) is None and smi is not None and need is not None and smi >= need else None


def _blind_stop(p, gpu):
    """a graphics card build that does not see the card for a reason no other build mends: CUDA_VISIBLE_DEVICES is set, or the
    driver runs this build.  (When torch itself says the driver is too old, another build can run.)"""
    return driver_cuda(p) is None and (_hidden() is not None or _driver_runs(p, gpu) is not None)


def _blind_advice(p, gpu):
    """what to do when _blind_stop holds: the build is kept (another download would not see the card either)"""
    hidden = _hidden()
    if hides_every_card(hidden):
        return ("환경 변수 CUDA_VISIBLE_DEVICES (지금 %r) 가 그래픽 카드를 모두 가립니다. 다른 판도 카드를 보지 못하므로 이 판을 그대로 "
                "둡니다. 그 변수를 지운 뒤 python -m lensrestore check 로 확인해 주세요 (가려진 동안은 CPU 모드)." % hidden)
    smi = _driver_runs(p, gpu)
    return ("torch 가 그래픽 카드를 보지 못합니다%s. 다른 판을 받아도 같으므로 이 판을 그대로 둡니다. 원인 (torch 의 메시지는 위에. "
            "예: 컴퓨터 다시 시작, Linux 는 nvidia_uvm 모듈) 을 고친 뒤 python -m lensrestore check 로 확인해 주세요 (그동안은 CPU 모드).%s"
            % ("" if smi is None else " (드라이버가 돌리는 CUDA: %d.%d, 이 판에 충분함)" % smi,
               "" if hidden is None else " 환경 변수 CUDA_VISIBLE_DEVICES (지금 %r) 가 이 컴퓨터에 있는 카드를 가리키는지도 봅니다." % hidden))


def _say_fail(p):
    err = p.get("error") or "계산 결과가 틀림"
    _say("torch %s 가 그래픽 카드 %s 를 찾았지만 계산이 실패했습니다: %s" % (p.get("version"), p.get("name", ""), err))
    _say("%s. 프로세서로만 돌리려면 실행할 때 --device cpu 를 붙이거나 (작업 파일의 compute.device: cpu) python -m lensrestore setup "
         "--torch cpu 로 CPU 판으로 바꿉니다." % card_fix(err))


def _say_torch(p):
    """torch's own words on why it does not use the card (its error or warning), when it gave any"""
    why = " / ".join(str(p[k]).strip() for k in ("error", "note", "warning") if p.get(k))
    if why:
        _say("    torch: %s" % why[:400])


GPU_WAY = "이 컴퓨터의 NVIDIA 그래픽 카드로 GPU 모드를 쓰려면: python -m lensrestore setup --torch gpu"


def gpu_way(gpu, system=None):
    """how a card found by nvidia-smi (gpu: from gpu_info) gets the GPU mode while the CPU build of torch is installed"""
    if (system or platform.system()) == "Darwin":
        return "macOS 에는 GPU 모드가 없습니다 (CPU 모드만)."
    cc, cuda = gpu.get("cc"), gpu.get("cuda")
    if cc is not None and not any(_fits(row, None, cc) for row in CUDA_TAGS):
        return "이 그래픽 카드 (계산 능력 %d.%d) 는 지금의 torch GPU 판이 지원하지 않아 CPU 모드만 됩니다." % cc
    if cuda is None:
        return ("nvidia-smi 가 드라이버의 CUDA 버전을 보이지 않습니다. 그래픽 카드 드라이버를 새로 올린 뒤 python -m lensrestore setup "
                "--torch gpu 를 실행합니다 (드라이버가 그대로면 GPU 판 두 개 (2~4 GB 씩) 를 받아 보고 CPU 판으로 돌아올 수 있습니다).")
    if not any(t.startswith("cu") for _, _, t in torch_plan("cuda", gpu, system="Linux")):     # (the plan of Windows and Linux)
        return ("그래픽 카드 드라이버 (CUDA %d.%d) 에 맞는 GPU 판이 없습니다. 드라이버를 새로 올린 뒤 python -m lensrestore setup --torch gpu "
                "를 실행하면 GPU 판으로 바뀝니다." % cuda)
    return GPU_WAY


def card_build_advice(system=None):
    """what a user with the CPU build of torch can do for the GPU mode: it needs an NVIDIA graphics card, and macOS has none"""
    if (system or platform.system()) == "Darwin":
        return "macOS 에는 GPU 모드가 없습니다 (CPU 모드만)."
    gpu = gpu_info()
    if gpu is None:
        if SMI_PROBLEM:                          # nvidia-smi is there but fails: a driver that does not run, or a card it cannot see
            return ("NVIDIA 그래픽 카드를 찾지 못했습니다 (nvidia-smi: %s). 카드가 있다면 드라이버나 카드 문제입니다. 컴퓨터를 다시 시작하거나 "
                    "드라이버를 다시 설치한 뒤 python -m lensrestore check 로 다시 봅니다 (그때까지 CPU 모드만)." % SMI_PROBLEM[0])
        return "NVIDIA 그래픽 카드를 찾지 못했습니다. GPU 모드는 NVIDIA 그래픽 카드가 있어야 합니다 (그때까지 CPU 모드만)."
    way = gpu_way(gpu, system)
    if way == GPU_WAY:                           # shown by check and by a stage in the GPU mode, also after setup fell back to the CPU build
        way += " (설치할 때 GPU 판이 이 카드에서 돌지 않아 CPU 판이 되었다면 그 까닭을 먼저 고칩니다)"
    return way


def _say_no_file(args):
    """the package index has no torch of these pip arguments for this Python and system"""
    _say("  이 Python (%d.%d) 과 운영체제에 맞는 torch 를 찾지 못했습니다. %s 가 회사 방화벽이나 프록시에 막혀 있어도 이렇게 보입니다 "
         "(손으로 설치: README 1절, requirements.txt)." % (sys.version_info[:2] + (_host(args),)))


def _say_ok(p):
    _say("torch %s: 그래픽 카드 %s 에서 계산을 확인했습니다." % (p["version"], p.get("name", "")))
    _say("실행할 때 GPU 모드와 CPU 모드를 고를 수 있습니다: --device gpu 또는 --device cpu (주지 않으면 작업 파일의 compute.device).")


def install_torch(mode="auto", gpu=None, dry=False, replace=False, keep_cpu=False, run=False):
    """install the first build of the plan that works here; 0 = done.  replace: a torch is there already (pip removes it only once
    the new one is downloaded).  keep_cpu: that torch is a CPU build that loads; it is kept when no graphics card build of the plan
    has a file here (installing it again would change nothing).  With a card, each graphics card build is checked by a computation
    on the card right after it is installed; when the card cannot run it, the next build is installed.  run: installed for a
    command that runs next, which decides by its own mode (a card that fails a computation does not stop it here)."""
    plan = torch_plan(mode, gpu)
    if gpu is not None and mode in ("auto", "cuda") and len(plan) == 1 and platform.system() != "Darwin":
        cc, cuda = gpu.get("cc"), gpu.get("cuda")
        if cc is not None and cc < (5, 0):
            _say("이 그래픽 카드 (계산 능력 %d.%d) 는 지금의 torch GPU 판이 지원하지 않습니다. CPU 판을 설치합니다." % cc)
        else:
            _say("그래픽 카드 드라이버가 오래되어 (%s) 이 카드에 맞는 GPU 판 torch 가 없습니다. CPU 판을 설치합니다."
                 % ("CUDA %d.%d" % cuda if cuda else "CUDA 버전 모름"))
            _say("드라이버를 새로 올린 뒤 python -m lensrestore setup --torch gpu 를 실행하면 GPU 판으로 바뀝니다.")
    failed, skip, nofile = [], set(), []
    for i, (label, args, tag) in enumerate(plan):
        if tag in skip:
            continue
        last = all(t in skip for _, _, t in plan[i + 1:])
        has = None
        if tag == "cpu" and keep_cpu and nofile and not failed:
            _say(NO_CARD_FILE % (sys.version_info[:2] + TESTED_PYTHON))
            _say("지금의 CPU 판 torch 를 그대로 둡니다.")
            return 0
        if "--index-url" in args:
            _say("  %s: 이 Python 에 맞는 파일이 있는지 봅니다 (%s)" % (label, _host(args)))
            has = _index_check(args)
            if has == "net":
                _say("  %s 에 닿지 못했습니다. 인터넷 연결, 프록시, 회사 방화벽을 확인해 주세요." % _host(args))
                _say("  이 서버를 쓸 수 없으면 torch 를 손으로 설치합니다 (README 1절, requirements.txt).")
                return 1
            if has is False and not last:
                _say("  %s: 이 Python (%d.%d) 과 운영체제에 맞는 파일을 찾지 못해 (서버가 요청을 거절해도 이렇게 보입니다) 다음 판을 봅니다."
                     % ((label,) + sys.version_info[:2]))
                nofile.append(tag)
                continue
        if dry:
            if has is False:                     # only the last build gets here: the real run would find no file either
                _say_no_file(args)
                return 1
            _say("  torch: %s (GPU 판은 2~4 GB, CPU 판은 약 0.2~1 GB)" % label)
            _say("    python -m pip install " + shown(args))
            return 0
        _say("torch 를 내려받아 설치합니다: %s%s" % (label, " (2~4 GB 라 몇 분 걸립니다)" if tag.startswith("cu") else ""))
        if replace:
            rc = _pip(["install", "--disable-pip-version-check", "--force-reinstall", "--no-deps", *args])
            if rc == 0:                          # what this build needs besides torch (only what is missing is installed)
                rc = _pip(["install", "--disable-pip-version-check", *args])
        else:
            rc = _pip(["install", "--disable-pip-version-check", *args])
        if rc != 0:
            _say("  %s 설치가 실패했습니다 (pip 종료 코드 %d)." % (label, rc))
            if has is False:                     # only the last build gets here: the index check found no file for it
                _say_no_file(args)
                return 1
            if has is True or last:              # the index has this build: not a missing file, so another build will not help
                _say("  인터넷 연결, 남은 디스크 공간, 위의 pip 메시지를 확인한 뒤 다시 실행해 주세요.")
                return 1
            continue
        replace = True
        p = probe_torch()
        v = classify(p, gpu)
        if v == "ok":
            _say_ok(p)
            return 0
        if v == "cpu":
            if failed:
                _say("GPU 판 (%s) 이 이 카드에서 돌지 않아 CPU 판을 설치했습니다 (느림). 까닭은 위의 torch 메시지에 있습니다. GPU 모드를 "
                     "쓰려면 그 까닭 (흔히 그래픽 카드 드라이버) 을 고친 뒤 python -m lensrestore setup --torch gpu 를 실행합니다 (고치지 "
                     "않으면 같은 판을 다시 받기만 합니다)." % ", ".join(failed))
            elif nofile and gpu is not None:     # no build failed: every graphics card build that fits had no file here
                _say(NO_CARD_FILE % (sys.version_info[:2] + TESTED_PYTHON))
            _say("torch %s: CPU 모드로 돕니다 (프로세서로 계산%s)." % (p["version"], "" if gpu is None else ", 그래픽 카드는 쓰지 않음"))
            if gpu is not None and mode == "cpu":     # the CPU build was chosen (--torch cpu, or answer 2): the way to the GPU mode
                _say(gpu_way(gpu))
            return 0
        if v == "broken":
            _say("torch 를 설치했지만 불러오지 못했습니다: %s" % p.get("error", "이유 모름"))
            _say("위의 pip 메시지를 확인한 뒤 다시 설치하려면: " + _again(mode))
            return 1
        if v == "fail":                          # the card was found, the build has code for it: another build would not help
            _say_fail(p)
            if run:
                _say(RUN_ANYWAY)
                return 0
            return 1
        failed.append(tag)                       # 'driver' or 'arch': this build does not run on this card
        _say("  %s 은 이 그래픽 카드에서 돌지 않습니다 (%s)." % (label, "torch 가 이 카드를 쓰지 못함" if v == "driver" else "이 판에 이 카드용 코드가 없음"))
        _say_torch(p)
        if v == "driver" and _blind_stop(p, gpu):     # the variable hides the card, or the driver runs this build: no other build helps
            _say("  " + _blind_advice(p, gpu))
            return 0
        if v == "arch" and p.get("cc"):         # the card's compute capability is known now: leave out the builds without code for it
            cc = tuple(p["cc"])
            skip |= {row[0] for row in CUDA_TAGS if not _fits(row, None, cc)}
        if v == "driver":                        # leave out the builds that need a newer driver than this one has
            have, need = driver_cuda(p), dict((row[0], row[1]) for row in CUDA_TAGS).get(tag)
            skip |= {row[0] for row in CUDA_TAGS if (row[1] > have if have else need is not None and row[1] >= need)}
        if len(failed) >= MAX_CARD_BUILDS:       # no more multi-GB downloads in this run
            skip |= {row[0] for row in CUDA_TAGS}
    if failed:
        _say("설치해 본 GPU 판 (%s) 이 이 카드에서 돌지 않습니다. 그래픽 카드 드라이버를 새로 올린 뒤 "
             "python -m lensrestore setup --reinstall-torch, 또는 python -m lensrestore setup --torch cpu 로 CPU 판을 씁니다." % ", ".join(failed))
    else:
        _say("이 Python (%d.%d) 과 운영체제에 맞는 torch 를 찾지 못했습니다." % sys.version_info[:2])
    return 1


def _torch_there(torch_mode, gpu, have_text, dry, cpu=False, run=False):
    """a torch is installed already: keep it, or replace it when it is not the build asked for; 0 = fine.  cpu: for a command in
    the CPU mode (torch_mode 'auto'): only whether torch loads counts, the graphics card is not opened.  run: for a command that
    runs next: a card that fails a computation is said, and the command decides by its own mode"""
    hide = cpu and torch_mode == "auto"
    p = probe_torch(hide_card=hide)
    v = classify(p, gpu)
    build = "cuda" if p.get("cuda") else "cpu"
    asked = torch_mode not in ("auto", "cuda", "cpu")
    # a CPU (or macOS) torch is swapped for a GPU build only when this card and driver have one: otherwise every later run would
    # install the same CPU build again
    card_plan = any(t.startswith("cu") for _, _, t in torch_plan(torch_mode, gpu))
    wrong = ((torch_mode == "cpu" and build == "cuda") or (torch_mode == "cuda" and build == "cpu" and card_plan)
             or (asked and card_plan and "+" + torch_mode not in have_text))
    if wrong and v != "broken":
        _say("요청한 판 (%s) 과 달라 바꿉니다 (%s)." % ({"cuda": "GPU 판", "cpu": "CPU 판"}.get(torch_mode, torch_mode), _replace_note(torch_mode)))
        return install_torch(torch_mode, gpu, dry, replace=True, keep_cpu=build == "cpu")
    if v == "broken":                            # not replaced by itself: the cause can be this computer (a missing system library),
        _say("이 torch 를 불러오지 못합니다: %s" % p.get("error"))     # which another download of the same build would not mend
        _say("다시 설치하려면: " + _again("cpu" if hide else torch_mode))
        return 1
    if hide:
        _say("torch %s: 이번 명령은 CPU 모드라 그래픽 카드는 보지 않았습니다." % p["version"])
        return 0
    if v == "ok":
        _say_ok(p)
    elif v in ("cpu", "driver"):
        if v == "driver" and _blind_stop(p, gpu):     # install_torch keeps such a build: another download would not mend it
            _say("torch %s (GPU 판) 가 그래픽 카드를 보지 못해 CPU 모드만 됩니다 (느림)." % p["version"])
            _say_torch(p)
            _say(_blind_advice(p, gpu))
        elif v == "driver" and driver_cuda(p) is None and (gpu or {}).get("cuda") is None:
            # neither torch nor nvidia-smi tells which CUDA version the driver runs: another build would be a blind guess
            _say("torch %s (GPU 판) 가 그래픽 카드를 보지 못해 CPU 모드만 됩니다 (느림). nvidia-smi 가 드라이버의 CUDA 버전을 보이지 "
                 "않습니다. 그래픽 카드 드라이버를 새로 올린 뒤 python -m lensrestore check 로 다시 봅니다 (드라이버가 그대로면 "
                 "--reinstall-torch 는 GPU 판 두 개 (2~4 GB 씩) 를 받아 보고 CPU 판으로 돌아올 수 있습니다)." % p["version"])
            _say_torch(p)
        elif v == "driver":                      # torch says the driver is too old, or nvidia-smi gives a lower CUDA version
            _say("torch %s (GPU 판) 를 이 그래픽 카드와 드라이버로 돌리지 못해 CPU 모드만 됩니다 (느림). 그래픽 카드 드라이버를 새로 "
                 "올리거나, python -m lensrestore setup --reinstall-torch 로 카드에 맞는 판을 다시 고릅니다." % p["version"])
            _say_torch(p)
        elif gpu is not None and torch_mode != "cpu" and not card_plan:
            _say("torch %s 는 CPU 판이라 그대로 둡니다 (이 그래픽 카드와 드라이버에 맞는 GPU 판이 없습니다). %s" % (p["version"], gpu_way(gpu)))
        elif gpu is not None and torch_mode != "cpu":
            _say("torch %s 는 CPU 판이라 CPU 모드만 됩니다 (느림). %s" % (p["version"], gpu_way(gpu)))
        else:
            _say("torch %s: CPU 모드 (프로세서로 계산)." % p["version"])
    else:                                        # 'arch' or 'fail': the GPU mode stops on the card, auto runs on the processor
        _say_fail(p)
        if run:
            _say(RUN_ANYWAY)
            return 0
        return 1
    return 0


def install(kind="full", torch_mode="auto", reinstall_torch=False, dry=False, ask=False, cpu=False, run=False):
    """install what is missing; 0 when everything needed is there and loads afterwards.  ask: somebody can answer, so the GPU or
    CPU build of torch is asked when a graphics card is found, a graphics card build fits it and torch is to be installed
    (torch_mode 'auto' only).  cpu: the command that needs the packages runs in the CPU mode, so a torch that is to be installed is
    the CPU build (Enter takes it when asked); a torch that is there already is never replaced for that, and its check does not
    open the graphics card.  run: the packages are for a command that runs next (ensure): a torch that loads is enough, what the
    card cannot do is said, and the command decides by its own mode"""
    if not dry and not _have_pip():
        _say("pip 을 쓸 수 없습니다. Python 을 다시 설치하거나 (python.org) 'python -m ensurepip' 을 실행해 주세요.")
        return 1
    if kind == "full" and _intel_mac() and sys.version_info >= (3, 13):
        _say("Intel 맥의 torch 는 Python 3.12 까지만 있습니다. Python 3.12 로 가상 환경을 만들어 다시 실행해 주세요.")
        return 1
    need = requirements(kind)
    miss = [r for m, r in missing(kind) if m != "torch"]
    if miss:
        _say("설치할 패키지: " + ", ".join(re.split(r"[<>=]", r)[0] for r in miss))
    if dry:
        if miss:
            _say("    python -m pip install " + shown(miss))
    else:
        # every requirement goes to pip: those already there are only checked (also their version), the missing ones are installed
        rc = _pip(["install", "--disable-pip-version-check", *[r for _, r in need]])
        if rc != 0:
            _say("패키지 설치가 실패했습니다 (pip 종료 코드 %d). 인터넷 연결과 위의 pip 메시지를 확인해 주세요." % rc)
            return 1
        bad = import_problems([m for m, _ in need])
        if bad:
            for m, err in bad.items():
                _say("%s: 설치는 되어 있지만 불러오지 못합니다 (%s)" % (m, err))
                if m in IMPORT_HINTS:
                    _say("  " + IMPORT_HINTS[m])
            return 1
    if kind != "full":
        return 0
    gpu = gpu_info()
    if gpu is not None:
        parts = ["드라이버 CUDA %d.%d" % gpu["cuda"] if gpu.get("cuda") else "드라이버 CUDA 버전 모름"]
        if gpu.get("cc"):
            parts.append("계산 능력 %d.%d" % gpu["cc"])
        _say("그래픽 카드: %s (%s)" % (gpu["name"], ", ".join(parts)))
    else:
        _say("그래픽 카드 (NVIDIA): 찾지 못함%s." % (" (nvidia-smi: %s)" % SMI_PROBLEM[0] if SMI_PROBLEM else ""))
        if torch_mode == "auto":
            _say("torch 는 CPU 판을 씁니다 (느림).")
        elif torch_mode == "cuda" and platform.system() != "Darwin":
            _say("GPU 판을 요청해 그대로 설치합니다. 카드를 쓸 수 없으면 프로세서로 계산합니다 (CPU 판이면 내려받기가 훨씬 작습니다: --torch cpu).")
    have_text, have = torch_installed()
    if have_text and not reinstall_torch:
        low = TORCH_MIN_INTEL_MAC if _intel_mac() else TORCH_MIN
        if have is not None and have < low:
            if torch_mode != "auto":             # a build was named: it replaces the torch that is there (README 1절, --help)
                _say("설치된 torch 가 너무 오래되어 (%s, %d.%d 이상 필요) 요청한 판으로 바꿉니다 (%s)."
                     % ((have_text,) + low + (_replace_note(torch_mode),)))
                return install_torch(torch_mode, gpu, dry, replace=True)
            _say("설치된 torch 가 너무 오래되었습니다 (%s, %d.%d 이상 필요). 바꾸려면: %s"
                 % ((have_text,) + low + (_again("cpu" if cpu else "auto"),)))     # a command in the CPU mode keeps the CPU build
            return 1
        _say("torch 가 이미 있습니다 (%s)." % have_text)
        return _torch_there(torch_mode, gpu, have_text, dry, cpu=cpu, run=run)
    if have_text:
        _say("설치된 torch (%s) 의 판을 다시 고릅니다 (%s)." % (have_text, _replace_note(torch_mode)))
    card_fits = any(t.startswith("cu") for _, _, t in torch_plan("auto", gpu))      # no GPU build fits: nothing to choose
    if torch_mode == "auto" and gpu is not None and card_fits and not dry and platform.system() != "Darwin":
        if ask:
            torch_mode = ask_build("2" if cpu else "1")
        elif cpu:                                # nobody to ask, and the command runs in the CPU mode: the CPU build is enough
            _say("이번 명령은 CPU 모드라 torch 는 CPU 판을 받습니다 (GPU 판은 나중에: python -m lensrestore setup --torch gpu).")
            torch_mode = "cpu"
    return install_torch(torch_mode, gpu, dry, replace=bool(have_text), run=run)


# ---------------------------------------------------------------- used by the other commands

def ensure(kind, argv, cpu=False):
    """None when the packages of `kind` are there; otherwise offer to install them, run the same command again and return its
    exit code (or 1 when nothing was installed).  cpu: the command runs in the CPU mode (a torch to install is the CPU build)"""
    miss = missing(kind)
    if not miss:
        return None
    names = ", ".join(re.split(r"[<>=]", r)[0] for _, r in miss)
    _say("이 명령에 필요한 패키지가 없습니다: %s" % names)
    # the setup line shown: a command in the CPU mode that needs torch keeps the CPU build (plain setup would take the GPU build on a
    # computer with a card); a torch that is there is not named, so plain setup keeps it
    torch_cpu = cpu and any(m == "torch" for m, _ in miss)
    line = "python -m lensrestore setup" + (" --torch cpu" if torch_cpu else "")
    auto = os.environ.get(AUTO_ENV, "").strip().lower() in ("1", "yes", "true", "y")
    if not auto:
        if torch_cpu:
            _say("이 명령은 CPU 모드라 torch 는 CPU 판이 기본입니다 (GPU 판은 python -m lensrestore setup --torch gpu).")
        if not _interactive():                   # nobody to answer, or the question would go into a file or a pipe
            _say("설치하려면: " + line)
            _say("묻지 않고 설치하려면 환경 변수 %s=1 (PowerShell: $env:%s = \"1\", 명령 프롬프트: set %s=1, Linux 와 macOS: export %s=1)"
                 % ((AUTO_ENV,) * 4))
            return 1
        venv = in_venv()
        if not venv:
            _say("가상 환경이 켜져 있지 않습니다 (지금 Python: %s)." % sys.executable)
            _say("README 1절의 가상 환경을 쓰신다면 먼저 켭니다: Windows 는 .venv\\Scripts\\activate, Linux 와 macOS 는 "
                 "source .venv/bin/activate (새 창을 열 때마다).")
        size = " (torch: GPU 판 2~4 GB, CPU 판 약 0.2~1 GB)" if any(m == "torch" for m, _ in miss) else ""
        try:
            ans = _ask("지금 내려받아 설치할까요?%s %s " % (size, "[Y/n]" if venv else "[y/N]")).strip().lower()
        except EOFError:
            ans = "n"
        if not (ans in YES or (ans == "" and venv)):
            _say("설치하지 않았습니다. 나중에: " + line)
            return 1
    # somebody answered: the GPU or CPU build of torch is asked as well.  run: the command runs again whatever the card can do (its
    # own mode decides), so a card that fails a computation does not stop it here
    rc = install(kind, ask=not auto, cpu=cpu, run=True)
    if rc != 0:
        return rc
    _say("설치를 마쳤습니다. 명령을 다시 실행합니다: python -m lensrestore " + " ".join(argv))
    return subprocess.call([sys.executable, "-m", "lensrestore", *argv])


def _torch_mode(text):
    """the --torch value: auto | gpu | cpu | a build name (cuda is the same as gpu); returned as auto | cuda | cpu | the build name"""
    t = (text or "").strip().lower()
    if t == "gpu":
        return "cuda"
    if t in ("auto", "cuda", "cpu") or t in [row[0] for row in CUDA_TAGS]:
        return t
    raise argparse.ArgumentTypeError("auto, gpu, cpu 또는 판 이름 (%s) 가운데 하나" % ", ".join(row[0] for row in CUDA_TAGS))


def _interactive():
    """somebody can answer: both the keyboard and the screen are a terminal (not a file or a pipe)"""
    return all(bool(getattr(s, "isatty", lambda: False)()) for s in (sys.stdin, sys.stdout))


def _ask(question):
    """the answer typed to a question.  The question is printed on the screen (stdout) by itself: input() would write it to stderr,
    which can go into a file while the keyboard and the screen are a terminal, and the program would seem to hang"""
    print(question, end="", flush=True)
    return input()


def ask_build(default="1"):
    """GPU or CPU build of torch, asked when a graphics card was found and no build was named: 'auto' (the build that fits the card)
    or 'cpu'.  default: what Enter takes, '1' (GPU) or '2' (CPU: the command that needs torch runs in the CPU mode)"""
    pick = {"1": "auto", "2": "cpu"}
    _say("torch 를 어느 판으로 설치할까요?")
    _say("  1  GPU 판: 광선추적과 가상 촬영을 그래픽 카드로 (빠름). 내려받기 2~4 GB. 실행할 때 GPU 모드와 CPU 모드를 모두 고를 수 있습니다.")
    _say("  2  CPU 판: 프로세서만 씁니다 (느림). 내려받기가 훨씬 작습니다. 실행은 CPU 모드만.")
    if default == "2":
        _say("  (이번 명령은 CPU 모드 (--device cpu 또는 작업 파일의 compute.device: cpu) 라 Enter 는 CPU 판입니다)")
    for _ in range(5):
        try:
            ans = _ask("번호 [%s]: " % default).strip().lower()
        except EOFError:
            ans = ""
        if ans == "":
            return pick[default]
        if ans in ("1", "gpu", "g", "cuda"):
            return "auto"
        if ans in ("2", "cpu", "c"):
            return "cpu"
        _say("1 또는 2 를 넣어 주세요.")
    _say("답을 알아듣지 못해 %s으로 합니다." % ("GPU 판" if default == "1" else "CPU 판"))
    return pick[default]


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m lensrestore setup",
                                 description="필요한 패키지 가운데 없는 것만 내려받아 설치합니다 (torch 는 그래픽 카드에 맞는 판).")
    ap.add_argument("--dry-run", action="store_true", help="설치하지 않고 무엇을 설치할지만 보여 줍니다")
    ap.add_argument("--torch", type=_torch_mode, default=None, metavar="auto|gpu|cpu|cu126...",
                    help="torch 판. gpu: 그래픽 카드와 드라이버에 맞는 GPU 판, cpu: CPU 판, 판 이름: 그 판 (이미 있는 다른 판도 바꿈). "
                         "주지 않으면 그래픽 카드가 있고 그 카드와 드라이버에 맞는 GPU 판이 있을 때 물어보고 (묻지 못하면 GPU 판), "
                         "아니면 CPU 판")
    ap.add_argument("--reinstall-torch", action="store_true",
                    help="torch 판을 다시 고릅니다 (지금 판은 새 torch 를 내려받은 뒤에 지워짐. 그 뒤 단계가 실패하면 이 옵션으로 다시 실행)")
    ap.add_argument("--core", action="store_true", help="차트 인식과 설계 확인에 필요한 네 가지만")
    a = ap.parse_args(argv)
    _say("Python %d.%d.%d (%s)" % (sys.version_info[:3] + (sys.executable,)))
    if not in_venv():
        _say("참고: 가상 환경 밖의 Python 입니다. 다른 프로그램과 패키지가 섞이지 않게 하려면 README 1절처럼 가상 환경을 만들고 켠 뒤 실행하세요.")
    if sys.version_info[:2] != TESTED_PYTHON:
        _say("참고: 이 판은 Python %d.%d 에서 확인했습니다. 설치나 실행이 안 되면 Python %d.%d 로 가상 환경을 만들어 주세요." % (TESTED_PYTHON * 2))
    rc = install("core" if a.core else "full", a.torch or "auto", a.reinstall_torch, a.dry_run,
                 ask=a.torch is None and _interactive())
    if a.dry_run:
        _say("(설치하지 않았습니다: --dry-run)")
        return rc
    if rc == 0:
        _say("준비되었습니다. 확인: python -m lensrestore check")
    return rc
