"""Pull selected music files from a read-only host."""

import argparse
from getpass import getpass
import hashlib
import hmac
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address, ip_network
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from time import sleep
from urllib.error import URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import (
    HTTPRedirectHandler, ProxyHandler, Request, build_opener,
)

from music_metadata import UnreadableMetadata, has_dated_mood
from published_index import NotPublished, PublishedIndex
from tailscale_session import connected_status, tailscale_session

AUDIO = set(".flac .mp3 .m4a .mp4 .aac .alac .ogg .oga .opus .wav .aif .aiff "
            ".ape .wv .wma .mpc .tta .dsf .dff .tak .ac3 .mka .spx .ofr .ofs .webm .mkv".split())
STATE = ".gitmusicsync"
ARCHIVE = "abandoned"
MODES = ("liked", "all")
SOURCES = ("main", "opus")
MANIFEST_VERSION = 3
TAILNET = ip_network("100.64.0.0/10")
CHUNK = 1024 * 1024


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def fingerprint(info):
    # Windows lstat() and fstat() can derive ctime from different NTFS fields.
    return (info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def track_parts(name):
    parts = name.split("/")
    if parts[0].casefold() in {STATE, ARCHIVE} or any(
        not part or part.endswith((".", " ")) or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
        or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])",
                        part.split(".")[0].rstrip())
        for part in parts
    ) or Path(parts[-1]).suffix.lower() not in AUDIO:
        raise ValueError(f"Unsupported track path: {name!r}")
    return parts


def safe_path(root, parts):
    path = root
    for part in parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if is_link(info):
            raise ValueError(f"Linked path is not supported: {path}")
    return path


def read_config(filename):
    path = Path(filename).resolve(strict=True)
    settings = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(settings, dict):
        raise ValueError("Configuration must be a JSON object")
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,}", settings.get("token", "")):
        raise ValueError("Run setup and pair the client using the host's token")
    return path.parent, settings


def checked_port(port):
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    return port


def checked_tailscale_ip(value):
    address = ip_address(value)
    if address not in TAILNET:
        raise ValueError("Use the Tailscale IPv4 address (100.64.0.0–100.127.255.255)")
    return str(address)


def local_tailscale_ip():
    for address in connected_status().get("TailscaleIPs") or []:
        if ip_address(address) in TAILNET:
            return address
    raise ValueError("No Tailscale IPv4 address is assigned to this device")


def config_path(role):
    return Path(os.getenv("LOCALAPPDATA") or Path.home() / ".config") / "GitMusicSync" / f"{role}.json"


def input_default(label, previous=None):
    prompt = f"{label} [{previous}]" if previous is not None else label
    return input(prompt + ": ").strip() or previous


def extensions(values):
    result = sorted({"." + value.strip().lower().lstrip(".") for value in values})
    if any(value not in AUDIO for value in result):
        raise ValueError("Alternate extensions must be known audio extensions, such as .opus")
    return result


