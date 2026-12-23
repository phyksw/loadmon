# -*- coding: utf-8 -*-
"""저장소(store.py): 고치는 일 여섯 가지 · 묶음은 전부 아니면 전무 · 되돌리기 · 파일을 직접 고친 것 알아채기 ·
틀린 파일은 덮어쓰지 않기 · 현황판 다시 만들기는 임시 폴더 안에만."""
import json
import os
import pathlib
import threading
import unittest
from unittest import mock

from planboard import jsonfmt, model, server
from planboard import store as st
from planboard.model import Wrong

from .support import PlanCase, changed, inside, no_week_ids

BROKEN = '{\n  "문서": {"제목": "깨진 자료",\n}\n'.encode("utf-8")          # 쉼표 뒤에 바로 닫는 괄호 — JSON 문법이 틀렸다


class PublicOps(PlanCase):
    """밖에서 시킬 수 있는 일(고침·더함·지움·이음·끊음·열쇠 바꿈)은 말한 것만 바꾸고 기록 한 줄을 남긴다."""

    def test_first_read_leaves_the_file_as_it_was(self):
        data = self.store.data()
        self.assert_untouched()
        self.assertEqual(self.store.problem, "")
        self.assertEqual(self.store.changes(), [])
        self.assertTrue(all(row.get("번호") for row in data["이번 2주"]))          # 번호는 기억 속에서만 붙는다

    def test_edit_changes_one_field_and_writes_one_record(self):
        before = self.store.data()
        no = self.some("마일스톤")
        old = model.index(before)[no][1]
        seq = self.store.last_seq()
        out = self.store.apply([{"일": "고침", "번호": no, "칸": {"기준": "시험으로 고친 기준"}}], "시험하는 이", "시험", "고침 시험")
        after = self.store.data()
        new = model.index(after)[no][1]
        self.assertEqual(changed(before, after), {no})
        self.assertEqual({k for k in set(old) | set(new) if old.get(k) != new.get(k)}, {"기준"})
        self.assertEqual(new["기준"], "시험으로 고친 기준")
        self.assertEqual(out["바뀐 것"], [{"무엇": "고침", "번호": no, "종류": "마일스톤", "이름": old["이름"], "칸": "기준",
                                         "앞": old.get("기준"), "뒤": "시험으로 고친 기준"}])
        recs = self.records_after(seq)
        self.assertEqual(len(recs), 1)
        rec = recs[0]
        self.assertEqual((rec["순번"], rec["묶음"], rec["누가"], rec["어디서"], rec["까닭"]), (seq + 1, out["묶음"], "시험하는 이", "시험", "고침 시험"))
        self.assertEqual(rec["바뀐 것"], out["바뀐 것"])
        on_disk = json.loads(self.plan.read_text(encoding="utf-8"))
        self.assertEqual(next(r for r in on_disk["마일스톤"] if r["번호"] == no)["기준"], "시험으로 고친 기준")

    def test_edit_to_the_same_value_and_dry_run_write_nothing(self):
        data = self.store.data()
        no = self.some("마일스톤")
        name = model.index(data)[no][1]["이름"]
        seq = self.store.last_seq()
        same = self.store.apply([{"일": "고침", "번호": no, "칸": {"이름": name}}], "시험")
        self.assertEqual((same["바뀐 것"], same["묶음"]), ([], None))
        tried = self.store.apply([{"일": "고침", "번호": no, "칸": {"이름": name + " (해 보기)"}}], "시험", dry=True)
        self.assertEqual((len(tried["바뀐 것"]), tried["묶음"]), (1, None))
        self.assert_untouched()                                                    # 파일은 한 글자도 다시 쓰지 않았다
        self.assertEqual(self.store.last_seq(), seq)
        self.assertEqual(self.store.data(), data)

    def test_add_row_gets_the_next_number_a_place_and_defaults(self):
        before = self.store.data()
        who, want = self.person(), model.next_id(before, "장비")
        seq = self.store.last_seq()
        out = self.store.apply([{"일": "더함", "종류": "갖출 것", "칸": {"이름": "시험용 측정기 1대", "묶음": "장비", "누구에게": who}}], "시험")
        after = self.store.data()
        self.assertEqual(out["새 번호"], [want])
        self.assertEqual(changed(before, after), {want})
        row = model.index(after)[want][1]
        self.assertEqual((row["이름"], row["묶음"], row["누구에게"], row["상태"], row["갈래"]), ("시험용 측정기 1대", "장비", who, "시작 전", ["함께"]))
        self.assertEqual((row["왜"], row["늦으면"]), (model.BLANK, model.BLANK))       # 꼭 있어야 하는 글 칸은 '아직 적지 않음'
        ids = [r["번호"] for r in after["갖출 것"]]
        same = [r["번호"] for r in before["갖출 것"] if r.get("묶음") == "장비"]
        self.assertEqual(ids.index(want), ids.index(same[-1]) + 1 if same else len(ids) - 1)     # 같은 묶음의 마지막 줄 바로 뒤
        self.assertEqual([(c["무엇"], c["번호"]) for c in out["바뀐 것"]], [("더함", want)])
        self.assertEqual(len(self.records_after(seq)), 1)

    def test_marking_in_progress_fills_the_start_day(self):
        gear = self.add_gear()
        out = self.store.apply([{"일": "고침", "번호": gear, "칸": {"상태": "진행 중"}}], "시험")
        row = model.index(self.store.data())[gear][1]
        self.assertEqual((row["상태"], row["시작한 날"]), ("진행 중", "2026-12-22"))       # 오늘 = PLANBOARD_TODAY
        self.assertEqual({c["칸"] for c in out["바뀐 것"]}, {"상태", "시작한 날"})

    def test_adding_something_already_in_progress_fills_the_start_day(self):
        new = {"이름": "벌써 요청한 장비", "묶음": "장비", "누구에게": self.person(), "상태": "진행 중"}
        for given, want in (({}, "2026-12-22"), ({"시작한 날": "2026-12-20"}, "2026-12-20")):
            with self.subTest(want):
                no = self.store.apply([{"일": "더함", "종류": "갖출 것", "칸": {**new, **given}}], "시험")["새 번호"][0]
                self.assertEqual(model.index(self.store.data())[no][1]["시작한 날"], want)

    def test_names_made_only_of_digits_are_refused(self):
        """브라우저는 숫자만으로 된 이름을 맨 앞으로 옮긴다. 두 쪽의 차례가 달라지지 않게 처음부터 받지 않는다."""
        gear, before = self.add_gear(), self.store.data()
        for op in ({"일": "고침", "번호": gear, "칸": {"2027": "값"}}, {"일": "더함", "종류": "더한 것", "칸": {"이름": "메모", "7": "값"}},
                   {"일": "더함", "종류": "담당", "열쇠": "11", "칸": {"역할": "새 역할"}}, {"일": "열쇠 바꿈", "번호": "담당/" + self.person(), "새 열쇠": "11"}):
            with self.subTest(op["일"], 종류=op.get("종류")):
                with self.assertRaisesRegex(Wrong, "숫자만으로 된"):
                    self.store.apply([op], "시험")
        self.assertEqual(self.store.data(), before)
        self.store.apply([{"일": "고침", "번호": gear, "칸": {"2027년": "값"}}], "시험")          # 글자가 섞이면 된다

    def test_link_is_written_in_the_slot_for_the_two_kinds(self):
        gear = self.add_gear()
        task, decide, other = self.some("작업"), self.some("정할 것"), self.some("갖출 것")
        for a, b, where in ((gear, task, "필요"), (decide, gear, "딸린 것"), (gear, other, "이음")):
            with self.subTest(where=where):
                before = self.store.data()
                seq = self.store.last_seq()
                out = self.store.apply([{"일": "이음", "앞": a, "뒤": b}], "시험")
                after = self.store.data()
                self.assertEqual([e["어디"] for e in model.edges(after) if (e["앞"], e["뒤"]) == (a, b)], [where])
                self.assertEqual(len(model.edges(after)), len(model.edges(before)) + 1)
                self.assertEqual([(c["무엇"], c["앞"], c["뒤"], c["어디"]) for c in out["바뀐 것"]], [("이음", a, b, where)])
                self.assertEqual(len(self.records_after(seq)), 1)
                again = self.store.apply([{"일": "이음", "앞": a, "뒤": b}], "시험")         # 이미 이은 것을 또 이으면 바뀌는 것이 없다
                self.assertEqual((again["바뀐 것"], again["묶음"]), ([], None))
        idx = model.index(self.store.data())
        self.assertIn(gear, idx[task][1]["필요"])
        self.assertIn(gear, idx[decide][1]["딸린 것"])
        free = [e for e in model.edges(self.store.data()) if e["어디"] == "이음" and e["앞"] == gear]
        self.assertEqual([(e["뒤"], e["뜻"]) for e in free], [(other, "기다림")])            # 틀에 자리가 없으면 자유 이음(뜻을 비우면 '기다림')

    def test_unlink_removes_only_that_link(self):
        gear = self.add_gear()
        task, other = self.some("작업"), self.some("갖출 것")
        self.store.apply([{"일": "이음", "앞": gear, "뒤": task}, {"일": "이음", "앞": gear, "뒤": other}], "시험")
        before = self.store.data()
        seq = self.store.last_seq()
        out = self.store.apply([{"일": "끊음", "앞": gear, "뒤": task}], "시험")
        after = self.store.data()
        self.assertEqual([e for e in model.edges(before) if e not in model.edges(after)], [{"앞": gear, "뒤": task, "어디": "필요"}])
        self.assertEqual(changed(before, after), {task})
        self.assertEqual([(c["무엇"], c["앞"], c["뒤"]) for c in out["바뀐 것"]], [("끊음", gear, task)])
        self.assertEqual(len(self.records_after(seq)), 1)
        with self.assertRaisesRegex(Wrong, "이어져 있지 않다"):
            self.store.apply([{"일": "끊음", "앞": gear, "뒤": task}], "시험")
        link = next(e["번호"] for e in model.edges(after) if e["어디"] == "이음" and e["앞"] == gear)
        self.store.apply([{"일": "끊음", "번호": link}], "시험")                              # 자유 이음은 번호로도 끊는다
        self.assertEqual([e for e in model.edges(self.store.data()) if gear in (e["앞"], e["뒤"])], [])

    def test_delete_removes_the_row_and_every_link_to_it(self):
        gear = self.add_gear()
        task, decide, other = self.some("작업"), self.some("정할 것"), self.some("갖출 것")
        self.store.apply([{"일": "이음", "앞": gear, "뒤": task}, {"일": "이음", "앞": decide, "뒤": gear},
                          {"일": "이음", "앞": gear, "뒤": other, "뜻": "대신 쓸 수 있음"}], "시험")
        before = self.store.data()
        mine = [e for e in model.edges(before) if gear in (e["앞"], e["뒤"])]
        self.assertEqual(sorted(e["어디"] for e in mine), ["딸린 것", "이음", "필요"])
        link = next(e["번호"] for e in mine if e["어디"] == "이음")
        seq = self.store.last_seq()
        out = self.store.apply([{"일": "지움", "번호": gear}], "시험")
        after = self.store.data()
        self.assertNotIn(gear, model.index(after))
        self.assertEqual([e for e in model.edges(after) if gear in (e["앞"], e["뒤"])], [])
        self.assertEqual(len(model.edges(after)), len(model.edges(before)) - 3)
        self.assertEqual(changed(before, after), {gear, task, decide, link})                 # 다른 줄은 그 연결이 빠진 것 말고는 그대로
        self.assertIn({"무엇": "지움", "번호": gear, "종류": "갖출 것", "이름": "시험용 측정기 1대"}, out["바뀐 것"])
        self.assertEqual(len(self.records_after(seq)), 1)

    def test_rename_person_key_changes_every_use(self):
        data = self.store.data()
        old = next((k for k in data["담당"] if st.uses_of(data, k)), None)
        if old is None:
            self.skipTest("어디에서도 쓰지 않는 담당뿐이다")
        uses, place = st.uses_of(data, old), list(data["담당"]).index(old)
        seq = self.store.last_seq()
        self.store.apply([{"일": "열쇠 바꿈", "번호": "담당/" + old, "새 열쇠": "시험담당"}], "시험")
        after = self.store.data()
        self.assertNotIn(old, after["담당"])
        self.assertEqual(list(after["담당"]).index("시험담당"), place)                         # 담당의 차례는 그대로
        self.assertEqual(after["담당"]["시험담당"], data["담당"][old])
        self.assertEqual(st.uses_of(after, old), [])
        self.assertEqual(st.uses_of(after, "시험담당"), uses)
        self.assertEqual(changed(data, after), {"담당/" + old, "담당/시험담당"} | {no for no, _kind, _key in uses})
        self.assertEqual(len(self.records_after(seq)), 1)
        with self.assertRaisesRegex(Wrong, "이미 있다"):
            self.store.apply([{"일": "열쇠 바꿈", "번호": "담당/시험담당", "새 열쇠": next(k for k in after["담당"] if k != "시험담당")}], "시험")


