"""Read and atomically save settings without writing the cleartext token."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from .credentials import protect_token, unprotect_token


def config_path(role):
    return Path(os.getenv("LOCALAPPDATA") or Path.home() / ".config") / "GitMusicSync" / f"{role}.json"


def checked_port(port):
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    return port


def valid_token(token):
    return isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{24,}", token) is not None


def read_config(filename, *, recover=False):
    path = Path(filename).resolve(strict=True)
    while True:
        settings, original = _load_config(path, recover=recover)
        if original is None or save_config(path, settings, original=original):
            return path.parent, settings


def _load_config(path, *, recover):
    original = path.read_bytes()
    settings = json.loads(original.decode("utf-8-sig"))
    if not isinstance(settings, dict):
        raise ValueError("Configuration must be a JSON object")
    stored_token = settings.pop("token_dpapi", None)
    legacy_token = settings.get("token", "")
    try:
        token = unprotect_token(stored_token) if stored_token is not None else legacy_token
    except ValueError:
        if not recover:
            raise
        token = ""
    if not valid_token(token):
        if not recover:
            raise ValueError("Run setup and pair the client using the host's token")
        token = ""
    settings["token"] = token
    if token and (stored_token is None or legacy_token):
        # A failed rewrite leaves the original settings intact. A successful
        # rewrite preserves the existing pairing and all other settings.
        return settings, original
    return settings, None


def save_config(path, settings, *, original=None):
    stored = dict(settings)
    stored["token_dpapi"] = protect_token(stored.pop("token"))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w",
                                         prefix=".config-", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(stored, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        with _write_access(path):
            if original is not None and path.read_bytes() != original:
                return False
            temporary.replace(path)
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def _write_access(path):
    """Serialize the final replacement for setup and legacy migrations."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel32.CreateMutexW
    create_mutex.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    create_mutex.restype = wintypes.HANDLE
    wait = kernel32.WaitForSingleObject
    wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait.restype = wintypes.DWORD
    kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    key = hashlib.sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()
    handle = create_mutex(None, False, f"Global\\GitMusicSync-config-{key}")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        acquired = wait(handle, 5000)
        if acquired == 258:  # WAIT_TIMEOUT
            raise ValueError("Another GitMusicSync command is writing this configuration")
        if acquired not in (0, 128):  # WAIT_OBJECT_0 or WAIT_ABANDONED
            raise ctypes.WinError(ctypes.get_last_error())
        # A crashed writer may abandon the lock. The JSON replacement itself
        # is atomic, so it is safe to inspect the current version after that.
        try:
            yield
        finally:
            kernel32.ReleaseMutex(handle)
    finally:
        kernel32.CloseHandle(handle)
