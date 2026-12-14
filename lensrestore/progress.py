# -*- coding: utf-8 -*-
"""How far a run is (standard library only: the page reads it before any package is installed).

Two kinds of lines are printed only when a command was started by the page (the environment variable LENSRESTORE_PAGE holds the
number of seconds between two signs of life); the page takes them out of the output it shows:

  [beat] PID WALL CPU       from a thread of the working process: it is alive, and how much processor time it has used
  [progress] K/N TEXT       K of the N parts of the stage are done

Everything else is read from the lines the stages print anyway (StageTracker).  The part of a stage that is done only moves on a
line of the stage: nothing here advances by the clock, so a bar that stands still means that no new line has come."""
import os
import re
import sys
import threading
import time

PAGE_ENV = "LENSRESTORE_PAGE"
BEAT = re.compile(r"\[beat\] (\d+) ([0-9]+(?:\.[0-9]+)?) ([0-9]+(?:\.[0-9]+)?)\s*$")
MARK = re.compile(r"^\[progress\] (\d+(?:\.\d+)?)/(\d+)(?: (.*))?$")

#: seconds each stage took for one pair of lenses on one computer (prepare ... scenes: per lens).  Only their ratios are used, and
#: only for the bar of the whole run and the first guess of the time left; the guess follows the run's own speed as soon as it has one.
WEIGHT = {"design": 8.0, "prepare": 510.0, "charts": 46.0, "find": 13.0, "windows": 354.0, "learn": 490.0, "scenes": 68.0,
          "restore": 330.0, "judge": 9.0,           # restore: the default way 'edge' (about 1.6 times the time of 'ramp')
          # the 'whole' command (a box of the sensor as one picture): its three steps grow with the box, so only their ratio counts
          # (measured on one computer: about 14 s for a million pixels of pictures, about 210 s for a million pixels restored the
          # default way, about 120 s with 'ramp')
          "frame": 40.0, "whole": 350.0}
DEFAULT_WEIGHT = 60.0
N_CHARTS = 4                 # charts of the standard set (used until the stage names its own number)
N_WINDOW_SETS = 12           # window captures of the standard set: 4 charts in focus, 2 of them at 4 more focus steps


def interval():
    """seconds between two signs of life; 0 when the command was not started by the page"""
    try:
        v = float(os.environ.get(PAGE_ENV, "") or 0.0)
    except ValueError:
        return 0.0
    return v if v > 0 else 0.0


def start_beat():
    """signs of life from this process until it ends (the thread does not keep the process alive).  Called by the commands that
    do the work themselves; 'run' only waits for its stages and stays silent, so that a stage whose process is gone or frozen is
    seen.  A beat says that the process is alive and how much processor time it has used: a process that is alive but waits for
    something that never comes still beats, and the page tells it by its processor use standing still."""
    if not interval():
        return None
    t0, pid = time.time(), os.getpid()

    def loop():
        while True:
            every = interval()
            if not every:                # no page any more
                return
            try:
                sys.stdout.write("[beat] %d %.1f %.2f\n" % (pid, time.time() - t0, time.process_time()))
                sys.stdout.flush()
            except Exception:  # noqa: BLE001  (the output is closed: the process is ending)
                return
            time.sleep(every)
    th = threading.Thread(target=loop, name="lensrestore-beat", daemon=True)
    th.start()
    return th


def mark(done, total, text=""):
    """K of N parts of this stage are done (said to the page only).  K may lie between two whole numbers: all parts computed
    but the file not written yet is not 'N of N'"""
    if interval():
        k = ("%.3f" % max(0.0, float(done))).rstrip("0").rstrip(".")
        print("[progress] %s/%d%s" % (k, int(total), " " + str(text) if text else ""), flush=True)


def split_beat(line):
    """(the line without a sign of life at its end, (pid, wall seconds, processor seconds) or None).  The sign is written by
    another thread, so it can land at the end of a line that was being printed."""
    m = BEAT.search(line)
    if not m:
        return line, None
    return line[:m.start()], (int(m.group(1)), float(m.group(2)), float(m.group(3)))


WIDE_SPOT = "이 렌즈는 어느 화각의 점 크기가 가장 큰 번짐 창보다 크게 계산됩니다 (확인표의 [판독 점검] 을 보십시오)"


