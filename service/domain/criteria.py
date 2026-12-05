"""Normalize filters and compute counts from one published edition."""
import hashlib
import json
from dataclasses import dataclass

from . import docket, editions, sessions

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

    def matches(self, row):
        """Python-side equivalent of :meth:`where` for one canonical notice row."""
        for label, column in DIMENSIONS.items():
            selected = getattr(self, label)
            if selected and row.get(column) not in selected:
                return False
        # Stored timestamps are canonical UTC (``...Z``), so lexical order is
        # chronological and the half-open interval matches the SQL predicates.
        if self.from_at is not None and row["start_at"] < self.from_at:
            return False
        if self.until_at is not None and not row["start_at"] < self.until_at:
            return False
        return True

    def without_dimension(self, label):
        values = {field: getattr(self, field) for field in FILTERS}
        values[label] = ()
        return Filters(**values)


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


def _session_index(db, edition, filters, ruling=None):
    return sessions.build_index(db, edition, filters, ruling)


def _bucket_counts(index, column):
    counts = {}
    for session in index.matching:
        value = session.item[column]
        counts[value] = counts.get(value, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def describe(db, edition, filters, names, limit):
    if not isinstance(names, list) or not names or len(names) > len(DIMENSIONS):
        raise ValueError("facets must be a nonempty list of dimensions.")
    if any(not isinstance(name, str) or name not in DIMENSIONS for name in names):
        raise ValueError("Unknown facet dimension.")
    if len(set(names)) != len(names):
        raise ValueError("Facet dimensions must be unique.")
    limit = docket.integer(limit, "bucket_limit", 1, 50)
    ruling = sessions.current_ruling(db)
    index = _session_index(db, edition, filters, ruling)
    result = {
        "edition_id": edition["edition_id"],
        "matching_count": len(index.matching),
        "facets": {},
    }
    for name in names:
        # A dimension facet keeps every other filter (including the other
        # facet selections) but ignores the dimension being bucketed.
        facet_filters = filters.without_dimension(name)
        facet_index = _session_index(db, edition, facet_filters, ruling)
        ordered = _bucket_counts(facet_index, DIMENSIONS[name])
        window = ordered[:limit + 1]
        result["facets"][name] = {
            "options": [{"value": value, "count": count} for value, count in window[:limit]],
            "truncated": len(window) > limit,
        }
    return result


def daily_counts(db, edition, filters, limit):
    limit = docket.integer(limit, "day_limit", 1, 100)
    index = _session_index(db, edition, filters)
    counts = {}
    for session in index.matching:
        day = session.item["start_at"][:10]
        counts[day] = counts.get(day, 0) + 1
    ordered = sorted(counts.items())
    window = ordered[:limit + 1]
    return {
        "edition_id": edition["edition_id"],
        "days": [{"day": day, "count": count} for day, count in window[:limit]],
        "truncated": len(window) > limit,
    }


def court_agenda(db, edition, filters, threshold, limit):
    threshold = docket.integer(threshold, "minimum_per_day", 1, 100)
    limit = docket.integer(limit, "limit", 1, 100)
    index = _session_index(db, edition, filters)
    groups = {}
    for session in index.matching:
        row = session.item
        key = (row["court"], row["start_at"][:10])
        bucket = groups.setdefault(key, {"notices": 0, "earliest": row["start_at"],
                                        "latest": row["start_at"]})
        bucket["notices"] += 1
        bucket["earliest"] = min(bucket["earliest"], row["start_at"])
        bucket["latest"] = max(bucket["latest"], row["start_at"])
    rows = [
        {"court": court, "day": day, "notices": bucket["notices"],
         "earliest": bucket["earliest"], "latest": bucket["latest"]}
        for (court, day), bucket in groups.items()
        if bucket["notices"] >= threshold
    ]
    rows.sort(key=lambda row: (row["day"], row["court"]))
    window = rows[:limit + 1]
    return {
        "edition_id": edition["edition_id"],
        "schedule": window[:limit],
        "truncated": len(window) > limit,
    }