class Batches(PlanCase):
    """한 묶음은 전부 되거나 하나도 안 된다. 틀린 요청은 까닭과 함께 거절한다."""

    def test_batch_with_one_wrong_op_changes_nothing(self):
        data = self.store.data()
        mile, gear = self.some("마일스톤"), self.some("갖출 것")
        good = {"일": "고침", "번호": mile, "칸": {"기준": "바뀌면 안 되는 글"}}
        seq = self.store.last_seq()
        with self.assertRaisesRegex(Wrong, "2번째 일"):
            self.store.apply([good, {"일": "지움", "번호": "없는-99"}], "시험")
        with self.assertRaises(Wrong):                                                # 일 하나하나는 되어도 고친 뒤의 검사에서 틀리면 마찬가지
            self.store.apply([good, {"일": "고침", "번호": gear, "칸": {"상태": "아무 말"}}], "시험")
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), seq)
        self.assertEqual(self.store.data(), data)

    def test_wrong_requests_are_refused_with_a_reason(self):
        self.store.data()
        mile, gear = self.some("마일스톤"), self.some("갖출 것")
        seq = self.store.last_seq()
        cases = (
            ("없는 번호", [{"일": "고침", "번호": "없는-99", "칸": {"이름": "x"}}], "자료에 없다"),
            ("번호 바꾸기", [{"일": "고침", "번호": mile, "칸": {"번호": "날-999"}}], "바꾸지 않는다"),
            ("연결을 고침으로", [{"일": "고침", "번호": mile, "칸": {"필요": [gear]}}], "'이음'·'끊음'으로 고친다"),
            ("고칠 칸 없음", [{"일": "고침", "번호": mile, "칸": {}}], "고칠 칸이 없다"),
            ("읽지 못하는 날짜", [{"일": "고침", "번호": mile, "칸": {"날짜": "내일쯤"}}], "읽지 못했다"),
            ("자기 자신과 잇기", [{"일": "이음", "앞": gear, "뒤": gear}], "자기 자신과는 잇지 않는다"),
            ("문서 지우기", [{"일": "지움", "번호": "문서"}], "지우지 않는다"),
            ("문서 더하기", [{"일": "더함", "종류": "문서", "칸": {"제목": "x"}}], "더할 수 없는 종류"),
            ("모르는 일", [{"일": "바꿔치기", "번호": gear}], "모르는 일"),
            ("묶음이 아닌 일", ["고침"], "묶음"),
            ("빈 목록", [], "할 일이 없다"),
        )
        for name, ops, why in cases:
            with self.subTest(name):
                with self.assertRaisesRegex(Wrong, why):
                    self.store.apply(ops, "시험")
        self.assert_untouched()
        self.assertEqual(self.store.last_seq(), seq)

    def test_internal_ops_do_not_pass_the_outside_filter(self):
        """통째로 바꾸기·되돌리기는 따로 난 길(계획 사진 불러오기, 되돌리기)로만 — 화면·에이전트가 보낸 목록에서는 걸러진다"""
        data = self.store.data()
        whole = {"일": "통째", "자료": dict(data, 작업=[])}
        edit = {"일": "고침", "번호": self.some("마일스톤"), "칸": {"기준": "x"}}
        for name, ops in (("통째", [whole]), ("되돌림", [{"일": "되돌림", "줄": []}]), ("묶음 하나로 보낸 통째", whole),
                          ("맞는 일에 섞음", [edit, whole]), ("빈 목록", []), ("없음", None), ("글", "고침"), ("목록 속 목록", [["고침"]])):
            with self.subTest(name):
                with self.assertRaises(Wrong):
                    st.public(ops)
        self.assertEqual(set(st.PUBLIC), {"고침", "더함", "지움", "이음", "끊음", "열쇠 바꿈"})
        for what in st.PUBLIC:
            self.assertEqual(st.public({"일": what}), [{"일": what}])
        ctx = server.Ctx(self.store)                                                  # 화면이 쓰는 길도 같은 거름을 지난다
        for ops in ([whole], [{"일": "되돌림", "줄": []}]):
            with self.assertRaisesRegex(Wrong, "할 수 있는 일은"):
                ctx.apply({"일": ops})
        self.assert_untouched()