class StageTracker:
    """the part of one stage that is done (0..1; None until a line says something) and what it is doing now, in words"""

    WINDOW_SET = re.compile(r"\[capture\] (\S+) dz ([+-]?\d+(?:\.\d+)?) um \(")
    OUT_OF_TIME = re.compile(r"\[capture\] (\S+): time budget ")

    def __init__(self, stage, lens=None):
        self.stage, self.lens = stage, lens
        self.fraction = None
        self.doing = ""
        self.points = []                 # (fraction, kept) of every step forward since take()
        self._count = 0
        self._sets = set()               # the window sets that have printed their line (a stage that is continued prints them again)
        self._last_set = None            # the set whose line came last, when that line was its first
        self._groups = 0
        self._first_group = True         # no group line yet since the stage, or a continued pass of it, began
        self._total = 0                  # the number of parts the stage itself has named (a mark)
        self._wide = False               # the table build has said that a field of the lens is blurred beyond the largest window

    def at(self, fraction, doing=None, kept=False):
        """never back: a stage that is run again prints its finished parts once more.  kept: this part was there from an earlier
        run (read from a file, not computed now), so it says nothing about how fast this run goes"""
        f = max(0.0, min(1.0, float(fraction)))
        if self.fraction is not None and f < self.fraction:
            return
        if self.fraction is None or f > self.fraction:
            self.points.append((f, bool(kept)))
        self.fraction = f
        if doing is not None:
            self.doing = doing

    def take(self):
        """the steps forward since the last call, oldest first: [(fraction, kept)]"""
        out, self.points = self.points, []
        return out

    def feed(self, line):
        """one output line of the stage; True when the fraction or the words changed"""
        before = (self.fraction, self.doing)
        m = MARK.match(line.strip())
        if m:
            k, n = float(m.group(1)), max(int(m.group(2)), 1)
            self._total = n
            self.at(k / n, (m.group(3) or "").strip() or None)
        else:
            fn = getattr(self, "_" + self.stage, None)
            if fn is not None:
                fn(line)
        return (self.fraction, self.doing) != before

    # ---- the lines of the stages (formats of the engine; a line that is not known changes nothing)
    def _prepare(self, s):
        if "[optrender.tables]" not in s and "tables ready" not in s:
            return
        quiet = "동공 자료를 계산하는 중 (이 구간은 몇 분 동안 새 줄이 없습니다)"
        if "spectral selection (cached)" in s:
            self.at(0.15, "주광선과 주변 광량 표를 만드는 중", kept=True)
        elif "spectral selection: counts" in s:
            self.at(0.15, "주광선과 주변 광량 표를 만드는 중")
        elif "spectral selection" in s:
            # the lines of a colour (R, G, B) name it: the size of its grid over the stop, its tries, kept from an earlier run
            m = re.search(r"spectral selection ([RGB]):", s)
            k = "RGB".index(m.group(1)) if m else -1
            self._wide = self._wide or "larger than the largest" in s        # a field of this lens is computed as very blurred
            self.at(0.04 if k < 0 else 0.045 + 0.035 * k,
                    "색마다 쓸 파장을 고르는 중" + ("" if k < 0 else " (3색 가운데 %d번째)" % (k + 1)) + (": " + WIDE_SPOT if self._wide else ""),
                    kept="kept from an earlier run" in s)
        elif "geometric r99.9" in s and "larger than the largest" in s:
            self._wide = True
            self.at(self.fraction or 0.0, WIDE_SPOT)
        elif "continuing after phase A" in s:                # the tables of an earlier run: what follows is computed now
            self.at(0.34, "화각 마디를 다듬는 중 (곧 몇 분 동안 새 줄이 없는 구간이 옵니다)", kept=True)
        elif "continuing after phase B" in s:
            self.at(0.71, "MTF 가 빨리 변하는 화각을 다듬는 중", kept=True)
        elif "continuing after phase C" in s:
            self.at(0.96, "번짐 표를 만드는 중", kept=True)
        elif "chief+RI tables:" in s:
            self.at(0.34, "화각 마디를 다듬는 중 (곧 몇 분 동안 새 줄이 없는 구간이 옵니다)")
        elif "node refinement round" in s:
            # the silent part begins after the last round, and that round does not always say that it is the last
            self.at(0.36, quiet if ", 0 split" in s else "화각 마디를 다듬는 중 (곧 몇 분 동안 새 줄이 없는 구간이 옵니다)")
        elif "pupil bundles:" in s:
            # the rays over the stop on a finer grid, a piece of field nodes at a time (a piece kept from an earlier run comes at once)
            m = re.search(r"(\d+) of (\d+) field nodes", s)
            k, n = (int(m.group(1)), int(m.group(2))) if m else (0, 1)
            self.at(0.36 + 0.35 * min(k, n) / max(n, 1), "동공 자료를 계산하는 중 (화각 마디 %d / %d)" % (k, n) + (": " + WIDE_SPOT if self._wide else ""),
                    kept="kept from an earlier run" in s)
        elif "pupil grid" in s:
            self.at(0.36, quiet)
        elif "pupil data:" in s:
            self.at(0.71, "MTF 가 빨리 변하는 화각을 다듬는 중")
        elif "MTF refinement round" in s:
            m = re.search(r"round (\d+)", s)
            k = int(m.group(1)) if m else 0
            after = lambda j: 0.71 if j < 0 else min(0.94, 0.71 + 0.26 * (1.0 - 0.5 ** (j + 1)))     # noqa: E731  (after round j)
            piece = re.search(r": (\d+) of (\d+) intervals tested", s)
            if piece:                                       # a piece of the round (the round's own line follows its last piece)
                a, n = int(piece.group(1)), int(piece.group(2))
                self.at(after(k - 1) + (after(k) - after(k - 1)) * min(a, n) / max(n, 1),
                        "MTF 가 빨리 변하는 화각을 다듬는 중 (%d회차, 구간 %d / %d)" % (k + 1, a, n), kept="kept from an earlier run" in s)
            else:
                done = ", 0 split" in s
                self.at(0.96 if done else after(k), "번짐 표를 만드는 중" if done else "MTF 가 빨리 변하는 화각을 다듬는 중")
        elif "PSF tables:" in s:
            self.at(0.98, "표를 정리하는 중")
        elif "tables done" in s:                            # the tables file is written after this line (minutes for a large lens)
            self.at(0.99, "표를 파일에 쓰는 중 (큰 렌즈는 몇 분 걸릴 수 있습니다)")
        elif "tables ready" in s:
            self.at(1.0, "")
        if self._wide and self.doing and WIDE_SPOT not in self.doing:    # said until the step ends
            self.doing += ": " + WIDE_SPOT

    def _charts(self, s):
        if "[capture]" in s and "preview(s)" in s:
            self._count += 1
            n = max(self._total or N_CHARTS, self._count)
            self.at(min(0.92, 0.05 + 0.87 * self._count / n), "차트 %d장 촬영함%s" % (self._count, " (모두 %d장)" % n if self._total else ""))
        elif "preview: complete" in s:
            self.at(1.0, "")

    def _windows(self, s):
        m = self.WINDOW_SET.search(s) if " windows" in s else None
        if m:
            key = (m.group(1), m.group(2))               # one set = one chart at one focus step
            self._last_set = None
            if key in self._sets:
                return                                   # its line came before: a stage that is continued prints the finished sets again
            self._sets.add(key)
            self._last_set = key
            n = len(self._sets)
            # ', 0 windows': nothing was shot for this set now (it was there from an earlier run)
            self.at(min(0.97, n / max(N_WINDOW_SETS, n)), "창 묶음 %d개 촬영함 (차트와 초점 단계마다 한 묶음)" % n, kept=", 0 windows" in s)
            return
        m = self.OUT_OF_TIME.search(s)
        if m:
            # the time ran out inside the set whose line came last: it is not finished, and the next pass prints it again when it is
            # (the bar stays where it is, the count does not run ahead)
            if self._last_set is not None and self._last_set[0] == m.group(1):
                self._sets.discard(self._last_set)
            self._last_set = None
        elif "windows: complete" in s:
            self.at(1.0, "")

    def _find(self, s):
        if ": 차트 " in s or "알아보지 못" in s:
            self._count += 1
            n = max(self._total or N_CHARTS, self._count)
            self.at(min(0.95, 0.2 + 0.75 * self._count / n), "차트 %d장 인식함" % self._count)
        elif "NOT recognised" in s:                        # the stage ends without having done its work: the bar does not fill
            self.doing = "알아보지 못한 차트가 있습니다 (이 단계는 끝나지 않았습니다)"
        elif "charts recognised" in s:
            self.at(1.0, "")

    LEARN = (("load_views", 0.01, "차트 표적을 읽는 중"), ("ri_bootstrap", 0.025, "차트 표적을 읽는 중"), ("tokens1", 0.03, "왜곡과 색별 위치를 학습하는 중"),
             ("geometry_A", 0.04, "왜곡과 색별 위치를 학습하는 중"), ("tokens2", 0.045, "왜곡과 색별 위치를 학습하는 중"),
             ("micro_dot_tokens", 0.055, "왜곡과 색별 위치를 학습하는 중"), ("geometry_B", 0.16, "주변 광량을 학습하는 중"),
             ("ri_final", 0.17, "번짐 (선명도) 을 학습하는 중"), ("psf_template", 0.175, "번짐 (선명도) 을 학습하는 중"))

    def _learn(self, s):
        if s.startswith("[learn_v3] "):
            name = s[len("[learn_v3] "):].split(":", 1)[0]
            for key, f, words in self.LEARN:
                if name == key:
                    self.at(f, words)
        elif "geometry / shading stage read from the cache" in s:
            self.at(0.17, "번짐 (선명도) 을 학습하는 중", kept=True)
        elif re.match(r"^\d+ radius groups", s):
            self._groups = int(s.split(" ", 1)[0])
            self._first_group = True
        elif s.startswith("group ") and " r=" in s:
            m = re.match(r"^group (\d+) r=", s)
            if m and self._groups:
                k, n = int(m.group(1)), self._groups
                part = lambda j: min(0.99, 0.175 + 0.815 * j / n)  # noqa: E731
                if self._first_group and k > 0:          # the groups before this one were fitted by an earlier pass or run
                    self.at(part(k), kept=True)
                self._first_group = False
                self.at(part(k + 1), "번짐 (선명도) 학습: 화면 반경 묶음 %d / %d" % (min(k + 1, n), n))
        elif "learning status ok" in s:
            self.at(1.0, "")


