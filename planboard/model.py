# -*- coding: utf-8 -*-
"""계획 자료의 틀: 어떤 종류가 있고, 종류마다 어떤 칸이 있으며, 무엇과 무엇을 이을 수 있나.

자료 파일은 준비 현황판의 준비_자료.json 그대로다. 작업판이 더하는 것은 세 가지뿐이다.
  · '이번 2주' 줄의 번호(주-1 …)       다른 것과 이을 수 있게
  · '더한 것'                          틀에 없는 것(메모·agent·도구·프로그램 …)
  · '이음'                             틀에 자리가 없는 자유로운 연결
"""
import calendar
import datetime
import re

TRACKS = ("함께", "가상설계", "가상검정", "MBSE")
READY = ("준비됨", "진행 중", "시작 전", "모름")
LINKED = ("이어짐", "자리만 있음", "시작 전")
DECIDED = ("정함", "미정", "결과 모름")
GROUPS = ("장비", "이용권", "프로그램·환경", "저장소·DB", "로컬 모델·GPU", "보안·승인", "받을 자료", "사람")
MILE_KINDS = ("점검", "마감", "결정")
GROUP_HEAD = {"장비": "장비", "이용권": "이용권", "프로그램·환경": "환경", "저장소·DB": "저장", "로컬 모델·GPU": "모델",
              "보안·승인": "보안", "받을 자료": "자료", "사람": "사람"}
BLANK = "아직 적지 않음"                    # 빨리 더할 때 꼭 있어야 하는 칸에 넣어 두는 말(제안이 채우라고 알려 준다)
ADDED_KINDS = ("메모", "agent", "도구", "프로그램", "일의 흐름")


class Wrong(Exception):
    """자료나 요청이 틀렸을 때. 글은 고칠 사람이 읽는다."""


def many(x):
    """낱값이든 목록이든 목록으로(파일에 손으로 적은 수·참 거짓도 낱값으로 본다)"""
    return [x] if isinstance(x, (str, int, float)) and x is not False and x != 0 else list(x or [])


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
    raise Wrong(f"{where + ': ' if where else ''}날짜 '{text}'를 읽지 못했다. 2027-01-15, 또는 달만 2027-01 로 적는다")


def iso(d):
    return f"{d.year:04d}-{d.month:02d}-{d.day:02d}"


# 칸 = (열쇠, 화면 이름, 꼴, 고를 것)   꼴: 글 · 긴글 · 날 · 달 · 수 · 고름 · 여럿 · 담당 · 칸 · 표
def _f(key, kind="글", options=None, label=None, need=False, one=False):
    return {"열쇠": key, "이름": label or key, "꼴": kind, "고를 것": list(options or []), "꼭": need, **({"하나": True} if one else {})}      # 하나 = 담당을 한 곳만 고른다


