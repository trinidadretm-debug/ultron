"""Gestor integrado del motor local: llama.cpp oficial (principal) e ik_llama.cpp (respaldo automático).

ULTRON arranca y detiene `llama-server.exe` con el modelo elegido en el HUD:
  * escanea la carpeta de modelos (.gguf, incluidos los divididos -00001-of-0000N),
  * lanza el servidor con los parámetros guardados (ctx, -ngl, flash-attn, --jinja...),
  * añade las DLL de CUDA al PATH del proceso,
  * espera a /health y avisa al enrutador neuronal cuando el modelo está listo,
  * ata el proceso a un Job Object de Windows: si ULTRON muere, el servidor también.
"""
from __future__ import annotations

import asyncio
import atexit
import glob
import logging
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .. import config, settings
from .events import hub
from .hardware import detect as detect_hw, recommended_backend

log = logging.getLogger("utron.ik_llama")

_URL = urlparse(os.getenv("IK_LLAMA_URL", "http://127.0.0.1:8080/v1"))
HOST, PORT = _URL.hostname or "127.0.0.1", _URL.port or 8080
LOAD_TIMEOUT = int(os.getenv("UTRON_LOAD_TIMEOUT", "900"))

_SPLIT_RX = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.I)
_QUANT_RX = re.compile(r"(IQ\d_[A-Z0-9]+|Q\d_[A-Z0-9_]+|Q\d_\d|BF16|F16|F32|TQ\d_\d|\d+(?:\.\d+)?bpw)", re.I)


# ================================================================== utilidades
_BACKENDS = ("cuda", "vulkan", "sycl", "hip", "rocm", "metal", "cpu")


def _classify(path: str) -> str:
    low = path.lower().replace("\\", "/")
    for b in _BACKENDS:
        if re.search(rf"(^|[/_\-.]){b}([/_\-.]|$)", low):
            return "hip" if b == "rocm" else b
    return "desconocido"


ENGINE_NAMES = {"llama": "llama.cpp", "ik_llama": "ik_llama.cpp"}


def engine_kind(path: str) -> str:
    """Motor al que pertenece un llama-server.exe: «ik_llama» (respaldo) o «llama» (oficial, principal)."""
    return "ik_llama" if re.search(r"(^|[/_\-.])ik([/_\-.]|$)", path.lower().replace("\\", "/")) else "llama"


_builds_cache: dict[str, tuple[float, list[dict]]] = {}


def discover_builds(extra: str = "", max_age: float = 120) -> list[dict]:
    """Compilaciones de llama-server.exe (con caché: el escaneo de disco es lento)."""
    hit = _builds_cache.get(extra)
    if hit and time.monotonic() - hit[0] < max_age:
        return hit[1]
    res = _discover_builds(extra)
    _builds_cache[extra] = (time.monotonic(), res)
    return res


def _discover_builds(extra: str = "") -> list[dict]:
    """Encuentra compilaciones de llama-server.exe (llama.cpp oficial e ik_llama.cpp) y las clasifica por backend."""
    found: list[str] = []
    env = os.getenv("IK_LLAMA_SERVER")
    for p in (env, extra):
        if p and Path(p).exists():
            found.append(str(Path(p)))
            # compilaciones hermanas del mismo árbol (build-cuda, build-vulkan, build-cpu...)
            for parent in Path(p).parents:
                if parent.name.lower().startswith("build") and parent.parent.exists():
                    found += glob.glob(str(parent.parent / "build*" / "bin" / "**" / "llama-server.exe"), recursive=True)
                    break
    # 1) motores incluidos con ULTRON (instalador): motor/llama/cuda y motor/ik_llama/{cuda,cpu}
    found += glob.glob(str(config.LLAMA_DIR / "*" / "llama-server.exe"))
    found += glob.glob(str(config.ENGINE_DIR / "*" / "llama-server.exe"))
    # 2) compilaciones propias de ik_llama.cpp en el equipo
    roots = [config.PROJECT_ROOT, config.PROJECT_ROOT.parent, Path.home(), Path("C:/"), Path("C:/AI")]
    patterns = ["ik_llama.cpp/build*/bin/**/llama-server.exe", "*/ik_llama.cpp/build*/bin/**/llama-server.exe",
                "*/build/ik_llama.cpp/build*/bin/**/llama-server.exe"]
    for r in roots:
        for pat in patterns:
            found += glob.glob(str(r / pat), recursive=True)
    bundled_roots = tuple(os.path.normcase(str(d)) + os.sep for d in (config.LLAMA_DIR, config.ENGINE_DIR))
    out, seen = [], set()
    for f in found:
        key = os.path.normcase(os.path.abspath(f))
        if key in seen:
            continue
        seen.add(key)
        backend = _classify(f)
        bundled = key.startswith(bundled_roots)
        name = "incluido con ULTRON" if bundled else (Path(f).parent.parent.name if Path(f).parent.name == "bin" else Path(f).parent.name)
        kind = engine_kind(f)
        out.append({"path": str(Path(f)), "backend": backend, "bundled": bundled, "engine": kind,
                    "label": f"{backend.upper()} · {ENGINE_NAMES[kind]} · {name}"})
    order = {"cuda": 0, "vulkan": 1, "hip": 2, "sycl": 3, "cpu": 4}
    # a igual backend, primero el llama.cpp oficial (principal) y después ik_llama.cpp (respaldo)
    out.sort(key=lambda b: (order.get(b["backend"], 5), b["engine"] != "llama", not b["bundled"], "-all" not in b["path"].lower(), b["path"]))
    return out


DRAFT_ARCHS = {"dflash", "eagle", "eagle3", "medusa", "mtp", "clip", "draft", "deepseek2-mtp"}


def gguf_arch(path: str) -> str:
    """general.architecture de un .gguf ('' si no se puede leer)."""
    import struct
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"GGUF":
                return ""
            f.read(4 + 16)
            for _ in range(8):                    # suele ser la primera clave
                n = struct.unpack("<Q", f.read(8))[0]
                key = f.read(n).decode("utf-8", "replace")
                t = struct.unpack("<I", f.read(4))[0]
                if t != 8:
                    return ""
                n = struct.unpack("<Q", f.read(8))[0]
                val = f.read(n).decode("utf-8", "replace")
                if key == "general.architecture":
                    return val.lower()
    except (OSError, struct.error):
        return ""
    return ""