class Undo(PlanCase):
    def test_undo_restores_the_previous_content(self):
        before = self.store.data()
        mile, task = self.some("마일스톤"), self.some("작업")
        out = self.store.apply([{"일": "고침", "번호": mile, "칸": {"기준": "되돌릴 글"}},
                                {"일": "더함", "종류": "갖출 것", "칸": {"이름": "되돌릴 장비", "묶음": "장비", "누구에게": self.person()}},
                                {"일": "이음", "앞": "@1", "뒤": task}], "고치는 이", "시험", "되돌리기 시험")
        self.assertEqual(len(changed(before, self.store.data())), 3)
        back = self.store.undo(out["묶음"], "되돌리는 이")
        self.assertEqual(back["건너뜀"], [])
        self.assertEqual(self.store.data(), before)
        on_disk = json.loads(self.plan.read_text(encoding="utf-8"))
        self.assertEqual(no_week_ids(on_disk), no_week_ids(json.loads(self.original.decode("utf-8-sig"))))
        recs = self.store.changes()
        self.assertEqual((recs[0]["어디서"], recs[0]["누가"], recs[0]["되돌린 묶음"], recs[0]["되돌려짐"]), ("되돌림", "되돌리는 이", out["묶음"], False))
        self.assertEqual((recs[1]["묶음"], recs[1]["되돌려짐"]), (out["묶음"], True))

    def test_undo_skips_a_row_that_changed_again(self):
        data = self.store.data()
        a, b = self.some("마일스톤"), self.some("마일스톤", 1)
        first = self.store.apply([{"일": "고침", "번호": a, "칸": {"기준": "첫째"}}, {"일": "고침", "번호": b, "칸": {"기준": "첫째"}}], "시험")
        self.store.apply([{"일": "고침", "번호": a, "칸": {"기준": "둘째"}}], "시험")
        back = self.store.undo(first["묶음"], "시험")
        idx = model.index(self.store.data())
        self.assertEqual(back["건너뜀"], [f"'{model.name_of('마일스톤', idx[a][1])}'({a}): 그 뒤에 다시 바뀐 칸은 그대로 뒀다 — 기준"])      # 무엇을 왜 못 되돌렸는지 말한다
        self.assertEqual(idx[a][1]["기준"], "둘째")                                    # 그 뒤에 또 바뀐 줄은 건드리지 않는다
        self.assertEqual(idx[b][1], model.index(data)[b][1])

    def test_undo_is_refused_when_nothing_is_left_to_undo(self):
        out = self.store.apply([{"일": "고침", "번호": self.some("마일스톤"), "칸": {"기준": "되돌릴 글"}}], "시험")
        self.store.undo(out["묶음"], "시험")
        with self.assertRaisesRegex(Wrong, "되돌릴 것이 없다"):
            self.store.undo(out["묶음"], "시험")
        with self.assertRaisesRegex(Wrong, "기록에 없다"):
            self.store.undo("b-없는-묶음", "시험")
        with self.assertRaisesRegex(Wrong, "되돌릴 것이 없다"):                         # 처음 읽은 기록에는 되돌릴 줄이 없다
            self.store.undo(self.store.log()[0]["묶음"], "시험")

    def test_undo_of_an_undo_brings_the_change_back(self):
        no = self.some("마일스톤")
        out = self.store.apply([{"일": "고침", "번호": no, "칸": {"기준": "다시 살릴 글"}}], "시험")
        changed_data = self.store.data()
        back = self.store.undo(out["묶음"], "시험")
        self.assertEqual([r["되돌려짐"] for r in self.store.changes()[:2]], [False, True])
        self.store.undo(back["묶음"], "시험")
        self.assertEqual(self.store.data(), changed_data)
        self.assertEqual([r["되돌려짐"] for r in self.store.changes()[:3]], [False, True, False])      # 되돌린 것을 되돌렸으니 처음 것은 살아 있다

    def test_undo_of_two_deleted_rows_keeps_their_order(self):
        ids = [row["번호"] for row in self.store.data()["작업"]]
        out = self.store.apply([{"일": "지움", "번호": ids[1]}, {"일": "지움", "번호": ids[2]}], "시험")
        self.store.undo(out["묶음"], "시험")
        self.assertEqual([row["번호"] for row in self.store.data()["작업"]], ids)


