"""Shared track path, audio format, and selection rules."""

from pathlib import Path
import re

AUDIO = set(".flac .mp3 .m4a .mp4 .aac .alac .ogg .oga .opus .wav .aif .aiff "
            ".ape .wv .wma .mpc .tta .dsf .dff .tak .ac3 .mka .spx .ofr .ofs .webm .mkv".split())
STATE = ".gitmusicsync"
ARCHIVE = "abandoned"
MODES = ("liked", "all")
SOURCES = ("main", "opus")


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


def source_default(source):
    return "all" if source == "opus" else "liked"


def extensions(values):
    result = sorted({"." + value.strip().lower().lstrip(".") for value in values})
    if any(value not in AUDIO for value in result):
        raise ValueError("Alternate extensions must be known audio extensions, such as .opus")
    return result
