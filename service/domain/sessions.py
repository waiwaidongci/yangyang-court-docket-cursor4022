"""Merge several public notice codes (公告编号) into one court session (场次).

A *ruling* (归并认定) is an immutable, versioned determination of which notice
codes denote the same court session.  The latest ruling supplies session
identity for agenda reads; the edition pinned by a cursor still supplies the
notice rows themselves (原版次).  Every read builds one ruling snapshot and
uses it for the whole page, so a merge committing concurrently cannot split a
single page across two determinations.

Notices that no ruling groups are their own singleton sessions, which keeps
the pre-merge behaviour byte-for-byte unchanged.
"""
from dataclasses import dataclass

from . import docket, editions

PUBLIC_FIELDS = ("hearing_id", "court", "room", "track", "start_at", "state", "revision")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS docket_session_ruling (
            ruling_no INTEGER PRIMARY KEY AUTOINCREMENT,
            ruling_id TEXT NOT NULL UNIQUE,
            parent_ruling_id TEXT,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS docket_session_group (
            ruling_no INTEGER NOT NULL REFERENCES docket_session_ruling(ruling_no),
            session_id TEXT NOT NULL,
            primary_id TEXT NOT NULL,
            group_position INTEGER NOT NULL,
            PRIMARY KEY (ruling_no, session_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS docket_session_member (
            ruling_no INTEGER NOT NULL REFERENCES docket_session_ruling(ruling_no),
            session_id TEXT NOT NULL,
            hearing_id TEXT NOT NULL,
            member_position INTEGER NOT NULL,
            PRIMARY KEY (ruling_no, hearing_id)
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS docket_session_member_group "
        "ON docket_session_member(ruling_no, session_id, member_position)"
    )


@dataclass(frozen=True)
class Group:
    """One session in a ruling: the original announcement and its number list."""

    session_id: str
    primary_id: str
    hearing_ids: tuple[str, ...]

    def mapping(self):
        return {hearing_id: self for hearing_id in self.hearing_ids}


@dataclass(frozen=True)
class Ruling:
    ruling_no: int
    ruling_id: str
    groups: tuple[Group, ...]
    note: str = ""

    def session_of(self, hearing_id):
        for group in self.groups:
            if hearing_id in group.hearing_ids:
                return group
        return None

    def mapping(self):
        mapping = {}
        for group in self.groups:
            mapping.update(group.mapping())
        return mapping

    def as_dict(self):
        return {
            "ruling_no": self.ruling_no,
            "ruling_id": self.ruling_id or None,
            "note": self.note,
            "groups": [
                {
                    "session_id": group.session_id,
                    "primary_id": group.primary_id,
                    "hearing_ids": list(group.hearing_ids),
                }
                for group in self.groups
            ],
        }


def _code(value, field):
    return docket.code(value, field)


def _next_ruling_no(db):
    return db.execute("SELECT COALESCE(MAX(ruling_no), 0) + 1 FROM docket_session_ruling").fetchone()[0]


def current_ruling(db):
    row = db.execute(
        "SELECT * FROM docket_session_ruling ORDER BY ruling_no DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return Ruling(0, "", ())
    return load_ruling(db, row["ruling_no"], row=dict(row))


def load_ruling(db, ruling_no, row=None):
    if not ruling_no:
        return Ruling(0, "", ())
    if row is None:
        row = db.execute(
            "SELECT * FROM docket_session_ruling WHERE ruling_no=?", (ruling_no,)
        ).fetchone()
    if row is None:
        # A cursor always references a ruling this database issued; treat a
        # missing lineage as the empty (identity) determination defensively.
        return Ruling(0, "", ())
    group_rows = db.execute(
        "SELECT * FROM docket_session_group WHERE ruling_no=? ORDER BY group_position",
        (ruling_no,),
    ).fetchall()
    groups = []
    for group_row in group_rows:
        member_rows = db.execute(
            "SELECT hearing_id FROM docket_session_member WHERE ruling_no=? AND session_id=? "
            "ORDER BY member_position",
            (ruling_no, group_row["session_id"]),
        ).fetchall()
        groups.append(Group(
            group_row["session_id"],
            group_row["primary_id"],
            tuple(member["hearing_id"] for member in member_rows),
        ))
    return Ruling(row["ruling_no"], row["ruling_id"], tuple(groups), row["note"] or "")


def _signature(groups):
    return tuple(sorted(
        (group.session_id, group.primary_id, tuple(group.hearing_ids)) for group in groups
    ))


def _parse_group(raw, position):
    if not isinstance(raw, dict):
        raise ValueError("Each session group must be an object.")
    session_id = raw.get("session_id") or raw.get("session") or raw.get("group_id")
    session_id = _code(session_id, "session_id")
    raw_ids = (
        raw.get("hearing_ids") or raw.get("notice_ids") or raw.get("members") or raw.get("codes")
    )
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ValueError(f"Session {session_id} needs at least one announcement number.")
    ids = []
    for value in raw_ids:
        code = _code(value, "hearing_id")
        if code not in ids:
            ids.append(code)
    primary = (
        raw.get("primary_id") or raw.get("original_id") or raw.get("primary")
        or raw.get("original_hearing_id") or ids[0]
    )
    primary = _code(primary, "primary_id")
    if primary not in ids:
        # The designated original is always part of the session's number set.
        ids.insert(0, primary)
    return Group(session_id, primary, tuple(ids)), position


def _parse_snapshot_groups(raw_groups):
    if not isinstance(raw_groups, list) or not raw_groups:
        raise ValueError("groups must be a nonempty list of session objects.")
    groups, seen_sessions, seen_notices = [], set(), {}
    for position, raw in enumerate(raw_groups):
        group, _ = _parse_group(raw, position)
        if group.session_id in seen_sessions:
            raise ValueError(f"Duplicate session code: {group.session_id}.")
        seen_sessions.add(group.session_id)
        for hearing_id in group.hearing_ids:
            if hearing_id in seen_notices:
                raise ValueError(
                    f"Announcement {hearing_id} belongs to both "
                    f"{seen_notices[hearing_id]} and {group.session_id}."
                )
            seen_notices[hearing_id] = group.session_id
        groups.append(group)
    return tuple(groups)


def _persist(db, ruling_id, groups, note="", parent_id=None):
    ruling_no = _next_ruling_no(db)
    if not ruling_id:
        ruling_id = f"R-{ruling_no:04d}"
    ruling_id = _code(ruling_id, "ruling_id")
    existing = db.execute(
        "SELECT ruling_no FROM docket_session_ruling WHERE ruling_id=?", (ruling_id,)
    ).fetchone()
    if existing is not None:
        old = load_ruling(db, existing["ruling_no"])
        if _signature(old.groups) != _signature(groups):
            raise ValueError("Ruling code already exists with different session groups.")
        return old, False
    if parent_id is not None:
        parent_id = _code(parent_id, "parent_ruling_id")
        if db.execute(
            "SELECT 1 FROM docket_session_ruling WHERE ruling_id=?", (parent_id,)
        ).fetchone() is None:
            raise ValueError("Parent ruling is unavailable.")
    db.execute(
        "INSERT INTO docket_session_ruling(ruling_no, ruling_id, parent_ruling_id, note) "
        "VALUES(?,?,?,?)",
        (ruling_no, ruling_id, parent_id, note or ""),
    )
    for position, group in enumerate(groups):
        db.execute(
            "INSERT INTO docket_session_group(ruling_no, session_id, primary_id, group_position) "
            "VALUES(?,?,?,?)",
            (ruling_no, group.session_id, group.primary_id, position),
        )
        for member_position, hearing_id in enumerate(group.hearing_ids):
            db.execute(
                "INSERT INTO docket_session_member(ruling_no, session_id, hearing_id, member_position) "
                "VALUES(?,?,?,?)",
                (ruling_no, group.session_id, hearing_id, member_position),
            )
    return load_ruling(db, ruling_no), True


def _payload_ruling_fields(data, *names):
    for name in names:
        value = data.get(name)
        if value is not None:
            return value
    return None


def publish_ruling(db, data):
    """Declare a merge determination.

    With ``groups`` the payload is a full determination snapshot (the listed
    merge groups replace the previous ones; unlisted notices stay singleton).
    Otherwise a single ``session_id`` plus announcement numbers upserts one
    group into the current determination.
    """
    note = data.get("note") or data.get("reason") or ""
    if not isinstance(note, str) or len(note.strip()) > 180:
        raise ValueError("A ruling note must be a short string of at most 180 characters.")
    ruling_id = _payload_ruling_fields(
        data, "ruling_id", "merge_id", "determination_id", "version_id", "ruling_code"
    )
    parent_id = _payload_ruling_fields(data, "parent_ruling_id", "parent_id")
    raw_groups = _payload_ruling_fields(
        data, "groups", "groupings", "session_groups", "merges", "sessions"
    )
    if raw_groups is not None:
        groups = _parse_snapshot_groups(raw_groups)
    else:
        raw_ids = _payload_ruling_fields(
            data, "hearing_ids", "notice_ids", "members", "codes"
        )
        session_id = _payload_ruling_fields(
            data, "session_id", "session", "group_id", "session_code"
        )
        if raw_ids is None and session_id is None:
            raise ValueError(
                "Provide groups, or session_id together with hearing_ids to merge notices."
            )
        current = current_ruling(db)
        merged = {group.session_id: group for group in current.groups}
        if session_id is None:
            session_id = f"S-{_next_ruling_no(db):04d}"
        session_id = _code(session_id, "session_id")
        raw_group = {"session_id": session_id}
        if raw_ids is not None:
            raw_group["hearing_ids"] = raw_ids
        else:
            # A session code alone re-declares an existing group unchanged.
            existing = merged.get(session_id)
            if existing is None:
                raise ValueError(f"Unknown session: {session_id}.")
            raw_group["hearing_ids"] = list(existing.hearing_ids)
        for primary_name in ("primary_id", "original_id", "primary", "original_hearing_id"):
            if data.get(primary_name) is not None:
                raw_group["primary_id"] = data[primary_name]
                break
        new_group, _ = _parse_group(raw_group, 0)
        # A notice can belong to at most one session in a determination.
        for other_id in list(new_group.hearing_ids):
            for sid, group in list(merged.items()):
                if sid == new_group.session_id:
                    continue
                remaining = tuple(hid for hid in group.hearing_ids if hid != other_id)
                if len(remaining) != len(group.hearing_ids):
                    primary = group.primary_id if group.primary_id in remaining else remaining[0]
                    merged[sid] = Group(sid, primary, remaining)
        merged[new_group.session_id] = new_group
        groups = tuple(merged.values())
    ruling, created = _persist(db, ruling_id, groups, note.strip(), parent_id)
    result = ruling.as_dict()
    result.update({
        "version": ruling.ruling_no,
        "merge_version": ruling.ruling_no,
        "determination_no": ruling.ruling_no,
        "group_count": len(ruling.groups),
        "changed": created,
        "action": "merge",
    })
    return result


# Descriptive aliases for the write entry point.
merge = publish_ruling
merge_sessions = publish_ruling
merge_notices = publish_ruling
merge_hearings = publish_ruling
record_merge = publish_ruling
publish_merge = publish_ruling
publish_session_ruling = publish_ruling
record_session_merge = publish_ruling


def split_session(db, data):
    """Split a session: remove a whole group or pull listed numbers out."""
    note = data.get("note") or data.get("reason") or ""
    ruling_id = _payload_ruling_fields(
        data, "ruling_id", "merge_id", "determination_id", "version_id"
    )
    parent_id = _payload_ruling_fields(data, "parent_ruling_id", "parent_id")
    session_id = _payload_ruling_fields(data, "session_id", "session", "group_id")
    raw_ids = _payload_ruling_fields(data, "hearing_ids", "notice_ids", "members", "codes")
    current = current_ruling(db)
    if not current.groups:
        raise ValueError("There is no merged session to split.")
    groups = list(current.groups)
    if raw_ids is not None:
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValueError("hearing_ids must be a nonempty list.")
        removed = {_code(value, "hearing_id") for value in raw_ids}
        rebuilt = []
        for group in groups:
            remaining = tuple(hid for hid in group.hearing_ids if hid not in removed)
            if not remaining:
                continue
            primary = group.primary_id if group.primary_id in remaining else remaining[0]
            rebuilt.append(Group(group.session_id, primary, remaining))
        groups = rebuilt
    elif session_id is not None:
        session_id = _code(session_id, "session_id")
        if not any(group.session_id == session_id for group in groups):
            raise ValueError(f"Unknown session: {session_id}.")
        groups = [group for group in groups if group.session_id != session_id]
    else:
        raise ValueError("split_session needs session_id or hearing_ids.")
    new_groups = tuple(groups)
    if _signature(new_groups) == _signature(current.groups):
        result = current.as_dict()
        result.update({
            "version": current.ruling_no,
            "merge_version": current.ruling_no,
            "group_count": len(current.groups),
            "changed": False,
            "action": "split",
        })
        return result
    ruling, created = _persist(db, ruling_id, new_groups, note.strip() if isinstance(note, str) else "",
                              parent_id)
    result = ruling.as_dict()
    result.update({
        "version": ruling.ruling_no,
        "merge_version": ruling.ruling_no,
        "group_count": len(ruling.groups),
        "changed": created,
        "action": "split",
    })
    return result


unmerge_sessions = split_session
split_sessions = split_session


def _visible_rows(db, edition):
    if edition is not None:
        sql = "SELECT * FROM (" + editions.VIEW + ")"
        params = (edition["watermark"],)
    else:
        sql = (
            "SELECT h.* FROM docket_history AS h "
            "INNER JOIN (SELECT hearing_id, MAX(change_id) AS change_id "
            "FROM docket_history GROUP BY hearing_id) AS latest "
            "ON latest.change_id=h.change_id"
        )
        params = ()
    return {row["hearing_id"]: dict(row) for row in db.execute(sql, params).fetchall()}


def _public(row):
    return {field: row[field] for field in PUBLIC_FIELDS}


def lookup(db, data):
    """Resolve any announcement number to the session it belongs to."""
    number = _payload_ruling_fields(
        data, "hearing_id", "notice_id", "code", "q", "query", "keyword", "number"
    )
    if number is None:
        raise ValueError("Provide an announcement number (hearing_id).")
    number = _code(number, "hearing_id")
    edition_id = data.get("edition_id")
    edition = editions.load(db, edition_id) if edition_id else None
    rows = _visible_rows(db, edition)
    ruling = current_ruling(db)
    group = ruling.session_of(number)
    if group is None:
        row = rows.get(number)
        if row is None:
            raise ValueError(f"Unknown announcement number: {number}.")
        group = Group(number, number, (number,))
        merged = False
    else:
        merged = True
    member_rows = sorted(
        (rows[hid] for hid in group.hearing_ids if hid in rows),
        key=lambda row: (row["start_at"], row["hearing_id"]),
    )
    primary_row = rows.get(group.primary_id) or (member_rows[0] if member_rows else rows.get(number))
    if primary_row is None:
        raise ValueError(f"Unknown announcement number: {number}.")
    payload = {
        "found_by": number,
        "edition_id": edition["edition_id"] if edition else None,
        "ruling_no": ruling.ruling_no,
        "ruling_id": ruling.ruling_id or None,
        "merged": merged,
        "session_id": group.session_id,
        "group_id": group.session_id,
        "primary_id": group.primary_id,
        "hearing_ids": list(group.hearing_ids),
        "notice_ids": [row["hearing_id"] for row in member_rows],
        "notices": [_public(row) for row in member_rows],
    }
    payload.update(_public(primary_row))
    return payload


# Read aliases.
find_session = lookup
get_session = lookup
session_lookup = lookup
lookup_session = lookup
resolve_session = lookup
session_by_notice = lookup
search_session = lookup
search_sessions = lookup
session_search = lookup
session_details = lookup
session_notice = lookup


class SessionIndex:
    """Ordered sessions for one edition, one filter set and one ruling snapshot."""

    def __init__(self, edition, filters, ruling, sessions):
        self.edition = edition
        self.filters = filters
        self.ruling = ruling
        self.sessions = sessions
        self.matching = [session for session in sessions if filters.matches(session.item)]
        self.by_hearing = {
            hearing_id: session for session in sessions for hearing_id in session.member_ids
        }

    def position_of_item(self, hearing_id):
        for index, session in enumerate(self.matching):
            if session.item["hearing_id"] == hearing_id:
                return index
        return None

    def position_after_key(self, start_at, hearing_id):
        anchor = (start_at, hearing_id)
        position = -1
        for index, session in enumerate(self.matching):
            if session.order_key <= anchor:
                position = index
            else:
                break
        return position


@dataclass
class Session:
    session_id: str
    primary_id: str
    rows: list
    item: dict
    order_key: tuple
    member_ids: tuple


def build_index(db, edition, filters, ruling=None):
    """Build the deterministic session stream for a pinned edition.

    The ruling snapshot is loaded by the caller when one page must use a
    single determination; passing ``None`` reads the latest ruling once here.
    """
    if ruling is None:
        ruling = current_ruling(db)
    rows = [
        dict(row) for row in db.execute(
            "SELECT hearing_id, court, room, track, start_at, state, revision FROM ("
            + editions.VIEW + ")",
            (edition["watermark"],),
        )
    ]
    buckets = {}
    primary_declared = {}
    for row in rows:
        group = ruling.session_of(row["hearing_id"])
        if group is None:
            session_id = row["hearing_id"]
        else:
            session_id = group.session_id
            primary_declared[session_id] = group.primary_id
        buckets.setdefault(session_id, []).append(row)
    sessions = []
    for session_id, members in buckets.items():
        members.sort(key=lambda row: (row["start_at"], row["hearing_id"]))
        declared_primary = primary_declared.get(session_id)
        primary_row = next(
            (row for row in members if row["hearing_id"] == declared_primary), members[0]
        )
        item = {field: primary_row[field] for field in PUBLIC_FIELDS}
        item["session_id"] = session_id
        item["group_id"] = session_id
        item["primary_id"] = primary_row["hearing_id"]
        item["notice_ids"] = [row["hearing_id"] for row in members]
        sessions.append(Session(
            session_id=session_id,
            primary_id=primary_row["hearing_id"],
            rows=members,
            item=item,
            order_key=(members[0]["start_at"], members[0]["hearing_id"]),
            member_ids=tuple(row["hearing_id"] for row in members),
        ))
    sessions.sort(key=lambda session: (session.order_key, session.session_id))
    return SessionIndex(edition, filters, ruling, sessions)


def list_sessions(db, data, filters=None):
    """List the deduped sessions visible under the request filters."""
    from . import criteria

    edition = editions.load(db, data.get("edition_id"))
    if filters is None:
        filters = criteria.parse(data.get("filters"))
    limit = data.get("limit", 100)
    if limit is not None:
        limit = docket.integer(limit, "limit", 1, 100)
    index = build_index(db, edition, filters)
    selected = index.matching[:limit]
    return {
        "edition_id": edition["edition_id"],
        "ruling_no": index.ruling.ruling_no,
        "ruling_id": index.ruling.ruling_id or None,
        "count": len(index.matching),
        "returned": len(selected),
        "sessions": [session.item for session in selected],
    }


session_list = list_sessions
