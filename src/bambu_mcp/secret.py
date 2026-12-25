"""Encrypt keys and tokens for the Windows user (DPAPI): only this account on this PC can read them.

    python -m bambu_mcp.secret protect | unprotect      (text in on stdin, out on stdout)
"""

from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes


class SecretError(RuntimeError):
    pass


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _call(name: str, data: bytes) -> bytes:
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    fn = getattr(ctypes.windll.crypt32, name)
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):  # no prompts
        raise SecretError("Windows couldn't read the saved key. It belongs to another Windows account; enter it again.")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(out.data)


def protect(text: str) -> str:
    return base64.b64encode(_call("CryptProtectData", text.encode("utf-8"))).decode("ascii")


def unprotect(blob: str) -> str:
    try:
        raw = base64.b64decode(blob, validate=True)
    except ValueError:
        raise SecretError("The saved key is damaged; enter it again.") from None
    return _call("CryptUnprotectData", raw).decode("utf-8")


if __name__ == "__main__":
    data = sys.stdin.buffer.read().decode("utf-8")
    try:
        res = {"protect": protect, "unprotect": unprotect}[sys.argv[1]](data)
    except SecretError as e:
        sys.exit(str(e))
    sys.stdout.buffer.write(res.encode("utf-8"))
