# -*- coding: utf-8 -*-
"""Pieces for the page's comparison view: a box of the sensor (the whole picture or a part of it) taken through both lenses and
restored by 'python -m lensrestore whole' (lensrestore/whole.py writes them, tile by tile).

A piece is a picture set like a test place (viewdata.py), only larger: up to the whole sensor.  Its arrays are therefore never
loaded whole: every answer reads the rows it needs, reduces them and lets go of the file again (a stage may be writing it, or may
want to replace it).  A piece that is still being made can be looked at: what is not there yet is black, and the pixels that are
not restored (yet, or because the slim lens does not show them) are hatched in the restored layers.

Standard library at import (the page opens before any package is installed); numpy when the first picture is asked for."""
import hashlib
import json
import re
import shutil
import threading
import time
import zlib
from pathlib import Path

from lensrestore import names as NM
from lensrestore.names import PIECE_NAME, ROLES
from lensrestore.ui import viewdata as VD

NAME = re.compile("^" + PIECE_NAME + "$")
ARRAYS = {"target": "target.npy", "raw": "slim.npy", "before": "before.npy", "after": "after.npy", "plain": "plain.npy"}
MARKED = ("before", "after", "plain")        # layers in which the pixels that are not restored are hatched (and the residuals)
VALUES = 12 * 2 ** 20                        # values read at a time (48 MB as float32)
KEEP_PICTURES = 48 * 2 ** 20                 # bytes of finished pictures kept for the next request of the same view
KEEP_NUMBERS = 64
BYTES_PER_PIXEL = 61                         # what a piece takes on the disk: five pictures of 12 bytes a pixel and the mark
FORMAT = 1                                   # the format of lensrestore/whole.py this module reads
STEPS = (("frame", "target"), ("frame", "slim"), ("whole", None))       # the steps of 'python -m lensrestore whole', as it prints them
FORGET_SECONDS = 5.0                         # how long the removal of a piece waits for a file that is held open
HEAVY = threading.Lock()                     # one large answer at a time (each reads tens of megabytes of the arrays)


def _json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _mark(p):
    try:
        st = Path(p).stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _box(b, most=None):
    """four whole numbers x0 < x1, y0 < y1 (inside 0..most when given), else None"""
    try:
        x0, y0, x1, y1 = [int(q) for q in b]
    except (TypeError, ValueError):
        return None
    if not (0 <= x0 < x1 and 0 <= y0 < y1) or (most is not None and (x1 > most[0] or y1 > most[1])):
        return None
    return [x0, y0, x1, y1]


_MARKS = {}                                  # learned lens description file -> ((time, size), its mark)


def learned_marks(work):
    """the marks of the two learned lens description files as they are now (lensrestore/whole.py writes the same marks into the
    plan of a piece); a file is read again only when it has changed"""
    out = {}
    for role in ROLES:
        f = Path(work) / "learn" / role / "state.json"
        m = _mark(f)
        if m is None:
            out[role] = None
            continue
        hit = _MARKS.get(str(f))
        if hit is None or hit[0] != m:
            try:
                hit = (m, hashlib.sha1(f.read_bytes()).hexdigest()[:16])
            except OSError:
                out[role] = None
                continue
            if len(_MARKS) > 64:
                _MARKS.clear()
            _MARKS[str(f)] = hit
        out[role] = hit[1]
    return out


def scene_words(scene):
    if scene in VD.SCENE_WORDS:
        return VD.SCENE_WORDS[scene]
    if isinstance(scene, str) and scene.startswith("picture:"):
        return "사진: " + scene[len("picture:"):].replace("\\", "/").rsplit("/", 1)[-1]
    return str(scene)


