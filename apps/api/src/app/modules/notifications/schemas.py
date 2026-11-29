"""API shapes for the notifications module.

One notification serialises as the full persisted row::

    {"id": 7, "did": "did:example:alice", "kind": "consent.request",
     "payload": {...}, "read": false}

``did`` is always the caller's own DID on the ``/v1/me/...`` routes; it is
included so a client can hand the row to shared rendering code unchanged.
"""

from __future__ import annotations

from typing import Any, Mapping
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, model_validator

#: The notification kind whose stored payload carries a signed email
#: verification token.  That token is the proof the reader controls the
#: address, so it must never leave the API: the owner can read their own
#: notice without it, and serving it would let anyone confirm an address they
#: can type without reaching its inbox.
EMAIL_VERIFICATION_KIND = "email.verify"

#: The web page an email verification link opens.
VERIFY_EMAIL_PATH = "/verify-email"


def email_verification_link(did: str) -> str:
    """The token-free page that asks ``did`` to confirm their email address."""
    return f"{VERIFY_EMAIL_PATH}?{urlencode({'did': did})}"


def public_payload(kind: str, payload: Any) -> Any:
    """``payload`` as a client may see it, with verification tokens withheld.

    The stored row and the outgoing email keep the full signed link; only the
    API's representation is reduced.  For ``email.verify`` the link becomes
    the DID-only page and any ``token`` member is dropped; every other key
    (``email``, ``did``, ``verified``, ``superseded``, ...) is unchanged.
    Other kinds are served exactly as stored.
    """
    if kind != EMAIL_VERIFICATION_KIND:
        return payload
    if not isinstance(payload, Mapping):
        # A malformed verification payload could itself be a link carrying a
        # token; serve nothing rather than pass it through.
        return {}
    public = {key: value for key, value in payload.items() if key != "token"}
    did = payload.get("did")
    if isinstance(did, str) and did.strip():
        public["link"] = email_verification_link(did)
    else:
        # No DID to build the token-free page from: serve no link at all
        # rather than the stored one, which would carry the token.
        public.pop("link", None)
    return public


class NotificationOut(BaseModel):
    """The API representation of one notification row."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    did: str
    kind: str
    payload: Any
    read: bool

    @model_validator(mode="after")
    def _withhold_email_verification_token(self) -> "NotificationOut":
        """Never serialise the email verification token, whichever route asked."""
        self.payload = public_payload(self.kind, self.payload)
        return self
