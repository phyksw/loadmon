# -*- coding: utf-8 -*-
"""준비 현황판 생성기 시험.

    python -X utf8 -m unittest test_build_prep.py      (이 폴더에서)

앞쪽은 작은 지어낸 자료로 규칙을 본다. 맨 아래 RealData 는 실제 준비_자료.json 이 검사를 지나고 문서와 요청서가 만들어지는지 본다.
"""
import copy
import datetime
import json
import pathlib
import re
import tempfile
import unittest

import build_prep as bp

NOW = datetime.date(2026, 12, 21)


def sample():
    """검사를 지나는 가장 작은 자료"""
    return {
        "문서": {"제목": "시험판", "한 줄": "한 줄", "설명": "설명", "그림 시작": "2026-11", "그림 끝": "2027-12", "작업 시작": "2026-12", "작업 끝": "2027-06",
               "이번 2주 설명": "글", "자리 설명": "글", "길": [{"앞": "바깥", "뒤": "사내", "무엇": "코드만"}], "이을 것 설명": "글", "갖출 것 설명": "글",
               "일정 설명": "글", "작업 설명": "글", "정할 것 설명": "글", "담당 설명": "글", "맺음": "글"},
        "담당": {"AX": {"역할": "AX 추진·관리", "이름": "", "소속": ""}, "해석": {"역할": "해석 담당"}},
        "자리": [{"번호": "자리-1", "이름": "바깥 개발 PC", "하는 일": "뼈대", "둘 수 있는 자료": "합성 자료", "상태": "준비됨"}],
        "갖출 것": [
            {"번호": "장비-1", "묶음": "장비", "이름": "해석 PC", "갈래": ["가상설계"], "왜": "코일", "누구에게": "해석", "챙길 사람": "AX",
             "필요한 날": "2027-01-11", "마지막 날": "2027-02-28", "걸리는 주": 2, "상태": "모름", "늦으면": "간이식에 머문다", "근거": "확정 설계"},
            {"번호": "환경-1", "묶음": "프로그램·환경", "이름": "뼈대", "갈래": ["함께"], "왜": "한 줄", "누구에게": "AX", "상태": "준비됨", "늦으면": "–"},
        ],
        "이을 것": {
            "칸": [{"번호": "칸-1", "이름": "가상설계 실행 관문", "갈래": "가상설계", "열": 0, "행": 0},
                  {"번호": "칸-2", "이름": "Ansys 전자기 해석", "갈래": "가상설계", "열": 1, "행": 0}],
            "선": [{"번호": "선-1", "이름": "관문 → Ansys", "앞": "칸-1", "뒤": "칸-2", "상태": "자리만 있음", "지금": "가짜로만 시험",
                   "이어졌다는 기준": "손계산과 2 % 안", "누가": "해석", "목표일": "2027-01-29", "필요": ["장비-1"]}]},
        "마일스톤": [{"번호": "날-1", "날짜": "2026-12-31", "이름": "1차 점검", "갈래": ["함께"], "종류": "점검", "보는 것": "판정표", "필요": ["환경-1"]},
                  {"번호": "날-2", "날짜": "2027-03", "이름": "벤치", "갈래": ["가상검정"], "종류": "마감", "보는 것": "실측 8점"}],
        "작업": [{"번호": "작업-1", "갈래": "가상설계", "이름": "답을 아는 코일", "시작": "2027-01-04", "끝": "2027-01-29", "누가": "해석",
                "끝난 모습": "2 % 안", "필요": ["장비-1"]}],
        "이번 2주": [{"언제": "2026-12-21", "누가": "AX", "할 일": "받을 것 요청", "끝난 모습": "답 3개"}],
        "정할 것": [{"번호": "결정-1", "이름": "미룰 일", "내용": "넷", "누가": "AX", "언제까지": "2026-12-31", "답이 없으면": "뼈대까지만", "상태": "미정"}],
    }


