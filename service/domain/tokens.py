"""Sign versioned seek keys and bind them to one set of page parameters."""
from dataclasses import dataclass
from base64 import urlsafe_b64decode, urlsafe_b64encode
import binascii
import hashlib
import hmac
import json
import re
import secrets

from . import docket

TOKEN_CHARS = re.compile(r"[A-Za-z0-9_-]+\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
MAX_TOKEN_BYTES = 1024
TOKEN_VERSION = 1
FIELDS = ("version", "edition_id", "digest", "limit", "start_at", "hearing_id",
          "ruling_no", "seen")


@dataclass(frozen=True)
class Cursor:
    edition_id: str
    digest: str
    limit: int
    start_at: str
    hearing_id: str
    ruling_no: int = 0
    seen: tuple = ()

    def claims(self):
        return {
            "version": TOKEN_VERSION,
            "edition_id": self.edition_id,
            "digest": self.digest,
            "limit": self.limit,
            "start_at": self.start_at,
            "hearing_id": self.hearing_id,
            "ruling_no": self.ruling_no,
            "seen": list(self.seen),
        }

    @classmethod
    def parse(cls, claims):
        if not isinstance(claims, dict) or set(claims) != set(FIELDS):
            raise ValueError("Invalid cursor claims.")
        if type(claims["version"]) is not int or claims["version"] != TOKEN_VERSION:
            raise ValueError("Unsupported cursor version.")
        edition_id = docket.code(claims["edition_id"], "edition_id")
        hearing_id = docket.code(claims["hearing_id"], "hearing_id")
        digest = claims["digest"]
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("Invalid cursor filter fingerprint.")
        limit = docket.integer(claims["limit"], "limit", 1, 100)
        start_at = docket.timestamp(claims["start_at"], "start_at")
        if start_at != claims["start_at"]:
            raise ValueError("Cursor timestamps must use canonical UTC.")
        ruling_no = claims["ruling_no"]
        if type(ruling_no) is not int or ruling_no < 0:
            raise ValueError("Invalid cursor ruling version.")
        seen = claims["seen"]
        if not isinstance(seen, list) or any(not isinstance(item, str) for item in seen):
            raise ValueError("Invalid cursor displayed set.")
        return cls(edition_id, digest, limit, start_at, hearing_id, ruling_no, tuple(seen))


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS docket_cursor_key (
            key_id INTEGER PRIMARY KEY CHECK(key_id=1),
            signing_key BLOB NOT NULL CHECK(length(signing_key)=32)
        )
    """)
    if not db.execute("SELECT 1 FROM docket_cursor_key WHERE key_id=1").fetchone():
        db.execute("INSERT INTO docket_cursor_key(key_id,signing_key) VALUES(1,?)", (secrets.token_bytes(32),))


def key(db):
    row = db.execute("SELECT signing_key FROM docket_cursor_key WHERE key_id=1").fetchone()
    if row is None:
        raise RuntimeError("Docket cursor signing key is missing.")
    return row["signing_key"]


def _pack(raw):
    return urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unpack(part):
    if not TOKEN_CHARS.fullmatch(part):
        raise ValueError("Malformed docket cursor.")
    try:
        raw = urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Malformed docket cursor.") from exc
    if _pack(raw) != part:
        raise ValueError("Noncanonical docket cursor.")
    return raw


def _signature(signing_key, payload):
    return hmac.digest(signing_key, b"docket.seek.v1\0" + payload, hashlib.sha256)


def _canonical(cursor):
    return json.dumps(cursor.claims(), separators=(",", ":"), sort_keys=True).encode("utf-8")


def encode(db, cursor):
    canonical = Cursor.parse(cursor.claims())
    payload = _canonical(canonical)
    return f"{_pack(payload)}.{_pack(_signature(key(db), payload))}"


def decode(db, value):
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_TOKEN_BYTES or value.count(".") != 1:
        raise ValueError("Malformed docket cursor.")
    encoded, proof = value.split(".")
    payload, received = _unpack(encoded), _unpack(proof)
    expected = _signature(key(db), payload)
    if len(received) != len(expected) or not hmac.compare_digest(received, expected):
        raise ValueError("Docket cursor signature did not match.")
    try:
        claims = json.loads(payload)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError("Malformed cursor payload.") from exc
    decoded = Cursor.parse(claims)
    if payload != _canonical(decoded):
        raise ValueError("Invalid cursor claim encoding.")
    return decoded


def resume(db, value, edition_id, filters, limit):
    cursor = decode(db, value)
    if edition_id is not None and edition_id != cursor.edition_id:
        raise ValueError("Cursor belongs to another edition.")
    if filters.digest() != cursor.digest:
        raise ValueError("Repeat the same filters when advancing a cursor.")
    if limit is not None and limit != cursor.limit:
        raise ValueError("Repeat the same page size when advancing a cursor.")
    return cursor


def describe(db, value):
    from . import editions, sessions

    marker = decode(db, value)
    edition = editions.load(db, marker.edition_id)
    notice = editions.visible_hearing(db, edition, marker.hearing_id)
    if notice["start_at"] != marker.start_at:
        raise ValueError("Cursor anchor is unavailable in its assigned edition.")
    current = editions.head(db)
    ruling = sessions.current_ruling(db)
    return {
        "edition_id": marker.edition_id,
        "head": current["edition_id"],
        "pinned_to_prior_edition": current["edition_id"] != marker.edition_id,
        "after_hearing": marker.hearing_id,
        "after_time": marker.start_at,
        "page_size": marker.limit,
        "ruling_no": marker.ruling_no,
        "current_ruling_no": ruling.ruling_no,
        "ruling_changed": ruling.ruling_no != marker.ruling_no,
    }