class Whole(PlanCase):
    """계획 사진을 불러오거나 파일을 받아 통째로 바꾸는 길"""

    def test_a_plan_that_differs_only_in_order_is_still_written(self):
        data = json.loads(json.dumps(self.store.data()))
        data["작업"].reverse()
        seq = self.store.last_seq()
        dry = self.store.apply([{"일": "통째", "자료": data}], "시험", dry=True)
        self.assertEqual((dry["바뀐 것"], "그대로 씀" in dry), ([], False))
        self.assert_untouched()
        out = self.store.apply([{"일": "통째", "자료": data}], "시험")
        self.assertEqual((out["바뀐 것"], out["그대로 씀"]), ([], True))
        self.assertEqual([r["번호"] for r in st.Store(self.plan, self.data_dir).data()["작업"]], [r["번호"] for r in data["작업"]])      # 다시 읽어도 그 차례다
        self.assertEqual(self.store.last_seq(), seq)                       # 기록할 것은 없고, 파일을 직접 고친 것으로도 보지 않는다
        self.assertNotIn("그대로 씀", self.store.apply([{"일": "통째", "자료": data}], "시험"))


class FileEdits(PlanCase):
    """파일을 직접 고친 것(손으로, 또는 코딩 에이전트가)은 다음에 읽을 때 알아채 기록하고, 되돌릴 수 있다."""

    def hand_edit(self, text):
        """사본 파일의 첫 마일스톤 '기준' 칸을 손으로 고친 것처럼 바꿔 쓴다 → (그 줄 번호, 쓴 bytes)"""
        obj = json.loads(self.plan.read_text(encoding="utf-8-sig"))
        if not obj["마일스톤"]:
            self.skipTest("계획에 마일스톤이 없다")
        obj["마일스톤"][0]["기준"] = text
        raw = jsonfmt.dumps(obj).encode("utf-8")
        self.plan.write_bytes(raw)
        return obj["마일스톤"][0]["번호"], raw

    def test_direct_edit_is_noticed_logged_and_can_be_undone(self):
        before = self.store.data()
        no, raw = self.hand_edit("손으로 고친 기준")
        after = self.store.data()
        self.assertEqual(changed(before, after), {no})
        self.assertEqual(model.index(after)[no][1]["기준"], "손으로 고친 기준")
        self.assertEqual(self.plan.read_bytes(), raw)                                 # 알아채는 것만으로는 파일을 다시 쓰지 않는다
        recs = self.store.changes()
        self.assertEqual(len(recs), 1)
        self.assertEqual((recs[0]["누가"], recs[0]["어디서"], recs[0]["까닭"]), ("파일을 직접 고침", "파일", ""))
        self.assertEqual([(c["무엇"], c["번호"], c["칸"], c["뒤"]) for c in recs[0]["바뀐 것"]], [("고침", no, "기준", "손으로 고친 기준")])
        self.store.undo(recs[0]["묶음"], "되돌리는 이")
        self.assertEqual(self.store.data(), before)
        on_disk = json.loads(self.plan.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["마일스톤"][0].get("기준"), model.index(before)[no][1].get("기준"))

    def test_reformatting_the_file_is_not_a_change(self):
        self.store.data()
        seq = self.store.last_seq()
        raw = json.dumps(json.loads(self.original.decode("utf-8-sig")), ensure_ascii=False, indent=4).encode("utf-8")
        self.plan.write_bytes(raw)
        self.store.data()
        self.assertEqual((self.store.last_seq(), self.store.changes(), self.store.problem), (seq, [], ""))
        self.assertEqual(self.plan.read_bytes(), raw)

    def test_another_store_on_the_same_folder_notices_it_too(self):
        self.store.data()
        no, _raw = self.hand_edit("다른 프로그램이 먼저 읽은 기준")
        other = st.Store(self.plan, self.data_dir)                                    # 화면과 MCP 서버처럼 따로 뜬 프로그램
        self.assertEqual(model.index(other.data())[no][1]["기준"], "다른 프로그램이 먼저 읽은 기준")
        self.assertEqual(other.changes()[0]["누가"], "파일을 직접 고침")
        self.assertEqual(len(self.store.changes()), 1)                                # 먼저 읽은 쪽이 한 번만 적는다


