# -*- coding: utf-8 -*-
"""설치 없이 여는 한 파일 판: 화면(web/)과 계획 자료를 HTML 하나에 담는다.

    python -X utf8 -m planboard onefile              → 프로젝트 폴더의 AX_계획작업판.html
    python -X utf8 -m planboard onefile --out 파일

· 파이썬도 서버도 없이 더블클릭으로 열린다. 서버가 하던 셈은 web/local.js 가 브라우저 안에서 한다.
· 표(종류 · 칸 · 상태 말 · 글 읽기 낱말과 식)는 여기서 파이썬 것을 그대로 넣는다 — local.js 에는 셈만 있다.
· 이 HTML 에는 밖으로 보내는 코드가 없다. 머리의 규칙(CSP)도 인터넷 요청 · 바깥 그림과 틀 · 폼 보내기와, 여기 든 것 말고 다른 스크립트를 막는다.
· 들어가는 것은 만든 때의 계획과 설계 카드(카드마다 마지막 판)다. 기록 · 제안의 상태 · 풀 것 · 계획 사진은 넣지 않는다.
"""
import base64
import hashlib
import json
import pathlib
import re

from . import __version__, archive, brief, graph, jsonfmt, model, monitor, parse, paths, server, suggest, voice
from . import store as st
from .model import Wrong

NAME = "AX_계획작업판.html"
MARK = "planboard-onefile"                                # 만든 HTML 을 알아보는 말
SCRIPTS = ("view3d.js", "local.js", "app.js")             # 이 차례로 돈다
NO_VOICE = "이 파일에는 녹음 받아쓰기가 없다(완전한 판에서, 받아쓰기 프로그램이 있는 PC만 된다). " + voice.WIN_H
LOCAL = re.compile(r"[A-Za-z]:[\\/](?:[^\\/\n\"'`<>|(),:]+[\\/])*([^\\/\s\"'`<>|(),:]+)[\\/]?")      # 이 PC 의 폴더 자리 → 맨 끝 이름


def tables():
    """화면 뒤의 셈이 쓰는 표. 값은 모두 파이썬 쪽에서 가져온다(두 곳에 적지 않는다)."""
    mod = st.prep()
    if not mod:
        raise Wrong("준비 현황판 생성기(_plan/tracks3/prep/build_prep.py)가 없어 만들지 못한다")
    return {
        "틀": model.KINDS, "연결 칸": model.LINK_KEYS, "갈래": model.TRACKS, "갖춘 말": model.READY, "이은 말": model.LINKED, "정한 말": model.DECIDED,
        "묶음": model.GROUPS, "날 종류": model.MILE_KINDS, "묶음 머리": model.GROUP_HEAD, "빈칸 말": model.BLANK, "더한 것 종류": model.ADDED_KINDS,
        "기다리는 종류": model.NEEDS, "기다려지는 종류": model.NEEDABLE, "딸리는 종류": model.FOLLOWABLE,
        "맨 위": st.TOP, "사람 칸": st.PEOPLE_KEYS, "시킬 일": st.PUBLIC, "바뀜 차례": st.ORDER, "비면 지우는 목록": st.SPARE,
        "문서 칸": mod.DOC_KEYS, "곧 경고": mod.SOON, "곧 제안": suggest.SOON, "방금 날수": suggest.FRESH_DAYS, "세기 이름": suggest.LEVEL,
        "날짜 칸": graph.DATE_KEYS, "한눈 차례": brief.KIND_ORDER, "부르는 이름": brief.CALL, "한 줄 너비": jsonfmt.WIDTH, "활동 상태": monitor.STATE_NAME,
        "설정": server.SETTINGS, "받아쓰기 까닭": NO_VOICE,
        "글": {"찾는 종류": parse.MATCH_KINDS, "대표 날짜": parse.MAIN_DATE, "더함 말": parse.ADD_WORDS, "끊는 말": parse.CUT, "잇는 말": parse.LINK,
              "지우는 말": parse.DELETE, "상태 말": parse.STATUS, "종류 말": parse.KIND_WORD, "칸 이름": parse.FIELDS, "된 말": parse.DONE, "끝낸 말": parse.FINISHED,
              "기간": {re.sub(r"\s", "", w): n for w, n in parse.SPAN_WORDS},
              "식": {"세는 말": parse.COUNT.pattern, "기간 말": parse.SPAN.pattern, "몇 주일": parse.WEEKS.pattern, "맡는 말": parse.OWNER.pattern, "더함 꼬리": parse.TAIL.pattern, "더함 머리": parse.HEAD.pattern,
                    "이어 말함": parse.CARRY.pattern, "아니라는 말": parse.NOT.pattern, "하지 말라는 말": parse.DONT.pattern, "그만두는 말": parse.HOLD.pattern, "아직인 말": parse.LATER.pattern, "맨 이름씨": parse.BARE.pattern, "메모 비움": parse.EMPTY.pattern, "묻는 말": parse.ASKS.pattern,
                    "부탁하는 말": parse.PLEASE.pattern, "적은 글": parse.WRITTEN.pattern, "바꿔 적기": parse.REWRITE.pattern, "지난 일": parse.PASSED.pattern, "앞으로": parse.AHEAD.pattern, "끝난 마디": parse.ENDED.pattern,
                    "제 할 말": parse.DOES.pattern, "말고": parse.TURN.pattern, "화살표": parse.ARROW.pattern, "앞사람": parse.OLD_ROLE.pattern, "물건에 하는 말": parse.GOT.pattern, "기간의 말": parse.SPELL.pattern, "임자말": parse.OBJECT.pattern, "곁들인 값": parse.BESIDE.pattern, "했다뿐": parse.JUST_DID.pattern, "이름 끝 괄호": parse.ENDING.pattern, "이름 끝 수량": parse.AMOUNT.pattern,
                    "비우는 말": parse.WIPE.pattern, "이름뿐": parse.ONLY_NAME.pattern, "나란히": parse.JOINED.pattern, "날짜 이름표": parse.DAY_LABEL.pattern}},
        "카드": {"종류": archive.CARD_KINDS, "상태": archive.STAGES, "실제": archive.REAL, "자료 등급": archive.GRADES, "등급 기호": archive.GRADE_CODE,
               "상태 기호": archive.STAGE_CODE, "목록 칸": archive.LISTS, "표 칸": archive.TABLES, "칸": archive.CORE},
    }


