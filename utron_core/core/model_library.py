"""Biblioteca de modelos: busca modelos GGUF en Hugging Face y los descarga en la carpeta de modelos de ik_llama.cpp.

Solo consulta la API pública (sin cuenta ni datos del usuario). La descarga la pide el señor desde ⚙ → BIBLIOTECA:
se guarda como .part, se puede reanudar si se corta y cancelar, y al terminar aparece en la lista de modelos.
"""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
from pathlib import Path
from urllib.parse import quote

import httpx

from .. import config, settings
from .events import hub
from .hardware import detect as detect_hw

log = logging.getLogger("utron.library")

HF = "https://huggingface.co"
UA = {"User-Agent": "Ultron-model-library/1.0"}
QUICK = ["Qwen", "Llama", "Gemma", "Mistral", "DeepSeek", "Phi", "GLM", "Coder"]
_SPLIT_RX = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.I)
_QUANT_RX = re.compile(r"(IQ\d_[A-Z]+|Q\d_K_[A-Z]+|Q\d_K|Q\d_\d|Q\d_[A-Z]+|BF16|F16|F32|MXFP4)", re.I)
_REPO_RX = re.compile(r"^[\w.-]+/[\w.-]+$")
_downloads: dict[str, dict] = {}      # id → estado (para el HUD y para cancelar)


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit in ("GB", "TB") else f"{n:.0f} {unit}"
        n /= 1024
    return str(n)


def models_dir() -> Path:
    """Carpeta de modelos configurada; si no hay, una dentro de los datos de Ultron (y se guarda en la configuración)."""
    c = settings.section("ik_llama") or {}
    d = (c.get("models_dir") or "").strip()
    if d:
        return Path(d)
    p = config.DATA_DIR / "modelos"
    p.mkdir(parents=True, exist_ok=True)
    settings.update("ik_llama", {"models_dir": str(p)})
    return p


def fit_label(size: int, hw: dict | None = None) -> tuple[str, str]:
    """('gpu'|'mixto'|'cpu'|'grande', texto) según la VRAM y la RAM de este equipo."""
    hw = hw if hw is not None else detect_hw()
    g = hw.get("primary") or {}
    vram = g.get("vram_gb", 0) if g.get("vendor") in ("nvidia", "amd", "intel") else 0
    ram = hw.get("ram_gb", 0) or 0
    gb = size / 1024**3
    if vram and gb <= vram * 0.82:
        return "gpu", "cabe entero en la GPU"
    if vram and gb <= vram * 0.82 + ram * 0.55:
        return "mixto", "GPU + RAM (más lento)"
    if not vram and gb <= ram * 0.55:
        return "cpu", "solo CPU (lento)"
    return "grande", "demasiado grande para este equipo"


SOURCES = {
    "hf": {"label": "Hugging Face (todos)", "params": {}},
    "lmstudio": {"label": "LM Studio (lmstudio-community)", "params": {"author": "lmstudio-community"}},
    "hermes": {"label": "Hermes (Nous Research y versiones GGUF)", "params": {}, "must": "hermes"},
    "unsloth": {"label": "Unsloth", "params": {"author": "unsloth"}},
    "bartowski": {"label": "bartowski", "params": {"author": "bartowski"}},
}
_MOE_ARCH = re.compile(r"moe|mixtral|deepseek2|deepseek3|gpt-?oss|llama4|dbrx|arctic|jamba|qwen\d+next|qwen4exp|"
                       r"bailing|ernie4_5_moe|hunyuan|grok|minimax|glm4_?5|kimi", re.I)
_MOE_NAME = re.compile(r"(?<![a-z])A\d+(\.\d+)?B(?![a-z])|\d+x\d+(\.\d+)?B|MoE|gpt-oss|Mixtral|Next(?![a-z])", re.I)
_VISION_TAGS = ("image-text-to-text", "multimodal", "vision", "visual-question-answering", "image-to-text")
_TOOLS_TAGS = ("function-calling", "tool-use", "tool_use", "tools", "agent")


def capabilities(m: dict) -> dict:
    """Visión, herramientas y MoE a partir de los metadatos del repositorio (plantilla de chat GGUF, arquitectura, etiquetas)."""
    tags = [t.lower() for t in (m.get("tags") or [])]
    g = m.get("gguf") or {}
    rid = m.get("id") or m.get("modelId") or ""
    tpl = (g.get("chat_template") or "").lower()
    arch = (g.get("architecture") or "").lower()
    vision = m.get("pipeline_tag") in _VISION_TAGS or any(t in tags for t in _VISION_TAGS) or \
        bool(re.search(r"\bvl\b|-vl-|vision|llava|pixtral|gemma-?3(?!n)|gemma-?4|qwen\d*(\.\d+)?-?omni", rid, re.I))
    tools = bool(re.search(r"\btools?\b|tool_call|<tool_call>|function", tpl)) or any(t in tags for t in _TOOLS_TAGS) \
        or "hermes" in rid.lower()
    moe = bool(_MOE_ARCH.search(arch)) or bool(_MOE_NAME.search(rid))
    params = g.get("total") or 0
    return {"vision": vision, "tools": tools, "moe": moe, "arch": arch,
            "params": (f"{params / 1e9:.1f}B" if params >= 1e9 else f"{params / 1e6:.0f}M") if params else "",
            "ctx": g.get("context_length") or 0}