class BrokenFile(PlanCase):
    """파일이 틀렸으면 까닭을 알리고, 고치기를 거절하고, 그 파일을 덮어쓰지 않는다. 바로잡으면 다시 된다."""

    def test_broken_file_is_reported_refused_and_left_alone(self):
        good = self.store.data()
        op = [{"일": "고침", "번호": self.some("마일스톤"), "칸": {"기준": "틀린 파일 위에 쓰면 안 된다"}}]
        seq = self.store.last_seq()
        self.plan.write_bytes(BROKEN)
        self.assertEqual(self.store.data(), good)                                     # 마지막으로 맞았던 자료를 보여 준다
        self.assertIn("JSON 문법이 틀렸다", self.store.problem)
        for dry in (False, True):
            with self.assertRaisesRegex(Wrong, "자료 파일이 틀려 있어 고칠 수 없다"):
                self.store.apply(op, "시험", dry=dry)
        with self.assertRaisesRegex(Wrong, "자료 파일이 틀려 있어 만들 수 없다"):
            self.store.rebuild()
        self.assertEqual(self.plan.read_bytes(), BROKEN)
        self.assertEqual(self.store.last_seq(), seq)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), sorted(["data", self.plan.name]))      # 쓰다 만 파일도 없다
        self.plan.write_bytes(self.original)                                          # 파일을 바로잡으면
        self.assertEqual(self.store.data(), good)
        self.assertEqual(self.store.problem, "")
        self.assertTrue(self.store.apply(op, "시험")["묶음"])

    def test_valid_json_that_fails_the_check_is_treated_the_same(self):
        good = self.store.data()
        obj = json.loads(self.original.decode("utf-8-sig"))
        if not obj["갖출 것"]:
            self.skipTest("계획에 갖출 것이 없다")
        obj["갖출 것"][0]["상태"] = "아무 말"
        raw = jsonfmt.dumps(obj).encode("utf-8")
        self.plan.write_bytes(raw)
        self.assertEqual(self.store.data(), good)
        self.assertTrue(self.store.problem)
        with self.assertRaisesRegex(Wrong, "자료 파일이 틀려 있어"):
            self.store.apply([{"일": "더함", "종류": "더한 것", "칸": {"이름": "쓰면 안 되는 메모"}}], "시험")
        self.assertEqual(self.plan.read_bytes(), raw)

    def test_other_wrong_shapes_are_reported_not_raised(self):
        good = self.store.data()
        for name, raw in (("빈 파일", b""), ("맨 위가 목록", b"[1, 2]"), ("UTF-8 이 아님", '{"문서": "가"}'.encode("cp949")), ("맨 위 묶음이 빠짐", b"{}")):
            with self.subTest(name):
                self.plan.write_bytes(raw)
                self.assertEqual(self.store.data(), good)
                self.assertTrue(self.store.problem)
                self.assertEqual(self.plan.read_bytes(), raw)

    def test_wrong_shapes_are_named_by_row_and_field(self):
        good = json.loads(self.plan.read_text(encoding="utf-8"))
        who = next(iter(good["담당"]))
        for change, said in (
                (lambda d: d["작업"][0].update({"필요": "장비-1"}), "작업 1번째: '필요'는 번호의 목록([ ])이어야 한다"),
                (lambda d: d["정할 것"][1].update({"딸린 것": True}), "정할 것 2번째: '딸린 것'는 번호의 목록([ ])이어야 한다"),
                (lambda d: d["이을 것"]["선"][0].update({"필요": {"장비-1": 1}}), "이을 것의 선 1번째: '필요'는 번호의 목록([ ])이어야 한다"),
                (lambda d: d["마일스톤"][2].update({"번호": 3}), "마일스톤 3번째: '번호'는 글이어야 한다"),
                (lambda d: d["담당"][who].update({"역할": ["해석"]}), f"담당 '{who}': '역할'은 글이어야 한다")):
            with self.subTest(said):
                bad = json.loads(json.dumps(good))
                change(bad)
                with self.assertRaises(Wrong) as e:
                    model.shape_check(bad)
                self.assertIn(said, str(e.exception))
        model.shape_check(good)

    def test_new_store_does_not_start_from_a_broken_file(self):
        self.plan.write_bytes(BROKEN)
        with self.assertRaisesRegex(Wrong, "JSON 문법이 틀렸다"):
            self.store.data()
        with self.assertRaises(Wrong):
            self.store.apply([{"일": "더함", "종류": "더한 것", "칸": {"이름": "쓰면 안 되는 메모"}}], "시험")
        self.assertEqual(self.plan.read_bytes(), BROKEN)
        self.assertFalse(self.store.shadow_path.exists() or self.store.log_path.exists())

    def test_missing_file_is_a_readable_error(self):
        self.plan.unlink()
        with self.assertRaisesRegex(Wrong, "계획 자료 파일을 읽지 못했다"):
            self.store.data()
        self.assertFalse(self.plan.exists())


