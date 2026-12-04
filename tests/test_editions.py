from service.domain import editions
from tests.court_setup import AFTERNOON, MORNING, CourtCase


class EditionTests(CourtCase):
    def test_publish_requires_a_notice(self):
        with self.assertRaisesRegex(ValueError, "unpublished"):
            self.publish()

    def test_unpublished_changes_are_hidden_by_the_head(self):
        self.add()
        first = self.publish()
        self.add("H-20")
        self.assertEqual(editions.head(self.db), first)
        with self.assertRaisesRegex(ValueError, "not published"):
            editions.visible_hearing(self.db, first, "H-20")

    def test_stale_base_blocks_new_publication(self):
        self.add()
        self.publish()
        self.add("H-20")
        with self.assertRaisesRegex(ValueError, "current edition"):
            self.publish("E-2")

    def test_edition_keeps_original_notice_after_move(self):
        self.add()
        first = self.publish()
        self.add(start_at=AFTERNOON, expected_revision=1, reason="Room availability.")
        second = self.publish("E-2", "E-1")
        self.assertEqual(editions.visible_hearing(self.db, first, "H-10")["start_at"], MORNING)
        self.assertEqual(editions.visible_hearing(self.db, second, "H-10")["start_at"], AFTERNOON)
        self.assertLess(first["watermark"], second["watermark"])

    def test_compare_is_keyset_paginated(self):
        self.add()
        self.publish()
        self.add(start_at=AFTERNOON, expected_revision=1, reason="Room availability.")
        self.add("H-20")
        self.publish("E-2", "E-1")
        report = editions.compare(self.db, previous_id="E-1", current_id="E-2", limit=1)
        self.assertEqual(report["changed_count"], 2)
        self.assertEqual(report["changes"][0]["changed_fields"], ["start_at"])
        self.assertEqual(report["next_after"], "H-10")
        rest = editions.compare(self.db, previous_id="E-1", current_id="E-2", after=report["next_after"])
        self.assertEqual(rest["changes"][0]["kind"], "added")
        self.assertIsNone(rest["next_after"])

    def test_cross_edition_inventory_is_ordered_by_publication(self):
        self.add()
        self.publish("Z-1")
        self.add("H-20")
        self.publish("A-2", "Z-1")
        listing = editions.inventory(self.db, None, 1)
        self.assertEqual(listing["head"], "A-2")
        self.assertEqual(listing["next_after_edition"], "Z-1")
        following = editions.inventory(self.db, "Z-1", 1)
        self.assertEqual(following["editions"][0]["edition_id"], "A-2")

    def test_compare_does_not_accept_reversed_edition_order(self):
        self.add()
        self.publish()
        self.add("H-20")
        self.publish("E-2", "E-1")
        with self.assertRaisesRegex(ValueError, "order"):
            editions.compare(self.db, previous_id="E-2", current_id="E-1")

    def test_backlog_reports_revisions_and_unique_notices(self):
        self.add()
        self.publish()
        self.add("H-20")
        self.add("H-20", start_at=AFTERNOON, expected_revision=1, reason="Moved.")
        self.assertEqual(editions.pending(self.db), {"head": "E-1", "revisions": 2,
                                                    "notices": 1, "most_recent": 3})
