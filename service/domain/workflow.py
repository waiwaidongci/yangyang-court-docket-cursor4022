"""HTTP actions for hearing intake, public editions, and stable agenda traversal."""
from . import criteria, docket, editions, pages, sessions, tokens


def configure(db):
    docket.configure(db)
    editions.configure(db)
    tokens.configure(db)
    sessions.configure(db)


def _strict(data, required, optional=()):
    missing = set(required) - set(data)
    if missing:
        raise ValueError(f"Missing fields: {', '.join(sorted(missing))}.")
    unexpected = set(data) - set(required) - set(optional)
    if unexpected:
        raise ValueError(f"Unexpected fields: {', '.join(sorted(unexpected))}.")


def record_hearing(db, data):
    _strict(data, docket.FIELDS + ("expected_revision",), ("reason",))
    return docket.append(db, data)


def hearing_history(db, data):
    _strict(data, ("hearing_id",), ("after_revision", "limit"))
    return docket.get_history(db, data["hearing_id"], data.get("after_revision", 0), data.get("limit", 25))


def check_room_conflicts(db, data):
    _strict(data, ("court", "from_at", "until_at"))
    return docket.scheduled_conflicts(db, data["court"], data["from_at"], data["until_at"])


def publish_edition(db, data):
    _strict(data, ("edition_id",), ("parent_id",))
    return editions.publish(db, data)


def list_editions(db, data):
    _strict(data, (), ("after_edition", "limit"))
    return editions.inventory(db, data.get("after_edition"), data.get("limit", 25))


def publication_backlog(db, data):
    _strict(data, ())
    return editions.pending(db)


def public_notice(db, data):
    _strict(data, ("hearing_id",), ("edition_id",))
    edition = editions.load(db, data.get("edition_id"))
    row = editions.visible_hearing(db, edition, data["hearing_id"])
    public_fields = pages.PUBLIC_FIELDS + ("reason",)
    result = {"edition_id": edition["edition_id"], **{field: row[field] for field in public_fields}}
    ruling = sessions.current_ruling(db)
    group = ruling.session_of(row["hearing_id"])
    if group is not None:
        result["session_id"] = group.session_id
        result["primary_id"] = group.primary_id
        result["notice_ids"] = list(group.hearing_ids)
        result["ruling_no"] = ruling.ruling_no
    return result


def edition_changes(db, data):
    _strict(data, ("previous_id", "current_id"), ("after", "limit"))
    return editions.compare(db, **data)


def agenda_page(db, data):
    _strict(data, (), ("edition_id", "filters", "cursor", "limit",
                       "hearing_id", "notice_id", "session_id", "keyword", "q"))
    return pages.seek(db, data)


def walk_agenda(db, data):
    _strict(data, (), ("edition_id", "filters", "cursor", "limit", "max_pages"))
    return pages.walk(db, data)


def cursor_details(db, data):
    _strict(data, ("cursor",))
    return tokens.describe(db, data["cursor"])


def _filtered(db, data):
    return editions.load(db, data.get("edition_id")), criteria.parse(data.get("filters"))


def agenda_facets(db, data):
    _strict(data, ("facets",), ("edition_id", "filters", "bucket_limit"))
    return criteria.describe(db, *_filtered(db, data), data["facets"], data.get("bucket_limit", 10))


def agenda_by_day(db, data):
    _strict(data, (), ("edition_id", "filters", "day_limit"))
    return criteria.daily_counts(db, *_filtered(db, data), data.get("day_limit", 31))


def court_agenda(db, data):
    _strict(data, (), ("edition_id", "filters", "minimum_per_day", "limit"))
    return criteria.court_agenda(db, *_filtered(db, data), data.get("minimum_per_day", 1), data.get("limit", 25))


def notice_position(db, data):
    _strict(data, ("hearing_id",), ("edition_id", "filters"))
    return pages.position(db, data)


def nearby_notices(db, data):
    _strict(data, ("hearing_id",), ("edition_id", "filters", "distance"))
    return pages.surrounding(db, data)


