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
import math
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
SPOT_PX = 64                          # a set opens on its square of most fine detail, this many pixels wide (the report's detail spot):
                                      # the lenses differ in patterns of a few pixels, which a whole set on the screen hides
FINE_BAND = (0.75, 2.25)              # the fine detail looked for: these times the judge frequency (cycles per pixel), at most 0.45
FINE_BAND_PLAIN = (0.09, 0.28)        # ... when the job does not say its judge frequency
KEEP_LOOKS = 256                      # answers of look() kept while their files are unchanged
PAD_PX = 32                           # mirrored border of a picture whose fine detail is looked for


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
    d = _json(f)
    places = {p.get("place"): p for p in ((d if isinstance(d, dict) else {}).get("places") or []) if isinstance(p, dict)}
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


# ------------------------------------------------------------------------------------- where a set opens, the numbers under it
def fine_band(f_spec):
    """(lowest, highest) frequency of the fine detail looked for, cycles per pixel"""
    if not f_spec or f_spec <= 0:
        return FINE_BAND_PLAIN
    return FINE_BAND[0] * f_spec, min(0.45, FINE_BAND[1] * f_spec)


def detail_amp(t, f_lo, f_hi):
    """the amplitude of the fine detail between f_lo and f_hi (cycles per pixel) of a picture (colour, row, column), all colours
    together, at every pixel (row, column); the picture's borders are mirrored, so they do not count as fine detail"""
    np = _np()
    g = np.asarray(t, np.float64)
    n_r, n_c = g.shape[-2:]
    m = PAD_PX
    fy, fx = np.fft.fftfreq(n_r + 2 * m)[:, None], np.fft.fftfreq(n_c + 2 * m)[None, :]
    band = (np.hypot(fy, fx) >= f_lo) & (np.hypot(fy, fx) <= f_hi)
    p = np.zeros((n_r, n_c))
    for c in range(g.shape[0]):
        x = np.pad(g[c] - g[c].mean(), m, mode="reflect")
        p += np.real(np.fft.ifft2(np.fft.fft2(x) * band))[m:m + n_r, m:m + n_c] ** 2
    return np.sqrt(p)


def spot_of(a, size=SPOT_PX, restored=None, step=1):
    """(row, column, amount) of the top left corner of the size x size square with the most fine detail in an amplitude map of
    detail_amp, picked as the comparison report picks its detail spot (report.detail_spot): the amplitude is capped at its 98th
    percentile (and at no less than a fifth of its peak), so a square full of fine texture wins over one bright line.  restored:
    (row, column) marks, only squares restored all through count.  step: the squares are tried every step pixels (a large piece).
    None when the map is smaller than the square or holds no fine detail"""
    a = _np().asarray(a)
    if a.ndim != 2 or a.shape[0] < size or a.shape[1] < size:
        return None
    step = max(1, int(step))
    return best_square(capped(a, step), size, restored, step)


