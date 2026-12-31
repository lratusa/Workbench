"""Passcode login, sessions and saved passkeys. This page can run commands on the PC, so being on the tailnet is not enough."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from pathlib import Path

from .config import write_private

SESSION_SECONDS = 90 * 86400
MAX_MISSES = 5
LOCK_SECONDS = 15 * 60


class Locked(Exception):
    pass


def _scrypt(passcode: str, salt: bytes) -> str:
    return hashlib.scrypt(passcode.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Auth:
    def __init__(self, data_dir: Path, now=time.time):
        self._path = Path(data_dir) / "auth.json"
        self._now = now
        self._lock = threading.Lock()
        self._misses: dict[str, list[float]] = {}
        self._state = {"salt": "", "hash": "", "sessions": {}, "passkeys": {}}
        if self._path.exists():
            self._state |= json.loads(self._path.read_text(encoding="utf-8"))

    def _save(self):
        write_private(self._path, json.dumps(self._state))

    def set_passcode(self, passcode: str):
        salt = secrets.token_bytes(16)
        with self._lock:
            self._state = {"salt": salt.hex(), "hash": _scrypt(passcode, salt), "sessions": {}, "passkeys": {}}
            self._save()

    def login(self, passcode: str, device: str) -> str | None:
        with self._lock:
            now = self._now()
            misses = [t for t in self._misses.get(device, []) if now - t < LOCK_SECONDS]
            if len(misses) >= MAX_MISSES:
                raise Locked
            good = self._state["hash"] and hmac.compare_digest(
                _scrypt(passcode, bytes.fromhex(self._state["salt"])), self._state["hash"])
            if not good:
                self._misses[device] = misses + [now]
                return None
            self._misses.pop(device, None)
            return self._new_session()

    def _new_session(self) -> str:
        now, token = self._now(), secrets.token_urlsafe(32)
        live = {k: v for k, v in self._state["sessions"].items() if v > now}
        self._state["sessions"] = {**live, _digest(token): now + SESSION_SECONDS}
        self._save()
        return token

    def passkeys(self) -> dict[str, dict]:
        """Public keys only; the private half never leaves the phone."""
        return dict(self._state["passkeys"])

    def add_passkey(self, key_id: str, public_key: str, count: int):
        with self._lock:
            self._state["passkeys"][key_id] = {"key": public_key, "count": count, "added": self._now()}
            self._save()

    def passkey_login(self, key_id: str, count: int) -> str:
        """Call only after the passkey's answer has been checked (see passkeys.py)."""
        with self._lock:
            self._state["passkeys"][key_id]["count"] = count
            return self._new_session()

    def check(self, token: str | None) -> bool:
        return bool(token) and self._state["sessions"].get(_digest(token), 0) > self._now()

    def logout(self, token: str):
        with self._lock:
            if self._state["sessions"].pop(_digest(token), None):
                self._save()
