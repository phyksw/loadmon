# -*- coding: utf-8 -*-
"""A box of the sensor as one picture (lensrestore/whole.py): the tiles cover the box once, every window fits the restoration,
the pictures and the restoration are kept tile by tile and continue after a stop, and neighbouring tiles are compared.

The lenses here are stand-ins: a 'lens' that only shifts the picture, a renderer that paints a known function of the pixel position
and a 'restoration' that shifts back.  So every result is known exactly, and what is tested is the bookkeeping."""
import json
from types import SimpleNamespace

import numpy as np
import pytest

from lensrestore import pipeline as P
from lensrestore import whole as WH

W, H = 4000, 3000


def lens():
    return SimpleNamespace(sensor=SimpleNamespace(width_px=W, height_px=H), n_channels=3, psf=SimpleNamespace(field_r=None))


def shift_lens(monkeypatch, dx=0.0, dy=0.0, scale=1.0):
    """the slim lens shows the object point of target pixel (x, y) at (cx + (x - cx) * scale + dx, ...)"""
    from lensrestore.engine.restoration.v1 import remap as RM

    def positions(_ls, _lt, _ch, xs, ys, grid_px=8.0):
        xs, ys = np.asarray(xs, float), np.asarray(ys, float)
        px = np.broadcast_to(((W - 1) / 2 + (xs - (W - 1) / 2) * scale + dx)[None, :], (len(ys), len(xs))).copy()
        py = np.broadcast_to(((H - 1) / 2 + (ys - (H - 1) / 2) * scale + dy)[:, None], (len(ys), len(xs))).copy()
        return px, py
    monkeypatch.setattr(RM, "remap_positions", positions)


# ------------------------------------------------------------------------------------------------------------------ the box
def test_a_box_is_moved_outward_to_the_grid_and_kept_inside_the_sensor():
    assert WH.snap([1001, 1003, 1500, 1400], W, H) == [992, 992, 1504, 1408]
    assert WH.snap([-50, -50, 300, 5000], W, H) == [0, 0, 304, 3000]               # the lower edge of the sensor is not on the grid
    assert WH.snap(["16", 32.4, 4000, 3000], W, H) == [16, 32, 4000, 3000]
    for bad in ([0, 0, 40, 400], [3990, 0, 4100, 400], [5000, 5000, 6000, 6000], [0, 0, 100], "box", None, [0, 0, "a", 5]):
        with pytest.raises(SystemExit):
            WH.snap(bad, W, H)


def test_a_side_is_cut_into_nearly_equal_parts_on_the_grid():
    for a0, a1, most in ((0, 3000, 768), (0, 4000, 768), (992, 1504, 768), (16, 1550, 768), (0, 3000, 128), (1024, 2048, 384), (0, 1534, 768)):
        parts = WH._split(a0, a1, most)
        assert parts[0][0] == a0 and parts[-1][1] == a1
        assert all(b == c for (_a, b), (c, _d) in zip(parts, parts[1:]))              # no gap, no overlap
        assert all(0 < b - a <= most for a, b in parts)
        assert all(a % WH.GRID == 0 for a, _b in parts)
        assert max(b - a for a, b in parts) - min(b - a for a, b in parts) <= 2 * WH.GRID + (a1 % WH.GRID)


def test_the_names_of_scenes_and_pieces():
    assert WH.scene_slug("texture") == "texture" and WH.scene_slug("edge") == "edge"
    a, b = WH.scene_slug("picture:pictures/My Street 01.JPG"), WH.scene_slug("picture:other/My Street 01.JPG")
    assert a.startswith("pic-my-street-01-") and b.startswith("pic-my-street-01-") and a != b      # two files of one name stay apart
    assert WH.NAME.match(WH.piece_name("picture:사진/거리.png", [0, 0, 4000, 3000]))
    assert WH.piece_name("texture", [992, 992, 1504, 1408]) == "texture_992-992-1504-1408"
    for bad in ("flat", "picture:", "", None, "Texture"):
        with pytest.raises(SystemExit):
            WH.scene_slug(bad)


