# -*- coding: utf-8 -*-
"""같은 일을 두 쪽(파이썬의 서버 · 설치 없이 여는 판의 web/local.js)에 시켜 답을 글자까지 견준다.

셈이 두 곳에 있으므로, 어느 한쪽만 고치면 여기서 드러난다. test_onefile.py 가 짧게 돌리고, 많이 돌리려면
    PYTHONUTF8=1 python -X utf8 -m planboard.tests.onefile_pair <씨앗> <일 수> <번 수>
일(고침·더함·지움·이음·끊음·글 읽기·되돌리기·제안·풀 것·카드·계획 사진)은 씨앗에서 마구잡이로 고르되 늘 같은 차례로 나온다.
임시 사본에서만 돌고, 두 쪽의 시계와 묶음 번호를 똑같이 맞춘다. node 가 있어야 한다."""
import contextlib
import datetime
import json
import os
import pathlib
import random
import shutil
import subprocess
import sys
import tempfile
import types
import urllib.parse
from unittest import mock

from planboard import archive, brief, jsonfmt, model, onefile, parse, server, suggest
from planboard import store as st

HERE = pathlib.Path(__file__).resolve().parent
REAL_PLAN = HERE.parents[1] / "_plan" / "tracks3" / "prep" / "준비_자료.json"
NOW = datetime.datetime(2026, 12, 22, 9, 0, 0)
ONLY_ONE = {"받아쓰기", "자료 파일", "설정", "한 파일", "연습", "휴지통", "쓴 파일", "프로그램 판"}               # 두 쪽이 다른 것이 맞는 칸
INNER = ("읽지 못했다(", "꼴이 틀렸다(")                                                          # 안쪽 오류의 이름은 말마다 다르다


def node():
    return shutil.which("node")


def run_js(job):
    """onefile_run.js 에 일을 시킨다 → {"답": …, "저장": …, "내려받음": …}"""
    done = subprocess.run([node(), str(HERE / "onefile_run.js")], input=json.dumps(job, ensure_ascii=False).encode("utf-8"), capture_output=True, timeout=120)
    if done.returncode or not done.stdout:
        raise AssertionError("node 가 멈췄다: " + done.stderr.decode("utf-8", "replace")[:2000])
    return json.loads(done.stdout.decode("utf-8"))


def plain(x, more=()):
    if isinstance(x, dict):
        return {k: onefile.LOCAL.sub(r"\1", v) if k == "있는 곳" and isinstance(v, str) else plain(v) for k, v in x.items() if k not in ONLY_ONE and k not in more}
    if isinstance(x, list):
        return [plain(v) for v in x]
    return int(x) if isinstance(x, float) and x.is_integer() else x


def first_gap(a, b, at=""):
    """처음 다른 자리 하나를 글로"""
    if type(a) is type(b) and isinstance(a, (dict, list)):
        keys = list(dict.fromkeys([*a, *b])) if isinstance(a, dict) else range(max(len(a), len(b)))
        for k in keys:
            x, y = ((d.get(k, "<없음>") if isinstance(d, dict) else d[k] if k < len(d) else "<없음>") for d in (a, b))
            if x != y:
                return first_gap(x, y, f"{at}/{k}")
    return f"{at or '/'}\n    파이썬   {json.dumps(a, ensure_ascii=False)[:500]}\n    브라우저 {json.dumps(b, ensure_ascii=False)[:500]}"


