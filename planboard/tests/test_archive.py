# -*- coding: utf-8 -*-
"""아카이브(archive.py): 처음 넣어 두는 카드의 꼴, 카드의 판, 계획에 없는 줄에 이은 카드 거절, 내보내기는 작업판 폴더 안에만,
계획 사진 저장 → 견주기 → 불러오기."""
import datetime
import json
import pathlib
import threading
import unittest
from unittest import mock

from planboard import archive, model
from planboard import store as st
from planboard.model import Wrong

from .support import REAL_PLAN, PlanCase, inside

CARD = {"이름": "test-reader", "제목": "시험용 읽는 agent", "종류": "agent", "상태": "구상", "실제": "없음", "설명": "첫 판 설명", "갈래": ["가상설계"]}
TOOL = {"이름": "test-tool", "제목": "시험용 도구", "종류": "도구", "상태": "만드는 중", "실제": "자리만 있음", "설명": "시험용 도구 설명"}


class SeedCards(PlanCase):
    def test_seed_cards_are_well_formed(self):
        cards = archive.seed_cards()
        names = [card.get("이름") for card in cards]
        self.assertGreaterEqual(len(cards), len(archive.SEED))
        self.assertEqual(len(set(names)), len(names))                               # 이름이 겹치지 않는다
        real = model.index(json.loads(REAL_PLAN.read_text(encoding="utf-8-sig")))    # 진짜 계획은 읽기만 한다
        for card in cards:
            with self.subTest(card.get("이름")):
                tidy = archive.tidy(card)
                self.assertEqual([n for n in tidy["쓰는 것"] if n not in names or n == tidy["이름"]], [])      # 쓰는 것은 다른 카드의 이름
                self.assertEqual([n for n in tidy["이은 줄"] if n not in real], [])                           # 이은 줄은 진짜 계획에 있는 줄

    def test_seed_runs_once_and_does_not_revive_a_removed_card(self):
        cards = archive.Cards(self.store)
        want = sorted(card["이름"] for card in archive.seed_cards())
        self.assertEqual(cards.seed(), len(want))
        self.assertEqual(sorted(card["이름"] for card in cards.list()), want)
        self.assertEqual({card["판"] for card in cards.list()}, {"0.1.0"})
        self.assertEqual(cards.seed(), 0)                                           # 두 번째에는 더 넣지 않는다
        cards.remove(want[0])
        self.assertEqual(cards.seed(), 0)                                           # 사람이 지운 카드를 다시 살리지 않는다
        self.assertEqual(sorted(card["이름"] for card in cards.list()), want[1:])
        self.assert_untouched()

    def test_two_boards_starting_at_once_put_each_card_once(self):
        few = archive.seed_cards()[:6]
        with mock.patch.object(archive, "seed_cards", side_effect=lambda: [dict(c) for c in few]):
            boxes, put = [archive.Cards(st.Store(self.plan, self.data_dir)) for _ in range(3)], []
            many = [threading.Thread(target=lambda b=b: put.append(b.seed())) for b in boxes]
            for t in many:
                t.start()
            for t in many:
                t.join(60)
        self.assertEqual(sorted(put), [0, 0, len(few)])
        self.assertEqual({len(c["판 목록"]) for c in (boxes[0].get(x["이름"]) for x in few)}, {1})

    def test_a_card_made_by_a_person_is_not_covered_by_the_seed(self):
        cards, seed = archive.Cards(self.store), archive.seed_cards()[0]
        cards.save({**CARD, "이름": seed["이름"], "제목": "사람이 먼저 만든 카드"}, "시험")
        cards.seed()
        self.assertEqual(cards.get(seed["이름"])["제목"], "사람이 먼저 만든 카드")
        cards.remove(seed["이름"])
        self.assertEqual(cards.seed(), 0)                                           # 지운 뒤에도 처음 카드가 대신 들어오지 않는다


