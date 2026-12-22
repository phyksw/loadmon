# -*- coding: utf-8 -*-
"""제안(suggest.py): 규칙이 사본에서 찾는 것, 에이전트 제안은 금지된 일을 싣지 못하고 계획을 바꾸지 못한다,
받아들이면 그 일이 되고 닫힌다, 넘김·다시 열기.

'현황판을 다시 만들기' 제안을 받아들이는 길은 여기서 누르지 않는다(현황판·요청서를 만드는 일이라 store 시험에서 따로 본다)."""
import unittest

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
