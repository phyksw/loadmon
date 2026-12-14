# -*- coding: utf-8 -*-
"""The page's view of a piece (lensrestore/ui/framedata.py): a box of the sensor as one picture set whose arrays are read in parts.
The pieces here are written by hand in the format of lensrestore/whole.py, with known values."""
import io
import json

import numpy as np
import pytest
from PIL import Image

from lensrestore.ui import framedata as FD
from lensrestore.ui import viewdata as VD

BOX = [1024, 1024, 1536, 1408]                 # 512 x 384 pixels, two tiles side by side
SLIM_BOX = [960, 944, 1600, 1472]
NAME = "texture_1024-1024-1536-1408"


def scene_at(xs, ys, level=0.4):
    x, y = np.asarray(xs, np.float64)[None, :], np.asarray(ys, np.float64)[:, None]
    return np.stack([level + 0.2 * np.sin(x / (31.0 + 7 * c)) * np.cos(y / (47.0 - 5 * c)) for c in range(3)]).astype(np.float32)


def make_piece(work, name=NAME, box=BOX, tiles_done=(True, False), arrays=True, plan=True, scene="texture"):
    """a piece of two tiles: the left one restored (after = target + 1 % of white, before = target + 5 %), the right one as given"""
    d = work / "whole" / name
    d.mkdir(parents=True)
    (d / "request.json").write_text(json.dumps({"format": 1, "scene": scene, "box": box, "core": 256, "sensor": [4000, 3000], "asked": "day 1, 10:00:00"}),
                                    encoding="utf-8")
    if not plan:
        return d
    mid = (box[0] + box[2]) // 2
    cores = [[box[0], box[1], mid, box[3]], [mid, box[1], box[2], box[3]]]
    doc = {"format": 1, "key": "k1", "scene": scene, "box": box, "slim_box": SLIM_BOX,
           "tiles": [{"core": c, "window": [c[0] - 64, c[1] - 80, c[2] + 64, c[3] + 64], "seen": 1.0, "skip": None} for c in cores],
           "shots": {"target": [box], "slim": [SLIM_BOX]}}
    (d / "plan.json").write_text(json.dumps(doc), encoding="utf-8")
    write_state(d, tiles_done)
    if arrays:
        h, w = box[3] - box[1], box[2] - box[0]
        target = scene_at(np.arange(box[0], box[2]), np.arange(box[1], box[3]))
        seen = np.zeros((h, w), np.uint8)
        after, before = np.zeros_like(target), np.zeros_like(target)
        for c, ok in zip(cores, tiles_done):
            if ok:
                sl = (slice(None), slice(0, h), slice(c[0] - box[0], c[2] - box[0]))
                after[sl], before[sl] = target[sl] + 0.01, target[sl] + 0.05
                seen[:, c[0] - box[0]:c[2] - box[0]] = 1
        np.save(d / "target.npy", target)
        np.save(d / "slim.npy", scene_at(np.arange(SLIM_BOX[0], SLIM_BOX[2]), np.arange(SLIM_BOX[1], SLIM_BOX[3]), level=0.3))
        np.save(d / "before.npy", before)
        np.save(d / "after.npy", after)
        np.save(d / "plain.npy", after)
        np.save(d / "seen.npy", seen)
    return d


def write_state(d, tiles_done, done=None):
    st = {"key": "k1", "shots": {"target": [True], "slim": [True]}, "tiles": list(tiles_done), "restore_key": "r", "seconds": {"target": 3.0, "slim": 5.0, "restore": 20.0},
          "done": all(tiles_done) if done is None else done, "seam": None}
    if st["done"]:
        st.update({"shown": 1.0, "seam_pct": {"max": 0.021, "rms": 0.004, "values": 4608}})
    (d / "state.json").write_text(json.dumps(st), encoding="utf-8")


def shown(png):
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGB"))


def as_shown(a):
    """linear light as the page shows it"""
    return (255.0 * np.clip(a, 0.0, 1.0) ** (1.0 / 2.2) + 0.5).astype(np.uint8).transpose(1, 2, 0)