class Cards(PlanCase):
    def setUp(self):
        super().setUp()
        self.cards = archive.Cards(self.store)

    def test_saving_twice_makes_two_versions_and_keeps_the_old_one(self):
        first = self.cards.save(dict(CARD), "시험하는 이", "첫 판")
        second = self.cards.save(dict(CARD, 설명="둘째 판 설명"), "시험하는 이", "둘째 판")
        self.assertEqual((first["판"], second["판"], second["판 목록"]), ("0.1.0", "0.1.1", ["0.1.0", "0.1.1"]))
        self.assertEqual(self.cards.get("test-reader")["설명"], "둘째 판 설명")
        old = self.cards.get("test-reader", "0.1.0")                                 # 예전 판도 그대로 읽힌다
        self.assertEqual((old["설명"], old["판 메모"], old["저장한 이"]), ("첫 판 설명", "첫 판", "시험하는 이"))
        self.assertEqual([(c["이름"], c["판"]) for c in self.cards.list()], [("test-reader", "0.1.1")])
        with self.assertRaisesRegex(Wrong, "아카이브에 없다"):
            self.cards.get("test-reader", "9.9.9")
        self.assert_untouched()

    def test_card_linked_to_a_missing_plan_row_is_refused(self):
        with self.assertRaisesRegex(Wrong, "이은 줄이 계획에 없다: 없는-9"):
            self.cards.save(dict(CARD, **{"이은 줄": ["없는-9"]}), "시험")
        self.assertEqual(self.cards.versions("test-reader"), [])
        mile = self.some("마일스톤")
        self.assertEqual(self.cards.save(dict(CARD, **{"이은 줄": [mile]}), "시험")["이은 줄"], [mile])

    def test_a_torn_card_does_not_hide_the_others(self):
        self.cards.save(dict(CARD), "시험", "첫 판")
        self.cards.save(dict(CARD, 제목="고친 것"), "시험")
        self.cards.save(dict(TOOL), "시험")
        folder = self.cards.dir / CARD["이름"]
        for text in ('{"이름": "test', "{}", "[]", '{"이름": "test-reader", "종류": "로봇"}'):
            with self.subTest(text):
                (folder / "0.1.1.json").write_text(text, encoding="utf-8")
                got = {c["이름"]: c for c in self.cards.list()}
                self.assertEqual(set(got), {CARD["이름"], TOOL["이름"]})
                self.assertEqual((got[CARD["이름"]]["제목"], got[CARD["이름"]]["판"], got[CARD["이름"]]["깨진 판"], got[CARD["이름"]]["판 메모"]), (CARD["제목"], "0.1.0", ["0.1.1"], "첫 판"))
                with self.assertRaisesRegex(Wrong, "깨져 읽지 못했다"):
                    self.cards.get(CARD["이름"], "0.1.1")
        (folder / "0.1.0.json").write_text("", encoding="utf-8")                      # 읽히는 판이 하나도 없으면 이름만 남긴다
        torn = {c["이름"]: c for c in self.cards.list()}[CARD["이름"]]
        self.assertEqual((torn["판"], torn["깨진 판"], torn["판 목록"]), ("", ["0.1.0", "0.1.1"], ["0.1.0", "0.1.1"]))
        self.assertEqual(self.cards.save(dict(CARD, 제목="다시 쓴 것"), "시험")["판"], "0.1.2")

    def test_malformed_cards_are_refused(self):
        cases = (("한글 이름", dict(CARD, 이름="읽는-에이전트"), "이름"), ("모르는 종류", dict(CARD, 종류="로봇"), "종류"),
                 ("모르는 상태", dict(CARD, 상태="거의 다 됨"), "상태"), ("모르는 갈래", dict(CARD, 갈래=["가상현실"]), "갈래"),
                 ("판의 꼴", dict(CARD, 판="1.0"), "판"), ("빈 제목", dict(CARD, 제목=" "), "제목"), ("묶음이 아님", ["test-reader"], "묶음"))
        for name, card, word in cases:
            with self.subTest(name):
                with self.assertRaisesRegex(Wrong, word):
                    self.cards.save(card, "시험")
        self.assertEqual(self.cards.list(), [])
        self.assertFalse(self.cards.dir.exists())

    def test_export_writes_only_under_the_temp_data_folder(self):
        self.cards.save(dict(CARD), "시험")
        self.cards.save(dict(TOOL), "시험")
        out = self.data_dir / "내보냄"
        files = self.cards.export("test-reader") + self.cards.export("test-tool")
        for f in files:
            self.assertTrue(inside(f, out) and pathlib.Path(f).is_file(), f)        # 진짜 registry/ 가 아니라 작업판 폴더 안
        self.assertEqual(sorted(pathlib.Path(f).resolve().relative_to(out.resolve()).as_posix() for f in files),
                         ["a2a/test-reader.agent-card.json", "registry/agents/test-reader.md", "registry/mcp/test-tool.json"])
        card = json.loads((out / "a2a" / "test-reader.agent-card.json").read_text(encoding="utf-8"))
        self.assertEqual((card["name"], card["version"]), ("시험용 읽는 agent", "0.1.0"))
        tool = json.loads((out / "registry" / "mcp" / "test-tool.json").read_text(encoding="utf-8"))
        self.assertEqual((tool["name"], tool["version"], tool["status"]), ("test-tool", "0.1.0", "draft"))
        self.assertIn("name: test-reader", (out / "registry" / "agents" / "test-reader.md").read_text(encoding="utf-8"))
        with self.assertRaises(Wrong):
            self.cards.export("no-such-card")

    def test_a_card_can_still_be_edited_after_its_plan_row_is_deleted(self):
        gear = self.add_gear()
        self.cards.save({**CARD, "이은 줄": [gear]}, "시험")
        self.store.apply([{"일": "지움", "번호": gear}], "시험")
        self.assertEqual(self.cards.save({**CARD, "이은 줄": [gear], "제목": "고친 제목"}, "시험")["이은 줄"], [gear])
        with self.assertRaisesRegex(Wrong, "없는-9"):                       # 새로 더한 없는 번호는 여전히 거절한다
            self.cards.save({**CARD, "이은 줄": [gear, "없는-9"]}, "시험")

    def test_exported_heads_stay_on_one_line(self):
        self.cards.save({**CARD, "설명": "첫 줄\n---\nmodel: 다른 것", "맡은 이": "AX\r\n둘째"}, "시험")
        flow = {"이름": "test-flow", "제목": "시험 흐름", "종류": "일의 흐름", "상태": "구상", "실제": "없음", "설명": "첫 줄\n---\nstatus: active"}
        self.cards.save(flow, "시험")
        for name in ("test-reader", "test-flow"):
            text = next(pathlib.Path(f).read_text(encoding="utf-8") for f in self.cards.export(name) if f.endswith(".md"))
            head = text.split("\n---\n", 1)[0]
            self.assertIn("description: 첫 줄 --- ", head)
            self.assertEqual([line for line in head.splitlines()[1:] if ": " not in line and not line.endswith(":")], [], name)

    def test_removed_card_moves_to_the_bin(self):
        self.cards.save(dict(CARD), "시험")
        self.assertEqual(self.cards.remove("test-reader"), {"이름": "test-reader", "옮긴 곳": "휴지통"})
        self.assertEqual(self.cards.list(), [])
        with self.assertRaises(Wrong):
            self.cards.get("test-reader")
        self.assertEqual(len(list(self.cards.bin.glob("*_test-reader/0.1.0.json"))), 1)      # 지우지 않고 옮겨 둔다
        with self.assertRaises(Wrong):
            self.cards.remove("test-reader")


