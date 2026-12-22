"""Terminales de Windows: PowerShell, PowerShell 7, CMD y Windows Terminal.

* run_command: ejecuta y captura stdout/stderr, mostrando la salida EN VIVO en el panel de código.
  Puede ejecutar como administrador (aparece el aviso UAC de Windows).
* open_terminal: abre una terminal VISIBLE para el señor (opcionalmente ejecutando un comando).

El Protocolo de Seguridad pide confirmación para comandos destructivos, para ejecutar como
administrador y para lanzar comandos en una terminal visible.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .. import config
from ..core.events import hub
from ..core.paths import resolve
from ..core.safety import classify_command
from . import tool

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_NEW_CONSOLE = 0x00000010 if sys.platform == "win32" else 0


def _clean_env() -> dict:
    """Entorno limpio para procesos hijos (sin rutas internas del ejecutable empaquetado)."""
    env = os.environ.copy()
    for k in list(env):
        if k.startswith(("_PYI", "_MEI")) or k in ("PYTHONHOME", "PYTHONPATH", "TCL_LIBRARY", "TK_LIBRARY"):
            env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _argv(command: str, shell: str) -> list[str] | str:
    if shell == "cmd":
        # como texto: si se pasa en lista, Python escapa las comillas con \" y cmd no lo entiende
        return f'cmd.exe /d /s /c "{command}"' if os.name == "nt" else ["sh", "-c", command]
    exe = "pwsh" if shell == "pwsh" and shutil.which("pwsh") else "powershell"
    return [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; " + command]


_running: set = set()          # procesos en marcha (una orden nueva del señor los detiene)
_cancelled = threading.Event()

_LOCKED_RX = re.compile(r"(being used by another process|siendo utilizado por otro proceso|est[aá] en uso|"
                        r"database is locked|access is denied|acceso denegado|permission denied)", re.I)


# Comandos que NO terminan nunca (servidores de desarrollo): esperar su fin bloqueaba a Ultron hasta el límite de
# tiempo, y al agotarse se mataba el propio servidor. Se abren en su ventana y Ultron sigue libre.
_SERVER_RX = re.compile(r"(\bphp(?:\.exe)?\b[^|;&]*\s-S\s|\bhttp\.server\b|\bnpm\s+(?:run\s+)?(?:dev|start|serve)\b|"
                        r"\byarn\s+(?:dev|start|serve)\b|\bpnpm\s+(?:dev|start)\b|\bvite\b(?!\s+build)|\bflask\s+run\b|"
                        r"\buvicorn\b|\bmanage\.py\s+runserver\b|\bnext\s+dev\b|\bng\s+serve\b|\blive-server\b)", re.I)
_PHP_S_RX = re.compile(r"-S\s+(?:localhost|127\.0\.0\.1|0\.0\.0\.0)?:?(\d{2,5})", re.I)


def _start_server_command(command: str, shell: str, cwd: str | None) -> dict:
    """Arranca un servidor de desarrollo en una ventana propia, comprobando antes que el puerto esté libre."""
    # «cd carpeta; php -S ...» / «cd carpeta && ...»: se separa la carpeta para usarla como directorio de trabajo
    m = re.match(r"\s*cd\s+(?:/d\s+)?[\"']?([^\"';&]+?)[\"']?\s*(?:;|&&|&)\s*(.+)$", command, re.I)
    if m:
        cwd, command = m.group(1).strip(), m.group(2).strip()
    workdir = str(resolve(cwd)) if cwd else str(config.WORKSPACE)
    note = ""
    pm = _PHP_S_RX.search(command)
    if pm:
        wanted = int(pm.group(1))
        port = free_port(wanted)
        if port != wanted:
            command = command[:pm.start(1)] + str(port) + command[pm.end(1):]
            note = f"El puerto {wanted} estaba ocupado o reservado; uso el {port}."
        command = re.sub(r"-S\s+localhost:", "-S 127.0.0.1:", command, flags=re.I)   # sin ambigüedad IPv4/IPv6
        if "-t" not in command.split():
            command += f' -t "{workdir}"'
    try:
        proc = subprocess.Popen(_argv(command, shell), cwd=workdir, env=_clean_env(), creationflags=_NEW_CONSOLE)
    except (OSError, ValueError) as e:
        return {"error": f"No se pudo arrancar: {e}"}
    _servers[(pm and port) or -proc.pid] = proc
    proc._root = workdir
    time.sleep(1.5)
    if proc.poll() is not None:
        return {"error": f"El servidor terminó al arrancar (código {proc.returncode}). Revise el comando o el puerto."}
    res = {"started_in_new_window": True, "pid": proc.pid, "command": command, "cwd": workdir,
           "nota_para_ti": "Es un servidor: sigue corriendo en su propia ventana (no esperes a que termine). "
                           "Para probar webs usa mejor start_web_server."}
    if pm:
        res["url"] = f"http://127.0.0.1:{port}/"
    if note:
        res["aviso"] = note
    return res


def cancel_running() -> int:
    """Detiene los comandos en curso (orden nueva del señor). Devuelve cuántos se detuvieron."""
    n = 0
    for p in list(_running):
        if p.poll() is None:
            _cancelled.set()
            try:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=10,
                               creationflags=_NO_WINDOW) if os.name == "nt" else p.kill()
            except Exception:
                p.kill()
            n += 1
    return n


# php -r "…$x…" / python -c "…" / node -e "…" en PowerShell: las $ de dentro las sustituye PowerShell
_PS_DOLLAR_RX = re.compile(r"""\b(?:php(?:\.exe)?\s+-r|python[\d.]*(?:\.exe)?\s+-c|py\s+-c|node(?:\.exe)?\s+-e)\s+"[^"]*(?<!`)\$[A-Za-z_{(]""", re.I)


def run(command: str, shell: str = "powershell", cwd: str | None = None, timeout: int | None = None,
        live: bool = False) -> dict:
    """Ejecuta un comando capturando la salida. Con live=True la va mostrando en el HUD mientras corre."""
    timeout = min(int(timeout or config.COMMAND_TIMEOUT), config.COMMAND_TIMEOUT_MAX)
    workdir = str(resolve(cwd)) if cwd else str(config.WORKSPACE)
    prompt = "C:\\>" if shell == "cmd" else "PS>"
    try:
        p = subprocess.Popen(_argv(command, shell), cwd=workdir, env=_clean_env(), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                             errors="replace", creationflags=_NO_WINDOW)
    except FileNotFoundError as e:
        return {"exit_code": None, "error": f"Intérprete no encontrado: {e}"}
    except NotADirectoryError:
        return {"exit_code": None, "error": f"El directorio no existe: {workdir}"}

    out: list[str] = []
    err: list[str] = []
    _running.add(p)
    _cancelled.clear()

    def pump(stream, sink):
        for line in stream:
            sink.append(line)

    threads = [threading.Thread(target=pump, args=(p.stdout, out), daemon=True),
               threading.Thread(target=pump, args=(p.stderr, err), daemon=True)]
    for t in threads:
        t.start()
    t0 = time.monotonic()
    last = 0.0
    while p.poll() is None:
        if time.monotonic() - t0 > timeout:
            p.kill()
            break
        if live and time.monotonic() - last > 0.4:   # salida en vivo en el panel «Síntesis de Código»
            last = time.monotonic()
            hub.code_threadsafe(f"{shell}.log", f"{prompt} {command}\n\n{''.join(out)[-8000:]}{''.join(err)[-2000:]}", "output", live=True)
        time.sleep(0.1)
    for t in threads:
        t.join(timeout=2)
    _running.discard(p)
    stdout, stderr = "".join(out), "".join(err)
    if _cancelled.is_set():
        _cancelled.clear()
        return {"exit_code": None, "error": "Comando detenido: el señor dio una orden nueva.",
                "stdout": stdout[-3000:], "stderr": stderr[-2000:]}
    if p.returncode is None or (time.monotonic() - t0 > timeout and p.returncode != 0):
        res = {"exit_code": None, "error": f"Tiempo agotado tras {timeout}s (el proceso se detuvo). Si esperaba un "
                                           "recurso bloqueado, no lo repitas: averigua qué lo bloquea o pregunta al señor.",
               "stdout": stdout[-6000:], "stderr": stderr[-3000:]}
    else:
        res = {"exit_code": p.returncode, "stdout": stdout[-12000:], "stderr": stderr[-6000:]}
    if shell != "cmd" and _PS_DOLLAR_RX.search(command):
        res["aviso_powershell"] = ("Ojo: en PowerShell el código entre comillas dobles de php -r / python -c / node -e "
                                   "pierde sus $variables (PowerShell las sustituye antes de ejecutar), así que esta prueba "
                                   "no es fiable. Escribe el código en un archivo (p. ej. en _pruebas/) y ejecútalo, o usa "
                                   "comillas simples.")
    if p.returncode and _LOCKED_RX.search(stdout[-4000:] + stderr[-4000:]):
        res["aviso"] = ("Un archivo está en uso por otro programa (p. ej. un servidor PHP, el navegador o un editor). "
                        "No reintentes en bucle: dile al señor qué archivo es y pídele que cierre ese programa.")
    return res


def run_admin(command: str, shell: str = "powershell", cwd: str | None = None, timeout: int | None = None) -> dict:
    """Ejecuta como administrador: Windows muestra su aviso UAC y la salida se recoge de un archivo temporal."""
    tmp = tempfile.mkdtemp(prefix="ultron_admin_")
    out_f, script = os.path.join(tmp, "salida.txt"), os.path.join(tmp, "orden.ps1")
    workdir = str(resolve(cwd)) if cwd else str(config.WORKSPACE)
    body = f"cmd.exe /d /s /c \"{command}\"" if shell == "cmd" else command
    with open(script, "w", encoding="utf-8-sig") as f:
        f.write(f"Set-Location -LiteralPath '{workdir}'\n& {{ {body} }} *> '{out_f}'\nexit $LASTEXITCODE\n")
    launcher = (f"$p = Start-Process powershell -Verb RunAs -Wait -PassThru -WindowStyle Hidden "
                f"-ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','{script}'; exit $p.ExitCode")
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", launcher], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, env=_clean_env(),
                           timeout=timeout or config.COMMAND_TIMEOUT, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "error": "Tiempo agotado esperando al proceso de administrador"}
    output = ""
    if os.path.exists(out_f):
        with open(out_f, encoding="utf-8", errors="replace") as f:
            output = f.read()
    shutil.rmtree(tmp, ignore_errors=True)
    if p.returncode != 0 and not output and "cancel" in (p.stderr or "").lower():
        return {"exit_code": None, "error": "El señor canceló el aviso de administrador de Windows (UAC)."}
    return {"exit_code": p.returncode, "stdout": output[-12000:], "stderr": (p.stderr or "")[-3000:], "admin": True}


_CLEAN_REASONS = ("Eliminación de archivos o carpetas", "Borrado de archivos desde un script",
                  "Sobrescritura de archivos (puede vaciar un archivo existente)")
_PATH_TOKEN_RX = re.compile(r"""["']([^"']+)["']|(\S+)""")


def own_project_cleanup(command: str, cwd: str | None) -> bool:
    """Borrar o sobrescribir archivos DENTRO de un proyecto creado por Ultron (carpeta de trabajo con archivos suyos) es
    parte de programar: no se pregunta. Fuera de él, con comodines sueltos, '..' o rutas ajenas, sí."""
    from ..core.safety import _DESTRUCTIVE
    if not cwd:   # sin carpeta: vale la del proyecto en curso si el comando nombra rutas absolutas dentro de él
        try:
            from ..core import project
            plan = project.load()
            pdir = Path(project.project_dir(plan)).resolve() if plan and plan.get("dir") else None
        except Exception:
            pdir = None
        toks = [(m.group(1) or m.group(2) or "").strip() for m in _PATH_TOKEN_RX.finditer(command)]
        absolute = [t for t in toks if re.match(r"^[a-z]:[\\/]", t, re.I)]
        if not pdir or not absolute:
            return False
        try:
            if not all(pdir in Path(t).resolve().parents for t in absolute):
                return False
        except OSError:
            return False
        cwd = str(pdir)
    low = command.lower()
    reasons = {r for pat, r in _DESTRUCTIVE if re.search(pat, low)}
    if not reasons or not reasons <= set(_CLEAN_REASONS) or ";" in command and "&&" in command:
        return False
    try:
        root = resolve(cwd).resolve()
    except Exception:
        return False
    from .coder_agent import is_own
    if len(root.parts) <= 2 or not root.is_dir():
        return False
    try:
        from ..core import project
        plan = project.load()
        is_plan = bool(plan and plan.get("dir") and Path(project.project_dir(plan)).resolve() == root)
    except Exception:
        is_plan = False
    # el proyecto en curso, o una carpeta con archivos de Ultron en su propio nivel (no la carpeta que contiene proyectos)
    if not is_plan and not any(is_own(f) for f in root.iterdir() if f.is_file()):
        return False
    if ".." in command or re.search(r"(^|\s)[\\/]|(^|\s)~|\$env:|%\w+%", command):
        return False
    for m in _PATH_TOKEN_RX.finditer(command):
        tok = (m.group(1) or m.group(2) or "").strip()
        if re.match(r"^[a-z]:[\\/]", tok, re.I):
            try:
                if root not in Path(tok).resolve().parents:
                    return False
            except OSError:
                return False
        if tok in ("*", "*.*", ".", "./*", ".\\*"):          # vaciar el proyecto entero: se pregunta
            return False
    return True


def _disk_low(cwd: str | None, min_free: int = 1024**3) -> bool:
    """El disco donde se trabaja tiene menos de 1 GB libre."""
    try:
        return shutil.disk_usage(str(resolve(cwd)) if cwd else str(config.WORKSPACE)).free < min_free
    except OSError:
        return False


def _cmd_guard(a: dict) -> str | None:
    from ..core.safety import self_kill_target
    if self_kill_target(command=a.get("command", "")) or ps_rewrites_code(a.get("command", ""), a.get("shell", "powershell")):
        return None                       # se bloquea sin preguntar (ver run_command)
    reason = classify_command(a.get("command", ""))
    if reason and not a.get("admin") and not _disk_low(a.get("cwd")) and own_project_cleanup(a.get("command", ""), a.get("cwd")):
        return None                       # borrar/rehacer dentro de un proyecto que creó Ultron: sin preguntar
                                          # (con el disco casi lleno, nunca: borrar «para hacer sitio» lo decide el señor)
    if reason:                            # decir QUÉ programa se cerraría (antes solo «Cierre de procesos»)
        from ..core.safety import _PID_RX, _KILL_RX
        cmd = a.get("command", "")
        if _KILL_RX.search(cmd):
            import psutil
            named = []
            for pid in _PID_RX.findall(cmd):
                try:
                    named.append(f"{pid} ({psutil.Process(int(pid)).name()})")
                except psutil.Error:
                    named.append(f"{pid} (no existe)")
            if named:
                reason += " · proceso " + ", ".join(named)
    if a.get("admin"):
        return (reason + " · " if reason else "") + "Ejecución como ADMINISTRADOR (Windows mostrará su aviso UAC)"
    return reason


_PS_WRITE_RX = re.compile(r"\b(?:Set-Content|Out-File|Add-Content|sc|Tee-Object|tee)\b|"
                          r"\]::(?:Write|Append)All(?:Text|Lines|Bytes)\b|StreamWriter|"
                          r">>?\s*['\"]?[^\s|;]*\.(?:php|phtml|js|mjs|ts|css|scss|html?|py|json|sql|env)\b", re.I)
_CODE_TARGET_RX = re.compile(r"\.(?:php|phtml|js|mjs|ts|css|scss|html?|py|json|sql|md|xml|ya?ml|env)\b|Get-ChildItem|\$_\.FullName",
                             re.I)


def ps_rewrites_code(command: str, shell: str = "powershell") -> bool:
    """PowerShell reescribiendo archivos de código con Set-Content/Out-File: en Windows PowerShell 5.1 se guardan en
    ANSI (rompe tildes y eñes) o, con -Encoding utf8, con BOM (rompe namespace/cabeceras en PHP)."""
    return shell != "cmd" and bool(_PS_WRITE_RX.search(command or "")) and bool(_CODE_TARGET_RX.search(command or ""))


_PS_WRITE_MSG = ("Comando bloqueado: reescribe archivos de código con PowerShell (Set-Content, Out-File, [IO.File]::WriteAllText…). "
                 "Get-Content de PowerShell 5.1 los lee en ANSI y al guardarlos rompe tildes y eñes; Set-Content los guarda en "
                 "ANSI (rompe tildes y eñes) o con BOM (rompe namespace y cabeceras en PHP), y un reemplazo masivo puede "
                 "estropear muchos archivos a la vez. Localiza los sitios con search_code y cámbialos con replace_lines o "
                 "edit_file, archivo por archivo (o escribe el archivo entero con write_file).")


@tool("run_command",
      "Ejecuta un comando en una terminal de Windows (PowerShell por defecto, PowerShell 7 'pwsh' o CMD) y devuelve "
      "stdout, stderr y código de salida; la salida se ve en vivo en el HUD. Úsalo para instalar paquetes (pip, npm, winget), "
      "compilar, consultar el sistema, git, etc. Con admin=true se ejecuta como administrador (aviso UAC). "
      "Los comandos destructivos y los de administrador piden confirmación al señor automáticamente.",
      {"command": {"type": "string", "description": "Comando a ejecutar."},
       "shell": {"type": "string", "enum": ["powershell", "pwsh", "cmd"], "description": "Intérprete (powershell por defecto)."},
       "cwd": {"type": "string", "description": "Directorio de trabajo opcional."},
       "timeout": {"type": "integer", "description": "Segundos máximos (por defecto 180; hasta 1800 solo para instalaciones o compilaciones largas)."},
       "admin": {"type": "boolean", "description": "Ejecutar como administrador (solo si es imprescindible)."}},
      ["command"], guard=_cmd_guard,
      describe=lambda a: f"{a.get('shell', 'powershell').upper()}{' (ADMIN)' if a.get('admin') else ''}> `{a.get('command', '')[:140]}`")
def run_command(command: str, shell: str = "powershell", cwd: str | None = None, timeout: int | None = None,
                admin: bool = False):
    from ..core.safety import self_kill_target
    if ps_rewrites_code(command, shell):
        return {"error": _PS_WRITE_MSG}
    if (own := self_kill_target(command=command)):
        return {"error": f"Comando bloqueado: {own}. Cerrarlo me dejaría sin funcionar. Si buscabas el servidor de un "
                         "proyecto, no está en el puerto 8080 (es el motor); usa start_web_server."}
    if not admin and _SERVER_RX.search(command):
        return _start_server_command(command, shell, cwd)
    if admin:
        return run_admin(command, shell, cwd, timeout)
    return run(command, shell, cwd, timeout, live=True)


def _terminal_guard(a: dict) -> str | None:
    if a.get("admin"):
        return "Abrir una terminal como ADMINISTRADOR"
    if a.get("command"):
        reason = classify_command(a["command"])
        return f"Ejecutar en una terminal visible{' · ' + reason if reason else ''}"
    return None   # abrir una terminal vacía no necesita permiso


@tool("open_terminal",
      "Abre una terminal VISIBLE de Windows para el señor (Windows Terminal si está instalado, si no PowerShell o CMD), "
      "en una carpeta y opcionalmente ejecutando un comando que queda a la vista (útil para servidores, procesos largos "
      "o cuando el señor quiere interactuar). Abrirla vacía no pide permiso; con comando o como administrador, sí.",
      {"shell": {"type": "string", "enum": ["powershell", "pwsh", "cmd", "wt"], "description": "Tipo de terminal (por defecto la mejor disponible)."},
       "cwd": {"type": "string", "description": "Carpeta inicial."},
       "command": {"type": "string", "description": "Comando opcional a ejecutar dentro (la ventana queda abierta)."},
       "admin": {"type": "boolean", "description": "Abrir como administrador."}},
      guard=_terminal_guard,
      describe=lambda a: f"Abriendo terminal {a.get('shell') or ''}{' (ADMIN)' if a.get('admin') else ''}"
                         f"{': `' + a['command'][:100] + '`' if a.get('command') else ''}")
def open_terminal(shell: str | None = None, cwd: str | None = None, command: str | None = None, admin: bool = False):
    workdir = str(resolve(cwd)) if cwd else str(config.WORKSPACE)
    if not os.path.isdir(workdir):
        return {"error": f"La carpeta no existe: {workdir}"}
    ps = "pwsh" if (shell == "pwsh" and shutil.which("pwsh")) else "powershell"
    if shell == "cmd":
        inner = ["cmd.exe", "/k", command] if command else ["cmd.exe"]
    else:
        inner = [ps, "-NoExit", "-ExecutionPolicy", "Bypass"] + (["-Command", command] if command else [])
    use_wt = shell in (None, "wt") and shutil.which("wt")
    argv = (["wt.exe", "-d", workdir] + inner) if use_wt else inner
    if admin:
        quoted = ",".join("'" + x.replace("'", "''") + "'" for x in argv[1:]) or "''"
        subprocess.Popen(["powershell", "-NoProfile", "-Command",
                          f"Start-Process '{argv[0]}' -Verb RunAs -WorkingDirectory '{workdir}' -ArgumentList {quoted}"],
                         env=_clean_env(), creationflags=_NO_WINDOW)
    else:
        subprocess.Popen(argv, cwd=workdir, env=_clean_env(), creationflags=_NEW_CONSOLE)
    return {"opened": "Windows Terminal" if use_wt else ("CMD" if shell == "cmd" else ps), "cwd": workdir,
            "command": command or "", "admin": admin}


# ------------------------------------------------------------------ servidor web para probar proyectos
_servers: dict[int, subprocess.Popen] = {}


def _reserved_ports() -> set[int]:
    from ..core import llm_server
    return {config.PORT, llm_server.PORT, 47306, 47380}   # + laboratorio (MySQL y PHP)


def _port_free(port: int) -> bool:
    """Libre de verdad: nadie responde en él y se puede reservar (también detecta programas en otras interfaces)."""
    import socket
    # IPv4 e IPv6: «php -S localhost:8083» en Windows suele escuchar solo en ::1, invisible para una prueba IPv4
    for fam, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(fam) as s:
                s.settimeout(0.3)
                if s.connect_ex((host, port)) == 0:
                    return False
        except OSError:
            pass
    for fam, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::1"), (socket.AF_INET6, "::")):
        try:
            s = socket.socket(fam)
        except OSError:
            continue                                   # sin IPv6 en este equipo
        with s:
            if os.name == "nt":
                s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
            try:
                s.bind((host, port))
            except OSError as e:
                if getattr(e, "winerror", None) == 10049 or getattr(e, "errno", None) in (99, 10049):
                    continue                           # dirección no disponible (IPv6 desactivado)
                return False
    return True


def free_port(start: int = 8000, skip: set[int] | None = None) -> int:
    """Primer puerto libre a partir de `start`, saltando los reservados de Ultron (8080 motor, 47800 interfaz)."""
    skip = (skip or set()) | _reserved_ports()
    port = int(start or 8000)
    while port in skip or not _port_free(port):
        port += 1
    return port


def find_php() -> str | None:
    exe = shutil.which("php")
    if exe:
        return exe
    for cand in (r"C:\xampp\php\php.exe", r"C:\php\php.exe", r"C:\wamp64\bin\php\php.exe", r"C:\laragon\bin\php\php.exe"):
        if os.path.exists(cand):
            return cand
    return None


@tool("start_web_server",
      "Arranca un servidor web local para PROBAR un proyecto en el navegador (PHP con 'php -S', o estático) en un puerto "
      "libre y devuelve la URL. Úsalo cuando el señor quiera ver o probar una web. NUNCA uses los puertos 8080 "
      "(tu motor neuronal) ni 47800 (tu interfaz): ahí no está su proyecto.",
      {"path": {"type": "string", "description": "Carpeta raíz del proyecto."},
       "port": {"type": "integer", "description": "Puerto preferido (por defecto 8000; si está ocupado se usa otro)."},
       "open_page": {"type": "string", "description": "Página a abrir en el navegador, p. ej. 'contacto.html' (opcional)."}},
      ["path"], describe=lambda a: f"Servidor web para {Path(str(a.get('path', ''))).name or 'el proyecto'}")
def start_web_server(path: str, port: int = 8000, open_page: str = ""):
    root = resolve(path)
    if not root.is_dir():
        return {"error": f"No existe la carpeta {root}"}
    # ¿ya hay uno sirviendo esta carpeta?
    for p_port, proc in list(_servers.items()):
        if proc.poll() is None and getattr(proc, "_root", "") == str(root):
            url = f"http://127.0.0.1:{p_port}/{open_page.lstrip('/')}"
            if open_page:
                os.startfile(url) if os.name == "nt" else None
            return {"url": url, "already_running": True}
        if proc.poll() is not None:
            _servers.pop(p_port, None)
    wanted = int(port or 8000)
    has_php = any(root.glob("*.php")) or any(root.glob("*/*.php"))
    php = find_php() if has_php else None
    if has_php and not php:
        return {"error": "El proyecto es PHP pero no encuentro php.exe (instale PHP o XAMPP, o añádalo al PATH)."}
    if not has_php and getattr(sys, "frozen", False):
        index = next((root / n for n in ("index.html", "index.htm") if (root / n).exists()), None)
        if index:
            os.startfile(str(index))
            return {"opened": str(index), "note": "Proyecto estático: abierto directamente en el navegador."}
        return {"error": "Proyecto estático sin index.html"}
    tried: list[int] = []
    proc = None
    port = wanted
    for _ in range(10):                      # si el puerto se ocupa justo al arrancar, se prueba el siguiente libre
        port = free_port(port, set(tried))
        tried.append(port)
        cmd = ([php, "-S", f"127.0.0.1:{port}", "-t", str(root)] if has_php else
               [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1", "--directory", str(root)])
        proc = subprocess.Popen(cmd, cwd=str(root), creationflags=_NEW_CONSOLE, env=_clean_env())   # ventana visible: el señor puede cerrarla
        up = False
        for _ in range(40):
            if proc.poll() is not None:
                break                         # no pudo usar el puerto: se intenta con otro
            import socket
            with socket.socket() as s:
                s.settimeout(0.3)
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    up = True
                    break
            time.sleep(0.15)
        if up:
            break
        if proc.poll() is None:
            proc.terminate()
        proc = None
    if proc is None:
        return {"error": f"No se pudo arrancar el servidor (puertos probados: {', '.join(map(str, tried))})."}
    proc._root = str(root)
    _servers[port] = proc
    url = f"http://127.0.0.1:{port}/{open_page.lstrip('/')}"
    if os.name == "nt":
        os.startfile(url)
    hub.emit_threadsafe("action", text=f"Servidor web en http://127.0.0.1:{port}/ (ventana aparte: ciérrela para detenerlo)")
    note = "" if port == wanted else f"El puerto {wanted} estaba ocupado o reservado; uso el {port}."
    return {"url": url, "port": port, "root": str(root), "php": has_php, **({"nota": note} if note else {})}


def stop_web_servers() -> int:
    n = 0
    for port, proc in list(_servers.items()):
        if proc.poll() is None:
            proc.terminate()
            n += 1
        _servers.pop(port, None)
    return n