# -------------------------------------------------------------------------------------------------------------------- tiles
def check_plan(plan, box):
    paint = np.zeros((box[3] - box[1], box[2] - box[0]), np.int32)
    for t in plan["tiles"]:
        c = t["core"]
        assert box[0] <= c[0] < c[2] <= box[2] and box[1] <= c[1] < c[3] <= box[3]
        assert c[0] % WH.GRID == 0 and c[1] % WH.GRID == 0
        paint[c[1] - box[1]:c[3] - box[1], c[0] - box[0]:c[2] - box[0]] += 1
        w = t["window"]
        if w is None:
            assert t["skip"] in ("outside", "apart")
            continue
        assert t["skip"] is None and 0.0 < t["seen"] <= 1.0
        assert 0 <= w[0] < w[2] <= W and 0 <= w[1] < w[3] <= H
        assert w[0] % WH.GRID == 0 and w[1] % WH.GRID == 0                           # every window starts on the same grid
        assert (w[2] % WH.GRID == 0 or w[2] == W) and (w[3] % WH.GRID == 0 or w[3] == H)
        assert max(w[2] - w[0], w[3] - w[1]) <= P.MAX_WINDOW_PX
        assert w[0] <= max(c[0] - WH.SURROUND, 0) and w[1] <= max(c[1] - WH.SURROUND, 0)
        assert w[2] >= min(c[2] + WH.SURROUND, W) and w[3] >= min(c[3] + WH.SURROUND, H)
    assert (paint == 1).all()                                                         # every pixel of the box belongs to one core
    wins = [t["window"] for t in plan["tiles"] if t["window"]]
    for role, area in (("target", [box]), ("slim", wins)):
        shots = plan["shots"][role]
        for a in area:                                                                # the pictures cover what is read from them
            got = sum(max(0, min(a[2], s[2]) - max(a[0], s[0])) * max(0, min(a[3], s[3]) - max(a[1], s[1])) for s in shots)
            assert got == (a[2] - a[0]) * (a[3] - a[1])
        assert all(s[2] - s[0] <= WH.SHOT and s[3] - s[1] <= WH.SHOT for s in shots)
    return wins


def test_the_tiles_of_the_whole_sensor_cover_it_once(monkeypatch):
    shift_lens(monkeypatch, dx=6.0, dy=-4.0, scale=0.9)
    plan = WH.make_plan(lens(), lens(), [0, 0, W, H], WH.CORE_MAX, W, H)
    wins = check_plan(plan, [0, 0, W, H])
    assert len(wins) == len(plan["tiles"]) >= 24
    sb = plan["slim_box"]
    assert sb[0] >= 0 and sb[2] <= W and all(sb[0] <= w[0] and sb[1] <= w[1] and sb[2] >= w[2] and sb[3] >= w[3] for w in wins)


def test_a_window_holds_the_place_where_the_slim_lens_shows_its_core(monkeypatch):
    shift_lens(monkeypatch, dx=90.0, dy=-70.0)
    box = [1024, 1024, 2048, 1792]
    plan = WH.make_plan(lens(), lens(), box, 384, W, H)
    check_plan(plan, box)
    for t in plan["tiles"]:
        c, w = t["core"], t["window"]
        assert w[0] <= c[0] - WH.SURROUND and w[2] >= c[2] + WH.SURROUND + 90
        assert w[1] <= c[1] - WH.SURROUND - 70 and w[3] >= c[3] + WH.SURROUND


