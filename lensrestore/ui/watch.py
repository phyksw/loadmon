# -*- coding: utf-8 -*-
"""What every step of the flow has put into the work folder so far, for the page's 'look at the steps' tab (standard library
only).  Nothing is computed here: the files of the work folder are listed and a few small ones are read.  A step counts as done
when the file it writes last is there; whether that file belongs to the present inputs is the program's business, not the page's."""
import json
import time
import zipfile
from pathlib import Path

from lensrestore.names import PER_LENS, ROLES, STAGES

FOCUS_STEPS = ("tf_m20", "tf_m10", "infocus", "tf_p10", "tf_p20")
FOCUS_WORDS = {"tf_m20": "초점 -20 µm", "tf_m10": "초점 -10 µm", "infocus": "초점 맞음", "tf_p10": "초점 +10 µm", "tf_p20": "초점 +20 µm"}
SCENE_WORDS = {"edge": "경계 장면", "texture": "무늬 장면", "flat": "흰 면"}
MAX_PICTURES = 24


def _when(*paths):
    """the newest change among the files that are there, as text; '' when none is"""
    t = 0.0
    for p in paths:
        try:
            t = max(t, p.stat().st_mtime)
        except OSError:
            pass
    return time.strftime("%m-%d %H:%M:%S", time.localtime(t)) if t else ""


def _json(p):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def npz_names(p):
    """the arrays of a stage's memory file by name, without loading any (the file is a zip)"""
    try:
        with zipfile.ZipFile(p) as z:
            return [n[:-4] for n in z.namelist() if n.endswith(".npy")]
    except (OSError, zipfile.BadZipFile):
        return []


def _file(rel, title):
    return {"src": "file", "p": rel, "title": title}


def _view(view, scene, layer, title):
    return {"src": "view", "set": "place:%s:%s" % (view, scene), "layer": layer, "title": title}


def _design(work):
    out = {"state": "none", "when": "", "summary": "", "notes": [], "pictures": [], "texts": []}
    have = []
    for r in ROLES:
        sheet = work / "lenses" / (r + ".sheet.txt")
        if not sheet.is_file():
            continue
        have.append(sheet)
        try:
            text = sheet.read_text(encoding="utf-8")
        except OSError:
            text = ""
        for line in text.splitlines():
            if line.startswith("[판독 점검]"):
                out["notes"].append({"lens": r, "what": line})
                break
        sj = _json(work / "lenses" / (r + ".sheet.json"))
        rc = sj.get("reference_check") if isinstance(sj, dict) else None
        if isinstance(rc, dict) and rc.get("lines") and rc.get("state") in ("agrees", "differs", "failed"):
            # the design program's values: still in sight while the run goes on into the long steps
            out["notes"].append({"lens": r, "what": str(rc["lines"][0]), "bad": rc.get("state") != "agrees"})
        fit = _json(work / "lenses" / (r + ".fit.json")) or {}
        if fit.get("fits") is False:
            out["notes"].append({"lens": r, "what": "이 설계는 아직 영상 계산이 받지 못합니다: " + " / ".join(str(x) for x in fit.get("blocking") or []), "bad": True})
        out["texts"].append({"lens": r, "title": "설계 확인표", "p": "lenses/%s.sheet.txt" % r})
    out["state"] = "done" if len(have) == len(ROLES) else ("part" if have else "none")
    out["when"] = _when(*have)
    out["summary"] = "설계 확인표 %d개" % len(have) if have else ""
    return out


def _prepare(work, r):
    hint = work / "lenses" / (r + ".hint.json")
    tables = sorted((work / "tables" / r).glob("*/*.npz")) if (work / "tables" / r).is_dir() else []
    out = {"state": "done" if hint.is_file() and tables else ("part" if (work / "tables" / r).is_dir() else "none"),
           "when": _when(hint, *tables), "summary": "", "notes": [], "pictures": [], "texts": []}
    spec = (_json(hint) or {}).get("spec") or {}
    if out["state"] == "done":
        size = sum(p.stat().st_size for p in tables) / 2 ** 20
        bits = ["광선추적 표 %.0f MB" % size]
        if isinstance(spec.get("efl_mm"), (int, float)):
            bits.append("초점거리 %.3f mm" % spec["efl_mm"])
        if isinstance(spec.get("fno_working"), (int, float)):
            bits.append("유효 F수 %.3f" % spec["fno_working"])
        if isinstance(spec.get("cra_max_deg"), (int, float)):
            bits.append("센서 구석의 주광선 각도 %.1f°" % spec["cra_max_deg"])
        out["summary"] = ", ".join(bits)
    elif out["state"] == "part":
        out["summary"] = "표를 만드는 중이거나 만들다 멈춤 (다시 실행하면 이어서 만듭니다)"
    return out


