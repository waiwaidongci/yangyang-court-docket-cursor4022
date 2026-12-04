from service.domain import criteria
from tests.court_setup import AFTERNOON, MORNING, CourtCase


class CriteriaTests(CourtCase):
    def test_digest_is_independent_of_selection_order_and_duplicates(self):
        ab = criteria.parse({"courts": ["NORTH", "SOUTH"]})
        ba = criteria.parse({"courts": ["SOUTH", "NORTH", "NORTH"]})
        self.assertEqual(ab.digest(), ba.digest())

    def test_explicit_utc_and_offset_filters_agree(self):
        with_z = criteria.parse({"from_at": MORNING})
        with_offset = criteria.parse({"from_at": "2027-01-10T08:00:00-01:00"})
        self.assertEqual(with_z.digest(), with_offset.digest())

    def test_equal_or_reversed_time_window_is_rejected(self):
        for end in (MORNING, "2027-01-10T08:00:00Z"):
            with self.subTest(end=end), self.assertRaisesRegex(ValueError, "nonempty"):
                criteria.parse({"from_at": MORNING, "until_at": end})

    def test_unsupported_filters_are_rejected(self):
        for value in ({"case_notes": "text"}, {"courts": []}, {"states": ["sealed"]}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                criteria.parse(value)

    def test_facet_ignores_its_own_filter_only_and_signals_truncation(self):
        self.add()
        self.add("H-20", court="SOUTH")
        self.add("H-30", court="SOUTH")
        self.add("H-40", court="SOUTH", room="B")
        edition = self.publish()
        filters = criteria.parse({"courts": ["NORTH"], "rooms": ["A"]})
        result = criteria.describe(self.db, edition, filters, ["courts", "rooms"], 1)
        self.assertEqual(result["matching_count"], 1)
        self.assertEqual(result["facets"]["courts"]["options"], [{"value": "SOUTH", "count": 2}])
        self.assertTrue(result["facets"]["courts"]["truncated"])
        self.assertFalse(result["facets"]["rooms"]["truncated"])

    def test_half_open_time_window_and_status_bucket(self):
        self.add()
        self.add("H-20", start_at=AFTERNOON)
        self.add("H-20", start_at=AFTERNOON, state="canceled", expected_revision=1, reason="Withdrawn.")
        edition = self.publish()
        early = criteria.parse({"until_at": AFTERNOON})
        days = criteria.daily_counts(self.db, edition, early, 1)
        self.assertEqual(days["days"], [{"day": "2027-01-10", "count": 1}])
        canceled = criteria.parse({"from_at": AFTERNOON, "states": ["canceled"]})
        result = criteria.describe(self.db, edition, canceled, ["states"], 4)
        self.assertEqual(result["matching_count"], 1)
        self.assertEqual(result["facets"]["states"]["options"], [{"value": "canceled", "count": 1}])

    def test_court_agenda_uses_matching_day_and_threshold(self):
        self.add()
        self.add("H-20", start_at=AFTERNOON)
        self.add("H-30", court="SOUTH", start_at=AFTERNOON)
        edition = self.publish()
        result = criteria.court_agenda(self.db, edition, criteria.parse(), 2, 5)
        self.assertEqual(result["schedule"], [{
            "court": "NORTH", "day": "2027-01-10", "notices": 2,
            "earliest": MORNING, "latest": AFTERNOON,
        }])