KINDS = {
    "갖출 것": {"줄": "갖출 것", "머리": None, "이름 칸": "이름", "상태 말": READY, "연결 칸": None, "칸": [
        _f("이름", need=True), _f("묶음", "고름", GROUPS, need=True), _f("상태", "고름", READY, need=True),
        _f("갈래", "여럿", TRACKS, "쓰는 갈래", True), _f("누구에게", "담당", label="누구에게 받나", need=True),
        _f("필요한 날", "날"), _f("마지막 날", "날", label="마지막 날(넘기면 계획을 바꾼다)"), _f("걸리는 주", "수", label="받는 데 걸리는 주"),
        _f("시작한 날", "날", label="시작(요청)한 날"), _f("내용", "긴글"), _f("왜", "긴글", label="왜 필요한가", need=True),
        _f("늦으면", "긴글", label="없거나 늦으면", need=True), _f("메모", "긴글"), _f("근거", "긴글")],
        "차례": ["번호", "묶음", "이름", "내용", "갈래", "왜", "누구에게", "필요한 날", "마지막 날", "걸리는 주", "상태", "메모", "늦으면", "근거"]},
    "이을 곳": {"줄": "이을 것/선", "머리": "선", "이름 칸": "이름", "상태 말": LINKED, "연결 칸": "필요", "칸": [
        _f("이름", need=True), _f("앞", "칸", label="앞 상자", need=True), _f("뒤", "칸", label="뒤 상자", need=True),
        _f("상태", "고름", LINKED, need=True), _f("누가", "담당"), _f("목표일", "날"),
        _f("지금", "긴글", need=True), _f("이어졌다는 기준", "긴글", need=True)],
        "차례": ["번호", "이름", "앞", "뒤", "상태", "지금", "이어졌다는 기준", "누가", "목표일", "필요"]},
    "칸": {"줄": "이을 것/칸", "머리": "칸", "이름 칸": "이름", "상태 말": None, "연결 칸": None, "칸": [
        _f("이름", need=True), _f("갈래", "고름", TRACKS, need=True), _f("열", "수", label="왼쪽부터 몇째(0부터)", need=True),
        _f("행", "수", label="위에서 몇째(0부터)", need=True)],
        "차례": ["번호", "이름", "갈래", "열", "행"]},
    "마일스톤": {"줄": "마일스톤", "머리": "날", "이름 칸": "이름", "상태 말": None, "연결 칸": "필요", "칸": [
        _f("이름", need=True), _f("날짜", "날", need=True), _f("종류", "고름", MILE_KINDS, need=True),
        _f("갈래", "여럿", TRACKS, need=True), _f("보는 것", "긴글", need=True), _f("기준", "긴글"), _f("못 미치면", "긴글")],
        "차례": ["번호", "날짜", "이름", "갈래", "종류", "보는 것", "기준", "못 미치면", "필요"]},
    "작업": {"줄": "작업", "머리": "작업", "이름 칸": "이름", "상태 말": None, "연결 칸": "필요", "칸": [
        _f("이름", need=True), _f("갈래", "고름", TRACKS, need=True), _f("시작", "날", need=True), _f("끝", "날", need=True),
        _f("누가", "담당", need=True), _f("끝난 모습", "긴글", need=True)],
        "차례": ["번호", "갈래", "이름", "시작", "끝", "누가", "끝난 모습", "필요"]},
    "정할 것": {"줄": "정할 것", "머리": "결정", "이름 칸": "이름", "상태 말": DECIDED, "연결 칸": "딸린 것", "칸": [
        _f("이름", need=True), _f("상태", "고름", DECIDED, need=True), _f("누가", "담당", label="누가 정하나", need=True),
        _f("언제까지", "날"), _f("내용", "긴글", need=True), _f("답이 없으면", "긴글", need=True)],
        "차례": ["번호", "이름", "내용", "누가", "언제까지", "답이 없으면", "상태", "딸린 것"]},
    "자리": {"줄": "자리", "머리": "자리", "이름 칸": "이름", "상태 말": READY, "연결 칸": None, "칸": [
        _f("이름", need=True), _f("상태", "고름", READY, need=True), _f("하는 일", "긴글", need=True),
        _f("둘 수 있는 자료", "긴글", need=True), _f("지금", "긴글")],
        "차례": ["번호", "이름", "하는 일", "둘 수 있는 자료", "상태", "지금"]},
    "이번 2주": {"줄": "이번 2주", "머리": "주", "이름 칸": "할 일", "상태 말": None, "연결 칸": None, "칸": [
        _f("할 일", "긴글", need=True), _f("언제", "날", label="언제까지", need=True), _f("누가", "담당", need=True),
        _f("끝난 모습", "긴글", need=True), _f("쓸 것")],
        "차례": ["번호", "언제", "누가", "할 일", "끝난 모습", "쓸 것"]},
    "담당": {"줄": "담당", "머리": None, "이름 칸": "역할", "상태 말": None, "연결 칸": None, "칸": [
        _f("역할", need=True), _f("이름"), _f("소속"), _f("하는 일", "긴글")],
        "차례": ["역할", "이름", "소속", "하는 일"]},
    "더한 것": {"줄": "더한 것", "머리": "더함", "이름 칸": "이름", "상태 말": None, "연결 칸": None, "칸": [
        _f("이름", need=True), _f("종류", "글", ADDED_KINDS, need=True), _f("상태"), _f("갈래", "여럿", TRACKS), _f("날짜", "날"),
        _f("누가", "담당"), _f("내용", "긴글"), _f("카드", label="아카이브 카드")],
        "차례": ["번호", "종류", "이름", "내용", "상태", "갈래", "날짜", "누가", "카드"]},
    "이음": {"줄": "이음", "머리": "이음", "이름 칸": None, "상태 말": None, "연결 칸": None, "칸": [
        _f("뜻"), _f("메모", "긴글")], "차례": ["번호", "앞", "뒤", "뜻", "메모"]},
    "문서": {"줄": "문서", "머리": None, "이름 칸": "제목", "상태 말": None, "연결 칸": None, "칸": [
        _f("제목", need=True), _f("한 줄", need=True), _f("설명", "긴글", need=True), _f("보내는 쪽", "담당", label="요청서를 보내는 쪽", one=True),
        _f("그림 시작", "달", need=True), _f("그림 끝", "달", need=True), _f("작업 시작", "달", need=True), _f("작업 끝", "달", need=True),
        _f("이번 2주 설명", "긴글", need=True), _f("자리 설명", "긴글", need=True), _f("길", "표", ["앞", "뒤", "무엇"], "자리 사이의 길", True),
        _f("이을 것 설명", "긴글", need=True), _f("갖출 것 설명", "긴글", need=True), _f("일정 설명", "긴글", need=True),
        _f("작업 설명", "긴글", need=True), _f("정할 것 설명", "긴글", need=True), _f("담당 설명", "긴글", need=True), _f("맺음", "긴글", need=True)],
        "차례": []},
}
NEEDS = ("이을 곳", "마일스톤", "작업")            # '필요'(기다리는 것) 목록이 있는 종류
NEEDABLE = ("갖출 것", "정할 것", "자리")           # '필요'에 넣을 수 있는 종류
FOLLOWABLE = ("갖출 것", "자리")                   # 정할 것의 '딸린 것'에 넣을 수 있는 종류
LINK_KEYS = ("필요", "딸린 것")
_ID = re.compile(r"(.*)-([0-9]+)")