# ------------------------------------------------------------------------------------------------------------------ listing
def test_the_pieces_of_a_work_folder_are_listed_with_how_far_they_are(tmp_path):
    make_piece(tmp_path)
    make_piece(tmp_path, name="edge_0-0-4000-3000", box=[0, 0, 4000, 3000], arrays=False, plan=False, scene="edge")
    (tmp_path / "whole" / "Not A Piece").mkdir()
    (tmp_path / "whole" / "texture_0-0-64-64").mkdir()                                  # no request
    other = tmp_path / "whole" / "texture_0-0-128-128"
    other.mkdir()
    (other / "request.json").write_text(json.dumps({"format": 99, "scene": "texture", "box": [0, 0, 128, 128]}), encoding="utf-8")
    sets, rows = FD.listing(tmp_path)
    assert sorted(r["name"] for r in rows) == ["edge_0-0-4000-3000", NAME]
    row = next(r for r in rows if r["name"] == NAME)
    assert row["tiles"] == [1, 2] and row["shots"] == {"target": [1, 1], "slim": [1, 1]} and not row["done"] and row["has"] and row["planned"]
    assert not row["whole"] and "부분 512 x 384" in row["place_words"] and row["scene_words"] == VD.SCENE_WORDS["texture"]
    assert row["bytes"] > 5 * 3 * 4 * 512 * 384 and row["speed"] is None and row["shown"] is None
    whole = next(r for r in rows if r["name"] == "edge_0-0-4000-3000")
    assert whole["whole"] and "전체 영상" in whole["place_words"] and not whole["planned"] and not whole["has"] and whole["tiles"] == [0, 0]
    assert [s["id"] for s in sets] == ["frame:" + NAME]                                # only what has something to show
    s = sets[0]
    assert s["kind"] == "frame" and s["place"] == "box:1024-1024-1536-1408" and s["scene"] == "texture" and (s["w"], s["h"]) == (512, 384)
    assert s["layers"] == ["raw", "before", "after", "plain", "target", "res_after", "res_before"] and s["box_native"] == BOX
    assert not s["judged"] and s["piece"]["name"] == NAME


def test_layers_appear_as_the_piece_is_made_and_the_stamp_follows(tmp_path):
    d = make_piece(tmp_path, tiles_done=(False, False))
    sets, rows = FD.listing(tmp_path)
    assert sets[0]["layers"] == ["raw", "target"] and rows[0]["tiles"] == [0, 2]      # the pictures are there, nothing restored yet
    first = sets[0]["stamp"]
    write_state(d, (True, False))
    sets, _rows = FD.listing(tmp_path)
    assert "after" in sets[0]["layers"] and sets[0]["stamp"] != first
    write_state(d, (True, True))
    _sets, rows = FD.listing(tmp_path)
    assert rows[0]["done"] and rows[0]["shown"] == 1.0 and rows[0]["seam_pct"]["max"] == 0.021
    assert rows[0]["speed"] == {"shot": round(8.0 / ((512 * 384 + 640 * 528) / 1e6), 2), "restore": round(20.0 / (512 * 384 / 1e6), 2)}
    (d / "state.json").write_text(json.dumps({"key": "another plan", "tiles": [True, True], "done": True}), encoding="utf-8")
    _sets, rows = FD.listing(tmp_path)
    assert rows[0]["tiles"] == [0, 2] and not rows[0]["done"]                          # a state of another plan says nothing
    assert FD.listing(tmp_path / "nowhere") == ([], [])


def test_a_picture_scene_is_named_by_its_file(tmp_path):
    make_piece(tmp_path, name="pic-street-0a1b2c_0-0-512-384", box=[0, 0, 512, 384], scene="picture:pictures/My Street.jpg", arrays=False)
    _sets, rows = FD.listing(tmp_path)
    assert rows[0]["scene_words"] == "사진: My Street.jpg"


