# -*- coding: utf-8 -*-
"""그 밖: 환경 변수로 자리 바꾸기(paths), 명령줄의 check·changes·handoff, 자료 파일 쓰는 꼴(jsonfmt), 한눈 보기(brief),
풀 것(monitor), 받아쓰기에서 모델을 켜지 않는 부분(voice.hint · voice.status).

부르지 않는 것: voice.transcribe(받아쓰기 모델을 켠다), 명령줄의 serve·mcp 와 --practice(진짜 포트를 열거나 planboard/data 에 쓴다)."""
import contextlib
import datetime
import io
import json
import os
import unittest
from unittest import mock

from planboard import __main__ as cli
from planboard import brief, jsonfmt, model, monitor, paths, suggest, voice
from planboard import store as st
from planboard.model import Wrong

from .support import REAL_DATA, REAL_PLAN, PlanCase

BROKEN = '{\n  "문서": {"제목": "깨진 자료",\n}\n'.encode("utf-8")


class PathsAndCli(PlanCase):
    def test_a_port_that_cannot_be_is_said_in_one_line(self):
        for word in ("99999", "-5", "0", "abc"):
            with self.subTest(word), self.assertRaises(SystemExit) as stopped, contextlib.redirect_stderr(io.StringIO()) as err:
                cli.main(["serve", "--port", word, "--no-open"])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("--port", err.getvalue())

    def cli(self, *argv):
        """명령줄 한 번 → (끝난 값, 화면에 낸 글, 오류로 낸 글)"""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_paths_follow_the_environment_variables(self):
        self.assertEqual((paths.plan_path(), paths.data_dir(), paths.practice()), (self.plan, self.data_dir, False))
        store = st.Store()
        self.assertEqual((store.plan, store.dir), (self.plan, self.data_dir))
        self.assertEqual(st.today(), datetime.date(2026, 12, 22))
        with mock.patch.dict(os.environ, {"PLANBOARD_PLAN": "", "PLANBOARD_DATA": ""}):          # 비우면 기본 자리(자리만 본다 — 열지 않는다)
            self.assertEqual((paths.plan_path(), paths.data_dir()), (REAL_PLAN, REAL_DATA))
        self.assertEqual(paths.plan_path(), self.plan)

    def test_check_command_passes_and_reports_a_broken_file(self):
        self.assertEqual(self.cli("check"), (0, f"자료 검사 통과: {self.plan}\n", ""))
        self.plan.write_bytes(BROKEN)
        code, out, err = self.cli("check")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("자료를 고쳐야 한다", err)
        self.assertIn("JSON 문법이 틀렸다", err)
        self.assertEqual(self.plan.read_bytes(), BROKEN)

    def test_changes_and_handoff_commands_print_text(self):
        self.assertEqual(self.cli("changes")[:2], (0, "바뀐 것이 없다\n"))
        self.store.apply([{"일": "고침", "번호": self.some("마일스톤"), "칸": {"기준": "명령줄에서 볼 기준"}}], "시험하는 이", "시험", "명령줄 시험")
        code, out, _err = self.cli("changes")
        self.assertEqual(code, 0)
        self.assertIn("시험하는 이 · 시험 · 명령줄 시험", out)
        self.assertIn("기준: ", out)
        self.assertIn("명령줄에서 볼 기준", out)
        self.assertEqual(self.cli("changes", "--since", str(self.store.last_seq()))[:2], (0, "바뀐 것이 없다\n"))
        code, out, _err = self.cli("handoff")
        self.assertEqual(code, 0)
        self.assertIn(str(self.plan), out)
        self.assertIn("명령줄에서 볼 기준", out)
        self.assertIn("## 바뀐 것 (", out)                                             # 언제까지 봤는지 적어 두지 않는 쪽에는 '지난번'이라 하지 않는다
        self.assertNotIn("지난번", out)


