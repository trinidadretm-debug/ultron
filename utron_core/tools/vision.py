"""Visión de pantalla: captura de una VENTANA, de una ZONA o del monitor completo (mss).

Recortar a lo que interesa hace que el modelo vea el detalle con más nitidez y que la imagen se analice
mucho más rápido (con el proyector de visión en la CPU, el tiempo crece con el tamaño de la imagen).
La imagen se devuelve al cerebro en base64 (clave _image_b64) para que el modelo multimodal la analice.
"""
from __future__ import annotations

import base64
import ctypes
import io
import sys
import time
from datetime import datetime

from .. import config
from . import tool

_dpi_done = False


def _dpi_aware() -> None:
    """Coordenadas de ventana en píxeles reales (si no, con escala 125/150 % el recorte sale desplazado)."""
    global _dpi_done
    if _dpi_done or sys.platform != "win32":
        return
    _dpi_done = True
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """Rectángulo visible real de la ventana (sin la sombra invisible de Windows 10/11)."""
    from ctypes import wintypes
    rect = wintypes.RECT()
    try:   # DWMWA_EXTENDED_FRAME_BOUNDS = 9
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    except Exception:
        pass
    if ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    return None


_OWN_TITLES = ("u.l.t.r.o.n", "ultron —", "ultron -")


def find_window(title: str):
    """Ventana visible cuyo título contiene `title` (sin distinguir mayúsculas), excluyendo la de Ultron."""
    import pygetwindow as gw
    q = title.lower().strip()
    wins = [w for w in gw.getAllWindows() if w.title.strip() and q in w.title.lower()
            and not any(t in w.title.lower() for t in _OWN_TITLES)]
    if not wins and q.replace(".", "") == "ultron":       # pedir a propósito la ventana de Ultron
        wins = [w for w in gw.getAllWindows() if any(t in w.title.lower() for t in _OWN_TITLES)]
    wins.sort(key=lambda w: (w.isMinimized, -(w.width * w.height)))
    return wins[0] if wins else None


def capture(monitor: int = 1, max_width: int = 1024, region: tuple[int, int, int, int] | None = None) -> tuple[bytes, dict]:
    import mss
    from PIL import Image

    _dpi_aware()
    with mss.mss() as sct:
        mons = sct.monitors
        if region:
            x, y, w, h = region
            box = {"left": int(x), "top": int(y), "width": max(1, int(w)), "height": max(1, int(h))}
            idx = None
        else:
            idx = monitor if 0 <= monitor < len(mons) else 1
            box = mons[idx]
        shot = sct.grab(box)
        img = Image.frombytes("RGB", shot.size, shot.rgb)
    meta = {"width": img.width, "height": img.height, "offset_x": box["left"], "offset_y": box["top"],
            "monitors": len(mons) - 1}
    if idx is not None:
        meta["monitor"] = idx
    if img.width > max_width:  # reduce tokens sin perder legibilidad
        img = img.resize((max_width, int(img.height * max_width / img.width)), Image.LANCZOS)
    meta["scale"] = round(meta["width"] / img.width, 4)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=82)
    return buf.getvalue(), meta


def _describe(a: dict) -> str:
    if a.get("window"):
        return f"Capturando la ventana «{a['window']}»"
    if a.get("width") and a.get("height"):
        return f"Capturando una zona de {a['width']}×{a['height']}"
    return "Capturando la pantalla completa"


@tool("screen_capture",
      "Captura para analizar visualmente. RECORTA a lo que necesitas: con 'window' (parte del título, p. ej. 'Chrome', "
      "'Bloc de notas', 'Excel') captura solo esa ventana; con x, y, width, height solo esa zona; sin nada, el monitor "
      "completo (úsalo solo si de verdad hace falta: es más lento de analizar). Para hacer clic en algo de la imagen: "
      "x_pantalla = offset_x + x_imagen × scale, y_pantalla = offset_y + y_imagen × scale.",
      {"window": {"type": "string", "description": "Parte del título de la ventana a capturar (list_windows da los títulos)."},
       "x": {"type": "integer"}, "y": {"type": "integer"},
       "width": {"type": "integer", "description": "Ancho de la zona (con x, y, height)."},
       "height": {"type": "integer", "description": "Alto de la zona."},
       "monitor": {"type": "integer", "description": "Sin ventana ni zona: 1 = principal, 0 = todos los monitores."},
       "save": {"type": "boolean", "description": "Guardar también en disco."}},
      describe=_describe)
def screen_capture(window: str = "", x: int = 0, y: int = 0, width: int = 0, height: int = 0,
                   monitor: int = 1, save: bool = False):
    region = None
    info: dict = {}
    if window:
        w = find_window(window)
        if w is None:
            import pygetwindow as gw
            titles = [t.title for t in gw.getAllWindows() if t.title.strip()][:25]
            return {"error": f"No hay ninguna ventana que contenga «{window}».", "ventanas_abiertas": titles}
        if w.isMinimized:
            w.restore()
            time.sleep(0.4)
        rect = _window_rect(w._hWnd) if sys.platform == "win32" else (w.left, w.top, w.width, w.height)
        if not rect or rect[2] < 20 or rect[3] < 20:
            return {"error": f"La ventana «{w.title}» no tiene un tamaño visible."}
        region = rect
        info = {"window": w.title}
        from .pc_control import note_target
        note_target(w.title)
        try:                                     # traerla al frente para que no la tapen otras ventanas
            w.activate()
            time.sleep(0.25)
        except Exception:
            pass
    elif width and height:
        region = (x, y, width, height)
    data, meta = capture(monitor, region=region)
    meta.update(info)
    if save:
        config.SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        path = config.SCREENSHOT_DIR / f"captura_{datetime.now():%Y%m%d_%H%M%S}.jpg"
        path.write_bytes(data)
        meta["saved"] = str(path)
    LAST.update(offset_x=meta["offset_x"], offset_y=meta["offset_y"], scale=meta["scale"], t=time.time(),
                width=meta["width"], height=meta["height"])
    meta["_image_b64"] = base64.b64encode(data).decode()
    meta["note"] = ("Imagen adjunta en el siguiente mensaje. Para pulsar algo, mejor click_element con su texto; "
                    "si usas mouse con lo que ves en la imagen, pasa coords='captura' y Ultron convierte las coordenadas.")
    return meta


LAST: dict = {}    # última captura: para convertir coordenadas de la imagen a la pantalla
