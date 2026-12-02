"""Read the embedded MOOD timestamps used to select music."""

from datetime import datetime
import re


EBML = 0x1A45DFA3
SEGMENT = 0x18538067
CLUSTER = 0x1F43B675
TAGS = 0x1254C367
TAG = 0x7373
SIMPLE_TAG = 0x67C8
TAG_NAME = 0x45A3
TAG_STRING = 0x4487
SEGMENT_CHILDREN = {
    0x114D9B74, 0x1549A966, 0x1654AE6B, CLUSTER, 0x1C53BB6B,
    0x1941A469, 0x1043A770, TAGS,
}
TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?"
)
# These formats expose their tags through Mutagen. The all mode needs no parser.
MUTAGEN_FORMATS = set(".flac .mp3 .m4a .mp4 .aac .alac .ogg .oga .opus .wav .aif .aiff "
                      ".ape .wv .wma .mpc .tta .dsf .spx .ofr .ofs".split())


class UnreadableMetadata(ValueError):
    """This individual file's tags could not be parsed."""


def is_timestamp(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    value = str(value).strip()
    if not TIMESTAMP.fullmatch(value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def read_vint(stream, *, identifier=False):
    first = stream.read(1)
    if not first or first[0] == 0:
        raise ValueError("Invalid EBML element")
    width = 9 - first[0].bit_length()
    rest = stream.read(width - 1)
    if len(rest) != width - 1:
        raise ValueError("Truncated EBML element")
    raw = int.from_bytes(first + rest, "big")
    if identifier:
        return raw
    maximum = (1 << (7 * width)) - 1
    size = raw & maximum
    return None if size == maximum else size


def elements(stream, end, *, stop_before=()):
    while stream.tell() < end:
        position = stream.tell()
        identifier = read_vint(stream, identifier=True)
        if identifier in stop_before:
            stream.seek(position)
            return
        size = read_vint(stream)
        start = stream.tell()
        stop = end if size is None else start + size
        if stop > end or start > end:
            raise ValueError("Truncated EBML value")
        yield identifier, size, stop
        if size is not None or identifier != CLUSTER:
            stream.seek(stop)


def simple_mood(stream, end, depth=0):
    if depth >= 32:
        raise ValueError("Matroska tags are nested too deeply")
    names, values = [], []
    for identifier, size, stop in elements(stream, end):
        if identifier == SIMPLE_TAG and simple_mood(stream, stop, depth + 1):
            return True
        if identifier in (TAG_NAME, TAG_STRING) and size is not None and size <= 256:
            value = stream.read(size).decode("utf-8", errors="replace")
            (names if identifier == TAG_NAME else values).append(value)
    return any(name.casefold() == "mood" for name in names) and any(map(is_timestamp, values))


def matroska_mood(path):
    with path.open("rb") as stream:
        stream.seek(0, 2)
        file_end = stream.tell()
        stream.seek(0)
        document = elements(stream, file_end)
        header = next(document, None)
        if header is None or header[0] != EBML:
            raise ValueError("Invalid Matroska header")
        for identifier, _, segment_end in document:
            if identifier != SEGMENT:
                continue
            for child, size, child_end in elements(stream, segment_end):
                if child == CLUSTER and size is None:
                    for _, nested_size, _ in elements(stream, child_end, stop_before=SEGMENT_CHILDREN):
                        if nested_size is None:
                            raise ValueError("Unsupported unknown-length Matroska cluster child")
                if child == TAGS:
                    for entry, _, tag_end in elements(stream, child_end):
                        if entry != TAG:
                            continue
                        for field, _, field_end in elements(stream, tag_end):
                            if field == SIMPLE_TAG and simple_mood(stream, field_end):
                                return True
    return False


def mood_values(tags):
    for key, values in (tags.items() if tags else ()):
        name = key.rsplit(":", 1)[-1] if key.startswith("----:") else key
        if name.casefold() in {"mood", "wm/mood"}:
            yield from values if isinstance(values, (list, tuple)) else (values,)


def id3_mood(tags):
    frames = tags.getall("TMOO") + [frame for frame in tags.getall("TXXX")
                                   if frame.desc.casefold() == "mood"]
    return any(is_timestamp(value) for frame in frames for value in frame.text)


def mutagen_mood(path):
    try:
        from mutagen import File, MutagenError
        from mutagen.apev2 import APEv2, APENoHeaderError
        from mutagen.id3 import ID3, ID3NoHeaderError
    except ImportError as error:
        raise ValueError("This format requires Mutagen on the host: python -m pip install mutagen") from error

    try:
        if path.suffix.lower() == ".mp3":
            # ID3/APEv2 can be read independently of MPEG audio frame headers.
            id3 = ape = None
            try:
                id3 = ID3(path)
            except ID3NoHeaderError:
                pass
            if id3 is not None and id3_mood(id3):
                return True
            try:
                ape = APEv2(path)
            except APENoHeaderError:
                pass
            if id3 is not None or ape is not None:
                return any(map(is_timestamp, mood_values(ape)))
            # Probe tagless files to distinguish valid audio from unreadable files.
        audio = File(path)
        tags = audio.tags if audio is not None else None
        if isinstance(tags, ID3):
            return id3_mood(tags)
        return any(map(is_timestamp, mood_values(tags)))
    except MutagenError as error:
        raise UnreadableMetadata(str(error)) from error


def has_dated_mood(path):
    suffix = path.suffix.lower()
    if suffix in {".webm", ".mka", ".mkv"}:
        try:
            return matroska_mood(path)
        except ValueError as error:
            raise UnreadableMetadata(str(error)) from error
    return suffix in MUTAGEN_FORMATS and mutagen_mood(path)
