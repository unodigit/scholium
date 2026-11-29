"""Erasing a profile scrubs the member's address and name from notifications.

Per D1-D3 of the prod round 2 bug spec.
"""

from __future__ import annotations

import uuid

import pytest

from app import db
from app.modules.notifications import (
    CONSENT_REQUEST_KIND,
    clear_outbox,
    get_outbox,
    list_notifications,
    notify,
)
from app.modules.profiles import ProfileData, erase_profile, save_profile
from app.modules.profiles.verification import EMAIL_VERIFICATION_KIND

ADDRESS = "scrub-me@example.org"
OTHER_ADDRESS = "other@example.org"


@pytest.fixture(autouse=True)
def _clean_outbox():
    clear_outbox()
    yield
    clear_outbox()


def test_email_verify_gone_and_no_address_or_token_in_response(client, did, auth):
    save_profile(did, ProfileData(name="Ada", affiliation="Co", email=ADDRESS))

    assert client.delete(f"/v1/profiles/{did}", headers=auth(did)).status_code == 202

    resp = client.get("/v1/me/notifications", headers=auth(did))
    assert resp.status_code == 200
    body = resp.text
    assert ADDRESS not in body
    assert "token=" not in body
    items = resp.json()
    assert not any(item.get("kind") == EMAIL_VERIFICATION_KIND for item in items)


def test_consent_request_keeps_other_keys_but_loses_email(client, did, auth):
    save_profile(did, ProfileData(name="Ada", affiliation="Co", email=ADDRESS))
    notify(
        did,
        CONSENT_REQUEST_KIND,
        {
            "paper_cid": "bafy-paper",
            "version_cid": "bafy-version",
            "link": "https://example.org/consent/x",
            "email": ADDRESS,
        },
    )

    erase_profile(did)

    rows = list_notifications(did)
    consent_rows = [r for r in rows if r.kind == CONSENT_REQUEST_KIND]
    assert len(consent_rows) == 1
    payload = consent_rows[0].payload
    assert payload["paper_cid"] == "bafy-paper"
    assert payload["version_cid"] == "bafy-version"
    assert payload["link"] == "https://example.org/consent/x"
    assert "email" not in payload


def test_recovery_request_names_nulled_for_member(client, did, auth):
    other_account = f"did:key:z6Mk{uuid.uuid4().hex}"
    guardian = f"did:key:z6Mk{uuid.uuid4().hex}"

    # owner and guardian notices about `did`
    notify(
        did,
        "recovery.request",
        {
            "account_did": did,
            "account_name": "Ada",
            "name": "Ada",
            "request_id": "rec_1",
        },
    )
    notify(
        guardian,
        "recovery.request",
        {
            "account_did": did,
            "account_name": "Ada",
            "name": "Ada",
            "request_id": "rec_1",
        },
    )
    # guardian notice about a different account keeps its name
    notify(
        guardian,
        "recovery.request",
        {
            "account_did": other_account,
            "account_name": "Bob",
            "name": "Bob",
            "request_id": "rec_2",
        },
    )

    save_profile(did, ProfileData(name="Ada", affiliation="Co", email=ADDRESS))
    erase_profile(did)

    owner_rows = [
        r for r in list_notifications(did) if r.kind == "recovery.request"
    ]
    guardian_rows = [
        r for r in list_notifications(guardian) if r.kind == "recovery.request"
    ]
    assert owner_rows and owner_rows[0].payload["account_name"] is None
    assert owner_rows[0].payload["name"] is None
    about_member = [r for r in guardian_rows if r.payload.get("account_did") == did]
    assert about_member and about_member[0].payload["account_name"] is None
    assert about_member[0].payload["name"] is None
    about_other = [r for r in guardian_rows if r.payload.get("account_did") == other_account]
    assert about_other and about_other[0].payload["name"] == "Bob"


def test_other_members_email_verify_untouched(client, did, auth):
    other = f"did:key:z6Mk{uuid.uuid4().hex}"
    save_profile(did, ProfileData(name="Ada", affiliation="Co", email=ADDRESS))
    notify(
        other,
        EMAIL_VERIFICATION_KIND,
        {"email": OTHER_ADDRESS, "link": "https://example.org/verify?token=abc", "did": other},
    )

    erase_profile(did)

    other_rows = [r for r in list_notifications(other) if r.kind == EMAIL_VERIFICATION_KIND]
    assert len(other_rows) == 1
    assert other_rows[0].payload.get("email") == OTHER_ADDRESS


def test_scrub_happens_without_node_signing_key(client, did, auth, monkeypatch):
    monkeypatch.setattr("app.modules.ledger.node_signing_key", lambda: None)
    save_profile(did, ProfileData(name="Ada", affiliation="Co", email=ADDRESS))

    assert client.delete(f"/v1/profiles/{did}", headers=auth(did)).status_code == 202

    rows = list_notifications(did)
    assert not any(r.kind == EMAIL_VERIFICATION_KIND for r in rows)


def test_outbox_entries_for_member_gone_other_stays(client, did, auth):
    other = f"did:key:z6Mk{uuid.uuid4().hex}"
    save_profile(did, ProfileData(name="Ada", affiliation="Co", email=ADDRESS))
    notify(other, EMAIL_VERIFICATION_KIND, {"email": OTHER_ADDRESS, "link": "x", "did": other})

    erase_profile(did)

    assert [e for e in get_outbox() if e.get("did") == did] == []
    assert any(e.get("did") == other for e in get_outbox())


def test_second_erase_succeeds(client, did, auth):
    save_profile(did, ProfileData(name="Ada", affiliation="Co", email=ADDRESS))
    erase_profile(did)
    erase_profile(did)  # must not raise
