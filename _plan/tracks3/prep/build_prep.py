# -*- coding: utf-8 -*-
"""세 갈래 준비 현황판 만들기: 준비_자료.json → reports/AX_3갈래_준비현황판.html

    python -X utf8 build_prep.py            # 검사하고 문서와 역할별 요청서 초안을 만든다
    python -X utf8 build_prep.py --check    # 자료만 검사한다

사람이 고치는 것은 준비_자료.json 하나다(고치는 법은 README.md). 표준 라이브러리만 쓴다.
요청서 초안은 파일로만 쓴다(어디에도 보내지 않는다).
환경 변수: PREP_DATA(자료 파일) · PREP_OUT(나올 문서) · PREP_ASKS(요청서 폴더) · PREP_TODAY(오늘 날짜, 2026-12-21 꼴. 없으면 실제 오늘)
"""
import calendar
import contextlib
import datetime
import html
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
DATA = pathlib.Path(os.environ.get("PREP_DATA", HERE / "준비_자료.json"))
OUT = pathlib.Path(os.environ.get("PREP_OUT", ROOT / "reports" / "AX_3갈래_준비현황판.html"))
ASKS = pathlib.Path(os.environ.get("PREP_ASKS", HERE / "요청서"))

TRACKS = ("함께", "가상설계", "가상검정", "MBSE")                 # 갈래 이름(순서가 곧 색 순서)
T_CLS = {"함께": "all", "가상설계": "dsn", "가상검정": "chk", "MBSE": "mbs"}
READY = ("준비됨", "진행 중", "시작 전", "모름")                    # 갖출 것·자리의 상태(진행 중 = 요청했거나 만들고 있음)
R_CLS = {"준비됨": "r3", "진행 중": "r2", "시작 전": "r1", "모름": "r0"}
LINKED = ("이어짐", "자리만 있음", "시작 전")                      # 이을 것의 상태
L_CLS = {"이어짐": "r3", "자리만 있음": "r2", "시작 전": "r1"}
DECIDED = ("정함", "미정", "결과 모름")                           # 정할 것의 상태
D_CLS = {"정함": "r3", "미정": "r1", "결과 모름": "r0"}
S_CLS = {**R_CLS, **D_CLS}                                       # 어느 상태 말이든 → 표시 모양
GROUPS = ("장비", "이용권", "프로그램·환경", "저장소·DB", "로컬 모델·GPU", "보안·승인", "받을 자료", "사람")
KINDS = ("점검", "마감", "결정")                                  # 마일스톤 종류(그림의 마름모·동그라미·네모)
DOC_KEYS = ("제목", "한 줄", "설명", "그림 시작", "그림 끝", "작업 시작", "작업 끝", "이번 2주 설명", "자리 설명", "길",
            "이을 것 설명", "갖출 것 설명", "일정 설명", "작업 설명", "정할 것 설명", "담당 설명", "맺음")
SOON = 14                                                        # 이 날수 안에 시작(요청)하거나 받아야 하면 '곧'
CAL_TOP = 16                                                     # 요청 달력에 먼저 보이는 줄 수(나머지는 접어 둔다)
MARK = "<!-- build_prep.py 가 만든 초안: 고치려면 준비_자료.json 을 고치고 다시 만든다 -->"


class Wrong(Exception):
    """자료가 틀렸을 때. 글은 고칠 사람이 읽는다."""


def many(x):
    """글 하나든 목록이든 목록으로"""
    return [x] if isinstance(x, str) else list(x or [])


# ---------------------------------------------------------------- 날짜
def day(text, where=""):
    """'2027-01-15' → (날짜, False) · '2027-03' → (그 달 마지막 날, True) · 빈 글 → None"""
    if text in ("", None):
        return None
    parts = str(text).split("-")
    try:
        if len(parts) == 3:
            return datetime.date(int(parts[0]), int(parts[1]), int(parts[2])), False
        if len(parts) == 2:
            y, m = int(parts[0]), int(parts[1])
            return datetime.date(y, m, calendar.monthrange(y, m)[1]), True
    except (ValueError, OverflowError):
        pass
    raise Wrong(f"{where}: 날짜 '{text}'를 읽을 수 없다. 2027-01-15 또는 2027-03(달만) 꼴로 적는다")


def today():
    text = os.environ.get("PREP_TODAY")
    return day(text, "PREP_TODAY")[0] if text else datetime.date.today()


def show(d):
    """(날짜, 달만?) → '27.1.15 · '27.3"""
    if not d:
        return "–"
    date, month_only = d
    year = "'" + str(date.year)[2:]
    return f"{year}.{date.month}" if month_only else f"{year}.{date.month}.{date.day}"


def left(d, now):
    """남은 날을 말로: '10일 남음' · '오늘' · '6일 지남'. 달만 적은 날짜는 그 달 끝으로 센다."""
    n = (d[0] - now).days
    return "오늘" if n == 0 else (f"{n}일 남음" if n > 0 else f"{-n}일 지남")


# ---------------------------------------------------------------- 자료 읽기와 검사
def load(path=None):
    path = pathlib.Path(path or DATA)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise Wrong(f"{path.name} {e.lineno}줄 {e.colno}칸: JSON 문법이 틀렸다({e.msg}). 그 줄과 바로 윗줄의 쉼표·따옴표·괄호를 본다")
    check(data)
    return data


