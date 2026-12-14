# -*- coding: utf-8 -*-
"""The program on a page in the web browser.

    python -m lensrestore ui [--port N] [--jobs FOLDER] [--no-browser]

or double-click START_UI.bat (Windows), START_UI.command (macOS) or start_ui.sh (Linux), which make the Python environment the
first time.  Standard library only: the page opens before any package is installed, and installs them.

The page talks to this small server on this computer only (127.0.0.1).  Every request carries a key made at start (it is in the
address the browser is opened at); requests without it, for another host name or from another site are refused.  The commands run
exactly as on the command line (python -m lensrestore ...), one at a time; their output is shown on the page and kept in
<job folder>/ui_logs/ (setup and check: <jobs folder>/ui_logs/).

Environment: LENSRESTORE_UI_PREFIX = a JSON list put in front of every command (for example a tool that limits the load of a shared
computer)."""
import argparse
import hashlib
import html
import http.client
import importlib
import importlib.util
import json
import locale
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from lensrestore import names as NM
from lensrestore import progress as PG
from lensrestore.names import PER_LENS, ROLES, STAGES, device_name
from lensrestore.ui import framedata as FD
from lensrestore.ui import jobfile as JF
from lensrestore.ui import viewdata as VD
from lensrestore.ui import watch as WT

PROGRAM = Path(__file__).resolve().parents[2]
TEMPLATE = PROGRAM / "templates" / "my_job"
PAGE = Path(__file__).resolve().with_name("page.html")
PACKAGES = (("numpy", "numpy"), ("scipy", "scipy"), ("yaml", "PyYAML"), ("PIL", "Pillow"), ("torch", "torch"), ("cv2", "opencv"),
            ("psutil", "psutil"))
CORE = ("numpy", "scipy", "yaml", "PIL")
FOLDERS = ("designs", "materials", "reference", "chart_photos", "pictures")
PICTURES = (".png", ".tif", ".tiff", ".npy", ".jpg", ".jpeg", ".bmp")
TEXT_FILES = (".yaml", ".yml", ".csv", ".txt")
REPORT = "result/report.html"        # the comparison report in the work folder
REPORT_CSP = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; form-action 'none'; "
              "base-uri 'none'; sandbox allow-scripts; frame-ancestors 'self'")     # also shown inside the result tab of this page
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".bmp": "image/bmp",
               ".webp": "image/webp"}
PLAIN_TYPES = (".txt", ".md", ".json", ".yaml", ".yml", ".csv", ".log")
MAX_UPLOAD = 8 * 2 ** 30
MAX_TEXT = 2 * 2 ** 20
MAX_JSON = 4 * 2 ** 20
KEEP_LINES = 5000
PREFIX_ENV = "LENSRESTORE_UI_PREFIX"
DEFAULT_PORT = 8790                    # a fixed number keeps the page's remembered choices (job, tab) from one start to the next
JOB_NAME = re.compile(r"[A-Za-z0-9_\-]{1,60}")
BAD_FILE_CHARS = re.compile(r"[\\/:*?\"<>|\x00-\x1f]")
DEVICE_NAME = re.compile(r"(?i)^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$")   # names Windows keeps for devices
KEEP_LOGS = 50                         # log files kept in each ui_logs folder
BEAT_SECONDS = 5                       # a command started here gives a sign of life this often (lensrestore.progress)
STAMP = re.compile(r"^\[\s*[\d.]+ s\] ")
BUSY_CORES = 0.05                      # a working process that used less of the processor than this between two beats did nothing
WARNING_LINE = re.compile(r":\d+: \w*Warning: ")     # a warning of a library (the line after it repeats the source line)
STATE_FILE = "ui_server.json"          # in the jobs folder while a page is open: a second start opens that page again
STAGE_LINE = re.compile(r"^\[\s*[\d.]+ s\] stage (\w+)(?: (target|slim))?(?: \(continued, (\d+)\))?\s*$")
STAGE_WORDS = {"design": "설계 파일 읽기", "prepare": "광선추적 표", "charts": "가상 차트 촬영", "find": "차트 자동 인식", "windows": "원해상도 창 촬영",
               "learn": "렌즈 학습", "scenes": "시험 장면 촬영", "restore": "복원", "judge": "판정",
               "frame": "영상 촬영", "whole": "영상 복원"}          # the last two: the steps of 'python -m lensrestore whole'
LENS_WORDS = {"target": "타겟 렌즈", "slim": "슬림 렌즈"}
FLOW_KINDS = ("run", "whole")          # commands that go through steps and say 'stage ...' as each begins
SIZE_FIELDS = {"width_px": (None, "width_px", "int"), "height_px": (None, "height_px", "int")}
PITCH_FIELDS = {"pixel_pitch_um": (None, "pixel_pitch_um", "number")}


class Bad(Exception):
    """a request the page cannot do, said in words for the page (HTTP 400)"""


class NotFound(Bad):
    pass


class Busy(Bad):
    pass


