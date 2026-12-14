# -*- coding: utf-8 -*-
"""Names the command line checks before any package is loaded (standard library only): the stages, the lens roles and the computing
modes.  The pipeline takes them from here."""

STAGES = ("design", "prepare", "charts", "find", "windows", "learn", "scenes", "restore", "judge")
DEVICE_STAGES = ("prepare", "charts", "windows", "scenes")     # ray tracing and taking pictures: these run on the graphics card in the gpu mode
PER_LENS = ("prepare", "charts", "find", "windows", "learn", "scenes")    # done for each lens; the others once for the pair
ROLES = ("target", "slim")
PIXELS = (4000, 3000)                  # the lens learning still assumes this pixel count in a few places (README, section 9)
WHOLE_STAGES = ("frame", "whole")      # a box of the sensor as one picture (the 'whole' command): the pictures of each lens, then the restoration
PIECE_NAME = r"[a-z0-9][a-z0-9_.-]{0,95}"                   # the folder name of such a picture (work/whole/<name>), as a pattern
PIECE_GRID = 16                        # the box of such a picture lies on this grid (the restoration lays its nodes every 16 pixels)
PIECE_MIN_SIDE = 64                    # its smallest side
PIECE_SCENES = ("texture", "edge")     # the built-in scenes it can show (the scenes of the test places)
PICTURE_TYPES = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp")   # the kinds of photo files that can be read
PICTURES_DIR = "pictures"              # the photos of a job: this folder beside the job file
MAX_PICTURES = 6                       # the comparison report takes the first ones by name
EXAMPLE_PICTURES_OFF = "LENSRESTORE_EXAMPLE_PICTURES"   # set to 0: no example photos for a job without its own
DEVICE_WORDS = "auto, gpu, cpu (또는 gpu:1 처럼 카드 번호)"


def device_name(text):
    """the computing mode a user wrote (auto, gpu, cpu, gpu:N; cuda is the same as gpu) as the engine names it (auto, cuda, cpu,
    cuda:N, the card number written the way torch reads it: gpu:01 is cuda:1); None when it is none of them"""
    import re
    d = str(text).strip().lower()
    if d.startswith("gpu"):
        d = "cuda" + d[3:]
    if d in ("auto", "cpu", "cuda"):
        return d
    m = re.fullmatch(r"cuda:([0-9]+)", d)         # ASCII digits only (torch refuses other digits)
    return "cuda:%d" % int(m.group(1)) if m else None


def hides_every_card(value):
    """True when the environment variable CUDA_VISIBLE_DEVICES = value lets no program see any graphics card: an empty value, or a
    first entry that is neither a card number nor a card id (such as -1).  False when it is not set, or when it names cards (it may
    still name one that this computer does not have)."""
    if value is None:
        return False
    first = value.split(",")[0].strip()
    return not (first.isdigit() or first.upper().startswith(("GPU-", "MIG-")))


def piece_box(box, width, height):
    """a box of the sensor (x0, y0, x1, y1: left, top, right, bottom in pixels) moved outward to the grid and kept inside the sensor;
    None when it is not four numbers, is smaller than PIECE_MIN_SIDE or lies outside the sensor"""
    try:
        x0, y0, x1, y1 = [int(round(float(q))) for q in box]
    except (TypeError, ValueError, OverflowError):
        return None
    x0, y0 = max(0, min(x0, width)), max(0, min(y0, height))
    x1, y1 = max(0, min(x1, width)), max(0, min(y1, height))
    if x1 - x0 < PIECE_MIN_SIDE or y1 - y0 < PIECE_MIN_SIDE:
        return None
    g = PIECE_GRID
    return [x0 - x0 % g, y0 - y0 % g, min(width, -(-x1 // g) * g), min(height, -(-y1 // g) * g)]


def piece_middle(width, height, w=1024, h=768):
    """the box taken when none is given: w x h pixels around the middle of the sensor, on the grid"""
    g = PIECE_GRID
    w, h = min(w, width // g * g), min(h, height // g * g)
    x0, y0 = (width - w) // 2 // g * g, (height - h) // 2 // g * g
    return [x0, y0, x0 + w, y0 + h]


def piece_scene_slug(scene):
    """the scene of such a picture as the first part of its folder name: a built-in scene, or 'picture:<file>' (a path inside the job
    folder); None when it is neither"""
    import re
    import zlib
    if scene in PIECE_SCENES:
        return scene
    if isinstance(scene, str) and scene.startswith("picture:") and scene[len("picture:"):].strip():
        rel = scene[len("picture:"):].replace("\\", "/")
        stem = re.sub(r"[^a-z0-9]+", "-", rel.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()).strip("-")[:24] or "picture"
        return "pic-%s-%06x" % (stem, zlib.crc32(rel.encode("utf-8")) & 0xFFFFFF)
    return None


def piece_name(scene, box):
    """the folder name of the picture of a scene in a box (the box as piece_box gives it); None when the scene is none"""
    slug = piece_scene_slug(scene)
    return None if slug is None else "%s_%d-%d-%d-%d" % ((slug,) + tuple(int(q) for q in box))


def example_pictures_dir():
    """the folder of the example photos that come with the program (pictures/ beside the lensrestore package)"""
    from pathlib import Path
    return Path(__file__).resolve().parent.parent / PICTURES_DIR


def _photo_files(d):
    try:
        return sorted((q for q in d.iterdir() if q.is_file() and q.suffix.lower() in PICTURE_TYPES), key=lambda q: (q.name.lower(), q.name))
    except OSError:
        return []


def uses_example_pictures(job_dir):
    """True when a job has no photos of its own, so the program's example photos stand in (unless turned off)"""
    import os
    from pathlib import Path
    d = Path(job_dir) / PICTURES_DIR
    if d.is_dir() and _photo_files(d):
        return False
    return os.environ.get(EXAMPLE_PICTURES_OFF, "1").strip() != "0" and example_pictures_dir().is_dir()


def list_pictures(job_dir, limit=None):
    """the photos of a job by name: [{name, rel, path, example}].  The files of the 'pictures' folder beside the job file that can be
    read; a job without any uses the example photos that come with the program (example True; rel names them the same way).
    limit: the first ones only"""
    from pathlib import Path
    example = uses_example_pictures(job_dir)
    files = _photo_files(example_pictures_dir() if example else Path(job_dir) / PICTURES_DIR)
    files = files if limit is None else files[:int(limit)]
    return [{"name": q.name, "rel": PICTURES_DIR + "/" + q.name, "path": q, "example": example} for q in files]


def picture_path(job_dir, rel):
    """the program's example photo a photo scene names (rel as list_pictures gives it: pictures/<name>), for a job without photos of
    its own; None otherwise (the job's own photos are files of the job folder)"""
    from pathlib import Path
    head, _, name = str(rel).replace("\\", "/").partition("/")
    if head != PICTURES_DIR or not name or "/" in name or name in (".", "..") or Path(name).suffix.lower() not in PICTURE_TYPES:
        return None                              # a photo of that folder by its name only: nothing else of the program is reachable
    if not uses_example_pictures(job_dir):
        return None
    d = example_pictures_dir()
    q = d / name
    return q if q.is_file() and q.resolve().parent == d.resolve() else None
