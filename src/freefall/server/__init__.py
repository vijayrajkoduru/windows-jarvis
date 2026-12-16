"""WebSocket sessions and an owner-only local control channel.

POSIX uses a unix socket in ~/.freefall (0700). Windows has no asyncio unix
server, so there the control channel is a loopback TCP port; its port and a
random per-run token go to ~/.freefall/control-<port>.json, protected by the
user profile's ACLs, and every request must carry that token.
"""

import asyncio
import hmac
import json
import logging
import os
import secrets
import struct
import sys
import tempfile
from pathlib import Path

from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed, InvalidMessage, InvalidUpgrade

from . import auth
from .dispatch import DryRunOnly, MissingKey
from .session import Session


def socket_path(port):
    directory = Path.home() / ".freefall"
    if sys.platform == "win32":
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f"control-{port}.json"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.stat()
    if info.st_uid == os.getuid() and info.st_mode & 0o077 and not info.st_mode & 0o022:
        # Made earlier under the default umask: others could read it but never
        # write to it, so nothing can have been planted and tightening is safe.
        directory.chmod(0o700)
        info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("~/.freefall must be private (0700)")
    return directory / f"control-{port}.sock"


# The app that starts this brain puts a fresh random token here (public
# #958). Read once and removed from the environment, so programs the brain
# starts never inherit it; never logged, never written anywhere.
OWNER_TOKEN_ENV = "FREEFALL_OWNER_TOKEN"


def take_owner_token() -> str | None:
    token = os.environ.pop(OWNER_TOKEN_ENV, None)
    return token if token and len(token) >= 32 else None


class Hub:
    def __init__(self, cfg, owner_token=None, *, auth_key: bytes | None = None, require_auth: bool = False):
        self.cfg = cfg
        self.sessions = set()
        # A session that presents this token in session.create is the app
        # that started the brain: it may set the user's settings (Drive,
        # confirmations, the Live provider). Every other session can only
        # make them stricter than the brain's own config.
        self._owner_token = owner_token
        # server/auth.py: the key in ~/.freefall/brain-<port>.json. With
        # require_auth, a session.create without a valid client proof is
        # refused; without it, a proof that is present must still be valid.
        self._auth_key = auth_key
        self.require_auth = require_auth and auth_key is not None

    def set_auth_key(self, key: bytes, *, require: bool) -> None:
        """For a brain that learns its port (and so its key file) only after
        binding port 0: clients/scripts/fake_brain.py."""
        self._auth_key = key
        self.require_auth = require

    def process_response(self, connection, request, response):
        """websockets hook: prove this brain to a client that sent a nonce, and
        give it a challenge to answer in session.create."""
        if self._auth_key is None or response.status_code != 101:
            return None
        nonce = request.headers.get(auth.NONCE_HEADER)
        if not auth.valid_nonce(nonce):
            return None
        challenge = auth.new_nonce()
        connection.freefall_challenge = challenge
        response.headers[auth.PROOF_HEADER] = auth.brain_proof(self._auth_key, nonce)
        response.headers[auth.CHALLENGE_HEADER] = challenge
        return None

    def authenticated(self, ws, data) -> bool:
        """Checks and removes the client proof from session.create's data."""
        presented = data.pop(auth.CLIENT_PROOF_FIELD, None)
        if self._auth_key is None:
            return True
        challenge = getattr(ws, "freefall_challenge", None)
        if presented is None:
            return not self.require_auth
        if challenge is None:
            return False
        return auth.proof_ok(auth.client_proof(self._auth_key, challenge), presented)

    def is_owner(self, data) -> bool:
        presented = data.pop("owner_token", None)
        token = self._owner_token
        if token is None or not isinstance(presented, str):
            return False
        return hmac.compare_digest(presented.encode(), token.encode())

    async def websocket(self, ws):
        if ws.request.path != "/v1/session":
            await ws.close(1008, "expected /v1/session")
            return
        s = Session(self.cfg, ws)
        try:
            async with asyncio.timeout(10):
                raw = await ws.recv()
            if not isinstance(raw, str):
                raise ValueError
            first = json.loads(raw)
            if not isinstance(first["data"], dict):
                raise ValueError
            if first["type"] != "session.create":
                raise ValueError
            if not self.authenticated(ws, first["data"]):
                await ws.close(1008, "unauthenticated: this client did not prove it knows the brain's key")
                return
            s.owner = self.is_owner(first["data"])  # pops the token before anything sees the data
            await s.create(first["data"])
            self.sessions.add(s)
            async for msg in ws:
                try:
                    await s.receive(msg)
                except DryRunOnly as exc:
                    await s.emit("error", code="dry_run_only", message=str(exc))
                except MissingKey as exc:
                    await s.emit("error", code="missing_key", message=str(exc))
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    RecursionError,
                    OverflowError,
                    SyntaxError,
                    struct.error,
                    OSError,
                ):
                    await s.emit(
                        "error",
                        code="bad_event",
                        message="Invalid event or busy session",
                    )
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, TimeoutError):
            await ws.close(1008, "invalid session.create or missing consent")
        except ConnectionClosed:
            pass
        finally:
            self.sessions.discard(s)
            await s.close()

    async def control(self, reader, writer, *, token=None):
        try:
            async with asyncio.timeout(5):
                line = await reader.readline()
            req = json.loads(line)
            if token is not None:  # Windows loopback port: anyone local can connect
                presented = req.pop("token", None) if isinstance(req, dict) else None
                if not isinstance(presented, str) or not hmac.compare_digest(presented, token):
                    raise ValueError("unauthorized")
            if not self.sessions:
                result = {"offline": True}
            elif len(self.sessions) > 1:
                raise ValueError("connect only one app for MCP control")
            else:
                result = {"value": await next(iter(self.sessions)).call(**req)}
        except ValueError as exc:
            result = {"error": str(exc)}
        except Exception:
            result = {"error": "control request failed"}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()


