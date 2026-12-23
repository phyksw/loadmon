# -*- coding: utf-8 -*-
"""설치 없이 여는 한 파일 판(onefile.py · web/local.js)과 더블클릭 실행 파일(AX_계획작업판_실행.bat).

· 만든 HTML: 밖을 부르지 않는다(인터넷 막는 규칙이 든 스크립트와 꼭 맞는다) · 든 자료가 지금 계획과 같다 · 임시 폴더에만 쓴다.
· 브라우저 쪽 셈(local.js): 같은 일을 시키면 파이썬 쪽과 답이 글자까지 같다(onefile_pair.py). node 가 없으면 건너뛴다.
· 이 판에만 있는 일: 내려받기 · 불러오기 · 처음으로/지우기 전으로 · 새 계획이 든 파일을 열었을 때 · 저장 자리가 찼을 때 · 휴지통."""
import base64
import contextlib
import hashlib
import io
import json
import random
import re
import unittest
from unittest import mock

from planboard import __main__ as cli
from planboard import archive, model, onefile, paths
from planboard import store as st
from planboard.model import Wrong

from . import onefile_pair
from .support import ROOT, PlanCase

SEED = re.compile(r'<script type="application/json" id="planboard-seed">(.*?)</script>', re.S)
BAT = ROOT / "AX_계획작업판_실행.bat"


def fixed(n):
    return {"일": "고침", "번호": n, "칸": {"메모": "고친 메모"}}


class Page(PlanCase):
    def setUp(self):
        super().setUp()
        cards = mock.patch.object(archive, "seed_cards", return_value=[{"이름": "a-card", "제목": "시험 </script> 카드", "종류": "도구", "상태": "구상", "실제": "없음"}])
        cards.start()
        self.addCleanup(cards.stop)

    def test_page_carries_everything_and_can_reach_nothing_outside(self):
        text = onefile.page(onefile.seed(self.store))
        rule = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', text).group(1)
        self.assertIn("default-src 'none'", rule)
        self.assertIn("connect-src 'none'", rule)
        scripts = re.findall(r"<script>(.*?)</script>", text, re.S)
        self.assertEqual(len(scripts), len(onefile.SCRIPTS))
        for body in scripts:                                         # 규칙에 적힌 지문 = 든 스크립트. 하나라도 다르면 브라우저가 돌리지 않는다
            self.assertIn("'sha256-" + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode() + "'", rule)
        self.assertEqual(rule.count("sha256-"), len(scripts))
        self.assertEqual(re.findall(r"<(?:script|link|img|iframe)[^>]+(?:src|href)=[\"'](?!data:)[^\"']*", text), [])
        self.assertNotIn("\r", text)

    def test_seed_is_the_plan_and_the_last_version_of_each_card(self):
        seed = json.loads(SEED.search(onefile.page(onefile.seed(self.store))).group(1))
        self.assertEqual(seed["계획"], json.loads(json.dumps(self.store.data())))
        self.assertEqual([(c["이름"], c["제목"]) for c in seed["카드"]], [("a-card", "시험 </script> 카드")])      # '<' 는 가려 적으므로 HTML 이 끊기지 않는다
        self.assertEqual(seed["만든 날"], "2026-12-22")
        self.assertEqual(set(seed["표"]["틀"]), set(model.KINDS))
        self.assertNotIn("기록", seed)

    def test_another_plan_never_overwrites_the_real_page(self):
        real = paths.ROOT / onefile.NAME
        before = real.stat().st_mtime_ns if real.exists() else None
        out = onefile.write(self.store)
        self.assertEqual(out, self.store.dir / "만든 것" / onefile.NAME)
        self.assertEqual(real.stat().st_mtime_ns if real.exists() else None, before)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["onefile", "--out", str(self.tmp / "여기.html")]), 0)
            self.assertEqual(cli.main(["onefile", "--out", str(self.tmp)]), 0)                          # 폴더만 주면 그 안에
        for name in ("여기.html", onefile.NAME):
            self.assertTrue((self.tmp / name).read_text(encoding="utf-8").startswith("<!DOCTYPE html>"))
        self.assert_untouched()

    def test_cards_carry_no_folder_of_this_pc_and_torn_cards_are_left_out(self):
        box = archive.Cards(self.store)
        one, two = "D:" + "/일/깊은 곳/도구", "C:" + "\\일\\누구\\도구2"                      # 드라이브 이름을 떼어 적는다(가린 사본 검사가 진짜 폴더로 보지 않게)
        for name, where in (("a-tool", one), ("b-tool", f"여기: {two} (또는 github.com/x/y)"), ("torn-tool", "")):
            box.save({"이름": name, "제목": name, "종류": "도구", "상태": "구상", "실제": "없음", "있는 곳": where}, "시험")
        (box.dir / "torn-tool" / "0.1.0.json").write_text('{"이름": "torn', encoding="utf-8")
        self.assertEqual({c["이름"]: c["있는 곳"] for c in onefile.seed(self.store)["카드"]}, {"a-card": "", "a-tool": "도구", "b-tool": "여기: 도구2 (또는 github.com/x/y)"})

    def test_broken_plan_and_unfit_sources_are_refused(self):
        self.store.data()
        self.plan.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(Wrong, "자료 파일이 틀려 있어"):
            onefile.seed(self.store)
        self.plan.write_bytes(self.original)
        folder = self.tmp / "web"
        folder.mkdir()
        for name in ("index.html", "app.css", *onefile.SCRIPTS):
            (folder / name).write_text((paths.WEB / name).read_text(encoding="utf-8"), encoding="utf-8")
        (folder / "app.js").write_text("const a = '</script>';", encoding="utf-8")
        with mock.patch.object(paths, "WEB", folder), self.assertRaisesRegex(Wrong, "담을 수 없다"):
            onefile.page({})


