# -*- coding: utf-8 -*-
"""화면 뒤의 서버(server.py)를 127.0.0.1 의 빈 포트에 띄워 urllib 로 부른다: 상태 읽기, 다른 곳에서 온 요청 거절,
고치기와 바뀐 기록, 틀린 파일 위에는 쓰지 않기, 화면 파일, 없는 주소.

누르지 않는 곳: /api/rebuild(현황판·요청서 만들기)와 /api/voice(받아쓰기 모델을 켠다)."""
import contextlib
import io
import json
import socket
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from planboard import model, paths, server
from planboard.model import Wrong

from .support import HttpCase, PlanCase, inside

KEYS = {"자료", "틀", "상수", "한눈", "제안", "풀 것", "깃발", "문제", "순번", "받아쓰기", "설정", "연결", "연습", "자료 파일"}
BROKEN = '{\n  "문서": {"제목": "깨진 자료",\n}\n'.encode("utf-8")
CARD = {"이름": "test-reader", "제목": "시험용 읽는 agent", "종류": "agent", "상태": "구상", "실제": "없음"}


class Reading(HttpCase):
    def test_state_has_the_expected_top_level_keys(self):
        code, heads, raw = self.send("/api/state")
        self.assertEqual((code, heads["Content-Type"]), (200, "application/json; charset=utf-8"))
        self.assertIsNone(heads.get("Access-Control-Allow-Origin"))                   # 다른 곳에서 부르도록 허락하지 않는다
        self.assertEqual((heads["X-Frame-Options"], heads["Content-Security-Policy"]), ("DENY", "frame-ancestors 'none'"))      # 다른 페이지 안에 끼워 넣지 못한다
        self.assertEqual(self.get("/api/pulse")[1]["열쇠"], [state_seq := self.store.last_seq(), len(self.ctx.box.all()), 0, "", "2026-12-22"])
        self.assertEqual(state_seq, json.loads(raw.decode("utf-8"))["순번"])
        state = json.loads(raw.decode("utf-8"))
        self.assertEqual(KEYS - set(state), set())
        self.assertEqual((state["자료 파일"], state["연습"], state["문제"]), (str(self.plan), False, ""))
        self.assertEqual(state["자료"], self.store.data())
        self.assertEqual((state["순번"], len(state["연결"])), (self.store.last_seq(), len(model.edges(state["자료"]))))
        self.assertEqual(set(state["틀"]), set(model.KINDS))
        self.assertEqual(set(state["받아쓰기"]), {"됨", "까닭", "모델"})
        self.assert_untouched()                                                       # 읽기만으로는 파일을 다시 쓰지 않는다

    def test_static_files_are_served_as_they_are(self):
        for path, name, ctype in (("/", "index.html", "text/html; charset=utf-8"), ("/index.html", "index.html", "text/html; charset=utf-8"),
                                  ("/app.js", "app.js", "text/javascript; charset=utf-8"), ("/view3d.js", "view3d.js", "text/javascript; charset=utf-8"),
                                  ("/app.css", "app.css", "text/css; charset=utf-8")):
            with self.subTest(path):
                code, heads, raw = self.send(path)
                self.assertEqual((code, heads["Content-Type"]), (200, ctype))
                self.assertTrue(raw)
                self.assertEqual(raw, (paths.WEB / name).read_bytes())

    def test_unknown_paths_are_404(self):
        for path in ("/nope", "/api/nope", "/store.py", "/web/app.js", "/app.js/x", "/../planboard/store.py"):
            with self.subTest(path):
                code, _heads, raw = self.send(path)
                self.assertEqual(code, 404)
                self.assertIn("틀림", json.loads(raw.decode("utf-8")))
        self.assertEqual(self.post("/api/nope", {})[0], 404)
        self.assertEqual(self.get("/api/item?id=" + urllib.parse.quote("없는-99"))[0], 400)       # 있는 주소에 틀린 값은 400


