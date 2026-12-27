"""Clic y escritura POR NOMBRE con la accesibilidad de Windows (UI Automation vía pythonnet).

Mucho más fiable que hacer clic por coordenadas estimadas en una captura: se busca el botón, enlace o campo por
su texto («Guardar», «Nombre»...) y se pulsa en su posición exacta. Funciona con Chrome, Edge
y la mayoría de programas de Windows. Chrome activa la accesibilidad de las páginas la primera vez que se consulta,
por eso se reintenta un momento si aún no aparecen.

Trabaja en SEGUNDO PLANO siempre que el programa lo permita: el botón se acciona y el campo se rellena con las órdenes de
accesibilidad, sin mover el ratón del señor ni traer la ventana al frente. Si no lo admite, se usa el ratón como siempre.
"""
from __future__ import annotations

import threading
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


def _windows() -> list[tuple[int, str, bool, bool]]:
    """Ventanas visibles [(identificador, título, oculta por Windows, diálogo de otra)], de delante a atrás.
    Se piden a Windows y no a la accesibilidad: recorrer su raíz consulta a todos los programas y llegó a tardar 26 s."""
    import ctypes
    from ctypes import wintypes as W
    u, dwm = ctypes.WinDLL("user32"), ctypes.WinDLL("dwmapi")
    u.GetWindow.restype = W.HWND
    out = []

    def each(h, _):
        if u.IsWindowVisible(W.HWND(h)):
            buf = ctypes.create_unicode_buffer(1024)
            u.InternalGetWindowText(W.HWND(h), buf, 1024)      # no espera a un programa colgado
            if buf.value.strip():
                cloaked = W.DWORD()
                dwm.DwmGetWindowAttribute(W.HWND(h), 14, ctypes.byref(cloaked), 4)
                owner = u.GetWindow(W.HWND(h), 4)
                out.append((int(h), buf.value, bool(cloaked.value), bool(owner and u.IsWindowVisible(W.HWND(owner)))))
        return True
    u.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, W.HWND, W.LPARAM)(each), 0)
    return out


def _find_window(title: str):
    AutomationElement, _, _ = _uia()
    from System import IntPtr
    q = _norm(title)
    hits = [w for w in _windows() if q in _norm(w[1]) and "u.l.t.r.o.n" not in _norm(w[1])]
    for w in sorted(hits, key=lambda w: (w[2], w[3], len(w[1]))):
        try:
            return AutomationElement.FromHandle(IntPtr(w[0]))
        except Exception:                 # la ventana se cerró mientras se buscaba
            continue
    return None


def _is_browser(win) -> bool:
    """Chrome, Edge, Firefox y programas Electron: exponen su contenido con retraso la primera vez."""
    try:
        return str(win.Current.ClassName or "").startswith(("Chrome_", "Mozilla"))
    except Exception:
        return False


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
    for _ in range(retries if _is_browser(win) else 0):   # Chrome tarda un momento en exponer el contenido de la página la primera vez
        if any(e["type"] in ("Document",) for e in els) or len(els) > 40:
            break
        time.sleep(1.0)
        els = _elements(win)
    return win, els


def _search(window: str, find):
    """(ventana, elementos, resultado de find). En un navegador insiste un momento: la página puede no estar expuesta aún."""
    win, els = _scan(window)
    hit = find(els) if win is not None else None
    for _ in range(6 if win is not None and not hit and _is_browser(win) else 0):
        time.sleep(0.8)
        els = _elements(win)
        hit = find(els)
        if hit:
            break
    return win, els, hit


def _note(win) -> None:
    """El teclado escribirá en esta ventana (aunque no esté al frente)."""
    try:
        from .pc_control import note_target
        note_target(win.Current.Name or "")
    except Exception:
        pass


def _activate(win) -> None:
    _note(win)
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


# ------------------------------------------------------------------ segundo plano (sin ratón)
_PRESS_WAIT = 2.5      # s: un botón que abre un diálogo modal no «vuelve» hasta que se cierra
# Orden de preferencia por tipo; el primero que el elemento admita. Una casilla se cambia, una pestaña se selecciona…
_PRESS_ORDER = {
    "CheckBox": ("Toggle", "Invoke"),
    "RadioButton": ("SelectionItem", "Invoke"),
    "TabItem": ("SelectionItem", "Invoke"),
    "ComboBox": ("ExpandCollapse", "Invoke"),
    "MenuItem": ("Invoke", "ExpandCollapse", "Toggle"),
    "SplitButton": ("Invoke", "ExpandCollapse"),
    "Button": ("Invoke", "Toggle", "ExpandCollapse"),
}


