# -*- coding: utf-8 -*-
"""A box of the sensor (the whole picture or a part of it) taken through both lenses and restored, tile by tile.

The flow judges five test places.  Here any box of the sensor can be looked at as one picture: a scene is taken through the target
lens and through the slim lens, and the slim-lens picture is restored towards the target lens with the two learned lens
descriptions and the settings of the 'restore' stage.  All of it is done in tiles, so that neither the graphics card nor the
memory ever holds the whole picture at once, and a stop loses one tile at most.

    frame   the scene through one lens (target lens: the box; slim lens: every pixel the restoration of the box reads)
    whole   the slim-lens picture restored, tile by tile

A PIECE is one scene in one box.  It lives in <work>/whole/<name>/ as arrays on the pixel grid of the box (linear light, 1.0 =
white; .npy files, read and written in parts), so that the page can show any crop of it in every layer:

    target.npy   the target lens
    slim.npy     the slim lens as it took the picture, in its own larger box ('slim_box' of plan.json)
    before.npy   the slim-lens picture with position and brightness corrected only
    plain.npy    restored, before the side-lobe clamp (only when the clamp is on)
    after.npy    restored
    seen.npy     1 where the slim lens shows the pixel and it has been restored, else 0

Tiles.  The restoration takes windows of at most 1024 pixels and lays its nodes every 16 pixels from the corner of the window.  A
tile is a CORE (the pixels it gives to the picture) inside such a window: the core, SURROUND pixels around it (the restoration
reaches 16 pixels and the clamp about 36 more) and the place where the slim lens shows all of that.  Every window starts on the
same 16-pixel grid, so neighbouring tiles use the same nodes.  How well they agree is measured, not assumed: where the surround of a
tile lies on a finished neighbour the two results are compared ('seam' in state.json, in % of white).

The scenes are those of the test places (texture, edge), which cover the whole field, or a picture file of the user
('picture:pictures/name.jpg', a path inside the job folder): it is cut to the shape of the sensor and laid over the field of the
target lens."""
import hashlib
import json
import math
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from lensrestore import pipeline as P
from lensrestore import progress as PG
from lensrestore import names as NM
from lensrestore.names import PIECE_NAME, ROLES, WHOLE_STAGES

GRID = NM.PIECE_GRID                   # the restoration lays its nodes every 16 pixels from the corner of a window
SURROUND = 64                          # pixels around a core that its window holds
CORE_MAX = 768                         # the largest side of a core
CORE_MIN = 128                         # a core is not cut smaller than this
SHOT = 512                             # pictures are taken in tiles of this size
SEAM = 4                               # width of the strip beside a core in which neighbouring tiles are compared
MIN_SIDE = NM.PIECE_MIN_SIDE           # the smallest box
FORMAT = 1                             # raised whenever the files of a piece change
MAX_REPEATS = 400                      # a step that runs out of time is continued this often at most
BUILT_IN = NM.PIECE_SCENES
PICTURE_TYPES = NM.PICTURE_TYPES       # the kinds of photo files that can be read
PICTURE_SIDE = 4000                    # a larger picture is reduced to this width (the sensor cannot show more)
NAME = re.compile("^" + PIECE_NAME + "$")
STEPS = (("frame", "target"), ("frame", "slim"), ("whole", None))
LENS_WORDS = {"target": "타겟 렌즈", "slim": "슬림 렌즈"}


# ------------------------------------------------------------------------------------------------------------------ request
def snap(box, W, H):
    """a box of the sensor moved outward to the 16-pixel grid (and inside the sensor)"""
    out = NM.piece_box(box, W, H)
    if out is None:
        raise SystemExit("범위는 x0,y0,x1,y1 (센서 화소: 왼쪽, 위, 오른쪽, 아래) 네 숫자이고, 가로와 세로가 %d 화소 이상이며 센서 (%d x %d 화소) 안이어야 합니다. "
                         "지금 값: %r" % (MIN_SIDE, W, H, box))
    return out


middle = NM.piece_middle                 # the box the command takes when none is given