def check(data):
    """틀린 곳을 모두 모아 한 번에 알려 준다."""
    bad = []
    for key in ("문서", "담당", "자리", "갖출 것", "이을 것", "마일스톤", "작업", "이번 2주", "정할 것"):
        if key not in data:
            bad.append(f"맨 위에 '{key}' 묶음이 없다")
    if bad:
        raise Wrong("\n".join(bad))
    for key in DOC_KEYS:
        if data["문서"].get(key) in ("", None, []):
            bad.append(f"문서: '{key}'가 비었다")
    who = data["담당"]
    roles = {}
    for k, v in who.items():
        if not isinstance(v, dict) or not v.get("역할"):
            bad.append(f"담당 '{k}': '역할'이 비었다")
        elif v["역할"] in roles:
            bad.append(f"담당 '{k}': 역할 '{v['역할']}'이 '{roles[v['역할']]}'와 같다(요청서 파일 이름이 겹친다)")
        else:
            roles[v["역할"]] = k
    if data["문서"].get("보내는 쪽") and data["문서"]["보내는 쪽"] not in who:
        bad.append(f"문서: 보내는 쪽 '{data['문서']['보내는 쪽']}'가 '담당'에 없다(있는 것: {', '.join(who)})")

    def need(row, where, keys):
        for k in keys:
            if row.get(k) in ("", None, []):
                bad.append(f"{where}: '{k}'가 비었다")

    def person(row, where, key):
        for name in many(row.get(key)):
            if name not in who:
                bad.append(f"{where}: {key} '{name}'가 '담당'에 없다(있는 것: {', '.join(who)})")

    def tracks(row, where):
        for t in many(row.get("갈래")):
            if t not in TRACKS:
                bad.append(f"{where}: 갈래 '{t}'는 {' · '.join(TRACKS)} 가운데 하나여야 한다")

    def dates(row, where, keys):
        for k in keys:
            try:
                day(row.get(k), f"{where} '{k}'")
            except Wrong as e:
                bad.append(str(e))

    def word(row, where, words):
        if row.get("상태") not in words:
            bad.append(f"{where}: 상태 '{row.get('상태')}'는 {' · '.join(words)} 가운데 하나여야 한다")

    seen = {}

    def number(row, where):
        no = row.get("번호")
        if not no:
            bad.append(f"{where}: '번호'가 없다")
        elif no in seen:
            bad.append(f"번호 '{no}'가 두 번 나온다({seen[no]}, {where})")
        else:
            seen[no] = where

    for key in ("그림 시작", "그림 끝", "작업 시작", "작업 끝"):
        text = str(data["문서"].get(key) or "")
        if text and len(text.split("-")) != 2:
            bad.append(f"문서 '{key}': 달만 2026-11 꼴로 적는다")
        dates(data["문서"], "문서", (key,))
    for a, b in (("그림 시작", "그림 끝"), ("작업 시작", "작업 끝")):       # 달마다 눈금을 그리므로 끝없이 길면 만들지 못한다
        with contextlib.suppress(Wrong):
            x, y = day(data["문서"].get(a)), day(data["문서"].get(b))
            if x and y and y[0].year - x[0].year > 20:
                bad.append(f"문서: '{a}'에서 '{b}'까지가 20년을 넘는다")
    for i, row in enumerate(data["문서"].get("길") or [], 1):
        need(row, f"문서의 길 {i}번째", ("앞", "뒤", "무엇"))
    for i, row in enumerate(data["자리"], 1):
        where = f"자리 {i}번째({row.get('번호') or '?'})"
        number(row, where)
        need(row, where, ("이름", "하는 일", "둘 수 있는 자료", "상태"))
        word(row, where, READY)
    for i, row in enumerate(data["갖출 것"], 1):
        where = f"갖출 것 {i}번째({row.get('번호') or row.get('이름') or '?'})"
        number(row, where)
        need(row, where, ("묶음", "이름", "갈래", "왜", "누구에게", "상태", "늦으면"))
        if row.get("묶음") not in GROUPS:
            bad.append(f"{where}: 묶음 '{row.get('묶음')}'는 {' · '.join(GROUPS)} 가운데 하나여야 한다")
        word(row, where, READY)
        tracks(row, where)
        person(row, where, "누구에게")
        person(row, where, "챙길 사람")
        dates(row, where, ("시작한 날", "필요한 날", "마지막 날"))
        weeks = row.get("걸리는 주")
        if weeks not in ("", None) and (isinstance(weeks, bool) or not isinstance(weeks, (int, float)) or not 0 <= weeks < float("inf")):
            bad.append(f"{where}: '걸리는 주'는 0 이상의 숫자여야 한다(따옴표 없이)")
        if row.get("상태") == "진행 중" and not row.get("시작한 날"):
            bad.append(f"{where}: 상태가 '진행 중'이면 '시작한 날'(요청했거나 만들기 시작한 날)을 적는다")
    link = data["이을 것"] if isinstance(data["이을 것"], dict) else {}
    nodes, lines = link.get("칸") or [], link.get("선") or []
    if not nodes or not lines:
        bad.append("이을 것: '칸'(그림의 상자)과 '선'(잇는 곳)이 있어야 한다")
    spots = {}
    for i, row in enumerate(nodes, 1):
        where = f"이을 것의 칸 {i}번째({row.get('번호') or '?'})"
        number(row, where)
        need(row, where, ("이름", "갈래"))
        tracks(row, where)
        for k in ("열", "행"):
            if isinstance(row.get(k), bool) or not isinstance(row.get(k), int) or row.get(k) < 0:
                bad.append(f"{where}: '{k}'은 0부터 세는 정수여야 한다(그림에서 왼쪽부터 몇째 칸·위에서 몇째 줄)")
        spot = (row.get("열"), row.get("행"))
        if spot in spots:
            bad.append(f"{where}: '{spots[spot]}'와 그림의 같은 자리(열 {spot[0]}, 행 {spot[1]})에 있다")
        spots[spot] = row.get("번호")
    names = {r.get("번호") for r in nodes}
    for i, row in enumerate(lines, 1):
        where = f"이을 것의 선 {i}번째({row.get('번호') or '?'})"
        number(row, where)
        need(row, where, ("이름", "앞", "뒤", "상태", "지금", "이어졌다는 기준"))
        word(row, where, LINKED)
        person(row, where, "누가")
        dates(row, where, ("목표일",))
        for k in ("앞", "뒤"):
            if row.get(k) and row[k] not in names:
                bad.append(f"{where}: {k} '{row[k]}'가 '칸'의 번호에 없다")
        if row.get("앞") and row.get("앞") == row.get("뒤"):
            bad.append(f"{where}: 앞과 뒤가 같은 칸이다")
    for i, row in enumerate(data["마일스톤"], 1):
        where = f"마일스톤 {i}번째({row.get('이름') or '?'})"
        number(row, where)
        need(row, where, ("날짜", "이름", "갈래", "종류", "보는 것"))
        if row.get("종류") not in KINDS:
            bad.append(f"{where}: 종류 '{row.get('종류')}'는 {' · '.join(KINDS)} 가운데 하나여야 한다")
        tracks(row, where)
        dates(row, where, ("날짜",))
    for i, row in enumerate(data["작업"], 1):
        where = f"작업 {i}번째({row.get('이름') or '?'})"
        number(row, where)
        need(row, where, ("갈래", "이름", "시작", "끝", "누가", "끝난 모습"))
        if not isinstance(row.get("갈래"), str):
            bad.append(f"{where}: 작업의 갈래는 하나만 적는다")
        tracks(row, where)
        person(row, where, "누가")
        dates(row, where, ("시작", "끝"))
        try:
            a, b = day(row.get("시작")), day(row.get("끝"))
            if a and b and b[0] < a[0]:
                bad.append(f"{where}: 끝({row['끝']})이 시작({row['시작']})보다 앞이다")
        except Wrong:
            pass
    for i, row in enumerate(data["이번 2주"], 1):
        where = f"이번 2주 {i}번째"
        need(row, where, ("언제", "누가", "할 일", "끝난 모습"))
        person(row, where, "누가")
        dates(row, where, ("언제",))
    for i, row in enumerate(data["정할 것"], 1):
        where = f"정할 것 {i}번째({row.get('이름') or '?'})"
        number(row, where)
        need(row, where, ("이름", "내용", "누가", "답이 없으면", "상태"))
        word(row, where, DECIDED)
        person(row, where, "누가")
        dates(row, where, ("언제까지",))
    things = {r.get("번호") for key in ("갖출 것", "자리") for r in data[key]}
    for row in data["정할 것"]:
        for no in row.get("딸린 것") or []:
            if no not in things:
                bad.append(f"정할 것 '{row.get('번호')}': 딸린 것 '{no}'가 '갖출 것'·'자리'의 번호에 없다")
    have = {r.get("번호") for key in ("갖출 것", "정할 것", "자리") for r in data[key]}
    for key, rows in (("이을 것의 선", lines), ("마일스톤", data["마일스톤"]), ("작업", data["작업"])):
        for row in rows:
            for no in row.get("필요") or []:
                if no not in have:
                    bad.append(f"{key} '{row.get('번호')}': 필요 '{no}'가 '갖출 것'·'정할 것'·'자리'의 번호에 없다")
    if bad:
        raise Wrong("\n".join(bad))


# ---------------------------------------------------------------- 따져 보기
def is_met(row):
    """갖출 것·자리는 '준비됨', 정할 것은 '정함'이어야 갖춘 것으로 센다."""
    return row.get("상태") in ("준비됨", "정함")


def ask_by(row):
    """늦어도 시작(요청)해야 하는 날 = 필요한 날 − 걸리는 주. 둘 다 있어야 나온다."""
    need, weeks = day(row.get("필요한 날")), row.get("걸리는 주")
    if not need or weeks in ("", None):
        return None
    try:
        return need[0] - datetime.timedelta(days=round(weeks * 7))
    except OverflowError:                                       # 셀 수 없이 많은 주를 적었다 — 이미 늦은 것으로 본다
        return datetime.date.min


def flag(row, now):
    """갖출 것 한 줄에 붙일 경고: (세기, 글).
    세기 3 = 늦음 · 2 = 했는지 모름(안 했으면 늦음) · 1 = 곧(SOON일 안에 시작하거나 받아야 함) · 0 = 없음"""
    if is_met(row):
        return 0, ""
    unknown = row.get("상태") == "모름"
    last = day(row.get("마지막 날")) or day(row.get("필요한 날"))
    if last and last[0] < now:
        n = (now - last[0]).days
        return (2, f"기한 {n}일 지남, 됐는지 확인") if unknown else (3, f"기한 지남({n}일)")
    if row.get("상태") in ("시작 전", "모름"):
        when, need = ask_by(row), day(row.get("필요한 날"))
        if when is not None:
            n = (when - now).days
            if n < 0:
                return (2, f"안 했으면 {-n}일 늦음") if unknown else (3, f"지금 시작해도 {-n}일 늦음")
            if n <= SOON:
                return 1, "오늘 시작" if n == 0 else f"{n}일 안에 시작"
        elif need and (need[0] - now).days <= SOON:
            n = (need[0] - now).days                           # 걸리는 기간을 모르면 필요한 날만 본다
            if n < 0:
                return 1, f"필요한 날 {-n}일 지남"                # 마지막 날은 아직 남았다
            return 1, "오늘 필요" if n == 0 else f"{n}일 뒤 필요"
    return 0, ""


def index(data):
    """번호 → 줄(갖출 것·정할 것·자리)"""
    return {r["번호"]: r for key in ("갖출 것", "정할 것", "자리") for r in data[key]}


def unmet(row, by_no):
    """이 일이 기다리는 것 가운데 아직 못 갖춘 것"""
    return [by_no[no] for no in row.get("필요") or [] if not is_met(by_no[no])]


def blockers(data):
    """아직 못 갖춘 것마다, 그것을 기다리는 일(이을 것·작업·마일스톤). 기다리는 일이 많은 것부터."""
    by_no = index(data)
    waits = {}
    for key, rows in (("이을 것", data["이을 것"]["선"]), ("작업", data["작업"]), ("마일스톤", data["마일스톤"])):
        for row in rows:
            for item in unmet(row, by_no):
                waits.setdefault(item["번호"], []).append((key, row["이름"]))
    rows = [(by_no[no], names) for no, names in waits.items()]
    return sorted(rows, key=lambda r: (-len(r[1]), r[0]["번호"]))


def counts(rows, words):
    return {w: sum(1 for r in rows if r["상태"] == w) for w in words}


# ---------------------------------------------------------------- 그림 조각
def esc(x):
    return html.escape(str(x), quote=True)


def dot(cls):
    return f'<i class="dot {cls}"></i>'


def chip(word, cls):
    return f'<span class="st">{dot(cls)}{esc(word)}</span>'


def sub(text):
    return f'<span class="sub">{text}</span>' if text else ""


def tags(tracks):
    return "".join(f'<span class="tg"><i class="sw {T_CLS[t]}"></i>{esc(t)}</span>' for t in many(tracks))


def role_text(data, key):
    """담당 글: 이름을 적어 두었으면 '역할(이름)'"""
    out = []
    for k in many(key):
        p = data["담당"][k]
        out.append(p["역할"] + (f"({p['이름']})" if p.get("이름") else ""))
    return ", ".join(out) if out else "–"


def role(data, key):
    return esc(role_text(data, key))