class Refusing(HttpCase):
    """다른 웹 페이지나 다른 PC가 몰래 부르지 못하게 하는 두 가지: Host 머리말과 X-Planboard 머리말."""

    def setUp(self):
        super().setUp()
        self.store.data()
        self.seq = self.store.last_seq()
        self.body = {"일": [{"일": "고침", "번호": self.some("마일스톤"), "칸": {"기준": "몰래 고치려던 기준"}}]}

    def test_post_without_the_marker_header_is_refused(self):
        code, _heads, raw = self.send("/api/apply", raw=b"", marker=False)             # 본문 없이 보내면 답이 늘 온전히 온다
        self.assertEqual(code, 403)
        self.assertIn("틀림", json.loads(raw.decode("utf-8")))
        self.assertEqual(self.refused("/api/apply", self.body, marker=False), 403)
        self.assertEqual(self.refused("/api/apply", self.body, headers={"X-Planboard": "0"}), 403)
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)
        self.assertEqual(self.post("/api/apply", self.body)[0], 200)                   # 같은 것을 머리말과 함께 보내면 된다

    def test_foreign_host_header_is_refused(self):
        for host in ("evil.example", f"evil.example:{self.ctx.port}", f"127.0.0.1.evil.example:{self.ctx.port}"):
            with self.subTest(host):
                self.assertEqual(self.send("/api/state", headers={"Host": host})[0], 403)
                self.assertEqual(self.send("/", headers={"Host": host})[0], 403)
                self.assertEqual(self.send("/api/apply", raw=b"", headers={"Host": host})[0], 403)
        self.assertEqual(self.refused("/api/apply", self.body, headers={"Host": "evil.example"}), 403)
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)
        self.assertEqual(self.send("/api/state", headers={"Host": f"localhost:{self.ctx.port}"})[0], 200)       # 이 PC의 이름으로는 된다


