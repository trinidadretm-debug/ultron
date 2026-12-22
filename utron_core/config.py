"""Configuración central de ULTRON. Todo se puede sobrescribir con variables de entorno o un archivo .env."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Empaquetado con PyInstaller (instalador) o ejecutado desde el código fuente
FROZEN = bool(getattr(sys, "frozen", False))
ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = ROOT.parent
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else PROJECT_ROOT      # carpeta de instalación
RES_DIR = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))                            # recursos empaquetados
_default_data = Path(os.getenv("LOCALAPPDATA", Path.home())) / "Ultron" if FROZEN else PROJECT_ROOT / "data"
DATA_DIR = Path(os.getenv("UTRON_DATA_DIR", _default_data))
DATA_DIR.mkdir(parents=True, exist_ok=True)
LLAMA_DIR = APP_DIR / "motor" / "llama"                                           # motor principal: llama.cpp oficial (cuda/)
ENGINE_DIR = APP_DIR / "motor" / "ik_llama"                                       # motor de respaldo: ik_llama.cpp (cuda/, cpu/)


def _load_dotenv() -> None:
    """Carga un .env sencillo (CLAVE=valor) sin dependencias externas."""
    for env_file in (DATA_DIR / ".env", APP_DIR / ".env", PROJECT_ROOT / ".env", ROOT / ".env"):
        if not env_file.exists():
            continue
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()


@dataclass
class Engine:
    key: str
    name: str
    base_url: str
    model: str = ""            # vacío = el primero que devuelva /models
    api_key: str = "not-needed"
    local: bool = True
    extra_headers: dict = field(default_factory=dict)
    max_output: int = 0        # nube: máximo de tokens de respuesta del modelo (0 = el que aplique el proveedor)
    ctx: int = 0               # nube: ventana de contexto del modelo (0 = desconocida → 128K)


# Proveedores en la nube con API compatible OpenAI (la clave la pone el señor en ⚙ → NUBE)
CLOUD_PROVIDERS: dict[str, dict] = {
    "openrouter": {"name": "OpenRouter (cientos de modelos)", "url": "https://openrouter.ai/api/v1"},
    "freellmapi": {"name": "FreeLLMAPI (gateway local de modelos gratuitos)", "url": "http://127.0.0.1:31415/v1"},
    "openai": {"name": "OpenAI", "url": "https://api.openai.com/v1"},
    "anthropic": {"name": "Anthropic Claude", "url": "https://api.anthropic.com/v1"},
    "gemini": {"name": "Google Gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai"},
    "groq": {"name": "Groq", "url": "https://api.groq.com/openai/v1"},
    "deepseek": {"name": "DeepSeek", "url": "https://api.deepseek.com/v1"},
    "mistral": {"name": "Mistral AI", "url": "https://api.mistral.ai/v1"},
    "xai": {"name": "xAI Grok", "url": "https://api.x.ai/v1"},
    "custom": {"name": "Personalizado (compatible OpenAI)", "url": ""},
}


def cloud_headers(provider: str, key: str) -> dict:
    """Cabeceras extra por proveedor (Anthropic usa x-api-key; OpenRouter pide identificar la app)."""
    if provider == "anthropic":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if provider == "openrouter":
        return {"HTTP-Referer": "http://localhost", "X-Title": "ULTRON"}
    return {}


def _settings_cloud() -> Engine | None:
    try:
        from . import settings
        from .core.secret import unprotect
        c = settings.section("cloud")
    except Exception:
        return None
    key = unprotect(c.get("api_key", ""))
    if not c.get("enabled") or not key:
        return None
    prov = CLOUD_PROVIDERS.get(c.get("provider"), CLOUD_PROVIDERS["custom"])
    url = (c.get("base_url") or prov["url"]).rstrip("/")
    if not url:
        return None
    return Engine("cloud", f"Cloud · {prov['name'].split(' (')[0]}", url, c.get("model", ""), key, local=False,
                  extra_headers=cloud_headers(c.get("provider", ""), key), max_output=int(c.get("max_output") or 0),
                  ctx=int(c.get("context") or 0))


def _cloud_engine() -> Engine | None:
    """Motor en la nube: el configurado en ⚙ → NUBE; si no, el primero con clave en variables de entorno."""
    configured = _settings_cloud()
    if configured:
        return configured
    providers = [
        ("OPENROUTER_API_KEY", "OpenRouter", "https://openrouter.ai/api/v1", os.getenv("OPENROUTER_MODEL", "anthropic/claude-sonnet-5.5")),
        ("ANTHROPIC_API_KEY", "Anthropic Claude", "https://api.anthropic.com/v1", os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")),
        ("OPENAI_API_KEY", "OpenAI", "https://api.openai.com/v1", os.getenv("OPENAI_MODEL", "gpt-4.1")),
        ("GEMINI_API_KEY", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", os.getenv("GEMINI_MODEL", "gemini-2.5-pro")),
    ]
    for env, name, url, model in providers:
        key = os.getenv(env)
        if key:
            return Engine("cloud", f"Cloud · {name}", url, model, key, local=False)
    return None


def engine_cascade() -> list[Engine]:
    engines = [
        Engine("ik_llama", "llama.cpp", os.getenv("IK_LLAMA_URL", "http://127.0.0.1:8080/v1"), os.getenv("IK_LLAMA_MODEL", "")),
        Engine("lmstudio", "LM Studio", os.getenv("LMSTUDIO_URL", "http://127.0.0.1:1234/v1"), os.getenv("LMSTUDIO_MODEL", "")),
        Engine("ollama", "Ollama", os.getenv("OLLAMA_URL", "http://127.0.0.1:11434/v1"), os.getenv("OLLAMA_MODEL", "llama3.2")),
    ]
    cloud = _cloud_engine()
    if cloud:
        engines.append(cloud)
    return engines


HOST = os.getenv("UTRON_HOST", "127.0.0.1")
PORT = int(os.getenv("UTRON_PORT", "47800"))
HUD_FILE = RES_DIR / "utron_hud.html"
MOBILE_FILE = RES_DIR / "utron_movil.html"
MEMORY_DB = DATA_DIR / "utron_memory.sqlite3"
SCREENSHOT_DIR = DATA_DIR / "screenshots"
WORKSPACE = Path(os.getenv("UTRON_WORKSPACE", Path.home()))

# Voz
WAKE_WORD = os.getenv("UTRON_WAKE_WORD", "ultron")
WHISPER_MODEL = os.getenv("UTRON_WHISPER_MODEL", "small")
WHISPER_DEVICE = os.getenv("UTRON_WHISPER_DEVICE", "auto")   # auto | cuda | cpu
TTS_ENGINE = os.getenv("UTRON_TTS", "edge")                  # edge | piper | none
EDGE_VOICE = os.getenv("UTRON_EDGE_VOICE", "es-MX-JorgeNeural")
PIPER_MODEL = os.getenv("UTRON_PIPER_MODEL", "")

# Agente
MAX_TOOL_ROUNDS = int(os.getenv("UTRON_MAX_TOOL_ROUNDS", "50"))
CONFIRM_TIMEOUT = int(os.getenv("UTRON_CONFIRM_TIMEOUT", "120"))
COMMAND_TIMEOUT = int(os.getenv("UTRON_COMMAND_TIMEOUT", "180"))   # por defecto 3 min (un script colgado no bloquea a Ultron)
COMMAND_TIMEOUT_MAX = 1800                                           # el modelo puede pedir más para instalaciones/compilaciones
