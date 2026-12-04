"""Normalize filters and compute counts from one published edition."""
import hashlib
import json
from dataclasses import dataclass

from . import docket, editions

FILTERS = ("courts", "rooms", "tracks", "states", "from_at", "until_at")
DIMENSIONS = {"courts": "court", "rooms": "room", "tracks": "track", "states": "state"}
DEFAULT_STATES = ("scheduled",)


def _set(raw, field, options=None):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 20:
        raise ValueError(f"{field} must have between 1 and 20 selections.")
    if options is None:
        cleaned = [docket.code(value, field) for value in raw]
    else:
        if any(value not in options for value in raw):
            raise ValueError(f"{field} has an unknown selection.")
        cleaned = raw
    return tuple(sorted(set(cleaned)))


@dataclass(frozen=True)
class Filters:
    courts: tuple
    rooms: tuple
    tracks: tuple
    states: tuple
    from_at: str | None
    until_at: str | None

    def digest(self):
        payload = {field: getattr(self, field) for field in FILTERS}
        encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        return hashlib.sha256(encoded).hexdigest()

    def where(self, omit=None):
        predicates, values = [], []
        for label, column in DIMENSIONS.items():
            selected = getattr(self, label)
            if label != omit and selected:
                placeholders = ",".join(["?"] * len(selected))
                predicates.append(f"{column} IN ({placeholders})")
                values.extend(selected)
        if self.from_at is not None:
            predicates.append("start_at >= ?")
            values.append(self.from_at)
        if self.until_at is not None:
            predicates.append("start_at < ?")
            values.append(self.until_at)
        return (" WHERE " + " AND ".join(predicates) if predicates else ""), tuple(values)


def parse(raw=None):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("filters must be an object.")
    unknown = set(raw) - set(FILTERS)
    if unknown:
        raise ValueError(f"Unknown hearing filters: {', '.join(sorted(unknown))}.")
    values = {}
    options = {"courts": None, "rooms": None, "tracks": docket.TRACKS, "states": docket.STATES}
    for field, allowed in options.items():
        if field in raw:
            values[field] = _set(raw[field], field, allowed)
        else:
            values[field] = DEFAULT_STATES if field == "states" else ()
    for field in ("from_at", "until_at"):
        values[field] = docket.timestamp(raw[field], field) if field in raw else None
    start, end = values["from_at"], values["until_at"]
    if start is not None and end is not None and start >= end:
        raise ValueError("The time filter must have a nonempty interval.")
    return Filters(**values)


def _facet(db, edition, filters, label, limit):
    column = DIMENSIONS[label]
    where, params = filters.where(omit=label)
    rows = db.execute(
        f"SELECT {column} AS value, COUNT(*) AS count FROM ({editions.VIEW})"
        f"{where} GROUP BY {column} ORDER BY count DESC, value LIMIT ?",
        (edition["watermark"], *params, limit + 1),
    ).fetchall()
    return {
        "options": [dict(row) for row in rows[:limit]],
        "truncated": len(rows) > limit,
    }


def describe(db, edition, filters, names, limit):
    if not isinstance(names, list) or not names or len(names) > len(DIMENSIONS):
        raise ValueError("facets must be a nonempty list of dimensions.")
    if any(not isinstance(name, str) or name not in DIMENSIONS for name in names):
        raise ValueError("Unknown facet dimension.")
    if len(set(names)) != len(names):
        raise ValueError("Facet dimensions must be unique.")
    limit = docket.integer(limit, "bucket_limit", 1, 50)
    where, params = filters.where()
    count = db.execute("SELECT COUNT(*) FROM (" + editions.VIEW + ")" + where,
                       (edition["watermark"], *params)).fetchone()[0]
    return {
        "edition_id": edition["edition_id"],
        "matching_count": count,
        "facets": {name: _facet(db, edition, filters, name, limit) for name in names},
    }


def daily_counts(db, edition, filters, limit):
    limit = docket.integer(limit, "day_limit", 1, 100)
    where, params = filters.where()
    rows = db.execute(
        "SELECT substr(start_at, 1, 10) AS day, COUNT(*) AS count FROM (" + editions.VIEW + ")" +
        where + " GROUP BY day ORDER BY day LIMIT ?",
        (edition["watermark"], *params, limit + 1),
    ).fetchall()
    return {
        "edition_id": edition["edition_id"],
        "days": [dict(row) for row in rows[:limit]],
        "truncated": len(rows) > limit,
    }


def court_agenda(db, edition, filters, threshold, limit):
    threshold = docket.integer(threshold, "minimum_per_day", 1, 100)
    limit = docket.integer(limit, "limit", 1, 100)
    where, params = filters.where()
    rows = db.execute(
        "SELECT court, substr(start_at, 1, 10) AS day, COUNT(*) AS notices, "
        "MIN(start_at) AS earliest, MAX(start_at) AS latest FROM (" + editions.VIEW + ")" +
        where + " GROUP BY court, day HAVING notices>=? ORDER BY day, court LIMIT ?",
        (edition["watermark"], *params, threshold, limit + 1),
    ).fetchall()
    return {
        "edition_id": edition["edition_id"],
        "schedule": [dict(row) for row in rows[:limit]],
        "truncated": len(rows) > limit,
    }