def seed(store):
    """HTML 에 넣을 자료: 표 · 계획 · 설계 카드"""
    data = store.data()
    if store.problem:
        raise Wrong("자료 파일이 틀려 있어 만들 수 없다:\n" + store.problem)
    box = archive.Cards(store)
    box.seed()
    cards = [{k: c.get(k) for k in archive.CORE} for c in box.list() if c["판"]]      # 판이 모두 깨진 카드는 빼고 담는다
    for card in cards:                                    # 이 PC 안의 자리는 맨 끝 폴더 이름만 담는다
        card["있는 곳"] = LOCAL.sub(r"\1", str(card["있는 곳"] or ""))
    mark = hashlib.sha256(json.dumps(data, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    card_mark = hashlib.sha256(json.dumps(cards, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    return {"만든 날": model.iso(st.today()), "해시": mark, "카드 해시": card_mark, "표": tables(), "계획": data, "카드": cards}


def _web(name, forbid):
    text = (paths.WEB / name).read_text(encoding="utf-8").replace("\r\n", "\n")
    for word in forbid:
        if word in text.lower():
            raise Wrong(f"web/{name} 안에 '{word}' 가 있어 HTML 하나에 담을 수 없다")
    return text


def page(what):
    """자료(what)를 넣은 HTML 글"""
    scripts = ["\n" + _web(name, ("</script", "<!--")) for name in SCRIPTS]
    marks = " ".join("'sha256-" + base64.b64encode(hashlib.sha256(s.encode("utf-8")).digest()).decode("ascii") + "'" for s in scripts)
    rule = f"default-src 'none'; script-src {marks}; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'"
    body = _web("index.html", ()).split("<body>", 1)[1].split("<script", 1)[0].replace("읽는 중…", "여는 중… (여기서 멈춰 있으면 Edge나 Chrome 새 판으로 연다)")
    text = json.dumps(what, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    return "".join([
        '<!DOCTYPE html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n', f'<meta http-equiv="Content-Security-Policy" content="{rule}">\n',
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n<meta name="referrer" content="no-referrer">\n', f'<meta name="generator" content="{MARK} {__version__}">\n',
        '<title>AX 계획 작업판</title>\n<link rel="icon" href="data:,">\n<style>\n', _web("app.css", ("</style",)), "</style>\n</head>\n<body>", body,
        "<noscript><p>이 파일은 자바스크립트가 켜진 브라우저(Edge · Chrome)에서 연다.</p></noscript>\n",
        '<script type="application/json" id="planboard-seed">', text, "</script>\n", *(f"<script>{s}</script>\n" for s in scripts), "</body>\n</html>\n"])


def place(store):
    """만든 HTML 을 둘 자리. 기본 자료가 아니면 작업판 폴더 안에 둔다(시험·다른 자료가 진짜 것을 덮지 않게)."""
    if store.plan.resolve() == (paths.PREP / "준비_자료.json").resolve():
        return paths.ROOT / NAME
    return store.dir / "만든 것" / NAME


def write(store, out=None):
    """HTML 을 만들어 쓴다 → 쓴 자리"""
    out = pathlib.Path(out) if out else place(store)
    if out.is_dir():                                      # 폴더만 주면 그 안에 만든다
        out = out / NAME
    st.write_text(out, page(seed(store)))
    return out
