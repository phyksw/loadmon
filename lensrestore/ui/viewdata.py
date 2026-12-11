# -*- coding: utf-8 -*-
"""Pictures for the page's comparison view, made on request from the arrays the stages have stored (numpy is loaded here, when the
first picture is asked for: the page itself opens without it).

A picture SET is one object region seen in several LAYERS on the same pixel grid, so that a crop box means the same place in every
layer:

    raw      the slim lens as it took the picture (same sensor pixels; the object sits elsewhere and has another size)
    before   the slim-lens picture with position and brightness corrected only (no sharpening)
    after    restored
    plain    restored before the side-lobe clamp (only when the clamp is on)
    target   the target lens
    res_after, res_before     after - target and before - target, around mid grey, times a gain

Sets of the test places: 'place:<view>:<scene>', the scored box (256 x 256 pixels) of a test place.

The arrays hold linear light, 1.0 = white.  Pictures are shown with the display curve the verdict pictures use (power 1/2.2);
differences are taken in linear light."""
import json
import struct
import threading
import zlib
from pathlib import Path

SCENES = ("texture", "edge", "flat")
SCENE_WORDS = {"edge": "경계 장면 (기울어진 사각형)", "texture": "무늬 장면 (낙엽 무늬)", "flat": "흰 면"}
LAYER_WORDS = {"raw": "슬림 렌즈 (찍힌 그대로)", "before": "복원 전 (위치와 밝기만 맞춤)", "after": "복원 후", "plain": "복원 후 (곁봉우리 깎기 전)",
               "target": "타겟 렌즈", "res_after": "잔차: 복원 후 - 타겟", "res_before": "잔차: 복원 전 - 타겟"}
LAYERS = tuple(LAYER_WORDS)
RESIDUALS = {"res_after": ("after", "target"), "res_before": ("before", "target")}
GAINS = (2.0, 4.0, 8.0, 16.0, 32.0, 64.0)
#: the file every plain layer of a test place is read from (in the work folder)
LAYER_FILE = {"raw": "scenes/slim.npz", "before": "restore/slim.npz", "after": "restore/slim.npz", "plain": "restore/slim.npz",
              "target": "scenes/target.npz"}
MAX_SIDE = 2048                       # the largest picture sent in one answer; a larger crop is reduced
CACHE_BYTES = 256 * 2 ** 20


class ViewError(Exception):
    """a picture that cannot be made, said in words for the page"""


def _np():
    try:
        import numpy
    except Exception:  # noqa: BLE001
        raise ViewError("그림을 만드는 데 쓰는 패키지 (numpy) 가 아직 없습니다. 1. 준비 에서 설치하십시오.") from None
    return numpy


def png(rgb):
    """PNG bytes of an (H, W, 3) uint8 array (written here: the page must not need a picture library)"""
    np = _np()
    h, w = int(rgb.shape[0]), int(rgb.shape[1])
    rows = np.zeros((h, 1 + 3 * w), np.uint8)
    rows[:, 1:] = np.ascontiguousarray(rgb, np.uint8).reshape(h, 3 * w)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows.tobytes(), 1)) + chunk(b"IEND", b""))


class _Cache:
    """arrays read from the work folder, kept while their file is unchanged (a few hundred MB at most)"""

    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}                  # (path, array name) -> (file change time, size, array)
        self.order = []

    def get(self, path, name, load):
        path = Path(path)
        try:
            st = path.stat()
        except OSError:
            raise ViewError("파일이 없습니다: %s" % path.name) from None
        key, stamp = (str(path), name), (st.st_mtime_ns, st.st_size)
        with self.lock:
            hit = self.items.get(key)
            if hit is not None and hit[0] == stamp:
                self.order.remove(key)
                self.order.append(key)
                return hit[1]
        arr = load(path, name)
        with self.lock:
            if key in self.items:
                self.order.remove(key)
            self.items[key] = (stamp, arr)
            self.order.append(key)
            while len(self.order) > 1 and sum(a.nbytes for _s, a in self.items.values()) > CACHE_BYTES:
                self.items.pop(self.order.pop(0), None)
        return arr


CACHE = _Cache()


def _npz_array(path, name):
    np = _np()
    try:
        with np.load(path, allow_pickle=False) as z:
            if name not in z.files:
                raise ViewError("이 그림은 아직 없습니다 (%s 의 %s)" % (path.name, name))
            a = np.asarray(z[name], np.float32)
    except ViewError:
        raise
    except Exception as ex:  # noqa: BLE001  (a file that is being written, or cut off)
        raise ViewError("%s 를 읽지 못했습니다 (%s). 단계가 쓰는 중이면 잠시 뒤에 다시 보십시오." % (path.name, type(ex).__name__)) from None
    if a.ndim != 3 or a.shape[0] != 3:
        raise ViewError("%s 의 %s 는 색 그림이 아닙니다" % (path.name, name))
    return a


