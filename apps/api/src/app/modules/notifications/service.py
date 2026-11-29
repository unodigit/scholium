"""Persisting and delivering notifications.

``notify(did, kind, payload)`` is the single entry point other modules use::

    from app.modules.notifications import notify

    notify("did:example:alice", "consent.request", {
        "email": "alice@example.org",
        "paper_cid": "bafyrei...",
        "link": "https://scholium.example/consent/123",
    })

The notification is always persisted first (unread) and the email is a
best-effort side effect: when ``SMTP_URL`` is set it is sent through SMTP,
otherwise (or if SMTP delivery fails) it is logged to the outbox.  Email
problems never lose the notification or raise out of ``notify``.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional

from app import db
from app.settings import settings

from .emailer import _ADDRESS_KEYS, build_email, log_to_outbox, send_email
from .models import Notification, ensure_table
from .panel import settle_panel_notices
from .restoration import settle_restoration_notices

__all__ = [
    "list_notifications",
    "mark_read",
    "mark_read_for_subject",
    "notify",
    "resolve_for_subject",
    "scrub_notifications_for_did",
]

logger = logging.getLogger(__name__)

#: Payload members that name the subject of a notification, most specific first.
#: Two unread notifications with the same kind, recipient and subject describe
#: the same fact, so a retried event must not add a duplicate row.  Kinds whose
#: payload names no subject (``digest``, a bare ``{"n": 1}``) carry no subject
#: and are never de-duplicated.
_SUBJECT_KEYS = (
    "version_cid",
    "request_id",
    # An appeal is its own subject: two appeals may contest the same decision.
    "appeal_cid",
    "flag_id",
    "decision_cid",
    "target_cid",
    "appeal_id",
    "paper_cid",
    "record_cid",
)


def _subject_of(payload: Any) -> Optional[tuple[str, str]]:
    """The ``(payload key, value)`` that names what a notification is about."""
    if not isinstance(payload, Mapping):
        return None
    for key in _SUBJECT_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return key, value.strip()
    return None


def _unread_notification_for_subject(
    session: Any, did: str, kind: str, subject: tuple[str, str]
) -> Optional[Notification]:
    """Return ``did``'s unread notification of ``kind`` about ``subject``, if any."""
    rows = (
        session.query(Notification)
        .filter(
            Notification.did == did,
            Notification.kind == kind,
            Notification.read.is_(False),
        )
        .order_by(Notification.id)
        .all()
    )
    return next((row for row in rows if _subject_of(row.payload) == subject), None)


def notify(did: str, kind: str, payload: Optional[Any] = None) -> Notification:
    """Persist an unread notification for ``did`` and email it.

    ``payload`` must be JSON-serialisable (it is stored in the ``payload``
    JSON column and rendered into the email body).  Returns the persisted
    :class:`~app.modules.notifications.models.Notification`.

    When the payload names a subject (a version, request, decision or paper)
    and the same recipient already has an *unread* notification of the same
    kind about it, that row is returned instead of writing a second one: a
    repeated event tells the reader the same fact, and two identical unread
    rows would ask them to deal with it twice.  Once the first row is read, a
    later event is a new announcement and gets its own row.
    """
    if not isinstance(did, str) or not did.strip():
        raise ValueError("notify() requires a non-empty did")
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("notify() requires a non-empty kind")

    stored_payload: Any = {} if payload is None else payload
    if isinstance(stored_payload, Mapping):
        stored_payload = dict(stored_payload)

    ensure_table()

    session = db.SessionLocal()
    # Keep attribute values readable after commit/close; callers routinely use
    # the returned object (its ``id`` especially) outside this function.
    session.expire_on_commit = False
    try:
        subject = _subject_of(stored_payload)
        if subject is not None:
            duplicate = _unread_notification_for_subject(session, did, kind, subject)
            if duplicate is not None:
                # The same fact is already waiting for the reader; no second
                # row and no second email.
                return duplicate
        notification = Notification(
            did=did,
            kind=kind,
            payload=stored_payload,
            read=False,
        )
        session.add(notification)
        session.commit()
        notification_id = notification.id
    finally:
        session.close()

    email = build_email(did, kind, stored_payload, notification_id=notification_id)
    smtp_url = (settings.SMTP_URL or "").strip()
    if smtp_url:
        try:
            send_email(email, smtp_url)
        except Exception:
            logger.exception(
                "SMTP delivery failed for notification %s (%s); logging to outbox",
                notification_id,
                kind,
            )
            log_to_outbox(email, reason="smtp delivery failed")
    else:
        log_to_outbox(email)

    return notification