def weight(stage):
    return WEIGHT.get(stage, DEFAULT_WEIGHT)


def overall(steps, at, step_fraction):
    """the part of the whole run that is done (None without steps): the usual seconds of the finished steps and of the done part
    of the step the run is at, against those of all its steps.

    steps: the (stage, lens) steps of the run; at: the step it is at (len(steps) when all are done); step_fraction: the part of
    that step that is done, or None."""
    n = len(steps)
    if not n:
        return None
    w = [weight(s) for s, _lens in steps]
    total = sum(w)
    at = max(0, min(int(at), n))
    if at >= n:
        return 1.0
    f = min(1.0, max(0.0, step_fraction or 0.0))
    return (sum(w[:at]) + w[at] * f) / total if total > 0 else None


class Pace:
    """How fast this run goes against the usual seconds of its steps (WEIGHT), for the guess of the time that is left.

    A sample is a stretch of this run in which a step moved from one part of its work to a later part: the seconds that took
    against the seconds it usually takes.  No sample: the first sign of a step (the start of its process, and whatever was there
    from an earlier run), a part the step says it kept, and a stretch that came far faster than usual (kept parts print at once).
    Between two signs of a step the guess only counts down: the clock runs on while the part that is done stands."""
    FAST = 0.1                           # a stretch more than ten times faster than usual was not computed now
    ENOUGH = 40.0                        # usual seconds of samples before anything is said

    def __init__(self, steps):
        self.w = [weight(s) for s, _lens in steps]
        self.took = self.used = 0.0      # seconds of the samples, and the usual seconds of the same stretches
        self.i = None                    # the step of the last point
        self.f = self.t = None           # the part of that step that was done at the point, and when
        self.t0 = None                   # when that step began

    def begin(self, i, now):
        """step i begins (not called when the same step is continued: it keeps its points)"""
        self.i, self.f, self.t, self.t0 = i, None, None, now

    def point(self, i, fraction, now, kept=False):
        """step i has come to this part of its work (1.0: it is over)"""
        if not 0 <= i < len(self.w):
            return
        f = max(0.0, min(1.0, float(fraction)))
        if self.i != i or self.f is None:                # the first sign of this step in this run: where it stands, no sample
            self.i, self.f, self.t = i, f, now
            return
        if f <= self.f:
            return
        usual, took = self.w[i] * (f - self.f), now - self.t
        if not kept and took >= self.FAST * usual:
            self.took, self.used = self.took + took, self.used + usual
        self.f, self.t = f, now

    def speed(self):
        """seconds of this run for one usual second; None until enough is known"""
        return self.took / self.used if self.used >= self.ENOUGH else None

    def left(self, at, fraction, now):
        """a guess of the seconds left with the run at step 'at' and this part of that step done; None when nothing can be said"""
        n = len(self.w)
        if at >= n:
            return 0.0
        s = self.speed()
        if s is None or at < 0:
            return None
        f = min(1.0, max(0.0, fraction or 0.0))
        cur = s * self.w[at] * (1.0 - f)
        since = self.t if (self.i == at and self.t is not None) else (self.t0 if self.i == at else None)
        if since is not None:                            # the seconds since the last sign of this step (or since it began)
            cur = max(0.0, cur - max(0.0, now - since))
        return cur + s * sum(self.w[at + 1:])