class Writing(HttpCase):
    def setUp(self):
        super().setUp()
        self.plan_data = self.store.data()
        self.mile = self.some("마일스톤")
        self.seq = self.store.last_seq()
        self.op = {"일": "고침", "번호": self.mile, "칸": {"기준": "화면에서 고친 기준"}}

    def test_apply_changes_the_plan_and_shows_up_in_changes(self):
        code, out = self.post("/api/apply", {"일": [self.op], "누가": "화면 쓰는 이", "까닭": "시험"})
        self.assertEqual(code, 200)
        self.assertTrue(out["묶음"])
        self.assertEqual(len(out["글"]), 1)
        on_disk = json.loads(self.plan.read_text(encoding="utf-8"))
        self.assertEqual(next(r for r in on_disk["마일스톤"] if r["번호"] == self.mile)["기준"], "화면에서 고친 기준")
        code, got = self.get("/api/changes")
        self.assertEqual((code, got["순번"], len(got["묶음"])), (200, self.seq + 1, 1))
        first = got["묶음"][0]
        self.assertEqual((first["묶음"], first["누가"], first["어디서"], first["까닭"], first["되돌려짐"]), (out["묶음"], "화면 쓰는 이", "화면", "시험", False))
        self.assertEqual((first["바뀐 것"][0]["번호"], first["바뀐 것"][0]["뒤"], len(first["글"])), (self.mile, "화면에서 고친 기준", 1))
        code, item = self.get("/api/item?id=" + urllib.parse.quote(self.mile))
        self.assertEqual((code, item["지난 일"][0]["묶음"]), (200, out["묶음"]))
        code, back = self.post("/api/undo", {"묶음": out["묶음"]})                    # 되돌리기도 같은 길로
        self.assertEqual((code, len(back["바뀐 것"])), (200, 1))
        self.assertEqual(self.store.data(), self.plan_data)
        self.assertTrue(self.get("/api/changes")[1]["묶음"][1]["되돌려짐"])

    def test_dry_run_and_wrong_ops_do_not_write(self):
        code, out = self.post("/api/apply", {"일": [self.op], "해 보기": True})
        self.assertEqual((code, out["묶음"], len(out["바뀐 것"])), (200, None, 1))
        whole = {"일": "통째", "자료": dict(self.plan_data, 작업=[])}
        for name, ops in (("통째", [whole]), ("되돌림", [{"일": "되돌림", "줄": []}]), ("맞는 일에 섞은 통째", [self.op, whole]),
                          ("없는 번호", [{"일": "지움", "번호": "없는-99"}]), ("빈 목록", [])):
            with self.subTest(name):
                code, out = self.post("/api/apply", {"일": ops})
                self.assertEqual(code, 400)
                self.assertTrue(out["틀림"])
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)

    def test_bodies_that_are_not_a_json_object_are_refused(self):
        self.assertEqual(self.send("/api/apply", raw="일=고침".encode("utf-8"), headers={"Content-Type": "application/x-www-form-urlencoded"})[0], 415)
        self.assertEqual(self.send("/api/apply", raw=b"{not json")[0], 400)
        self.assertEqual(self.send("/api/apply", raw=b"[1, 2]")[0], 400)
        self.assert_untouched()

    def test_broken_plan_file_refuses_apply_and_is_left_alone(self):
        self.plan.write_bytes(BROKEN)
        code, out = self.post("/api/apply", {"일": [self.op]})
        self.assertEqual(code, 400)
        self.assertIn("자료 파일이 틀려 있어 고칠 수 없다", out["틀림"])
        self.assertEqual(self.plan.read_bytes(), BROKEN)                              # 틀린 파일은 그대로 둔다
        code, state = self.get("/api/state")
        self.assertEqual(code, 200)
        self.assertIn("JSON 문법이 틀렸다", state["문제"])
        self.assertEqual(state["자료"], self.plan_data)                               # 마지막으로 맞았던 자료를 보여 준다
        self.assertTrue(self.get("/api/pulse")[1]["열쇠"][3])
        self.assertEqual(self.plan.read_bytes(), BROKEN)
        self.plan.write_bytes(self.original)                                          # 파일을 바로잡으면 다시 된다
        self.assertEqual(self.post("/api/apply", {"일": [self.op]})[0], 200)
        self.assertEqual(self.get("/api/state")[1]["문제"], "")

    def test_suggestion_from_an_agent_is_accepted_on_the_screen(self):
        key = self.ctx.box.add("기준을 이렇게 적자", [self.mile], [self.op], "시험 에이전트")["번호"]
        self.assertIn(key, [i["열쇠"] for i in self.get("/api/suggestions")[1]["제안"]])
        self.assert_untouched()
        self.assertEqual(self.post("/api/suggest/dismiss", {"열쇠": key, "까닭": "나중에"})[1]["상태"], "넘김")
        self.assertNotIn(key, [i["열쇠"] for i in self.get("/api/suggestions")[1]["제안"]])
        self.assertEqual(self.post("/api/suggest/reopen", {"열쇠": key})[1]["상태"], "열림")
        code, out = self.post("/api/suggest/accept", {"열쇠": key, "누가": "화면 쓰는 이"})
        self.assertEqual((code, len(out["글"])), (200, 1))
        self.assertEqual(model.index(self.store.data())[self.mile][1]["기준"], "화면에서 고친 기준")
        self.assertEqual(self.get("/api/changes")[1]["묶음"][0]["어디서"], "제안")
        self.assertEqual(self.post("/api/suggest/accept", {"열쇠": key})[0], 400)       # 이미 받아들인 것

    def test_reading_text_gives_drafts_without_writing(self):
        code, got = self.post("/api/read", {"글": "오늘 점심 뭐 먹지"})
        self.assertEqual((code, got["초안"], got["못 읽은 것"]), (200, [], ["오늘 점심 뭐 먹지"]))
        code, note = self.post("/api/note/add", {"글": "오늘 점심 뭐 먹지", "누가": "화면 쓰는 이"})        # 못 읽은 말은 풀 것으로 넘긴다
        self.assertEqual((code, note["상태"]), (200, "열림"))
        self.assertEqual(self.post("/api/note/done", {"번호": note["번호"], "어떻게": "버림"})[1]["상태"], "풀림")
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)

    def test_words_from_another_agent_do_not_change_the_plan(self):
        card = self.get("/.well-known/agent-card.json")[1]
        self.assertEqual(card["supportedInterfaces"][0]["url"], f"http://127.0.0.1:{self.ctx.port}/a2a")
        message = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage",
                   "params": {"message": {"role": "ROLE_USER", "parts": [{"text": "오늘 점심 뭐 먹지"}]}, "metadata": {"sender": "바깥 agent"}}}
        code, out = self.post("/a2a", message, marker=False)                           # 다른 agent 는 화면의 머리말 없이 보낸다
        self.assertEqual(code, 200)
        task = out["result"]["task"]
        self.assertEqual((task["status"]["state"], task["metadata"]["보낸 쪽"]), ("TASK_STATE_COMPLETED", "바깥 agent"))
        put = task["artifacts"][0]["parts"][0]["data"]
        self.assertEqual((put["제안"], len(put["풀 것"])), ([], 1))
        self.assertEqual([n["글"] for n in self.ctx.notes.list()], ["오늘 점심 뭐 먹지"])
        self.assertEqual(self.post("/a2a", {"jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": task["id"]}}, marker=False)[1]["result"]["id"], task["id"])
        self.assertEqual(self.post("/a2a", {"jsonrpc": "2.0", "id": 3, "method": "DeleteEverything"}, marker=False)[1]["error"]["code"], -32601)
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)

    def test_archive_endpoints_keep_their_files_inside_the_temp_folder(self):
        code, saved = self.post("/api/card/save", {"카드": dict(CARD), "메모": "화면에서 저장"})
        self.assertEqual((code, saved["판"]), (200, "0.1.0"))
        self.assertEqual([c["이름"] for c in self.get("/api/archive")[1]["카드"]], ["test-reader"])
        self.assertEqual(self.get("/api/card?name=test-reader")[1]["판 메모"], "화면에서 저장")
        code, out = self.post("/api/card/export", {"이름": "test-reader"})
        self.assertEqual((code, len(out["쓴 파일"])), (200, 2))
        for f in out["쓴 파일"]:
            self.assertTrue(inside(f, self.data_dir / "내보냄"), f)
        code, snap = self.post("/api/snap/save", {"이름": "화면 사진"})
        self.assertEqual(code, 200)
        self.assert_untouched()                                                       # 여기까지는 계획을 바꾸지 않는다
        self.assertEqual(self.post("/api/apply", {"일": [self.op]})[0], 200)
        self.assertEqual(len(self.get("/api/snap/compare?key=" + urllib.parse.quote(snap["열쇠"]))[1]["글"]), 1)
        code, out = self.post("/api/snap/load", {"열쇠": snap["열쇠"]})
        self.assertEqual(code, 200)
        self.assertTrue(out["글"] and out["자동 저장"])
        self.assertEqual(self.store.data(), self.plan_data)
        self.assertEqual(self.post("/api/snap/load", {"열쇠": "../기록"})[0], 400)