def scene_slug(scene):
    """the scene of a piece as the first part of its folder name"""
    slug = NM.piece_scene_slug(scene)
    if slug is None:
        raise SystemExit("장면은 texture (무늬 장면), edge (경계 장면), picture:사진 파일 가운데 하나입니다. 지금 값: %r" % (scene,))
    return slug


def piece_name(scene, box):
    return "%s_%d-%d-%d-%d" % ((scene_slug(scene),) + tuple(int(q) for q in box))


def picture_file(job, scene):
    """the file of a picture scene: inside the job folder, of a kind that can be read"""
    base = job.path.parent.resolve()
    example = NM.picture_path(base, scene[len("picture:"):])        # an example photo of the program, for a job without its own
    p = example.resolve() if example else (base / scene[len("picture:"):]).resolve()
    if not example and base != p and base not in p.parents:
        raise SystemExit("사진은 작업 폴더 (%s) 안에 있어야 합니다: %s" % (base, p))
    if p.suffix.lower() not in PICTURE_TYPES:
        raise SystemExit("사진 파일의 종류를 모릅니다 (%s). 쓸 수 있는 종류: %s" % (p.name, ", ".join(PICTURE_TYPES)))
    if not p.is_file():
        raise SystemExit("사진 파일이 없습니다: %s" % p)
    return p


def frame_size(job):
    """(width, height) of the sensor in pixels, read from the sensor file"""
    s = P._load_yaml(job.sensor_file, "센서 파일") or {}
    try:
        return int(s["width_px"]), int(s["height_px"])
    except (KeyError, TypeError, ValueError):
        raise SystemExit("센서 파일 %s 에 width_px, height_px 가 없습니다" % job.sensor_file) from None


def folder(job, name):
    if not NAME.match(str(name)):
        raise SystemExit("복원 범위의 이름이 맞지 않습니다: %r" % (name,))
    return job.work / "whole" / str(name)