def _piece(d, now=None):
    """what a piece folder holds: None when it is not a piece of this format.  now: the marks of the learned lens descriptions
    as they are (learned_marks), to tell a piece made with lenses that were learned again since"""
    d = Path(d)
    req = _json(d / "request.json")
    if not NAME.match(d.name) or not isinstance(req, dict) or req.get("format") != FORMAT or not isinstance(req.get("scene"), str):
        return None
    box = _box(req.get("box"))
    if box is None:
        return None
    plan = _json(d / "plan.json")
    if not (isinstance(plan, dict) and plan.get("format") == FORMAT and plan.get("box") == box and isinstance(plan.get("tiles"), list)
            and isinstance(plan.get("shots"), dict)):
        plan = None
    st = _json(d / "state.json") if plan is not None else None
    if not (isinstance(st, dict) and st.get("key") == plan.get("key")):
        st = None
    w, h = box[2] - box[0], box[3] - box[1]
    p = {"dir": d, "name": d.name, "scene": req["scene"], "box": box, "w": w, "h": h, "asked": str(req.get("asked") or ""),
         "slim_box": _box(plan.get("slim_box")) if plan else None, "planned": plan is not None}
    tiles = plan["tiles"] if plan else []
    real = [isinstance(t, dict) and bool(t.get("window")) for t in tiles]
    done_t = st.get("tiles") if st and isinstance(st.get("tiles"), list) and len(st["tiles"]) == len(tiles) else [False] * len(tiles)
    p["tiles"] = [sum(1 for r, ok in zip(real, done_t) if r and ok), sum(real)]
    p["left_out"] = len(tiles) - sum(real)                 # tiles the slim lens does not show, or shows too far away
    p["shots"] = {}
    for role in ("target", "slim"):
        want = plan["shots"].get(role) if plan and isinstance(plan["shots"].get(role), list) else []
        got = st["shots"].get(role) if st and isinstance(st.get("shots"), dict) and isinstance(st["shots"].get(role), list) else []
        p["shots"][role] = [sum(1 for x in got[:len(want)] if x), len(want)]
    p["done"] = bool(st and st.get("done"))
    p["shown"] = st.get("shown") if p["done"] else None
    p["seam_pct"] = st.get("seam_pct") if p["done"] and isinstance(st.get("seam_pct"), dict) else None
    mw = st.get("made_with") if st else None                # the settings of the job file the restored tiles were made with
    p["made_with"] = ({"mtf_lp_mm": float(mw["mtf_lp_mm"]), "side_lobe_clamp": bool(mw.get("side_lobe_clamp")),
                       "strength": str(mw.get("strength") or "ramp")}
                      if isinstance(mw, dict) and isinstance(mw.get("mtf_lp_mm"), (int, float)) and not isinstance(mw.get("mtf_lp_mm"), bool) else None)
    p["seconds"] = {k: float(v) for k, v in (st.get("seconds") or {}).items() if isinstance(v, (int, float))} if st else {}
    files = {k: _mark(d / f) for k, f in ARRAYS.items()}
    has = []
    if files["target"] and p["shots"]["target"][0]:
        has.append("target")
    if files["raw"] and p["slim_box"] and p["shots"]["slim"][0]:
        has.append("raw")
    if p["tiles"][0] and _mark(d / "seen.npy"):
        has += [k for k in MARKED if files[k]]
    p["layers"] = [k for k in VD.LAYERS if k in has] + [k for k, (a, b) in VD.RESIDUALS.items() if a in has and b in has]
    marks = [_mark(d / "plan.json"), _mark(d / "state.json")] + [(m[1] if m else None) for m in files.values()]
    p["stamp"] = "%08x" % (zlib.crc32(repr(marks).encode("utf-8")) & 0xFFFFFFFF)
    p["bytes"] = sum(m[1] for m in list(files.values()) + [_mark(d / "seen.npy")] if m)
    # how fast this computer was: seconds for a million pixels (the page's guess for the next piece)
    p["speed"] = None
    if p["done"] and plan and p["tiles"][1]:
        area = lambda boxes: sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes if _box(b)) / 1e6  # noqa: E731
        shot = area(plan["shots"].get("target") or []) + area(plan["shots"].get("slim") or [])
        took = p["seconds"].get("target", 0.0) + p["seconds"].get("slim", 0.0)
        rest = area([t["core"] for t, r in zip(tiles, real) if r])
        if shot > 0 and rest > 0 and took > 0 and p["seconds"].get("restore", 0.0) > 0:
            p["speed"] = {"shot": round(took / shot, 2), "restore": round(p["seconds"]["restore"] / rest, 2)}
    s = req.get("sensor")                                   # [width, height] of the sensor the piece was made for
    p["sensor"] = [int(s[0]), int(s[1])] if isinstance(s, list) and len(s) == 2 and all(isinstance(q, int) and q > 0 for q in s) else None
    p["whole"] = p["sensor"] is not None and box == [0, 0] + p["sensor"]
    was = plan.get("learned") if plan else None
    p["stale"] = bool(now is not None and isinstance(was, dict) and any(was.get(r) != now.get(r) for r in ROLES))
    return p


