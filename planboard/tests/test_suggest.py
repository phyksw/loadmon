# -*- coding: utf-8 -*-
"""제안(suggest.py): 규칙이 사본에서 찾는 것, 에이전트 제안은 금지된 일을 싣지 못하고 계획을 바꾸지 못한다,
받아들이면 그 일이 되고 닫힌다, 넘김·다시 열기.

'현황판을 다시 만들기' 제안을 받아들이는 길은 여기서 누르지 않는다(현황판·요청서를 만드는 일이라 store 시험에서 따로 본다)."""
import os
import threading
import unittest
from unittest import mock

from planboard import model, suggest
from planboard import store as st
from planboard.model import Wrong

from .support import PlanCase


class Rules(PlanCase):
    def overdue(self):
        """사본에 날이 지난 '이번 2주' 할 일을 하나 더한다 → (번호, 그 줄에 걸린 제안)"""
        out = self.store.apply([{"일": "더함", "종류": "이번 2주", "칸": {"할 일": "지난 시험 할 일", "언제": "2026-12-01", "누가": self.person()}}], "시험")
        no = out["새 번호"][0]
        return no, next(i for i in suggest.Box(self.store).all() if i["대상"] == [no] and i["규칙"] == "지난 날")

    def test_rules_find_things_in_the_copied_plan(self):
        data = self.store.data()
        idx = model.index(data)
        items = suggest.Box(self.store).all(data)
        self.assertTrue(items)
        for item in items:
            with self.subTest(item["열쇠"]):
                self.assertEqual((item["상태"], item["낸 곳"], item["세기 이름"]), ("열림", "규칙", suggest.LEVEL[item["세기"]]))
                self.assertTrue(item["글"] and item["규칙"])
                self.assertEqual([no for no in item["대상"] if no not in idx], [])
                if item["할 일"]:
                    self.assertEqual(st.public(item["할 일"]), item["할 일"])        # 눌러서 할 일은 밖에서 시킬 수 있는 일뿐이다
        levels = [item["세기"] for item in items]
        self.assertEqual(levels, sorted(levels, reverse=True))                       # 센 것부터
        self.assertIn("현황판", [item["열쇠"] for item in items])                      # 현황판을 아직 만들지 않았으니 늘 있다
        self.assert_untouched()

    def test_rebuild_reminder_follows_the_stale_flag(self):
        data = self.store.data()
        self.assertIn("현황판", [i["열쇠"] for i in suggest.rules(data, st.today(), stale=True)])
        self.assertNotIn("현황판", [i["열쇠"] for i in suggest.rules(data, st.today(), stale=False)])

    def test_overdue_item_gets_a_suggestion_with_a_ready_op(self):
        no, item = self.overdue()
        self.assertEqual((item["규칙"], item["세기"], item["할 일"]), ("지난 날", 2, [{"일": "지움", "번호": no}]))
        self.assertIn("21일 지났다", item["글"])                                       # 오늘(2026-12-22) 기준
        self.assertTrue(item["바뀐 것과 닿음"])                                        # 방금 바뀐 줄에 닿은 제안

    def test_accepting_a_rule_suggestion_applies_its_op(self):
        no, item = self.overdue()
        box = suggest.Box(self.store)
        out = box.accept(item["열쇠"], "받아들이는 이")
        self.assertNotIn(no, model.index(self.store.data()))
        rec = self.store.changes()[0]
        self.assertEqual((rec["묶음"], rec["어디서"], rec["누가"]), (out["묶음"], "제안", "받아들이는 이"))
        self.assertIn("제안 받아들임", rec["까닭"])
        self.assertNotIn(item["열쇠"], [i["열쇠"] for i in box.all()])

    def about(self, no, rule=None):
        """그 줄에 걸린 열린 제안들"""
        return [i for i in suggest.Box(self.store).all() if i["대상"][:1] == [no] and rule in (None, i["규칙"])]

    def late_gear(self, **more):
        out = self.store.apply([{"일": "더함", "종류": "갖출 것", "칸": {"이름": "늦은 시험 장비", "묶음": "장비", "누구에게": self.person(), "필요한 날": "2026-12-01", **more}}], "시험")
        return out["새 번호"][0]

    def test_an_accepted_rule_suggestion_is_still_shown_among_the_closed(self):
        no, item = self.overdue()
        box = suggest.Box(self.store)
        out = box.accept(item["열쇠"], "시험")
        old = next(i for i in box.all(closed=True) if i["열쇠"] == item["열쇠"])
        self.assertEqual([old[k] for k in ("규칙", "세기", "글", "대상", "상태", "할 일")], [item["규칙"], item["세기"], item["글"], [no], "받아들임", []])
        self.store.undo(out["묶음"], "시험")
        self.assertEqual([i["상태"] for i in box.all(closed=True) if i["열쇠"] == item["열쇠"]], ["열림"])      # 되돌리면 하나만, 다시 열린 채로

    def test_the_same_suggestion_pressed_twice_at_once_is_done_once(self):
        _no, item = self.overdue()
        seq, got = self.store.last_seq(), []

        def press():
            try:
                got.append(suggest.Box(st.Store(self.plan, self.data_dir)).accept(item["열쇠"], "시험")["묶음"])
            except Wrong as e:
                got.append(str(e))
        two = [threading.Thread(target=press) for _ in range(2)]
        for t in two:
            t.start()
        for t in two:
            t.join(60)
        self.assertEqual(len(self.records_after(seq)), 1, got)
        self.assertEqual(len([g for g in got if g.startswith("b-")]), 1, got)

    def test_undoing_an_accepted_suggestion_brings_it_back(self):
        no, item = self.overdue()
        out = suggest.Box(self.store).accept(item["열쇠"], "시험")
        self.assertEqual(self.about(no), [])
        self.store.undo(out["묶음"], "시험")
        self.assertEqual([i["열쇠"] for i in self.about(no, "지난 날")], [item["열쇠"]])

    def test_passed_deadline_comes_back_when_a_new_day_is_missed_too(self):
        box, no = suggest.Box(self.store), self.late_gear()
        [first] = self.about(no, "기한")
        box.dismiss(first["열쇠"], "시험")
        self.assertEqual(self.about(no, "기한"), [])
        self.store.apply([{"일": "고침", "번호": no, "칸": {"필요한 날": "2026-12-15"}}], "시험")                # 날을 다시 잡았는데 그 날도 지났다
        [second] = self.about(no, "기한")
        self.assertNotEqual(second["열쇠"], first["열쇠"])

    def test_late_row_that_was_already_asked_for_offers_the_next_step(self):
        no = self.late_gear()
        [item] = self.about(no, "기한")
        self.assertEqual((item["할 일"][0]["칸"], item["할 일 이름"]), ({"상태": "진행 중"}, "요청했으면 '진행 중'으로"))
        suggest.Box(self.store).accept(item["열쇠"], "시험")
        [item] = self.about(no, "기한")                                                 # 요청했어도 기한은 지난 그대로다
        self.assertEqual((item["할 일"][0]["칸"], item["할 일 이름"]), ({"상태": "준비됨"}, "받았으면 '준비됨'으로"))
        suggest.Box(self.store).accept(item["열쇠"], "시험")
        self.assertEqual(self.about(no, "기한"), [])

    def test_passing_the_early_warning_does_not_hide_the_late_one(self):
        gear = self.add_gear("작업이 기다리는 장비")
        task = self.store.apply([{"일": "더함", "종류": "작업", "칸": {"이름": "막힐 시험 작업", "시작": "2026-12-27", "끝": "2027-02-10", "누가": self.person()}},
                                 {"일": "이음", "앞": gear, "뒤": "@1"}], "시험")["새 번호"][0]
        said = {}
        for day in ("2026-12-22", "2026-12-27", "2026-12-28"):
            with mock.patch.dict(os.environ, {"PLANBOARD_TODAY": day}):
                [item] = self.about(task, "막힘")
                said[day] = (item["세기"], item["글"].split(" — ")[1].split(" 기다리는 것")[0])
                suggest.Box(self.store).dismiss(item["열쇠"], "시험")
                if day != "2026-12-27":
                    self.assertEqual(self.about(task, "막힘"), [])
                    suggest.Box(self.store).reopen(item["열쇠"], "시험") if day == "2026-12-28" else None
                else:
                    suggest.Box(self.store).reopen(item["열쇠"], "시험")
        self.assertEqual(said, {"2026-12-22": (2, "시작까지 5일 남았는데"), "2026-12-27": (3, "시작(2026-12-27)이 오늘인데"), "2026-12-28": (3, "시작(2026-12-27)이 지났는데")})

    def test_connection_past_its_day_is_mentioned_even_when_nothing_is_missing(self):
        boxes = [row["번호"] for row in model.rows(self.store.data(), "칸")]
        if len(boxes) < 2:
            self.skipTest("이을 것의 칸이 2개보다 적다")
        no = self.store.apply([{"일": "더함", "종류": "이을 곳", "칸": {"이름": "날이 지난 시험 선", "앞": boxes[0], "뒤": boxes[1], "상태": "시작 전", "목표일": "2026-12-20", "누가": self.person()}}], "시험")["새 번호"][0]
        [item] = self.about(no, "지난 날")
        self.assertIn("2일 지났다(지금 '시작 전')", item["글"])
        suggest.Box(self.store).accept(item["열쇠"], "시험")
        self.assertEqual((model.index(self.store.data())[no][1]["상태"], self.about(no, "지난 날")), ("이어짐", []))

    def test_no_button_pulls_a_day_into_the_past(self):
        gear = self.late_gear(**{"필요한 날": "2027-03-01"})
        for day, buttons in (("2026-12-22", 1), ("2027-01-15", 0)):
            with self.subTest(day):
                task = self.store.apply([{"일": "더함", "종류": "작업", "칸": {"이름": f"먼저 끝나는 작업 {day}", "시작": "2026-12-22", "끝": "2027-01-10", "누가": self.person()}},
                                         {"일": "이음", "앞": gear, "뒤": "@1"}], "시험")["새 번호"][0]
                with mock.patch.dict(os.environ, {"PLANBOARD_TODAY": day}):
                    [item] = [i for i in self.about(gear, "날짜가 어긋남") if i["대상"] == [gear, task]]
                self.assertEqual((len(item["할 일"]), bool(item["할 일 이름"])), (buttons, bool(buttons)))


