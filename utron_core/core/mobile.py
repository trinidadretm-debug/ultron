"""Modo móvil: Ultron desde el celular a través de Tailscale (red privada; nada queda abierto a Internet).

`tailscale serve` publica https://<pc>.<tailnet>.ts.net:<puerto> SOLO para los dispositivos del señor y reenvía a
127.0.0.1:47800. Aun así, cada móvil debe VINCULARSE una vez con un PIN de 6 cifras que se muestra en ⚙ → MÓVIL;
queda recordado con una clave aleatoria larga (cookie HttpOnly) que se puede revocar. Desde fuera solo se sirve la
página móvil y su canal; registros, memoria, configuración y demás quedan bloqueados.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .. import config, settings

log = logging.getLogger("utron.mobile")

COOKIE = "ultron_dev"
PIN_TTL = 300                       # el PIN de vinculación vale 5 minutos y un solo uso
MAX_TRIES = 5                       # intentos de PIN fallidos antes de bloquear 10 minutos
_NO_WINDOW = 0x08000000
_lock = threading.RLock()
_pin: dict = {}                     # {"pin": "123456", "until": t}
_fails: list[float] = []
# cabeceras que añade el proxy de Tailscale: una petición con ellas viene del móvil, no del propio PC
REMOTE_HEADERS = ("tailscale-user-login", "tailscale-headers-info", "x-forwarded-for", "x-forwarded-host",
                  "x-forwarded-proto")


def _devices_file() -> Path:
    return config.DATA_DIR / "movil_dispositivos.json"


def _load_devices() -> list[dict]:
    try:
        return json.loads(_devices_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _save_devices(devs: list[dict]) -> None:
    _devices_file().write_text(json.dumps(devs, ensure_ascii=False, indent=1), encoding="utf-8")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def cfg() -> dict:
    return settings.section("movil")


def enabled() -> bool:
    return bool(cfg().get("enabled"))


# ───────────────────────── Tailscale ─────────────────────────
def tailscale_exe() -> str | None:
    for p in (shutil.which("tailscale"), r"C:\Program Files\Tailscale\tailscale.exe",
              r"C:\Program Files (x86)\Tailscale\tailscale.exe"):
        if p and Path(p).exists():
            return p
    return None


def _ts(*args: str, timeout: float = 20) -> tuple[int, str]:
    exe = tailscale_exe()
    if not exe:
        return 1, "Tailscale no está instalado"
    try:
        r = subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=_NO_WINDOW)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


_info_cache: dict = {}


def ts_info(max_age: float = 30) -> dict:
    """Nombre del PC en la red privada, si hay HTTPS y si Tailscale está conectado."""
    if _info_cache and time.time() - _info_cache.get("_t", 0) < max_age:
        return _info_cache
    code, out = _ts("status", "--json")
    info: dict = {"installed": bool(tailscale_exe()), "online": False, "dns": "", "https": False, "devices": []}
    if code == 0:
        try:
            j = json.loads(out)
            me = j.get("Self") or {}
            info["online"] = j.get("BackendState") == "Running"
            info["dns"] = (me.get("DNSName") or "").rstrip(".")
            info["https"] = info["dns"] in (j.get("CertDomains") or [])
            info["devices"] = [{"name": p.get("HostName"), "os": p.get("OS"), "online": p.get("Online")}
                               for p in (j.get("Peer") or {}).values()]
        except ValueError:
            pass
    info["_t"] = time.time()
    _info_cache.clear()
    _info_cache.update(info)
    return info


def url() -> str:
    i = ts_info()
    return f"https://{i['dns']}:{int(cfg().get('port') or 8443)}/m" if i.get("dns") else ""


def serve_on() -> tuple[bool, str]:
    """Publica Ultron en la red privada (solo los dispositivos del señor): https://<pc>.ts.net:<puerto> → 127.0.0.1."""
    port = int(cfg().get("port") or 8443)
    code, out = _ts("serve", "--bg", f"--https={port}", f"http://127.0.0.1:{config.PORT}", timeout=40)
    if code:
        if "not enabled" in out.lower() or "https" in out.lower() and "enable" in out.lower():
            return False, ("Active HTTPS en su red de Tailscale (login.tailscale.com → DNS → HTTPS Certificates) y "
                           "vuelva a intentarlo.")
        return False, f"Tailscale no pudo publicar Ultron: {out[-300:]}"
    _info_cache.clear()
    return True, url()


