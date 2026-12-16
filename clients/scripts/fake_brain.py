"""The real brain with the scripted fake model, for client tests.

Listens on a free loopback port, prints `PORT <n>`, and serves until stdin
closes. No model, no key, no network beyond 127.0.0.1; the task store is in
memory. Like `freefall serve`, it writes its authentication key to
~/.freefall/brain-<port>.json (server/auth.py), requires the client's proof,
and removes the key file when it exits; nothing else is written outside
--data-dir, where its acting lock is too (one per fake brain).

    python clients/scripts/fake_brain.py --data-dir .scratch/fake-brain
"""

import argparse
import asyncio
import sys
from pathlib import Path

from websockets.asyncio.server import serve

from freefall.config import Config
from freefall.safety import acting
from freefall.server import Hub, auth, socket_path


async def main(args) -> None:
    cfg = Config(
        provider=args.provider,
        decider="fake",
        stt="fake:search",
        data_dir=args.data_dir,
        drive_allowed=args.drive_allowed,
    )
    hub = Hub(cfg, require_auth=True)
    async with serve(
        hub.websocket, "127.0.0.1", 0, max_size=8 << 20, origins=[None], process_response=hub.process_response
    ) as server:
        port = server.sockets[0].getsockname()[1]
        # Its own acting lock: tests that act run side by side, each with
        # its own fake brain, and never block (or wait on) a real agent.
        acting.lock_path = lambda: Path(args.data_dir) / f"acting-{port}.lock"
        key_file = auth.key_path(socket_path(port).parent, port)
        key = auth.write_key(key_file)
        hub.set_auth_key(key, require=True)
        try:
            print(f"PORT {port}", flush=True)
            await asyncio.get_running_loop().run_in_executor(None, sys.stdin.read)
        finally:
            if auth.read_key(key_file) == key:
                key_file.unlink(missing_ok=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--provider", default="fake:demo")
    ap.add_argument("--data-dir", required=True)
    # Drive mode for clients other than the app that started the brain
    # (config drive_allowed). Off by default, as in the brain.
    ap.add_argument("--drive-allowed", action="store_true")
    asyncio.run(main(ap.parse_args()))
