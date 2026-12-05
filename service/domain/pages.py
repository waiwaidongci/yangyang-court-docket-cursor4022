"""Seek through published notices, or walk a bounded number of cursor pages.

The backbone is still the signed keyset cursor over the edition pinned by the
token: announcement rows always come from that 原版次.  Session identity comes
from the latest merge ruling (最新归并认定); one page builds exactly one ruling
snapshot.  Pages dedupe sessions by 场次 and reconcile a ruling change at the
bookmark so already-shown sessions are skipped while split-out sessions that
have never been displayed are backfilled even when they sort before the
bookmark.
"""
from . import criteria, docket, editions, sessions, tokens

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


def _marker(db, edition, filters, limit, row, ruling_no=0, seen=()):
    return tokens.encode(db, tokens.Cursor(
        edition["edition_id"], filters.digest(), limit, row["start_at"], row["hearing_id"],
        ruling_no, tuple(seen),
    ))


def _session_touches(session, seen):
    return bool(set(session.member_ids) & seen)


def _reconcile(db, edition, filters, marker, current_index, limit):
    """Resolve a bookmark issued under an older determination.

    Reconstruct the announcements the previous chain displayed under the
    bookmark's own ruling, then keep every current session that contains none
    of those announcements.  This skips merged sessions already shown and
    backfills split-out sessions (which may sort before the bookmark).
    """
    old_ruling = sessions.load_ruling(db, marker.ruling_no)
    old_index = sessions.build_index(db, edition, filters, old_ruling)
    end = old_index.position_of_item(marker.hearing_id)
    if end is None:
        end = old_index.position_after_key(marker.start_at, marker.hearing_id)
    if end is None or end < 0:
        displayed = set(marker.seen)
    else:
        displayed = {session.item["hearing_id"] for session in old_index.matching[:end + 1]}
        displayed.update(marker.seen)
    due = [
        session for session in current_index.matching
        if not _session_touches(session, displayed)
    ]
    chosen = due[:limit]
    seen = tuple(sorted(displayed | {session.item["hearing_id"] for session in chosen}))
    return chosen, len(due) > limit, seen


def _seen_page(index, marker, limit):
    """Continue a reconciled chain, skipping sessions whose notices were shown."""
    seen = set(marker.seen)
    pending = [session for session in index.matching if not _session_touches(session, seen)]
    chosen = pending[:limit]
    has_more = len(pending) > limit
    next_seen = tuple(sorted(seen | {session.item["hearing_id"] for session in chosen}))
    return chosen, has_more, next_seen


def seek(db, data):
    edition, filters, limit, marker = _selection(db, data)
    # One determination snapshot for the whole page: concurrent merge commits
    # cannot make a single page mix two rulings.
    ruling = sessions.current_ruling(db)
    index = sessions.build_index(db, edition, filters, ruling)
    next_seen = ()
    if marker is None:
        chosen = index.matching[:limit]
        has_more = len(index.matching) > limit
    elif marker.ruling_no == ruling.ruling_no and marker.seen:
        chosen, has_more, next_seen = _seen_page(index, marker, limit)
    elif marker.ruling_no == ruling.ruling_no:
        position = index.position_of_item(marker.hearing_id)
        if position is None:
            position = index.position_after_key(marker.start_at, marker.hearing_id)
        if position is None or position < 0:
            start = 0
        else:
            start = position + 1
        end = start + limit
        chosen = index.matching[start:end]
        has_more = end < len(index.matching)
    else:
        chosen, has_more, next_seen = _reconcile(db, edition, filters, marker, index, limit)
    items = [session.item for session in chosen]
    next_cursor = None
    if has_more and chosen:
        next_cursor = _marker(db, edition, filters, limit, chosen[-1].item,
                              ruling.ruling_no, next_seen)
    return {
        "edition_id": edition["edition_id"],
        "items": items,
        "has_more": has_more,
        "next_cursor": next_cursor,
        "ruling_no": ruling.ruling_no,
    }


def walk(db, data):
    budget = docket.integer(data.get("max_pages", 10), "max_pages", 1, 20)
    request = {name: value for name, value in data.items() if name != "max_pages"}
    groups = []
    duplicates = set()
    observed = set()
    seen_sessions = set()
    pinned_edition = None
    next_cursor = None
    page = None
    for _ in range(budget):
        page = seek(db, request)
        orders = [(row["start_at"], row["hearing_id"]) for row in page["items"]]
        if groups and page["edition_id"] != pinned_edition:
            raise RuntimeError("Docket traversal switched editions.")
        pinned_edition = page["edition_id"]
        if orders != sorted(set(orders)):
            raise RuntimeError("Docket page order is inconsistent.")
        hearing_ids = [row["hearing_id"] for row in page["items"]]
        session_ids = [row.get("session_id", row["hearing_id"]) for row in page["items"]]
        for session_id in session_ids:
            if session_id in seen_sessions:
                duplicates.add(session_id)
        seen_sessions.update(session_ids)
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
        "session_count": len(seen_sessions),
        "duplicates": sorted(duplicates),
        "next_cursor": next_cursor,
        "complete": next_cursor is None,
    }


def position(db, data):
    edition = editions.load(db, data.get("edition_id"))
    filters = criteria.parse(data.get("filters"))
    record = editions.visible_hearing(db, edition, data.get("hearing_id"))
    ruling = sessions.current_ruling(db)
    index = sessions.build_index(db, edition, filters, ruling)
    session = index.by_hearing.get(record["hearing_id"])
    rank = next((i for i, candidate in enumerate(index.matching) if candidate is session), None)
    if session is None or rank is None:
        return {"edition_id": edition["edition_id"], "hearing_id": record["hearing_id"],
                "position": None}
    return {
        "edition_id": edition["edition_id"],
        "hearing_id": record["hearing_id"],
        "position": rank + 1,
        "start_at": record["start_at"],
        "session_id": session.session_id,
    }


def surrounding(db, data):
    edition = editions.load(db, data.get("edition_id"))
    filters = criteria.parse(data.get("filters"))
    record = editions.visible_hearing(db, edition, data.get("hearing_id"))
    limit = docket.integer(data.get("distance", 3), "distance", 1, 15)
    index = sessions.build_index(db, edition, filters)
    session = index.by_hearing.get(record["hearing_id"])
    rank = next((i for i, candidate in enumerate(index.matching) if candidate is session), None)
    if session is None or rank is None:
        return {
            "edition_id": edition["edition_id"],
            "hearing_id": record["hearing_id"],
            "before": [],
            "after": [],
        }
    before_sessions = index.matching[max(0, rank - limit):rank]
    after_sessions = index.matching[rank + 1:rank + 1 + limit]
    return {
        "edition_id": edition["edition_id"],
        "hearing_id": record["hearing_id"],
        "session_id": session.session_id,
        "before": [session.item for session in before_sessions],
        "after": [session.item for session in after_sessions],
    }


def first_and_last(db, data):
    edition = editions.load(db, data.get("edition_id"))
    filters = criteria.parse(data.get("filters"))
    index = sessions.build_index(db, edition, filters)
    if not index.matching:
        return {"edition_id": edition["edition_id"], "count": 0, "first": None, "last": None}
    return {
        "edition_id": edition["edition_id"],
        "count": len(index.matching),
        "first": index.matching[0].item,
        "last": index.matching[-1].item,
    }