def capped(a, step=1):
    """the amplitude map of detail_amp capped as spot_of caps it and summed over step x step blocks (what best_square looks
    through; it does not depend on which pixels are restored, so a piece that is being made keeps it); None without fine detail"""
    np = _np()
    a = np.asarray(a)
    top = float(a.max()) if a.size else 0.0
    if not top > 1e-9:
        return None
    a = np.minimum(a, max(float(np.percentile(a, 98)), 0.2 * top))
    step = max(1, int(step))
    if step > 1:
        h, w = (a.shape[0] // step) * step, (a.shape[1] // step) * step
        a = a[:h, :w].reshape(h // step, step, w // step, step).sum(axis=(1, 3), dtype=np.float64)
    return a


def best_square(blocks, size=SPOT_PX, restored=None, step=1):
    """spot_of on a map that capped(..., step) made: (row, column, amount) or None"""
    np = _np()
    if blocks is None:
        return None
    step = max(1, int(step))
    n = size // step if step > 1 else size
    if blocks.ndim != 2 or blocks.shape[0] < n or blocks.shape[1] < n:
        return None
    on = None if restored is None else (np.asarray(restored) >= 0.5)
    if on is not None and step > 1:
        h, w = blocks.shape[0] * step, blocks.shape[1] * step
        on = on[:h, :w].reshape(h // step, step, w // step, step).all(axis=(1, 3))

    def sums(v):
        s = np.pad(np.asarray(v, np.float64), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        return s[n:, n:] - s[:-n, n:] - s[n:, :-n] + s[:-n, :-n]
    e = sums(blocks)
    if on is not None:
        e = np.where(sums(on) >= n * n - 0.5, e, -1.0)
    i = int(np.argmax(e))
    if not e.flat[i] > 0:
        return None
    r, c = divmod(i, e.shape[1])
    return int(r) * step, int(c) * step, float(e.flat[i])


def fine_spot(t, f_lo, f_hi, size=SPOT_PX, restored=None):
    """spot_of(detail_amp(...)) of a picture (colour, row, column): where two lenses differ most visibly"""
    g = _np().asarray(t)
    if g.shape[-2] < size or g.shape[-1] < size:
        return None
    return spot_of(detail_amp(g, f_lo, f_hi), size, restored)


def _finite(x):
    """a number for the page (JSON has no NaN or infinity): None when it is not a finite number"""
    return x if isinstance(x, (int, float)) and math.isfinite(x) else None


class _Looks:
    """answers of look(), kept while the files they were made from are unchanged (the stamp is part of the key)"""

    def __init__(self):
        self.lock, self.items = threading.Lock(), {}

    def get(self, key):
        with self.lock:
            return self.items.get(key)

    def put(self, key, v):
        with self.lock:
            self.items[key] = v
            while len(self.items) > KEEP_LOOKS:
                self.items.pop(next(iter(self.items)))
        return v


LOOKS = _Looks()


def look(work, set_id, f_spec=None, lp_mm=None):
    """where the comparison view opens a test place, and the numbers under its pictures:
    {'spot': [x0, y0, x1, y1] (the SPOT_PX square of the target picture with the most fine detail) or None, 'kind', 'values',
    'lp_mm', 'plain'}.  kind 'transfer' (pattern scene): values {layer: [at the judge frequency, at twice it]} = the restored or the
    slim-lens picture against the target lens, the lowest of the three colours and two directions, as the verdict reads it; None
    (other scenes: the edge MTF needs the engine's torch, which the page does not load; no judge frequency; or a reading that
    could not be made).  plain: what the side-lobe clamp changed in the whole set ({'max_pct', 'share_pct'}: the
    largest change in % of white and the share of pixels changed by more than 0.1 % of white), None without both layers.  The slim
    lens as it took the picture ('raw') sits elsewhere on the grid and gets no numbers.  f_spec: the judge frequency in cycles per
    pixel, lp_mm: the same in line pairs per millimetre (for the words)"""
    np = _np()
    parts = str(set_id).split(":")
    if len(parts) != 3 or parts[0] != "place" or parts[2] not in SCENES:
        raise ViewError("없는 그림 묶음입니다: %s" % set_id)
    work = Path(work)
    view, scene = parts[1], parts[2]
    tv, sv = _place_views(work)
    lay = place_layers(work, view, scene, tv, sv)
    if not lay:
        raise ViewError("이 그림은 아직 없습니다: %s" % set_id)
    key = (str(work), set_id, _stamp({q[0] for q in lay.values()}), f_spec, lp_mm)
    hit = LOOKS.get(key)
    if hit is not None:
        return hit
    out = {"spot": None, "kind": None, "values": {}, "lp_mm": [lp_mm, 2 * lp_mm] if lp_mm else None, "plain": None}
    base = "target" if "target" in lay else next((k for k in ("after", "before") if k in lay), None)
    if scene != "flat" and base is not None:
        t = _layer_array(work, set_id, base)
        if min(t.shape[-2:]) > SPOT_PX:
            at = fine_spot(t, *fine_band(f_spec))
            if at is not None:
                out["spot"] = [at[1], at[0], at[1] + SPOT_PX, at[0] + SPOT_PX]
    if "plain" in lay and "after" in lay:
        a, b = (np.asarray(_layer_array(work, set_id, k), np.float64) for k in ("after", "plain"))
        if a.shape == b.shape and a.size:
            d = np.abs(a - b).max(axis=0)
            out["plain"] = {"max_pct": _finite(round(100.0 * float(d.max()), 3)), "share_pct": _finite(round(100.0 * float(np.mean(d > 1e-3)), 3))}
    if scene == "texture" and f_spec and "target" in lay and 0 < 2 * f_spec < 0.5:
        freqs = (f_spec, 2.0 * f_spec)
        try:
            from lensrestore import report as R          # the same reading as the verdict and the comparison report (numpy only)
            T = _layer_array(work, set_id, "target")
            v = tv.get(view) or {}
            phi = 0.0 if float(v.get("r") or 0.0) < 1e-3 else math.radians(float(v.get("azimuth_deg") or 0.0))
            vals = {"target": [1.0, 1.0]}
            for k in ("before", "after", "plain"):
                if k in lay:
                    tr = R.transfer(_layer_array(work, set_id, k), T, phi, freqs)
                    vals[k] = [None if tr[f] is None else _finite(float(tr[f])) for f in freqs]
            out["kind"], out["values"] = "transfer", vals
        except (Exception, SystemExit):  # noqa: BLE001  (a reading that cannot be made, or a Python the flow does not run on, leaves the pictures without numbers)
            out["kind"], out["values"] = None, {}
    return LOOKS.put(key, out)
