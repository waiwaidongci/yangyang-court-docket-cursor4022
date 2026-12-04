from service.domain import criteria, tokens
from tests.court_setup import AFTERNOON, MORNING, CourtCase


class TokenTests(CourtCase):
    def token(self, **overrides):
        fields = {"edition_id": "E-1", "digest": criteria.parse().digest(), "limit": 2,
                  "start_at": MORNING, "hearing_id": "H-10", **overrides}
        return tokens.encode(self.db, tokens.Cursor(**fields))

    def test_signed_key_round_trips(self):
        cursor = tokens.decode(self.db, self.token())
        self.assertEqual(cursor.hearing_id, "H-10")
        self.assertEqual(cursor.limit, 2)

    def test_reconfiguring_preserves_keys(self):
        key = tokens.key(self.db)
        token = self.token()
        tokens.configure(self.db)
        self.assertEqual(tokens.key(self.db), key)
        self.assertEqual(tokens.decode(self.db, token).start_at, MORNING)

    def test_invalid_format_cannot_reach_claim_parser(self):
        for malformed in (None, "", ".", "é.mm", "d" * 1026, "eA==.eA"):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                tokens.decode(self.db, malformed)

    def test_a_changed_signature_is_rejected(self):
        token = self.token()
        payload, signature = token.split(".")
        first = "B" if signature.startswith("A") else "A"
        with self.assertRaisesRegex(ValueError, "signature"):
            tokens.decode(self.db, payload + "." + first + signature[1:])

    def test_cursor_protects_edition_filter_and_size(self):
        token = self.token()
        with self.assertRaisesRegex(ValueError, "edition"):
            tokens.resume(self.db, token, "E-2", criteria.parse(), 2)
        with self.assertRaisesRegex(ValueError, "filters"):
            tokens.resume(self.db, token, "E-1", criteria.parse({"courts": ["NORTH"]}), 2)
        with self.assertRaisesRegex(ValueError, "page size"):
            tokens.resume(self.db, token, "E-1", criteria.parse(), 3)

    def test_cursor_diagnostics_identify_a_previous_edition(self):
        self.add()
        self.publish()
        token = self.token()
        self.add(start_at=AFTERNOON, expected_revision=1, reason="Room availability.")
        self.publish("E-2", "E-1")
        description = tokens.describe(self.db, token)
        self.assertEqual(description["head"], "E-2")
        self.assertTrue(description["pinned_to_prior_edition"])
        self.assertEqual(description["after_time"], MORNING)

    def test_payload_disallows_noncanonical_utc(self):
        with self.assertRaisesRegex(ValueError, "canonical UTC"):
            self.token(start_at="2027-01-10T09:00:00+00:00")
