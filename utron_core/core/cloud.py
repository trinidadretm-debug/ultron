"""Motor en la nube opcional (⚙ → NUBE): guardar proveedor/clave/modelo, listar modelos del proveedor y probar."""
from __future__ import annotations

import time

import httpx

from .. import config, settings
from .secret import mask, protect, unprotect


_model_limits: dict[str, int] = {}      # id de modelo → máximo de respuesta (de la última lista cargada)
_model_ctx: dict[str, int] = {}         # id de modelo → ventana de contexto


def _max_output(m: dict) -> int:
    """Máximo de tokens de respuesta que publica el proveedor (OpenRouter, Groq, Gemini, etc.)."""
    for k in ("max_completion_tokens", "max_output_tokens", "output_token_limit", "max_tokens"):
        v = m.get(k)
        if isinstance(v, (int, float)) and v > 0:
            return int(v)
    tp = m.get("top_provider") or {}
    v = tp.get("max_completion_tokens") if isinstance(tp, dict) else None
    return int(v) if isinstance(v, (int, float)) and v > 0 else 0


def info() -> dict:
    c = dict(settings.section("cloud"))
    key = unprotect(c.pop("api_key", ""))
    prov = config.CLOUD_PROVIDERS.get(c.get("provider"), config.CLOUD_PROVIDERS["custom"])
    return {"settings": c, "key_set": bool(key), "key_mask": mask(key) if key else "",
            "default_url": prov["url"],
            "providers": [{"id": k, "name": v["name"], "url": v["url"]} for k, v in config.CLOUD_PROVIDERS.items()]}


def save(values: dict) -> dict:
    """Guarda la configuración. La clave solo se cambia si llega una nueva (o clear_key)."""
    upd = {k: values[k] for k in ("enabled", "provider", "base_url", "model") if k in values}
    if "model" in upd:
        same = upd["model"] == settings.section("cloud").get("model")
        upd["max_output"] = _model_limits[upd["model"]] if upd["model"] in _model_limits else \
            (settings.section("cloud").get("max_output", 0) if same else 0)
        upd["context"] = _model_ctx[upd["model"]] if upd["model"] in _model_ctx else \
            (settings.section("cloud").get("context", 0) if same else 0)
    if values.get("clear_key"):
        upd["api_key"] = ""
    elif (values.get("api_key") or "").strip():
        upd["api_key"] = protect(values["api_key"].strip())
    if "provider" in upd and upd["provider"] not in config.CLOUD_PROVIDERS:
        upd["provider"] = "custom"
    settings.update("cloud", upd)
    return info()


def _endpoint(values: dict) -> tuple[str, str, str, dict]:
    """(url, clave, proveedor, cabeceras) con lo que venga del formulario o lo guardado."""
    saved = settings.section("cloud")
    provider = values.get("provider") or saved.get("provider") or "custom"
    prov = config.CLOUD_PROVIDERS.get(provider, config.CLOUD_PROVIDERS["custom"])
    url = (values.get("base_url") or (saved.get("base_url") if provider == saved.get("provider") else "") or prov["url"]).rstrip("/")
    key = (values.get("api_key") or "").strip() or unprotect(saved.get("api_key", ""))
    headers = {"Authorization": f"Bearer {key}", **config.cloud_headers(provider, key)}
    return url, key, provider, headers


async def list_models(values: dict) -> dict:
    url, key, provider, headers = _endpoint(values)
    if not url:
        return {"error": "Indique la URL base del proveedor."}
    if not key:
        return {"error": "Ponga primero la clave de API."}
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(f"{url}/models", headers=headers)
    except httpx.HTTPError as e:
        return {"error": f"No se pudo conectar con {url}: {type(e).__name__}"}
    if r.status_code in (401, 403):
        return {"error": "Clave de API no válida o sin permisos (el proveedor la rechazó)."}
    if r.status_code >= 400:
        return {"error": f"El proveedor respondió {r.status_code}: {r.text[:200]}"}
    try:
        data = r.json()
    except ValueError:
        return {"error": "Respuesta inesperada del proveedor."}
    items = data.get("data") if isinstance(data, dict) else data
    models = []
    for m in items or []:
        mid = (m.get("id") or m.get("name") or "") if isinstance(m, dict) else str(m)
        mid = mid.removeprefix("models/")                   # Gemini devuelve «models/gemini-...»
        if mid:
            mx = _max_output(m) if isinstance(m, dict) else 0
            _model_limits[mid] = mx
            cx = (m.get("context_length") or m.get("context_window") or m.get("input_token_limit") or 0) if isinstance(m, dict) else 0
            _model_ctx[mid] = int(cx) if isinstance(cx, (int, float)) else 0
            models.append({"id": mid, "name": (m.get("name") or m.get("display_name") or mid) if isinstance(m, dict) else mid,
                           "ctx": (m.get("context_length") or m.get("context_window")) if isinstance(m, dict) else None,
                           "max_output": mx or None})
    models.sort(key=lambda m: m["id"].lower())
    return {"models": models, "count": len(models), "provider": provider}


async def test(values: dict) -> dict:
    url, key, provider, headers = _endpoint(values)
    model = values.get("model") or settings.section("cloud").get("model")
    if not (url and key and model):
        return {"error": "Faltan datos: proveedor, clave y modelo."}
    t = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=40) as c:
            r = await c.post(f"{url}/chat/completions", headers=headers, json={
                "model": model, "max_tokens": 12, "messages": [{"role": "user", "content": "Responde solo: OK"}]})
    except httpx.HTTPError as e:
        return {"error": f"No se pudo conectar: {type(e).__name__}"}
    if r.status_code >= 400:
        return {"error": f"{r.status_code}: {r.text[:240]}"}
    try:
        text = r.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return {"error": "Respuesta inesperada del proveedor."}
    return {"ok": True, "reply": (text or "").strip()[:60], "seconds": round(time.monotonic() - t, 1), "model": model}
