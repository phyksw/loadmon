# -*- coding: utf-8 -*-
"""Make a chart layout file from the chart's own drawing, so that a NEW chart needs no hand-written description.

Input: the artwork of the chart as a picture (dark marks on light paper, e.g. the print file exported as PNG at a few thousand pixels
across) that shows exactly the chart's active area.  Every mark is found, measured and classified:
  disc     round mark (area fills the circle through its farthest point)
  ring     round mark with a hole
  square   four-cornered mark; its rotation is taken from the direction of a corner
  blob     anything else (kept with its centre and ink area: enough to recognise and locate it)
Touching squares (checker cells, 2 x 2 fiducials) come out as separate squares because they only touch at a corner.
Output: a layout dict / JSON in the schema the recognition reads ("elements" with type, center [chart units], size), chart units with
the origin at the centre and 1 = half diagonal of the active area.

  python -m lensrestore.chartfind.learn_chart ARTWORK.png --id my_chart --out my_chart.json"""
import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi

from . import report

SCHEMA = "chartfind.layout/1"


def layout_from_artwork(img, chart_id="chart", min_px=6.0):
    g = np.asarray(img, np.float64)
    g = g if g.ndim == 2 else g[..., :3].mean(-1)
    h, w = g.shape
    paper, ink = float(np.percentile(g, 99)), float(np.percentile(g, 1))
    if paper - ink < 1e-6:
        raise ValueError("the artwork has no contrast")
    m = g < 0.5 * (paper + ink)
    lab, n = ndi.label(m)                                   # 4-connected: squares touching at a corner stay apart
    half_diag = 0.5 * math.hypot(w, h)
    hw, hh = 0.5 * w / half_diag, 0.5 * h / half_diag
    els = []
    if n:
        idx = np.arange(1, n + 1)
        area = np.asarray(ndi.sum(m, lab, idx), float)
        cy, cx = np.array(ndi.center_of_mass(m, lab, idx)).T
        sl = ndi.find_objects(lab)
        for k in range(n):
            if area[k] < min_px:
                continue
            s = sl[k]
            sub = lab[s] == k + 1
            ys, xs = np.nonzero(sub)
            dx, dy = xs + s[1].start - cx[k], ys + s[0].start - cy[k]
            rr = np.hypot(dx, dy)
            r_max = float(rr.max()) + 0.35                  # the farthest pixel centre is about a third of a pixel inside the outline
            filled = float(ndi.binary_fill_holes(sub).sum())
            fill = area[k] / (math.pi * r_max * r_max)
            c = [float((cx[k] - (w - 1) / 2.0) / half_diag), float((cy[k] - (h - 1) / 2.0) / half_diag)]
            e = {"id": len(els), "center": c, "area": float(area[k] / half_diag ** 2), "polarity": "dark"}
            if filled > 1.15 * area[k] and filled / (math.pi * r_max * r_max) > 0.85:
                e.update({"type": "ring", "r_out": math.sqrt(filled / math.pi) / half_diag, "r_in": math.sqrt((filled - area[k]) / math.pi) / half_diag})
            elif fill > 0.80:
                e.update({"type": "disc", "radius": math.sqrt(area[k] / math.pi) / half_diag})
            elif 0.50 < fill < 0.76 and filled < 1.05 * area[k]:
                far = int(np.argmax(rr))
                ang = math.degrees(math.atan2(dy[far], dx[far])) - 45.0
                e.update({"type": "square", "side": math.sqrt(area[k]) / half_diag, "angle_deg": (ang + 45.0) % 90.0 - 45.0})
            else:
                e["type"] = "blob"
            els.append(e)
    return {"schema": SCHEMA, "chart_id": chart_id, "family": "learned_from_artwork",
            "frame": {"half_width": hw, "half_height": hh, "aspect": "%d:%d" % (w, h)},
            "coords": {"unit": "cu = half diagonal of the active area", "origin": "chart centre", "x": "right", "y": "down"},
            "elements": els, "lattices": [], "rois": [],
            "summary": {"n_elements": len(els), "by_type": {t: sum(1 for e in els if e["type"] == t) for t in sorted({e["type"] for e in els})}}}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m lensrestore.chartfind.learn_chart", description="차트 도면 그림에서 차트 설명 파일 만들기")
    ap.add_argument("artwork")
    ap.add_argument("--id", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    p = Path(a.artwork)
    lay = layout_from_artwork(report.load_image(p), chart_id=a.id or p.stem)
    out = Path(a.out) if a.out else p.with_suffix(".layout.json")
    out.write_text(json.dumps(lay, indent=1), encoding="utf-8")
    print("차트 설명 파일을 만들었습니다: %s (표적 %d개: %s)" % (out, lay["summary"]["n_elements"],
                                                 ", ".join("%s %d" % kv for kv in lay["summary"]["by_type"].items())))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