class Seeding(HttpCase):
    seed = ({"이름": "seed-one", "제목": "처음 넣어 둘 카드 하나", "종류": "프로그램", "상태": "구상", "실제": "없음"},)

    def test_make_puts_the_seed_cards_into_the_archive(self):
        code, got = self.get("/api/archive")
        self.assertEqual((code, [c["이름"] for c in got["카드"]], got["사진"]), (200, ["seed-one"], []))
        self.assertEqual(set(got["카드 틀"]), {"종류", "상태", "실제", "자료 등급"})
        self.assertTrue(inside(self.ctx.cards.dir, self.data_dir))
        self.assert_untouched()


class RefusingWithBody(HttpCase):
    """몸통이 있는 요청을 읽기 전에 거절해도 답이 끊기지 않고 온다(2026-12-22 에 고친 것 — 전에는 윈도우에서 가끔 연결이 끊겨 보였다)."""

    def setUp(self):
        super().setUp()
        self.store.data()
        self.seq = self.store.last_seq()
        self.op = {"일": "고침", "번호": self.some("마일스톤"), "칸": {"기준": "몰래 고치려던 기준 " + "가" * 700}}        # 약 2 KB

    def test_refusals_always_arrive(self):
        body = {"일": [self.op]}
        for i in range(40):
            self.assertEqual(self.refused("/api/apply", body, marker=False), 403, i)
            self.assertEqual(self.refused("/api/apply", body, headers={"Host": "evil.example"}), 403, i)
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)

    def test_refusal_closes_the_connection(self):
        code, heads, raw = self.send("/api/apply", {"일": [self.op]}, marker=False)
        self.assertEqual((code, heads.get("Connection")), (403, "close"))
        self.assertIn("틀림", json.loads(raw.decode("utf-8")))

    def test_body_over_the_limit_is_413(self):
        big = b"{" + b" " * server.JSON_MAX + b"}"
        for i in range(5):
            self.assertEqual(self.refused("/api/apply", raw=big), 413, i)
        self.assertEqual(self.refused("/api/apply", raw=b"{}", headers={"Content-Length": "-5"}), 413)
        self.assert_untouched()
        self.assertEqual(self.post("/api/apply", {"일": [{"일": "고침", "번호": self.op["번호"], "칸": {"기준": "보통 크기"}}]})[0], 200)