def test_a_core_whose_window_would_be_too_large_is_cut_smaller(monkeypatch):
    shift_lens(monkeypatch, dx=200.0)
    box = [1024, 1024, 2560, 1792]
    plan = WH.make_plan(lens(), lens(), box, WH.CORE_MAX, W, H)
    check_plan(plan, box)
    assert len(plan["tiles"]) > 2 and all(t["window"] for t in plan["tiles"])        # 768 + 2 x 64 + 200 pixels do not fit one window
    shift_lens(monkeypatch, dx=1500.0)                                                # the two lenses put the place too far apart
    far = WH.make_plan(lens(), lens(), [512, 1024, 1024, 1536], 512, W, H)
    assert all(t["skip"] == "apart" and t["window"] is None and (t["core"][2] - t["core"][0]) <= WH.CORE_MIN for t in far["tiles"])
    check_plan(far, [512, 1024, 1024, 1536])
    assert far["slim_box"] is None and far["shots"]["slim"] == []


def test_what_the_slim_lens_does_not_show_is_left_out(monkeypatch):
    shift_lens(monkeypatch, scale=3.0)                                                # the slim lens shows the middle of the scene only
    plan = WH.make_plan(lens(), lens(), [0, 0, W, H], WH.CORE_MAX, W, H)
    check_plan(plan, [0, 0, W, H])
    skips = [t["skip"] for t in plan["tiles"]]
    assert "outside" in skips and None in skips
    corner = next(t for t in plan["tiles"] if t["core"][0] == 0 and t["core"][1] == 0)
    assert corner["skip"] == "outside" and corner["seen"] == 0.0


# ------------------------------------------------------------------------------------------------------------------- pieces
def fake_job(tmp_path, clamp=True):
    (tmp_path / "sensor.yaml").write_text("name: s\npixel_pitch_um: 2.0\nwidth_px: %d\nheight_px: %d\n" % (W, H), encoding="utf-8")
    (tmp_path / "job.yaml").write_text("work: work\n", encoding="utf-8")
    return SimpleNamespace(path=tmp_path / "job.yaml", work=tmp_path / "work", sensor_file=tmp_path / "sensor.yaml", compute={"device": "cpu"},
                           spec={"mtf_lp_mm": 60.0}, restore={"side_lobe_clamp": clamp, "strength": "ramp"}, time_left=lambda: 999.0)


def test_a_request_is_checked_and_written_once(tmp_path):
    job = fake_job(tmp_path)
    name = WH.request(job, "texture", [1001, 1003, 1500, 1400], 256)
    assert name == "texture_992-992-1504-1408"
    f = job.work / "whole" / name / "request.json"
    first = json.loads(f.read_text(encoding="utf-8"))
    assert first["box"] == [992, 992, 1504, 1408] and first["core"] == 256 and first["scene"] == "texture" and first["format"] == WH.FORMAT
    stamp = f.stat().st_mtime_ns
    assert WH.request(job, "texture", [992, 992, 1504, 1408], 256) == name and f.stat().st_mtime_ns == stamp       # the same request: untouched
    assert WH.request(job, "edge") == "edge_0-0-4000-3000"                                                         # no box: the whole sensor
    for scene, box, core in (("texture", [0, 0, 20, 20], None), ("texture", None, 100), ("texture", None, 1024), ("flat", None, None)):
        with pytest.raises(SystemExit):
            WH.request(job, scene, box, core)
    with pytest.raises(SystemExit):
        WH.folder(job, "../elsewhere")