async def search(query: str = "", source: str = "hf", limit: int = 40) -> list[dict]:
    src = SOURCES.get(source) or SOURCES["hf"]
    q = query.strip()[:80]
    params = [("filter", "gguf"), ("sort", "downloads"), ("direction", "-1"), ("limit", str(limit * (3 if src.get("must") and q else 1))),
              ("expand[]", "gguf"), ("expand[]", "tags"), ("expand[]", "pipeline_tag"), ("expand[]", "downloads"),
              ("expand[]", "likes"), ("expand[]", "lastModified")]
    params += list(src["params"].items())
    if q or src.get("must"):
        params.append(("search", q or src["must"]))
    async with httpx.AsyncClient(timeout=25, headers=UA, follow_redirects=True) as cli:
        r = await cli.get(f"{HF}/api/models", params=params)
        r.raise_for_status()
        data = r.json()
    out = []
    for m in data:
        rid = m.get("id") or m.get("modelId") or ""
        if not _REPO_RX.match(rid) or m.get("private"):
            continue
        if src.get("must") and src["must"] not in rid.lower():
            continue
        g = m.get("gguf") or {}
        if re.search(r"lora|adapter", rid, re.I) or (g.get("total") and g["total"] < 3e8):
            continue                                # adaptadores LoRA: no funcionan como modelo suelto
        out.append({"repo": rid, "downloads": m.get("downloads", 0), "likes": m.get("likes", 0),
                    "updated": (m.get("lastModified") or m.get("createdAt") or "")[:10], **capabilities(m)})
    return out[:limit]


def group_files(tree: list[dict]) -> dict:
    """Agrupa los .gguf del repositorio: modelos (las partes divididas cuentan como uno) y proyectores de visión."""
    models: dict[str, dict] = {}
    mmproj = []
    for f in tree:
        path = f.get("path", "")
        if f.get("type") != "file" or not path.lower().endswith(".gguf"):
            continue
        size = (f.get("lfs") or {}).get("size") or f.get("size") or 0
        name = path.split("/")[-1]
        if "mmproj" in name.lower():
            mmproj.append({"path": path, "name": name, "size": size, "size_h": _human(size)})
            continue
        m = _SPLIT_RX.search(name)
        key = (path[: path.rfind("/") + 1] if "/" in path else "") + (name[: m.start()] if m else name[:-5])
        e = models.setdefault(key, {"key": key, "name": key.split("/")[-1], "files": [], "size": 0})
        e["files"].append(path)
        e["size"] += size
        e["parts"] = int(m.group(2)) if m else 1
    hw = detect_hw()
    out = []
    for e in models.values():
        e["files"].sort()
        q = _QUANT_RX.search(e["name"])
        e["quant"] = q.group(1).upper() if q else ""
        e["size_h"] = _human(e["size"])
        e["fit"], e["fit_txt"] = fit_label(e["size"], hw)
        e["complete"] = len(e["files"]) == e["parts"]
        out.append(e)
    out.sort(key=lambda e: e["size"])
    mmproj.sort(key=lambda x: (0 if re.search(r"f16|bf16", x["name"], re.I) else 1, x["size"]))
    return {"models": out, "mmproj": mmproj}


async def files(repo: str) -> dict:
    if not _REPO_RX.match(repo or ""):
        raise ValueError("Repositorio no válido")
    async with httpx.AsyncClient(timeout=30, headers=UA, follow_redirects=True) as cli:
        r = await cli.get(f"{HF}/api/models/{repo}/tree/main", params={"recursive": "true"})
        if r.status_code in (401, 403):
            raise PermissionError("Este modelo exige aceptar su licencia en huggingface.co con una cuenta")
        r.raise_for_status()
        tree = r.json()
        info = {}
        try:
            ri = await cli.get(f"{HF}/api/models/{repo}", params=[("expand[]", "gguf"), ("expand[]", "tags"),
                                                                  ("expand[]", "pipeline_tag")])
            if ri.status_code == 200:
                info = ri.json()
        except httpx.HTTPError:
            pass
    grouped = group_files(tree)
    caps = capabilities({**info, "id": repo})
    if grouped["mmproj"]:
        caps["vision"] = True                      # trae proyector de visión
    return {"repo": repo, **caps, **grouped}


def _target(repo: str, path: str) -> Path:
    folder = models_dir() / repo.replace("/", "__")
    return folder / Path(path).name


