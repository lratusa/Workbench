"""Unlocking with Face ID. The phone keeps a private key and signs a one-time question once it has checked the person."""
from __future__ import annotations

import json
import secrets
import threading
import time

import webauthn
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, options_to_json, parse_client_data_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorAttachment, AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
    UserVerificationRequirement,
)

from .auth import Auth

QUESTION_SECONDS = 5 * 60
MAX_OPEN = 100  # anyone who can load the lock page can ask for questions
OWNER = b"workbench-owner"  # the same every time, so setting up again replaces the phone's old passkey
JUNK = (WebAuthnException, ValueError, TypeError, KeyError, AttributeError)


class PasskeyError(Exception):
    """The message is shown to the person."""


class Passkeys:
    def __init__(self, auth: Auth, site: str, now=time.time):
        self._auth, self._site, self._now = auth, site, now
        self._lock = threading.Lock()
        self._asked: dict[bytes, tuple[str, float]] = {}

    def _ask(self, purpose: str) -> bytes:
        question, now = secrets.token_bytes(32), self._now()
        with self._lock:
            live = [(q, a) for q, a in self._asked.items() if a[1] > now]
            self._asked = dict(live[-(MAX_OPEN - 1):])
            self._asked[question] = (purpose, now + QUESTION_SECONDS)
        return question

    def _take(self, answer: dict, purpose: str) -> bytes:
        """The question this answers. Each one can be answered once, for what it was asked for."""
        question = parse_client_data_json(base64url_to_bytes(answer["response"]["clientDataJSON"])).challenge
        with self._lock:
            asked_for, until = self._asked.pop(question, ("", 0))
        if asked_for != purpose or until <= self._now():
            raise ValueError("unknown or old question")
        return question

    def _known(self) -> list[PublicKeyCredentialDescriptor]:
        return [PublicKeyCredentialDescriptor(id=base64url_to_bytes(key_id)) for key_id in self._auth.passkeys()]

    def _expect(self, answer: dict, purpose: str) -> dict:
        return {"credential": answer, "expected_challenge": self._take(answer, purpose), "expected_rp_id": self._site,
                "expected_origin": f"https://{self._site}", "require_user_verification": True}

    def setup_options(self) -> dict:
        return json.loads(options_to_json(webauthn.generate_registration_options(
            rp_id=self._site, rp_name="Workbench", user_id=OWNER, user_name="Workbench", challenge=self._ask("add"),
            exclude_credentials=self._known(),
            authenticator_selection=AuthenticatorSelectionCriteria(
                authenticator_attachment=AuthenticatorAttachment.PLATFORM, resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED))))

    def add(self, answer: dict):
        try:
            made = webauthn.verify_registration_response(**self._expect(answer, "add"))
        except JUNK:
            raise PasskeyError("That didn't work. Try setting it up again.") from None
        self._auth.add_passkey(bytes_to_base64url(made.credential_id), bytes_to_base64url(made.credential_public_key),
                               made.sign_count)

    def unlock_options(self) -> dict | None:
        """None when no passkey has been set up."""
        known = self._known()
        if not known:
            return None
        return json.loads(options_to_json(webauthn.generate_authentication_options(
            rp_id=self._site, challenge=self._ask("unlock"), allow_credentials=known,
            user_verification=UserVerificationRequirement.REQUIRED)))

    def unlock(self, answer: dict) -> str:
        """A new session token."""
        try:
            expect = self._expect(answer, "unlock")
            key_id = answer["id"]
            saved = self._auth.passkeys()[key_id]
            seen = webauthn.verify_authentication_response(
                **expect, credential_public_key=base64url_to_bytes(saved["key"]), credential_current_sign_count=saved["count"])
            return self._auth.passkey_login(key_id, seen.new_sign_count)
        except JUNK:
            raise PasskeyError("That passkey was not accepted.") from None