class Dates(unittest.TestCase):
    def test_day_forms(self):
        self.assertEqual(bp.day("2027-01-15"), (datetime.date(2027, 1, 15), False))
        self.assertEqual(bp.day("2027-02"), (datetime.date(2027, 2, 28), True))        # 달만 적으면 그 달 끝
        self.assertIsNone(bp.day(""))
        self.assertIsNone(bp.day(None))

    def test_bad_day_says_where(self):
        for text in ("2027-13-01", "1월 15일", "2027", "2027-02-30"):
            with self.assertRaises(bp.Wrong) as e:
                bp.day(text, "갖출 것 1번째 '필요한 날'")
            self.assertIn("갖출 것 1번째", str(e.exception))
            self.assertIn(text, str(e.exception))

    def test_show_and_left(self):
        self.assertEqual(bp.show(bp.day("2027-01-15")), "'27.1.15")
        self.assertEqual(bp.show(bp.day("2027-03")), "'27.3")
        self.assertEqual(bp.show(None), "–")
        self.assertEqual(bp.left(bp.day("2026-12-31"), NOW), "10일 남음")
        self.assertEqual(bp.left(bp.day("2026-12-21"), NOW), "오늘")
        self.assertEqual(bp.left(bp.day("2026-12-15"), NOW), "6일 지남")


class Flags(unittest.TestCase):
    """경고 세기: 3 = 늦음 · 2 = 했는지 모름(안 했으면 늦음) · 1 = 곧 · 0 = 없음"""

    def row(self, **more):
        row = {"필요한 날": "2027-01-11", "걸리는 주": 2, "상태": "시작 전"}
        row.update(more)
        return row

    def test_ask_by(self):
        self.assertEqual(bp.ask_by(self.row()), datetime.date(2026, 12, 28))
        self.assertIsNone(bp.ask_by(self.row(**{"걸리는 주": ""})))
        self.assertIsNone(bp.ask_by({"상태": "모름"}))
        self.assertEqual(bp.ask_by(self.row(**{"걸리는 주": 99999999})), datetime.date.min)       # 셀 수 없이 많은 주 — 멈추지 않고 이미 늦은 것으로
        self.assertEqual(bp.flag(self.row(**{"걸리는 주": 99999999}), NOW)[0], 3)

    def test_soon(self):
        self.assertEqual(bp.flag(self.row(), NOW), (1, "7일 안에 시작"))
        self.assertEqual(bp.flag(self.row(**{"걸리는 주": 3}), NOW), (1, "오늘 시작"))

    def test_too_late_to_start(self):
        self.assertEqual(bp.flag(self.row(**{"걸리는 주": 4}), NOW), (3, "지금 시작해도 7일 늦음"))

    def test_unknown_is_not_called_late(self):
        """'모름'은 했는지 모르는 것이라 '늦음'이라고 잘라 말하지 않는다."""
        self.assertEqual(bp.flag(self.row(**{"걸리는 주": 4, "상태": "모름"}), NOW), (2, "안 했으면 7일 늦음"))
        self.assertEqual(bp.flag(self.row(**{"필요한 날": "2026-12-15", "상태": "모름"}), NOW), (2, "기한 6일 지남, 됐는지 확인"))

    def test_started_is_not_flagged_until_deadline(self):
        self.assertEqual(bp.flag(self.row(**{"걸리는 주": 4, "상태": "진행 중"}), NOW), (0, ""))
        self.assertEqual(bp.flag(self.row(**{"필요한 날": "2026-12-15", "상태": "진행 중"}), NOW), (3, "기한 지남(6일)"))

    def test_near_need_day_without_lead_time(self):
        """걸리는 기간을 몰라도 필요한 날이 SOON 일 안이면 알린다."""
        self.assertEqual(bp.flag(self.row(**{"필요한 날": "2026-12-30", "걸리는 주": ""}), NOW), (1, "9일 뒤 필요"))
        self.assertEqual(bp.flag(self.row(**{"필요한 날": "2026-12-21", "걸리는 주": ""}), NOW), (1, "오늘 필요"))
        self.assertEqual(bp.flag(self.row(**{"필요한 날": "2027-01-05", "걸리는 주": ""}), NOW), (0, ""))

    def test_need_day_passed_but_last_day_ahead(self):
        row = self.row(**{"필요한 날": "2026-12-15", "마지막 날": "2027-02-28", "걸리는 주": ""})
        self.assertEqual(bp.flag(row, NOW), (1, "필요한 날 6일 지남"))

    def test_far_or_met(self):
        self.assertEqual(bp.flag(self.row(**{"필요한 날": "2027-06-30"}), NOW), (0, ""))
        self.assertEqual(bp.flag(self.row(**{"필요한 날": "2026-11-15", "상태": "준비됨"}), NOW), (0, ""))