class Python:
    """서버가 하는 일을 포트 없이. 시계는 일 하나에 1초씩 간다(브라우저 쪽도 같다)."""
    def __init__(self, folder):
        self.folder, self.tick, self.serial = folder, 0, 0

    @contextlib.contextmanager
    def clock(self):
        me = self

        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                t = NOW + datetime.timedelta(seconds=me.tick)
                return cls(t.year, t.month, t.day, t.hour, t.minute, t.second)

        def token_hex(n):
            me.serial += 1
            return str(me.serial - 1).zfill(2 * n)[-2 * n:]
        times = types.SimpleNamespace(datetime=Clock, date=datetime.date, timedelta=datetime.timedelta)
        with contextlib.ExitStack() as stack:
            for mod in (st, archive, brief, suggest):
                stack.enter_context(mock.patch.object(mod, "datetime", times))
            stack.enter_context(mock.patch.object(st, "secrets", types.SimpleNamespace(token_hex=token_hex)))
            stack.enter_context(mock.patch.object(st.Store, "stale", return_value=False))       # 현황판이 오래됐다는 제안은 설치 없이 여는 판에 없다
            self.ctx = server.Ctx(st.Store(self.folder / "준비_자료.json", self.folder / "data"))
            self.ctx.cards.seed()
            yield

    def call(self, path, body):
        self.tick += 1
        ctx, url = self.ctx, urllib.parse.urlsplit(path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        get = {"/api/state": ctx.state, "/api/pulse": ctx.pulse, "/api/suggestions": lambda: {"제안": ctx.box.all(closed=bool(q.get("closed"))), "풀 것": ctx.notes.list(bool(q.get("closed")))},
               "/api/changes": lambda: ctx.changes(q), "/api/item": lambda: ctx.item(q), "/api/archive": lambda: ctx.archive(q),
               "/api/card": lambda: ctx.cards.get(q.get("name", ""), q.get("version") or None),
               "/api/snap/compare": lambda: {"글": [brief.describe(c) for c in ctx.snaps.compare(q.get("key", ""))]}}
        try:
            got = get[url.path]() if body is None else ctx.post(url.path, json.loads(json.dumps(body)))
            return [True, json.loads(json.dumps(got, ensure_ascii=False))]
        except model.Wrong as e:
            return [False, str(e)]
        except Exception as e:                       # noqa — 서버라면 500: 브라우저 쪽이 무엇이라 하든 다른 것으로 친다
            return [False, f"!!{type(e).__name__}: {e}"]


WORDS = ["측정", "GPU 서버", "해석 PC", "a", "줄\n바꿈", " 앞뒤 빈칸 ", "　넓은 빈칸 ", "따\"옴'표", "<b>굵게</b>", "😀 그림글자 둘 😀", "역\\슬래시", "가" * 70, "@1", "담당/구매", "ABC·def", "0", "가-1", ""]
DATES = ["2027-01-15", "2027-1-5", "2027-03", "2027-13-01", "2027-02-30", "어제", "", "2026-12-22", "2026-12-01", " 2027-04-01 ", "2028-02", "2027-01-15-1", "9999-12-31", "0001-01", "10000-01-01",
         "2027_01_01", "+2027-01-01", "99999999999-01-01"]
NUMBERS = [0, 1, 2.5, 3, "4", " 5 ", "1e1", "1_0", "여섯", "３", "1e-3", -0.0, -1, 0.5, 1.5, 100000, "", ".5", "5.", "0x10", "+3", 1e300, "nan", "inf", True]
SINCE = ["3", " 12 ", "2026-12-22", "2026-12-22T09:00", "2026-12-22 09:01:30", "2026-12-23", "2026.12.22", "어제", "yesterday", "-1", "2026-12-22T09", "1234567890"]
WHEN = ["1월 5일", "2027년 3월 2일", "2월 말", "내년 4월", "다음 주 수요일", "이번 주", "금요일", "3일 뒤", "2주 후", "오늘", "모레", "연말", "월말", "다음 달", "다음 달 7일", "12/30", "2027-02-03", "2027.5.6", "13월 40일",
        "내년 2월 30일", "이번 달 말", "99999999일 뒤", "1/2 단계", "３월 ４일", "어제", "그저께", "지난주", "지난주 화요일", "저번 주 금요일", "지난 수요일", "지난달", "지난달 20일", "지난 달 31일", "3일 전", "일주일 전", "두 달 전",
        "99999999주 전", "10월", "11월 3일", "월요일", "수요일"]
SPANS = ["일주일", "한 주", "두주", "세 주만", "한 달", "두달", "석 달", "하루", "이틀", "사흘씩", "나흘", "닷새", "열흘", "보름", "2주일", "３ 주일", "1주일치", "하루하루"]
SAY = ["{n} 요청했다", "{n} 받았다", "{n}을 {d}로", "{n} 마지막 날을 {d}로", "{n} {d}까지", "{n} {k}일 미뤄줘", "{n} {k}주 당겨", "{n} {k}달 늦춰", "{n}와 {m}를 이어줘", "{n}과 {m} 연결 끊어", "{n}은 {m}가 있어야 한다", "{n} 지워",
       "메모: {n} 이야기", "{n} 메모: {d}에 다시 본다", "새 작업 추가: {p} 해 보기, {d}부터 {e}까지, {w} 담당", "장비 추가: {p}, {w}에게 받음, {d}", "마감 추가: {d} {p}", "{n} 담당을 {w}로", "{n} {w}가 맡는다", "{n} 걸리는 주는 {k}.5",
       "{n} 걸리는 주는 1.05", "{n} {k}주 걸린다", "{n} 상태 모름", "{n} 아직 못 받았다", "{n} 묶음은 장비", "{n} 갈래는 가상설계", "{n} 내용: 새 내용이다.", "{n} 이름을 새이름으로 바꿔", "오늘 점심 뭐 먹지", "그거 {d}로", "상태 준비됨",
       "{no} 완료", "{no} {d}", "{no}와 {no2} 연결", "점검 추가: {p}", "할 일 추가: {p} {d}", "정할 것 추가: {p} {w} 담당 {d}", "agent 추가: {p}", "{n} 시작을 {d}로", "{n} {d}부터 {e}까지", "한 대 추가", "새 도구 {p}",
       "{n} {g} 미뤄줘", "{n} {g} 뒤로", "{g} 뒤 {n} 받았다", "{n} {g} 정도 당겨줘. {m} {g} 이야기", "{n} 챙길 사람은 {w}", "{n} 끝냈다", "결정 {n} 정했다", "{n} 확정", "{n} 요청 {d}", "{n}\t{d}", "{p}", "{n} 삭제해 줘 그리고 {m} 받았다", "{n} 요청했고 {m} 도착했다", "또 {n} 발주했다. {m} 는 모르겠다!",
       "{n} 완료 예정 {d}", "{n} {d}까지 완료", "{n} {d}까지 받았나?", "{n} 받았는지 확인", "{n} 받기로 했다", "{n} 메모를 지워줘", "{n} {f}을 지워줘", "{n} {f} 비워 줘", "{n}에서 필요 없는 말은 빼줘", "{n} 지우지 마", "{n}와 {m} 연결 끊지 마",
       "{n}과 {m} 연결 지워줘", "{n}을 {k}주 미루지 말자", "{n} {k}일 미루면 안 된다", "{n}, {m} 받았다", "{no}과 {no2} 삭제", "{no}부터 {no2}까지 요청했다", "{no}, {n}, {no2} {d}로", "{n}은 받았다, {m}은 {d}로", "{n} {d}로 하지 말자", "{n} {m} 이야기",
       "작업 추가: {p}, 시작 {d}, 끝 {e}", "작업 추가: {p}, 끝은 {d}", "작업 추가: {p} 가상설계 MBSE {d}, 시작 {e}", "마일스톤 추가: {p} 가상설계와 가상검정 {d}", "{n} 갈래는 가상설계와 MBSE", "{n} 했다\n그거 {d}로", "점검 추가: {p} {d}\n그거 지워줘", "그거 필요 없으니 지워줘",
       "장비-1부터 장비-4까지 {d}로", "이용권-1부터 이용권-999999까지 받았다",
       "{n} 요청했다, {m}는 받았다", "{n} 요청했다 / {m}를 {g} 미뤄줘", "{n} 요청했다, {d}까지", "{n} 받았다, 그건 {d}로, {m} 지워줘", "{n}랑 {m} 요청했다", "{n}와 {m} 둘 다 {d}에 신청했다", "{n}랑 {m}를 {g} 미뤄줘", "{n}, {m}, {no} 요청함",
       "{n}을 {d}에서 {e}로 미뤄줘", "{n} {d} → {e}", "{n} {d}에서 {e}까지", "{n} {d} 말고 {e}", "{n}은 {d}이 아니라 {e}이다", "{no} {d} -> {e}, {d}", "{n} 담당을 {w}에서 {v}로 바꿔줘", "{n} 담당은 {w} 말고 {v}", "{w}에서 {v}로 {n} 담당 변경",
       "{n} {d}에 받았다", "{n} {d}에 요청했다", "{n} {d} 받기로 했다", "{n} {d}까지 정했다", "{n} {g} 전에 요청했다", "{n} {k}{u} 전에 발주했다", "{n} 언제까지를 {d}로 하고 정했다", "{d}에 {n} 도착했어요", "{n} {d}와 {e}에 시작했다",
       "{n} 지워도 될까", "{n} 삭제하면 어떻게 돼?", "{n} {g} 미뤄도 되나요?", "{n} {g} 미뤄 줄래?", "{n} {k}일 당겨 주실 수 있나요?", "{n}와 {m} 이어도 되나요", "{n} 받았는지", "{n} 메모: {m} 지워도 될까?", "메모: {n}와 {m} 연결 끊을까?",
       "새 작업: {n} 설치, {d}~{e}, {w} 담당", "작업 추가: {p}, {d} ~ {e}", "새로운 마일스톤으로 {d} {p} 넣어줘", "새 작업으로 {n} 추가", "새 도로 {p}", "{n} 내용을 {m} 옆에 둔다로 바꿔줘", "{n} 자리 준비됐다", "{n} 자리 주문했다", "{n} 연결 {m} {no}"]


class Play:
    """씨앗 하나로 일을 고르고 파이썬 쪽에 시키며 적어 둔다"""
    def __init__(self, seed, py):
        self.r, self.py, self.steps, self.outs, self.batches, self.shots, self.notes = random.Random(seed), py, [], [], [], [], 0

    def run(self, path, body=None):
        self.steps.append([path, body])
        self.outs.append(self.py.call(path, body))
        ok, got = self.outs[-1]
        if ok and isinstance(got, dict) and isinstance(got.get("묶음"), str):
            self.batches.append(got["묶음"])
        return ok, got

    def data(self):
        return self.py.ctx.store.data()

    def no(self, kinds=None):
        pool = [n for n, (k, _row) in model.index(self.data()).items() if kinds is None or k in kinds]
        return self.r.choice(pool) if pool and self.r.random() > .03 else "없는-9"

    def value(self, f, data):
        r, shape, people = self.r, f["꼴"], list(data["담당"])
        if r.random() < .08:
            return r.choice([None, True, False, 0, 1, 2.5, -3, [], {}, ["a", 1], {"a": 1}, [[1]], "", " ", *WORDS])
        if shape in ("글", "긴글"):
            return r.choice(WORDS)
        if shape == "고름":
            return r.choice(f["고를 것"]) if r.random() > .08 else "엉뚱한 것"
        if shape in ("여럿", "담당"):
            got = r.sample(f["고를 것"], r.randint(0, 2)) if shape == "여럿" else [r.choice(people) for _ in range(r.randint(0, 3))]
            return got if r.random() > .25 else (got[0] if got else "")
        if shape == "수":
            return r.choice(NUMBERS)
        if shape in ("날", "달"):
            return r.choice(DATES)
        if shape == "칸":
            return r.choice([n["번호"] for n in data["이을 것"]["칸"]])
        return r.choice([[{"앞": "가", "뒤": "나", "무엇": "다"}], [], "표", [1]])

    def fields(self, kind, data, much):
        out = {f["열쇠"]: self.value(f, data) for f in model.KINDS[kind]["칸"] if self.r.random() < much}
        if self.r.random() < .1:
            out[self.r.choice(["새 칸", "챙길 사람", "번호", "필요", "딸린 것", "열쇠", "앞", "2027", "2027년"])] = self.r.choice([*WORDS, ["a", "b"], next(iter(data["담당"]))])
        return out

    def op(self):
        r, data = self.r, self.data()
        what = r.choices(["고침", "더함", "지움", "이음", "끊음", "열쇠 바꿈", "이상"], [34, 22, 10, 18, 12, 3, 2])[0]
        people = list(data["담당"])
        if what == "고침":
            no = self.no()
            op = {"일": what, "번호": no, "칸": self.fields(model.index(data).get(no, ("갖출 것",))[0], data, .25)}
            if r.random() < .12:                             # 지금 글 뒤에 잇기
                op["덧붙임"] = r.choice([{"메모": r.choice(WORDS)}, {"메모": "둘째 말", "근거": " 셋 "}, {"갈래": "함께"}, {"걸리는 주": "3"}, {"메모": 3}, "글", {}, {"새 칸": "처음"}, None])
                if r.random() < .6:
                    del op["칸"]
            return op
        if what == "더함":
            kind = r.choice([k for k in model.KINDS if k != "문서" or r.random() < .05])
            op = {"일": what, "종류": kind, "칸": self.fields(kind, data, .6) if r.random() > .02 else r.choice(["글", ["a"], 3])}
            if kind == "담당":
                op["열쇠"] = r.choice(["새담당", "구매2", "", "가/나", "11", *people])
            if kind == "이음":
                op["칸"] = {"앞": self.no(), "뒤": self.no(), "뜻": r.choice(["참고", "", "관련"]), "메모": r.choice(WORDS)}
            if r.random() < .05:
                op["번호"] = r.choice(["내-1", "장비-1", "장비-0009", " 빈칸-3 "])
            return op
        if what == "지움":
            return {"일": what, "번호": self.no(), **({"대신": r.choice([*people, *people, "없는담당", None, 3, ["AX"]])} if r.random() < .6 else {}), **({"함께": r.random() < .8} if r.random() < .6 else {})}
        if what == "이음":
            return {"일": what, "앞": self.no(), "뒤": self.no(), **({"뜻": r.choice(["참고", " 메모 ", "기다림", "", None])} if r.random() < .3 else {}),
                    **({"어디": r.choice(["필요", "딸린 것", "이음", None])} if r.random() < .15 else {}), **({"메모": r.choice(WORDS)} if r.random() < .2 else {})}
        if what == "끊음":
            links = model.edges(data)
            if not links or r.random() > .85:
                return {"일": what, "앞": self.no(), "뒤": self.no()}
            e = r.choice(links)
            if e.get("번호") and r.random() < .5:
                return {"일": what, "번호": e["번호"]}
            op = {"일": what, "앞": e["앞"], "뒤": e["뒤"]} if r.random() > .3 else {"일": what, "앞": e["뒤"], "뒤": e["앞"], "양쪽": r.random() < .8}
            return {**op, **({"어디": r.choice([e["어디"], "이음", "필요", None])} if r.random() < .4 else {}), **({"뜻": e.get("뜻") or "참고"} if r.random() < .15 else {})}
        if what == "열쇠 바꿈":
            return {"일": what, "번호": self.no(("담당",) if r.random() > .1 else None), "새 열쇠": r.choice(["바뀐이름", "", "가/나", "11", *people])}
        return r.choice([{"일": "통째", "자료": {}}, {"일": "없는 일"}, {}, "글", {"일": "고침", "번호": self.no(), "칸": {}}])

    def ops(self):
        n = self.r.choices([1, 2, 3, 5], [70, 15, 10, 5])[0]
        ops = [self.op() for _ in range(n)]
        if n > 1 and self.r.random() < .4:
            ops.append({"일": "이음", "앞": "@1", "뒤": self.no(), "뜻": self.r.choice(["", "참고"])})
        return ops if self.r.random() > .1 else ops[0]

    def sentence(self):
        r, data = self.r, self.data()
        names = [model.name_of(k, x) or "이름" for k, x in model.index(data).values() if k not in ("이음", "문서")]

        def name():
            full = r.choice(names)
            if r.random() < .25:                             # 끝의 괄호와 수량을 빼고 말한다
                full = parse.AMOUNT.sub("", parse.ENDING.sub("", full))
            return full if r.random() < .6 else full[r.randint(0, max(0, len(full) // 3)):][:r.randint(3, 14)]
        people = [*data["담당"], *[v["역할"] for v in data["담당"].values()]]
        return r.choice(SAY).format(f=r.choice(["필요한 날", "메모", "마지막 날", "담당", "날짜", "내용", "근거", "언제까지", "챙길 사람", "목표일"]), n=name(), m=name(), p=name()[:r.randint(3, 14)], d=r.choice(WHEN), e=r.choice(WHEN), k=r.choice([1, 2, 3, 10, 45]), u=r.choice(["일", "주", "달", "개월"]), g=r.choice(SPANS), w=r.choice(people), v=r.choice(people), no=self.no(), no2=self.no())

    def card(self):
        r, nos = self.r, list(model.index(self.data()))
        names = [c["이름"] for c in self.py.ctx.cards.list()][:6]
        odd = r.random() < .3
        return {"이름": r.choice(["rfq-reader", "new-tool", "a", "한글", "Bad_Name", "x-1", *names]), "제목": r.choice(["제목", "", " 제목 "]), "종류": r.choice([*archive.CARD_KINDS, *archive.CARD_KINDS, "엉뚱"]),
                "상태": r.choice(archive.STAGES), "실제": r.choice(archive.REAL), "자료 등급": r.choice(["", None, *archive.GRADES]), "판": r.choice(["", None, "0.1.0", "1.2.3", "v1", "0.1.10"]), "설명": r.choice(WORDS),
                "갈래": r.choice([[], ["함께"], "MBSE", ["없는 갈래"]]) if odd else ["가상설계", "MBSE"], "맡은 이": r.choice(["AX", "", None]),
                "입력": r.choice([[], "", None, [{"이름": "rfq", "꼴": "string", "꼭": "Y", "설명": "가|나\n다"}, {"이름": ""}], [1]]) if odd else [{"이름": "a", "꼭": True}], "출력": [],
                "쓰는 것": r.choice([[], ["rfq-loop"], "ansys-aedt-mcp", ["a", " b ", ""]]), "부르는 법": r.choice(WORDS), "사람이 승인할 곳": r.choice(["", "여기"]), "이은 줄": r.choice([[], ["없는-1"]]) if odd else [r.choice(nos)],
                "단계": [{"단계": 1, "시점": "앞", "등급": "상", "내용": "하기", "사용": "a"}], "도구 목록": [{"이름": "t", "설명": "d", "입력 틀": {"type": "object"}}, {"이름": "u"}],
                "그 밖": r.choice([{}, None, {" 전송 ": "http", "hitl": "after", "expose_a2a": "예", "skills": ["a", "b"], "닿는 시스템": "x", "": 1}])}

    def step(self):
        r = self.r
        what = r.choices(["고치기", "해 보기", "읽기", "되돌리기", "제안", "풀 것", "카드", "사진", "보기"], [38, 6, 22, 8, 6, 3, 6, 5, 6])[0]
        quote = urllib.parse.quote
        if what in ("고치기", "해 보기"):
            self.run("/api/apply", {"일": self.ops(), "까닭": r.choice(["", "시험", "가" * 500]), "누가": r.choice(["", "시험하는 이", None]), **({"해 보기": True} if what == "해 보기" else {})})
        elif what == "읽기":
            ok, got = self.run("/api/read", {"글": "\n".join(self.sentence() for _ in range(r.choice([1, 1, 2, 4])))})
            if ok and got["초안"] and r.random() < .5:
                draft = r.choice(got["초안"])
                self.run("/api/apply", {"일": draft["일"], "어디서": "글", "까닭": draft["말"]})
        elif what == "되돌리기":
            self.run("/api/undo", {"묶음": r.choice(self.batches) if self.batches and r.random() > .05 else "b-없음"})
        elif what == "제안":
            items = self.py.ctx.box.all(closed=True)
            self.run("/api/suggest/" + r.choice(["accept", "accept", "dismiss", "reopen"]), {"열쇠": r.choice(items)["열쇠"] if items and r.random() > .05 else "없는 제안", "까닭": r.choice(["", "그냥"])})
        elif what == "풀 것":
            if r.random() < .6:
                self.notes += self.run("/api/note/add", {"글": r.choice([*WORDS, "모르는 말 " * 300]), "어디서": r.choice(["글", "음성", ""])})[0]
            else:
                self.run("/api/note/" + r.choice(["done", "done", "reopen"]), {"번호": f"풀것-{r.randint(1, self.notes + 1)}", "어떻게": "그냥"})
        elif what == "카드":
            how, name = r.choice(["save", "save", "save", "get", "remove", "export"]), r.choice([*[c["이름"] for c in self.py.ctx.cards.list()], "없는것", "../x"])
            if how == "save":
                self.run("/api/card/save", {"카드": self.card() if r.random() < .97 else "카드", "메모": r.choice(["", "바꿈"])})
            elif how == "get":
                self.run(f"/api/card?name={quote(name)}{r.choice(['', '&version=0.1.0', '&version=9.9.9'])}")
            else:
                self.run("/api/card/" + how, {"이름": name})
        elif what == "사진":
            how, key = r.choice(["save", "save", "load", "compare", "remove"]), r.choice(self.shots) if self.shots else "없는사진"
            if how == "save":
                ok, got = self.run("/api/snap/save", {"이름": r.choice(["1차 점검 전", "", "가/나:다*?", "__x__", " 빈칸 ", "긴 이름 " * 20]), "메모": "메모"})
                self.shots += [got["열쇠"]] if ok else []
            elif how == "compare":
                self.run("/api/snap/compare?key=" + quote(key))
            else:
                self.run("/api/snap/" + how, {"열쇠": key})
        else:
            self.run(r.choice(["/api/changes?limit=5", "/api/changes?limit=9&since=" + quote(r.choice(SINCE)), "/api/suggestions?closed=1", "/api/archive", "/api/pulse", "/api/item?id=" + quote(self.no()), "/api/item?id=" + quote(self.no())]))


def compare(seed, count, folder):
    """folder(임시 폴더)에서 일 count 개를 두 쪽에 시킨다 → (다른 것들의 글, 한 일의 수)"""
    folder = pathlib.Path(folder)
    shutil.copyfile(REAL_PLAN, folder / "준비_자료.json")
    py = Python(folder)
    with py.clock():
        what = json.loads(json.dumps(onefile.seed(py.ctx.store), ensure_ascii=False))
        play = Play(seed, py)
        for i in range(count):
            play.step()
            if i % 7 == 0:
                play.run("/api/state")
        for path in ("/api/state", "/api/archive", "/api/changes?limit=100000"):
            play.run(path)
    js = run_js({"자료": what, "때": NOW.isoformat(), "일": [*play.steps, ["/local/plan", {}]]})
    gaps = []
    for i, (step, a, b) in enumerate(zip(play.steps, play.outs, js["답"])):
        if not a[0] and not b[0] and any(w in t for w in INNER for t in (a[1], b[1])):
            continue
        out = ("내용",) if step[0] == "/api/card/export" else ()      # 내보낸 파일의 글은 설치 없이 여는 판만 돌려준다
        a, b = [plain(a[0]), plain(a[1], out)], [plain(b[0]), plain(b[1], out)]
        if a != b:
            gaps.append(f"{i}번째 {json.dumps(step, ensure_ascii=False)[:400]}\n  {first_gap(a, b)}")
    mine = (folder / "준비_자료.json").read_bytes()                      # 한 번도 고치지 않았으면 파이썬 쪽은 파일을 처음 글 그대로 둔다
    mine = jsonfmt.dumps(py.ctx.store.data()) if mine == REAL_PLAN.read_bytes() else mine.decode("utf-8")
    if js["내려받음"][-1:] != [["준비_자료.json", mine]]:
        gaps.append("마지막 계획 파일이 다르다")
    return gaps, len(play.steps)


if __name__ == "__main__":
    os.environ["PLANBOARD_TODAY"] = "2026-12-22"
    first, many, times = (int(x) for x in (*sys.argv[1:], *("1", "150", "1")[len(sys.argv) - 1:]))
    worst = 0
    for s in range(first, first + times):
        with tempfile.TemporaryDirectory(prefix="planboard_pair_") as tmp:
            found, did = compare(s, many, tmp)
        worst += len(found)
        print(f"씨앗 {s}: 일 {did}개 · 다른 것 {len(found)}", *found[:3], sep="\n", flush=True)
    sys.exit(bool(worst))
