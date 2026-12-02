from __future__ import annotations

import threading
import unittest

from collab_editor.provenance import (
    Edition,
    OccupancyDesk,
    ProvenanceLedger,
    borrowed,
    edited,
    places_of,
    placed,
    provenance_delta,
    provenance_subtract,
)


# Provenance sheets: the "masters' source catalogue".  A *place* is
# ``(sheet, place_start)``; a sheet may hold several distinct places and two
# places may carry byte-identical wording.
SHEET_WANDER = "雾签"   # fog slip
SHEET_TINDER = "灯册"   # lamp register
SHEET_MOON = "月照"     # moon shine
SHEET_WOOD = "木札"     # wooden tablet


def _edition(*anchors):
    return [{"id": f"A{i}", "segments": segs} for i, segs in enumerate(anchors, 1)]


def _anchor_range(anchors, index):
    s, e, _ = Edition(anchors)._layout()[index]
    return {"start": s, "end": e}


DESK_IMPLS = (("ledger", ProvenanceLedger), ("desk", OccupancyDesk))


class ProvenanceModelTests(unittest.TestCase):
    def test_position_is_origin_place_not_sentence(self):
        # One segment spanning several original sentences is still one place;
        # two byte-identical sentences on different sheets are two places.
        anchors = _edition(
            [placed("潮水退回桥下。潮水退回桥下。", sheet=SHEET_WANDER, place_start=0)],
            [placed("潮水退回桥下。", sheet=SHEET_WOOD, place_start=0)],
        )
        edition = Edition(anchors)
        first = edition.resolve_positions(0, 14)  # covers both sentences in A1
        second = edition.resolve_positions(15, 21)  # A2
        self.assertEqual(list(first), [(SHEET_WANDER, 0)])
        self.assertEqual(list(second), [(SHEET_WOOD, 0)])

    def test_same_source_rewrite_adds_no_place(self):
        before = places_of(_edition([placed("原句。", sheet=SHEET_WANDER, place_start=0)]))
        after = places_of(_edition([placed("改写后的句子。", sheet=SHEET_WANDER, place_start=0)]))
        delta = provenance_delta(before, after)
        self.assertEqual(delta["added"], {})
        self.assertEqual(delta["removed"], {})

    def test_same_text_on_other_sheet_is_one_new_place(self):
        before = places_of(_edition([placed("同一句。", sheet=SHEET_WANDER, place_start=0)]))
        after = places_of(_edition([placed("同一句。", sheet=SHEET_TINDER, place_start=0)]))
        delta = provenance_delta(before, after)
        self.assertEqual(delta["added"], {(SHEET_TINDER, 0): "同一句。"})

    def test_line_assembled_from_two_sheets_keeps_both_places(self):
        anchors = _edition(
            [
                placed("灯册半句", sheet=SHEET_TINDER, place_start=0),
                borrowed("月照半句", sheet=SHEET_MOON, place_start=0),
            ]
        )
        places = places_of(anchors)
        self.assertEqual(
            set(places), {(SHEET_TINDER, 0), (SHEET_MOON, 0)}
        )

    def test_whole_paragraph_move_keeps_each_place(self):
        base = _edition([placed("甲句", sheet=SHEET_WOOD, place_start=0)])
        moved = _edition(
            [placed("乙句", sheet=SHEET_MOON, place_start=0)],
            [placed("甲句", sheet=SHEET_WOOD, place_start=0)],
        )
        # The moved 木札 place is unchanged; only genuinely new 月照 place appears.
        delta = provenance_delta(places_of(base), places_of(moved))
        self.assertEqual(delta["added"], {(SHEET_MOON, 0): "乙句"})
        self.assertNotIn((SHEET_WOOD, 0), delta["added"])

    def test_unsourced_edit_is_positionless(self):
        anchors = _edition([edited("真正的新文句", run_id="R1")])
        self.assertEqual(list(places_of(anchors)), [("_edited_", "R1")])