class Check(unittest.TestCase):
    def wrong(self, change, *words):
        data = sample()
        change(data)
        with self.assertRaises(bp.Wrong) as e:
            bp.check(data)
        for w in words:
            self.assertIn(w, str(e.exception))

    def test_sample_passes(self):
        bp.check(sample())

    def test_missing_top_key(self):
        self.wrong(lambda d: d.pop("작업"), "'작업' 묶음이 없다")

    def test_missing_doc_text(self):
        self.wrong(lambda d: d["문서"].update({"맺음": ""}), "문서: '맺음'가 비었다")

    def test_status_words(self):
        self.wrong(lambda d: d["갖출 것"][0].update({"상태": "거의 됨"}), "장비-1", "상태 '거의 됨'", "준비됨 · 진행 중 · 시작 전 · 모름")
        self.wrong(lambda d: d["이을 것"]["선"][0].update({"상태": "준비됨"}), "선-1", "이어짐 · 자리만 있음 · 시작 전")
        self.wrong(lambda d: d["정할 것"][0].update({"상태": "모름"}), "미룰 일", "정함 · 미정 · 결과 모름")

    def test_unknown_person(self):
        self.wrong(lambda d: d["갖출 것"][0].update({"누구에게": "렌즈"}), "장비-1", "누구에게 '렌즈'가 '담당'에 없다", "AX, 해석")
        self.wrong(lambda d: d["작업"][0].update({"누가": "없는 사람"}), "답을 아는 코일", "'담당'에 없다")
        self.wrong(lambda d: d["문서"].update({"보내는 쪽": "없는 사람"}), "보내는 쪽 '없는 사람'")

    def test_same_role_twice(self):
        self.wrong(lambda d: d["담당"].update({"해석2": {"역할": "해석 담당"}}), "역할 '해석 담당'", "요청서 파일 이름이 겹친다")

    def test_unknown_track_and_group(self):
        self.wrong(lambda d: d["갖출 것"][0].update({"갈래": ["광학"]}), "갈래 '광학'")
        self.wrong(lambda d: d["갖출 것"][0].update({"묶음": "기타"}), "묶음 '기타'")

    def test_bad_date(self):
        self.wrong(lambda d: d["갖출 것"][0].update({"필요한 날": "1월 중순"}), "장비-1", "'필요한 날'", "1월 중순")
        self.wrong(lambda d: d["문서"].update({"그림 시작": "2026-11-01"}), "달만 2026-11 꼴")

    def test_duplicate_number(self):
        self.wrong(lambda d: d["갖출 것"][1].update({"번호": "장비-1"}), "번호 '장비-1'가 두 번")

    def test_unknown_need(self):
        self.wrong(lambda d: d["작업"][0].update({"필요": ["장비-9"]}), "작업 '작업-1'", "필요 '장비-9'")
        self.wrong(lambda d: d["이을 것"]["선"][0].update({"필요": ["없음-1"]}), "이을 것의 선 '선-1'")
        self.wrong(lambda d: d["정할 것"][0].update({"딸린 것": ["장비-9"]}), "정할 것 '결정-1'", "딸린 것 '장비-9'")

    def test_end_before_start(self):
        self.wrong(lambda d: d["작업"][0].update({"끝": "2026-12-31"}), "끝(2026-12-31)이 시작(2027-01-04)보다 앞")

    def test_started_needs_day(self):
        self.wrong(lambda d: d["갖출 것"][0].update({"상태": "진행 중"}), "장비-1", "'시작한 날'")

    def test_weeks_must_be_number(self):
        self.wrong(lambda d: d["갖출 것"][0].update({"걸리는 주": "2주"}), "'걸리는 주'는 0 이상의 숫자")
        self.wrong(lambda d: d["갖출 것"][0].update({"걸리는 주": True}), "'걸리는 주'는 0 이상의 숫자")

    def test_map_boxes(self):
        self.wrong(lambda d: d["이을 것"]["칸"][1].update({"열": 0}), "같은 자리(열 0, 행 0)")
        self.wrong(lambda d: d["이을 것"]["선"][0].update({"뒤": "칸-9"}), "뒤 '칸-9'가 '칸'의 번호에 없다")
        self.wrong(lambda d: d["이을 것"]["선"][0].update({"뒤": "칸-1"}), "앞과 뒤가 같은 칸")
        self.wrong(lambda d: d["이을 것"]["칸"][0].update({"행": "0"}), "'행'은 0부터 세는 정수")

    def test_endless_picture_is_refused(self):
        for a, b in (("그림 시작", "그림 끝"), ("작업 시작", "작업 끝")):
            d = sample()
            d["문서"].update({a: "2026-11", b: "2046-12"})
            bp.check(d)
            d["문서"][b] = "9999-12"
            with self.assertRaisesRegex(bp.Wrong, "20년을 넘는다"):
                bp.check(d)

    def test_all_mistakes_come_at_once(self):
        def change(d):
            d["갖출 것"][0].update({"상태": "거의 됨", "누구에게": "렌즈"})
            d["작업"][0].update({"끝": "2026-12-31"})
        self.wrong(change, "상태 '거의 됨'", "'렌즈'가 '담당'에 없다", "보다 앞")


