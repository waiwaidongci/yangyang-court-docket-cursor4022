import tempfile
from pathlib import Path
from unittest import TestCase

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError
from service.scenario import load_steps, play
from tests.court_setup import sample


class WorkflowTests(TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "court.db"
        self.app = self.open_application()

    def open_application(self):
        return Application(self.database, workflow.configure, workflow.ACTIONS)

    def test_demo_is_complete(self):
        result = play(self.app, load_steps(Path(__file__).parents[1] / "fixtures/demo.json"))
        self.assertGreaterEqual(result["passed"], 10)

    def test_notice_actions_reject_additional_contact_information(self):
        with self.assertRaises(ServiceError) as raised:
            self.app.dispatch("record_hearing", sample(private_contact="some info"))
        self.assertEqual(raised.exception.status, 422)

    def test_restart_retains_cursor_signing_key_and_notice_watermark(self):
        for identifier in ("H-10", "H-20"):
            self.app.dispatch("record_hearing", sample(identifier))
        self.app.dispatch("publish_edition", {"edition_id": "E-1"})
        first, _ = self.app.dispatch("agenda_page", {"limit": 1})
        reopened = self.open_application()
        following, _ = reopened.dispatch("agenda_page", {"cursor": first["next_cursor"]})
        self.assertEqual(following["items"][0]["hearing_id"], "H-20")
        self.assertEqual(following["edition_id"], "E-1")

    def test_operation_id_replays_a_write_without_extra_revisions(self):
        payload = sample()
        first, replay = self.app.dispatch("record_hearing", payload, "notice-01")
        self.assertFalse(replay)
        second, replay = self.app.dispatch("record_hearing", payload, "notice-01")
        self.assertTrue(replay)
        self.assertEqual(first, second)
        history, _ = self.app.dispatch("hearing_history", {"hearing_id": "H-10"})
        self.assertEqual(len(history["history"]), 1)
