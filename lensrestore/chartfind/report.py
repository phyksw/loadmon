# -*- coding: utf-8 -*-
"""Reading pictures and writing the result of the chart recognition (JSON, overlay picture, one summary line)."""
import json
import math
from pathlib import Path

import numpy as np

from . import core


def load_image(path):
    """A picture as float array (H, W) or (H, W, 3), linear values.  .npy (H, W), (H, W, 3) or (3, H, W); PNG / TIFF 8 or 16 bit."""
    p = Path(path)
    if p.suffix.lower() == ".npy":
        a = np.load(p)
        if a.ndim == 3 and a.shape[0] in (1, 3, 4) and a.shape[-1] not in (1, 3, 4):
            a = np.moveaxis(a, 0, -1)
        return np.asarray(a, np.float32)
    from PIL import Image
    im = Image.open(p)
    a = np.asarray(im)
    scale = 65535.0 if a.dtype == np.uint16 else (255.0 if a.dtype == np.uint8 else 1.0)
    return np.asarray(a, np.float32) / scale


def placement(result):
    """plain numbers of where the chart sits: roll, shift of the chart centre from the image centre, size against a chart that fills
    the frame, and the change of scale from the centre to the edge of the chart (lens distortion as the chart sees it)"""
    m = result.get("model")
    if not m:
        return None
    h, w = result["image_shape"]
    mod = result["_internal"]["model"]
    c = mod.map([[0.0, 0.0]])[0]
    s_nom = 0.5 * math.hypot(w, h)
    edge = (m["a1"] + m["a3"] + m["a5"] + m["a7"] + m.get("a9", 0.0)) / m["a1"] - 1.0
    return {"roll_deg": m["roll_deg"], "shift_px": [float(c[0] - (w - 1) / 2.0), float(c[1] - (h - 1) / 2.0)], "size_ratio": float(m["a1"] / s_nom),
            "edge_scale_change": float(edge), "perspective": [m["kx"], m["ky"]]}


def rois(result, native_scale=1.0):
    """image position of every ROI of the chart layout (the measuring places the layout names) and a window box around it"""
    it = result.get("_internal")
    if not it:
        return []
    lay = it["layout"]
    h, w = result["image_shape"]
    out = []
    for r in lay.doc.get("rois", []):
        pp, sup = core.locate(result, [r["center"]], with_support=True)
        p, s = pp[0], float(sup[0])
        n = float(r.get("window_px", 128)) / native_scale
        x0, y0 = p[0] - n / 2.0, p[1] - n / 2.0
        out.append({"roi_id": r.get("roi_id"), "kind": r.get("kind"), "x": float(p[0]), "y": float(p[1]),
                    "x_native": float(native_scale * p[0] + (native_scale - 1) / 2.0), "y_native": float(native_scale * p[1] + (native_scale - 1) / 2.0),
                    "window_px_native": int(r.get("window_px", 128)), "inside": bool(x0 >= 0 and y0 >= 0 and x0 + n <= w and y0 + n <= h),
                    "support": (None if not np.isfinite(s) else s), "position_from": support_text(s)})
    return out


SUPPORT_SEEN, SUPPORT_NEAR = 0.75, 2.5


def support_text(s):
    """how the position of a measuring place is backed by targets seen in the picture (s = distance to the nearest seen target in
    units of the chart's target spacing)"""
    if not np.isfinite(s):
        return "calculated from the chart model only"
    if s <= SUPPORT_SEEN:
        return "a seen target"
    return "seen targets nearby" if s <= SUPPORT_NEAR else "calculated from targets further away"


def to_json(result, native_scale=1.0):
    d = {k: v for k, v in result.items() if not k.startswith("_")}
    d["placement"] = placement(result)
    d["rois"] = rois(result, native_scale)
    return d