def is_draft_model(path: str) -> bool:
    """Modelos «borrador» (DFlash, EAGLE, MTP...): solo aceleran a otro modelo, no funcionan solos."""
    return gguf_arch(path) in DRAFT_ARCHS or bool(re.search(r"dflash|eagle|[-_]draft\b|[-_]mtp\b", Path(path).name, re.I))


_GGUF_INT_CACHE: dict[tuple[str, float], dict[str, int]] = {}


def gguf_ints(path: str) -> dict[str, int]:
    """Claves enteras de la cabecera GGUF (block_count, expert_count…), sin cargar el modelo. Caché por archivo."""
    import struct
    try:
        key0 = (str(path), os.path.getmtime(path))
    except OSError:
        return {}
    if key0 in _GGUF_INT_CACHE:
        return _GGUF_INT_CACHE[key0]
    sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    ints = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 10: "<Q", 11: "<q"}
    out: dict[str, int] = {}
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"GGUF":
                return {}
            version = struct.unpack("<I", f.read(4))[0]
            if version < 2:
                return {}
            _tensors, kvs = struct.unpack("<QQ", f.read(16))

            def read_str() -> str:
                n = struct.unpack("<Q", f.read(8))[0]
                return f.read(n).decode("utf-8", "replace")

            def skip(t: int) -> None:
                if t in sizes:
                    f.seek(sizes[t], 1)
                elif t == 8:
                    f.seek(struct.unpack("<Q", f.read(8))[0], 1)
                elif t == 9:
                    et, n = struct.unpack("<IQ", f.read(12))
                    if et in sizes:
                        f.seek(sizes[et] * n, 1)
                    else:
                        for _ in range(n):
                            skip(et)
                else:
                    raise ValueError(t)

            for _ in range(min(kvs, 10000)):
                key = read_str()
                t = struct.unpack("<I", f.read(4))[0]
                if t in ints and not key.startswith("tokenizer."):
                    fmt = ints[t]
                    out[key] = int(struct.unpack(fmt, f.read(struct.calcsize(fmt)))[0])
                else:
                    skip(t)
    except (OSError, ValueError, struct.error):
        pass
    _GGUF_INT_CACHE[key0] = out
    return out


def gguf_block_count(path: str) -> int | None:
    """Número de capas (bloques) del modelo leído de la cabecera GGUF, sin cargarlo."""
    for k, v in gguf_ints(path).items():
        if k.endswith(".block_count"):
            return v
    return None


_MOE_NAME_RX = re.compile(r"[-_.]A\d+(?:\.\d+)?B\b|\d+x\d+(?:\.\d+)?B|\bMoE\b|gpt-oss|mixtral|deepseek-?(v[23]|r1)", re.I)


def is_moe(path: str) -> bool:
    """Modelo de mezcla de expertos: por el número de expertos de su cabecera GGUF (fiable con cualquier nombre);
    si no se puede leer, por el nombre (35B-A3B, 8x7B, gpt-oss, Mixtral…)."""
    meta = gguf_ints(path)
    experts = [v for k, v in meta.items() if k.endswith(".expert_count")]
    if experts:
        return max(experts) > 1
    if any(k.endswith(".block_count") for k in meta):     # cabecera leída y sin expertos: es denso
        return False
    return bool(_MOE_NAME_RX.search(Path(path).name))


def gpu_layers_that_fit(model: str, vram_gb: float, ctx: int) -> int | None:
    """Capas que caben en la GPU cuando el modelo entero no cabe (None = cabe entero o no se puede calcular)."""
    try:
        size_gb = sum(p.stat().st_size for p in _split_parts(Path(model))) / 1024**3
    except OSError:
        return None
    if not vram_gb or size_gb <= 0:
        return None
    kv_gb = size_gb * 0.004 * ctx / 1024              # caché de contexto aproximada (q8_0)
    budget = vram_gb * 0.90 - 1.0 - kv_gb               # margen para el búfer de cálculo y Windows
    if size_gb <= budget:
        return None
    blocks = gguf_block_count(model)
    if not blocks:
        return None
    return max(0, min(blocks, int(blocks * max(0.0, budget) / size_gb)))


