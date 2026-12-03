"""Encrypt pairing tokens with Windows DPAPI for the current Windows user."""

import base64
import binascii
import ctypes
from ctypes import wintypes
import os


class DataBlob(ctypes.Structure):
    """The DATA_BLOB structure expected by Crypt32."""

    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def protect_token(token):
    """Encode DPAPI ciphertext for storage in JSON."""
    return base64.b64encode(_dpapi(token.encode("ascii"), protect=True)).decode("ascii")


def unprotect_token(ciphertext):
    """Recover the bearer token for the same Windows user."""
    try:
        protected = base64.b64decode(ciphertext, validate=True)
        return _dpapi(protected, protect=False).decode("ascii")
    except (binascii.Error, UnicodeError, TypeError) as error:
        raise ValueError("Invalid encrypted pairing token. Run setup to pair again.") from error


def _dpapi(data, *, protect):
    if os.name != "nt":
        raise ValueError("Pairing token storage requires Windows DPAPI")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    operation.argtypes = [
        ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob),
    ]
    operation.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buffer = ctypes.create_string_buffer(data)
    incoming = DataBlob(len(data), ctypes.addressof(buffer))
    outgoing = DataBlob()
    # CRYPTPROTECT_UI_FORBIDDEN leaves scoping at the current user and prevents
    # an unexpected prompt when a background CLI command opens its settings.
    if not operation(ctypes.byref(incoming), None, None, None, None, 0x1,
                     ctypes.byref(outgoing)):
        action = "encrypt" if protect else "decrypt"
        raise ValueError(f"Windows could not {action} the pairing token for this user")
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        # Crypt32 allocates the output. It must be freed with LocalFree.
        kernel32.LocalFree(outgoing.data)
