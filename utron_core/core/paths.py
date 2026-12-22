"""Rutas del usuario resueltas como las ve el Explorador de Windows.

Windows puede redirigir Documentos, Escritorio, Imágenes... a OneDrive u otra unidad
(p. ej. C:\\Users\\x\\OneDrive\\Documents). Escribir en "C:\\Users\\x\\Documents" crea los archivos en
una carpeta que el usuario ya no ve como «Documentos». Aquí se pregunta al sistema la ruta real.
"""
from __future__ import annotations

import functools
import os
import sys
from pathlib import Path

from .. import config

# GUIDs de Known Folders (SHGetKnownFolderPath)
_KNOWN = {
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}
# nombres con los que el señor (o el modelo) puede referirse a cada carpeta
ALIASES = {
    "documents": "documents", "documentos": "documents", "mis documentos": "documents", "my documents": "documents",
    "desktop": "desktop", "escritorio": "desktop",
    "downloads": "downloads", "descargas": "downloads",
    "pictures": "pictures", "imágenes": "pictures", "imagenes": "pictures", "fotos": "pictures",
    "music": "music", "música": "music", "musica": "music",
    "videos": "videos", "vídeos": "videos",
}


@functools.lru_cache(maxsize=None)
def known_folder(key: str) -> Path:
    """Ruta real de una carpeta conocida (respeta la redirección a OneDrive)."""
    if sys.platform == "win32":
        try:
            import ctypes
            import uuid
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                            ("Data4", ctypes.c_ubyte * 8)]

            u = uuid.UUID(_KNOWN[key])
            g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out)) == 0:
                path = Path(out.value)
                ctypes.windll.ole32.CoTaskMemFree(out)
                return path
        except Exception:
            pass
    return Path.home() / {"documents": "Documents", "desktop": "Desktop", "downloads": "Downloads",
                          "pictures": "Pictures", "music": "Music", "videos": "Videos"}[key]


def user_folders() -> dict[str, str]:
    return {k: str(known_folder(k)) for k in _KNOWN}


def resolve(p: str | os.PathLike) -> Path:
    """Convierte cualquier ruta que dé el modelo en la ruta real que verá el señor.

    * "Documents/x.html", "Documentos\\x.html", "~/Desktop/a.txt"  → carpeta conocida real
    * "C:\\Users\\yo\\Documents\\x" cuando Documentos está en OneDrive → OneDrive\\Documents\\x
    * "file:///C:/..." → ruta de Windows
    * relativas sin carpeta conocida → espacio de trabajo (carpeta de usuario)
    """
    s = str(p).strip().strip('"')
    if s.lower().startswith("file:///"):
        from urllib.parse import unquote
        s = unquote(s[8:])
    s = os.path.expandvars(s)
    if s.startswith("~"):
        s = str(Path.home()) + s[1:]
    path = Path(s)
    home = Path.home()

    if not path.is_absolute():
        parts = path.parts
        if parts:
            key = ALIASES.get(parts[0].lower())
            if key:
                return known_folder(key).joinpath(*parts[1:])
        return Path(config.WORKSPACE) / path

    # absoluta dentro de la carpeta de usuario: C:\Users\yo\Documents\... → carpeta real si está redirigida
    try:
        rel = path.relative_to(home)
    except ValueError:
        return path
    if rel.parts:
        key = ALIASES.get(rel.parts[0].lower())
        if key:
            real = known_folder(key)
            if os.path.normcase(str(real)) != os.path.normcase(str(home / rel.parts[0])):
                mapped = real.joinpath(*rel.parts[1:])
                # un archivo que YA existe en la ruta antigua se respeta (abrir/leer); lo nuevo va a la real
                if path.exists() and not mapped.exists():
                    return path
                return mapped
    return path


def to_file_url(p: str | os.PathLike) -> str:
    return Path(resolve(p)).as_uri()


# =================================================================== carpetas sincronizadas
_SYNC_NAMES = {  # nombres de carpeta típicos de cada servicio
    "onedrive": "OneDrive", "dropbox": "Dropbox", "google drive": "Google Drive", "my drive": "Google Drive",
    "mi unidad": "Google Drive", "shared drives": "Google Drive", "unidades compartidas": "Google Drive",
    "mega": "MEGA", "megasync": "MEGA", "mega downloads": "MEGA", "icloud drive": "iCloud", "iclouddrive": "iCloud",
}


@functools.lru_cache(maxsize=1)
def sync_roots() -> tuple[tuple[str, str], ...]:
    """Raíces sincronizadas detectadas en el equipo: ((ruta_normalizada, servicio), ...)."""
    roots: list[tuple[str, str]] = []
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if os.getenv(var):
            roots.append((os.path.normcase(os.environ[var]), "OneDrive"))
    for base in (os.getenv("LOCALAPPDATA", ""), os.getenv("APPDATA", "")):
        info = Path(base) / "Dropbox" / "info.json"
        if info.is_file():
            try:
                import json
                for v in json.loads(info.read_text(encoding="utf-8")).values():
                    if isinstance(v, dict) and v.get("path"):
                        roots.append((os.path.normcase(v["path"]), "Dropbox"))
            except (OSError, ValueError):
                pass
    if sys.platform == "win32":  # Google Drive para escritorio monta una unidad con etiqueta «Google Drive»
        try:
            import ctypes
            import string
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i, letter in enumerate(string.ascii_uppercase):
                if mask >> i & 1:
                    label = ctypes.create_unicode_buffer(261)
                    if ctypes.windll.kernel32.GetVolumeInformationW(f"{letter}:\\", label, 261, None, None, None, None, 0):
                        if "google drive" in label.value.lower():
                            roots.append((os.path.normcase(f"{letter}:\\"), "Google Drive"))
        except Exception:
            pass
    return tuple(roots)


def sync_provider(p: str | os.PathLike) -> str | None:
    """Servicio de sincronización que contiene la ruta (OneDrive, Dropbox, Google Drive, MEGA, iCloud) o None."""
    norm = os.path.normcase(os.path.abspath(str(p)))
    for root, name in sync_roots():
        if norm == root or norm.startswith(root.rstrip("\\/") + os.sep):
            return name
    for part in Path(norm).parts:
        name = _SYNC_NAMES.get(part.lower().rstrip("\\/"))
        if name or part.lower().startswith("onedrive"):   # «OneDrive - Empresa», «OneDrive 1»...
            return name or "OneDrive"
    return None


def default_work_dir() -> Path:
    """Carpeta de trabajo local (no sincronizada) para lo que crea Ultron."""
    from .. import settings
    custom = settings.section("general").get("work_dir")
    return Path(custom) if custom else Path.home() / "Ultron"


def writable_check(p: str | os.PathLike) -> dict | None:
    """None si se puede escribir; si la ruta está en una carpeta sincronizada, el aviso para el señor."""
    from .. import settings
    provider = sync_provider(p)
    if not provider or settings.section("general").get("allow_synced"):
        return None
    sugerida = default_work_dir() / Path(p).name
    return {
        "error": f"Escritura bloqueada: «{p}» está dentro de una carpeta sincronizada con {provider}.",
        "carpeta_sincronizada": provider,
        "ruta_sugerida": str(sugerida),
        "instruccion": "NO reintentes en esa carpeta. Avisa al señor de que esa ruta está sincronizada con "
                       f"{provider} y pregúntale en qué otra carpeta lo guarda; propón {default_work_dir()}.",
    }
