# -*- coding: utf-8 -*-
"""Command line of the automatic chart recognition.

  python -m lensrestore.chartfind PICTURE [PICTURE ...] [--flat FLAT] [--charts DIR] [--out DIR] [--native-scale 4] [--bin 4] [--roll-max 12] [--any-turn]

PICTURE   chart shots of ONE camera (.npy, .png, .tif; linear values).  Several pictures are treated as one session: the chart with the
          most targets lends its lens model to charts with few targets.
--flat    a shot of an evenly lit blank surface (same camera); without it the paper brightness is estimated from the picture
--charts  folder with chart layout files (*.json); default: the layouts shipped with the program
--out     folder for <name>.chart.json and <name>.chart.png (default: next to each picture)
--native-scale   native pixels per picture pixel when the picture is a binned preview (ROI positions are also given in native pixels)
--bin N          average N x N pixel blocks of every picture (and of the flat) before the recognition: a full-resolution picture becomes a
                 preview of the size the recognition was tested at (N = 4 for 4000 x 3000); the native scale is multiplied by N
--any-turn       also try the chart turned by 90, 180 and 270 degrees
Exit code 0 when every picture was recognised, 1 otherwise."""
import argparse
import sys
from pathlib import Path

from . import core, report

DEFAULT_CHARTS = Path(__file__).resolve().parents[2] / "charts"


def unique_names(paths):
    """one name per picture: the file name without its ending, with as many parent folders in front as it takes to tell pictures
    of the same name apart (shots of several charts are often all called the same and lie in one folder each); pictures of one
    folder that differ only in the ending keep the ending in the name.  Never the drive or the root."""
    full = [Path(p).resolve() for p in paths]
    if len(set(str(f) for f in full)) != len(paths):
        raise SystemExit("같은 사진이 두 번 들어 있습니다")
    stems = [str(f.with_suffix("")) for f in full]
    last = [f.stem if stems.count(s) == 1 else f.stem + "_" + f.suffix.lstrip(".") for f, s in zip(full, stems)]
    folders = [[q for q in f.parent.parts if q not in (f.anchor,)] for f in full]
    for depth in range(0, max(len(q) for q in folders) + 1):
        names = ["__".join(q[max(len(q) - depth, 0):] + [n]) if depth else n for q, n in zip(folders, last)]
        if len(set(names)) == len(paths):
            return dict(zip(paths, names))
    raise SystemExit("사진 이름을 서로 다르게 만들 수 없습니다: %s" % ", ".join(str(p) for p in paths))


def bin_image(a, n):
    """average n x n pixel blocks (the rows and columns beyond a multiple of n are dropped); works for (H, W) and (H, W, C)"""
    import numpy as np
    a = np.asarray(a, np.float32)
    if n <= 1:
        return a
    h, w = a.shape[0] // n * n, a.shape[1] // n * n
    if h == 0 or w == 0:
        raise SystemExit("--bin %d 이 사진보다 큽니다" % n)
    return a[:h, :w].reshape((h // n, n, w // n, n) + a.shape[2:]).mean(axis=(1, 3))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m lensrestore.chartfind", description="차트 자동 인식: 차트 종류, 표적 위치, 표적 번호")
    ap.add_argument("pictures", nargs="+")
    ap.add_argument("--flat")
    ap.add_argument("--charts", default=str(DEFAULT_CHARTS))
    ap.add_argument("--out")
    ap.add_argument("--native-scale", type=float, default=1.0)
    ap.add_argument("--bin", type=int, default=1, help="average N x N pixel blocks before the recognition (4 for a 4000 x 3000 picture)")
    ap.add_argument("--roll-max", type=float, default=12.0)
    ap.add_argument("--any-turn", action="store_true")
    a = ap.parse_args(argv)
    missing = [p for p in list(a.pictures) + ([a.flat] if a.flat else []) if not Path(p).is_file()]
    if missing:
        raise SystemExit("사진 파일이 없습니다: %s" % ", ".join(missing))
    if not Path(a.charts).exists():
        raise SystemExit("차트 설명 파일이나 폴더가 없습니다: %s (--charts 에는 설명 파일 하나, 또는 설명 파일을 모은 폴더 하나)" % a.charts)
    files = sorted(Path(a.charts).glob("*.json")) if Path(a.charts).is_dir() else [Path(a.charts)]
    if not files:
        print("차트 설명 파일이 없습니다: %s" % a.charts)
        return 1
    lays = core.load_layouts(files)
    if a.bin < 1:
        raise SystemExit("--bin 은 1 이상의 정수입니다")
    flat = bin_image(report.load_image(a.flat), a.bin) if a.flat else None
    names = unique_names(a.pictures)
    shots = {names[p]: (bin_image(report.load_image(p), a.bin), flat) for p in a.pictures}
    native_scale = a.native_scale * a.bin
    opts = {"roll_max_deg": a.roll_max, "quarter_turns": (0, 1, 2, 3) if a.any_turn else (0,)}
    res = core.find_session(shots, lays, **opts) if len(shots) > 1 else {n: core.find_chart(im, lays, flat=fl, **opts) for n, (im, fl) in shots.items()}
    bad = 0
    for p in a.pictures:
        name = names[p]
        r = res[name]
        # next to the picture: its own name; pictures of one folder that differ only in the ending keep the ending (shot_png, shot_npy)
        twins = sum(1 for q in a.pictures if Path(q).resolve().with_suffix("") == Path(p).resolve().with_suffix(""))
        beside = Path(p).stem if twins == 1 else Path(p).stem + "_" + Path(p).suffix.lstrip(".")
        out = (Path(a.out) / name) if a.out else Path(p).parent / beside
        report.save(r, out, image=shots[name][0], native_scale=native_scale)
        print(report.summary_line(name, r))
        bad += int(r.get("chart_id") is None)
    return 1 if bad else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
