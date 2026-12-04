from service.domain import docket
from tests.court_setup import AFTERNOON, MORNING, CourtCase, sample


class DocketTests(CourtCase):
    def test_timezone_conversion_preserves_a_sortable_utc_value(self):
        recorded = self.add(start_at="2027-01-10T11:00:00+02:00")
        self.assertEqual(recorded["start_at"], MORNING)
        self.assertEqual(recorded["revision"], 1)

    def test_invalid_absolute_times_are_rejected(self):
        for timestamp in ("2027-02-30T00:00:00Z", "2027-01-10T09:00:00", "2027-01-10T09:00:00+00:66"):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                self.add(start_at=timestamp)

    def test_only_scheduled_notice_can_start_a_history(self):
        with self.assertRaisesRegex(ValueError, "first revision"):
            self.add(state="postponed")

    def test_stale_revision_preserves_latest_record(self):
        self.add()
        with self.assertRaisesRegex(ValueError, "stale"):
            self.add(start_at=AFTERNOON, reason="Court requested a new time.")
        self.assertEqual(docket.latest(self.db, "H-10")["start_at"], MORNING)

    def test_scheduled_move_requires_reason_and_keeps_court_history(self):
        self.add()
        payload = sample(court="SOUTH", expected_revision=1)
        with self.assertRaisesRegex(ValueError, "reason"):
            docket.append(self.db, payload)
        payload["reason"] = "Published venue correction."
        docket.append(self.db, payload)
        history = docket.get_history(self.db, "H-10", limit=1)
        self.assertEqual(history["history"][0]["court"], "NORTH")
        self.assertEqual(history["next_after_revision"], 1)
        second_page = docket.get_history(self.db, "H-10", after_revision=1, limit=1)
        self.assertEqual(second_page["history"][0]["court"], "SOUTH")
        self.assertIsNone(second_page["next_after_revision"])

    def test_completed_notice_cannot_be_rescheduled(self):
        self.add()
        self.add(state="heard", expected_revision=1, reason="Hearing completed.")
        with self.assertRaisesRegex(ValueError, "prohibited"):
            self.add(start_at=AFTERNOON, expected_revision=2, reason="Moved.")

    def test_postponement_cannot_quietly_change_the_time(self):
        self.add()
        with self.assertRaisesRegex(ValueError, "requires a scheduled"):
            self.add(start_at=AFTERNOON, state="postponed", expected_revision=1, reason="Moved.")

    def test_redundant_revision_and_track_change_are_rejected(self):
        self.add()
        with self.assertRaisesRegex(ValueError, "unchanged"):
            self.add(expected_revision=1, reason="Remarks edited.")
        with self.assertRaisesRegex(ValueError, "track"):
            self.add(expected_revision=1, track="housing", reason="Remarks edited.")

    def test_room_conflicts_follow_current_state(self):
        self.add()
        self.add("H-20")
        result = docket.scheduled_conflicts(self.db, "NORTH", MORNING, AFTERNOON)
        self.assertEqual(result["conflicts"][0]["hearing_ids"], ["H-10", "H-20"])
        self.add("H-20", state="canceled", expected_revision=1, reason="Withdrawn.")
        self.assertEqual(docket.scheduled_conflicts(self.db, "NORTH", MORNING, AFTERNOON)["conflict_count"], 0)
