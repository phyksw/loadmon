# -*- coding: utf-8 -*-
"""사람과 코딩 에이전트가 읽는 글로 간추리기: 한눈 보기, 바뀐 것 한 줄씩, 코딩 세션에 넘길 글."""
import datetime

from . import graph, model
from . import store as st

CALL = {"칸": "그림 상자"}                 # 종류 이름 그대로 쓰면 '줄의 칸'과 헷갈리는 것 → 화면에서 부르는 이름
KIND_ORDER = ("갖출 것", "이을 곳", "마일스톤", "작업", "정할 것", "이번 2주", "자리", "더한 것")


def value(x):
    if x in ("", None, []):
        return "(빈칸)"
    return ", ".join(str(v) for v in x) if isinstance(x, list) else str(x)


def describe(c):
    """바뀐 것 하나를 한 줄로"""
    what = c.get("무엇")
    if what in ("이음", "끊음"):
        how = {"필요": "기다림", "딸린 것": "딸린 것"}.get(c.get("어디"), c.get("뜻") or "관련")
        return f"{what} · '{c.get('앞 이름')}' → '{c.get('뒤 이름')}' ({how})"
    head = f"{what} · {CALL.get(c.get('종류'), c.get('종류'))} '{c.get('이름')}'({c.get('번호')})"
    return head + (f" · {c.get('칸')}: {value(c.get('앞'))} → {value(c.get('뒤'))}" if what == "고침" else "")


def touched(changes):
    """바뀐 것들이 건드린 번호"""
    ids = []
    for c in changes:
        for key in (("앞", "뒤") if c.get("무엇") in ("이음", "끊음") else ("번호",)):
            if c.get(key) and c[key] not in ids:
                ids.append(c[key])
    return ids


def feedback(data, rec):
    """묶음 하나가 닿는 곳(피드백): 기다리는 일의 수와 요청서를 다시 볼 역할"""
    hit = graph.impact(data, touched(rec.get("바뀐 것") or []))
    return {"닿는 곳": hit["종류별 수"], "가까운 것": [f"{CALL.get(r['종류'], r['종류'])} '{r['이름']}'" for r in hit["닿는 곳"][:5]],
            "요청서를 다시 볼 역할": [r["역할"] for r in hit["요청서를 다시 볼 역할"]]}


def digest(recs, data=None, limit=40):
    """바뀐 묶음들을 글로(새 것부터)"""
    lines = []
    for rec in recs[:limit]:
        tail = " (되돌려짐)" if rec.get("되돌려짐") else ""
        lines.append(f"[{rec.get('순번')}] {str(rec.get('때', ''))[:16].replace('T', ' ')} · {rec.get('누가')} · {rec.get('어디서')}{tail}"
                     + (f" · {rec['까닭']}" if rec.get("까닭") else ""))
        for c in rec.get("바뀐 것") or []:
            lines.append("    " + describe(c))
        if data is not None:
            fb = feedback(data, rec)
            if fb["닿는 곳"]:
                lines.append("    ↳ 닿는 곳: " + ", ".join(f"{k} {v}" for k, v in fb["닿는 곳"].items())
                             + (f" · 요청서 다시 볼 역할: {', '.join(fb['요청서를 다시 볼 역할'])}" if fb["요청서를 다시 볼 역할"] else ""))
    if len(recs) > limit:
        lines.append(f"… 밖에 {len(recs) - limit}묶음")
    return "\n".join(lines) or "바뀐 것이 없다"


def upcoming(data, now, days=30):
    """다가오는 날(가까운 순). 지난 것은 가까운 넷만 앞에 둔다 — 지난 것이 많아도 다가오는 날이 밀려나지 않게."""
    out = []
    for kind, key in (("마일스톤", "날짜"), ("작업", "시작"), ("작업", "끝"), ("갖출 것", "필요한 날"), ("정할 것", "언제까지"), ("이번 2주", "언제"), ("이을 곳", "목표일")):
        for row in model.rows(data, kind):
            try:
                got = model.day(row.get(key))
            except model.Wrong:
                got = None
            if not got or row.get("상태") in ("준비됨", "정함", "이어짐"):
                continue
            left = (got[0] - now).days
            if -30 <= left <= days:
                out.append({"번호": row.get("번호"), "종류": kind, "이름": model.name_of(kind, row), "무슨 날": key, "날": row[key], "남은 날": left})
    out.sort(key=lambda r: r["남은 날"])
    return [r for r in out if r["남은 날"] < 0][-4:] + [r for r in out if r["남은 날"] >= 0]


def overview(store, box, notes):
    data, now = store.data(), st.today()
    count = {}
    for kind in KIND_ORDER:
        rows = model.rows(data, kind)
        words = model.KINDS[kind]["상태 말"]
        count[kind] = {"모두": len(rows), **({w: sum(1 for r in rows if r.get("상태") == w) for w in words} if words else {})}
    items = box.all(data)
    return {"오늘": model.iso(now), "자료 파일": str(store.plan), "문제": store.problem, "제목": data["문서"].get("제목", ""),
            "수": count, "연결 수": len(model.edges(data)), "담당 수": len(data["담당"]),
            "열린 제안": {name: sum(1 for i in items if i["세기"] == level) for level, name in ((3, "막힘·늦음"), (2, "확인할 것"), (1, "손볼 것"))},
            "풀 것": len(notes.list()), "마지막 순번": store.last_seq(), "현황판이 오래됨": store.stale(), "다가오는 날": upcoming(data, now)[:12]}


def handoff(store, box, notes, reader="코딩 세션"):
    """코딩 세션(바이브코딩)에 넘길 글 — MCP 가 없어도 읽을 수 있다."""
    data, seen = store.data(), store.seen(reader)
    recs = store.changes(since=seen)
    items = box.all(data)
    lines = [f"# 계획 작업판에서 넘기는 글 ({datetime.datetime.now():%Y-%m-%d %H:%M})", "",
             f"- 계획 자료(고치는 곳은 이 파일 하나): {store.plan}",
             f"- 바뀐 기록: {store.log_path} (한 줄 = 한 묶음, " + (f"지난번 본 순번 {seen} → 지금 {store.last_seq()})" if seen else f"지금 순번 {store.last_seq()})"),
             "- 지킬 것: 계획을 바로 고치지 말고 제안으로 보낸다(MCP 의 plan_suggest). 받아들이는 것은 화면에서 사람이 한다.",
             "  파일을 직접 고치면 작업판이 알아채 기록에 남기고, 사람이 화면에서 되돌릴 수 있다. 틀린 파일은 덮어쓰지 않는다.", "",
             f"## {'지난번 본 뒤로 바뀐 것' if seen else '바뀐 것'} ({len(recs)}묶음)", digest(recs, data, 20), "", f"## 열린 제안 ({len(items)}개 가운데 센 것부터)"]
    lines += [f"- [{i['세기 이름']}] {i['글']}" for i in items[:12]] or ["- 없음"]
    todo = notes.list()
    lines += ["", f"## 풀 것 ({len(todo)}개) — 규칙이 못 읽은 말. 읽고 plan_suggest 로 제안한 뒤 plan_note_done 으로 닫는다"]
    lines += [f"- {n['번호']}: {n['글']}" for n in todo[:20]] or ["- 없음"]
    return "\n".join(lines) + "\n"