def serve_off() -> None:
    port = int(cfg().get("port") or 8443)
    _ts("serve", f"--https={port}", "off")


def set_enabled(on: bool) -> dict:
    if on:
        ok, msg = serve_on()
        if not ok:
            return {"ok": False, "error": msg}
        settings.update("movil", {"enabled": True})
        return {"ok": True, "url": msg}
    serve_off()
    settings.update("movil", {"enabled": False})
    return {"ok": True}


# ───────────────────────── vinculación ─────────────────────────
def new_pin() -> str:
    with _lock:
        _pin.update(pin=f"{secrets.randbelow(10**6):06d}", until=time.time() + PIN_TTL)
        return _pin["pin"]


def pin_state() -> dict:
    with _lock:
        if _pin and time.time() < _pin["until"]:
            return {"pin": _pin["pin"], "seconds": int(_pin["until"] - time.time())}
        return {}


def pair(pin: str, name: str, who: str = "") -> tuple[str | None, str]:
    """PIN correcto → clave del dispositivo (se guarda solo su huella). Devuelve (clave, mensaje)."""
    with _lock:
        now = time.time()
        _fails[:] = [t for t in _fails if now - t < 600]
        if len(_fails) >= MAX_TRIES:
            return None, "Demasiados intentos. Espere unos minutos y pida un PIN nuevo en el PC."
        good = _pin and now < _pin["until"] and secrets.compare_digest(str(pin).strip(), _pin["pin"])
        if not good:
            _fails.append(now)
            return None, "PIN incorrecto o caducado. Mire el PIN en ULTRON → ⚙ → MÓVIL."
        _pin.clear()                                   # un solo uso
        token = secrets.token_urlsafe(32)
        devs = _load_devices()
        devs.append({"id": secrets.token_hex(4), "name": (name or "Móvil").strip()[:40], "who": who[:80],
                     "hash": _hash(token), "created": int(now), "last": int(now)})
        _save_devices(devs)
        log.info("Móvil vinculado: %s (%s)", name, who)
        return token, "Vinculado"


def check(token: str | None) -> dict | None:
    """Dispositivo vinculado al que pertenece la clave (o None)."""
    if not token:
        return None
    h = _hash(token)
    with _lock:
        devs = _load_devices()
        for d in devs:
            if secrets.compare_digest(d.get("hash", ""), h):
                if time.time() - d.get("last", 0) > 3600:
                    d["last"] = int(time.time())
                    _save_devices(devs)
                return d
    return None


def devices() -> list[dict]:
    return [{k: d[k] for k in ("id", "name", "who", "created", "last") if k in d} for d in _load_devices()]


def revoke(dev_id: str) -> None:
    with _lock:
        _save_devices([d for d in _load_devices() if d.get("id") != dev_id])


def status() -> dict:
    i = ts_info()
    return {"enabled": enabled(), "port": int(cfg().get("port") or 8443), "url": url(), "tailscale": {
        k: i.get(k) for k in ("installed", "online", "dns", "https", "devices")}, "devices": devices(), **pin_state()}


# ───────────────────────── reglas de acceso ─────────────────────────
def is_remote(headers) -> bool:
    """La petición llega por el proxy de Tailscale (el móvil) y no desde el propio PC."""
    return any(h in headers for h in REMOTE_HEADERS)


PUBLIC_PATHS = {"/m", "/m/", "/m/pair", "/m/resume", "/logo.png", "/favicon.ico", "/m/manifest.json", "/m/sw.js",
                "/m/icon-192.png", "/m/icon-512.png"}
PAIRED_PATHS = {"/m/audio", "/m/tts", "/api/status"}


def remote_allowed(path: str, token: str | None) -> bool:
    """Desde el móvil: la página y la vinculación siempre; el resto solo con el dispositivo vinculado."""
    if not enabled():
        return False
    if path in PUBLIC_PATHS:
        return True
    return path in PAIRED_PATHS and check(token) is not None