def test_a_picture_must_lie_in_the_job_folder_and_be_a_picture(tmp_path):
    from PIL import Image
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    job = fake_job(job_dir)
    (job_dir / "pictures").mkdir()
    Image.new("RGB", (300, 100), (128, 128, 128)).save(job_dir / "pictures" / "street.png")
    Image.new("RGB", (30, 10)).save(tmp_path / "outside.png")
    (job_dir / "pictures" / "notes.txt").write_text("x", encoding="utf-8")
    name = WH.request(job, "picture:pictures/street.png", [0, 0, 512, 512])
    assert name.startswith("pic-street-") and json.loads((job.work / "whole" / name / "request.json").read_text(encoding="utf-8"))["scene"] == "picture:pictures/street.png"
    for bad in ("picture:../outside.png", "picture:pictures/notes.txt", "picture:pictures/none.png"):
        with pytest.raises(SystemExit):
            WH.request(job, bad, [0, 0, 512, 512])
    a = WH.picture_array(job_dir / "pictures" / "street.png", W, H)
    assert a.shape == (100, 133, 3) and a.dtype == np.float32                         # cut around its centre to the shape of the sensor
    assert abs(float(a.mean()) - ((128 / 255 + 0.055) / 1.055) ** 2.4) < 1e-4         # the sRGB curve taken off
    Image.new("RGB", (50, 200), (255, 0, 0)).save(job_dir / "pictures" / "tall.png")
    assert WH.picture_array(job_dir / "pictures" / "tall.png", W, H).shape == (38, 50, 3)
    (job_dir / "pictures" / "broken.png").write_bytes(b"not a picture")
    with pytest.raises(SystemExit):
        WH.picture_array(job_dir / "pictures" / "broken.png", W, H)


def test_an_array_file_is_kept_when_it_fits_and_made_new_when_not(tmp_path):
    a, new = WH._open(tmp_path / "a.npy", (3, 8, 8))
    assert new and a.shape == (3, 8, 8) and a.dtype == np.float32
    a[:] = 2.0
    a.flush()
    del a
    a, new = WH._open(tmp_path / "a.npy", (3, 8, 8))
    assert not new and float(a.min()) == 2.0
    del a
    a, new = WH._open(tmp_path / "a.npy", (3, 8, 16))                                 # another shape: a new file
    assert new and a.shape == (3, 8, 16)
    del a
    (tmp_path / "a.npy").write_bytes((tmp_path / "a.npy").read_bytes()[:200])         # cut off
    a, new = WH._open(tmp_path / "a.npy", (3, 8, 16))
    assert new
    del a
    s, new = WH._open(tmp_path / "s.npy", (8, 16), np.uint8)
    assert new and s.dtype == np.uint8
    del s


# ------------------------------------------------------------------------------------------------- the two stages, stand-ins
def paint(xs, ys):
    """the scene as the target lens shows it: a smooth function of the pixel position, another one in each colour"""
    x, y = np.asarray(xs, np.float64)[None, :], np.asarray(ys, np.float64)[:, None]
    return np.stack([0.4 + 0.2 * np.sin(x / (37.0 + 5 * c)) * np.cos(y / (53.0 - 4 * c)) + 0.00002 * (x + y) for c in range(3)]).astype(np.float32)