def _pattern(el, name: str):
    """Patrón de accesibilidad del elemento (Invoke, Toggle, Value…) o None si no lo admite."""
    import System.Windows.Automation as A
    cls = getattr(A, f"{name}Pattern")
    try:
        ok, pat = el.TryGetCurrentPattern(cls.Pattern, None)
        return pat if ok else None
    except Exception:
        return None


def _do_pattern(name: str, pat) -> None:
    if name == "Invoke":
        pat.Invoke()
    elif name == "Toggle":
        pat.Toggle()
    elif name == "SelectionItem":
        pat.Select()
    elif name == "ExpandCollapse":
        pat.Collapse() if "Expanded" == str(pat.Current.ExpandCollapseState) else pat.Expand()


class _KeepFront:
    """Algunos programas se ponen delante al recibir la orden: se devuelve el frente a la ventana que usaba el señor.
    Si lo que aparece es otra ventana (un diálogo del programa), se deja a la vista."""

    def __init__(self, win):
        try:
            self.target = int(win.Current.NativeWindowHandle)
        except Exception:
            self.target = 0

    def __enter__(self):
        import ctypes
        self.u = ctypes.windll.user32
        self.u.GetForegroundWindow.restype = ctypes.c_void_p
        self.before = self.u.GetForegroundWindow() or 0
        return self

    def __exit__(self, *exc):
        import ctypes
        if not self.target or not self.before or self.before == self.target:
            return
        for _ in range(3):                      # el cambio puede llegar un instante después
            if (self.u.GetForegroundWindow() or 0) == self.target:
                # Windows solo deja cambiar el frente a quien comparte la entrada con la ventana que lo tiene
                me = ctypes.windll.kernel32.GetCurrentThreadId()
                other = self.u.GetWindowThreadProcessId(ctypes.c_void_p(self.target), None)
                joined = bool(other and self.u.AttachThreadInput(me, other, True))
                try:
                    self.u.SetForegroundWindow(ctypes.c_void_p(self.before))
                finally:
                    if joined:
                        self.u.AttachThreadInput(me, other, False)
                return
            time.sleep(0.05)


def _press_background(e: dict) -> str | None:
    """Acciona el elemento sin ratón. «ok», «esperando» (sigue abierto lo que abrió) o None si hay que usar el ratón."""
    for name in _PRESS_ORDER.get(e["type"], ("Invoke",)):
        pat = _pattern(e["el"], name)
        if pat is None:
            continue
        fail: list[Exception] = []

        def work():
            try:
                _do_pattern(name, pat)
            except Exception as ex:
                fail.append(ex)
        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(_PRESS_WAIT)
        if th.is_alive():
            return "esperando"
        if not fail:
            return "ok"
        # un tiempo agotado no dice si llegó a pulsarse: repetir con el ratón podría pulsarlo dos veces
        return "esperando" if "Timeout" in type(fail[0]).__name__ else None
    return None


def _same(a: str, b: str) -> bool:
    return a.replace("\r\n", "\n").replace("\r", "\n") == b.replace("\r\n", "\n").replace("\r", "\n")


def _fill_background(e: dict, text: str) -> str | None:
    """Rellena el campo sin ratón ni portapapeles y comprueba que quedó escrito. None = hay que hacerlo con el ratón."""
    pat = _pattern(e["el"], "Value")
    try:
        if pat is None or pat.Current.IsReadOnly:
            return None
        secret = bool(e["el"].Current.IsPassword)      # el contenido de una contraseña no se lee nunca
        before = "" if secret else str(pat.Current.Value or "")
        pat.SetValue(text)
        if secret:
            return "ok"
        now = before
        for _ in range(8):
            now = str(pat.Current.Value or "")
            if _same(now, text):
                return "ok"
            time.sleep(0.1)
        return "ajustado" if now != before else None   # el programa le dio formato (teléfono, fecha…)
    except Exception:
        return None


def _press_enter(win, e: dict) -> bool:
    """Enter en ese campo: necesita la ventana al frente, pero no el ratón. Solo se pulsa si el foco está en él."""
    import pyautogui
    _activate(win)
    try:
        e["el"].SetFocus()
        time.sleep(0.15)
        if not e["el"].Current.HasKeyboardFocus:
            return False
    except Exception:
        return False
    pyautogui.press("enter")
    return True


def _match(els: list[dict], text: str, kinds: set[str] | None) -> list[dict]:
    q = _norm(text)
    hits = [e for e in els if e["name"] and q in _norm(e["name"]) and (kinds is None or e["type"] in kinds)]
    hits.sort(key=lambda e: (_norm(e["name"]) != q, not e["enabled"], len(e["name"])))
    return hits