def gpu_free_mib() -> float:
    """VRAM libre ahora mismo en la GPU NVIDIA (MiB) según nvidia-smi; 0 si no se puede saber."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=6,
                             creationflags=0x08000000 if sys.platform == "win32" else 0).stdout
        return float(out.split()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 0.0


MOE_MARGIN_MIB = 1800      # Windows, Whisper en la GPU y picos del búfer de cálculo
MOE_UBATCH = 1024          # lotes grandes: con los expertos en la RAM la lectura del prompt va mucho más rápida
MOE_COMPUTE_MIB = 1100     # búfer de cálculo aproximado con ese lote


def moe_gpu_expert_layers(model: str, free_mib: float, kv_mib: float) -> int:
    """Modelo MoE que no cabe en la VRAM: cuántas capas pueden dejar también sus expertos en la GPU
    (el resto de expertos va a la RAM). 0 = todos los expertos a la RAM."""
    try:
        size_mib = sum(p.stat().st_size for p in _split_parts(Path(model))) / 1024**2
    except OSError:
        return 0
    blocks = gguf_block_count(model)
    if not blocks or size_mib <= 0 or free_mib <= 0:
        return 0
    shared = size_mib * 0.12                    # atención, embeddings y expertos compartidos (siempre en la GPU)
    per_layer = size_mib * 0.88 / blocks        # expertos de una capa
    budget = free_mib - MOE_MARGIN_MIB - MOE_COMPUTE_MIB - kv_mib - shared
    return max(0, min(blocks - 1, int(budget // per_layer)))


def moe_override(first_cpu: int, blocks: int) -> str:
    """Regla -ot que manda a la RAM los expertos de las capas first_cpu..blocks-1."""
    if first_cpu <= 0:
        return "exps=CPU"
    layers = "|".join(str(i) for i in range(first_cpu, blocks))
    return rf"blk\.({layers})\.ffn_.*_exps.*=CPU"


def _split_parts(p: Path) -> list[Path]:
    """Modelo partido en varios archivos (-00001-of-00003.gguf): todas las partes."""
    m = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", p.name)
    if not m:
        return [p]
    return sorted(p.parent.glob(p.name[:m.start()] + "-*-of-" + m.group(2) + ".gguf")) or [p]


def plan_launch(c: dict, force_cpu: bool = False, use_backup: bool = False) -> dict:
    """Decide qué ejecutable y cuántas capas en GPU usar según hardware y ajustes.
    use_backup: el motor principal falló con este modelo; se usa ik_llama.cpp si está."""
    hw = detect_hw()
    builds = discover_builds(c["server_path"])
    if use_backup and not c["server_path"]:
        builds = [b for b in builds if b.get("engine") == "ik_llama"] or builds
    by = {}
    for b in builds:
        by.setdefault(b["backend"], b["path"])
    want_cpu = force_cpu or c["device"] == "cpu"
    if want_cpu:
        exe = by.get("cpu") or c["server_path"] or (builds[0]["path"] if builds else "")
        return {"exe": exe, "backend": "cpu", "ngl": 0, "reason": "modo CPU"}
    if c["server_path"]:  # el usuario eligió una compilación concreta
        backend = _classify(c["server_path"])
        return {"exe": c["server_path"], "backend": backend, "ngl": 0 if backend == "cpu" else c["gpu_layers"],
                "reason": "compilación elegida"}
    rec = recommended_backend()
    gpu = hw["primary"]
    if rec in by:
        return {"exe": by[rec], "backend": rec, "ngl": 0 if rec == "cpu" else c["gpu_layers"],
                "reason": f"{gpu['name'] if gpu else 'sin GPU'} → {rec.upper()}"}
    if rec != "cpu" and "vulkan" in by:  # Vulkan funciona con casi cualquier GPU
        return {"exe": by["vulkan"], "backend": "vulkan", "ngl": c["gpu_layers"], "reason": "GPU genérica → VULKAN"}
    if "cpu" in by:
        return {"exe": by["cpu"], "backend": "cpu", "ngl": 0,
                "reason": f"no hay compilación {rec.upper()} para {gpu['name'] if gpu else 'esta GPU'} → CPU"}
    exe = builds[0]["path"] if builds else ""
    return {"exe": exe, "backend": _classify(exe) if exe else "—", "ngl": c["gpu_layers"], "reason": "única compilación disponible"}


def _cuda_paths() -> list[str]:
    dirs = [str(config.ENGINE_DIR / "cuda")]      # las DLL de CUDA van una sola vez, junto al motor de respaldo
    for var in ("CUDA_PATH", *sorted(k for k in os.environ if k.startswith("CUDA_PATH_V"))):
        if os.getenv(var):
            dirs += [os.path.join(os.environ[var], "bin"), os.path.join(os.environ[var], "bin", "x64")]
    for d in sorted(glob.glob(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v*"), reverse=True):
        dirs += [os.path.join(d, "bin"), os.path.join(d, "bin", "x64")]
    return [d for d in dict.fromkeys(dirs) if os.path.isdir(d)]


def _human(n: int) -> str:
    return f"{n / 1024**3:.1f} GB" if n >= 1024**3 else f"{n / 1024**2:.0f} MB"


def scan_models(models_dir: str) -> dict:
    """Lista modelos .gguf (y proyectores mmproj) de una carpeta, hasta 3 niveles."""
    root = Path(models_dir) if models_dir else None
    if not root or not root.is_dir():
        return {"models": [], "mmproj": [], "error": "Carpeta no válida" if models_dir else ""}
    models, projectors = [], []
    base_depth = len(root.parts)
    for dirpath, dirnames, files in os.walk(root):
        if len(Path(dirpath).parts) - base_depth >= 3:
            dirnames[:] = []
        for f in files:
            if not f.lower().endswith(".gguf"):
                continue
            p = Path(dirpath) / f
            low = f.lower()
            if low.startswith("ggml-vocab"):
                continue
            if "mmproj" in low:
                projectors.append({"path": str(p), "name": f, "size": _human(p.stat().st_size)})
                continue
            m = _SPLIT_RX.search(f)
            size = p.stat().st_size
            parts = 1
            if m:
                if m.group(1) != "00001":
                    continue  # solo la primera parte; llama.cpp carga el resto
                parts = int(m.group(2))
                pieces = list(p.parent.glob(_SPLIT_RX.sub("-*-of-" + m.group(2) + ".gguf", f)))
                size = sum(q.stat().st_size for q in pieces)
                missing = parts - len(pieces)
            else:
                missing = 0
            q = sorted(_QUANT_RX.findall(f), key=lambda x: x.lower().endswith("bpw"))
            draft = is_draft_model(str(p))
            models.append({
                "draft": draft, **({"note": "modelo borrador: solo acelera a otro modelo, no funciona solo"} if draft else {}),
                "path": str(p), "name": _SPLIT_RX.sub(".gguf", f)[:-5], "file": f,
                "rel": str(p.relative_to(root)), "size": _human(size), "bytes": size,
                "quant": q[0].upper() if q else "—", "parts": parts, "missing": missing,
            })
    models.sort(key=lambda m: m["name"].lower())
    return {"models": models, "mmproj": sorted(projectors, key=lambda x: x["name"].lower()), "error": ""}


def _port_busy() -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((HOST, PORT)) == 0


# ================================================================== Job Object (Windows)
class _KillOnClose:
    """Asigna procesos a un Job Object con KILL_ON_JOB_CLOSE."""

    def __init__(self) -> None:
        self.handle = None
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)

            class IO_COUNTERS(ctypes.Structure):
                _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

            class BASIC(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

            class EXTENDED(ctypes.Structure):
                _fields_ = [("Basic", BASIC), ("Io", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]

            k32.CreateJobObjectW.restype = wintypes.HANDLE
            job = k32.CreateJobObjectW(None, None)
            info = EXTENDED()
            info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                self.handle, self._k32 = job, k32
        except Exception as e:
            log.debug("Job Object no disponible: %s", e)

    def assign(self, proc: subprocess.Popen) -> None:
        if self.handle:
            self._k32.AssignProcessToJobObject(self.handle, int(proc._handle))


_MEM_RX = {
    "required": re.compile(r"Memory required for model tensors \+ cache:\s*([\d.]+)\s*MiB"),
    "available": re.compile(r"Memory available on all devices - compute:\s*([\d.]+)\s*MiB"),
    "kv": re.compile(r"KV self size\s*=\s*([\d.]+)\s*MiB"),
}


_KV_LLAMA_RX = re.compile(r"llama_kv_cache\w*:\s+size\s*=\s*([\d.]+)\s*MiB")


def parse_memory(lines: list[str], ctx: int) -> dict:
    """Lee del registro del motor la memoria necesaria/disponible y el tamaño de la caché KV."""
    out: dict = {}
    for line in lines:
        if (m := _KV_LLAMA_RX.search(line)):                 # llama.cpp oficial: una línea por cada caché
            out["kv"] = out.get("kv", 0.0) + float(m.group(1))
        for k, rx in _MEM_RX.items():
            if (m := rx.search(line)):
                out[k] = float(m.group(1))
    if out.get("kv") and ctx:
        out["per_token"] = out["kv"] / ctx
    out.setdefault("required", 0.0)
    return out


# ================================================================== gestor
class IkLlamaManager:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.status = "stopped"        # stopped | loading | ready | error | external
        self.model_path = ""
        self.message = ""
        self.started_at = 0.0
        self.logs: deque[str] = deque(maxlen=300)
        self.backend = ""              # backend con el que se lanzó (cuda, vulkan, cpu...)
        self._fallback_used = False
        self._job = _KillOnClose()
        self._watch: asyncio.Task | None = None
        self.ctx_override = 0          # contexto ampliado para órdenes largas (0 = el de la configuración)
        self.ctx_active = 0            # contexto con el que está cargado ahora
        self.mem = {}                  # memoria que reporta el motor al cargar (para calcular cuánto cabe)
        self._resizing = False
        self._moe_partial = False
        self._moe_safe = False
        self._mem_lines: list[str] = []
        self._use_backup = False       # el motor principal falló con este modelo: se usa ik_llama.cpp
        self.engine = ""               # motor con el que se lanzó (llama | ik_llama)
        atexit.register(self._kill_sync)

    # ---------------------------------------------------------- estado
    @property
    def engine_name(self) -> str:
        return ENGINE_NAMES.get(self.engine, "llama.cpp")

    def _backup_available(self) -> bool:
        """Hay un ik_llama.cpp del mismo backend al que recurrir si el motor principal falla."""
        c = self.cfg()
        return self.engine == "llama" and not self._use_backup and not c["server_path"] and any(
            b.get("engine") == "ik_llama" and b["backend"] == self.backend for b in discover_builds(""))

    def cfg(self) -> dict:
        return settings.section("ik_llama")

    @property
    def alias(self) -> str:
        return _SPLIT_RX.sub(".gguf", Path(self.model_path).name)[:-5] if self.model_path else ""

    def snapshot(self, with_models: bool = False) -> dict:
        c = self.cfg()
        data = {
            "settings": c, "status": self.status, "model": self.model_path, "alias": self.alias,
            "message": self.message, "endpoint": f"http://{HOST}:{PORT}/v1",
            "elapsed": round(time.time() - self.started_at) if self.status == "loading" else 0,
            "logs": list(self.logs)[-14:],
            "backend": self.backend, "engine": self.engine, "engine_name": self.engine_name if self.engine else "",
            "ctx_active": self.ctx_active if self.status == "ready" else 0,
            "ctx_max": self.max_ctx() if self.status == "ready" else 0,
            "mmproj_used": getattr(self, "mmproj_used", ""),
            "hardware": detect_hw(),
            "recommended": recommended_backend(),
            "builds": discover_builds(c["server_path"]),
        }
        plan = plan_launch(c, use_backup=self._use_backup)
        data["plan"] = plan
        data["server_ok"] = bool(plan["exe"]) and Path(plan["exe"]).exists()
        if with_models:
            data.update(scan_models(c["models_dir"]))
        return data

    async def publish(self, with_models: bool = False) -> None:
        snap = await asyncio.to_thread(self.snapshot, with_models)
        await hub.emit("llm_status", **snap)

    def _set(self, status: str, message: str = "") -> None:
        self.status, self.message = status, message
        hub.emit_threadsafe("llm_status", **self.snapshot())

    # ---------------------------------------------------------- arranque
    def build_command(self, model: str, c: dict, plan: dict) -> list[str]:
        ctx = self.ctx_override or c["ctx_size"]
        ngl = plan["ngl"]
        self._moe_cpu = False
        if plan["backend"] != "cpu" and int(ngl or 0) >= 99:     # «todas»: si no caben en la VRAM, solo las que quepan
            vram = (detect_hw().get("primary") or {}).get("vram_gb", 0)
            fit = gpu_layers_that_fit(model, vram, int(ctx or 8192))
            moe_cpu = fit is not None and is_moe(model)
            if moe_cpu:
                # modelo de expertos (MoE, p. ej. 35B-A3B): todo en la GPU menos los expertos, que van a la RAM
                # (mucho más rápido que repartir capas enteras)
                self._moe_cpu = True
                self.logs.append("# Modelo MoE que no cabe en la VRAM: capas en la GPU y expertos en la RAM (-ot exps=CPU)")
                hub.emit_threadsafe("action", text="Modelo de expertos grande: capas en la GPU y expertos en la RAM")
            elif fit is not None:
                ngl = fit
                self.logs.append(f"# El modelo no cabe entero en {vram:.0f} GB de VRAM: {fit} capas en la GPU y el resto en la RAM")
                hub.emit_threadsafe("action", text=f"Modelo grande para la VRAM: {fit} capas en la GPU y el resto en la RAM")
        cmd = [plan["exe"], "-m", model, "--alias", _SPLIT_RX.sub(".gguf", Path(model).name)[:-5],
               "--host", HOST, "--port", str(PORT)]
        self._moe_partial = False
        official = engine_kind(plan["exe"]) == "llama"
        if official and self._moe_cpu and plan["backend"] == "cuda" and not self._moe_safe:
            # el oficial mide la VRAM libre y deja en la GPU todos los expertos que quepan (más rápido que la regla fija);
            # si aun así no cabe, se reintenta con todos los expertos en la RAM (_moe_safe)
            cmd += ["-fit", "on", "-fitt", str(MOE_MARGIN_MIB), "-b", "2048", "-ub", str(MOE_UBATCH)]
            self._moe_partial, self._moe_cpu = True, False
            ngl = "auto"
        else:
            cmd += ["-ngl", str(ngl)]
        if ngl != "auto" and plan["backend"] != "cpu" and int(ngl or 0) >= 99 and getattr(self, "_moe_cpu", False):
            rule, blocks = "exps=CPU", gguf_block_count(model) or 0
            if not getattr(self, "_moe_safe", False) and blocks and plan["backend"] == "cuda":
                # con la VRAM que sobra, algunas capas se quedan también con sus expertos en la GPU (más rápido)
                same = self.mem.get("per_token") and model == self.model_path
                kv = self.mem["per_token"] * int(ctx or 8192) if same else \
                    sum(p.stat().st_size for p in _split_parts(Path(model))) / 1024**2 * 0.004 * int(ctx or 8192) / 1024
                keep = moe_gpu_expert_layers(model, gpu_free_mib(), kv)
                if keep:
                    rule, self._moe_partial = moe_override(keep, blocks), True
                    self.logs.append(f"# Expertos de {keep} de {blocks} capas en la GPU; el resto en la RAM")
            cmd += ["-ot", rule, "-b", "2048", "-ub", str(MOE_UBATCH if not getattr(self, "_moe_safe", False) else 512)]
        self._moe_cpu = False
        if ctx:
            cmd += ["-c", str(ctx)]
        self.ctx_active = int(ctx or 0)
        kv = c.get("kv_cache", "q8_0")
        if kv in ("q8_0", "q4_0") and c["flash_attn"] != "off":   # la caché V cuantizada requiere flash attention
            cmd += ["-ctk", kv, "-ctv", kv]
        threads = c["threads"] or (detect_hw()["cpu"]["cores"] if plan["backend"] == "cpu" else 0)
        if threads:
            cmd += ["-t", str(threads)]
        if plan["backend"] == "cpu" and c["flash_attn"] == "on":
            cmd += ["-fa", "auto"]
        elif c["flash_attn"] in ("on", "off", "auto"):
            cmd += ["-fa", c["flash_attn"]]
        if c["jinja"]:
            cmd.append("--jinja")
        if official:
            # una sola conversación (por defecto abre 4 y reparte la caché) y registro con el tamaño de la memoria
            cmd += ["-np", "1", "-lv", "4"]
        # Visión: proyector elegido a mano, «none» para desactivarla, o vacío = detección automática
        proj = None
        if c["mmproj"] == "none":
            proj = None
        elif c["mmproj"] and Path(c["mmproj"]).exists():
            proj = c["mmproj"]
        else:
            proj = find_mmproj(model, c.get("models_dir", ""))
            if not proj:
                self.logs.append("# Sin visión: no encuentro el proyector (mmproj) de este modelo. Si el modelo ve "
                                 "imágenes, descargue su mmproj en ⚙ → BIBLIOTECA (va en la misma carpeta que el modelo).")
        self.mmproj_used = proj or ""
        if proj:
            cmd += ["--mmproj", proj]
            # VRAM justa: el proyector se queda en la RAM para no quedarse sin memoria en la GPU
            vram = (detect_hw().get("primary") or {}).get("vram_gb", 0)
            try:
                need = (Path(model).stat().st_size + Path(proj).stat().st_size) / 1024**3
            except OSError:
                need = 0
            if plan["backend"] == "cpu" or (vram and need > vram * 0.72):
                cmd.append("--no-mmproj-offload")
        if c["extra_args"]:
            cmd += shlex.split(c["extra_args"], posix=False)
        return cmd

    async def load(self, model: str | None = None, force_cpu: bool = False) -> str:
        c = self.cfg()
        model = model or c["model"]
        if model != self.model_path and not self._resizing:
            self._use_backup = False       # otro modelo (o carga a mano): se vuelve a probar el motor principal
        plan = await asyncio.to_thread(plan_launch, c, force_cpu, self._use_backup)
        if not plan["exe"] or not Path(plan["exe"]).exists():
            self._set("error", "No encuentro llama-server.exe. Indíquelo en Configuración.")
            return self.message
        if not model or not Path(model).exists():
            self._set("error", "Elija un modelo .gguf válido.")
            return self.message
        if await asyncio.to_thread(is_draft_model, model):
            self._set("error", f"{Path(model).name} es un modelo «borrador» (DFlash/EAGLE): solo sirve para acelerar a su "
                               "modelo principal y no funciona solo. Elija el modelo completo.")
            return self.message
        m = _SPLIT_RX.search(model)
        if m and len(list(Path(model).parent.glob(_SPLIT_RX.sub("-*-of-" + m.group(2) + ".gguf", Path(model).name)))) < int(m.group(2)):
            self._set("error", f"Al modelo le faltan partes ({m.group(2)} en total). Descárguelas en la misma carpeta.")
            return self.message

        if model != self.model_path and not self._resizing:
            self.ctx_override = 0          # otro modelo: vuelve al contexto base
            self._moe_safe = False
        self._set("loading", f"Preparando {Path(model).name}…")   # desde ya: las órdenes esperarán al modelo
        await self.unload(quiet=True, keep_status=True)
        if _port_busy():
            self._set("external", f"El puerto {PORT} ya está ocupado por otro servidor. Ciérrelo para que ULTRON gestione su motor.")
            return self.message

        settings.update("ik_llama", {"model": model})
        if not force_cpu:
            self._fallback_used = False
        cmd = self.build_command(model, c, plan)
        env = os.environ.copy()
        exe_dir = str(Path(plan["exe"]).parent)
        env["PATH"] = os.pathsep.join([exe_dir, *(_cuda_paths() if plan["backend"] == "cuda" else []), env.get("PATH", "")])
        self.backend = plan["backend"]
        self.engine = engine_kind(plan["exe"])
        self.logs.clear()
        self._mem_lines = []
        self.logs.append(f"# {self.engine_name} · backend {plan['backend'].upper()} · {plan['reason']}")
        self.logs.append("> " + subprocess.list2cmdline(cmd))
        log.info("Arrancando %s: %s", self.engine_name, subprocess.list2cmdline(cmd))
        try:
            self.proc = subprocess.Popen(
                cmd, cwd=exe_dir, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=(0x08000000 | 0x00000200) if sys.platform == "win32" else 0,  # sin consola + grupo propio
            )
        except OSError as e:
            self._set("error", f"No se pudo iniciar el servidor: {e}")
            return self.message
        self._job.assign(self.proc)
        self.model_path, self.started_at = model, time.time()
        self._set("loading", f"Cargando {self.alias} · {self.engine_name} · {plan['backend'].upper()}{' (fallback CPU)' if force_cpu else ''}…")
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        self._watch = asyncio.create_task(self._wait_ready(self.proc))
        await hub.action(f"{self.engine_name} ← `{Path(model).name}`")
        return f"Cargando {self.alias} en {self.engine_name}."

    def _reader(self, proc: subprocess.Popen) -> None:
        last_emit = 0.0
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.rstrip()
            if not line or set(line) <= {"."}:
                continue
            self.logs.append(line[:300])
            if proc is self.proc and (_KV_LLAMA_RX.search(line) or any(rx.search(line) for rx in _MEM_RX.values())):
                self._mem_lines.append(line)       # aparte: el registro del oficial es largo y las pierde
            now = time.monotonic()
            if self.status == "loading" and now - last_emit > 0.4:
                last_emit = now
                hub.emit_threadsafe("llm_log", lines=list(self.logs)[-14:], elapsed=round(time.time() - self.started_at))
                hub.code_threadsafe("ik_llama.log", "\n".join(list(self.logs)[-120:]), "log", live=True)

    async def _wait_ready(self, proc: subprocess.Popen) -> None:
        deadline = time.monotonic() + LOAD_TIMEOUT
        async with httpx.AsyncClient(timeout=2) as client:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    tail = " | ".join(l for l in list(self.logs)[-4:])
                    c = self.cfg()
                    if self._moe_partial and not getattr(self, "_moe_safe", False) and proc is self.proc:
                        # no cupo con parte de los expertos en la GPU: se reintenta con todos en la RAM
                        self._moe_safe = True
                        self.logs.append("# No cupo con expertos en la GPU; reintento con todos los expertos en la RAM")
                        await hub.action("No cupo en la VRAM: reintento con los expertos en la RAM")
                        self.proc = None
                        asyncio.create_task(self.load(self.model_path))
                        return
                    if proc is self.proc and not self._resizing and self._backup_available():
                        log.warning("llama.cpp no pudo cargar %s (código %s): paso a ik_llama.cpp. %s", self.alias, proc.returncode, tail[-600:])
                        self._use_backup, self._moe_safe = True, False
                        await hub.action("llama.cpp no pudo cargar este modelo: uso ik_llama.cpp, el motor de respaldo")
                        self.proc = None
                        asyncio.create_task(self.load(self.model_path))
                        return
                    if self.backend != "cpu" and c["cpu_fallback"] and not self._fallback_used and proc is self.proc and not self._resizing:
                        self._fallback_used = True
                        self.logs.append(f"# Falló en {self.backend.upper()} (código {proc.returncode}); reintentando en CPU…")
                        await hub.action(f"{self.engine_name} falló en {self.backend.upper()}: reintentando en CPU")
                        self.proc = None
                        asyncio.create_task(self.load(self.model_path, force_cpu=True))
                        return
                    self._set("error", f"{self.engine_name} terminó (código {proc.returncode}). {tail[-400:]}")
                    self.proc = None
                    return
                try:
                    r = await client.get(f"http://{HOST}:{PORT}/health")
                    if r.status_code == 200:
                        self.mem = parse_memory(self._mem_lines, self.ctx_active)
                        secs = round(time.time() - self.started_at)
                        self._set("ready", f"{self.alias} listo en {secs}s")
                        await hub.code("ik_llama.log", "\n".join(list(self.logs)[-120:]) + f"\n# {self.alias} listo en {secs}s", "log")
                        await self._notify_brain()
                        asyncio.create_task(self._monitor(proc))
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.6)
        self._set("error", f"Tiempo de carga agotado ({LOAD_TIMEOUT}s).")
        await self.unload(quiet=True)

    async def _monitor(self, proc: subprocess.Popen) -> None:
        """Detecta caídas del servidor tras haber cargado."""
        while proc is self.proc and proc.poll() is None:
            await asyncio.sleep(2)
        if proc is self.proc:
            self.proc = None
            tail = [l for l in list(self.logs)[-25:] if l.strip()]
            log.error("%s se detuvo inesperadamente (código %s). Últimas líneas del motor:\n  %s",
                      self.engine_name, proc.returncode, "\n  ".join(tail[-15:]) or "(sin salida)")
            now = time.time()
            self._crashes = [t for t in getattr(self, "_crashes", []) if now - t < 600] + [now]
            if self.model_path and len(self._crashes) <= 2:
                # reinicio automático (máx. 2 cada 10 min, para no entrar en bucle si algo está roto de verdad)
                self._set("loading", f"El motor se detuvo (código {proc.returncode}); lo reinicio…")
                if len(self._crashes) == 2 and self._backup_available():
                    self._use_backup = True          # segunda caída seguida del principal: turno del respaldo
                    await hub.action("llama.cpp se cerró dos veces: sigo con ik_llama.cpp, el motor de respaldo")
                else:
                    await hub.action("El motor neuronal se cerró inesperadamente: lo vuelvo a cargar")
                await self._notify_brain()
                asyncio.create_task(self.load(self.model_path))
                return
            self._set("error", f"{self.engine_name} se detuvo inesperadamente (código {proc.returncode}) varias veces seguidas. "
                               "Revise la configuración del motor o cargue el modelo a mano.")
            await self._notify_brain()

    async def _notify_brain(self) -> None:
        from .brain import brain
        for e in brain.engines:
            if e.key == "ik_llama":
                e.name = self.engine_name          # el motor real: llama.cpp o, si falló, ik_llama.cpp
                e.model = self.alias if self.status == "ready" else ""
        await brain.detect()

    # ---------------------------------------------------------- contexto adaptable
    def max_ctx(self) -> int:
        """Contexto máximo que cabe en la memoria libre según lo que reportó el motor al cargar."""
        m = self.mem
        if not m.get("per_token") or not self.ctx_active:
            return self.ctx_active
        if self.backend == "cpu":                                # en CPU la caché va a la RAM
            import psutil
            free = psutil.virtual_memory().available / 1024**2 * 0.5 + m.get("kv", 0)
        elif m.get("available"):
            free = m["available"] - m["required"] + m["kv"]      # VRAM que puede usar la caché
        elif self.backend == "cuda" and (gfree := gpu_free_mib()):
            # este build no informa la memoria disponible: se mide la VRAM libre real (más la caché actual)
            free = gfree - 1024 + m["kv"]
        else:
            return self.ctx_active
        return max(self.ctx_active, int(free * 0.88 / m["per_token"]) // 1024 * 1024)

    async def ensure_ctx(self, need: int) -> bool:
        """Amplía el contexto (recargando el modelo) si la orden necesita más de lo cargado y cabe en la VRAM.
        Devuelve True si se amplió."""
        c = self.cfg()
        if not c.get("ctx_auto", True) or self.status != "ready" or not self.proc or not self.ctx_active:
            return False
        if need <= self.ctx_active:
            return False
        limit = min(self.max_ctx(), 131072)
        target = min(max(need, int(self.ctx_active * 1.5)), limit)
        target = (target + 4095) // 4096 * 4096
        target = min(target, limit // 4096 * 4096 if limit >= 4096 else limit)
        if target < self.ctx_active + 4096:
            log.info("Contexto: la orden pide ~%d tokens pero no cabe más de %d", need, limit)
            return False
        prev = self.ctx_override
        self._resizing = True
        try:
            await hub.action(f"Orden larga: amplío el contexto de {self.ctx_active // 1024}K a {target // 1024}K tokens")
            self.ctx_override = target
            await self.load(self.model_path)
            ok = await self.wait_ready()
            if not ok:                       # no cupo: volver al contexto anterior
                log.warning("No se pudo ampliar el contexto a %d; vuelvo al anterior", target)
                await hub.action("No cupo en la memoria: vuelvo al contexto anterior")
                self.ctx_override = prev
                await self.load(self.model_path)
                await self.wait_ready()
                return False
            return True
        finally:
            self._resizing = False

    # ---------------------------------------------------------- parada
    async def wait_ready(self, timeout: float = LOAD_TIMEOUT) -> bool:
        """Espera a que termine una carga en curso. True si el modelo quedó listo."""
        t0 = time.monotonic()
        while self.status == "loading" and time.monotonic() - t0 < timeout:
            await asyncio.sleep(0.3)
        return self.status == "ready"

    async def unload(self, quiet: bool = False, keep_status: bool = False) -> str:
        proc, self.proc = self.proc, None
        if self._watch and not self._watch.done():
            self._watch.cancel()
        if proc and proc.poll() is None:
            try:
                await asyncio.to_thread(self._terminate, proc)
            except RuntimeError:          # cierre de la app: el ejecutor ya no acepta tareas
                self._terminate(proc)
        was = self.alias
        if not keep_status:
            self.model_path = ""
            self.backend = ""
        if not quiet:
            self._set("stopped", "Modelo descargado de la memoria.")
            await self._notify_brain()
        return f"{was or 'Modelo'} descargado." if was else "No había ningún modelo cargado."

    @staticmethod
    def _terminate(proc: subprocess.Popen) -> None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()

    def _kill_sync(self) -> None:
        if self.proc and self.proc.poll() is None:
            self._terminate(self.proc)


manager = IkLlamaManager()


# ================================================================== visión (proyector mmproj)
_PROJ_PREC = re.compile(r"[-_.](bf16|f16|fp16|f32|q8_0|q6_k|q4_k_m|q4_0)$", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9.]+", "-", s.lower()).strip("-")


def mmproj_key(filename: str) -> str:
    """«mmproj-gemma-4-E4B-it-BF16.gguf» → «gemma-4-e4b-it» (familia del modelo al que pertenece)."""
    base = filename[:-5] if filename.lower().endswith(".gguf") else filename
    base = re.sub(r"^mmproj[-_.]?", "", base, flags=re.I)
    return _norm(_PROJ_PREC.sub("", base))


_GENERIC_PROJ_RX = re.compile(r"(bf16|f16|fp16|f32|q8_0|q6_k|q4_k_m|q4_0|model|vision)?", re.I)


def _single_family(folder: Path) -> bool:
    """La carpeta tiene modelos de una sola familia (p. ej. la de un repositorio descargado de la biblioteca)."""
    fams = set()
    try:
        for f in folder.iterdir():
            low = f.name.lower()
            if low.endswith(".gguf") and not low.startswith("mmproj"):
                fams.add(_norm(re.split(r"[-_.](?:ud-)?(?:i?q\d|bf16|f16|f32|mxfp4)", _SPLIT_RX.sub(".gguf", f.name)[:-5],
                                        maxsplit=1, flags=re.I)[0]))
    except OSError:
        return False
    return len(fams) <= 1


def find_mmproj(model_path: str, models_dir: str = "") -> str | None:
    """Busca el proyector de visión que corresponde a un modelo (misma familia y tamaño).

    Busca en la carpeta del modelo, su «assets», la carpeta de modelos y las carpetas habituales
    (p. ej. el de LM Studio sirve para la copia del mismo modelo guardada en otra carpeta).
    """
    model = Path(model_path)
    mname = _norm(_SPLIT_RX.sub(".gguf", model.name)[:-5])
    dirs = [model.parent, model.parent / "assets", model.parent.parent]
    if models_dir:
        dirs.append(Path(models_dir))
    dirs += [Path(d) for d in candidate_model_dirs()]
    best, best_score, seen = None, 0, set()
    for d in dirs:
        if not d.is_dir():
            continue
        base_depth = len(d.parts)
        for dirpath, dirnames, files in os.walk(d):
            if len(Path(dirpath).parts) - base_depth >= 3:
                dirnames[:] = []
            for f in files:
                if not (f.lower().startswith("mmproj") and f.lower().endswith(".gguf")):
                    continue
                full = os.path.normcase(os.path.join(dirpath, f))
                if full in seen:
                    continue
                seen.add(full)
                key = mmproj_key(f)
                same_dir = os.path.normcase(dirpath) == os.path.normcase(str(model.parent))
                # nombre genérico («mmproj-F16.gguf», como los de unsloth): vale solo junto a su modelo, en su carpeta
                # (y si esa carpeta no mezcla modelos de varias familias)
                if _GENERIC_PROJ_RX.fullmatch(key) and same_dir and _single_family(model.parent):
                    if 103 > best_score:
                        best, best_score = os.path.join(dirpath, f), 103
                    continue
                # la familia del proyector debe ser el prefijo del nombre del modelo, cortando en un separador
                if len(key) >= 4 and mname.startswith(key) and (len(mname) == len(key) or mname[len(key)] in "-."):
                    score = len(key) + (100 if os.path.normcase(dirpath) == os.path.normcase(str(model.parent)) else 0)
                    if score > best_score:
                        best, best_score = os.path.join(dirpath, f), score
    return best


# ================================================================== modelo automático
def candidate_model_dirs() -> list[str]:
    """Carpetas habituales donde se guardan modelos GGUF."""
    home = Path.home()
    cands = [home / ".lmstudio" / "models", home / ".cache" / "lm-studio" / "models", home / ".hermes" / "models",
             home / "models", home / "Models", Path("C:/models"), Path("D:/models"), Path("C:/AI/models"),
             home / "Downloads", home / "Descargas"]
    try:
        from .paths import known_folder
        cands.append(known_folder("downloads"))
    except Exception:
        pass
    seen, out = set(), []
    for c in cands:
        key = os.path.normcase(str(c))
        if key not in seen and c.is_dir():
            seen.add(key)
            out.append(str(c))
    return out


def pick_best_model(models: list[dict], vram_gb: float, ram_gb: float) -> dict | None:
    """El modelo más capaz que quepa en la GPU (con margen para el contexto); sin GPU, uno ligero para CPU."""
    usable = [m for m in models if not m.get("missing") and not m.get("draft")]
    if not usable:
        return None
    if vram_gb >= 2:
        fits = [m for m in usable if m["bytes"] / 1024**3 <= vram_gb * 0.82]
        if fits:
            return max(fits, key=lambda m: m["bytes"])
    light = [m for m in usable if m["bytes"] / 1024**3 <= max(2.0, ram_gb * 0.35)]
    return min(light or usable, key=lambda m: m["bytes"])


def auto_select_model() -> dict | None:
    """Busca modelos (carpeta configurada y habituales) y elige uno. Devuelve {path, name, size, dir} o None."""
    c = settings.section("ik_llama")
    dirs = ([c["models_dir"]] if c["models_dir"] else []) + candidate_model_dirs()
    hw = detect_hw()
    vram = (hw.get("primary") or {}).get("vram_gb", 0) if (hw.get("primary") or {}).get("vendor") in ("nvidia", "amd", "intel") else 0
    for d in dirs:
        models = scan_models(d)["models"]
        best = pick_best_model(models, vram, hw.get("ram_gb", 8))
        if best:
            return {**best, "dir": d}
    return None


# ================================================================== diálogos nativos
def browse(kind: str, initial: str = "") -> str:
    """Abre un selector nativo de Windows (carpeta de modelos, servidor o mmproj)."""
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    init = initial if initial and Path(initial).exists() else str(Path.home())
    if Path(init).is_file():
        init = str(Path(init).parent)
    try:
        if kind == "models_dir":
            path = filedialog.askdirectory(parent=root, title="ULTRON · Carpeta de modelos GGUF", initialdir=init, mustexist=True)
        elif kind == "server_path":
            path = filedialog.askopenfilename(parent=root, title="ULTRON · llama-server.exe", initialdir=init,
                                              filetypes=[("llama-server", "llama-server*.exe"), ("Ejecutables", "*.exe")])
        elif kind == "mem_save":
            from datetime import datetime
            path = filedialog.asksaveasfilename(parent=root, title="ULTRON · Guardar respaldo de la memoria", initialdir=init,
                                                initialfile=f"ultron_memoria_{datetime.now():%Y%m%d_%H%M}.sqlite3",
                                                defaultextension=".sqlite3", filetypes=[("Respaldo de Ultron", "*.sqlite3")])
        elif kind == "mem_open":
            path = filedialog.askopenfilename(parent=root, title="ULTRON · Restaurar memoria desde un respaldo", initialdir=init,
                                              filetypes=[("Respaldo de Ultron", "*.sqlite3"), ("Todos", "*.*")])
        else:  # mmproj
            path = filedialog.askopenfilename(parent=root, title="ULTRON · Proyector multimodal (mmproj)", initialdir=init,
                                              filetypes=[("GGUF", "*.gguf")])
    finally:
        root.destroy()
    return str(Path(path)) if path else ""


# ================================================================== herramientas para ULTRON
from ..tools import tool  # noqa: E402


@tool("llm_list_models", "Lista los modelos GGUF disponibles en la carpeta de modelos y cuál está cargado.",
      state="thinking")
def llm_list_models():
    snap = manager.snapshot(with_models=True)
    return {"loaded": snap["alias"], "status": snap["status"],
            "models": [{"name": m["name"], "quant": m["quant"], "size": m["size"]} for m in snap["models"]]}


@tool("llm_load_model", "Carga en tu motor local el modelo indicado (nombre o parte del nombre). El cambio se aplica al terminar "
      "esta respuesta, así que avisa al señor antes.",
      {"name": {"type": "string", "description": "Nombre o fragmento, p. ej. 'Qwen3.5-9B'."}}, ["name"], state="executing")
async def llm_load_model(name: str):
    models = (await asyncio.to_thread(manager.snapshot, True))["models"]
    q = name.lower().replace(" ", "")
    match = next((m for m in models if m["name"].lower() == name.lower()), None) or \
        next((m for m in models if q in m["name"].lower().replace(" ", "").replace("-", "") or q in m["name"].lower()), None)
    if not match:
        return {"error": f"No hay ningún modelo que coincida con «{name}».", "available": [m["name"] for m in models]}

    async def later():
        from .brain import brain
        async with brain._lock:  # espera a que termine la respuesta en curso
            pass
        await manager.load(match["path"])

    asyncio.create_task(later())
    return {"scheduled": match["name"], "note": "Se cargará al finalizar esta respuesta."}


@tool("llm_unload_model", "Descarga el modelo del motor local y libera la VRAM.", state="executing",
      guard=lambda a: "Descargar el modelo activo (ULTRON pasará al siguiente motor de la cascada)")
async def llm_unload_model():
    async def later():
        from .brain import brain
        async with brain._lock:
            pass
        await manager.unload()
    asyncio.create_task(later())
    return {"scheduled": "unload"}
