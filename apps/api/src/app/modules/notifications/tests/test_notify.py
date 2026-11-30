"""Tests for the notifications module (feature 57: system notify).

Covers: persistence to the ``notifications`` table, unread default, outbox
logging when ``SMTP_URL`` is unset, SMTP delivery when it is set, recipient
resolution and failure fallback.  No test touches a real network.

Isolation note: the test database is shared by pytest-xdist workers, so each
test writes to its own unique DID and filters reads by it instead of assuming
the table is empty.
"""

import logging
import smtplib
import socket
import threading
import time
import uuid

import pytest

from app import db
from app.modules.notifications import (
    Notification,
    build_email,
    clear_outbox,
    ensure_table,
    get_outbox,
    mark_read,
    notify,
    parse_smtp_url,
    send_email,
)
from app.modules.notifications import emailer
from app.settings import settings


class FakeSMTP:
    """Records connection, login and sendmail calls."""

    instances: list["FakeSMTP"] = []
    fail_connect = False

    def __init__(self, host, port, timeout=None):
        if FakeSMTP.fail_connect:
            raise smtplib.SMTPConnectError(421, "no server")
        self.host = host
        self.port = port
        self.timeout = timeout
        self.starttls_called = False
        self.login_args = None
        self.sent = []
        self.quit_called = False
        FakeSMTP.instances.append(self)

    def starttls(self):
        self.starttls_called = True

    def login(self, username, password):
        self.login_args = (username, password)

    def sendmail(self, from_addr, to_addrs, message):
        self.sent.append((from_addr, to_addrs, message))

    def quit(self):
        self.quit_called = True


@pytest.fixture(autouse=True)
def clean_state():
    """Fresh outbox, no SMTP_URL and fresh fakes for every test."""
    ensure_table()
    clear_outbox()
    FakeSMTP.instances = []
    FakeSMTP.fail_connect = False
    previous = settings.SMTP_URL
    settings.SMTP_URL = ""
    yield
    settings.SMTP_URL = previous


@pytest.fixture
def dids():
    """Two unique DIDs so concurrent workers cannot see each other's rows."""
    tag = uuid.uuid4().hex
    return f"did:example:alice-{tag}", f"did:example:bob-{tag}"


def _rows_for(*dids):
    """Return notification rows for the given DIDs, oldest first."""
    with db.SessionLocal() as session:
        query = session.query(Notification).filter(Notification.did.in_(dids))
        return [
            {
                "id": row.id,
                "did": row.did,
                "kind": row.kind,
                "payload": row.payload,
                "read": row.read,
            }
            for row in query.order_by(Notification.id).all()
        ]


def _use_smtp(monkeypatch, url="smtp://mail.example.org:25"):
    settings.SMTP_URL = url
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)


def test_notify_persists_unread_row(dids):
    alice, _ = dids
    notification = notify(alice, "consent.request", {"paper_cid": "bafyrei1"})

    assert notification.id is not None
    assert _rows_for(alice) == [
        {
            "id": notification.id,
            "did": alice,
            "kind": "consent.request",
            "payload": {"paper_cid": "bafyrei1"},
            "read": False,
        }
    ]


def test_notify_defaults_missing_payload_to_empty_object(dids):
    alice, _ = dids
    notify(alice, "digest")

    rows = _rows_for(alice)
    assert rows[0]["payload"] == {}
    assert rows[0]["read"] is False


def test_notify_persists_one_row_per_call(dids):
    alice, bob = dids
    notify(alice, "first", {"n": 1})
    notify(bob, "second", {"n": 2})

    rows = _rows_for(alice, bob)
    assert [(row["did"], row["kind"]) for row in rows] == [
        (alice, "first"),
        (bob, "second"),
    ]


def test_notify_does_not_duplicate_an_unread_notification_for_the_same_subject(dids):
    """A retried event must not pile up identical unread rows.

    A version can enter ``awaiting_consent`` more than once, and a repeated
    delivery of the same state-change event therefore asks :func:`notify` for
    the same fact again. While the first row is still unread, the second call
    is the same notification, not a new one.
    """
    alice, _ = dids
    first = notify(
        alice,
        "consent.request",
        {"version_cid": "bafyrei-version-1", "paper_cid": "bafyrei-paper-1", "n": 1},
    )
    second = notify(
        alice,
        "consent.request",
        {"version_cid": "bafyrei-version-1", "paper_cid": "bafyrei-paper-1", "n": 1},
    )

    assert second.id == first.id
    assert len(_rows_for(alice)) == 1