def _json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _names(p):
    """the names of the arrays in a stage's file; None when the file is there and cannot be read (cut off, or not such a file)"""
    import time
    import zipfile
    p = Path(p)
    for again in (True, False):
        if not p.is_file():
            return set()
        try:
            with zipfile.ZipFile(p) as z:
                return {n[:-4] for n in z.namelist() if n.endswith(".npy")}
        except zipfile.BadZipFile:
            return None
        except OSError:                  # the stage is moving a new file over it at this moment: once more
            if again:
                time.sleep(0.05)
    return None


def _verdict(work):
    """(the verdict of every test place, is it older than the pictures).  A verdict file that is older than the pictures it would
    be shown beside (a stage before the judge stage was run again, the judge stage not yet) says nothing about them."""
    f = work / "result" / "verdict.json"
    places = {p.get("place"): p for p in ((_json(f) or {}).get("places") or []) if isinstance(p, dict)}
    if not places:
        return {}, False
    try:
        made = f.stat().st_mtime_ns
    except OSError:
        return {}, False
    for q in (work / "restore" / "slim.npz", work / "scenes" / "slim.npz", work / "scenes" / "target.npz"):
        try:
            if q.stat().st_mtime_ns > made:
                return {}, True
        except OSError:
            pass
    return places, False


def _stamp(files):
    """a short word that changes when one of the files does (change time and size)"""
    marks = []
    for p in sorted(str(q) for q in files):
        try:
            st = Path(p).stat()
            marks.append((Path(p).name, st.st_mtime_ns, st.st_size))
        except OSError:
            marks.append((Path(p).name, None, None))
    return "%08x" % (zlib.crc32(repr(marks).encode("utf-8")) & 0xFFFFFFFF)


def frame(work):
    """[width, height] of the sensor in pixels, read from the test place at the centre of the picture (its scored box sits around the
    centre of the sensor); None when there is no such place"""
    tv, _sv = _place_views(Path(work))
    for v in tv.values():
        try:
            if float(v.get("r", 1.0)) == 0.0:
                x0, y0, x1, y1 = [int(q) for q in v["score_box_native"]]
                if x0 + x1 > 0 and y0 + y1 > 0:
                    return [x0 + x1, y0 + y1]
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _place_views(work):
    tv = {v["view"]: v for v in (_json(work / "scenes" / "views.json") or []) if isinstance(v, dict) and "view" in v}
    sv = {v["view"]: v for v in (_json(work / "scenes" / "slim_views.json") or []) if isinstance(v, dict) and "view" in v}
    return tv, sv


def place_layers(work, view, scene, tv=None, sv=None, names=None):
    """the layers a test place has so far: {layer: (file, array name, box in that array or None)}"""
    work = Path(work)
    if tv is None:
        tv, sv = _place_views(work)
    f_t, f_s, f_r = work / "scenes" / "target.npz", work / "scenes" / "slim.npz", work / "restore" / "slim.npz"
    if names is None:
        names = {f: _names(f) or set() for f in (f_t, f_s, f_r)}
    out = {}
    key = "%s|%s" % (scene, view)
    if view in tv and key in names[f_t]:
        out["target"] = (f_t, key, [int(q) for q in tv[view]["score_box"]])
    if view in sv and not sv[view].get("skip") and key in names[f_s]:
        out["raw"] = (f_s, key, [int(q) for q in sv[view]["score_box"]])
    for layer, tail in (("before", "remap"), ("after", "restored"), ("plain", "restored_plain")):
        if key + "|" + tail in names[f_r]:
            out[layer] = (f_r, key + "|" + tail, None)
    return out


def sets(work, text_of, notes=None):
    """the picture sets of a work folder, for the page.  text_of(view) names a test place in words.
    notes: a dict that is filled with what the page must say beside the sets ('unreadable': files that are there and cannot be
    read; 'verdict_old': the verdict file is older than the pictures)"""
    work = Path(work)
    tv, sv = _place_views(work)
    read = {f: _names(f) for f in (work / "scenes" / "target.npz", work / "scenes" / "slim.npz", work / "restore" / "slim.npz")}
    names = {f: n or set() for f, n in read.items()}
    verdict, old = _verdict(work)
    if notes is not None:
        notes["unreadable"] = [f.relative_to(work).as_posix() for f, n in read.items() if n is None]
        notes["verdict_old"] = old
    out = []
    for view in tv:
        for scene in SCENES:
            lay = place_layers(work, view, scene, tv, sv, names)
            if not lay:
                continue
            x0, y0, x1, y1 = tv[view]["score_box"]
            have = [k for k in LAYERS if k in lay]
            have += [k for k, (a, b) in RESIDUALS.items() if a in lay and b in lay]
            v = verdict.get(view) or {}
            slim = sv.get(view) or {}
            seen = slim.get("seen")
            out.append({"id": "place:%s:%s" % (view, scene), "kind": "place", "place": view, "scene": scene, "place_words": text_of(tv[view]),
                        "scene_words": SCENE_WORDS[scene], "w": int(x1 - x0), "h": int(y1 - y0), "layers": have,
                        "stamp": _stamp({q[0] for q in lay.values()}),
                        "box_native": [int(q) for q in tv[view].get("score_box_native") or [0, 0, 0, 0]],
                        # a place the slim lens does not show is neither restored nor judged ('outside', 'apart'), whatever is run
                        "skip": slim.get("skip") or None, "seen": float(seen) if isinstance(seen, (int, float)) else None,
                        "verdict_old": old,
                        "judged": bool(v.get("judged")), "pass": bool(v.get("pass")), "why": list(v.get("why") or [])})
    return out


