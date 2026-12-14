# -*- coding: utf-8 -*-
"""The whole flow for one pair of lens designs on one sensor, as stages that can be stopped and continued.

    design    read the two design files (Zemax .zmx, CODE V .seq or the lens YAML of this program), write the lens files the
              ray tracer uses and a check sheet (focal length, F-number, length, distortion, relative illumination, MTF)
    prepare   ray-trace tables of one lens and its public spec hint (F-number, chief-ray angles, pixel size)
    charts    simulated pictures of every chart (reduced previews)
    find      automatic chart recognition on the previews: which chart, where every target is, the windows to cut
    windows   full-resolution windows at the recognised places, at every focus position
    learn     the lens description (distortion, relative illumination, colour positions, blur) learned from those pictures
    scenes    test scenes through the lens at the test places of the sensor
    restore   slim-lens pictures restored towards the target lens with the two learned descriptions, followed by the side-lobe
              clamp of sidelobe.py (switch it off in the job file with 'restore: {side_lobe_clamp: false}')
    judge     restored against target: MTF at the spec frequency, light spill beside edges, ripple -> verdict table and pictures

A stage returns 0 (done), 3 (out of time: run the same stage again, it continues) or another code (failed).
Everything is written under the work folder of the job file; one work folder holds the results of ONE set of inputs (sensor, two
designs, materials, charts) and a run with other inputs is refused there.  Nothing here needs the design values of any particular lens."""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

if sys.version_info < (3, 12):
    raise SystemExit("Python 3.12 이상이 필요합니다.")

from lensrestore import progress as PG  # noqa: E402
from lensrestore.names import (DEVICE_STAGES, DEVICE_WORDS, PER_LENS, PIXELS, ROLES, STAGES, WHOLE_STAGES, device_name,  # noqa: E402,F401
                               hides_every_card)
from lensrestore.setup_env import card_build_advice, card_fix  # noqa: E402

CHARTS = ("dot_grid", "edge_grid", "checker_x", "micro_dot_x")
SPEC_FIELDS = (0.0, 0.3, 0.5, 0.7, 0.85, 0.95, 0.97, 1.0)
VIEWS = ("d00", "d35", "v80", "d60", "d95")
MIN_STAGE_MINUTES = 3.0                # below this a stage runs out of time before it has done anything
SENSOR_KEYS = ("name", "width_px", "height_px", "pixel_pitch_um", "spectral")
COVER_CTX = 32                         # pixels around the scored box whose source the slim-lens picture must hold
SEEN_MIN = 0.98                        # a test place is judged only when the slim lens sees this part of it (scored box + surround)
FINDER_TOL_PX = 40.0                   # simulated stand only: largest allowed distance between a recognised and the true target place
MAX_WINDOW_PX = 1024                   # the restoration takes full-resolution windows up to this size
STAMP_FORMAT = 2                       # raised whenever names or formats stored in a work folder change
SCENES = ("edge", "texture", "flat")
MARGIN = 224
SAME_CHART = {"micro_dot": "micro_dot", "micro_dot_x": "micro_dot"}      # told apart by the capture plan, not by the preview
T0 = time.time()


def say(msg):
    print("[%7.1f s] %s" % (time.time() - T0, msg), flush=True)


def place_text(code, r):
    """a test place in words, with the radius the window really has (the corner window is pushed inside the sensor)"""
    if r < 1e-3:
        return "화면 중심"
    if code[:1] in ("v", "h"):
        return "%s 0.%s (반대각의 %.2f)" % ("세로" if code[0] == "v" else "가로", code[1:], r)
    return "반대각의 %.2f" % r


def _sha(*parts):
    import hashlib
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


_PLAIN_REPLACE = os.replace


def _replace(src, dst, **kw):
    """os.replace that waits for a reader.  On Windows a file cannot be replaced while another program has it open, and a file
    of the work folder is open for a moment whenever somebody looks at it: the page that shows the run, a virus scanner, the
    search index.  The move is tried again for about twenty seconds before the fault is passed on."""
    for k in range(60):
        try:
            return _PLAIN_REPLACE(src, dst, **kw)
        except PermissionError:
            if k == 59:
                raise
            time.sleep(min(0.02 * (k + 1), 0.4))


def patient_replace():
    """Windows: every os.replace of this process waits for a reader (the engine writes its pictures and tables with it too)"""
    if os.name == "nt" and os.replace is _PLAIN_REPLACE:
        os.replace = _replace


def _write_text(path, text):
    """written beside the file and moved over it, so a stop in the middle never leaves a cut file"""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    _replace(tmp, path)


