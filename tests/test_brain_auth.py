"""Brain and client prove they share the key in ~/.freefall/brain-<port>.json.

Before this, any local process could open a session on 127.0.0.1:8765, and a
process that took the port first was used as the brain without question.
Now the brain proves itself in the handshake (HMAC of the client's nonce)
and, with auth required, a session.create without the client's HMAC of the
brain's challenge is closed before a session exists. The key never crosses
the wire.
"""

import asyncio
import json
import os
import sys

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed

from freefall.config import Config
from freefall.server import Hub, auth, default_require_auth

KEY = bytes(range(32))
CREATE = {"mode": "dry-run", "modes": ["dry-run"]}


async def _session(hub: Hub, *, nonce: str | None, proof=None, use_challenge=True, key=KEY):
    """Open a session; return (handshake headers, outcome) where outcome is
    "open" if the brain kept the session or the close reason."""
    async with listen(
        hub.websocket, "127.0.0.1", 0, origins=[None], process_response=hub.process_response
    ) as server:
        port = server.sockets[0].getsockname()[1]
        headers = {auth.NONCE_HEADER: nonce} if nonce else {}
        async with connect(f"ws://127.0.0.1:{port}/v1/session", additional_headers=headers, proxy=None) as ws:
            got = ws.response.headers
            data = dict(CREATE)
            challenge = got.get(auth.CHALLENGE_HEADER)
            if proof is not None:
                data[auth.CLIENT_PROOF_FIELD] = proof
            elif use_challenge and challenge:
                data[auth.CLIENT_PROOF_FIELD] = auth.client_proof(key, challenge)
            await ws.send(json.dumps({"type": "session.create", "data": data}))
            try:
                async with asyncio.timeout(3):
                    while not hub.sessions:
                        await asyncio.sleep(0.01)
                return got, "open"
            except TimeoutError:
                pass
            try:
                async with asyncio.timeout(3):
                    while True:
                        await ws.recv()
            except ConnectionClosed as exc:
                return got, exc.rcvd.reason if exc.rcvd else "closed"


def hub(require=True, key=KEY):
    return Hub(Config(provider="fake:demo", decider="local"), auth_key=key, require_auth=require)


def test_the_brain_proves_it_knows_the_key():
    nonce = auth.new_nonce()
    got, outcome = asyncio.run(_session(hub(), nonce=nonce))
    assert got[auth.PROOF_HEADER] == auth.brain_proof(KEY, nonce)
    assert auth.valid_nonce(got[auth.CHALLENGE_HEADER])
    assert outcome == "open"


def test_a_brain_with_another_key_fails_the_clients_check():
    nonce = auth.new_nonce()
    got, _ = asyncio.run(_session(hub(key=bytes(32)), nonce=nonce, use_challenge=False))
    assert got[auth.PROOF_HEADER] != auth.brain_proof(KEY, nonce)


def test_required_auth_closes_a_session_without_a_proof():
    _, outcome = asyncio.run(_session(hub(), nonce=None))
    assert outcome.startswith("unauthenticated")


def test_required_auth_closes_a_session_with_a_wrong_proof():
    _, outcome = asyncio.run(_session(hub(), nonce=auth.new_nonce(), proof="0" * 64))
    assert outcome.startswith("unauthenticated")


def test_a_proof_for_another_key_is_refused():
    _, outcome = asyncio.run(_session(hub(), nonce=auth.new_nonce(), key=bytes(32)))
    assert outcome.startswith("unauthenticated")


def test_a_proof_without_a_challenge_is_refused():
    # No nonce sent, so the brain issued no challenge; a made-up proof fails.
    _, outcome = asyncio.run(_session(hub(require=False), nonce=None, proof="a" * 64))
    assert outcome.startswith("unauthenticated")


def test_optional_auth_lets_an_older_client_in_but_still_checks_a_proof():
    _, outcome = asyncio.run(_session(hub(require=False), nonce=None))
    assert outcome == "open"
    _, outcome = asyncio.run(_session(hub(require=False), nonce=auth.new_nonce(), proof="0" * 64))
    assert outcome.startswith("unauthenticated")


def test_the_proof_never_reaches_the_session(monkeypatch):
    from freefall.server import session as session_mod

    seen = []
    original = session_mod.Session.create

    async def create(self, data):
        seen.append(dict(data))
        return await original(self, data)

    monkeypatch.setattr(session_mod.Session, "create", create)
    _, outcome = asyncio.run(_session(hub(), nonce=auth.new_nonce()))
    assert outcome == "open"
    assert seen and auth.CLIENT_PROOF_FIELD not in seen[0]


def test_a_bad_nonce_gets_no_proof():
    got, _ = asyncio.run(_session(hub(require=False), nonce="not-hex"))
    assert auth.PROOF_HEADER not in got


def test_no_key_no_headers_and_no_check():
    h = Hub(Config(provider="fake:demo", decider="local"))
    got, outcome = asyncio.run(_session(h, nonce=auth.new_nonce()))
    assert auth.PROOF_HEADER not in got and outcome == "open"


def test_key_file_round_trip_and_private(tmp_path):
    path = auth.key_path(tmp_path, 8765)
    key = auth.write_key(path)
    assert auth.read_key(path) == key and len(key) == 32
    data = json.loads(path.read_text())
    assert data["pid"] == os.getpid()
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o077 == 0
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("body", ["", "{}", '{"key": "zz"}', '{"key": "' + "a" * 63 + '"}', "not json"])
def test_a_bad_key_file_reads_as_none(tmp_path, body):
    path = tmp_path / "brain-1.json"
    path.write_text(body)
    assert auth.read_key(path) is None


def test_auth_is_required_off_macos_and_always_off_loopback(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert default_require_auth("127.0.0.1") is True
    monkeypatch.setattr(sys, "platform", "darwin")
    assert default_require_auth("127.0.0.1") is False
    assert default_require_auth("0.0.0.0") is True


def test_proofs_are_domain_separated():
    n = auth.new_nonce()
    assert auth.brain_proof(KEY, n) != auth.client_proof(KEY, n)
