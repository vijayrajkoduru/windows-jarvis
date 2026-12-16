"""Mutual authentication between the brain and its clients.

Before this, any local process could open a session on 127.0.0.1:8765 (and
spend the user's API keys, hold the acting lock or break MCP control), and a
process that took the port first was used as the brain without question: the
app sent it screen frames and ran the mouse and keyboard commands it sent
back.

At start the brain writes a random key to ~/.freefall/brain-<port>.json,
readable only by the user (POSIX 0700 directory; the user profile's ACLs on
Windows). The key never crosses the wire:

1. The client sends a random nonce in the WebSocket handshake
   (`X-Freefall-Nonce`).
2. The brain answers with `X-Freefall-Proof` = HMAC-SHA256(key,
   "freefall-brain:" + nonce) and its own random `X-Freefall-Challenge`. The
   client checks the proof before it sends anything else, so a process
   squatting on the port learns nothing and gets no frames.
3. The client puts `client_proof` = HMAC-SHA256(key, "freefall-client:" +
   challenge) in session.create. With auth required, a session without a
   valid proof is closed before it is created.

What this does not stop: a process running as the same user can read the
key file, as it can read the user's API keys; it could also drive the
computer itself. Other users on the same computer, and anything that cannot
read the user's profile, are kept out.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
from pathlib import Path

NONCE_HEADER = "X-Freefall-Nonce"
PROOF_HEADER = "X-Freefall-Proof"
CHALLENGE_HEADER = "X-Freefall-Challenge"
CLIENT_PROOF_FIELD = "client_proof"
_HEX64 = re.compile(r"[0-9a-f]{64}")


def key_path(directory: Path, port: int) -> Path:
    return directory / f"brain-{port}.json"


def write_key(path: Path) -> bytes:
    """A fresh 32-byte key, written atomically with this brain's pid."""
    key = secrets.token_bytes(32)
    fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "pid": os.getpid(), "key": key.hex()}, fh)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return key


def read_key(path: Path) -> bytes | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        key = data["key"]
        if not isinstance(key, str) or not _HEX64.fullmatch(key):
            return None
        return bytes.fromhex(key)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def new_nonce() -> str:
    return secrets.token_hex(32)


def valid_nonce(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX64.fullmatch(value))


def brain_proof(key: bytes, nonce: str) -> str:
    return hmac.new(key, b"freefall-brain:" + nonce.encode("ascii"), hashlib.sha256).hexdigest()


def client_proof(key: bytes, challenge: str) -> str:
    return hmac.new(key, b"freefall-client:" + challenge.encode("ascii"), hashlib.sha256).hexdigest()


def proof_ok(expected: str, presented: object) -> bool:
    return isinstance(presented, str) and hmac.compare_digest(expected.encode(), presented.encode())


def is_loopback_host(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost") or host.startswith("127.")
