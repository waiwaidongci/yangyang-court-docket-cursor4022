"""Seek through published notices, or walk a bounded number of cursor pages."""
from . import criteria, docket, editions, tokens

PUBLIC_FIELDS = ("hearing_id", "court", "room", "track", "start_at", "state", "revision")


def _limit(data, default=None):
    if "limit" not in data:
        return default
    return docket.integer(data["limit"], "limit", 1, 100)


def _selection(db, data):
    filters = criteria.parse(data.get("filters"))
    edition_id = data.get("edition_id")
    if "cursor" in data:
        marker = tokens.resume(db, data["cursor"], edition_id, filters, _limit(data))
        return editions.load(db, marker.edition_id), filters, marker.limit, marker
    return editions.load(db, edition_id), filters, _limit(data, 25), None


def _page_query(db, edition, filters, limit, anchor):
    where, params = filters.where()
    if anchor is not None:
        condition = " AND " if where else " WHERE "
        where += condition + "(start_at, hearing_id) > (?, ?)"
        params += (anchor.start_at, anchor.hearing_id)
    sql = ("SELECT " + ", ".join(PUBLIC_FIELDS) + " FROM (" + editions.VIEW + ")" + where +
           " ORDER BY start_at, hearing_id LIMIT ?")
    rows = db.execute(sql, (edition["watermark"], *params, limit + 1))
    return [dict(row) for row in rows]


def _marker(db, edition, filters, limit, row):
    return tokens.encode(db, tokens.Cursor(
        edition["edition_id"], filters.digest(), limit, row["start_at"], row["hearing_id"],
    ))


def seek(db, data):
    edition, filters, limit, anchor = _selection(db, data)
    rows = _page_query(db, edition, filters, limit, anchor)
    has_more = len(rows) > limit
    return {
        "edition_id": edition["edition_id"],
        "items": rows[:limit],
        "has_more": has_more,
        "next_cursor": _marker(db, edition, filters, limit, rows[limit - 1]) if has_more else None,
    }


def walk(db, data):
    budget = docket.integer(data.get("max_pages", 10), "max_pages", 1, 20)
    request = {name: value for name, value in data.items() if name != "max_pages"}
    groups = []
    previous_key = None
    duplicates = set()
    observed = set()
    pinned_edition = None
    next_cursor = None
    for _ in range(budget):
        page = seek(db, request)
        orders = [(row["start_at"], row["hearing_id"]) for row in page["items"]]
        if orders and previous_key is not None and orders[0] <= previous_key:
            raise RuntimeError("Docket page order did not advance.")
        if groups and page["edition_id"] != pinned_edition:
            raise RuntimeError("Docket traversal switched editions.")
        pinned_edition = page["edition_id"]
        if orders != sorted(set(orders)):
            raise RuntimeError("Docket page order is inconsistent.")
        if orders:
            previous_key = orders[-1]
        hearing_ids = [row["hearing_id"] for row in page["items"]]
        duplicates.update(observed.intersection(hearing_ids))
        observed.update(hearing_ids)
        groups.append(hearing_ids)
        next_cursor = page["next_cursor"]
        if next_cursor is None:
            break
        request["cursor"] = next_cursor
    return {
        "edition_id": page["edition_id"],
        "pages": groups,
        "hearing_count": len(observed),
        "duplicates": sorted(duplicates),
        "next_cursor": next_cursor,
        "complete": next_cursor is None,
    }


def position(db, data):
    edition = editions.load(db, data.get("edition_id"))
    filters = criteria.parse(data.get("filters"))
    record = editions.visible_hearing(db, edition, data.get("hearing_id"))
    where, params = filters.where()
    condition = " AND " if where else " WHERE "
    base = " FROM (" + editions.VIEW + ")" + where + condition
    exists = db.execute("SELECT COUNT(*)" + base + "hearing_id=?",
                        (edition["watermark"], *params, record["hearing_id"])).fetchone()[0]
    if not exists:
        return {"edition_id": edition["edition_id"], "hearing_id": record["hearing_id"], "position": None}
    read_order = (record["start_at"], record["hearing_id"])
    rank = db.execute("SELECT COUNT(*)" + base + "(start_at, hearing_id) <= (?, ?)",
                      (edition["watermark"], *params, *read_order)).fetchone()[0]
    return {
        "edition_id": edition["edition_id"],
        "hearing_id": record["hearing_id"],
        "position": rank,
        "start_at": record["start_at"],
    }


def surrounding(db, data):
    edition = editions.load(db, data.get("edition_id"))
    filters = criteria.parse(data.get("filters"))
    record = editions.visible_hearing(db, edition, data.get("hearing_id"))
    limit = docket.integer(data.get("distance", 3), "distance", 1, 15)
    where, params = filters.where()
    condition = " AND " if where else " WHERE "
    base = "SELECT " + ", ".join(PUBLIC_FIELDS) + " FROM (" + editions.VIEW + ")" + where + condition
    values = (edition["watermark"], *params, record["start_at"], record["hearing_id"], limit)
    before = db.execute(base + "(start_at, hearing_id) < (?, ?) ORDER BY start_at DESC, hearing_id DESC LIMIT ?", values)
    after = db.execute(base + "(start_at, hearing_id) > (?, ?) ORDER BY start_at, hearing_id LIMIT ?", values)
    return {
        "edition_id": edition["edition_id"],
        "hearing_id": record["hearing_id"],
        "before": [dict(row) for row in reversed(before.fetchall())],
        "after": [dict(row) for row in after],
    }


def first_and_last(db, data):
    edition = editions.load(db, data.get("edition_id"))
    filters = criteria.parse(data.get("filters"))
    where, params = filters.where()
    base = " FROM (" + editions.VIEW + ")" + where
    values = (edition["watermark"], *params)
    total = db.execute("SELECT COUNT(*)" + base, values).fetchone()[0]
    if not total:
        return {"edition_id": edition["edition_id"], "count": 0, "first": None, "last": None}
    select = "SELECT " + ", ".join(PUBLIC_FIELDS) + base
    first = db.execute(select + " ORDER BY start_at, hearing_id LIMIT 1", values).fetchone()
    last = db.execute(select + " ORDER BY start_at DESC, hearing_id DESC LIMIT 1", values).fetchone()
    return {"edition_id": edition["edition_id"], "count": total, "first": dict(first), "last": dict(last)}
