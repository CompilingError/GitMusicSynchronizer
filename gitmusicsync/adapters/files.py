"""Scan, verify, install, and archive files in a music directory."""

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from time import sleep

from ..core.tracks import ARCHIVE, AUDIO, STATE, track_parts
from .metadata import UnreadableMetadata, has_dated_mood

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


def local_signature(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if is_link(info) or not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Destination is not a regular file: {path}")
    return json.dumps(fingerprint(info))


def archive_path(root, parts):
    base = safe_path(root, [ARCHIVE, *parts])
    candidate = base
    version = 1
    while os.path.lexists(candidate):
        candidate = base.with_stem(f"{base.stem} ({version})")
        version += 1
    return candidate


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


def download(open_track, root, path, entry, before):
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = download_staging(root)
    sha = entry["sha256"]
    temporary = None
    try:
        with open_track() as response, tempfile.NamedTemporaryFile(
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


def open_published_track(root, parts):
    if root.resolve(strict=True) != root:
        raise ValueError("Music root changed")
    return safe_path(root, parts).open("rb")


def stream_fingerprint(stream):
    return fingerprint(os.fstat(stream.fileno()))


class LocalLibrary:
    """Read and modify the client music files under one destination root."""

    def __init__(self, root):
        self.root = root

    def track_path(self, parts):
        return safe_path(self.root, parts)

    def matching_original(self, path, alternates, directories):
        return preferred_local(self.root, path, alternates, directories)

    def install(self, path, entry, before, open_track):
        return download(open_track, self.root, path, entry, before)

    def archive_target(self, parts):
        return archive_path(self.root, parts)

    def archive(self, path, target, signature):
        target.parent.mkdir(parents=True, exist_ok=True)
        if local_signature(path) != signature:
            raise ValueError("Local file changed during archiving")
        # On Windows rename refuses to replace an existing target.
        path.rename(target)

    signature = staticmethod(local_signature)
    digest = staticmethod(digest)