@pytest.fixture
def stand_in(monkeypatch, tmp_path):
    """the engine replaced by a lens that shifts the picture by (dx, dy) and a restoration that shifts it back"""
    from lensrestore import sidelobe
    from lensrestore.engine.optrender import render as RD
    from lensrestore.engine.restoration import run as RUN
    from lensrestore.engine.restoration import v1 as V1
    from lensrestore.engine.restoration.v1 import transfer as TR, windows as WN
    cfg = SimpleNamespace(dx=0, dy=0, shots=[], restored=[], bump=lambda win: 0.0)

    class Renderer:
        def __init__(self, tables, sensor_cfg=None, device=None):
            self.role = tables

        def render_region(self, scenes, box, bin=1):
            cfg.shots.append((self.role, list(box)))
            sx, sy = (cfg.dx, cfg.dy) if self.role == "slim" else (0, 0)             # slim(x, y) = scene at (x - dx, y - dy)
            img = paint(np.arange(box[0], box[2]) - sx, np.arange(box[1], box[3]) - sy)
            return [SimpleNamespace(image=img) for _ in (scenes if isinstance(scenes, list) else [scenes])]

    def back(img, win):
        """the window brought to the target frame (the value at the edge where the source lies outside the window)"""
        h, w = img.shape[-2:]
        yy = np.clip(np.arange(h) + cfg.dy, 0, h - 1)
        xx = np.clip(np.arange(w) + cfg.dx, 0, w - 1)
        return img[:, yy][:, :, xx]

    def restore_images(images, meta, _ls, _lt, _conf):
        out = {}
        for k, img in images.items():
            win = meta["windows"][k]["box"]
            cfg.restored.append(list(win))
            out[k] = back(np.asarray(img, np.float32), win) + np.float32(cfg.bump(win))
        return out

    def get_view_plan(_ls, _lt, _fs, _ft, box, _bin, shape_hw, _vconf, nsr_map=None, use_cache=True):
        h, w = shape_hw
        col = np.broadcast_to(np.arange(w, dtype=np.float64)[None, :] + cfg.dx, (3, h, w))
        row = np.broadcast_to(np.arange(h, dtype=np.float64)[:, None] + cfg.dy, (3, h, w))
        one = np.ones((3, h, w), np.float32)
        return SimpleNamespace(col=col, row=row, ri_s=one, ri_t=one), True

    monkeypatch.setattr(RD, "OpticalRenderer", Renderer)
    monkeypatch.setattr(RUN, "restore_images", restore_images)
    monkeypatch.setattr(WN, "get_view_plan", get_view_plan)
    monkeypatch.setattr(WN, "state_fingerprint", lambda s: "fp")
    monkeypatch.setattr(V1, "validate_config", lambda c: dict(c))
    monkeypatch.setattr(TR, "validate_nsr_map", lambda m, n, r: m)
    monkeypatch.setattr(sidelobe, "clamp", lambda a: a)
    monkeypatch.setattr(P, "_sensor", lambda: {"width_px": W, "height_px": H, "pixel_pitch_um": 2.0})
    monkeypatch.setattr(P, "_states", lambda job: (lens(), lens()))
    monkeypatch.setattr(P, "_tables", lambda job, role: role)
    monkeypatch.setattr(P, "_scene_set", lambda job: (1.0, {"texture": "texture scene", "edge": "edge scene"}))
    monkeypatch.setattr(P, "restore_settings", lambda job, ls, lt, fs, ft, f: ({"nsr_map": {"bands": 1}}, "settings-key"))

    def use(dx=0, dy=0):
        cfg.dx, cfg.dy = dx, dy
        shift_lens(monkeypatch, dx=float(dx), dy=float(dy))
        return cfg
    cfg.use = use
    cfg.job = fake_job(tmp_path)
    return cfg


def run_piece(job, name):
    for role in ("target", "slim"):
        assert WH.stage_frame(job, role, name) == 0
    assert WH.stage_whole(job, "slim", name) == 0
    d = job.work / "whole" / name
    return d, json.loads((d / "state.json").read_text(encoding="utf-8")), {k: np.load(d / (k + ".npy")) for k in ("target", "before", "plain", "after", "seen")}


def test_a_piece_through_a_lens_that_only_shifts_comes_back_as_the_target_picture(stand_in):
    cfg = stand_in.use(dx=24, dy=-8)
    job = cfg.job
    box = [1024, 1024, 1536, 1408]
    name = WH.request(job, "texture", box, 256)
    d, st, a = run_piece(job, name)
    want = paint(np.arange(box[0], box[2]), np.arange(box[1], box[3]))
    assert np.array_equal(a["target"], want)
    assert np.abs(a["after"] - want).max() < 1e-6 and np.array_equal(a["plain"], a["after"])       # shifted back exactly
    assert np.abs(a["before"] - want).max() < 1e-4                                                  # position corrected (a spline)
    assert a["seen"].dtype == np.uint8 and a["seen"].all()
    plan = json.loads((d / "plan.json").read_text(encoding="utf-8"))
    assert len(plan["tiles"]) == 4 and st["done"] and st["shown"] == 1.0 and all(st["tiles"])
    assert st["seam_pct"]["max"] < 1e-3 and st["seam_pct"]["values"] > 0                            # the neighbours agree
    assert sorted(cfg.restored) == sorted(t["window"] for t in plan["tiles"])
    n = (len(cfg.shots), len(cfg.restored))
    assert WH.stage_frame(job, "target", name) == 0 and WH.stage_frame(job, "slim", name) == 0 and WH.stage_whole(job, "slim", name) == 0
    assert (len(cfg.shots), len(cfg.restored)) == n                                                 # done: nothing is computed again