class Rebuild(PlanCase):
    def test_rebuild_writes_only_inside_the_temp_folder(self):
        mod = st.prep()
        if mod is None:
            self.skipTest("준비 현황판 생성기가 없다")
        board, asks = self.store.outputs()
        self.assertTrue(inside(board, self.data_dir) and inside(asks, self.data_dir))       # 사본으로 돌 때는 작업판 폴더 안에 만든다
        self.assertTrue(self.store.stale())
        spare = self.tmp / "생성기 기본 자리"                                          # 생성기의 기본 자리도 임시 폴더로 돌려 둔다
        with mock.patch.object(mod, "OUT", spare / "현황판.html"), mock.patch.object(mod, "ASKS", spare / "요청서"):
            out = self.store.rebuild()
        self.assertEqual((out["현황판"], out["요청서 폴더"]), (str(board), str(asks)))
        self.assertTrue(board.is_file() and board.stat().st_size > 0)
        self.assertEqual(out["요청서"], len(list(asks.glob("*.md"))))
        self.assertFalse(spare.exists())
        self.assertFalse(self.store.stale())
        one = pathlib.Path(out["설치 없이 여는 판"])
        self.assertTrue(inside(one, self.data_dir))
        os.utime(one, (one.stat().st_atime, self.plan.stat().st_mtime - 60))                # HTML 만 오래됐어도 '다시 만들기'를 권한다
        self.assertTrue(self.store.stale())
        self.assert_untouched()                                                       # 계획 자료는 바꾸지 않는다

    def test_the_board_is_made_even_when_the_single_file_cannot_be(self):
        if st.prep() is None:
            self.skipTest("준비 현황판 생성기가 없다")
        with mock.patch("planboard.onefile.write", side_effect=Wrong("다른 프로그램에서 열려 있다")):
            out = self.store.rebuild()
        self.assertTrue(pathlib.Path(out["현황판"]).is_file())
        self.assertEqual((out.get("설치 없이 여는 판"), out["설치 없이 여는 판을 못 만든 까닭"]), (None, "다른 프로그램에서 열려 있다"))
        self.assertTrue(self.store.stale())

    def test_two_rebuilds_at_once_both_finish(self):
        if st.prep() is None:
            self.skipTest("준비 현황판 생성기가 없다")
        said = []

        def work():
            try:
                said.append(self.store.rebuild()["설치 없이 여는 판"])
            except Exception as e:  # noqa — 무엇이 나왔는지 그대로 본다
                said.append(e)
        jobs = [threading.Thread(target=work) for _ in range(3)]
        [t.start() for t in jobs]
        [t.join() for t in jobs]
        self.assertEqual(len(set(map(str, said))), 1, said)
        self.assertEqual(list(self.data_dir.rglob("*.쓰는중")), [])


