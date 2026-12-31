"""A passkey held by the test instead of a phone. Produces the same answers a browser would send."""
import hashlib
import json
import secrets

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import bytes_to_base64url as b64

PRESENT, VERIFIED, HAS_KEY = 1, 4, 64


class SoftPasskey:
    def __init__(self, site="pc.example.ts.net", origin=None, verified=True):
        self.site, self.origin = site, origin or f"https://{site}"
        self.flags = PRESENT | (VERIFIED if verified else 0)
        self.id = secrets.token_bytes(20)
        self.key = ec.generate_private_key(ec.SECP256R1())

    def _client_data(self, kind, options):
        return json.dumps({"type": kind, "challenge": options["challenge"], "origin": self.origin}).encode()

    def _device_data(self, flags, extra=b""):
        return hashlib.sha256(self.site.encode()).digest() + bytes([flags]) + bytes(4) + extra

    def _answer(self, **response):
        return {"id": b64(self.id), "rawId": b64(self.id), "type": "public-key",
                "response": {k: b64(v) for k, v in response.items()}}

    def create(self, options):
        point = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32, "big"), -3: point.y.to_bytes(32, "big")})
        data = self._device_data(self.flags | HAS_KEY, bytes(16) + len(self.id).to_bytes(2, "big") + self.id + cose)
        return self._answer(clientDataJSON=self._client_data("webauthn.create", options),
                            attestationObject=cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data}))

    def get(self, options):
        client, data = self._client_data("webauthn.get", options), self._device_data(self.flags)
        signature = self.key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self._answer(clientDataJSON=client, authenticatorData=data, signature=signature)