class Snapshots(PlanCase):
    def setUp(self):
        super().setUp()
        self.snaps = archive.Snaps(self.store)

    def test_save_change_compare_load_roundtrip(self):
        before = self.store.data()
        mile = self.some("마일스톤")
        snap = self.snaps.save("고치기 전", "시험용 사진", "시험하는 이")
        self.assertEqual((snap["이름"], snap["자동"], snap["누가"], snap["메모"]), ("고치기 전", False, "시험하는 이", "시험용 사진"))
        self.assertEqual(self.snaps.compare(snap["열쇠"]), [])
        self.assert_untouched()                                                     # 사진 찍기는 계획을 바꾸지 않는다
        gear = self.add_gear()
        self.store.apply([{"일": "고침", "번호": mile, "칸": {"기준": "사진 뒤에 고친 기준"}}], "시험")
        self.assertEqual({(c["무엇"], c["번호"]) for c in self.snaps.compare(snap["열쇠"])}, {("더함", gear), ("고침", mile)})
        out = self.snaps.load(snap["열쇠"], "불러오는 이")
        self.assertEqual(self.store.data(), before)
        self.assertEqual(out["불러온 것"], "고치기 전")
        self.assertEqual({(c["무엇"], c["번호"]) for c in out["바뀐 것"]}, {("지움", gear), ("고침", mile)})
        rec = self.store.changes()[0]
        self.assertEqual((rec["묶음"], rec["어디서"], rec["누가"]), (out["묶음"], "아카이브", "불러오는 이"))
        auto = [s for s in self.snaps.list() if s["자동"]]                           # 불러오기 전 것이 자동으로 남는다
        self.assertEqual([(s["열쇠"], s["이름"]) for s in auto], [(out["자동 저장"], "불러오기 전(고치기 전)")])
        self.assertEqual(len(self.snaps.compare(out["자동 저장"])), 2)
        self.assertEqual(len(self.snaps.list()), 2)

    def test_a_snapshot_counts_the_connections(self):
        snap = archive.Snaps(self.store).save("연결 수", who="시험")
        self.assertEqual(snap["수"]["연결"], len(model.edges(self.store.data())))

    def test_bad_or_unknown_key_is_refused(self):
        self.store.data()
        for key, why in (("../기록", "사진 이름이 틀렸다"), ("a/b", "사진 이름이 틀렸다"), ("없는-사진", "계획 사진 '없는-사진'가 없다")):
            for how in (self.snaps.compare, self.snaps.load, self.snaps.remove):
                with self.subTest(key=key, how=how.__name__):
                    with self.assertRaisesRegex(Wrong, why):
                        how(key)
        self.assert_untouched()

    def test_removed_snapshot_moves_to_the_bin(self):
        snap = self.snaps.save("버릴 사진")
        self.assertEqual(self.snaps.remove(snap["열쇠"]), {"열쇠": snap["열쇠"], "옮긴 곳": "휴지통"})
        self.assertEqual(self.snaps.list(), [])
        self.assertTrue((self.snaps.bin / f"{snap['열쇠']}.json").is_file())


