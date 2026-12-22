"""ULTRON — núcleo del asistente mayordomo para Windows 11."""
import sys
from pathlib import Path


def _read_version() -> str:
    """La versión vive en un único archivo VERSION (lo sube installer/build_installer.py en cada compilación)."""
    for base in (Path(__file__).resolve().parent.parent, Path(getattr(sys, "_MEIPASS", ""))):
        f = base / "VERSION"
        if f.is_file():
            return f.read_text(encoding="utf-8").strip()
    return "0.0.0"


__version__ = _read_version()
