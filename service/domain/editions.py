"""Publish monotonically ordered views and compare notice revisions between them."""
from . import docket

VIEW = """
    SELECT h.* FROM docket_history AS h
    INNER JOIN (
        SELECT hearing_id, MAX(change_id) AS change_id
        FROM docket_history
        WHERE change_id <= ?
        GROUP BY hearing_id
    ) AS visible ON visible.change_id=h.change_id
"""
CHANGES = """
    WITH previous AS (SELECT hearing_id, MAX(change_id) AS change_id
                      FROM docket_history WHERE change_id <= ? GROUP BY hearing_id),
         current AS (SELECT hearing_id, MAX(change_id) AS change_id
                     FROM docket_history WHERE change_id <= ? GROUP BY hearing_id)
    SELECT current.hearing_id, previous.change_id AS before_change, current.change_id AS after_change
    FROM current LEFT JOIN previous USING(hearing_id)
    WHERE (previous.change_id IS NULL OR previous.change_id != current.change_id)
"""


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS docket_edition (
            edition_no INTEGER PRIMARY KEY,
            edition_id TEXT NOT NULL UNIQUE,
            parent_id TEXT REFERENCES docket_edition(edition_id),
            watermark INTEGER NOT NULL UNIQUE,
            published_count INTEGER NOT NULL
        )
    """)


def head(db):
    row = db.execute("SELECT * FROM docket_edition ORDER BY edition_no DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def load(db, edition_id=None):
    if edition_id is None:
        selected = head(db)
    else:
        identifier = docket.code(edition_id, "edition_id")
        row = db.execute("SELECT * FROM docket_edition WHERE edition_id=?", (identifier,)).fetchone()
        selected = dict(row) if row else None
    if selected is None:
        raise ValueError("Docket edition is unavailable.")
    return selected


def publish(db, data):
    identifier = docket.code(data.get("edition_id"), "edition_id")
    parent_id = data.get("parent_id")
    if parent_id is not None:
        docket.code(parent_id, "parent_id")
    current = head(db)
    current_id = current["edition_id"] if current else None
    if parent_id != current_id:
        raise ValueError("The publication base must be the current edition.")
    if db.execute("SELECT 1 FROM docket_edition WHERE edition_id=?", (identifier,)).fetchone():
        raise ValueError("Edition code already exists.")
    newest = db.execute("SELECT COALESCE(MAX(change_id), 0) FROM docket_history").fetchone()[0]
    if newest <= (current["watermark"] if current else 0):
        raise ValueError("An edition requires at least one unpublished hearing revision.")
    count = db.execute("SELECT COUNT(*) FROM docket_history WHERE change_id<=? AND revision=1", (newest,)).fetchone()[0]
    db.execute("INSERT INTO docket_edition(edition_id,parent_id,watermark,published_count) VALUES(?,?,?,?)",
               (identifier, parent_id, newest, count))
    return load(db, identifier)


def inventory(db, after_edition, limit):
    limit = docket.integer(limit, "limit", 1, 100)
    after_no = 0 if after_edition is None else load(db, after_edition)["edition_no"]
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM docket_edition WHERE edition_no>? ORDER BY edition_no LIMIT ?",
        (after_no, limit + 1),
    )]
    current = head(db)
    return {
        "editions": rows[:limit],
        "head": current["edition_id"] if current else None,
        "next_after_edition": rows[limit - 1]["edition_id"] if len(rows) > limit else None,
    }


def visible_hearing(db, edition, hearing_id):
    identifier = docket.code(hearing_id, "hearing_id")
    row = db.execute(
        "SELECT * FROM docket_history WHERE hearing_id=? AND change_id<=? ORDER BY change_id DESC LIMIT 1",
        (identifier, edition["watermark"]),
    ).fetchone()
    if row is None:
        raise ValueError("Hearing was not published in this edition.")
    return dict(row)


def _get_change(db, change_id):
    if change_id is None:
        return None
    return dict(db.execute("SELECT * FROM docket_history WHERE change_id=?", (change_id,)).fetchone())


def _describe(db, row):
    previous = _get_change(db, row["before_change"])
    current = _get_change(db, row["after_change"])
    fields = ("court", "room", "track", "start_at", "state")
    return {
        "hearing_id": row["hearing_id"],
        "kind": "updated" if previous else "added",
        "before_revision": previous["revision"] if previous else None,
        "after_revision": current["revision"],
        "changed_fields": [field for field in fields if previous is None or previous[field] != current[field]],
    }


def compare(db, *, previous_id, current_id, after=None, limit=25):
    if previous_id is None or current_id is None:
        raise ValueError("Both comparison editions are required.")
    previous, current = load(db, previous_id), load(db, current_id)
    if previous["edition_no"] >= current["edition_no"]:
        raise ValueError("Comparison edition order must be oldest first.")
    after = "" if after is None else docket.code(after, "after")
    limit = docket.integer(limit, "limit", 1, 100)
    base_values = (previous["watermark"], current["watermark"])
    count = db.execute("SELECT COUNT(*) FROM (" + CHANGES + ")", base_values).fetchone()[0]
    rows = list(db.execute(
        CHANGES + " AND current.hearing_id>? ORDER BY current.hearing_id LIMIT ?",
        (*base_values, after, limit + 1),
    ))
    return {
        "previous_edition": previous["edition_id"],
        "current_edition": current["edition_id"],
        "changed_count": count,
        "changes": [_describe(db, row) for row in rows[:limit]],
        "next_after": rows[limit - 1]["hearing_id"] if len(rows) > limit else None,
    }


def pending(db):
    edition = head(db)
    watermark = edition["watermark"] if edition else 0
    total = db.execute(
        "SELECT COUNT(*) AS revisions, COUNT(DISTINCT hearing_id) AS notices, MAX(change_id) AS most_recent "
        "FROM docket_history WHERE change_id>?",
        (watermark,),
    ).fetchone()
    return {"head": edition["edition_id"] if edition else None, **dict(total)}