# ----------------------------------------------------------------------------------------------------------------- pictures
def test_a_layer_is_shown_whole_cropped_and_reduced(tmp_path):
    make_piece(tmp_path, tiles_done=(True, True))
    sid = "frame:" + NAME
    target = scene_at(np.arange(BOX[0], BOX[2]), np.arange(BOX[1], BOX[3]))
    full = shown(FD.picture(tmp_path, sid, "target"))
    assert full.shape == (384, 512, 3) and np.abs(full.astype(int) - as_shown(target).astype(int)).max() <= 1
    crop = shown(FD.picture(tmp_path, sid, "target", [100, 50, 300, 250]))
    assert crop.shape == (200, 200, 3) and np.array_equal(crop, full[50:250, 100:300])
    small = shown(FD.picture(tmp_path, sid, "target", None, 8.0, 128))
    assert small.shape == (96, 128, 3)                                                  # block means by 4
    want = as_shown(target.reshape(3, 96, 4, 128, 4).mean(axis=(2, 4)))
    assert np.abs(small.astype(int) - want.astype(int)).max() <= 1
    odd = shown(FD.picture(tmp_path, sid, "target", [3, 5, 510, 380], 8.0, 128))        # a box that the factor does not divide
    assert odd.shape == (375 // 4, 507 // 4, 3)
    raw = shown(FD.picture(tmp_path, sid, "raw"))                                       # the slim-lens picture: the same sensor pixels
    slim = scene_at(np.arange(BOX[0], BOX[2]), np.arange(BOX[1], BOX[3]), level=0.3)
    assert raw.shape == (384, 512, 3) and np.abs(raw.astype(int) - as_shown(slim).astype(int)).max() <= 1
    res = shown(FD.picture(tmp_path, sid, "res_after", None, 8.0))
    assert set(np.unique(res)) <= {147, 148, 149}                                       # mid grey + 8 x 1 % of white
    assert set(np.unique(shown(FD.picture(tmp_path, sid, "res_before", None, 2.0)))) <= {152, 153, 154}     # + 2 x 5 %
    assert set(np.unique(shown(FD.picture(tmp_path, sid, "res_after", None, 7.0)))) <= {147, 148, 149}       # a gain that is not offered: 8


def test_what_is_not_restored_is_hatched_in_the_restored_layers_only(tmp_path):
    make_piece(tmp_path, tiles_done=(True, False))
    sid = "frame:" + NAME
    for layer in ("after", "before", "plain", "res_after", "res_before"):
        a = shown(FD.picture(tmp_path, sid, layer))
        assert set(np.unique(a[:, 256:])) == {26, 43}, layer                           # the tile that is not done yet
        assert not (set(np.unique(a[:, :256])) & {26, 43}), layer
    for layer in ("target", "raw"):
        assert len(np.unique(shown(FD.picture(tmp_path, sid, layer))[:, 256:])) > 20
    half = shown(FD.picture(tmp_path, sid, "after", None, 8.0, 128))
    assert set(np.unique(half[:, 64:])) == {26, 43} and not (set(np.unique(half[:, :64])) & {26, 43})


def test_what_cannot_be_shown_is_said_in_words(tmp_path):
    d = make_piece(tmp_path, tiles_done=(False, False))
    sid = "frame:" + NAME
    for set_id, layer in ((sid, "after"), (sid, "res_after"), (sid, "nothing"), ("frame:texture_0-0-64-64", "target"), ("frame:../x", "target"),
                          ("frame", "target"), ("place:d00:texture", "target")):
        with pytest.raises(VD.ViewError):
            FD.picture(tmp_path, set_id, layer)
    with pytest.raises(VD.ViewError):
        FD.picture(tmp_path, sid, "target", [10, 10, 10, 40])
    with pytest.raises(VD.ViewError):
        FD.picture(tmp_path, sid, "target", ["a", 0, 5, 5])
    np.save(d / "target.npy", np.zeros((3, 100, 100), np.float32))                      # being made again with another size
    with pytest.raises(VD.ViewError):
        FD.picture(tmp_path, sid, "target")
    (d / "target.npy").write_bytes(b"cut off")
    with pytest.raises(VD.ViewError):
        FD.picture(tmp_path, sid, "target")


def test_a_piece_can_be_read_while_a_stage_writes_it_and_the_answer_follows_the_state(tmp_path):
    d = make_piece(tmp_path, tiles_done=(True, False))
    sid = "frame:" + NAME
    writer = np.load(d / "after.npy", mmap_mode="r+")
    seen = np.load(d / "seen.npy", mmap_mode="r+")
    one = FD.picture(tmp_path, sid, "after")
    assert FD.picture(tmp_path, sid, "after") is one                                    # kept while nothing has changed
    writer[:, :, 256:] = 0.5
    seen[:, 256:] = 1
    writer.flush()
    seen.flush()
    write_state(d, (True, True))                                                        # the stage notes the tile: another stamp
    two = shown(FD.picture(tmp_path, sid, "after"))
    assert not (set(np.unique(two)) & {26, 43}) and abs(int(two[10, 300, 0]) - int(255 * 0.5 ** (1 / 2.2) + 0.5)) <= 1
    del writer, seen
    assert FD.forget(tmp_path, NAME) and not d.exists() and not FD.forget(tmp_path, NAME)
    with pytest.raises(VD.ViewError):
        FD.forget(tmp_path, "../" + NAME)


# ------------------------------------------------------------------------------------------------------------------ numbers
def test_the_numbers_count_the_restored_pixels_only(tmp_path):
    d = make_piece(tmp_path, tiles_done=(True, False))
    sid = "frame:" + NAME
    s = FD.stats(tmp_path, sid)
    assert s["box"] == [0, 0, 512, 384] and s["seen_pct"] == 50.0
    assert all(abs(x - 1.0) < 1e-3 for x in s["after"]["rms_pct"] + s["after"]["max_pct"]) and abs(s["after"]["rms_all_pct"] - 1.0) < 1e-3
    assert all(abs(x - 5.0) < 1e-3 for x in s["before"]["rms_pct"]) and abs(s["left"] - 0.2) < 1e-3
    right = FD.stats(tmp_path, sid, [300, 0, 500, 100])
    assert right["seen_pct"] == 0.0 and right["after"] is None and right["before"] is None and right["left"] is None
    part = FD.stats(tmp_path, sid, [200, 10, 300, 110])
    assert part["box"] == [200, 10, 300, 110] and part["seen_pct"] == 56.0 and abs(part["after"]["rms_all_pct"] - 1.0) < 1e-3
    assert FD.stats(tmp_path, sid) is s                                                 # kept
    write_state(d, (False, False))
    none = FD.stats(tmp_path, sid)
    assert none["after"] is None and none["seen_pct"] is None                           # nothing restored: nothing to compare


def test_large_boxes_are_read_in_bands(tmp_path, monkeypatch):
    make_piece(tmp_path, tiles_done=(True, True))
    sid = "frame:" + NAME
    whole = shown(FD.picture(tmp_path, sid, "after", None, 8.0, 256))
    numbers = FD.stats(tmp_path, sid, [1, 2, 500, 380])
    monkeypatch.setattr(FD, "VALUES", 3 * 512 * 10)                                     # ten rows at a time
    FD.PICTURES.items.clear()
    FD.NUMBERS.items.clear()
    assert np.array_equal(shown(FD.picture(tmp_path, sid, "after", None, 8.0, 256)), whole)
    again = FD.stats(tmp_path, sid, [1, 2, 500, 380])
    assert again is not numbers and again == numbers


# ------------------------------------------------------------------------------------------------------------------ removal
def test_a_piece_whose_file_is_being_read_is_removed_when_the_reader_lets_go(tmp_path):
    """where a mapped file cannot be deleted (Windows) the removal waits for the reader instead of leaving half a piece"""
    import threading
    import time
    d = make_piece(tmp_path, tiles_done=(True, True))
    held = [np.load(d / "target.npy", mmap_mode="r")]

    def let_go():
        time.sleep(1.0)
        held.clear()

    t = threading.Thread(target=let_go)
    t.start()
    try:
        assert FD.forget(tmp_path, NAME) and not d.exists()
    finally:
        t.join()


def test_a_removal_that_cannot_finish_keeps_the_piece_in_the_list(tmp_path, monkeypatch):
    d = make_piece(tmp_path, tiles_done=(True, True))
    cls, real = type(d), type(d).unlink

    def unlink(self, *args, **kw):
        if self.name == "target.npy":
            raise PermissionError("held by another program")
        return real(self, *args, **kw)

    monkeypatch.setattr(cls, "unlink", unlink)
    monkeypatch.setattr(FD, "FORGET_SECONDS", 0.3)
    with pytest.raises(VD.ViewError) as ex:
        FD.forget(tmp_path, NAME)
    assert "지우기를 다시" in str(ex.value)
    assert (d / "request.json").is_file() and (d / "target.npy").is_file() and not (d / "after.npy").exists()
    assert [r["name"] for r in FD.listing(tmp_path)[1]] == [NAME]                        # still listed: it can be removed again
    monkeypatch.setattr(cls, "unlink", real)
    assert FD.forget(tmp_path, NAME) and not d.exists()


def test_the_page_and_the_command_mark_a_learned_lens_alike(tmp_path):
    from lensrestore import whole as WH
    assert WH.learned_marks(tmp_path) == FD.learned_marks(tmp_path) == {"target": None, "slim": None}
    for n, role in enumerate(("target", "slim")):
        f = tmp_path / "learn" / role
        f.mkdir(parents=True)
        (f / "state.json").write_text(json.dumps({"lens": role, "n": n}), encoding="utf-8")
    one = WH.learned_marks(tmp_path)
    assert one == FD.learned_marks(tmp_path) and all(one.values()) and one["target"] != one["slim"]
    (tmp_path / "learn" / "slim" / "state.json").write_text(json.dumps({"lens": "slim", "n": 22, "again": True}), encoding="utf-8")
    two = WH.learned_marks(tmp_path)
    assert two == FD.learned_marks(tmp_path) and two["slim"] != one["slim"] and two["target"] == one["target"]


def test_a_row_says_which_settings_its_tiles_were_restored_with(tmp_path):
    d = make_piece(tmp_path, tiles_done=(True, True))
    assert FD.listing(tmp_path)[1][0]["made_with"] is None                               # a piece of an earlier version says nothing
    st = json.loads((d / "state.json").read_text(encoding="utf-8"))
    st["made_with"] = {"mtf_lp_mm": 60, "side_lobe_clamp": False}
    (d / "state.json").write_text(json.dumps(st), encoding="utf-8")
    assert FD.listing(tmp_path)[1][0]["made_with"] == {"mtf_lp_mm": 60.0, "side_lobe_clamp": False, "strength": "ramp"}   # a record from before the choice = ramp
    st["made_with"] = {"mtf_lp_mm": "sixty"}
    (d / "state.json").write_text(json.dumps(st), encoding="utf-8")
    assert FD.listing(tmp_path)[1][0]["made_with"] is None


def test_the_settings_file_of_a_range_is_not_a_started_restoration_step(tmp_path):
    """the whole-picture command writes work/restore/slim.conf.json: the flow's restoration step has not run because of it"""
    from lensrestore.ui import watch as WT
    (tmp_path / "restore").mkdir()
    (tmp_path / "restore" / "slim.conf.json").write_text("{}", encoding="utf-8")
    assert WT._restore(tmp_path, WT.place_words)["state"] == "none"
    (tmp_path / "restore" / "slim.npz.part").write_bytes(b"x")                            # something of the step itself
    assert WT._restore(tmp_path, WT.place_words)["state"] == "part"
