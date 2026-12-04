from sqlite3 import Row, connect
from unittest import TestCase

from service.domain import docket, editions, workflow

DAY = "2027-01-10"
MORNING = DAY + "T09:00:00Z"
AFTERNOON = DAY + "T15:00:00Z"


def sample(hearing_id="H-10", **changes):
    return {
        "hearing_id": hearing_id,
        "court": "NORTH",
        "room": "A",
        "track": "claims",
        "start_at": MORNING,
        "state": "scheduled",
        "expected_revision": 0,
        **changes,
    }


class CourtCase(TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.db.row_factory = Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.addCleanup(self.db.close)
        workflow.configure(self.db)

    def add(self, hearing_id="H-10", **changes):
        return docket.append(self.db, sample(hearing_id, **changes))

    def publish(self, identifier="E-1", parent=None):
        return editions.publish(self.db, {"edition_id": identifier, "parent_id": parent})
