# -*- coding: utf-8 -*-
"""제안·피드백. 규칙이 자료에서 찾은 것과 코딩 에이전트가 보낸 것을 한 줄로 세운다.
제안은 제안일 뿐이다 — 자료를 바꾸는 것은 사람이 '받아들임'을 눌렀을 때다."""
import datetime
import json

from . import graph, model
from . import store as st
from .model import Wrong

SOON = 14                                    # 이 날수 안이면 '곧'
FRESH_DAYS = 3                               # 이 날수 안에 바뀐 줄에 닿은 제안은 '방금 바뀐 것과 닿음'으로 올린다
LEVEL = {3: "막힘·늦음", 2: "확인할 것", 1: "손볼 것"}
OPEN, DONE, PASSED, OLD = "열림", "받아들임", "넘김", "낡음"


def date(text):
    try:
        got = model.day(text)
    except Wrong:
        return None
    return got[0] if got else None


def met(row):
    return row.get("상태") in ("준비됨", "정함")


def names(rows, limit=4):
    text = ", ".join(str(r.get("이름") or r.get("할 일") or r.get("역할") or r.get("번호")) for r in rows[:limit])
    return text + (f" 밖에 {len(rows) - limit}개" if len(rows) > limit else "")


def rules(data, now, stale=False):
    """자료만 보고 찾는 것. 한 줄 = {'열쇠', '규칙', '세기', '글', '대상', '할 일', '할 일 이름'}"""
    idx, out, mod = model.index(data), [], st.prep()

    def add(key, rule, level, text, ids, ops=None, act="", press=""):
        out.append({"열쇠": key, "규칙": rule, "세기": level, "글": text, "대상": list(ids), "할 일": ops or [], "할 일 이름": act,
                    "누름": press, "낸 곳": "규칙"})

    soon = []
    for row in data["갖출 것"]:                                        # 기한 — 준비 현황판의 경고와 같은 셈
        level, text = mod.flag(row, now) if mod else (0, "")
        if level >= 2:                                                # 열쇠에 날짜를 넣는다 — 날을 다시 잡았는데 또 지나면 새 제안이다
            doing = row.get("상태") == "진행 중"
            add(f"기한:{row['번호']}:{level}:{row.get('마지막 날') or row.get('필요한 날') or ''}", "기한", level, f"'{row['이름']}' — {text}", [row["번호"]],
                [{"일": "고침", "번호": row["번호"], "칸": {"상태": "준비됨" if doing else "진행 중"}}], "받았으면 '준비됨'으로" if doing else "요청했으면 '진행 중'으로")
        elif level == 1:
            soon.append(row)
    if soon:
        add("곧:" + ",".join(r["번호"] for r in soon), "곧 챙길 것", 1,
            f"{SOON}일 안에 시작(요청)하거나 받아야 하는 것 {len(soon)}개: {names(soon)}", [r["번호"] for r in soon])

    for kind, key, word, josa in (("작업", "시작", "시작", "이"), ("마일스톤", "날짜", "날짜", "가"), ("이을 곳", "목표일", "목표일", "이")):
        for row in model.rows(data, kind):                             # 막힘 — 기다리는 것이 아직 없다
            lack = [idx[n][1] for n in row.get("필요") or [] if n in idx and not met(idx[n][1])]
            when = date(row.get(key))
            if not lack:
                if kind == "이을 곳" and when and when < now and row.get("상태") != "이어짐":      # 기다리는 것은 없는데 아직 안 이었다
                    add(f"지남:{row['번호']}:{row[key]}", "지난 날", 2, f"이을 곳 '{row['이름']}' — 잇기로 한 날({row[key]})이 {(now - when).days}일 지났다(지금 '{row.get('상태') or ''}')",
                        [row["번호"]], [{"일": "고침", "번호": row["번호"], "칸": {"상태": "이어짐"}}], "이었으면 '이어짐'으로")
                continue
            ids, tail = [row["번호"]] + [r["번호"] for r in lack], f"기다리는 것 {len(lack)}개가 아직 없다: {names(lack)}"
            if kind == "이을 곳" and row.get("상태") == "이어짐":
                add(f"막힘:{row['번호']}:이어짐", "상태가 어긋남", 2, f"이을 곳 '{row['이름']}' — 이어졌다고 적었는데 {tail}", ids)
            elif when and (when - now).days <= SOON:                   # 열쇠에 세기와 날짜를 넣는다 — '곧'을 넘겨도 '늦음'은 다시 뜬다
                left = (when - now).days
                said = f"{word}까지 {left}일 남았는데" if left > 0 else f"{word}({row[key]}){josa} {'지났는데' if left else '오늘인데'}"
                level = 2 if left > 0 else 3
                add(f"막힘:{row['번호']}:{level}:{row[key]}:{len(lack)}", "막힘", level, f"{kind} '{row['이름']}' — {said} {tail}", ids)

    for kind, key, word in (("작업", "끝", "끝나는 날"), ("마일스톤", "날짜", "날짜"), ("이을 곳", "목표일", "목표일")):
        for row in model.rows(data, kind):                             # 날짜가 어긋남 — 기다리는 일보다 늦게 온다
            limit = date(row.get(key))
            for no in row.get("필요") or []:
                kx, x = idx.get(no, (None, None))
                field = {"갖출 것": "필요한 날", "정할 것": "언제까지"}.get(kx)
                have, said = date(x.get(field)) if field else None, {"언제까지": "정하기로 한 날"}.get(field, field)
                if limit and have and have > limit and not met(x):     # 이미 지난 날로 당기는 단추는 내지 않는다(당기자마자 늦은 일이 된다)
                    add(f"날짜:{no}:{x[field]}:{row['번호']}:{row[key]}", "날짜가 어긋남", 2,
                        f"'{x['이름']}'의 {said}({x[field]})이 이것을 기다리는 {kind} '{row['이름']}'의 {word}({row[key]})보다 늦다",
                        [no, row["번호"]], [{"일": "고침", "번호": no, "칸": {field: row[key]}}] if limit >= now else [], f"{said}을 {row[key]} 로 당기기" if limit >= now else "")

    for row in data["이번 2주"]:                                       # 지난 날
        when = date(row.get("언제"))
        if when and when < now and row.get("번호"):
            add(f"지남:{row['번호']}:{row['언제']}", "지난 날", 2, f"이번 2주 '{str(row['할 일'])[:40]}' — 하기로 한 날({row['언제']})이 {(now - when).days}일 지났다",
                [row["번호"]], [{"일": "지움", "번호": row["번호"]}], "끝냈으면 지우기")
    for row in data["정할 것"]:
        when = date(row.get("언제까지"))
        if when and when < now and not met(row):
            add(f"지남:{row['번호']}:{row['언제까지']}", "지난 날", 2, f"정할 것 '{row['이름']}' — 정하기로 한 날({row['언제까지']})이 {(now - when).days}일 지났다(지금 '{row['상태']}')",
                [row["번호"]], [{"일": "고침", "번호": row["번호"], "칸": {"상태": "정함"}}], "정했으면 '정함'으로")

    for loop in graph.cycles(data):                                    # 돌고 도는 연결
        add("돌기:" + ">".join(loop), "돌고 도는 연결", 2, "서로를 기다리며 돈다: " + " → ".join(model.label(data, n, idx) for n in loop), loop[:-1])

    blank = {}
    for no, (kind, row) in idx.items():                                # 채울 것
        keys = [k for k, v in row.items() if v == model.BLANK]
        if keys:
            add(f"빈칸:{no}:{','.join(keys)}", "채울 것", 1, f"{kind} '{model.name_of(kind, row)}' — 아직 적지 않은 칸: {' · '.join(keys)}", [no])
        if kind == "담당" and (not row.get("이름") or not row.get("소속")) and st.uses_of(data, no.split("/", 1)[1]):
            blank[no] = row
    if blank:
        add("담당빈칸:" + ",".join(blank), "채울 것", 1, f"이름·소속이 빈 담당 {len(blank)}곳: {names(list(blank.values()))}", list(blank))

    alone = {}
    for no in graph.lonely(data):                                      # 어디에도 이어지지 않은 것
        alone.setdefault(idx[no][0], []).append(no)
    for kind, ids in alone.items():
        tip = {"갖출 것": "어떤 일이 기다리는지 잇거나, 쓸 곳이 없으면 지운다", "작업": "무엇이 있어야 시작하는지 잇는다",
               "마일스톤": "무엇이 갖춰져야 하는지 잇는다", "정할 것": "이 결정에 딸린 것을 잇는다"}.get(kind, "닿는 것과 잇는다")
        add(f"외톨이:{kind}:{','.join(ids)}", "이어지지 않은 것", 1, f"아무것과도 이어지지 않은 {kind} {len(ids)}개: {names([idx[n][1] for n in ids])} — {tip}", ids)

    if stale:
        add("현황판", "현황판", 1, "준비 현황판과 요청서 초안이 지금 자료보다 오래됐다", [], [], "다시 만들기", "다시 만들기")
    out.sort(key=lambda s: -s["세기"])
    return out


