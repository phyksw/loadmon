# -*- coding: utf-8 -*-
"""글 읽기(parse.py): 한국어 문장이 맞는 일·맞는 줄로 읽히는가, 못 읽은 마디는 틀린 일이 되지 않고 '못 읽은 것'에 남는가.

문장은 처음 확인할 때 쓴 것 그대로다. 문장이 가리키는 줄(번호와 이름)이 진짜 계획에서 없어졌으면 그 시험은 건너뛴다."""
import unittest

from planboard import model, parse
from planboard import store as st

from .support import PlanCase

GEAR = ("장비-1", "해석 PC 1대")
LICENSE = ("이용권-1", "Ansys 전자기 해석 이용권")
CHECK = ("날-1", "1차 점검")
SERVER = ("장비-3", "사내 GPU 서버 2대('27년 7월 가동)")
COIL = ("작업-6", "답을 아는 코일 문제")
ALL = """해석 PC 1대 요청했다
Ansys 전자기 해석 이용권 마지막 날을 2월 말로
1차 점검을 1월 5일로
메모: 다음 주 보안 담당과 반입 경로 회의
마감 추가: 3월 31일 벤치 실측 8점 마감
오늘 점심 뭐 먹지"""


class ReadText(PlanCase):
    def setUp(self):
        super().setUp()
        self.plan_data = self.store.data()
        self.idx = model.index(self.plan_data)
        self.now = st.today()                                       # 2026-12-22

    def row(self, pair):
        no, name = pair
        if no not in self.idx or model.name_of(*self.idx[no]) != name:
            self.skipTest(f"계획에 '{name}'({no}) 줄이 더는 없다")
        return no

    def ops(self, text):
        """문장 하나가 초안 하나로 읽혔는지 보고, 그 초안의 일 목록을 낸다"""
        got = parse.read(text, self.plan_data, self.now)
        self.assertEqual((got["못 읽은 것"], [d["말"] for d in got["초안"]]), ([], [text]))
        return got["초안"][0]["일"]

    def test_status_sentence_becomes_an_edit_of_that_row(self):
        gear = self.row(GEAR)
        ops = self.ops("해석 PC 1대 요청했다")
        self.assertEqual(ops, [{"일": "고침", "번호": gear, "칸": {"상태": "진행 중"}}])
        self.store.apply(st.public(ops), dry=True)                  # 초안은 그대로 해 볼 수 있는 꼴이다

    def test_date_sentences_become_date_edits(self):
        cases = (("Ansys 전자기 해석 이용권 마지막 날을 2월 말로", LICENSE, {"마지막 날": "2027-02"}),      # 해가 없으면 다가오는 달
                 ("1차 점검을 1월 5일로", CHECK, {"날짜": "2027-01-05"}))
        for text, pair, values in cases:
            with self.subTest(text):
                self.assertEqual(self.ops(text), [{"일": "고침", "번호": self.row(pair), "칸": values}])

    def test_add_sentences_become_new_rows(self):
        memo = self.ops("메모: 다음 주 보안 담당과 반입 경로 회의")
        self.assertEqual([(op["일"], op["종류"], op["칸"]["종류"], op["칸"]["이름"]) for op in memo],
                         [("더함", "더한 것", "메모", "다음 주 보안 담당과 반입 경로 회의")])
        mile = self.ops("마감 추가: 3월 31일 벤치 실측 8점 마감")
        self.assertEqual(mile, [{"일": "더함", "종류": "마일스톤", "칸": {"이름": "벤치 실측 8점 마감", "종류": "마감", "날짜": "2027-03-31"}}])
        if "측정" not in self.plan_data["담당"]:
            self.skipTest("계획에 '측정' 담당이 더는 없다")
        task = self.ops("새 작업 추가: 벤치 실측 계획 세우기, 1월 5일부터 1월 20일까지, 측정 담당")
        self.assertEqual(task, [{"일": "더함", "종류": "작업", "칸": {"이름": "벤치 실측 계획 세우기", "시작": "2027-01-05", "끝": "2027-01-20", "누가": "측정"}}])

    def test_delete_link_and_unlink_sentences(self):
        gear, server, coil = self.row(GEAR), self.row(SERVER), self.row(COIL)
        self.assertEqual(self.ops("사내 GPU 서버 2대 지워"), [{"일": "지움", "번호": server}])
        self.assertEqual(self.ops("코일 문제 작업은 해석 PC 1대가 있어야 한다"), [{"일": "이음", "앞": gear, "뒤": coil}])      # 앞 = 먼저 있어야 하는 것
        if "작업-1" not in self.idx:
            self.skipTest("계획에 작업-1 이 더는 없다")
        self.assertEqual(self.ops("장비-1과 작업-1 연결 끊어"), [{"일": "끊음", "앞": "장비-1", "뒤": "작업-1", "양쪽": True}])

    def test_clause_it_cannot_read_goes_to_the_unread_list(self):
        self.assertEqual(parse.read("오늘 점심 뭐 먹지", self.plan_data, self.now), {"초안": [], "못 읽은 것": ["오늘 점심 뭐 먹지"]})
        gear = self.row(GEAR)
        got = parse.read("해석 PC 1대 요청했다\n오늘 점심 뭐 먹지", self.plan_data, self.now)
        self.assertEqual([d["일"] for d in got["초안"]], [[{"일": "고침", "번호": gear, "칸": {"상태": "진행 중"}}]])
        self.assertEqual(got["못 읽은 것"], ["오늘 점심 뭐 먹지"])

    def test_negation_and_unknown_number_are_not_guessed_into_an_op(self):
        self.row(GEAR)
        for text in ("해석 PC 1대 아직 못 받았다", "현업 시간 확약 아직 못 받았다", "없는-99 지워"):
            with self.subTest(text):
                self.assertEqual(parse.read(text, self.plan_data, self.now), {"초안": [], "못 읽은 것": [text]})

    def test_reading_gives_only_public_ops_and_writes_nothing(self):
        seq = self.store.last_seq()
        got = parse.read(ALL, self.plan_data, self.now)
        self.assertEqual(len(got["초안"]) + len(got["못 읽은 것"]), len(ALL.splitlines()))       # 마디마다 초안 아니면 못 읽은 것
        self.assertIn("오늘 점심 뭐 먹지", got["못 읽은 것"])
        for draft in got["초안"]:
            self.assertEqual(st.public(draft["일"]), draft["일"])
            self.assertEqual(set(draft) >= {"말", "일", "알림", "후보"}, True)
        self.assertEqual(parse.read("", self.plan_data, self.now), {"초안": [], "못 읽은 것": []})
        self.assertEqual(parse.read(None, self.plan_data, self.now), {"초안": [], "못 읽은 것": []})
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), seq)


if __name__ == "__main__":
    unittest.main()
