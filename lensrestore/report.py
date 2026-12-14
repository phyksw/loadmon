# -*- coding: utf-8 -*-
"""The comparison report of a run: one page (result/report.html in the work folder) that opens in any browser without a network.

It shows, at the test places: the photos of the job (the 'pictures' folder beside the job file) and the test scenes as the target
lens takes them, as the slim lens takes them with position and brightness corrected only, restored, and the differences; MTF curves
measured on the edges of the edge scene; the MTF at the spec frequency against the target lens by place; the relative illumination
and the distortion of both lenses (design values) with what the pictures show before and after the restoration.  Made at the end of
the judge stage from what the stages have written; nothing here changes the verdict."""
from __future__ import annotations

import base64
import html
import io
import itertools
import json
import math

import numpy as np

from lensrestore import pipeline as P
from lensrestore.names import MAX_PICTURES

COL = {"target": "#257de0", "before": "#f47230", "after": "#00b894"}     # one colour per thing shown, the same in every chart
DIFF_GAIN = 4.0                       # the difference pictures are shown this many times stronger
MIN_SHARE = 0.00015                   # a photo crop is read in a direction only when the target picture holds at least this share of its
                                      # contrast power in the judge's band there (two 50-degree sectors: about 0.0005 of the whole ring)
EDGE_GRID = np.arange(0.0, 0.5 + 1e-9, 0.0125)          # cycles per pixel: the frequencies the MTF curves are drawn at
DETAIL_PX, DETAIL_ZOOM = 64, 4        # each photo place also shows its spot of most fine detail, this many pixels, this many times larger
COLOUR_WORDS = ("빨강", "초록", "파랑")
_IDS = itertools.count(1)


# ----------------------------------------------------------------------------------------------------------------- pictures
def _e(x):
    return html.escape(str(x), quote=True)


def _srgb(a):
    a = np.clip(np.asarray(a, np.float64), 0.0, 1.0)
    return np.where(a <= 0.0031308, 12.92 * a, 1.055 * a ** (1.0 / 2.4) - 0.055)


def _eight(chw, gain):
    """a picture of linear light (colour, row, column) as 8-bit sRGB rows"""
    return (255.0 * _srgb(np.asarray(chw, np.float64).transpose(1, 2, 0) * gain) + 0.5).astype(np.uint8)


def _data_url(rgb, quality=None):
    """a picture inside the page: PNG (exact), or JPEG of that quality without colour thinning (much smaller, looks the same)"""
    from PIL import Image
    buf = io.BytesIO()
    if quality:
        Image.fromarray(rgb).save(buf, "JPEG", quality=int(quality), subsampling=0)
        kind = "jpeg"
    else:
        Image.fromarray(rgb).save(buf, "PNG", optimize=True)
        kind = "png"
    return "data:image/%s;base64,%s" % (kind, base64.b64encode(buf.getvalue()).decode("ascii"))


def _viewer(crops, caption, exact=False, zoom=None):
    """one picture with buttons: target, before, after and the two differences against the target (the same brightness for all).
    exact: every picture as PNG (the edge scene, where a faint ripple must not be hidden or made by the coding); otherwise JPEG.
    zoom: shown this many times larger with every pixel kept as a square (the page does the enlarging; the pictures stay small)"""
    t = np.asarray(crops["target"], np.float64)
    top = float(np.percentile(t, 99.5)) if t.size else 0.0
    gain = float(np.clip(0.85 / top, 1.0, 8.0)) if top > 0 else 1.0
    im = {k: _eight(crops[k], gain) for k in ("target", "before", "after")}
    diff = lambda k: np.clip(DIFF_GAIN * np.abs(im[k].astype(np.int16) - im["target"].astype(np.int16)), 0, 255).astype(np.uint8)  # noqa: E731
    q, qd = (None, None) if exact else (95, 90)
    urls = [_data_url(im["target"], q), _data_url(im["before"], q), None, _data_url(diff("before"), qd), _data_url(diff("after"), qd)]
    main = _data_url(im["after"], q)
    words = ["타겟", "복원 전", "복원 후", "차이 x%g (전)" % DIFF_GAIN, "차이 x%g (후)" % DIFF_GAIN]
    tips = ["타겟 렌즈", "복원 전 (슬림 렌즈, 위치와 밝기만 맞춤)", "복원 후", "복원 전과 타겟의 차이 (%g배)" % DIFF_GAIN, "복원 후와 타겟의 차이 (%g배)" % DIFF_GAIN]
    btn = "".join('<button type="button" data-k="%s" data-t="%s"%s>%s</button>' % ("main" if i == 2 else i, _e(tips[i]), ' class="on"' if i == 2 else "", _e(w))
                  for i, w in enumerate(words))
    data = "".join(' data-s%d="%s"' % (i, u) for i, u in enumerate(urls) if u)
    note = ". 세 그림 모두 밝기 x%.1f." % gain if gain > 1.05 else ""
    cls, style = ("viewer zoom", ' style="width:%dpx"' % (int(zoom) * t.shape[-1])) if zoom else ("viewer", "")
    return ('<figure class="%s"><div class="vbtns">%s</div><img src="%s"%s%s alt="%s"><figcaption><span class="vcap">복원 후</span>. %s%s</figcaption></figure>'
            % (cls, btn, main, data, style, _e(caption), _e(caption), _e(note)))


# -------------------------------------------------------------------------------------------------------------- measuring
def transfer(X, T, phi, freqs, min_share=None):
    """the transfer of a picture against the target lens picture at some frequencies (cycles per pixel), as the judge reads it: the
    lowest of the three colours and of the two directions (across and along the radius), after the small shift and the brightness
    are taken out.  {frequency: value or None}.  min_share (photos): a colour and direction is read only when the target picture
    holds at least that share of its contrast power in the judge's band there (a ratio of nearly empty bands says nothing)"""
    low = {f: None for f in freqs}
    for (_c, _d, f), e in transfer_cells(X, T, phi, freqs, min_share).items():
        if e is not None and (low[f] is None or e < low[f]):
            low[f] = e
    return low


def transfer_cells(X, T, phi, freqs, min_share=None):
    """the same transfer for each colour and direction: {(colour index, 'T' or 'S', frequency): value or None}.  T: the pattern
    changes along the radius (frequency along the radius), S: across it; at the centre of the picture T is across (x) and S down (y)"""
    from lensrestore.engine.judge import spec_check as SC
    axes = {"T": phi, "S": phi + math.pi / 2.0}
    out = {}
    for c in range(np.asarray(X).shape[0]):
        x, t = np.asarray(X[c], np.float64), np.asarray(T[c], np.float64)
        Fx0, Ft = SC.spec2(x), SC.spec2(t)
        d, _ = SC.est_shift(Fx0, Ft, 1)
        xs = SC.shift_back(x, d)
        d2, _ = SC.est_shift(SC.spec2(xs), Ft, 1)
        if math.hypot(*d2) > 1e-5:
            xs = SC.shift_back(x, d + d2)
        g = SC.low_gain(xs, t, 1)
        r = SC.ratios(SC.spec2(xs * g), Ft, axes, tuple(freqs), 1, boot=False)
        for dn in axes:
            for f in freqs:
                e = r[dn].get(SC.fk(f))
                ok = e is not None and not (min_share is not None and sector_share(Ft, axes[dn], f) < min_share)
                out[(c, dn, f)] = float(e["coh"]) if ok else None
    return out


