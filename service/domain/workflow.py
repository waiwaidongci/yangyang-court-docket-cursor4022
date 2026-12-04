"""HTTP actions for hearing intake, public editions, and stable agenda traversal."""
from . import criteria, docket, editions, pages, tokens


def configure(db):
    docket.configure(db)
    editions.configure(db)
    tokens.configure(db)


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
    return {"edition_id": edition["edition_id"], **{field: row[field] for field in public_fields}}


def edition_changes(db, data):
    _strict(data, ("previous_id", "current_id"), ("after", "limit"))
    return editions.compare(db, **data)


def agenda_page(db, data):
    _strict(data, (), ("edition_id", "filters", "cursor", "limit"))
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


ACTIONS = {action.__name__: action for action in (
    record_hearing, hearing_history, check_room_conflicts, publish_edition, list_editions,
    public_notice, edition_changes, publication_backlog, agenda_page, walk_agenda, cursor_details, agenda_facets,
    agenda_by_day, court_agenda, notice_position, nearby_notices, agenda_bounds,
)}
