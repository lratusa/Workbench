"""Notifications on the phone (web push). Each message is encrypted for one phone, so Apple or Google can't read it.

Encryption is RFC 8291 and the signature RFC 8292, with the `cryptography` package.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .config import write_private

from .errors import JobError

# Only the push services of real browsers, so nobody can make this PC send requests elsewhere.
HOSTS = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")
CONTACT = "mailto:workbench@example.com"  # Apple wants an address here and refuses localhost
MAX_DEVICES = 10
PAUSES = (0, 5, 30)
_GONE = (404, 410)


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def _derive(secret: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    return HKDF(hashes.SHA256(), length, salt, info).derive(secret)


def encrypt(text: bytes, phone: bytes, auth: bytes, mine: ec.EllipticCurvePrivateKey | None = None, salt: bytes | None = None) -> bytes:
    mine, salt = mine or ec.generate_private_key(ec.SECP256R1()), salt or os.urandom(16)
    shared = mine.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), phone))
    point = _point(mine.public_key())
    secret = _derive(shared, auth, b"WebPush: info\0" + phone + point, 32)
    key = _derive(secret, salt, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _derive(secret, salt, b"Content-Encoding: nonce\0", 12)
    return salt + (4096).to_bytes(4, "big") + bytes([len(point)]) + point + AESGCM(key).encrypt(nonce, text + b"\x02", None)


def words_for(job: dict) -> tuple[str, str]:
    if job["state"] == "needs_choice":
        return f"Which project? {job['title']}", "Tap to choose."
    if job["state"] == "failed":
        return f"Didn't work: {job['title']}", (job["error"] or "").strip()[:200]
    if job.get("approved"):
        return f"Approved: {job['title']}", " ".join(re.sub(r"[*`#|>]+", "", job["approved"]["text"]).split())[:200]
    answer = re.sub(r"^[-:| ]+$", "", job["turns"][-1]["answer"] if job["turns"] else "", flags=re.M)  # table rulers
    answer = re.sub(r"[*`#|>]+", "", answer)
    return f"Done: {job['title']}", " ".join(answer.split())[:200]


class Push:
    def __init__(self, data_dir: Path, post=httpx.post, pauses=PAUSES, now=time.time):
        self._path = Path(data_dir) / "push.json"
        self._post = post
        self._pauses = pauses
        self._now = now
        self._lock = threading.Lock()
        self._state = {"private": "", "devices": []}
        if self._path.exists():
            self._state |= json.loads(self._path.read_text(encoding="utf-8"))
        if not self._state["private"]:
            made = ec.generate_private_key(ec.SECP256R1())
            self._state["private"] = b64(made.private_numbers().private_value.to_bytes(32, "big"))
            self._save()
        self._key = ec.derive_private_key(int.from_bytes(unb64(self._state["private"]), "big"), ec.SECP256R1())

    def _save(self):
        write_private(self._path, json.dumps(self._state))

    def key(self) -> str:
        return b64(_point(self._key.public_key()))

    def add(self, subscription: dict):
        try:
            address, keys = urlsplit(subscription["endpoint"]), subscription["keys"]
            host = address.hostname or ""
            good = address.scheme == "https" and address.port in (None, 443) and "@" not in address.netloc \
                and any(host == h or host.endswith("." + h) for h in HOSTS)
            device = {"endpoint": subscription["endpoint"], "p256dh": keys["p256dh"], "auth": keys["auth"]}
            encrypt(b"", unb64(device["p256dh"]), unb64(device["auth"]))  # refuses keys that make no sense
        except (KeyError, TypeError, ValueError, AttributeError):
            good = False
        if not good:
            raise JobError("This browser's notifications aren't supported.")
        with self._lock:
            others = [d for d in self._state["devices"] if d["endpoint"] != device["endpoint"]]
            self._state["devices"] = [*others, device][-MAX_DEVICES:]
            self._save()

    def remove(self, endpoint: str):
        with self._lock:
            self._state["devices"] = [d for d in self._state["devices"] if d["endpoint"] != endpoint]
            self._save()

    def clear(self):
        with self._lock:
            self._state["devices"] = []
            self._save()

    def tell(self, job: dict, unread: int):
        """News about a job, to every phone. Waits between tries, so call it in a thread of its own."""
        title, body = "手机工作台", "任务状态已更新，请解锁查看。"
        url = f"#/job/{job['id']}"
        if job.get("asking"):  # it stands still until the person decides
            body, url = "有一项操作等你确认，请解锁查看。", f"#/desk/job-{job['id']}"
        message = {"title": title, "body": body, "tag": job["id"], "url": url, "unread": unread}
        with self._lock:
            devices = list(self._state["devices"])
        threads = [threading.Thread(target=self._deliver, args=(d, message), daemon=True) for d in devices]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def test(self, endpoint: str):
        with self._lock:
            device = next((d for d in self._state["devices"] if d["endpoint"] == endpoint), None)
        if not device:
            raise JobError("Notifications aren't on for this phone.")
        message = {"title": "Workbench", "body": "Notifications work.", "tag": "test", "url": "#/settings", "unread": 0}
        if problem := self._deliver(device, message, pauses=(0,)):
            raise JobError(f"The notification didn't go out: {problem}")

    def _deliver(self, device: dict, message: dict, pauses=None) -> str | None:
        """Sends one message. Returns what went wrong, if anything."""
        endpoint = device["endpoint"]
        problem = None
        for pause in pauses or self._pauses:
            time.sleep(pause)
            try:
                body = encrypt(json.dumps(message, ensure_ascii=False).encode("utf-8", "replace"), unb64(device["p256dh"]), unb64(device["auth"]))
                res = self._post(endpoint, content=body, timeout=30, headers={
                    "Authorization": self._signature(endpoint), "Content-Encoding": "aes128gcm",
                    "Content-Type": "application/octet-stream", "TTL": "86400", "Urgency": "high", "Topic": message["tag"]})
            except httpx.HTTPError as exc:
                problem = f"no connection ({type(exc).__name__})"
                continue
            if res.status_code < 300:
                return None
            problem = f"refused ({res.status_code}) {res.text[:120]}"
            if res.status_code in _GONE:
                self.remove(endpoint)
                break
            if res.status_code < 500 and res.status_code != 429:
                break
        print(f"Notification not delivered to {urlsplit(endpoint).hostname}: {problem}", file=sys.stderr)
        return problem

    def _signature(self, endpoint: str) -> str:
        site = urlsplit(endpoint)
        claims = {"aud": f"{site.scheme}://{site.netloc}", "exp": int(self._now()) + 12 * 3600, "sub": CONTACT}
        signed = b64(b'{"typ":"JWT","alg":"ES256"}') + "." + b64(json.dumps(claims).encode())
        r, s = decode_dss_signature(self._key.sign(signed.encode(), ec.ECDSA(hashes.SHA256())))
        return f"vapid t={signed}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={self.key()}"