def detail_spot(t, f_lo, f_hi, size=DETAIL_PX):
    """(row, column) of the top left corner of the size x size spot of a picture (colour, row, column) with the most fine detail
    between the frequencies f_lo and f_hi (cycles per pixel, all colours): where two lenses differ most visibly.  The detail
    amplitude is capped at its 98th percentile (and at no less than a fifth of its peak), so a spot full of fine texture wins over
    one bright line on a dark ground.  None when the picture is smaller than the spot"""
    g = np.asarray(t, np.float64)
    n_r, n_c = g.shape[-2:]
    if n_r < size or n_c < size:
        return None
    m = 32                                            # mirrored edges: the picture's borders do not count as fine detail
    fy, fx = np.fft.fftfreq(n_r + 2 * m)[:, None], np.fft.fftfreq(n_c + 2 * m)[None, :]
    band = (np.hypot(fy, fx) >= f_lo) & (np.hypot(fy, fx) <= f_hi)
    p = np.zeros((n_r, n_c))
    for c in range(g.shape[0]):
        x = np.pad(g[c] - g[c].mean(), m, mode="reflect")
        p += np.real(np.fft.ifft2(np.fft.fft2(x) * band))[m:m + n_r, m:m + n_c] ** 2
    a = np.sqrt(p)
    a = np.minimum(a, max(float(np.percentile(a, 98)), 0.2 * float(a.max())))
    s = np.pad(a, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    e = s[size:, size:] - s[:-size, size:] - s[size:, :-size] + s[:-size, :-size]
    i = int(np.argmax(e))
    return divmod(i, e.shape[1])


def sector_share(Ft, ref, f):
    """the share of the contrast power of a picture's spectrum (spec_check.spec2) in the judge's band around frequency f (cycles
    per pixel) in the direction ref (radians): the two opposite 50-degree sectors, HALF_BAND wide"""
    from lensrestore.engine.judge import spec_check as SC
    n = Ft.shape[-1]
    pw = np.abs(Ft) ** 2
    tot = float(pw[SC.fgrid(n)["fr"] > 0.005].sum())
    if tot <= 0 or f + SC.HALF_BAND >= 0.5:
        return 0.0
    return float(pw[SC.band(n, ref, f, SC.HALF_BAND)[0]].sum()) / tot


def overall_gain(tg, rs, tv, vw):
    """one gain a colour that brings the slim lens's pictures to the target's overall level: the target's flat scene over the slim
    lens's (position and brightness corrected) at the place vw, normally the centre.  Restoration matches brightness against the
    centre of the picture (relative illumination), not this overall level, so the pictures shown and their differences take it out
    first (the MTF values match the level by themselves).  Ones when the flat scene is missing"""
    try:
        x0, y0, x1, y1 = tv[vw]["score_box"]
        ft = np.asarray(tg["flat|%s" % vw], np.float64)[:, y0:y1, x0:x1].mean(axis=(1, 2))
        fb = np.asarray(rs["flat|%s|remap" % vw], np.float64).mean(axis=(1, 2))
    except (KeyError, TypeError, ValueError, IndexError):
        return np.ones(3)
    if ft.shape != fb.shape or not (np.all(np.isfinite(ft)) and np.all(np.isfinite(fb)) and np.all(fb > 0) and np.all(ft > 0)):
        return np.ones(3)
    return ft / fb


def level(x, gain):
    x = np.asarray(x, np.float64)
    g = np.asarray(gain, np.float64)
    return x * g[:, None, None] if x.ndim == 3 and x.shape[0] == g.size else x


def level_note(gain):
    """a sentence about the overall level taken out of the slim lens's pictures, empty when it is under 0.2 %"""
    g = np.asarray(gain, np.float64)
    if g.size != 3 or np.all(np.abs(g - 1.0) < 0.002):
        return ""
    words = ", ".join("%s %.1f %%" % (w, 100.0 * abs(1.0 / v - 1.0)) for w, v in zip(COLOUR_WORDS, g))
    side = "어둡게" if np.mean(g) > 1.0 else "밝게"
    return (" 슬림 렌즈의 영상은 화면 전체가 타겟보다 조금 %s 찍힙니다 (화면 중심에서 %s). 복원은 화면 중심 대비 밝기 (주변 광량) 를 맞추고 "
            "전체 밝기는 바꾸지 않으므로, 복원 전과 후 그림과 '타겟과의 차이' 는 이 전체 밝기를 맞춘 뒤입니다 (MTF 값은 원래 밝기를 맞춰 잽니다)."
            % (side, words))


def rms_diff_pct(X, T):
    t = np.asarray(T, np.float64)
    return float(100.0 * np.sqrt(np.mean((np.asarray(X, np.float64) - t) ** 2)) / max(float(t.mean()), 1e-12))


def find_edges(g, min_len=24.0):
    """the straight edges of the edge scene in a picture of one colour: [{c (x, y), t, n, L, hw, x}] with t along the edge, n across
    it towards the bright side, L half the length and hw half the width of the strip that is read (kept away from corners, from
    the next edge and from the border)"""
    from scipy import ndimage as ndi
    a = ndi.gaussian_filter(np.asarray(g, np.float64), 1.0)
    gy, gx = np.gradient(a)
    mag = np.hypot(gx, gy)
    top = float(np.percentile(mag, 99.5)) if mag.size else 0.0
    if top <= 0:
        return []
    strong = mag > 0.3 * top
    H, W = a.shape
    found = []
    for upright in (True, False):                         # True: an edge running up and down (its normal mostly along x)
        sel = strong & ((np.abs(gx) > 2.0 * np.abs(gy)) if upright else (np.abs(gy) > 2.0 * np.abs(gx)))
        lab, nl = ndi.label(sel, structure=np.ones((3, 3), bool))
        for i in range(1, nl + 1):
            yy, xx = np.nonzero(lab == i)
            s_, u_ = (yy, xx) if upright else (xx, yy)    # s along the edge, u across it
            span = float(s_.max() - s_.min()) if len(s_) else 0.0
            if span < min_len:
                continue
            w = mag[yy, xx]
            A = np.stack([np.ones(len(s_)), s_.astype(np.float64)], 1) * np.sqrt(w)[:, None]
            c0, c1 = np.linalg.lstsq(A, u_ * np.sqrt(w), rcond=None)[0]
            sc = float(np.average(s_, weights=w))
            uc = float(c0 + c1 * sc)
            centre, t = ((uc, sc), np.array([c1, 1.0])) if upright else ((sc, uc), np.array([1.0, c1]))
            t = t / np.hypot(*t)
            n = np.array([t[1], -t[0]])
            if n @ np.array([np.average(gx[yy, xx], weights=w), np.average(gy[yy, xx], weights=w)]) < 0:
                n = -n
            found.append({"c": np.array(centre, np.float64), "t": t, "n": n, "L": 0.35 * span, "x": upright})
    out = []
    for e in found:
        near = [abs(float((o["c"] - e["c"]) @ e["n"])) for o in found
                if o is not e and o["x"] == e["x"] and abs(float((o["c"] - e["c"]) @ e["t"])) < e["L"] + o["L"]]
        hw0, L = min(0.45 * min(near + [64.0]), 24.0), e["L"]
        inside = lambda L_, h_: all(2.0 <= q[0] <= W - 3.0 and 2.0 <= q[1] <= H - 3.0  # noqa: E731, B023
                                    for q in (e["c"] + sa * L_ * e["t"] + sb * h_ * e["n"] for sa in (-1, 1) for sb in (-1, 1)))
        fit = None
        while L >= 10.0 and fit is None:                  # near the border: first a narrower strip, then a shorter one
            hw = hw0
            while hw >= 12.0:                         # narrower strips cut the tails of a soft edge off
                if inside(L, hw):
                    fit = (L, hw)
                    break
                hw -= 2.0
            L *= 0.8
        if fit is not None:
            out.append(dict(e, L=fit[0], hw=fit[1]))
    return out


def edge_mtf(g, edges, freqs):
    """the MTF of a picture of one colour read on the given edges (slanted-edge method, the edges found on the target lens picture and
    refined on this one), averaged over the edges: (values at EDGE_GRID, values at freqs, number of edges read) or Nones"""
    from lensrestore.engine.estimation.classical import sfr as SFR
    curves, at, wt = [], [], []
    for e in edges:
        r = SFR.esfr(np.asarray(g, np.float64), e["c"], e["t"], e["n"], e["L"], e["hw"], oversample=4)
        if r.ok and len(r.freq) > 8:
            curves.append(np.interp(EDGE_GRID, r.freq, r.sfr))
            at.append([float(np.interp(f, r.freq, r.sfr)) for f in freqs])
            wt.append(e["L"] * e["hw"])                   # each edge counts by the area of its strip
    if not curves:
        return None, None, 0
    return np.average(curves, 0, weights=wt), list(np.average(at, 0, weights=wt)), len(curves)


# ----------------------------------------------------------------------------------------------------------------- charts
def _nice(lo, hi, n=5):
    """round ticks across [lo, hi]"""
    span = max(hi - lo, 1e-9)
    raw = span / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    a = math.floor(lo / step) * step
    b = math.ceil(hi / step) * step
    ticks = [a + i * step for i in range(int(round((b - a) / step)) + 1)]
    return a, b, ticks


def _num(v, d):
    return ("%%.%df" % d) % v


def chart(title, series, xlab, ylab, xr, yr, xticks, yticks, refs=(), xd=2, yd=2, xu="", yu="", w=360, h=232):
    """a line chart as SVG in a box with a legend and a pointer read-out.  series: [{name, colour, pts [(x, y)], kind}] with kind
    'line', 'line+dots', 'dots' or 'rings'; refs: [{axis 'x' or 'y', v, label}]"""
    L_, R_, T_, B_ = 46, 12, 10, 36
    W_, H_ = w - L_ - R_, h - T_ - B_
    X = lambda x: L_ + (x - xr[0]) / (xr[1] - xr[0]) * W_  # noqa: E731
    Y = lambda y: T_ + (1.0 - (y - yr[0]) / (yr[1] - yr[0])) * H_  # noqa: E731
    cid = "clip%d" % next(_IDS)
    g = ['<defs><clipPath id="%s"><rect x="%g" y="%g" width="%g" height="%g"/></clipPath></defs>' % (cid, L_, T_ - 4, W_, H_ + 8)]
    for v in yticks:
        g.append('<line class="grid" x1="%g" x2="%g" y1="%.1f" y2="%.1f"/>' % (L_, L_ + W_, Y(v), Y(v)))
        g.append('<text class="tick" x="%g" y="%.1f" text-anchor="end">%s</text>' % (L_ - 5, Y(v) + 3.5, _e(_tick(v))))
    for v in xticks:
        g.append('<text class="tick" x="%.1f" y="%g" text-anchor="middle">%s</text>' % (X(v), T_ + H_ + 14, _e(_tick(v))))
    g.append('<line class="axis" x1="%g" x2="%g" y1="%g" y2="%g"/>' % (L_, L_ + W_, T_ + H_, T_ + H_))
    g.append('<text class="lab" x="%g" y="%g" text-anchor="middle">%s</text>' % (L_ + W_ / 2.0, h - 4, _e(xlab)))
    g.append('<text class="lab" transform="translate(11,%g) rotate(-90)" text-anchor="middle">%s</text>' % (T_ + H_ / 2.0, _e(ylab)))
    for r in refs:
        if r["axis"] == "y":
            yy = Y(r["v"])
            g.append('<line class="ref" x1="%g" x2="%g" y1="%.1f" y2="%.1f"/>' % (L_, L_ + W_, yy, yy))
            g.append('<text class="reft" x="%g" y="%.1f" text-anchor="end">%s</text>' % (L_ + W_ - 2, yy - 3, _e(r["label"])))
        else:
            xx = X(r["v"])
            g.append('<line class="ref" x1="%.1f" x2="%.1f" y1="%g" y2="%g"/>' % (xx, xx, T_, T_ + H_))
            g.append('<text class="reft" x="%.1f" y="%g">%s</text>' % (xx + 3, T_ + 9, _e(r["label"])))
    for s in series:
        pts = [(float(x), float(y)) for x, y in s["pts"] if x is not None and y is not None and math.isfinite(y)]
        if not pts:
            continue
        if s["kind"].startswith("line") and len(pts) > 1:
            d = "M" + " L".join("%.1f %.1f" % (X(x), Y(y)) for x, y in pts)
            g.append('<path clip-path="url(#%s)" d="%s" fill="none" stroke="%s" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>'
                     % (cid, d, s["colour"]))
        if s["kind"] in ("line+dots", "dots", "rings"):
            for x, y in pts:
                if not (xr[0] <= x <= xr[1] and yr[0] <= y <= yr[1]):
                    continue
                fill, stroke = (("#ffffff", s["colour"]) if s["kind"] == "rings" else (s["colour"], "#ffffff"))
                g.append('<circle cx="%.1f" cy="%.1f" r="4.5" fill="%s" stroke="%s" stroke-width="2"/>' % (X(x), Y(y), fill, stroke))
    g.append('<line class="cross" x1="0" x2="0" y1="%g" y2="%g" style="display:none"/>' % (T_, T_ + H_))
    data = {"L": L_, "W": W_, "vw": w, "xr": list(xr), "xd": xd, "yd": yd, "xn": xlab.split(" (")[0], "xu": xu, "yu": yu,
            "s": [{"n": s["name"], "c": s["colour"], "k": s["kind"],
                   "p": [[float(x), float(y)] for x, y in s["pts"] if x is not None and y is not None and math.isfinite(y)]} for s in series]}
    legend = "".join('<span class="lg"><span class="%s" style="--c:%s"></span>%s</span>'
                     % ("lkl" if s["kind"].startswith("line") else ("lkr" if s["kind"] == "rings" else "lkd"), s["colour"], _e(s["name"]))
                     for s in series)
    return ('<div class="chart"><div class="ctitle">%s</div><div class="legend">%s</div>'
            '<svg viewBox="0 0 %d %d" role="img" aria-label="%s" tabindex="0" data-c="%s">%s</svg><div class="tip" role="status"></div></div>'
            % (_e(title), legend, w, h, _e(title), _e(json.dumps(data)), "".join(g)))


def _tick(v):
    return ("%d" % round(v)) if abs(v - round(v)) < 1e-9 else ("%g" % round(v, 3))


def _clip_to(pts, x_max):
    """a design curve cut at x_max (the corner of the sensor), the last part found by straight interpolation"""
    out = []
    for i, (x, y) in enumerate(pts):
        if x <= x_max:
            out.append((x, y))
        else:
            if i and pts[i - 1][0] < x_max:
                x0, y0 = pts[i - 1]
                out.append((x_max, y0 + (y - y0) * (x_max - x0) / (x - x0)))
            break
    return out


# ----------------------------------------------------------------------------------------------------------------- the page
CSS = """
:root{color-scheme:light}
body{margin:0;background:#f6f6f4;color:#191919;font:15px/1.55 "Malgun Gothic","Apple SD Gothic Neo","Noto Sans KR",system-ui,sans-serif}
main{max-width:780px;margin:0 auto;padding:14px 14px 60px}
h1{font-size:21px;margin:6px 0 4px}h2{font-size:18px;margin:28px 0 8px;padding-top:8px;border-top:1px solid #e2e2de}
h3{font-size:16px;margin:18px 0 6px}p{margin:6px 0}.muted{color:#666}.small{font-size:13px}
.big{font-size:18px;font-weight:700;margin:8px 0}
nav{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}nav a{font-size:13px;padding:3px 9px;border:1px solid #d6d6d2;border-radius:12px;color:#191919;text-decoration:none;background:#fff}
.card{background:#fff;border:1px solid #e2e2de;border-radius:10px;padding:10px 12px;margin:10px 0}
.tw{overflow-x:auto}table{border-collapse:collapse;font-size:13px;min-width:100%}th,td{border-bottom:1px solid #e6e6e2;padding:5px 7px;text-align:right;white-space:nowrap}
th{background:#f1f1ee;font-weight:600}td:first-child,th:first-child{text-align:left}td.wrap{white-space:normal;min-width:5.5em}
.ok{color:#006c10;font-weight:700}.bad{color:#b3261e;font-weight:700}.na{color:#666}
.chart{position:relative;background:#fff;border:1px solid #e2e2de;border-radius:10px;padding:8px 8px 4px;margin:10px 0}
.chart svg{width:100%;height:auto;display:block;font-family:inherit;outline:none}
.ctitle{font-weight:700;font-size:14px;margin:0 0 2px 4px}.legend{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:12px;color:#444;margin:0 0 2px 4px}
.lg{display:inline-flex;align-items:center;gap:5px}.lkl{width:16px;height:2px;background:var(--c);border-radius:1px}
.lkd{width:9px;height:9px;border-radius:50%;background:var(--c)}.lkr{width:7px;height:7px;border-radius:50%;border:2px solid var(--c);background:#fff}
.grid{stroke:#ececea;stroke-width:1}.axis{stroke:#c9c9c5;stroke-width:1}.ref{stroke:#8a8a86;stroke-width:1}
.tick{font-size:10px;fill:#666}.lab{font-size:11px;fill:#555}.reft{font-size:10px;fill:#555}.cross{stroke:#9a9a96;stroke-width:1}
.tip{display:none;position:absolute;top:34px;z-index:3;background:#fff;border:1px solid #d6d6d2;border-radius:8px;padding:6px 8px;font-size:12px;box-shadow:0 2px 8px rgba(0,0,0,.08);pointer-events:none;max-width:230px}
.tip .th{color:#666;margin-bottom:2px}.tip .tr{display:flex;align-items:center;gap:6px;white-space:nowrap}.tip .key{width:12px;height:2px;display:inline-block}
.tip b{font-weight:700}
.grid2{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:0 12px}
.viewer{margin:10px 0;background:#fff;border:1px solid #e2e2de;border-radius:10px;padding:8px}
.viewer img{width:100%;max-width:512px;display:block;margin:6px auto;border-radius:4px}
.viewer.zoom img{max-width:100%;image-rendering:crisp-edges;image-rendering:pixelated}
.vbtns{display:flex;flex-wrap:wrap;gap:5px}.vbtns button{font:inherit;font-size:13px;padding:4px 10px;border:1px solid #cfcfca;border-radius:14px;background:#fff;color:#191919;cursor:pointer}
.vbtns button.on{background:#191919;color:#fff;border-color:#191919}
figcaption{font-size:13px;color:#444}.vcap{font-weight:700;color:#191919}
.ov{position:relative;margin:8px 0}.ov img{width:100%;display:block;border-radius:6px}.ov svg{position:absolute;inset:0;width:100%;height:100%}
.ov rect{fill:none;stroke:#fff;stroke-width:3}.ov rect.in{stroke:#191919;stroke-width:1.5}.ov text{font-size:30px;fill:#fff;stroke:#191919;stroke-width:5px;paint-order:stroke;font-weight:700}
ul{margin:6px 0;padding-left:20px}li{margin:3px 0}
"""

JS = r"""
(function(){
const f=(v,d)=>v==null||!isFinite(v)?"-":v.toFixed(d);
document.querySelectorAll(".chart").forEach(box=>{
 const svg=box.querySelector("svg"),d=JSON.parse(svg.dataset.c),tip=box.querySelector(".tip"),cr=svg.querySelector(".cross");
 const xs=[...new Set(d.s.flatMap(s=>s.p.map(q=>q[0])))].sort((a,b)=>a-b);
 const at=(s,x)=>{const p=s.p;for(const q of p)if(Math.abs(q[0]-x)<1e-9)return q[1];
  if(s.k.startsWith("line")&&p.length>1&&x>p[0][0]&&x<p[p.length-1][0])for(let i=1;i<p.length;i++)if(x<=p[i][0]){const t=(x-p[i-1][0])/(p[i][0]-p[i-1][0]);return p[i-1][1]+t*(p[i][1]-p[i-1][1]);}
  return null;};
 let cur=-1;
 const hide=()=>{tip.style.display="none";cr.style.display="none";};
 const show=i=>{if(i<0||i>=xs.length)return;cur=i;const x=xs[i],px=d.L+(x-d.xr[0])/(d.xr[1]-d.xr[0])*d.W;
  cr.setAttribute("x1",px);cr.setAttribute("x2",px);cr.style.display="";tip.textContent="";
  const h=document.createElement("div");h.className="th";h.textContent=d.xn+" "+f(x,d.xd)+(d.xu?" "+d.xu:"");tip.appendChild(h);
  for(const s of d.s){const v=at(s,x);if(v==null)continue;const r=document.createElement("div");r.className="tr";
   const k=document.createElement("span");k.className="key";k.style.background=s.c;const b=document.createElement("b");b.textContent=f(v,d.yd)+(d.yu?" "+d.yu:"");
   const n=document.createElement("span");n.textContent=s.n;r.append(k,b,n);tip.appendChild(r);}
  tip.style.display="block";const sr=svg.getBoundingClientRect(),br=box.getBoundingClientRect();
  let left=px/d.vw*sr.width+(sr.left-br.left)+10;if(left+tip.offsetWidth>br.width-4)left=px/d.vw*sr.width+(sr.left-br.left)-tip.offsetWidth-10;
  tip.style.left=Math.max(4,left)+"px";};
 svg.addEventListener("pointermove",e=>{const r=svg.getBoundingClientRect(),x=d.xr[0]+((e.clientX-r.left)*d.vw/r.width-d.L)/d.W*(d.xr[1]-d.xr[0]);
  let bi=0,bd=Infinity;xs.forEach((v,i)=>{const q=Math.abs(v-x);if(q<bd){bd=q;bi=i;}});show(bi);});
 svg.addEventListener("pointerleave",hide);svg.addEventListener("blur",hide);svg.addEventListener("focus",()=>show(cur<0?0:cur));
 svg.addEventListener("keydown",e=>{if(e.key==="ArrowRight"||e.key==="ArrowLeft"){show(Math.max(0,Math.min(xs.length-1,cur+(e.key==="ArrowRight"?1:-1))));e.preventDefault();}});
});
document.querySelectorAll(".viewer").forEach(v=>{const img=v.querySelector("img"),first=img.getAttribute("src"),cap=v.querySelector(".vcap");
 v.querySelectorAll("button").forEach(b=>b.addEventListener("click",()=>{img.src=b.dataset.k==="main"?first:img.dataset["s"+b.dataset.k];
  v.querySelectorAll("button").forEach(q=>q.classList.toggle("on",q===b));if(cap)cap.textContent=b.dataset.t;}));});
})();
"""


def _top(d, key=None):
    """the largest of some values (per colour), leaving out missing ones; None when there are none"""
    vals = [v for v in ((d or {}).values() if isinstance(d, dict) else (d or [])) if isinstance(v, (int, float)) and math.isfinite(v)]
    return max(vals, key=key) if vals else None


def _table(head, rows):
    h = "".join("<th>%s</th>" % _e(x) for x in head)
    b = "".join("<tr>%s</tr>" % "".join("<td%s>%s</td>" % ((' class="%s"' % c) if c else "", v) for v, c in r) for r in rows)
    return '<div class="tw"><table><tr>%s</tr>%s</table></div>' % (h, b)


def _c(v, d=2, unit=""):
    """a table cell: (escaped text, css class)"""
    return ("-" if v is None or not math.isfinite(v) else _e(_num(v, d) + unit)), ""


def _arrow(a, b, d=1, unit=" %"):
    if a is None or b is None:
        return ("-", "na")
    return (_e("%s%s → %s%s" % (_num(a, d), unit, _num(b, d), unit)), "")


def _design_curve(sheet, key, scale=1.0):
    """[(position on the sensor, 0 = centre, 1 = corner), value] of a design sheet, cut at the corner"""
    hd = float(sheet.get("sensor_half_diagonal_mm") or 0.0)
    if hd <= 0:
        return []
    pts = []
    for f in sheet.get("fields") or []:
        v, hmm = f.get(key), f.get("image_height_mm")
        if v is None or hmm is None:
            continue
        pts.append((float(hmm) / hd, float(v) * scale))
    return _clip_to(sorted(pts), 1.0)


def _ri_key(sheet):
    """which relative illumination of a design sheet to draw: the object-side energy value (the picture calculation follows it) when
    every field has it, otherwise the sheet's own value"""
    fs = [f for f in sheet.get("fields") or [] if f.get("image_height_mm") is not None]
    return "ri_object_side" if fs and all(f.get("ri_object_side") is not None for f in fs) else "ri"


def _names(t):
    """the judge's words for the two lenses as this page names them"""
    return t.replace("얇은 렌즈", "슬림 렌즈").replace("기준 렌즈", "타겟 렌즈")


def _interp(pts, x):
    if not pts or x is None:
        return None
    xs, ys = zip(*pts)
    if x < xs[0] - 1e-9 or x > xs[-1] + 1e-9:
        return None
    return float(np.interp(x, xs, ys))


def _tan_of_height(sheet):
    """the tangent of the field angle of the target lens at an image height (mm), from its design sheet (straight interpolation of
    tan / height between the fields)"""
    pts = [(float(f["image_height_mm"]), math.tan(math.radians(float(f["field_deg"])))) for f in sheet.get("fields") or []
           if f.get("image_height_mm") and f.get("field_deg") is not None and float(f["image_height_mm"]) > 0]
    if not pts:
        return None
    pts.sort()
    hs, q = [p[0] for p in pts], [p[1] / p[0] for p in pts]
    return lambda h: h * float(np.interp(h, hs, q))


def photo_note(path):
    """the words of an optional text file beside a photo, with the photo's whole name and .txt (street.jpg.txt): who took it, its
    licence, where it was taken.  Shown under the photo's name; at most 400 characters"""
    t = path.with_name(path.name + ".txt")
    try:
        s = P._decode(t.read_bytes()) if t.is_file() else ""
    except (OSError, UnicodeDecodeError, SystemExit):
        return ""
    return " ".join(s.split())[:400]


def _lens_name(job, role, sheet):
    """the design file of a lens, by name (the title inside a design file is often the same for both lenses)"""
    d = ((getattr(job, "lenses", None) or {}).get(role) or {}).get("design")
    if d:
        from pathlib import Path
        return Path(str(d)).name
    return sheet.get("name") or role


def _overview(pic, W, H, pitch_mm, sheet, half, boxes):
    """the photo as the scene lays it over the sensor (cut to the shape of the sensor), small, with the test places marked"""
    from PIL import Image, ImageOps
    with Image.open(pic["path"]) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        w, h = im.size
        if w * H > h * W:
            nw = max(1, int(round(h * W / H)))
            im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
        else:
            nh = max(1, int(round(w * H / W)))
            im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
        im = im.resize((960, max(1, int(round(960 * H / W)))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    tanh = _tan_of_height(sheet)
    marks = []
    VW, VH = 1000.0, 1000.0 * H / W
    k = 0.5 * math.hypot(W, H) / half if half else None
    for label, (x0, y0, x1, y1) in boxes:
        if tanh is None or not k:
            break
        corners = []
        for x, y in ((x0, y0), (x1, y1)):
            a, b = (x - (W - 1) / 2.0) * pitch_mm, (y - (H - 1) / 2.0) * pitch_mm
            hh = math.hypot(a, b)
            s = tanh(hh) / hh if hh > 1e-9 else tanh(1e-3) / 1e-3      # tangent of the field angle per mm of image height
            corners.append(((0.5 + s * a * k / W) * VW, (0.5 + s * b * k / H) * VH))
        (ax, ay), (bx, by) = corners
        marks.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f"/><rect class="in" x="%.1f" y="%.1f" width="%.1f" height="%.1f"/>'
                     '<text x="%.1f" y="%.1f">%s</text>' % (ax, ay, bx - ax, by - ay, ax, ay, bx - ax, by - ay,
                                                            ax, max(ay - 8, 30), _e(label)))
    return ('<div class="ov"><img src="%s" alt="%s"><svg viewBox="0 0 %g %g" preserveAspectRatio="none" aria-hidden="true">%s</svg></div>'
            % (url, _e(pic["name"]), VW, VH, "".join(marks)))


def write(job, doc, tv, sv, tg, rs, sensor, f_spec, rkey):
    """make result/report.html in the work folder; its path"""
    work = job.work
    out = work / "result" / "report.html"
    pitch_mm = float(sensor["pixel_pitch_um"]) * 1e-3
    W, H = int(sensor["width_px"]), int(sensor["height_px"])
    lp = lambda f: f / pitch_mm  # noqa: E731
    spec_lp = float(job.spec["mtf_lp_mm"])
    f2 = 2.0 * f_spec
    pass_pct = 100.0 * float(job.spec["pass_ratio"])
    sheets = {}
    for role in ("target", "slim"):
        try:
            sheets[role] = json.loads((work / "lenses" / (role + ".sheet.json")).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            sheets[role] = {}
    ss = P._load_npz(work / "scenes" / "slim.npz")
    svd = {v["view"]: v for v in sv}
    rows = doc["places"]
    judged = [r for r in rows if r.get("judged")]

    # ---- the test places: edges, transfer, brightness, position
    place = {}
    for r in judged:
        vw = r["place"]
        x0, y0, x1, y1 = tv[vw]["score_box"]
        crop = lambda k: np.asarray(tg[k], np.float64)[:, y0:y1, x0:x1]  # noqa: E731, B023
        phi = 0.0 if r["r"] < 1e-3 else math.radians(tv[vw].get("azimuth_deg") or 0.0)
        ims = {"target": crop("edge|%s" % vw), "before": np.asarray(rs["edge|%s|remap" % vw], np.float64),
               "after": np.asarray(rs["edge|%s|restored" % vw], np.float64)}
        edges = find_edges(ims["target"][1])
        mtf = {k: edge_mtf(a[1], edges, (f_spec, f2)) for k, a in ims.items()}
        tex = {"target": crop("texture|%s" % vw), "before": np.asarray(rs["texture|%s|remap" % vw], np.float64),
               "after": np.asarray(rs["texture|%s|restored" % vw], np.float64)}
        trc = {k: transfer_cells(tex[k], tex["target"], phi, (f_spec, f2)) for k in ("before", "after")}
        tr = {k: {f: min([v for (_c, _d, g), v in trc[k].items() if g == f and v is not None], default=None) for f in (f_spec, f2)}
              for k in ("before", "after")}
        flat_t = float(crop("flat|%s" % vw).mean())
        flat_a = float(np.asarray(rs["flat|%s|restored" % vw], np.float64).mean())
        sb = svd[vw]["score_box"]                         # the same sensor pixels as the target's scored box, inside the slim window
        fs = ss.get("flat|%s" % vw)
        flat_s = float(np.asarray(fs, np.float64)[:, sb[1]:sb[3], sb[0]:sb[2]].mean()) if fs is not None else None
        place[vw] = {"row": r, "edges": len(edges), "mtf": mtf, "tr": tr, "trc": trc, "flat": (flat_t, flat_s, flat_a),
                     "views": {"texture": tex, "edge": ims}}
    centre = place.get("d00") or (place[next(iter(place))] if place else None)
    expo = overall_gain(tg, rs, tv, centre["row"]["place"]) if centre is not None else np.ones(3)
    for q in place.values():                          # the pictures shown: the slim lens's at the target's overall level
        for sc in q["views"].values():
            sc["before"], sc["after"] = level(sc["before"], expo), level(sc["after"], expo)
    ri = {}
    for vw, q in place.items():
        c = centre["flat"]
        ri[vw] = [None if (a is None or b is None or b <= 0) else 100.0 * a / b for a, b in zip(q["flat"], c)]

    # ---- photos
    pics, n_pics = P.job_pictures(job)
    photo_html = ""
    if pics:
        tgp = P._load_npz(work / "scenes" / "target.pictures.npz")
        rsp = P._load_npz(work / "restore" / "slim.pictures.npz", P._sha("restore pictures 2", rkey))
        try:
            pj = json.loads((work / "scenes" / "pictures.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pj = {}
        def ready(q, vw):
            t, a = tgp.get("%s|%s" % (q["id"], vw)), rsp.get("%s|%s|restored" % (q["id"], vw))
            return (t is not None and a is not None and ("%s|%s|remap" % (q["id"], vw)) in rsp
                    and tuple(t.shape) == tuple(np.asarray(tg["edge|%s" % vw]).shape) and tuple(a.shape) == tuple(np.asarray(rs["edge|%s|restored" % vw]).shape))
        missing = [q["name"] for q in pics if not all(ready(q, r["place"]) for r in judged)]
        parts = []
        if missing:
            parts.append('<p class="card">사진 %s 은 찍거나 복원하지 못했습니다 (아직 돌리지 않았거나 읽을 수 없는 파일입니다; 실행 기록에 까닭이 나옵니다). '
                         '읽을 수 있는 사진이면 실행 탭에서 전체 흐름을 다시 돌릴 때 (끝난 부분은 건너뜀) 찍고 복원합니다.</p>' % _e(", ".join(missing)))
        for q in pics:
            if q["name"] in missing:
                continue
            boxes = []
            for r in judged:
                x0, y0, x1, y1 = tv[r["place"]]["score_box"]
                b = tv[r["place"]]["box"]
                boxes.append((r["place_text"], (b[0] + x0, b[1] + y0, b[0] + x1, b[1] + y1)))
            half = pj.get("half_diag_tan") if any(p.get("id") == q["id"] for p in pj.get("pictures") or []) else None
            parts.append("<h3>%s</h3>" % _e(q["name"]))
            note = photo_note(q["path"])
            if note:
                parts.append('<p class="muted small">%s</p>' % _e(note))
            parts.append(_overview(q, W, H, pitch_mm, sheets.get("target") or {}, half, boxes))
            trows, views = [], []
            for r in judged:
                vw = r["place"]
                x0, y0, x1, y1 = tv[vw]["score_box"]
                t = np.asarray(tgp["%s|%s" % (q["id"], vw)], np.float64)[:, y0:y1, x0:x1]
                a = {"target": t, "before": level(rsp["%s|%s|remap" % (q["id"], vw)], expo),
                     "after": level(rsp["%s|%s|restored" % (q["id"], vw)], expo)}
                phi = 0.0 if r["r"] < 1e-3 else math.radians(tv[vw].get("azimuth_deg") or 0.0)
                tr = {k: transfer(a[k], t, phi, (f_spec, f2), min_share=MIN_SHARE) for k in ("before", "after")}
                rd = {k: rms_diff_pct(a[k], t) for k in ("before", "after")}
                cells = [(_e(r["place_text"]), "")]
                for f in (f_spec, f2):
                    b_, a_ = tr["before"][f], tr["after"][f]
                    cells.append(("고운 무늬가 적어 재지 않음", "na") if b_ is None or a_ is None else _arrow(100 * b_, 100 * a_))
                cells.append(_arrow(rd["before"], rd["after"], 2))
                trows.append(cells)
                read = lambda f: ("-" if tr["after"][f] is None else "%.0f %%" % (100 * tr["after"][f]))  # noqa: E731, B023
                views.append(_viewer(a, "%s, 타겟 대비 %g lp/mm %s, %g lp/mm %s" % (r["place_text"], spec_lp, read(f_spec), 2 * spec_lp, read(f2))))
                at = detail_spot(t, 0.75 * f_spec, min(0.45, 2.25 * f_spec))
                if at is not None:
                    i0, j0 = at
                    d = {k: v[:, i0:i0 + DETAIL_PX, j0:j0 + DETAIL_PX] for k, v in a.items()}
                    views.append(_viewer(d, "%s 확대, 고운 무늬가 가장 많은 %d 화소 자리를 %d배로 (화소 그대로)"
                                         % (r["place_text"], DETAIL_PX, DETAIL_ZOOM), exact=True, zoom=DETAIL_ZOOM))
            parts.append(_table(["자리", "%g lp/mm (타겟 대비)" % spec_lp, "%g lp/mm (타겟 대비)" % (2 * spec_lp), "타겟과의 차이 (밝기 대비 RMS)"], trows))
            parts.append('<div class="grid2">%s</div>' % "".join(views))
        photo_html = "".join(parts)
        if n_pics > len(pics):
            photo_html += '<p class="muted small">사진 폴더에 %d장이 있어 이름 순으로 앞의 %d장만 보였습니다.</p>' % (n_pics, len(pics))
        if pics[0].get("example"):
            photo_html += ('<p class="muted small">작업 파일 옆 pictures 폴더에 사진이 없어 프로그램에 든 예시 사진을 썼습니다. '
                           '자기 사진을 그 폴더에 넣고 다시 돌리면 그 사진으로 바뀝니다.</p>')
    else:
        photo_html = ('<p class="card">작업 파일 옆의 pictures 폴더에 사진 (jpg, png 등, %d장까지) 을 넣고 실행 탭에서 전체 흐름을 다시 돌리면 '
                      '(끝난 부분은 건너뜀) 여기에 사진 비교가 나옵니다.</p>' % MAX_PICTURES)

    # ---- the page
    t_name, s_name = _lens_name(job, "target", sheets.get("target") or {}), _lens_name(job, "slim", sheets.get("slim") or {})
    order = sorted(judged, key=lambda r: r["r"])
    by_r = [(r["r"], place[r["place"]]) for r in order]
    h = ['<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
         '<title>복원 비교 보고서</title><style>%s</style></head><body><main>' % CSS]
    h.append("<h1>복원 비교 보고서</h1>")
    h.append('<p class="muted small">타겟 렌즈: %s, 슬림 렌즈: %s, 만든 때 %s</p>' % (_e(t_name), _e(s_name), _e(doc.get("made", ""))))
    h.append('<div class="big">판정한 자리 %d곳 가운데 %d곳 합격%s</div>' % (doc["of"], doc["passed"], " (판정 안 한 자리 %d곳)" % doc["not_judged"] if doc["not_judged"] else ""))
    h.append('<p class="muted small">기준: %g lp/mm 에서 복원 MTF 가 타겟 렌즈의 %g %% 이상 (세 색과 두 방향 가운데 가장 낮은 값; 합격은 재는 오차를 뺀 아래 한계로 정함), '
             '경계 옆 넘침 %g %% 이하, 물결 한도 이하.</p>' % (spec_lp, pass_pct, float(job.spec["overshoot_limit_pct"])))
    h.append('<nav><a href="#verdict">판정</a><a href="#photos">사진</a><a href="#mtf">선명도 (MTF)</a><a href="#ri">주변 광량</a>'
             '<a href="#dist">왜곡</a><a href="#scenes">시험 장면</a><a href="#how">읽는 법</a></nav>')

    # verdict
    vr = []
    for r in rows:
        if not r.get("judged"):
            vr.append([(_e(r["place_text"]), "")] + [("-", "na")] * 6 + [("판정 안 함", "na"), (_e(_names("; ".join(r.get("why") or []))), "na")])
            continue
        ov, rp = _top(r.get("overshoot_pct")), _top(r.get("ripple_vs_limit"))
        br = _top(r.get("brightness_vs_centre_pct"), key=abs)
        vr.append([(_e(r["place_text"]), ""), _c(None if r.get("mtf_ratio_worst") is None else 100 * r["mtf_ratio_worst"], 1, " %"),
                   _c(None if r.get("mtf_low") is None else 100 * r["mtf_low"], 1, " %"), _c(ov, 2, " %"),
                   _c(rp, 2), _c(r.get("position_shift_px"), 2), (("-", "na") if br is None else (_e("%+.2f %%" % br), "")),
                   ("합격" if r["pass"] else "불합격", "ok" if r["pass"] else "bad"), (_e(_names(", ".join(r.get("why") or []))) or "-", "")])
    h.append('<h2 id="verdict">판정</h2>')
    h.append(_table(["자리", "MTF (타겟 대비)", "아래 한계 (판정에 씀)", "경계 옆 넘침", "물결 (한도 대비)", "위치 차 (화소)", "밝기 차 (중심 대비)", "판정", "걸린 항목"], vr))

    # photos
    h.append('<h2 id="photos">사진</h2><p class="muted small">사진을 센서 전체에 놓고 두 렌즈로 찍은 뒤 시험 자리마다 잘라 보입니다 (원래 해상도). '
             '단추로 타겟, 복원 전, 복원 후, 차이를 바꿔 봅니다. 위의 사진에 자리를 대략 표시했습니다.%s</p>' % level_note(expo))
    h.append(photo_html)

    # sharpness
    h.append('<h2 id="mtf">선명도 (MTF)</h2>')
    if by_r:
        ser = []
        for k in ("target", "before", "after"):
            ser.append({"name": {"target": "타겟 렌즈", "before": "복원 전", "after": "복원 후"}[k], "colour": COL[k], "kind": "line+dots",
                        "pts": [(rr, q["mtf"][k][1][0] if q["mtf"][k][1] else None) for rr, q in by_r]})
        top = max([p[1] for s in ser for p in s["pts"] if p[1] is not None] + [1.0])
        y0_, y1_, yt = _nice(0.0, top, 5)
        h.append(chart("%g lp/mm MTF, 자리별 (경계 장면, 초록)" % spec_lp, ser, "화면 위치 (중심 0, 구석 1)", "MTF", (0.0, 1.0), (y0_, y1_),
                       [0, 0.2, 0.4, 0.6, 0.8, 1.0], yt, xd=2, yd=3))
        ser2 = [{"name": nm, "colour": COL[k], "kind": "line+dots",
                 "pts": [(rr, None if q["tr"][k][f_spec] is None else 100 * q["tr"][k][f_spec]) for rr, q in by_r]}
                for k, nm in (("before", "복원 전"), ("after", "복원 후"))]
        ser2.append({"name": "복원 후 아래 한계 (판정에 씀)", "colour": COL["after"], "kind": "rings",
                     "pts": [(r["r"], None if r.get("mtf_low") is None else 100 * r["mtf_low"]) for r in order]})
        vals = [p[1] for s in ser2 for p in s["pts"] if p[1] is not None]
        lo_, hi_, yt2 = _nice(min(vals + [pass_pct - 10.0]), max(vals + [105.0]), 5)
        h.append(chart("타겟 대비 선명도 %g lp/mm (무늬 장면, 판정표의 값)" % spec_lp, ser2, "화면 위치 (중심 0, 구석 1)", "타겟 대비 (%)", (0.0, 1.0), (lo_, hi_),
                       [0, 0.2, 0.4, 0.6, 0.8, 1.0], yt2, refs=[{"axis": "y", "v": 100.0, "label": "타겟 = 100 %"},
                                                                {"axis": "y", "v": pass_pct, "label": "합격선 %g %%" % pass_pct}], xd=2, yd=1, yu="%"))
        curves = []
        nyq = lp(0.5)
        xmax = math.floor(nyq / 50.0) * 50.0 if nyq >= 100 else nyq
        for r in order:
            q = place[r["place"]]
            ser3 = [{"name": nm, "colour": COL[k], "kind": "line", "pts": [] if q["mtf"][k][0] is None else
                     [(lp(f), float(v)) for f, v in zip(EDGE_GRID, q["mtf"][k][0]) if lp(f) <= xmax + 1e-9]}
                    for k, nm in (("target", "타겟 렌즈"), ("before", "복원 전"), ("after", "복원 후"))]
            top = max([p[1] for s in ser3 for p in s["pts"]] + [1.0])
            a_, b_, yt3 = _nice(0.0, top, 5)
            xt = _nice(0.0, xmax, 4)[2]
            curves.append(chart("MTF 곡선: %s" % r["place_text"], ser3, "공간 주파수 (lp/mm)", "MTF", (0.0, xmax), (a_, b_), [x for x in xt if x <= xmax + 1e-9], yt3,
                                refs=[{"axis": "x", "v": spec_lp, "label": "%g" % spec_lp}, {"axis": "x", "v": 2 * spec_lp, "label": "%g" % (2 * spec_lp)}],
                                xd=0, yd=3, xu="lp/mm"))
        h.append('<div class="grid2">%s</div>' % "".join(curves))
        mrows = []
        for r in order:
            q = place[r["place"]]
            m = {k: q["mtf"][k][1] for k in ("target", "before", "after")}
            cells = [(_e(r["place_text"]), "")]
            for i in (0, 1):
                for k in ("target", "before", "after"):
                    cells.append(_c(m[k][i] if m[k] else None, 3))
            for f in (f_spec, f2):
                b_, a_ = q["tr"]["before"][f], q["tr"]["after"][f]
                cells.append(_arrow(None if b_ is None else 100 * b_, None if a_ is None else 100 * a_))
            mrows.append(cells)
        h.append(_table(["자리", "%g 타겟" % spec_lp, "%g 복원 전" % spec_lp, "%g 복원 후" % spec_lp, "%g 타겟" % (2 * spec_lp), "%g 복원 전" % (2 * spec_lp),
                         "%g 복원 후" % (2 * spec_lp), "%g 타겟 대비" % spec_lp, "%g 타겟 대비" % (2 * spec_lp)], mrows))
        h.append('<p class="muted small">곡선과 앞의 여섯 칸은 경계 장면 (기울어진 사각형) 의 경계로 잰 MTF 입니다 (초록 채널, 가로와 세로 경계의 평균, 화소 크기 포함). '
                 '두 방향의 평균이라, 슬림 렌즈가 한 방향만 덜 선명한 자리에서는 복원의 효과가 작게 보입니다. '
                 '뒤의 두 칸과 판정은 무늬 장면에서 세 색과 두 방향 가운데 가장 낮은 값을 타겟 영상과 견준 것이라 숫자가 조금 다릅니다. 색과 방향마다의 값은 아래 표입니다.</p>')
        drows = []
        for r in order:
            q = place[r["place"]]
            judged_cell = min(((v, k) for k, v in q["trc"]["after"].items() if k[2] == f_spec and v is not None), default=(None, None))[1]
            for c in range(len(COLOUR_WORDS)):
                for dn in ("T", "S"):
                    if (c, dn, f_spec) not in q["trc"]["after"]:
                        continue
                    cells = [(_e(r["place_text"]) if (c, dn) == (0, "T") else "", "wrap"), (_e("%s %s" % (COLOUR_WORDS[c], dn)), "")]
                    for f in (f_spec, f2):
                        b_, a_ = q["trc"]["before"].get((c, dn, f)), q["trc"]["after"].get((c, dn, f))
                        txt, cl = _arrow(None if b_ is None else 100 * b_, None if a_ is None else 100 * a_, 0, "")
                        if (c, dn, f) == judged_cell:
                            txt = "<b>%s</b>" % txt
                        cells.append((txt, cl))
                    drows.append(cells)
        if drows:
            h.append(_table(["자리", "색, 방향", "%g lp/mm (%%)" % spec_lp, "%g lp/mm (%%)" % (2 * spec_lp)], drows))
            h.append('<p class="muted small">무늬 장면의 타겟 대비 %, 복원 전 → 복원 후. 굵은 글씨가 판정값 (그 자리에서 가장 낮은 값) 입니다. '
                     'T 는 무늬가 화면 중심에서 바깥쪽 (반지름) 으로 바뀌는 방향, S 는 그와 직각입니다 (화면 중심에서는 T 가 가로, S 가 세로). '
                     '복원은 덜 선명한 색과 방향을 올리고, 이미 타겟만큼 선명한 쪽 (100 % 근처) 은 그대로 두려 합니다. '
                     '100 % 를 넘는 값 (슬림 렌즈가 타겟보다 선명함) 은 타겟 쪽으로 내립니다. 복원 뒤 값이 100 % 에 못 미치거나 조금 내려가는 까닭은 두 가지입니다: '
                     '물결 (경계 옆의 출렁임) 을 막으려고 복원 세기에 한도를 둔 자리와 색, 그리고 차트로 학습한 렌즈 정보의 오차 (보통 몇 %) 입니다.</p>')

    # relative illumination
    h.append('<h2 id="ri">주변 광량 (RI)</h2>')
    st_, ss_ = sheets.get("target") or {}, sheets.get("slim") or {}
    dt, ds = _design_curve(st_, _ri_key(st_), 100.0), _design_curve(ss_, _ri_key(ss_), 100.0)
    if by_r:
        ser = [{"name": "타겟 렌즈 (설계)", "colour": COL["target"], "kind": "line", "pts": dt},
               {"name": "슬림 렌즈 (설계)", "colour": COL["before"], "kind": "line", "pts": ds},
               {"name": "타겟 영상 (잰 값)", "colour": COL["target"], "kind": "rings", "pts": [(r["r"], ri[r["place"]][0]) for r in order]},
               {"name": "슬림 렌즈 그대로 (잰 값)", "colour": COL["before"], "kind": "rings", "pts": [(r["r"], ri[r["place"]][1]) for r in order]},
               {"name": "복원 후 (잰 값)", "colour": COL["after"], "kind": "dots", "pts": [(r["r"], ri[r["place"]][2]) for r in order]}]
        top = max([105.0] + [p[1] for s_ in ser for p in s_["pts"] if p[1] is not None])
        ylo, yhi, yt4 = (0.0, 105.0, [0, 20, 40, 60, 80, 100]) if top <= 105.0 else _nice(0.0, top, 5)
        h.append(chart("주변 광량 (화면 중심 = 100 %)", ser, "화면 위치 (중심 0, 구석 1)", "주변 광량 (%)", (0.0, 1.0), (ylo, yhi),
                       [0, 0.2, 0.4, 0.6, 0.8, 1.0], yt4, xd=2, yd=1, yu="%"))
        rrows = []
        for r in order:
            a, s_, b = ri[r["place"]]
            rrows.append([(_e(r["place_text"]), ""), _c(_interp(dt, r["r"]), 1, " %"), _c(a, 1, " %"), _c(s_, 1, " %"), _c(b, 1, " %"),
                          _c(None if a is None or b is None else b - a, 2, " %p")])
        h.append(_table(["자리", "타겟 (설계)", "타겟 영상", "슬림 그대로", "복원 후", "복원 후 - 타겟"], rrows))
        h.append('<p class="muted small">잰 값: 흰 면 장면의 밝기 (세 색 평균) 를 그 영상의 화면 중심 밝기로 나눈 값으로, 세 영상 모두 같은 화면 위치에서 잽니다. '
                 '선은 설계 확인표의 값 (영상 계산과 같은 물체 쪽 에너지 방법; 확인표에 그 값이 없으면 확인표의 주변 광량).</p>')

    # distortion
    h.append('<h2 id="dist">왜곡</h2>')
    et, es = _design_curve(sheets.get("target") or {}, "distortion_pct"), _design_curve(sheets.get("slim") or {}, "distortion_pct")
    if et or es:
        vals = [p[1] for p in et + es] + [0.0]
        lo_, hi_, yt = _nice(min(vals), max(vals), 5)
        h.append(chart("왜곡 (설계)", [{"name": "타겟 렌즈", "colour": COL["target"], "kind": "line+dots", "pts": et},
                                      {"name": "슬림 렌즈", "colour": COL["before"], "kind": "line+dots", "pts": es}],
                       "화면 위치 (중심 0, 구석 1)", "왜곡 (%)", (0.0, 1.0), (lo_, hi_), [0, 0.2, 0.4, 0.6, 0.8, 1.0], yt, xd=2, yd=2, yu="%"))
    if order:
        drows = []
        for r in order:
            q = place[r["place"]]
            drows.append([(_e(r["place_text"]), ""), _c(_interp(et, r["r"]), 2, " %"), _c(_interp(es, r["r"]), 2, " %"),
                          _c(svd[r["place"]].get("source_shift_px"), 1), _c(r.get("position_shift_px"), 2)])
        h.append(_table(["자리", "타겟 왜곡 (설계)", "슬림 왜곡 (설계)", "두 렌즈의 상 위치 차 (계산, 화소)", "복원 후 위치 차 (잰 값, 화소)"], drows))
        h.append('<p class="muted small">왜곡 두 칸: 그 화면 위치 (상 높이) 에서의 설계 왜곡. 두 렌즈의 상 위치 차: 같은 물체 점을 두 렌즈가 찍는 자리의 거리를 학습한 두 렌즈로 '
                 '계산한 값 (그 자리와 둘레, 세 색 가운데 가장 큰 값; 왜곡과 영상 크기의 차이를 합친 것). 복원 후 위치 차: 복원 영상과 타겟 영상 사이에 남은 어긋남을 '
                 '영상에서 잰 값 (세 색 가운데 가장 큰 값).</p>')

    # test scenes
    h.append('<h2 id="scenes">시험 장면</h2><p class="muted small">무늬 장면 (낙엽 무늬) 과 경계 장면 (기울어진 사각형), 시험 자리마다 256 x 256 화소.%s</p>'
             % level_note(expo))
    vv = []
    for r in order:
        q = place[r["place"]]
        for s, nm in (("texture", "무늬 장면"), ("edge", "경계 장면")):
            vv.append(_viewer(q["views"][s], "%s, %s" % (r["place_text"], nm), exact=(s == "edge")))
    h.append('<div class="grid2">%s</div>' % "".join(vv))

    h.append('<h2 id="how">읽는 법</h2><ul class="small">'
             '<li>타겟: 타겟 렌즈로 찍은 영상. 복원 전: 슬림 렌즈로 찍고 위치 (왜곡, 영상 크기) 와 밝기 (주변 광량) 만 맞춘 영상. 복원 후: 프로그램이 복원한 영상.</li>'
             '<li>MTF 를 타겟 대비로 읽은 값에서 재는 오차를 뺀 아래 한계가 %g %% 이상이면 그 자리의 선명도는 합격입니다. %g lp/mm 처럼 높은 무늬는 슬림 렌즈가 거의 '
             '남기지 못하면 복원도 되살리지 못합니다.</li>'
             '<li>차이 그림은 타겟 영상과의 차이를 %g배로 키운 것입니다. 경계를 따라 줄이 보이면 물결이나 넘침입니다.</li>'
             '<li>사진의 숫자는 판정에 쓰지 않습니다 (판정은 시험 장면으로만 합니다). 고운 무늬가 적은 자리 (하늘, 벽) 는 읽지 않습니다.</li></ul>'
             % (pass_pct, 2 * spec_lp, DIFF_GAIN))
    h.append("<script>%s</script></main></body></html>" % JS)
    page = "".join(h)
    page = page.replace(chr(0x2014), "-").replace(chr(0xB7), ",")     # neither the long dash nor the middle dot, whatever the file names hold
    P._write_text(out, page)
    return out