def test_notify_keeps_notifications_for_different_subjects(dids):
    alice, _ = dids
    notify(alice, "consent.request", {"version_cid": "bafyrei-version-1"})
    notify(alice, "consent.request", {"version_cid": "bafyrei-version-2"})

    rows = _rows_for(alice)
    assert [row["payload"]["version_cid"] for row in rows] == [
        "bafyrei-version-1",
        "bafyrei-version-2",
    ]


def test_notify_keeps_separate_appeals_about_one_decision(dids):
    """The appeal, not the decision it contests, is the subject of a panel notice."""
    alice, _ = dids
    notify(alice, "appeal.panel", {"appeal_cid": "appeal-1", "decision_cid": "decision-1"})
    notify(alice, "appeal.panel", {"appeal_cid": "appeal-2", "decision_cid": "decision-1"})

    rows = _rows_for(alice)
    assert [row["payload"]["appeal_cid"] for row in rows] == ["appeal-1", "appeal-2"]


def test_notify_keeps_different_kinds_for_the_same_subject(dids):
    alice, _ = dids
    notify(alice, "consent.request", {"version_cid": "bafyrei-version-1"})
    notify(alice, "review.invitation", {"version_cid": "bafyrei-version-1"})

    assert len(_rows_for(alice)) == 2


def test_notify_creates_a_new_row_once_the_earlier_one_is_read(dids):
    """Once the reader has seen it, the same fact may be announced again."""
    alice, _ = dids
    first = notify(alice, "consent.request", {"version_cid": "bafyrei-version-1"})
    mark_read(alice, first.id)

    second = notify(alice, "consent.request", {"version_cid": "bafyrei-version-1"})

    assert second.id != first.id
    rows = _rows_for(alice)
    assert [(row["read"], row["payload"]["version_cid"]) for row in rows] == [
        (True, "bafyrei-version-1"),
        (False, "bafyrei-version-1"),
    ]


def test_notify_logs_to_outbox_without_smtp(dids, caplog):
    alice, _ = dids
    with caplog.at_level(logging.INFO, logger="outbox"):
        notify(alice, "consent.request", {"email": "alice@example.org", "link": "https://x.test/c"})

    rows = _rows_for(alice)
    assert len(rows) == 1
    outbox = get_outbox()
    assert len(outbox) == 1
    assert outbox[0]["to"] == "alice@example.org"
    assert outbox[0]["kind"] == "consent.request"
    assert outbox[0]["notification_id"] == rows[0]["id"]
    assert "consent.request" in outbox[0]["subject"]
    assert "https://x.test/c" in outbox[0]["body"]
    assert "outbox email" in caplog.text


def test_notify_sends_through_smtp_when_configured(monkeypatch, dids):
    alice, _ = dids
    _use_smtp(monkeypatch)
    notify(alice, "consent.request", {"email": "alice@example.org", "paper_cid": "bafyrei1"})

    assert len(_rows_for(alice)) == 1
    assert get_outbox() == []
    (server,) = FakeSMTP.instances
    assert (server.host, server.port) == ("mail.example.org", 25)
    (from_addr, to_addrs, message), = server.sent
    assert from_addr == "noreply@scholium.local"
    assert to_addrs == ["alice@example.org"]
    assert "consent.request" in message
    assert "bafyrei1" in message
    assert server.quit_called


def test_notify_uses_starttls_and_credentials_from_url(monkeypatch, dids):
    alice, _ = dids
    _use_smtp(monkeypatch, "smtp://user:secret@mail.example.org:587")
    notify(alice, "digest", {"email": "alice@example.org"})

    (server,) = FakeSMTP.instances
    assert (server.host, server.port) == ("mail.example.org", 587)
    assert server.starttls_called is True
    assert server.login_args == ("user", "secret")
    assert len(server.sent) == 1


