"""Serve published catalogs and track versions over authenticated HTTP."""

from functools import partial
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
import re
import shutil
import sqlite3
from urllib.parse import unquote, urlsplit

from ..core.manifest import MANIFEST_VERSION
from ..core.tracks import track_parts
from .files import CHUNK, open_published_track, stream_fingerprint
from .published_index import NotPublished
from .tailscale import TAILNET


MANIFEST_ROUTE = re.compile(r"/manifest/(main|opus)/(liked|all)(?:/([a-f0-9]{32})/([0-9]{1,18}))?")
FILE_ROUTE = re.compile(r"/files/(main|opus)/([0-9a-f]{64})/(.+)")


class Handler(BaseHTTPRequestHandler):
    def __init__(self, roots, index, library_id, authorization, *request):
        self.roots = roots
        self.index = index
        self.library_id = library_id
        self.authorization = authorization
        super().__init__(*request)

    def setup(self):
        self.request.settimeout(60)
        super().setup()

    def do_GET(self):
        if ip_address(self.client_address[0]) not in TAILNET:
            self.send_error(403, "Use the Tailscale connection")
            return
        supplied = self.headers.get("Authorization", "").encode("latin-1")
        if not hmac.compare_digest(supplied, self.authorization):
            self.send_error(401, "Invalid token")
            return
        route = urlsplit(self.path).path
        manifest_route = MANIFEST_ROUTE.fullmatch(route)
        if manifest_route:
            self.send_manifest(*manifest_route.groups())
            return
        file_route = FILE_ROUTE.fullmatch(route)
        if file_route:
            self.send_track(*file_route.groups())
            return
        self.send_error(404)

    def send_manifest(self, source, mode, epoch, revision):
        if source not in self.roots:
            self.send_error(404, "Music source is not configured")
            return
        try:
            cursor = (epoch, int(revision)) if epoch else None
            manifest = self.index.manifest(source, self.roots[source], mode, cursor)
            manifest.update(version=MANIFEST_VERSION, library_id=self.library_id, source=source, mode=mode)
            payload = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
        except NotPublished:
            self.send_error(503, f"Run push --source {source} on the host first")
            return
        except (OSError, ValueError, sqlite3.Error) as error:
            self.log_error("Published index unavailable: %s", error)
            self.send_error(503, "Published index unavailable. See host console.")
            return
        self.send_payload_headers(len(payload), "application/json; charset=utf-8")
        self.wfile.write(payload)

    def send_track(self, source, expected, encoded):
        if source not in self.roots:
            self.send_error(404)
            return
        try:
            name = unquote(encoded, errors="strict")
            parts = track_parts(name)
            entry = self.index.track(source, self.roots[source], name)
            if entry is None or entry["sha256"] != expected:
                self.send_error(404, "Track or version is not in the catalog")
                return
            stream = open_published_track(self.roots[source], parts)
        except (OSError, ValueError, sqlite3.Error):
            self.send_error(404)
            return
        with stream:
            # Check the opened handle against the published file fingerprint.
            signature = stream_fingerprint(stream)
            if signature != tuple(entry["stamp"]):
                self.send_error(409, "Track changed. Run push on the host, then retry.")
                return
            self.send_payload_headers(signature[0], "application/octet-stream")
            try:
                shutil.copyfileobj(stream, self.wfile, CHUNK)
            except (ConnectionError, TimeoutError):
                pass

    def send_payload_headers(self, size, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()


def serve(address, roots, index, library_id, token):
    handler = partial(Handler, roots, index, library_id, f"Bearer {token}".encode("ascii"))
    with ThreadingHTTPServer(address, handler) as server:
        print(f"Listening on {address[0]}:{server.server_port}", flush=True)
        server.serve_forever()
