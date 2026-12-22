"""Clic y escritura POR NOMBRE con la accesibilidad de Windows (UI Automation vía pythonnet).

Mucho más fiable que hacer clic por coordenadas estimadas en una captura: se busca el botón, enlace o campo por
su texto («Guardar», «Nombre»...) y se pulsa en su posición exacta. Funciona con Chrome, Edge
y la mayoría de programas de Windows. Chrome activa la accesibilidad de las páginas la primera vez que se consulta,
por eso se reintenta un momento si aún no aparecen.
"""
from __future__ import annotations

import time
import unicodedata

from . import tool

_CLR_READY = False
_CLICKABLE = {"Button", "Hyperlink", "MenuItem", "TabItem", "ListItem", "CheckBox", "RadioButton", "SplitButton",
              "ComboBox", "TreeItem", "Image"}
_EDITABLE = {"Edit", "ComboBox", "Document"}


def _uia():
    global _CLR_READY
    import clr  # pythonnet (lo usa también la ventana nativa de Ultron)
    if not _CLR_READY:
        for n in ("UIAutomationClient", "UIAutomationTypes"):
            clr.AddReference(f"{n}, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35")
        _CLR_READY = True
    from System.Windows.Automation import AutomationElement, Condition, TreeScope
    return AutomationElement, Condition, TreeScope


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower())
    return " ".join("".join(c for c in s if not unicodedata.combining(c)).split())


def _find_window(title: str):
    AutomationElement, Condition, TreeScope = _uia()
    wins = AutomationElement.RootElement.FindAll(TreeScope.Children, Condition.TrueCondition)
    q = _norm(title)
    best = None
    for i in range(wins.Count):
        name = wins[i].Current.Name or ""
        n = _norm(name)
        if q in n and "u.l.t.r.o.n" not in n:
            if best is None or len(name) < len(best.Current.Name or ""):
                best = wins[i]
    return best


def _elements(win) -> list[dict]:
    _, Condition, TreeScope = _uia()
    out = []
    els = win.FindAll(TreeScope.Descendants, Condition.TrueCondition)
    for i in range(els.Count):
        el = els[i]
        try:
            c = el.Current
            r = c.BoundingRectangle
            if c.IsOffscreen or r.Width <= 0 or r.Height <= 0:
                continue
            out.append({"el": el, "type": c.ControlType.ProgrammaticName.replace("ControlType.", ""),
                        "name": (c.Name or "").strip(), "enabled": bool(c.IsEnabled),
                        "x": int(r.X + r.Width / 2), "y": int(r.Y + r.Height / 2),
                        "left": int(r.X), "top": int(r.Y), "w": int(r.Width), "h": int(r.Height)})
        except Exception:
            continue
    return out


def _scan(window: str, retries: int = 3) -> tuple[object, list[dict]]:
    win = _find_window(window)
    if win is None:
        return None, []
    els = _elements(win)
    for _ in range(retries):          # Chrome tarda un momento en exponer el contenido de la página la primera vez
        if any(e["type"] in ("Document",) for e in els) or len(els) > 40:
            break
        time.sleep(1.0)
        els = _elements(win)
    return win, els


def _activate(win) -> None:
    try:
        from .pc_control import note_target
        note_target(win.Current.Name or "")
    except Exception:
        pass
    try:
        import pygetwindow as gw
        hwnd = int(win.Current.NativeWindowHandle)
        for w in gw.getAllWindows():
            if w._hWnd == hwnd:
                if w.isMinimized:
                    w.restore()
                w.activate()
                time.sleep(0.25)
                break
    except Exception:
        pass


def _click_at(x: int, y: int) -> None:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.click(x, y)


def _match(els: list[dict], text: str, kinds: set[str] | None) -> list[dict]:
    q = _norm(text)
    hits = [e for e in els if e["name"] and q in _norm(e["name"]) and (kinds is None or e["type"] in kinds)]
    hits.sort(key=lambda e: (_norm(e["name"]) != q, not e["enabled"], len(e["name"])))
    return hits


@tool("ui_elements", "Lista los botones, enlaces y campos visibles de una ventana (por parte de su título) con su "
      "nombre y posición. Úsalo antes de click_element/type_in_field si no sabes cómo se llama el elemento.",
      {"window": {"type": "string", "description": "Parte del título de la ventana (p. ej. 'Chrome', 'Bloc de notas')."},
       "filter": {"type": "string", "description": "Texto para filtrar por nombre (opcional)."}},
      ["window"], describe=lambda a: f"Examinando los elementos de «{a.get('window')}»")