class QuotaScenarioTests(unittest.TestCase):
    """The prompt's concrete scenario, run against both implementations."""

    def _seed(self, store):
        seed = _edition(
            [placed("木札所载的一句。", sheet=SHEET_WOOD, place_start=0)],
            [placed("雾签所载的一句。", sheet=SHEET_WANDER, place_start=0)],
        )
        store.register_edition("seed", seed)
        result = store.borrow(
            "甲", "seed", [_anchor_range(seed, 0), _anchor_range(seed, 1)], limit=10
        )
        assert result["used_after"] == 2, result
        return result

    def test_delivered_excerpt_only_counts_first_time_lamp(self):
        # Visitor has read 木札 + 雾签 (2 places).  The delivered excerpt cites 雾签
        # (already held) and 灯册 (first time).  That is one new place -> 3, allowed.
        for name, make in DESK_IMPLS:
            with self.subTest(impl=name):
                store = make()
                self._seed(store)
                current = _edition(
                    [
                        placed("雾签所载的一句。", sheet=SHEET_WANDER, place_start=0),
                        placed("灯册所载的一句。", sheet=SHEET_TINDER, place_start=0),
                    ],
                    [placed("灯册补一句。", sheet=SHEET_TINDER, place_start=8)],
                )
                store.register_edition("cur", current)
                result = store.borrow("甲", "cur", [_anchor_range(current, 0)], limit=3)
                self.assertEqual(result["used_after"], 3, result)
                self.assertEqual(result["rejected"], [])
                received = result["received"][0]
                self.assertEqual(received["new_positions"], [(SHEET_TINDER, 0)])

    def test_delivered_excerpt_with_lamp_and_moon_is_four_rejected(self):
        # Same two already-read places, but the new manuscript's excerpt resolves
        # to 灯册 + 月照 -> 4 combined.  It must be refused whole.
        for name, make in DESK_IMPLS:
            with self.subTest(impl=name):
                store = make()
                self._seed(store)
                current = _edition(
                    [
                        placed("雾签所载的一句。", sheet=SHEET_WANDER, place_start=0),
                        placed("灯册所载的一句。", sheet=SHEET_TINDER, place_start=0),
                    ],
                    [placed("月照所载的一句。", sheet=SHEET_MOON, place_start=0)],
                )
                store.register_edition("cur", current)
                result = store.borrow(
                    "甲", "cur",
                    [_anchor_range(current, 0), _anchor_range(current, 1)],
                    limit=3,
                )
                self.assertEqual(result["used_after"], 3, result)
                self.assertEqual(len(result["rejected"]), 1, result)
                rejection = result["rejected"][0]
                self.assertEqual(rejection["new_positions"], [(SHEET_MOON, 0)])
                self.assertEqual(rejection["total_if_merged"], 4)
                remembered = rejection["already_read"]
                self.assertEqual(remembered + len(rejection["new_positions"]), 4)
                # The accepted first request still delivered; only the over-budget
                # second request is turned back.
                self.assertEqual(result["received"][0]["new_positions"], [(SHEET_TINDER, 0)])

    def test_retry_after_limit_reduced_to_two_is_rejected(self):
        # Keep the earliest excerpts and reduce the month's cap to 2.  The
        # later delivery (灯册) must be withdrawn, and re-requesting it must
        # not resurrect it.
        for name, make in DESK_IMPLS:
            with self.subTest(impl=name):
                store = make()
                self._seed(store)
                current = _edition(
                    [
                        placed("雾签所载的一句。", sheet=SHEET_WANDER, place_start=0),
                        placed("灯册所载的一句。", sheet=SHEET_TINDER, place_start=0),
                    ]
                )
                store.register_edition("cur", current)
                store.borrow("甲", "cur", [_anchor_range(current, 0)], limit=10)
                self.assertEqual(store.read_count("甲"), 3)
                reduced = store.reduce_limit("甲", 2)
                self.assertEqual(reduced["used_after"], 2, reduced)
                self.assertEqual(store.read_count("甲"), 2)
                # Re-using the earlier excerpt still contains the withdrawn
                # 灯册 place, so the whole application must be turned back.
                retry = store.borrow("甲", "cur", [_anchor_range(current, 0)], limit=2)
                self.assertEqual(retry["used_after"], 2, retry)
                self.assertEqual(retry["received"], [], retry)
                self.assertEqual(len(retry["rejected"]), 1, retry)
                self.assertEqual(retry["rejected"][0]["new_positions"], [(SHEET_TINDER, 0)])

    def test_overlapping_selections_merge_into_one_charge(self):
        for name, make in DESK_IMPLS:
            with self.subTest(impl=name):
                store = make()
                anchors = _edition([placed("一二三四五六七八", sheet=SHEET_WOOD, place_start=0)])
                store.register_edition("e", anchors)
                result = store.borrow(
                    "乙", "e", [{"start": 0, "end": 4}, {"start": 2, "end": 6}], limit=1
                )
                self.assertEqual(result["used_after"], 1, result)
                self.assertEqual(len(result["rejected"]), 0, result)
                # The two ranges share one place; the second adds nothing new.
                self.assertEqual(result["received"][0]["new_positions"], [(SHEET_WOOD, 0)])
                self.assertEqual(result["received"][1]["new_positions"], [])

    def test_correction_is_non_retroactive_and_delta_names_new_place(self):
        # Already read 云溪 place 0.  A same-sheet rewrite there adds nothing,
        # but a run landing on 云溪 place 100 with identical wording adds exactly
        # that place.  Replacing the map must not rewrite the old delivery.
        base = _edition([placed("同一句。", sheet="云溪", place_start=0)])
        rewritten = _edition([placed("同一句。", sheet="云溪", place_start=100)])
        delta = provenance_delta(places_of(base), places_of(rewritten))
        self.assertEqual(delta["added"], {("云溪", 100): "同一句。"})

        for name, make in DESK_IMPLS:
            with self.subTest(impl=name):
                store = make()
                store.register_edition("e", base)
                store.borrow("丙", "e", [_anchor_range(base, 0)], limit=1)
                store.replace_edition("e", rewritten)
                self.assertEqual(store.settled_positions("丙"), [("云溪", 0)])
                over = store.borrow("丙", "e", [_anchor_range(rewritten, 0)], limit=1)
                self.assertEqual(over["rejected"][0]["new_positions"], [("云溪", 100)])

    def test_same_sheet_rewrite_adds_no_place_and_is_chargeable_free(self):
        base = _edition(
            [
                placed("雾签所载的一句。", sheet=SHEET_WANDER, place_start=0),
                placed("灯册所载的一句。", sheet=SHEET_TINDER, place_start=0),
            ]
        )
        rewritten = _edition(
            [
                placed("雾签上改写后的一句。", sheet=SHEET_WANDER, place_start=0),
                placed("灯册上改写后的一句。", sheet=SHEET_TINDER, place_start=0),
            ]
        )
        for name, make in DESK_IMPLS:
            with self.subTest(impl=name):
                store = make()
                store.register_edition("e", base)
                store.borrow("甲", "e", [_anchor_range(base, 0)], limit=2)
                self.assertEqual(store.read_count("甲"), 2)
                store.replace_edition("e", rewritten)
                # Same two places after a same-sheet rewrite: nothing new.
                again = store.borrow("甲", "e", [_anchor_range(rewritten, 0)], limit=2)
                self.assertEqual(again["used_after"], 2, again)
                self.assertEqual(again["received"][0]["new_positions"], [])

    def test_cross_end_delta_when_one_rewrite_same_origin_and_one_moved(self):
        # Two ends signed the same片段.  One end rewrote in place (same origin),
        # the other put identical wording onto another manuscript (new place).
        # The merge delta must name exactly the moved place.
        ours = {
            (SHEET_WANDER, 0): "原句。",
        }
        theirs = {
            (SHEET_WANDER, 0): "原句。",          # shared ancestor -> cancels
            ("别册", 0): "原句。",                  # identical text, other sheet
        }
        merged = provenance_subtract(
            {**ours, **theirs},
            ours,
            {(SHEET_WANDER, 0): "原句。"},
        )
        self.assertEqual(merged, {("别册", 0): "原句。"})
        # The in-place rewrite did not invent a second position.
        self.assertEqual(len(merged), 1)