class _WindowsControl:
    """Loopback control server plus its endpoint file, removed on exit."""

    def __init__(self, server, path):
        self.server = server
        self.path = path

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.path.unlink(missing_ok=True)
        self.server.close()
        await self.server.wait_closed()
        return False


async def _start_windows_control(hub, path):
    token = secrets.token_hex(32)
    server = await asyncio.start_server(lambda r, w: hub.control(r, w, token=token), "127.0.0.1", 0, limit=256 << 10)
    path = Path(path)
    tmp = None
    try:
        fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        tmp = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"port": server.sockets[0].getsockname()[1], "token": token}))
        os.replace(tmp, path)
    except BaseException:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        server.close()
        await server.wait_closed()
        raise
    return _WindowsControl(server, path)


class _ProbeFilter(logging.Filter):
    """Drop websockets' "opening handshake failed" traceback when the peer was
    only checking the port: the macOS app connects and closes to see whether a
    brain is listening, and plain HTTP clients send `Connection: close`. Any
    other handshake failure keeps its traceback."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.getMessage() != "opening handshake failed" or not record.exc_info:
            return True
        exc = record.exc_info[1]
        probe = isinstance(exc, InvalidUpgrade) or (
            isinstance(exc, InvalidMessage) and isinstance(exc.__cause__, EOFError)
        )
        return not probe


def ws_logger() -> logging.Logger:
    log = logging.getLogger("freefall.server.ws")
    if not any(isinstance(f, _ProbeFilter) for f in log.filters):
        log.addFilter(_ProbeFilter())
    return log


def default_require_auth(host: str) -> bool:
    """Required on Windows and Linux, whose clients prove themselves, and
    always when the brain listens beyond loopback. Optional on macOS until
    the macOS app sends a proof (a proof it sends is still checked)."""
    return sys.platform != "darwin" or not auth.is_loopback_host(host)


async def serve(host, port, cfg, *, require_auth: bool | None = None):
    path = socket_path(port)
    key_file = auth.key_path(path.parent, port)
    key = auth.write_key(key_file)
    if require_auth is None:
        require_auth = default_require_auth(host)
    hub = Hub(cfg, owner_token=take_owner_token(), auth_key=key, require_auth=require_auth)
    try:
        async with listen(
            hub.websocket,
            host,
            port,
            max_size=8 << 20,
            origins=[None],
            logger=ws_logger(),
            process_response=hub.process_response,
        ):
            if sys.platform == "win32":
                control = await _start_windows_control(hub, path)
            else:
                control = await asyncio.start_unix_server(hub.control, path)
            async with control:
                await asyncio.Future()
    finally:
        if auth.read_key(key_file) == key:  # a newer brain on this port keeps its own
            key_file.unlink(missing_ok=True)
