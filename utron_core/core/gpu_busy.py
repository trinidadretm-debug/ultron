"""Aviso cuando OTRO programa ocupa la tarjeta gráfica mientras Ultron espera a su modelo local.

Generar vídeo o jugar a la vez que responde un modelo local deja a los dos casi parados: el motor puede pasar minutos sin
enviar nada. Solo se mira si la respuesta tarda (nvidia-smi, 0,2 s por consulta) y se avisa una vez por programa.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import PureWindowsPath

log = logging.getLogger("utron.gpu")

FIRST_WAIT_S = 8.0       # una respuesta normal ya ha empezado
EVERY_S = 3.0
HITS = 3                 # veces seguidas: un pico suelto (abrir una web, un vídeo) no cuenta
MIN_LOAD = 35            # % de la gráfica
REPEAT_S = 900.0         # no repetir el aviso del mismo programa en ese tiempo

_ENGINES = ("ollama", "llama-server", "lm studio", "lms")      # pueden ser el propio motor que está respondiendo
_RUNTIMES = {"python", "pythonw", "node", "java", "javaw", "electron", "dotnet"}
_GENERIC = {"users", "usuarios", "program files", "program files (x86)", "windows", "programdata", "archivos de programa"}
_told: dict[str, float] = {}


def parse_pmon(text: str) -> list[tuple[int, int, str]]:
    """[(pid, % de gráfica, nombre)] de la salida de `nvidia-smi pmon -c 1 -s u`, de más a menos uso."""
    out = []
    for line in text.splitlines():
        p = line.split(None, 9)
        if len(p) < 4 or not p[0].isdigit() or not p[1].isdigit() or not p[3].isdigit():
            continue                                  # cabecera, o «-» (sin uso)
        out.append((int(p[1]), int(p[3]), p[-1].strip()))
    return sorted(out, key=lambda x: -x[1])


def friendly(name: str, exe: str = "", script: str = "") -> str:
    """Nombre que el señor reconoce: «VideoForja Local» en vez de «python.exe»."""
    stem = re.sub(r"\.exe$", "", PureWindowsPath(exe).name or name, flags=re.I).rstrip(".")
    if stem.lower() not in _RUNTIMES:
        return stem
    for path in (script, exe):
        parts = PureWindowsPath(path).parts
        if len(parts) > 2 and parts[1].lower() not in _GENERIC:       # J:\\VideoForja Local\\motor\\…
            return parts[1]
    folder = PureWindowsPath(script).parent.name
    return folder or f"un programa de {stem}"


def rival(own: set[int]) -> tuple[int, str] | None:
    """(pid, nombre) del programa ajeno que más usa la gráfica ahora mismo, o None."""
    try:
        text = subprocess.run(["nvidia-smi", "pmon", "-c", "1", "-s", "u"], capture_output=True, text=True, timeout=6,
                              errors="replace", creationflags=0x08000000 if sys.platform == "win32" else 0).stdout
    except (OSError, subprocess.SubprocessError):
        return None                                   # sin NVIDIA: no se sabe
    for pid, load, name in parse_pmon(text):
        if load < MIN_LOAD:
            break
        if pid in own or name.lower().startswith(_ENGINES):
            continue
        exe = script = ""
        try:
            import psutil
            p = psutil.Process(pid)
            exe = p.exe()
            script = next((a for a in p.cmdline()[1:] if re.search(r"\.(py|js|jar|mjs)$", a, re.I)), "")
            if "webview2" in exe.lower():             # la ventana de otra aplicación: se nombra la aplicación
                exe = next((x.exe() for x in p.parents() if "webview2" not in x.name().lower()), exe)
        except Exception:                             # de otro usuario, o ya cerrado
            pass
        return pid, friendly(name, exe, script)
    return None


async def _notify(name: str) -> None:
    from ..tools import voice
    from .events import hub
    text = f"{name} está usando la tarjeta gráfica a la vez que yo: responderé lento hasta que termine"
    log.warning("Gráfica ocupada por otro programa: %s", name)
    await hub.action(text)
    if voice.backend_tts_enabled() and not voice.speaker.buf and voice.speaker.pending == 0:   # sin pisar lo que ya dice
        voice.speaker.feed(f"Señor, {text}.")
        voice.speaker.flush()


async def watch(own: set[int]) -> None:
    """Vigila mientras el motor responde; se cancela al terminar la respuesta."""
    try:
        await asyncio.sleep(FIRST_WAIT_S)
        last, hits = 0, 0
        while True:
            r = await asyncio.to_thread(rival, own)
            hits = hits + 1 if r and r[0] == last else int(bool(r))
            last = r[0] if r else 0
            if r and hits >= HITS:
                if time.monotonic() - _told.get(r[1], -REPEAT_S) >= REPEAT_S:
                    _told[r[1]] = time.monotonic()
                    await _notify(r[1])
                return
            await asyncio.sleep(EVERY_S)
    except asyncio.CancelledError:
        raise
    except Exception as ex:                           # el aviso nunca estropea una respuesta
        log.debug("No se pudo mirar la gráfica: %s", ex)


def own_pids() -> set[int]:
    from .llm_server import manager
    pids = {os.getpid()}
    if manager.proc:
        pids.add(manager.proc.pid)
    try:                                              # la ventana de Ultron la dibuja WebView2 en procesos hijos
        import psutil
        pids.update(c.pid for c in psutil.Process().children(recursive=True))
    except Exception:
        pass
    return pids