class ConcurrencyAndReceiptTests(unittest.TestCase):
    def test_concurrent_claims_do_not_double_count(self):
        desk = OccupancyDesk()
        anchors = _edition([placed("同一段选本", sheet=SHEET_WOOD, place_start=0)])
        desk.register_edition("e", anchors)
        req = _anchor_range(anchors, 0)

        def worker():
            desk.borrow("丁", "e", [req], limit=100)

        threads = [threading.Thread(target=worker) for _ in range(24)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        # One claimed place, no matter how many simultaneous desks raced.
        self.assertEqual(desk.read_count("丁"), 1)
        self.assertEqual(len(desk.receipts("丁")), 1)
        # Exactly one first claim; the other 23 are re-claims (never new receipts).
        self.assertEqual(desk.reclaim_counts("丁")[(SHEET_WOOD, 0)], 23)

    def test_retry_does_not_inflate_reclaims_or_mint_receipts(self):
        desk = OccupancyDesk()
        anchors = _edition([placed("一段", sheet=SHEET_TINDER, place_start=0)])
        desk.register_edition("e", anchors)
        req = _anchor_range(anchors, 0)
        desk.borrow("戊", "e", [req], limit=10)
        first = desk.reclaim_counts("戊")
        desk.borrow("戊", "e", [req], limit=10)
        after = desk.reclaim_counts("戊")
        self.assertEqual(after[(SHEET_TINDER, 0)] - first[(SHEET_TINDER, 0)], 1)
        self.assertEqual(len(desk.receipts("戊")), 1)

    def test_receipts_are_replayable_into_the_same_read_set(self):
        ledger = ProvenanceLedger()
        anchors = _edition(
            [placed("木札一句。", sheet=SHEET_WOOD, place_start=0)],
            [placed("月照一句。", sheet=SHEET_MOON, place_start=0)],
        )
        ledger.register_edition("e", anchors)
        ledger.borrow("己", "e", [_anchor_range(anchors, 0)], limit=5)
        ledger.borrow("己", "e", [_anchor_range(anchors, 1)], limit=5)
        self.assertEqual(
            ledger.settled_positions("己"),
            [(SHEET_MOON, 0), (SHEET_WOOD, 0)],
        )
        self.assertEqual([r["delivery_seq"] for r in ledger.receipts("己")], [1, 2])

    def test_partial_keep_replay_does_not_resurrect_dropped_place(self):
        # An over-budget request under allow_partial keeps one place and drops
        # the other; replaying the signed receipt must not bring the dropped
        # place back into the read set.
        for name, make in DESK_IMPLS:
            with self.subTest(impl=name):
                store = make()
                anchors = _edition(
                    [
                        placed("甲乙丙", sheet=SHEET_WOOD, place_start=0),
                        placed("丁戊", sheet=SHEET_TINDER, place_start=0),
                    ]
                )
                store.register_edition("e", anchors)
                result = store.borrow(
                    "庚", "e", [{"start": 0, "end": 5}], limit=1, allow_partial=True
                )
                self.assertEqual(result["used_after"], 1, result)
                self.assertEqual(store.read_count("庚"), 1)
                self.assertEqual(store.settled_positions("庚"), [(SHEET_WOOD, 0)])


if __name__ == "__main__":
    unittest.main()