def _finite(o):
    """numbers that are not finite become null: the file must be readable by any JSON reader"""
    if isinstance(o, dict):
        return {k: _finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_finite(v) for v in o]
    if isinstance(o, float) and not np.isfinite(o):
        return None
    if isinstance(o, np.floating):
        return float(o) if np.isfinite(o) else None
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def save(result, stem, image=None, native_scale=1.0):
    """<stem>.chart.json and, when the picture is given, <stem>.chart.png (found targets green, predicted but not found red)"""
    stem = Path(stem)
    stem.parent.mkdir(parents=True, exist_ok=True)
    Path(str(stem) + ".chart.json").write_text(json.dumps(_finite(to_json(result, native_scale)), indent=1, ensure_ascii=False, allow_nan=False),
                                               encoding="utf-8")
    if image is not None:
        overlay(image, result, Path(str(stem) + ".chart.png"))


def overlay(image, result, path, max_side=2000):
    from PIL import Image, ImageDraw
    g = np.asarray(image, np.float32)
    g = g if g.ndim == 3 else np.repeat(g[..., None], 3, -1)
    g = np.clip(g[..., :3] / max(float(np.percentile(g, 99.5)), 1e-6), 0, 1) ** (1 / 2.2)
    im = Image.fromarray((g * 255).astype(np.uint8)).convert("RGB")
    k = max(1, int(round(min(max_side / max(im.size), 3.0)))) if max(im.size) < max_side else 1
    if k > 1:
        im = im.resize((im.width * k, im.height * k), Image.BILINEAR)
    dr = ImageDraw.Draw(im)
    r0 = max(3, int(round(0.004 * max(im.size))))
    for t in result.get("targets", []):
        x, y = t["x"] * k + (k - 1) / 2.0, t["y"] * k + (k - 1) / 2.0
        if not (0 <= x < im.width and 0 <= y < im.height):
            continue
        dr.ellipse([x - r0, y - r0, x + r0, y + r0], outline=(30, 200, 60) if t["found"] else (240, 60, 60), width=1)
    for r in rois(result):
        x, y = r["x"] * k + (k - 1) / 2.0, r["y"] * k + (k - 1) / 2.0
        dr.line([x - 2 * r0, y, x + 2 * r0, y], fill=(255, 210, 0), width=1)
        dr.line([x, y - 2 * r0, x, y + 2 * r0], fill=(255, 210, 0), width=1)
    dr.text((8, 8), "%s  %.2f" % (result.get("chart_id"), result.get("score", 0.0)), fill=(255, 220, 0))
    im.save(path)


def summary_line(name, result):
    """one plain line for the console (Korean)"""
    cid = result.get("chart_id")
    if cid is None:
        return "%s: 차트를 알아보지 못했습니다 (%s)" % (name, (result.get("quality") or {}).get("reason", ""))
    if cid == "flat":
        return "%s: 무늬 없는 평평한 면" % name
    q, pl = result["quality"], placement(result)
    amb = ""
    if q.get("ambiguous_repeat"):
        amb = " [주의: 되풀이 무늬라 한 칸 밀린 자리와 구별이 안 됩니다. 차트 가장자리나 표식이 화면에 들어오게 찍어 주세요]"
    if q.get("low_match"):
        amb += " [주의: 일치도가 낮습니다. 차트가 90° 단위로 돌아가 있으면 --any-turn, 많이 기울었으면 --roll-max 30 처럼 찾을 각도를 붙여 (기본 12) 다시 해 보십시오]"
    if q.get("ambiguous_chart"):
        amb += " [주의: 이 사진에서는 차트 %s 와 구별되지 않습니다 (보이는 표적이 같음). 측정 자리는 %s 것입니다]" % (", ".join(q.get("charts_alike") or []), cid)
    return ("%s: 차트 %s, 일치도 %.2f, 표적 %d개 찾음 (화면 안 %d개 예상), 회전 %+.2f°, 이동 (%+.0f, %+.0f) 화소, 크기 %.2f배, 맞춤 오차 %.2f 화소%s" % (
        name, cid, result["score"], q["matched"], q["expected_in_frame"], pl["roll_deg"], pl["shift_px"][0], pl["shift_px"][1], pl["size_ratio"], q["rms_px"], amb))