def setup(role, filename, args):
    filename = Path(filename).expanduser().resolve()
    previous = read_config(filename)[1] if filename.exists() else {}
    port = checked_port(args.port or input_default("Port", previous.get("port", 8765)))
    if role == "host":
        source = args.root or input_default("Music directory", previous.get("music_root"))
        if not source:
            raise ValueError("Specify a music directory")
        root = Path(source.strip('"')).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError("Music root must be a directory")
        same_root = previous.get("music_root") == str(root)
        config = {"music_root": str(root), "port": port,
                  "token": previous.get("token") or secrets.token_urlsafe(32),
                  "library_id": (previous.get("library_id") if same_root else None)
                  or secrets.token_hex(16)}
        opus = getattr(args, "opus_root", None) or previous.get("opus_root")
        if opus:
            opus = Path(opus.strip('"')).expanduser().resolve(strict=True)
            if not opus.is_dir() or root.is_relative_to(opus):
                raise ValueError("The Opus root must be a directory distinct from the main root")
            config["opus_root"] = str(opus)
    else:
        target = args.destination or input_default("Download directory", previous.get("destination"))
        if not target:
            raise ValueError("Specify a download directory")
        destination = Path(target.strip('"')).expanduser().resolve()
        if destination.exists() and not destination.is_dir():
            raise ValueError("Download destination must be a directory")
        host = checked_tailscale_ip(args.host or input_default("Host Tailscale IPv4", previous.get("host")))
        same_host = host == previous.get("host")
        token = getpass("Host pairing token (hidden): ").strip() if args.repair or not same_host else ""
        token = token or (previous.get("token", "") if same_host and not args.repair else "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{24,}", token):
            raise ValueError("Enter the pairing token printed by the host's token command")
        source = getattr(args, "source", None) or previous.get("source", "main")
        default_mode = previous.get("mode") if previous.get("source", "main") == source else None
        mode = args.mode or input_default("Mode (liked or all)", default_mode or source_default(source))
        if mode not in MODES:
            raise ValueError("Mode must be liked or all")
        config = {"host": host, "destination": str(destination), "port": port,
                  "mode": mode, "token": token, "source": source}
        supplied = getattr(args, "alternate_extension", None)
        if supplied is not None:
            config["alternate_extensions"] = extensions(supplied)
        elif "alternate_extensions" in previous:
            config["alternate_extensions"] = previous["alternate_extensions"]
    filename.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=filename.parent, encoding="utf-8", mode="w",
                                     prefix=".config-", delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(config, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    try:
        temporary.replace(filename)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Saved {role} settings to {filename}")


def raise_walk_error(error):
    raise error


class Catalog:
    def __init__(self, root, source, excluded_root):
        self.root = root
        if not self.root.is_dir():
            raise ValueError("music_root must be a directory")
        self.extensions = {".opus"} if source == "opus" else AUDIO
        self.excluded_root = excluded_root

    def candidates(self):
        for folder, dirs, files in os.walk(self.root, onerror=raise_walk_error):
            directory = Path(folder)
            dirs[:] = [name for name in dirs if not is_link((directory / name).lstat())
                       and directory / name != self.excluded_root
                       and (directory != self.root or name.casefold() not in {STATE, ARCHIVE})]
            for name in files:
                path = directory / name
                if path.suffix.lower() in self.extensions:
                    yield path

    def scan(self, previous):
        current = {}
        if self.root.resolve(strict=True) != self.root or not self.root.is_dir():
            raise ValueError("Music root is unavailable")
        for path in self.candidates():
            name = path.relative_to(self.root).as_posix()
            info = path.lstat()
            if is_link(info) or not stat.S_ISREG(info.st_mode):
                continue
            track_parts(name)
            signature = fingerprint(info)
            cached = previous.get(name)
            if cached is not None and tuple(cached["stamp"]) == signature:
                current[name] = cached
                continue
            liked, warning = False, None
            try:
                liked = has_dated_mood(path)
            except UnreadableMetadata as error:
                warning = str(error)
            sha = digest(path)
            if fingerprint(path.lstat()) != signature:
                raise ValueError(f"File changed during scan: {path}")
            current[name] = {"stamp": list(signature), "sha256": sha, "liked": liked,
                             "warning": warning}
        if not self.root.is_dir():
            raise ValueError("Music root became unavailable during push")
        return current


def source_default(source):
    return "all" if source == "opus" else "liked"


def host_roots(base, settings):
    roots = {"main": (base / settings["music_root"]).absolute()}
    if settings.get("opus_root"):
        roots["opus"] = (base / settings["opus_root"]).absolute()
    return roots


def host_index(base, settings):
    if not re.fullmatch(r"[a-f0-9]{32}", settings["library_id"]):
        raise ValueError("Invalid host library ID")
    return PublishedIndex(base / ("published-" + settings["library_id"] + ".sqlite3"))


def push(base, settings, source):
    roots = host_roots(base, settings)
    if source not in roots:
        raise ValueError("Set the Opus directory with setup host --opus-root")
    root = roots[source]
    catalog = Catalog(root, source, roots.get("opus") if source == "main" else None)
    print(f"Scanning {source} source: {root}", flush=True)
    revision, changed, total, unreadable = host_index(base, settings).publish(source, root, catalog.scan)
    print(f"Published {source} revision {revision}: {changed} changed, {total} indexed, "
          f"{unreadable} unreadable")


def serve(base, settings):
    roots = host_roots(base, settings)
    index = host_index(base, settings)
    address = local_tailscale_ip(), checked_port(settings["port"])
    authorization = f'Bearer {settings["token"]}'.encode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(60)
            super().setup()

        def do_GET(self):
            if ip_address(self.client_address[0]) not in TAILNET:
                self.send_error(403, "Use the Tailscale connection")
                return
            supplied = self.headers.get("Authorization", "").encode("latin-1")
            if not hmac.compare_digest(supplied, authorization):
                self.send_error(401, "Invalid token")
                return
            route = urlsplit(self.path).path
            manifest_route = re.fullmatch(
                r"/manifest/(main|opus)/(liked|all)(?:/([a-f0-9]{32})/([0-9]{1,18}))?", route
            )
            if manifest_route:
                source, mode, epoch, revision = manifest_route.groups()
                if source not in roots:
                    self.send_error(404, "Music source is not configured")
                    return
                try:
                    cursor = (epoch, int(revision)) if epoch else None
                    manifest = index.manifest(source, roots[source], mode, cursor)
                    manifest.update(version=MANIFEST_VERSION, library_id=settings["library_id"],
                                    source=source, mode=mode)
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
                return
            match = re.fullmatch(r"/files/(main|opus)/([0-9a-f]{64})/(.+)", route)
            if match is None:
                self.send_error(404)
                return
            source, expected, encoded = match.groups()
            if source not in roots:
                self.send_error(404)
                return
            try:
                name = unquote(encoded, errors="strict")
                parts = track_parts(name)
                entry = index.track(source, roots[source], name)
                if entry is None or entry["sha256"] != expected:
                    self.send_error(404, "Track or version is not in the catalog")
                    return
                root = roots[source]
                if root.resolve(strict=True) != root:
                    raise ValueError("Music root changed")
                path = safe_path(root, parts)
                stream = path.open("rb")
            except (OSError, ValueError, sqlite3.Error):
                self.send_error(404)
                return
            with stream:
                signature = fingerprint(os.fstat(stream.fileno()))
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

    with ThreadingHTTPServer(address, Handler) as server:
        print(f"Listening on {address[0]}:{server.server_port}", flush=True)
        server.serve_forever()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetcher(settings):
    host = checked_tailscale_ip(settings["host"])
    status = connected_status()
    if not any(host in peer.get("TailscaleIPs", []) and peer.get("InNetworkMap")
               for peer in (status.get("Peer") or {}).values()):
        raise ValueError("The host address is not a visible Tailscale peer")
    url = f"http://{host}:{checked_port(settings['port'])}"
    opener = build_opener(ProxyHandler({}), NoRedirect())
    token = settings["token"]

    def fetch(route):
        return opener.open(Request(url + route, headers={"Authorization": f"Bearer {token}"}),
                           timeout=1800 if route.startswith("/manifest/") else 60)

    return fetch


def retry_file_lock(operation):
    for delay in (0.1, 0.25, 0.5, 1.0, None):
        try:
            return operation()
        except OSError as error:
            if getattr(error, "winerror", None) not in {32, 33} or delay is None:
                raise
            sleep(delay)


def download_staging(root):
    staging = safe_path(root, [STATE, "downloads"])
    staging.mkdir(parents=True, exist_ok=True)
    if os.name == "nt" and not staging.stat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN:
        # A leading dot alone does not hide a folder from Windows media scanners.
        attrib = Path(os.environ["SystemRoot"]) / "System32" / "attrib.exe"
        result = subprocess.run([str(attrib), "+h", str(staging)], capture_output=True)
        if result.returncode:
            raise OSError(f"Could not hide the download staging directory: {staging}")
    return staging


def download(fetch, root, path, name, entry, before, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = download_staging(root)
    sha = entry["sha256"]
    route = f"/files/{source}/{sha}/{quote(name)}"
    temporary = None
    try:
        with fetch(route) as response, tempfile.NamedTemporaryFile(
            dir=staging, prefix="track-", suffix=".part", delete=False
        ) as output:
            temporary = Path(output.name)
            checksum = hashlib.sha256()
            received = 0
            while chunk := response.read(CHUNK):
                received += len(chunk)
                if received > entry["size"]:
                    raise ValueError("Download exceeded declared size")
                checksum.update(chunk)
                output.write(chunk)
        if received != entry["size"] or checksum.hexdigest() != sha:
            raise ValueError("Download failed size or SHA-256 verification")
        signature = retry_file_lock(lambda: local_signature(temporary))

        def install():
            if local_signature(path) != before:
                raise ValueError("Local file changed during download")
            temporary.replace(path)

        retry_file_lock(install)
        temporary = None
        return signature
    finally:
        if temporary is not None:
            try:
                retry_file_lock(lambda: temporary.unlink(missing_ok=True))
            except OSError as error:
                print(f"?  Could not clean up temporary download {temporary}: {error}", file=sys.stderr)


def local_signature(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if is_link(info) or not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Destination is not a regular file: {path}")
    return json.dumps(fingerprint(info))


def parse_manifest(payload, mode):
    if payload.get("version") != MANIFEST_VERSION:
        raise ValueError("Incompatible GitMusicSync versions. Update both PCs from the same ZIP.")
    if (payload["mode"] != mode
            or not isinstance(payload["files"], dict)
            or not isinstance(payload["unreadable"], dict)
            or not re.fullmatch(r"[a-f0-9]{32}", payload["library_id"])):
        raise ValueError("Unsupported manifest")
    files = {}
    nodes = {}
    for name, entry in payload["files"].items():
        parts = track_parts(name)
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            node = (prefix, index == len(parts))
            if nodes.setdefault(prefix.casefold(), node) != node:
                raise ValueError(f"Conflicting manifest paths: {prefix}")
        sha, size = entry["sha256"], entry["size"]
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError(f"Invalid checksum for {name}")
        if type(size) is not int or size < 0:
            raise ValueError(f"Invalid size for {name}")
        files[os.path.normcase(name)] = (name, parts, entry)
    unreadable = {}
    for name, reason in payload["unreadable"].items():
        track_parts(name)
        key = os.path.normcase(name)
        if key in files or key in unreadable or not isinstance(reason, str):
            raise ValueError(f"Invalid unreadable track entry: {name}")
        unreadable[key] = (name, reason)
    return files, unreadable


def remote_catalog(connection, tables, fetch, source, mode):
    saved = connection.execute(
        "SELECT epoch, revision, contents FROM remote_catalog WHERE source = ? AND mode = ?", (source, mode)
    ).fetchone() if "remote_catalog" in tables else None
    route = f"/manifest/{source}/{mode}"
    if saved:
        route += f"/{saved[0]}/{saved[1]}"
    with fetch(route) as response:
        payload = json.load(response)
    if payload.get("version") != MANIFEST_VERSION:
        raise ValueError("Incompatible GitMusicSync versions. Update both PCs from the same ZIP.")
    epoch, revision = payload["epoch"], payload["revision"]
    if (payload["source"] != source or payload["mode"] != mode
            or not re.fullmatch(r"[a-f0-9]{32}", epoch)
            or type(revision) is not int or revision < 1
            or type(payload["delta"]) is not bool or not isinstance(payload["changes"], dict)):
        raise ValueError("Invalid published catalog")
    contents = {}
    if payload["delta"]:
        if not saved or epoch != saved[0] or revision < saved[1]:
            raise ValueError("The host returned a change list for an unknown revision")
        contents = json.loads(saved[2])
    for name, entry in payload["changes"].items():
        track_parts(name)
        if entry is None:
            contents.pop(name, None)
        else:
            contents[name] = entry
    payload["files"] = {name: entry for name, entry in contents.items() if not isinstance(entry, str)}
    payload["unreadable"] = {name: entry for name, entry in contents.items() if isinstance(entry, str)}
    files, unreadable = parse_manifest(payload, mode)
    return payload, files, unreadable, contents


def sync(base, settings, mode, dry_run, *, source="main", alternates=()):
    if mode not in MODES or source not in SOURCES:
        raise ValueError("Invalid source or mode")
    fetch = fetcher(settings)
    root = (base / settings["destination"]).resolve()
    state_dir = safe_path(root, [STATE])
    state = safe_path(root, [STATE, "tracks.sqlite3"])
    if not dry_run:
        state_dir.mkdir(parents=True, exist_ok=True)
    db_uri = state.as_uri() + "?mode=ro" if dry_run and state.exists() else ":memory:"
    connection = sqlite3.connect(db_uri if dry_run else state, uri=dry_run, timeout=1)
    try:
        with connection:
            # Keep the existing main-source history when upgrading.
            tracks = "tracks" if source == "main" else "opus_tracks"
            if not dry_run or db_uri == ":memory:":
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(f"CREATE TABLE IF NOT EXISTS {tracks} "
                                   "(key TEXT PRIMARY KEY, path TEXT, sha TEXT, signature TEXT)")
                connection.execute("CREATE TABLE IF NOT EXISTS library (id TEXT PRIMARY KEY)")
                connection.execute("CREATE TABLE IF NOT EXISTS remote_catalog "
                                   "(source TEXT, mode TEXT, epoch TEXT, revision INTEGER, contents TEXT, "
                                   "PRIMARY KEY (source, mode))")
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            payload, files, unreadable, contents = remote_catalog(connection, tables, fetch, source, mode)
            bound = connection.execute("SELECT id FROM library").fetchone() if "library" in tables else None
            if bound and bound[0] != payload["library_id"]:
                raise ValueError("This destination belongs to a different music library")
            if not dry_run and not bound:
                connection.execute("INSERT INTO library VALUES (?)", (payload["library_id"],))
            tracked_rows = connection.execute(f"SELECT key, path, sha, signature FROM {tracks}") \
                if tracks in tables else ()
            known = {key: (name, sha, sig) for key, name, sha, sig in tracked_rows}
            other = "opus_tracks" if source == "main" else "tracks"
            shared = {key for key, in connection.execute(f"SELECT key FROM {other}")} if other in tables else set()
            print(f"{source} revision {payload['revision']} "
                  f"({'changes since last pull' if payload['delta'] else 'full catalog'})")
            result = apply_diff(connection, root, fetch, files, unreadable, known, shared, dry_run,
                                tracks, source, set(alternates))
            if not dry_run and result == 0:
                connection.execute("INSERT OR REPLACE INTO remote_catalog VALUES (?, ?, ?, ?, ?)", (
                    source, mode, payload["epoch"], payload["revision"], json.dumps(contents, ensure_ascii=False),
                ))
            return result
    finally:
        connection.close()


def archive_path(root, parts):
    base = safe_path(root, [ARCHIVE, *parts])
    candidate = base
    version = 1
    while os.path.lexists(candidate):
        candidate = base.with_stem(f"{base.stem} ({version})")
        version += 1
    return candidate


def stem_key(name):
    return os.path.normcase(str(Path(name).with_suffix("")))


def preferred_local(root, path, alternates, directories):
    if path.parent not in directories:
        try:
            names = [child.name for child in path.parent.iterdir()
                     if child.suffix.lower() in AUDIO - alternates]
        except FileNotFoundError:
            names = []
        directories[path.parent] = names
    matches = []
    for child in directories[path.parent]:
        if os.path.normcase(Path(child).stem) != os.path.normcase(path.stem):
            continue
        candidate = safe_path(root, list(path.parent.relative_to(root).parts) + [child])
        if local_signature(candidate) is not None:
            matches.append(candidate)
    if len(matches) > 1:
        raise ValueError("Several same-name local audio files match")
    return matches[0] if matches else None


def apply_diff(db, root, fetch, files, unreadable, known, shared, dry_run, tracks, source, alternates):
    changed = unchanged = removed = errors = 0
    reused = 0
    primary = {stem_key(name) for name, _, _ in files.values() if Path(name).suffix.lower() not in alternates}
    variant_counts = {}
    for name, _, _ in files.values():
        if Path(name).suffix.lower() in alternates:
            stem = stem_key(name)
            variant_counts[stem] = variant_counts.get(stem, 0) + 1
    keep = set()
    directories = {}
    uncertain_names = {stem_key(name) for name, _ in unreadable.values()} if alternates else set()
    for name, reason in unreadable.values():
        print(f"?  {name}: cannot read MOOD ({reason}); skipped", file=sys.stderr)
    for key, (name, parts, entry) in files.items():
        try:
            path = safe_path(root, parts)
            if path.suffix.lower() in alternates:
                stem = stem_key(name)
                if stem in primary:
                    reused += 1
                    continue
                alternate = preferred_local(root, path, alternates, directories)
                if alternate is not None:
                    keep.add(os.path.normcase(alternate.relative_to(root).as_posix()))
                    reused += 1
                    continue
                if variant_counts[stem] > 1:
                    raise ValueError("Several same-name alternate versions are published")
            remote_sha = entry["sha256"]
            _, old_sha, old_sig = known.get(key, (None, None, None))
            signature = local_signature(path)
            local_sha = None
            if signature is not None:
                local_sha = old_sha if signature == old_sig and old_sha == remote_sha else digest(path)
                if local_signature(path) != signature:
                    raise ValueError("Local file changed during verification")
            if local_sha == remote_sha:
                unchanged += 1
            elif local_sha is None or local_sha == old_sha:
                if not dry_run:
                    signature = download(fetch, root, path, name, entry, signature, source)
                print(f"{'A' if local_sha is None else 'M'}  {name}")
                changed += 1
            else:
                raise ValueError("Local file has different content; move it aside to sync this track")
            if not dry_run:
                db.execute(f"INSERT OR REPLACE INTO {tracks} VALUES (?, ?, ?, ?)",
                           (key, name, remote_sha, signature))
        except (OSError, ValueError, HTTPException) as error:
            print(f"!  {name}: {error}", file=sys.stderr)
            errors += 1
    # If any requested transfer failed, leave the existing collection in place.
    missing = known.keys() - files.keys() - unreadable.keys() - keep
    for key in sorted(missing) if dry_run or not errors else ():
        name, _, _ = known[key]
        if stem_key(name) in uncertain_names:
            continue
        if key in shared:
            if not dry_run:
                db.execute(f"DELETE FROM {tracks} WHERE key = ?", (key,))
            continue
        try:
            parts = track_parts(name)
            path = safe_path(root, parts)
            signature = local_signature(path)
            if signature is not None:
                target = archive_path(root, parts)
                print(f"D  {name} -> {target.relative_to(root).as_posix()}")
                removed += 1
                if not dry_run:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if local_signature(path) != signature:
                        raise ValueError("Local file changed during archiving")
                    # On Windows rename refuses to replace an existing target.
                    path.rename(target)
            if not dry_run:
                db.execute(f"DELETE FROM {tracks} WHERE key = ?", (key,))
        except (OSError, ValueError) as error:
            print(f"!  {name}: {error}", file=sys.stderr)
            errors += 1
    print(f"{'Preview' if dry_run else 'Sync'}: {changed} added/updated, {unchanged} unchanged, "
          f"{reused} alternate versions skipped, {removed} removed from selection, "
          f"{len(unreadable)} unreadable, {errors} errors")
    return int(errors > 0)


def update():
    checkout = Path(__file__).resolve().parent

    def git(*arguments, capture=False):
        return subprocess.run(["git", "-C", str(checkout), *arguments], check=True,
                              capture_output=capture, text=True).stdout

    try:
        root = Path(git("rev-parse", "--show-toplevel", capture=True).strip()).resolve()
    except subprocess.CalledProcessError as error:
        raise ValueError("Install GitMusicSync using git clone before running update") from error
    if root != checkout:
        raise ValueError("The program must be in its own Git checkout to update")
    origin = git("remote", "get-url", "origin", capture=True).strip()
    expected_origin = "https://github.com/compilingerror/gitmusicsynchronizer"
    if origin.rstrip("/").lower().removesuffix(".git") != expected_origin:
        raise ValueError("Expected CompilingError/GitMusicSynchronizer on GitHub as origin")
    if git("status", "--porcelain", "--untracked-files=normal", capture=True):
        raise ValueError("Save or move aside local changes in the program checkout before updating")
    upstream = git("rev-parse", "--symbolic-full-name", "@{upstream}", capture=True).strip()
    if upstream != "refs/remotes/origin/main":
        raise ValueError("Use a branch tracking origin/main to update")
    git("pull", "--ff-only", "--no-rebase", "origin", "main")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("update", help="update this Git checkout from GitHub")
    configure = commands.add_parser("setup", help="save host or client settings")
    roles = configure.add_subparsers(dest="role", required=True)
    host_setup = roles.add_parser("host")
    host_setup.add_argument("--root")
    host_setup.add_argument("--opus-root", help="publish a separate directory of Opus files")
    client_setup = roles.add_parser("client")
    client_setup.add_argument("--destination")
    client_setup.add_argument("--host")
    client_setup.add_argument("--mode", choices=MODES)
    client_setup.add_argument("--source", choices=SOURCES)
    client_setup.add_argument("--repair", action="store_true", help="enter the host token again")
    for role in (host_setup, client_setup):
        role.add_argument("--port", type=checked_port)
        role.add_argument("--config", type=Path)
    for name, help_text in (
        ("serve", "serve the music over Tailscale"),
        ("token", "show the host pairing token"),
        ("push", "scan one host directory and publish its changes"),
        ("fetch", "preview changes without copying or moving files"),
        ("pull", "download changes and archive tracks that left the selection"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--config", type=Path)
        if name in {"push", "fetch", "pull", "serve"}:
            command.add_argument("--keep-tailscale", action="store_true",
                                 help="leave a connection opened by GitMusicSync active after exit")
        if name in {"push", "fetch", "pull"}:
            command.add_argument("--source", choices=SOURCES)
        if name in {"fetch", "pull"}:
            command.add_argument("--mode", choices=MODES)
            add_extension_options(command)
    add_extension_options(client_setup)
    args = parser.parse_args()
    try:
        if args.command == "update":
            update()
            return 0
        if args.command == "setup":
            setup(args.role, args.config or config_path(args.role), args)
            return 0
        role = "host" if args.command in {"serve", "token", "push"} else "client"
        base, settings = read_config(args.config or config_path(role))
        if args.command == "token":
            print(settings["token"])
            return 0
        with tailscale_session(config_path(role).parent, keep=args.keep_tailscale):
            if args.command == "serve":
                serve(base, settings)
                return 0
            if args.command == "push":
                push(base, settings, args.source or "main")
                return 0
            saved_source = settings.get("source", "main")
            source = args.source or saved_source
            mode = args.mode or (settings["mode"] if source == saved_source else source_default(source))
            alternates = args.alternate_extension
            if alternates is None:
                alternates = settings.get("alternate_extensions", [".opus"] if source == "opus" else [])
            return sync(base, settings, mode, args.command == "fetch", source=source,
                        alternates=extensions(alternates))
    except KeyboardInterrupt:
        return 130
    except subprocess.CalledProcessError as error:
        if error.stderr:
            print(error.stderr.strip(), file=sys.stderr)
        print("GitMusicSync: Git update failed. Check GitHub access and local branch state.", file=sys.stderr)
        return 1
    except (OSError, EOFError, URLError, HTTPException, ValueError, TypeError, KeyError,
            sqlite3.Error) as error:
        print(f"GitMusicSync: {error}", file=sys.stderr)
        return 1


def add_extension_options(command):
    options = command.add_mutually_exclusive_group()
    options.add_argument("--alternate-extension", action="append", metavar=".opus",
                         help="use this format when a same-name copy in another format is unavailable")
    options.add_argument("--exact-extensions", action="store_const", const=[],
                         dest="alternate_extension", help="treat different extensions as separate files")


if __name__ == "__main__":
    sys.exit(main())
