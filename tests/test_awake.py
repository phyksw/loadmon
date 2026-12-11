# -*- coding: utf-8 -*-
"""While a long command runs, the computer is asked not to go to sleep; the request ends with the command."""
import sys

import pytest

from lensrestore import awake as AW


def test_the_request_is_made_told_once_and_ended(monkeypatch):
    calls = []
    monkeypatch.setattr(AW, "_windows", lambda: (calls.append("on"), lambda: calls.append("off"))[1])
    with AW.keep_awake(calls.append, platform="win32") as on:
        assert on and calls == ["on", AW.TOLD]
    assert calls == ["on", AW.TOLD, "off"]
    calls.clear()
    with pytest.raises(RuntimeError):                       # also when the command stops with an error
        with AW.keep_awake(None, platform="win32"):
            raise RuntimeError("stage failed")
    assert calls == ["on", "off"]


def test_a_system_that_refuses_or_does_not_answer_changes_nothing(monkeypatch):
    said = []
    monkeypatch.setattr(AW, "_windows", lambda: None)
    with AW.keep_awake(said.append, platform="win32") as on:
        assert not on
    monkeypatch.setattr(AW, "_windows", lambda: 1 / 0)
    with AW.keep_awake(said.append, platform="win32") as on:
        assert not on
    with AW.keep_awake(said.append, platform="plan9") as on:
        assert not on
    assert said == []
    monkeypatch.setattr(AW.shutil, "which", lambda name: None)  # no helper program on macOS / Linux
    assert AW.start("darwin") is None and AW.start("linux") is None


def test_a_helper_program_holds_the_request_and_is_ended():
    undo = AW._helper([sys.executable, "-c", "import time; time.sleep(60)"])
    assert undo is not None
    undo()
    assert AW._helper([sys.executable, "-c", "pass"], settle=2.0) is None       # ended at once: refused
    assert AW._helper(["no-such-program-anywhere"]) is None


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows request itself")
def test_windows_takes_the_request():
    undo = AW.start()
    assert undo is not None
    assert undo() != 0                                     # the request is ended (the system says what it was before)