def seg(count, words, classes, unit="개"):
    """굵은 나눔 막대(전체 하나를 상태로 나눔). 좁은 조각의 숫자는 범례로 보낸다."""
    total = sum(count.values())
    if not total:
        return '<p class="small">아직 없음</p>'
    blocks, keys, said = [], [], []
    for w in words:
        n = count.get(w, 0)
        wide = n / total >= 0.08
        if n:
            tip = esc(f"{w} {n}{unit} · {n / total * 100:.0f} %")
            blocks.append(f'<span class="{classes[w]}" style="flex:{n}" tabindex="0" data-tip="{tip}">{n if wide else ""}</span>')
        keys.append(f'<span>{dot(classes[w])}{esc(w)}{"" if n and wide else " " + str(n)}</span>')
        said.append(f"{w} {n}{unit}")
    label = esc(", ".join(said))
    return f'<div class="seg" role="img" aria-label="{label}">{"".join(blocks)}</div><div class="keys">{"".join(keys)}</div>'


def thin(count, words, classes):
    """가는 나눔 막대(줄마다 하나, 글 없음)"""
    return '<span class="thin">' + "".join(f'<i class="{classes[w]}" style="flex:{count[w]}"></i>' for w in words if count.get(w)) + "</span>"


def table(heads, rows, cls="plain"):
    head = "".join(f"<th>{h}</th>" for h in heads)
    rows = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="tw"><table class="{cls}"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>'


def wrap(text, width):
    """그림 속 글을 줄로 나눈다. 띄어쓰기에서 끊고, 긴 낱말은 그대로 둔다."""
    lines, line = [], ""
    for word in str(text).split():
        if line and len(line) + 1 + len(word) > width:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return lines + [line] if line else lines


# ---------------------------------------------------------------- 이을 것: 지도
BOX_W, BOX_H, GAP_X, GAP_Y, PAD = 146, 58, 52, 22, 12


def spot(node):
    return PAD + node["열"] * (BOX_W + GAP_X), PAD + node["행"] * (BOX_H + GAP_Y)


def link_map(data):
    """칸(상자)과 선(잇는 곳). 선의 모양이 상태, 선 위 번호가 표의 번호, 상자 색이 갈래."""
    nodes = {n["번호"]: n for n in data["이을 것"]["칸"]}
    lines = data["이을 것"]["선"]
    cols = max(n["열"] for n in nodes.values()) + 1
    rows = max(n["행"] for n in nodes.values()) + 1
    width = PAD * 2 + cols * BOX_W + (cols - 1) * GAP_X
    height = PAD * 2 + rows * BOX_H + (rows - 1) * GAP_Y + GAP_Y
    paths, marks, boxes = [], [], []
    for i, ln in enumerate(lines, 1):
        a, b = nodes[ln["앞"]], nodes[ln["뒤"]]
        (ax, ay), (bx, by) = spot(a), spot(b)
        if a["열"] < b["열"]:                                   # 왼쪽 → 오른쪽
            x1, y1, x2, y2 = ax + BOX_W, ay + BOX_H / 2, bx, by + BOX_H / 2
            mid = (x1 + x2) / 2
            path = f"M{x1:.0f},{y1:.0f} C{mid:.0f},{y1:.0f} {mid:.0f},{y2:.0f} {x2 - 3:.0f},{y2:.0f}"
            t = 0.5 if b["열"] - a["열"] == 1 else 0.22             # 여러 칸을 건너는 선은 번호를 앞쪽에 둔다(다른 상자를 가리지 않게)
            mx = bez(x1, mid, mid, x2, t)
            my = bez(y1, y1, y2, y2, t)
        elif a["열"] == b["열"]:                                # 같은 열: 위아래
            down = a["행"] < b["행"]
            x1 = x2 = ax + BOX_W / 2
            y1, y2 = (ay + BOX_H, by - 3) if down else (ay, by + BOX_H + 3)
            path = f"M{x1:.0f},{y1:.0f} L{x2:.0f},{y2:.0f}"
            mx, my = x1 + (20 if abs(a["행"] - b["행"]) == 1 else 0), (y1 + y2) / 2   # 바로 위아래 칸이면 번호를 옆에 둔다(짧은 선을 가리지 않게)
        else:                                                   # 오른쪽 → 왼쪽(되돌아가는 선): 상자 아래로 돌아간다
            x1, y1, x2, y2 = ax + BOX_W * 0.35, ay + BOX_H, bx + BOX_W * 0.65, by + BOX_H + 3
            low = max(y1, y2) + GAP_Y * 1.5
            path = f"M{x1:.0f},{y1:.0f} C{x1:.0f},{low:.0f} {x2:.0f},{low:.0f} {x2:.0f},{y2:.0f}"
            mx, my = (x1 + x2) / 2, bez(y1, low, low, y2, 0.5)
        cls = L_CLS[ln["상태"]]
        paths.append(f'<path class="ln {cls}" d="{path}" marker-end="url(#arrow-{cls})"/>')
        tip = esc(f"{i}. {ln['이름']} · {ln['상태']}")
        marks.append(f'<g class="mk {cls}" tabindex="0" data-tip="{tip}"><circle cx="{mx:.0f}" cy="{my:.0f}" r="11"/>'
                     f'<text x="{mx:.0f}" y="{my + 4:.0f}">{i}</text></g>')
    for n in nodes.values():
        x, y = spot(n)
        cls = T_CLS[many(n["갈래"])[0]]
        text = wrap(n["이름"], 10)[:3]
        top = y + BOX_H / 2 - (len(text) - 1) * 8 + 4
        words = "".join(f'<text x="{x + BOX_W / 2:.0f}" y="{top + j * 16:.0f}">{esc(t)}</text>' for j, t in enumerate(text))
        boxes.append(f'<g class="nd {cls}"><rect x="{x}" y="{y}" width="{BOX_W}" height="{BOX_H}" rx="9"/>{words}</g>')
    defs = "".join(f'<marker id="arrow-{c}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
                   f'<path class="ah {c}" d="M0,0 L10,5 L0,10 z"/></marker>' for c in ("r3", "r2", "r1"))
    label = f"세 갈래를 잇는 선 {len(lines)}개와 지금 상태. 아래 표와 같은 내용"
    return (f'<div class="scroll map"><svg viewBox="0 0 {width} {height:.0f}" role="img" aria-label="{label}"><defs>{defs}</defs>'
            + "".join(paths) + "".join(boxes) + "".join(marks) + "</svg></div>")


def bez(p0, p1, p2, p3, t):
    """3차 곡선 위의 점(한 축)"""
    u = 1 - t
    return u * u * u * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t * t * t * p3


def line_key():
    out = []
    for w in LINKED:
        out.append(f'<span><svg width="34" height="10" aria-hidden="true"><line class="ln {L_CLS[w]}" x1="2" y1="5" x2="32" y2="5"/></svg> {esc(w)}</span>')
    return "".join(out)


# ---------------------------------------------------------------- 시간 축 그림(마일스톤·요청 달력·작업)
def span(doc, a, b):
    """그림에 쓸 기간: '문서'에 적은 달의 첫날부터 달의 끝날까지"""
    return day(doc[a] + "-01")[0], day(doc[b])[0]


def pos(d, a, b):
    """날짜가 기간의 몇 %에 있나(0~100으로 자른다)"""
    return max(0.0, min(100.0, (d - a).days / max(1, (b - a).days) * 100))


