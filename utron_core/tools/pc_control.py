"""Control total del PC: ratón, teclado, ventanas, programas, procesos y telemetría."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time

import psutil

from ..core.safety import is_critical_process
from . import tool

# pyautogui / pygetwindow son opcionales: se importan bajo demanda.
def _gui():
    import pyautogui
    pyautogui.FAILSAFE = True          # mover el ratón a una esquina aborta
    pyautogui.PAUSE = 0.05
    return pyautogui


def _gw():
    import pygetwindow
    return pygetwindow


# ------------------------------------------------------------------ telemetría
_gpu_handle = None
_gpu_tried = False


def _gpu_info() -> tuple[float | None, str | None]:
    """VRAM usada (%) y nombre de la GPU NVIDIA vía NVML, si está disponible."""
    global _gpu_handle, _gpu_tried
    if not _gpu_tried:
        _gpu_tried = True
        try:
            import pynvml
            pynvml.nvmlInit()
            _gpu_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception:
            _gpu_handle = None
    if _gpu_handle is None:
        return None, None
    import pynvml
    mem = pynvml.nvmlDeviceGetMemoryInfo(_gpu_handle)
    name = pynvml.nvmlDeviceGetName(_gpu_handle)
    name = name.decode() if isinstance(name, bytes) else name
    return mem.used / mem.total * 100, name.replace("NVIDIA ", "").replace("GeForce ", "")


def telemetry() -> dict:
    vm = psutil.virtual_memory()
    vram, gpu = _gpu_info()
    if vram is None:  # AMD / Intel / NVIDIA sin NVML → contadores de Windows
        from ..core.hardware import vram_sampler
        vram_sampler.start()
        vram, gpu = vram_sampler.value, vram_sampler.name
    return {
        "cpu": psutil.cpu_percent(interval=None),
        "ram_pct": vm.percent,
        "ram_used": (vm.total - vm.available) / 1024**3,
        "ram_total": vm.total / 1024**3,
        "vram_pct": vram,
        "gpu": gpu,
        "procs": len(psutil.pids()),
    }


@tool("system_info", "Devuelve telemetría real del equipo: CPU, RAM, GPU/VRAM, discos, batería y procesos que más consumen.",
      state="executing")
def system_info():
    t = telemetry()
    t["disks"] = [{"mount": p.mountpoint, "used_pct": psutil.disk_usage(p.mountpoint).percent,
                   "free_gb": round(psutil.disk_usage(p.mountpoint).free / 1024**3, 1)}
                  for p in psutil.disk_partitions() if "cdrom" not in p.opts and p.fstype]
    bat = psutil.sensors_battery()
    if bat:
        t["battery"] = {"pct": bat.percent, "plugged": bat.power_plugged}
    procs = sorted(psutil.process_iter(["pid", "name", "memory_info"]), key=lambda p: p.info["memory_info"].rss if p.info["memory_info"] else 0, reverse=True)[:10]
    t["top_memory"] = [{"pid": p.info["pid"], "name": p.info["name"], "mb": round(p.info["memory_info"].rss / 1024**2)} for p in procs if p.info["memory_info"]]
    return t


# ------------------------------------------------------------------ programas y ventanas
# ---- apps instaladas (menú Inicio: programas clásicos, Microsoft Store, juegos de Steam/Epic...)
_apps_cache: tuple[float, list[dict]] = (0.0, [])
_APPS_TTL = 300


def _norm(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def installed_apps(refresh: bool = False) -> list[dict]:
    """Apps del menú Inicio [{name, id}] vía Get-StartApps (cacheado 5 min)."""
    global _apps_cache
    if sys.platform != "win32":
        return []
    ts, apps = _apps_cache
    if apps and not refresh and time.time() - ts < _APPS_TTL:
        return apps
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
            capture_output=True, timeout=20, creationflags=0x08000000, stdin=subprocess.DEVNULL)
        import json
        data = json.loads(out.stdout.decode("utf-8", "replace") or "[]")
        if isinstance(data, dict):
            data = [data]
        apps = [{"name": (d.get("Name") or "").strip(), "id": d.get("AppID") or ""} for d in data if d.get("AppID")]
    except Exception:
        apps = apps or []
    _apps_cache = (time.time(), apps)
    return apps


# nombres en español de apps de Windows que en algunos equipos aparecen en inglés (y viceversa)
_ALIASES = {
    "bloc de notas": ["bloc de notas", "notepad"], "notas": ["bloc de notas", "notepad"],
    "calculadora": ["calculadora", "calculator"], "calendario": ["calendario", "calendar"],
    "camara": ["camara", "camera"], "fotos": ["fotos", "photos"], "reloj": ["reloj", "clock"],
    "correo": ["aurora mail", "outlook", "correo", "mail"], "tienda": ["microsoft store"], "store": ["microsoft store"],
    "explorador": ["explorador de archivos", "file explorer"], "explorador de archivos": ["explorador de archivos", "file explorer"],
    "terminal": ["terminal", "windows terminal"], "recortes": ["recortes", "snipping tool"],
    "grabadora": ["grabadora de sonido", "sound recorder"], "mapas": ["mapas", "maps"],
    "configuracion": ["configuracion", "settings"], "ajustes": ["configuracion", "settings"],
    "panel de control": ["panel de control", "control panel"], "edge": ["microsoft edge"],
}

_SKIP_RX = re.compile(r"\b(uninstall|desinstalar|unins|readme|leeme|help|ayuda|release notes|website|sitio web)\b", re.I)


def find_app(name: str, apps: list[dict] | None = None) -> tuple[dict | None, list[str]]:
    """Mejor coincidencia por nombre (sin tildes ni mayúsculas) y sugerencias si no hay una clara."""
    import difflib
    apps = installed_apps() if apps is None else apps
    q = _norm(name)
    q = re.sub(r"^(la|el|los|las|app|aplicacion|programa|juego)\s+", "", q)
    if not q:
        return None, []
    if q in _ALIASES:
        for alt in _ALIASES[q]:
            hit = next((a for a in apps if _norm(a["name"]) == alt), None)
            if hit:
                return hit, []
    words = q.split()
    best, best_score = None, 0.0
    for a in apps:
        n = _norm(a["name"])
        if not n or _SKIP_RX.search(a["name"]):
            continue
        if n == q:
            score = 100
        elif n.startswith(q + " ") or n.startswith(q):
            score = 90 - min(len(n) - len(q), 30) * 0.3
        elif re.search(r"\b" + re.escape(q) + r"\b", n):
            score = 80 - min(len(n) - len(q), 30) * 0.3
        elif all(re.search(r"\b" + re.escape(w), n) for w in words):
            score = 70 - min(len(n), 40) * 0.2
        elif len(q) >= 4 and q in n.replace(" ", ""):
            score = 60
        else:
            r = difflib.SequenceMatcher(None, q, n).ratio()
            score = r * 70 if r >= 0.84 else 0
        if score > best_score:
            best, best_score = a, score
    if best:
        return best, []
    names = [a["name"] for a in apps]
    sugg = difflib.get_close_matches(name, names, n=5, cutoff=0.5)
    sugg += [a["name"] for a in apps if any(w in _norm(a["name"]) for w in words if len(w) >= 3) and a["name"] not in sugg]
    return None, sugg[:6]


@tool("open_app", "Abre un programa instalado (por su nombre, como aparece en el menú Inicio: 'Spotify', 'Discord', "
      "'Calculadora', 'Steam', un juego...), un comando ('notepad', 'code'), un archivo, una carpeta o una URL. "
      "Si devuelve error, NO digas que se abrió.",
      {"target": {"type": "string"}, "args": {"type": "string", "description": "Argumentos opcionales."}}, ["target"],
      describe=lambda a: f"Abriendo {a.get('target')}")
def open_app(target: str, args: str = ""):
    target = (target or "").strip().strip('"')
    low = target.lower()
    is_url = low.startswith(("http://", "https://", "www.")) or re.match(r"^[a-z][a-z0-9+.-]{2,}:(?!\\)", low)
    # rutas de archivos/carpetas (incluido file:///) → ruta real que ve el señor
    if low.startswith("file:///") or (("\\" in target or "/" in target) and not is_url):
        from ..core.paths import resolve
        target = str(resolve(target))
        if not os.path.exists(target):
            return {"error": f"No existe la ruta «{target}»."}
        os.startfile(target) if sys.platform == "win32" else subprocess.Popen(["xdg-open", target])
        return {"opened": target}
    if sys.platform != "win32":
        subprocess.Popen(["xdg-open", target])
        return {"opened": target}
    if is_url:
        os.startfile(target if not low.startswith("www.") else "https://" + target)
        return {"opened": target}
    exe = shutil.which(target)
    if exe:
        # CREATE_NEW_CONSOLE: los programas de consola (cmd, powershell, python...) abren su propia ventana visible;
        # los programas con ventana lo ignoran. (DETACHED_PROCESS los dejaba invisibles.)
        from .terminal import _clean_env
        subprocess.Popen([exe, *args.split()] if args else [exe], creationflags=0x00000010, env=_clean_env(),
                         cwd=os.path.dirname(exe) if exe.lower().endswith(".exe") else None)
        return {"opened": exe}
    # apps instaladas del menú Inicio (Store, clásicas, juegos)
    app, sugg = find_app(target)
    if app is None:
        app, sugg2 = find_app(target, installed_apps(refresh=True))
        sugg = sugg or sugg2
    if app:
        try:
            os.startfile("shell:AppsFolder\\" + app["id"])
            return {"opened": app["name"]}
        except OSError as e:
            return {"error": f"Encontré «{app['name']}» pero Windows no pudo abrirla: {e}"}
    # registradas en App Paths (chrome, excel, winword...)
    try:
        os.startfile(target)
        return {"opened": target}
    except OSError:
        pass
    msg = f"No encontré ninguna aplicación instalada llamada «{target}»."
    if sugg:
        msg += " Quizá se refiere a: " + ", ".join(sugg) + "."
    return {"error": msg, "suggestions": sugg}


@tool("list_installed_apps", "Busca entre las aplicaciones instaladas (menú Inicio) las que contienen un texto; sin texto, las lista todas.",
      {"query": {"type": "string"}}, [], state="executing")
def list_installed_apps(query: str = ""):
    apps = installed_apps()
    q = _norm(query)
    names = sorted({a["name"] for a in apps if not q or all(w in _norm(a["name"]) for w in q.split())}, key=str.lower)
    return {"count": len(names), "apps": names[:150]}


@tool("list_windows", "Lista las ventanas abiertas con su título, posición y si están activas.", state="executing")
def list_windows():
    gw = _gw()
    active = gw.getActiveWindow()
    return [{"title": w.title, "x": w.left, "y": w.top, "w": w.width, "h": w.height, "minimized": w.isMinimized,
             "active": active is not None and w._hWnd == active._hWnd} for w in gw.getAllWindows() if w.title.strip()]


@tool("window_action", "Gestiona una ventana por (parte de) su título: focus, minimize, maximize, restore, close, move, resize.",
      {"title": {"type": "string"}, "action": {"type": "string", "enum": ["focus", "minimize", "maximize", "restore", "close", "move", "resize"]},
       "x": {"type": "integer"}, "y": {"type": "integer"}, "width": {"type": "integer"}, "height": {"type": "integer"}},
      ["title", "action"],
      guard=lambda a: "Cerrar una ventana (podría perder trabajo sin guardar)" if a.get("action") == "close" else None)
def window_action(title: str, action: str, x: int = 0, y: int = 0, width: int = 0, height: int = 0):
    gw = _gw()
    wins = [w for w in gw.getAllWindows() if title.lower() in w.title.lower()]
    if not wins:
        return {"error": f"No hay ninguna ventana que contenga «{title}»"}
    w = wins[0]
    note_target(w.title)
    if action == "focus":
        if w.isMinimized:
            w.restore()
        try:
            w.activate()
        except Exception:
            # Windows bloquea a veces el cambio de foco: truco ALT para desbloquearlo
            _gui().press("alt"); w.activate()
    elif action == "move":
        w.moveTo(x, y)
    elif action == "resize":
        w.resizeTo(width or w.width, height or w.height)
    else:
        getattr(w, action)()
    return {"window": w.title, "action": action}


@tool("list_processes", "Lista procesos (filtrando por nombre opcional) con PID, CPU y memoria.",
      {"name_filter": {"type": "string"}}, state="executing")
def list_processes(name_filter: str = ""):
    out = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
        n = p.info["name"] or ""
        if name_filter.lower() in n.lower():
            out.append({"pid": p.info["pid"], "name": n, "cpu": p.info["cpu_percent"],
                        "mb": round((p.info["memory_info"].rss if p.info["memory_info"] else 0) / 1024**2)})
    return sorted(out, key=lambda x: -x["mb"])[:60]


def _kill_guard(a: dict) -> str | None:
    from ..core.safety import self_kill_target
    if self_kill_target(a.get("pid"), a.get("name")):
        return None                       # se niega sin preguntar (ver kill_process)
    name = a.get("name") or ""
    if not name and a.get("pid"):
        try:
            name = psutil.Process(int(a["pid"])).name()
        except psutil.Error:
            pass
    return "PROCESO CRÍTICO DEL SISTEMA — puede colgar Windows" if is_critical_process(name) else f"Cierre del proceso {name or a.get('pid')}"


@tool("kill_process", "Cierra un proceso por PID o por nombre exacto (p. ej. 'chrome.exe'). Requiere confirmación.",
      {"pid": {"type": "integer"}, "name": {"type": "string"}}, guard=_kill_guard)
def kill_process(pid: int | None = None, name: str | None = None):
    from ..core.safety import self_kill_target
    if (own := self_kill_target(pid, name)):
        return {"error": f"No: {own}. Cerrarlo me dejaría sin funcionar. Si buscabas el servidor de un proyecto, "
                         "no está en el puerto 8080; usa start_web_server."}
    targets = [psutil.Process(pid)] if pid else [p for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == (name or "").lower()]
    killed = []
    for p in targets:
        try:
            p.terminate(); killed.append(p.pid)
        except psutil.Error as e:
            return {"error": str(e), "killed": killed}
    psutil.wait_procs(targets, timeout=3)
    return {"killed": killed}


# ------------------------------------------------------------------ ratón y teclado
@tool("mouse", "Controla el ratón: move, click, double_click, right_click, drag o scroll. Para pulsar un botón o enlace "
      "es MEJOR click_element con su texto. Si tomas las coordenadas de lo que ves en una captura, pasa coords='captura' "
      "y Ultron las convierte a la pantalla (no hagas tú la cuenta).",
      {"action": {"type": "string", "enum": ["move", "click", "double_click", "right_click", "drag", "scroll", "position"]},
       "x": {"type": "integer"}, "y": {"type": "integer"}, "to_x": {"type": "integer"}, "to_y": {"type": "integer"},
       "amount": {"type": "integer", "description": "Clics de rueda para scroll (positivo = arriba)."},
       "coords": {"type": "string", "enum": ["pantalla", "captura"],
                  "description": "'captura' = x,y son posiciones en la imagen de la última captura (se convierten solas)."}},
      ["action"])
def mouse(action: str, x: int | None = None, y: int | None = None, to_x: int | None = None, to_y: int | None = None,
          amount: int = 3, coords: str = "pantalla"):
    if coords == "captura":
        from .vision import LAST
        if not LAST or time.time() - LAST.get("t", 0) > 600:
            return {"error": "No hay una captura reciente: haz screen_capture antes de usar coords='captura'."}
        conv = lambda v, off: None if v is None else int(round(LAST[off] + v * LAST["scale"]))
        x, y, to_x, to_y = conv(x, "offset_x"), conv(y, "offset_y"), conv(to_x, "offset_x"), conv(to_y, "offset_y")
    g = _gui()
    if action == "position":
        p = g.position(); return {"x": p.x, "y": p.y, "screen": list(g.size())}
    if action == "move":
        g.moveTo(x, y, duration=0.25)
    elif action == "click":
        g.click(x, y)
    elif action == "double_click":
        g.doubleClick(x, y)
    elif action == "right_click":
        g.rightClick(x, y)
    elif action == "drag":
        g.moveTo(x, y); g.dragTo(to_x, to_y, duration=0.4, button="left")
    elif action == "scroll":
        if x is not None:
            g.moveTo(x, y)
        g.scroll(amount * 120)
    return {"ok": True, "action": action}


# Ventana con la que se está trabajando (último clic por nombre, captura de ventana, enfoque o app abierta):
# el teclado SOLO escribe ahí, nunca en la ventana que casualmente esté activa (p. ej. el chat del señor).
LAST_TARGET: dict = {}


def note_target(title: str) -> None:
    if title:
        LAST_TARGET.update(title=title, t=time.time())


def _norm_title(t: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _focus_target(target: str) -> tuple[bool, str]:
    """Pone al frente la ventana objetivo y comprueba que de verdad es la activa. (ok, título activo)."""
    gw = _gw()
    q = _norm_title(target)
    wins = [w for w in gw.getAllWindows() if w.title.strip() and q in _norm_title(w.title)
            and ("u.l.t.r.o.n" not in _norm_title(w.title) or "ultron" in q or "u.l.t.r.o.n" in q)]
    if not wins:
        act = gw.getActiveWindow()
        return False, act.title if act else ""
    w = sorted(wins, key=lambda w: (w.isMinimized, -(w.width * w.height)))[0]
    for _ in range(3):
        try:
            if w.isMinimized:
                w.restore()
            w.activate()
        except Exception:
            try:
                _gui().press("alt")
                w.activate()
            except Exception:
                pass
        time.sleep(0.25)
        act = gw.getActiveWindow()
        if act is not None and act._hWnd == w._hWnd:
            return True, act.title
    act = gw.getActiveWindow()
    return False, act.title if act else ""


@tool("keyboard", "Escribe texto o pulsa teclas/atajos EN UNA VENTANA CONCRETA. Indica window (parte del título); si no, "
      "se usa la última ventana con la que trabajaste. Ultron la pone al frente y comprueba que es la activa antes de "
      "escribir. Para abrir una dirección web usa open_app con la URL (no ctrl+L + escribir).",
      {"text": {"type": "string"}, "keys": {"type": "string", "description": "Tecla o combinación separada por '+'."},
       "window": {"type": "string", "description": "Parte del título de la ventana donde escribir."}})
def keyboard(text: str | None = None, keys: str | None = None, window: str | None = None):
    target = window or (LAST_TARGET.get("title") if time.time() - LAST_TARGET.get("t", 0) < 900 else None)
    if not target:
        act = _gw().getActiveWindow()
        return {"error": "No sé en qué ventana escribir: indica window con parte de su título "
                         f"(la ventana activa ahora es «{act.title if act else '?'}» y no escribo a ciegas)."}
    ok, active = _focus_target(target)
    if not ok:
        return {"error": f"No pude poner «{target}» en primer plano (la activa es «{active}»). No escribo para no "
                         "hacerlo en otra ventana. Prueba window_action focus o click_element en esa ventana."}
    note_target(target)
    g = _gui()
    if keys:
        parts = [k.strip().lower() for k in keys.split("+")]
        g.hotkey(*parts) if len(parts) > 1 else g.press(parts[0])
    if text:
        # pyautogui.write simula un teclado estadounidense: con distribución española «#», «!», «@»... salen otros
        # caracteres. Solo se teclea tal cual texto alfanumérico simple; lo demás se pega desde el portapapeles.
        if re.fullmatch(r"[A-Za-z0-9 .,]*", text):
            g.write(text, interval=0.01)
        else:
            import pyperclip
            old = pyperclip.paste(); pyperclip.copy(text); g.hotkey("ctrl", "v"); time.sleep(0.1); pyperclip.copy(old)
    return {"ok": True}
