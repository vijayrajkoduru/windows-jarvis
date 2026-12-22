"""The update key and the signed manifest (clients/windows/packaging/sign_update.py)."""

import base64
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("cryptography")
PATH = Path(__file__).resolve().parents[1] / "clients/windows/packaging/sign_update.py"
spec = importlib.util.spec_from_file_location("sign_update", PATH)
signing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(signing)

from freefall import update  # noqa: E402


class Kept:
    """A place for the key that is not this PC's."""

    def __init__(self, seed=None):
        self.seed, self.writes = seed, 0

    def read(self):
        return self.seed

    def write(self, seed):
        self.seed, self.writes = seed, self.writes + 1


def test_the_key_is_made_once_and_only_its_public_half_goes_into_the_build(tmp_path):
    keys, store = tmp_path / "update_keys.json", Kept()
    keys.write_text('{"schema": 1, "keys": []}')
    said = signing.new_key(store, keys)
    assert said.startswith("A new key is in Windows Credential Manager") and store.writes == 1
    entry = json.loads(keys.read_text())["keys"][0]
    assert base64.b64decode(entry["ed25519"]) == signing.public_of(store.seed)
    assert signing.pack(store.seed) not in keys.read_text() and signing.pack(store.seed) not in said
    assert update.load_keys(keys) == [signing.public_of(store.seed)], "the app reads the file"
    again = signing.new_key(store, keys)
    assert again.startswith("The key in Windows Credential Manager is kept") and store.writes == 1
    assert len(json.loads(keys.read_text())["keys"]) == 1, "not added twice"


def test_a_release_signed_here_is_one_the_app_accepts_and_another_key_is_refused(tmp_path):
    keys, store = tmp_path / "update_keys.json", Kept()
    signing.new_key(store, keys)
    msi = tmp_path / "Freefall-windows-x64.msi"
    msi.write_bytes(b"an installer" * 1000)
    written = signing.sign(store, msi, "0.4.0", keys)
    assert [p.name for p in written] == ["freefall-update.json", "freefall-update.json.sig"]
    raw, signature = written[0].read_bytes(), written[1].read_bytes()
    update.verify_signature(raw, signature, update.load_keys(keys))
    found = update.parse_manifest(raw)
    asset = found.assets["windows-x64"]
    assert (found.tag, asset.name, asset.size) == ("v0.4.0", msi.name, 12000)
    assert found.notes_url == f"https://github.com/{update.FEED_REPO}/releases/tag/v0.4.0"
    with pytest.raises(update.UpdateError):
        update.verify_signature(raw + b" ", signature, update.load_keys(keys))
    with pytest.raises(signing.Refused, match="A build would refuse this"):
        signing.sign(Kept(bytes(32)), msi, "0.4.1", keys)
    with pytest.raises(signing.Refused, match="no update key"):
        signing.sign(Kept(), msi, "0.4.0", keys)
    with pytest.raises(signing.Refused, match="A build would refuse this"):
        signing.sign(store, msi, "four", keys)


def test_the_manifest_has_exactly_the_fields_the_app_reads(tmp_path):
    msi = tmp_path / "Freefall-windows-x64.msi"
    msi.write_bytes(b"x")
    when = datetime(2026, 12, 23, 1, 2, 3, tzinfo=timezone.utc)
    said = json.loads(signing.manifest("1.2.3", msi, "someone/jarvis", now=when))
    assert set(said) == update.TOP_KEYS and set(said["assets"]["windows-x64"]) == update.ASSET_KEYS["windows-x64"]
    assert said["published"] == "2026-12-23T01:02:03Z" and said["assets"]["windows-x64"]["publisher"] is None


def test_a_copy_of_the_key_is_made_and_brought_back_and_nothing_is_overwritten(tmp_path, capsys):
    store, copy = Kept(bytes(range(32))), tmp_path / "key.txt"
    assert signing.main(["backup", "--to", str(copy)], store) == 0
    assert signing.unpack(copy.read_text()) == bytes(range(32))
    assert signing.pack(bytes(range(32))) not in capsys.readouterr().out, "never printed"
    assert signing.main(["backup", "--to", str(copy)], store) == 1, "the copy is not overwritten"
    assert signing.main(["restore", "--from", str(copy)], store) == 1 and store.writes == 0, "a key is not replaced"
    empty = Kept()
    assert signing.main(["restore", "--from", str(copy)], empty) == 0 and empty.seed == bytes(range(32))
    copy.write_text("not a key")
    assert signing.main(["restore", "--from", str(copy)], Kept()) == 1


def test_the_build_asks_this_projects_releases():
    assert update.FEED_REPO == "vijayrajkoduru/windows-jarvis"
    assert len(update.load_keys()) == 1, "one update key is shipped"
