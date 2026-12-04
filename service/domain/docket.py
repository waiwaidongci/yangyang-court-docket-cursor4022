"""Store public hearing notices as immutable revisions."""
from datetime import datetime, timezone
import re

CODE = re.compile(r"[A-Z0-9][A-Z0-9-]{0,39}\Z")
STATES = ("scheduled", "postponed", "canceled", "heard")
TRACKS = ("claims", "contracts", "housing", "appeals")
TRANSITIONS = {
    "scheduled": frozenset(STATES),
    "postponed": frozenset(("postponed", "scheduled", "canceled")),
    "canceled": frozenset(),
    "heard": frozenset(),
}
FIELDS = ("hearing_id", "court", "room", "track", "start_at", "state")
HISTORY_FIELDS = FIELDS + ("revision", "change_id", "reason")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS docket_history (
            change_id INTEGER PRIMARY KEY,
            hearing_id TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK(revision > 0),
            court TEXT NOT NULL,
            room TEXT NOT NULL,
            track TEXT NOT NULL,
            start_at TEXT NOT NULL,
            state TEXT NOT NULL,
            reason TEXT NOT NULL,
            UNIQUE(hearing_id, revision)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS docket_history_seek ON docket_history(start_at, hearing_id, change_id)")
    db.execute("CREATE INDEX IF NOT EXISTS docket_history_latest ON docket_history(hearing_id, change_id DESC)")


def code(value, field):
    if not isinstance(value, str) or not CODE.fullmatch(value):
        raise ValueError(f"{field} must be an uppercase notice code.")
    return value


def integer(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} must be an integer from {low} through {high}.")
    return value


def timestamp(value, field):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})", value
    ):
        raise ValueError(f"{field} needs an explicit timezone and whole seconds.")
    if value[-1] != "Z" and (int(value[-5:-3]) > 23 or int(value[-2:]) > 59):
        raise ValueError(f"{field} has an invalid timezone offset.")
    try:
        instant = datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"{field} is outside the supported calendar.") from exc
    return instant.isoformat(timespec="seconds").replace("+00:00", "Z")


def reason(value, required):
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 180:
        raise ValueError("A short public reason is required for an updated notice.")
    if not value.strip().isprintable():
        raise ValueError("Public reason contains control characters.")
    return value.strip()


def notice(data):
    result = {field: code(data.get(field), field) for field in ("hearing_id", "court", "room")}
    result["start_at"] = timestamp(data.get("start_at"), "start_at")
    for field, options in (("track", TRACKS), ("state", STATES)):
        value = data.get(field)
        if value not in options:
            raise ValueError(f"{field} must be one of {', '.join(options)}.")
        result[field] = value
    return result


def latest(db, hearing_id):
    return db.execute(
        "SELECT * FROM docket_history WHERE hearing_id=? ORDER BY change_id DESC LIMIT 1",
        (hearing_id,),
    ).fetchone()


def append(db, data):
    item = notice(data)
    before = latest(db, item["hearing_id"])
    expected = integer(data.get("expected_revision"), "expected_revision", 0, 999_999)
    previous_revision = before["revision"] if before is not None else 0
    if expected != previous_revision:
        raise ValueError(f"Expected revision {expected} is stale, current revision is {previous_revision}.")
    if before is None and item["state"] != "scheduled":
        raise ValueError("The first revision must schedule the hearing.")
    if before is not None:
        if item["state"] not in TRANSITIONS[before["state"]]:
            raise ValueError("This hearing transition is prohibited.")
        if item["track"] != before["track"]:
            raise ValueError("Hearing track is fixed for a notice code.")
        room_or_time_changed = any(item[key] != before[key] for key in ("court", "room", "start_at"))
        if room_or_time_changed and item["state"] != "scheduled":
            raise ValueError("A new venue or time requires a scheduled notice.")
        if all(item[field] == before[field] for field in FIELDS):
            raise ValueError("This revision leaves the public notice unchanged.")
    revision = previous_revision + 1
    public_reason = reason(data.get("reason"), before is not None)
    cursor = db.execute(
        "INSERT INTO docket_history(hearing_id, court, room, track, start_at, state, revision, reason)"
        " VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (*[item[key] for key in FIELDS], revision, public_reason),
    )
    return {**item, "revision": revision, "change_id": cursor.lastrowid, "reason": public_reason}


def get_history(db, hearing_id, after_revision=0, limit=25):
    identifier = code(hearing_id, "hearing_id")
    after_revision = integer(after_revision, "after_revision", 0, 999_999)
    limit = integer(limit, "limit", 1, 100)
    if latest(db, identifier) is None:
        raise ValueError("Unknown hearing.")
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM docket_history WHERE hearing_id=? AND revision>? ORDER BY revision LIMIT ?",
        (identifier, after_revision, limit + 1),
    )]
    more = len(rows) > limit
    return {
        "hearing_id": identifier,
        "history": rows[:limit],
        "next_after_revision": rows[limit - 1]["revision"] if more else None,
    }


def scheduled_conflicts(db, court, from_at, until_at):
    court = code(court, "court")
    lower = timestamp(from_at, "from_at")
    upper = timestamp(until_at, "until_at")
    if lower >= upper:
        raise ValueError("The conflict window must advance in time.")
    rows = db.execute(
        """
        WITH current AS (
            SELECT hearing_id, MAX(change_id) AS latest FROM docket_history GROUP BY hearing_id
        )
        SELECT notice.room, notice.start_at, GROUP_CONCAT(notice.hearing_id, ',') AS hearing_ids
        FROM current JOIN docket_history AS notice ON notice.change_id=current.latest
        WHERE notice.court=? AND notice.state='scheduled' AND notice.start_at>=? AND notice.start_at<?
        GROUP BY notice.room, notice.start_at HAVING COUNT(*)>1 ORDER BY notice.start_at, notice.room
        """, (court, lower, upper),
    )
    conflicts = [
        {"room": row["room"], "start_at": row["start_at"], "hearing_ids": sorted(row["hearing_ids"].split(","))}
        for row in rows
    ]
    return {"court": court, "conflict_count": len(conflicts), "conflicts": conflicts}
