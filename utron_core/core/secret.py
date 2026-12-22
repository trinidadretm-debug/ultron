"""Claves de API cifradas con DPAPI de Windows (ligadas al usuario de Windows): nunca en texto plano en disco."""
from __future__ import annotations

import base64
import ctypes
import sys

_PREFIX = "dpapi:"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def protect(text: str) -> str:
    if not text:
        return ""
    if sys.platform != "win32":
        return "b64:" + base64.b64encode(text.encode()).decode()
    src, out = _blob(text.encode("utf-8")), _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), "Ultron", None, None, None, 0x1, ctypes.byref(out)):
        raise OSError("No se pudo cifrar la clave con DPAPI")
    try:
        data = ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)
    return _PREFIX + base64.b64encode(data).decode()


def unprotect(stored: str) -> str:
    if not stored:
        return ""
    if stored.startswith("b64:"):
        return base64.b64decode(stored[4:]).decode()
    if not stored.startswith(_PREFIX) or sys.platform != "win32":
        return ""
    src, out = _blob(base64.b64decode(stored[len(_PREFIX):])), _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out)):
        return ""                      # otro usuario/equipo: la clave no se puede leer
    try:
        return ctypes.string_at(out.pbData, out.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def mask(key: str) -> str:
    return (key[:4] + "…" + key[-4:]) if len(key) > 12 else ("•" * len(key))