class Launcher(unittest.TestCase):
    def test_batch_file_is_written_the_way_cmd_needs(self):
        raw = BAT.read_bytes()
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))       # 줄바꿈이 CRLF 가 아니면 cmd 가 이름표(goto)를 놓친다
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertTrue(raw.split(b"chcp 65001", 1)[0].isascii())    # 글자판을 바꾸기 전에는 영문만
        text = raw.decode("utf-8")
        for name in (onefile.NAME, "planboard\\__main__.py", "run_module('planboard'", '" %*'):
            self.assertIn(name, text)


@unittest.skipUnless(onefile_pair.node(), "node 가 없어 브라우저 쪽 셈을 돌리지 못한다")
class Browser(PlanCase):
    def setUp(self):
        super().setUp()
        cards = mock.patch.object(archive, "seed_cards", return_value=archive.seed_cards()[:8])          # 카드 몇 장이면 된다(빨리 돌리려고)
        cards.start()
        self.addCleanup(cards.stop)

    def seed(self, **plan_changes):
        seed = json.loads(json.dumps(onefile.seed(self.store), ensure_ascii=False))
        for key, value in plan_changes.items():
            seed["계획"]["문서"][key] = value
            seed["해시"] = "다른것"
            seed["만든 날"] = "2026-12-30"
        return seed

    def js(self, steps, seed=None, saved=None, limit=None):
        out = onefile_pair.run_js({"자료": seed or self.seed(), "때": "2026-12-22T09:00:00", "일": steps, "저장": saved or {}, **({"한도": limit} if limit else {})})
        self.answers = out["답"]
        return out

    def ok(self, at):
        good, got = self.answers[at]
        self.assertTrue(good, got)
        return got

    def memo(self, at, no):
        """at 번째 답(/api/state)에 있는 줄의 메모"""
        return model.index(self.ok(at)["자료"])[no][1].get("메모")

    def test_both_sides_answer_the_same(self):
        for seed in (11, 12):
            with self.subTest(씨앗=seed):
                folder = self.tmp / f"짝{seed}"
                folder.mkdir()
                gaps, did = onefile_pair.compare(seed, 80, folder)
                self.assertGreater(did, 80)
                self.assertEqual(gaps, [])

    def test_work_is_kept_and_comes_back_after_download_and_load(self):
        no = self.some("갖출 것")
        first = self.js([["/api/apply", {"일": fixed(no)}], ["/api/note/add", {"글": "점심은 김밥"}], ["/api/snap/save", {"이름": "사진"}], ["/local/plan", {}], ["/local/all", {}]])
        self.assertTrue(all(good for good, _got in self.answers), self.answers)
        (plan_name, plan), (all_name, everything) = first["내려받음"]
        self.assertEqual((plan_name, all_name), ("준비_자료.json", "AX_계획작업판_내작업_20261222-090005.json"))
        self.store.apply([fixed(no)])
        self.assertEqual(plan, self.plan.read_text(encoding="utf-8"))                                    # 완전한 판이 쓰는 파일과 글자까지 같다
        self.js([["/api/state", None]], saved=first["저장"])                                              # 창을 닫았다가 다시 열기
        self.assertEqual([n["글"] for n in self.ok(0)["풀 것"]], ["점심은 김밥"])
        self.js([["/local/take", {"글": plan}], ["/api/state", None], ["/local/take", {"글": plan}]])             # 다른 PC: 계획만
        self.assertEqual(self.memo(1, no), "고친 메모")
        self.assertEqual(self.ok(2)["글"], ["불러온 계획이 지금 것과 같다"])
        load = ["/local/take", {"글": "\ufeff" + everything}]
        self.js([load, ["/api/state", None], ["/api/archive", None], ["/local/unreset", {}]])             # 다른 PC: 모두
        self.assertEqual((len(self.ok(1)["풀 것"]), self.ok(1)["한 파일"]["지우기 전"], [s["이름"] for s in self.ok(2)["사진"]]), (1, False, ["사진"]))
        self.assertEqual(self.answers[3], [False, "되살릴 것이 없다"])                                     # 하던 것이 없었으면 남긴 것도 없다
        self.js([["/api/note/add", {"글": "하던 것"}], load, ["/api/state", None], ["/local/unreset", {}], ["/api/state", None], ["/local/unreset", {}], ["/api/state", None]])
        self.assertEqual([[n["글"] for n in self.ok(i)["풀 것"]] for i in (2, 4, 6)], [["점심은 김밥"], ["하던 것"], ["점심은 김밥"]])      # 맞바꾸므로 어느 쪽도 사라지지 않는다

    def test_wrong_files_are_refused_and_change_nothing(self):
        broken = self.seed()["계획"]
        broken["갖출 것"][0]["상태"] = "엉뚱"
        bad = ["", "{", "[]", '{"a": 1}', "null", '{"작업판 묶음": 1}', '{"작업판 묶음": 1, "자료": {"계획": {}}}', json.dumps(broken, ensure_ascii=False)]
        out = self.js([["/api/state", None], *[["/local/take", {"글": text}] for text in bad], ["/api/state", None]])
        self.assertEqual([good for good, _got in out["답"]], [True, *[False] * len(bad), True])
        self.assertEqual(self.ok(0)["자료"], self.ok(-1)["자료"])
        self.assertEqual(self.ok(0)["순번"], self.ok(-1)["순번"])

    def test_reset_can_be_taken_back(self):
        no, state = self.some("작업"), ["/api/state", None]
        self.js([["/api/apply", {"일": fixed(no)}], ["/local/reset", {}], state, ["/local/unreset", {}], state, ["/local/unreset", {}]])
        self.assertNotEqual(self.memo(2, no), "고친 메모")
        self.assertEqual((self.memo(4, no), self.ok(4)["한 파일"]["지우기 전"]), ("고친 메모", False))
        self.assertEqual(self.answers[5], [False, "되살릴 것이 없다"])

    def test_a_second_reset_or_load_does_not_wipe_the_kept_work(self):
        no, state = self.some("작업"), ["/api/state", None]
        used = self.js([["/api/apply", {"일": fixed(no)}], ["/local/all", {}]])
        other = self.js([["/api/note/add", {"글": "다른 PC에서"}], ["/local/all", {}]])["내려받음"][0][1]
        self.js([["/local/reset", {}], ["/local/reset", {}], ["/local/take", {"글": other}], state, ["/local/unreset", {}], state], saved=used["저장"])
        self.assertEqual(self.ok(1)["글"], ["처음 상태로 돌렸다('지우기 전으로'를 누르면 되살아난다)"])
        self.assertEqual([n["글"] for n in self.ok(3)["풀 것"]], ["다른 PC에서"])
        self.assertEqual(self.memo(5, no), "고친 메모")                                                   # 그 사이에 한 일이 없으니 먼저 남긴 것이 그대로다
        self.js([["/local/reset", {}], ["/api/note/add", {"글": "지운 뒤에 한 일"}], ["/local/unreset", {}], state, ["/local/unreset", {}], state], saved=used["저장"])
        self.assertEqual((self.memo(3, no), self.ok(3)["풀 것"]), ("고친 메모", []))
        self.assertEqual([n["글"] for n in self.ok(5)["풀 것"]], ["지운 뒤에 한 일"])                     # 되살리는 동안 하던 것도 맞바꿔 남긴다

    def test_losing_the_kept_work_is_said_beforehand(self):
        no, state = self.some("작업"), ["/api/state", None]
        self.js([["/api/apply", {"일": fixed(no)}], ["/local/reset", {}], state, ["/local/all", {}], ["/api/note/add", {"글": "그 뒤에 한 일"}], state])
        self.assertEqual([self.ok(i)["한 파일"]["덮음"] for i in (2, 5)], [False, True])                    # 남겨 두는 자리는 하나다: 또 고친 뒤의 처음으로·불러오기는 앞의 것을 덮는다
        self.assertIn("'지우기 전 것'은 들어 있지 않다", self.ok(3)["글"][1])

    def test_only_the_plan_missing_is_damage_not_a_first_visit(self):
        saved = self.js([["/api/note/add", {"글": "남아야 할 글"}]])["저장"]
        torn = {k: v for k, v in saved.items() if k != "planboard.v1.계획"}
        out = self.js([["/api/state", None]], saved=torn)
        self.assertEqual((out["답"][0][0], out["저장"]), (False, torn))

    def test_the_kept_work_is_thrown_away_only_on_its_own_button(self):
        no, state = self.some("작업"), ["/api/state", None]
        self.js([["/api/apply", {"일": fixed(no)}], ["/local/reset", {}], ["/local/empty", {}], state, ["/local/forget", {}], state])
        self.assertEqual([self.ok(i)["한 파일"]["지우기 전"] for i in (3, 5)], [True, False])

    def test_since_and_numbers_that_cannot_be_read_are_said(self):
        no = self.some("작업")
        self.js([["/api/apply", {"일": fixed(no)}], ["/api/changes?since=2026.12.22", None], ["/api/changes?since=2026-12-22", None],
                 ["/local/take", {"글": self.plan.read_text(encoding="utf-8").replace('"번호": "', '"새 수": 1e999, "번호": "', 1)}]])
        self.assertFalse(self.answers[1][0])
        self.assertIn("언제부터인지 읽지 못했다", self.answers[1][1])
        self.assertEqual(len(self.ok(2)["묶음"]), 1)
        self.assertEqual(self.answers[3][0], False)
        self.assertIn("너무 큰 수", self.answers[3][1])

    def test_opening_a_file_with_a_newer_plan(self):
        no, title = self.some("작업"), "새로 만든 제목"
        clean = self.js([["/api/state", None]])["저장"]
        self.js([["/api/state", None]], seed=self.seed(제목=title), saved=clean)                          # 고친 적이 없으면 새 계획이 바로 보인다
        self.assertEqual((self.ok(0)["자료"]["문서"]["제목"], self.ok(0)["한 파일"]["새 계획"]), (title, False))
        used = self.js([["/api/apply", {"일": fixed(no)}]])["저장"]
        steps = [["/api/state", None], ["/local/adopt", {}], ["/api/state", None], ["/api/archive", None]]
        self.js(steps, seed=self.seed(제목=title), saved=used)                                            # 고친 것이 있으면 사람이 고른다
        self.assertTrue(self.ok(0)["한 파일"]["새 계획"])
        self.assertNotEqual(self.ok(0)["자료"]["문서"]["제목"], title)
        self.assertEqual((self.ok(2)["자료"]["문서"]["제목"], self.ok(2)["한 파일"]["새 계획"]), (title, False))
        self.assertEqual([s["이름"] for s in self.ok(3)["사진"]], ["새 계획으로 바꾸기 전"])
        self.js([["/local/stay", {}], ["/api/state", None]], seed=self.seed(제목=title), saved=used)
        self.assertEqual((self.ok(1)["한 파일"]["새 계획"], self.ok(1)["자료"]["문서"]["제목"] == title), (False, False))

    def test_full_storage_loses_nothing(self):
        no = self.some("갖출 것")
        saved = self.js([["/api/apply", {"일": fixed(no)}]])["저장"]
        limit = sum(len(k) + len(v) for k, v in saved.items()) + int(2.5 * len(saved["planboard.v1.계획"]))                 # 계획 사진 두 장까지 들어갈 자리
        steps = [["/api/apply", {"일": fixed(no)}], *[["/api/snap/save", {"이름": f"사진{i}"}] for i in range(4)], ["/api/state", None], ["/api/archive", None]]
        out = self.js(steps, limit=limit)
        goods = [good for good, _got in out["답"]]
        self.assertTrue(goods[0] and goods[1])
        self.assertIn(False, goods[2:5])
        full = next(got for good, got in out["답"][2:5] if not good)
        self.assertIn("저장 자리가 찼다", full)
        self.assertEqual(len(self.ok(6)["사진"]), sum(goods[1:5]))
        self.js([["/api/state", None], ["/api/archive", None]], saved=out["저장"])                        # 다시 열어도 그대로
        self.assertEqual(len(self.ok(1)["사진"]), sum(goods[1:5]))
        self.assertEqual(self.memo(0, no), "고친 메모")

    def test_no_room_to_keep_a_copy_when_starting_over(self):
        no = self.some("갖출 것")
        saved = self.js([["/api/apply", {"일": fixed(no)}]])["저장"]
        limit = sum(len(k) + len(v) for k, v in saved.items()) + 2000
        out = self.js([["/local/reset", {}], ["/api/state", None], ["/local/reset", {"남기지 않음": True}], ["/api/state", None]], saved=saved, limit=limit)
        self.assertEqual(out["답"][0][0], False)
        self.assertIn("남기지 않고 처음으로", out["답"][0][1])
        self.assertEqual((self.memo(1, no), self.ok(1)["한 파일"]["지우기 전"]), ("고친 메모", False))      # 못 했으면 고친 것이 그대로다
        self.assertNotEqual(self.memo(3, no), "고친 메모")
        self.assertFalse(self.ok(3)["한 파일"]["지우기 전"])

    def test_damaged_storage_is_left_alone_until_a_person_decides(self):
        no = self.some("갖출 것")
        saved = self.js([["/api/apply", {"일": fixed(no)}]])["저장"]
        for name, text in (("계획", '{"문서": 1}'), ("계획", '{"문서"'), ("기록", '[{"순번": 1, "바뀐 것": 3}]'), ("기록", '{"a": 1}'), ("풀 것", '{"줄": 5}'), ("카드", '{"a-card": ')):
            with self.subTest(자리=name, 글=text):
                torn = {**saved, "planboard.v1." + name: text}
                out = self.js([["/api/state", None]], saved=torn)
                self.assertEqual(out["답"][0][0], False)
                self.assertIn("저장해 둔 것이 깨져 있다", out["답"][0][1])
                self.assertEqual(out["저장"], torn)                    # 사람이 고르기 전에는 건드리지 않는다
                out = self.js([["/local/all", {}], ["/local/reset", {}], ["/api/state", None]], saved=torn)
                self.assertIn(json.dumps(text, ensure_ascii=False)[1:-1] if text.endswith((" ", '"')) else name, out["내려받음"][0][1])          # 읽지 못한 글도 그대로 받아 둔다
                self.assertNotEqual(self.memo(2, no), "고친 메모")
        lost = {k: v for k, v in saved.items() if not k.endswith("바탕")}                                    # 바탕(어느 파일에서 왔나)만 없어졌으면 고친 것을 버리지 않는다
        self.js([["/api/state", None]], saved=lost)
        self.assertEqual((self.memo(0, no), self.ok(0)["한 파일"]["새 계획"]), ("고친 메모", True))

    def test_a_bundle_that_would_not_open_is_refused(self):
        card = {"이름": "new-tool", "제목": "새 도구", "종류": "도구", "상태": "구상", "실제": "없음"}
        steps = [["/api/apply", {"일": fixed(self.some("갖출 것"))}], ["/api/note/add", {"글": "점심은 김밥"}], ["/api/snap/save", {"이름": "하나"}], ["/api/snap/save", {"이름": "둘"}],
                 ["/api/snap/remove", {"열쇠": {"$": [2, "열쇠"]}}], ["/api/card/save", {"카드": card}], ["/local/all", {}]]
        good = json.loads(self.js(steps)["내려받음"][0][1])
        self.assertTrue(all(ok for ok, _got in self.answers), self.answers)

        def spoil(*way, value):
            copy = json.loads(json.dumps(good))
            at = copy
            for key in way[:-1]:
                at = at[key if not callable(key) else key(at)]
            at[way[-1] if not callable(way[-1]) else way[-1](at)] = value
            return json.dumps(copy, ensure_ascii=False)

        first = lambda box: next(iter(box))
        bad = {"더 새로 나온 판": spoil("작업판 묶음", value=2), "기록": spoil("자료", "기록", 0, "바뀐 것", value=3), "순번": spoil("자료", "기록", 0, "순번", value="하나"), "풀 것": spoil("자료", "풀 것", "줄", value=7),
               "제안": spoil("자료", "제안", value={"보낸 것": [3]}), "카드": spoil("자료", "카드", "new-tool", first, "제목", value=""), "계획 사진": spoil("자료", "사진", first, "자료", value={"갖출 것": 1}),
               "휴지통": spoil("자료", "휴지통", first, "자료", value=None)}
        out = self.js([["/api/state", None], *[["/local/take", {"글": text}] for text in bad.values()], ["/api/state", None], ["/local/take", {"글": json.dumps(good)}], ["/api/archive", None]])
        for (name, _text), (ok, said) in zip(bad.items(), out["답"][1:]):
            with self.subTest(망가뜨린_곳=name):
                self.assertFalse(ok)
                self.assertIn(name, said)
        self.assertEqual(self.ok(0), self.ok(len(bad) + 1))
        self.assertIn("new-tool", [c["이름"] for c in self.ok(-1)["카드"]])
        self.assertEqual(([s["이름"] for s in self.ok(-1)["사진"]], [t["이름"] for t in self.ok(-1)["휴지통"]]), (["둘"], ["하나"]))

    def test_an_order_only_difference_is_taken_as_it_came(self):
        plan = json.loads(json.dumps(self.store.data()))
        plan["작업"].reverse()
        out = self.js([["/api/state", None], ["/local/take", {"글": json.dumps(plan, ensure_ascii=False)}], ["/api/state", None], ["/local/plan", {}]])
        self.assertIn("차례", self.ok(1)["글"][0])
        self.assertEqual([r["번호"] for r in self.ok(2)["자료"]["작업"]], [r["번호"] for r in plan["작업"]])
        self.assertEqual(self.ok(2)["순번"], self.ok(0)["순번"])
        self.assertEqual([r["번호"] for r in json.loads(out["내려받음"][0][1])["작업"]], [r["번호"] for r in plan["작업"]])

    def test_a_newer_file_brings_newer_cards_except_the_ones_edited_here(self):
        seed = self.seed()
        mine, other = seed["카드"][0]["이름"], seed["카드"][1]["이름"]
        used = self.js([["/api/archive", None], [f"/api/card?name={mine}", None], ["/api/card/save", {"카드": {**seed["카드"][0], "제목": "내가 고친 제목", "이은 줄": []}}]], seed=seed)["저장"]
        self.assertTrue(self.answers[2][0], self.answers[2])
        new = json.loads(json.dumps(seed))
        for c in new["카드"][:2]:
            c["제목"] = "새 파일의 제목"
        new["카드 해시"] = "다른것"
        self.js([[f"/api/card?name={mine}", None], [f"/api/card?name={other}", None], ["/api/state", None]], seed=new, saved=used)
        self.assertEqual((self.ok(0)["제목"], self.ok(1)["제목"], len(self.ok(1)["판 목록"])), ("내가 고친 제목", "새 파일의 제목", 1))
        self.assertFalse(self.ok(2)["한 파일"]["새 계획"])                                               # 카드만 달라졌으면 계획은 묻지 않는다

    def test_damaged_work_does_not_push_out_the_kept_one(self):
        no, state = self.some("작업"), ["/api/state", None]
        saved = self.js([["/api/apply", {"일": fixed(no)}], ["/local/reset", {}], ["/api/note/add", {"글": "그 뒤에 한 일"}]])["저장"]
        torn = {**saved, "planboard.v1.계획": '{"문서"'}
        self.js([state, ["/local/look", None], ["/local/unreset", {}], state], saved=torn)
        self.assertEqual((self.answers[0][0], self.ok(1)["지우기 전"], self.memo(3, no)), (False, True, "고친 메모"))
        self.js([state, ["/local/reset", {}], ["/local/unreset", {}], state], saved=torn)                  # 깨진 것을 지우고 처음으로 돌아가도 먼저 남긴 것은 그대로
        self.assertEqual(self.memo(3, no), "고친 메모")

    def test_both_checks_refuse_the_same_broken_plans(self):
        good, rng, plans = self.store.data(), random.Random(7), []
        odd = [None, 3, "", "글", [], {}, [1], {"a": 1}, True, "2027-13-01", "없는-9", -1]
        for _ in range(400):
            plan = json.loads(json.dumps(good))
            for _ in range(rng.randint(1, 2)):
                at = plan
                while True:
                    key = rng.choice(list(at) if isinstance(at, dict) else range(len(at)))
                    if isinstance(at[key], (dict, list)) and at[key] and rng.random() < .8:
                        at = at[key]
                        continue
                    if rng.random() < .25:
                        del at[key]
                    else:
                        at[key] = rng.choice(odd)
                    break
                if not plan:
                    break
            plans.append(plan)

        def said(plan):
            try:
                st.check(plan)
                return ""
            except Wrong as e:
                return str(e)
            except Exception as e:                                       # noqa — 저장소가 '꼴이 틀렸다'로 바꿔 거절하는 것(브라우저 쪽 말은 다르다)
                return "!!" + type(e).__name__
        theirs = onefile_pair.run_js({"자료": self.seed(), "때": "2026-12-22T09:00:00", "일": [], "검사": plans})["검사"]
        mine = [said(plan) for plan in plans]
        self.assertGreater(sum(map(bool, mine)), 100)
        inner = lambda x: x.startswith("!!") or any(w in x for w in onefile_pair.INNER)
        gaps = [(a, b) for a, b in zip(mine, theirs) if a != b and not (a and b and (inner(a) or inner(b)))]       # 거절하는 것과 그 까닭이 같다. 꼴이 틀린 것은 거절하기만 하면 된다
        self.assertEqual(gaps, [])

    def test_trash_gives_back_or_empties(self):
        card = {"이름": "new-tool", "제목": "새 도구", "종류": "도구", "상태": "구상", "실제": "없음"}
        self.js([["/api/card/save", {"카드": card}], ["/api/card/save", {"카드": {**card, "제목": "고친 도구"}}], ["/api/card/remove", {"이름": "new-tool"}], ["/api/archive", None],
                 ["/local/revive", {"열쇠": "20261222-090003_new-tool"}], ["/api/card?name=new-tool", None], ["/api/card/remove", {"이름": "new-tool"}], ["/local/empty", {}], ["/api/archive", None]])
        self.assertEqual([(t["무엇"], t["열쇠"]) for t in self.ok(3)["휴지통"]], [("카드", "20261222-090003_new-tool")])
        self.assertEqual((self.ok(5)["제목"], len(self.ok(5)["판 목록"])), ("고친 도구", 2))
        self.assertEqual(self.ok(8)["휴지통"], [])
        self.assertNotIn("new-tool", [c["이름"] for c in self.ok(8)["카드"]])

    def test_things_only_the_full_version_does_are_said_plainly(self):
        self.js([["/api/rebuild", {}], ["/api/none", None], ["/api/handoff", None]])
        self.assertEqual(self.answers[0], [False, "설치 없이 여는 판에서는 현황판을 만들지 않는다"])
        self.assertEqual(self.answers[1], [False, "그런 주소가 없다"])
        self.assertIn("설치 없이 여는 판", self.ok(2)["글"])
        self.assertNotIn("plan_suggest", self.ok(2)["글"])


if __name__ == "__main__":
    unittest.main()
