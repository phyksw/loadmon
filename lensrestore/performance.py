# -*- coding: utf-8 -*-
"""Performance sheet of a lens read from its LEARNED description (what the chart pictures taught the program):
focal length, distortion, relative illumination, colour position differences and MTF at chosen frequencies, by place on the sensor.

    sheet = learned_sheet(state, freqs_lp_mm=[...])       state = the lens description written by the 'learn' stage
    text  = sheet_markdown(sheet)

Place = image radius as a fraction of the half diagonal of the sensor.  Distortion = (image radius - f tan(angle)) / (f tan(angle)),
f = the slope of the green image radius at the centre.  Relative illumination = brightness of an evenly lit scene / its value at the
sensor centre (mean of the four diagonal directions).  MTF: T = pattern lines across the radius direction (frequency along the
radius), S = lines along the radius; 'lens' is without and 'camera' is with the pixel aperture of the sensor."""
import math

import numpy as np

FIELDS = (0.0, 0.2, 0.35, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95)


def learned_sheet(state, freqs_lp_mm, fields=FIELDS):
    from lensrestore.engine.restoration import standard_settings as PS
    from lensrestore.engine.restoration.v1 import validate_config
    base = dict(PS.BASE)
    base.update(PS.TAPERS)
    vconf = validate_config({k: v for k, v in base.items() if k != "model"})
    pitch_mm = float(state.pitch_um) * 1e-3
    L = float(state.rho_max_px)
    ch = list(state.channels)
    g = ch.index("G") if "G" in ch else len(ch) // 2
    fx = state.plate_scale_px
    fx = float(fx() if callable(fx) else fx)
    slope = float(state.radial_h(g, np.array([0.0]), deriv=1)[0])            # px per unit of the state's field variable
    fields = [float(r) for r in fields]
    rho = np.array(fields) * L
    w = state._radial_inverse(g, rho)
    with np.errstate(divide="ignore", invalid="ignore"):
        dist = np.where(rho > 0, 100.0 * (rho / np.maximum(slope * w, 1e-300) - 1.0), 0.0)
    angle = np.degrees(np.arctan(w * slope / fx))
    lateral = {c: (state.radial_h(k, w) - state.radial_h(g, w)).tolist() for k, c in enumerate(ch) if k != g}
    W, H = int(state.sensor.width_px), int(state.sensor.height_px)
    cen = np.asarray(state.sensor_centre_px, float)
    d = math.hypot(W, H)
    dirs = [np.array([sx * W / d, sy * H / d]) for sx in (1, -1) for sy in (1, -1)]
    ri = {}
    for k, c in enumerate(ch):
        v = np.mean([state.ri_at(k, cen[None, :] + rho[:, None] * u[None, :]) for u in dirs], axis=0)
        ri[c] = (100.0 * np.asarray(v, float)).tolist()
    r_nodes = np.round(np.arange(0.0, 1.0 + 1e-9, 0.02), 6)
    R = PS.compute_response(state, vconf, r_nodes)
    gg, Hh = np.asarray(R["g"], float), np.asarray(R["H"], float)            # (colour, radius, direction, frequency), pixel aperture included
    # direction 0 of the response is the frequency ACROSS the radius (S); the frequency along the radius (T) is a quarter turn on
    kT, kS = int(Hh.shape[2] // 2), 0
    mtf = {}
    for f_lp in freqs_lp_mm:
        f = float(f_lp) * pitch_mm                                           # cycles per pixel
        if not 0.0 < f <= gg[-1]:
            continue
        box = abs(float(np.sinc(f)))
        ent = {}
        for k, c in enumerate(ch):
            for name, kd in (("T", kT), ("S", kS)):
                at_f = np.array([np.interp(f, gg, Hh[k, i, kd]) for i in range(len(r_nodes))])
                cam = np.interp(fields, r_nodes, at_f)
                ent["%s_%s" % (c, name)] = {"camera": cam.tolist(), "lens": (cam / box).tolist()}
        mtf["%g" % float(f_lp)] = ent
    return {"lens": str(getattr(state, "name", "")), "focal_length_mm": fx * pitch_mm, "pixel_pitch_um": float(state.pitch_um),
            "sensor_px": [W, H], "fields": fields, "field_angle_deg": angle.tolist(), "distortion_pct": dist.tolist(),
            "lateral_colour_px": lateral, "relative_illumination_pct": ri, "mtf": mtf,
            "note": "read from the learned lens description; MTF at the focus position the charts were shot at"}


def sheet_markdown(sheet, title="렌즈 성능표 (차트로 학습한 값)"):
    f = sheet["fields"]
    out = ["### %s" % title, "", "초점거리 %.4f mm, 화소 %.3g um, 센서 %d x %d" % (sheet["focal_length_mm"], sheet["pixel_pitch_um"], *sheet["sensor_px"]), "",
           "| 화면 위치 | 화각 (도) | 왜곡 (%) | RI (%) R / G / B |" + "".join(" MTF %s lp/mm T / S (G, 렌즈만) |" % k for k in sheet["mtf"]),
           "|---|---|---|---|" + "---|" * len(sheet["mtf"])]
    ri = sheet["relative_illumination_pct"]
    for i, r in enumerate(f):
        row = "| %.2f | %.1f | %+.2f | %s |" % (r, sheet["field_angle_deg"][i], sheet["distortion_pct"][i],
                                              " / ".join("%.1f" % ri[c][i] for c in ri))
        for k, ent in sheet["mtf"].items():
            gk = "G_T" if "G_T" in ent else sorted(ent)[0]
            row += " %.3f / %.3f |" % (ent[gk]["lens"][i], ent[gk.replace("_T", "_S")]["lens"][i])
        out.append(row)
    return "\n".join(out) + "\n"


def compare(state, design, freqs_lp_mm):
    """The learned lens description read at the image heights of the design sheet (the 'design' stage), side by side.
    Relative illumination is the same quantity on both sides.  Focal length (image height / tan of the field angle, for a very small
    angle) and distortion (against that focal length x tan) are nearly the same: the design sheet follows the chief ray of the primary
    wavelength, the learned description the centre of light of the green picture, which differ by a few tenths of a percent when the
    lens has coma or lateral colour.  The MTF differs more (design sheet: weighted over the wavelengths of the design file, at the
    image plane of the file; learned: green channel, at the focus position the charts were shot at): those columns show whether the
    lens was found, not an exact match."""
    pitch_mm = float(state.pitch_um) * 1e-3
    half = float(state.rho_max_px) * pitch_mm                                # half diagonal of the sensor [mm]
    rows = [f for f in (design or {}).get("fields", []) if f.get("image_height_mm") is not None and float(f["image_height_mm"]) <= 0.98 * half]
    if not rows:
        return None
    sh = learned_sheet(state, freqs_lp_mm, fields=[float(f["image_height_mm"]) / half for f in rows])
    ch = [c for c in ("G",) if c in sh["relative_illumination_pct"]] or list(sh["relative_illumination_pct"])[:1]
    out = {"lens": sh.get("lens", ""), "focal_length_image_plane_mm": {"design": (design.get("distortion_reference") or {}).get("focal_length_mm"),
                                                                    "learned": sh["focal_length_mm"]},
           "sensor_half_diagonal_mm": half, "frequencies_lp_mm": list(sh["mtf"]), "rows": []}
    for k, f in enumerate(rows):
        row = {"image_height_mm": float(f["image_height_mm"]), "field_deg": {"design": f.get("field_deg"), "learned": sh["field_angle_deg"][k]},
               "distortion_pct": {"design": f.get("distortion_pct"), "learned": sh["distortion_pct"][k]},
               "relative_illumination_pct": {"design": None if f.get("ri") is None else 100.0 * float(f["ri"]),
                                             "learned": sh["relative_illumination_pct"][ch[0]][k]}, "mtf": {}}
        for key, ent in sh["mtf"].items():
            d = (f.get("mtf") or {}).get(key)
            row["mtf"][key] = {"T": {"design": None if not d else d[0], "learned": ent["G_T"]["lens"][k]},
                               "S": {"design": None if not d else d[1], "learned": ent["G_S"]["lens"][k]}}
        out["rows"].append(row)
    return out


def compare_markdown(cmp, title="설계값과 차트로 학습한 값"):
    if not cmp:
        return ""
    v = lambda x, fmt: "-" if x is None else fmt % float(x)  # noqa: E731
    fl = cmp["focal_length_image_plane_mm"]
    out = ["### %s" % title, "",
           "초점거리 (상면 기준): 설계 %s mm, 학습 %s mm" % (v(fl["design"], "%.4f"), v(fl["learned"], "%.4f")), "",
           "| 상 높이 (mm) | 화각 (도) 설계 / 학습 | 왜곡 % 설계 / 학습 | RI % 설계 / 학습 |"
           + "".join(" MTF %s lp/mm T 설계 / 학습 | S 설계 / 학습 |" % k for k in cmp["frequencies_lp_mm"]),
           "|---|---|---|---|" + "---|---|" * len(cmp["frequencies_lp_mm"])]
    for r in cmp["rows"]:
        fd = r.get("field_deg") or {}
        line = "| %.3f | %s / %s | %s / %s | %s / %s |" % (r["image_height_mm"], v(fd.get("design"), "%.3f"), v(fd.get("learned"), "%.3f"),
                                                          v(r["distortion_pct"]["design"], "%+.2f"), v(r["distortion_pct"]["learned"], "%+.2f"),
                                                          v(r["relative_illumination_pct"]["design"], "%.1f"), v(r["relative_illumination_pct"]["learned"], "%.1f"))
        for k in cmp["frequencies_lp_mm"]:
            m = r["mtf"][k]
            line += " %s / %s | %s / %s |" % (v(m["T"]["design"], "%.3f"), v(m["T"]["learned"], "%.3f"), v(m["S"]["design"], "%.3f"), v(m["S"]["learned"], "%.3f"))
        out.append(line)
    f_d = fl.get("design")
    um = None if f_d is None else float(f_d) * 1000.0 * math.radians(0.01)       # image height of 0.01 degree at the centre
    out += ["", "- 화각은 그 상 높이에 닿는 빛의 화각입니다. 렌즈 지도가 맞는지 가장 바로 보는 값입니다"
                + ("" if um is None else " (이 렌즈에서 0.01 도 = 화면 가운데에서 상 높이 약 %.1f um, 바깥으로 갈수록 더 큼)" % um) + ". "
                "설계 쪽은 기준 파장의 주광선, 학습 쪽은 찍힌 영상 (초록) 의 빛 중심이라 조금 다른 것이 정상입니다 "
                "(이 프로그램이 만든 차트 영상에서는 대개 0.03 도 안쪽이고, 흐린 렌즈의 바깥 칸은 더 클 수 있습니다). "
                "0.1 도 넘게 다르면 먼저 볼 것: 설계 파일을 잘못 읽음, 학습이 덜 됨, 그 상 높이가 차트의 가장 바깥 점보다 바깥 (지도를 늘려 쓴 값), "
                "실제로 찍은 사진이면 차트 놓임이나 거리의 오차와 모듈의 기울기나 어긋남.",
            "- 초점거리와 왜곡은 아주 작은 화각에서의 기울기를 기준으로 잽니다. 화면 가운데 근처에서 빛 중심이 주광선보다 조금 바깥에 맺히는 렌즈에서는 "
                "학습한 초점거리가 그만큼 (예: 약 0.5 %) 크게 나오고, 화면 가운데 바로 옆을 빼면 왜곡 열이 거의 같은 만큼 낮게 나옵니다. 이때도 화각 열이 맞으면 렌즈 지도는 맞은 것입니다.",
            "- RI 는 두 쪽이 같은 양이지만 설계 쪽 계산 방식이 영상 계산과 조금 달라, 흐린 렌즈에서는 1 %p 안팎의 차이가 정상일 수 있습니다.",
            "- MTF 는 두 쪽의 정의가 조금 다릅니다 (설계: 파일의 파장 가중 합, 파일의 상면. 학습: 초록 채널, 차트를 찍은 초점 위치). 렌즈를 찾았는지 보는 값입니다.",
            "- T = 반지름 방향, S = 그에 수직."]
    return "\n".join(out) + "\n"
