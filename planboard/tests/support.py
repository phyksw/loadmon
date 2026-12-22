# -*- coding: utf-8 -*-
"""시험이 함께 쓰는 바탕.

· 시험 하나 = 임시 폴더 하나. 진짜 계획 자료(준비_자료.json)는 읽어서 베끼기만 하고, 환경 변수
  PLANBOARD_PLAN · PLANBOARD_DATA · PLANBOARD_TODAY 로 작업판이 그 사본만 보게 한다.
· 진짜 자료와 planboard/data 에는 쓰지 않는다. 이 약속은 시험마다 스스로 확인한다(setUp 의 '약속 확인').
· 진짜 자료는 사람이 계속 고치는 파일이다. 그래서 줄 수·상태 같은 값은 못 박지 않고, 사본에 직접 더한 줄이나
  그때그때 고른 줄로 본다. 글 읽기 시험처럼 이름이 꼭 맞아야 하는 줄이 없어졌으면 그 시험은 건너뛴다.
"""
import copy
import http.client
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.dont_write_bytecode = True                         # __pycache__ 를 남기지 않는다(명령줄의 PYTHONDONTWRITEBYTECODE=1 과 같은 뜻)

from planboard import archive, model, paths, server    # noqa: E402
from planboard import store as st                      # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
REAL_PLAN = ROOT / "_plan" / "tracks3" / "prep" / "준비_자료.json"
REAL_DATA = ROOT / "planboard" / "data"
TODAY = "2026-12-22"
BUSY_PORTS = (9401, 9410, 9411, 11434, 8091, 8092)     # 이 PC에서 다른 것이 쓰는 포트 — 시험은 건드리지 않는다


def inside(path, folder):
    """path 가 folder 안(또는 folder 자신)인가"""
    return pathlib.Path(path).resolve().is_relative_to(pathlib.Path(folder).resolve())


def changed(old, new):
    """두 자료에서 줄이 달라진 번호들(더한 것·지운 것도 들어간다)"""
    a, b = model.index(old), model.index(new)
    return {no for no in set(a) | set(b) if (a.get(no) or (None, None))[1] != (b.get(no) or (None, None))[1]}


def no_week_ids(obj):
    """'이번 2주' 줄의 번호를 뺀 사본(파일에는 번호가 없다가 작업판이 처음 쓸 때 붙는다)"""
    obj = copy.deepcopy(obj)
    obj["이번 2주"] = [{k: v for k, v in row.items() if k != "번호"} for row in obj.get("이번 2주") or []]
    return obj