def test_notify_uses_implicit_tls_for_smtps(monkeypatch, dids):
    alice, _ = dids
    ssl_instances = []

    class FakeSMTPSSL(FakeSMTP):
        def __init__(self, host, port, timeout=None):
            super().__init__(host, port, timeout=timeout)
            ssl_instances.append(self)

    settings.SMTP_URL = "smtps://mail.example.org:465"
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)

    notify(alice, "digest", {"email": "alice@example.org"})

    (server,) = ssl_instances
    assert (server.host, server.port) == ("mail.example.org", 465)
    assert server.starttls_called is False
    assert len(server.sent) == 1


def test_notify_falls_back_to_outbox_when_smtp_fails(monkeypatch, dids, caplog):
    alice, _ = dids
    _use_smtp(monkeypatch)
    FakeSMTP.fail_connect = True

    with caplog.at_level(logging.INFO):
        notification = notify(alice, "consent.request", {"email": "alice@example.org"})

    assert notification.id is not None
    assert len(_rows_for(alice)) == 1
    outbox = get_outbox()
    assert len(outbox) == 1
    assert outbox[0]["reason"] == "smtp delivery failed"


# --------------------------------------------------------------------------- #
# SMTP timeout: a stalled mail host must not hold the request (PUT /v1/profiles)
# --------------------------------------------------------------------------- #

#: What a stalled mail host costs the suite if the timeout ever goes missing
#: again: the silent listener hangs up after this long, so the elapsed-time
#: assertions below fail instead of the run hanging.
_STALL_HOLD_SECONDS = 5.0
#: The patched default timeout the stalled-listener tests run with.
_SHORT_TIMEOUT = 0.3
#: Generous upper bound for "gave up at the timeout" (well under the hold).
_GAVE_UP_WITHIN = 3.0


class _StalledSMTPServer:
    """A TCP listener that accepts connections and never sends the greeting.

    A real SMTP server speaks first (``220 ...``); this one stays silent, which
    is what a wedged or blackholed mail host looks like to :mod:`smtplib`.
    """

    def __init__(self, hold: float = _STALL_HOLD_SECONDS):
        self.hold = hold
        self.accepted = 0
        self._stop = threading.Event()
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen()
        self._listener.settimeout(0.05)
        self.port = self._listener.getsockname()[1]
        self.url = f"smtp://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.accepted += 1
            with conn:
                conn.settimeout(0.05)
                deadline = time.monotonic() + self.hold
                # Read and discard until the client gives up or ``hold`` ends.
                while not self._stop.is_set() and time.monotonic() < deadline:
                    try:
                        if conn.recv(1024) == b"":
                            break
                    except socket.timeout:
                        continue
                    except OSError:
                        break

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self._listener.close()


@pytest.fixture
def stalled_smtp():
    server = _StalledSMTPServer()
    try:
        yield server
    finally:
        server.close()


def _email_to(address="alice@example.org"):
    return build_email(address, "email.verify", {"email": address})


def test_default_smtp_timeout_is_ten_seconds():
    assert emailer.DEFAULT_SMTP_TIMEOUT == 10


def test_send_email_without_timeout_hands_smtplib_a_default_timeout(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)

    send_email(_email_to(), "smtp://mail.example.org:25")

    (server,) = FakeSMTP.instances
    assert server.timeout == 10
    assert len(server.sent) == 1


def test_send_email_without_timeout_hands_smtp_ssl_a_default_timeout(monkeypatch):
    seen = []

    class FakeSMTPSSL(FakeSMTP):
        def __init__(self, host, port, timeout=None):
            super().__init__(host, port, timeout=timeout)
            seen.append(self)

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)

    send_email(_email_to(), "smtps://mail.example.org:465")

    (server,) = seen
    assert server.timeout == 10


def test_send_email_explicit_timeout_wins_over_the_default(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)

    send_email(_email_to(), "smtp://mail.example.org:25", timeout=3)

    (server,) = FakeSMTP.instances
    assert server.timeout == 3


def test_send_email_default_follows_the_module_constant(monkeypatch):
    """The default is read at call time, so one constant governs every caller."""
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(emailer, "DEFAULT_SMTP_TIMEOUT", 7)

    send_email(_email_to(), "smtp://mail.example.org:25")

    (server,) = FakeSMTP.instances
    assert server.timeout == 7