class Lists(HttpCase):
    def test_closed_ones_are_listed_and_can_be_opened_again(self):
        no = self.post("/api/note/add", {"글": "못 읽은 말", "어디서": "글"})[1]["번호"]
        self.assertEqual(self.post("/api/note/done", {"번호": no, "어떻게": "화면에서 닫음"})[1]["상태"], "풀림")
        self.assertEqual([n["번호"] for n in self.get("/api/suggestions")[1]["풀 것"]], [])
        self.assertEqual([(n["번호"], n["상태"]) for n in self.get("/api/suggestions?closed=1")[1]["풀 것"]], [(no, "풀림")])
        self.assertEqual(self.post("/api/note/reopen", {"번호": no})[1]["상태"], "열림")
        self.assertEqual([n["번호"] for n in self.get("/api/state")[1]["풀 것"]], [no])

    def test_changes_say_how_many_there_are_in_all(self):
        mile = self.some("마일스톤")
        for word in ("하나", "둘", "셋"):
            self.store.apply([{"일": "고침", "번호": mile, "칸": {"기준": word}}], "시험")
        got = self.get("/api/changes?limit=2")[1]
        self.assertEqual((len(got["묶음"]), got["모두"]), (2, len(self.store.changes())))


class OpenedTwice(HttpCase):
    """더블클릭을 두 번 해도 작업판은 하나다(2026-12-23 에 고친 것: 윈도우에서는 두 프로그램이 같은 포트를 함께 잡을 수 있었다)."""

    def test_the_same_port_is_not_shared(self):
        with self.assertRaises(OSError):
            server.make(self.ctx.port, self.store)

    def test_the_running_board_is_recognised_by_its_plan(self):
        self.assertEqual(self.get("/api/who"), (200, {"자료 파일": str(self.plan), "프로그램 판": server.CODE}))
        self.assertEqual(server.knock(self.ctx.port, self.store.plan), (True, server.CODE))
        self.assertEqual(server.knock(self.ctx.port, self.tmp / "다른_자료.json"), (True, None))

    def test_serving_again_only_opens_the_browser(self):
        with mock.patch("webbrowser.open") as opened, contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(server.serve(self.ctx.port), 0)
        opened.assert_called_once_with(f"http://127.0.0.1:{self.ctx.port}/")
        self.assertIn("이미 켜져 있다", said.getvalue())
        self.assertNotIn("고치기 전", said.getvalue())

    def test_an_older_board_still_running_is_said(self):
        with mock.patch.object(server, "CODE", "새것"), mock.patch("webbrowser.open"), contextlib.redirect_stdout(io.StringIO()) as said:
            with mock.patch.object(self.ctx, "whoami", side_effect=Wrong("그런 주소가 없다")), mock.patch.object(self.ctx, "state", return_value={"자료 파일": str(self.store.plan)}):      # 판을 적지 않던 때의 것
                self.assertEqual(server.serve(self.ctx.port), server.OLDER)      # 0 이 아니라서 실행 파일이 창을 닫지 않고 이 알림을 보여 준다
        self.assertIn("켜져 있는 것은 고치기 전의 작업판이다", said.getvalue())


