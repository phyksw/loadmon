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
DISK = ("장비-4", "저장장치 100 TB")
TEMP_GPU = ("장비-2", "임시 GPU('27년 2~6월)")
PLACE = ("작업-3", "사내 실행 자리 세우기")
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
        self.assertEqual(self.ops("해석 PC 1대와 사내 GPU 서버 2대를 이어줘"), [{"일": "이음", "앞": gear, "뒤": server, "뜻": "관련"}])      # 기다린다는 말이 없었다
        self.assertEqual(self.ops("사내 GPU 서버 2대는 해석 PC 1대가 있어야 한다"), [{"일": "이음", "앞": gear, "뒤": server}])          # 뜻을 비우면 기다림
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

    def test_spans_written_in_words(self):
        first = self.row(CHECK)
        start = self.idx[first][1]["날짜"]
        for said, days in (("일주일 미뤄줘", 7), ("한 주 늦춰줘", 7), ("2주일 정도 미루자", 14), ("이틀 당겨줘", -2), ("보름 뒤로", 15), ("열흘만 연기", 10)):
            with self.subTest(said):
                want = parse.shift(start, days=days)
                self.assertEqual(self.ops(f"1차 점검 {said}"), [{"일": "고침", "번호": first, "칸": {"날짜": want}}])
        self.assertEqual(self.ops("1차 점검 한 달 미뤄줘"), [{"일": "고침", "번호": first, "칸": {"날짜": parse.shift(start, months=1)}}])
        self.assertEqual(self.ops("1차 점검을 일주일 뒤로"), [{"일": "고침", "번호": first, "칸": {"날짜": parse.shift(start, days=7)}}])
        self.assertEqual(parse.digits("하루 일과 정리 · 한 달 계획 · 일주일치 자료"), "하루 일과 정리 · 한 달 계획 · 일주일치 자료")      # 미는 말이 없으면 그대로

    def rows(self, *pairs):
        return [self.row(p) for p in pairs]

    def reads(self, text):
        """줄마다 {번호: 고친 칸}. 다른 일은 ('지움', 번호)처럼. 못 읽은 마디는 '못 읽음' 아래에"""
        got, out = parse.read(text, self.plan_data, self.now), {}
        for op in (op for d in got["초안"] for op in d["일"]):
            if op["일"] == "고침":
                out[op["번호"]] = op.get("칸", {})
            else:
                out[op["일"]] = op.get("번호") or (op["앞"], op["뒤"])
        return {**out, **({"못 읽음": got["못 읽은 것"]} if got["못 읽은 것"] else {})}

    def notes(self, text):
        return " / ".join(n for d in parse.read(text, self.plan_data, self.now)["초안"] for n in d["알림"])

    def test_two_things_in_one_line_are_both_read(self):
        gear, disk, gpu, first = self.rows(GEAR, DISK, TEMP_GPU, CHECK)
        asked, came = {"상태": "진행 중"}, {"상태": "준비됨"}
        for text, want in (("임시 GPU 요청했다, 저장장치 100 TB는 준비됐다", {gpu: asked, disk: came}),
                           ("임시 GPU 요청함, 저장장치 100 TB 받음", {gpu: asked, disk: came}),
                           ("임시 GPU 요청했다 / 1차 점검을 일주일 미뤄줘", {gpu: asked, first: {"날짜": parse.shift(self.idx[first][1]["날짜"], days=7)}}),
                           ("임시 GPU랑 저장장치 100 TB 요청했다", {gpu: asked, disk: asked}), ("저장장치와 해석 PC 요청했다", {disk: asked, gear: asked}),
                           ("임시 GPU 요청했다, 1월 5일까지", {gpu: {"상태": "진행 중", "필요한 날": "2027-01-05"}}),       # 뒤에 제 할 말이 없으면 한 마디다
                           ("해석 PC 1대는 아직이고 저장장치 100 TB는 받았다", {disk: came}), ("해석 PC 1대 말고 저장장치 100 TB를 요청했다", {disk: asked}),
                           ("임시 GPU 결과가 나와서 1차 점검을 1월 5일로 옮겨줘", {first: {"날짜": "2027-01-05"}})):
            with self.subTest(text):
                self.assertEqual(self.reads(text), want)
        for text in ("해석 PC 1대는 아직이고 저장장치 100 TB는 받았다", "저장장치 100 TB를 해석 PC 1대보다 2주 미뤄줘"):      # 넣지 않은 줄은 말없이 빠지지 않는다
            self.assertIn("'해석 PC 1대'", self.notes(text))
        self.assertIn("못 읽음", self.reads("해석 PC 1대와 저장장치 100 TB가 있어야 1차 점검을 한다"))                         # 셋 가운데 어느 둘인지 알 수 없다

    def test_from_the_old_value_to_the_new_one(self):
        first, server, task = self.rows(CHECK, SERVER, PLACE)
        begin, end = (self.idx[task][1][k] for k in ("시작", "끝"))
        said = "{0[1]}월 {0[2]}일".format([int(n) for n in begin.split("-")]), "{0[1]}월 {0[2]}일".format([int(n) for n in end.split("-")])
        for text, want in (("1차 점검을 12월 31일에서 1월 8일로 미뤄줘", {first: {"날짜": "2027-01-08"}}), ("1차 점검 12/31 → 1/8", {first: {"날짜": "2027-01-08"}}),
                           ("1차 점검은 1월 5일이 아니라 1월 8일이다", {first: {"날짜": "2027-01-08"}}),
                           (f"사내 실행 자리 세우기 끝을 {said[1]}에서 3월 19일로 바꿔줘", {task: {"끝": "2027-03-19"}}),
                           (f"사내 실행 자리 세우기를 {said[0]}에서 1월 18일로 미뤄줘", {task: {"시작": "2027-01-18"}}),
                           ("사내 실행 자리 세우기 1월 18일에서 3월 5일까지", {task: {"시작": "2027-01-18", "끝": "2027-03-05"}})):
            with self.subTest(text):
                self.assertEqual(self.reads(text), want)
        if {"IT보안", "해석"} <= set(self.plan_data["담당"]):
            old, new = (self.plan_data["담당"][k]["역할"] for k in ("IT보안", "해석"))
            self.assertEqual(self.reads(f"사내 GPU 서버 2대 담당을 {old}에서 {new}으로 바꿔줘"), {server: {"누구에게": "해석"}})

    def test_the_day_it_came_is_not_the_day_it_is_needed(self):
        gear, disk = self.rows(GEAR, DISK)                          # 오늘 = 2026-12-22 화요일
        for text, want in (("저장장치 100 TB 오늘 받았다", {disk: {"상태": "준비됨"}}), ("해석 PC 1대 금요일에 받았다", {gear: {"상태": "준비됨"}}),
                           ("해석 PC 1대 금요일에 받기로 했다", {gear: {"필요한 날": "2026-12-25"}}),
                           ("저장장치 100 TB 지난주 금요일에 신청했다", {disk: {"상태": "진행 중", "시작한 날": "2026-12-18"}}),
                           ("해석 PC 1대 월요일에 요청했다", {gear: {"상태": "진행 중", "시작한 날": "2026-12-21"}}), ("해석 PC 1대 어제 요청했다", {gear: {"상태": "진행 중", "시작한 날": "2026-12-21"}}),
                           ("해석 PC 1대 지난달 20일에 요청했다", {gear: {"상태": "진행 중", "시작한 날": "2026-11-20"}}), ("해석 PC 1대 일주일 전에 요청했다", {gear: {"상태": "진행 중", "시작한 날": "2026-12-15"}}),
                           ("해석 PC 1대 12월 1일에 요청했다", {gear: {"상태": "진행 중", "시작한 날": "2026-12-01"}})):
            with self.subTest(text):
                self.assertEqual(self.reads(text), want)
        self.assertIn("'필요한 날'은(는) 그대로 뒀다", self.notes("저장장치 100 TB 오늘 받았다"))

    def test_questions_and_must_nots_change_nothing(self):
        self.rows(GEAR, CHECK, DISK)
        for text in ("해석 PC 1대 지워도 될까?", "저장장치 100 TB 삭제하면 어떻게 돼?", "해석 PC 1대 2주 미뤄도 되나요", "1차 점검을 1월 5일로 옮길까?", "해석 PC 1대 메모가 뭐야?", "해석 PC 1대와 1차 점검 연결 끊어도 돼?",
                     "해석 PC 1대는 지우면 안 됩니다", "해석 PC 1대 삭제 금지", "해석 PC 1대 2주 미루면 안 됨", "1차 점검은 1월 5일로 옮기지 않는다", "해석 PC 1대와 1차 점검 연결 금지",
                     "해석 PC 1대 완료 안 됨", "해석 PC 1대 미도착", "해석 PC 1대 발주 취소", "해석 PC 1대 도착 지연"):
            with self.subTest(text):
                self.assertEqual(self.reads(text), {"못 읽음": [text]})
        self.assertEqual(self.reads("1차 점검 일주일 미뤄 줄래?"), self.reads("1차 점검 일주일 미뤄줘"))                         # 부탁은 물음이 아니다
        memo = self.ops("해석 PC 1대 메모: 지워도 될까?")
        self.assertEqual([op["덧붙임"]["메모"] for op in memo], ["12-22 지워도 될까?"])                                   # 적으라고 한 글은 그대로 적는다

    def test_a_todo_goes_only_when_it_is_done(self):
        if not self.plan_data["이번 2주"]:
            self.skipTest("이번 2주의 할 일이 없다")
        no = self.plan_data["이번 2주"][0]["번호"]
        for text in (f"{no} 다 했다", f"{no} 했다", f"{no} 끝냈다", f"{no} 완료"):
            self.assertEqual(self.reads(text), {"지움": no}, text)
        for text in (f"{no} 시작했다", f"{no} 요청했다", f"{no} 반만 했다", f"{no} 미완료"):
            self.assertEqual(self.reads(text), {"못 읽음": [text]}, text)
        self.assertEqual(self.reads(f"{no} 1월 5일로 변경했다"), {no: {"언제": "2027-01-05"}})

    def test_new_rows_get_a_clean_name(self):
        for text, want in (("새 작업: 벤치 정리, 1/4~1/8", {"이름": "벤치 정리", "시작": "2027-01-04", "끝": "2027-01-08"}), ("새 작업: 해석 PC 설치, 1월 4일 ~ 1월 8일", {"이름": "해석 PC 설치", "시작": "2027-01-04", "끝": "2027-01-08"}),
                           ("새로운 마일스톤으로 2월 15일 중간 보고 넣어줘", {"이름": "중간 보고", "종류": "점검", "날짜": "2027-02-15"})):
            with self.subTest(text):
                self.assertEqual(self.ops(text)[0]["칸"], want)

    def test_days_too_far_to_count_are_left_unread(self):
        for text in ("해석 PC 1대 100000000일 뒤로", "해석 PC 1대 99999999주 미뤄줘", "새 작업 추가: 먼 일, 99999999999일 뒤까지"):
            with self.subTest(text):
                got = parse.read(text, self.plan_data, self.now)                          # 멈추지 않는다
                self.assertTrue(got["못 읽은 것"] or got["초안"])


if __name__ == "__main__":
    unittest.main()
