# -*- coding: utf-8 -*-
"""Command line of the program.

  python -m lensrestore setup [--dry-run] [--torch auto|gpu|cpu|cu126...] [--reinstall-torch] [--core]
                                                       download and install the packages that are missing (torch: the GPU build
                                                       that fits the graphics card, or the CPU build); the other commands offer
                                                       it too when one is missing
  python -m lensrestore ui [--port N] [--no-browser]   the program on a page in the web browser (also START_UI.bat, START_UI.command,
                                                       start_ui.sh): install, jobs and files, runs, results; standard library only
  python -m lensrestore check                          is this computer ready (packages, graphics card, the modes it can run in)
  python -m lensrestore design FILE [...]              read a lens design file and print its check sheet
  python -m lensrestore layouts SENSOR.yaml OUT_DIR    chart layout files for a sensor (for the chart recognition and for printing)
  python -m lensrestore chartfind PICTURE [...]        automatic chart recognition on pictures
  python -m lensrestore run JOB.yaml [--from STAGE] [--to STAGE] [--rest SECONDS] [--device auto|gpu|cpu]
                                                       the whole flow of a job, one stage after the other
  python -m lensrestore stage JOB.yaml STAGE [--lens target|slim] [--device auto|gpu|cpu]
                                                       one stage only (exit code 3 = run the same line again)
  python -m lensrestore whole JOB.yaml [--scene texture|edge] [--box X0,Y0,X1,Y1 | --all] [--rest SECONDS] [--device auto|gpu|cpu]
                                                       a box of the sensor as one picture, taken through both lenses and restored tile
                                                       by tile (after the stage 'learn' of both lenses).  Without --box: 1024 x 768
                                                       pixels in the middle; --all: the whole sensor.  The page shows the result in
                                                       its comparison view.  --forget NAME removes one such picture
  python -m lensrestore clean JOB.yaml [--all | --lens target|slim]
                                                       remove the results of a job (keeps the ray-trace tables; --all: everything,
                                                       which frees the work folder for other inputs; --lens: all of one lens, so
                                                       that its design can be replaced while the other lens keeps its results)

Modes: --device gpu traces the rays and takes the pictures (stages prepare, charts, windows, scenes) and fits the edge restoration
(restore and the whole-image pieces with restore.strength edge, the default) on the graphics card, --device cpu on the processor (the
graphics card is not opened at all); without --device, compute.device of the job file decides (auto: the graphics card when this
torch can compute on it).  The other stages run on the processor in both modes.

Stages: design, prepare, charts, find, windows, learn, scenes, restore, judge  (see README.md)."""
import argparse
import sys

COMMANDS = ("setup", "ui", "check", "design", "layouts", "chartfind", "run", "stage", "whole", "clean")
CORE_PACKAGES = ("numpy", "scipy", "yaml", "PIL")
DEVICE_HELP = "계산 장치: gpu (그래픽 카드), cpu (프로세서), auto (쓸 수 있으면 그래픽 카드). 작업 파일의 compute.device 보다 앞섭니다"


def _modes():
    """the graphics card and the modes this torch can run in; (fine, why not) - not fine when a card is there but computing on it
    fails (auto then runs on the processor, and the GPU mode stops: the torch build or the card needs mending)"""
    import os
    import warnings
    from lensrestore.names import hides_every_card
    from lensrestore.setup_env import card_build_advice, card_fix
    try:
        import torch
    except Exception:  # noqa: BLE001  (torch itself was reported above)
        return True, ""
    if torch.version.cuda is None:
        print("그래픽 카드: 쓰지 않음 (설치된 torch 가 CPU 판)")
        print("모드: cpu 만. " + card_build_advice())
        return True, ""
    with warnings.catch_warnings(record=True) as seen:     # torch says why it cannot use a card (an old driver, ...) as a warning
        warnings.simplefilter("always")
        usable = torch.cuda.is_available()
    if not usable:
        hidden = os.environ.get("CUDA_VISIBLE_DEVICES")
        if hides_every_card(hidden):
            why = "환경 변수 CUDA_VISIBLE_DEVICES=%r 가 모든 카드를 가림" % hidden
        elif hidden is not None:
            why = "카드나 드라이버를 쓰지 못함. 환경 변수 CUDA_VISIBLE_DEVICES=%r 도 확인" % hidden
        else:
            why = "카드나 드라이버를 찾지 못함"
        print("그래픽 카드: 쓸 수 있는 카드 없음 (%s)" % why)
        note = " / ".join(str(w.message).strip() for w in seen)
        if note:
            print("  torch: %s" % note[:300])
        print("모드: cpu 만 (auto 도 cpu 로 돕니다)")
        return True, ""
    name = "카드 0"
    try:                                         # the same small computation as the installer's check
        name = torch.cuda.get_device_name(0)
        good = float((torch.ones(8, device="cuda") * 2).sum().item()) == 16.0
        err = "" if good else "계산 결과가 틀림"
    except Exception as ex:  # noqa: BLE001
        text = str(ex).strip().splitlines()
        good, err = False, "%s: %s" % (type(ex).__name__, text[0][:160] if text else "")
    if not good:
        print("그래픽 카드: %s 를 찾았지만 계산이 실패함 (%s)" % (name, err))
        print("모드: cpu 만 (auto 는 cpu 로 돌고, --device gpu 는 멈춤)")
        return False, "그래픽 카드 계산 실패: %s. 그동안은 --device cpu 로 돌립니다" % card_fix(err)
    n = torch.cuda.device_count()
    print("그래픽 카드: %s, %.1f GB, 계산 확인%s" % (name, torch.cuda.get_device_properties(0).total_memory / 2 ** 30,
                                                ", 카드 %d 개 (gpu:0 ~ gpu:%d)" % (n, n - 1) if n > 1 else ""))
    print("모드: gpu 와 cpu 모두 (실행마다 --device gpu 또는 --device cpu. 주지 않으면 작업 파일의 compute.device, 기본 auto = gpu)")
    return True, ""