@tool("ui_elements", "Lista los botones, enlaces, campos, textos y filas visibles de una ventana, para leerla o si no sabes "
      "cómo se llama un elemento.",
      {"window": {"type": "string", "description": "Parte del título (p. ej. 'Chrome')."},
       "filter": {"type": "string", "description": "Filtro por nombre (opcional)."}},
      ["window"], describe=lambda a: f"Examinando los elementos de «{a.get('window')}»")
def ui_elements(window: str, filter: str = ""):
    win, els = _scan(window)
    if win is None:
        return {"error": f"No hay ninguna ventana que contenga «{window}»."}
    q = _norm(filter)
    # las filas de una lista o tabla (correos, archivos…) van primero y con más texto: es lo que se quiere leer
    els = sorted(els, key=lambda e: e["type"] != "DataItem")
    rows = [{"tipo": e["type"], "nombre": e["name"][:160 if e["type"] == "DataItem" else 80], "x": e["x"], "y": e["y"], "activo": e["enabled"]}
            for e in els if e["type"] in _CLICKABLE | _EDITABLE | {"Text", "DataItem"} and (e["name"] or e["type"] == "Edit")
            and (not q or q in _norm(e["name"]))]
    return {"ventana": win.Current.Name, "elementos": rows[:120], "total": len(rows)}


@tool("click_element", "Pulsa un botón, enlace, pestaña o elemento POR SU TEXTO (p. ej. window='Configuración', "
      "text='Guardar'), sin mover el ratón del señor si el programa lo permite.",
      {"window": {"type": "string", "description": "Parte del título de la ventana."},
       "text": {"type": "string", "description": "Texto visible."},
       "index": {"type": "integer", "description": "Si hay varios, cuál (1 = el primero)."}},
      ["window", "text"], describe=lambda a: f"Pulsando «{a.get('text')}» en «{a.get('window')}»")
def click_element(window: str, text: str, index: int = 1):
    win, els, hits = _search(window, lambda x: _match(x, text, _CLICKABLE) or _match(x, text, None))
    if win is None:
        return {"error": f"No hay ninguna ventana que contenga «{window}»."}
    if not hits:
        names = sorted({e["name"][:40] for e in els if e["type"] in _CLICKABLE and e["name"]})[:30]
        return {"error": f"No encuentro «{text}» en «{win.Current.Name}».", "elementos_pulsables": names}
    e = hits[min(max(1, int(index or 1)), len(hits)) - 1]
    if not e["enabled"]:
        return {"error": f"«{e['name']}» está desactivado."}
    out = {"clicked": e["name"], "tipo": e["type"], "x": e["x"], "y": e["y"], "coincidencias": len(hits)}
    with _KeepFront(win):
        done = _press_background(e)
    if done:
        _note(win)
        out["modo"] = "segundo plano (sin mover el ratón)"
        if done == "esperando":
            out["nota"] = "Pulsado; el programa aún no ha terminado (quizá abrió un diálogo). Compruébalo antes de repetir."
        return out
    _activate(win)
    _click_at(e["x"], e["y"])
    return out | {"modo": "ratón"}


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


@tool("type_in_field", "Escribe en un campo localizado por su etiqueta (p. ej. window='Formulario', label='Nombre', "
      "text='Ana Pérez'). "
      "No lo uses para contraseñas reales del señor: pídele que las escriba él.",
      {"window": {"type": "string"}, "label": {"type": "string", "description": "Etiqueta del campo."},
       "text": {"type": "string"}, "enter": {"type": "boolean", "description": "Enter al terminar."}},
      ["window", "label", "text"], describe=lambda a: f"Escribiendo en «{a.get('label')}» de «{a.get('window')}»")
def type_in_field(window: str, label: str, text: str, enter: bool = False):
    win, els, f = _search(window, lambda x: _field_for_label(x, label))
    if win is None:
        return {"error": f"No hay ninguna ventana que contenga «{window}»."}
    if f is None:
        return {"error": f"No encuentro un campo «{label}» en «{win.Current.Name}»."}
    out = {"typed_in": f["name"] or label, "x": f["x"], "y": f["y"], "enter": bool(enter)}
    with _KeepFront(win):
        done = _fill_background(f, text)
    if done:
        _note(win)
        out["modo"] = "segundo plano (sin mover el ratón)"
        if done == "ajustado":
            out["nota"] = "El programa cambió el formato de lo escrito; compruébalo."
        if not enter or _press_enter(win, f):
            return out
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
    return out | {"modo": "ratón"}