class PlanCase(unittest.TestCase):
    """self.tmp(임시 폴더) · self.plan(사본 파일) · self.data_dir(작업판 폴더) · self.store · self.original(사본의 처음 bytes)"""
    maxDiff = None

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="planboard_test_")
        self.addCleanup(folder.cleanup)
        self.tmp = pathlib.Path(folder.name).resolve()
        self.plan = self.tmp / "준비_자료.json"
        self.data_dir = self.tmp / "data"
        shutil.copyfile(REAL_PLAN, self.plan)                       # 진짜 자료는 읽기만 한다
        self.original = self.plan.read_bytes()
        env = mock.patch.dict(os.environ, {"PLANBOARD_PLAN": str(self.plan), "PLANBOARD_DATA": str(self.data_dir), "PLANBOARD_TODAY": TODAY})
        env.start()
        self.addCleanup(env.stop)                                   # 끝나면 환경 변수를 처음대로 되돌린다
        os.environ.pop("PLANBOARD_PRACTICE", None)
        # 약속 확인 1 — 작업판이 보는 곳이 모두 임시 폴더 안이다(진짜 자료·planboard/data 가 아니다)
        self.assertEqual((paths.plan_path(), paths.data_dir(), paths.practice()), (self.plan, self.data_dir, False))
        self.store = st.Store()                                     # 환경 변수로 찾은 자리
        for path in (self.store.plan, self.store.dir, *self.store.outputs()):
            self.assertTrue(inside(path, self.tmp), path)
            self.assertFalse(inside(path, REAL_PLAN) or inside(path, REAL_DATA), path)
        # 약속 확인 2 — 파일을 쓰는 길(store.write_text)이 임시 폴더 밖을 향하면 그 자리에서 막고, 시험 끝에 한 번 더 본다
        self.outside = []
        self._write = st.write_text
        guard = mock.patch.object(st, "write_text", self._guarded_write)
        guard.start()
        self.addCleanup(guard.stop)
        self.addCleanup(self._check_outside)

    def _guarded_write(self, path, text):
        if not inside(path, self.tmp):
            self.outside.append(str(path))
            raise AssertionError(f"시험이 임시 폴더 밖에 쓰려 했다: {path}")
        return self._write(path, text)

    def _check_outside(self):
        self.assertEqual(self.outside, [], "시험이 임시 폴더 밖에 쓰려 했다")

    # ---- 자주 쓰는 것
    def assert_untouched(self):
        """사본 파일이 처음 베낀 그대로다(한 글자도 다시 쓰지 않았다)"""
        self.assertEqual(self.plan.read_bytes(), self.original)

    def records_after(self, seq):
        """그 순번 뒤에 적힌 기록들"""
        return [r for r in self.store.log() if r.get("순번", 0) > seq]

    def person(self):
        """담당 줄임말 하나"""
        return next(iter(self.store.data()["담당"]))

    def some(self, kind, at=0):
        """그 종류의 at 번째 줄 번호(그만큼 없으면 이 시험은 건너뛴다)"""
        rows = model.rows(self.store.data(), kind)
        if len(rows) <= at:
            self.skipTest(f"계획에 '{kind}' 줄이 {at + 1}개보다 적다")
        return rows[at]["번호"]

    def add_gear(self, name="시험용 측정기 1대"):
        """사본에 갖출 것(장비) 한 줄을 더하고 그 번호를 낸다"""
        out = self.store.apply([{"일": "더함", "종류": "갖출 것", "칸": {"이름": name, "묶음": "장비", "누구에게": self.person()}}], "시험", "시험")
        return out["새 번호"][0]


class HttpCase(PlanCase):
    """작업판 서버를 127.0.0.1 의 빈 포트(운영체제가 고른다)에 띄우고, 시험이 끝나면 내린다."""
    seed = ()                                                       # make() 가 처음 넣어 둘 카드(빨리 돌리려고 비워 둔다)

    def setUp(self):
        super().setUp()
        with mock.patch.object(archive, "seed_cards", return_value=[dict(card) for card in self.seed]):
            self.httpd, self.ctx = server.make(0, self.store)
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")
        self.assertNotIn(self.ctx.port, BUSY_PORTS)
        self.base = f"http://127.0.0.1:{self.ctx.port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # 프록시 설정이 있어도 곧장 간다

    def _stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def send(self, path, body=None, headers=None, marker=True, raw=None):
        """요청 하나 → (상태, 머리말, 본문 bytes). body(묶음)나 raw(bytes)를 주면 POST 다. body 는 UTF-8 JSON 으로 보낸다."""
        heads = dict(headers or {})
        data = raw if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        if data is not None:
            heads.setdefault("Content-Type", "application/json; charset=utf-8")
            if marker:
                heads.setdefault("X-Planboard", "1")
        req = urllib.request.Request(self.base + path, data=data, headers=heads, method="GET" if data is None else "POST")
        try:
            with self.opener.open(req, timeout=20) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read()

    def get(self, path, headers=None):
        code, _heads, raw = self.send(path, headers=headers)
        return code, json.loads(raw.decode("utf-8"))

    def post(self, path, body, **kw):
        code, _heads, raw = self.send(path, body, **kw)
        return code, json.loads(raw.decode("utf-8"))

    def refused(self, path, body=None, headers=None, marker=True, raw=None):
        """거절될 요청의 상태. 서버가 본문을 읽기 전에 거절하면 윈도우에서는 답 대신 연결이 끊겨 보일 때가 있다 → None"""
        try:
            return self.send(path, body, headers, marker, raw)[0]
        except urllib.error.URLError as e:
            if isinstance(e.reason, ConnectionError):
                return None
            raise
        except (ConnectionError, http.client.HTTPException):
            return None