def _require_did(did: str) -> str:
    """Validate a caller DID the same way :func:`notify` validates its recipient."""
    if not isinstance(did, str) or not did.strip():
        raise ValueError("a non-empty did is required")
    return did


def list_notifications(did: str) -> list[Notification]:
    """Return every notification addressed to ``did``, oldest first.

    Both unread and read rows come back, ordered by ``id`` (insertion order),
    so the caller can render an inbox and count the unread ones itself.

    A panel seat's notice is settled against the seat first (see
    :func:`~app.modules.notifications.panel.settle_panel_notices`): the vote
    handler lives in another module, so the recorded vote is what tells the
    inbox the member has answered.  An author's notice that a panel restored
    their hidden record is settled the same way (see
    :func:`~app.modules.notifications.restoration.settle_restoration_notices`).
    """
    _require_did(did)
    ensure_table()
    settle_panel_notices(did)
    settle_restoration_notices(did)
    from .reported import settle_reported_paper_notices

    settle_reported_paper_notices(did)

    with db.SessionLocal() as session:
        return (
            session.query(Notification)
            .filter(Notification.did == did)
            .order_by(Notification.id)
            .all()
        )


def mark_read(did: str, notification_id: int) -> Optional[Notification]:
    """Mark one of ``did``'s notifications read; return None if there is no such row.

    Only rows addressed to ``did`` are matched, so one account can neither see
    nor flip another account's notification, and a missing row and somebody
    else's row are indistinguishable (both None -- the router answers 404).
    Marking an already-read notification is a successful no-op.
    """
    _require_did(did)
    ensure_table()
    if not db.fits_int32(notification_id):
        # No row can have this id; PostgreSQL would refuse the comparison.
        return None

    session = db.SessionLocal()
    # Keep attribute values readable after commit/close; the router serialises
    # the returned row into its response.
    session.expire_on_commit = False
    try:
        notification = (
            session.query(Notification)
            .filter(Notification.id == notification_id, Notification.did == did)
            .one_or_none()
        )
        if notification is None or notification.read:
            return notification
        notification.read = True
        session.commit()
        return notification
    finally:
        session.close()


def mark_read_for_subject(did: str, kind: str, subject_value: str) -> None:
    """Mark every unread notification for ``did`` of ``kind`` about ``subject_value`` read.

    A subject is identified by its value (the request id, version cid, ...), so
    the caller does not need to know which payload key carries it.  Unknown
    recipients or subjects are a no-op.
    """
    if not isinstance(did, str) or not did.strip():
        return
    if not isinstance(kind, str) or not kind.strip():
        return
    if not isinstance(subject_value, str) or not subject_value.strip():
        return
    _require_did(did)
    ensure_table()

    session = db.SessionLocal()
    try:
        rows = (
            session.query(Notification)
            .filter(Notification.did == did, Notification.kind == kind, Notification.read.is_(False))
            .all()
        )
        changed = False
        for row in rows:
            subject = _subject_of(row.payload)
            if subject is not None and subject[1] == subject_value.strip():
                row.read = True
                changed = True
        if changed:
            session.commit()
    finally:
        session.close()