def test_send_email_to_a_host_that_never_greets_raises_at_the_timeout(
    monkeypatch, stalled_smtp
):
    monkeypatch.setattr(emailer, "DEFAULT_SMTP_TIMEOUT", _SHORT_TIMEOUT)

    started = time.monotonic()
    with pytest.raises((OSError, smtplib.SMTPException)):
        send_email(_email_to(), stalled_smtp.url)
    elapsed = time.monotonic() - started

    assert stalled_smtp.accepted == 1  # it connected; the greeting never came
    assert elapsed < _GAVE_UP_WITHIN


def test_notify_with_a_host_that_never_greets_returns_and_logs_to_outbox(
    monkeypatch, dids, stalled_smtp
):
    """The profile save runs notify() inside the request: it must not block."""
    alice, _ = dids
    monkeypatch.setattr(emailer, "DEFAULT_SMTP_TIMEOUT", _SHORT_TIMEOUT)
    settings.SMTP_URL = stalled_smtp.url

    started = time.monotonic()
    notification = notify(alice, "email.verify", {"email": "alice@example.org"})
    elapsed = time.monotonic() - started

    assert elapsed < _GAVE_UP_WITHIN
    assert notification.id is not None
    assert [row["id"] for row in _rows_for(alice)] == [notification.id]
    (entry,) = get_outbox()
    assert entry["reason"] == "smtp delivery failed"
    assert entry["to"] == "alice@example.org"
    assert entry["notification_id"] == notification.id


def test_recipient_falls_back_to_did_with_at_sign():
    email = build_email("alice@example.org", "digest")
    assert email.to == "alice@example.org"


def test_notify_rejects_empty_arguments(dids):
    alice, _ = dids
    with pytest.raises(ValueError):
        notify("", "kind")
    with pytest.raises(ValueError):
        notify(alice, "")
    assert _rows_for(alice) == []


@pytest.mark.parametrize(
    "url,host,port,use_ssl,starttls",
    [
        ("smtp://localhost", "localhost", 25, False, False),
        ("smtp://localhost:2525", "localhost", 2525, False, False),
        ("localhost:2525", "localhost", 2525, False, False),
        ("smtp://localhost:587", "localhost", 587, False, True),
        ("smtp://localhost:25?tls=1", "localhost", 25, False, True),
        ("smtps://localhost", "localhost", 465, True, False),
        ("smtp+starttls://localhost:25", "localhost", 25, False, True),
    ],
)
def test_parse_smtp_url(url, host, port, use_ssl, starttls):
    config = parse_smtp_url(url)
    assert config.host == host
    assert config.port == port
    assert config.use_ssl is use_ssl
    assert config.starttls is starttls


def test_brevo_port_override_keeps_credentials_and_uses_starttls(monkeypatch):
    monkeypatch.setattr(settings, "BREVO_SMTP_PORT", 2525)
    config = parse_smtp_url("smtps://user:p%40ss@smtp-relay.brevo.com:465")
    assert (config.port, config.use_ssl, config.starttls) == (2525, False, True)
    assert (config.username, config.password) == ("user", "p@ss")
    assert parse_smtp_url("smtp://example.org:587").port == 587


def test_profile_verification_notification_uses_brevo(monkeypatch, dids):
    from app.modules.notifications import emailer

    alice, _ = dids
    monkeypatch.setattr(settings, "BREVO_API_KEY", "test-brevo-key")
    monkeypatch.setattr(settings, "SMTP_FROM", "sender@example.test")
    delivered = []

    def post(url, **options):
        delivered.append((url, options["json"], options["timeout"]))
        return emailer.httpx.Response(201, request=emailer.httpx.Request("POST", url))

    monkeypatch.setattr(emailer.httpx, "post", post)
    notify(alice, "email.verify", {
        "email": "alice@example.test",
        "link": "https://scholium.example.test/verify-email?token=test-token",
    })

    [(url, payload, timeout)] = delivered
    assert url == "https://api.brevo.com/v3/smtp/email"
    assert payload["sender"] == {"email": "sender@example.test"}
    assert payload["to"] == [{"email": "alice@example.test"}]
    assert "/verify-email?token=test-token" in payload["htmlContent"]
    assert timeout == 10
    assert not FakeSMTP.instances
    assert not get_outbox()