def test_a_stop_loses_one_tile_at_most_and_the_next_run_continues(stand_in):
    cfg = stand_in.use()
    job = cfg.job
    job.time_left = lambda: 10.0                                                      # out of time after every tile
    name = WH.request(job, "edge", [0, 0, 1024, 768], 256)
    runs = {"target": 0, "slim": 0, "whole": 0}
    for role in ("target", "slim"):
        while True:
            rc = WH.stage_frame(job, role, name)
            runs[role] += 1
            if rc == 0:
                break
            assert rc == 3
    with pytest.raises(SystemExit):
        WH.stage_whole(job, "slim", "edge_0-0-512-512")                              # a piece nobody asked for
    while True:
        rc = WH.stage_whole(job, "slim", name)
        runs["whole"] += 1
        if rc == 0:
            break
        assert rc == 3
    plan = json.loads((job.work / "whole" / name / "plan.json").read_text(encoding="utf-8"))
    assert runs == {"target": len(plan["shots"]["target"]), "slim": len(plan["shots"]["slim"]), "whole": len(plan["tiles"])}
    assert len(cfg.shots) == runs["target"] + runs["slim"] and len(cfg.restored) == runs["whole"]   # every tile once
    after = np.load(job.work / "whole" / name / "after.npy")
    assert np.abs(after - paint(np.arange(0, 1024), np.arange(0, 768))).max() < 1e-6


def test_a_run_that_is_cut_off_keeps_the_time_of_the_tiles_it_finished(stand_in, monkeypatch):
    """the page's stop ends the process wherever it is: the time of what was finished must be in the state file by then, or the next
    guess of this computer's speed (seconds for a million pixels) comes out too short"""
    import time as real
    from lensrestore.engine.restoration import run as RUN
    cfg = stand_in.use()
    job = cfg.job
    name = WH.request(job, "edge", [0, 0, 1024, 768], 256)
    d = job.work / "whole" / name
    ticks = iter(range(0, 100000, 2))                                                 # every look at the clock is 2 s later
    monkeypatch.setattr(WH, "time", SimpleNamespace(time=lambda: float(next(ticks)), sleep=lambda s: None, strftime=real.strftime))
    state = lambda: json.loads((d / "state.json").read_text(encoding="utf-8"))        # noqa: E731

    class Cut(Exception):
        pass

    def cut_after(n, what):
        left = [n]

        def go(*args, **kw):
            if left[0] == 0:
                raise Cut()
            left[0] -= 1
            return what(*args, **kw)
        return go

    shot, restore = P._render_window, RUN.restore_images
    monkeypatch.setattr(P, "_render_window", cut_after(2, shot))                      # the process ends inside the third shot
    with pytest.raises(Cut):
        WH.stage_frame(job, "target", name)
    st = state()
    assert st["shots"]["target"] == [True, True, False, False] and st["seconds"]["target"] == 4.0
    monkeypatch.setattr(P, "_render_window", shot)
    assert WH.stage_frame(job, "target", name) == 0 and WH.stage_frame(job, "slim", name) == 0
    st = state()
    assert st["seconds"]["target"] == 8.0 and st["seconds"]["slim"] == 2.0 * len(st["shots"]["slim"])
    monkeypatch.setattr(RUN, "restore_images", cut_after(1, restore))                 # the process ends inside the second tile
    with pytest.raises(Cut):
        WH.stage_whole(job, "slim", name)
    st = state()
    assert sum(st["tiles"]) == 1 and st["seconds"]["restore"] == 2.0 and not st["done"]
    monkeypatch.setattr(RUN, "restore_images", restore)
    assert WH.stage_whole(job, "slim", name) == 0
    st = state()
    assert st["done"] and all(st["tiles"]) and st["seconds"]["restore"] == 2.0 * len(st["tiles"])