def pieces(work):
    """the pieces of a work folder, the newest request first"""
    base = Path(work) / "whole"
    try:
        dirs = [q for q in base.iterdir() if q.is_dir()]
    except OSError:
        return []
    now = learned_marks(work)
    out = [p for p in (_piece(q, now) for q in dirs) if p is not None]
    out.sort(key=lambda p: (p["asked"], p["name"]), reverse=True)
    return out


def place_of(box):
    return "box:%d-%d-%d-%d" % tuple(box)


def place_words(p):
    b = p["box"]
    if p["whole"]:
        return "전체 영상 (%d x %d 화소)" % (p["w"], p["h"])
    return "부분 %d x %d 화소 (가로 %d~%d, 세로 %d~%d)" % (p["w"], p["h"], b[0], b[2], b[1], b[3])


def listing(work):
    """(the picture sets of the pieces that have something to show, every piece as the page lists it)"""
    sets, rows = [], []
    for p in pieces(work):
        row = {"name": p["name"], "set": "frame:" + p["name"], "scene": p["scene"], "scene_words": scene_words(p["scene"]), "box": p["box"],
               "w": p["w"], "h": p["h"], "whole": p["whole"], "sensor": p["sensor"], "place_words": place_words(p), "asked": p["asked"], "planned": p["planned"],
               "shots": p["shots"], "tiles": p["tiles"], "left_out": p["left_out"], "done": p["done"], "shown": p["shown"],
               "seam_pct": p["seam_pct"], "seconds": p["seconds"], "bytes": p["bytes"], "speed": p["speed"], "has": bool(p["layers"]),
               "stale": p["stale"], "made_with": p["made_with"]}
        rows.append(row)
        if p["layers"]:
            sets.append({"id": row["set"], "kind": "frame", "place": place_of(p["box"]), "scene": p["scene"], "place_words": row["place_words"],
                         "scene_words": row["scene_words"], "w": p["w"], "h": p["h"], "layers": p["layers"], "stamp": p["stamp"],
                         "box_native": p["box"], "judged": False, "pass": False, "why": [], "piece": row})
    return sets, rows


def command(body, size, job_dir=None):
    """a request of the page for one piece ({scene, all or box}) as the arguments of 'python -m lensrestore whole JOB': (the
    arguments after the job file, the request in words, the picture set it makes).  job_dir: the folder of the job file (its photos
    are scenes too)"""
    if size is None:
        raise VD.ViewError("센서 파일에서 화소 수 (width_px, height_px) 를 읽지 못했습니다. 2. 작업과 파일 에서 센서 파일을 확인하십시오.")
    W, H = int(size[0]), int(size[1])
    scene = str(body.get("scene") or NM.PIECE_SCENES[0])
    choices = scene_choices(job_dir)
    if scene not in [q[0] for q in choices]:
        raise VD.ViewError("장면을 다시 고르십시오: %s" % ", ".join(q[1] for q in choices))
    if body.get("all"):
        box = [0, 0, W, H]
        args, words = ["--scene", scene, "--all"], "전체 복원 (%d x %d 화소)" % (W, H)
    else:
        box = NM.piece_box(body.get("box"), W, H)
        if box is None:
            raise VD.ViewError("부분 복원의 범위를 다시 고르십시오: 가로와 세로 %d 화소 이상이고 센서 (%d x %d 화소) 안이어야 합니다" % (NM.PIECE_MIN_SIDE, W, H))
        args, words = ["--scene", scene, "--box", ",".join(str(q) for q in box)], "부분 복원 (%d x %d 화소)" % (box[2] - box[0], box[3] - box[1])
    return args, "%s, %s" % (words, scene_words(scene)), "frame:" + NM.piece_name(scene, box)