def _check():
    import importlib
    ok = True
    print("python    %d.%d.%d" % (sys.version_info[0], sys.version_info[1], sys.version_info[2]))
    small, missing, broken = True, [], []
    for name in CORE_PACKAGES + ("torch", "cv2", "psutil"):
        try:
            m = importlib.import_module(name)
            print("%-9s %s" % (name, getattr(m, "__version__", "ok")))
        except Exception as ex:  # noqa: BLE001
            ok = False
            small = small and name not in CORE_PACKAGES
            if isinstance(ex, ModuleNotFoundError) and (ex.name or "").split(".")[0] == name:
                missing.append(name)
                print("%-9s 없음" % name)
            else:                                # installed, but it does not load (a part of it or a library it needs is missing)
                broken.append(name)
                text = str(ex).strip().splitlines()
                print("%-9s 불러오지 못함 (%s: %s)" % (name, type(ex).__name__, text[0][:160] if text else ""))
    print("차트 인식과 설계 확인: %s" % ("준비됨" if small else "패키지가 없거나 불러오지 못함"))
    pair_why = ""
    if not ({"numpy", "torch"} & set(missing + broken)):
        pair_why = _torch_numpy()
        if pair_why:
            ok = False
            print("torch 와 numpy: 배열을 주고받지 못함 (%s)" % pair_why)
    card_ok, card_why = _modes()
    if ok and card_ok:
        print("전체 흐름: 준비됨")
        return 0
    why = []
    if missing:
        why.append("없는 패키지 %s: python -m lensrestore setup" % ", ".join(missing))
    if broken:
        why.append("%s 는 설치되어 있지만 불러오지 못함: 위의 메시지를 보십시오. python -m lensrestore setup 이 다시 확인합니다"
                   % ", ".join(broken))
    if pair_why:
        why.append("torch 와 numpy 의 짝이 맞지 않음 (torch 2.4 보다 오래된 판과 numpy 2): python -m lensrestore setup --reinstall-torch")
    if card_why:
        why.append(card_why)
    print("전체 흐름: 준비 안 됨 (%s)" % "; ".join(why or ["위를 보십시오"]))
    return 1


def _torch_numpy():
    """'' when torch and numpy hand arrays to each other (the engine does that everywhere), else the error.  A torch older than 2.4 was
    built against numpy 1: next to numpy 2 it loads with a warning only, and fails at the first array."""
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import numpy
            import torch
            good = float(torch.from_numpy(numpy.ones(3)).numpy().sum()) == 3.0
        return "" if good else "결과가 틀림"
    except Exception as ex:  # noqa: BLE001
        return "%s: %s" % (type(ex).__name__, str(ex).strip()[:160])


def _layouts(sensor, out):
    import os
    from pathlib import Path
    os.environ["LENSRESTORE_SENSOR"] = str(Path(sensor).resolve())
    from lensrestore.engine.data import chart_zoo as CZ
    made = CZ.write_layouts(Path(out))
    print("%d chart layouts written to %s" % (len(made), out))
    return 0