def test_the_restoration_waits_for_both_pictures(stand_in):
    cfg = stand_in.use()
    name = WH.request(cfg.job, "texture", [0, 0, 512, 512], 256)
    assert WH.stage_frame(cfg.job, "target", name) == 0
    with pytest.raises(SystemExit):
        WH.stage_whole(cfg.job, "slim", name)


def test_neighbouring_tiles_that_differ_are_measured(stand_in):
    cfg = stand_in.use()
    job = cfg.job
    cfg.bump = lambda win: 0.01 if win[0] > 1000 else 0.0                             # the right tile comes out 1 % of white brighter
    name = WH.request(job, "texture", [1024, 1024, 1536, 1280], 256)
    _d, st, a = run_piece(job, name)
    assert abs(st["seam_pct"]["max"] - 1.0) < 1e-3 and abs(st["seam_pct"]["rms"] - 1.0) < 1e-3
    assert st["seam_pct"]["values"] == 3 * WH.SEAM * 256                              # the strip beside the second core
    assert abs(float(a["after"][:, :, 256:].mean() - a["target"][:, :, 256:].mean()) - 0.01) < 1e-5


def test_pixels_the_slim_lens_does_not_show_are_marked(stand_in):
    cfg = stand_in.use(dx=24)
    job = cfg.job
    name = WH.request(job, "texture", [3744, 1024, 4000, 1280], 256)
    _d, st, a = run_piece(job, name)
    assert a["seen"][:, :256 - 24].all() and not a["seen"][:, 256 - 24 + 1:].any()   # their source lies right of the slim sensor
    assert abs(st["shown"] - (256 - 24) / 256) < 0.01
    want = paint(np.arange(3744, 4000), np.arange(1024, 1280))
    assert np.abs(a["after"] - want)[:, :, :256 - 24].max() < 1e-6


def test_nothing_is_restored_where_the_slim_lens_shows_nothing(stand_in):
    cfg = stand_in.use(dx=5000)
    job = cfg.job
    name = WH.request(job, "texture", [1024, 1024, 1536, 1280], 256)
    d, st, a = run_piece(job, name)
    assert st["done"] and st["shown"] == 0.0 and st["seam_pct"] is None and not a["seen"].any()
    assert not (d / "slim.npy").exists() and cfg.restored == []


def test_other_settings_or_another_plan_start_the_piece_again(stand_in, monkeypatch):
    cfg = stand_in.use()
    job = cfg.job
    name = WH.request(job, "texture", [1024, 1024, 1536, 1280], 256)
    run_piece(job, name)
    n_shots, n_rest = len(cfg.shots), len(cfg.restored)
    monkeypatch.setattr(P, "restore_settings", lambda job, ls, lt, fs, ft, f: ({"nsr_map": {"bands": 2}}, "other-settings"))
    assert WH.stage_whole(job, "slim", name) == 0                                     # other settings: restored again, pictures kept
    assert len(cfg.shots) == n_shots and len(cfg.restored) == 2 * n_rest
    from lensrestore.engine.restoration.v1 import windows as WN
    monkeypatch.setattr(WN, "state_fingerprint", lambda s: "another lens")            # a lens was learned again: everything again
    with pytest.raises(SystemExit):
        WH.stage_whole(job, "slim", name)                                             # its pictures are gone with the old plan
    run_piece(job, name)
    assert len(cfg.shots) == 2 * n_shots and len(cfg.restored) == 3 * n_rest
    assert WH.forget(job, name) == 0 and not (job.work / "whole" / name).exists()