def _read(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def request(job, scene, box=None, core=None):
    """the request of a piece written into its folder; returns the name of the piece.  box None: the whole sensor; 'middle': a
    part around the middle of the sensor"""
    W, H = frame_size(job)
    scene = str(scene)
    scene_slug(scene)
    if scene.startswith("picture:"):
        f, base = picture_file(job, scene), job.path.parent.resolve()
        scene = "picture:" + (f.relative_to(base).as_posix() if base in f.parents else NM.PICTURES_DIR + "/" + f.name)
    box = [0, 0, W, H] if box is None else (middle(W, H) if isinstance(box, str) and box == "middle" else snap(box, W, H))
    name = piece_name(scene, box)
    d = folder(job, name)
    old = _read(d / "request.json")
    old = old if isinstance(old, dict) else {}
    had = old.get("core") if isinstance(old.get("core"), int) and not isinstance(old.get("core"), bool) else None
    if core is None:                                     # a piece that exists keeps the tile size it was made with
        core = CORE_MAX if had is None else had
    core = int(core)
    if core % GRID or not CORE_MIN <= core <= CORE_MAX:
        raise SystemExit("--core 는 %d 에서 %d 사이의 %d 의 배수입니다. 지금 값: %r" % (CORE_MIN, CORE_MAX, GRID, core))
    req = {"format": FORMAT, "scene": scene, "box": box, "core": core, "sensor": [W, H]}
    if {k: old.get(k) for k in req} != req:
        if had not in (None, core) and (d / "plan.json").exists():
            P.say("이 범위는 조각 크기 %d 화소로 만들던 것입니다. 조각 크기 %d 화소로 처음부터 다시 만듭니다 (먼저 만든 그림은 지워집니다)." % (had, core))
        d.mkdir(parents=True, exist_ok=True)
        P._write_json(d / "request.json", dict(req, asked=time.strftime("%Y-%m-%d %H:%M:%S")))
    return name


def _request(job, name):
    d = folder(job, name)
    req = _read(d / "request.json")
    if not isinstance(req, dict) or req.get("format") != FORMAT or "scene" not in req or "box" not in req:
        raise SystemExit("복원 범위 %s 의 요청 파일이 없거나 다른 판의 것입니다. `python -m lensrestore whole <작업 파일> ...` 로 다시 시작하십시오." % name)
    return d, req


# --------------------------------------------------------------------------------------------------------------------- tiles
def _split(a0, a1, most):
    """[a0, a1) cut into nearly equal parts of about `most` pixels at most, the cuts on the grid"""
    n = max(1, -(-(a1 - a0) // most))
    cuts = [a0]
    for k in range(1, n):
        c = int(round((a0 + (a1 - a0) * k / n) / GRID)) * GRID
        if cuts[-1] < c < a1:
            cuts.append(c)
    cuts.append(a1)
    return list(zip(cuts[:-1], cuts[1:]))


def _source(ls, lt, reg, step=8.0):
    """where the slim lens shows a box of the target frame: (lowest x, lowest y, highest x, highest y) over all colours"""
    from lensrestore.engine.restoration.v1 import remap as RM
    xs = np.unique(np.r_[np.arange(reg[0], reg[2], step), reg[2] - 1.0])
    ys = np.unique(np.r_[np.arange(reg[1], reg[3], step), reg[3] - 1.0])
    lo, hi = [np.inf, np.inf], [-np.inf, -np.inf]
    inside = 1.0
    W, H = int(lt.sensor.width_px), int(lt.sensor.height_px)
    for ch in range(lt.n_channels):
        px, py = RM.remap_positions(ls, lt, ch, xs, ys, grid_px=step)
        lo = [min(lo[0], float(px.min())), min(lo[1], float(py.min()))]
        hi = [max(hi[0], float(px.max())), max(hi[1], float(py.max()))]
        inside = min(inside, float(np.mean((px >= 0) & (px <= W - 1) & (py >= 0) & (py <= H - 1))))
    return lo, hi, inside


def window_of(ls, lt, core, W, H):
    """the window of a core: the core with its surround, joined with the place where the slim lens shows that region, on the
    16-pixel grid and inside the sensor.  None when it would be larger than the restoration takes."""
    reg = [max(core[0] - SURROUND, 0), max(core[1] - SURROUND, 0), min(core[2] + SURROUND, W), min(core[3] + SURROUND, H)]
    lo, hi, _ = _source(ls, lt, reg)
    pad = 8
    x0 = max(0, min(reg[0], int(math.floor(lo[0])) - pad))
    y0 = max(0, min(reg[1], int(math.floor(lo[1])) - pad))
    x1 = min(W, max(reg[2], int(math.ceil(hi[0])) + 1 + pad))
    y1 = min(H, max(reg[3], int(math.ceil(hi[1])) + 1 + pad))
    win = [x0 - x0 % GRID, y0 - y0 % GRID, min(W, -(-x1 // GRID) * GRID), min(H, -(-y1 // GRID) * GRID)]
    if max(win[2] - win[0], win[3] - win[1]) > P.MAX_WINDOW_PX:
        return None
    return win


def _tiles_of(ls, lt, core, W, H):
    """the tiles of one core: itself when its window fits, else its halves (down to CORE_MIN)"""
    _lo, _hi, inside = _source(ls, lt, core)
    if inside <= 0.0:
        return [{"core": list(core), "window": None, "seen": 0.0, "skip": "outside"}]
    win = window_of(ls, lt, core, W, H)
    if win is not None:
        return [{"core": list(core), "window": win, "seen": round(inside, 4), "skip": None}]
    w, h = core[2] - core[0], core[3] - core[1]
    along = 0 if w >= h else 1
    size = (w, h)[along]
    mid = core[along] + max(GRID, (size // 2 + GRID // 2) // GRID * GRID)
    if size <= CORE_MIN or not core[along] < mid < core[along + 2]:
        return [{"core": list(core), "window": None, "seen": round(inside, 4), "skip": "apart"}]
    a, b = list(core), list(core)
    a[along + 2], b[along] = mid, mid
    return _tiles_of(ls, lt, a, W, H) + _tiles_of(ls, lt, b, W, H)


def _shots(box):
    """a box cut into tiles of SHOT pixels (from its corner, which lies on the grid)"""
    if box is None:
        return []
    return [[x, y, min(x + SHOT, box[2]), min(y + SHOT, box[3])] for y in range(box[1], box[3], SHOT) for x in range(box[0], box[2], SHOT)]


def _meet(a, b):
    x0, y0, x1, y1 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return [x0, y0, x1, y1] if x1 > x0 and y1 > y0 else None


def make_plan(ls, lt, box, core, W, H):
    """the tiles of a box and the pictures they need (no file is touched)"""
    tiles = []
    for y0, y1 in _split(box[1], box[3], core):
        for x0, x1 in _split(box[0], box[2], core):
            tiles += _tiles_of(ls, lt, [x0, y0, x1, y1], W, H)
    wins = [t["window"] for t in tiles if t["window"]]
    slim_box = [min(w[0] for w in wins), min(w[1] for w in wins), max(w[2] for w in wins), max(w[3] for w in wins)] if wins else None
    return {"box": list(box), "tiles": tiles, "slim_box": slim_box,
            "shots": {"target": _shots(box), "slim": [s for s in _shots(slim_box) if any(_meet(s, w) for w in wins)]}}


_remove = P.remove_path                 # a file the page may be reading at this moment (it reads in short visits) is tried again


def learned_marks(work):
    """a short mark of each learned lens description file (the page compares it with the files as they are now, to say that a
    piece was made with lenses that have been learned again since)"""
    out = {}
    for role in ROLES:
        try:
            out[role] = hashlib.sha1((Path(work) / "learn" / role / "state.json").read_bytes()).hexdigest()[:16]
        except OSError:
            out[role] = None
    return out


def _plan(job, d, req, ls, lt, W, H):
    """the plan of a piece: made once and kept; made again, and everything built from the old one removed, when the request, the
    picture file or a learned lens description has changed"""
    from lensrestore.engine.restoration.v1 import windows as WN
    pic = None
    if req["scene"].startswith("picture:"):
        f = picture_file(job, req["scene"])
        st = f.stat()
        pic = [st.st_size, st.st_mtime_ns]
        turn = picture_turn(f)
        if turn not in (None, 1):                         # pictures stored on their side are now turned upright: a plan of its own
            pic.append(int(turn))
    key = P._sha("whole 1", req["scene"], pic, req["box"], req["core"], WN.state_fingerprint(ls), WN.state_fingerprint(lt))
    old = _read(d / "plan.json")
    if isinstance(old, dict) and old.get("key") == key and old.get("format") == FORMAT:
        return old
    for q in d.iterdir():
        if q.name != "request.json":
            _remove(q)
    plan = dict(make_plan(ls, lt, req["box"], req["core"], W, H), key=key, format=FORMAT, scene=req["scene"], learned=learned_marks(job.work))
    P._write_json(d / "plan.json", plan)
    n = sum(1 for t in plan["tiles"] if t["window"])
    P.say("piece planned: %d x %d pixels, %d tiles to restore%s" % (req["box"][2] - req["box"][0], req["box"][3] - req["box"][1], n,
                                                                  "" if n == len(plan["tiles"]) else " (%d not: outside the slim lens or too far apart)" % (len(plan["tiles"]) - n)))
    return plan


def _state(d, plan):
    st = _read(d / "state.json")
    if not isinstance(st, dict) or st.get("key") != plan["key"]:
        st = {"key": plan["key"]}
    shots = st.get("shots") if isinstance(st.get("shots"), dict) else {}
    st["shots"] = {r: (shots.get(r) if isinstance(shots.get(r), list) and len(shots.get(r)) == len(plan["shots"][r]) else [False] * len(plan["shots"][r]))
                   for r in ROLES}
    if not (isinstance(st.get("tiles"), list) and len(st["tiles"]) == len(plan["tiles"])):
        st["tiles"] = [False] * len(plan["tiles"])
    st.setdefault("restore_key", None)
    st.setdefault("seam", None)
    st.setdefault("seconds", {})
    st.setdefault("done", False)
    return st


def _open(path, shape, dtype=np.float32):
    """(an array file of a piece opened for writing, True when it had to be made new)"""
    path = Path(path)
    if path.exists():
        try:
            # read-only first: opened for writing, a file that was cut off is filled up with zeros and would pass as whole
            a = np.load(path, mmap_mode="r")
            fits = a.shape == tuple(shape) and a.dtype == np.dtype(dtype)
            del a
            if fits:
                return np.load(path, mmap_mode="r+"), False
        except Exception:  # noqa: BLE001  (cut off, or not an array file)
            pass
        _remove(path)
    return np.lib.format.open_memmap(path, mode="w+", dtype=dtype, shape=tuple(shape)), True


# -------------------------------------------------------------------------------------------------------------------- scenes
def picture_turn(path):
    """the camera's turn flag of a picture file (EXIF orientation; 1 or None = upright as stored), None when it cannot be read"""
    from PIL import Image
    try:
        with Image.open(path) as im:
            return im.getexif().get(0x0112)
    except Exception:  # noqa: BLE001
        return None


def picture_array(path, W, H):
    """a picture file as linear light, turned as the camera marked it, cut around its centre to the shape of the sensor and reduced
    to PICTURE_SIDE at most"""
    from PIL import Image, ImageOps
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            w, h = im.size
            if w * H > h * W:                            # too wide: cut left and right
                nw = max(1, int(round(h * W / H)))
                im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
            else:
                nh = max(1, int(round(w * H / W)))
                im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
            if im.size[0] > PICTURE_SIDE:
                im = im.resize((PICTURE_SIDE, max(1, int(round(PICTURE_SIDE * H / W)))), Image.LANCZOS)
            a = np.asarray(im, np.float32) / 255.0
    except Exception as ex:  # noqa: BLE001
        raise SystemExit("사진 %s 을 읽지 못했습니다 (%s)" % (Path(path).name, type(ex).__name__)) from None
    return np.where(a <= 0.04045, a / 12.92, ((a + 0.055) / 1.055) ** 2.4).astype(np.float32)      # the sRGB curve taken off


def _scene(job, spec, W, H):
    """the scene object of a piece: the same objects for both lenses, sized by the target lens"""
    if spec in BUILT_IN:
        return P._scene_set(job)[1][spec]
    from lensrestore.engine.optrender import scenes as SC
    image = picture_array(picture_file(job, spec), W, H)
    if image.shape[1] < W // 2:
        P.say("the picture is %d pixels wide: less detail than the sensor shows (%d pixels), so the result will look soft whatever the lens"
              % (image.shape[1], W))
    tt = P._tables(job, "target")
    half = SC.default_half_diag_tan(tt)
    del tt
    return SC.ImageScene(image=image, half_diag_tan=half, name="picture")


# -------------------------------------------------------------------------------------------------------------------- stages
def _begin(job, name):
    sensor = P._sensor()
    W, H = int(sensor["width_px"]), int(sensor["height_px"])
    d, req = _request(job, name)
    ls, lt = P._states(job)
    plan = _plan(job, d, req, ls, lt, W, H)
    return sensor, W, H, d, req, ls, lt, plan, _state(d, plan)


def _took(st, what, since):
    """the time since `since` added to what the piece has taken for `what`; the new start"""
    now = time.time()
    st["seconds"][what] = round(float(st["seconds"].get(what) or 0.0) + now - since, 2)
    return now


def stage_frame(job, role, name):
    """the scene of a piece through one lens, in tiles (kept as they are finished)"""
    from lensrestore.engine.optrender.render import OpticalRenderer
    sensor, W, H, d, req, _ls, _lt, plan, st = _begin(job, name)
    del _ls, _lt
    box, shots = (plan["box"], plan["shots"]["target"]) if role == "target" else (plan["slim_box"], plan["shots"]["slim"])
    if box is None:
        P.say("nothing of this box can be restored (the slim lens does not show it): no slim-lens picture is taken")
        return 0
    arr, fresh = _open(d / (role + ".npy"), (3, box[3] - box[1], box[2] - box[0]))
    done = st["shots"][role]
    if fresh:                                            # the file had to be made new: every tile again, said at once
        done[:] = [False] * len(shots)
        st["seconds"].pop(role, None)
        P._write_json(d / "state.json", st)
    todo = [i for i, ok in enumerate(done) if not ok]
    had = len(shots) - len(todo)
    if todo:
        PG.mark(had, len(shots), "광선추적 표를 읽는 중")
        scene = _scene(job, req["scene"], W, H)
        R = OpticalRenderer(P._tables(job, role), sensor_cfg=sensor, device=job.compute["device"])
        t0 = time.time()
        for n, i in enumerate(todo):
            if n and job.time_left() < 60:               # at least one tile per run, so every run gets somewhere
                arr.flush()
                P._write_json(d / "state.json", st)
                P.say("out of time; run the stage again")
                return 3
            s = shots[i]
            PG.mark(had + n, len(shots), "%s: 조각 %d / %d 을 찍는 중" % (LENS_WORDS[role], had + n + 1, len(shots)))
            res = P._render_window(R, [scene], s)
            arr[:, s[1] - box[1]:s[3] - box[1], s[0] - box[0]:s[2] - box[0]] = np.asarray(res[0].image, np.float32)
            del res
            P._free_card()
            done[i] = True
            arr.flush()
            t0 = _took(st, role, t0)                     # counted with the tile, so a stop keeps the time of what is finished
            P._write_json(d / "state.json", st)          # kept at once: a stop loses one tile at most
        P.say("%s: %d tiles taken (%d x %d pixels)" % (role, len(todo), box[2] - box[0], box[3] - box[1]))
    del arr
    P._write_json(d / "state.json", st)
    PG.mark(len(shots), len(shots))
    return 0


def _seam(full, win, core, box, after, seen, tiles, done):
    """how far the picture of a tile is from its finished neighbours, in the strips just outside its core: a list of
    (largest difference, sum of squares, number of values)"""
    out = []
    c = core
    for s in ([c[0] - SEAM, c[1], c[0], c[3]], [c[2], c[1], c[2] + SEAM, c[3]], [c[0], c[1] - SEAM, c[2], c[1]], [c[0], c[3], c[2], c[3] + SEAM]):
        s = _meet(_meet(s, win) or [0, 0, 0, 0], box)
        if s is None:
            continue
        for j, t in enumerate(tiles):
            if not done[j] or t["window"] is None:
                continue
            q = _meet(s, t["core"])
            if q is None:
                continue
            a = full[:, q[1] - win[1]:q[3] - win[1], q[0] - win[0]:q[2] - win[0]].astype(np.float64)
            b = np.asarray(after[:, q[1] - box[1]:q[3] - box[1], q[0] - box[0]:q[2] - box[0]], np.float64)
            m = np.asarray(seen[q[1] - box[1]:q[3] - box[1], q[0] - box[0]:q[2] - box[0]]) > 0
            dd = (a - b)[:, m]
            if dd.size:
                out.append((float(np.abs(dd).max()), float((dd ** 2).sum()), int(dd.size)))
    return out


def stage_whole(job, _role, name):
    """the slim-lens picture of a piece restored towards the target lens, tile by tile (kept as they are finished)"""
    from lensrestore import sidelobe
    from lensrestore.engine.restoration.run import restore_images
    from lensrestore.engine.restoration.v1 import remap as RM, transfer as TR, validate_config, windows as WN
    sensor, W, H, d, _req, ls, lt, plan, st = _begin(job, name)
    box, tiles = plan["box"], plan["tiles"]
    if not all(st["shots"]["target"]) or not all(st["shots"]["slim"]):
        raise SystemExit("run the 'frame' stage of both lenses first: the pictures of piece %s are not complete" % name)
    fp_s, fp_t = WN.state_fingerprint(ls), WN.state_fingerprint(lt)
    f_spec = job.spec["mtf_lp_mm"] * float(sensor["pixel_pitch_um"]) * 1e-3
    conf, ckey = P.restore_settings(job, ls, lt, fp_s, fp_t, f_spec)
    clamp = bool(job.restore["side_lobe_clamp"])
    rkey = P._sha("whole restore 1", ckey, clamp, sidelobe.DEFAULTS if clamp else None)
    made_with = {"mtf_lp_mm": float(job.spec["mtf_lp_mm"]), "side_lobe_clamp": clamp,     # the settings of the job file in that key
                 "strength": job.restore["strength"]}
    h, w = box[3] - box[1], box[2] - box[0]
    lay, fresh = {}, False
    for k in ("before", "after") + (("plain",) if clamp else ()):
        lay[k], new = _open(d / (k + ".npy"), (3, h, w))
        fresh = fresh or new
    if not clamp and (d / "plain.npy").exists():
        _remove(d / "plain.npy")
    seen, new = _open(d / "seen.npy", (h, w), np.uint8)
    if fresh or new or st.get("restore_key") != rkey:    # other settings, or a file that had to be made new: every tile again
        # the reset reaches the state file before anything is thrown away, and the new key only after it: a stop at any
        # point in here is followed by the same reset in the next run (a key noted first would let that run call a piece
        # with no restored pixel finished)
        st.update({"tiles": [False] * len(tiles), "restore_key": None, "seam": None, "done": False})
        st["seconds"].pop("restore", None)               # the time of the pass that is thrown away does not count
        P._write_json(d / "state.json", st)
        seen[:] = 0
        seen.flush()
        st["restore_key"] = rkey
        st["made_with"] = made_with
        P._write_json(d / "state.json", st)
    st["made_with"] = made_with                          # (a piece of an earlier version has none: its key says the same)
    done = st["tiles"]
    for i, t in enumerate(tiles):                        # nothing to compute: the pixels stay marked as not shown
        if t["window"] is None:
            done[i] = True
    todo = [i for i, ok in enumerate(done) if not ok]
    n_all = sum(1 for t in tiles if t["window"])
    had = n_all - len(todo)
    seam = st.get("seam") or {"max": 0.0, "sq": 0.0, "n": 0}
    if todo:
        slim, sb = np.load(d / "slim.npy", mmap_mode="r"), plan["slim_box"]
        vconf = validate_config({k: v for k, v in conf.items() if k != "model"})
        nsr = TR.validate_nsr_map(vconf["nsr_map"], lt.n_channels, ls.psf.field_r)
        t0 = time.time()
        for n, i in enumerate(todo):
            if n and job.time_left() < 90:               # at least one tile per run
                for a in list(lay.values()) + [seen]:
                    a.flush()
                P._write_json(d / "state.json", st)
                P.say("out of time; run the stage again")
                return 3
            PG.mark(had + n, n_all, "조각 %d / %d 을 복원하는 중" % (had + n + 1, n_all))
            c, win = tiles[i]["core"], tiles[i]["window"]
            img = np.array(slim[:, win[1] - sb[1]:win[3] - sb[1], win[0] - sb[0]:win[2] - sb[0]], np.float32)
            meta = {"windows": {"tile": {"box": win, "bin": 1}}, "sensor": {"width_px": W, "height_px": H}, "layout": "CHW"}
            plain = np.asarray(restore_images({"tile": img}, meta, ls, lt, dict(conf))["tile"], np.float32)
            full = sidelobe.clamp(plain).astype(np.float32) if clamp else plain
            # position and brightness corrected only: the plan the engine has just used for this window (same settings: a cache hit)
            vp, _hit = WN.get_view_plan(ls, lt, fp_s, fp_t, win, 1, img.shape[-2:], vconf, nsr_map=nsr, use_cache=True)
            o = np.empty(img.shape, np.float32)
            src = np.ones(img.shape[-2:], bool)          # the slim lens shows the pixel: its source lies on the slim sensor
            for ch in range(img.shape[0]):
                xx = img[ch].astype(np.float64) / np.maximum(vp.ri_s[ch].astype(np.float64), 1e-12)
                o[ch] = (RM.resample(RM.spline_coefficients(xx), vp.col[ch], vp.row[ch]) * vp.ri_t[ch]).astype(np.float32)
                gx, gy = vp.col[ch] + win[0], vp.row[ch] + win[1]
                src &= (gx >= 0) & (gx <= W - 1) & (gy >= 0) & (gy <= H - 1)
            del vp
            WN.clear_cache()                             # the next tile has another window: its plan would only fill the memory
            for a, b, k in _seam(full, win, c, box, lay["after"], seen, tiles, done):
                seam = {"max": max(seam["max"], a), "sq": seam["sq"] + b, "n": seam["n"] + k}
            ys, xs = slice(c[1] - win[1], c[3] - win[1]), slice(c[0] - win[0], c[2] - win[0])
            Y, X = slice(c[1] - box[1], c[3] - box[1]), slice(c[0] - box[0], c[2] - box[0])
            lay["before"][:, Y, X] = o[:, ys, xs]
            lay["after"][:, Y, X] = full[:, ys, xs]
            if clamp:
                lay["plain"][:, Y, X] = plain[:, ys, xs]
            seen[Y, X] = src[ys, xs]
            done[i] = True
            st["seam"] = seam
            for a in list(lay.values()) + [seen]:
                a.flush()
            t0 = _took(st, "restore", t0)
            P._write_json(d / "state.json", st)          # kept at once: a stop loses one tile at most
            P.say("tile %d of %d restored (%d x %d pixels)" % (had + n + 1, n_all, c[2] - c[0], c[3] - c[1]))
        del slim
    shown = float(np.count_nonzero(seen)) / max(1, seen.size)
    st.update({"done": True, "shown": round(shown, 5),
               "seam_pct": None if not seam["n"] else {"max": round(100.0 * seam["max"], 4), "rms": round(100.0 * math.sqrt(seam["sq"] / seam["n"]), 5),
                                                         "values": seam["n"]}})
    for a in list(lay.values()) + [seen]:
        a.flush()
    del lay, seen
    P._write_json(d / "state.json", st)
    PG.mark(n_all, n_all)
    sp = st["seam_pct"]
    P.say("piece %s restored: %d tiles, the slim lens shows %.1f %% of the box%s" % (
        name, n_all, 100.0 * shown, "" if sp is None else "; neighbouring tiles differ by %.3f %% of white at most (rms %.4f %%)" % (sp["max"], sp["rms"])))
    return 0


STAGE_FN = {"frame": stage_frame, "whole": stage_whole}
assert tuple(STAGE_FN) == WHOLE_STAGES


# -------------------------------------------------------------------------------------------------------------------- driver
def run_whole(job_file, scene="texture", box=None, core=None, rest_seconds=0.0, device=None):
    """one piece from the pictures to the restored picture: every step as its own process, a step that runs out of time is run
    again (it continues).  box None: the whole sensor; 'middle': a part around the middle of the sensor."""
    job = P.Job(job_file, device)
    for role in ROLES:
        if not (job.work / "learn" / role / "state.json").is_file():
            raise SystemExit("%s 의 학습 결과가 아직 없습니다. 먼저 전체 흐름을 렌즈 학습까지 돌리십시오: python -m lensrestore run %s --to learn"
                             % (LENS_WORDS[role], job_file))
    name = request(job, scene, box, core)
    d, req = _request(job, name)
    b = req["box"]
    P.say("piece %s: scene %s, box x %d..%d, y %d..%d (%d x %d pixels) -> %s" % (name, req["scene"], b[0], b[2], b[1], b[3], b[2] - b[0], b[3] - b[1], d))
    for stage, lens in STEPS:
        cmd = ([sys.executable, "-m", "lensrestore", "stage", str(job_file), stage, "--piece", name] + (["--lens", lens] if lens else [])
               + (["--device", device] if device else []))
        words = "%s%s" % (stage, " " + lens if lens else "")
        for k in range(MAX_REPEATS):
            P.say("stage %s%s" % (words, "" if k == 0 else " (continued, %d)" % (k + 1)))
            rc = subprocess.call(cmd)
            if rest_seconds > 0:
                time.sleep(rest_seconds)
            if rc != 3:
                break
        if rc == 3:
            P.say("단계 %s 가 %d번 이어 돌아도 끝나지 않았습니다. 작업 파일의 compute.minutes_per_stage 를 늘려 보십시오." % (words, MAX_REPEATS))
            return 2
        if rc != 0:
            P.say("stopped at stage %s (exit code %d)" % (words, rc))
            return rc
    P.say("all stages done")
    return 0


def forget(job, name):
    """remove a piece"""
    d = folder(job, name)
    if d.is_dir():
        _remove(d)
        P.say("removed %s" % d)
    return 0
