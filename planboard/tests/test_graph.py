# -*- coding: utf-8 -*-
"""연결 따라가기(graph.py): 닿는 곳·영향 범위가 model.edges 와 맞는가, 돌고 도는 연결은 거절이 아니라 '알림'인가."""
import unittest

from planboard import graph, model, suggest
from planboard.model import Wrong

from .support import PlanCase


class Reach(PlanCase):
    """사본에서 기다리는 것이 가장 많은 줄 하나를 골라 본다."""

    def setUp(self):
        super().setUp()
        self.plan_data = self.store.data()
        self.edges = model.edges(self.plan_data)
        if not self.edges:
            self.skipTest("계획에 연결이 하나도 없다")
        self.nexts, self.prevs = {}, {}
        for e in self.edges:
            self.nexts.setdefault(e["앞"], set()).add(e["뒤"])
            self.prevs.setdefault(e["뒤"], set()).add(e["앞"])
        self.start = max(sorted(self.nexts), key=lambda no: len(self.nexts[no]))

    def test_reach_is_consistent_with_the_edges(self):
        far = graph.reach(self.plan_data, [self.start])
        self.assertTrue(far)
        self.assertNotIn(self.start, far)
        self.assertEqual({no for no, step in far.items() if step == 1}, self.nexts[self.start])
        for no, step in far.items():                                # 걸음 n 인 줄은 걸음 n-1 인 줄(1걸음이면 출발점) 바로 뒤에 있다
            self.assertTrue(any((a == self.start and step == 1) or far.get(a) == step - 1 for a in self.prevs[no]), no)
        for no in far:                                              # 닿은 줄에서 더 나아가도 새 줄이 나오지 않는다(끝까지 따라갔다)
            self.assertTrue(self.nexts.get(no, set()) <= set(far) | {self.start}, no)

    def test_backward_reach_follows_the_edges_the_other_way(self):
        end = max(sorted(self.prevs), key=lambda no: len(self.prevs[no]))
        back = graph.reach(self.plan_data, [end], forward=False)
        self.assertEqual({no for no, step in back.items() if step == 1}, self.prevs[end])
        self.assertNotIn(end, back)

    def test_impact_lists_the_nearest_first_and_names_the_roles(self):
        idx = model.index(self.plan_data)
        far = graph.reach(self.plan_data, [self.start])
        got = graph.impact(self.plan_data, [self.start])
        self.assertTrue(got["닿는 곳"])
        self.assertEqual([(r["걸음"], r["번호"]) for r in got["닿는 곳"]], sorted((step, no) for no, step in far.items() if no in idx))
        for r in got["닿는 곳"]:
            self.assertEqual((r["종류"], r["이름"]), (idx[r["번호"]][0], model.name_of(*idx[r["번호"]]) or r["번호"]))
        self.assertEqual(sum(got["종류별 수"].values()), len(got["닿는 곳"]))
        want = []
        for key in graph.people(idx[self.start][1]):
            if key in self.plan_data["담당"] and key not in want:
                want.append(key)
        self.assertEqual([r["줄임말"] for r in got["요청서를 다시 볼 역할"]], want)

    def test_impact_of_an_unknown_number_is_empty(self):
        self.assertEqual(graph.impact(self.plan_data, ["없는-99"]), {"닿는 곳": [], "종류별 수": {}, "요청서를 다시 볼 역할": []})

    def test_links_of_matches_the_edges(self):
        links = graph.links_of(self.plan_data, self.start)
        self.assertEqual(sorted(r["번호"] for r in links["뒤"]), sorted(e["뒤"] for e in self.edges if e["앞"] == self.start))
        self.assertEqual(sorted(r["번호"] for r in links["앞"]), sorted(e["앞"] for e in self.edges if e["뒤"] == self.start))

    def test_lonely_rows_touch_no_edge(self):
        touched = {no for e in self.edges for no in (e["앞"], e["뒤"])}
        self.assertFalse(touched & set(graph.lonely(self.plan_data)))
        new = self.store.apply([{"일": "더함", "종류": "더한 것", "칸": {"이름": "아직 이어지지 않은 메모"}}], "시험")["새 번호"][0]
        self.assertIn(new, graph.lonely(self.store.data()))
        self.store.apply([{"일": "이음", "앞": new, "뒤": self.start}], "시험")
        self.assertNotIn(new, graph.lonely(self.store.data()))
        self.assertEqual(graph.reach(self.store.data(), [new])[self.start], 1)


class Cycles(PlanCase):
    def test_link_that_closes_a_loop_is_accepted_and_reported(self):
        """코드의 약속: 돌고 도는 연결은 막지 않는다. graph.cycles 와 '돌고 도는 연결' 제안으로 알린다."""
        gear, task = self.add_gear("돌고 도는 시험 장비"), self.some("작업")
        self.store.apply([{"일": "이음", "앞": gear, "뒤": task}], "시험")                  # 장비 → 작업(작업이 장비를 기다린다)
        self.assertEqual([loop for loop in graph.cycles(self.store.data()) if gear in loop], [])
        out = self.store.apply([{"일": "이음", "앞": task, "뒤": gear}], "시험")            # 작업 → 장비: 고리가 닫힌다
        self.assertEqual([(c["무엇"], c["앞"], c["뒤"], c["어디"]) for c in out["바뀐 것"]], [("이음", task, gear, "이음")])
        after = self.store.data()
        loops = [loop for loop in graph.cycles(after) if gear in loop]
        self.assertEqual(len(loops), 1)
        self.assertEqual((set(loops[0]), loops[0][0]), ({gear, task}, loops[0][-1]))
        self.assertEqual(graph.reach(after, [gear]).get(task), 1)                         # 고리가 있어도 따라가기는 끝난다
        self.assertNotIn(gear, graph.reach(after, [gear]))
        found = [i for i in suggest.Box(self.store).all(after) if i["규칙"] == "돌고 도는 연결" and set(i["대상"]) == {gear, task}]
        self.assertEqual([(i["세기"], i["상태"]) for i in found], [(2, "열림")])

    def test_only_waiting_makes_a_loop(self):
        """참고로 이어 둔 것은 기다림이 아니다. 닿는 곳에는 들어가지만 돌고 도는 연결로 치지 않는다."""
        a, b = self.add_gear("서로 참고하는 첫째"), self.add_gear("서로 참고하는 둘째")
        self.store.apply([{"일": "이음", "앞": a, "뒤": b, "뜻": "참고"}, {"일": "이음", "앞": b, "뒤": a, "뜻": "관련"}], "시험")
        data = self.store.data()
        self.assertEqual([loop for loop in graph.cycles(data) if a in loop], [])
        self.assertEqual((graph.reach(data, [a])[b], graph.reach(data, [b])[a]), (1, 1))
        self.store.apply([{"일": "이음", "앞": a, "뒤": b}, {"일": "이음", "앞": b, "뒤": a}], "시험")        # 뜻을 비우면 기다림
        self.assertEqual([set(loop) for loop in graph.cycles(self.store.data()) if a in loop], [{a, b}])

    def test_link_to_itself_is_refused(self):
        gear = self.some("갖출 것")
        with self.assertRaisesRegex(Wrong, "자기 자신과는 잇지 않는다"):
            self.store.apply([{"일": "이음", "앞": gear, "뒤": gear, "뜻": "관련"}], "시험")
        self.assert_untouched()


if __name__ == "__main__":
    unittest.main()