def decode(raw):
    """text of a file written by any editor (the order the program reads job files in)"""
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if raw.startswith(bom):
            return raw[len(bom):].decode(enc, errors="replace")
    for enc in ("utf-8", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def inside(path, root):
    """path lies in root (both resolved)"""
    p, r = os.path.normcase(str(path)), os.path.normcase(str(root))
    try:
        return os.path.commonpath([p, r]) == r
    except ValueError:                           # another drive
        return False


def job_id(job_file):
    return hashlib.sha1(os.path.normcase(str(job_file)).encode("utf-8")).hexdigest()[:12]


def plan(first, last):
    """the (stage, lens) steps of a run from first to last, in the order the program runs them"""
    i0, i1 = STAGES.index(first), STAGES.index(last)
    out = []
    for s in STAGES[i0:i1 + 1]:
        out += [(s, r) for r in ROLES] if s in PER_LENS else [(s, None)]
    return out


def step_words(stage, lens):
    return STAGE_WORDS.get(stage, stage) + (" (%s)" % LENS_WORDS[lens] if lens else "")


def prefix():
    raw = os.environ.get(PREFIX_ENV, "").strip()
    if not raw:
        return []
    try:
        p = json.loads(raw)
    except ValueError:
        p = None
    if not (isinstance(p, list) and all(isinstance(x, str) for x in p)):
        raise Bad("환경 변수 %s 는 JSON 목록 (예: [\"도구\", \"--\"]) 이어야 합니다" % PREFIX_ENV)
    return p


class Runner:
    """one command at a time: its output lines are kept for the page and written to a log file"""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.reader = None
        self.info = None
        self.lines = []
        self.first = 0
        self.rc = None
        self.ended = None
        self.stopped = False
        self.progress = None
        self.steps = []
        self.run_id = 0                  # grows with every command, so the page can tell a new command from the one it showed
        self._fresh()

    def _fresh(self):
        """what is known about the command that runs: the part of its step that is done, and its signs of life"""
        self.tracker = None              # lensrestore.progress.StageTracker of the step the run is at
        self.durations = []              # seconds each finished step took (None: not finished in this run)
        self.step_t0 = None              # when the step began
        self.doing_t0 = None             # when the words of the tracker last changed
        self.last_line = ""
        self.line_at = None              # when the last output line came
        self.sign_at = None              # the last sign of life: an output line or a beat
        self.beats = {}                  # process -> (its clock, its processor seconds) at its last beat
        self.cpu = None                  # processor cores the working process used between its last two beats
        self.busy_at = None              # the last sign of work: an output line, a new process, or a beat that shows processor use
        self.pace = None                 # lensrestore.progress.Pace: how fast this run goes, for the guess of the time that is left
        self.fault = None                # a fault of the following itself (the reading of the output goes on)
        self._warned = False             # the line before was a warning of a library

    def running(self):
        return self.proc is not None and self.rc is None

    def start(self, cmd, kind, label, job=None, log_dir=None, steps=None, extra=None):
        with self.lock:
            if self.running():
                raise Busy("다른 명령이 돌고 있습니다 (%s). 끝나거나 멈춘 뒤에 하십시오." % self.info["label"])
            env = dict(os.environ)
            env["PYTHONPATH"] = str(PROGRAM) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", PG.PAGE_ENV: str(BEAT_SECONDS)})
            full = prefix() + list(cmd)
            kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "cwd": str(PROGRAM), "env": env}
            if os.name == "nt":
                kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP     # Ctrl+C of the page's window goes to the page only
            else:
                kw["start_new_session"] = True                                # stop reaches the whole group
            log = None
            if log_dir is not None:
                try:
                    Path(log_dir).mkdir(parents=True, exist_ok=True)
                    log = Path(log_dir) / ("%s_%s.log" % (time.strftime("%Y%m%d_%H%M%S"), kind))
                    log.write_text("# %s\n# %s\n" % (label, subprocess.list2cmdline(full)), encoding="utf-8")
                    for old in sorted(Path(log_dir).glob("*.log"))[:-KEEP_LOGS]:
                        old.unlink()
                except OSError:
                    log = log if log is not None and log.is_file() else None
            try:
                proc = subprocess.Popen(full, **kw)
            except OSError as ex:
                raise Bad("명령을 시작하지 못했습니다: %s" % ex) from None
            self.proc, self.rc, self.ended, self.stopped = proc, None, None, False
            self.lines, self.first = [], 0
            self.run_id = max(self.run_id + 1, int(time.time() * 1000))
            self.info = {"kind": kind, "label": label, "job": job, "started": time.time(), "log": str(log) if log else None,
                         "command": subprocess.list2cmdline(cmd), "extra": extra}
            self.steps = list(steps or [])
            self.progress = {"at": 0, "total": len(self.steps), "repeat": 1} if self.steps else None
            self._fresh()
            self.durations = [None] * len(self.steps)
            self.sign_at = self.busy_at = time.time()
            self.pace = PG.Pace(self.steps) if self.steps else None
            self.reader = threading.Thread(target=self._read, args=(proc, log), daemon=True)
            self.reader.start()

    def _line(self, raw):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")
        return text.rstrip("\r\n").replace("\r", "")

    def _read(self, proc, log):
        fh = None
        if log is not None:
            try:
                fh = open(log, "a", encoding="utf-8")
            except OSError:
                fh = None
        glued = False                        # a beat was written into the line before (between its words and its line end)
        try:
            for raw in iter(proc.stdout.readline, b""):
                text, beat = PG.split_beat(self._line(raw))
                with self.lock:
                    now = time.time()
                    self.sign_at = now
                    if beat is not None:
                        self._beat(*beat, now=now)
                    shown = not (beat is not None and not text) and not PG.MARK.match(text.strip())
                    if glued and beat is None and not text:
                        shown = False            # only the line end of that line
                    glued = beat is not None and bool(text)
                    if shown:                    # signs of life and progress marks are for the page, not for the reader
                        self.lines.append(text)
                        if len(self.lines) > KEEP_LINES:
                            cut = len(self.lines) - KEEP_LINES
                            del self.lines[:cut]
                            self.first += cut
                        if text.strip():
                            self.line_at = self.busy_at = now
                            warning = bool(WARNING_LINE.search(text))
                            if not (warning or (self._warned and text[:1] in " \t")):
                                self.last_line = text.strip()        # warnings stay in the output, not in 'the last line' of the page
                            self._warned = warning
                    if text:
                        try:
                            self._follow(text, now)
                        except Exception as ex:      # noqa: BLE001  (the reading must go on: the command would wait on its output)
                            self.fault = "%s: %s" % (type(ex).__name__, ex)
                if not shown:
                    continue
                if fh:
                    try:
                        fh.write(text + "\n")
                        fh.flush()
                    except OSError:              # a full disk must not stop the reading: the command would wait on its output
                        fh = _close(fh)
        finally:
            rc = proc.wait()
            with self.lock:
                self.rc, self.ended = rc, time.time()
                if self.progress and rc == 0 and self.info["kind"] in FLOW_KINDS:
                    self._close_step(self.ended)
                    self.progress["at"] = self.progress["total"]
            if fh:
                try:
                    fh.write("# 끝 (종료 코드 %d%s)\n" % (rc, ", 멈춤" if self.stopped else ""))
                except OSError:
                    pass
                _close(fh)

    def _beat(self, pid, wall, cpu, now=None):
        """a sign of life of a working process: the processor cores it used since its last one.  A beat says that the process
        is alive, not that it works (the beats of a process that waits for ever go on): busy_at moves only when it used the
        processor, or when the process is new"""
        now = time.time() if now is None else now
        old = self.beats.get(pid)
        if old is not None and wall - old[0] > 0.5:
            self.cpu = max(0.0, (cpu - old[1]) / (wall - old[0]))
            if self.cpu >= BUSY_CORES:
                self.busy_at = now
        elif old is None:
            self.cpu = None                      # a new process: nothing to compare with yet
            self.busy_at = now
            if len(self.beats) > 16:
                self.beats.clear()
        self.beats[pid] = (wall, cpu)

    def _close_step(self, now):
        """the step the run was at is over: how long it took"""
        p = self.progress
        if p and self.step_t0 is not None and 0 <= p["at"] < len(self.durations) and self.durations[p["at"]] is None:
            self.durations[p["at"]] = round(now - self.step_t0, 1)
            if self.pace is not None:
                self.pace.point(p["at"], 1.0, now)

    def _follow(self, text, now=None):
        """the step a run is at, from the stage lines of 'python -m lensrestore run', and the part of that step that is done,
        from the lines of the stage"""
        if not self.steps:
            return
        now = time.time() if now is None else now
        m = STAGE_LINE.match(text)
        if m:
            key = (m.group(1), m.group(2))
            if key in self.steps:
                i = self.steps.index(key)
                if self.tracker is None or i != self.progress["at"]:      # another step (the same step run again keeps what it has)
                    self._close_step(now)
                    self.tracker, self.step_t0, self.doing_t0 = PG.StageTracker(*key), now, now
                    if self.pace is not None:
                        self.pace.begin(i, now)
                self.progress = {"at": i, "total": len(self.steps), "repeat": int(m.group(3) or 1)}
        elif text.rstrip().endswith("] all stages done"):
            self._close_step(now)
            self.progress["at"] = self.progress["total"]
        elif self.tracker is not None:
            words = self.tracker.doing
            self.tracker.feed(STAMP.sub("", text))
            if self.tracker.doing != words:
                self.doing_t0 = now
            for part, kept in self.tracker.take():       # what the step has come to, for the guess of the time that is left
                if self.pace is not None:
                    self.pace.point(self.progress["at"], part, now, kept)

    def _live(self, now):
        """for the page: is the command alive, and how far is the run (lock held)"""
        ago = lambda t: None if t is None else round(max(0.0, now - t), 1)  # noqa: E731
        live = {"sign_s": ago(self.sign_at), "quiet_s": ago(self.line_at), "beats": bool(self.beats),
                "idle_s": ago(self.busy_at) if self.beats else None,      # seconds without a sign of work (None: no beats to tell by)
                "cpu": None if self.cpu is None else round(self.cpu, 2), "last_line": self.last_line[:400]}
        if self.fault:
            live["fault"] = self.fault[:300]
        p = self.progress
        if not (self.steps and p):
            return live
        at, tr = p["at"], self.tracker
        f = tr.fraction if (tr is not None and at < p["total"]) else None
        step_s = ago(self.step_t0) if at < p["total"] else None
        fraction = PG.overall(self.steps, at, f)
        left = self.pace.left(at, f, now) if self.pace is not None else None
        if self.rc is not None and at < p["total"]:
            left = None                          # the run has ended before its last step
        live.update({"fraction": None if fraction is None else round(fraction, 4), "left_s": None if left is None else round(left),
                     "step_fraction": None if f is None else round(f, 4), "doing": tr.doing if tr is not None and at < p["total"] else "",
                     "doing_s": ago(self.doing_t0), "step_s": step_s, "durations": list(self.durations)})
        return live

    def stop(self):
        with self.lock:
            p = self.proc
            if p is None or self.rc is not None:
                return False
            self.stopped = True
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        else:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass

            def hard():
                try:
                    p.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass
            threading.Thread(target=hard, daemon=True).start()
        return True

    def state(self, since=0):
        with self.lock:
            if self.info is None:
                return {"running": False, "kind": None, "run_id": 0}
            since = max(int(since), self.first)
            lines = self.lines[since - self.first:]
            end = self.ended or time.time()
            return {"run_id": self.run_id, "running": self.rc is None, "kind": self.info["kind"], "label": self.info["label"], "job": self.info["job"],
                    "command": self.info["command"], "log": self.info["log"], "elapsed_s": round(end - self.info["started"], 1),
                    "extra": self.info.get("extra"),
                    "rc": self.rc, "stopped": self.stopped, "first": self.first, "next": self.first + len(self.lines),
                    "lines": lines, "progress": dict(self.progress) if self.progress else None,
                    "steps": [[s, r, step_words(s, r)] for s, r in self.steps], "live": self._live(end)}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"       # on Windows it would let another program take the same number

    def __init__(self, port, jobs_dir, token=None):
        super().__init__(("127.0.0.1", int(port)), Handler)
        self.token = token or secrets.token_urlsafe(18)
        self.jobs_dir = Path(jobs_dir).resolve()
        self.runner = Runner()
        self.list_lock = threading.Lock()

    @property
    def port(self):
        return self.server_address[1]

    def url(self):
        return "http://127.0.0.1:%d/?t=%s" % (self.port, self.token)

    # ---- jobs
    def _extra_file(self):
        return self.jobs_dir / "ui_jobs.json"

    def _extra(self):
        try:
            doc = json.loads(self._extra_file().read_text(encoding="utf-8"))
            return [str(x) for x in doc.get("jobs", [])]
        except (OSError, ValueError, AttributeError):
            return []

    def job_files(self):
        out = []
        if self.jobs_dir.is_dir():
            for d in sorted(self.jobs_dir.iterdir(), key=lambda p: p.name.lower()):
                f = d / "job.yaml"
                if d.is_dir() and f.is_file():
                    out.append(f.resolve())
        for s in self._extra():
            p = Path(s)
            if p.is_file() and p.resolve() not in out:
                out.append(p.resolve())
        return out

    def job(self, jid):
        for f in self.job_files():
            if job_id(f) == jid:
                return f
        raise NotFound("작업을 찾지 못했습니다. 목록을 새로 고치십시오.")

    def new_job(self, name):
        name = str(name or "").strip()
        if not JOB_NAME.fullmatch(name):
            raise Bad("작업 이름은 영문, 숫자, -, _ 로 60자까지 씁니다 (예: pair_01)")
        d = self.jobs_dir / name
        if d.exists():
            raise Bad("같은 이름의 작업이 이미 있습니다: %s" % name)
        if not (TEMPLATE / "job.yaml").is_file():
            raise Bad("양식 폴더가 없습니다: %s" % TEMPLATE)
        try:
            self.jobs_dir.mkdir(parents=True, exist_ok=True)
            shutil.copytree(TEMPLATE, d)
        except OSError as ex:
            raise Bad("작업 폴더를 만들지 못했습니다: %s" % ex) from None
        return job_id((d / "job.yaml").resolve())

    def add_job(self, text):
        p = Path(str(text or "").strip().strip('"')).expanduser()
        if p.is_dir():
            p = p / "job.yaml"
        if not p.is_file() or p.suffix.lower() not in (".yaml", ".yml"):
            raise Bad("작업 파일 (.yaml) 이나 job.yaml 이 든 폴더의 경로를 넣으십시오: %s" % text)
        p = p.resolve()
        with self.list_lock:
            have = self._extra()
            if str(p) not in have:
                have.append(str(p))
            try:
                self.jobs_dir.mkdir(parents=True, exist_ok=True)
                self._extra_file().write_text(json.dumps({"jobs": have}, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as ex:
                raise Bad("작업 목록을 저장하지 못했습니다: %s" % ex) from None
        return job_id(p)

    def forget_job(self, jid):
        f = self.job(jid)
        with self.list_lock:
            have = [s for s in self._extra() if Path(s).resolve() != f]
            try:
                self._extra_file().write_text(json.dumps({"jobs": have}, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as ex:
                raise Bad("작업 목록을 저장하지 못했습니다: %s" % ex) from None


def _json(p):
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
    except (OSError, ValueError):
        return None


def _text(p, limit=400_000):
    try:
        return decode(p.read_bytes()[:limit]) if p.is_file() else None
    except OSError:
        return None


def sensor_file(f, values):
    return (f.parent / str(values.get("sensor") or "sensor.yaml")).resolve()


def work_folder(f, values):
    return (f.parent / str(values.get("work") or "work")).resolve()


def job_name(f):
    """a job as the page names it: its folder, and the file when it is not the usual one (two job files can share a folder)"""
    return f.parent.name if f.name == "job.yaml" else "%s (%s)" % (f.parent.name, f.name)


def job_work(f):
    """the work folder of a job file"""
    return work_folder(f, JF.read_values(decode(f.read_bytes()), JF.JOB_FIELDS))


def watch(server, f):
    """every step of the flow with what it has written into the work folder so far; the step a run of this job is at is marked"""
    work = job_work(f)
    steps = WT.steps(work, step_words)
    r = server.runner
    with r.lock:
        live = r.running() and r.info is not None and r.info.get("job") == job_id(f) and r.info["kind"] == "run" and r.progress
        at = r.steps[r.progress["at"]] if live and r.progress["at"] < len(r.steps) else None
    for s in steps:
        s["now"] = at is not None and (s["stage"], s["lens"]) == tuple(at)
    return {"work": str(work), "there": work.is_dir(), "steps": steps}


def sensor_size(f):
    """(width, height) of the sensor of a job in pixels, as its sensor file says; None when the file does not say"""
    values = JF.read_values(decode(f.read_bytes()), JF.JOB_FIELDS)
    v = JF.read_values(_text(sensor_file(f, values)) or "", SIZE_FIELDS)
    try:
        w, h = int(v.get("width_px")), int(v.get("height_px"))
    except (TypeError, ValueError):
        return None
    return (w, h) if w >= NM.PIECE_MIN_SIDE and h >= NM.PIECE_MIN_SIDE else None


def judge_freq(f, work=None):
    """(cycles per pixel, line pairs per millimetre) of the judge frequency: the one the verdict was made at (result/verdict.json),
    while the verdict is not older than the pictures, else the job's (spec.mtf_lp_mm and the pixel size of its sensor file);
    (None, None) when neither can be read"""
    work = job_work(f) if work is None else work
    places, old = VD._verdict(work)
    if places and not old:
        d = VD._json(work / "result" / "verdict.json")
        d = d if isinstance(d, dict) else {}
        spec = d.get("spec") if isinstance(d.get("spec"), dict) else {}
        try:
            cpp, lp = float(d.get("spec_cycles_per_pixel")), float(spec.get("mtf_lp_mm"))
        except (TypeError, ValueError):
            cpp = lp = 0.0
        if 0 < cpp < 0.5 and 0 < lp < 1e4:
            return cpp, lp
    values = JF.read_values(decode(f.read_bytes()), JF.JOB_FIELDS)
    pitch = JF.read_values(_text(sensor_file(f, values)) or "", PITCH_FIELDS).get("pixel_pitch_um")
    try:
        lp, um = float(values.get("mtf_lp_mm")), float(pitch)
    except (TypeError, ValueError):
        return None, None
    if not (0 < lp < 1e4 and 0 < um < 1e3) or not 0 < lp * um / 1000.0 < 0.5:
        return None, None
    return lp * um / 1000.0, lp


def view_meta(f):
    """what the comparison view can show: the test places of the flow, then the pieces of the 'whole' command (a box of the sensor
    as one picture), and what the page needs to offer new pieces"""
    work = job_work(f)
    size = sensor_size(f)
    notes = {}
    sets, whole = FD.offer(work, size, f.parent)
    return {"sets": VD.sets(work, WT.place_words, notes) + sets, "layer_words": VD.LAYER_WORDS, "layers": list(VD.LAYERS),
            "residuals": list(VD.RESIDUALS), "gains": list(VD.GAINS), "scene_words": VD.SCENE_WORDS, "max_side": VD.MAX_SIDE,
            "frame": VD.frame(work) or (list(size) if size else None), "whole": whole,
            "unreadable": notes.get("unreadable") or [], "verdict_old": bool(notes.get("verdict_old"))}


def _box(one):
    """the crop box of a picture request (x0, y0, x1, y1 in the pixels of the picture set); None = the whole set"""
    raw = [one(k) for k in ("x0", "y0", "x1", "y1")]
    if not any(raw):
        return None
    try:
        box = [float(x) for x in raw]
    except ValueError:
        raise Bad("자를 영역은 숫자 네 개 (x0, y0, x1, y1) 로 줍니다") from None
    if not all(-1e7 < x < 1e7 for x in box):
        raise Bad("자를 영역의 숫자가 너무 큽니다")
    return box


def editable(f, values):
    """files of a job the page can show and change as text"""
    folder = f.parent
    out = [f.name]
    sf = sensor_file(f, values)
    if sf.is_file() and inside(sf, folder) and sf.suffix.lower() in (".yaml", ".yml"):
        out.append(sf.relative_to(folder).as_posix())
    for d in ("reference", "materials"):
        q = folder / d
        if q.is_dir():
            out += [d + "/" + x.name for x in sorted(q.iterdir(), key=lambda p: p.name.lower())
                    if x.is_file() and x.suffix.lower() in TEXT_FILES and x.name != "README.txt" and x.stat().st_size <= MAX_TEXT]
    return out


def results(f, values):
    """what the stages have written so far, for the page"""
    work = work_folder(f, values)
    r = {"work": str(work), "work_exists": work.is_dir()}
    res = work / "result"
    r["verdict"] = _json(res / "verdict.json")
    r["pictures"] = sorted(x.name for x in res.glob("*.png")) if res.is_dir() else []
    r["report"] = (res / "report.html").is_file()
    r["lenses"] = {}
    for role in ROLES:
        fit = _json(work / "lenses" / (role + ".fit.json"))
        found = work / "find" / role
        sj = _json(work / "lenses" / (role + ".sheet.json"))
        rc = sj.get("reference_check") if isinstance(sj, dict) else None
        r["lenses"][role] = {
            "sheet": _text(work / "lenses" / (role + ".sheet.txt")),
            "reference": {k: rc.get(k) for k in ("state", "file", "n", "n_off", "n_missed", "lines")} if isinstance(rc, dict) else None,
            "fit": {k: fit.get(k) for k in ("fits", "blocking", "flags")} if isinstance(fit, dict) else None,
            "performance": _text(work / "learn" / role / "performance.md"),
            "compare": _text(work / "learn" / role / "compare.md"),
            "attention": _json(found / "attention.json"),
            "find_pictures": sorted(x.name for x in found.glob("*.chart.png")) if found.is_dir() else []}
    shots = []
    latest = last_chart_find(f.parent)                # each recognition writes its own folder; the page shows the last one
    if latest is not None:
        rel = latest.relative_to(f.parent).as_posix()
        for p in sorted(latest.glob("*.chart.json"), key=lambda p: p.name.lower()):
            d = _json(p) or {}
            q = d.get("quality") or {}
            tg = d.get("targets") or []
            stem = p.name[:-len(".chart.json")]
            shots.append({"name": stem, "chart": d.get("chart_id"), "score": d.get("score"),
                          "found": sum(1 for x in tg if isinstance(x, dict) and x.get("found")), "targets": len(tg),
                          "notes": [k for k in ("low_match", "ambiguous_repeat", "ambiguous_chart") if q.get(k)],
                          "alike": q.get("charts_alike"), "reason": q.get("reason"),
                          "picture": (rel + "/" + stem + ".chart.png") if (latest / (stem + ".chart.png")).is_file() else None})
    r["chart_find"] = shots
    return r


def last_chart_find(folder):
    """the folder of the last chart photo recognition of a job (chart_find/<time>), or None"""
    cf = folder / "chart_find"
    if not cf.is_dir():
        return None
    runs = sorted((d for d in cf.iterdir() if d.is_dir() and any(d.glob("*.chart.json"))), key=lambda d: d.name)
    if runs:
        return runs[-1]
    return cf if any(cf.glob("*.chart.json")) else None


def job_detail(f):
    folder = f.parent
    try:
        text = decode(f.read_bytes())
    except OSError as ex:
        raise Bad("작업 파일을 읽지 못했습니다: %s" % ex) from None
    values = JF.read_values(text, JF.JOB_FIELDS)
    sf = sensor_file(f, values)
    if sf.is_file():
        values.update(JF.read_values(_text(sf) or "", JF.SENSOR_FIELDS))
    else:
        values.update({k: None for k in JF.SENSOR_FIELDS})
    files = {}
    for d in FOLDERS:
        q = folder / d
        files[d] = (sorted((x.name for x in q.iterdir() if x.is_file() and not x.name.startswith(".") and x.name != "README.txt"
                            and not x.name.endswith(".part")), key=str.lower) if q.is_dir() else [])
    return {"id": job_id(f), "name": job_name(f), "file": str(f), "folder": str(folder), "values": values, "files": files,
            "sensor_file": str(sf), "sensor_found": sf.is_file(), "editable": editable(f, values), "results": results(f, values),
            "logs": str(folder / "ui_logs"), "own_materials": JF.own_materials(text)}


def info(server):
    importlib.invalidate_caches()
    pk = [{"module": m, "name": n, "there": importlib.util.find_spec(m) is not None} for m, n in PACKAGES]
    there = {p["module"] for p in pk if p["there"]}
    try:
        from lensrestore.setup_env import _find_smi          # standard library only; also the folders of older drivers
        smi = _find_smi() is not None
    except Exception:  # noqa: BLE001
        smi = shutil.which("nvidia-smi") is not None
    return {"python": "%d.%d.%d" % sys.version_info[:3], "python_ok": sys.version_info >= (3, 12), "executable": sys.executable,
            "venv": sys.prefix != getattr(sys, "base_prefix", sys.prefix), "program": str(PROGRAM), "jobs_dir": str(server.jobs_dir),
            "system": platform.system(), "nvidia_driver": smi, "packages": pk,
            "core_ready": all(m in there for m in CORE), "all_ready": all(p["there"] for p in pk),
            "stages": list(STAGES), "per_lens": list(PER_LENS), "stage_words": STAGE_WORDS}


def command(server, body):
    """the command line of a request from the page: (command, kind, label, job file or None, steps of a run) and, for some kinds,
    a sixth part: what the page should know about the command it started"""
    kind = body.get("kind")
    base = [sys.executable, "-m", "lensrestore"]
    if kind == "check":
        return base + ["check"], kind, "준비 확인", None, None
    if kind == "setup":
        torch = body.get("torch", "auto")
        if torch not in ("auto", "gpu", "cpu"):
            raise Bad("torch 판: auto, gpu, cpu 가운데 하나")
        words = {"auto": "그래픽 카드에 맞춰", "gpu": "GPU 판", "cpu": "CPU 판"}[torch]
        if body.get("reinstall"):                   # the torch that is there does not load, or is the wrong build
            return base + ["setup", "--torch", torch, "--reinstall-torch"], kind, "torch 다시 설치 (%s)" % words, None, None
        return base + ["setup", "--torch", torch], kind, "패키지 설치 (%s)" % words, None, None
    f = server.job(str(body.get("id", "")))
    job = str(f)
    if kind == "design":
        return base + ["stage", job, "design"], kind, "설계 파일 읽기", f, None
    if kind == "run":
        first, last = body.get("first") or "design", body.get("last") or "judge"
        if first not in STAGES or last not in STAGES or STAGES.index(first) > STAGES.index(last):
            raise Bad("시작 단계와 끝 단계를 다시 고르십시오")
        cmd = base + ["run", job, "--from", first, "--to", last]
        dev = str(body.get("device") or "")
        if dev:
            if device_name(dev) is None:
                raise Bad("계산 장치: auto, gpu, cpu 가운데 하나")
            cmd += ["--device", dev]
        what = "전체 흐름" if (first, last) == ("design", "judge") else "%s 부터 %s 까지" % (STAGE_WORDS[first], STAGE_WORDS[last])
        return cmd, kind, what, f, plan(first, last)
    if kind == "whole":                             # a box of the sensor as one picture: taken through both lenses and restored
        try:
            args, what, set_id = FD.command(body, sensor_size(f), f.parent)
        except VD.ViewError as ex:
            raise Bad(str(ex)) from None
        cmd = base + ["whole", job] + args
        dev = str(body.get("device") or "")
        if dev:
            if device_name(dev) is None:
                raise Bad("계산 장치: auto, gpu, cpu 가운데 하나")
            cmd += ["--device", dev]
        return cmd, kind, what, f, list(FD.STEPS), {"set": set_id}
    if kind == "chartfind":
        have = set(job_detail(f)["files"]["chart_photos"])
        photos = body.get("photos") or []
        if not photos or not all(isinstance(p, str) and p in have and Path(p).suffix.lower() in PICTURES for p in photos):
            raise Bad("차트 사진을 하나 이상 고르십시오 (TIFF, PNG, .npy)")
        cmd = base + ["chartfind"] + [str(f.parent / "chart_photos" / p) for p in photos]
        flat = body.get("flat") or ""
        if flat:
            if flat not in have or flat in photos:
                raise Bad("흰 면 사진은 차트 사진과 다른 파일이어야 합니다")
            cmd += ["--flat", str(f.parent / "chart_photos" / flat)]
        size = body.get("size") or "full"
        if size == "full":
            cmd += ["--bin", "4"]
        elif size == "quarter":
            cmd += ["--native-scale", "4"]
        elif size != "as_is":
            raise Bad("사진 크기를 고르십시오")
        if body.get("any_turn"):
            cmd += ["--any-turn"]
        cmd += ["--out", str(f.parent / "chart_find" / time.strftime("%Y%m%d_%H%M%S"))]
        return cmd, kind, "차트 사진 인식 (%d장)" % len(photos), f, None
    if kind == "clean":
        what = body.get("what")
        if what == "results":
            return base + ["clean", job], kind, "결과 지우기 (광선추적 표는 남김)", f, None
        if what == "all":
            return base + ["clean", job, "--all"], kind, "결과 모두 지우기", f, None
        if what in ROLES:
            return base + ["clean", job, "--lens", what], kind, "%s 결과 지우기" % LENS_WORDS[what], f, None
        raise Bad("무엇을 지울지 고르십시오")
    raise Bad("모르는 명령: %s" % kind)


class Handler(BaseHTTPRequestHandler):
    server_version = "lensrestore-ui"

    def log_message(self, fmt, *args):          # the window shows the address and the errors only
        pass

    # ---- checks
    def _host_ok(self):
        return self.headers.get("Host", "") in ("127.0.0.1:%d" % self.server.port, "localhost:%d" % self.server.port)

    def _origin_ok(self):
        o = self.headers.get("Origin")
        return o is None or o in ("http://127.0.0.1:%d" % self.server.port, "http://localhost:%d" % self.server.port)

    def _key(self, query, header_only=False):
        k = self.headers.get("X-Key") or ("" if header_only else (query.get("t") or [""])[0])
        return secrets.compare_digest(k.encode("utf-8"), self.server.token.encode("utf-8"))

    # ---- answers
    def _headers(self, code, ctype, length, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        extra = dict(extra or {})
        self.send_header("X-Frame-Options", extra.pop("X-Frame-Options", "DENY"))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()

    def _send_json(self, code, doc):
        body = json.dumps(doc, ensure_ascii=False, default=str).encode("utf-8")
        self._headers(code, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _send_text(self, code, text, ctype="text/plain; charset=utf-8"):
        body = text.encode("utf-8")
        self._headers(code, ctype, len(body))
        self.wfile.write(body)

    def _drain(self, limit=1 << 20):
        """Before an answer that refuses a request: take what the sender has sent of its body (at most ``limit``
        bytes, without waiting long).  A connection that is closed with unread bytes is reset by Windows, and the
        sender then sees a broken connection instead of the answer."""
        if self.command != "POST" or getattr(self, "_body_read", False):
            return
        self._body_read = True
        try:
            left = min(int(self.headers.get("Content-Length") or 0), limit)
        except ValueError:
            return
        try:
            self.connection.settimeout(0.3)
            while left > 0:
                chunk = self.rfile.read(min(left, 1 << 16))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def _length(self):
        raw = self.headers.get("Content-Length")
        try:
            return None if raw is None else int(raw)
        except ValueError:
            raise Bad("보낸 내용의 크기를 읽지 못했습니다") from None

    def _not_running(self, f, what):
        """changes to a job wait while one of its commands runs (the next stage would find other inputs and stop)"""
        r = self.server.runner
        with r.lock:
            busy = r.running() and r.info is not None and r.info.get("job") == job_id(f)
            label = r.info["label"] if busy else ""
        if busy:
            raise Busy("이 작업의 명령이 돌고 있어 지금은 %s 수 없습니다 (%s). 끝나거나 멈춘 뒤에 하십시오." % (what, label))

    def _body_json(self):
        n = self._length() or 0
        if n < 0 or n > MAX_JSON:
            raise Bad("보낸 내용이 너무 큽니다")
        self._body_read = True
        raw = self.rfile.read(n) if n else b"{}"
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise Bad("보낸 내용을 읽지 못했습니다") from None
        if not isinstance(doc, dict):
            raise Bad("보낸 내용을 읽지 못했습니다")
        return doc

    def _guarded(self, fn):
        try:
            fn()
        except Busy as ex:
            self._drain()
            self._send_json(409, {"error": str(ex)})
        except NotFound as ex:
            self._drain()
            self._send_json(404, {"error": str(ex)})
        except (Bad, JF.FormError) as ex:
            self._drain()
            self._send_json(400, {"error": str(ex)})
        except (ConnectionError, BrokenPipeError):
            pass
        except Exception as ex:  # noqa: BLE001
            traceback.print_exc()
            try:
                self._send_json(500, {"error": "프로그램 오류: %s: %s" % (type(ex).__name__, ex)})
            except OSError:
                pass

    # ---- GET
    def do_GET(self):
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        if not self._host_ok():
            return self._send_text(403, "이 주소로는 열 수 없습니다. 프로그램 창에 나온 주소 (http://127.0.0.1:...) 로 여십시오.")
        if u.path in ("/", "/index.html"):
            if not self._key(q):
                return self._send_text(403, "주소에 열쇠가 없거나 맞지 않습니다. 프로그램 창에 나온 주소를 그대로 여십시오.")
            body = PAGE.read_bytes()
            self._headers(200, "text/html; charset=utf-8", len(body),
                          {"Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                                      "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; "
                                                      "base-uri 'none'; form-action 'none'"})
            return self.wfile.write(body)
        if u.path == "/favicon.ico":
            return self._headers(204, "image/x-icon", 0)
        if not self._key(q):
            return self._send_json(403, {"error": "열쇠가 맞지 않습니다. 프로그램 창에 나온 주소로 다시 여십시오."})
        self._guarded(lambda: self._get(u.path, q))

    def _get(self, path, q):
        s = self.server
        one = lambda k, d="": (q.get(k) or [d])[0]  # noqa: E731
        if path == "/api/info":
            return self._send_json(200, info(s))
        if path == "/api/jobs":
            jobs = [{"id": job_id(f), "name": job_name(f), "file": str(f), "listed": not inside(f, s.jobs_dir)} for f in s.job_files()]
            return self._send_json(200, {"jobs": jobs, "jobs_dir": str(s.jobs_dir)})
        if path == "/api/job":
            return self._send_json(200, job_detail(s.job(one("id"))))
        if path == "/api/run":
            return self._send_json(200, s.runner.state(int(one("since", "0") or 0)))
        if path == "/api/text":
            f = s.job(one("id"))
            p = self._text_path(f, one("p"))
            return self._send_json(200, {"path": one("p"), "text": decode(p.read_bytes()) if p.is_file() else "", "hash": _digest(p)})
        if path == "/files":
            return self._file(s.job(one("id")), one("p"), one("b"))
        if path == "/api/watch":
            return self._send_json(200, watch(s, s.job(one("id"))))
        if path.startswith("/api/view/"):
            return self._view(path, s.job(one("id")), one)
        raise NotFound("없는 주소: %s" % path)

    def _view(self, path, f, one):
        """the comparison pictures: what there is, one picture (a crop of one layer), and the numbers of the residuals"""
        try:
            if path == "/api/view/meta":
                return self._send_json(200, view_meta(f))
            work = job_work(f)
            piece = one("set").startswith("frame:")          # a piece of the 'whole' command (read in parts), else a test place
            if path == "/api/view/stats":
                return self._send_json(200, (FD if piece else VD).stats(work, one("set"), _box(one)))
            if path == "/api/view/look":                   # where a set opens (its finest detail) and the numbers under its pictures
                return self._send_json(200, (FD if piece else VD).look(work, one("set"), *judge_freq(f, work)))
            if path == "/api/view/pic":
                try:
                    gain, side = float(one("gain", "8") or 8), int(float(one("max", "0") or 0))
                except (ValueError, OverflowError):
                    raise Bad("gain 과 max 는 숫자입니다") from None
                extra = None
                if piece:                                    # the page lays the answer over its overview: the box it covers
                    body, box, step = FD.picture(work, one("set"), one("layer"), _box(one), gain, side or VD.MAX_SIDE, with_box=True)
                    extra = {"X-Picture-Box": ",".join(str(q) for q in box), "X-Picture-Step": str(step)}
                else:
                    body = VD.picture(work, one("set"), one("layer"), _box(one), gain, side or VD.MAX_SIDE)
                self._headers(200, "image/png", len(body), extra)
                return self.wfile.write(body)
        except VD.ViewError as ex:
            raise Bad(str(ex)) from None
        raise NotFound("없는 주소: %s" % path)

    def _text_path(self, f, rel):
        values = JF.read_values(decode(f.read_bytes()), JF.JOB_FIELDS)
        if rel not in editable(f, values):
            raise Bad("이 화면에서 고칠 수 있는 파일이 아닙니다: %s" % rel)
        return f if rel == f.name else (f.parent / rel).resolve()

    def _file(self, f, rel, base=""):
        """a file of the job folder, or of its work folder (base 'work'), to show on the page"""
        if base == "work":
            root = work_folder(f, JF.read_values(decode(f.read_bytes()), JF.JOB_FIELDS))
        else:
            root = f.parent
        p = (root / rel).resolve()
        if not rel or not inside(p, root.resolve()) or not p.is_file():
            raise NotFound("파일이 없습니다: %s" % rel)
        ext = p.suffix.lower()
        extra = {}
        if base == "work" and p == (root / REPORT).resolve():
            # the comparison report the judge stage writes: shown as a page, but walled off (no requests, no access to this page)
            ctype = "text/html; charset=utf-8"
            extra["Content-Security-Policy"] = REPORT_CSP
            extra["X-Frame-Options"] = "SAMEORIGIN"
        elif ext in IMAGE_TYPES:
            ctype = IMAGE_TYPES[ext]
        elif ext in PLAIN_TYPES:
            ctype = "text/plain; charset=utf-8"
        else:
            ctype = "application/octet-stream"
            extra["Content-Disposition"] = "attachment"
        size = p.stat().st_size
        self._headers(200, ctype, size, extra)
        with open(p, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, 1 << 20)

    # ---- POST
    def do_POST(self):
        u = urlsplit(self.path)
        q = parse_qs(u.query)
        self._body_read = False
        if not (self._host_ok() and self._origin_ok() and self._key(q, header_only=True)):
            self._drain()
            return self._send_json(403, {"error": "열쇠가 맞지 않거나 다른 곳에서 온 요청입니다."})
        self._guarded(lambda: self._post(u.path, q))

    def _post(self, path, q):
        s = self.server
        one = lambda k, d="": (q.get(k) or [d])[0]  # noqa: E731
        if path == "/api/upload":
            f = s.job(one("id"))
            self._not_running(f, "파일을 넣을")
            return self._send_json(200, self._upload(f, one("dir"), one("name")))
        body = self._body_json()
        if path == "/api/jobs/new":
            return self._send_json(200, {"id": s.new_job(body.get("name"))})
        if path == "/api/jobs/add":
            return self._send_json(200, {"id": s.add_job(body.get("path"))})
        if path == "/api/jobs/forget":
            s.forget_job(str(body.get("id", "")))
            return self._send_json(200, {"ok": True})
        if path == "/api/job/values":
            f = s.job(str(body.get("id", "")))
            self._not_running(f, "설정을 바꿀")
            return self._send_json(200, self._values(f, body.get("values") or {}))
        if path == "/api/text":
            f = s.job(str(body.get("id", "")))
            self._not_running(f, "파일을 고칠")
            return self._send_json(200, self._save_text(f, str(body.get("path", "")), body.get("text"), body.get("hash")))
        if path == "/api/run":
            if s.runner.running():
                raise Busy("다른 명령이 돌고 있습니다. 끝나거나 멈춘 뒤에 하십시오.")
            cmd, kind, label, f, steps, *more = command(s, body)
            logs = (f.parent / "ui_logs") if f is not None else (s.jobs_dir / "ui_logs")
            s.runner.start(cmd, kind, label, job=job_id(f) if f is not None else None, log_dir=logs, steps=steps, extra=more[0] if more else None)
            return self._send_json(200, s.runner.state(0))
        if path == "/api/view/forget":                       # remove one piece of the 'whole' command from the work folder
            f = s.job(str(body.get("id", "")))
            self._not_running(f, "복원 범위를 지울")
            try:
                return self._send_json(200, {"removed": FD.forget(job_work(f), str(body.get("piece", "")))})
            except VD.ViewError as ex:
                raise Bad(str(ex)) from None
        if path == "/api/stop":
            return self._send_json(200, {"stopped": s.runner.stop()})
        if path == "/api/open":
            return self._send_json(200, self._open(s, body))
        if path == "/api/quit":
            s.runner.stop()
            threading.Thread(target=s.shutdown, daemon=True).start()
            return self._send_json(200, {"ok": True})
        raise NotFound("없는 주소: %s" % path)

    def _upload(self, f, sub, name):
        if sub not in FOLDERS:
            raise Bad("넣을 폴더: %s" % ", ".join(FOLDERS))
        name = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
        if (not name or name in (".", "..") or name.startswith(".") or name.endswith((".", " ")) or BAD_FILE_CHARS.search(name)
                or len(name) > 150 or name.lower().endswith(".part") or DEVICE_NAME.match(name)):
            raise Bad("파일 이름을 쓸 수 없습니다: %r (\\ / : * ? \" < > | 와 맨 앞의 점, con, nul, com1 같은 이름은 빼 주십시오)" % name)
        n = self._length()
        if n is None or n < 0:
            raise Bad("파일 크기를 모릅니다")
        if n > MAX_UPLOAD:
            raise Bad("파일이 너무 큽니다 (%.1f GB 까지)" % (MAX_UPLOAD / 2 ** 30))
        folder = f.parent / sub
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / name
        if not inside(dest.resolve(), folder.resolve()):
            raise Bad("파일 이름을 쓸 수 없습니다: %r" % name)
        part = folder / (name + ".part")
        left = n
        self._body_read = True
        try:
            with open(part, "wb") as fh:
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise Bad("파일을 끝까지 받지 못했습니다")
                    fh.write(chunk)
                    left -= len(chunk)
            os.replace(part, dest)
        finally:
            if part.exists():
                try:
                    part.unlink()
                except OSError:
                    pass
        return {"saved": "%s/%s" % (sub, name), "bytes": n}

    def _values(self, f, values):
        if not isinstance(values, dict) or not values:
            raise Bad("바꿀 값이 없습니다")
        job_vals = {k: v for k, v in values.items() if k in JF.JOB_FIELDS and k != "sensor"}
        sen_vals = {k: v for k, v in values.items() if k in JF.SENSOR_FIELDS}
        unknown = [k for k in values if k not in job_vals and k not in sen_vals]
        if unknown:
            raise Bad("화면에서 바꿀 수 없는 항목: %s" % ", ".join(unknown))
        text = decode(f.read_bytes())
        new_job = JF.change(text, JF.JOB_FIELDS, job_vals) if job_vals else None
        new_sensor, sf = None, None
        if sen_vals:
            sf = sensor_file(f, JF.read_values(new_job or text, JF.JOB_FIELDS))
            if not sf.is_file():
                raise Bad("센서 파일이 없습니다: %s" % sf)
            if sf.suffix.lower() not in (".yaml", ".yml"):
                raise Bad("센서 파일은 .yaml 이어야 합니다: %s" % sf)
            new_sensor = JF.change(decode(sf.read_bytes()), JF.SENSOR_FIELDS, sen_vals)
        for p, t in ((f, new_job), (sf, new_sensor)):
            if t is not None:
                _backup(p)
                p.write_text(t, encoding="utf-8", newline="")
        return job_detail(f)

    def _save_text(self, f, rel, text, base_hash):
        if not isinstance(text, str):
            raise Bad("저장할 글이 없습니다")
        if len(text.encode("utf-8")) > MAX_TEXT:
            raise Bad("글이 너무 깁니다")
        p = self._text_path(f, rel)
        if not isinstance(base_hash, str):
            raise Bad("먼저 파일을 여십시오")
        if _digest(p) != base_hash:
            raise Busy("연 뒤에 이 파일이 바뀌었습니다 (설정 저장이나 다른 창). 다시 열어서 고치십시오.")
        if p.suffix.lower() in (".yaml", ".yml"):
            err = JF.yaml_error(text)
            if err:
                raise Bad(err)
        _backup(p)
        p.write_text(text, encoding="utf-8", newline="")
        return {"saved": rel, "hash": _digest(p)}

    def _open(self, s, body):
        which = body.get("what")
        if which == "jobs":
            p = s.jobs_dir
            p.mkdir(parents=True, exist_ok=True)
        elif which == "jobs_logs":                 # the logs of setup and check
            p = s.jobs_dir / "ui_logs"
            if not p.is_dir():
                raise Bad("아직 없는 폴더입니다: %s" % p)
        else:
            f = s.job(str(body.get("id", "")))
            values = JF.read_values(decode(f.read_bytes()), JF.JOB_FIELDS)
            places = {"job": f.parent, "work": work_folder(f, values), "result": work_folder(f, values) / "result",
                      "logs": f.parent / "ui_logs", "chart_find": f.parent / "chart_find"}
            places.update({d: f.parent / d for d in FOLDERS})
            if which not in places:
                raise Bad("열 폴더를 고르십시오")
            p = places[which]
            if not p.is_dir():
                raise Bad("아직 없는 폴더입니다: %s" % p)
        if sys.platform == "darwin" and any(part.lower().endswith(".app") for part in Path(p).parts):
            raise Bad("앱 안의 폴더는 열지 않습니다: %s" % p)      # 'open' would start the app
        open_folder(p)
        return {"opened": str(p)}


def _close(fh):
    try:
        fh.close()
    except OSError:
        pass
    return None


def _digest(p):
    """what a file held when the page read it: a save is refused when the file changed in between"""
    try:
        return hashlib.sha1(p.read_bytes()).hexdigest() if p.is_file() else ""
    except OSError:
        return ""


def _backup(p):
    if p is not None and p.is_file():
        try:
            shutil.copy2(p, p.with_name(p.name + ".bak"))
        except OSError:
            pass


def open_folder(p):
    """show a folder in the file manager of this computer"""
    p = str(p)
    if os.name == "nt":
        os.startfile(p)  # noqa: S606  (a folder of the user's own job)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", p])
    else:
        subprocess.Popen(["xdg-open", p])


def _write_private(path, text):
    """a file only this user can read (on Windows the folder's rights apply)"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def _alive(port):
    """a page of this program answers at this number on this computer"""
    try:
        c = http.client.HTTPConnection("127.0.0.1", int(port), timeout=1.5)
        c.request("GET", "/favicon.ico", headers={"Host": "127.0.0.1:%d" % int(port)})
        r = c.getresponse()
        r.read()
        c.close()
        return (r.getheader("Server") or "").startswith(Handler.server_version)
    except (OSError, ValueError, http.client.HTTPException):
        return False


def already_open(jobs_dir):
    """the address of the page that is already open for this jobs folder, or None"""
    try:
        doc = json.loads((Path(jobs_dir) / STATE_FILE).read_text(encoding="utf-8"))
        port, token = int(doc["port"]), str(doc["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return "http://127.0.0.1:%d/?t=%s" % (port, token) if _alive(port) else None


def _forget_state(jobs_dir, token):
    p = Path(jobs_dir) / STATE_FILE
    try:
        if json.loads(p.read_text(encoding="utf-8")).get("token") == token:
            p.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def open_page(url):
    """open the page in the web browser; returns a temporary folder to remove at the end, or None.  On Linux the address (with its
    key) goes through a file only this user can read, not on a command line that other users of the computer can see; without a
    graphical session nothing is opened (a text browser would take over this window)."""
    if sys.platform.startswith("linux"):
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            print("화면 없는 접속이라 브라우저를 열지 않습니다. 이 컴퓨터의 브라우저로 위 주소를 여십시오.", flush=True)
            return None
        d = tempfile.mkdtemp(prefix="lensrestore_ui_")
        page = Path(d) / "open.html"
        u = html.escape(url, quote=True)
        _write_private(page, '<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=%s"><a href="%s">lensrestore</a>\n' % (u, u))
        webbrowser.open(page.as_uri())
        return d
    webbrowser.open(url)
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m lensrestore ui", description="프로그램 화면을 웹 브라우저에 엽니다 (이 컴퓨터 안에서만)")
    ap.add_argument("--port", type=int, help="주소의 번호 (기본 %d, 쓰이고 있으면 비어 있는 번호; 0 = 비어 있는 번호)" % DEFAULT_PORT)
    ap.add_argument("--jobs", default=str(PROGRAM / "jobs"), help="작업 폴더들을 두는 곳 (기본: 프로그램 폴더의 jobs)")
    ap.add_argument("--no-browser", action="store_true", help="브라우저를 열지 않음 (주소만 알림)")
    ap.add_argument("--token", help=argparse.SUPPRESS)          # a fixed key, for automatic checks
    a = ap.parse_args(argv)
    if os.name != "nt":
        os.umask(0o077)                     # job folders hold the user's own design files: readable by this user only
    jobs = Path(a.jobs).resolve()
    if a.port is None:
        url = already_open(jobs)
        if url:                             # started twice: one page, one command at a time
            print("화면이 이미 열려 있습니다. 그 화면을 다시 엽니다: %s" % url, flush=True)
            if not a.no_browser:
                open_page(url)              # (on Linux its small private file stays in the temporary folder: the browser may read it late)
            return 0
    server = None
    for port in ([a.port] if a.port is not None else [DEFAULT_PORT, 0]):
        try:
            server = Server(port, jobs, a.token)
            break
        except OSError as ex:
            why = ex
    if server is None:
        print("화면을 열지 못했습니다: %s. 다른 번호로: python -m lensrestore ui --port 0" % why)
        return 1
    url = server.url()
    print("lensrestore 화면: %s" % url, flush=True)
    print("브라우저가 열리지 않으면 위 주소를 브라우저에 붙여 넣으십시오. 끝내려면 화면의 '끝내기' 단추나 이 창에서 Ctrl+C.", flush=True)
    if a.port is None and server.port != DEFAULT_PORT and _alive(DEFAULT_PORT):
        print("주의: 다른 작업 폴더의 lensrestore 화면이 이미 열려 있습니다. 계산을 두 개 함께 돌리지 마십시오.", flush=True)
    try:
        _write_private(jobs / STATE_FILE, json.dumps({"port": server.port, "token": server.token, "pid": os.getpid()}))
    except OSError:
        pass

    def bye(*_):
        raise KeyboardInterrupt
    for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), bye)
            except (OSError, ValueError):
                pass
    tmp = []
    if not a.no_browser:
        threading.Timer(0.6, lambda: tmp.append(open_page(url))).start()
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        if server.runner.stop():
            print("돌던 명령을 멈췄습니다.", flush=True)
        server.server_close()
        _forget_state(jobs, server.token)
        for d in tmp:
            if d:
                shutil.rmtree(d, ignore_errors=True)
    print("화면을 닫았습니다.", flush=True)
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