class Texts(PlanCase):
    def test_plan_file_format_survives_a_round_trip(self):
        obj = json.loads(self.original.decode("utf-8-sig"))
        text = jsonfmt.dumps(obj)
        self.assertEqual(json.loads(text), obj)
        self.assertEqual(list(json.loads(text)), list(obj))                           # 맨 위 묶음의 차례도 그대로
        self.assertEqual(jsonfmt.dumps(json.loads(text)), text)
        self.assertTrue(text.endswith("\n"))

    def test_overview_counts_match_the_copied_plan(self):
        data = self.store.data()
        over = brief.overview(self.store, suggest.Box(self.store), monitor.Notes(self.store))
        self.assertEqual((over["오늘"], over["자료 파일"], over["문제"], over["제목"]), ("2026-12-22", str(self.plan), "", data["문서"].get("제목", "")))
        for kind in brief.KIND_ORDER:
            self.assertEqual(over["수"][kind]["모두"], len(model.rows(data, kind)), kind)
        self.assertEqual((over["연결 수"], over["담당 수"], over["풀 것"]), (len(model.edges(data)), len(data["담당"]), 0))
        self.assertTrue(over["현황판이 오래됨"])                                       # 임시 폴더에는 아직 현황판이 없다
        self.assertEqual(sum(over["열린 제안"].values()), len(suggest.Box(self.store).all(data)))
        days = [r["남은 날"] for r in over["다가오는 날"]]
        self.assertEqual(days, sorted(days))
        self.assert_untouched()

    def test_many_missed_days_do_not_push_out_the_coming_ones(self):
        self.store.apply([{"일": "더함", "종류": "이번 2주", "칸": {"할 일": f"지난 일 {n}", "언제": f"2026-12-{n:02d}", "누가": self.person()}} for n in range(1, 16)], "시험")
        days = [r["남은 날"] for r in brief.overview(self.store, suggest.Box(self.store), monitor.Notes(self.store))["다가오는 날"]]
        self.assertEqual(len([d for d in days if d < 0]), 4)                          # 지난 것은 가까운 넷만
        self.assertEqual(days[:4], sorted(days[:4]))
        self.assertGreaterEqual(min(days[:4]), -10)
        self.assertTrue(any(d >= 0 for d in days))

    def test_change_is_described_in_one_line(self):
        no = self.some("마일스톤")
        name = model.index(self.store.data())[no][1]["이름"]
        out = self.store.apply([{"일": "고침", "번호": no, "칸": {"기준": "한 줄로 읽힐 기준"}}], "시험", dry=True)
        line = brief.describe(out["바뀐 것"][0])
        self.assertTrue(line.startswith(f"고침 · 마일스톤 '{name}'({no}) · 기준: "), line)
        self.assertTrue(line.endswith("→ 한 줄로 읽힐 기준"), line)
        self.assertEqual(brief.touched(out["바뀐 것"]), [no])


class NotesAndVoice(PlanCase):
    def test_notes_are_added_listed_and_resolved(self):
        notes = monitor.Notes(self.store)
        first, second = notes.add("첫째로 못 읽은 말", "사람", "글"), notes.add("둘째로 못 읽은 말", "사람", "음성")
        self.assertEqual((first["번호"], second["번호"], second["어디서"], second["상태"]), ("풀것-1", "풀것-2", "음성", "열림"))
        self.assertEqual([n["번호"] for n in notes.list()], ["풀것-2", "풀것-1"])       # 새 것부터
        done = notes.resolve("풀것-1", "제안으로 바꿈", "코딩 에이전트")
        self.assertEqual((done["상태"], done["어떻게"], done["푼 이"]), ("풀림", "제안으로 바꿈", "코딩 에이전트"))
        self.assertEqual([n["번호"] for n in notes.list()], ["풀것-2"])
        self.assertEqual([n["번호"] for n in notes.list(closed=True)], ["풀것-2", "풀것-1"])
        again = notes.reopen("풀것-1")                                                 # 잘못 닫았으면 다시 연다
        self.assertEqual((again["상태"], "어떻게" in again, "푼 이" in again), ("열림", False, False))
        self.assertEqual([n["번호"] for n in notes.list()], ["풀것-2", "풀것-1"])
        with self.assertRaisesRegex(Wrong, "풀 것 '풀것-9'가 없다"):
            notes.reopen("풀것-9")
        with self.assertRaisesRegex(Wrong, "글이 비었다"):
            notes.add("   ")
        with self.assertRaisesRegex(Wrong, "풀 것 '풀것-9'가 없다"):
            notes.resolve("풀것-9")
        self.assert_untouched()

    def test_voice_hint_and_status_need_no_speech_model(self):
        data = self.store.data()
        with mock.patch.object(voice, "transcribe", side_effect=AssertionError("시험은 받아쓰기를 돌리지 않는다")):
            words = voice.hint(data, limit=5).split(", ")
            status = voice.status()
        self.assertEqual(len(words), 5)                                               # 계획에 나오는 낱말을 limit 개까지
        first = [w for w in str(data["갖출 것"][0]["이름"]).replace(",", " ").split() if len(w) >= 2]
        self.assertEqual(words[0], first[0])
        self.assertEqual(voice.hint({"담당": {}}), "")
        self.assertEqual(set(status), {"됨", "까닭", "모델"})                           # 값은 PC마다 다르다 — 꼴만 본다
        self.assertTrue(set(status["모델"]) <= set(voice.SIZES))
        self.assertEqual(status["됨"], bool(status["모델"]))
        self.assertEqual(bool(status["까닭"]), not status["됨"])


if __name__ == "__main__":
    unittest.main()