class Unreadable(PlanCase):
    """읽을 수 없는 값은 조용히 지나가지 않는다(2026-12-23 에 고친 것)."""

    def test_a_plan_with_nan_is_refused_and_the_last_good_one_stays(self):
        before = self.store.data()
        for word in ("NaN", "Infinity", "1e999"):
            with self.subTest(word):
                self.plan.write_bytes(self.original.replace('"번호": "'.encode(), f'"내 칸": {word}, "번호": "'.encode(), 1))
                self.assertEqual(self.store.data(), before)
                self.assertIn("NaN", self.store.problem)
        self.plan.write_bytes(self.original)
        self.assertEqual((self.store.data(), self.store.problem, self.store.changes()), (before, "", []))
        for value in (float("nan"), float("inf")):                                    # 화면·에이전트가 보낸 일에 들어 있어도
            with self.subTest(value=value), self.assertRaisesRegex(Wrong, "NaN"):
                self.store.apply([{"일": "고침", "번호": self.some("작업"), "칸": {"새 칸": value}}], "시험")
        self.assert_untouched()

    def test_an_old_record_with_nan_is_still_readable(self):
        no = self.some("작업")
        self.store.apply([{"일": "고침", "번호": no, "칸": {"메모": "고친 메모"}}], "시험")
        text = self.store.log_path.read_text(encoding="utf-8").replace('"고친 메모"', "NaN")
        self.store.log_path.write_text(text, encoding="utf-8")
        json.dumps(st.Store(self.plan, self.data_dir).changes(), allow_nan=False)

    def test_since_must_be_a_number_or_a_day(self):
        no = self.some("작업")
        self.store.apply([{"일": "고침", "번호": no, "칸": {"메모": "고친 메모"}}], "시험")
        for since, many in ((0, 1), ("0", 1), (f" {self.store.last_seq()} ", 0), ("2000-01-01", 1), ("2000-01-01 09:00", 1), ("2000-01-01T09:00:00+09:00", 1), ("9999-01-01", 0), ("", 1), (None, 1)):
            with self.subTest(since=since):
                self.assertEqual(len(self.store.changes(since=since)), many)
        for since in ("2026.12.22", "2026/12/22", "어제", "yesterday", "-1", "2026-12"):
            with self.subTest(since=since), self.assertRaisesRegex(Wrong, "언제부터인지 읽지 못했다"):
                self.store.changes(since=since)

    def test_a_folder_that_cannot_be_written_is_named(self):
        with mock.patch.object(st.os, "open", side_effect=PermissionError), self.assertRaisesRegex(Wrong, "작업판 폴더에 쓸 수 없다: .*폴더의 쓰기 권한"):
            with st.Lock(self.data_dir / "잠금", wait=5):
                pass