def _chart_dirs(work, r):
    ud = work / "captures" / (r + "__nominal")
    return ud, (sorted(p for p in ud.iterdir() if p.is_dir()) if ud.is_dir() else [])


def _wanted(work):
    """the charts this work folder is for, as the program wrote them down ([] when it has not yet)"""
    charts = (_json(work / "job_inputs.json") or {}).get("charts")
    return [str(c) for c in charts] if isinstance(charts, list) else []


def _previews(d):
    return [p for p in (sorted((d / "infocus").glob("preview_bin*.png")) + sorted((d / "flat").glob("preview_bin*.png")))]


def _charts(work, r):
    ud, dirs = _chart_dirs(work, r)
    out = {"state": "none", "when": "", "summary": "", "notes": [], "pictures": [], "texts": []}
    full, newest = 0, []
    for d in dirs:
        pv = _previews(d)
        newest += pv
        full += len(pv) >= 2
        for p in pv:
            flat = p.parent.name == "flat"
            out["pictures"].append(_file(p.relative_to(work).as_posix(), "%s (%s)" % (d.name, "무늬 없는 흰 면" if flat else "차트")))
    if dirs:
        n_all = len(set(_wanted(work)) | {d.name for d in dirs})     # a chart that has no folder yet is not shot either
        out["state"] = "done" if full == n_all else "part"
        out["summary"] = "차트 %d장 가운데 %d장 촬영 (줄인 사진, 차트마다 차트와 흰 면)" % (n_all, full)
    out["when"] = _when(*newest)
    return out


def _find(work, r):
    odir = work / "find" / r
    pics = sorted(odir.glob("*.chart.png")) if odir.is_dir() else []
    ud, dirs = _chart_dirs(work, r)
    det = ud / "detect.json"
    out = {"state": "done" if det.is_file() and pics else ("part" if pics else "none"), "when": _when(det, *pics), "summary": "", "notes": [],
           "pictures": [_file(p.relative_to(work).as_posix(), p.name[:-len(".chart.png")]) for p in pics], "texts": []}
    d = _json(det) or {}
    charts = d.get("charts") or {}
    # the stage writes its file also when it could not tell a chart: done is every picture it was given, recognised
    shot = [p.name for p in dirs if (p / "manifest.json").is_file()]
    lost = [n for n in shot if n not in charts] if det.is_file() else []
    if charts:
        out["summary"] = "차트 %d장에서 표적 자리를 찾음 (초록 = 찾은 표적, 빨강 = 못 찾은 표적)" % len(charts)
    if lost:
        out["state"] = "part"
        out["summary"] = "차트 %d장 가운데 %d장만 알아봄" % (len(shot), len(shot) - len(lost))
        out["notes"].append({"lens": r, "bad": True, "what": "알아보지 못한 차트: %s. 이 단계는 끝나지 않았고 실행은 여기서 멈춥니다. "
                             "아래 그림에서 그 차트가 어떻게 찍혔는지 보십시오." % ", ".join(lost)})
    for a in _json(odir / "attention.json") or []:
        if isinstance(a, dict):
            out["notes"].append({"lens": r, "what": "차트 %s: %s" % (a.get("chart", ""), a.get("what", ""))})
    return out


