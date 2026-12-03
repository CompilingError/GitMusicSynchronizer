"""Coordinate a preview or pull using a local library, a remote, and history."""

from dataclasses import dataclass

from ..core.manifest import merge_manifest
from ..core.tracks import MODES, SOURCES
from .reconcile import reconcile


@dataclass(frozen=True)
class SyncOptions:
    source: str
    mode: str
    dry_run: bool
    alternates: frozenset[str]

    def __post_init__(self):
        if self.mode not in MODES or self.source not in SOURCES:
            raise ValueError("Invalid source or mode")


def sync(library, remote, history, options):
    saved = history.load_catalog(options.mode)
    payload = remote.read_manifest(options.source, options.mode, saved)
    files, unreadable, contents = merge_manifest(payload, saved, options.source, options.mode)
    history.bind(payload["library_id"], dry_run=options.dry_run)
    print(f"{options.source} revision {payload['revision']} "
          f"({'changes since last pull' if payload['delta'] else 'full catalog'})")
    result = reconcile(library, history, remote, (files, unreadable), options)
    # Partial pulls keep the previous cursor so a later pull retries the same
    # remote revision while reusing any files that were installed successfully.
    if not options.dry_run and result == 0:
        history.save_catalog(options.mode, payload["epoch"], payload["revision"], contents)
    return result
