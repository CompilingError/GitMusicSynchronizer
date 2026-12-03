"""Validate the wire catalog and apply it to a previously saved revision."""

import json
import os
import re

from .tracks import track_parts

MANIFEST_VERSION = 3


def catalog_entry(record, mode):
    if record is None:
        return None
    if mode == "liked":
        if record["warning"] is not None:
            return record["warning"]
        if not record["liked"]:
            return None
    return {"size": record["stamp"][0], "sha256": record["sha256"]}


def _track_entries(entries):
    files = {}
    nodes = {}
    for name, entry in entries.items():
        parts = track_parts(name)
        # On Windows case aliases and directory/file aliases can refer to the
        # same destination. Compare every path prefix before any files are written.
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
    return files


def _unreadable_entries(entries, files):
    unreadable = {}
    for name, reason in entries.items():
        track_parts(name)
        key = os.path.normcase(name)
        if key in files or key in unreadable:
            raise ValueError(f"Invalid unreadable track entry: {name}")
        unreadable[key] = (name, reason)
    return unreadable


def _validate_publication(payload, source, mode):
    if payload.get("version") != MANIFEST_VERSION:
        raise ValueError("Incompatible GitMusicSync versions. Update both PCs from the same ZIP.")
    epoch, revision = payload["epoch"], payload["revision"]
    if (payload["source"] != source or payload["mode"] != mode
            or not re.fullmatch(r"[a-f0-9]{32}", epoch)
            or type(revision) is not int or revision < 1
            or type(payload["delta"]) is not bool or not isinstance(payload["changes"], dict)):
        raise ValueError("Invalid published catalog")


def _previous_contents(payload, saved):
    if not payload["delta"]:
        return {}
    if not saved or payload["epoch"] != saved[0] or payload["revision"] < saved[1]:
        raise ValueError("The host returned a change list for an unknown revision")
    return json.loads(saved[2])


def merge_manifest(payload, saved, source, mode):
    _validate_publication(payload, source, mode)
    contents = _previous_contents(payload, saved)
    for name, entry in payload["changes"].items():
        track_parts(name)
        if entry is None:
            contents.pop(name, None)
        else:
            contents[name] = entry
    if not re.fullmatch(r"[a-f0-9]{32}", payload["library_id"]):
        raise ValueError("Unsupported manifest")
    files = _track_entries({name: entry for name, entry in contents.items() if not isinstance(entry, str)})
    unreadable = _unreadable_entries(
        {name: entry for name, entry in contents.items() if isinstance(entry, str)}, files
    )
    return files, unreadable, contents