def scene_choices(job_dir=None):
    """the scenes a new piece can show: the built-in ones, then the photos of the job (the 'pictures' folder beside the job file), as
    [value for the command, words, first part of the piece's folder name]"""
    out = [[s, VD.SCENE_WORDS[s], s] for s in NM.PIECE_SCENES]
    for q in (NM.list_pictures(job_dir) if job_dir else []):
        spec = "picture:" + q["rel"]
        out.append([spec, scene_words(spec), NM.piece_scene_slug(spec)])
    return out


def offer(work, size, job_dir=None):
    """(the picture sets of the pieces, what the page needs to offer new ones and to list those there are).  job_dir: the folder of
    the job file, whose photos are offered as scenes too"""
    work = Path(work)
    sets, rows = listing(work)
    try:
        free = shutil.disk_usage(work if work.is_dir() else work.parent).free
    except OSError:
        free = None
    size = [int(size[0]), int(size[1])] if size else None
    speed = {}                                    # the newest finished range of each way to restore (they take different times)
    for r in rows:
        if r["speed"] and not r["stale"]:
            speed.setdefault((r["made_with"] or {}).get("strength") or "ramp", r["speed"])
    return sets, {"pieces": rows, "sensor": size, "learned": all((work / "learn" / r / "state.json").is_file() for r in ROLES),
                  "bytes_per_pixel": BYTES_PER_PIXEL, "grid": NM.PIECE_GRID, "min_side": NM.PIECE_MIN_SIDE,
                  "middle": NM.piece_middle(*size) if size else None, "scenes": scene_choices(job_dir),
                  "speed": speed, "free_bytes": free}


def forget(work, name):
    """remove a piece from the work folder; True when it was there"""
    if not NAME.match(str(name)):
        raise VD.ViewError("복원 범위의 이름이 맞지 않습니다: %s" % name)
    d = Path(work) / "whole" / str(name)
    if not d.is_dir():
        return False
    end = time.time() + FORGET_SECONDS
    with HEAVY:                                  # every read of the arrays in this process happens inside this lock
        try:
            # the request goes last: as long as anything is left the piece stays in the list and can be removed again
            for q in sorted(d.iterdir(), key=lambda q: (q.name == "request.json", q.name)):
                _gone(q, end)
            _gone(d, end)
        except OSError as ex:
            raise VD.ViewError("%s 를 다 지우지 못했습니다 (%s). 다른 프로그램이 그 파일을 열고 있으면 닫고, 잠시 뒤에 지우기를 다시 누르십시오."
                               % (d.name, type(ex).__name__)) from None
    return True


def _gone(path, end):
    """remove a file or a folder; one that is held open for a moment (a picture being read) is tried again until `end`"""
    while True:
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            if time.time() >= end:
                raise
            time.sleep(0.25)


# ------------------------------------------------------------------------------------------------------------ reading in parts
def _find(work, set_id):
    parts = str(set_id).split(":", 1)
    if len(parts) != 2 or parts[0] != "frame" or not NAME.match(parts[1]):
        raise VD.ViewError("없는 그림 묶음입니다: %s" % set_id)
    p = _piece(Path(work) / "whole" / parts[1])
    if p is None:
        raise VD.ViewError("이 복원 범위는 없습니다 (지워졌거나 다시 만드는 중입니다): %s" % parts[1])
    return p


def _clip(box, w, h):
    if box is None:
        return [0, 0, w, h]
    try:
        x0, y0, x1, y1 = [int(round(float(q))) for q in box]
    except (TypeError, ValueError):
        raise VD.ViewError("자를 영역은 숫자 네 개입니다") from None
    x0, y0, x1, y1 = max(0, min(x0, w - 1)), max(0, min(y0, h - 1)), max(1, min(x1, w)), max(1, min(y1, h))
    if x1 <= x0 or y1 <= y0:
        raise VD.ViewError("자를 영역이 비었습니다")
    return [x0, y0, x1, y1]


