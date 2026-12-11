# -*- coding: utf-8 -*-
"""Checkpoints of a long calculation that runs in phases.

Each finished phase leaves the values the later phases need in one file (in the folder of the lens unit).  A calculation that was
stopped, or that stopped itself because the time of its stage was used up, continues from the last finished phase and gives the same
result as an uninterrupted one.  The files are the program's own intermediate data; they are removed when the calculation is complete.

    st = Stash(folder, key_of(everything the result depends on), log)
    phase, kept = st.latest(("A", "B"))        # (None, None): nothing kept
    ...
    st.save("A", pick(locals(), ("x", "y")))   # raises OutOfTime when the stage's time is used up (the phase is kept first)
    ...
    st.clear()                                  # at the very end

The stage's time comes from the environment variable LENSRESTORE_STAGE_SECONDS (unset: never stop)."""
import hashlib
import json
import os
import pickle
import shutil
import time
from pathlib import Path

T0 = time.time()
SHARE = 0.5          # a new phase starts only while less than this share of the stage's time is used


class OutOfTime(Exception):
    """the stage's time is used up; the finished phases are kept, and running the stage again continues from them"""


def key_of(*parts):
    """one short name for everything the calculation depends on (a changed input must never meet an old file)"""
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def pick(values, names):
    """the named values that exist (a name that was deleted on the way is simply not kept)"""
    return {n: values[n] for n in names if n in values}


def seconds_left():
    b = os.environ.get("LENSRESTORE_STAGE_SECONDS")
    return None if not b else float(b) - (time.time() - T0)


def _drop(path):
    try:
        path.unlink()
    except OSError:
        pass


class Stash:
    def __init__(self, folder, key, log=print):
        self.dir = None if folder is None else Path(folder) / "build_phases"
        self.key, self.log = str(key), log

    def _file(self, phase):
        return self.dir / ("%s_%s.pkl" % (self.key, phase))

    def latest(self, phases):
        """(name, values) of the last finished phase found on disk, or (None, None)"""
        if self.dir is None or not self.dir.exists():
            return None, None
        for ph in reversed(list(phases)):
            f = self._file(ph)
            if not f.exists():
                continue
            try:
                with open(f, "rb") as fh:
                    kept = pickle.load(fh)
            except Exception as ex:  # noqa: BLE001  (a file cut off by a stop: start that phase again)
                self.log("kept phase %s is unreadable (%s): calculated again" % (ph, type(ex).__name__))
                continue
            self.log("continuing after phase %s, kept from an earlier run" % ph)
            return ph, kept
        return None, None

    def save(self, phase, values, earlier=()):
        """keep a finished phase (and drop the files of the phases before it, and the pieces of the phase: see Chunks);
        then stop here when the stage's time is used up"""
        if self.dir is None:
            return
        tmp = self._file(phase).with_suffix(".tmp")
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(tmp, "wb") as fh:
                pickle.dump(values, fh, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, self._file(phase))
        except Exception as ex:  # noqa: BLE001  (no checkpoint is not an error: the calculation simply cannot pause here)
            _drop(tmp)
            self.log("phase %s could not be kept (%s: %s): going on without it" % (phase, type(ex).__name__, ex))
            return
        for ph in earlier:
            _drop(self._file(ph))
        for f in list(self.dir.glob("%s_*_piece_*" % self.key)):     # the pieces of a loop inside the phase that is now kept
            _drop(f)
        budget = os.environ.get("LENSRESTORE_STAGE_SECONDS")
        if budget and time.time() - T0 > SHARE * float(budget):
            raise OutOfTime("phase %s is finished and kept; the stage's time is used up" % phase)

    def clear(self):
        if self.dir is not None and self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)


