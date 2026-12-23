# -*- coding: utf-8 -*-
"""연결 따라가기: 무엇이 무엇을 기다리나, 하나가 바뀌면 어디까지 닿나, 돌고 도는 연결은 없나.
방향은 늘 '앞(먼저 있어야 하는 것) → 뒤(그것을 기다리는 것)'."""
from . import model

DATE_KEYS = {"갖출 것": ("필요한 날", "마지막 날"), "이을 곳": ("목표일",), "마일스톤": ("날짜",), "작업": ("시작", "끝"),
             "정할 것": ("언제까지",), "이번 2주": ("언제",), "더한 것": ("날짜",)}


def waits(e):
    """기다리는 연결인가. 자유 이음은 뜻이 '기다림'일 때만 그렇다(관련·참고·메모는 기다림이 아니다)."""
    return e["어디"] != "이음" or e.get("뜻") == "기다림"


def brief(no, idx):
    kind, row = idx[no]
    out = {"번호": no, "종류": kind, "이름": model.name_of(kind, row) or no}
    if row.get("상태"):
        out["상태"] = row["상태"]
    for key in DATE_KEYS.get(kind, ()):
        if row.get(key):
            out[key] = row[key]
    return out


def links_of(data, no, idx=None):
    """이 줄에 닿은 연결. '앞' = 이 줄이 기다리는 것, '뒤' = 이 줄을 기다리는 것"""
    idx = idx or model.index(data)
    out = {"앞": [], "뒤": []}
    for e in model.edges(data):
        if e["뒤"] == no and e["앞"] in idx:
            out["앞"].append({**brief(e["앞"], idx), "어디": e["어디"], "뜻": e.get("뜻", ""), "이음 번호": e.get("번호")})
        if e["앞"] == no and e["뒤"] in idx:
            out["뒤"].append({**brief(e["뒤"], idx), "어디": e["어디"], "뜻": e.get("뜻", ""), "이음 번호": e.get("번호")})
    return out


def reach(data, start, forward=True):
    """start(번호들)에서 연결을 따라 닿는 줄: {번호: 몇 걸음}. 자기 자신은 뺀다."""
    step = {}
    for e in model.edges(data):
        a, b = (e["앞"], e["뒤"]) if forward else (e["뒤"], e["앞"])
        step.setdefault(a, []).append(b)
    seen, wave, n = {}, [s for s in start], 0
    first = set(wave)
    while wave:
        n += 1
        nxt = []
        for a in wave:
            for b in step.get(a, ()):
                if b not in seen and b not in first:
                    seen[b] = n
                    nxt.append(b)
        wave = nxt
    return seen


def people(row):
    return [p for k in ("누구에게", "누가", "챙길 사람") for p in model.many(row.get(k))]


def impact(data, ids):
    """이 줄들이 바뀌면 닿는 곳: 기다리는 일(가까운 것부터)과, 요청서를 다시 봐야 하는 역할"""
    idx = model.index(data)
    ids = [n for n in ids if n in idx]
    far = reach(data, ids)
    hit = sorted((brief(no, idx) | {"걸음": n} for no, n in far.items() if no in idx), key=lambda r: (r["걸음"], r["번호"]))
    roles = []
    for no in ids:
        for p in people(idx[no][1]):
            if p in data["담당"] and p not in roles:
                roles.append(p)
    count = {}
    for r in hit:
        count[r["종류"]] = count.get(r["종류"], 0) + 1
    return {"닿는 곳": hit, "종류별 수": count, "요청서를 다시 볼 역할": [{"줄임말": p, "역할": data["담당"][p].get("역할", p)} for p in roles]}


def cycles(data):
    """돌고 도는 기다림(있으면 번호 목록들). 깊이 우선으로 한 번씩만 찾는다."""
    step = {}
    for e in filter(waits, model.edges(data)):
        step.setdefault(e["앞"], []).append(e["뒤"])
    state, found = {}, []

    def walk(start):
        stack, path = [(start, iter(step.get(start, ())))], [start]
        state[start] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                stack.pop()
                path.pop()
            elif state.get(nxt) == 1:
                found.append(path[path.index(nxt):] + [nxt])
            elif nxt not in state:
                state[nxt] = 1
                path.append(nxt)
                stack.append((nxt, iter(step.get(nxt, ()))))

    for node in list(step):
        if node not in state:
            walk(node)
    return found


def lonely(data):
    """어떤 연결에도 닿지 않은 줄의 번호(갖출 것·정할 것·작업·마일스톤·더한 것만 본다)"""
    touched = set()
    for e in model.edges(data):
        touched.add(e["앞"])
        touched.add(e["뒤"])
    return [no for no, (kind, _row) in model.index(data).items()
            if kind in ("갖출 것", "정할 것", "작업", "마일스톤", "더한 것") and no not in touched]
