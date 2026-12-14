# -*- coding: utf-8 -*-
"""Keeps the computer from going to sleep while a long command runs.

A locked screen does not stop the program, but a computer that goes to sleep after some idle minutes does: the
calculation then waits until the computer wakes up.  While the commands 'run', 'whole' and 'stage' run, the system is
asked not to sleep for being idle.  The screen may still turn off and lock, and a laptop whose lid is closed may still
go to sleep (that is the user's own choice).  No setting of the computer is changed: the request ends with the command.

    with keep_awake(say):          # say: where to tell that the request was made (None: tell nothing)
        ...

Windows: SetThreadExecutionState (as video players do).  macOS: caffeinate -i -w <this process>.  Linux:
systemd-inhibit --what=sleep, held by a small shell that ends with this process (a desktop that decides about sleep in its
own session manager may not follow it).  Elsewhere, or when the system refuses: nothing (the command runs as before)."""
import contextlib
import os
import shutil
import subprocess
import sys
import time

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
TOLD = "실행하는 동안 이 컴퓨터가 잠들지 않게 요청했습니다 (화면은 꺼지거나 잠겨도 계산은 이어집니다; 노트북 덮개를 닫으면 잠들 수 있습니다)"


def _windows():
    import ctypes
    f = ctypes.windll.kernel32.SetThreadExecutionState
    f.argtypes = [ctypes.c_uint]
    f.restype = ctypes.c_uint
    if not f(ES_CONTINUOUS | ES_SYSTEM_REQUIRED):
        return None
    return lambda: f(ES_CONTINUOUS)


def _helper(cmd, settle=0.3):
    """a small program that holds the request while it runs; None when it cannot start or ends at once (refused)"""
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    time.sleep(settle)
    if p.poll() is not None:
        return None

    def undo():
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
    return undo


def _macos():
    exe = shutil.which("caffeinate")
    return None if exe is None else _helper([exe, "-i", "-w", str(os.getpid())])


def _linux():
    exe = shutil.which("systemd-inhibit")
    if exe is None:
        return None
    watch = "while kill -0 %d 2>/dev/null; do sleep 20; done" % os.getpid()      # ends with this process, also when it is killed
    # only sleep is held off: the screen may still blank and lock as the user set it
    return _helper([exe, "--what=sleep", "--who=lensrestore", "--why=a calculation is running", "--mode=block", "sh", "-c", watch])


def start(platform=None):
    """ask the system not to sleep; returns the function that ends the request, or None (nothing could be asked)"""
    platform = platform or sys.platform
    try:
        if platform == "win32":
            return _windows()
        if platform == "darwin":
            return _macos()
        if platform.startswith("linux"):
            return _linux()
    except Exception:  # noqa: BLE001  (a system that does not answer: the command runs as before)
        return None
    return None


@contextlib.contextmanager
def keep_awake(say=None, platform=None):
    """the body runs with the request made (yields True) or without it (False)"""
    undo = start(platform)
    if undo is not None and say is not None:
        say(TOLD)
    try:
        yield undo is not None
    finally:
        if undo is not None:
            try:
                undo()
            except Exception:  # noqa: BLE001
                pass