def _layer_array(work, set_id, layer):
    """(the array of a plain layer, cut to the set's grid)"""
    parts = str(set_id).split(":")
    if len(parts) != 3 or parts[0] != "place" or parts[2] not in SCENES:
        raise ViewError("없는 그림 묶음입니다: %s" % set_id)
    work = Path(work)
    lay = place_layers(work, parts[1], parts[2])
    if layer not in lay:
        rel = LAYER_FILE.get(layer)
        if rel and _names(work / rel) is None:           # the file is there and cannot be read: 'not yet' would be wrong
            raise ViewError("%s 를 읽지 못했습니다 (파일이 잘렸거나 다른 형식입니다). 3. 실행 에서 그 단계를 다시 실행하면 다시 만듭니다." % rel)
        raise ViewError("이 그림은 아직 없습니다: %s" % LAYER_WORDS.get(layer, layer))
    f, name, box = lay[layer]
    a = CACHE.get(f, name, _npz_array)
    if box is not None:
        x0, y0, x1, y1 = box
        a = a[:, y0:y1, x0:x1]
    return a


def _crop(a, box):
    h, w = a.shape[-2:]
    if box is None:
        return a, [0, 0, w, h]
    x0, y0, x1, y1 = [int(round(float(q))) for q in box]
    x0, y0, x1, y1 = max(0, min(x0, w - 1)), max(0, min(y0, h - 1)), max(1, min(x1, w)), max(1, min(y1, h))
    if x1 <= x0 or y1 <= y0:
        raise ViewError("자를 영역이 비었습니다")
    return a[:, y0:y1, x0:x1], [x0, y0, x1, y1]


def _reduce(a, max_side):
    """block means by a whole factor, so that the longer side is at most max_side"""
    np = _np()
    h, w = a.shape[-2:]
    n = max(1, -(-max(h, w) // max(8, int(max_side))))
    if n == 1:
        return a
    hh, ww = (h // n) * n, (w // n) * n
    if hh == 0 or ww == 0:
        return a
    return np.asarray(a[:, :hh, :ww], np.float32).reshape(a.shape[0], hh // n, n, ww // n, n).mean(axis=(2, 4))


def picture(work, set_id, layer, box=None, gain=8.0, max_side=MAX_SIDE):
    """PNG bytes of one layer of a set (a crop box in the set's pixels, or the whole set)"""
    np = _np()
    work = Path(work)
    max_side = max(16, min(int(max_side or MAX_SIDE), MAX_SIDE))
    if layer in RESIDUALS:
        a, b = (_crop(_layer_array(work, set_id, k), box)[0] for k in RESIDUALS[layer])
        if a.shape != b.shape:
            raise ViewError("두 그림의 크기가 달라 잔차를 내지 못했습니다")
        g = float(gain) if float(gain) in GAINS else 8.0
        d = _reduce(np.asarray(a, np.float32) - np.asarray(b, np.float32), max_side)
        rgb = np.clip(0.5 + g * d, 0.0, 1.0)
    elif layer in LAYER_WORDS:
        a = _reduce(_crop(_layer_array(work, set_id, layer), box)[0], max_side)
        rgb = np.clip(np.asarray(a, np.float32), 0.0, 1.0) ** (1.0 / 2.2)
    else:
        raise ViewError("없는 그림입니다: %s" % layer)
    return png((255.0 * rgb.transpose(1, 2, 0) + 0.5).astype(np.uint8))


def stats(work, set_id, box=None):
    """numbers of the two residuals inside a crop box: root mean square and largest difference per colour (in % of white), and
    how much of the difference before the restoration is left after it"""
    np = _np()
    work = Path(work)
    out = {"box": None, "after": None, "before": None, "left": None}
    arrays = {}
    for k in ("after", "before", "target"):
        try:
            arrays[k], out["box"] = _crop(_layer_array(work, set_id, k), box)
        except ViewError:
            arrays[k] = None
    for k in ("after", "before"):
        a, t = arrays[k], arrays["target"]
        if a is None or t is None or a.shape != t.shape:
            continue
        d = np.asarray(a, np.float64) - np.asarray(t, np.float64)
        out[k] = {"rms_pct": [round(100.0 * float(np.sqrt(np.mean(d[c] ** 2))), 4) for c in range(d.shape[0])],
                  "max_pct": [round(100.0 * float(np.abs(d[c]).max()), 3) for c in range(d.shape[0])],
                  "rms_all_pct": round(100.0 * float(np.sqrt(np.mean(d ** 2))), 4)}
    if out["after"] and out["before"] and out["before"]["rms_all_pct"] > 0:
        out["left"] = round(out["after"]["rms_all_pct"] / out["before"]["rms_all_pct"], 4)
    return out