class AgentSuggestions(PlanCase):
    def setUp(self):
        super().setUp()
        self.box = suggest.Box(self.store)
        self.plan_data = self.store.data()
        self.mile = self.some("마일스톤")
        self.op = {"일": "고침", "번호": self.mile, "칸": {"기준": "제안으로 고친 기준"}}
        self.seq = self.store.last_seq()

    def sent(self, closed=False):
        return [i for i in self.box.all(closed=closed) if i["규칙"] == "에이전트 제안"]

    def test_forbidden_or_failing_ops_are_rejected(self):
        whole = {"일": "통째", "자료": dict(self.plan_data, 작업=[])}
        cases = (("통째", [whole], "할 수 있는 일은"), ("되돌림", [{"일": "되돌림", "줄": []}], "할 수 있는 일은"),
                 ("맞는 일에 섞음", [self.op, whole], "할 수 있는 일은"), ("해 보기에서 틀림", [{"일": "지움", "번호": "없는-99"}], "자료에 없다"))
        for name, ops, why in cases:
            with self.subTest(name):
                with self.assertRaisesRegex(Wrong, why):
                    self.box.add("이렇게 고치자", [self.mile], ops, "시험 에이전트")
        with self.assertRaisesRegex(Wrong, "글이 비었다"):
            self.box.add("  ", [self.mile], [self.op])
        with self.assertRaisesRegex(Wrong, "대상 번호가 자료에 없다: 없는-99"):
            self.box.add("없는 줄에 대한 제안", ["없는-99"])
        self.assertFalse(self.box.path.exists())
        self.assertEqual(self.sent(closed=True), [])
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), self.seq)

    def test_suggestion_is_kept_without_changing_the_plan(self):
        item = self.box.add("기준을 이렇게 적자", [self.mile], [self.op], "시험 에이전트", "시험", 3)
        self.assertEqual((item["번호"], item["상태"], item["세기"], item["낸 곳"]), ("제안-1", "열림", 3, "시험 에이전트"))
        shown = self.sent()
        self.assertEqual([(i["열쇠"], i["할 일"], i["대상"], i["할 일 이름"]) for i in shown], [("제안-1", [self.op], [self.mile], "제안대로 고치기")])
        self.assertEqual(self.box.add("눈으로 볼 것", [self.mile])["번호"], "제안-2")
        self.assert_untouched()                                                       # 제안은 제안일 뿐이다
        self.assertEqual(self.store.last_seq(), self.seq)
        self.assertEqual(self.store.data(), self.plan_data)

    def test_accept_applies_the_ops_and_closes_the_suggestion(self):
        key = self.box.add("기준을 이렇게 적자", [self.mile], [self.op], "시험 에이전트")["번호"]
        out = self.box.accept(key, "받아들이는 이")
        self.assertEqual(model.index(self.store.data())[self.mile][1]["기준"], "제안으로 고친 기준")
        self.assertEqual(len(self.records_after(self.seq)), 1)
        rec = self.store.changes()[0]
        self.assertEqual((rec["묶음"], rec["어디서"], rec["누가"]), (out["묶음"], "제안", "받아들이는 이"))
        self.assertEqual(self.sent(), [])
        self.assertEqual([(i["열쇠"], i["상태"], i["묶음"]) for i in self.sent(closed=True)], [(key, "받아들임", out["묶음"])])
        with self.assertRaisesRegex(Wrong, "이미 '받아들임'"):
            self.box.accept(key, "받아들이는 이")
        back = self.store.undo(out["묶음"], "되돌리는 이")                               # 되돌리면 제안도 다시 열린다
        self.assertEqual([(i["열쇠"], i["상태"]) for i in self.sent()], [(key, "열림")])
        self.store.undo(back["묶음"], "되돌리는 이")                                     # 그 되돌림을 되돌리면 받아들인 것이 살아난다
        self.assertEqual(self.sent(), [])

    def test_dismiss_hides_and_reopen_brings_back(self):
        mine = self.box.add("기준을 이렇게 적자", [self.mile], [self.op], "시험 에이전트")["번호"]
        rule = next(i["열쇠"] for i in self.box.all() if i["낸 곳"] == "규칙")           # 규칙이 낸 제안도 같은 길로 넘긴다
        for key in (mine, rule):
            with self.subTest(key):
                self.assertEqual(self.box.dismiss(key, "넘기는 이", "지금은 아님"), {"열쇠": key, "상태": "넘김"})
                self.assertNotIn(key, [i["열쇠"] for i in self.box.all()])
                self.assertEqual(next(i for i in self.box.all(closed=True) if i["열쇠"] == key)["상태"], "넘김")
                with self.assertRaisesRegex(Wrong, "이미 '넘김'"):
                    self.box.accept(key, "시험")
                self.assertEqual(self.box.reopen(key, "다시 여는 이"), {"열쇠": key, "상태": "열림"})
                self.assertIn(key, [i["열쇠"] for i in self.box.all()])
        self.assert_untouched()

    def test_suggestion_goes_stale_when_its_target_is_gone(self):
        gear = self.add_gear()
        key = self.box.add("이 장비를 챙기자", [gear], [{"일": "고침", "번호": gear, "칸": {"메모": "챙김"}}])["번호"]
        self.store.apply([{"일": "지움", "번호": gear}], "시험")
        self.assertEqual(self.sent(), [])
        self.assertEqual([(i["열쇠"], i["상태"]) for i in self.sent(closed=True)], [(key, "낡음")])
        with self.assertRaisesRegex(Wrong, "이미 '낡음'"):
            self.box.accept(key, "시험")

    def test_suggestion_without_ops_or_with_unknown_key_cannot_be_accepted(self):
        key = self.box.add("눈으로 볼 것", [self.mile])["번호"]
        with self.assertRaisesRegex(Wrong, "눌러서 할 일이 없다"):
            self.box.accept(key, "시험")
        for how in (self.box.accept, self.box.dismiss, self.box.reopen):
            with self.assertRaisesRegex(Wrong, "제안 '제안-99'가 없다"):
                how("제안-99", "시험")
        self.assert_untouched()


class Targets(PlanCase):
    """대상을 번호 하나(글)로 줘도 한 줄로 읽는다 — 글자마다 나누지 않는다(2026-12-22 에 고친 것)."""

    def test_single_target_given_as_text_is_one_target(self):
        box, mile = suggest.Box(self.store), self.some("마일스톤")
        item = box.add("대상을 글 하나로 준 제안", mile)
        self.assertEqual(item["대상"], [mile])
        with self.assertRaisesRegex(Wrong, "대상 번호가 자료에 없다: 없는-번호$"):
            box.add("없는 대상", "없는-번호")
        self.assert_untouched()


if __name__ == "__main__":
    unittest.main()
