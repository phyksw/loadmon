# -*- coding: utf-8 -*-
"""MCP 서버(mcp_server.py)를 같은 프로세스 안에서 부른다: 두 세대의 인사, 도구 18개, 제안만 되고 계획은 못 고침,
틀린 요청은 예외가 아니라 오류로, 한 줄씩 주고받기, 시작할 때 카드 넣어 두기."""
import io
import json
import sys
import types
import unittest
from unittest import mock

from planboard import archive, graph, mcp_server, model, monitor, suggest

from .support import PlanCase

NAMES = {"plan_overview", "plan_changes", "plan_find", "plan_item", "plan_impact", "plan_suggestions", "plan_try", "plan_suggest",
         "plan_read_text", "plan_notes", "plan_note_done", "plan_snapshot", "archive_list", "archive_get", "archive_save",
         "agent_log", "agent_activity", "plan_handoff"}
CARD = {"이름": "test-reader", "제목": "시험용 읽는 agent", "종류": "agent", "상태": "구상", "실제": "없음"}


class McpCase(PlanCase):
    def setUp(self):
        super().setUp()
        self.srv = mcp_server.McpServer(self.store, caller="시험 에이전트")
        self.sent = 0

    def rpc(self, method, params=None, version=None):
        """요청 하나 → 응답. version 을 주면 새 세대처럼 params._meta 에 판을 적는다."""
        self.sent += 1
        msg = {"jsonrpc": "2.0", "id": self.sent, "method": method}
        if params is not None or version:
            msg["params"] = dict(params or {})
            if version:
                msg["params"]["_meta"] = {mcp_server.META_VER: version}
        out = self.srv.handle(msg)
        self.assertEqual((out["jsonrpc"], out["id"]), ("2.0", self.sent))
        return out

    def tool(self, name, args=None):
        """도구를 부른다 → (structuredContent, isError). 프로토콜 오류가 아니라 도구 결과로 돌아와야 한다."""
        out = self.rpc("tools/call", {"name": name, "arguments": args or {}})
        self.assertIn("result", out, out)
        res = out["result"]
        text = res["content"][0]["text"]
        self.assertEqual(res["content"][0]["type"], "text")
        if len(text) <= mcp_server.TEXT_MAX:
            self.assertEqual(json.loads(text), json.loads(json.dumps(res["structuredContent"], ensure_ascii=False)))
        return res["structuredContent"], res["isError"]


