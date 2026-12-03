"""Decide which tracks to install, reuse, or move out of the active library."""

from collections import Counter
import os
from pathlib import Path
import sys

from ..core.tracks import track_parts


def stem_key(name):
    return os.path.normcase(str(Path(name).with_suffix("")))


class AlternateFiles:
    """Resolve same-directory, same-stem formats within one pull or preview."""

    def __init__(self, library, files, extensions):
        self.library = library
        self.extensions = extensions
        self.primary = set()
        self.variants = Counter()
        self.directories = {}
        self.keep = set()
        for name, _, _ in files.values():
            stem = stem_key(name)
            if Path(name).suffix.lower() in extensions:
                self.variants[stem] += 1
            else:
                self.primary.add(stem)

    def reuse(self, name, path):
        if path.suffix.lower() not in self.extensions:
            return False
        stem = stem_key(name)
        if stem in self.primary:
            return True
        alternate = self.library.matching_original(path, self.extensions, self.directories)
        if alternate is not None:
            self.keep.add(os.path.normcase(alternate.relative_to(self.library.root).as_posix()))
            return True
        if self.variants[stem] > 1:
            raise ValueError("Several same-name alternate versions are published")
        return False


def reconcile(library, history, remote, selection, options):
    files, unreadable = selection
    known = history.tracked()
    alternates = AlternateFiles(library, files, options.alternates)
    counts = Counter()
    for name, reason in unreadable.values():
        print(f"?  {name}: cannot read MOOD ({reason}); skipped", file=sys.stderr)
    for key, (name, parts, entry) in files.items():
        try:
            path = library.track_path(parts)
            if alternates.reuse(name, path):
                counts["reused"] += 1
                continue
            previous = known.get(key, (None, None, None))
            outcome, signature = reconcile_track(library, remote, (name, path, entry), previous, options)
            counts[outcome] += 1
            if not options.dry_run:
                history.remember(key, name, entry["sha256"], signature)
        except (OSError, ValueError) as error:
            print(f"!  {name}: {error}", file=sys.stderr)
            counts["errors"] += 1
    # A failed transfer may be temporary. Preserve previously downloaded tracks
    # until the new selection has been fetched successfully.
    if options.dry_run or not counts["errors"]:
        missing = known.keys() - files.keys() - unreadable.keys() - alternates.keep
        counts.update(archive_removed(library, history, missing, known, unreadable, options))
    print(f"{'Preview' if options.dry_run else 'Sync'}: {counts['changed']} added/updated, "
          f"{counts['unchanged']} unchanged, {counts['reused']} alternate versions skipped, "
          f"{counts['removed']} removed from selection, {len(unreadable)} unreadable, "
          f"{counts['errors']} errors")
    return int(counts["errors"] > 0)


def reconcile_track(library, remote, track, previous, options):
    name, path, entry = track
    _, old_sha, old_signature = previous
    remote_sha = entry["sha256"]
    signature = library.signature(path)
    local_sha = None
    if signature is not None:
        # A matching stored signature lets an unchanged file skip rehashing.
        local_sha = old_sha if signature == old_signature and old_sha == remote_sha else library.digest(path)
        if library.signature(path) != signature:
            raise ValueError("Local file changed during verification")
    if local_sha == remote_sha:
        return "unchanged", signature
    if local_sha is not None and local_sha != old_sha:
        raise ValueError("Local file has different content; move it aside to sync this track")
    if not options.dry_run:
        signature = library.install(path, entry, signature,
                                    lambda: remote.open_track(options.source, name, remote_sha))
    print(f"{'A' if local_sha is None else 'M'}  {name}")
    return "changed", signature


def archive_removed(library, history, missing, known, unreadable, options):
    counts = Counter()
    uncertain = {stem_key(name) for name, _ in unreadable.values()} if options.alternates else set()
    shared = history.shared()
    for key in sorted(missing):
        name, _, _ = known[key]
        if stem_key(name) in uncertain:
            continue
        try:
            if key not in shared:
                archive_track(library, name, options.dry_run, counts)
            if not options.dry_run:
                history.forget(key)
        except (OSError, ValueError) as error:
            print(f"!  {name}: {error}", file=sys.stderr)
            counts["errors"] += 1
    return counts


def archive_track(library, name, dry_run, counts):
    parts = track_parts(name)
    path = library.track_path(parts)
    signature = library.signature(path)
    if signature is not None:
        target = library.archive_target(parts)
        print(f"D  {name} -> {target.relative_to(library.root).as_posix()}")
        counts["removed"] += 1
        if not dry_run:
            library.archive(path, target, signature)
