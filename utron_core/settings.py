"""Ajustes persistentes editables desde el HUD (data/settings.json)."""
from __future__ import annotations

import copy
import json
import threading
from typing import Any

from . import config

_PATH = config.DATA_DIR / "settings.json"
_lock = threading.Lock()

DEFAULTS: dict[str, Any] = {
    "ik_llama": {
        "server_path": "",        # llama-server.exe elegido; vacío = automático según el hardware
        "device": "auto",         # auto | gpu | cpu
        "cpu_fallback": True,     # si la carga en GPU falla, reintentar en CPU
        "models_dir": "",         # carpeta con los .gguf
        "model": "",              # último modelo cargado (ruta absoluta)
        "mmproj": "",             # proyector multimodal opcional (visión)
        "ctx_size": 16384,        # contexto base (se amplía solo si una orden larga lo necesita)
        "ctx_auto": True,         # ampliar el contexto automáticamente según la orden y la VRAM libre
        "kv_cache": "q8_0",       # f16 | q8_0 | q4_0 · q8_0 = mitad de VRAM por token, sin pérdida apreciable
        "gpu_layers": 99,
        "threads": 0,             # 0 = valor por defecto del servidor
        "flash_attn": "on",       # on | off | auto
        "jinja": True,
        "extra_args": "",
        "autoload": True,         # cargar el último modelo al iniciar ULTRON
    },
    "cloud": {
        "enabled": False,         # motor en la nube opcional (respaldo en AUTO, o forzado con «Cloud API»)
        "provider": "openrouter",
        "base_url": "",           # vacío = la del proveedor
        "model": "",
        "api_key": "",            # cifrada con DPAPI de Windows (core/secret.py)
        "max_output": 0,
        "context": 0,             # ventana de contexto del modelo elegido (la publica el proveedor)          # máximo de respuesta del modelo elegido (lo publica el proveedor al cargar modelos)
    },
    "general": {
        "work_dir": "",           # carpeta de trabajo local de Ultron (vacía = C:\\Users\\<usuario>\\Ultron)
        "allow_synced": False,
        "wake_on_start": True,
        "reasoning": "auto",      # auto (sin razonar en charla, razonando en tareas) | siempre | nunca    # escuchar «Ultron» siempre desde que se abre (aunque la voz continua esté apagada)    # escribir en OneDrive/Dropbox/Google Drive/MEGA (desactivado: avisa y pide otra ruta)
    },
    "voice": {
        "edge_voice": "es-MX-JorgeNeural",  # voz neuronal en español latino
        "effect": "ultron",       # ultron (IA robótica en capas) | robot (metálica ligera) | natural
        "intensity": 70,          # 0-100: fuerza del efecto
        "pitch": -14,             # Hz respecto a la voz base (más grave = negativo)
        "rate": -6,               # % de velocidad
        "speaker_id": True,       # reconocer quién habla (señor y personas por su nombre) e ignorar otras voces
        "speaker_threshold": 55,  # 0-100: parecido mínimo para reconocer una voz (más alto = más estricto)
        "join_talk": False,       # con voz continua: participar en conversaciones entre personas conocidas
    },
    "google": {
        "client_id": "",          # credencial del señor en Google Cloud (App de escritorio)
        "client_secret": "",      # cifrada con DPAPI
        "refresh": "",            # llave de acceso, cifrada con DPAPI; vacía = sin conectar
        "account": "",            # correo de la cuenta conectada, para enseñarlo en ⚙
    },
    "movil": {
        "enabled": False,         # modo móvil por Tailscale (solo los dispositivos del señor, vinculados con PIN)
        "port": 8443,             # puerto HTTPS en la red privada (https://<pc>.<red>.ts.net:8443/m)
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)          # nunca devolver (ni mutar) los valores por defecto
    for k, v in over.items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load() -> dict:
    with _lock:
        try:
            data = json.loads(_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return _merge(DEFAULTS, data)


def section(name: str) -> dict:
    return load()[name]


def update(name: str, values: dict) -> dict:
    data = load()
    allowed = DEFAULTS[name]
    for k, v in values.items():
        if k in allowed:
            # respeta el tipo del valor por defecto
            default = allowed[k]
            try:
                if isinstance(default, bool):
                    v = bool(v)
                elif isinstance(default, int):
                    v = int(v or 0)
                else:
                    v = str(v or "").strip()
            except (TypeError, ValueError):
                continue
            data[name][k] = v
    with _lock:
        _PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data[name]