def rows(data, kind):
    """그 종류의 줄 목록(담당은 묶음, 문서는 한 줄짜리 목록)"""
    if kind == "이을 곳":
        return data["이을 것"]["선"]
    if kind == "칸":
        return data["이을 것"]["칸"]
    if kind == "문서":
        return [data["문서"]]
    if kind == "담당":
        return list(data["담당"].values())
    return data.get(KINDS[kind]["줄"]) or []


def ident(kind, row, key=None):
    if kind == "문서":
        return "문서"
    if kind == "담당":
        return "담당/" + key
    return row.get("번호")


def index(data):
    """번호 → (종류, 줄). 담당은 '담당/줄임말', 문서는 '문서'"""
    out = {"문서": ("문서", data["문서"])}
    for key, row in data["담당"].items():
        out["담당/" + key] = ("담당", row)
    for kind in KINDS:
        if kind in ("문서", "담당"):
            continue
        for row in rows(data, kind):
            if row.get("번호"):
                out[row["번호"]] = (kind, row)
    return out


def name_of(kind, row):
    if kind == "이음":
        return f"{row.get('앞')} → {row.get('뒤')}"
    return str(row.get(KINDS[kind]["이름 칸"]) or "")


def label(data, no, idx=None):
    """번호 → 사람이 읽는 이름(없는 번호면 번호 그대로)"""
    idx = idx if idx is not None else index(data)
    if no not in idx:
        return str(no)
    return name_of(*idx[no]) or str(no)


def slot(kind_a, kind_b):
    """앞(먼저 있어야 하는 것) → 뒤(기다리는 것)를 자료의 어느 자리에 적나"""
    if kind_b in NEEDS and kind_a in NEEDABLE:
        return "필요"
    if kind_a == "정할 것" and kind_b in FOLLOWABLE:
        return "딸린 것"
    return "이음"


def edges(data, idx=None):
    """모든 연결: {'앞', '뒤', '어디'(필요·딸린 것·이음), '번호'·'뜻'·'메모'(자유 이음만)}"""
    out = []
    for kind in NEEDS:
        for row in rows(data, kind):
            for a in row.get("필요") or []:
                out.append({"앞": a, "뒤": row["번호"], "어디": "필요"})
    for row in data["정할 것"]:
        for b in row.get("딸린 것") or []:
            out.append({"앞": row["번호"], "뒤": b, "어디": "딸린 것"})
    for e in data.get("이음") or []:
        out.append({"앞": e.get("앞"), "뒤": e.get("뒤"), "어디": "이음", "번호": e.get("번호"), "뜻": e.get("뜻") or "", "메모": e.get("메모") or ""})
    return out


def next_id(data, head, taken=()):
    """그 머리말의 다음 번호(장비-7 …). taken = 이번에 이미 쓰기로 한 번호들"""
    used = set(index(data)) | set(taken)
    n = 0
    for no in used:
        m = _ID.fullmatch(str(no))
        if m and m.group(1) == head:
            n = max(n, int(m.group(2)))
    return f"{head}-{n + 1}"


def head_of(kind, values):
    if kind == "갖출 것":
        group = values.get("묶음")
        if not isinstance(group, str) or group not in GROUP_HEAD:
            raise Wrong(f"묶음 '{group}'는 {' · '.join(GROUPS)} 가운데 하나여야 한다")
        return GROUP_HEAD[group]
    return KINDS[kind]["머리"]


def new_row(kind, values, no):
    """새 줄: 칸 차례를 맞추고, 연결 칸은 빈 목록으로 둔다. 틀에 없는 칸은 뒤에 붙인다."""
    spec = KINDS[kind]
    row = {}
    for key in spec["차례"]:
        if key == "번호":
            row["번호"] = no
        elif key in LINK_KEYS:
            row[key] = []
        elif key in values:
            row[key] = values[key]
        elif kind == "갖출 것" and key in ("내용", "필요한 날", "마지막 날", "걸리는 주", "메모", "근거"):
            row[key] = ""
    for key, value in values.items():
        if key not in row and key not in LINK_KEYS and key != "번호":
            row[key] = value
    return row