def ui_elements(window: str, filter: str = ""):
    win, els = _scan(window)
    if win is None:
        return {"error": f"No hay ninguna ventana que contenga «{window}»."}
    q = _norm(filter)
    rows = [{"tipo": e["type"], "nombre": e["name"][:80], "x": e["x"], "y": e["y"], "activo": e["enabled"]}
            for e in els if e["type"] in _CLICKABLE | _EDITABLE | {"Text"} and (e["name"] or e["type"] == "Edit")
            and (not q or q in _norm(e["name"]))]
    return {"ventana": win.Current.Name, "elementos": rows[:120], "total": len(rows)}


@tool("click_element", "Hace clic en un botón, enlace, pestaña o elemento de una ventana POR SU TEXTO (p. ej. "
      "window='Configuración', text='Guardar'). Mucho más fiable que hacer clic por coordenadas de una captura.",
      {"window": {"type": "string", "description": "Parte del título de la ventana."},
       "text": {"type": "string", "description": "Texto visible del elemento."},
       "index": {"type": "integer", "description": "Si hay varios con ese texto, cuál (1 = el primero)."}},
      ["window", "text"], describe=lambda a: f"Pulsando «{a.get('text')}» en «{a.get('window')}»")
def click_element(window: str, text: str, index: int = 1):
    win, els = _scan(window)
    if win is None:
        return {"error": f"No hay ninguna ventana que contenga «{window}»."}
    hits = _match(els, text, _CLICKABLE) or _match(els, text, None)
    if not hits:
        names = sorted({e["name"][:40] for e in els if e["type"] in _CLICKABLE and e["name"]})[:30]
        return {"error": f"No encuentro «{text}» en «{win.Current.Name}».", "elementos_pulsables": names}
    e = hits[min(max(1, int(index or 1)), len(hits)) - 1]
    if not e["enabled"]:
        return {"error": f"«{e['name']}» está desactivado."}
    _activate(win)
    _click_at(e["x"], e["y"])
    return {"clicked": e["name"], "tipo": e["type"], "x": e["x"], "y": e["y"], "coincidencias": len(hits)}


def _field_for_label(els: list[dict], label: str) -> dict | None:
    """Campo de texto con ese nombre o, si el campo no tiene nombre, el que está justo debajo/al lado de la etiqueta."""
    direct = _match(els, label, _EDITABLE - {"Document"})
    if direct:
        return direct[0]
    labels = _match(els, label, {"Text"})
    edits = [e for e in els if e["type"] == "Edit" and e["enabled"]]
    if not labels or not edits:
        return None
    lab = labels[0]

    def dist(ed: dict) -> float:
        dy = ed["top"] - (lab["top"] + lab["h"])
        dx = ed["left"] - (lab["left"] + lab["w"])
        below = -10 <= dy <= 120 and abs(ed["left"] - lab["left"]) < 400
        right = abs(ed["y"] - lab["y"]) < 25 and -10 <= dx <= 400
        return (abs(dy) + abs(ed["left"] - lab["left"]) * 0.3) if below else (dx + 50 if right else 1e9)
    best = min(edits, key=dist)
    return best if dist(best) < 1e9 else None


@tool("type_in_field", "Escribe en un campo de texto de una ventana localizado por su etiqueta o nombre (p. ej. "
      "window='Formulario', label='Nombre', text='Ana Pérez'). Admite tildes y ñ. "
      "No lo uses para contraseñas reales del señor: pídele que las escriba él.",
      {"window": {"type": "string"}, "label": {"type": "string", "description": "Etiqueta o nombre del campo."},
       "text": {"type": "string"}, "enter": {"type": "boolean", "description": "Pulsar Enter al terminar."}},
      ["window", "label", "text"], describe=lambda a: f"Escribiendo en «{a.get('label')}» de «{a.get('window')}»")
def type_in_field(window: str, label: str, text: str, enter: bool = False):
    win, els = _scan(window)
    if win is None:
        return {"error": f"No hay ninguna ventana que contenga «{window}»."}
    f = _field_for_label(els, label)
    if f is None:
        return {"error": f"No encuentro un campo «{label}» en «{win.Current.Name}»."}
    _activate(win)
    _click_at(f["x"], f["y"])
    time.sleep(0.15)
    import pyautogui
    import pyperclip
    pyautogui.hotkey("ctrl", "a")
    prev = None
    try:
        prev = pyperclip.paste()
    except Exception:
        pass
    pyperclip.copy(text)                 # pegar admite tildes, ñ y símbolos (pyautogui.write solo ASCII)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.1)
    if prev is not None:
        try:
            pyperclip.copy(prev)
        except Exception:
            pass
    if enter:
        pyautogui.press("enter")
    return {"typed_in": f["name"] or label, "x": f["x"], "y": f["y"], "enter": bool(enter)}
