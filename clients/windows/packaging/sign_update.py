"""The key that signs JARVIS's updates, and the signed manifest of a release.

The app installs an update only when the release's `freefall-update.json` is
signed by a key whose public half is in the build
(`src/freefall/update_keys.json`). The private half is kept in Windows
Credential Manager of the PC that makes the releases
(`JARVIS:UPDATE_SIGNING_KEY`) and nowhere else: not in the repository, not on
GitHub. Whoever has it can make every installed JARVIS install a program, so
nothing here prints it.

    python sign_update.py new-key
        once: makes the key and adds its public half to the build
    python sign_update.py sign --msi Freefall-windows-x64.msi --version 0.4.0
        writes freefall-update.json and freefall-update.json.sig beside the
        MSI; upload both to the release, with the MSI
    python sign_update.py backup --to E:\\jarvis-update-key.txt
        a copy for a USB stick: without the key no later update can be signed
    python sign_update.py restore --from E:\\jarvis-update-key.txt
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import sys
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
KEYS_FILE = ROOT / "src" / "freefall" / "update_keys.json"
TARGET = "JARVIS:UPDATE_SIGNING_KEY"
sys.path.insert(0, str(ROOT / "src"))


class Refused(Exception):
    """In plain words, for whoever runs this."""


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


class Store:
    """The private key's place: Windows Credential Manager, this user, this PC."""

    def __init__(self, target: str = TARGET):
        self.target = target

    def read(self) -> bytes | None:
        """The 32 bytes of the key; None: there is none."""
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        found = ctypes.POINTER(_Credential)()
        advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        advapi.CredFree.argtypes = [ctypes.c_void_p]
        if not advapi.CredReadW(self.target, 1, 0, ctypes.byref(found)):
            return None
        try:
            blob = ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize)
        finally:
            advapi.CredFree(found)
        return unpack(blob.decode("ascii", "replace"))

    def write(self, seed: bytes) -> None:
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        blob = pack(seed).encode("ascii")
        held = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        entry = _Credential(
            Type=1,  # generic
            TargetName=self.target,
            Comment="Signs JARVIS's updates. Keep a copy: sign_update.py backup",
            CredentialBlobSize=len(blob),
            CredentialBlob=ctypes.cast(held, ctypes.POINTER(ctypes.c_ubyte)),
            Persist=2,  # this PC, this user
            UserName="JARVIS",
        )
        advapi.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
        if not advapi.CredWriteW(ctypes.byref(entry), 0):
            raise Refused(f"Windows did not keep the key (error {ctypes.get_last_error()}).")


def pack(seed: bytes) -> str:
    return base64.b64encode(seed).decode("ascii")


def unpack(text: str) -> bytes:
    try:
        seed = base64.b64decode("".join(text.split()), validate=True)
    except ValueError:
        seed = b""
    if len(seed) != 32:
        raise Refused("That is not an update key (32 bytes, base64).")
    return seed


def public_of(seed: bytes) -> bytes:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    raw = serialization.Encoding.Raw, serialization.PublicFormat.Raw
    return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(*raw)


def shipped(keys_file: Path) -> list[dict]:
    try:
        return list(json.loads(keys_file.read_text(encoding="utf-8"))["keys"])
    except FileNotFoundError:
        return []


def ship(public: bytes, keys_file: Path, today: datetime | None = None) -> bool:
    """Adds the public half to the build's key file. False: it is in already."""
    have, mine = shipped(keys_file), pack(public)
    if any(entry.get("ed25519") == mine for entry in have):
        return False
    have.append({"id": f"{today or datetime.now(timezone.utc):%Y-%m}", "ed25519": mine})
    keys_file.write_text(json.dumps({"schema": 1, "keys": have}, indent=2) + "\n", encoding="utf-8")
    return True


def new_key(store, keys_file: Path = KEYS_FILE) -> str:
    """Makes the key, once. A key that exists is kept: installed copies trust it."""
    seed = store.read()
    if seed is None:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        raw = serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
        seed = Ed25519PrivateKey.generate().private_bytes(*raw)
        store.write(seed)
        if store.read() != seed:
            raise Refused("The key was not kept by Windows, so nothing was changed.")
        made = "A new key is in Windows Credential Manager"
    else:
        made = "The key in Windows Credential Manager is kept"
    added = ship(public_of(seed), keys_file)
    return f"{made}. Its public half {'was added to' if added else 'is already in'} {keys_file.name}."


def manifest(version: str, msi: Path, repo: str, publisher: str | None = None, now: datetime | None = None) -> bytes:
    """The release's manifest for the Windows installer, as the app reads it (schema 1)."""
    data = msi.read_bytes()
    asset = {"name": msi.name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "publisher": publisher}
    said = {
        "schema": 1,
        "version": version,
        "tag": f"v{version}",
        "published": f"{now or datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}",
        "notes_url": f"https://github.com/{repo}/releases/tag/v{version}",
        "assets": {"windows-x64": asset},
    }
    return (json.dumps(said, indent=2, sort_keys=True) + "\n").encode("utf-8")


def sign(store, msi: Path, version: str, keys_file: Path = KEYS_FILE, publisher: str | None = None) -> list[Path]:
    """Writes the manifest and its signature beside the MSI, after proving
    that a build with `keys_file` accepts them."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from freefall import update

    seed = store.read()
    if seed is None:
        raise Refused("There is no update key on this PC. Make one (new-key) or bring it back (restore).")
    if not msi.is_file():
        raise Refused(f"{msi} is not there.")
    raw = manifest(version, msi, update.FEED_REPO, publisher)
    signature = base64.b64encode(Ed25519PrivateKey.from_private_bytes(seed).sign(raw)) + b"\n"
    try:
        update.verify_signature(raw, signature, update.load_keys(keys_file))
        update.parse_manifest(raw)
    except update.UpdateError as exc:
        raise Refused(f"A build would refuse this: {exc} Nothing was written.") from None
    out = [msi.with_name(update.MANIFEST_NAME), msi.with_name(update.SIGNATURE_NAME)]
    out[0].write_bytes(raw)
    out[1].write_bytes(signature)
    return out


def main(argv: list[str] | None = None, store=None) -> int:
    parser = argparse.ArgumentParser(description="JARVIS's update key and a release's signed manifest")
    sub = parser.add_subparsers(dest="what", required=True)
    sub.add_parser("new-key")
    signs = sub.add_parser("sign")
    signs.add_argument("--msi", type=Path, required=True)
    signs.add_argument("--version", required=True)
    signs.add_argument("--publisher")
    sub.add_parser("backup").add_argument("--to", type=Path, required=True)
    sub.add_parser("restore").add_argument("--from", dest="source", type=Path, required=True)
    args = parser.parse_args(argv)
    store = store or Store()
    try:
        if args.what == "new-key":
            print(new_key(store))
        elif args.what == "sign":
            for path in sign(store, args.msi, args.version, publisher=args.publisher):
                print(f"written: {path}")
        elif args.what == "backup":
            seed = store.read()
            if seed is None:
                raise Refused("There is no update key on this PC.")
            if args.to.exists():
                raise Refused(f"{args.to} exists already; it is not overwritten.")
            args.to.write_text(pack(seed) + "\n", encoding="ascii")
            print(f"A copy of the key is in {args.to}. Keep it where only you can reach it.")
        else:
            if store.read() is not None:
                raise Refused("This PC has an update key already; it is not replaced.")
            store.write(unpack(args.source.read_text(encoding="ascii")))
            print("The key is back in Windows Credential Manager.")
    except (Refused, OSError) as exc:
        print(f"Not done: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
