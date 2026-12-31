"""A separately visible Workbench console. Only the console holds the per-window bearer secret."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil


class Windows:
    def __init__(self, settings, spawn=subprocess.Popen):
        self._settings = settings
        self._spawn = spawn
        self._dir = settings.data_dir / "windows"
        self._dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._seen = {}

    def _active(self, job_id):
        if not re.fullmatch(r"[0-9a-f]{12}", job_id):
            return None
        try:
            meta = json.loads((self._dir / (job_id + ".json")).read_bytes())
            proc = psutil.Process(meta["pid"])
            if proc.is_running() and abs(proc.create_time() - meta["born"]) < .01:
                return meta
        except (OSError, ValueError, TypeError, KeyError, psutil.Error):
            pass

    def status(self, job_id, version):
        with self._lock:
            meta = self._active(job_id)
            if not meta or meta.get("version") != version:
                return "closed"
            if time.monotonic() - self._seen.get(job_id, -1e9) < 15:
                return "open"
            return "opening" if time.time() - meta["born"] < 20 else "unconfirmed"

    def verify(self, job_id, token, version):
        if not token or len(token) != 43:
            return False
        with self._lock:
            meta = self._active(job_id)
            if not meta or meta.get("version") != version or not hmac.compare_digest(meta["digest"], hashlib.sha256(token.encode()).hexdigest()):
                return False
            self._seen[job_id] = time.monotonic()
            return True

    def instance(self, job_id, version):
        """Include the exact display instance in the phone's confirmation, never its bearer."""
        with self._lock:
            meta = self._active(job_id)
            if meta and meta.get("version")==version:
                return meta["digest"]
            return None

    def close(self, job_id, version, expected):
        # Revoking just this token makes both old and new displays exit on their next poll.
        # Never terminate the console host or a Windows Terminal process shared with other tabs.
        with self._lock:
            if self.instance(job_id, version)!=expected:
                return False
            if expected:
                (self._dir / (job_id+".json")).unlink(missing_ok=True)
                self._seen.pop(job_id,None)
            return True

    def open(self, job_id, version):
        if not re.fullmatch(r"[0-9a-f]{12}", job_id):
            raise ValueError("Unknown job")
        with self._lock:
            state = self.status(job_id, version)
            if state not in ("closed", "unconfirmed"):
                return state
            token = secrets.token_urlsafe(32)
            exe = Path(sys.executable)
            if os.name=="nt" and exe.with_name("pythonw.exe").is_file():
                exe = exe.with_name("pythonw.exe")
            # No prompt, project path, or bearer value on the command line. No shell or synthesized keyboard input.
            args = [str(exe), "-I", "-B", "-X", "utf8", "-u", str(Path(__file__).with_name("console.py")),
                    job_id, str(self._settings.port)]
            env = {k:v for k,v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE"}}
            proc = self._spawn(args, cwd=self._dir, env={**env, "WORKBENCH_WINDOW_TOKEN": token},
                               creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 16), close_fds=True)
            meta = {"version": version, "pid": proc.pid, "born": psutil.Process(proc.pid).create_time(),
                    "digest": hashlib.sha256(token.encode()).hexdigest()}
            tmp = self._dir / (job_id + ".tmp")
            tmp.write_text(json.dumps(meta), encoding="utf-8")
            os.replace(tmp, tmp.with_suffix(".json"))
            self._seen.pop(job_id, None)
            return "opening"
