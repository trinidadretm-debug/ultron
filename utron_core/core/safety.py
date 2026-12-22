"""Detección de acciones destructivas para el Protocolo de Seguridad.

La lista es deliberadamente amplia: un falso positivo cuesta un clic; un falso negativo, sus archivos.
"""
from __future__ import annotations

import re

_DESTRUCTIVE = [
    (r"\b(remove-item|rm|rmdir|rd|del|erase|ri)\b", "Eliminación de archivos o carpetas"),
    (r"\b(format(-volume)?|diskpart|clear-disk|initialize-disk|cipher\s+/w)\b", "Operación sobre discos"),
    (r"\b(reg(\.exe)?\s+(add|delete|import|restore|load|unload)|set-itemproperty|new-itemproperty|remove-itemproperty|hk(lm|cu|cr|u|cc):)", "Modificación del registro"),
    (r"\b(stop-process|taskkill|kill|pskill|stop-service|sc(\.exe)?\s+(stop|delete|config))\b", "Cierre de procesos o servicios"),
    (r"\b(shutdown|restart-computer|stop-computer|logoff)\b", "Apagado o reinicio del equipo"),
    (r"\b(bcdedit|bootrec|vssadmin|wbadmin|takeown|icacls|cacls|attrib)\b", "Arranque, copias o permisos del sistema"),
    (r"\b(set-executionpolicy|set-mppreference|netsh\s+advfirewall|disable-netadapter|uninstall-package|winget\s+uninstall|msiexec\s+/x)\b", "Configuración de seguridad o desinstalación"),
    (r"\b(move-item|mv|move|rename-item|ren)\b.*\b(windows|system32|program files)\b", "Movimiento de archivos del sistema"),
    (r"(>\s*[a-z]:\\|out-file\s.*-force|set-content|clear-content|\bnew-item\b[^|;]*-force|type\s+nul\s*>|copy\s+nul\s)",
     "Sobrescritura de archivos (puede vaciar un archivo existente)"),
    (r"\b(git\s+(reset\s+--hard|clean\s+-[a-z]*f|push\s+.*--force))\b", "Operación git irreversible"),
    (r"\b(drop\s+(table|database)|truncate\s+table)\b", "Borrado de base de datos"),
    # ofuscación / ejecución indirecta: no se puede saber qué hará, así que se pregunta
    (r"(-enc(odedcommand)?\b|-e\s+[a-z0-9+/=]{20,}|frombase64string)", "Comando codificado (contenido oculto)"),
    (r"\b(iex|invoke-expression|downloadstring|downloadfile|invoke-restmethod.*\|\s*iex|start-bitstransfer)\b", "Descarga o ejecución de código remoto"),
    (r"(-verb\s+runas|\bsudo\b|\bgsudo\b)", "Elevación de privilegios (administrador)"),
    (r"(rmtree|os\.remove|os\.unlink|\.unlink\(|rimraf|shutil\.move|fs\.rm|fs\.unlink|del\s+/[sq])", "Borrado de archivos desde un script"),
    (r"\b(schtasks\s+/create|register-scheduledtask|new-service|sc(\.exe)?\s+create)\b", "Creación de tareas o servicios persistentes"),
]

CRITICAL_PROCESSES = {
    "csrss.exe", "wininit.exe", "winlogon.exe", "lsass.exe", "services.exe", "smss.exe",
    "svchost.exe", "explorer.exe", "dwm.exe", "system", "registry", "msmpeng.exe",
}


def classify_command(command: str) -> str | None:
    """Devuelve el motivo si el comando parece destructivo, o None si es seguro."""
    low = command.lower()
    for pattern, reason in _DESTRUCTIVE:
        if re.search(pattern, low):
            return reason
    return None


def is_critical_process(name: str) -> bool:
    return name.lower().strip() in CRITICAL_PROCESSES


# ------------------------------------------------------------------ autoprotección: Ultron no cierra sus propios procesos
_OWN_NAMES = {"llama-server", "llama-server.exe", "ultron", "ultron.exe"}
_PID_RX = re.compile(r"(?:/pid\s+|-id\s+|-processid\s+|\bkill\s+(?:-9\s+)?)(\d{1,7})", re.I)
_IM_RX = re.compile(r"(?:/im\s+|-name\s+|-processname\s+)[\"']?([\w.\-]+)", re.I)
_KILL_RX = re.compile(r"\b(taskkill|stop-process|kill|pkill|wmic\s+process)\b", re.I)


def own_pids() -> dict[int, str]:
    """PID → descripción de los procesos de Ultron (él mismo, su motor y lo que lanzó)."""
    import os
    out: dict[int, str] = {}
    try:
        import psutil
        me = psutil.Process(os.getpid())
        out[me.pid] = "la propia aplicación Ultron"
        for c in me.children(recursive=True):
            try:
                n = c.name().lower()
            except psutil.Error:
                continue
            if "llama-server" in n:
                out[c.pid] = "tu propio motor neuronal (llama-server, puerto 8080)"
            elif "msedgewebview2" in n:
                out[c.pid] = "la ventana de tu interfaz"
    except Exception:
        pass
    try:
        from .llm_server import manager
        if manager.proc and manager.proc.poll() is None:
            out[manager.proc.pid] = "tu propio motor neuronal (llama-server, puerto 8080)"
    except Exception:
        pass
    return out


def self_kill_target(pid: int | None = None, name: str | None = None, command: str | None = None) -> str | None:
    """Si la orden cerraría un proceso del propio Ultron, devuelve qué es (para negarse). None si no."""
    own = own_pids()
    pids: list[int] = [int(pid)] if pid else []
    names: list[str] = [name] if name else []
    if command and _KILL_RX.search(command):
        pids += [int(p) for p in _PID_RX.findall(command)]
        names += _IM_RX.findall(command)
    for p in pids:
        if p in own:
            return f"el proceso {p} es {own[p]}"
    for n in names:
        if n and n.lower().strip("\"'") in _OWN_NAMES:
            return f"«{n}» incluye {('tu propio motor neuronal' if 'llama' in n.lower() else 'la propia aplicación Ultron')}"
    return None