def _finite(o):
    """numbers that are not finite become null and numpy scalars plain numbers: every file must be readable by any JSON reader"""
    if isinstance(o, dict):
        return {str(k): _finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_finite(v) for v in o]
    if isinstance(o, (bool, np.bool_)):
        return bool(o)
    if isinstance(o, (int, np.integer)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return float(o) if math.isfinite(float(o)) else None
    if isinstance(o, np.ndarray):
        return _finite(o.tolist())
    return o


def _write_json(path, doc):
    _write_text(path, json.dumps(_finite(doc), indent=1, default=str, ensure_ascii=False, allow_nan=False))


def _save_npz(path, arrays, key=""):
    path = Path(path)
    tmp = path.with_name(path.stem + ".tmp.npz")
    np.savez_compressed(tmp, __key__=np.array(str(key)), **arrays)
    _replace(tmp, path)


def _load_npz(path, key=None):
    """the arrays of a stage's memory; nothing when the file is missing, cut off, or was made from other inputs (key)"""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        with np.load(path, allow_pickle=False) as z:
            d = {k: z[k] for k in z.files}
    except Exception as ex:  # noqa: BLE001
        say("%s is unreadable (%s): that part is done again" % (path.name, type(ex).__name__))
        return {}
    k = str(d.pop("__key__", ""))
    if key is not None and k != str(key):
        say("%s was made from other inputs or settings: that part is done again" % path.name)
        return {}
    return d


#: how the sharpness is restored (the first name is the default): 'edge' = per place the filter that makes a restored edge the same as
#: the target lens's edge, with nothing left a few pixels beside it (engine.restoration.v1.edge_fit): more of the fine detail comes back;
#: fitting the filters takes time, on the graphics card or the processor; 'ramp' = a filter per place of the picture whose noise term
#: rises with frequency between two pair-dependent frequencies, plus a floor on R and G (ripple first, faster; the only way before the
#: choice existed, so a job file without the line restores with 'edge' now)
STRENGTHS = ("edge", "ramp")

#: every name the job file may hold, per block (a misspelled name is refused instead of silently falling back to a default)
JOB_KEYS = {"": ("work", "sensor", "target", "slim", "materials", "charts", "spec", "restore", "compute"),
            "lens": ("design", "materials", "spec", "reference"),
            "spec": ("mtf_lp_mm", "pass_ratio", "goal_ratio", "overshoot_limit_pct", "position_limit_px", "brightness_limit_pct"),
            "restore": ("side_lobe_clamp", "strength"),
            "compute": ("device", "threads", "minutes_per_stage", "learn_seconds", "gpu_fraction")}


def _known_names(where, block, kind):
    """refuse a block of the job file that holds a name the program does not know"""
    if block is None:
        return {}
    if not isinstance(block, dict):
        raise SystemExit("작업 파일의 %s 는 '이름: 값' 묶음이어야 합니다 (양식: templates/my_job/job.yaml)" % (where or "맨 위"))
    bad = [str(k) for k in block if k not in JOB_KEYS[kind]]
    if bad:
        raise SystemExit("작업 파일의 %s 에 모르는 항목이 있습니다: %s (쓸 수 있는 것: %s). 이름을 양식 (templates/my_job/job.yaml) 대로 쓰십시오."
                         % (where or "맨 위", ", ".join(bad), ", ".join(JOB_KEYS[kind])))
    return block


def _decode(raw):
    """text of a file written by any Windows editor: byte order marks, UTF-8, then the Korean code page"""
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if raw.startswith(bom):
            return raw[len(bom):].decode(enc, errors="replace")
    for enc in ("utf-8", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def _load_yaml(path, what):
    """a YAML file of the user (job file, sensor file): a missing file, an unreadable form or a YAML mistake stops with a Korean message"""
    import yaml
    path = Path(path)
    if not path.is_file():
        raise SystemExit("%s 이 없습니다: %s" % (what, path))
    try:
        return yaml.safe_load(_decode(path.read_bytes()))
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = " (%d번째 줄 근처)" % (mark.line + 1) if mark is not None else ""
        raise SystemExit("%s %s 의 형식을 읽지 못했습니다%s. 들여쓰기 (빈칸만, 탭 안 됨) 와 ':' 뒤의 빈칸을 확인하십시오. 선택 줄을 켤 때는 "
                         "'# ' 두 글자 (빈칸 포함) 를 지웁니다." % (what, path, where)) from None


def _given(block, key, default):
    """the value of a name, or the default when the name is missing or left empty"""
    v = block.get(key) if isinstance(block, dict) else None
    return default if v is None else v


def _num(where, v, default=None):
    """a number of the job file: empty = the default; text that is not a number stops with a Korean message"""
    if v is None:
        return default
    if isinstance(v, bool):
        raise SystemExit("작업 파일의 %s 값 %r 은 숫자가 아닙니다" % (where, v))
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise SystemExit("작업 파일의 %s 값 %r 을 숫자로 읽지 못했습니다. 단위나 %% 없이 숫자만 씁니다 (예: 0.90)." % (where, v)) from None
    if not math.isfinite(x):
        raise SystemExit("작업 파일의 %s 값 %r 은 쓸 수 없습니다" % (where, v))
    return x


class Job:
    """the job file: two designs, one sensor, what to judge, how hard to load the computer"""

    def __init__(self, path, device_arg=None):
        """device_arg: the mode given on the command line (--device), which wins over compute.device of the job file"""
        self.path = Path(path).resolve()
        doc = _known_names("", _load_yaml(self.path, "작업 파일") or {}, "")
        for role in ROLES:
            d = doc.get(role)
            if not isinstance(d, dict) or not d.get("design"):
                raise SystemExit("작업 파일에 '%s:' 아래 'design: 설계 파일' 이 있어야 합니다 (양식: templates/my_job/job.yaml)" % role)
            _known_names(role, d, "lens")
        for kind in ("spec", "restore", "compute"):
            _known_names(kind, doc.get(kind), kind)
        base = self.path.parent
        self.work = (base / str(_given(doc, "work", "work"))).resolve()
        if not doc.get("sensor"):
            raise SystemExit("작업 파일에 'sensor: 센서 파일' 이 있어야 합니다 (양식: templates/my_job/sensor.yaml)")
        self.sensor_file = (base / str(doc["sensor"])).resolve()
        self.lenses = {}
        for role in ROLES:
            d = doc[role]
            mats = _given(d, "materials", None)
            mats = _given(doc, "materials", []) if mats is None else mats
            mats = [mats] if isinstance(mats, str) else mats
            if not isinstance(mats, list) or not all(isinstance(m, str) and m for m in mats):
                raise SystemExit("작업 파일의 materials 는 파일이나 폴더 이름 하나, 또는 [a.agf, b.csv] 같은 목록입니다")
            lspec = _given(d, "spec", {})
            if not isinstance(lspec, dict):
                raise SystemExit("작업 파일의 %s.spec 은 '이름: 값' 묶음이어야 합니다" % role)
            ref = _given(d, "reference", None)
            if ref is not None and (not isinstance(ref, str) or not ref.strip()):
                raise SystemExit("작업 파일의 %s.reference 는 설계 프로그램 값 파일 하나의 이름입니다 (예: reference/%s.yaml)" % (role, role))
            self.lenses[role] = {"design": (base / str(d["design"])).resolve(), "materials": [str((base / m).resolve()) for m in mats],
                                 "spec": {k: v for k, v in lspec.items() if v is not None},
                                 "reference": (base / ref).resolve() if ref else None}
        for role in ROLES:
            self._check_lens_spec(role, self.lenses[role]["spec"])
            if self.work / "lenses" in self.lenses[role]["design"].parents:
                raise SystemExit("%s.design 이 작업 폴더의 lenses 폴더 안에 있습니다 (%s). 그 폴더는 프로그램이 쓰고 지우는 곳이니 설계 파일은 다른 곳에 두십시오."
                                 % (role, self.lenses[role]["design"]))
        charts = _given(doc, "charts", list(CHARTS))
        if not isinstance(charts, list) or not charts or not all(isinstance(c, str) and c for c in charts):
            raise SystemExit("작업 파일의 charts 는 [dot_grid, edge_grid, checker_x, micro_dot_x] 같은 목록입니다")
        self.charts = list(charts)
        spec = dict(doc.get("spec") or {})
        if spec.get("mtf_lp_mm") is None:
            raise SystemExit("작업 파일에 'spec:' 아래 'mtf_lp_mm: 판정 주파수 (lp/mm)' 가 있어야 합니다")
        self.spec = {"mtf_lp_mm": _num("spec.mtf_lp_mm", spec["mtf_lp_mm"]), "pass_ratio": _num("spec.pass_ratio", spec.get("pass_ratio"), 0.90),
                     "goal_ratio": _num("spec.goal_ratio", spec.get("goal_ratio"), 0.95),
                     "overshoot_limit_pct": _num("spec.overshoot_limit_pct", spec.get("overshoot_limit_pct"), 1.0),
                     "position_limit_px": _num("spec.position_limit_px", spec.get("position_limit_px")),
                     "brightness_limit_pct": _num("spec.brightness_limit_pct", spec.get("brightness_limit_pct"))}
        for k in ("pass_ratio", "goal_ratio"):
            if not 0.0 < self.spec[k] <= 1.5:
                raise SystemExit("spec.%s 는 0.90 처럼 비율로 씁니다 (90 %% 이면 0.90). 지금 값: %g" % (k, self.spec[k]))
        for k in ("mtf_lp_mm", "overshoot_limit_pct", "position_limit_px", "brightness_limit_pct"):
            if self.spec[k] is not None and not self.spec[k] > 0.0:
                raise SystemExit("spec.%s 는 0 보다 큰 수여야 합니다. 지금 값: %g" % (k, self.spec[k]))
        rest = dict(doc.get("restore") or {})
        clamp = _given(rest, "side_lobe_clamp", True)
        if not isinstance(clamp, bool):
            raise SystemExit("restore.side_lobe_clamp 는 true 또는 false 입니다. 지금 값: %r" % (clamp,))
        strength = _given(rest, "strength", STRENGTHS[0])
        if strength not in STRENGTHS:
            raise SystemExit("restore.strength 는 edge (기본, 복원한 경계가 타겟 렌즈의 경계와 같아지도록 필터를 풂, 더 선명) "
                             "또는 ramp (물결을 먼저 막음, 더 빠름) 입니다. 지금 값: %r" % (strength,))
        self.restore = {"side_lobe_clamp": clamp, "strength": strength}
        comp = dict(doc.get("compute") or {})
        given = _given(comp, "device", "auto")
        device = device_name(given)
        if device is None:
            raise SystemExit("compute.device 는 %s 가운데 하나입니다. 지금 값: %r" % (DEVICE_WORDS, given))
        self.device_from = "작업 파일" if comp.get("device") is not None else "기본값"
        if device_arg is not None:
            device = device_name(device_arg)
            if device is None:
                raise SystemExit("--device 는 %s 가운데 하나입니다. 지금 값: %r" % (DEVICE_WORDS, device_arg))
            self.device_from = "--device"
        threads = _num("compute.threads", comp.get("threads"), 4)
        if threads != int(threads) or threads < 1:
            raise SystemExit("compute.threads 는 1 이상의 정수입니다. 지금 값: %g" % threads)
        self.compute = {"device": device, "threads": int(threads),
                        "minutes_per_stage": _num("compute.minutes_per_stage", comp.get("minutes_per_stage"), 7.0),
                        "learn_seconds": _num("compute.learn_seconds", comp.get("learn_seconds")),
                        "gpu_fraction": _num("compute.gpu_fraction", comp.get("gpu_fraction"))}
        if self.compute["gpu_fraction"] is not None and not 0.05 <= self.compute["gpu_fraction"] <= 1.0:
            raise SystemExit("compute.gpu_fraction 은 0.05 와 1 사이의 수입니다 (그래픽 카드 메모리 가운데 쓸 몫)")
        if self.compute["minutes_per_stage"] < MIN_STAGE_MINUTES:
            raise SystemExit("compute.minutes_per_stage 는 %g 이상이어야 합니다 (그보다 짧으면 단계가 일을 시작하기 전에 시간이 끝납니다)" % MIN_STAGE_MINUTES)

    @staticmethod
    def _check_lens_spec(role, spec):
        """the prior information of a lens given in the job file: only known keys, and a chief-ray table that is usable"""
        known = ("fno_working", "efl_mm", "field_r", "cra_deg_by_field", "cra_max_deg")
        bad = [k for k in spec if k not in known]
        if bad:
            raise SystemExit("%s.spec 에 모르는 항목이 있습니다: %s (쓸 수 있는 것: %s)" % (role, ", ".join(bad), ", ".join(known)))
        if ("field_r" in spec) != ("cra_deg_by_field" in spec):
            raise SystemExit("%s.spec: field_r 과 cra_deg_by_field 는 함께 줍니다 (같은 개수)" % role)
        for k in ("fno_working", "efl_mm", "cra_max_deg"):
            if k in spec:
                _num("%s.spec.%s" % (role, k), spec[k])
        if "field_r" in spec:
            if not all(isinstance(spec[k], list) for k in ("field_r", "cra_deg_by_field")):
                raise SystemExit("%s.spec: field_r 과 cra_deg_by_field 는 [0.0, 0.5, 1.0] 같은 목록입니다" % role)
            r = [_num("%s.spec.field_r" % role, x) for x in spec["field_r"]]
            c = [_num("%s.spec.cra_deg_by_field" % role, x) for x in spec["cra_deg_by_field"]]
            if None in r or None in c:
                raise SystemExit("%s.spec: field_r 과 cra_deg_by_field 에 빈 칸이 있습니다" % role)
            if len(r) != len(c) or len(r) < 2 or any(b <= a for a, b in zip(r, r[1:])) or r[0] < 0.0 or r[-1] > 1.0001:
                raise SystemExit("%s.spec: field_r 은 0 에서 1 사이에서 커지는 값 두 개 이상이고 (센서 반대각에 대한 비), cra_deg_by_field 와 개수가 같아야 합니다" % role)

    def activate(self):
        """must run before any engine module is imported: the engine reads the sensor file and the thread limit when it loads"""
        if not self.sensor_file.exists():
            raise SystemExit("센서 파일이 없습니다: %s" % self.sensor_file)
        try:
            self.sensor_file.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise SystemExit("센서 파일 %s 을 UTF-8 로 저장하십시오 (프로그램의 다른 부분이 UTF-8 로 읽습니다)" % self.sensor_file) from None
        s = _load_yaml(self.sensor_file, "센서 파일") or {}
        if not isinstance(s, dict):
            raise SystemExit("센서 파일 %s 은 '이름: 값' 묶음이어야 합니다" % self.sensor_file)
        missing = [k for k in SENSOR_KEYS if k not in s]
        if missing:
            raise SystemExit("센서 파일 %s 에 %s 항목이 없습니다 (형식은 lensrestore/configs/sensors/example.yaml 참고)" % (self.sensor_file, ", ".join(missing)))
        if (int(s["width_px"]), int(s["height_px"])) != PIXELS:
            raise SystemExit("지금은 %d x %d 화소 센서만 됩니다 (화소 크기는 자유). 렌즈 학습의 일부가 이 화소 수를 가정합니다 "
                             "(README.md 9절, templates/README.md 8절)." % PIXELS)
        patient_replace()                                    # before the engine loads: its file moves wait for a reader too
        os.environ["LENSRESTORE_SENSOR"] = str(self.sensor_file)
        os.environ["PIPE_THREADS"] = str(self.compute["threads"])
        os.environ["LENSRESTORE_STAGE_SECONDS"] = str(60.0 * self.compute["minutes_per_stage"])     # the table build pauses between phases
        os.environ.setdefault("OMP_NUM_THREADS", str(self.compute["threads"]))
        os.environ.setdefault("MKL_NUM_THREADS", str(self.compute["threads"]))
        if self.compute["gpu_fraction"] is not None:
            os.environ["PIPE_GPU_FRACTION"] = str(self.compute["gpu_fraction"])
        else:
            os.environ.setdefault("PIPE_GPU_FRACTION", "1.0")       # no limit of the card's memory unless the job (or the caller) sets one
        self.work.mkdir(parents=True, exist_ok=True)
        self._one_set_of_inputs()
        return self

    def _one_set_of_inputs(self):
        """A work folder keeps the results of one sensor, one chart list and one pair of designs.  When an input has changed and
        results built from the old one are there, the stage stops (tables, pictures and learned descriptions of different lenses
        must never mix).  As long as nothing was built from an input it may be corrected freely.  Spec and options are not inputs
        in this sense: the stages that depend on them keep their own keys."""
        import hashlib

        def h(q):
            q = Path(q)
            if q.is_dir():                               # a catalog folder: the contents of its catalog and table files
                hh = hashlib.sha1()
                for f in sorted(x for x in q.iterdir() if x.is_file() and x.suffix.lower() in (".agf", ".csv")):
                    hh.update(f.name.encode("utf-8"))
                    hh.update(f.read_bytes())
                return hh.hexdigest()[:16]
            return hashlib.sha1(q.read_bytes()).hexdigest()[:16] if q.exists() else None
        now = {"format": STAMP_FORMAT, "sensor": h(self.sensor_file), "charts": list(self.charts)}
        for r in ROLES:
            now[r] = [h(self.lenses[r]["design"])] + [h(m) for m in self.lenses[r]["materials"]]
        f = self.work / "job_inputs.json"
        old = {}
        if f.exists():
            try:
                old = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                old = {}
        def has(*names):                                 # something was built: a file, not an empty folder left by a clean-up
            for n in names:
                q = self.work / n
                if q.is_file() or (q.is_dir() and any(x.is_file() for x in q.rglob("*"))):
                    return True
            return False
        built = {r: has("tables/" + r, "units/" + r, "captures/" + r + "__nominal", "learn/" + r, "scenes/" + r + ".npz") for r in ROLES}
        built["sensor"] = built["format"] = has("tables", "units", "captures", "learn", "scenes", "restore")
        built["charts"] = has("captures", "learn")
        if not old and built["format"]:
            old = {"format": 0}                          # results without a record of their inputs: made by another version
        known = lambda k: now[k] is not None and not (k in ROLES and now[k][0] is None)  # noqa: E731  (a file that is not there says nothing)
        diff = [k for k in now if known(k) and k in old and old[k] != now[k] and built[k]]
        if diff:
            names = {"format": "프로그램 판 (작업 폴더 형식)", "sensor": "센서", "charts": "차트 목록", "target": "기준 렌즈의 설계나 재질 파일",
                     "slim": "얇은 렌즈의 설계나 재질 파일"}
            one = [k for k in diff if k in ROLES]
            how = ("`python -m lensrestore clean <작업 파일> --lens %s` 로 그 렌즈의 결과만 지우거나, " % one[0]) if len(diff) == 1 and one else ""
            if diff == ["charts"]:
                how = "`python -m lensrestore clean <작업 파일>` 로 촬영과 학습만 지우거나 (렌즈 표는 남습니다), "
            raise SystemExit("이 작업 폴더 (%s) 에는 다른 입력으로 만든 결과가 있습니다 (바뀐 것: %s). 결과가 섞이지 않게 멈춥니다.\n"
                             "%s작업 파일의 work 를 새 폴더로 바꾸거나, `python -m lensrestore clean <작업 파일> --all` 로 비운 뒤 다시 하십시오."
                             % (self.work, ", ".join(names[k] for k in diff), how))
        for r in ROLES:                                  # corrected before anything was built from it: the design stage must read it again
            stale = known(r) and r in old and old[r] != now[r]
            if (stale or (known("sensor") and "sensor" in old and old["sensor"] != now["sensor"])) and (self.work / "lenses").exists():
                for q in (self.work / "lenses").glob(r + ".*"):
                    q.unlink()
        keep = dict(old)                                 # an input that cannot be read now keeps its record
        keep.update({k: v for k, v in now.items() if known(k)})
        if keep != old:
            _write_json(f, keep)

    def lens_file(self, role):
        return self.work / "lenses" / (role + ".yaml")

    def reference_file(self, role):
        """the design program's values for a lens (compared in the design stage): the file the job names under the lens
        (reference: ...), else reference/<role>.yaml (.yml, .json) beside the job file; None when there is none"""
        given = self.lenses[role].get("reference")
        if given is not None:
            if not given.is_file():
                raise SystemExit("작업 파일의 %s.reference 에 적은 설계 프로그램 값 파일이 없습니다: %s" % (role, given))
            return given
        found = self.reference_found(role)
        return found[0] if found else None

    def reference_found(self, role):
        """the values files beside the job file (reference/<role>.yaml, .yml, .json) that exist, in the order they are looked for"""
        return [q for q in (self.path.parent / "reference" / (role + ext) for ext in (".yaml", ".yml", ".json")) if q.is_file()]

    def shown(self, path):
        """a file of the job as the user knows it: relative to the folder of the job file when it is inside"""
        try:
            return Path(path).resolve().relative_to(self.path.parent).as_posix()
        except ValueError:
            return str(path)

    def unit_dir(self, role):
        return self.work / "captures" / (role + "__nominal")

    def time_left(self):
        return self.compute["minutes_per_stage"] * 60.0 - (time.time() - T0)


def _sensor():
    from lensrestore.engine.optrender.sensor import load_sensor_config
    return load_sensor_config()


def _fast_tables():
    """the three small chief-ray scans of the table build run on the processor even when the big ray bundles use the graphics card
    (a few hundred rays through thousands of tiny operations are several times slower there)"""
    from lensrestore.engine.optrender import tables as TB
    from lensrestore.engine.optrender.lens import Tracer
    if getattr(TB, "_chief_cpu_twin", False):
        return
    twins = []

    def cpu(tr):
        if tr.device.type == "cpu":
            return tr
        for a, b in twins:
            if a is tr:
                return b
        twin = Tracer(tr.pres, tr.wavelengths_um, stop_radius_mm=tr.r_stop, device="cpu", dtype=tr.dtype, newton_iters=tr.newton_iters)
        twins.append((tr, twin))
        del twins[:-4]
        return twin

    def wrap(fn):
        return lambda tr, *a, **kw: fn(cpu(tr), *a, **kw)
    for n in ("corner_angle", "chief_fail_angle", "chief_table"):
        setattr(TB, n, wrap(getattr(TB, n)))
    TB._chief_cpu_twin = True


def _tables(job, role):
    from lensrestore.engine.data import capture as cap
    from lensrestore.engine.optrender.units import make_unit
    cc = cap.load_capture_config()
    F = float(cc["focus_range_um"])
    unit = make_unit(job.lens_file(role), None, out_root=job.work / "units", device="cpu")
    _fast_tables()
    return cap.load_or_build_focus_tables(unit, F, device=job.compute["device"], path=cap.focus_tables_path(unit, F, job.work / "tables"),
                                          storage=str(cc.get("table_storage", "float32")), psf_half_max=int(cc.get("psf_half_max", 240)))


# ------------------------------------------------------------------------------------------------------------------ design
def stage_design(job, role=None, reference_stops=True):
    """design file -> the lens file of the ray tracer (<work>/lenses/<role>.yaml) and a check sheet to compare with the design program.
    reference_stops: a values file of the design program that cannot be read stops the stage; False when the table step
    reads the design again (the sheet then says so and the step goes on)"""
    import yaml
    from lensrestore import design as D
    from lensrestore.design import check as CK, export as EX
    from lensrestore.design.metrics import SheetOptions
    from lensrestore.design.model import DesignError, MissingMaterialError, attach_notes, reading_hint
    from lensrestore.design.trace import OpticalModel
    sensor = yaml.safe_load(job.sensor_file.read_text(encoding="utf-8"))
    block = {"width_px": int(sensor["width_px"]), "height_px": int(sensor["height_px"]), "pixel_pitch_um": float(sensor["pixel_pitch_um"]),
             "cfa": sensor.get("cfa", "RGGB"), "read_noise": 0.0, "shot_noise_gain": 0.0}
    nyq = 500.0 / float(sensor["pixel_pitch_um"])
    freqs = sorted({f for f in (job.spec["mtf_lp_mm"], 2 * job.spec["mtf_lp_mm"], round(nyq / 2.0)) if 0 < f < nyq})
    out = job.work / "lenses"
    out.mkdir(parents=True, exist_ok=True)
    rc = 0
    for r in ([role] if role else ROLES):
        src = job.lenses[r]["design"]
        if not src.exists():
            raise SystemExit("design file not found: %s" % src)
        as_is = src.suffix.lower() in (".yaml", ".yml")
        mats = job.lenses[r]["materials"]
        csv = [m for m in mats if str(m).lower().endswith(".csv")]          # a table: material name, wavelength (um), refractive index
        if len(csv) > 1:
            raise SystemExit("materials: 굴절률 표 (.csv) 는 하나만 줄 수 있습니다")
        cats = [m for m in mats if m not in csv]
        ref_file, reference, ref_error = None, None, None   # the design program's values: a broken file stops before the design is read
        try:
            ref_file = job.reference_file(r)
            if ref_file is not None:
                reference = CK.load_reference(ref_file)
        except (DesignError, OSError, SystemExit) as e:
            ref_error = str(e)
        if ref_error is not None and reference_stops:
            for stale in (out / (r + ".sheet.json"), out / (r + ".sheet.txt")):
                if stale.is_file():                           # the comparison of an earlier reading must not stay on the page
                    stale.unlink()
            raise SystemExit("멈춤 (%s 렌즈의 설계 프로그램 값 파일%s): %s"
                             % (r, "" if ref_file is None else " " + job.shown(ref_file), ref_error))
        des = None
        try:
            des = EX.read_renderer_yaml(src) if as_is else D.read_design(src, materials=cats or None, glass_csv=csv[0] if csv else None)
            model = OpticalModel(des)
            sheet = D.compute_sheet(des, SheetOptions(freqs=freqs), model)
            from lensrestore.design.metrics import mark_sensor
            mark_sensor(sheet, block["width_px"], block["height_px"], block["pixel_pitch_um"])   # fields beyond the corner
        except MissingMaterialError as e:
            raise SystemExit("멈춤 (%s 렌즈 설계 파일 %s): %s\n기본 유리 목록에 없는 재질 이름이 있는 설계는 작업 파일의 materials 에 그 카탈로그 (.agf) 나 "
                             "굴절률 표 (.csv) 를 적어야 합니다 (Zemax 파일에 굴절률과 아베수가 함께 적혀 있어도). templates/README.md 3절." % (r, src.name, e)) from None
        except DesignError as e:
            if des is not None:                               # stopped after the file was read: its reading record goes along
                attach_notes(e, des.notes)
            raise SystemExit("\n".join(["멈춤 (%s 렌즈 설계 파일 %s): %s" % (r, src.name, e)] + reading_hint(e))) from None
        cmp, said = compare_with_reference(job, r, des, model, ref_file, reference, ref_error)
        lines = (CK.format_sheet(sheet, said["sheet_lines"]) + (CK.format_comparison(cmp) if cmp and (cmp["items"] or cmp.get("not_compared")) else [])
                 + CK.format_notes(des))
        extra = {"lens_reading": LENS_READING, "reference_check": {k: v for k, v in said.items() if k != "sheet_lines"}}
        if cmp is not None:
            extra["reference_comparison"] = cmp
        _write_text(out / (r + ".sheet.json"), json.dumps(CK._clean(dict(sheet, **extra)), indent=1, ensure_ascii=False))
        _write_text(out / (r + ".sheet.txt"), "\n".join(lines) + "\n")
        fo = sheet.get("first_order", {})
        say("%s: %s read (%d surfaces); sheet in %s" % (r, src.name, len(des.surfaces), out / (r + ".sheet.txt")))
        for k in ("efl_mm", "fno_working", "fno_paraxial", "lens_track_mm", "total_track_mm"):
            if fo.get(k) is not None:
                say("   %s = %s" % (k, _r(fo[k], 6)))
        for t in des.notes.of("warning"):                     # e.g. a glass taken from another maker's list
            say("%s: 주의: %s" % (r, t))
        # does the lens, as it was read, behave like a finished design?  (the reading record is in the sheet file)
        check = CK.format_reading_check(sheet, records="확인표 %s.sheet.txt 의 [읽기 기록]" % r)
        say("%s: %s" % (r, check[0]))
        for line in check[1:]:
            say("   " + line.strip())
        say("%s: %s" % (r, said["lines"][0]))             # agreement with the design program's own numbers (never stops the run)
        for line in said["lines"][1:]:
            say("   " + line.strip())
        fit = EX.renderer_fit_report(des)
        _write_text(out / (r + ".fit.json"), json.dumps(fit, indent=1, default=str, ensure_ascii=False))
        if not fit["fits"]:
            say("%s: this design cannot be traced by the picture renderer yet (its check sheet is written):" % r)
            for line in fit["blocking"]:
                say("   - %s" % line)
            stale = job.lens_file(r)                          # a lens file of an earlier reading must not be used for this design
            if stale.exists() and stale.resolve() != Path(src).resolve():
                stale.unlink()
            rc = 1
            continue
        for line in fit["flags"]:
            say("%s: %s" % (r, line))
        tmp = job.lens_file(r).with_name(r + ".tmp.yaml")     # written beside the file and moved over it
        if as_is and not EX.engine_ready(yaml.safe_load(src.read_text(encoding="utf-8")), des):
            # e.g. a hand-written lens file with the stop inside: the picture engine starts its rays on a plane in
            # front of the lens and wants the size of the stop surface, so the lens is written in that form
            say("%s: 이 렌즈 파일은 조리개가 맨 앞이 아닌데 영상 계산용 형식 (맨 앞의 출발 평면, aperture 의 stop_diameter_mm) 이 아니어서, "
                "읽은 렌즈를 그 형식으로 다시 써서 씁니다 (확인표와 같은 렌즈입니다)." % r)
            as_is = False
        if as_is:
            shutil.copyfile(src, tmp)                         # already a lens file of this program: used unchanged
        else:
            EX.write_renderer_yaml(des, tmp, sensor=block, name=r)
        _replace(tmp, job.lens_file(r))
    return rc


def compare_with_reference(job, role, des, model, ref_file, reference, ref_error=None):
    """The design program's values of a lens against the values computed from the design file as it was read: the
    comparison (or None) and what is said about it: 'state' (none = no file, empty = no values written, agrees,
    differs = values out of tolerance or field rows not compared, failed = nothing could be compared), 'lines' for the
    screen and 'sheet_lines' for the head of the check sheet.  A difference never stops the run: the design program may
    have computed a value in another way (paraxial or real F-number, wavelengths, focus), so the person decides.
    ref_error: why the values file could not be read (when the table step reads the design again and goes on)."""
    from lensrestore.design import check as CK
    from lensrestore.design.model import DesignError
    shown = None if ref_file is None else job.shown(ref_file)
    if ref_error is not None:
        line = "[설계 프로그램 값] 값 파일을 읽지 못해 비교하지 않았습니다%s: %s" % ("" if shown is None else " (%s)" % shown, ref_error)
        return None, {"state": "failed", "file": shown, "lines": [line], "sheet_lines": [line]}
    if ref_file is None:
        line = ("[설계 프로그램 값] 비교하지 않았습니다: 작업 파일 옆 reference 폴더에 %s.yaml 이 없습니다. 설계 프로그램 (CODE V, Zemax) 이 "
                "계산한 값을 그 파일에 적어 두면 설계 단계마다 비교합니다 (양식: 프로그램 폴더의 templates/my_job/reference/%s.yaml)."
                % (role, role))
        return None, {"state": "none", "file": None, "lines": [line], "sheet_lines": [line]}
    try:
        cmp = CK.compare(des, reference, model=model)
    except Exception as e:  # noqa: BLE001  (e.g. a trace that stops for the whole lens: the sheet is written all the same)
        why = str(e) if isinstance(e, DesignError) else "%s: %s" % (type(e).__name__, e)
        line = "[설계 프로그램 값] %s 와 비교하지 못했습니다: %s" % (shown, why)
        return None, {"state": "failed", "file": shown, "lines": [line], "sheet_lines": [line]}
    bad = [i for i in cmp["items"] if not i["ok"]]
    missed = cmp.get("not_compared") or []
    state = ("failed" if missed else "empty") if not cmp["items"] else ("differs" if bad or missed else "agrees")
    said = {"state": state, "file": shown, "n": len(cmp["items"]), "n_off": len(bad), "n_missed": len(missed),
            "lines": CK.format_comparison_summary(cmp, shown, "확인표 %s.sheet.txt 의 [설계 프로그램 값과 비교]" % role),
            "sheet_lines": CK.format_comparison_summary(cmp, shown)}
    others = [q for q in job.reference_found(role) if q != ref_file] if job.lenses[role].get("reference") is None else []
    if others:                                            # e.g. the template's blank .yaml beside the .json that was filled
        note = ("  reference 폴더에 %s 도 있지만 %s 만 읽었습니다. 다른 파일을 쓰려면 작업 파일의 %s 아래에 reference: 로 적으십시오."
                % (", ".join(q.name for q in others), ref_file.name, role))
        said["lines"].append(note)
        said["sheet_lines"].append(note)
    return cmp, said


def _r(v, n=4):
    try:
        return ("%." + str(n) + "g") % float(v)
    except (TypeError, ValueError):
        return "-"


# ----------------------------------------------------------------------------------------------------------------- prepare
#: the two ray tracers of this program (design check, picture engine) follow the marginal ray of the same lens file
#: each on its own: their F-numbers may differ by this share (the wavelengths differ a little), not by more
SAME_LENS_FNO = 0.03
#: a sheet that has only the paraxial F-number (the design check lost its own marginal ray): the real F-number of the
#: engine differs from it by the aberration of the pupil (several per cent for a fast lens), so only more than this stops
SAME_LENS_FNO_PARAXIAL = 0.15
#: how this program reads a design file into a lens file and its check sheet (raised when that changes): a lens file
#: and sheet written by another version are read again before tables are built for them
LENS_READING = 3
REREAD_FAILED = "멈춤 (%s 렌즈): 설계 파일을 다시 읽었지만 영상 계산용 렌즈 파일을 만들지 못했습니다. 위의 design 단계 알림을 보십시오."


def same_lens_check(job, role, engine_fno=None):
    """Before the lens tables are built (minutes to an hour): does the picture engine trace the lens of the check
    sheet?  Looked at: the working F-number of the marginal ray of the axial beam, which the design check and the
    engine find independently in the same lens file (within SAME_LENS_FNO; a sheet with only the paraxial F-number:
    within SAME_LENS_FNO_PARAXIAL).  A lens file without a sheet beside it is not compared.  Returns the F-number of
    the engine; stops with the two numbers when they differ, and when the engine cannot follow the marginal ray or
    does not take the lens file."""
    sheet = job.work / "lenses" / (role + ".sheet.json")
    try:
        fo = json.loads(sheet.read_text(encoding="utf-8")).get("first_order", {})
    except (OSError, ValueError, AttributeError):
        fo = {}
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v) and v > 0
    if engine_fno is None:
        from lensrestore.engine.data import chart_zoo as CZ
        try:
            engine_fno = float(CZ.nominal_working_fno(job.lens_file(role))["fno_working"])
        except (NotImplementedError, ValueError) as ex:   # the engine does not take this lens file (before RuntimeError: a kind of it)
            raise SystemExit("멈춤 (%s 렌즈, 표를 만들기 전 확인): 영상 계산이 이 렌즈 파일을 받지 않습니다 (%s). 설계 파일이 아니라 이 "
                             "프로그램의 한계입니다. 확인표 %s.sheet.txt 와 이 줄을 프로그램을 만든 쪽에 알려 주십시오." % (role, ex, role)) from None
        except RuntimeError:                              # the engine cannot trace the marginal ray at all
            engine_fno = float("nan")
    real = float(fo["fno_working"]) if num(fo.get("fno_working")) else None
    paraxial = next((float(fo[k]) for k in ("fno_paraxial_working", "fno_paraxial") if num(fo.get(k))), None)
    if real is None and paraxial is None:
        if num(engine_fno):
            return engine_fno
        raise SystemExit("멈춤 (%s 렌즈, 표를 만들기 전 확인): 영상 계산이 화면 중심의 가장자리 광선을 따라가지 못해 F수를 정하지 못했습니다. "
                         "이대로는 표를 만들 수 없어 여기서 멈춥니다 (이 프로그램의 한계). 확인표 %s.sheet.txt 와 이 줄을 프로그램을 만든 쪽에 "
                         "알려 주십시오." % (role, role))
    said, limit = (real, SAME_LENS_FNO) if real is not None else (paraxial, SAME_LENS_FNO_PARAXIAL)
    if not num(engine_fno) or abs(engine_fno / said - 1.0) > limit:
        sheet_text = ("F수 (%.4g%s)" % (real, "" if paraxial is None else ", 근축 %.4g" % paraxial) if real is not None
                      else "근축 F수 (%.4g; 확인표에 실제 광선의 F수가 없어 %d %% 까지는 봐줍니다)" % (paraxial, round(100 * limit)))
        raise SystemExit(
            "멈춤 (%s 렌즈, 표를 만들기 전 확인): 영상 계산이 따라간 화면 중심 가장자리 광선의 F수 (%s) 가 설계 확인표의 %s 와 "
            "다릅니다. 두 값은 같은 렌즈 파일을 이 프로그램의 두 계산이 따로 따라간 것이라 같아야 합니다. 이대로 표를 만들면 설계와 다른 "
            "렌즈를 오래 계산하게 되므로 여기서 멈춥니다. 설계 파일이 아니라 이 프로그램이 이 렌즈의 가장자리 광선을 잘못 따라간 것입니다 "
            "(프로그램의 한계). 확인표 %s.sheet.txt 의 [판독 점검] 줄과 조리개 반지름 줄, 그리고 이 줄을 프로그램을 만든 쪽에 알려 주십시오."
            % (role, ("%.4g" % engine_fno) if num(engine_fno) else "계산 못 함", sheet_text, role))
    return engine_fno


def sheet_reading(job, role):
    """LENS_READING as written on the check sheet of the lens (0: written by an earlier version), None without a sheet"""
    try:
        d = json.loads((job.work / "lenses" / (role + ".sheet.json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d.get("lens_reading", 0) if isinstance(d, dict) else 0


def _read_again(job, role):
    """the design stage once more for the table step: a values file of the design program that cannot be read is said on
    the sheet instead of stopping the step"""
    return stage_design(job, role, reference_stops=False)


def lens_of_the_sheet(job, role, check=None, read=None, reading="look"):
    """same_lens_check for a lens file that may have been left by another version of this program: a lens file whose
    sheet another version wrote (``reading``: sheet_reading(), looked up by default) is read again first; when sheet
    and engine do not agree, the design file is read once more (lens file and sheet are written again), and only a
    difference that stays stops the step.  check, read: same_lens_check and stage_design (for the tests)."""
    check, read = check or same_lens_check, read or _read_again
    if reading == "look":
        reading = sheet_reading(job, role)
    if reading is not None and reading != LENS_READING:
        say("%s: 렌즈 파일과 확인표를 이 프로그램의 다른 판이 만들어, 설계 파일을 다시 읽습니다" % role)
        if read(job, role) != 0:
            raise SystemExit(REREAD_FAILED % role)
        return check(job, role)
    try:
        return check(job, role)
    except SystemExit:
        say("%s: 확인표의 F수와 영상 계산의 F수가 달라, 설계 파일을 다시 읽고 한 번 더 확인합니다 (렌즈 파일과 확인표가 이 프로그램의 "
            "다른 판에서 만들어졌을 수 있습니다)" % role)
        if read(job, role) != 0:
            raise SystemExit(REREAD_FAILED % role) from None
        return check(job, role)


def stage_prepare(job, role):
    from lensrestore.engine.optrender.lens import Prescription
    if not job.lens_file(role).exists():
        raise SystemExit("run the 'design' stage first: %s is missing" % job.lens_file(role))
    engine_fno = lens_of_the_sheet(job, role)
    tb = _tables(job, role)
    sensor = _sensor()
    pres = Prescription.from_yaml(job.lens_file(role))
    arr, meta = tb.arrays, tb.meta
    g = int(meta["spectral"]["ref_index"][1])
    h = np.asarray(arr["chief_h"], float)[g] / float(meta["rho_max_mm"])
    cra = np.degrees(np.arctan2(np.asarray(arr["chief_M"], float)[g], np.asarray(arr["chief_N"], float)[g]))
    ok = np.r_[True, np.diff(h) > 0]
    n = int(np.argmin(ok)) if not ok.all() else len(h)
    par = pres.paraxial(float(pres.primary_um)) if hasattr(pres, "primary_um") else pres.paraxial(0.55)
    spec = {"fno_working": float(engine_fno), "efl_mm": float(par["efl_mm"]), "pixel_pitch_um": float(sensor["pixel_pitch_um"]),
            "field_r": list(SPEC_FIELDS), "cra_deg_by_field": [float(np.interp(r, h[:n], cra[:n])) for r in SPEC_FIELDS],
            "cra_max_deg": float(np.interp(1.0, h[:n], cra[:n]))}
    given = dict(job.lenses[role]["spec"])               # checked when the job was read (Job._check_lens_spec)
    spec.update(given)
    hint = {"design": role, "tier": 2, "spec": spec, "noise": False,
            "spec_note": "design values computed from the lens file" + ("; given in the job file: %s" % sorted(given) if given else "")}
    _write_json(job.work / "lenses" / (role + ".hint.json"), hint)
    say("%s: tables ready; F/%.3f, focal length %.3f mm, chief-ray angle at the sensor corner %.1f deg" % (role, spec["fno_working"], spec["efl_mm"], spec["cra_max_deg"]))
    return 0


# ---------------------------------------------------------------------------------------------------------- charts, windows
def _window_plan(phase, detect_file):
    """the capture code places the windows from the true chart position; here they are placed where the recognition found the targets"""
    from lensrestore.engine.data import capture as cap
    orig = cap.plan_windows

    def plan_windows(renderer, layout, framing, cfg, unit_hash, framing_actual=None):
        if phase == "preview":
            return []
        plan = orig(renderer, layout, framing, dict(cfg, window_jitter_px=0), unit_hash, framing_actual=framing_actual)
        det = json.loads(Path(detect_file).read_text(encoding="utf-8"))["charts"][layout["chart_id"]]["rois"]
        W, H = int(renderer.cfg["width_px"]), int(renderer.cfg["height_px"])
        cx, cy, rho = (W - 1) / 2.0, (H - 1) / 2.0, 0.5 * math.hypot(W, H)
        out, off = [], 0.0
        for p in plan:
            d = det[p["roi_id"]]
            n = int(p["window_size_px"])
            box = [int(v) for v in d["window_box"]]
            wc = [box[0] + (n - 1) / 2.0, box[1] + (n - 1) / 2.0]
            tb, t = p["_truth"]["target_box_px"], p["_truth"]["center_px_G_infocus"]
            margin = min(tb[0] - (box[0] - 0.5), tb[1] - (box[1] - 0.5), (box[2] - 0.5) - tb[2], (box[3] - 0.5) - tb[3])
            q = dict(p, window_box=box, window_center_px=wc, window_r=float(math.hypot(wc[0] - cx, wc[1] - cy) / rho),
                     window_azimuth_deg=float(math.degrees(math.atan2(wc[1] - cy, wc[0] - cx))), window_shifted_px=list(d.get("shifted_px", [0, 0])))
            q["_truth"] = dict(p["_truth"], target_window_margin_px=float(margin), jitter_px=[0, 0],
                               finder_error_px=[float(d["center_px"][0] - t[0]), float(d["center_px"][1] - t[1])], window_source="automatic chart recognition")
            if not d.get("off_sensor"):
                off = max(off, math.hypot(d["center_px"][0] - t[0], d["center_px"][1] - t[1]))
            out.append(q)
        if off > FINDER_TOL_PX:
            # a check of the simulated stand itself (the true places are known there; they are not given to the learning): a
            # recognition that is a whole pitch off would silently teach the lens description from wrongly numbered targets
            raise SystemExit("차트 %s: 자동 인식이 찾은 표적 자리가 실제 자리에서 %.0f 화소 벗어났습니다 (한 칸 밀려 읽은 것으로 보입니다). "
                             "find 단계의 확인 그림을 보십시오. 차트 가장자리나 표식이 화면 안에 들어와야 합니다." % (layout["chart_id"], off))
        return out
    cap.plan_windows = plan_windows


def _shoot(job, role, phase):
    from lensrestore.engine.data import capture as cap
    if not job.lens_file(role).exists():
        raise SystemExit("run the 'design' stage first: %s is missing" % job.lens_file(role))
    det = job.unit_dir(role) / "detect.json"
    if phase == "windows" and not det.exists():
        raise SystemExit("run the 'find' stage first: %s is missing" % det)
    _window_plan(phase, det)
    _fast_tables()
    if phase == "preview":
        PG.mark(0, len(job.charts), "차트를 찍을 준비를 하는 중 (광선추적 표를 읽음)")
    cap.unit_disk_mb = lambda *args, **kw: {}              # the disk report of the capture code looks the lens up by name in a fixed folder
    rep = cap.run_unit_captures(str(job.lens_file(role)), None, list(job.charts), cfg=cap.load_capture_config(), device=job.compute["device"],
                                root=job.work / "captures", tables_root=job.work / "tables", units_root=job.work / "units",
                                max_seconds=job.time_left(), tables_policy="keep")
    st = {k: v["status"] for k, v in rep["charts"].items()}
    done = rep["complete"]
    if phase == "preview":                                 # no windows are shot in this phase: done when every chart has its two previews
        b = int((_sensor().get("test_mode") or {}).get("preview_bin", 4))
        done = all((job.unit_dir(role) / c / s / ("preview_bin%d.npy" % b)).exists() for c in job.charts for s in ("infocus", "flat"))
    say("%s %s: %s %s" % (role, phase, "complete" if done else "not finished yet", st))
    return 0 if done else 3


def stage_charts(job, role):
    return _shoot(job, role, "preview")


def stage_windows(job, role):
    return _shoot(job, role, "windows")


# -------------------------------------------------------------------------------------------------------------------- find
def chart_layouts(job):
    """layout files of every known chart for the sensor of the job (built from the chart definitions)"""
    from lensrestore.chartfind import core as CF
    from lensrestore.engine.data import chart_zoo as CZ
    d = job.work / "charts"
    if not list(d.glob("*.json")):                       # the sensor of a work folder never changes (Job._one_set_of_inputs)
        CZ.write_layouts(d)
    return CF.load_layouts(sorted(d.glob("*.json")))


def stage_find(job, role):
    from lensrestore.chartfind import core as CF, report as RP
    sensor = _sensor()
    W, H = int(sensor["width_px"]), int(sensor["height_px"])
    b = int((sensor.get("test_mode") or {}).get("preview_bin", 4))
    ud = job.unit_dir(role)
    lays = [lay for lay in chart_layouts(job) if lay.chart_id in set(job.charts)]       # only the charts this job shoots can be on a picture
    shots, layouts = {}, {}
    for sub in sorted(p for p in ud.iterdir() if (p / "manifest.json").exists()):
        img = np.load(sub / "infocus" / ("preview_bin%d.npy" % b))
        fl = sub / "flat" / ("preview_bin%d.npy" % b)
        shots[sub.name] = (img, np.load(fl) if fl.exists() else None)
        layouts[sub.name] = json.loads((sub / "layout.json").read_text(encoding="utf-8"))
    PG.mark(0, max(len(shots), 1), "차트 %d장에서 표적을 찾는 중" % len(shots))
    res = CF.find_session(shots, lays)
    out = {"made": time.strftime("%Y-%m-%d %H:%M:%S"), "lens": role, "method": "automatic chart recognition on the previews, no placement given", "charts": {}}
    bad, attention = 0, []
    odir = job.work / "find" / role
    odir.mkdir(parents=True, exist_ok=True)
    for name, r in res.items():
        RP.save(r, odir / name, image=shots[name][0], native_scale=float(b))
        say(RP.summary_line(name, r))
        if (r.get("quality") or {}).get("ambiguous_repeat"):
            attention.append({"lens": role, "chart": name, "what": "되풀이 무늬 차트의 자리를 한 칸 단위로 확정하지 못했습니다 (차트 가장자리나 표식이 화면에 안 보임). "
                                                                 "화면 중심에 가까운 자리를 골랐습니다"})
            say("   !! %s" % attention[-1]["what"])
        if r.get("chart_id") is None or SAME_CHART.get(r["chart_id"], r["chart_id"]) != SAME_CHART.get(name, name):
            bad += 1
            say("   !! the capture plan says this picture is %s" % name)
            continue
        rois = {}
        for roi in layouts[name].get("rois", []):
            p = CF.locate(r, [roi["center"]])[0]
            c = [b * float(p[0]) + (b - 1) / 2.0, b * float(p[1]) + (b - 1) / 2.0]
            n = int(roi["window_px"])
            x0, y0 = int(round(c[0] - n / 2.0 + 0.5)), int(round(c[1] - n / 2.0 + 0.5))
            x0c, y0c = min(max(x0, 0), W - n), min(max(y0, 0), H - n)
            rois[roi["roi_id"]] = {"center_px": c, "window_px": n, "window_box": [x0c, y0c, x0c + n, y0c + n], "shifted_px": [x0c - x0, y0c - y0],
                                   "off_sensor": bool(c[0] < -0.5 or c[1] < -0.5 or c[0] > W - 0.5 or c[1] > H - 0.5)}
        out["charts"][name] = {"rois": rois, "fit": r["model"], "found_chart": r["chart_id"], "score": r["score"], "quality": r["quality"]}
    _write_json(ud / "detect.json", out)
    _write_json(odir / "attention.json", attention)
    say("%s: %d charts recognised%s; overlays in %s" % (role, len(out["charts"]), "" if not bad else " (%d NOT recognised)" % bad, odir))
    return 1 if bad else 0


# ------------------------------------------------------------------------------------------------------------------- learn
def stage_learn(job, role):
    from lensrestore.engine.core.manifest import limit_threads
    limit_threads()
    from lensrestore.engine.estimation.run import estimate_from_captures
    ud = job.unit_dir(role)
    dirs = sorted(str(p.parent) for p in ud.glob("*/manifest.json"))
    hint = json.loads((job.work / "lenses" / (role + ".hint.json")).read_text(encoding="utf-8"))
    hint["spec"].update(job.lenses[role]["spec"])        # a value changed in the job file since 'prepare' counts from here on
    import warnings
    warnings.filterwarnings("once", message="fine PSF undersampled")       # one line is enough (expected with small pixels)
    out = job.work / "learn" / role
    out.mkdir(parents=True, exist_ok=True)
    budget = job.time_left() - 45.0                      # the stage's own time, less what loading and writing take
    if job.compute["learn_seconds"] is not None:
        budget = min(budget, job.compute["learn_seconds"])
    conf = {"model": "v4", "tier": 2, "cache_dir": str(out / "cache"), "time_budget_s": float(max(budget, 60.0)), "psf_infocus_extra": "off"}
    st, diag = estimate_from_captures(dirs, design_hint=hint, config=conf)
    _write_text(out / "diagnostics.json", json.dumps(diag, default=str, indent=1))
    if st is not None:
        st.save(out / "state.tmp.json")                  # written beside the file and moved over it
        _replace(out / "state.tmp.json", out / "state.json")
        try:                                                # the lens performance sheet read from the learned description
            from lensrestore import performance as PF
            sensor = _sensor()
            nyq = 500.0 / float(sensor["pixel_pitch_um"])
            freqs = sorted({f for f in (job.spec["mtf_lp_mm"], 2 * job.spec["mtf_lp_mm"]) if 0 < f < nyq})
            sheet = PF.learned_sheet(st, freqs)
            sheet["lens"] = role
            _write_json(out / "performance.json", sheet)
            _write_text(out / "performance.md", PF.sheet_markdown(sheet))
            ds = job.work / "lenses" / (role + ".sheet.json")              # the design sheet of the 'design' stage, when it is there
            if ds.exists():
                cmp = PF.compare(st, json.loads(ds.read_text(encoding="utf-8")), freqs)
                if cmp:
                    _write_json(out / "compare.json", cmp)
                    _write_text(out / "compare.md", PF.compare_markdown(cmp))
            say("%s: learned focal length %.4f mm; performance sheet in %s, design against learned in compare.md" % (role, sheet["focal_length_mm"], out / "performance.md"))
        except Exception as ex:  # noqa: BLE001
            say("%s: the performance sheet could not be written (%s: %s)" % (role, type(ex).__name__, ex))
    status = str(diag.get("status"))
    say("%s: learning status %s%s" % (role, status, "" if not diag.get("failures") else "; not learned: %s" % diag.get("failures")))
    return 0 if status == "ok" else (3 if status.startswith("partial") else 1)


# ------------------------------------------------------------------------------------------------------------------ scenes
def views_of(sensor, only=VIEWS, margin=MARGIN, size=256):
    """test windows (with a margin for the restoration, clipped to the sensor) and the score box inside each"""
    from lensrestore.engine.optrender.sensor import native_window_fields
    W, H = int(sensor["width_px"]), int(sensor["height_px"])
    out = []
    for w in native_window_fields(sensor, size=size):
        if w["name"] not in only:
            continue
        x0, y0, x1, y1 = w["box"]
        X0, Y0, X1, Y1 = max(0, x0 - margin), max(0, y0 - margin), min(W, x1 + margin), min(H, y1 + margin)
        out.append({"view": w["name"], "box": [X0, Y0, X1, Y1], "score_box": [x0 - X0, y0 - Y0, x1 - X0, y1 - Y0], "score_box_native": [x0, y0, x1, y1],
                    "r": float(w["r"]), "azimuth_deg": float(w["azimuth_deg"])})
    return out


def _states(job):
    from lensrestore.engine.core.lens_state_v2 import load_state
    fs, ft = job.work / "learn" / "slim" / "state.json", job.work / "learn" / "target" / "state.json"
    for f in (ft, fs):
        if not f.exists():
            raise SystemExit("run the 'learn' stage of both lenses first: %s is missing" % f)
    return load_state(str(fs)), load_state(str(ft))


def slim_views(job, vs):
    """Where the slim lens shows each test place.  The two lenses image the same object point at different sensor positions, so the
    slim-lens window must hold the SOURCE of the target-frame window: its box is the target-frame region (scored box and a margin)
    joined with the box of that region's source positions (from the two learned lens descriptions, a few pixels added), cut at the
    sensor edge.  The margin is the usual one when the window stays within MAX_WINDOW_PX, otherwise a smaller one.
    'seen' is the part of the scored box (and COVER_CTX pixels around it) whose source lies on the slim sensor at all: below
    SEEN_MIN the slim lens does not show that place, the restoration would have to invent the rest, and the place is not judged
    ('skip': 'outside').  A place whose window would still be too large is not judged either ('skip': 'apart')."""
    from lensrestore.engine.restoration.v1 import remap as RM
    ls, lt = _states(job)
    W, H = int(lt.sensor.width_px), int(lt.sensor.height_px)
    out = []
    for v in vs:
        n0 = [int(q) for q in v["score_box_native"]]
        seen, shift = 1.0, 0.0
        ax, ay = np.arange(max(n0[0] - COVER_CTX, 0), min(n0[2] + COVER_CTX, W)), np.arange(max(n0[1] - COVER_CTX, 0), min(n0[3] + COVER_CTX, H))
        for ch in range(lt.n_channels):
            qx, qy = RM.remap_positions(ls, lt, ch, ax.astype(float), ay.astype(float), grid_px=4.0)
            seen = min(seen, float(np.mean((qx >= 0) & (qx <= W - 1) & (qy >= 0) & (qy <= H - 1))))
            shift = max(shift, float(np.hypot(qx - ax[None, :], qy - ay[:, None]).max()))
        box = None
        for m in (MARGIN, 96):
            reg = [max(n0[0] - m, 0), max(n0[1] - m, 0), min(n0[2] + m, W), min(n0[3] + m, H)]      # target-frame region of the window
            xs, ys = np.arange(reg[0], reg[2], 8.0), np.arange(reg[1], reg[3], 8.0)
            xs, ys = np.unique(np.r_[xs, reg[2] - 1.0]), np.unique(np.r_[ys, reg[3] - 1.0])
            lo, hi = [np.inf, np.inf], [-np.inf, -np.inf]
            for ch in range(lt.n_channels):
                px, py = RM.remap_positions(ls, lt, ch, xs, ys, grid_px=8.0)
                lo, hi = [min(lo[0], float(px.min())), min(lo[1], float(py.min()))], [max(hi[0], float(px.max())), max(hi[1], float(py.max()))]
            pad = 8
            cand = [max(0, min(reg[0], int(math.floor(lo[0])) - pad)), max(0, min(reg[1], int(math.floor(lo[1])) - pad)),
                    min(W, max(reg[2], int(math.ceil(hi[0])) + 1 + pad)), min(H, max(reg[3], int(math.ceil(hi[1])) + 1 + pad))]
            if max(cand[2] - cand[0], cand[3] - cand[1]) <= MAX_WINDOW_PX:
                box = cand
                break
        skip = "outside" if seen < SEEN_MIN else ("apart" if box is None else None)
        box = box or [int(q) for q in v["box"]]
        out.append(dict(v, box=box, score_box=[n0[0] - box[0], n0[1] - box[1], n0[2] - box[0], n0[3] - box[1]], seen=float(seen),
                        source_shift_px=float(shift), skip=skip))
    return out


def _scene_set(job):
    """the same objects for both lenses, sized by the target lens"""
    from lensrestore.engine.optrender.scenes import DeadLeavesScene, FlatScene, SlantedSquareScene
    tt = _tables(job, "target")
    px = float(tt.meta["pitch_mm"]) / float(tt.meta["plate_scale_mm"])
    del tt
    return px, {"edge": SlantedSquareScene(period=160 * px), "texture": DeadLeavesScene(seed=710, r_min=4 * px, r_max=150 * px, tile=150 * px),
                "flat": FlatScene(level=(1.0, 1.0, 1.0))}


def _free_card():
    """give back what the last window left on the graphics card, so that the next one does not start with it"""
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:  # noqa: BLE001
        pass


def _render_window(R, scenes, box):
    """all scenes of one window in one go; one by one when the graphics card runs short of memory (a large window, a small card)"""
    try:
        return R.render_region(scenes, box)
    except Exception as ex:  # noqa: BLE001
        if "out of memory" not in str(ex).lower():
            raise
    import torch
    torch.cuda.empty_cache()
    say("the graphics card is short of memory for this window (%d x %d pixels): the scenes are rendered one by one" % (box[2] - box[0], box[3] - box[1]))
    out = []
    for s in scenes:
        try:
            out.append(R.render_region(s, box))
        except Exception as ex:  # noqa: BLE001
            if "out of memory" not in str(ex).lower():
                raise
            raise SystemExit("그래픽 카드 메모리가 부족합니다 (창 %d x %d 화소). 작업 파일의 compute.gpu_fraction 을 올리거나 --device cpu (또는 compute.device: cpu) 로 돌리십시오."
                             % (box[2] - box[0], box[3] - box[1]))
        torch.cuda.empty_cache()
    return out


def job_pictures(job):
    """the photos the comparison report shows: the first MAX_PICTURES readable files of the 'pictures' folder beside the job file, by
    name, as [{id, name, rel, path}], and how many files there are.  The id names the content, so a photo replaced under the same name
    is taken again.  Photos are optional: a file that cannot be read is left out (and said so), it never stops a stage."""
    import hashlib
    from lensrestore.names import MAX_PICTURES, list_pictures
    every = list_pictures(job.path.parent)
    out = []
    for q in every:
        if len(out) == MAX_PICTURES:
            break
        try:
            h = hashlib.sha256(q["path"].read_bytes()).hexdigest()[:10]
        except OSError as ex:
            say("the photo %s could not be read (%s): left out" % (q["name"], type(ex).__name__))
            continue
        stem = re.sub(r"[^a-z0-9]+", "-", q["path"].stem.lower()).strip("-")[:24] or "photo"
        out.append(dict(q, id="pic-%s-%s" % (stem, h)))
    return out, len(every)


def _picture_scenes(job, pics):
    """the photos as scene objects laid over the whole sensor (the same for both lenses, sized by the target lens, as the 'whole'
    command does it): (tangent of the half diagonal of the scene they span, {id: scene}, [(photo, why) for the photos that could not
    be decoded]).  A photo that cannot be decoded is left out; it never stops the stage."""
    from lensrestore import whole as WH
    from lensrestore.engine.optrender import scenes as SC
    W, H = WH.frame_size(job)
    tt = _tables(job, "target")
    half = SC.default_half_diag_tan(tt)
    del tt
    out, bad = {}, []
    for q in pics:
        try:
            out[q["id"]] = SC.ImageScene(image=WH.picture_array(q["path"], W, H), half_diag_tan=half, name="picture")
        except (Exception, SystemExit) as ex:  # noqa: BLE001
            bad.append((q, str(ex) if isinstance(ex, SystemExit) else type(ex).__name__))
    return half, out, bad


def stage_scenes(job, role):
    """the test scenes through one lens, as full-resolution windows at the test places (for the slim lens: where IT shows them);
    with them the photos of the job (the 'pictures' folder beside the job file) at the same places, for the comparison report"""
    from lensrestore.engine.optrender.render import OpticalRenderer
    sensor = _sensor()
    out = job.work / "scenes" / (role + ".npz")
    pout = job.work / "scenes" / (role + ".pictures.npz")
    out.parent.mkdir(parents=True, exist_ok=True)
    vs = views_of(sensor)
    if role == "slim":
        vs = slim_views(job, vs)
    px, sc = _scene_set(job)
    boxes = [(v["view"], v["box"]) for v in vs]
    key, pkey = _sha("scenes 2", role, px, boxes), _sha("pictures 2", role, px, boxes)
    done = _load_npz(out, key)
    pics, n_pics = job_pictures(job)
    if n_pics > len(pics):
        say("the pictures folder holds %d files: %d photos are taken (the first readable ones by name)" % (n_pics, len(pics)))
    ids = [q["id"] for q in pics]
    pdone = {k: a for k, a in (_load_npz(pout, pkey) if pics else {}).items() if k.split("|")[0] in ids}   # photos taken out: dropped
    live = [v for v in vs if not v.get("skip")]
    need = [q for q in pics if any(("%s|%s" % (q["id"], v["view"])) not in pdone for v in live)]
    psc = {}
    if need:                                              # decoded once, before the first window; a photo that cannot be decoded is left out
        half, psc, bad = _picture_scenes(job, need)
        for q, why in bad:
            say("the photo %s is left out: %s" % (q["name"], why))
        pics = [q for q in pics if q["id"] not in {b[0]["id"] for b in bad}]
        ids = [q["id"] for q in pics]
        _write_json(job.work / "scenes" / "pictures.json",
                    {"half_diag_tan": half, "pictures": [{"id": q["id"], "name": q["name"], "rel": q["rel"]} for q in pics]})

    def save():
        _save_npz(out, done, key)
        if pics:
            _save_npz(pout, pdone, pkey)

    _write_json(job.work / "scenes" / ("slim_views.json" if role == "slim" else "views.json"), vs)
    want = lambda v: ([s for s in SCENES if ("%s|%s" % (s, v["view"])) not in done]  # noqa: E731
                      + [i for i in ids if ("%s|%s" % (i, v["view"])) not in pdone])
    todo = [v for v in live if want(v)]
    n_all = len(live)
    if todo:
        PG.mark(n_all - len(todo), n_all, "광선추적 표를 읽는 중")
        R = OpticalRenderer(_tables(job, role), sensor_cfg=sensor, device=job.compute["device"])
        saved = time.time()
        for n, v in enumerate(todo):
            if n and job.time_left() < 60:                # at least one window per run, so every run gets somewhere
                save()
                say("out of time; run the stage again")
                return 3
            if n and time.time() - saved > 30.0:          # kept on the way: a stop loses half a minute of pictures at most
                save()
                saved = time.time()
            names = want(v)
            PG.mark(n_all - len(todo) + n, n_all, "시험 자리 %d / %d 을 찍는 중 (%s)" % (n_all - len(todo) + n + 1, n_all, place_text(v["view"], v["r"])))
            res = _render_window(R, [sc[q] if q in sc else psc[q] for q in names], v["box"])
            for q, r in zip(names, res):
                (done if q in sc else pdone)["%s|%s" % (q, v["view"])] = np.asarray(r.image, np.float32)
            del res
            _free_card()
            n_photo = sum(1 for q in names if q not in sc)
            say("%s %s rendered (%d x %d pixels%s)" % (role, v["view"], v["box"][2] - v["box"][0], v["box"][3] - v["box"][1],
                                                       ", with %d photo%s" % (n_photo, "s" if n_photo > 1 else "") if n_photo else ""))
        PG.mark(n_all - 0.03, n_all, "찍은 장면을 저장하는 중")       # not 'all of it' until the file is written
    if todo or not out.exists() or (pics and not pout.exists()):   # nothing shot now: the files are as they were
        save()
    PG.mark(n_all, n_all)
    for v in vs:
        if v.get("skip") == "outside":
            say("%s: the slim lens shows only %.1f %% of this test place (the rest lies outside its sensor): not rendered, not judged" % (v["view"], 100.0 * v["seen"]))
        elif v.get("skip"):
            say("%s: the two lenses put this test place too far apart for one window (%.0f pixels): not rendered, not judged" % (v["view"], v["source_shift_px"]))
    return 0


# ----------------------------------------------------------------------------------------------------------------- restore
def _restore_keys(job, fp_s, fp_t, f_spec, vs):
    """(key of the restoration settings, key of the restored pictures): the pictures depend on the two learned descriptions, the
    spec frequency, the clamp option and the windows"""
    from lensrestore import sidelobe
    clamp = bool(job.restore["side_lobe_clamp"])
    ckey = _settings_key(job, fp_s, fp_t, f_spec)
    return ckey, _sha("restore 3", ckey, clamp, sidelobe.DEFAULTS if clamp else None, [(v["view"], v["box"]) for v in vs])


def _settings_key(job, fp_s, fp_t, f_spec):
    """the key of the restoration settings: the two learned descriptions, the spec frequency and the strength rule"""
    s = job.restore["strength"]
    return _sha("settings 2", fp_s, fp_t, f_spec) if s == "ramp" else _sha("settings 4", fp_s, fp_t, f_spec, s)


def restore_settings(job, ls, lt, fp_s, fp_t, f_spec):
    """(the restoration settings of this pair of lenses, their key): built once from the two learned descriptions and the spec
    frequency and kept in the work folder.  The 'restore' stage and the 'whole' command use the same ones."""
    from lensrestore.engine.restoration import standard_settings as PS
    ckey = _settings_key(job, fp_s, fp_t, f_spec)
    cf = job.work / "restore" / "slim.conf.json"
    cf.parent.mkdir(parents=True, exist_ok=True)
    conf = None
    if cf.exists():
        try:
            d = json.loads(cf.read_text(encoding="utf-8"))
            conf = d["conf"] if d.get("key") == ckey else None
        except (ValueError, KeyError):
            conf = None
    if conf is None:
        PG.mark(0, 1, "두 렌즈에 맞는 복원 설정을 만드는 중")
        if job.restore["strength"] == "edge":
            conf, info = PS.edge_conf(f_spec)
        else:
            conf, info = PS.standard_conf(ls, lt, f_spec)
            # the open upper end of the last frequency band is written as a large number (a file with 'Infinity' is not strict JSON)
            conf["nsr_map"]["band_edges"] = [min(float(x), 1e9) for x in conf["nsr_map"]["band_edges"]]
        _write_json(cf, {"key": ckey, "conf": conf, "info": info})
        say("restoration settings built for this pair of lenses")
    if conf.get("edge_fit"):                          # where the filters are fitted: the device of this run (the results agree)
        conf["edge_fit"] = dict(conf["edge_fit"], device="cpu" if job.compute["device"] == "cpu" else "auto")
    return conf, ckey


def stage_restore(job, role="slim"):
    """the slim-lens windows restored towards the target lens with the two learned descriptions and the standard settings; also the
    picture with position and brightness corrected only (no sharpening), which the ripple limit of the verdict refers to.  The photos
    of the job (if any) are restored at the same places, for the comparison report."""
    from lensrestore.engine.core.manifest import limit_threads
    limit_threads()
    from lensrestore import sidelobe
    from lensrestore.engine.restoration.run import restore_images
    from lensrestore.engine.restoration.v1 import remap as RM, transfer as TR, validate_config, windows as WN
    sensor = _sensor()
    ls, lt = _states(job)
    fv = job.work / "scenes" / "slim_views.json"
    if not fv.exists():
        raise SystemExit("run the 'scenes' stage of both lenses first: %s is missing" % fv)
    vs = json.loads(fv.read_text(encoding="utf-8"))
    f_spec = job.spec["mtf_lp_mm"] * float(sensor["pixel_pitch_um"]) * 1e-3
    clamp = bool(job.restore["side_lobe_clamp"])
    fp_s, fp_t = WN.state_fingerprint(ls), WN.state_fingerprint(lt)
    _ckey, key = _restore_keys(job, fp_s, fp_t, f_spec, vs)
    conf, _ckey = restore_settings(job, ls, lt, fp_s, fp_t, f_spec)
    src = _load_npz(job.work / "scenes" / (role + ".npz"))
    out = job.work / "restore" / (role + ".npz")
    done = _load_npz(out, key)
    pics, _n = job_pictures(job)
    psrc = _load_npz(job.work / "scenes" / (role + ".pictures.npz")) if pics else {}
    lack = [q for q in pics if any(("%s|%s" % (q["id"], v["view"])) not in psrc for v in vs if not v.get("skip"))]
    for q in lack:
        say("the photo %s has no slim-lens pictures (run the 'scenes' stage of the slim lens again to take it): left out" % q["name"])
    pics = [q for q in pics if q not in lack]
    ids = [q["id"] for q in pics]
    pout, pkey = job.work / "restore" / (role + ".pictures.npz"), _sha("restore pictures 2", key)
    pdone = {k: a for k, a in (_load_npz(pout, pkey) if pics else {}).items() if k.split("|")[0] in ids}

    def save():
        _save_npz(out, done, key)
        if pics:
            _save_npz(pout, pdone, pkey)

    vconf = validate_config({k: val for k, val in conf.items() if k != "model"})
    nsr = TR.validate_nsr_map(vconf["nsr_map"], lt.n_channels, ls.psf.field_r)
    n = 0
    has = lambda store, name, vw: all(("%s|%s|%s" % (name, vw, k)) in store for k in ("restored", "remap"))  # noqa: E731
    is_done = lambda v: all(has(done, s, v["view"]) for s in SCENES) and all(has(pdone, i, v["view"]) for i in ids)  # noqa: E731
    n_all = sum(1 for v in vs if not v.get("skip"))
    n_had = sum(1 for v in vs if not v.get("skip") and is_done(v))
    for v in vs:
        vw = v["view"]
        if v.get("skip") or is_done(v):
            continue
        if n and job.time_left() < 90:                    # at least one window per run
            save()
            say("out of time; run the stage again")
            return 3
        PG.mark(n_had + n, n_all, "시험 자리 %d / %d 을 복원하는 중 (%s)" % (n_had + n + 1, n_all, place_text(vw, v["r"])))
        x0, y0, x1, y1 = v["score_box"]
        meta = {"windows": {vw: {"box": v["box"], "bin": 1}}, "sensor": {"width_px": int(sensor["width_px"]), "height_px": int(sensor["height_px"])},
                "layout": "CHW"}
        plan = []

        def one(img):
            """(restored, restored before the clamp, position and brightness corrected only), each cut to the scored box"""
            full = np.asarray(restore_images({vw: img}, meta, ls, lt, dict(conf))[vw], np.float32)
            plain = full[:, y0:y1, x0:x1]
            if clamp:
                full = sidelobe.clamp(full).astype(np.float32)
            if not plan:                                  # the plan the engine has just used for this window (same settings: a cache hit)
                plan.append(WN.get_view_plan(ls, lt, fp_s, fp_t, v["box"], 1, img.shape[-2:], vconf, nsr_map=nsr, use_cache=True)[0])
            pl = plan[0]
            o = np.empty(img.shape, np.float32)
            for ch in range(img.shape[0]):
                xx = img[ch].astype(np.float64) / np.maximum(pl.ri_s[ch].astype(np.float64), 1e-12)
                o[ch] = (RM.resample(RM.spline_coefficients(xx), pl.col[ch], pl.row[ch]) * pl.ri_t[ch]).astype(np.float32)
            return full[:, y0:y1, x0:x1], plain, o[:, y0:y1, x0:x1]

        for s in SCENES:
            if has(done, s, vw):
                continue
            if ("%s|%s" % (s, vw)) not in src:
                raise SystemExit("run the 'scenes' stage of the slim lens first (again): the window %s of scene %s is missing" % (vw, s))
            r, pl_, o = one(np.asarray(src["%s|%s" % (s, vw)], np.float32))
            if clamp:
                done["%s|%s|restored_plain" % (s, vw)] = pl_
            done["%s|%s|restored" % (s, vw)], done["%s|%s|remap" % (s, vw)] = r, o
        for i in ids:
            if has(pdone, i, vw):
                continue
            r, _pl, o = one(np.asarray(psrc["%s|%s" % (i, vw)], np.float32))
            pdone["%s|%s|restored" % (i, vw)], pdone["%s|%s|remap" % (i, vw)] = r, o
        n += 1
        say("%s %s restored%s" % (role, vw, " (with %d photo%s)" % (len(ids), "s" if len(ids) > 1 else "") if ids else ""))
        save()                                            # kept at once: a stop loses one place at most
        PG.mark(n_had + n, n_all)
    if not n and (not done or not out.exists() or (pics and not pout.exists())):   # nothing restored now and no file of these inputs
        save()
    return 0


# ------------------------------------------------------------------------------------------------------------------- judge
def _png(path, panels, zoom=2):
    from PIL import Image, ImageDraw
    tiles = []
    for label, a in panels:
        a = np.clip(np.asarray(a, np.float64).transpose(1, 2, 0), 0.0, 1.0) ** (1.0 / 2.2)
        im = Image.fromarray((255.0 * a + 0.5).astype(np.uint8)).resize((a.shape[1] * zoom, a.shape[0] * zoom), Image.NEAREST)
        ImageDraw.Draw(im).text((6, 4), label, fill=(255, 220, 0))
        tiles.append(im)
    W, H = sum(t.width for t in tiles) + 4 * (len(tiles) - 1), max(t.height for t in tiles)
    sheet = Image.new("RGB", (W, H), (40, 40, 40))
    x = 0
    for t in tiles:
        sheet.paste(t, (x, 0))
        x += t.width + 4
    sheet.save(path)


def _mtf_low(rec):
    """the number the MTF mark is decided on: the smallest of the read-outs of the worst colour and direction, less its spread"""
    lows = []
    for d in (rec.get("spec") or {}).values():
        for e in d.values():
            if e is None:
                continue
            rd = [x for x in (e.get("v"), e.get("grid_mean"), e.get("uniform")) if x is not None]
            if rd:
                lows.append(min(rd) - float(e.get("u_samp") or 0.0))
    return float(min(lows)) if lows else None


def verdict_reasons(row, spec, spill_limit_pct, ripple_limit=1.0):
    """why a judged place does not pass (empty: it passes).  MTF: the mark of the judge ('P' only when the lowest read-out less its
    spread reaches pass_ratio; '?' = within the spread of the limit, not counted as a pass).  Edges: the scored picture must have
    readable edges, light spill within the limit and ripple within its limit.  Position and brightness only when the job gives limits."""
    why = []
    if row["mtf_mark"] == "F":
        why.append("MTF")
    elif row["mtf_mark"] != "P":
        why.append("MTF 불확실 (재는 오차 안에서 한도에 걸침)")
    if not row["overshoot_pct"]:
        why.append("경계를 읽지 못함")
    if any(x > spill_limit_pct for x in row["overshoot_pct"].values()):
        why.append("넘침")
    if any(x > ripple_limit for x in row["ripple_vs_limit"].values()):
        why.append("물결")
    pl, bl = spec.get("position_limit_px"), spec.get("brightness_limit_pct")
    if pl is not None and row.get("position_shift_px") is not None and row["position_shift_px"] > pl:
        why.append("위치")
    if bl is not None and row.get("brightness_vs_centre_pct") and max(abs(x) for x in row["brightness_vs_centre_pct"]) > bl:
        why.append("밝기")
    return why


def stage_judge(job, role="slim"):
    """restored against the target lens at the test places.  Decides: MTF at the spec frequency (every colour, across and along the
    radius; the lowest read-out less its spread must reach pass_ratio), light spill beside edges and ripple (pictures binned 2 x 2 at
    four grid positions; the ripple limit is 1.5 x the ripple of the picture without sharpening).  Shown, and judged only when the job
    gives a limit: what is left of the position difference (distortion) and of the brightness difference against the centre (relative
    illumination, from the flat scene)."""
    from lensrestore.engine.judge import quick_half as QH
    from lensrestore.engine.judge import spec_check as SC
    sensor = _sensor()
    f_spec = job.spec["mtf_lp_mm"] * float(sensor["pixel_pitch_um"]) * 1e-3
    SC.set_spec(f_spec, job.spec["pass_ratio"], job.spec["goal_ratio"])
    QH.HALO_LIMIT_PCT = float(job.spec["overshoot_limit_pct"])
    for f in ("views.json", "slim_views.json"):
        if not (job.work / "scenes" / f).exists():
            raise SystemExit("run the 'scenes' stage of both lenses first: %s is missing" % (job.work / "scenes" / f))
    try:
        (job.work / "result" / "report.html").unlink(missing_ok=True)     # never a report of an earlier run next to this verdict
    except OSError:
        pass                                     # held open by a reader: the new report replaces it later
    tv = {v["view"]: v for v in json.loads((job.work / "scenes" / "views.json").read_text(encoding="utf-8"))}
    sv = json.loads((job.work / "scenes" / "slim_views.json").read_text(encoding="utf-8"))
    tg = _load_npz(job.work / "scenes" / "target.npz")
    from lensrestore.engine.restoration.v1 import windows as WN
    ls, lt = _states(job)
    rkey = _restore_keys(job, WN.state_fingerprint(ls), WN.state_fingerprint(lt), f_spec, sv)[1]
    del ls, lt
    rs = _load_npz(job.work / "restore" / (role + ".npz"), rkey)
    if not rs and any(not v.get("skip") for v in sv):
        raise SystemExit("복원 결과가 없거나 지금 설정 (판정 주파수, 복원 옵션, 학습값) 으로 만든 것이 아닙니다. restore 단계를 다시 돌리십시오.")
    out = job.work / "result"
    out.mkdir(parents=True, exist_ok=True)
    rows, flat = [], {}
    for v in sv:
        vw = v["view"]
        x0, y0, x1, y1 = tv[vw]["score_box"]
        row = {"place": vw, "place_text": place_text(vw, v["r"]), "r": v["r"], "seen_by_slim_lens": v.get("seen", 1.0),
               "source_shift_px": v.get("source_shift_px")}
        rows.append(row)
        if v.get("skip"):
            why = ("얇은 렌즈가 이 자리를 다 보지 못함 (%.1f %% 만 보임)" % (100.0 * v["seen"]) if v["skip"] == "outside"
                   else "두 렌즈의 상 위치 차 (%.0f 화소) 가 커서 한 창에 담지 못함" % v["source_shift_px"])
            row.update({"judged": False, "pass": False, "why": [why]})
            continue
        need = ["%s|%s|%s" % (s, vw, k) for s in SCENES for k in ("restored", "remap")]
        if any(k not in rs for k in need) or any(("%s|%s" % (s, vw)) not in tg for s in SCENES):
            raise SystemExit("run the 'scenes' and 'restore' stages first (again): the window %s is not complete" % vw)
        crop = lambda k: np.asarray(tg[k], np.float64)[:, y0:y1, x0:x1]  # noqa: E731
        phi = 0.0 if v["r"] < 1e-3 else math.radians(v["azimuth_deg"])
        rec = SC.summarize(SC.measure(np.asarray(rs["texture|%s|restored" % vw], np.float64), crop("texture|%s" % vw), {"T": phi, "S": phi + math.pi / 2.0}))
        st = QH.strict(QH.grid_sets(np.asarray(rs["edge|%s|restored" % vw], np.float64), crop("edge|%s" % vw), np.asarray(rs["edge|%s|remap" % vw], np.float64)))
        Xf, Tf = np.asarray(rs["flat|%s|restored" % vw], np.float64), crop("flat|%s" % vw)
        flat[vw] = [float(Xf[c].mean() / max(float(Tf[c].mean()), 1e-12)) for c in range(Xf.shape[0])]
        worst, sh = rec.get("worst") or {}, rec.get("shift_native_px") or {}
        row.update({"judged": True, "mtf_ratio_worst": worst.get("v"), "mtf_worst_colour": worst.get("ch"), "mtf_worst_direction": worst.get("dir"),
                    "mtf_low": _mtf_low(rec), "mtf_mark": rec.get("pass"), "goal_mark": rec.get("goal"),
                    "overshoot_pct": st["halo"], "ripple_vs_limit": st["ripple"], "edge_check": st["verdict"],
                    "position_shift_px": (max(float(math.hypot(*q)) for q in sh.values()) if sh else None), "position_shift_by_colour": sh,
                    "brightness_gain_texture": rec.get("gain")})
        for s in ("edge", "texture"):
            _png(out / ("%s_%s.png" % (vw, s)), [("slim lens (position and brightness only)", rs["%s|%s|remap" % (s, vw)]),
                                                  ("restored", rs["%s|%s|restored" % (s, vw)]), ("target lens", crop("%s|%s" % (s, vw)))])
    ref = flat.get("d00") or (next(iter(flat.values())) if flat else None)
    for row in rows:
        if not row.get("judged"):
            continue
        row["brightness_vs_centre_pct"] = [100.0 * (a / b - 1.0) for a, b in zip(flat[row["place"]], ref)]
        row["why"] = verdict_reasons(row, job.spec, QH.HALO_LIMIT_PCT, QH.RIPPLE_LIMIT)
        row["pass"] = not row["why"]
    att = []
    for r in ROLES:
        f = job.work / "find" / r / "attention.json"
        if f.exists():
            att += json.loads(f.read_text(encoding="utf-8"))
    judged = [r for r in rows if r.get("judged")]
    doc = {"made": time.strftime("%Y-%m-%d %H:%M:%S"), "spec": job.spec, "spec_cycles_per_pixel": f_spec, "restore": job.restore,
           "rule": "pass = lowest MTF read-out at the spec frequency less its spread >= pass_ratio x target lens (every colour and direction) AND "
                   "light spill beside edges <= overshoot_limit_pct of the edge step AND ripple <= 1.5 x the ripple of the picture without "
                   "sharpening (never below 0.10 % of the step); position and brightness count only when a limit is given in spec",
           "attention": att, "places": rows, "passed": int(sum(r["pass"] for r in judged)), "of": len(judged), "not_judged": len(rows) - len(judged)}
    _write_json(out / "verdict.json", doc)
    f1 = lambda x, fmt: "-" if x is None else fmt % x  # noqa: E731
    lines = ["# 판정 (%.0f lp/mm, 합격 비율 %.0f %%, 넘침 한도 %.1f %%)" % (job.spec["mtf_lp_mm"], 100 * job.spec["pass_ratio"], job.spec["overshoot_limit_pct"]), ""]
    lines += ["- 주의: %s 렌즈, 차트 %s: %s" % ("기준" if a["lens"] == "target" else "얇은", a["chart"], a["what"]) for a in att]
    lines += ["| 자리 | 얇은 렌즈가 본 몫 % | MTF (기준 렌즈 대비) | 하한 | 경계 옆 넘침 % | 물결 (한도 대비) | 위치 어긋남 (화소) | 밝기 차 % (중심 대비) | 판정 | 걸린 항목 |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if not r.get("judged"):
            lines.append("| %s | %.1f | - | - | - | - | - | - | 판정 안 함 | %s |" % (r["place_text"], 100.0 * r["seen_by_slim_lens"], "; ".join(r["why"])))
            continue
        ov = max(r["overshoot_pct"].values()) if r["overshoot_pct"] else None
        rp = max(r["ripple_vs_limit"].values()) if r["ripple_vs_limit"] else None
        br = max(r["brightness_vs_centre_pct"], key=abs)
        lines.append("| %s | %.1f | %s (%s, %s) | %s | %s | %s | %s | %s | %s | %s |" % (
            r["place_text"], 100.0 * r["seen_by_slim_lens"], f1(r["mtf_ratio_worst"], "%.3f"), r["mtf_worst_colour"], r["mtf_worst_direction"],
            f1(r["mtf_low"], "%.3f"), f1(ov, "%.2f"),
            f1(rp, "%.2f"), f1(r["position_shift_px"], "%.2f"), "%+.2f" % br, "합격" if r["pass"] else "불합격", ", ".join(r["why"]) or "-"))
    lines += ["", "- MTF: 세 색과 두 방향 (반지름 방향 T, 그에 수직 S) 가운데 가장 낮은 값. 하한은 읽는 방법 세 가지 중 가장 낮은 값에서 재는 오차를 뺀 것으로, "
                  "이 값이 합격 비율 이상이어야 합격입니다.",
              "- 물결: 1.00 이 한도입니다 (선명화하지 않은 영상의 1.5배, 최소 경계 높이의 0.10 %).",
              "- 얇은 렌즈가 본 몫: 시험 자리 (창과 둘레 32 화소) 가운데 얇은 렌즈의 센서에 찍힌 부분. %.0f %% 아래면 판정하지 않고, 그 위에서 100 %% 가 "
              "아니면 못 본 가장자리는 옆 화소를 거울처럼 채운 값입니다." % (100.0 * SEEN_MIN),
              "- 위치 어긋남과 밝기 차는 참고값입니다. 작업 파일 spec 에 position_limit_px, brightness_limit_pct 를 주면 판정에 들어갑니다.",
              "- 그림: 이 폴더의 <자리>_edge.png, <자리>_texture.png (왼쪽부터 얇은 렌즈를 위치와 밝기만 맞춘 것, 복원, 기준 렌즈)."]
    _write_text(out / "verdict.md", "\n".join(lines) + "\n")
    for line in lines[: 4 + len(att) + len(rows)]:
        say(line)
    say("RESULT 판정한 자리 %d곳 가운데 %d곳 합격%s. 표: %s" % (doc["of"], doc["passed"], "" if not doc["not_judged"] else " (판정 안 한 자리 %d곳)" % doc["not_judged"],
                                                   out / "verdict.md"))
    try:                                                  # the verdict stands whatever happens to the report
        from lensrestore import report
        PG.mark(0.9, 1.0, "비교 보고서를 만드는 중")
        say("비교 보고서 (사진, MTF 곡선, 주변 광량, 왜곡): %s" % report.write(job, doc, tv, sv, tg, rs, sensor, f_spec, rkey))
    except (Exception, SystemExit) as ex:  # noqa: BLE001
        import traceback
        say("비교 보고서를 만들지 못했습니다 (%s: %s). 판정 결과는 그대로입니다." % (type(ex).__name__, ex))
        say("".join(traceback.format_exc().splitlines(True)[-6:]).rstrip())
        try:
            (out / "report.html").unlink(missing_ok=True)   # never a report of an earlier run beside this verdict (the result tab shows it)
        except OSError:
            say("이전 실행의 비교 보고서를 지우지 못했습니다 (%s). 이번 판정과 맞지 않으니 보지 마십시오." % (out / "report.html"))
    return 0


STAGE_FN = {"design": stage_design, "prepare": stage_prepare, "charts": stage_charts, "find": stage_find, "windows": stage_windows,
            "learn": stage_learn, "scenes": stage_scenes, "restore": stage_restore, "judge": stage_judge}


def card_fails(device):
    """'' when this torch computes on the card (the same small computation as setup and check), else what went wrong.  A graphics
    card build without code for the card still sees it (is_available is True) and fails at the first computation."""
    import torch
    try:
        good = float((torch.ones(8, device=device) * 2).sum().item()) == 16.0
        return "" if good else "계산 결과가 틀림"
    except Exception as ex:  # noqa: BLE001
        text = str(ex).strip().splitlines()
        return "%s: %s" % (type(ex).__name__, text[0][:160] if text else "")


def use_device(job):
    """the device of a stage that traces rays or takes pictures: auto becomes gpu when this torch can compute on the card, otherwise
    cpu; gpu asked for (job file or --device) but not usable stops with what to do.  Said once per stage."""
    import torch
    asked = job.compute["device"]
    usable = torch.cuda.is_available()

    def stop(why):
        raise SystemExit("GPU 모드 (고른 곳: %s) 로 돌 수 없습니다: %s. 이번에는 CPU 로 돌리려면 --device cpu 를 붙이십시오."
                         % (job.device_from, why.rstrip(".")))
    if asked == "auto":
        asked = "cuda" if usable else "cpu"
    elif asked.startswith("cuda"):
        n = int(asked.split(":")[1]) if ":" in asked else 0
        if not usable or n >= torch.cuda.device_count():
            hidden = os.environ.get("CUDA_VISIBLE_DEVICES")
            if torch.version.cuda is None:
                stop("설치된 torch (%s) 는 CPU 판입니다. %s" % (torch.__version__, card_build_advice()))
            elif hides_every_card(hidden):
                stop("환경 변수 CUDA_VISIBLE_DEVICES (지금 %r) 가 모든 그래픽 카드를 가립니다. 그 변수를 지우고 다시 실행하십시오" % hidden)
            elif usable:
                stop("카드 번호 %d 가 없습니다 (보이는 카드 %d 개, 번호는 0 부터)" % (n, torch.cuda.device_count()))
            else:
                stop("torch 가 그래픽 카드를 쓰지 못합니다 (드라이버나 카드 문제%s). 확인: python -m lensrestore check"
                     % ("" if hidden is None else ", 환경 변수 CUDA_VISIBLE_DEVICES = %r 도 확인" % hidden))
    if asked.startswith("cuda"):
        try:
            name = torch.cuda.get_device_name(torch.device(asked))
        except Exception:  # noqa: BLE001  (card_fails below says what is wrong)
            name = "카드 %s" % (asked.split(":")[1] if ":" in asked else "0")
        fail = card_fails(asked)
        if fail and job.compute["device"] == "auto":
            say("계산 장치: CPU (%s, 그래픽 카드 %s 에서 계산이 실패함: %s. 확인: python -m lensrestore check)" % (job.device_from, name, fail))
            return "cpu"
        if fail:                                 # what mends it depends on the error: only some are mended by another torch build
            stop("torch %s 가 그래픽 카드 %s 에서 계산하지 못합니다 (%s). %s" % (torch.__version__, name, fail, card_fix(fail)))
        say("계산 장치: GPU, %s (%s)" % (name, job.device_from))
    else:
        say("계산 장치: CPU (%s%s)" % (job.device_from, "" if job.compute["device"] == "cpu" else ", 쓸 수 있는 그래픽 카드 없음"))
    return asked


def card_memory_numbers(cuda=None):
    """(memory of the current graphics card, the most this program held, what other programs hold) in GB at this moment,
    or None when the card does not say.  ``cuda``: torch.cuda (for the tests)."""
    try:
        if cuda is None:
            import torch
            cuda = torch.cuda
        free, total = cuda.mem_get_info()
        peak = max(cuda.max_memory_reserved(), cuda.max_memory_allocated())
        mine = cuda.memory_reserved()
        gb = float(2 ** 30)
        out = (total / gb, peak / gb, max(0.0, total - free - mine) / gb)
        return out if all(math.isfinite(v) for v in out) and out[0] > 0 else None
    except Exception:  # noqa: BLE001
        return None


def asked_gb(error):
    """the size the graphics card refused, as torch says it ('Tried to allocate 30.52 GiB'), in GB; None when not said"""
    m = re.search(r"Tried to allocate ([0-9.]+) ?(GiB|MiB|KiB|B)", str(error))
    if not m:
        return None
    try:
        return float(m.group(1)) * {"GiB": 1.0, "MiB": 2.0 ** -10, "KiB": 2.0 ** -20, "B": 2.0 ** -30}[m.group(2)]
    except ValueError:
        return None


def out_of_card_memory(stage, lens, share, numbers=None, asked=None):
    """What to say when a stage ran out of graphics card memory.  ``share``: compute.gpu_fraction of the job file
    (None: the card is not limited, so there is nothing to raise).  ``numbers``: card_memory_numbers() at the failure,
    ``asked``: asked_gb() of the error (what the calculation that stopped asked for at once)."""
    return _out_of_card_memory(stage, lens, share) + _card_numbers_text(numbers, share, asked)


def _card_numbers_text(numbers, share, asked):
    bits = []
    if asked is not None:
        bits.append("멈춘 계산이 한 번에 요청한 양 %.1f GB" % asked)
    if numbers:
        bits.append("그래픽 카드 메모리 %.1f GB, 이 프로그램이 가장 많이 잡은 양 %.1f GB, 다른 프로그램이 쓰던 양 약 %.1f GB" % numbers)
    if not bits:
        return ""
    text = " 멈춘 때의 숫자: " + "; ".join(bits) + "."
    if numbers:
        total, peak, others = numbers
        room = total * share if share is not None else total - others
        if asked is not None and asked > total:
            text += " 요청한 양이 그래픽 카드 전체보다 큽니다: 카드가 작은 것이 아니라 계산이 비정상으로 커진 것입니다."
        elif peak + (asked or 0.0) < 0.5 * room:
            text += " 쓸 수 있는 양의 절반도 쓰지 않은 채 멈췄으므로, 이 계산이 카드를 가득 채운 것은 아닙니다 (다른 프로그램을 확인하십시오)."
        elif others > 0.25 * total:
            text += " 다른 프로그램이 그래픽 카드 메모리를 많이 쓰고 있었습니다."
    elif asked is not None and asked > 64.0:
        text += " 한 번에 요청한 양이 아주 큽니다: 계산이 비정상으로 커진 것입니다."
    return text


def _out_of_card_memory(stage, lens, share):
    limit = "" if share is None else "작업 파일의 compute.gpu_fraction (지금 %g) 을 올리거나, " % share
    if stage == "prepare":
        return ("그래픽 카드 메모리가 모자라 표 만들기 (단계 prepare, %s 렌즈) 가 멈췄습니다. 표 만들기는 보통 그래픽 카드 메모리 몇 GB 안에서 "
                "끝나므로, 카드가 작아서가 아니라 이 렌즈의 계산이 비정상으로 커진 것일 수 있습니다: 어느 화각의 점 크기가 매우 크게 계산되면 "
                "조리개 위의 광선 격자가 그만큼 커집니다. 위 로그의 'geometric r99.9' 줄 (색마다 한 줄) 과 확인표 %s.sheet.txt 의 [판독 점검] "
                "줄을 확인하십시오. 다른 프로그램이 그래픽 카드 메모리를 쓰고 있었다면 그것을 닫고, %s같은 줄을 다시 실행하면 끝난 부분은 "
                "건너뜁니다. --device cpu (또는 compute.device: cpu) 로도 돌릴 수 있지만 훨씬 느립니다." % (lens, lens, limit))
    return ("그래픽 카드 메모리가 부족합니다 (단계 %s). 다른 프로그램이 그래픽 카드 메모리를 쓰고 있으면 닫고, %s--device cpu (또는 "
            "compute.device: cpu) 로 돌리십시오. 같은 줄을 다시 실행하면 끝난 부분은 건너뜁니다." % (stage, limit))


def run_stage(job_file, stage, lens=None, device=None, piece=None):
    """device: the mode given on the command line (--device auto|gpu|cpu), which wins over compute.device of the job file.
    piece: the picture the stages of the 'whole' command (frame, whole) work on"""
    job = Job(job_file, device).activate()
    if stage == "design":
        return stage_design(job, lens)
    if stage in WHOLE_STAGES and not piece:
        raise SystemExit("stage '%s' needs --piece NAME (python -m lensrestore whole runs these stages itself)" % stage)
    if (stage in PER_LENS or stage == "frame") and lens not in ROLES:
        raise SystemExit("stage '%s' needs --lens target or --lens slim" % stage)
    from lensrestore.engine.core.manifest import limit_threads
    if stage in DEVICE_STAGES or stage == "frame" or (stage in ("restore", "whole") and job.restore["strength"] == "edge"):
        job.compute["device"] = use_device(job)       # the edge fit computes on the card too: the same check and card as the other stages
        if job.compute["device"].startswith("cuda:"):
            import torch                                 # gpu:N: the memory share, the compiled render kernels and their stream
            torch.cuda.set_device(torch.device(job.compute["device"]))     # all follow the current card, which is card 0 until now
    elif stage == "learn" and job.compute["device"] != "cpu":
        say("계산 장치: CPU (렌즈 학습은 GPU 모드에서도 프로세서로 돕니다)")
    limit_threads()                                      # threads and the share of the chosen graphics card's memory, for every stage
    try:
        if stage in WHOLE_STAGES:
            from lensrestore import whole as WH
            return WH.STAGE_FN[stage](job, lens or "slim", piece)
        return STAGE_FN[stage](job, lens if stage in PER_LENS else "slim")
    except Exception as ex:  # noqa: BLE001
        if "out of memory" in str(ex).lower() and "cuda" in str(ex).lower():
            raise SystemExit(out_of_card_memory(stage, lens, job.compute.get("gpu_fraction"), card_memory_numbers(), asked_gb(ex)))
        if type(ex).__name__ != "OutOfTime":
            raise
        say("%s; run the stage again (it continues from there)" % ex)      # the lens tables are built in phases that are kept
        return 3


def plan(first="design", last="judge"):
    i0, i1 = STAGES.index(first), STAGES.index(last)
    out = []
    for s in STAGES[i0:i1 + 1]:
        if s in PER_LENS:
            out += [(s, r) for r in ROLES]
        else:
            out.append((s, None))
    return out


def run_all(job_file, first="design", last="judge", rest_seconds=0.0, max_repeats=12, device=None):
    """every stage as its own process (memory is given back in between), one at a time; a stage that runs out of time is run again.
    device: the mode given on the command line, handed to every stage"""
    for stage, lens in plan(first, last):
        cmd = ([sys.executable, "-m", "lensrestore", "stage", str(job_file), stage] + (["--lens", lens] if lens else [])
               + (["--device", device] if device else []))
        for k in range(max_repeats):
            say("stage %s%s%s" % (stage, " " + lens if lens else "", "" if k == 0 else " (continued, %d)" % (k + 1)))
            rc = subprocess.call(cmd)
            if rest_seconds > 0:
                time.sleep(rest_seconds)
            if rc != 3:
                break
        if rc == 3:
            say("단계 %s%s 가 %d번 이어 돌아도 끝나지 않았습니다. 작업 파일의 compute.minutes_per_stage 를 늘려 보십시오." % (stage, " " + lens if lens else "", max_repeats))
            return 2
        if rc != 0:
            say("stopped at stage %s%s (exit code %d)" % (stage, " " + lens if lens else "", rc))
            return rc
    say("all stages done")
    return 0


def remove_path(path, tries=24, wait=0.25):
    """remove a file or a folder that another program (the page showing a picture, a viewer) may be reading at this moment:
    tried again for a few seconds, then said in words"""
    path = Path(path)
    for _ in range(tries):
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            time.sleep(wait)
    raise SystemExit("%s 을 지우지 못했습니다 (다른 프로그램이 열고 있습니다). 그 프로그램을 닫고 다시 실행하십시오." % path)


def clean(job_file, everything=False, lens=None):
    """remove the results of a job; the ray-trace tables (the slowest part) are kept unless everything is asked for.
    lens='target' or 'slim': everything built from that lens's design (tables included) and what depends on both lenses, so that a
    corrected design of one lens can be run again while the other lens keeps its tables, pictures and learning"""
    job = Job(job_file)
    if lens:
        dirs = ["tables/" + lens, "units/" + lens, "captures/" + lens + "__nominal", "find/" + lens, "learn/" + lens, "scenes", "restore", "result",
                "whole"]
    else:
        dirs = ["captures", "find", "learn", "scenes", "restore", "result", "charts", "whole"] + (["tables", "units", "lenses"] if everything else [])
    for d in dirs:
        if (job.work / d).exists():
            remove_path(job.work / d)
            say("removed %s" % (job.work / d))
    f = job.work / "job_inputs.json"
    if lens:
        for q in (job.work / "lenses").glob(lens + ".*") if (job.work / "lenses").exists() else []:
            q.unlink()
        if f.exists():
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                d.pop(lens, None)
                _write_json(f, d)
            except ValueError:
                f.unlink()
        say("the %s lens of the work folder is free for another design" % lens)
    elif everything and f.exists():
        f.unlink()
        say("the work folder is free for other inputs")
    return 0