def _windows(work, r):
    ud, dirs = _chart_dirs(work, r)
    out = {"state": "none", "when": "", "summary": "", "notes": [], "pictures": [], "texts": []}
    total, sets, complete, newest = 0, 0, 0, []
    for d in dirs:
        man = _json(d / "manifest.json") or {}
        complete += man.get("status") == "complete"
        for st in sorted(p for p in d.iterdir() if p.is_dir()):
            n = len(list(st.glob("roi_*.png")))
            total += n
            sets += n > 0
        newest.append(d / "manifest.json")
    if total:
        out["state"] = "done" if dirs and complete == len(dirs) else "part"
        out["summary"] = "원해상도 창 %d개 (차트와 초점 단계 묶음 %d개)" % (total, sets)
    out["when"] = _when(*newest) if total else ""
    # the same target at every focus step (the charts that are shot through focus), then one window of every chart in focus
    for d in dirs:
        steps = [s for s in FOCUS_STEPS if (d / s).is_dir()]
        if len(steps) < 3:
            continue
        ids = [p.stem for p in sorted((d / "infocus").glob("roi_*.png"))]
        pick = next((i for i in ids if all((d / s / (i + ".png")).is_file() for s in steps)), None)
        if pick is None:
            continue
        for s in steps:
            out["pictures"].append(_file((d / s / (pick + ".png")).relative_to(work).as_posix(), "%s, %s" % (d.name, FOCUS_WORDS.get(s, s))))
    for d in dirs:
        first = sorted((d / "infocus").glob("roi_*.png"))[:2]
        for p in first:
            out["pictures"].append(_file(p.relative_to(work).as_posix(), "%s, 초점 맞음 (%s)" % (d.name, p.stem)))
    out["more"] = max(0, total - len(out["pictures"]))
    out["pictures"] = out["pictures"][:MAX_PICTURES]
    return out


def _learn(work, r):
    d = work / "learn" / r
    state, perf = d / "state.json", d / "performance.md"
    out = {"state": "none", "when": _when(state, perf), "summary": "", "notes": [], "pictures": [], "texts": []}
    if not d.is_dir():
        return out
    status = ""
    if (d / "diagnostics.json").is_file():
        try:                                     # a large file: only its status is wanted
            head = (d / "diagnostics.json").read_text(encoding="utf-8")
            status = str((json.loads(head) or {}).get("status") or "")
        except (OSError, ValueError):
            status = ""
    if state.is_file():
        out["state"] = "done" if status in ("", "ok") else "part"
        pj = _json(d / "performance.json") or {}
        bits = []
        if isinstance(pj.get("focal_length_mm"), (int, float)):
            bits.append("학습한 초점거리 %.4f mm" % pj["focal_length_mm"])
        if status.startswith("partial"):             # out of time: the next run goes on where this one stopped
            bits.append("아직 다 배우지 못함 (%s): 다시 실행하면 이어서 배웁니다" % status)
        elif status and status != "ok":              # the learning itself did not work: running it again gives the same
            out["notes"].append({"lens": r, "bad": True, "what": "학습이 제대로 끝나지 않았습니다 (%s). 이 단계에서 실행이 멈춥니다. "
                                 "명령 출력의 'not learned' 줄과 차트 인식 그림을 보십시오." % status})
            bits.append("학습이 제대로 끝나지 않음 (%s)" % status)
        out["summary"] = ", ".join(bits) or "렌즈 설명을 학습함"
    else:
        out["state"] = "part"
        out["summary"] = "학습 중이거나 학습하다 멈춤"
    if perf.is_file():
        out["texts"].append({"lens": r, "title": "학습한 렌즈 성능표 (왜곡, 주변 광량, MTF)", "p": "learn/%s/performance.md" % r, "md": True})
    if (d / "compare.md").is_file():
        out["texts"].append({"lens": r, "title": "설계 값과 학습한 값 비교", "p": "learn/%s/compare.md" % r, "md": True})
    return out


def _places(work, r):
    """(views of this lens as the scenes stage wrote them, names of the arrays it has stored)"""
    vs = _json(work / "scenes" / ("slim_views.json" if r == "slim" else "views.json")) or []
    return [v for v in vs if isinstance(v, dict) and "view" in v], set(npz_names(work / "scenes" / (r + ".npz")))