class Protocol(McpCase):
    def test_legacy_initialize_echoes_a_supported_version(self):
        for version in mcp_server.LEGACY:
            got = self.rpc("initialize", {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "시험 클라이언트", "version": "0"}})["result"]
            self.assertEqual(got["protocolVersion"], version)
        self.assertEqual(got["serverInfo"]["name"], "planboard")
        self.assertIn("tools", got["capabilities"])
        self.assertTrue(got["instructions"])
        self.assertEqual(self.rpc("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"], mcp_server.LEGACY[0])     # 모르는 판이면 서버가 아는 판
        self.assertIsNone(self.srv.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(self.rpc("ping")["result"], {})
        self.assertEqual(len(self.rpc("tools/list")["result"]["tools"]), 18)

    def test_modern_discover_and_versioned_requests(self):
        version = mcp_server.MODERN[0]
        got = self.rpc("server/discover", version=version)["result"]
        self.assertEqual(got["supportedVersions"], list(mcp_server.MODERN))
        self.assertIn("tools", got["capabilities"])
        self.assertEqual(got["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "planboard")
        self.assertEqual(got["resultType"], "complete")
        self.assertEqual(self.rpc("server/discover")["result"]["supportedVersions"], list(mcp_server.MODERN))      # 판을 적지 않고 물어도 답한다
        listed = self.rpc("tools/list", version=version)["result"]
        self.assertEqual((len(listed["tools"]), listed["resultType"]), (18, "complete"))
        called = self.rpc("tools/call", {"name": "plan_overview"}, version=version)["result"]
        self.assertEqual((called["isError"], called["resultType"]), (False, "complete"))

    def test_unknown_protocol_version_gives_the_documented_error(self):
        for method, params in (("tools/list", None), ("server/discover", None), ("tools/call", {"name": "plan_overview"})):
            with self.subTest(method):
                out = self.rpc(method, params, version="2099-01-01")
                self.assertNotIn("result", out)
                self.assertEqual(out["error"]["code"], -32022)
                self.assertEqual(out["error"]["data"], {"supported": list(mcp_server.MODERN), "requested": "2099-01-01"})

    def test_tools_list_has_18_tools_with_object_input_schemas(self):
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual(len(tools), 18)
        self.assertEqual({tool["name"] for tool in tools}, NAMES)
        for tool in tools:
            with self.subTest(tool["name"]):
                schema = tool["inputSchema"]
                self.assertEqual(schema["type"], "object")
                self.assertIsInstance(schema["properties"], dict)
                self.assertTrue(set(schema.get("required", [])) <= set(schema["properties"]))
                self.assertTrue(tool["title"] and tool["description"])
                self.assertTrue(callable(getattr(self.srv, "_t_" + tool["name"])))
        json.dumps(tools, ensure_ascii=False)                                         # JSON 으로 보낼 수 있는 꼴이다

    def test_protocol_errors_are_answers_not_exceptions(self):
        self.assertEqual(self.rpc("plan/destroy")["error"]["code"], -32601)
        for bad in ({"id": 1, "method": "ping"}, {"jsonrpc": "1.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0"}, "ping", ["ping"], None):
            self.assertEqual(self.srv.handle(bad)["error"]["code"], -32600, bad)
        self.assertEqual(self.srv.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/list", "params": ["목록"]})["error"]["code"], -32602)
        self.assertIsNone(self.srv.handle({"jsonrpc": "2.0", "method": "plan/destroy"}))              # 알림에는 답하지 않는다
        self.assertIsNone(self.srv.handle({"jsonrpc": "2.0", "id": 3, "result": {}}))                 # 응답도 흘려보낸다
        self.assertEqual(self.rpc("ping")["result"], {})                                              # 그 뒤에도 서버는 산다

    def test_stdio_loop_answers_line_by_line(self):
        def line(obj):
            return json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n"

        inp = io.BytesIO(b"{not json\n" + b"\n" + line({"jsonrpc": "2.0", "id": 1, "method": "ping"})
                         + line({"jsonrpc": "2.0", "method": "notifications/initialized"})
                         + line([{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, {"jsonrpc": "2.0", "id": 3, "method": "없는/것"}]))
        out = io.BytesIO()
        self.assertEqual(mcp_server.serve_stdio(self.srv, inp, out), 0)
        answers = [json.loads(text) for text in out.getvalue().decode("utf-8").splitlines()]          # 한 줄 = 메시지 하나(UTF-8)
        self.assertEqual([(a.get("id"), "error" in a) for a in answers], [(None, True), (1, False), (2, False), (3, True)])
        self.assertEqual((answers[0]["error"]["code"], answers[3]["error"]["code"]), (-32700, -32601))
        self.assertEqual(len(answers[2]["result"]["tools"]), 18)


class Tools(McpCase):
    def setUp(self):
        super().setUp()
        self.plan_data = self.store.data()
        self.mile = self.some("마일스톤")
        self.seq = self.store.last_seq()

    def test_plan_suggest_adds_a_suggestion_and_leaves_the_plan(self):
        op = {"일": "고침", "번호": self.mile, "칸": {"기준": "에이전트가 제안한 기준"}}
        got, failed = self.tool("plan_suggest", {"text": "기준을 이렇게 적자", "targets": [self.mile], "ops": [op], "why": "시험", "level": 3})
        self.assertEqual((failed, got["넣음"]), (False, "제안-1"))
        item = next(i for i in suggest.Box(self.store).all() if i["열쇠"] == "제안-1")
        self.assertEqual((item["낸 곳"], item["할 일"], item["대상"], item["세기"]), ("MCP:시험 에이전트", [op], [self.mile], 3))
        self.assertIn("제안-1", [i["열쇠"] for i in self.tool("plan_suggestions")[0]["제안"]])
        self.assert_untouched()                                                       # 계획 파일은 한 글자도 바뀌지 않았다
        self.assertEqual(self.store.last_seq(), self.seq)
        self.assertEqual(self.store.data(), self.plan_data)

    def test_plan_try_reports_changes_without_writing(self):
        got, failed = self.tool("plan_try", {"ops": [{"일": "고침", "번호": self.mile, "칸": {"기준": "해 보기만 한 기준"}}]})
        self.assertFalse(failed)
        self.assertEqual([(c["무엇"], c["번호"], c["칸"], c["뒤"]) for c in got["바뀔 것"]], [("고침", self.mile, "기준", "해 보기만 한 기준")])
        self.assertEqual(len(got["글"]), 1)
        added, failed = self.tool("plan_try", {"ops": [{"일": "더함", "종류": "더한 것", "칸": {"이름": "해 보기 메모"}}]})
        self.assertEqual((failed, added["새 번호"]), (False, [model.next_id(self.plan_data, "더함")]))
        bad, failed = self.tool("plan_try", {"ops": [{"일": "지움", "번호": "없는-99"}]})
        self.assertTrue(failed)
        self.assertIn("자료에 없다", bad["error"])
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)

    def test_internal_ops_are_refused_as_tool_errors(self):
        whole = {"일": "통째", "자료": dict(self.plan_data, 작업=[])}
        for name, args in (("plan_try", {"ops": [whole]}), ("plan_try", {"ops": [{"일": "되돌림", "줄": []}]}),
                           ("plan_suggest", {"text": "통째로 바꾸자", "ops": [whole]}),
                           ("plan_suggest", {"text": "되돌리자", "ops": [{"일": "고침", "번호": self.mile, "칸": {"기준": "x"}}, {"일": "되돌림", "줄": []}]})):
            with self.subTest(name=name, op=args["ops"][-1]["일"]):
                got, failed = self.tool(name, args)
                self.assertTrue(failed)
                self.assertIn("할 수 있는 일은", got["error"])
        self.assertFalse(suggest.Box(self.store).path.exists())
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)

    def test_unknown_tool_and_bad_arguments_are_errors_not_exceptions(self):
        out = self.rpc("tools/call", {"name": "plan_delete_everything", "arguments": {}})
        self.assertEqual(out["error"]["code"], -32602)
        self.assertIn("Unknown tool", out["error"]["message"])
        self.assertEqual(self.rpc("tools/call", {"name": "plan_overview", "arguments": ["목록"]})["error"]["code"], -32602)
        cases = (("꼭 있어야 하는 인자가 없음", "plan_item", {}, "인자 오류: 꼭 있어야 하는 인자가 없다: id"),
                 ("꼭 있어야 하는 인자가 빈 글", "plan_find", {"q": ""}, "인자 오류: 꼭 있어야 하는 인자가 없다: q"),
                 ("틀에 없는 인자 이름", "plan_overview", {"verbose": True}, "인자 오류: 모르는 인자: verbose"),
                 ("인자의 모양이 틀림", "plan_item", {"id": ["a"]}, "인자 오류: TypeError"),
                 ("없는 번호의 영향", "plan_impact", {"ids": 5}, "번호가 자료에 없다: 5"))
        for name, tool, args, start in cases:
            with self.subTest(name):
                got, failed = self.tool(tool, args)
                self.assertTrue(failed)
                self.assertTrue(got["error"].startswith(start), got["error"])
        for name, tool, args, word in (("없는 번호", "plan_item", {"id": "없는-99"}, "자료에 없다"), ("목록이 아닌 ops", "plan_try", {"ops": "지워"}, "할 일이 없다"),
                                       ("없는 카드", "archive_get", {"name": "no-such-card"}, "아카이브에 없다")):
            with self.subTest(name):
                got, failed = self.tool(tool, args)
                self.assertTrue(failed)
                self.assertIn(word, got["error"])
        self.assertEqual(self.rpc("ping")["result"], {})
        self.assert_untouched()

    def test_reading_tools_describe_the_copied_plan(self):
        row = self.plan_data["갖출 것"][0]
        over, failed = self.tool("plan_overview")
        self.assertFalse(failed)
        self.assertEqual((over["오늘"], over["자료 파일"], over["문제"]), ("2026-12-22", str(self.plan), ""))
        self.assertEqual((over["수"]["갖출 것"]["모두"], over["연결 수"]), (len(self.plan_data["갖출 것"]), len(model.edges(self.plan_data))))
        found, _ = self.tool("plan_find", {"q": row["이름"]})
        self.assertIn(row["번호"], [r["번호"] for r in found["찾은 것"]])
        item, _ = self.tool("plan_item", {"id": row["번호"]})
        self.assertEqual((item["번호"], item["종류"], item["줄"]), (row["번호"], "갖출 것", row))
        self.assertEqual((item["연결"], item["바뀌면 닿는 곳"]), (graph.links_of(self.plan_data, row["번호"]), graph.impact(self.plan_data, [row["번호"]])))
        self.assertEqual(self.tool("plan_impact", {"ids": [row["번호"]]})[0], graph.impact(self.plan_data, [row["번호"]]))
        self.assertIn(str(self.plan), self.tool("plan_handoff")[0]["글"])
        text, _ = self.tool("plan_read_text", {"text": "오늘 점심 뭐 먹지"})
        self.assertEqual((text["초안"], text["못 읽은 것"]), ([], ["오늘 점심 뭐 먹지"]))
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)

    def test_changes_tool_tells_what_changed_and_remembers_the_place(self):
        first, _ = self.tool("plan_changes")
        self.assertEqual((first["묶음 수"], first["지난번 본 순번"]), (0, 0))
        self.store.apply([{"일": "고침", "번호": self.mile, "칸": {"기준": "사람이 고친 기준"}}], "사람", "화면", "시험")
        got, _ = self.tool("plan_changes", {"mark": True})
        self.assertEqual(got["묶음 수"], 1)
        batch = got["묶음"][0]
        self.assertEqual((batch["누가"], batch["어디서"], batch["까닭"], len(batch["글"])), ("사람", "화면", "시험", 1))
        self.assertIn("피드백", batch)
        self.assertEqual(got["본 곳으로 적음"], self.store.last_seq())
        again, _ = self.tool("plan_changes")                                          # 본 곳 뒤로는 새로 바뀐 것이 없다
        self.assertEqual((again["묶음 수"], again["지난번 본 순번"]), (0, self.store.last_seq()))
        self.assertEqual(self.tool("plan_changes", {"since": "0"})[0]["묶음 수"], 1)

    def test_archive_and_snapshot_tools_do_not_change_the_plan(self):
        saved, failed = self.tool("archive_save", {"card": dict(CARD), "note": "첫 판"})
        self.assertEqual((failed, saved["저장함"], saved["판"]), (False, "test-reader", "0.1.0"))
        got, _ = self.tool("archive_get", {"name": "test-reader"})
        self.assertEqual((got["제목"], got["저장한 이"], got["판 메모"], got["판 목록"]), (CARD["제목"], "시험 에이전트", "첫 판", ["0.1.0"]))
        self.assertEqual([c["이름"] for c in self.tool("archive_list", {"kind": "agent"})[0]["카드"]], ["test-reader"])
        self.assertEqual(self.tool("archive_list", {"kind": "도구"})[0]["카드"], [])
        self.assertTrue(self.tool("archive_save", {"card": dict(CARD, 이름="한글 이름")})[1])
        snap, _ = self.tool("plan_snapshot", {"action": "save", "name": "에이전트 사진"})
        self.assertEqual(self.tool("plan_snapshot", {"action": "compare", "key": snap["열쇠"]})[0]["바뀐 것"], [])
        self.assertEqual([s["열쇠"] for s in self.tool("plan_snapshot", {"action": "list"})[0]["사진"]], [snap["열쇠"]])
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)

    def test_notes_and_activity_tools(self):
        note = monitor.Notes(self.store).add("규칙이 못 읽은 말", "사람")
        self.assertEqual([n["번호"] for n in self.tool("plan_notes")[0]["풀 것"]], [note["번호"]])
        done, failed = self.tool("plan_note_done", {"id": note["번호"], "how": "제안으로 바꿈"})
        self.assertEqual((failed, done["상태"], done["푼 이"], done["어떻게"]), (False, "풀림", "시험 에이전트", "제안으로 바꿈"))
        self.assertEqual(self.tool("plan_notes")[0]["풀 것"], [])
        self.assertTrue(self.tool("plan_note_done", {"id": "풀것-99"})[1])
        log, _ = self.tool("agent_log", {"to": "해석 agent", "what": "격자 점검 맡김", "state": "TASK_STATE_WORKING"})
        self.assertTrue(log["적음"].startswith("t-"))
        latest = self.tool("agent_activity")[0]["최근"]                                # 새 것부터
        self.assertEqual((latest[0]["보낸 쪽"], latest[0]["받은 쪽"], latest[0]["한 일"], latest[0]["상태"]), ("시험 에이전트", "해석 agent", "격자 점검 맡김", "하는 중"))
        calls = [(t["보낸 쪽"], t["한 일"], t["상태"]) for t in latest if t["길"] == "MCP"]      # 도구를 부를 때마다 한 줄씩 남는다
        self.assertIn(("시험 에이전트", "plan_note_done", "실패"), calls)
        self.assertIn(("시험 에이전트", "plan_notes", "끝남"), calls)


class Main(PlanCase):
    """python -m planboard mcp 가 도는 길(main)을 진짜 stdin·stdout 대신 메모리로 돌린다."""
    SEED = ({"이름": "seed-one", "제목": "처음 넣어 둘 카드 하나", "종류": "프로그램", "상태": "구상", "실제": "없음"},
            {"이름": "seed-two", "제목": "처음 넣어 둘 카드 둘", "종류": "도구", "상태": "구상", "실제": "없음"})

    def run_main(self, messages):
        inp = types.SimpleNamespace(buffer=io.BytesIO("".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages).encode("utf-8")))
        out, err = types.SimpleNamespace(buffer=io.BytesIO()), io.StringIO()
        with mock.patch.object(sys, "stdin", inp), mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err), \
                mock.patch.object(mcp_server.logging, "basicConfig"), \
                mock.patch.object(archive, "seed_cards", return_value=[dict(card) for card in self.SEED]):
            code = mcp_server.main("시험 에이전트")
        return code, [json.loads(text) for text in out.buffer.getvalue().decode("utf-8").splitlines()]

    def test_main_seeds_the_archive_and_serves_until_input_ends(self):
        code, answers = self.run_main([{"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                       {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "archive_list", "arguments": {}}}])
        self.assertEqual(code, 0)
        self.assertEqual(len(answers[0]["result"]["tools"]), 18)
        self.assertEqual(sorted(c["이름"] for c in answers[1]["result"]["structuredContent"]["카드"]), ["seed-one", "seed-two"])
        self.assert_untouched()

    def test_main_still_starts_when_the_plan_file_is_broken(self):
        broken = b'{"\xeb\xac\xb8\xec\x84\x9c": {,}'                                  # {"문서": {,} — JSON 문법이 틀렸다
        self.plan.write_bytes(broken)
        code, answers = self.run_main([{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                       {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "plan_overview"}}])
        self.assertEqual((code, answers[0]["result"]), (0, {}))
        result = answers[1]["result"]                                                 # 까닭은 도구가 알려 준다
        self.assertTrue(result["isError"])
        self.assertIn("JSON 문법이 틀렸다", result["structuredContent"]["error"])
        self.assertEqual(self.plan.read_bytes(), broken)
        self.assertFalse((self.data_dir / "아카이브").exists())                        # 틀린 자료 위에는 카드도 넣지 않는다


class ListArguments(McpCase):
    """목록 인자를 글 하나로 줘도 한 개짜리 목록으로 읽는다(2026-12-22 에 고친 것)."""

    def test_targets_and_ids_given_as_one_text(self):
        mile = self.some("마일스톤")
        got, failed = self.tool("plan_suggest", {"text": "대상을 글 하나로 준 제안", "targets": mile})
        self.assertFalse(failed, got)
        sent = [i for i in suggest.Box(self.store).all() if i.get("번호") == got["넣음"]]       # 규칙이 낸 제안에는 번호가 없다
        self.assertEqual([i["대상"] for i in sent], [[mile]])
        one, failed = self.tool("plan_impact", {"ids": mile})
        self.assertFalse(failed, one)
        many, _ = self.tool("plan_impact", {"ids": [mile]})
        self.assertEqual(one, many)
        self.assert_untouched()


if __name__ == "__main__":
    unittest.main()
