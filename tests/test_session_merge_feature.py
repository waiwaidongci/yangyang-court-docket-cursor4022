"""Acceptance tests for session merging (场次归并).

Covers the task contract:

* one court session may carry several announcement numbers; any number
  resolves to the merged session;
* court filtering uses the original announcement's court and both results
  and counts are deduplicated by session;
* cursor pages keep announcement rows from the pinned edition while session
  identity follows the latest ruling, unaffected sessions keep their order;
* a merged session already displayed is skipped; split-out sessions with no
  displayed announcement are backfilled even before the bookmark;
* one page uses one ruling snapshot; retrying the same bookmark with an
  unchanged determination is deterministic and never advances twice.
"""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

from service.application import Application
from service.domain import criteria, editions, pages, sessions, tokens, workflow
from service.http_api import ApiServer
from tests.court_setup import AFTERNOON, MORNING, CourtCase


def merge_group(db, ruling_id, session_id, hearing_ids, primary_id=None):
    group = {"session_id": session_id, "hearing_ids": list(hearing_ids)}
    if primary_id is not None:
        group["primary_id"] = primary_id
    return sessions.publish_ruling(db, {"ruling_id": ruling_id, "groups": [group]})


class SessionMergeTests(CourtCase):
    def setUp(self):
        super().setUp()
        self.add("H-10")
        self.add("H-20")
        self.add("H-30", start_at=AFTERNOON, room="B")
        self.publish()

    def test_any_announcement_number_finds_the_session(self):
        merge_group(self.db, "M-1", "S-1", ["H-10", "H-20"])
        by_original = sessions.lookup(self.db, {"hearing_id": "H-10"})
        by_other = sessions.lookup(self.db, {"notice_id": "H-20"})
        for result in (by_original, by_other):
            self.assertEqual(result["session_id"], "S-1")
            self.assertTrue(result["merged"])
            self.assertEqual(result["primary_id"], "H-10")
            self.assertEqual(result["hearing_ids"], ["H-10", "H-20"])
            self.assertEqual(result["ruling_no"], 1)
        self.assertEqual({n["hearing_id"] for n in by_other["notices"]}, {"H-10", "H-20"})
        self.assertEqual(by_other["court"], "NORTH")

    def test_court_filter_uses_original_court_and_counts_dedupe_by_session(self):
        # H-20 is a second number for S-1 but was entered under SOUTH; the
        # session's filterable court stays the original H-10's NORTH.
        self.add("H-20", court="SOUTH", expected_revision=1, reason="Second number entered.")
        # The revision above changes H-20's court; republish so E-1 view is
        # rebuilt?  CourtCase.publish already happened in setUp; publish E-2.
        self.publish("E-2", "E-1")
        merge_group(self.db, "M-1", "S-1", ["H-10", "H-20"], primary_id="H-10")

        north = pages.seek(self.db, {"edition_id": "E-2",
                                      "filters": {"courts": ["NORTH"]}, "limit": 10})
        self.assertEqual([i["hearing_id"] for i in north["items"]], ["H-10", "H-30"])
        south = pages.seek(self.db, {"edition_id": "E-2",
                                     "filters": {"courts": ["SOUTH"]}, "limit": 10})
        self.assertEqual(south["items"], [])

        north_bounds = pages.first_and_last(
            self.db, {"edition_id": "E-2", "filters": {"courts": ["NORTH"]}})
        self.assertEqual(north_bounds["count"], 2)
        south_bounds = pages.first_and_last(
            self.db, {"edition_id": "E-2", "filters": {"courts": ["SOUTH"]}})
        self.assertEqual(south_bounds["count"], 0)

        facet = criteria.describe(
            self.db, editions.load(self.db, "E-2"),
            criteria.parse({"courts": ["NORTH"]}), ["courts"], 10)
        self.assertEqual(facet["matching_count"], 2)
        self.assertEqual(facet["facets"]["courts"]["options"],
                         [{"value": "NORTH", "count": 2}])

        all_page = pages.seek(self.db, {"edition_id": "E-2", "limit": 10})
        self.assertEqual([i["hearing_id"] for i in all_page["items"]], ["H-10", "H-30"])
        merged_item = all_page["items"][0]
        self.assertEqual(merged_item["session_id"], "S-1")
        self.assertEqual(merged_item["notice_ids"], ["H-10", "H-20"])

        days = criteria.daily_counts(self.db, editions.load(self.db, "E-2"),
                                      criteria.parse(), 10)
        day_counts = {row["day"]: row["count"] for row in days["days"]}
        self.assertEqual(day_counts[MORNING[:10]], 2)  # S-1 plus the... H-20 grouped
        agenda = criteria.court_agenda(
            self.db, editions.load(self.db, "E-2"), criteria.parse(), 1, 10)
        north_rows = [row for row in agenda["schedule"] if row["court"] == "NORTH"]
        self.assertEqual(north_rows, [{
            "court": "NORTH", "day": MORNING[:10], "notices": 2,
            "earliest": MORNING, "latest": AFTERNOON}])
        self.assertEqual([row["court"] for row in agenda["schedule"]], ["NORTH"])

    def test_merged_session_is_one_page_entry_across_cursor_chain_and_walk(self):
        merge_group(self.db, "M-1", "S-1", ["H-10", "H-20"])
        first = pages.seek(self.db, {"limit": 1})
        self.assertEqual([i["hearing_id"] for i in first["items"]], ["H-10"])
        self.assertEqual(first["items"][0]["session_id"], "S-1")
        second = pages.seek(self.db, {"cursor": first["next_cursor"]})
        self.assertEqual([i["hearing_id"] for i in second["items"]], ["H-30"])
        self.assertIsNone(second["next_cursor"])

        walk = pages.walk(self.db, {"limit": 1})
        self.assertEqual(walk["pages"], [["H-10"], ["H-30"]])
        self.assertEqual(walk["hearing_count"], 2)
        self.assertEqual(walk["session_count"], 2)
        self.assertEqual(walk["duplicates"], [])
        self.assertTrue(walk["complete"])

        partial = pages.walk(self.db, {"limit": 1, "max_pages": 1})
        self.assertFalse(partial["complete"])
        tail = pages.walk(self.db, {"cursor": partial["next_cursor"]})
        self.assertTrue(tail["complete"])
        self.assertEqual(tail["pages"], [["H-30"]])

    def test_pinned_edition_still_supplies_notice_rows_with_latest_ruling(self):
        merge_group(self.db, "M-1", "S-1", ["H-10", "H-20"])
        first = pages.seek(self.db, {"limit": 1})
        cursor = first["next_cursor"]
        marker = tokens.decode(self.db, cursor)
        self.assertEqual((marker.edition_id, marker.hearing_id, marker.ruling_no),
                         ("E-1", "H-10", 1))

        # New edition moves H-10 and inserts H-05; the old cursor stays on E-1.
        self.add("H-10", start_at=AFTERNOON, expected_revision=1, reason="Moved earlier slot.")
        self.add("H-05", start_at=MORNING, room="C")
        self.publish("E-2", "E-1")
        # A fresh determination with the same grouping is the latest ruling.
        merge_group(self.db, "M-2", "S-1", ["H-10", "H-20"])

        continued = pages.seek(self.db, {"cursor": cursor})
        self.assertEqual(continued["edition_id"], "E-1")
        self.assertEqual([i["hearing_id"] for i in continued["items"]], ["H-30"])
        details = tokens.describe(self.db, cursor)
        self.assertEqual(details["head"], "E-2")
        self.assertTrue(details["pinned_to_prior_edition"])
        self.assertTrue(details["ruling_changed"])

        old_notice = editions.visible_hearing(self.db, editions.load(self.db, "E-1"), "H-10")
        self.assertEqual(old_notice["start_at"], MORNING)

    def test_split_session_before_bookmark_is_backfilled_and_shown_one_skipped(self):
        # The session's original announcement is H-20, which sorts after H-10
        # at the same UTC instant; the first page therefore bookmarks H-20.
        merge_group(self.db, "M-1", "S-1", ["H-10", "H-20"], primary_id="H-20")
        first = pages.seek(self.db, {"limit": 1})
        self.assertEqual([i["hearing_id"] for i in first["items"]], ["H-20"])
        bookmark = first["next_cursor"]
        anchor = tokens.decode(self.db, bookmark)
        self.assertEqual((anchor.start_at, anchor.hearing_id), (MORNING, "H-20"))

        # The latest determination splits S-1 into two singleton sessions.
        sessions.split_session(self.db, {"ruling_id": "M-2", "session_id": "S-1"})

        backfill = pages.seek(self.db, {"cursor": bookmark})
        self.assertEqual([i["hearing_id"] for i in backfill["items"]], ["H-10"])
        shown = backfill["items"][0]
        self.assertLess((shown["start_at"], shown["hearing_id"]),
                        (anchor.start_at, anchor.hearing_id))
        self.assertTrue(backfill["next_cursor"])

        tail = pages.seek(self.db, {"cursor": backfill["next_cursor"]})
        self.assertEqual([i["hearing_id"] for i in tail["items"]], ["H-30"])
        self.assertIsNone(tail["next_cursor"])

        # Retrying the same old bookmark is deterministic: same page and the
        # same next token, with no server-side advancement.
        retry = pages.seek(self.db, {"cursor": bookmark})
        self.assertEqual([i["hearing_id"] for i in retry["items"]], ["H-10"])
        self.assertEqual(retry["next_cursor"], backfill["next_cursor"])
        retry_again = pages.seek(self.db, {"cursor": bookmark})
        self.assertEqual(retry_again["next_cursor"], backfill["next_cursor"])

    def test_unchanged_ruling_retry_of_bookmark_returns_same_page(self):
        merge_group(self.db, "M-1", "S-1", ["H-10", "H-20"])
        first = pages.seek(self.db, {"limit": 1})
        bookmark = first["next_cursor"]
        once = pages.seek(self.db, {"cursor": bookmark})
        twice = pages.seek(self.db, {"cursor": bookmark})
        self.assertEqual(once["items"], twice["items"])
        self.assertEqual(once["next_cursor"], twice["next_cursor"])
        self.assertEqual([i["hearing_id"] for i in once["items"]], ["H-30"])

    def test_merge_validation(self):
        with self.assertRaisesRegex(ValueError, "at least one"):
            sessions.publish_ruling(self.db, {"ruling_id": "M-BAD", "groups": [
                {"session_id": "S-X", "hearing_ids": []}]})
        with self.assertRaisesRegex(ValueError, "both"):
            sessions.publish_ruling(self.db, {"ruling_id": "M-DUP", "groups": [
                {"session_id": "S-A", "hearing_ids": ["H-10"]},
                {"session_id": "S-B", "hearing_ids": ["H-10", "H-20"]}]})
        with self.assertRaisesRegex(ValueError, "Unknown announcement"):
            sessions.lookup(self.db, {"hearing_id": "H-99"})
        merge_group(self.db, "M-1", "S-1", ["H-10", "H-20"])
        with self.assertRaisesRegex(ValueError, "Unknown session"):
            sessions.split_session(self.db, {"session_id": "S-NOPE"})
        with self.assertRaisesRegex(ValueError, "session_id or hearing_ids"):
            sessions.split_session(self.db, {"ruling_id": "M-2"})

    def test_same_ruling_code_is_idempotent(self):
        payload = {"ruling_id": "M-1", "groups": [{"session_id": "S-1", "hearing_ids": ["H-10", "H-20"]}]}
        first = sessions.publish_ruling(self.db, payload)
        second = sessions.publish_ruling(self.db, payload)
        self.assertEqual(first["ruling_no"], second["ruling_no"])
        self.assertFalse(second["changed"])

    def test_position_and_neighbors_follow_the_session_of_any_member(self):
        merge_group(self.db, "M-1", "S-1", ["H-10", "H-20"], primary_id="H-10")
        # H-20 is a non-primary member; its session is still position 1.
        position = pages.position(self.db, {"hearing_id": "H-20"})
        self.assertEqual(position["position"], 1)
        self.assertEqual(position["session_id"], "S-1")
        neighbors = pages.surrounding(self.db, {"hearing_id": "H-20", "distance": 2})
        self.assertEqual([row["hearing_id"] for row in neighbors["after"]], ["H-30"])
        self.assertEqual(neighbors["before"], [])

    def test_walk_from_split_bookmark_backfills_and_continues(self):
        merge_group(self.db, "M-1", "S-1", ["H-10", "H-20"], primary_id="H-20")
        first = pages.seek(self.db, {"limit": 1})
        bookmark = first["next_cursor"]
        sessions.split_session(self.db, {"ruling_id": "M-2", "session_id": "S-1"})
        walked = pages.walk(self.db, {"cursor": bookmark, "limit": 1})
        self.assertEqual(walked["pages"], [["H-10"], ["H-30"]])
        self.assertTrue(walked["complete"])
        self.assertEqual(walked["duplicates"], [])


class SessionMergeApplicationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "sessions.sqlite3"
        self.app = Application(self.path, workflow.configure, workflow.ACTIONS)
        for hearing_id, start in (("H-10", MORNING), ("H-20", MORNING), ("H-30", AFTERNOON)):
            self.app.dispatch("record_hearing", {
                "hearing_id": hearing_id, "court": "NORTH", "room": "A",
                "track": "claims", "start_at": start, "state": "scheduled",
                "expected_revision": 0})
        self.app.dispatch("publish_edition", {"edition_id": "E-1"})

    def test_action_aliases_and_http_round_trip(self):
        merged, replayed = self.app.dispatch("merge_notices", {
            "session_id": "S-1", "hearing_ids": ["H-10", "H-20"]})
        self.assertFalse(replayed)
        self.assertEqual(merged["group_count"], 1)
        self.assertEqual(merged["ruling_id"], "R-0001")
        found, _ = self.app.dispatch("find_session", {"hearing_id": "H-20"})
        self.assertEqual(found["session_id"], "S-1")
        page, _ = self.app.dispatch("agenda_page", {"limit": 10})
        self.assertEqual([i["hearing_id"] for i in page["items"]], ["H-10", "H-30"])
        split, _ = self.app.dispatch("split_sessions", {"session_id": "S-1"})
        self.assertTrue(split["changed"])
        page, _ = self.app.dispatch("agenda_page", {"limit": 10})
        self.assertEqual([i["hearing_id"] for i in page["items"]], ["H-10", "H-20", "H-30"])

        api = ApiServer(("127.0.0.1", 0), self.app)
        self.addCleanup(api.server_close)
        worker = Thread(target=api.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(api.shutdown)
        conn = HTTPConnection(*api.server_address, timeout=3)
        self.addCleanup(conn.close)
        body = json.dumps({"ruling_id": "M-HTTP", "groups": [
            {"session_id": "S-HTTP", "hearing_ids": ["H-10", "H-20"]}]}).encode()
        conn.request("POST", "/v1/actions/publish_session_ruling", body,
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        payload = json.loads(response.read())
        self.assertEqual(payload["result"]["ruling_id"], "M-HTTP")
        self.assertFalse(payload["replayed"])

    def test_concurrent_rulings_and_pages_stay_consistent(self):
        errors = []

        def writer(index):
            try:
                for step in range(12):
                    self.app.dispatch("merge_sessions", {
                        "ruling_id": f"M-W{index}-{step}",
                        "groups": [{"session_id": "S-LOCK", "hearing_ids": ["H-10", "H-20"]}]})
            except Exception as exc:  # pragma: no cover - recorded for assertion
                errors.append(("writer", index, repr(exc)))

        def reader(index):
            try:
                for _ in range(12):
                    page = self.app.dispatch("agenda_page", {"limit": 2})[0]
                    cursor = page["next_cursor"]
                    hops = 0
                    while cursor and hops < 10:
                        page = self.app.dispatch("agenda_page", {"cursor": cursor})[0]
                        self.assertEqual(page["edition_id"], "E-1")
                        self.assertTrue(all("session_id" in item for item in page["items"]))
                        cursor = page["next_cursor"]
                        hops += 1
            except Exception as exc:  # pragma: no cover - recorded for assertion
                errors.append(("reader", index, repr(exc)))

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(writer, i) for i in range(3)]
            futures += [pool.submit(reader, i) for i in range(5)]
            for future in futures:
                future.result()
        self.assertEqual(errors, [])

        page = self.app.dispatch("agenda_page", {"limit": 10})[0]
        self.assertEqual(len(page["items"]), 2)
        self.assertEqual(page["items"][0]["session_id"], "S-LOCK")