def _scenes(work, r, text_of):
    vs, have = _places(work, r)
    f = work / "scenes" / (r + ".npz")
    out = {"state": "none", "when": _when(f), "summary": "", "notes": [], "pictures": [], "texts": []}
    want = [v for v in vs if not v.get("skip")]
    got = [v for v in want if ("texture|%s" % v["view"]) in have]
    if vs:
        out["state"] = "done" if want and len(got) == len(want) else ("part" if f.is_file() or got else "none")
    if got:
        out["summary"] = "시험 자리 %d곳 가운데 %d곳을 찍음 (자리마다 경계 장면, 무늬 장면, 흰 면)" % (len(want), len(got))
    for v in vs:
        if v.get("skip"):
            out["notes"].append({"lens": r, "what": "%s: %s" % (text_of(v), "슬림 렌즈의 센서 밖이라 찍지 않음 (판정 안 함)" if v["skip"] == "outside"
                                                               else "두 렌즈의 상 위치가 너무 달라 찍지 않음 (판정 안 함)")})
    layer = "raw" if r == "slim" else "target"
    for v in got:
        for s in ("texture", "edge"):
            out["pictures"].append(_view(v["view"], s, layer, "%s, %s" % (text_of(v), SCENE_WORDS[s])))
    return out


def _restore(work, text_of):
    vs, _have = _places(work, "slim")
    f = work / "restore" / "slim.npz"
    have = set(npz_names(f))
    out = {"state": "none", "when": _when(f), "summary": "", "notes": [], "pictures": [], "texts": []}
    want = [v for v in vs if not v.get("skip")]
    got = [v for v in want if ("texture|%s|restored" % v["view"]) in have]
    started = f.is_file()
    if not started:                              # the settings file alone is also written by the whole-picture command
        try:
            started = any(q.name != "slim.conf.json" for q in (work / "restore").iterdir())
        except OSError:
            started = False
    if started:
        out["state"] = "done" if want and len(got) == len(want) else "part"
    if got:
        out["summary"] = "시험 자리 %d곳 가운데 %d곳을 복원함" % (len(want), len(got))
    for v in got:
        for s in ("texture", "edge"):
            out["pictures"].append(_view(v["view"], s, "after", "%s, %s (복원 후)" % (text_of(v), SCENE_WORDS[s])))
    return out


def _judge(work):
    f = work / "result" / "verdict.json"
    v = _json(f)
    out = {"state": "done" if v else "none", "when": _when(f), "summary": "", "notes": [], "pictures": [], "texts": []}
    if v:
        out["summary"] = "판정한 자리 %s곳 가운데 %s곳 합격%s" % (v.get("of"), v.get("passed"),
                                                      " (판정 안 한 자리 %s곳)" % v["not_judged"] if v.get("not_judged") else "")
        for p in v.get("places") or []:
            if p.get("judged") and not p.get("pass"):
                out["notes"].append({"lens": None, "what": "%s: 불합격 (%s)" % (p.get("place_text"), ", ".join(p.get("why") or [])), "bad": True})
        if (work / "result" / "verdict.md").is_file():
            out["texts"].append({"lens": None, "title": "판정표", "p": "result/verdict.md", "md": True})
        if (work / "result" / "report.html").is_file():
            out["notes"].append({"lens": None, "what": "비교 보고서 (사진, MTF 곡선, 주변 광량, 왜곡): 결과 탭의 판정표 아래 (새 창으로도 열림)", "bad": False})
    return out


def place_words(view):
    """a test place in words, as the verdict table names it"""
    code, r = str(view.get("view", "")), float(view.get("r") or 0.0)
    if r < 1e-3:
        return "화면 중심"
    if code[:1] in ("v", "h"):
        return "%s 0.%s (반대각의 %.2f)" % ("세로" if code[0] == "v" else "가로", code[1:], r)
    return "반대각의 %.2f" % r


def steps(work, words):
    """every step of the whole flow with what it has written.  words(stage, lens) names a step for the reader."""
    work = Path(work)
    out = []
    for s in STAGES:
        for r in (ROLES if s in PER_LENS else (None,)):
            if s == "design":
                d = _design(work)
            elif s == "prepare":
                d = _prepare(work, r)
            elif s == "charts":
                d = _charts(work, r)
            elif s == "find":
                d = _find(work, r)
            elif s == "windows":
                d = _windows(work, r)
            elif s == "learn":
                d = _learn(work, r)
            elif s == "scenes":
                d = _scenes(work, r, place_words)
            elif s == "restore":
                d = _restore(work, place_words)
            else:
                d = _judge(work)
            d.update({"stage": s, "lens": r, "words": words(s, r)})
            d.setdefault("more", 0)
            out.append(d)
    return out