class Names(PlanCase):
    """이름으로 다른 폴더를 가리키지 못하고, 같은 초에 찍은 사진도 서로 덮어쓰지 않는다(2026-12-22 에 고친 것)."""

    def setUp(self):
        super().setUp()
        self.cards, self.snaps = archive.Cards(self.store), archive.Snaps(self.store)

    def test_card_name_that_is_not_a_slug_is_a_missing_card(self):
        self.snaps.save("지키려는 사진")                                              # 아카이브/계획 폴더에 파일이 하나 생긴다
        self.cards.save(dict(CARD), "시험")
        for name in ("../계획", "..", "test-reader/..", "Test-Reader", "test reader", "test-reader\n", "", None, 3):
            with self.subTest(name=name):
                self.assertEqual(self.cards.versions(name), [])
                for how in (self.cards.get, self.cards.remove, self.cards.export):
                    with self.assertRaisesRegex(Wrong, "아카이브에 없다"):
                        how(name)
        self.assertEqual(len(self.snaps.list()), 1)                                    # 사진 폴더는 그대로다
        self.assertEqual([c["이름"] for c in self.cards.list()], ["test-reader"])
        self.assertFalse(self.cards.bin.exists())                                      # 휴지통으로 옮겨진 것도 없다

    def test_two_snapshots_in_the_same_second_are_both_kept(self):
        now = datetime.datetime(2026, 12, 22, 9, 0, 0)
        with mock.patch.object(archive, "datetime") as fake:
            fake.datetime.now.return_value = now
            one = self.snaps.save("같은 이름", "첫째")
            two = self.snaps.save("같은 이름", "둘째")
            three = self.snaps.save("같은 이름", "셋째")
        self.assertEqual([one["열쇠"], two["열쇠"], three["열쇠"]], ["20261222-090000_같은_이름", "20261222-090000_같은_이름-2", "20261222-090000_같은_이름-3"])
        self.assertEqual(sorted(s["메모"] for s in self.snaps.list()), ["둘째", "셋째", "첫째"])
        self.assertEqual(self.snaps.compare(two["열쇠"]), [])                           # 덧붙은 열쇠로도 읽힌다


if __name__ == "__main__":
    unittest.main()
