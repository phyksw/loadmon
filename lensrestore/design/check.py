# -*- coding: utf-8 -*-
"""Design check: read a lens design file, print its performance sheet and compare it with the numbers of the
design program.

    python -m lensrestore.design.check LENS.zmx [--materials DIR] [--reference metrics.yaml]
                                               [--fields 0 0.3 0.5 0.7 0.9 1] [--freqs 50 100 200] [--out sheet.json]

The sheet is printed as plain tables with Korean labels.  With ``--reference`` every number of the reference file
is compared with the value computed here and gets a verdict line.  The format of the reference file and of all
other inputs is described in ``README.md`` next to this file.

Exit code: 0 = done (and every compared item agrees), 1 = at least one compared item differs, 2 = the file
could not be imported or analysed.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np
import yaml

from . import build_library, read_design
from ._finish import ReadOptions
from ._text import fnum, format_table, read_text_auto
from .metrics import (DEFAULT_FREQS, DEFAULT_REL_FIELDS, READING_LOST_NOTE, READING_OUTER_FIELD, SheetOptions,
                      compute_sheet, reading_check)
from .model import DesignError, LensDesign, RayTraceError, attach_notes, reading_hint
from .trace import OpticalModel

#: default tolerances of the comparison (``tolerances:`` in the reference file overrides single entries)
DEFAULT_TOLERANCES = {
    "efl_pct": 0.1,              # focal length, entrance pupil diameter [% of the value]
    "fno_pct": 0.5,              # F-numbers [%]
    "track_mm": 0.01,            # total track, lens track, back focal length [mm]
    "image_height_pct": 0.1,     # image height [%]
    "half_field_deg": 0.05,      # half field angle [deg]
    "distortion_pp": 0.1,        # distortion [percentage points]
    "ri_pp": 1.0,                # relative illumination [percentage points]
    "cra_deg": 0.2,              # chief-ray angle [deg]
    "lateral_colour_um": 0.2,    # lateral colour [um]
    "mtf": 0.02,                 # MTF [absolute]
}

_FIRST_ORDER_ROWS = [
    ("efl_mm", "초점거리 (EFL)", "mm"),
    ("fno_paraxial", "F수 (근축: EFL / 입사동공 지름)", ""),
    ("fno_paraxial_working", "F수 (근축, 이 물체 거리에서)", ""),
    ("fno_working", "유효 F수 (실제 가장자리 광선)", ""),
    ("epd_mm", "입사동공 지름", "mm"),
    ("ep_position_mm", "입사동공 위치 (첫 면에서)", "mm"),
    ("xp_diameter_mm", "출사동공 지름", "mm"),
    ("xp_position_from_image_mm", "출사동공 위치 (상면에서)", "mm"),
    ("stop_radius_mm", "조리개 반지름", "mm"),
    ("bfl_mm", "뒤초점거리 (BFL: 마지막 면 ~ 근축 초점)", "mm"),
    ("image_distance_mm", "마지막 면 ~ 상면", "mm"),
    ("defocus_from_paraxial_mm", "상면 위치 (근축 상점 기준)", "mm"),
    ("total_track_mm", "전체 길이 (첫 면 ~ 상면)", "mm"),
    ("lens_track_mm", "렌즈 길이 (첫 렌즈면 ~ 상면, TTL)", "mm"),
    ("image_height_mm", "최대 상 높이 (가장 큰 화각의 주광선)", "mm"),
    ("half_field_deg", "최대 반화각", "도"),
    ("object_height_mm", "최대 물체 높이", "mm"),
    ("magnification", "근축 배율", ""),
]


# ----------------------------------------------------------------------------------------------------------------
# printing
# ----------------------------------------------------------------------------------------------------------------
_READING_HEAD = {"ok": "크게 잘못 읽은 흔적이 없습니다.", "compare": "확인이 필요합니다.",
                 "suspect": "설계 파일을 잘못 읽었을 가능성이 큽니다.",
                 "unknown": "판단하지 못했습니다 (점 크기나 F수가 계산되지 않았습니다).",
                 "centre_only": "판단하지 못했습니다 (화면 중심 쪽 화각만 계산했습니다)."}


def format_reading_check(sheet: dict, records: str = "아래 [읽기 기록]") -> list[str]:
    """The reading check as text lines: does the lens, as it was read, behave like a finished design?
    (``metrics.reading_check``; a sheet that does not carry the check is judged here.)  ``records``: where the
    reader of these lines finds the reading record of the file."""
    rc = sheet.get("reading_check")
    if not isinstance(rc, dict) or "why" not in rc:
        rc = reading_check(sheet)
    level, why = rc["level"], list(rc["why"])
    centre_only = level == "unknown" and "centre_only" in why
    out = [f"[판독 점검] {_READING_HEAD['centre_only' if centre_only else level]}"]
    if level == "unknown" and not centre_only:
        return out

    def num(v) -> float:                                        # a saved sheet holds text for 'not a number'
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else math.nan

    def times(v) -> str:
        v = num(v)
        return f"{v:.1f}배" if v < 100.0 else f"{v:.0f}배"

    n_fields = int(rc["n_fields"])
    parts = [] if rc.get("ratio_centre") is None else [f"화면 중심 {times(rc['ratio_centre'])}"]
    parts += [f"화각 {n_fields}곳의 가운데값 {times(rc['ratio_median'])}",
              f"가장 큰 곳 {times(rc['ratio_worst'])} (상대 상높이 {num(rc.get('worst_rel')):.3f}"
              + (", 센서 밖의 화각" if rc.get("worst_on_sensor") is False else "") + ")"]
    out[0] += f" 점 크기 (RMS) 가 회절 한계 반지름 {num(rc['airy_radius_um']):.2f} um 의 " + ", ".join(parts) + " 입니다."
    if "marginal_ray" in why:
        out.append("  화면 중심의 가장자리 광선을 추적하지 못했습니다 (면을 만나지 못하거나 전반사됩니다).")
    if "fno_gap" in why:
        fg = rc.get("fno_gap") or {}
        out.append(f"  유효 F수 {num(fg.get('working')):.3f} (실제 가장자리 광선) 이 근축 F수 {num(fg.get('paraxial')):.3f} 과 "
                   f"{100.0 * abs(num(fg.get('gap'))):.0f} % 다릅니다. 입사동공 가장자리의 실제 광선으로 조리개 크기를 정한 렌즈에서는 "
                   "두 값이 1~2 % 안에서 같아야 합니다. 회절 한계 반지름은 근축 F수로 계산했습니다.")
    if "axial_beam" in why:
        out.append("  입사동공 가장자리로 들어오는 실제 광선이 조리개 면에서 고르게 퍼지지 않아, 조리개 크기를 근축 계산으로 정했습니다 "
                   "(광선의 높이는 [주의] 줄에 있습니다).")
    if "axial_rays" in why:
        out.append(f"  화면 중심으로 가는 광선의 약 {100.0 * num(rc.get('lost_on_axis')):.0f} % 를 추적하지 못했습니다 (면을 만나지 못하거나, "
                   "전반사되거나, 조리개 앞 면의 유효 반지름 밖으로 나갑니다).")
    if "fields_left_out" in why:
        n_out = int(rc.get("n_left_out", 0))
        out.append(f"  성능표의 화각 {n_fields + n_out}곳 가운데 {n_out}곳은 점 크기를 계산하지 못해 판단에서 뺐습니다 "
                   "(그 화각의 광선이 상면에 닿지 않습니다).")
    lost_off = num(rc.get("lost_off_axis"))
    if lost_off > READING_LOST_NOTE:
        out.append(f"  상대 상높이 {num(rc.get('lost_off_axis_rel')):.3f} 에서는 광선의 약 {100.0 * lost_off:.0f} % 를 추적하지 못해, "
                   "그 화각의 점 크기는 남은 광선만으로 잰 값입니다 (유효 반지름 밖을 지나는 광선이면 정상입니다).")
    out += _worst_field_lines(rc, num, times)
    n = int(rc.get("unverified_readings", 0))
    names = [f"{k} {c}건" for k, c in rc.get("unverified_keywords", []) if k and k != "?"][:6]
    where = (f"이 파일에서 뜻을 확인하지 못하고 읽은 항목 {n}건" + (f" ({', '.join(names)}) 은" if names else "은")
             + f" {records} 의 '확인 안 된 키워드' 줄에 있습니다."
             if n else "이 파일에는 뜻을 확인하지 못하고 읽은 항목이 없습니다.")
    values = "설계 프로그램이 계산한 값 (초점거리, F수, 상 높이, MTF)"
    if centre_only:
        out.append("  계산한 화각에는 크게 잘못 읽은 흔적이 없지만, 정규화 반지름을 다르게 읽은 경우는 주변 화각에서만 드러납니다. "
                   f"상대 상높이 {READING_OUTER_FIELD:g} 바깥의 화각을 넣어 다시 계산해 주세요.")
    elif level == "ok":
        out.append("  설계가 끝난 렌즈는 파일을 맞게 읽어야만 선명하게 계산된다는 점을 이용한 참고 판단입니다 (비구면 계수의 번호나 "
                   "코닉 상수를 다르게 읽으면 점 크기가 수십 배가 되거나 광선추적이 멈춥니다).")
        out.append("  굴절률의 작은 차이나 면 하나의 작은 차이 (정규화 반지름 2 %, 가장 높은 차수의 계수) 는 이 점검으로 가려지지 "
                   f"않습니다. {values} 과 견주면 확실합니다.")
    elif level == "compare":
        if "median" in why:
            out.append("  원래 흐린 설계일 수도 있고, 설계 파일의 일부 (비구면 계수의 번호, 정규화 반지름, 재질) 를 설계 프로그램과 "
                       f"다르게 읽었을 수도 있습니다. {values} 과 견줘 주세요.")
        elif "worst_field" in why:
            out.append("  화각 대부분은 선명한데 한두 곳이 크게 흐립니다. 원래 그 화각이 약한 설계일 수도 있고, 그 화각의 광선이 "
                       "지나는 면의 가장자리 (정규화 반지름, 높은 차수의 계수) 를 설계 프로그램과 다르게 읽었을 수도 있습니다. "
                       f"{values} 과 견줘 주세요.")
        elif "marginal_ray" in why or "axial_rays" in why:
            out.append("  화면 중심의 광선을 추적하지 못하는 것은 설계 파일의 일부를 설계 프로그램과 다르게 읽었을 때 생깁니다 "
                       f"(조리개 앞 면의 유효 반지름이 화면 중심으로 가는 광선 다발보다 작게 적힌 설계에서도 생깁니다). {values} 과 견줘 주세요.")
        elif "fno_gap" in why or "axial_beam" in why:
            out.append("  화면 중심의 가장자리 광선이 설계대로 지나가지 않는 것은 설계 파일의 일부 (비구면 계수, 정규화 반지름, 광선 다발의 "
                       f"크기) 를 설계 프로그램과 다르게 읽었을 때 생깁니다. {values} 과 견줘 주세요.")
        else:                                                   # nothing but fields left out
            out.append("  점 크기를 계산한 화각은 선명합니다. 빠진 화각은 파일의 화각이 렌즈가 닿는 범위를 넘었거나, 설계 파일의 "
                       f"일부를 설계 프로그램과 다르게 읽은 것일 수 있습니다. 성능표의 그 줄을 보고 {values} 과 견줘 주세요.")
        out.append("  " + where)
    else:
        out.append("  설계가 끝난 카메라 렌즈에서는 나오기 어려운 값입니다 (크기가 큰 렌즈나 설계 중인 렌즈라면 나올 수 있습니다). "
                   f"잘못 읽은 것이라면 이 렌즈로 만드는 영상과 학습 결과는 믿을 수 없습니다. {values} 과 견줘 주세요.")
        out.append("  " + where + " '주의' 줄과 재질, 길이 단위도 함께 봐 주세요.")
    return out


def _worst_field_lines(rc: dict, num, times) -> list[str]:
    """The blurred field looked at closer (only when one field is far above the others): do its rays cross a
    surface beyond the radius inside which that surface is the designed one, how large is the spot without them,
    and what stops rays in the lens as it was read."""
    wb = rc.get("worst_beyond")
    if "worst_field" not in rc.get("why", []) or not isinstance(wb, dict):
        return []
    body = []
    rel = num(rc.get("worst_rel"))
    share, inside = num(wb.get("share")), num(wb.get("ratio_inside"))
    rl = rc.get("ray_limits") if isinstance(rc.get("ray_limits"), dict) else {}
    # rays 'beyond the designed radius' can only be told on aspheres whose radius the file gives
    n_asph, n_known = rl.get("aspheres"), rl.get("aspheres_with_radius")
    counted = all(isinstance(v, int) and not isinstance(v, bool) for v in (n_asph, n_known))
    missing = (f"비구면 {n_asph}곳 가운데 {n_asph - n_known}곳은 파일에 설계 반지름 (정규화 반지름이나 유효 반지름) 이 없어, "
               "광선이 그 면의 설계 범위 밖을 지나는지는 판단하지 못했습니다.") if counted and n_known < n_asph else ""
    if int(wb.get("rays_beyond", 0)) > 0:
        names = ", ".join(f"{s.get('label')} (반지름의 {num(s.get('max_ratio')):.2f}배까지, 광선 {int(s.get('rays', 0))}개)"
                          for s in wb.get("surfaces", []))
        body.append(f"점을 만드는 광선 가운데 빛의 양으로 약 {100.0 * share:.0f} % 가 면의 설계 반지름 (정규화 반지름이나 "
                    f"파일의 유효 반지름) 밖을 지납니다: {names}. 광선은 가장 멀리 벗어난 면 한 곳에만 셉니다.")
        if math.isfinite(inside):
            body.append(f"설계 반지름 안으로만 지난 광선으로 잰 점 크기는 {times(inside)} 입니다 (모든 광선으로는 "
                        f"{times(rc.get('ratio_worst'))}). 크게 줄었다면 설계 프로그램이 막는 광선 (화각별 비네팅 계수, 면의 유효 "
                        "반지름) 이 섞여서 흐린 것일 수 있습니다. 정규화 반지름을 작게 읽었거나, 가장자리 쪽 계수를 다르게 읽었거나, "
                        "설계가 그 반지름 밖까지 쓰는 경우에도 같은 값이 나옵니다 (바깥 광선을 빼면 점은 어느 렌즈에서나 조금 작아집니다).")
        else:
            body.append("설계 반지름 안으로만 지난 광선은 없습니다.")
        if missing:
            body.append(missing)
    elif missing:
        body.append(missing + (f" 반지름이 있는 {n_known}곳에서는 광선이 모두 그 안을 지납니다." if n_known > 0 else ""))
    elif counted and n_asph > 0:                            # every asphere has a radius of the file
        body.append("점을 만드는 광선은 모두 면의 설계 반지름 (정규화 반지름이나 파일의 유효 반지름) 안을 지납니다. "
                    "설계 반지름 밖의 광선 때문에 흐린 것이 아닙니다.")
    rx, ry = num(wb.get("ratio_x")), num(wb.get("ratio_y"))
    if math.isfinite(rx) and math.isfinite(ry):
        body.append(f"그 화각의 점 크기를 방향으로 나누면 화각 방향 {times(ry)}, 그에 수직인 방향 {times(rx)} 입니다.")
    if rl:
        vig = {"converted": f"비네팅 계수를 유효 반지름으로 바꿨습니다 (새로 정한 면 {int(rl.get('apertures_from_vignetting', 0))}곳)",
               "kept": "비네팅 계수를 그대로 씁니다", "none": "파일에 비네팅 계수가 없습니다",
               "entrance_pupil": "비네팅 계수를 설계 프로그램처럼 입사동공에서 씁니다 (화각마다 주광선 둘레)"
               }.get(rl.get("vignetting"), "")
        dummy = int(rl.get("dummy_apertures", 0))
        body.append(f"이 렌즈에서 광선을 막는 것 (조리개 말고): {vig}. 광선을 막는 유효 반지름이 있는 면은 조리개 면을 뺀 렌즈 면 "
                    f"{int(rl.get('surfaces', 0))}곳 가운데 {int(rl.get('apertures', 0))}곳입니다"
                    + (f" (그 밖에 공기 중의 더미 면 {dummy}곳에도 있습니다)." if dummy else "."))
    if not body:
        return []
    return [f"  가장 흐린 화각 (상대 상높이 {rel:.3f}) 을 자세히 보면: " + body[0]] + ["  " + b for b in body[1:]]


def format_sheet(sheet: dict, after_check: Sequence[str] = ()) -> list[str]:
    """The sheet as plain text lines (Korean).  ``after_check``: lines that follow the reading check at the head of the
    sheet (the summary of the comparison with the design program's values)."""
    out: list[str] = []
    src = sheet.get("source", {})
    out.append(f"렌즈 이름: {sheet.get('name', '')}")
    if src.get("file"):
        out.append(f"설계 파일: {src['file']} (형식 {src.get('format', '')})")
    wl = sheet["wavelengths_um"]
    ww = sheet["wavelength_weights"]
    prim = sheet["primary_um"]
    out.append("파장 [um] (가중치): " + ", ".join(f"{w:g}{'*' if w == prim else ''} ({g:g})" for w, g in zip(wl, ww))
               + "   * = 기준 파장")
    out.append("")
    out += format_reading_check(sheet)
    if after_check:
        out += [""] + list(after_check)
    fo = sheet["first_order"]
    out.append("")
    out.append("[기본 값]")
    rows = []
    for key, label, unit in _FIRST_ORDER_ROWS:
        if key not in fo:
            continue
        if key == "magnification" and fo.get("object_distance_mm", math.inf) == math.inf:
            continue
        if key == "fno_paraxial_working" and abs(fo[key] - fo.get("fno_paraxial", math.nan)) < 1e-9:
            continue
        rows.append([label, fnum(fo[key], 5), unit])
    od = fo.get("object_distance_mm", math.inf)
    rows.append(["물체 거리 (물체 ~ 첫 면)", "무한대" if math.isinf(od) else fnum(od, 4), "" if math.isinf(od) else "mm"])
    rows.append(["조리개 면 / 첫 렌즈면 (0부터 센 순서)", f"{fo.get('stop_surface')} / {fo.get('first_lens_surface')}", ""])
    out += format_table(["항목", "값", "단위"], rows, right=[False, True, False])
    how = fo.get("stop_sized_by")
    if how == "real marginal ray":
        out.append("조리개 반지름: 입사동공 가장자리로 들어온 축 위의 실제 광선이 조리개 면에서 닿는 높이로 정했습니다 "
                   f"(근축 계산으로는 {fnum(fo.get('stop_radius_paraxial_mm'), 5)} mm). 근축 F수와 동공 지름은 파일이 준 "
                   "광선 다발 (입사동공 지름이나 F수) 그대로이고, 유효 F수는 이 조리개의 실제 가장자리 광선으로 잰 값입니다.")
    elif how == "file":
        out.append("조리개 반지름: 설계 파일의 조리개 면 반지름을 그대로 썼습니다.")
    elif how == "file aperture":
        out.append("광선 다발: 설계 프로그램처럼 화각마다 입사동공 (지름 "
                   f"{fnum(fo.get('epd_mm'), 5)} mm) 을 주광선 둘레에 놓고 비네팅 계수로 줄였습니다 (조리개를 겨누지 않음). "
                   f"조리개 면은 파일의 반지름 {fnum(fo.get('stop_radius_mm'), 5)} mm 밖으로 가는 광선을 막습니다 "
                   f"(근축 계산의 조리개 반지름 {fnum(fo.get('stop_radius_paraxial_mm'), 5)} mm).")
    elif how == "entrance pupil":
        out.append("광선 다발: 설계 프로그램처럼 화각마다 입사동공 (지름 "
                   f"{fnum(fo.get('epd_mm'), 5)} mm) 을 주광선 둘레에 놓고 비네팅 계수로 줄였습니다 (조리개를 겨누지 않음). "
                   "설계 파일의 조리개 면에 반지름이 없어 조리개 면은 광선을 막지 않습니다.")
    in_file, used = fo.get("stop_radius_file_mm"), fo.get("stop_radius_mm")
    if isinstance(in_file, (int, float)) and isinstance(used, (int, float)) and used > 0:
        off = 100.0 * (in_file / used - 1.0)
        if abs(off) < 0.1:                                # the two agree: one short line that says so
            out.append(f"설계 파일의 조리개 면에 적힌 반지름 {fnum(in_file, 5)} mm 는 이 프로그램이 정한 조리개 반지름과 같습니다 "
                       f"(차이 {off:+.2f} %).")
        else:
            out.append(f"설계 파일의 조리개 면에는 반지름 {fnum(in_file, 5)} mm 가 적혀 있습니다 (이 프로그램이 정한 값보다 "
                       f"{off:+.2f} %). 파일에 입사동공 지름이나 F수가 함께 있으면 이 프로그램은 그쪽으로 조리개 "
                       "크기를 정하고 이 값은 쓰지 않습니다. 차이가 크면 설계 프로그램의 조리개 반지름과 견줘 주세요.")
    # ---- table versus field
    frows = sheet["fields"]
    infinite = any("field_deg" in r for r in frows)
    out.append("")
    out.append("[화각별 값]  상대 상높이 = 실제 주광선 상 높이 / 최대 상 높이")
    head = ["상대 상높이", "화각 (도)" if infinite else "물체 높이 (mm)", "상 높이 (mm)", "왜곡 (%)", "주변 광량비 (RI)",
            "RI 확인: 광선 묶음", "RI 확인: 물체 쪽", "주광선 각도 (CRA, 도)", "배율 색수차 (um)", "점 크기 RMS (um)"]
    trows = []
    for r in frows:
        if "error" in r:
            trows.append(["-", "-", "-", r["error"]] + [""] * 6)
            continue
        trows.append([fnum(r["rel"], 3), fnum(r.get("field_deg", r.get("object_height_mm")), 3), fnum(r["image_height_mm"], 4),
                      fnum(r["distortion_pct"], 3), fnum(r["ri"], 4), fnum(r.get("ri_forward_bundle"), 4),
                      fnum(r.get("ri_object_side"), 4), fnum(r["cra_deg"], 2), fnum(r["lateral_colour_um"], 3),
                      fnum(r["rms_spot_um"], 2)])
    out += format_table(head, trows, right=[True] * len(head))
    half = sheet.get("sensor_half_diagonal_mm")
    if isinstance(half, (int, float)):
        outside = [r for r in frows if r.get("on_sensor") is False]
        if outside:
            out.append(f"센서 밖: 상대 상높이 {', '.join(fnum(r['rel'], 3) for r in outside)} (상 높이 "
                       f"{', '.join(fnum(r['image_height_mm'], 4) for r in outside)} mm) 는 센서 모서리 ({fnum(half, 4)} mm) 밖입니다. "
                       "설계 파일에 있는 화각이라 같은 방법으로 계산했지만 영상에는 쓰이지 않습니다.")
        else:
            out.append(f"모든 화각이 센서 모서리 ({fnum(half, 4)} mm) 안입니다.")
    ref = sheet["distortion_reference"]
    what = ("이 상면에서 아주 작은 화각의 주광선이 만드는 상 높이 / tan(화각)" if ref["kind"] == "image_plane"
            else "근축 초점거리 (EFL)" if infinite else "근축 배율")
    out.append(f"왜곡 기준: f x tan(화각) 대비, f = {ref['focal_length_mm']:.5f} mm ({what}). "
               f"EFL = {fo['efl_mm']:.5f} mm.")
    out.append("주변 광량비: 상점에서 거꾸로 추적해 본 동공의 투영 입체각 (축 위 값 = 1). 확인 값 둘은 같은 양을 다른 "
               "방법으로 구한 것입니다 (광선 묶음의 방향 면적 / 물체 쪽 에너지 보존).")
    spread = [abs(r["ri"] - r.get("ri_forward_bundle", r["ri"])) for r in frows if "ri" in r]
    if spread and max(spread) > 0.01:
        out.append(f"[주의] 주변 광량비가 계산 방법에 따라 최대 {100 * max(spread):.1f} %p 다릅니다. 동공 가장자리 수차가 크거나 "
                   f"화각 끝 바로 밖에서 광선이 끊기는 설계에서 생깁니다. 설계 프로그램 값과 비교할 때 유의하세요.")
    lost = [(r["rel"], r["rays"]) for r in frows if "rays" in r and (r["rays"]["not_found"] or r["rays"]["blocked_untraceable"])]
    for rel, ry in lost:
        out.append(f"[광선] 상대 상높이 {rel:.3f}: 찾지 못한 광선 {ry['not_found']}개, 면을 지나지 못해 막힌 것으로 본 광선 "
                   f"{ry['blocked_untraceable']}개 (조리개 안의 격자 칸 기준, 모든 파장 합).")
    # ---- MTF
    if any("mtf" in r for r in frows):
        freqs = sheet["settings"]["freqs_lpmm"]
        out.append("")
        out.append("[회절 MTF]  파장 가중 합. T = 화각 방향 (접선), S = 그에 수직 (구결).  동공 격자 "
                   f"{sheet['settings']['n_pupil']}칸, 방법 {sheet['settings']['mtf_method']}")
        head = ["상대 상높이"] + [f"{f:g} lp/mm {a}" for f in freqs for a in ("T", "S")]
        trows = []
        for r in frows:
            if "mtf" not in r:
                continue
            row = [fnum(r["rel"], 3)]
            for f in freqs:
                t, s = r["mtf"][f"{f:g}"]
                row += [fnum(t, 3), fnum(s, 3)]
            trows.append(row)
        out += format_table(head, trows, right=[True] * len(head))
        more = sorted({r["pupil_cells"] for r in frows if r.get("pupil_cells", 0) > sheet["settings"]["n_pupil"]})
        if more:
            out.append(f"점 크기가 커서 동공 격자를 늘려 계산한 화각이 있습니다 (격자 {', '.join(map(str, more))}칸).")
        bad = [r["rel"] for r in frows if r.get("mtf_reliable") is False]
        if bad:
            out.append("[주의] 점 크기가 너무 커서 MTF 값을 믿기 어려운 화각: 상대 상높이 "
                       + ", ".join(f"{b:.3f}" for b in bad) + " (동공 격자 상한을 넘음).")
        if any("through_focus" in r for r in frows):
            out.append("")
            out.append("[초점 이동별 MTF]  상면을 축 방향으로 옮긴 값 (+ = 렌즈에서 멀어지는 쪽)")
            head = ["상대 상높이", "이동 (um)"] + [f"{f:g} lp/mm {a}" for f in freqs for a in ("T", "S")] + ["점 크기 RMS (um)"]
            trows = []
            for r in frows:
                for tf in r.get("through_focus", []):
                    row = [fnum(r["rel"], 3), fnum(1e3 * tf["dz_mm"], 1)]
                    for f in freqs:
                        t, s = tf["mtf"][f"{f:g}"]
                        row += [fnum(t, 3), fnum(s, 3)]
                    row.append(fnum(tf["rms_spot_um"], 2))
                    trows.append(row)
            out += format_table(head, trows, right=[True] * len(head))
    return out


def format_notes(design: LensDesign) -> list[str]:
    lines = design.notes.lines()
    return ["", "[읽기 기록]"] + (lines if lines else ["(특별한 사항 없음)"])


# ----------------------------------------------------------------------------------------------------------------
# reference comparison
# ----------------------------------------------------------------------------------------------------------------
#: names a reference file may hold (top level, and in every entry of ``fields``); anything else is refused, so that a misspelled
#: name is not skipped without a word
REFERENCE_KEYS = ("program", "efl_mm", "fno", "working_fno", "epd_mm", "total_track_mm", "lens_track_mm", "bfl_mm", "image_distance_mm",
                  "image_height_mm", "half_field_deg", "distortion_reference", "fields", "tolerances")
FIELD_KEYS = ("rel", "angle_deg", "object_height_mm", "image_height_mm", "distortion_pct", "ri", "ri_pct", "cra_deg", "lateral_colour_um", "mtf")


def _ref_number(where: str, v: Any) -> float:
    """a number of the reference file; text that reads as a number (5e-2, a quoted number, a JSON key) counts as one"""
    x = None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        x = float(v)
    elif isinstance(v, str):
        try:
            x = float(v.strip())
        except ValueError:
            x = None
    if x is None or not math.isfinite(x):
        raise DesignError(f"기준 값 파일의 {where} 값 {v!r} 을 숫자로 읽지 못했습니다. 단위 없이 숫자만 씁니다 (단위는 항목 이름이 정함).")
    return x


def _drop_empty(d: dict) -> dict:
    """an empty value counts as not given"""
    for k in [k for k, v in d.items() if v is None]:
        del d[k]
    return d


def check_reference(doc: dict) -> dict:
    """Refuse a reference file with an unknown name, a value that is not a number or a distortion reference that does not exist.
    Empty values count as not given."""
    _drop_empty(doc)
    bad = [str(k) for k in doc if k not in REFERENCE_KEYS]
    if bad:
        raise DesignError(f"기준 값 파일 (설계 프로그램 값) 에 모르는 이름이 있습니다: {', '.join(bad)}. 쓸 수 있는 이름: {', '.join(REFERENCE_KEYS)}")
    if "program" in doc:
        doc["program"] = str(doc["program"])               # free text (YAML may read it as a date or another type)
    for k in REFERENCE_KEYS:
        if k not in ("program", "distortion_reference", "fields", "tolerances") and doc.get(k) is not None:
            _ref_number(k, doc[k])
    if str(doc.get("distortion_reference", "image_plane")) not in ("image_plane", "efl"):
        raise DesignError("기준 값 파일의 distortion_reference 는 image_plane 또는 efl 만 됩니다.")
    fields = doc.get("fields") or []
    if not isinstance(fields, list):
        raise DesignError("기준 값 파일의 fields 는 줄마다 '- rel: 0.5' 처럼 '-' 로 시작하는 목록입니다.")
    for i, e in enumerate(fields, 1):
        if not isinstance(e, dict):
            raise DesignError(f"기준 값 파일 fields 의 {i}번째 항목이 '이름: 값' 묶음이 아닙니다.")
        _drop_empty(e)
        bad = [str(k) for k in e if k not in FIELD_KEYS]
        if bad:
            raise DesignError(f"기준 값 파일 fields 의 {i}번째 항목에 모르는 이름이 있습니다: {', '.join(bad)}. 쓸 수 있는 이름: {', '.join(FIELD_KEYS)}")
        for k in FIELD_KEYS:
            if k in e and k != "mtf":
                _ref_number(f"fields {i}번째의 {k}", e[k])
        mtf = e.get("mtf") or {}
        if not isinstance(mtf, dict):
            raise DesignError(f"기준 값 파일 fields {i}번째의 mtf 는 '주파수: [T, S]' 꼴의 묶음입니다.")
        _drop_empty(mtf)
        for f, v in mtf.items():
            _ref_number(f"fields {i}번째 mtf 의 주파수", f)
            if isinstance(v, dict):
                odd = [str(k) for k in v if k not in ("t", "s", "T", "S", "tan", "sag")]
                if odd:
                    raise DesignError(f"기준 값 파일 fields {i}번째 mtf {f} lp/mm 에 모르는 이름이 있습니다: {', '.join(odd)} (t 와 s 만 씀)")
                vals = list(v.values())
            elif isinstance(v, (list, tuple)) and len(v) == 2:
                vals = list(v)
            else:
                raise DesignError(f"기준 값 파일 fields {i}번째 mtf {f} lp/mm 는 [T, S] 또는 {{t: , s: }} 꼴입니다.")
            for x in vals:
                if x is not None:
                    _ref_number(f"fields {i}번째 mtf {f} lp/mm", x)
        if _has_values(e) and not any(k in e for k in _FIELD_PLACES):
            raise DesignError(f"기준 값 파일 fields 의 {i}번째 항목에 값은 있지만 화각 위치 (rel, angle_deg, object_height_mm, "
                              "image_height_mm 가운데 하나) 가 없습니다.")
    tol = doc.get("tolerances") or {}
    if not isinstance(tol, dict):
        raise DesignError("기준 값 파일의 tolerances 는 '이름: 값' 묶음입니다.")
    _drop_empty(tol)
    for k, v in tol.items():
        if str(k) not in DEFAULT_TOLERANCES:
            raise DesignError(f"기준 값 파일의 tolerances 에 모르는 이름이 있습니다: {k} (쓸 수 있는 이름: {', '.join(DEFAULT_TOLERANCES)})")
        _ref_number(f"tolerances 의 {k}", v)
    return doc


def _parse_reference(text: str, is_json: bool) -> Any:
    """The document of a reference file: JSON for a .json file (tabs allowed), YAML otherwise and for JSON that the JSON
    reader refuses (e.g. with comments)."""
    json_error = None
    if is_json and text.strip():
        try:
            return json.loads(text)
        except ValueError as e:
            json_error = e
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as e:
        if json_error is not None:
            line = getattr(json_error, "lineno", None)
            where = f" ({line}번째 줄 근처)" if line else ""
            raise DesignError(f"기준 값 파일 (JSON) 의 형식을 읽지 못했습니다{where}: 괄호, 쉼표, 따옴표를 확인하십시오.") from None
        mark = getattr(e, "problem_mark", None)
        where = f" ({mark.line + 1}번째 줄 근처)" if mark is not None else ""
        raise DesignError(f"기준 값 파일의 형식을 읽지 못했습니다{where}: 들여쓰기와 ':' 뒤의 빈칸을 확인하십시오.") from None


def load_reference(path: str | Path) -> dict:
    """Read a reference file (YAML or JSON) with the design program's own numbers, and check its names and values.
    An empty file (or one with comments only) holds no values."""
    text, enc = read_text_auto(path)                       # UTF-8, UTF-16 or the code page a Windows editor saved
    if enc.startswith("ansi"):                             # a Korean Windows editor saves its code page (cp949), not Latin-1
        try:
            text = Path(path).read_bytes().decode("cp949")
        except UnicodeDecodeError:
            pass
    doc = _parse_reference(text, Path(path).suffix.lower() == ".json")
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise DesignError("기준 값 파일을 읽지 못했습니다: 맨 위가 '이름: 값' 형식이어야 합니다.")
    return check_reference(doc)


def _where(e: dict) -> str:
    """where a field entry of the reference file is, as written there (e.g. 'rel 0.95')"""
    for k in _FIELD_PLACES:
        if k in e:
            try:
                return f"{k} {float(e[k]):g}"
            except (TypeError, ValueError):
                return f"{k} {e[k]}"
    return "위치를 적지 않음"


def _reference_field(model: OpticalModel, e: dict, hmax: float) -> float:
    """Internal field value of a field entry of the reference file (not a number when no chief ray reaches it)."""
    if "rel" in e:
        rel = float(e["rel"])
        return model.max_field() if abs(rel - 1.0) < 1e-12 else float(model.field_for_height([rel * hmax])[0])
    if "angle_deg" in e:
        if not model.infinite:
            raise DesignError("angle_deg 는 물체가 무한대인 설계에서만 쓸 수 있습니다 (이 설계는 물체가 유한 거리입니다).")
        return math.radians(float(e["angle_deg"]))
    if "object_height_mm" in e:
        if model.infinite:
            raise DesignError("object_height_mm 는 물체가 유한 거리인 설계에서만 쓸 수 있습니다 (이 설계는 물체가 무한대입니다).")
        return abs(float(e["object_height_mm"]))
    if "image_height_mm" in e:
        return float(model.field_for_height([abs(float(e["image_height_mm"]))])[0])
    raise DesignError("fields 항목마다 rel, angle_deg, object_height_mm, image_height_mm 가운데 하나가 있어야 합니다.")


def _field_rows(design: LensDesign, model: OpticalModel, fvs: Sequence[float], opt: dict) -> list[dict]:
    """Sheet rows of the reference fields.  When the trace of one of them stops, every field is traced on its own, so
    that only the rows that cannot be traced are lost (as rows with an 'error')."""
    try:
        return compute_sheet(design, SheetOptions(field_values=list(fvs), **opt), model)["fields"]
    except DesignError:
        pass
    rows = []
    for fv in fvs:
        try:
            rows.append(compute_sheet(design, SheetOptions(field_values=[fv], **opt), model)["fields"][0])
        except DesignError as e:
            rows.append({"error": str(e)})
    return rows


#: where a field entry of the reference file is (one of these)
_FIELD_PLACES = ("rel", "angle_deg", "object_height_mm", "image_height_mm")
#: values of a field entry that are compared (rel, angle_deg and image_height_mm also say where the field is)
_FIELD_VALUES = ("distortion_pct", "ri", "ri_pct", "cra_deg", "lateral_colour_um")


def _mtf_given(mtf: Any) -> bool:
    """does the mtf of a field entry hold a number (not only frequencies whose T and S are left empty)?"""
    if not isinstance(mtf, dict):
        return bool(mtf)
    for v in mtf.values():
        vals = list(v.values()) if isinstance(v, dict) else (list(v) if isinstance(v, (list, tuple)) else [v])
        if any(x is not None for x in vals):
            return True
    return False


def _has_values(e: dict) -> bool:
    """does a field entry of the reference file hold anything to compare (not only where the field is)?"""
    located = [k for k in _FIELD_PLACES if k in e]
    return (any(e.get(k) is not None for k in _FIELD_VALUES) or _mtf_given(e.get("mtf"))
            or ("image_height_mm" in e and len(located) > 1) or ("angle_deg" in e and "rel" in e))


def _mtf_pairs(v: Any) -> tuple[Optional[float], Optional[float]]:
    if isinstance(v, dict):
        t = v.get("t", v.get("T", v.get("tan")))
        s = v.get("s", v.get("S", v.get("sag")))
        return (None if t is None else float(t)), (None if s is None else float(s))
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        return (None if v[0] is None else float(v[0])), (None if v[1] is None else float(v[1]))
    raise DesignError("기준 값 파일의 mtf 값은 [T, S] 또는 {t: , s: } 형식이어야 합니다.")


def compare(design: LensDesign, reference: dict, n_pupil: int = 64, mtf_method: str = "direct",
            model: Optional[OpticalModel] = None, n_pupil_max: int = 128) -> dict:
    """Compare the design with reference numbers.  Returns ``{"items": [...], "not_compared": [...], "all_ok": bool,
    "tolerances"}``; every item: name (Korean), reference, computed, difference, tolerance, unit, ok.  A field row that
    cannot be placed or traced (e.g. beyond the reach of the lens as it was read) is named in ``not_compared`` and the
    rest is compared all the same."""
    tol = dict(DEFAULT_TOLERANCES)
    for k, v in (reference.get("tolerances") or {}).items():
        if k not in tol:
            raise DesignError(f"기준 값 파일의 tolerances 에 모르는 이름이 있습니다: {k} (쓸 수 있는 이름: {', '.join(tol)})")
        tol[k] = float(v)
    model = model or OpticalModel(design)
    entries = [(n, e) for n, e in enumerate(reference.get("fields") or [], 1) if _has_values(e)]   # a blank row is not traced
    freqs = sorted({float(f) for _, e in entries for f in (e.get("mtf") or {})})
    kind = str(reference.get("distortion_reference", "image_plane"))
    base = compute_sheet(design, SheetOptions(rel_fields=(0.0,), freqs=freqs or DEFAULT_FREQS, n_pupil=n_pupil,
                                              n_pupil_max=n_pupil_max, with_mtf=False, distortion_reference=kind), model)
    fo = base["first_order"]
    items: list[dict] = []
    not_compared: list[str] = []

    def add(name: str, ref: float, got: float, tolerance: float, unit: str, relative: bool = False) -> None:
        diff = got - ref
        shown = 100.0 * diff / ref if (relative and ref != 0) else diff
        ok = math.isfinite(shown) and abs(shown) <= tolerance
        items.append({"name": name, "reference": float(ref), "computed": float(got), "difference": float(shown),
                      "difference_unit": "%" if relative else unit, "tolerance": float(tolerance), "unit": unit,
                      "ok": bool(ok)})

    scalar = [("efl_mm", "efl_mm", "초점거리 (EFL)", "efl_pct", "mm", True),
              ("epd_mm", "epd_mm", "입사동공 지름", "efl_pct", "mm", True),
              ("fno", "fno_paraxial", "F수 (근축)", "fno_pct", "", True),
              ("working_fno", "fno_working", "유효 F수", "fno_pct", "", True),
              ("total_track_mm", "total_track_mm", "전체 길이 (첫 면 ~ 상면)", "track_mm", "mm", False),
              ("lens_track_mm", "lens_track_mm", "렌즈 길이 (첫 렌즈면 ~ 상면, TTL)", "track_mm", "mm", False),
              ("bfl_mm", "bfl_mm", "뒤초점거리 (BFL)", "track_mm", "mm", False),
              ("image_distance_mm", "image_distance_mm", "마지막 면 ~ 상면", "track_mm", "mm", False),
              ("image_height_mm", "image_height_mm", "최대 상 높이", "image_height_pct", "mm", True),
              ("half_field_deg", "half_field_deg", "최대 반화각", "half_field_deg", "도", False)]
    for rkey, skey, label, tkey, unit, rel in scalar:
        if reference.get(rkey) is not None:
            add(label, float(reference[rkey]), fo[skey], tol[tkey], unit, rel)
    placed = []                                            # (row of the file, entry, internal field value)
    for n, e in entries:
        try:
            placed.append((n, e, _reference_field(model, e, base["max_image_height_mm"])))
        except DesignError as ex:
            not_compared.append(f"fields {n}번째 줄 ({_where(e)}): {ex}")
    opt = dict(freqs=freqs or DEFAULT_FREQS, n_pupil=n_pupil, n_pupil_max=n_pupil_max, with_mtf=bool(freqs),
               mtf_method=mtf_method, distortion_reference=kind)
    rows = _field_rows(design, model, [fv for _, _, fv in placed], opt) if placed else []
    for (n, e, _), row in zip(placed, rows):
        if "error" in row:
            not_compared.append(f"fields {n}번째 줄 ({_where(e)}): {row['error']}")
            continue
        tag = f"상대 상높이 {row['rel']:.3f}"
        if "distortion_pct" in e:
            add(f"왜곡 (%) @ {tag}", float(e["distortion_pct"]), row["distortion_pct"], tol["distortion_pp"], "%p")
        ri = e.get("ri")
        if ri is None and e.get("ri_pct") is not None:
            ri = float(e["ri_pct"]) / 100.0
        if ri is not None:
            ri = float(ri) / 100.0 if float(ri) > 1.5 else float(ri)
            add(f"주변 광량비 (RI, %) @ {tag}", 100.0 * ri, 100.0 * row["ri"], tol["ri_pp"], "%p")
            # the relative illumination has three computations here (see metrics.py); a design program uses
            # one of them, so the item also agrees when one of the two other values is within the tolerance
            alt = {"광선 묶음 방법": row.get("ri_forward_bundle"), "물체 쪽 에너지 방법": row.get("ri_object_side")}
            items[-1]["alternatives_pct"] = {k: 100.0 * v for k, v in alt.items() if v is not None}
            if not items[-1]["ok"]:
                for k, v in items[-1]["alternatives_pct"].items():
                    if abs(v - 100.0 * ri) <= tol["ri_pp"]:
                        items[-1].update(ok=True, matched_by=k, computed=float(v), difference=float(v - 100.0 * ri))
                        break
        if "cra_deg" in e:
            add(f"주광선 각도 (CRA) @ {tag}", float(e["cra_deg"]), row["cra_deg"], tol["cra_deg"], "도")
        if "image_height_mm" in e and ("rel" in e or "angle_deg" in e or "object_height_mm" in e):
            add(f"상 높이 @ {tag}", float(e["image_height_mm"]), row["image_height_mm"], tol["image_height_pct"], "mm", True)
        if "angle_deg" in e and "rel" in e:
            if "field_deg" in row:
                add(f"화각 @ {tag}", float(e["angle_deg"]), row["field_deg"], tol["half_field_deg"], "도")
            else:
                not_compared.append(f"fields {n}번째 줄 ({_where(e)}): angle_deg 는 물체가 무한대인 설계에서만 비교합니다 "
                                    "(이 설계는 물체가 유한 거리입니다).")
        if "lateral_colour_um" in e:
            add(f"배율 색수차 @ {tag}", float(e["lateral_colour_um"]), row["lateral_colour_um"], tol["lateral_colour_um"], "um")
        for f, v in (e.get("mtf") or {}).items():
            t, s = _mtf_pairs(v)
            got = row["mtf"][f"{float(f):g}"]
            if t is not None:
                add(f"MTF T {float(f):g} lp/mm @ {tag}", t, got[0], tol["mtf"], "")
            if s is not None:
                add(f"MTF S {float(f):g} lp/mm @ {tag}", s, got[1], tol["mtf"], "")
    return {"items": items, "not_compared": not_compared, "all_ok": all(i["ok"] for i in items) and not not_compared,
            "tolerances": tol, "program": str(reference.get("program") or ""), "distortion_reference": kind}


#: the items out of tolerance (and the rows not compared) that the summary names one by one (all are in the table)
SUMMARY_ITEMS = 6


def _shown_value(v: float, unit: str) -> str:
    """a value of the comparison with its unit (the items in %p carry the unit in their name)"""
    if not math.isfinite(v):
        return "계산 못 함"
    return fnum(v, 4) + ("" if unit in ("", "%p") else " " + unit)


def _off_line(i: dict) -> str:
    """one item out of tolerance, for the summary"""
    u = i["difference_unit"]
    tol = f"{i['tolerance']:g} {u}".rstrip()
    ref = _shown_value(i["reference"], i["unit"])
    if not math.isfinite(i["computed"]):
        return f"{i['name']}: 설계 프로그램 {ref}, 이 프로그램은 계산하지 못했습니다 (허용 {tol})"
    diff = f"{i['difference']:+.4g} {u}".rstrip()
    return f"{i['name']}: 설계 프로그램 {ref}, 이 프로그램 {_shown_value(i['computed'], i['unit'])} (차이 {diff}, 허용 {tol})"


def format_comparison_summary(cmp: dict, source: str = "기준 값 파일", where: str = "아래 [설계 프로그램 값과 비교]") -> list[str]:
    """A few lines for the head of the sheet and for the screen: how many numbers of the design program agree with the
    values computed here, the ones that do not and the field rows that could not be compared (``compare``).  ``source``:
    the reference file as the reader knows it, ``where``: where the reader finds the comparison table."""
    items, missed = cmp["items"], cmp.get("not_compared") or []
    bad = [i for i in items if not i["ok"]]
    if not items and not missed:
        return [f"[설계 프로그램 값] {source} 에 적힌 값이 없어 비교하지 않았습니다. 설계 프로그램이 계산한 값을 적으면 비교합니다."]
    if not bad and not missed:
        return [f"[설계 프로그램 값] {source} 의 값 {len(items)}개가 모두 일치합니다 (허용 오차 안)."]
    if not items:
        head = (f"{source} 의 화각 줄을 하나도 비교하지 못했습니다. 설계 파일을 설계 프로그램과 다르게 읽었거나, 줄의 화각 위치 "
                "(rel, angle_deg, image_height_mm) 를 다르게 적었을 수 있습니다.")
    elif not bad:
        head = (f"{source} 의 값 {len(items)}개는 모두 일치하지만 (허용 오차 안), 비교하지 못한 화각 줄이 {len(missed)}개 있습니다. "
                "설계 파일을 설계 프로그램과 다르게 읽었거나, 줄의 화각 위치를 다르게 적었을 수 있습니다.")
    else:
        head = (f"{source} 의 값 {len(items)}개 가운데 {len(bad)}개가 허용 오차 밖입니다"
                + (f" (비교하지 못한 화각 줄도 {len(missed)}개)" if missed else "") + ". 설계 파일을 설계 프로그램과 다르게 "
                "읽었거나, 값을 뽑은 조건 (파장과 가중치, 상면 위치, 화각 정의) 이 다르거나, 비슷한 다른 값 (예: 근축 F수와 "
                "유효 F수) 을 적었을 수 있습니다.")
    out = ["[설계 프로그램 값] " + head]
    out += ["  " + _off_line(i) for i in bad[:SUMMARY_ITEMS]]
    out += ["  비교하지 못함: " + t for t in missed[:SUMMARY_ITEMS]]
    rest = max(0, len(bad) - SUMMARY_ITEMS) + max(0, len(missed) - SUMMARY_ITEMS)
    out.append(f"  그 밖에 {rest}개와 항목별 표: {where}" if rest > 0 else f"  항목별 표: {where}")
    return out


def format_comparison(cmp: dict) -> list[str]:
    """Comparison table and one verdict line per item (Korean); then the field rows that could not be compared."""
    out = ["", "[설계 프로그램 값과 비교]" + (f"  ({cmp['program']})" if cmp.get("program") else "")]
    missed = cmp.get("not_compared") or []
    if not cmp["items"] and not missed:
        return out + ["비교할 값이 기준 값 파일에 없습니다."]
    if cmp["items"]:
        rows = []
        for i in cmp["items"]:
            d = f"{i['difference']:+.4f} {i['difference_unit']}".rstrip()
            rows.append([i["name"], fnum(i["reference"], 4), fnum(i["computed"], 4), d,
                         f"{i['tolerance']:g} {i['difference_unit']}".rstrip(), "일치" if i["ok"] else "불일치"])
        out += format_table(["항목", "설계 프로그램", "이 프로그램", "차이", "허용", "판정"], rows,
                            right=[False, True, True, True, True, False])
        out.append("")
    for i in cmp["items"]:
        verdict = "일치" if i["ok"] else "불일치"
        line = (f"{verdict}: {i['name']} - 차이 {i['difference']:+.4f} {i['difference_unit']} "
                f"(허용 {i['tolerance']:g} {i['difference_unit']})")
        if i.get("matched_by"):
            line += f"; 상점에서 본 값은 허용 밖이지만 {i['matched_by']}으로 계산한 값이 맞습니다"
        elif i.get("alternatives_pct") and not i["ok"]:
            line += "; 다른 방법: " + ", ".join(f"{k} {v:.2f} %" for k, v in i["alternatives_pct"].items())
        out.append(line)
    for t in missed:
        out.append("비교하지 못함: " + t)
    n_ok = sum(1 for i in cmp["items"] if i["ok"])
    out.append(f"전체: {len(cmp['items'])}개 가운데 {n_ok}개 일치" + (f", 비교하지 못한 화각 줄 {len(missed)}개" if missed else "")
               + ("" if cmp["all_ok"] else " - 불일치 항목과 비교하지 못한 줄을 확인해 주세요." if missed
                  else " - 불일치 항목을 확인해 주세요."))
    return out


# ----------------------------------------------------------------------------------------------------------------
# command line
# ----------------------------------------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m lensrestore.design.check",
                                description="렌즈 설계 파일을 읽어 성능표를 만들고, 설계 프로그램 값과 비교합니다.")
    p.add_argument("design", help="설계 파일 (.zmx 또는 .seq)")
    p.add_argument("--materials", action="append", default=[], metavar="DIR",
                   help="재질 카탈로그(.agf) 폴더 또는 파일 (여러 번 쓸 수 있음; 기본 유리 목록에 없는 재질이 있을 때)")
    p.add_argument("--glass-csv", action="append", default=[], metavar="FILE",
                   help="굴절률 표 CSV (name, wavelength_um, n; 여러 번 쓸 수 있음)")
    p.add_argument("--reference", metavar="FILE", help="설계 프로그램이 계산한 값 (YAML). 형식은 README 참고")
    p.add_argument("--fields", type=float, nargs="+", default=list(DEFAULT_REL_FIELDS), metavar="R",
                   help="상대 상높이 목록 (기본 0 0.3 0.5 0.7 0.9 1.0)")
    p.add_argument("--freqs", type=float, nargs="+", default=list(DEFAULT_FREQS), metavar="LPMM",
                   help="MTF 공간 주파수 [lp/mm] (기본 50 100 200)")
    p.add_argument("--focus-shifts", type=float, nargs="+", default=[], metavar="MM",
                   help="상면을 축 방향으로 옮겨 MTF 를 더 계산할 위치 [mm]")
    p.add_argument("--pupil", type=int, default=64, help="동공 격자 칸 수 (기본 64)")
    p.add_argument("--pupil-max", type=int, default=128,
                   help="점 크기가 클 때 자동으로 늘리는 격자 칸 수의 상한 (기본 128; 크게 하면 계산이 매우 느려짐)")
    p.add_argument("--mtf-method", choices=("direct", "fft"), default="direct",
                   help="direct: 조리개 격자 광선의 푸리에 합 (기본), fft: 방향 격자 동공 함수의 FFT")
    p.add_argument("--no-mtf", action="store_true", help="MTF 를 계산하지 않음")
    p.add_argument("--distortion-reference", choices=("image_plane", "efl"), default="image_plane",
                   help="왜곡의 기준 초점거리 (기본: 이 상면에서의 값)")
    p.add_argument("--keep-vignetting-factors", action="store_true",
                   help="비네팅 계수를 유효 반지름으로 바꾸지 않음")
    p.add_argument("--model-glass", choices=("buchdahl", "cauchy"), default="buchdahl",
                   help="굴절률과 아베수만 있는 재질의 분산 근사")
    p.add_argument("--missing-material", choices=("error", "model"), default="error",
                   help="재질을 못 찾을 때: error = 멈춤 (기본), model = 파일에 적힌 n_d, V_d 로 대신")
    p.add_argument("--out", metavar="FILE", help="성능표를 JSON 으로 저장")
    p.add_argument("--export-neutral", metavar="FILE", help="읽은 렌즈를 중립 YAML 로 저장")
    p.add_argument("--export-renderer", metavar="FILE", help="읽은 렌즈를 렌더러 YAML 로 저장 (맞지 않으면 이유를 알림)")
    return p


