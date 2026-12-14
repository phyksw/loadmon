# -*- coding: utf-8 -*-
"""The checkpoints of the lens-table build: a finished phase is kept, found again, replaced by a later one, and removed at the end;
when the stage's time is used up the build stops right after keeping a phase."""
import numpy as np
import pytest

from lensrestore.engine.optrender import stash


def test_a_phase_is_kept_and_found_again(tmp_path, monkeypatch):
    monkeypatch.delenv("LENSRESTORE_STAGE_SECONDS", raising=False)
    key = stash.key_of("lens", {"pitch": 2.0}, [1, 2, 3])
    st = stash.Stash(tmp_path, key, log=lambda *a: None)
    assert st.latest(("A", "B")) == (None, None)
    x, gone = np.arange(5.0), 1
    del gone
    st.save("A", stash.pick(locals(), ("x", "gone")))
    name, kept = stash.Stash(tmp_path, key, log=lambda *a: None).latest(("A", "B"))
    assert name == "A" and list(kept) == ["x"] and np.array_equal(kept["x"], x)
    st.save("B", {"y": 2}, earlier=("A",))
    name, kept = st.latest(("A", "B"))
    assert name == "B" and kept == {"y": 2}
    assert [f.name for f in (tmp_path / "build_phases").iterdir()] == ["%s_B.pkl" % key]
    st.clear()
    assert not (tmp_path / "build_phases").exists()


def test_other_inputs_never_meet_an_old_phase(tmp_path, monkeypatch):
    monkeypatch.delenv("LENSRESTORE_STAGE_SECONDS", raising=False)
    stash.Stash(tmp_path, stash.key_of("lens", 1), log=lambda *a: None).save("A", {"x": 1})
    assert stash.Stash(tmp_path, stash.key_of("lens", 2), log=lambda *a: None).latest(("A",)) == (None, None)
    assert stash.key_of("lens", {"a": 1, "b": 2}) == stash.key_of("lens", {"b": 2, "a": 1})


def test_the_build_stops_after_a_kept_phase_when_time_is_used_up(tmp_path, monkeypatch):
    monkeypatch.setenv("LENSRESTORE_STAGE_SECONDS", "0")
    st = stash.Stash(tmp_path, "k", log=lambda *a: None)
    with pytest.raises(stash.OutOfTime):
        st.save("A", {"x": 1})
    assert st.latest(("A",)) == ("A", {"x": 1})            # kept before stopping
    monkeypatch.setenv("LENSRESTORE_STAGE_SECONDS", "100000")
    st.save("B", {"x": 2}, earlier=("A",))                  # plenty of time: goes on


def test_no_folder_means_no_checkpoints(monkeypatch):
    monkeypatch.setenv("LENSRESTORE_STAGE_SECONDS", "0")
    st = stash.Stash(None, "k")
    st.save("A", {"x": 1})                                  # nothing kept, nothing stopped
    assert st.latest(("A",)) == (None, None)
    st.clear()


def test_a_cut_off_file_is_calculated_again(tmp_path, monkeypatch):
    monkeypatch.delenv("LENSRESTORE_STAGE_SECONDS", raising=False)
    st = stash.Stash(tmp_path, "k", log=lambda *a: None)
    st.save("A", {"x": 1})
    st.save("B", {"x": 2})
    (tmp_path / "build_phases" / "k_B.pkl").write_bytes(b"\x80\x05cut")
    assert st.latest(("A", "B")) == ("A", {"x": 1})


def test_pieces_of_a_loop_are_kept_exactly_and_never_stop_the_stage(tmp_path, monkeypatch):
    monkeypatch.setenv("LENSRESTORE_STAGE_SECONDS", "0")         # the stage's time is used up: keeping a piece still goes on
    st = stash.Stash(tmp_path, "k", log=lambda *a: None)
    ch = stash.Chunks(st, ("pupil", [0.0, 0.5], 15, 96))
    assert ch.load(0) is None
    piece = {"W": np.arange(6, dtype=np.float32).reshape(2, 3) / 7, "T": np.array([0.1, 0.2])}
    ch.save(0, piece)
    got = stash.Chunks(stash.Stash(tmp_path, "k"), ("pupil", [0.0, 0.5], 15, 96)).load(0)
    assert set(got) == {"W", "T"} and all(got[k].dtype == piece[k].dtype and np.array_equal(got[k], piece[k]) for k in piece)
    assert stash.Chunks(st, ("pupil", [0.0, 0.6], 15, 96)).load(0) is None       # other inputs of the loop
    assert stash.Chunks(stash.Stash(tmp_path, "other"), ("pupil", [0.0, 0.5], 15, 96)).load(0) is None
    f = next((tmp_path / "build_phases").glob("*_piece_0.npz"))
    f.write_bytes(f.read_bytes()[:40])                            # cut off by a stop: calculated again
    assert ch.load(0) is None
    st.clear()
    assert not (tmp_path / "build_phases").exists()
    nowhere = stash.Chunks(stash.Stash(None, "k"), "x")           # no folder: nothing kept
    nowhere.save(0, piece)
    assert nowhere.load(0) is None and stash.Chunks(None, "x").load(1) is None


def test_the_pieces_go_when_their_phase_is_kept(tmp_path, monkeypatch):
    monkeypatch.delenv("LENSRESTORE_STAGE_SECONDS", raising=False)
    st = stash.Stash(tmp_path, "k", log=lambda *a: None)
    other = stash.Stash(tmp_path, "j", log=lambda *a: None)
    st.save("A", {"x": 1})
    stash.Chunks(st, "loop").save(0, {"a": np.zeros(3)})
    stash.Chunks(other, "loop").save(0, {"a": np.ones(3)})
    (tmp_path / "build_phases" / "k_A.tmp").write_bytes(b"cut")    # left by a stop while a phase was written
    assert len(list((tmp_path / "build_phases").glob("*_piece_*"))) == 2
    st.save("B", {"x": 2}, earlier=("A",))
    left = sorted(f.name for f in (tmp_path / "build_phases").iterdir())
    assert left == sorted(["j_%s_piece_0.npz" % stash.key_of("loop"), "k_A.tmp", "k_B.pkl"])   # another stash keeps its own
    assert stash.Chunks(other, "loop").load(0)["a"].tolist() == [1.0, 1.0, 1.0]