def fill_ids(data):
    """'이번 2주' 줄에 번호가 없으면 붙인다(주-1 …). 붙였으면 True"""
    changed = False
    for i, row in enumerate(list(data.get("이번 2주") or [])):
        if not row.get("번호"):
            data["이번 2주"][i] = {"번호": next_id(data, "주"), **row}
            changed = True
    return changed


def shape_check(data):
    """줄이 목록이 아니거나 번호·담당이 글이 아니면 화면이 열리지 않는다. 다른 검사보다 먼저 본다."""
    bad = []
    parts = [(kind, data.get(KINDS[kind]["줄"])) for kind in KINDS if kind not in ("문서", "담당", "이을 곳", "칸")]
    inner = data.get("이을 것")
    if isinstance(inner, dict):
        parts += [("이을 것의 칸", inner.get("칸")), ("이을 것의 선", inner.get("선"))]
    elif inner is not None:
        bad.append("'이을 것'은 '칸'과 '선'의 묶음({ })이어야 한다")
    for name, got in parts:
        if got is None:
            continue
        if not isinstance(got, list) or any(not isinstance(row, dict) for row in got):
            bad.append(f"'{name}'은(는) 줄({{ }})의 목록([ ])이어야 한다")
            continue
        for i, row in enumerate(got, 1):
            if row.get("번호") is not None and not isinstance(row["번호"], str):
                bad.append(f"{name} {i}번째: '번호'는 글이어야 한다(따옴표 안에 적는다)")
            for key in LINK_KEYS:
                if row.get(key) and not isinstance(row[key], list):
                    bad.append(f"{name} {i}번째: '{key}'는 번호의 목록([ ])이어야 한다")
            for key in ("누가", "누구에게", "챙길 사람"):
                who = row.get(key)
                if who is not None and not isinstance(who, str) and not (isinstance(who, list) and all(isinstance(w, str) for w in who)):
                    bad.append(f"{name} {i}번째: '{key}'는 담당의 줄임말(글)이거나 그 목록이어야 한다")
    who = data.get("담당")
    for key, row in who.items() if isinstance(who, dict) else ():
        if isinstance(row, dict) and row.get("역할") is not None and not isinstance(row["역할"], str):
            bad.append(f"담당 '{key}': '역할'은 글이어야 한다(따옴표 안에 적는다)")
    if bad:
        raise Wrong("\n".join(bad))


def extra_check(data):
    """준비 현황판의 검사가 보지 않는 것: 이번 2주의 번호, 더한 것, 자유 이음"""
    bad, seen = [], {}
    for no, (kind, _row) in index(data).items():
        seen[no] = kind
    count = {}
    for kind in KINDS:
        if kind in ("문서", "담당"):
            continue
        for row in rows(data, kind):
            if row.get("번호"):
                count[row["번호"]] = count.get(row["번호"], 0) + 1
    for no, n in count.items():
        if n > 1:
            bad.append(f"번호 '{no}'가 {n}번 나온다")
    who = data["담당"]
    for i, row in enumerate(data.get("더한 것") or [], 1):
        where = f"더한 것 {i}번째({row.get('번호') or row.get('이름') or '?'})"
        for key in ("번호", "이름", "종류"):
            if not row.get(key):
                bad.append(f"{where}: '{key}'가 비었다")
        for t in many(row.get("갈래")):
            if t not in TRACKS:
                bad.append(f"{where}: 갈래 '{t}'는 {' · '.join(TRACKS)} 가운데 하나여야 한다")
        for name in many(row.get("누가")):
            if name not in who:
                bad.append(f"{where}: 누가 '{name}'가 '담당'에 없다")
        try:
            day(row.get("날짜"), f"{where} '날짜'")
        except Wrong as e:
            bad.append(str(e))
    pairs = set()
    for i, row in enumerate(data.get("이음") or [], 1):
        where = f"이음 {i}번째({row.get('번호') or '?'})"
        if not row.get("번호"):
            bad.append(f"{where}: '번호'가 없다")
        for key in ("앞", "뒤"):
            if row.get(key) not in seen or row.get(key) == "문서":
                bad.append(f"{where}: {key} '{row.get(key)}'가 자료에 없다")
        if row.get("앞") == row.get("뒤"):
            bad.append(f"{where}: 앞과 뒤가 같다")
        pair = (row.get("앞"), row.get("뒤"), row.get("뜻") or "")
        if pair in pairs:
            bad.append(f"{where}: 같은 이음이 두 번 있다")
        pairs.add(pair)
    if bad:
        raise Wrong("\n".join(bad))