class Box:
    """제안함: 규칙이 낸 제안의 상태(넘김·받아들임)와, 에이전트가 보낸 제안을 둔다."""

    def __init__(self, store):
        self.store = store
        self.path = store.dir / "제안.json"

    def _read(self):
        box = st.read_json(self.path, {})
        return {"상태": box.get("상태") or {}, "보낸 것": box.get("보낸 것") or [], "순번": box.get("순번") or 0}

    def _write(self, box):
        st.write_text(self.path, json.dumps(box, ensure_ascii=False, indent=1))

    def all(self, data=None, closed=False):
        """지금의 제안(센 것부터). closed=True 면 넘긴 것·받아들인 것·낡은 것도 낸다."""
        data = data if data is not None else self.store.data()
        box, idx = self._read(), model.index(data)
        since = (datetime.datetime.now().astimezone() - datetime.timedelta(days=FRESH_DAYS)).isoformat(timespec="seconds")
        fresh = set()
        for rec in self.store.changes(since=since):
            for c in rec["바뀐 것"]:
                fresh.update(x for x in (c.get("번호"), c.get("앞") if c["무엇"] in ("이음", "끊음") else None,
                                         c.get("뒤") if c["무엇"] in ("이음", "끊음") else None) if x)
        items = rules(data, st.today(), self.store.stale())
        for item in items:                                             # 규칙이 낸 것은 '넘김'만 닫는다 — 받아들인 뒤에도 다시 찾히면(되돌렸거나 새로 늦었으면) 남은 일이다
            item["상태"] = PASSED if (box["상태"].get(item["열쇠"]) or {}).get("상태") == PASSED else OPEN
        undone = st.undone(self.store.log())
        for sent in box["보낸 것"]:
            item = dict(sent, 열쇠=sent["번호"], 규칙="에이전트 제안", 누름="")
            if item["상태"] == DONE and item.get("묶음") in undone:      # 받아들인 것을 되돌렸으면 다시 연다
                item["상태"] = OPEN
            if item["상태"] == OPEN and any(t not in idx for t in item.get("대상") or []):
                item["상태"] = OLD
            items.append(item)
        if closed:                                                     # 받아들여서 더는 찾히지 않는 규칙 제안 — 받아들일 때 적어 둔 글로 낸다
            live = {item["열쇠"] for item in items}
            for key, note in box["상태"].items():
                if note.get("상태") == DONE and key not in live and isinstance(note.get("제안"), dict) and note.get("묶음") not in undone:
                    items.append({**note["제안"], "열쇠": key, "낸 곳": "규칙", "할 일": [], "할 일 이름": "", "누름": "", "상태": DONE})
        for item in items:
            item["바뀐 것과 닿음"] = bool(fresh & set(item.get("대상") or []))
            item["세기 이름"] = LEVEL.get(item["세기"], "")
        items.sort(key=lambda s: (s["상태"] != OPEN, -s["세기"], not s["바뀐 것과 닿음"]))
        return items if closed else [s for s in items if s["상태"] == OPEN]

    def add(self, text, targets=(), ops=(), source="에이전트", why="", level=2):
        """에이전트가 보낸 제안을 넣는다. 대상 번호가 있어야 하고, 할 일은 해 보기(dry)에서 통과해야 한다."""
        text = str(text or "").strip()
        if not text:
            raise Wrong("제안의 글이 비었다")
        data = self.store.data()
        idx = model.index(data)
        targets = [str(t) for t in model.many(targets)]             # 번호 하나를 글로 줘도 받는다
        lost = [t for t in targets if t not in idx]
        if lost:
            raise Wrong(f"대상 번호가 자료에 없다: {', '.join(lost)}")
        ops = list(ops or [])
        if ops:
            self.store.apply(st.public(ops), dry=True)
        with self.store.locked():
            box = self._read()
            box["순번"] += 1
            item = {"번호": f"제안-{box['순번']}", "때": st.stamp(), "낸 곳": str(source)[:60], "세기": level if level in LEVEL else 2,
                    "글": text[:600], "까닭": str(why or "")[:600], "대상": targets, "할 일": ops,
                    "할 일 이름": "제안대로 고치기" if ops else "", "상태": OPEN}
            box["보낸 것"].append(item)
            self._write(box)
        return item

    def _find(self, key):
        for item in self.all(closed=True):
            if item["열쇠"] == key:
                return item
        raise Wrong(f"제안 '{key}'가 없다(자료가 바뀌어 사라졌을 수 있다)")

    def _mark(self, key, status, who, extra=None):
        with self.store.locked():
            box = self._read()
            note = {"상태": status, "때": st.stamp(), "누가": str(who or "")[:60], **(extra or {})}
            sent = next((s for s in box["보낸 것"] if s["번호"] == key), None)
            if sent:
                sent.update(note)
            else:
                box["상태"][key] = note
            self._write(box)

    def accept(self, key, who=""):
        with self.store.locked():                                      # 두 곳에서 한꺼번에 눌러도 한 번만. 계획과 표시를 한 잠금 안에서 쓴다
            item = self._find(key)
            if item["상태"] != OPEN:
                raise Wrong(f"이 제안은 이미 '{item['상태']}' 이다")
            if item.get("누름") == "다시 만들기":
                return {"만든 것": self.store.rebuild()}
            if not item.get("할 일"):
                raise Wrong("이 제안에는 눌러서 할 일이 없다. 줄을 직접 고친 뒤 넘긴다")
            out = self.store.apply(st.public(item["할 일"]), who, "제안", f"제안 받아들임: {item['글'][:200]}")
            told = {} if item["규칙"] == "에이전트 제안" else {"제안": {k: item.get(k) for k in ("규칙", "세기", "글", "대상")}}
            self._mark(key, DONE, who, {"묶음": out.get("묶음"), **told})
        return out

    def dismiss(self, key, who="", why=""):
        self._find(key)
        self._mark(key, PASSED, who, {"까닭": str(why or "")[:300]} if why else None)
        return {"열쇠": key, "상태": PASSED}

    def reopen(self, key, who=""):
        self._find(key)
        self._mark(key, OPEN, who)
        return {"열쇠": key, "상태": OPEN}