def _decode(raw):
    """text of a file written by any Windows editor (the same order as the pipeline reads it)"""
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if raw.startswith(bom):
            return raw[len(bom):].decode(enc, errors="replace")
    for enc in ("utf-8", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def _threads_first(job_file):
    """the thread limit of the job must be in the environment BEFORE numpy is loaded (its linear algebra reads it once, at import).
    Returns the compute block of the job file ({} when it cannot be read here: the pipeline reports that properly later)."""
    import os
    try:
        import yaml
        with open(job_file, "rb") as fh:
            comp = (yaml.safe_load(_decode(fh.read())) or {}).get("compute") or {}
        if not isinstance(comp, dict):
            return {}
    except Exception:  # noqa: BLE001
        return {}
    n = comp.get("threads")
    try:
        n = 4 if n is None else int(n)           # left empty = the default, as the pipeline reads it
    except (TypeError, ValueError):
        return comp
    if n < 1:                                    # the pipeline refuses it with a message
        return comp
    for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        try:
            have = int(os.environ.get(k, ""))
        except ValueError:
            have = None
        os.environ[k] = str(n if have is None else min(have, n))
    return comp


def _device_word(job_file):
    """compute.device written in the job file, read without pyyaml (it may not be installed yet): only to choose which torch build a
    command in the CPU mode downloads.  'device' is a name of the compute block only (pipeline.JOB_KEYS).  None when not found."""
    import re
    try:
        with open(job_file, "rb") as fh:
            text = _decode(fh.read())
    except OSError:
        return None
    for line in text.splitlines():
        m = re.search(r"(?:^|[\s{,])device\s*:\s*['\"]?([A-Za-z]+(?::\d+)?)", line.split("#", 1)[0])
        if m:
            return m.group(1)
    return None


def _mode(flag, comp, device_name, job_file=None):
    """the computing mode of a stage or run command: --device, else compute.device of the job file (comp: as _threads_first read
    it; when it is empty, a plain look at the file), else auto"""
    if flag:
        return flag
    word = comp.get("device") if comp.get("device") is not None else (_device_word(job_file) if job_file and not comp else None)
    return device_name(word if word is not None else "auto")


def _cpu_hides_card(flag, comp, device_name):
    """in the cpu mode the graphics card is not opened at all (no memory taken on it, no card work in any stage).  The pipeline
    hands the device to the engine as well; this only makes sure.  Done before torch is loaded (the stages load it)."""
    import os
    if _mode(flag, comp, device_name) == "cpu":
        os.environ["CUDA_VISIBLE_DEVICES"] = "-1"


def _parser(cmd):
    """the argument parser of a command (standard library only, so that --help and a mistyped stage or mode are answered before any
    package is looked for); None for chartfind and design, which read their own arguments"""
    from lensrestore.names import DEVICE_WORDS, ROLES, STAGES, WHOLE_STAGES, device_name

    def device(text):
        d = device_name(text)
        if d is None:
            raise argparse.ArgumentTypeError("%s 가운데 하나" % DEVICE_WORDS)
        return d

    def box(text):
        try:
            b = [int(q) for q in text.split(",")]
        except ValueError:
            b = []
        if len(b) != 4:
            raise argparse.ArgumentTypeError("센서 화소 네 숫자를 쉼표로 (왼쪽,위,오른쪽,아래), 예: 1488,1104,2512,1872")
        return b

    ap = argparse.ArgumentParser(prog="python -m lensrestore " + cmd)
    if cmd == "layouts":
        ap.add_argument("sensor")
        ap.add_argument("out")
    elif cmd == "stage":
        ap.add_argument("job")
        ap.add_argument("stage", choices=STAGES + WHOLE_STAGES)
        ap.add_argument("--lens", choices=ROLES)
        ap.add_argument("--device", type=device, metavar="auto|gpu|cpu", help=DEVICE_HELP)
        ap.add_argument("--piece", metavar="NAME", help="the picture of the 'whole' command that the stages frame and whole work on")
    elif cmd == "whole":
        ap.add_argument("job")
        ap.add_argument("--scene", default="texture", help="texture (무늬 장면, 기본), edge (경계 장면)")
        where = ap.add_mutually_exclusive_group()
        where.add_argument("--box", type=box, metavar="X0,Y0,X1,Y1",
                           help="센서 화소로 적은 범위 (왼쪽,위,오른쪽,아래; 16 화소 격자에 맞춰 넓힘). 없으면 가운데 1024 x 768 화소")
        where.add_argument("--all", action="store_true", dest="everything", help="센서 전체")
        ap.add_argument("--core", type=int, metavar="N", help="조각 하나가 맡는 가장 큰 변 (화소, 16 의 배수, 128 에서 768; 기본 768, 이미 있는 범위는 처음 만들 때의 값)")
        ap.add_argument("--rest", type=float, default=0.0, help="seconds of rest between steps (lets a small computer cool down)")
        ap.add_argument("--device", type=device, metavar="auto|gpu|cpu", help=DEVICE_HELP)
        ap.add_argument("--forget", metavar="NAME", help="그 이름의 그림 (결과 폴더의 whole/NAME) 을 지우고 끝냄")
    elif cmd == "run":
        ap.add_argument("job")
        ap.add_argument("--from", dest="first", choices=STAGES, default="design")
        ap.add_argument("--to", dest="last", choices=STAGES, default="judge")
        ap.add_argument("--rest", type=float, default=0.0, help="seconds of rest between stages (lets a small computer cool down)")
        ap.add_argument("--device", type=device, metavar="auto|gpu|cpu", help=DEVICE_HELP)
    elif cmd == "clean":
        ap.add_argument("job")
        only = ap.add_mutually_exclusive_group()
        only.add_argument("--all", action="store_true", dest="everything")
        only.add_argument("--lens", choices=ROLES)
    else:
        return None
    return ap


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd not in COMMANDS:                      # before anything is loaded: a typo must not end in a missing-package error
        print("unknown command %r\n" % cmd)
        print(__doc__)
        return 2
    if cmd == "setup":
        from lensrestore import setup_env
        return setup_env.main(rest)
    if cmd == "ui":                              # standard library only: it opens before the packages are installed
        from lensrestore.ui.server import main as ui_main
        return ui_main(rest)
    if cmd not in ("run", "whole"):              # started by the page: signs of life from the process that does the work
        from lensrestore import progress             # ('run' and 'whole' only wait for their stages, so a stage that hangs is seen)
        progress.start_beat()
    if cmd == "check":
        return _check()
    from lensrestore import setup_env
    from lensrestore.names import device_name
    ap = _parser(cmd)
    a = ap.parse_args(rest) if ap is not None else None
    if a is None and ("-h" in rest or "--help" in rest) and setup_env.missing("core"):
        print(__doc__)                           # chartfind and design print their own help once their packages are there
        print("(이 명령의 자세한 도움말은 패키지를 설치한 뒤에 나옵니다: python -m lensrestore setup --core)")
        return 0
    # the program is handed out as code only: a missing package is offered for download before the command loads it.  The chart
    # recognition, the design check, the chart layouts, cleaning a work folder and the design stage need the four small packages only.
    small = (cmd in ("chartfind", "design", "layouts", "clean") or (cmd == "stage" and a.stage == "design")
             or (cmd == "whole" and bool(a.forget)))
    flow = cmd in ("stage", "run", "whole")
    comp = _threads_first(a.job) if flow else {}     # before numpy is loaded (the pipeline loads it)
    cpu = flow and _mode(a.device, comp, device_name, a.job) == "cpu"
    rc = setup_env.ensure("core" if small else "full", argv, cpu=cpu)   # a torch to install for a CPU-mode command: the CPU build
    if rc is not None:
        return rc
    if cmd == "chartfind":
        from lensrestore.chartfind.__main__ import main as cf_main
        return cf_main(rest)
    if cmd == "design":
        from lensrestore.design.check import main as design_main
        return design_main(rest)
    if cmd == "layouts":
        return _layouts(a.sensor, a.out)
    if flow:                                     # after the installer: its check of torch must see the card as it is
        _cpu_hides_card(a.device, comp, device_name)
    from lensrestore import pipeline as P
    if cmd == "clean":
        return P.clean(a.job, a.everything, a.lens)
    if cmd == "whole" and a.forget:
        from lensrestore import whole as WH
        return WH.forget(P.Job(a.job), a.forget)
    from lensrestore.awake import keep_awake     # a long calculation: the computer must not go to sleep under it (a locked screen may)
    with keep_awake(P.say if cmd in ("run", "whole") else None):
        if cmd == "whole":
            from lensrestore import whole as WH
            return WH.run_whole(a.job, a.scene, None if a.everything else (a.box or "middle"), a.core, a.rest, device=a.device)
        if cmd == "stage":
            return P.run_stage(a.job, a.stage, a.lens, a.device, a.piece)
        return P.run_all(a.job, a.first, a.last, a.rest, device=a.device)


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):     # Korean messages, also when the output goes into a file
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