def local_state(repo: str, paths: list[str]) -> str:
    """'' (no está), 'parcial' o 'descargado'."""
    t = [_target(repo, p) for p in paths]
    if all(x.exists() for x in t):
        return "descargado"
    if any(x.exists() or x.with_name(x.name + ".part").exists() for x in t):
        return "parcial"
    return ""


async def _publish():
    await hub.emit("lib_downloads", items=[{k: v for k, v in d.items() if not k.startswith("_")}
                                           for d in _downloads.values()])


async def _fetch(cli: httpx.AsyncClient, url: str, dest: Path, d: dict, done_before: int) -> None:
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    async with cli.stream("GET", url, headers=headers) as r:
        if r.status_code in (401, 403):
            raise PermissionError("Este modelo exige aceptar su licencia en huggingface.co con una cuenta")
        if r.status_code == 416:            # ya estaba completo
            part.rename(dest)
            return
        r.raise_for_status()
        if have and r.status_code != 206:   # el servidor no reanuda: empezar de cero
            have = 0
        mode = "ab" if have else "wb"
        last = 0.0
        with open(part, mode) as fh:
            async for chunk in r.aiter_bytes(1024 * 1024):
                if d.get("_cancel"):
                    raise asyncio.CancelledError
                fh.write(chunk)
                have += len(chunk)
                d["done"] = done_before + have
                now = time.monotonic()
                if now - last > 0.7:
                    last = now
                    el = max(now - d["_t0"], 0.1)
                    speed = (d["done"] - d["_start_bytes"]) / el
                    d["speed"] = _human(speed) + "/s"
                    d["pct"] = round(100 * d["done"] / max(d["total"], 1), 1)
                    d["eta"] = int((d["total"] - d["done"]) / speed) if speed > 0 else None
                    await _publish()
    part.replace(dest)


async def download(repo: str, paths: list[str], sizes: list[int] | None = None, on_done=None) -> None:
    if not _REPO_RX.match(repo or "") or not paths:
        await hub.emit("lib_error", text="Descarga no válida")
        return
    did = f"{repo}:{paths[0]}"
    if did in _downloads and _downloads[did]["status"] == "descargando":
        return
    total = sum(sizes or []) or 0
    dest0 = _target(repo, paths[0])
    dest0.parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(dest0.parent).free
    already = sum((_target(repo, p).with_name(_target(repo, p).name + ".part").stat().st_size
                   if _target(repo, p).with_name(_target(repo, p).name + ".part").exists() else
                   (_target(repo, p).stat().st_size if _target(repo, p).exists() else 0)) for p in paths)
    if total and total - already > free - 2 * 1024**3:
        await hub.emit("lib_error", text=f"No hay espacio: hacen falta {_human(total - already)} y quedan "
                                         f"{_human(free)} libres en {dest0.anchor}")
        return
    d = {"id": did, "repo": repo, "name": Path(paths[0]).name if len(paths) == 1 else
         _SPLIT_RX.sub(".gguf", Path(paths[0]).name) + f" ({len(paths)} partes)",
         "total": total, "done": already, "pct": round(100 * already / total, 1) if total else 0,
         "status": "descargando", "speed": "", "eta": None, "folder": str(dest0.parent),
         "files": paths, "sizes": list(sizes or []), "_t0": time.monotonic(), "_start_bytes": already, "_files": [_target(repo, p) for p in paths]}
    _downloads[did] = d
    await _publish()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=120), headers=UA, follow_redirects=True) as cli:
            done_before = 0
            for i, p in enumerate(paths):
                dest = _target(repo, p)
                if not dest.exists():
                    url = f"{HF}/{repo}/resolve/main/{quote(p)}?download=true"
                    await _fetch(cli, url, dest, d, done_before)
                done_before += dest.stat().st_size if dest.exists() else (sizes[i] if sizes else 0)
        d.update(status="listo", pct=100, done=d["total"] or d["done"], speed="", eta=None)
        log.info("Modelo descargado: %s → %s", d["name"], d["folder"])
        await hub.emit("action", text=f"Modelo descargado: {d['name']}")
        if on_done:
            await on_done()
    except asyncio.CancelledError:
        d.update(status="cancelado", speed="", eta=None)
    except PermissionError as e:
        d.update(status="error", error=str(e))
    except Exception as e:      # red cortada, disco lleno…: queda el .part para reanudar
        log.warning("Descarga fallida %s: %s", did, e)
        d.update(status="error", error=f"{type(e).__name__}: {str(e)[:160]} (pulse DESCARGAR para reanudar)")
    await _publish()


def cancel(did: str) -> bool:
    d = _downloads.get(did)
    if d and d["status"] == "descargando":
        d["_cancel"] = True
        return True
    return False


def discard(did: str) -> None:
    """Quita de la lista una descarga cancelada o fallida y borra su .part."""
    d = _downloads.pop(did, None)
    if not d or d["status"] == "descargando":
        if d:
            _downloads[did] = d
        return
    for f in d.get("_files", []):
        part = f.with_name(f.name + ".part")
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