class UndoKeepsOrder(PlanCase):
    """한 묶음에서 줄 여럿을 지웠다가 되돌려도 차례까지 그대로다(2026-12-22 에 고친 것)."""

    def test_rows_deleted_far_apart_come_back_in_place(self):
        before = self.store.data()
        ids = [row["번호"] for row in before["갖출 것"]]
        if len(ids) < 5:
            self.skipTest("계획에 갖출 것이 5개보다 적다")
        out = self.store.apply([{"일": "지움", "번호": no} for no in (ids[-1], ids[0], ids[2])], "시험")      # 지운 차례와 자리가 다르다
        self.assertEqual(len(self.store.data()["갖출 것"]), len(ids) - 3)
        back = self.store.undo(out["묶음"], "시험")
        self.assertEqual(back["건너뜀"], [])
        self.assertEqual([row["번호"] for row in self.store.data()["갖출 것"]], ids)
        self.assertEqual(self.store.data(), before)

    def test_box_deleted_with_its_lines_comes_back_the_same(self):
        before = self.store.data()
        lines = before["이을 것"]["선"]
        box = next((c["번호"] for c in before["이을 것"]["칸"] if sum(c["번호"] in (r.get("앞"), r.get("뒤")) for r in lines) >= 2), None)
        if box is None:
            self.skipTest("선이 둘 넘게 닿은 상자가 없다")
        with self.assertRaisesRegex(Wrong, "함께"):
            self.store.apply([{"일": "지움", "번호": box}], "시험")
        out = self.store.apply([{"일": "지움", "번호": box, "함께": True}], "시험")
        self.assertNotIn(box, model.index(self.store.data()))
        self.store.undo(out["묶음"], "시험")
        self.assertEqual([r["번호"] for r in self.store.data()["이을 것"]["선"]], [r["번호"] for r in lines])
        self.assertEqual(self.store.data(), before)

    def test_undone_first_link_and_first_note_leave_no_empty_list(self):
        a, b = self.some("갖출 것"), self.some("갖출 것", 1)
        first = json.loads(self.original.decode("utf-8-sig"))
        for op, key in (({"일": "이음", "앞": a, "뒤": b, "뜻": "대신 쓸 수 있음"}, "이음"), ({"일": "더함", "종류": "더한 것", "칸": {"이름": "되돌릴 메모"}}, "더한 것")):
            with self.subTest(key=key):
                if key in first:
                    self.skipTest(f"계획에 이미 '{key}' 목록이 있다")
                out = self.store.apply([op], "시험")
                self.assertEqual(len(json.loads(self.plan.read_text(encoding="utf-8"))[key]), 1)
                self.store.undo(out["묶음"], "시험")
                on_disk = json.loads(self.plan.read_text(encoding="utf-8"))
                self.assertNotIn(key, on_disk)                                           # 빈 목록을 남기지 않는다
                self.assertEqual(no_week_ids(on_disk), no_week_ids(first))


class OddNumbers(PlanCase):
    """숫자가 아닌 숫자·아주 큰 수는 받지 않고, 파일에 손으로 적혀 있어도 화면이 멈추지 않는다(2026-12-23 에 고친 것)."""

    def test_only_countable_numbers_are_kept(self):
        no = self.some("갖출 것")
        for value in ("nan", "inf", "-Infinity", float("nan"), 1e300, 1e9, "여섯", True, [1]):
            with self.subTest(value=str(value)), self.assertRaisesRegex(Wrong, "숫자로 적는다|너무 크다"):
                self.store.apply([{"일": "고침", "번호": no, "칸": {"걸리는 주": value}}], "시험")
        self.assert_untouched()

    def test_a_huge_lead_time_in_the_file_does_not_stop_the_board(self):
        data = json.loads(self.plan.read_text(encoding="utf-8"))
        data["갖출 것"][0].update({"필요한 날": "2027-01-04", "걸리는 주": 99999999, "상태": "시작 전"})
        self.plan.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        state = server.Ctx(self.store).state()
        self.assertEqual(state["문제"], "")
        self.assertIn(data["갖출 것"][0]["번호"], state["깃발"])

    def test_a_blank_number_in_this_fortnight_gets_a_new_one(self):
        data = json.loads(self.plan.read_text(encoding="utf-8"))
        data["이번 2주"][0]["번호"] = ""
        st.adopt_ids(None, data)
        self.assertTrue(all(row["번호"].startswith("주-") for row in data["이번 2주"]))
        self.assertEqual(len({row["번호"] for row in data["이번 2주"]}), len(data["이번 2주"]))


if __name__ == "__main__":
    unittest.main()