class Load(unittest.TestCase):
    def test_json_mistake_says_line(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "자료.json"
            path.write_text('{\n  "문서": {},\n  "담당": {}\n  "자리": []\n}', encoding="utf-8")
            with self.assertRaises(bp.Wrong) as e:
                bp.load(path)
            self.assertIn("자료.json 4줄", str(e.exception))

    def test_bom_is_read(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "자료.json"
            path.write_text(json.dumps(sample(), ensure_ascii=False), encoding="utf-8-sig")        # 메모장이 붙이는 머리표
            self.assertEqual(bp.load(path)["문서"]["제목"], "시험판")


class Waiting(unittest.TestCase):
    def test_unmet_and_blockers(self):
        data = sample()
        by_no = bp.index(data)
        self.assertEqual([r["번호"] for r in bp.unmet(data["작업"][0], by_no)], ["장비-1"])
        self.assertEqual(bp.unmet(data["마일스톤"][0], by_no), [])                 # 환경-1 은 준비됨
        rows = bp.blockers(data)
        self.assertEqual([(r["번호"], len(names)) for r, names in rows], [("장비-1", 2)])
        self.assertEqual(rows[0][1], [("이을 것", "관문 → Ansys"), ("작업", "답을 아는 코일")])

    def test_decision_counts_as_need(self):
        data = sample()
        data["작업"][0]["필요"] = ["결정-1"]
        bp.check(data)
        self.assertEqual([r["번호"] for r in bp.unmet(data["작업"][0], bp.index(data))], ["결정-1"])
        data["정할 것"][0]["상태"] = "정함"
        self.assertEqual(bp.unmet(data["작업"][0], bp.index(data)), [])

    def test_most_waited_first(self):
        data = sample()
        data["갖출 것"].append({"번호": "자료-1", "묶음": "받을 자료", "이름": "원본 해석 파일", "갈래": ["가상설계"], "왜": "정답", "누구에게": "해석", "상태": "시작 전", "늦으면": "–"})
        data["작업"][0]["필요"] = ["자료-1"]
        data["마일스톤"][1]["필요"] = ["자료-1", "장비-1"]
        data["이을 것"]["선"][0]["필요"] = ["자료-1"]
        self.assertEqual([(r["번호"], len(n)) for r, n in bp.blockers(data)], [("자료-1", 3), ("장비-1", 1)])


class Page(unittest.TestCase):
    def page(self, data=None, now=NOW):
        with tempfile.TemporaryDirectory() as folder:
            out = bp.build(data or sample(), now, pathlib.Path(folder) / "판.html")
            return out.read_text(encoding="utf-8")

    def test_every_row_is_on_the_page(self):
        text = self.page()
        for word in ("해석 PC", "뼈대", "관문 → Ansys", "1차 점검", "벤치", "답을 아는 코일", "받을 것 요청", "미룰 일", "AX 추진·관리", "바깥 개발 PC"):
            self.assertIn(word, text)
        self.assertIn("갖출 것: 2개 가운데 1개 준비됨", text)
        self.assertIn("이을 것: 1곳 가운데 0곳이 이어졌다", text)
        self.assertIn("기준일 2026-12-21", text)

    def test_nothing_left_unfilled(self):
        text = re.sub(r"<style>.*?</style>|<script>.*?</script>", "", self.page(), flags=re.S)
        self.assertNotRegex(text, r"\{[a-z_]+[\(\[\.]")        # 채우다 만 자리
        self.assertNotIn("None", text)

    def test_same_input_same_page(self):
        self.assertEqual(self.page(), self.page())

    def test_names_are_escaped(self):
        data = sample()
        data["갖출 것"][0]["이름"] = '해석 PC <1대> & "모니터"'
        text = self.page(data)
        self.assertIn("해석 PC &lt;1대&gt; &amp; &quot;모니터&quot;", text)
        self.assertNotIn("<1대>", text)
        self.assertNotIn("&amp;lt;", text)                     # 두 번 바꾸지 않는다

    def test_today_line_only_inside_the_span(self):
        self.assertIn('class="now"', self.page())
        self.assertNotIn('class="now"', self.page(now=datetime.date(2028, 3, 1)))

    def test_flags_show(self):
        text = self.page()                                     # 해석 PC: 필요한 날 1.11, 2주 → 늦어도 12.28 시작
        self.assertIn("7일 안에 시작", text)
        self.assertIn("늦음 0개 · 확인할 것 0개", text)
        late = sample()
        late["갖출 것"][0].update({"마지막 날": "2026-12-15", "필요한 날": "2026-12-01"})
        text = self.page(late)                                 # 상태가 '모름'이라 늦었다고 잘라 말하지 않는다
        self.assertIn("기한 6일 지남, 됐는지 확인", text)
        self.assertIn("늦음 0개 · 확인할 것 1개", text)
        late["갖출 것"][0]["상태"] = "시작 전"
        text = self.page(late)
        self.assertIn("기한 지남(6일)", text)
        self.assertIn("늦음 1개 · 확인할 것 0개", text)

    def test_filled_name_shows_with_role(self):
        data = sample()
        data["담당"]["해석"]["이름"] = "가나다"
        self.assertIn("해석 담당(가나다)", self.page(data))

    def test_milestone_numbers_follow_dates(self):
        data = sample()
        data["마일스톤"].reverse()
        rows, order = bp.by_date(data["마일스톤"])
        self.assertEqual([m["이름"] for m in rows], ["1차 점검", "벤치"])
        self.assertEqual(order, {"날-1": 1, "날-2": 2})

    def test_groups_fold_and_count(self):
        text = self.page()
        self.assertEqual(text.count('<details class="grp">'), 2)          # 장비, 프로그램·환경
        self.assertIn('<span class="fg">0 / 1개</span>', text)             # 장비: 준비됨 0 / 1
        self.assertIn('<span class="fg">1 / 1개</span>', text)

    def test_long_request_calendar_folds(self):
        data = sample()
        for i in range(bp.CAL_TOP + 3):
            data["갖출 것"].append({"번호": f"자료-{i}", "묶음": "받을 자료", "이름": f"자료 {i}번", "갈래": ["MBSE"], "왜": "글", "누구에게": "해석",
                                  "필요한 날": "2027-03-01", "상태": "시작 전", "늦으면": "–"})
        text = self.page(data)
        self.assertIn("덜 급한 4개 더 보기", text)                           # 해석 PC 1 + 19개 = 20줄, 16줄 먼저
        self.assertNotIn("더 보기", self.page())

    def test_decision_shows_rows_it_changes(self):
        data = sample()
        data["정할 것"][0]["딸린 것"] = ["장비-1"]
        self.assertIn("정해지면 함께 고칠 줄: 해석 PC", self.page(data))

    def test_two_people_on_one_task(self):
        data = sample()
        data["작업"][0]["누가"] = ["해석", "AX"]
        self.assertIn("해석 담당, AX 추진·관리", self.page(data))

    def test_short_bar_puts_its_name_outside(self):
        task = {"이름": "받을 것 요청, 지난 결정 확인", "시작": "2026-12-21", "끝": "2026-12-31"}
        self.assertTrue(bp.short(task))
        self.assertFalse(bp.short({"이름": "답을 아는 코일 문제", "시작": "2027-01-04", "끝": "2027-01-29"}))
        data = sample()
        data["작업"].append({"번호": "작업-2", "갈래": "가상설계", "이름": "받을 것 요청, 지난 결정 확인", "시작": "2026-12-21", "끝": "2026-12-31",
                           "누가": "AX", "끝난 모습": "답"})
        text = self.page(data)
        self.assertIn(' short" style="grid-column:', text)
        self.assertEqual(text.count('class="trk bars"'), 2)    # 이름이 나간 자리와 겹쳐 다음 작업은 아랫줄로


class Asks(unittest.TestCase):
    """역할별 요청서 초안: 파일로만 쓴다."""

    def notes(self, data=None, before=None):
        with tempfile.TemporaryDirectory() as folder:
            folder = pathlib.Path(folder)
            for name, text in (before or {}).items():
                (folder / name).write_text(text, encoding="utf-8")
            made = bp.asks(data or sample(), NOW, folder)
            return {p.name: p.read_text(encoding="utf-8") for p in folder.glob("*.md")}, [p.name for p in made]

    def test_one_note_per_role(self):
        files, made = self.notes()
        self.assertEqual(sorted(made), ["AX 추진·관리.md", "해석 담당.md"])
        note = files["해석 담당.md"]
        self.assertTrue(note.startswith(bp.MARK))
        for word in ("# 해석 담당: 요청서 초안", "부탁드릴 것 1개", "### 1. 해석 PC", "왜 필요한가: 코일", "'27.1.11 (21일 남음)", "넘기면 계획을 바꾸는 날 '27.2.28",
                     "없거나 늦으면: 간이식에 머문다", "7일 안에 시작", "답: 줄 수 있는 날", "맡으실 작업", "답을 아는 코일", "자동으로 보내지지 않는다"):
            self.assertIn(word, note)
        self.assertNotIn("뼈대", note)                          # 이미 갖춘 것은 부탁하지 않는다

    def test_sender_gets_own_list(self):
        data = sample()
        data["문서"]["보내는 쪽"] = "AX"
        files, _ = self.notes(data)
        self.assertIn("# AX 추진·관리: 직접 챙길 것", files["AX 추진·관리.md"])
        self.assertIn("## 정할 것 1개", files["AX 추진·관리.md"])
        self.assertIn("보내는 쪽: AX 추진·관리", files["해석 담당.md"])
        self.assertNotIn("답: 줄 수 있는 날", files["AX 추진·관리.md"])

    def test_old_drafts_go_but_hand_written_files_stay(self):
        before = {"옛 역할.md": bp.MARK + "\n옛 초안", "내가 쓴 메모.md": "손으로 쓴 글"}
        files, _ = self.notes(before=before)
        self.assertNotIn("옛 역할.md", files)
        self.assertEqual(files["내가 쓴 메모.md"], "손으로 쓴 글")

    def test_hand_edited_note_is_not_overwritten(self):
        """첫 줄의 표시를 지운 요청서는 사람이 고친 것이다. 다시 만들어도 그대로 둔다."""
        with tempfile.TemporaryDirectory() as folder:
            folder = pathlib.Path(folder)
            (folder / "해석 담당.md").write_text("# 내가 고친 요청서\n", encoding="utf-8")
            kept = []
            made = bp.asks(sample(), NOW, folder, kept=kept)
            self.assertEqual((folder / "해석 담당.md").read_text(encoding="utf-8"), "# 내가 고친 요청서\n")
            self.assertEqual([p.name for p in kept], ["해석 담당.md"])
            self.assertEqual([p.name for p in made], ["AX 추진·관리.md"])
        files, made = self.notes(before={"해석 담당.md": bp.MARK + "\n옛 초안"})
        self.assertIn("부탁드릴 것 1개", files["해석 담당.md"])        # 표시가 남아 있으면 새로 쓴다
        self.assertIn("해석 담당.md", made)

    def test_file_name_is_safe(self):
        self.assertEqual(bp.safe('해석/CAE: "담당"?'), "해석_CAE_ _담당__")
        self.assertEqual(bp.safe("  "), "이름없음")

    def test_nothing_to_ask_no_file(self):
        data = sample()
        data["담당"]["렌즈"] = {"역할": "렌즈 담당"}
        _, made = self.notes(data)
        self.assertNotIn("렌즈 담당.md", made)


class RealData(unittest.TestCase):
    """실제 준비_자료.json"""

    @classmethod
    def setUpClass(cls):
        cls.data = bp.load()

    def test_builds(self):
        with tempfile.TemporaryDirectory() as folder:
            text = bp.build(copy.deepcopy(self.data), NOW, pathlib.Path(folder) / "판.html").read_text(encoding="utf-8")
            notes = bp.asks(copy.deepcopy(self.data), NOW, pathlib.Path(folder) / "요청서")
            self.assertGreaterEqual(len(notes), 5)
        for row in self.data["갖출 것"]:
            self.assertIn(bp.esc(row["이름"]), text)

    def test_plain_words_only(self):
        """과제 코드와 등급 코드는 쓰지 않는다(쉬운 말 규칙)."""
        text = json.dumps(self.data, ensure_ascii=False)
        for word in ("AL-1", "VV-1", "VV-3", "CO-1", "P0 ", "C0", "C1", "C2", "C3"):
            self.assertNotIn(word, text)

    def test_every_item_says_where_it_comes_from(self):
        for row in self.data["갖출 것"]:
            self.assertTrue(row.get("근거"), row["번호"])

    def test_ready_items_say_how_we_know(self):
        for row in self.data["갖출 것"]:
            if row["상태"] == "준비됨":
                self.assertTrue(row.get("메모"), f"{row['번호']}: '준비됨'이면 어떻게 확인했는지 메모에 적는다")

    def test_every_role_has_name_and_team_slots(self):
        for key, p in self.data["담당"].items():
            self.assertIn("이름", p, key)
            self.assertIn("소속", p, key)

    def test_everything_needed_is_tracked(self):
        """작업·마일스톤·이을 것이 기다리는 것은 모두 갖출 것·정할 것·자리에 있다(검사가 보지만, 빈 '필요'가 없는지도 본다)."""
        for line in self.data["이을 것"]["선"]:
            self.assertTrue(line.get("필요"), line["번호"])


if __name__ == "__main__":
    unittest.main()
