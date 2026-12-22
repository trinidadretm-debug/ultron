"""Detección de hardware para cualquier GPU (NVIDIA, AMD, Intel) o solo CPU, y VRAM genérica en Windows."""
from __future__ import annotations

import functools
import json
import logging
import os
import platform
import re
import subprocess
import sys
import threading
import time

import psutil

log = logging.getLogger("utron.hw")
_NOWIN = 0x08000000 if sys.platform == "win32" else 0


def _ps(script: str, timeout: int = 15) -> str:
    try:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=_NOWIN).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _vendor(name: str) -> str:
    n = name.lower()
    if "nvidia" in n or "geforce" in n or "quadro" in n or "rtx" in n:
        return "nvidia"
    if "amd" in n or "radeon" in n:
        return "amd"
    if "intel" in n or " arc" in n:
        return "intel"
    return "other"


@functools.lru_cache(maxsize=1)
def detect() -> dict:
    """GPUs (con VRAM real desde el registro, sin el tope de 4 GB de WMI) y CPU."""
    gpus: list[dict] = []
    if sys.platform == "win32":
        script = r"""
$regs = Get-ItemProperty 'HKLM:\SYSTEM\ControlSet001\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*' -ErrorAction SilentlyContinue
Get-CimInstance Win32_VideoController | ForEach-Object {
  $n = $_.Name; $r = $regs | Where-Object { $_.DriverDesc -eq $n } | Select-Object -First 1
  $mem = if ($r.'HardwareInformation.qwMemorySize') { [int64]$r.'HardwareInformation.qwMemorySize' } else { [int64]$_.AdapterRAM }
  [pscustomobject]@{ name = $n; vram = $mem; driver = $_.DriverVersion }
} | ConvertTo-Json -Compress"""
        try:
            raw = json.loads(_ps(script) or "[]")
            for g in raw if isinstance(raw, list) else [raw]:
                name = (g.get("name") or "").strip()
                if not name or re.search(r"basic display|remote|virtual|parsec|meta", name, re.I):
                    continue
                gpus.append({"name": name, "vendor": _vendor(name), "vram_gb": round((g.get("vram") or 0) / 1024**3, 1),
                             "driver": g.get("driver") or ""})
        except ValueError:
            pass
    # Integradas al final: se prefiere la dedicada
    gpus.sort(key=lambda g: (g["vendor"] == "intel" and "arc" not in g["name"].lower(), -g["vram_gb"]))

    cpu_name = platform.processor()
    if sys.platform == "win32":
        cpu_name = _ps("(Get-CimInstance Win32_Processor | Select-Object -First 1).Name").strip() or cpu_name
    return {
        "gpus": gpus,
        "primary": gpus[0] if gpus else None,
        "cpu": {"name": cpu_name, "cores": psutil.cpu_count(logical=False) or 1, "threads": psutil.cpu_count() or 1},
        "ram_gb": round(psutil.virtual_memory().total / 1024**3, 1),
    }


def recommended_backend() -> str:
    """cuda (NVIDIA) · vulkan (AMD / Intel / otras) · cpu (sin GPU dedicada útil)."""
    g = detect()["primary"]
    if not g:
        return "cpu"
    if g["vendor"] == "nvidia":
        return "cuda"
    if g["vram_gb"] >= 2 or g["vendor"] in ("amd", "intel"):
        return "vulkan"
    return "cpu"


# ------------------------------------------------------------------ formato regional de Windows
def regional_format() -> dict:
    """Formato de hora/fecha configurado por el usuario en Windows (Configuración → Hora e idioma)."""
    fmt = {"time": "HH:mm:ss", "short_time": "HH:mm", "am": "a. m.", "pm": "p. m.", "date": "dd/MM/yyyy", "locale": ""}
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International") as k:
                for key, name in (("time", "sTimeFormat"), ("short_time", "sShortTime"), ("am", "s1159"),
                                  ("pm", "s2359"), ("date", "sShortDate"), ("locale", "LocaleName")):
                    try:
                        fmt[key] = winreg.QueryValueEx(k, name)[0]
                    except OSError:
                        pass
        except OSError:
            pass
    return fmt


def format_time(dt=None, short: bool = False) -> str:
    """Hora con el formato de Windows (p. ej. «12:50:04 a. m.» o «00:50:04»)."""
    import datetime
    dt = dt or datetime.datetime.now()
    f = regional_format()
    pattern = f["short_time"] if short else f["time"]
    out, i = [], 0
    while i < len(pattern):
        j = i
        while j < len(pattern) and pattern[j] == pattern[i]:
            j += 1
        tok = pattern[i:j]
        c = tok[0]
        if c == "H":
            out.append(f"{dt.hour:0{len(tok)}d}" if len(tok) > 1 else str(dt.hour))
        elif c == "h":
            h = dt.hour % 12 or 12
            out.append(f"{h:02d}" if len(tok) > 1 else str(h))
        elif c == "m":
            out.append(f"{dt.minute:0{len(tok)}d}" if len(tok) > 1 else str(dt.minute))
        elif c == "s":
            out.append(f"{dt.second:0{len(tok)}d}" if len(tok) > 1 else str(dt.second))
        elif c == "t":
            sym = f["am"] if dt.hour < 12 else f["pm"]
            out.append(sym if len(tok) > 1 else sym[:1])
        else:
            out.append(tok)
        i = j
    return "".join(out)


# ------------------------------------------------------------------ VRAM genérica
class _VramSampler:
    """Uso de VRAM dedicada vía contadores de Windows (sirve para NVIDIA, AMD e Intel)."""

    def __init__(self) -> None:
        self.value: float | None = None
        self.name: str | None = None
        self._started = False

    def start(self) -> None:
        if self._started or sys.platform != "win32":
            return
        self._started = True
        threading.Thread(target=self._loop, daemon=True, name="vram-sampler").start()

    def _loop(self) -> None:
        info = detect()
        g = info["primary"]
        if not g or not g["vram_gb"]:
            return
        self.name = re.sub(r"(NVIDIA|GeForce|AMD|Radeon\(TM\)|Intel\(R\)|Graphics)\s*", "", g["name"]).strip() or g["name"]
        total = g["vram_gb"] * 1024**3
        script = r"(Get-Counter '\GPU Adapter Memory(*)\Dedicated Usage' -ErrorAction SilentlyContinue).CounterSamples | Measure-Object CookedValue -Maximum | ForEach-Object Maximum"
        while True:
            out = _ps(script, timeout=10).strip().replace(",", ".")
            try:
                self.value = min(100.0, float(out) / total * 100)
            except ValueError:
                pass
            time.sleep(3)


vram_sampler = _VramSampler()