def months(a, b):
    out, d = [], a
    while d <= b:
        out.append(d)
        d = (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    return out


def axis(a, b, now):
    """달 눈금 머리줄, 줄마다 넣을 눈금선, '오늘' 선"""
    ticks = []
    for m in months(a, b):
        year = f"&#39;{str(m.year)[2:]}년 " if (m.month == 1 or m == a) else ""
        ticks.append(f'<span class="mo" style="left:{pos(m, a, b):.2f}%">{year}{m.month}월</span>')
    inside = a <= now <= b
    if inside:
        ticks.append(f'<span class="td" style="left:{pos(now, a, b):.2f}%">오늘 {now.month}.{now.day}</span>')
    grid = "".join(f'<i class="gl" style="left:{pos(m, a, b):.2f}%"></i>' for m in months(a, b))
    line = f'<i class="now" style="left:{pos(now, a, b):.2f}%"></i>' if inside else ""
    return "".join(ticks), grid, line


def by_date(miles):
    """마일스톤을 날짜순으로 세운 번호(그림과 표가 같은 번호를 쓴다)"""
    rows = sorted(miles, key=lambda m: (day(m["날짜"])[0], m["번호"]))
    return rows, {m["번호"]: n for n, m in enumerate(rows, 1)}


def timeline(data, now):
    """마일스톤: 갈래 줄마다 번호 표지. 가까운 표지는 아랫줄로 내린다."""
    a, b = span(data["문서"], "그림 시작", "그림 끝")
    ticks, grid, line = axis(a, b, now)
    rows, order = by_date(data["마일스톤"])
    out = [f'<div class="tl"><div class="tl-h"><div></div><div class="ax">{ticks}</div></div>']
    for track in TRACKS:
        mine = [m for m in rows if many(m["갈래"])[0] == track]
        subs = []                                               # 3.2 %보다 가까우면 겹친다고 보고 아랫줄로
        for m in mine:
            x = pos(day(m["날짜"])[0], a, b)
            line_of = next((s for s in subs if x - s[-1][0] >= 3.2), None)
            if line_of is None:
                subs.append([(x, m)])
            else:
                line_of.append((x, m))
        marks = []
        for k, row in enumerate(subs):
            for x, m in row:
                d = day(m["날짜"])
                no = order[m["번호"]]
                tip = esc(f"{no}. {show(d)} {m['이름']} · {m['종류']} · {left(d, now)}")
                past = " past" if d[0] < now else ""
                marks.append(f'<span class="ms k-{KINDS.index(m["종류"])} {T_CLS[track]}{past}" style="left:{x:.2f}%;top:{6 + k * 30}px" '
                             f'tabindex="0" data-tip="{tip}"><b>{no}</b></span>')
        height = 12 + max(1, len(subs)) * 30
        out.append(f'<div class="tl-r"><div class="rl"><i class="sw {T_CLS[track]}"></i>{esc(track)}</div>'
                   f'<div class="trk" style="height:{height}px">{grid}{line}{"".join(marks)}</div></div>')
    out.append("</div>")
    return "".join(out), order


def ask_calendar(data, now):
    """요청 달력: 늦어도 시작(요청)할 날 → 필요한 날(걸리는 기간). 필요한 날이 있고 아직 못 갖춘 것만, 급한 순.
    먼저 CAL_TOP 줄만 보이고 나머지는 접어 둔다."""
    a, b = span(data["문서"], "그림 시작", "그림 끝")
    ticks, grid, line = axis(a, b, now)
    rows = [r for r in data["갖출 것"] if day(r.get("필요한 날")) and not is_met(r)]
    rows.sort(key=lambda r: (-flag(r, now)[0], ask_by(r) or day(r["필요한 날"])[0], r["번호"]))

    def block(part):
        out = [f'<div class="tl cal"><div class="tl-h"><div></div><div class="ax">{ticks}</div></div>']
        for r in part:
            need, start, last = day(r["필요한 날"]), ask_by(r), day(r.get("마지막 날"))
            level, word = flag(r, now)
            cls = R_CLS[r["상태"]]
            x2 = pos(need[0], a, b)
            bar = tail = ""
            if start is not None:
                x1 = pos(start, a, b)
                bar = f'<i class="lt {cls}" style="left:{x1:.2f}%;width:{max(0.6, x2 - x1):.2f}%"></i>'
            if last and last[0] > need[0]:
                x3 = pos(last[0], a, b)
                tail = f'<i class="tail" style="left:{x2:.2f}%;width:{x3 - x2:.2f}%"></i><i class="stop" style="left:{x3:.2f}%"></i>'
            tip = f"{r['이름']} · {r['상태']} · 필요한 날 {show(need)}"
            tip += f" · 늦어도 시작 {show((start, False))}(걸리는 기간 {r['걸리는 주']:g}주)" if start is not None else " · 걸리는 기간 모름"
            tip += (f" · 마지막 날 {show(last)}" if last else "") + (f" · {word}" if word else "")
            mark = f'<em class="fl l{level}">{esc(word)}</em>' if level else ""
            out.append(f'<div class="tl-r"><div class="rl">{dot(cls)}{esc(r["이름"])}{mark}</div>'
                       f'<div class="trk" style="height:26px" tabindex="0" data-tip="{esc(tip)}">{grid}{line}{bar}{tail}'
                       f'<i class="need {cls}" style="left:{x2:.2f}%"></i></div></div>')
        out.append("</div>")
        return "".join(out)

    page = f'<div class="tw">{block(rows[:CAL_TOP])}</div>' if rows else '<p class="small">필요한 날을 적은 것 가운데 남은 것이 없다</p>'
    if rows[CAL_TOP:]:
        page += f'<details><summary>덜 급한 {len(rows) - CAL_TOP}개 더 보기</summary><div class="tw">{block(rows[CAL_TOP:])}</div></details>'
    return page, len(rows)


def label_days(task):
    """작업 이름을 한 줄로 쓰는 데 드는 폭을 날수로 어림한 값(글자 하나 ≈ 3.3일, 여백 6일)"""
    return round(len(task["이름"]) * 3.3 + 6)


def short(task):
    """막대가 짧아 이름이 세 줄로도 안 들어가면 이름을 막대 밖으로 낸다"""
    days = (day(task["끝"])[0] - day(task["시작"])[0]).days + 1
    return days * 3 < label_days(task)


def gantt(data, now):
    """작업 계획: 갈래마다 막대. 겹치는 작업은 아랫줄로. 못 갖춘 것을 기다리면 빗금."""
    by_no = index(data)
    a, b = span(data["문서"], "작업 시작", "작업 끝")
    total = (b - a).days + 1
    ticks, grid, line = axis(a, b, now)
    out = [f'<div class="tl gt"><div class="tl-h"><div></div><div class="ax">{ticks}</div></div>']
    for track in TRACKS:
        mine = sorted((t for t in data["작업"] if t["갈래"] == track), key=lambda t: (day(t["시작"])[0], day(t["끝"])[0]))
        subs, ends = [], []                                    # 줄마다 든 작업, 그 줄이 차 있는 마지막 날
        for t in mine:
            start, end = day(t["시작"])[0], day(t["끝"])[0]
            if short(t):                                        # 짧은 막대는 이름이 막대 밖 오른쪽으로 나가므로 그만큼 자리를 잡아 둔다
                end = max(end, start + datetime.timedelta(days=label_days(t)))
            k = next((i for i, e in enumerate(ends) if e < start), None)
            if k is None:
                subs.append([t])
                ends.append(end)
            else:
                subs[k].append(t)
                ends[k] = end
        for k, row in enumerate(subs):
            bars = []
            for t in row:
                c1 = max(0, min(total - 1, (day(t["시작"])[0] - a).days)) + 1
                c2 = max(c1, min(total - 1, (day(t["끝"])[0] - a).days) + 1) + 1
                miss = unmet(t, by_no)
                tip = f"{t['이름']} · {show(day(t['시작']))}~{show(day(t['끝']))} · {role_text(data, t['누가'])}"
                tip += f" · 기다리는 것 {len(miss)}개: {', '.join(m['이름'] for m in miss)}" if miss else " · 기다리는 것 없음"
                wait = f"<em>기다리는 것 {len(miss)}개</em>" if miss else ""
                bars.append(f'<span class="tb {T_CLS[track]}{" wait" if miss else ""}{" short" if short(t) else ""}" style="grid-column:{c1}/{c2}" tabindex="0" data-tip="{esc(tip)}">'
                            f'{esc(t["이름"])}{wait}</span>')
            name = f'<i class="sw {T_CLS[track]}"></i>{esc(track)}' if k == 0 else ""
            out.append(f'<div class="tl-r"><div class="rl">{name}</div>'
                       f'<div class="trk bars" style="grid-template-columns:repeat({total},minmax(0,1fr))">{grid}{line}{"".join(bars)}</div></div>')
    out.append("</div>")
    return "".join(out)


# ---------------------------------------------------------------- 글
CSS = """
:root{color-scheme:light;--bg:#F3F4F0;--card:#FBFBF8;--ink:#18212C;--body:#3A4757;--muted:#5D6873;--line:#DADFD8;--line2:#B9C0B7;--accent:#0D6680;
--dsn:#2166B8;--dsn-t:#DCE8F7;--chk:#B5481A;--chk-t:#F6E1D6;--mbs:#127A55;--mbs-t:#D5EDE3;--all:#5D6873;--all-t:#E6E9E4;--on:#FFFFFF;
--r3:#0D5F78;--r2:#3A8FA8;--r1:#7FB4C4;--r0:#C9CFC8;--r3-ink:#FFFFFF;--r2-ink:#0B0B0B;--r1-ink:#0B0B0B;--r0-ink:#0B0B0B;
--late:#B3261E;--late-bg:#F9DEDC;--soon:#7A4B00;--soon-bg:#F2E2C4}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#12181F;--card:#1A222B;--ink:#E6EAEE;--body:#C3CBD3;--muted:#9AA6B1;--line:#2C3742;--line2:#43505E;--accent:#4FB0CC;
--dsn:#5C93E0;--dsn-t:#1B2A3E;--chk:#E2733F;--chk-t:#3A231A;--mbs:#28B095;--mbs-t:#163126;--all:#9AA6B1;--all-t:#242E38;--on:#0B0B0B;
--r3:#8FD3E6;--r2:#4FA3BC;--r1:#2F7186;--r0:#3A4652;--r3-ink:#0B0B0B;--r2-ink:#0B0B0B;--r1-ink:#FFFFFF;--r0-ink:#FFFFFF;
--late:#F2B8B5;--late-bg:#4A1F1D;--soon:#E3A845;--soon-bg:#3A2E18}}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--body);font:15px/1.65 'IBM Plex Sans KR',Pretendard,'Malgun Gothic','Apple SD Gothic Neo',sans-serif;word-break:keep-all;overflow-wrap:break-word}
main{max-width:1160px;margin:0 auto;padding:32px 16px 80px;display:flex;flex-direction:column;gap:48px}
h1,h2,h3{color:var(--ink);margin:0;line-height:1.3;text-wrap:balance}h1{font-size:30px}h2{font-size:22px}h3{font-size:16px}p{margin:0}ul{margin:0;padding-left:18px}li{margin:3px 0}b{color:var(--ink)}
.eyebrow{font-size:13px;font-weight:600;color:var(--accent)}.lead{font-size:17px;color:var(--ink);max-width:62em}.small{font-size:13.5px;color:var(--muted);font-weight:400}
section{display:flex;flex-direction:column;gap:18px;scroll-margin-top:12px}.head{display:flex;flex-direction:column;gap:6px}
nav{display:flex;flex-wrap:wrap;gap:8px}nav a{font-size:13.5px;text-decoration:none;border:1px solid var(--line2);border-radius:99px;padding:3px 12px;color:var(--ink);background:var(--card)}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;display:flex;flex-direction:column;gap:12px;min-width:0}
.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:start}.tiles{display:grid;grid-template-columns:minmax(0,1.35fr) repeat(3,minmax(0,1fr));gap:12px}
.tile{gap:6px}.tile .lb{font-size:13.5px;color:var(--muted)}.tile .v{font-size:26px;font-weight:700;color:var(--ink);line-height:1.2}.tile .v small{font-size:14px;font-weight:600;color:var(--muted);margin-left:4px}
.hero .v{font-size:48px;line-height:1.1}
i.dot{display:inline-block;flex:none;width:10px;height:10px;border-radius:50%;margin-right:6px;vertical-align:-1px}
i.dot.r3{background:var(--r3)}i.dot.r2{background:linear-gradient(90deg,var(--r2) 50%,transparent 50%);box-shadow:inset 0 0 0 2px var(--r2)}i.dot.r1{box-shadow:inset 0 0 0 2px var(--r1)}i.dot.r0{box-shadow:inset 0 0 0 2px var(--line2);border-radius:2px}
.st{display:inline-flex;align-items:center;font-size:13px;font-weight:700;color:var(--ink);white-space:nowrap}
.fl{display:inline-block;font-style:normal;font-size:12px;font-weight:700;border-radius:99px;padding:0 8px;margin-left:6px;white-space:nowrap}.fl.l3{background:var(--late-bg);color:var(--late)}.fl.l2{color:var(--late);box-shadow:inset 0 0 0 1.5px var(--late)}.fl.l1{background:var(--soon-bg);color:var(--soon)}
.fl.l3::before{content:"! "}.fl.l2::before{content:"? "}.fl.l1::before{content:"▲ "}.keys .fl,td .fl{margin-left:0}
.tg{display:inline-flex;align-items:center;font-size:13px;color:var(--body);margin-right:10px;white-space:nowrap}
.all{--c:var(--all);--t:var(--all-t)}.dsn{--c:var(--dsn);--t:var(--dsn-t)}.chk{--c:var(--chk);--t:var(--chk-t)}.mbs{--c:var(--mbs);--t:var(--mbs-t)}
i.sw{display:inline-block;flex:none;width:10px;height:10px;border-radius:2px;margin-right:5px;background:var(--c)}
.seg{display:flex;gap:2px;height:28px}.seg span{display:flex;align-items:center;padding-left:8px;font-size:13.5px;font-weight:700;border-radius:4px;min-width:0}
.seg .r3,.thin .r3{background:var(--r3);color:var(--r3-ink)}.seg .r2,.thin .r2{background:var(--r2);color:var(--r2-ink)}.seg .r1,.thin .r1{background:var(--r1);color:var(--r1-ink)}.seg .r0,.thin .r0{background:var(--r0);color:var(--r0-ink)}
.thin{display:flex;gap:2px;height:8px}.thin i{border-radius:99px;min-width:3px}
.keys{display:flex;gap:6px 16px;flex-wrap:wrap;align-items:center;font-size:13px;color:var(--body)}.keys span{white-space:nowrap;display:inline-flex;align-items:center}.keys svg{margin-right:5px}.keys .small{white-space:normal}
.meters{display:grid;grid-template-columns:max-content minmax(80px,1fr) max-content;gap:12px 14px;align-items:center;font-size:14px}.meters .nm{color:var(--ink);font-weight:600;white-space:nowrap;display:flex;align-items:center}.meters .fg{font-variant-numeric:tabular-nums;color:var(--ink);text-align:right;white-space:nowrap}
.ranks{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(60px,1fr) max-content;gap:8px 12px;align-items:center;font-size:14px}.ranks .nm{color:var(--ink)}.ranks>i{display:block;height:14px;border-radius:0 4px 4px 0;background:var(--accent);min-width:3px}.ranks .fg{font-variant-numeric:tabular-nums;color:var(--ink);white-space:nowrap}
.tw{overflow-x:auto}table.plain{border-collapse:collapse;width:100%;font-size:14px}table.plain th{text-align:left;font-size:13px;color:var(--muted);font-weight:600;padding:6px 10px;border-bottom:1.5px solid var(--line2);white-space:nowrap}table.plain td{padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}table.plain td:first-child{color:var(--ink);font-weight:600}
.sub{display:block;font-weight:400;font-size:13px;color:var(--muted)}
table.have{table-layout:fixed;min-width:760px}table.have th:nth-child(1){width:29%}table.have th:nth-child(2){width:27%}table.have th:nth-child(3){width:14%}table.have th:nth-child(4){width:16%}table.have th:nth-child(5){width:14%}table.have .sub{margin-top:3px}table.have .fl{white-space:normal;border-radius:10px}.n{white-space:nowrap}
.places{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;align-items:stretch}.place{gap:8px}.place h3{font-size:17px}.place dl{margin:0;display:grid;gap:6px}.place dt{font-size:12.5px;color:var(--muted);font-weight:600}.place dd{margin:0;font-size:14px}
.roads{display:flex;flex-direction:column;font-size:14px}.roads div{display:grid;grid-template-columns:minmax(0,1fr) 22px minmax(0,1fr) minmax(0,2.4fr);gap:8px;align-items:baseline;padding:7px 0;border-bottom:1px solid var(--line)}.roads div:last-child{border-bottom:0}.roads .ar{color:var(--muted);text-align:center}
.scroll{overflow-x:auto}.map svg{display:block;width:100%;min-width:900px;height:auto}
svg text{font-family:inherit}.nd rect{fill:var(--t);stroke:var(--c);stroke-width:1.5}.nd text{font-size:13px;font-weight:600;fill:var(--ink);text-anchor:middle}
.ln{fill:none;stroke-width:2.5}.ln.r3{stroke:var(--r3)}.ln.r2{stroke:var(--r2);stroke-dasharray:7 4}.ln.r1{stroke:var(--r1);stroke-dasharray:1 6;stroke-linecap:round;stroke-width:3}
.ah.r3{fill:var(--r3)}.ah.r2{fill:var(--r2)}.ah.r1{fill:var(--r1)}
.mk circle{stroke:var(--card);stroke-width:2}.mk.r3 circle{fill:var(--r3)}.mk.r2 circle{fill:var(--r2)}.mk.r1 circle{fill:var(--r1)}.mk text{font-size:12px;font-weight:700;text-anchor:middle}.mk.r3 text{fill:var(--r3-ink)}.mk.r2 text{fill:var(--r2-ink)}.mk.r1 text{fill:var(--r1-ink)}
.tl{display:flex;flex-direction:column;gap:4px;min-width:880px;padding-right:14px;font-size:13px}.tl-h,.tl-r{display:grid;grid-template-columns:96px minmax(0,1fr);gap:10px;align-items:center}.cal .tl-h,.cal .tl-r{grid-template-columns:300px minmax(0,1fr)}
.ax{position:relative;height:40px;border-bottom:1px solid var(--line2)}.mo{position:absolute;top:0;font-weight:600;color:var(--ink);padding-left:4px;white-space:nowrap}
.td{position:absolute;bottom:1px;font-size:11.5px;font-weight:600;color:var(--muted);padding-left:5px;white-space:nowrap;border-left:1.5px dashed var(--muted);line-height:1.4}
.rl{font-weight:700;color:var(--ink);display:flex;align-items:center;flex-wrap:wrap;line-height:1.35}.cal .rl{font-weight:600}
.trk{position:relative;border-bottom:1px solid var(--line)}.gl{position:absolute;top:0;bottom:0;width:1px;background:var(--line)}
.now{position:absolute;top:-4px;bottom:0;width:0;border-left:1.5px dashed var(--muted);z-index:1}
.ms{position:absolute;width:24px;height:24px;margin-left:-12px;display:grid;place-items:center;background:var(--c);box-shadow:0 0 0 2px var(--card);z-index:2;border-radius:50%}
.ms b{font-size:12px;color:var(--on);line-height:1}.ms.k-0{border-radius:5px;transform:rotate(45deg) scale(.9)}.ms.k-0 b{transform:rotate(-45deg)}.ms.k-2{border-radius:5px}
.ms.past{background:var(--card);box-shadow:inset 0 0 0 2px var(--c),0 0 0 2px var(--card)}.ms.past b{color:var(--ink)}
.keys .ms{position:static;display:inline-grid;margin:0 7px 0 2px;width:13px;height:13px;box-shadow:none}.keys .ms.past{box-shadow:inset 0 0 0 2px var(--c)}
.lt{position:absolute;top:9px;height:8px;border-radius:99px;z-index:1}.lt.r2{background:var(--r2)}.lt.r1{background:var(--r1)}.lt.r0{background:var(--r0)}
.need{position:absolute;top:5px;width:16px;height:16px;margin-left:-8px;border-radius:50%;box-shadow:0 0 0 2px var(--card);z-index:2}.need.r2{background:var(--r2)}.need.r1{background:var(--r1)}.need.r0{background:var(--r0)}
.tail{position:absolute;top:12.5px;height:0;border-top:1.5px dashed var(--muted)}.stop{position:absolute;top:5px;width:0;height:16px;border-left:2px solid var(--muted)}
.trk.bars{display:grid;gap:0;padding:4px 0;min-height:40px;align-items:start}
.tb{grid-row:1;min-width:0;background:var(--t);border-left:4px solid var(--c);border-radius:4px 6px 6px 4px;padding:5px 8px;margin-right:3px;font-weight:600;color:var(--ink);line-height:1.35;z-index:2;font-size:12.5px}
.tb em{display:block;font-style:normal;font-size:11.5px;font-weight:700;color:var(--soon)}.tb.short{white-space:nowrap;padding-right:0}.tb.wait{background:repeating-linear-gradient(135deg,var(--t) 0 8px,var(--card) 8px 11px);box-shadow:inset 0 0 0 1px var(--line2)}
.ask{display:grid;grid-template-columns:34px minmax(0,1.15fr) minmax(0,1fr);gap:12px 16px;padding:14px 0;border-bottom:1px solid var(--line)}.ask:last-child{border-bottom:0}.ask .n{font-size:20px;font-weight:700;color:var(--accent)}.ask b{display:block;font-size:15.5px}.ask .no{font-size:14px}
.warnbox{background:var(--soon-bg);border-radius:10px;padding:12px 16px;color:var(--ink);font-size:14.5px}
details summary{cursor:pointer;color:var(--muted);font-size:13.5px}details .tw{margin-top:10px}
details.grp{border-top:1px solid var(--line)}details.grp:first-of-type{border-top:0}
details.grp>summary{display:grid;grid-template-columns:16px 118px minmax(80px,1fr) max-content minmax(104px,max-content);gap:12px;align-items:center;padding:11px 0;list-style:none;font-size:14px;color:var(--ink)}
details.grp>summary::-webkit-details-marker{display:none}details.grp>summary::before{content:"▸";color:var(--muted)}details.grp[open]>summary::before{content:"▾"}
details.grp>summary .nm{font-weight:700}details.grp>summary .fg{font-variant-numeric:tabular-nums;white-space:nowrap}details.grp>summary .mz{display:flex;gap:4px;justify-content:flex-end}details.grp>summary .fl{margin-left:0}
details.grp .tw{margin:2px 0 16px}
.bar{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.btn{font:inherit;font-size:13px;color:var(--ink);background:var(--card);border:1px solid var(--line2);border-radius:99px;padding:3px 12px;cursor:pointer}
.grp-h{display:flex;align-items:center;flex-wrap:wrap;gap:4px 10px;font-size:15px;margin-top:16px;padding-top:16px;border-top:1.5px solid var(--line2)}.grp-h:first-child{margin-top:0;padding-top:0;border-top:0}
.tip{position:fixed;pointer-events:none;background:var(--card);color:var(--ink);border:1px solid var(--line2);border-radius:8px;padding:8px 10px;font-size:12.5px;max-width:340px;box-shadow:0 4px 14px rgba(0,0,0,.15);z-index:9;line-height:1.5}
@media (max-width:860px){details.grp>summary{grid-template-columns:16px 84px minmax(40px,1fr) max-content}details.grp>summary .mz{grid-column:2/-1;justify-content:flex-start}.two,.places{grid-template-columns:minmax(0,1fr)}.tiles{grid-template-columns:repeat(2,minmax(0,1fr))}.ask{grid-template-columns:28px minmax(0,1fr)}.ask .no{grid-column:2}h1{font-size:25px}.hero .v{font-size:40px}table.plain{min-width:680px}.roads div{grid-template-columns:minmax(0,1fr)}.roads .ar{display:none}.cal .tl-h,.cal .tl-r{grid-template-columns:200px minmax(0,1fr)}}
@media print{body{background:#fff}.card{break-inside:avoid}.tip{display:none}}
"""

JS = """
(function(){var t=document.createElement('div');t.className='tip';t.hidden=true;document.body.appendChild(t);
function put(e,x,y){t.textContent=e.getAttribute('data-tip');t.hidden=false;var w=t.offsetWidth,h=t.offsetHeight;
t.style.left=Math.max(8,Math.min(x+12,innerWidth-w-8))+'px';t.style.top=(y+18+h>innerHeight?y-h-10:y+18)+'px'}
document.addEventListener('mousemove',function(e){var m=e.target.closest&&e.target.closest('[data-tip]');if(m)put(m,e.clientX,e.clientY);else t.hidden=true});
document.addEventListener('focusin',function(e){var m=e.target.closest&&e.target.closest('[data-tip]');if(m){var r=m.getBoundingClientRect();put(m,r.left,r.bottom-14)}});
document.addEventListener('focusout',function(){t.hidden=true});
document.addEventListener('click',function(e){var b=e.target.closest&&e.target.closest('[data-open]');if(!b)return;
var d=document.getElementById(b.getAttribute('data-open')).querySelectorAll('details.grp'),on=b.getAttribute('aria-pressed')!=='true';
for(var i=0;i<d.length;i++)d[i].open=on;b.setAttribute('aria-pressed',on?'true':'false');b.textContent=on?'모두 접기':'모두 펼치기'});
addEventListener('beforeprint',function(){var d=document.querySelectorAll('details');for(var i=0;i<d.length;i++)d[i].open=true});})();
"""


def sec_top(data, now):
    doc, items, lines = data["문서"], data["갖출 것"], data["이을 것"]["선"]
    n_ready, n_link = counts(items, READY), counts(lines, LINKED)
    flags = [flag(r, now)[0] for r in items]
    coming = sorted((m for m in data["마일스톤"] if day(m["날짜"])[0] >= now), key=lambda m: day(m["날짜"])[0])
    unknown = sum(1 for d in data["정할 것"] if d["상태"] == "결과 모름")
    stamp = f"{now.year}-{now.month:02d}-{now.day:02d}"
    if coming:
        nxt = coming[0]
        next_tile = (f'<span class="v">{esc(show(day(nxt["날짜"])))}</span><span>{esc(nxt["이름"])}</span>'
                     f'<span class="small">{esc(left(day(nxt["날짜"]), now))}</span>')
    else:
        next_tile = '<span class="v">–</span><span>남은 마일스톤 없음</span>'
    head = (f'<header class="head"><span class="eyebrow">{esc(doc["제목"])} · 기준일 {stamp}</span><h1>{esc(doc["한 줄"])}</h1>'
            f'<p class="lead">{esc(doc["설명"])}</p>'
            '<nav><a href="#week">이번 2주</a><a href="#place">일하는 자리</a><a href="#link">이을 것</a><a href="#have">갖출 것</a>'
            '<a href="#when">일정</a><a href="#work">작업 계획</a><a href="#decide">정할 것</a><a href="#who">담당</a></nav></header>')
    tiles = ('<section id="top"><div class="tiles">'
             f'<div class="card tile hero"><span class="lb">갖출 것 {len(items)}개 가운데 준비됨</span><span class="v">{n_ready["준비됨"]}<small>개</small></span>{seg(n_ready, READY, R_CLS)}</div>'
             f'<div class="card tile"><span class="lb">이을 곳 {len(lines)}곳 가운데 이어짐</span><span class="v">{n_link["이어짐"]}<small>곳</small></span>{seg(n_link, LINKED, L_CLS, "곳")}</div>'
             f'<div class="card tile"><span class="lb">다음 날짜</span>{next_tile}</div>'
             f'<div class="card tile"><span class="lb">늦었거나, 안 했으면 늦는 것</span><span class="v">{flags.count(3) + flags.count(2)}<small>개</small></span>'
             f'<span>늦음 {flags.count(3)}개 · 확인할 것 {flags.count(2)}개</span>'
             f'<span>{SOON}일 안에 챙길 것 {flags.count(1)}개</span><span class="small">결과 모르는 지난 결정 {unknown}개</span></div>'
             '</div></section>')
    return head + tiles


def sec_week(data, now):
    rows = []
    for r in sorted(data["이번 2주"], key=lambda r: day(r["언제"])[0]):
        d = day(r["언제"])
        what = esc(r["할 일"]) + sub(esc(r["쓸 것"]) if r.get("쓸 것") else "")
        rows.append([f'<span class="n">{esc(show(d))}</span>' + sub(esc(left(d, now))), role(data, r["누가"]), what, esc(r["끝난 모습"])])
    return (f'<section id="week"><div class="head"><h2>이번 2주에 할 일 {len(rows)}개</h2><p>{esc(data["문서"]["이번 2주 설명"])}</p></div>'
            f'<div class="card">{table(["언제까지", "누가", "할 일", "끝난 모습"], rows)}</div></section>')


def sec_place(data):
    cards = []
    for p in data["자리"]:
        cards.append(f'<div class="card place"><h3>{esc(p["이름"])}</h3>{chip(p["상태"], R_CLS[p["상태"]])}<dl>'
                     f'<dt>하는 일</dt><dd>{esc(p["하는 일"])}</dd><dt>둘 수 있는 자료</dt><dd>{esc(p["둘 수 있는 자료"])}</dd>'
                     f'<dt>지금</dt><dd>{esc(p.get("지금") or "–")}</dd></dl></div>')
    roads = "".join(f'<div><b>{esc(r["앞"])}</b><span class="ar">→</span><b>{esc(r["뒤"])}</b><span>{esc(r["무엇"])}</span></div>' for r in data["문서"]["길"])
    return (f'<section id="place"><div class="head"><h2>일하는 자리 {len(cards)}곳과 자료가 다니는 길</h2><p>{esc(data["문서"]["자리 설명"])}</p></div>'
            f'<div class="places">{"".join(cards)}</div><div class="card"><h3>자료가 다니는 길</h3><div class="roads">{roads}</div></div></section>')


def sec_link(data):
    by_no, lines = index(data), data["이을 것"]["선"]
    n_link = counts(lines, LINKED)
    rows = []
    for i, ln in enumerate(lines, 1):
        miss, need = unmet(ln, by_no), ln.get("필요") or []
        waits = ", ".join(esc(m["이름"]) for m in miss) or "기다리는 것 없음"
        waits += sub(f"갖춘 것 {len(need) - len(miss)} / {len(need)}개") if need else ""
        rows.append([i, esc(ln["이름"]) + sub(chip(ln["상태"], L_CLS[ln["상태"]])), esc(ln["지금"]), waits,
                     role(data, ln.get("누가")) + sub(esc(show(day(ln.get("목표일"))))), esc(ln["이어졌다는 기준"])])
    tracks = "".join(f'<span><i class="sw {T_CLS[t]}"></i>{esc(t)}</span>' for t in TRACKS)
    return (f'<section id="link"><div class="head"><h2>이을 것: {len(lines)}곳 가운데 {n_link["이어짐"]}곳이 이어졌다</h2><p>{esc(data["문서"]["이을 것 설명"])}</p></div>'
            f'<div class="card">{link_map(data)}<div class="keys">{line_key()}<span class="small">선 위 번호 = 아래 표의 번호 · 상자 색 = 갈래</span>{tracks}</div></div>'
            f'<div class="card">{table(["", "잇는 곳", "지금", "이으려면 갖출 것(남은 것)", "누가 · 목표일", "이어졌다는 기준"], rows)}</div></section>')


def sec_have(data, now):
    items = data["갖출 것"]
    n_ready = counts(items, READY)
    meters = []
    for t in TRACKS:
        mine = [r for r in items if t in many(r["갈래"])]
        if mine:
            c = counts(mine, READY)
            meters.append(f'<span class="nm"><i class="sw {T_CLS[t]}"></i>{esc(t)}</span>{thin(c, READY, R_CLS)}<span class="fg">{c["준비됨"]} / {len(mine)}개</span>')
    block = blockers(data)[:8]
    top = max((len(names) for _, names in block), default=1)
    ranks = []
    for r, names in block:
        tip = esc(f"{r['이름']} · {r['상태']} · " + " / ".join(f"{k}: {n}" for k, n in names))
        ranks.append(f'<span class="nm">{dot(S_CLS[r["상태"]])}{esc(r["이름"])}</span><i style="width:{len(names) / top * 100:.0f}%" tabindex="0" data-tip="{tip}"></i><span class="fg">{len(names)}개</span>')
    cal, n_cal = ask_calendar(data, now)
    keys = "".join(f"<span>{dot(R_CLS[w])}{esc(w)}</span>" for w in READY)
    marks = ('<span><em class="fl l3">늦음</em></span><span><em class="fl l2">했는지 모름: 안 했으면 늦음</em></span>'
             f'<span><em class="fl l1">{SOON}일 안에 시작하거나 받을 것</em></span>')
    out = [f'<section id="have"><div class="head"><h2>갖출 것: {len(items)}개 가운데 {n_ready["준비됨"]}개 준비됨</h2><p>{esc(data["문서"]["갖출 것 설명"])}</p></div>',
           f'<div class="two"><div class="card"><h3>갈래별 준비 정도</h3><div class="meters">{"".join(meters)}</div><div class="keys">{keys}</div>'
           '<p class="small">한 항목을 여러 갈래가 쓰면 갈래마다 센다. 오른쪽 숫자는 준비됨 / 전체.</p></div>',
           f'<div class="card"><h3>먼저 풀 것: 이것을 기다리는 일이 많은 순</h3><div class="ranks">{"".join(ranks)}</div>'
           '<p class="small">아직 못 갖춘 항목마다, 그것이 와야 이어지거나 끝나는 일(이을 것·작업·마일스톤)을 센 수.</p></div></div>',
           f'<div class="card"><h3>요청 달력: 언제까지 시작(요청)해야 제때 갖추나 ({n_cal}개, 급한 순)</h3>{cal}<div class="keys">{marks}</div>'
           '<p class="small">막대 = 늦어도 시작(요청)할 날부터 필요한 날까지(걸리는 기간) · 동그라미 = 필요한 날 · 점선 끝 세로줄 = 넘기면 계획을 바꾸는 마지막 날. 걸리는 기간을 모르면 동그라미만 있다.</p></div>']
    groups = []
    for g in GROUPS:
        mine = [r for r in items if r["묶음"] == g]
        if not mine:
            continue
        rows, levels = [], []
        for r in mine:
            level, word = flag(r, now)
            levels.append(level)
            need, last = day(r.get("필요한 날")), day(r.get("마지막 날"))
            when = f'<span class="n">{esc(show(need))}</span>' + sub(f"마지막 {esc(show(last))}" if last else "")
            when += f'<em class="fl l{level}">{esc(word)}</em>' if level else ""
            rows.append([esc(r["이름"]) + sub(esc(r["내용"]) if r.get("내용") else ""),
                         esc(r["왜"]) + sub(f"없거나 늦으면: {esc(r['늦으면'])}"),
                         role(data, r["누구에게"]) + sub(f"챙김: {role(data, r['챙길 사람'])}" if r.get("챙길 사람") else "") + sub(tags(r["갈래"])),
                         when, chip(r["상태"], R_CLS[r["상태"]]) + sub(esc(r["메모"]) if r.get("메모") else "")])
        c = counts(mine, READY)
        count = "".join(f'<em class="fl l{lv}">{levels.count(lv)}</em>' for lv in (3, 2, 1) if levels.count(lv))
        groups.append(f'<details class="grp"><summary><span class="nm">{esc(g)}</span>{thin(c, READY, R_CLS)}'
                      f'<span class="fg">{c["준비됨"]} / {len(mine)}개</span><span class="mz">{count}</span></summary>'
                      + table(["갖출 것", "왜 필요한가", "누구에게 받나", "필요한 날", "상태"], rows, "plain have") + "</details>")
    out.append('<div class="card"><div class="bar"><h3>묶음별 목록: 줄을 누르면 펼쳐진다</h3>'
               '<button type="button" class="btn" data-open="have" aria-pressed="false">모두 펼치기</button></div>'
               f'<div>{"".join(groups)}</div><div class="keys">{keys}{marks}<span class="small">막대 오른쪽 숫자 = 준비됨 / 전체 · 알약 속 숫자 = 그런 줄의 수</span></div></div>')
    notes = [[esc(r["번호"]), esc(r["이름"]), esc(r.get("근거") or "–")] for r in items]
    out.append("<details><summary>항목별 근거(어느 글에 적혀 있나)</summary>" + table(["번호", "갖출 것", "근거"], notes) + "</details></section>")
    return "".join(out)


def sec_when(data, now):
    by_no = index(data)
    tl, order = timeline(data, now)
    rows = []
    for m in by_date(data["마일스톤"])[0]:
        d = day(m["날짜"])
        miss = unmet(m, by_no)
        waits = ", ".join(esc(x["이름"]) for x in miss) if miss else ("남은 것 없음" if m.get("필요") else "–")
        rows.append([order[m["번호"]], f'<span class="n">{esc(show(d))}</span>' + sub(esc(left(d, now))), esc(m["이름"]) + sub(esc(m["종류"])), tags(m["갈래"]),
                     esc(m["보는 것"]) + sub(f"기준: {esc(m['기준'])}" if m.get("기준") else ""), waits, esc(m.get("못 미치면") or "–")])
    keys = ('<span><span class="ms k-0 all"></span>점검</span><span><span class="ms k-1 all"></span>마감</span><span><span class="ms k-2 all"></span>결정</span>'
            '<span><span class="ms k-1 all past"></span>지난 날짜(속이 빈 표지)</span><span class="small">번호 = 아래 표의 번호(날짜순) · 달만 정한 것은 그 달 끝에 둔다</span>')
    return (f'<section id="when"><div class="head"><h2>일정: 마일스톤 {len(rows)}개</h2><p>{esc(data["문서"]["일정 설명"])}</p></div>'
            f'<div class="card"><div class="tw">{tl}</div><div class="keys">{keys}</div></div>'
            f'<div class="card">{table(["", "날짜", "마일스톤", "갈래", "보는 것", "그때까지 갖출 것 가운데 남은 것", "못 미치면"], rows)}</div></section>')


def sec_work(data, now):
    by_no = index(data)
    rows = []
    for t in sorted(data["작업"], key=lambda t: (TRACKS.index(t["갈래"]), day(t["시작"])[0], day(t["끝"])[0])):
        miss = unmet(t, by_no)
        when = f'<span class="n">{esc(show(day(t["시작"])))} ~ {esc(show(day(t["끝"])))}</span>'
        rows.append([esc(t["이름"]), tags(t["갈래"]), when, role(data, t["누가"]), esc(t["끝난 모습"]), ", ".join(esc(m["이름"]) for m in miss) or "없음"])
    return (f'<section id="work"><div class="head"><h2>작업 계획: 무엇이 와야 시작되나</h2><p>{esc(data["문서"]["작업 설명"])}</p></div>'
            f'<div class="card"><div class="tw">{gantt(data, now)}</div><p class="small">빗금 막대 = 아직 못 갖춘 것을 기다리는 작업. 무엇을 기다리는지는 아래 표의 마지막 칸.</p></div>'
            f'<div class="card">{table(["작업", "갈래", "언제", "누가", "끝난 모습", "기다리는 것(아직 못 갖춘 것)"], rows)}</div></section>')


def sec_decide(data, now):
    by_no = index(data)
    notes = {"미정": "지금 정할 것", "결과 모름": "정하기로 한 날이 지났거나 결과가 기록에 없다. 확인해서 상태를 고친다", "정함": "정한 것"}
    out, n = [], 0
    for state in ("미정", "결과 모름", "정함"):
        mine = [d for d in data["정할 것"] if d["상태"] == state]
        if not mine:
            continue
        out.append(f'<h3 class="grp-h">{chip(state, D_CLS[state])}<span>{len(mine)}개</span><span class="small">{esc(notes[state])}</span></h3>')
        for d in mine:
            n += 1
            until = day(d.get("언제까지"))
            when = f"{show(until)} · {left(until, now)}" if until else "기한 없음"
            tied = ", ".join(esc(by_no[no]["이름"]) for no in d.get("딸린 것") or [])
            out.append(f'<div class="ask"><span class="n">{n}</span><div><b>{esc(d["이름"])}</b>{esc(d["내용"])}'
                       f'<span class="sub">{role(data, d["누가"])} · {esc(when)}</span></div>'
                       f'<div class="no">답이 없으면: {esc(d["답이 없으면"])}' + sub(f"정해지면 함께 고칠 줄: {tied}" if tied else "") + "</div></div>")
    return (f'<section id="decide"><div class="head"><h2>정할 것 {n}개</h2><p>{esc(data["문서"]["정할 것 설명"])}</p></div>'
            f'<div class="card" style="gap:0">{"".join(out)}</div></section>')


def sec_who(data):
    load_of = {k: [0, 0, 0] for k in data["담당"]}
    for r in data["갖출 것"]:
        for k in many(r["누구에게"]):
            load_of[k][0] += 0 if is_met(r) else 1
    for t in data["작업"]:
        for k in many(t["누가"]):
            load_of[k][1] += 1
    for d in data["정할 것"]:
        for k in many(d["누가"]):
            load_of[k][2] += 0 if is_met(d) else 1
    rows = []
    for k, p in data["담당"].items():
        give, work, decide = load_of[k]
        rows.append([esc(p["역할"]), esc(p.get("이름") or "–"), esc(p.get("소속") or "–"), esc(p.get("하는 일") or "–"), f"{give}개", f"{work}개", f"{decide}개"])
    return (f'<section id="who"><div class="head"><h2>담당 {len(rows)}역할: 이름과 소속은 자료 파일에서 채운다</h2><p>{esc(data["문서"]["담당 설명"])}</p></div>'
            f'<div class="card">{table(["역할", "이름", "소속", "하는 일", "줄 것(남은 것)", "맡은 작업", "정할 것(남은 것)"], rows)}</div>'
            f'<p class="warnbox">{esc(data["문서"]["맺음"])}</p></section>')


# ---------------------------------------------------------------- 역할별 요청서 초안(파일로만 쓴다)
def safe(name):
    """파일 이름에 쓸 수 없는 글자를 바꾼다"""
    return "".join("_" if ch in '\\/:*?"<>|' else ch for ch in str(name)).strip(" .") or "이름없음"


def cell(text):
    """마크다운 표 칸에 넣을 글"""
    return str(text).replace("|", "/").replace("\n", " ")


def generated(path):
    """이 생성기가 만든 파일인가. 첫 줄의 표시로 안다(읽을 수 없으면 사람 것으로 본다)."""
    try:
        return path.read_text(encoding="utf-8").splitlines()[:1] == [MARK]
    except (OSError, UnicodeDecodeError):
        return False


def asks(data, now, folder=None, kept=None):
    """역할마다 요청서 초안(.md) 한 장: 그 역할에게 받을 것, 정해 달라고 할 것, 이번 2주에 부탁할 일, 맡은 작업.
    파일만 쓴다(보내지 않는다). 첫 줄의 표시가 있는 파일만 새로 쓰고 지운다. 표시를 지운 파일은 사람이 고친 것이라 그대로 두고 kept 에 담는다."""
    folder = pathlib.Path(folder or ASKS)
    folder.mkdir(parents=True, exist_ok=True)
    by_no, doc = index(data), data["문서"]
    sender = doc.get("보내는 쪽")
    stamp = f"{now.year}-{now.month:02d}-{now.day:02d}"
    far = datetime.date.max
    made = []
    for key, p in data["담당"].items():
        give = sorted((r for r in data["갖출 것"] if key in many(r["누구에게"]) and not is_met(r)),
                      key=lambda r: ((day(r.get("필요한 날")) or (far,))[0], r["번호"]))
        decide = [d for d in data["정할 것"] if key in many(d["누가"]) and not is_met(d)]
        week = sorted((w for w in data["이번 2주"] if key in many(w["누가"])), key=lambda w: day(w["언제"])[0])
        tasks = sorted((t for t in data["작업"] if key in many(t["누가"])), key=lambda t: day(t["시작"])[0])
        if not (give or decide or week or tasks):
            continue
        mine = key == sender
        out = [MARK, "", f"# {role_text(data, key)}: " + ("직접 챙길 것" if mine else "요청서 초안"), "",
               f"- 기준일 {stamp} · '{doc['제목']}'에서 뽑음" + (f" · 보내는 쪽: {role_text(data, sender)}" if sender and not mine else ""),
               "- 초안이다. 어디에도 자동으로 보내지지 않는다. 보내기 전에 받는 사람, 날짜, 문구를 확인한다."]
        if give:
            out += ["", f"## {'갖출 것' if mine else '부탁드릴 것'} {len(give)}개 (필요한 날이 빠른 순)", "",
                    "| | 무엇 | 필요한 날 | 넘기면 계획을 바꾸는 날 | 쓰는 갈래 |", "|---|---|---|---|---|"]
            whens = []
            for i, r in enumerate(give, 1):
                need, last = day(r.get("필요한 날")), day(r.get("마지막 날"))
                whens.append(f"{show(need)} ({left(need, now)})" if need else "정하지 않음")
                out.append(f"| {i} | {cell(r['이름'])} | {whens[-1]} | {show(last)} | {', '.join(many(r['갈래']))} |")
            for i, r in enumerate(give, 1):
                last, word = day(r.get("마지막 날")), flag(r, now)[1]
                out += ["", f"### {i}. {r['이름']}"]
                if r.get("내용"):
                    out.append(f"- 무엇: {r['내용']}")
                out.append(f"- 왜 필요한가: {r['왜']}")
                out.append(f"- 필요한 날: {whens[i - 1]}" + (f" · 넘기면 계획을 바꾸는 날 {show(last)}" if last else "") + (f" · {word}" if word else ""))
                out.append(f"- 없거나 늦으면: {r['늦으면']}")
                out.append(f"- 지금 아는 상태: {r['상태']}" + (f" ({r['메모']})" if r.get("메모") else ""))
                others = [k for k in many(r["누구에게"]) if k != key]
                if others:
                    out.append(f"- 함께 받는 곳: {role_text(data, others)}")
                if not mine:
                    out.append("- 답: 줄 수 있는 날 ______ · 어려우면 까닭 ______")
        if decide:
            out += ["", f"## {'정할 것' if mine else '정해 주실 것'} {len(decide)}개"]
            for i, d in enumerate(decide, 1):
                until = day(d.get("언제까지"))
                out += ["", f"### {i}. {d['이름']}", f"- 내용: {d['내용']}",
                        f"- 언제까지: {show(until)} ({left(until, now)})" if until else "- 언제까지: 기한 없음",
                        f"- 지금 상태: {d['상태']}", f"- 답이 없으면: {d['답이 없으면']}"]
        if week:
            out += ["", f"## 이번 2주에 {'할 일' if mine else '부탁드릴 일'}", ""]
            for w in week:
                out.append(f"- {show(day(w['언제']))}까지: {w['할 일']} → 끝난 모습: {w['끝난 모습']}" + (f" (쓸 것: {w['쓸 것']})" if w.get("쓸 것") else ""))
        if tasks:
            out += ["", f"## {'맡은 작업' if mine else '맡으실 작업'}", "", "| 작업 | 갈래 | 언제 | 끝난 모습 | 기다리는 것(아직 못 갖춘 것) |", "|---|---|---|---|---|"]
            for t in tasks:
                miss = ", ".join(m["이름"] for m in unmet(t, by_no)) or "없음"
                out.append(f"| {cell(t['이름'])} | {t['갈래']} | {show(day(t['시작']))} ~ {show(day(t['끝']))} | {cell(t['끝난 모습'])} | {cell(miss)} |")
        path = folder / (safe(p["역할"]) + ".md")
        if path.exists() and not generated(path):
            if kept is not None:
                kept.append(path)
            continue
        path.write_bytes(("\n".join(out) + "\n").encode("utf-8"))          # write_text 의 newline 은 파이썬 3.10 부터 있다
        made.append(path)
    for old in folder.glob("*.md"):
        if old not in made and generated(old):
            old.unlink()
    return made


def body(data, now):
    return "".join([sec_top(data, now), sec_week(data, now), sec_place(data), sec_link(data), sec_have(data, now),
                    sec_when(data, now), sec_work(data, now), sec_decide(data, now), sec_who(data)])


def build(data=None, now=None, out=None):
    data = data if data is not None else load()
    now = now or today()
    out = pathlib.Path(out or OUT)
    page = ('<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(data["문서"]["제목"])}</title><style>{CSS}</style></head><body><main>{body(data, now)}</main><script>{JS}</script></body></html>')
    out.write_text(page, encoding="utf-8")
    return out


def main(argv):
    try:
        data = load()
        if "--check" in argv:
            print(f"자료 검사 통과: 갖출 것 {len(data['갖출 것'])}개 · 이을 것 {len(data['이을 것']['선'])}곳 · 마일스톤 {len(data['마일스톤'])}개 · "
                  f"작업 {len(data['작업'])}개 · 정할 것 {len(data['정할 것'])}개")
            return 0
        now = today()
        out = build(data, now)
        kept = []
        notes = asks(data, now, kept=kept)
    except Wrong as e:
        print("자료를 고쳐야 한다:\n" + str(e), file=sys.stderr)
        return 1
    print(out, f"{out.stat().st_size / 1024:.0f} KB")
    print(f"요청서 초안 {len(notes)}개: {ASKS}" + (f" (손으로 고친 {len(kept)}개는 그대로 둠: {', '.join(k.name for k in kept)})" if kept else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