class Ports(PlanCase):
    """다른 프로그램이 그 포트를 쓰고 있을 때(2026-12-23 에 고친 것)"""

    def other(self, answer=None, host="127.0.0.1"):
        """남의 프로그램 흉내. answer=None 이면 받기만 하고 답하지 않는다 → 포트"""
        ear = socket.socket()
        ear.bind((host, 0))
        ear.listen(8)
        self.addCleanup(ear.close)

        def talk(con):
            with con, contextlib.suppress(OSError):
                if answer is None:
                    con.recv(65536)
                    time.sleep(5)
                    return
                con.recv(65536)
                for piece in answer():
                    con.sendall(piece)

        def loop():
            with contextlib.suppress(OSError):
                while True:
                    threading.Thread(target=talk, args=(ear.accept()[0],), daemon=True).start()
        threading.Thread(target=loop, daemon=True).start()
        return ear.getsockname()[1]

    def open_board(self, port, **more):
        """serve() 를 다른 줄기에서 켠다 → (한 말, 열린 포트, 끄는 법)"""
        got, listen = [], server.listen

        def catch(ctx, n):
            httpd = listen(ctx, n)
            got.append((httpd, ctx.port))
            return httpd
        said = io.StringIO()
        with mock.patch.object(server, "listen", catch):
            def run():
                with contextlib.redirect_stdout(said), contextlib.suppress(OSError):
                    server.serve(port, open_browser=False, **more)
            t = threading.Thread(target=run, daemon=True)
            t.start()
            for _ in range(400):
                if "끝내려면" in said.getvalue() or not t.is_alive():
                    break
                time.sleep(0.02)

        def close():
            for httpd, _port in got:
                httpd.shutdown()
            t.join(10)
            self.assertFalse(t.is_alive())
        return said, got[-1][1] if got else None, close

    def test_a_program_that_never_answers_does_not_hold_us(self):
        def endless():
            yield b"HTTP/1.0 200 OK\r\n\r\n"
            while True:
                time.sleep(0.02)
                yield b" " * 1000
        for name, answer in (("답이 없는 것", None), ("끝없이 답하는 것", endless), ("바로 끊는 것", lambda: []), ("웹 화면", lambda: [b"HTTP/1.0 200 OK\r\n\r\n<html></html>"]), ("다른 묶음", lambda: [b"HTTP/1.0 200 OK\r\n\r\n[1]"])):
            with self.subTest(name):
                start = time.monotonic()
                self.assertEqual(server.knock(self.other(answer), self.plan, wait=0.4), (True, None))
                self.assertLess(time.monotonic() - start, 3)
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()
        self.assertEqual(server.knock(port, self.plan, wait=0.4), (False, None))

    def test_a_taken_port_moves_us_to_another_and_we_are_found_there_again(self):
        busy = self.other(lambda: [b"HTTP/1.0 200 OK\r\n\r\n{}"], host="0.0.0.0")                 # 0.0.0.0 으로 연 것은 포트를 잡아 봐도 드러나지 않는다
        said, port, close = self.open_board(busy)
        try:
            self.assertNotEqual(port, busy)
            self.assertIn(f"http://127.0.0.1:{port}/", said.getvalue())
            again, _none, _close = self.open_board(busy)
            self.assertIn(f"이미 켜져 있다: http://127.0.0.1:{port}/", again.getvalue())                # 다른 포트로 열어 둔 것도 찾아간다
            with self.assertRaisesRegex(Wrong, "다른 프로그램이 쓰고 있다"):
                server.serve(busy, open_browser=False, fixed=True)
        finally:
            close()
        self.assertFalse((self.data_dir / "켜진 곳.json").exists())

    def test_a_folder_we_cannot_write_is_not_called_a_port_problem(self):
        with mock.patch.object(server.st, "write_text", side_effect=OSError(13, "막힘")), self.assertRaises((Wrong, OSError)) as told:
            server.serve(0, open_browser=False)
        self.assertNotIn("포트", str(told.exception))


if __name__ == "__main__":
    unittest.main()