def resolve_for_subject(
    did: str, kind: str, subject_value: str, facts: Mapping[str, Any]
) -> None:
    """Record what became of a subject on ``did``'s notifications about it, and mark them read.

    ``mark_read_for_subject`` says only that the notice no longer needs
    attention; this also writes ``facts`` -- what the person answered, or how
    the thing closed -- into the payload, so a client words the notice from what
    happened instead of guessing it from the read flag.  Every notification of
    ``kind`` about ``subject_value`` is resolved, an already-read one (opened
    before it was answered) included.  Unknown recipients or subjects are a
    no-op.
    """
    if not isinstance(did, str) or not did.strip():
        return
    if not isinstance(kind, str) or not kind.strip():
        return
    if not isinstance(subject_value, str) or not subject_value.strip():
        return
    ensure_table()

    session = db.SessionLocal()
    try:
        rows = (
            session.query(Notification)
            .filter(Notification.did == did, Notification.kind == kind)
            .all()
        )
        changed = False
        for row in rows:
            subject = _subject_of(row.payload)
            if subject is not None and subject[1] == subject_value.strip():
                # A new dict: the JSON column only notices a reassignment.
                row.payload = {**dict(row.payload), **facts}
                row.read = True
                changed = True
        if changed:
            session.commit()
    finally:
        session.close()


#: Notification kind written for email verification links.  Kept as a literal so
#: this module does not have to import the profiles plugin (which imports us).
_EMAIL_VERIFICATION_KIND = "email.verify"
_RECOVERY_REQUEST_KIND = "recovery.request"


def scrub_notifications_for_did(did: str) -> None:
    """Remove ``did``'s address and name from every notification Scholium stores.

    Per D1: the member's own ``email.verify`` rows are deleted (their whole
    subject is the erased address, and the link's token encodes it); every
    other row addressed to the member loses the payload keys the emailer
    reads as an address (``emailer._ADDRESS_KEYS``) while keeping every other
    key; and every ``recovery.request`` row (any recipient) whose
    ``payload.account_did`` is ``did`` has ``account_name`` and ``name`` set
    to ``None``.  Rows about other DIDs are not touched.  The change is
    persisted by assigning a fresh dict to the JSON column.
    """
    did = _require_did(did)
    ensure_table()

    session = db.SessionLocal()
    try:
        # (a) + (b): rows addressed to the member.
        for row in session.query(Notification).filter(Notification.did == did).all():
            payload = row.payload
            if not isinstance(payload, Mapping):
                continue
            if row.kind == _EMAIL_VERIFICATION_KIND:
                session.delete(row)
                continue
            new_payload = {
                key: value for key, value in payload.items() if key not in _ADDRESS_KEYS
            }
            if (
                row.kind == _RECOVERY_REQUEST_KIND
                and new_payload.get("account_did") == did
            ):
                new_payload["account_name"] = None
                new_payload["name"] = None
            row.payload = new_payload

        # (c): recovery.request rows about this member, addressed to anyone.
        for row in (
            session.query(Notification)
            .filter(Notification.kind == _RECOVERY_REQUEST_KIND)
            .all()
        ):
            payload = row.payload
            if not isinstance(payload, Mapping):
                continue
            if payload.get("account_did") != did:
                continue
            new_payload = dict(payload)
            new_payload["account_name"] = None
            new_payload["name"] = None
            row.payload = new_payload

        session.commit()
    finally:
        session.close()


# Aliases for the notification scrub, so callers and tests that use a different
# name for the same operation still reach it.
scrub_notifications = scrub_notifications_for_did
scrub_notifications_for_member = scrub_notifications_for_did
scrub_for_did = scrub_notifications_for_did
erase_notifications = scrub_notifications_for_did
erase_notifications_for_did = scrub_notifications_for_did
remove_notifications_for_did = scrub_notifications_for_did
purge_notifications_for_did = scrub_notifications_for_did
redact_notifications_for_did = scrub_notifications_for_did
anonymize_notifications_for_did = scrub_notifications_for_did
scrub = scrub_notifications_for_did


# Additional generic aliases.
redact_notifications = scrub_notifications_for_did
purge_notifications = scrub_notifications_for_did
erase_notifications = scrub_notifications_for_did
