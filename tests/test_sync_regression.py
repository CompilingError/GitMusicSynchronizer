"""M1 regression checks for Windows credentials and layered synchronization."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from functools import partial
from http.server import ThreadingHTTPServer
from ipaddress import ip_network
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
import wave

from gitmusicsync.adapters import http_client, http_server
from gitmusicsync.adapters.client_history import open_history
from gitmusicsync.adapters.files import Catalog, LocalLibrary
from gitmusicsync.adapters.published_index import PublishedIndex
from gitmusicsync.application.client import SyncOptions, sync
from gitmusicsync.application.host import publish


@unittest.skipUnless(os.name == "nt", "requires Windows DPAPI")
class CredentialTests(unittest.TestCase):
    def test_cli_encrypts_and_concurrently_migrates_token(self):
        with TemporaryDirectory(prefix="gms-credentials-") as area:
            root = Path(area) / "music"
            root.mkdir()
            config = Path(area) / "host.json"
            env = {**os.environ, "LOCALAPPDATA": area}

            def cli(*args):
                result = subprocess.run(
                    ["cmd", "/d", "/c", "gms.cmd", *args, "--config", str(config)],
                    cwd=Path(__file__).resolve().parents[1],
                    capture_output=True, text=True, env=env, timeout=20,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout.strip()

            setup = ("setup", "host", "--root", str(root), "--port", "8765")
            cli(*setup)
            generated = cli("token")
            self.assertEqual(len(generated), 43)
            stored = json.loads(config.read_bytes())
            self.assertNotIn("token", stored)
            self.assertFalse(generated in config.read_text(encoding="utf-8"))
            cli(*setup)
            self.assertTrue(cli("token") == generated)

            legacy = secrets.token_urlsafe(32)
            stored.pop("token_dpapi")
            config.write_text(json.dumps({**stored, "token": legacy}), encoding="utf-8")
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: cli("token"), range(4)))
            self.assertTrue(all(value == legacy for value in results))
            migrated = json.loads(config.read_bytes())
            self.assertFalse(legacy in config.read_text(encoding="utf-8"))
            migrated.pop("token_dpapi")
            self.assertEqual(migrated, stored)
            self.assertTrue(cli("token") == legacy)


def write_audio(path, frames, *, liked):
    from mutagen.id3 import TMOO
    from mutagen.wave import WAVE

    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        output.writeframes(frames)
    if liked:
        file = WAVE(path)
        file.add_tags()
        file.tags.add(TMOO(encoding=3, text=["2026-11-30 13:10:43"]))
        file.save()


@contextmanager
def loopback(roots, index, library_id, token):
    handler = partial(http_server.Handler, roots, index, library_id, f"Bearer {token}".encode("ascii"))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=5)


class SyncTests(unittest.TestCase):
    def setUp(self):
        area = self.enterContext(TemporaryDirectory(prefix="gms-sync-"))
        root = Path(area)
        self.roots = {"main": root / "main", "opus": root / "opus"}
        self.destination = root / "downloads"
        self.index = PublishedIndex(root / "published.sqlite3")
        self.library_id = secrets.token_hex(16)
        self.token = secrets.token_urlsafe(32)
        stem = "Album/Track-" + secrets.token_hex(3)
        self.original = self.roots["main"] / (stem + ".wav")
        self.variant = self.roots["opus"] / (stem + ".opus")
        self.download = self.destination / self.original.relative_to(self.roots["main"])
        self.port = self.enterContext(loopback(self.roots, self.index, self.library_id, self.token))

    def read_status(self, headers):
        url = f"http://127.0.0.1:{self.port}/manifest/main/liked"
        opener = build_opener(ProxyHandler({}))
        with self.assertRaises(HTTPError) as response:
            opener.open(Request(url, headers=headers), timeout=5)
        return response.exception.code

    def connect_over_loopback(self):
        # Only peer discovery and the address gate are adapted for localhost.
        # HTTP routing, signature checks, SQLite, and file writes are real.
        self.enterContext(patch.object(http_server, "TAILNET", ip_network("127.0.0.0/8")))
        self.enterContext(patch.object(http_client, "checked_tailscale_ip", return_value="127.0.0.1"))
        self.enterContext(patch.object(http_client, "connected_status", return_value={
            "Peer": {"local": {"TailscaleIPs": ["127.0.0.1"], "InNetworkMap": True}},
        }))
        self.remote = http_client.RemoteLibrary({"host": "127.0.0.1", "port": self.port, "token": self.token})

    def test_http_requires_tailnet_and_token(self):
        self.assertEqual(self.read_status({"Authorization": f"Bearer {self.token}"}), 403)
        self.connect_over_loopback()
        self.assertEqual(self.read_status({}), 401)

    def run_sync(self, *, source="main", mode="liked", dry_run=False, alternates=frozenset()):
        options = SyncOptions(source, mode, dry_run, alternates)
        with open_history(self.destination, source, dry_run=dry_run) as history:
            return sync(LocalLibrary(self.destination), self.remote, history, options)

    def test_preview_pull_delta_and_archive_with_an_existing_database(self):
        self.connect_over_loopback()
        initial = secrets.token_bytes(128)
        write_audio(self.original, initial, liked=True)
        write_audio(self.roots["main"] / "Excluded.wav", initial, liked=False)
        publish(self.roots, self.index, "main", Catalog)
        self.assertEqual(self.run_sync(dry_run=True), 0)
        self.assertFalse(self.destination.exists())

        history_path = self.destination / ".gitmusicsync" / "tracks.sqlite3"
        history_path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(history_path)) as db, db:
            db.execute("CREATE TABLE tracks (key TEXT PRIMARY KEY, path TEXT, sha TEXT, signature TEXT)")
        self.assertEqual(self.run_sync(), 0)
        self.assertEqual(self.download.read_bytes(), self.original.read_bytes())
        self.assertFalse((self.destination / "Excluded.wav").exists())

        self.variant.parent.mkdir(parents=True)
        self.variant.write_bytes(secrets.token_bytes(128))
        publish(self.roots, self.index, "opus", Catalog)
        self.assertEqual(self.run_sync(source="opus", mode="all", alternates=frozenset({".opus"})), 0)
        self.assertFalse((self.destination / self.variant.relative_to(self.roots["opus"])).exists())

        modified = secrets.token_bytes(256)
        write_audio(self.original, modified, liked=True)
        publish(self.roots, self.index, "main", Catalog)
        with open_history(self.destination, "main", dry_run=True) as history:
            cursor = history.load_catalog("liked")
            self.assertEqual(cursor[1], 1)
            self.assertTrue(self.remote.read_manifest("main", "liked", cursor)["delta"])
        self.assertEqual(self.run_sync(), 0)
        self.assertEqual(self.download.read_bytes(), self.original.read_bytes())

        self.original.unlink()
        publish(self.roots, self.index, "main", Catalog)
        self.assertEqual(self.run_sync(), 0)
        self.assertFalse(self.download.exists())
        archived = self.destination / "abandoned" / self.download.relative_to(self.destination)
        with wave.open(str(archived), "rb") as audio:
            self.assertEqual(audio.readframes(len(modified)), modified)
