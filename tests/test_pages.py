from service.domain import pages
from tests.court_setup import AFTERNOON, MORNING, CourtCase


class PageTests(CourtCase):
    def setUp(self):
        super().setUp()
        self.add("H-20")
        self.add()
        self.add("H-30", start_at=AFTERNOON)
        self.publish()

    def test_sort_ties_by_notice_id_without_skipping(self):
        first = pages.seek(self.db, {"limit": 1})
        second = pages.seek(self.db, {"cursor": first["next_cursor"]})
        third = pages.seek(self.db, {"cursor": second["next_cursor"]})
        self.assertEqual([result["items"][0]["hearing_id"] for result in (first, second, third)],
                         ["H-10", "H-20", "H-30"])
        self.assertIsNone(third["next_cursor"])

    def test_pinned_cursor_survives_insert_and_move_before_its_anchor(self):
        first = pages.seek(self.db, {"limit": 1})
        self.add("H-05", start_at=MORNING)
        self.add("H-30", start_at="2027-01-10T08:00:00Z", expected_revision=1, reason="Moved earlier.")
        self.publish("E-2", "E-1")
        old_walk = pages.walk(self.db, {"cursor": first["next_cursor"]})
        new_walk = pages.walk(self.db, {"limit": 1})
        self.assertEqual(old_walk["edition_id"], "E-1")
        self.assertEqual(old_walk["pages"], [["H-20"], ["H-30"]])
        self.assertEqual(new_walk["pages"], [["H-30"], ["H-05"], ["H-10"], ["H-20"]])
        self.assertEqual(old_walk["duplicates"], [])

    def test_walk_returns_cursor_if_its_budget_is_used(self):
        partial = pages.walk(self.db, {"limit": 1, "max_pages": 1})
        self.assertFalse(partial["complete"])
        tail = pages.walk(self.db, {"cursor": partial["next_cursor"]})
        self.assertTrue(tail["complete"])
        self.assertEqual(tail["hearing_count"], 2)

    def test_short_page_has_no_cursor(self):
        complete = pages.seek(self.db, {"limit": 3})
        self.assertEqual(len(complete["items"]), 3)
        self.assertFalse(complete["has_more"])

    def test_empty_page_and_bounds_describe_same_population(self):
        data = {"filters": {"courts": ["SOUTH"]}}
        self.assertEqual(pages.seek(self.db, data)["items"], [])
        bounds = pages.first_and_last(self.db, data)
        self.assertEqual(bounds, {"edition_id": "E-1", "count": 0, "first": None, "last": None})

    def test_canceled_notice_disappears_from_default_view_but_remains_queryable(self):
        self.add("H-20", state="canceled", expected_revision=1, reason="Withdrawn.")
        self.publish("E-2", "E-1")
        self.assertIsNone(pages.position(self.db, {"hearing_id": "H-20"})["position"])
        self.assertEqual(pages.position(
            self.db, {"hearing_id": "H-20", "filters": {"states": ["canceled"]}},
        )["position"], 1)

    def test_neighbors_preserve_agenda_order(self):
        result = pages.surrounding(self.db, {"hearing_id": "H-30", "distance": 2})
        self.assertEqual([row["hearing_id"] for row in result["before"]], ["H-10", "H-20"])
        self.assertEqual(result["after"], [])