def _clean(o: Any) -> Any:
    """JSON-safe copy (numpy numbers, non-finite floats)."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return f if math.isfinite(f) else ("inf" if f > 0 else "-inf" if f < 0 else "nan")
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.ndarray):
        return _clean(o.tolist())
    if isinstance(o, np.bool_):
        return bool(o)
    if o is None or isinstance(o, (str, bool, int)):
        return o
    return str(o)                                          # e.g. a date in the free text of a reference file


def run(args: argparse.Namespace) -> tuple[list[str], dict, Optional[dict], LensDesign]:
    """Everything the command does; returns the printed lines, the sheet, the comparison and the lens."""
    reference = load_reference(args.reference) if args.reference else None      # a broken reference file stops before the long part
    options = ReadOptions(convert_vignetting=not args.keep_vignetting_factors, model_glass=args.model_glass,
                          on_missing_material=args.missing_material)
    library = build_library(args.materials, args.glass_csv)
    design = read_design(args.design, options=options, library=library)
    try:
        return _sheet_of(args, reference, design)
    except DesignError as e:                                    # the reading record goes with the stop
        attach_notes(e, design.notes)
        raise


def _sheet_of(args: argparse.Namespace, reference: Optional[dict], design: LensDesign
              ) -> tuple[list[str], dict, Optional[dict], LensDesign]:
    """The part of ``run`` after the design file is read."""
    model = OpticalModel(design)
    sheet = compute_sheet(design, SheetOptions(rel_fields=args.fields, freqs=args.freqs, n_pupil=args.pupil,
                                               n_pupil_max=max(args.pupil, args.pupil_max),
                                               focus_shifts_mm=args.focus_shifts, mtf_method=args.mtf_method,
                                               with_mtf=not args.no_mtf,
                                               distortion_reference=args.distortion_reference), model)
    cmp = None
    if args.reference:
        cmp = compare(design, reference, args.pupil, args.mtf_method, model, max(args.pupil, args.pupil_max))
    lines = format_sheet(sheet, format_comparison_summary(cmp, Path(args.reference).name) if cmp is not None else ())
    if cmp is not None:
        lines += format_comparison(cmp)
    lines += format_notes(design)
    if args.export_neutral:
        from .export import write_neutral_yaml
        write_neutral_yaml(design, args.export_neutral)
        lines.append(f"중립 YAML 저장: {args.export_neutral}")
    if args.export_renderer:
        from .export import renderer_fit_report, write_renderer_yaml
        rep = renderer_fit_report(design)
        lines += ["", "[렌더러 형식으로 내보내기]"]
        if rep["fits"]:
            write_renderer_yaml(design, args.export_renderer)
            lines.append(f"저장: {args.export_renderer}")
            lines += [f"  바뀐 점: {t}" for t in rep["flags"]] or ["  바뀐 점 없음"]
        else:
            lines.append("내보낼 수 없습니다. 이 형식에 맞지 않는 항목:")
            lines += [f"  - {t}" for t in rep["blocking"]]
    return lines, sheet, cmp, design


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")      # Korean text on any console
        except (AttributeError, ValueError):
            pass
    try:
        lines, sheet, cmp, _ = run(args)
    except (DesignError, FileNotFoundError) as e:
        print(f"멈춤: {e}", file=sys.stderr)
        for line in reading_hint(e):                            # a ray-trace stop: the file may have been read differently
            print(line, file=sys.stderr)
        return 2
    print("\n".join(lines))
    if args.out:
        doc = {"sheet": sheet}
        if cmp is not None:
            doc["comparison"] = cmp
        Path(args.out).write_text(json.dumps(_clean(doc), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"성능표 저장: {args.out}")
    return 0 if (cmp is None or cmp["all_ok"]) else 1


if __name__ == "__main__":
    sys.exit(main())