class Parts:
    """Finished rounds of a loop whose whole result goes to one file (``file``): they are kept beside it, in
    ``<file>.part``, so that a loop that was stopped, or that stopped itself because the time of its stage was used
    up, goes on with the round after the last finished one.

        parts = Parts(result_file, key, log)
        done = parts.load()                     # the values of the finished rounds ([]: nothing kept)
        ...
        parts.save(values_of_all_rounds_so_far, last=is_the_last_round)     # may raise OutOfTime (not after the last)
        ...
        parts.clear()                           # when the whole result is written"""

    def __init__(self, file, key, log=print):
        self.file = None if file is None else Path(str(file) + ".part")
        self.key, self.log = key, log

    def load(self):
        if self.file is None or not self.file.exists():
            return []
        try:
            d = json.loads(self.file.read_text(encoding="utf-8"))
            return list(d["rounds"]) if d.get("key") == self.key else []
        except Exception:  # noqa: BLE001  (a file cut off by a stop: the loop starts again)
            return []

    def save(self, rounds, last=False):
        if self.file is None:
            return
        tmp = Path(str(self.file) + ".tmp")
        try:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps({"key": self.key, "rounds": rounds}, default=float), encoding="utf-8")
            os.replace(tmp, self.file)
        except Exception as ex:  # noqa: BLE001  (no file is not an error: the loop simply cannot pause here)
            _drop(tmp)
            self.log("the finished rounds could not be kept (%s: %s): going on without them" % (type(ex).__name__, ex))
            return
        budget = os.environ.get("LENSRESTORE_STAGE_SECONDS")
        if not last and budget and time.time() - T0 > SHARE * float(budget):
            raise OutOfTime("%d round(s) are finished and kept; the stage's time is used up" % len(rounds))

    def clear(self):
        if self.file is not None:
            try:
                self.file.unlink()
            except OSError:
                pass


class Chunks:
    """Finished pieces of one long loop inside a phase (a piece: a few arrays), kept as files beside the phases of
    ``stash`` (a Stash) under a name made from the stash's key and ``key`` (everything the loop depends on), so that a
    calculation that was stopped, or ended by force, goes on with the first piece that is not kept.  Keeping a piece
    never stops the stage (unlike Parts): the work before such a loop would be repeated after every pause.

        chunks = Chunks(stash, key_of_the_loop)
        piece = chunks.load(i)            # dict of arrays, or None
        chunks.save(i, piece)

    The pieces belong to the phase being calculated: they are dropped when the stash keeps a phase (Stash.save), and
    with the other files of the stash (Stash.clear).  Arrays come back exactly as they were saved."""

    def __init__(self, stash, key):
        self.dir = None if stash is None else stash.dir
        self.name = "%s_%s" % (None if stash is None else stash.key, key_of(key))

    def _file(self, i):
        return self.dir / ("%s_piece_%d.npz" % (self.name, int(i)))

    def load(self, i):
        if self.dir is None:
            return None
        f = self._file(i)
        if not f.exists():
            return None
        try:
            import numpy as np
            with np.load(f, allow_pickle=False) as z:
                return {k: z[k] for k in z.files}
        except Exception:  # noqa: BLE001  (a file cut off by a stop: that piece is calculated again)
            return None

    def save(self, i, arrays):
        if self.dir is None:
            return
        tmp = self._file(i).with_suffix(".tmp")
        try:
            import numpy as np
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(tmp, "wb") as fh:
                np.savez(fh, **arrays)
            os.replace(tmp, self._file(i))
        except Exception:  # noqa: BLE001  (no file is not an error: that piece is simply not kept)
            _drop(tmp)


REFINE_KEYS = ("W", "amp", "sx", "sy", "sz", "T", "h", "Mc", "Nc")
SMALL = ("W", "amp", "sx", "sy", "sz")      # kept as the 32-bit numbers the refinement inserts (their only use)


def refine_pack(err, b, ids, L):
    """What the MTF refinement of the table build takes from one finished piece of intervals: the error of every interval
    and, for the intervals that may be split (``ids``), the traced rays it inserts as new field nodes (``b``: the
    bundles of the piece, ``L`` wavelengths an interval)"""
    import numpy as np
    out = {"err": np.asarray(err, dtype=np.float64).copy(), "ids": np.asarray(ids, dtype=np.int64).reshape(-1)}
    for k in REFINE_KEYS:
        a = np.asarray(b[k])
        rows = [a[int(p) * L:(int(p) + 1) * L] for p in out["ids"]]
        dt = np.float32 if k in SMALL else a.dtype
        out[k] = np.stack(rows).astype(dt) if rows else np.zeros((0, L) + a.shape[1:], dtype=dt)
    return out


def refine_unpack(kept, n_part, L):
    """(err, b, psf) of a kept piece, as the refinement uses them after its calculation: the bundles of the intervals that
    were not kept are zeros (the refinement reads only those of the intervals it splits); psf is None"""
    import numpy as np
    b = {}
    for k in REFINE_KEYS:
        a = kept[k]
        full = np.zeros((n_part * L,) + a.shape[2:], dtype=a.dtype)
        for j, p in enumerate(kept["ids"]):
            full[int(p) * L:(int(p) + 1) * L] = a[j]
        b[k] = full
    return kept["err"].copy(), b, None
