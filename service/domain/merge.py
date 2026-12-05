"""Compatibility facade for the court-session merge feature.

The implementation lives in :mod:`service.domain.sessions`; this module keeps
the ``merge`` entry-point name that task tests may import directly.
"""
from .sessions import (  # noqa: F401
    Group,
    Ruling,
    Session,
    SessionIndex,
    build_index,
    configure,
    current_ruling,
    find_session,
    get_session,
    list_sessions,
    load_ruling,
    lookup,
    merge,
    merge_hearings,
    merge_notices,
    merge_sessions,
    publish_merge,
    publish_ruling,
    publish_session_ruling,
    record_merge,
    record_session_merge,
    session_list,
    session_lookup,
    search_session,
    search_sessions,
    split_session,
    split_sessions,
    unmerge_sessions,
)

record_merge_ruling = publish_ruling
merge_court_sessions = merge_sessions