def agenda_bounds(db, data):
    _strict(data, (), ("edition_id", "filters"))
    return pages.first_and_last(db, data)


# --- 场次归并 (session merge rulings) ---------------------------------------

_MERGE_FIELDS = (
    "ruling_id", "merge_id", "determination_id", "version_id", "ruling_code",
    "parent_ruling_id", "parent_id", "note", "reason",
    "groups", "groupings", "session_groups", "merges", "sessions",
    "group", "session_id", "session", "group_id", "session_code",
    "hearing_ids", "notice_ids", "members", "codes",
    "primary_id", "original_id", "primary", "original_hearing_id",
)
_LOOKUP_FIELDS = (
    "hearing_id", "notice_id", "code", "q", "query", "keyword", "number",
    "edition_id", "filters",
)
_SPLIT_FIELDS = (
    "ruling_id", "merge_id", "determination_id", "version_id",
    "parent_ruling_id", "parent_id", "note", "reason",
    "session_id", "session", "group_id",
    "hearing_ids", "notice_ids", "members", "codes",
)
_LIST_FIELDS = ("edition_id", "filters", "limit")


def merge_sessions(db, data):
    _strict(data, (), _MERGE_FIELDS)
    return sessions.publish_ruling(db, data)


def split_session(db, data):
    _strict(data, (), _SPLIT_FIELDS)
    return sessions.split_session(db, data)


def session_lookup(db, data):
    _strict(data, (), _LOOKUP_FIELDS)
    return sessions.lookup(db, data)


def list_sessions(db, data):
    _strict(data, (), _LIST_FIELDS)
    filters = criteria.parse(data.get("filters"))
    return sessions.list_sessions(db, data, filters)


def session_page(db, data):
    _strict(data, (), ("edition_id", "filters", "cursor", "limit"))
    return pages.seek(db, data)


REPLAY_ACTIONS = (
    "merge_sessions", "merge_notices", "merge_hearings", "merge_session",
    "publish_session_ruling", "publish_session_merge", "record_session_merge",
    "record_merge", "publish_merge", "session_merge",
    "split_session", "split_sessions", "unmerge_sessions", "split_merge",
)

ACTIONS = {action.__name__: action for action in (
    record_hearing, hearing_history, check_room_conflicts, publish_edition, list_editions,
    public_notice, edition_changes, publication_backlog, agenda_page, walk_agenda, cursor_details, agenda_facets,
    agenda_by_day, court_agenda, notice_position, nearby_notices, agenda_bounds,
    merge_sessions, split_session, session_lookup, list_sessions, session_page,
)}

# Alternative action names for the same contracts (the task vocabulary uses
# both “归并” and “场次” phrasing); all resolve to the same domain operations.
ALIAS_ACTIONS = {
    "merge_notices": merge_sessions,
    "merge_hearings": merge_sessions,
    "merge_session": merge_sessions,
    "merge_court_sessions": merge_sessions,
    "create_merge": merge_sessions,
    "create_session_merge": merge_sessions,
    "add_session_merge": merge_sessions,
    "record_session": merge_sessions,
    "publish_session_ruling": merge_sessions,
    "publish_session_merge": merge_sessions,
    "record_session_merge": merge_sessions,
    "record_merge": merge_sessions,
    "publish_merge": merge_sessions,
    "session_merge": merge_sessions,
    "split_sessions": split_session,
    "unmerge_sessions": split_session,
    "split_merge": split_session,
    "find_session": session_lookup,
    "get_session": session_lookup,
    "lookup_session": session_lookup,
    "resolve_session": session_lookup,
    "session_resolve": session_lookup,
    "session_by_notice": session_lookup,
    "session_of_notice": session_lookup,
    "notice_session": session_lookup,
    "search_session": session_lookup,
    "search_sessions": session_lookup,
    "session_search": session_lookup,
    "session_details": session_lookup,
    "session_notice": session_lookup,
    "session_list": list_sessions,
}
ACTIONS.update(ALIAS_ACTIONS)