def test_a_piece_that_exists_keeps_the_tile_size_it_was_made_with(tmp_path, capsys):
    job = fake_job(tmp_path)
    box = [992, 992, 1504, 1408]
    name = WH.request(job, "texture", box, 256)
    f = job.work / "whole" / name / "request.json"
    stamp = f.stat().st_mtime_ns
    assert WH.request(job, "texture", box) == name and f.stat().st_mtime_ns == stamp                               # no size given: untouched
    assert json.loads(f.read_text(encoding="utf-8"))["core"] == 256
    (f.parent / "plan.json").write_text("{}", encoding="utf-8")                                                   # something was made with it
    capsys.readouterr()
    assert WH.request(job, "texture", box, 512) == name and json.loads(f.read_text(encoding="utf-8"))["core"] == 512
    said = capsys.readouterr().out
    assert "256" in said and "512" in said and "처음부터 다시" in said                                             # another size, asked for: said
    assert WH.request(job, "texture", box) == name and json.loads(f.read_text(encoding="utf-8"))["core"] == 512
    assert WH.request(job, "edge", box) == "edge_992-992-1504-1408"                                                # a new piece: the usual size
    assert json.loads((job.work / "whole" / "edge_992-992-1504-1408" / "request.json").read_text(encoding="utf-8"))["core"] == WH.CORE_MAX


def test_a_stop_right_after_other_settings_leaves_nothing_that_looks_finished(stand_in, monkeypatch):
    """other settings, a stop before the first tile is noted, the first settings again: every tile is restored again"""
    from lensrestore.engine.restoration import run as RUN
    cfg = stand_in.use()
    job = cfg.job
    name = WH.request(job, "texture", [1024, 1024, 1536, 1280], 256)
    d, st, _a = run_piece(job, name)
    assert st["made_with"] == {"mtf_lp_mm": 60.0, "side_lobe_clamp": True, "strength": "ramp"} and st["seconds"]["restore"] >= 0.0
    n_rest = len(cfg.restored)
    first, restore = P.restore_settings, RUN.restore_images
    state = lambda: json.loads((d / "state.json").read_text(encoding="utf-8"))        # noqa: E731

    class Cut(Exception):
        pass

    def cut(*args, **kw):
        raise Cut()

    monkeypatch.setattr(P, "restore_settings", lambda job, ls, lt, fs, ft, f: ({"nsr_map": {"bands": 2}}, "other-settings"))
    monkeypatch.setattr(RUN, "restore_images", cut)                                   # the process ends inside the first tile
    with pytest.raises(Cut):
        WH.stage_whole(job, "slim", name)
    st = state()
    assert not st["done"] and not any(st["tiles"]) and "restore" not in st["seconds"]  # the reset is in the state file already
    assert not np.load(d / "seen.npy").any()
    monkeypatch.setattr(P, "restore_settings", first)                                 # the first settings again
    monkeypatch.setattr(RUN, "restore_images", restore)
    assert WH.stage_whole(job, "slim", name) == 0
    st = state()
    assert st["done"] and all(st["tiles"]) and st["shown"] == 1.0 and len(cfg.restored) == 2 * n_rest
    assert np.load(d / "seen.npy").all()


def test_a_picture_file_that_had_to_be_made_new_is_said_at_once(stand_in, monkeypatch):
    cfg = stand_in.use()
    job = cfg.job
    name = WH.request(job, "texture", [0, 0, 1024, 512], 256)
    d = job.work / "whole" / name
    assert WH.stage_frame(job, "target", name) == 0
    st = json.loads((d / "state.json").read_text(encoding="utf-8"))
    assert all(st["shots"]["target"]) and "target" in st["seconds"]
    (d / "target.npy").unlink()                                                       # the file is gone: every shot again

    class Cut(Exception):
        pass

    def cut(*args, **kw):
        raise Cut()

    shot = P._render_window
    monkeypatch.setattr(P, "_render_window", cut)                                     # the process ends inside the first shot
    with pytest.raises(Cut):
        WH.stage_frame(job, "target", name)
    st = json.loads((d / "state.json").read_text(encoding="utf-8"))
    assert not any(st["shots"]["target"]) and "target" not in st["seconds"]
    monkeypatch.setattr(P, "_render_window", shot)
    assert WH.stage_frame(job, "target", name) == 0