class _Arrays:
    """the array files of one piece, opened when first read and let go together (with: ... as a)"""

    def __init__(self, np, p):
        self.np, self.p, self.open = np, p, {}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.open.clear()                        # the maps close with their last reference
        return False

    def _map(self, layer):
        if layer not in self.open:
            f = self.p["dir"] / ("seen.npy" if layer == "seen" else ARRAYS[layer])
            try:
                m = self.np.load(f, mmap_mode="r", allow_pickle=False)
            except Exception as ex:  # noqa: BLE001  (missing, being made, or cut off)
                raise VD.ViewError("%s 를 읽지 못했습니다 (%s). 단계가 쓰는 중이면 잠시 뒤에 다시 보십시오." % (f.name, type(ex).__name__)) from None
            want = (self.p["h"], self.p["w"])
            if layer == "raw":
                sb = self.p["slim_box"]
                want = (sb[3] - sb[1], sb[2] - sb[0]) if sb else None
            if want is None or m.shape[-2:] != want or (m.ndim != (2 if layer == "seen" else 3)) or (layer != "seen" and m.shape[0] != 3):
                del m
                raise VD.ViewError("%s 의 크기가 이 복원 범위와 다릅니다 (다시 만드는 중일 수 있습니다)" % f.name)
            self.open[layer] = m
        return self.open[layer]

    def read(self, layer, box):
        """a box of a layer on the pixel grid of the piece: float32 (3, h, w), or (h, w) for the mark of restored pixels; what the
        file does not hold (the slim-lens picture ends where no tile reads it) is 0"""
        np, m = self.np, self._map(layer)
        x0, y0, x1, y1 = box
        ox, oy = 0, 0
        if layer == "raw":                           # the slim-lens picture has its own, larger box
            ox, oy = self.p["box"][0] - self.p["slim_box"][0], self.p["box"][1] - self.p["slim_box"][1]
        out = np.zeros((y1 - y0, x1 - x0) if layer == "seen" else (3, y1 - y0, x1 - x0), np.uint8 if layer == "seen" else np.float32)
        ax0, ay0, ax1, ay1 = x0 + ox, y0 + oy, x1 + ox, y1 + oy
        ix0, iy0, ix1, iy1 = max(ax0, 0), max(ay0, 0), min(ax1, m.shape[-1]), min(ay1, m.shape[-2])
        if ix1 > ix0 and iy1 > iy0:
            out[..., iy0 - ay0:iy1 - ay0, ix0 - ax0:ix1 - ax0] = m[..., iy0:iy1, ix0:ix1]
        return out

    def bands(self, box, n=1):
        """the box in bands of rows that are read at a time (each a multiple of n rows)"""
        x0, y0, x1, y1 = box
        rows = max(n, (VALUES // max(1, 3 * (x1 - x0))) // n * n)
        return [[x0, y, x1, min(y + rows, y1)] for y in range(y0, y1, rows)]

    def reduced(self, layer, box, n):
        """block means by n of a layer inside a box whose sides are multiples of n"""
        np = self.np
        if n == 1:
            return np.concatenate([self.read(layer, b) for b in self.bands(box)], axis=-2)
        out = []
        for b in self.bands(box, n):
            a = self.read(layer, b)
            hh, ww = a.shape[-2] // n, a.shape[-1] // n
            a = np.asarray(a, np.float32).reshape(a.shape[:-2] + (hh, n, ww, n)).mean(axis=(-3, -1))
            out.append(a)
        return np.concatenate(out, axis=-2)


class _Kept:
    """finished answers kept while the piece is unchanged (its stamp is part of the key)"""

    def __init__(self, most, size):
        self.lock, self.items, self.most, self.size = threading.Lock(), {}, most, size

    def get(self, key):
        with self.lock:
            v = self.items.pop(key, None)
            if v is not None:
                self.items[key] = v                 # the newest last
            return v

    def put(self, key, v):
        with self.lock:
            self.items.pop(key, None)
            self.items[key] = v
            while len(self.items) > 1 and sum(self.size(x) for x in self.items.values()) > self.most:
                self.items.pop(next(iter(self.items)))
        return v


PICTURES = _Kept(KEEP_PICTURES, len)
NUMBERS = _Kept(KEEP_NUMBERS, lambda _v: 1)


def covered(w, h, box, max_side):
    """(the box a picture answer covers, the whole factor it is reduced by): the asked box inside a set of w x h pixels, reduced so
    that its longer side is at most max_side, and cut to a multiple of that factor"""
    box = _clip(box, w, h)
    max_side = max(16, min(int(max_side or VD.MAX_SIDE), VD.MAX_SIDE))
    n = max(1, -(-max(box[2] - box[0], box[3] - box[1]) // max_side))
    if min(box[2] - box[0], box[3] - box[1]) < n:
        n = 1
    return [box[0], box[1], box[0] + (box[2] - box[0]) // n * n, box[1] + (box[3] - box[1]) // n * n], n


def picture(work, set_id, layer, box=None, gain=8.0, max_side=VD.MAX_SIDE, with_box=False):
    """PNG bytes of one layer of a piece: a crop box in the piece's pixels (or all of it), reduced by a whole factor so that its
    longer side is at most max_side.  with_box: (the bytes, the box they cover, the factor)"""
    np = VD._np()
    p = _find(work, set_id)
    if layer not in VD.LAYER_WORDS:
        raise VD.ViewError("없는 그림입니다: %s" % layer)
    if layer not in p["layers"]:
        raise VD.ViewError("이 그림은 아직 없습니다: %s" % VD.LAYER_WORDS[layer])
    box, n = covered(p["w"], p["h"], box, max_side)
    try:
        g = float(gain) if float(gain) in VD.GAINS else 8.0
    except (TypeError, ValueError):
        g = 8.0
    key = (str(p["dir"]), p["stamp"], layer, tuple(box), g if layer in VD.RESIDUALS else 0.0, n)
    png = PICTURES.get(key)
    if png is None:
        with HEAVY:
            png = PICTURES.get(key)                              # the same picture, asked for a moment earlier
            if png is None:
                with _Arrays(np, p) as a:
                    if layer in VD.RESIDUALS:
                        one, two = VD.RESIDUALS[layer]
                        rgb = np.clip(0.5 + g * (a.reduced(one, box, n) - a.reduced(two, box, n)), 0.0, 1.0)
                    else:
                        rgb = np.clip(a.reduced(layer, box, n), 0.0, 1.0) ** (1.0 / 2.2)
                    if layer in MARKED or layer in VD.RESIDUALS:
                        off = a.reduced("seen", box, n) < 0.5    # not restored: not shown by the slim lens, or not done yet
                        if off.any():
                            yy, xx = np.indices(off.shape)
                            dark = ((xx + yy) // 6) % 2 == 0
                            rgb[:, off & dark] = 0.10
                            rgb[:, off & ~dark] = 0.17
                png = PICTURES.put(key, VD.png((255.0 * rgb.transpose(1, 2, 0) + 0.5).astype(np.uint8)))
    return (png, box, n) if with_box else png


STRIP = 512                                  # rows of the target picture looked through at a time for the spot of a piece
SPOT_STEP = 4                                # the squares of a piece are tried every this many pixels
LOOK_LOCK = threading.Lock()                 # one fine-detail map made at a time (the arrays are read under HEAVY a strip at a time,
_MAP = {"key": None, "blocks": None}         # so the pictures of the page are not held up by the arithmetic); the map of the last
                                             # piece looked at: its target picture does not change while its tiles are restored


def _detail_blocks(np, p, f_spec):
    """capped(detail_amp(target picture), SPOT_STEP) of a piece, made a strip at a time with true rows around each strip (the map
    is the one of the whole picture), kept for the next answer while the target picture is unchanged"""
    key = (str(p["dir"]), _mark(p["dir"] / ARRAYS["target"]), f_spec)
    with LOOK_LOCK:
        if _MAP["key"] != key:
            lo, hi = VD.fine_band(f_spec)
            h, w = p["h"], p["w"]
            amp = np.zeros((h, w), np.float32)
            for y0 in range(0, h, STRIP):
                y1 = min(h, y0 + STRIP)
                m0, m1 = max(0, y0 - VD.PAD_PX), min(h, y1 + VD.PAD_PX)
                with HEAVY:
                    with _Arrays(np, p) as a:
                        t = a.read("target", [0, m0, w, m1])
                amp[y0:y1] = VD.detail_amp(t, lo, hi)[y0 - m0:y1 - m0]
                del t
            _MAP.update(key=key, blocks=VD.capped(amp, SPOT_STEP))
        return _MAP["blocks"]


def look(work, set_id, f_spec=None, lp_mm=None):
    """where the comparison view opens a piece: the SPOT_PX square of the target picture with the most fine detail, inside the
    restored part when there is one (as viewdata.look; the pictures of a piece get no numbers).  inside: the square was looked for
    among the restored pixels only; done: the piece is finished (a piece that is being made can find a better square later)"""
    np = VD._np()
    p = _find(work, set_id)
    key = ("frame", str(p["dir"]), p["stamp"], f_spec)
    hit = VD.LOOKS.get(key)
    if hit is not None:
        return hit
    out = {"spot": None, "kind": None, "values": {}, "lp_mm": [lp_mm, 2 * lp_mm] if lp_mm else None, "plain": None,
           "inside": False, "done": bool(p.get("done"))}
    s, h, w = VD.SPOT_PX, p["h"], p["w"]
    if "target" in p["layers"] and w > s and h > s:
        marks = any(k in p["layers"] for k in MARKED) and _mark(p["dir"] / "seen.npy") is not None
        blocks = _detail_blocks(np, p, f_spec)
        seen = None
        if marks:
            with HEAVY:
                with _Arrays(np, p) as a:
                    seen = a.read("seen", [0, 0, w, h])
        at = VD.best_square(blocks, s, seen, SPOT_STEP)
        if at is not None:
            out["spot"], out["inside"] = [at[1], at[0], at[1] + s, at[0] + s], marks
    return VD.LOOKS.put(key, out)


def stats(work, set_id, box=None):
    """numbers of the two residuals inside a crop box, over the restored pixels only: root mean square and largest difference per
    colour (in % of white), how much of the difference before the restoration is left after it, and the share of the box that is
    restored"""
    np = VD._np()
    p = _find(work, set_id)
    box = _clip(box, p["w"], p["h"])
    out = {"box": box, "after": None, "before": None, "left": None, "seen_pct": None}
    kinds = [k for k in ("after", "before") if k in p["layers"]]
    if "target" not in p["layers"] or not kinds:
        return out
    key = (str(p["dir"]), p["stamp"], tuple(box))
    hit = NUMBERS.get(key)
    if hit is not None:
        return hit
    acc = {k: [np.zeros(3), np.zeros(3)] for k in kinds}
    count = 0
    with HEAVY:
        hit = NUMBERS.get(key)                                   # the same numbers, asked for a moment earlier
        if hit is not None:
            return hit
        with _Arrays(np, p) as a:
            for b in a.bands(box):
                on = a.read("seen", b) > 0
                if not on.any():
                    continue
                count += int(on.sum())
                t = a.read("target", b)[:, on].astype(np.float64)
                for k in kinds:
                    d = a.read(k, b)[:, on].astype(np.float64) - t
                    acc[k][0] += (d ** 2).sum(axis=1)
                    acc[k][1] = np.maximum(acc[k][1], np.abs(d).max(axis=1))
    out["seen_pct"] = round(100.0 * count / float((box[2] - box[0]) * (box[3] - box[1])), 2)
    if count:
        for k in kinds:
            sq, mx = acc[k]
            out[k] = {"rms_pct": [round(100.0 * float(np.sqrt(sq[c] / count)), 4) for c in range(3)],
                      "max_pct": [round(100.0 * float(mx[c]), 3) for c in range(3)],
                      "rms_all_pct": round(100.0 * float(np.sqrt(sq.sum() / (3.0 * count))), 4)}
        if out["after"] and out["before"] and out["before"]["rms_all_pct"] > 0:
            out["left"] = round(out["after"]["rms_all_pct"] / out["before"]["rms_all_pct"], 4)
    return NUMBERS.put(key, out)
