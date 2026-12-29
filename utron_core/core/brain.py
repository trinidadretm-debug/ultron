"""Enrutador Neuronal Unificado de ULTRON.

Detecta en cascada el primer motor compatible con la API de OpenAI (/v1/chat/completions):
    1. ik_llama.cpp  http://127.0.0.1:8080/v1
    2. LM Studio     http://127.0.0.1:1234/v1
    3. Ollama        http://127.0.0.1:11434/v1
    4. Cloud API     OpenRouter / Anthropic / OpenAI / Gemini (según la clave configurada)

y ejecuta un bucle agéntico con Function Calling, streaming hacia el HUD y protocolo de seguridad.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from .. import config, tools
from ..config import Engine
from ..tools import memory
from . import gpu_busy
from .events import hub
from .persona import build_system_prompt, user_context

log = logging.getLogger("utron.brain")

ENGINE_ALIASES = {
    "ik_llama": ["ik", "ik_llama", "llama.cpp", "llama cpp", "ik llama"],
    "lmstudio": ["lm studio", "lmstudio"],
    "ollama": ["ollama"],
    "cloud": ["cloud", "nube", "openrouter", "claude", "openai", "gemini"],
    "auto": ["auto", "automático", "automatico", "cascada"],
}


MAX_TOOL_CHARS = 7000
# Salvaguardas de generación: una respuesta desbocada ocupa el único turno del motor y bloquea las órdenes siguientes
CLOUD_COOLDOWN = 180         # segundos sin intentar la nube tras agotar su cupo (se usa el motor local)
CLOUD_MAX_TOKENS = 4096      # en la nube se pide menos: los planes gratuitos limitan los tokens de salida por minuto
MAX_TOKENS = 8192            # tope duro por llamada (un archivo grande cabe de sobra)
REASON_MAX_CHARS = 12000     # ~3000 tokens de razonamiento (~1 min): pasado eso responde sin razonar
EXTRA_ROUNDS = 20            # ampliación del margen de pasos cuando la tarea sigue avanzando
MAX_ROUNDS_HARD = 160        # tope de seguridad absoluto por orden
PROGRESS_WINDOW = 10         # pasos sin escribir/corregir archivos = la tarea está dando vueltas
MAX_FILE_CHARS = 80000       # ningún archivo se amplía por encima de esto (evita archivos inflados sin fin)
CHUNK_CHARS = 26000          # tope por llamada antes de llegar a MAX_TOKENS: se guarda y el modelo continúa
                             # (cortar antes desorienta al modelo y repite secciones al continuar)
GEN_MAX_SECONDS = 240        # ninguna llamada puede ocupar el motor más de 4 min

# Perfiles de trabajo: los modelos de 10B o más (o de la nube sin tamaño en el nombre) trabajan como agente completo:
# respuestas y archivos más largos, más pasos, más razonamiento y más contexto antes de compactar.
LARGE_MODEL_B = 10
PROFILES = {
    "normal": {"max_tokens": MAX_TOKENS, "chunk": CHUNK_CHARS, "file": MAX_FILE_CHARS, "parts": 3,
               "reason": REASON_MAX_CHARS, "gen": GEN_MAX_SECONDS, "hard": MAX_ROUNDS_HARD, "window": PROGRESS_WINDOW,
               "extra": EXTRA_ROUNDS, "ctx_ratio": 0.72, "reserve": 9000, "tool_chars": 1.0},
    "grande": {"max_tokens": 16384, "chunk": 52000, "file": 200000, "parts": 8,
               "reason": REASON_MAX_CHARS * 2, "gen": 600, "hard": 320, "window": 16,
               "extra": 30, "ctx_ratio": 0.80, "reserve": 20000, "tool_chars": 2.0},
}
_SIZE_RX = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*b(?![a-z])", re.I)


def model_size_b(name: str) -> float | None:
    """Miles de millones de parámetros según el nombre («Qwen3.5-9B» → 9, «Qwen3-30B-A3B» → 30)."""
    sizes = [float(x) for x in _SIZE_RX.findall(name or "")]
    return max(sizes) if sizes else None


def profile_for(e) -> dict:
    if e is None:
        return PROFILES["normal"]
    size = model_size_b(f"{e.model} {e.name if not e.local else ''}")
    if size is None:
        size = None if e.local else LARGE_MODEL_B        # nube sin tamaño en el nombre: modelo grande
    return PROFILES["grande" if size is not None and size >= LARGE_MODEL_B else "normal"]


TRUNCATED_NOTE = ("[Nota del sistema: tu última llamada a herramienta se cortó porque el contenido era demasiado largo "
                  "para una sola respuesta y no se guardó nada. Escribe por partes: máximo ~400 líneas por llamada. "
                  "Primera parte con write_file y el resto con append_file en llamadas sucesivas; separa CSS y JS en "
                  "archivos propios. Un documento de Office, con office_create y append=true. Continúa la tarea sin disculparte.]")


_ID_USE_RX = re.compile(r"""getElementById\(\s*['"]([\w-]+)['"]|querySelector(?:All)?\(\s*['"]#([\w-]+)['"]""")
_ID_DEF_RX = re.compile(r"""\bid\s*=\s*['"]([\w-]+)['"]""")


def check_html(text: str) -> list[str]:
    """Revisión rápida de una página escrita por el modelo: cierre del documento y elementos que el JS usa."""
    problems = []
    low = text.lower()
    if "<html" in low and "</html>" not in low:
        problems.append("el documento no está cerrado (faltan </body></html>)")
    elif low.count("</html>") > 1:
        problems.append(f"hay contenido duplicado: </html> aparece {low.count('</html>')} veces; elimina lo repetido después del primer </html>")
    used = {a or b for a, b in _ID_USE_RX.findall(text)}
    defined = set(_ID_DEF_RX.findall(text))
    created = set(re.findall(r"""\.id\s*=\s*['"]([\w-]+)['"]""", text))
    missing = sorted(used - defined - created)
    if missing:
        problems.append("el JavaScript usa elementos que no existen en el HTML: " + ", ".join(f"id=\"{m}\"" for m in missing[:8]))
    return problems


def review_file(path: str) -> list[str]:
    """Revisión automática de un archivo escrito por el modelo: estructura HTML y sintaxis real
    (php -l / node --check si están instalados; Python y JSON con el propio intérprete)."""
    import shutil
    import subprocess
    p = Path(path)
    if not p.exists():
        return []
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    ext = p.suffix.lower()
    probs: list[str] = []
    if ext in (".html", ".htm"):
        probs += check_html(text)
    elif ext == ".json":
        try:
            json.loads(text)
        except ValueError as e:
            probs.append(f"JSON inválido: {e}")
    elif ext == ".py":
        try:
            compile(text, str(p), "exec")
        except SyntaxError as e:
            probs.append(f"error de sintaxis en la línea {e.lineno}: {e.msg}")
    linter = {".php": ("php", "-l"), ".js": ("node", "--check"), ".mjs": ("node", "--check")}.get(ext)
    exe = None
    if linter:
        exe = shutil.which(linter[0])
        if not exe and linter[0] == "php":
            from ..tools.terminal import find_php
            exe = find_php()
    if linter and exe:
        try:
            r = subprocess.run([exe, linter[1], str(p)], capture_output=True, text=True, timeout=20,
                               encoding="utf-8", errors="replace", creationflags=0x08000000 if os.name == "nt" else 0)
            if r.returncode != 0:
                msg = " ".join((r.stderr or r.stdout).split())
                msg = msg.replace(str(p), p.name)
                probs.append("error de sintaxis: " + msg[:300])
        except (OSError, subprocess.TimeoutExpired):
            pass
    if ext in (".php", ".js", ".mjs", ".ts", ".py") and (why := code_degenerate(text)):
        if "líneas" in why:
            probs.append(f"lista repetitiva ({why}): recórtala dejando solo los valores reales y distintos")
        elif "casi idénticas" in why:
            probs.append(f"código repetitivo ({why}): sustitúyelas por una sola función con parámetros")
        else:
            probs.append(f"código repetido ({why}): elimina las definiciones duplicadas y deja una sola de cada función")
    scratch = bool(re.search(r"[\\/](_pruebas|tests?)[\\/]", path, re.I))  # scripts de prueba: sin exigir lógica real
    if ext in (".php", ".js", ".mjs", ".ts", ".py", ".java", ".cs") and not scratch:
        stubs = len(_STUB_RX.findall(text))
        fillers = [m.group(0).strip()[:50] for m in _FILLER_COMMENT_RX.finditer(text)]
        if stubs or fillers:
            what = []
            if stubs:
                what.append(f"{stubs} función(es) vacía(s) con solo un return")
            if fillers:
                what.append(f"{len(fillers)} comentario(s) de relleno en lugar de código (p. ej. «{fillers[0]}»)")
            probs.append("código sin implementar: " + "; ".join(what) + ". Escribe la lógica real y funcional "
                         "(consultas a la base de datos, validaciones, etc.)")
    if _SUMMARY_TEXT_RX.search(text):
        probs.append("contiene un resumen del historial en lugar de código (texto «[N caracteres, N líneas…]»); bórralo")
    return probs


# funciones-esqueleto: cuerpo con solo un comentario de relleno («// Lógica para…», «# TODO») y un return trivial
_STUB_RX = re.compile(
    r"(?:\{\s*(?://|#|/\*)\s*(?:l[oó]gica|implementar|implementaci[oó]n|todo\b|aqu[ií]\s+(?:va|ir[aá])|pendiente|"
    r"placeholder|c[oó]digo\s+(?:para|de|aqu[ií])|por\s+hacer|completar|your code|add logic)[^\n]*\n"
    r"\s*(?:\*/\s*)?(?:return\s*(?:true|false|null|none|\[\s*\]|array\(\s*\)|''|\"\"|0)?\s*;?\s*)?\}"
    r"|:\s*\n\s+(?:#\s*(?:todo|implementar|l[oó]gica)[^\n]*\n\s+)?pass\b)", re.I)

_FILLER_COMMENT_RX = re.compile(
    r"(?://|#|/\*)\s*(?:aqu[ií]\s+(?:se\s+)?(?:guardar[ií]a|ir[ií]a|insertar[ií]a|enviar[ií]a|va\s+la|ir[aá]\s+la)|"
    r"se\s+(?:guardar[ií]a|enviar[ií]a|procesar[ií]a)|por\s+implementar|l[oó]gica\s+(?:para|de|del)\b|"
    r"(?:datos|respuesta)\s+simulad[oa]s?|simular\b|todo\b:?|implementar\s+(?:aqu[ií]|luego|m[aá]s)|pendiente\s+de)"
    r"[^\n]*", re.I)

_SUMMARY_TEXT_RX = re.compile(r"\[\d[\d.,]* caracteres, \d+ l[ií]neas")


_DEF_RX = re.compile(r"(?:\bfunction\s+&?|\bdef\s+|\bclass\s+|\b(?:const|let|var)\s+)([A-Za-z_]\w{2,})\s*(?:=\s*(?:async\s*)?(?:function|\()|\()")


_FUNC_SPLIT_RX = re.compile(r"(?:\bfunction\s+&?|\bdef\s+)([A-Za-z_]\w*)\s*\([^)]*\)[^{:\n]*[{:]")
_STR_RX = re.compile(r"'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"")
# métodos que se repiten legítimamente en varias clases de un mismo archivo
_COMMON_METHODS = {"render", "init", "constructor", "get", "set", "handle", "run", "main", "tostring", "update", "delete",
                   "create", "index", "show", "store", "destroy", "edit", "save", "load", "validate", "execute", "process",
                   "setup", "teardown", "build", "draw", "start", "stop", "reset", "clear", "close", "open", "toarray", "tojson"}


COMPACT_TARGET = 0.6     # al compactar una orden se baja a este % del presupuesto (margen para varios pasos)


class Degenerate(Exception):
    """El modelo entró en bucle escribiendo código (funciones repetidas, bloques idénticos)."""


def code_degenerate(code: str) -> str | None:
    """Detecta código degenerado: la misma función definida 3+ veces o bloques largos repetidos."""
    from collections import Counter
    names = [n for n in _DEF_RX.findall(code) if not n.startswith("__") and n.lower() not in _COMMON_METHODS]
    dup = [(n, c) for n, c in Counter(names).most_common(3) if c >= 4]
    if dup:
        return ", ".join(f"{n} ×{c}" for n, c in dup)
    # variantes sin fin: muchas funciones con el MISMO cuerpo salvo nombres y textos (getFacturaXPrefix, getFacturaYPrefix...)
    bodies = Counter()
    first: dict[str, str] = {}
    for m in _FUNC_SPLIT_RX.finditer(code):
        body = code[m.end():m.end() + 500]
        body = body.split("\nfunction ", 1)[0].split("\ndef ", 1)[0]
        key = _STR_RX.sub('"', body)
        key = re.sub(r"\d+", "0", key)
        key = re.sub(r"\s+", " ", key).strip()
        if len(key) > 40:
            bodies[key] += 1
            first.setdefault(key, m.group(1))
    if bodies:
        key, n = bodies.most_common(1)[0]
        if n >= 12:
            return f"{n} funciones casi idénticas como {first[key]}"
    # listas sin fin: muchas líneas seguidas iguales salvo un número ('42' => 'X', '43' => 'X', ...)
    run, best, prev = 0, 0, None
    for line in code.splitlines():
        t = line.strip()
        if len(t) < 10:
            continue
        norm = re.sub(r"\d+", "0", t)
        run = run + 1 if norm == prev else 1
        prev = norm
        best = max(best, run)
    if best >= 20:
        return f"{best} líneas casi iguales seguidas"
    if len(code) > 3000:
        tail = code[-300:]
        if len(set(tail)) > 10 and code[-9000:-300].count(tail) >= 2:
            return "bloques de código idénticos repetidos"
    return None


def lenient_json(raw: str) -> dict | None:
    """Repara argumentos JSON típicos de modelos pequeños: rutas de Windows con barras sin escapar, comas finales y
    cierres que faltan. Devuelve el dict o None si no hay forma."""
    if not raw or not raw.strip():
        return None

    def attempt(text: str) -> dict | None:
        text = re.sub(r",\s*([}\]])", r"\1", text)
        for tail in ("", '"}', "}", '"}}', "]}"):
            try:
                v = json.loads(text + tail)
                return v if isinstance(v, dict) else None
            except ValueError:
                continue
        return None

    s = raw.strip()
    looks_unescaped_path = re.search(r"[A-Za-z]:\\(?!\\)", s) is not None
    v = None if looks_unescaped_path else attempt(s)   # 1) solo cierres y comas (rutas ya bien escapadas)
    if v is not None:
        return v
    # 2) rutas de Windows (C:\..., \\servidor\...): toda barra suelta es literal (\t de C:\temp NO es tabulador)
    def fix_path(m: re.Match) -> str:
        return re.sub(r"(?<!\\)\\(?!\\)", r"\\\\", m.group(0))
    s2 = re.sub(r'(?:[A-Za-z]:|\\\\)\\[^"\n]*', fix_path, s)
    s2 = re.sub(r'(?<!\\)\\(?![\\/"bfnrtu])', r"\\\\", s2)   # 3) resto de barras sueltas no válidas
    return attempt(s2)


def is_looping(text: str, chunk: int = 100) -> bool:
    """True si el final del texto ya se repitió literalmente ≥2 veces poco antes (modelo en bucle)."""
    if len(text) < chunk * 4:
        return False
    tail = text[-chunk:]
    if len(set(tail)) < 4:          # «.......» o «aaaa» repetido
        return text[-chunk * 4:].count(tail[0]) > chunk * 3.5
    return text[-4000:-chunk].count(tail) >= 2

_CONTINUE_RX = re.compile(r"\b(contin[uú]\w*|retom\w*|seguimos|sigue|reanud\w*|lo que falta)", re.I)
# Respuesta que ANUNCIA una acción («Voy a crear…», «Empezaré con…») sin haber llamado a ninguna herramienta
_PROMISE_RX = re.compile(r"\b(voy a|vamos a|crear[eé]|proceder[eé]|empezar[eé]|comenzar[eé]|reestructurar[eé]|"
                         r"escribir[eé]|har[eé]|proced[oa] a|ahora (creo|escribo|hago|reviso))\b", re.I)
_NEXT_STEP_RX = re.compile(r"\b(voy a|vamos a|ahora (voy|creo|escribo|hago|reviso|corrijo|compruebo|verifico)|"
                           r"proced[oa] a|(corrijo|reviso|compruebo|verifico|leo|arreglo|edito|elimino|quito|"
                           r"busco|pruebo)(?=[\s:.,]|$))", re.I)


def _midtask_promise(content: str) -> bool:
    """Respuesta corta que solo anuncia el siguiente paso («Voy a verificar cómo…:», «Corrijo:»)."""
    text = content.strip()
    if not text or len(text) > 500:
        return False
    tail = text[-220:]
    return text.endswith(":") or bool(_NEXT_STEP_RX.search(tail) and not text.endswith("?"))


# Órdenes que siguen un proyecto en curso (se le recuerda su estructura)
_PROJECT_RX = re.compile(r"\b(contin[uú]|sigue|seguir|falta|faltante|procede|proyecto|m[oó]dulo|archivo|estructura|"
                         r"corrig|revisa|arregla|termina|complet)", re.I)
# Proyectos de varios archivos (no un script suelto): exigen definir la estructura antes de programar
_BIG_PROJECT_RX = re.compile(r"\b(aplicaci[oó]n|app(?!\.)|sitio|dashboard|panel|portal)\b", re.I)
_STRONG_PROJECT_RX = re.compile(r"\b(proyecto|sistema|erp|crm|plataforma|tienda)\b", re.I)
_FILE_MENTION_RX = re.compile(r"\b[\w-]+\.(?:php|html?|css|js|mjs|ts|tsx|jsx|py|json|md|sql|java|cs|go|rs|vue)\b", re.I)
# Órdenes de construir código/proyectos: necesitan sitio en el contexto para escribir archivos largos
_BUILD_RX = re.compile(r"\b(crea|crear|desarroll|program|constru|genera|haz|escrib)\w*\b.{0,80}\b(código|codigo|app|aplicaci|"
                       r"página|pagina|web|panel|dashboard|erp|sistema|proyecto|script|api|juego|sitio|html|php|landing)", re.I | re.S)
# Verbos y palabras que indican una TAREA (merece razonar); el resto es conversación (respuesta directa y rápida)
_TASK_RX = re.compile(r"\b(crea|crear|escrib|program|código|codigo|script|archivo|carpeta|busca|buscar|investiga|ejecut|"
                      r"instal|abre|abrir|cierra|analiz|explica|compar|calcul|corrig|depur|arregl|refactor|diseña|"
                      r"planific|resume|traduc|captur|pantalla|comando|terminal|powershell|descarg|configur|optimiz|"
                      r"error|fallo|bug|test|prueba|instala|actualiza|borra|elimina|mueve|copia|renombra|lista|"
                      r"cuánto|cuanto|por qué|porque|cómo funciona|como funciona|paso a paso)", re.I)


# Muletillas de «estado» que algunos modelos pequeños repiten al empezar cada respuesta
_FILLER_RX = re.compile(r"^\s*¡?(?:permiso|acceso|autorizaci[oó]n|solicitud|orden|petici[oó]n)\s+"
                        r"(?:concedid|otorgad|autorizad|aceptad|aprobad|recibid|confirmad)[oa]s?"
                        r"[\s,.!:;—-]*(?:señor[\s,.!:;—-]*)?", re.I)


_FILLER_SENTENCE_RX = re.compile(r"^\s*¡?(?:permiso|acceso|autorizaci[oó]n)\s+(?:concedid|otorgad|autorizad)[oa]s?"
                                 r"[^.!?\n]{0,60}[.!?]+\s*", re.I)


def scrub_filler(text: str) -> str:
    """Quita «Permiso concedido, señor.» / «Permiso concedido para diagnosticar.» del inicio de un texto o línea."""
    out = _FILLER_SENTENCE_RX.sub("", text, count=1)
    if out == text:
        out = _FILLER_RX.sub("", text, count=1)
    if out != text and out:
        out = out[0].upper() + out[1:]
    return out


class LineFilter:
    """Limpia muletillas al inicio de CADA línea mientras el texto llega en streaming (antes solo el principio
    de la respuesta: «Permiso concedido…» se colaba en mitad del texto)."""

    def __init__(self):
        self.pend = ""
        self.line_ok = False
        self.first = True

    def feed(self, piece: str) -> str:
        self.pend += piece
        out = ""
        while self.pend:
            if self.line_ok:
                i = self.pend.find("\n")
                if i < 0:
                    out, self.pend = out + self.pend, ""
                    break
                out, self.pend, self.line_ok = out + self.pend[:i + 1], self.pend[i + 1:], False
                continue
            i = self.pend.find("\n")
            cand = self.pend if i < 0 else self.pend[:i + 1]
            if i < 0 and len(cand) < 45 and not re.search(r"[.!?]\s*\S", cand):
                break                      # inicio de línea aún corto: se espera un poco más
            out += self._clean(cand)
            self.pend = self.pend[len(cand):]
            self.line_ok = i < 0
        return out

    def flush(self) -> str:
        rest, self.pend = self.pend, ""
        return rest if self.line_ok else self._clean(rest)

    def _clean(self, text: str) -> str:
        out = scrub_filler(text) if text.strip() else text
        if self.first and out.strip():
            out = out.lstrip("\n")
            self.first = False
        return out


def wants_reasoning(text: str, mode: str = "auto") -> bool:
    """¿Debe el modelo razonar antes de responder? En «auto», solo para tareas (no para saludos o charla)."""
    if mode == "siempre":
        return True
    if mode == "nunca":
        return False
    t = text.strip()
    return len(t) > 140 or bool(_TASK_RX.search(t))


class ContextOverflow(Exception):
    """El prompt supera el contexto del modelo."""


class Runaway(Exception):
    """El modelo se desbocó razonando (bucle o razonamiento interminable) sin responder."""


class RateLimited(Exception):
    """El proveedor en la nube aplicó un límite de uso (429)."""
    def __init__(self, msg: str, retry_after: float | None = None):
        super().__init__(msg)
        self.retry_after = retry_after


class ToolCallTruncated(Exception):
    """La llamada a una herramienta se cortó (demasiado larga) y el motor no pudo leer sus argumentos."""


class NoVision(Exception):
    """El modelo no acepta imágenes."""


class NeuralRouter:
    def __init__(self) -> None:
        self.engines: list[Engine] = config.engine_cascade()
        self.forced: str | None = None          # clave de motor forzado, o None = cascada
        self.active: Engine | None = None
        self.history: list[dict] = []
        self.supports_tools: dict[str, bool] = {}
        self._lock = asyncio.Lock()
        self._clients: dict[int, httpx.AsyncClient] = {}
        self._last_probe = 0.0
        # Gancho para la voz en streaming: recibe cada fragmento de texto que genera el modelo
        self.on_delta = None
        self._abort = False       # una orden nueva interrumpe la generación en curso
        self._unreviewed: set[str] = set()   # archivos escritos aún sin revisar (también de turnos interrumpidos)
        self._half_written: dict[str, tuple[str, float]] = {}   # archivos troceados sin terminar (de cualquier turno)

    @property
    def _client(self) -> httpx.AsyncClient:
        """Un cliente HTTP por bucle de eventos (las conexiones abiertas no pueden cruzar de bucle)."""
        loop = asyncio.get_running_loop()
        c = self._clients.get(id(loop))
        if c is None or c.is_closed:
            self._clients = {k: v for k, v in self._clients.items() if not v.is_closed}
            c = self._clients[id(loop)] = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5))
        return c

    # ------------------------------------------------------------------ motores
    async def _probe(self, e: Engine) -> bool:
        if not e.local:
            return bool(e.api_key)
        try:
            r = await self._client.get(f"{e.base_url}/models", timeout=1.5)
            if r.status_code != 200:
                return False
            if not e.model:
                data = r.json().get("data") or []
                if data:
                    e.model = data[0].get("id", "")
            return True
        except (httpx.HTTPError, ValueError):
            return False

    async def detect(self, announce: bool = True) -> Engine | None:
        candidates = [e for e in self.engines if e.key == self.forced] if self.forced else self.engines
        found = None
        for e in candidates:
            if await self._probe(e):
                found = e
                break
        changed = (found is not self.active)
        self.active = found
        self._last_probe = time.monotonic()
        if announce or changed:
            await self.announce()
        return found

    async def announce(self) -> None:
        e = self.active
        await hub.emit(
            "engine",
            key=e.key if e else (self.forced or "auto"),
            name=e.name if e else "Ningún motor",
            model=e.model if e else "—",
            url=e.base_url if e else "",
            online=bool(e),
            forced=bool(self.forced),
        )

    async def set_engine(self, key: str) -> str:
        key = key.strip().lower()
        for k, aliases in ENGINE_ALIASES.items():
            if key == k or key in aliases:
                key = k
                break
        if key == "auto":
            self.forced = None
        elif any(e.key == key for e in self.engines):
            self.forced = key
        else:
            if key == "cloud":
                return ("La nube no está configurada, señor. Ábrala en ⚙ Configuración → NUBE (API): elija el proveedor, "
                        "ponga su clave, cargue los modelos y active «Usar la nube».")
            return f"No conozco el motor «{key}» o no está configurado."
        e = await self.detect()
        if e:
            return f"Motor neuronal conmutado a {e.name} ({e.model or 'modelo por defecto'})."
        return f"He fijado «{key}», pero no responde. Compruebe que el servidor está en marcha."

    # ------------------------------------------------------------------ conversación
    def interrupt(self) -> bool:
        """Corta la respuesta en curso (si la hay) para atender una orden nueva. Devuelve si había una."""
        if self._lock.locked():
            self._abort = True
            try:                                  # un comando en marcha (script colgado, servidor...) también se detiene
                from ..tools.terminal import cancel_running
                cancel_running()
            except Exception as e:
                log.warning("No se pudo detener el comando en curso: %s", e)
            return True
        return False

    def _learn_cloud_ctx(self, e: Engine, err: str) -> None:
        """Tras un rechazo por tamaño (413 / «request too large»), ajusta el contexto de ese modelo de la nube: al límite
        que indique el proveedor («Limit 6000») o al 60 % de lo que se envió."""
        self._cloud_ctx = getattr(self, "_cloud_ctx", {})
        key = (e.base_url, e.model)
        m = re.search(r"limit[^0-9]{0,12}(\d{3,7})", err.lower())
        cap = self._cloud_cap(e) or 0
        if m:
            new = int(int(m.group(1)) * 0.85) - cap        # el límite por minuto incluye también la respuesta
        else:
            new = int(self._ctx_tokens(e) * 0.6)
        new = max(2048, new)
        if new < self._ctx_tokens(e):
            self._cloud_ctx[key] = new
            log.warning("Nube %s: contexto ajustado a ~%d tokens tras un rechazo por tamaño", e.model, new)

    def _cloud_cap(self, e: Engine) -> int:
        """Tope de respuesta de la nube para ESE proveedor/modelo: su máximo publicado; 0 = no enviar tope (el proveedor
        aplica el suyo). Si el proveedor impone un límite menor, se ajusta a él. Se olvida al cambiar de modelo."""
        key = (e.base_url, e.model)
        if getattr(self, "_cloud_cap_key", None) != key:
            self._cloud_cap_key = key
            self._cloud_max = e.max_output or (8192 if "anthropic.com" in e.base_url else 0)   # Anthropic exige un tope
        return self._cloud_max

    def reload_engines(self) -> None:
        """Rehace la cascada de motores (p. ej. al configurar la nube) conservando el modelo cargado en ik_llama."""
        old = {e.key: e for e in self.engines}
        self.engines = config.engine_cascade()
        for e in self.engines:
            if e.key in old and e.local and old[e.key].model:
                e.model = old[e.key].model
        if self.active and self.active.key == "cloud":
            self.active = next((e for e in self.engines if e.key == "cloud"), None)
        if self.forced == "cloud" and not any(e.key == "cloud" for e in self.engines):
            self.forced = None

    def reset(self) -> None:
        """Nueva conversación (lo anterior queda archivado en la memoria)."""
        self.history.clear()
        self._cmark = -1              # marca de compactación (índices del historial): se reinicia
        self._rw, self._rw_time = {}, {}   # conversación nueva: se olvida lo reescrito
        memory.new_session()

    def restore(self) -> int:
        """Al abrir Ultron: recupera la conversación reciente guardada (también tras un cierre inesperado)."""
        msgs = memory.recent_conversation(24)
        self.history = [{"role": m["role"], "content": m["content"]} for m in msgs]
        self._cmark = -1              # marca de compactación (índices del historial): se reinicia
        while self.history and self.history[0]["role"] != "user":
            self.history.pop(0)
        return len(self.history)

    def _ctx_tokens(self, e: Engine) -> int:
        if e.key == "ik_llama":
            from .. import settings
            from .llm_server import manager as ik
            return int(ik.ctx_active or settings.section("ik_llama").get("ctx_size") or 8192)
        if e.local:
            return 32768
        # nube: el contexto que publica el modelo, limitado por lo que el proveedor haya aceptado de verdad
        base = e.ctx or 128000
        learned = getattr(self, "_cloud_ctx", {}).get((e.base_url, e.model))
        return min(base, learned) if learned else base

    def _cpt(self, e: Engine) -> float:
        """Caracteres por token medidos con este motor (se calibra con lo que el motor dice haber leído)."""
        return getattr(self, "_cpt_by", {}).get(e.key, 3.0)

    def _calibrate(self, e: Engine, chars: int, tokens: int) -> None:
        if tokens > 500 and chars > 0:
            self._cpt_by = getattr(self, "_cpt_by", {})
            ratio = chars / tokens
            if not 1.8 <= ratio <= 4.5:
                return          # medición no fiable (p. ej. el motor reutilizó la caché y solo contó tokens nuevos)
            old = self._cpt_by.get(e.key)
            self._cpt_by[e.key] = round(ratio if old is None else old * 0.6 + ratio * 0.4, 3)

    @staticmethod
    def _msg_size(m: dict, cpt: float) -> int:
        c = m.get("content")
        if isinstance(c, list):      # imágenes: su coste real en tokens (~1500 cada una a 1024 px)
            text = sum(len(p.get("text", "")) for p in c if p.get("type") == "text")
            return text + int(1500 * cpt) * sum(1 for p in c if p.get("type") == "image_url")
        return len(json.dumps(m, ensure_ascii=False))

    def _messages(self, e: Engine, turn_start: int, shrink: float = 1.0) -> list[dict]:
        """Prompt dentro del presupuesto de contexto del motor.

        * system estable (caché de prefijo),
        * capturas de pantalla solo del turno actual,
        * se descartan los mensajes más antiguos hasta caber, sin cortar bloques de herramientas,
        * si lo acumulado DENTRO de la orden no cabe, se recortan las salidas antiguas de herramientas.
        """
        sys_msg = {"role": "system", "content": build_system_prompt()}
        tools_chars = len(json.dumps(tools.schemas(), ensure_ascii=False)) if self.supports_tools.get(e.key, True) else 0
        cpt = self._cpt(e)
        # margen: el prompt no pasa del 72 % del contexto (el resto, para la respuesta y errores de estimación)
        budget = int(self._ctx_tokens(e) * profile_for(e)["ctx_ratio"] * shrink * cpt) - len(sys_msg["content"]) - tools_chars
        budget = max(budget, int(self._ctx_tokens(e) * cpt * 0.1))   # nunca negativo (contexto diminuto frente a las instrucciones)
        out: list[tuple[int, dict]] = []
        used = 0
        for idx in range(len(self.history) - 1, -1, -1):
            m = self.history[idx]
            if isinstance(m.get("content"), list) and idx < turn_start:
                m = {"role": m["role"], "content": "[captura de pantalla anterior omitida]"}
            if m.get("tool_calls"):
                m = _compact_tool_calls(m)
            size = self._msg_size(m, cpt)
            if out and used + size > budget and idx < turn_start:
                break
            out.append((idx, m))
            used += size
        out.reverse()
        if used > budget:
            out, used = self._compact_turn(out, used, budget, cpt)
        msgs = [m for _, m in out]
        while msgs and msgs[0].get("role") in ("tool", "assistant"):
            msgs.pop(0)   # el historial debe empezar en un mensaje del usuario
        self._last_chars = len(sys_msg["content"]) + tools_chars + sum(self._msg_size(m, cpt) for m in msgs)
        return [sys_msg, *msgs]

    def _compact_turn(self, out: list[tuple[int, dict]], used: int, budget: int, cpt: float):
        """Recorta lo acumulado dentro de la orden (de lo más antiguo a lo más reciente) hasta caber: primero salidas
        de herramientas, luego textos largos del asistente, imágenes antiguas y, en último caso, pasos enteros.
        Los 4 últimos mensajes quedan intactos. Trabaja sobre copias: el historial real no se toca.

        Caché del motor: recortar «justo hasta caber» cambiaría el principio del prompt en cada paso y el motor
        tendría que releerlo entero. Por eso se recorta con margen (COMPACT_TARGET del presupuesto) y después se repite
        exactamente el mismo recorte (hasta la marca) mientras quepa: el prefijo no cambia durante muchos pasos."""
        mark = getattr(self, "_cmark", -1)
        if mark >= 0:
            out, used, _ = self._compact_pass(out, used, 0, cpt, upto=mark)
            if used <= budget:
                return out, used
        before = used
        # margen amplio (60 %): con lecturas grandes seguidas (auditorías) un margen corto obligaba a recompactar en
        # cada paso, y cada recompactación cambia el principio del prompt → el motor lo relee entero (~30 s)
        out, used, last = self._compact_pass(out, used, int(budget * COMPACT_TARGET), cpt, upto=None)
        self._cmark = max(mark, last)
        log.info("Compacto la orden para caber: %d → %d caracteres (presupuesto %d)", before, used, budget)
        if used > budget:
            log.warning("La orden sigue sin caber tras compactar (%d > %d caracteres)", used, budget)
        return out, used

    def _compact_pass(self, out: list[tuple[int, dict]], used: int, target: int, cpt: float, upto: int | None):
        """Una compactación: con upto=None recorta hasta bajar de target; con upto=N repite el recorte de todo lo que
        llega hasta el mensaje N del historial. Devuelve (out, used, último índice del historial tocado)."""
        keep_tail = 4
        n = len(out)
        last = -1

        def done() -> bool:
            return upto is None and used <= target

        for pass_kind in ("tool", "assistant", "image"):
            for i in range(max(0, n - keep_tail)):
                if done():
                    return out, used, last
                idx, m = out[i]
                if upto is not None and idx > upto:
                    break
                before = self._msg_size(m, cpt)
                c = m.get("content")
                if pass_kind == "tool" and m.get("role") == "tool" and isinstance(c, str) and len(c) > 900:
                    m = {**m, "content": c[:500] + f"\n…[salida recortada para caber en el contexto: {len(c)} caracteres; "
                                                   "vuelve a leer o ejecutar si necesitas el detalle]…\n" + c[-200:]}
                elif pass_kind == "assistant" and m.get("role") == "assistant" and isinstance(c, str) and len(c) > 800:
                    m = {**m, "content": c[:500] + "…[recortado]"}
                elif pass_kind == "image" and isinstance(c, list):
                    texts = [p.get("text", "") for p in c if p.get("type") == "text"]
                    m = {**m, "content": "\n".join(texts) + "\n[imagen anterior omitida para caber en el contexto]"}
                else:
                    continue
                out[i] = (idx, m)
                used -= before - self._msg_size(m, cpt)
                last = max(last, idx)
        # último recurso: omitir los pasos más antiguos de la orden (llamada + su resultado, siempre juntos)
        dropped = 0
        while not done():
            first_user = next((i for i, (_, m) in enumerate(out) if m.get("role") == "user"), None)
            if first_user is None:
                break
            j = next((i for i in range(first_user + 1, len(out) - keep_tail)
                      if out[i][1].get("role") == "assistant" and out[i][1].get("tool_calls")), None)
            if j is None or (upto is not None and out[j][0] > upto):
                break
            ids = {tc.get("id") for tc in out[j][1]["tool_calls"]}
            k = j + 1
            while k < len(out) and out[k][1].get("role") == "tool" and out[k][1].get("tool_call_id") in ids:
                k += 1
            used -= sum(self._msg_size(m, cpt) for _, m in out[j:k])
            last = max(last, out[k - 1][0])
            del out[j:k]
            dropped += 1
        if dropped:
            fu = next(i for i, (_, m) in enumerate(out) if m.get("role") == "user")
            idx, m = out[fu]
            note = f"\n[Nota del sistema: por espacio se omitieron {dropped} pasos anteriores de esta orden; lo ya escrito está en disco.]"
            if isinstance(m.get("content"), str):
                out[fu] = (idx, {**m, "content": m["content"] + note})
            if upto is None:
                log.info("Contexto: omitidos %d pasos antiguos de la orden para caber", dropped)
        return out, used, last

    async def handle(self, user_text: str, images: list[str] | None = None) -> str:
        """Procesa una orden del usuario de principio a fin. Devuelve la respuesta final."""
        async with self._lock:
            self._abort = False
            tools.DENIED.clear()          # los rechazos valen para la orden en curso
            # comando directo de conmutación de motor ("usa ollama", "cambia a lm studio")
            low = user_text.lower()
            if any(w in low for w in ("usa ", "cambia a", "conmuta", "motor ")):
                for k, aliases in ENGINE_ALIASES.items():
                    if any(a in low for a in aliases) and len(low) < 60:
                        msg = await self.set_engine(k)
                        await hub.emit("chat", text=msg)
                        return msg

            from .llm_server import manager as ik
            if ik.status == "loading":   # cambio de modelo en curso: esperar en vez de fallar
                await hub.action("Esperando a que el modelo termine de cargar…")
                await hub.set_state("thinking")
                await ik.wait_ready()
                await self.detect(announce=False)
            if not self.active or time.monotonic() - self._last_probe > 60:
                await self.detect(announce=False)
            if not self.active:
                msg = ("Me temo que no encuentro ningún motor neuronal en línea, señor. Cargue un modelo en ⚙, arranque "
                       "LM Studio u Ollama, o configure una clave de API en la nube.")
                await hub.emit("chat", text=msg)
                await hub.set_state("idle")
                return msg

            from .. import settings as _settings
            self.think = wants_reasoning(user_text, _settings.section("general").get("reasoning", "auto"))
            mems = await asyncio.to_thread(memory.relevant, user_text, 5)
            turn_start = len(self.history)
            self._cmark = -1              # marca de compactación (índices del historial): se reinicia
            from . import project
            plan = project.capture(user_text)
            if plan:
                _, missing = project.status(plan)
                await hub.action(f"Estructura del proyecto {plan['root']} guardada: {len(plan['files'])} archivos en "
                                 f"{len(plan['dirs'])} carpetas")
            elif _PROJECT_RX.search(user_text) or _BUILD_RX.search(user_text):
                plan = project.load()
            note = project.context_note(plan) if plan else ""
            self._maps_shown: dict[str, int] = {}
            if plan:
                pmap = await asyncio.to_thread(self._project_map, project.project_dir(plan))
                if pmap:
                    self._maps_shown[str(Path(project.project_dir(plan))).lower()] = 0
                    note += ("[Lo que YA existe en el proyecto (úsalo con estos nombres exactos; lo nuevo debe seguir la "
                             "misma lógica, la misma conexión a la base de datos, las mismas tablas y columnas):\n" + pmap + "]\n")
            if memory.is_recall(user_text):
                continuing = bool(_CONTINUE_RX.search(user_text))
                if continuing:
                    # «continúa»: solo lo último que se hizo (y, si hay proyecto en curso, solo lo de ese proyecto);
                    # inyectar actividades viejas hacía que el modelo mezclara tareas
                    acts = await asyncio.to_thread(memory.recent_activities, 4)
                    if plan:
                        keys = {plan["root"].lower(), Path(project.project_dir(plan)).name.lower()}
                        acts = [a for a in acts if any(k in a.lower() for k in keys)][-2:]
                    else:
                        acts = acts[-1:]
                else:                       # «¿qué estuvimos haciendo?»: las últimas actividades reales
                    acts = await asyncio.to_thread(memory.recent_activities, 6)
                    self.think = True
                mems = list(dict.fromkeys(acts + mems))
            # proyecto nuevo sin estructura: primero ESTRUCTURA.md (lo exige el sistema, no solo la instrucción)
            self._needs_structure = bool(
                not plan and _BUILD_RX.search(user_text) and not _PROJECT_RX.search(user_text[:40])
                and (_STRONG_PROJECT_RX.search(user_text)
                     or (_BIG_PROJECT_RX.search(user_text) and not _FILE_MENTION_RX.search(user_text))))
            if self._needs_structure:
                note += ("[Nota del sistema: proyecto nuevo sin una estructura clara. Paso 1 obligatorio: diseña una estructura "
                         "ordenada y profesional (respetando lo que el señor sí haya indicado sobre carpetas o archivos) y escríbela como árbol (├── └──, con la carpeta raíz del proyecto) en "
                         "ESTRUCTURA.md dentro de la carpeta del proyecto. Después crea cada archivo en su ruta.]\n")
            # estilo pedido (p. ej. «dashboard moderno tipo Bootstrap»): se guarda y se recuerda en cada orden del proyecto
            style = project.extract_style(user_text) if (_BUILD_RX.search(user_text) or plan) else None
            if style:
                await asyncio.to_thread(project.save_style, style)
            elif self._needs_structure:
                await asyncio.to_thread(lambda: project.STYLE_FILE.unlink(missing_ok=True))   # proyecto nuevo sin estilo
            if style or plan or _PROJECT_RX.search(user_text):
                note += project.style_note(style)
            gone = await asyncio.to_thread(self._gone_paths)
            if gone:
                note += ("[Nota del sistema: estas rutas que aparecen en la conversación anterior YA NO EXISTEN (el señor "
                         "las borró o movió): " + ", ".join(gone) + ". No hables de ellas como si existieran; si hacen "
                         "falta, compruébalo con list_dir.]\n")
            text_part = user_context(mems) + note + user_text
            if images:     # imágenes pegadas en el HUD: van al modelo con visión junto con la orden
                from .llm_server import manager as ik
                slow = " (la visión va en la CPU: puede tardar un minuto por imagen)" if "--no-mmproj-offload" in " ".join(ik.logs) else ""
                await hub.action(f"Analizando {len(images)} imagen{'es' if len(images) > 1 else ''} adjunta"
                                 f"{'s' if len(images) > 1 else ''}{slow}")
                self.history.append({"role": "user", "content": [
                    {"type": "text", "text": text_part},
                    *({"type": "image_url", "image_url": {"url": u}} for u in images)]})
            else:
                self.history.append({"role": "user", "content": text_part})
            logged = user_text + (f" [{len(images)} imagen(es) adjunta(s)]" if images else "")
            await asyncio.to_thread(memory.log_message, "user", logged)   # guardado al momento
            self.actions: list[str] = []
            await hub.set_state("thinking")
            await self._fit_context(user_text, extra=1600 * len(images or []))
            try:
                answer = await self._agent_loop(turn_start)
            except (ContextOverflow, NoVision) as e:
                answer = f"No he podido completar la orden: la conversación no cabe en el contexto del modelo ({str(e)[:120]}). Pruebe a reiniciar el núcleo o a aumentar el contexto."
                await hub.emit("error", text=answer)
            except ToolCallTruncated:
                answer = ("No pude escribir el archivo: el contenido es demasiado largo para el modelo incluso por partes. "
                          "Pruebe a pedirlo por módulos (por ejemplo, primero la base de datos y luego cada pantalla), señor.")
                await hub.emit("error", text=answer)
            except httpx.HTTPError as e:
                log.exception("Fallo del motor")
                self.active = None
                detail = str(e)[:240]
                if isinstance(e, httpx.HTTPStatusError):
                    answer = f"El motor devolvió un error y no pude completar la orden, señor: {detail}"
                else:
                    answer = f"El motor neuronal ha dejado de responder ({type(e).__name__}: {detail}). Lo vuelvo a buscar en la próxima orden."
                await hub.emit("error", text=answer)
            await self._remember_turn(user_text, answer)
            return answer

    def _note_action(self, name: str, raw_args, result) -> None:
        """Apunta lo que se HIZO (para el registro automático de actividades)."""
        if name.startswith("memory_") or (isinstance(result, dict) and (result.get("cancelled") or result.get("error"))):
            return
        try:
            args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
        except ValueError:
            args = {}
        t = tools.REGISTRY.get(name)
        label = tools.last_label or (t.describe(args) if t and t.describe else name)
        self.actions = getattr(self, "actions", [])
        self.actions.append(label.replace("`", ""))

    async def _place_in_structure(self, tc: dict) -> None:
        """Un archivo de la estructura del proyecto que el modelo escribe fuera de su sitio se coloca en su ruta."""
        name = tc["function"]["name"]
        reads = ("read_file", "replace_lines", "list_dir", "check_code", "search_code", "test_web", "view_web")
        if name not in ("write_file", "append_file", "edit_file") + reads:
            return
        try:
            args = json.loads(tc["function"]["arguments"] or "{}")
        except ValueError:
            return
        from . import project
        if name in reads:   # leer en una carpeta del proyecto mal escrita («servicio-tecnica»): se lee en la real
            new = project.fix_root(args.get("path", "")) if isinstance(args.get("path"), str) else None
            if new and Path(new).exists():
                log.info("Carpeta del proyecto mal escrita: %s → %s", args.get("path"), new)
                args["path"] = new
                tc["function"]["arguments"] = json.dumps(args, ensure_ascii=False)
            return
        new = project.redirect(args.get("path", ""))
        if not new or (name == "edit_file" and not Path(new).exists()):
            return
        log.info("Estructura: %s → %s", args.get("path"), new)
        await hub.action(f"Coloco {Path(new).name} en su sitio de la estructura: {Path(new).parent.name}/")
        args["path"] = new
        tc["function"]["arguments"] = json.dumps(args, ensure_ascii=False)

    _BUILD_EXT = (".cs", ".go", ".rs", ".ts", ".tsx", ".java", ".kt", ".dart", ".c", ".cpp", ".h", ".hpp", ".fs", ".vb")

    def _build_issues(self, paths) -> tuple[str, list[str]] | None:
        """Compilación de comprobación del proyecto si se escribió código de un lenguaje compilado."""
        code = [Path(p) for p in paths if str(p).lower().endswith(self._BUILD_EXT) and Path(p).exists()]
        if not code:
            return None
        root = self._project_root_of(code[0]) or code[0].parent
        try:
            from ..tools import builder
            kind = builder.detect(root)
            if kind in (None, "php", "web", "python"):
                return None
            r = builder.build(root, "check", timeout=300)
        except Exception as ex:
            log.debug("Compilación de comprobación falló: %s", ex)
            return None
        if r.get("ok") or "instalar" in r or not r.get("errores"):
            return None              # bien, o faltan herramientas (el modelo lo verá si llama a build_project)
        return kind, r["errores"][:15]

    def _web_issues(self, paths) -> tuple[list[str], list[str]] | None:
        """Prueba real de la web PHP tocada en esta orden (solo si se escribieron archivos PHP)."""
        php = [Path(p) for p in paths if str(p).lower().endswith(".php") and Path(p).exists()]
        if not php:
            return None
        root = self._project_root_of(php[0]) or php[0].parent
        try:
            from ..tools.terminal import find_php
            from ..tools.web_check import web_test_project
            if not find_php():
                return None
            r = web_test_project(root, timeout=12)
        except Exception as ex:
            log.debug("Prueba de la web falló: %s", ex)
            return None
        errs = [x for x in r.get("errores", []) if "no responde" not in x][:12]
        hints = r.get("consejo", [])
        if errs and hints and all("MySQL" in h for h in hints) and all("2002" in x or "refused" in x.lower() or
                                                                         "no connection" in x.lower() for x in errs):
            return None if getattr(self, "_db_down_told", False) else (setattr(self, "_db_down_told", True) or (errs[:2], hints))
        return (errs, hints) if errs else None

    def _gone_paths(self) -> list[str]:
        """Carpetas o archivos citados en la conversación reciente que ya no existen (la carpeta más alta que falta)."""
        from ..tools.memory import _ABS_PATH_RX
        out: list[str] = []
        for m in self.history[-40:]:
            c = m.get("content")
            if not isinstance(c, str):
                continue
            for raw in _ABS_PATH_RX.findall(c):
                p = Path(raw.rstrip(".\\/`*"))
                if p.exists() or len(p.parts) < 3:
                    continue
                top = p
                while not top.parent.exists() and len(top.parent.parts) > 2:
                    top = top.parent
                if not top.parent.exists():
                    continue                      # unidad o carpeta raíz inexistente: no es un borrado
                t = str(top)
                if t not in out:
                    out.append(t)
        return out[:6]

    @staticmethod
    def _cross_issues(paths) -> list[str]:
        """Problemas entre archivos que afectan a los archivos web escritos en esta orden."""
        from ..tools.web_check import cross_check
        web = [Path(p) for p in paths if str(p).lower().endswith((".php", ".html", ".htm", ".js", ".css"))
               and Path(p).exists()]
        if not web:
            return []
        try:
            from . import project
            plan = project.load()
            root = Path(plan["dir"]) if plan and plan.get("dir") else None
        except Exception:
            root = None
        if not root or not all(root in w.parents for w in web):
            root = Path(os.path.commonpath([str(w.parent) for w in web]))
        if len(root.parts) <= 2:            # nunca recorrer una unidad entera
            return []
        try:
            from . import project
            style = [x for w in web for x in project.style_problems(w)]
            return style[:6] + cross_check(root, only={str(w) for w in web}, limit=12)
        except Exception as ex:
            log.debug("Revisión entre archivos falló: %s", ex)
            return []

    def _limit_summary(self, rounds: int, stuck: bool = False) -> str:
        """Aviso al llegar al límite de pasos: qué se hizo, qué falta y cómo seguir."""
        acts = [a for a in getattr(self, "actions", []) if not a.startswith(("Leyendo", "list_dir", "Buscando"))]
        seen, uniq = set(), []
        for a in acts:
            if a not in seen:
                seen.add(a)
                uniq.append(a)
        msg = (f"Me detengo tras {rounds} pasos, señor: los últimos {profile_for(self.active)['window']} no produjeron cambios en los archivos "
               "y prefiero no dar vueltas." if stuck else f"He llegado al tope de seguridad de {rounds} pasos en esta orden, señor.")
        if uniq:
            msg += " Hecho: " + "; ".join(uniq[-8:]) + ("…" if len(uniq) > 8 else "") + "."
        from . import project
        plan = project.load()
        if plan:
            _, missing = project.status(plan)
            if missing:
                msg += f" Falta en la estructura: {', '.join(missing[:8])}."
        return msg + " Diga «continúa» y sigo desde aquí."

    def _file_text(self, path: str) -> str:
        if not path:
            return ""
        cache = getattr(self, "_ftcache", {})
        if path not in cache:
            try:
                from .paths import resolve
                cache[path] = Path(resolve(path)).read_text(encoding="utf-8", errors="replace")
            except OSError:
                cache[path] = ""
            self._ftcache = cache
        return cache[path]

    def _too_big(self, tc: dict) -> dict | None:
        """No se añade más a un archivo que ya supera MAX_FILE_CHARS."""
        if tc["function"]["name"] != "append_file":
            return None
        try:
            pth = json.loads(tc["function"]["arguments"] or "{}").get("path", "")
        except ValueError:
            return None
        self._ftcache = {}
        cap = getattr(self, "_prof", PROFILES["normal"])["file"]
        if len(self._file_text(pth)) > cap:
            return {"error": f"{Path(pth).name} ya supera {cap // 1000} mil caracteres: no se amplía más. "
                             "Si le falta el cierre, añádelo con edit_file; si no, continúa con lo siguiente."}
        return None

    @staticmethod
    def _same(a: str, b: str) -> bool:
        try:
            from .paths import resolve
            return str(resolve(a)).lower() == str(resolve(b)).lower()
        except Exception:
            return a.replace("/", "\\").lower() == b.replace("/", "\\").lower()

    def _finish_first(self, tc: dict, pending: dict) -> dict | None:
        """Un archivo troceado se termina ANTES de empezar otro, y nunca se rehace desde cero (se continúa con append_file):
        así no quedan archivos a medias ni se pide permiso al señor para sobrescribirlos."""
        name = tc["function"]["name"]
        if name not in ("write_file", "append_file"):
            return None
        try:
            path = json.loads(tc["function"]["arguments"] or "{}").get("path", "")
        except ValueError:
            return None
        if not path:
            return None
        now = time.time()
        for pth in list(self._half_written):               # olvidar los borrados o muy antiguos
            if now - self._half_written[pth][1] > 6 * 3600 or not Path(pth).exists():
                self._half_written.pop(pth, None)
        half = next((p for p in self._half_written if self._same(p, path)), None)
        if half and name == "append_file":
            return None
        if half and name == "write_file":
            tail = self._half_written[half][0]
            n = self._file_text(half).count("\n") + 1
            return {"error": f"{Path(half).name} está a medio escribir ({n} líneas ya guardadas). NO lo rehagas ni lo "
                             "sobrescribas: continúa con append_file EXACTAMENTE desde donde quedó, que termina así:\n"
                             f"{tail}"}
        other = next((p for p in pending if not self._same(p, path)), None)
        if other:
            return {"error": f"Primero termina {Path(other).name}, que está a medio escribir: continúa con append_file "
                             f"(path={other}) desde donde quedó, que termina así:\n{pending[other]}\nCuando esté "
                             "completo, sigue con los demás archivos."}
        return None

    @staticmethod
    def _project_map(root) -> str:
        try:
            from ..tools.web_check import project_map
            return project_map(root)
        except Exception as ex:
            log.debug("Mapa del proyecto no disponible: %s", ex)
            return ""

    def _project_root_of(self, path: Path) -> Path | None:
        try:
            from . import project
            plan = project.load()
            if plan and plan.get("dir"):
                d = Path(project.project_dir(plan))
                if d in path.parents:
                    return d
        except Exception:
            pass
        code_ext = (".php", ".js", ".py", ".sql")

        def has_code(d: Path) -> bool:
            try:
                return len(d.parts) > 2 and d.is_dir() and ((d / "ESTRUCTURA.md").exists() or sum(
                    1 for f in d.iterdir() if f.is_file() and f.suffix.lower() in code_ext) >= 1)
            except OSError:
                return False
        # la carpeta del archivo (o la de arriba si es una subcarpeta nueva) y, mientras sigan teniendo código,
        # hasta dos niveles más arriba: solo carpetas CONTIGUAS con código (nunca saltar a carpetas ajenas)
        root = path.parent if has_code(path.parent) else (path.parent.parent if has_code(path.parent.parent) else None)
        for _ in range(2):
            if root and has_code(root.parent) and not (root / "ESTRUCTURA.md").exists():
                root = root.parent
        return root

    @staticmethod
    def _style_hint() -> str:
        try:
            from . import project
            return project.style_note()
        except Exception:
            return ""

    def _map_first(self, tc: dict) -> dict | None:
        """Antes de crear un archivo de código NUEVO en un proyecto con archivos, el modelo ve lo que ya existe
        (funciones, clases, conexión, tablas) para seguir la misma lógica. Se muestra una vez y se refresca cada 3 archivos."""
        if tc["function"]["name"] != "write_file":
            return None
        try:
            from .paths import resolve
            path = Path(resolve(json.loads(tc["function"]["arguments"] or "{}").get("path", "")))
        except (ValueError, Exception):
            return None
        if path.exists() or path.suffix.lower() not in (".php", ".js", ".mjs", ".py", ".html", ".htm", ".sql"):
            return None
        root = self._project_root_of(path)
        if not root:
            return None
        shown = getattr(self, "_maps_shown", None)
        if shown is None:
            shown = self._maps_shown = {}
        key = str(root).lower()
        if key in shown and shown[key] < 3:
            shown[key] += 1
            return None
        pmap = self._project_map(root)
        if not pmap:
            return None
        first = key not in shown
        shown[key] = 0
        if first:
            return {"error": f"Aún no se ha creado {path.name}: antes revisa lo que YA existe en el proyecto y escríbelo "
                             "siguiendo la misma lógica (mismos nombres de funciones y clases con sus parámetros, la misma "
                             "conexión a la base de datos, las mismas tablas y columnas, los mismos includes). Vuelve a "
                             "llamar a write_file con el archivo adaptado a esto:\n" + pmap + "\n" + self._style_hint()}
        self._late_notes = getattr(self, "_late_notes", []) + [   # tras los resultados de herramientas (orden del protocolo)
            "[Nota del sistema: mapa actualizado de lo que ya existe en el proyecto; los siguientes archivos deben usar "
            "exactamente estos nombres:\n" + pmap + "]\n" + self._style_hint()]
        shown[key] = 1
        return None

    def _structure_first(self, tc: dict) -> dict | None:
        """Mientras un proyecto nuevo no tenga ESTRUCTURA.md, no se escribe código (devuelve el error para el modelo)."""
        if not getattr(self, "_needs_structure", False) or tc["function"]["name"] not in ("write_file", "append_file"):
            return None
        try:
            name = Path(json.loads(tc["function"]["arguments"] or "{}").get("path", "")).name.lower()
        except ValueError:
            return None
        if name in ("estructura.md",):
            return None
        return {"error": "Antes de escribir código define la estructura del proyecto: crea ESTRUCTURA.md en la carpeta "
                         "del proyecto con el árbol completo de carpetas y archivos (├── └──). Luego crea este archivo en su ruta."}

    def _capture_structure(self, tc: dict, result) -> None:
        """El modelo diseñó la estructura en ESTRUCTURA.md: se guarda como plan del proyecto."""
        if tc["function"]["name"] != "write_file" or (isinstance(result, dict) and result.get("error")):
            return
        try:
            args = json.loads(tc["function"]["arguments"] or "{}")
        except ValueError:
            return
        if Path(args.get("path", "")).name.lower() != "estructura.md":
            return
        from . import project
        from .paths import resolve
        plan = project.capture(args.get("content", ""), base=str(Path(resolve(args["path"])).parent))
        if plan:
            self._needs_structure = False
            log.info("Estructura del proyecto %s guardada desde ESTRUCTURA.md (%d archivos)", plan["root"], len(plan["files"]))

    _LINT_EXT = (".php", ".js", ".mjs", ".py", ".json")

    async def _lint_now(self, tc: dict, result, pending: dict) -> object:
        """Tras escribir o editar código: comprobación de sintaxis AL MOMENTO, en el propio resultado. Antes solo se
        revisaba al final de la orden y en auditorías largas el modelo seguía editando encima de archivos rotos."""
        if tc["function"]["name"] not in ("write_file", "append_file", "edit_file", "replace_lines") or \
                not isinstance(result, dict) or result.get("error") or result.get("cancelled"):
            return result
        try:
            pth = json.loads(tc["function"]["arguments"] or "{}").get("path", "")
        except ValueError:
            return result
        if not pth or not pth.lower().endswith(self._LINT_EXT):
            return result
        from .paths import resolve
        full = str(resolve(pth))
        if pth in pending or full in pending or full in getattr(self, "_half_written", {}) or pth in getattr(self, "_half_written", {}):
            return result                     # escrito por partes: aún está a medias
        if any(c[0] in (pth, full) for c in getattr(self, "_chunk_notes", [])):
            return result                     # esta misma llamada se cortó por longitud: sigue en otra parte
        probs = [x for x in await asyncio.to_thread(review_file, full) if "sintaxis" in x.lower() or "error" in x.lower()]
        if probs:
            log.info("Sintaxis tras escribir %s: %s", Path(full).name, probs)
            result = {**result, "error_sintaxis": "; ".join(probs)[:600],
                      "corrige_ya": "El archivo ha quedado con un error de sintaxis: corrígelo AHORA (lee esas líneas con "
                                    "read_file) antes de tocar otros archivos."}
        return result

    REWRITE_GAP = 6
    REWRITE_MEMORY_S = 4 * 3600   # lo reescrito se recuerda unas horas aunque el señor dé órdenes nuevas

    def _rewrite_log(self) -> dict[str, int]:
        """Registro de archivos reescritos enteros, compartido entre órdenes: una indicación nueva o un «continúa» no
        debe hacer olvidar lo que ya se revisó (antes se reiniciaba y el modelo empezaba otra vuelta)."""
        log_ = self.__dict__.setdefault("_rw", {})
        times = self.__dict__.setdefault("_rw_time", {})
        now = time.time()
        for pth in [p for p, t in times.items() if now - t > self.REWRITE_MEMORY_S]:
            log_.pop(pth, None)
            times.pop(pth, None)
        self._gstep = getattr(self, "_gstep", 0)
        return log_
    REWRITE_WARNS = 2    # avisos ignorados en la orden tras los que ya no se deja reescribir lo revisado

    def _repeat_block(self, tc: dict, rewrites: dict[str, int], rounds: int) -> dict | None:
        """Si el modelo ya ignoró varios avisos de vuelta repetida, reescribir ENTERO un archivo ya revisado en esta
        orden se rechaza sin ejecutarlo (los cambios concretos con replace_lines/edit_file siguen permitidos)."""
        if tc["function"]["name"] != "write_file" or getattr(self, "_rewrite_warns", 0) < self.REWRITE_WARNS:
            return None
        try:
            pth = json.loads(tc["function"]["arguments"] or "{}").get("path", "")
        except ValueError:
            return None
        from .paths import resolve
        prev = rewrites.get(str(resolve(pth))) if pth else None
        if prev is None or rounds - prev < self.REWRITE_GAP:
            return None
        log.warning("Bloqueada otra reescritura de %s (ya revisado en el paso %d)", Path(pth).name, prev)
        return {"error": f"No reescribas {Path(pth).name}: ya lo revisaste y reescribiste en esta orden (paso {prev}) y "
                         "estás dando otra vuelta. Si le falta algo CONCRETO, cámbialo con replace_lines; si no, pasa a lo "
                         "siguiente o termina con un resumen para el señor."}      # reescribir de nuevo un archivo tras tantos pasos = otra vuelta sobre lo ya revisado

    def _check_rewrite(self, tc: dict, result, rewrites: dict[str, int], rounds: int) -> None:
        """Auditorías largas: al recortar el contexto el modelo olvida qué revisó y empieza otra vuelta reescribiendo
        los mismos archivos. Si reescribe entero un archivo que ya reescribió hace varios pasos, se le recuerda."""
        name = tc["function"]["name"]
        if name not in ("write_file", "replace_lines") or (isinstance(result, dict) and (result.get("error") or result.get("cancelled"))):
            return
        try:
            args = json.loads(tc["function"]["arguments"] or "{}")
        except ValueError:
            return
        pth = args.get("path", "")
        if name == "replace_lines":   # sustituir el archivo entero (líneas 1-N) es reescribirlo
            try:
                start, end = int(args.get("start_line", 0)), int(args.get("end_line", 0))
                total = int(result.get("total_lines", 10 ** 6)) if isinstance(result, dict) else 10 ** 6
            except (TypeError, ValueError):
                return
            new_lines = str(args.get("new_text", "")).count("\n") + 1
            if start != 1 or end < 10 or total > new_lines + 3:
                return
        if not pth:
            return
        from .paths import resolve
        full = str(resolve(pth))
        prev = rewrites.get(full)
        rewrites[full] = rounds
        self._rw_time = getattr(self, "_rw_time", {})
        self._rw_time[full] = time.time()
        if prev is not None and rounds - prev >= self.REWRITE_GAP:
            done = [Path(p).name for p, r in sorted(rewrites.items(), key=lambda x: x[1]) if p != full][-40:]
            log.warning("%s reescrito otra vez (pasos %d y %d): aviso de vuelta repetida", Path(full).name, prev, rounds)
            self._rewrite_warns = getattr(self, "_rewrite_warns", 0) + 1
            self._late_notes = getattr(self, "_late_notes", []) + [
                f"[Nota del sistema: ya habías reescrito {Path(full).name} hace {rounds - prev} pasos en esta misma orden. "
                f"Ya revisados en esta orden: {', '.join(done)}. NO vuelvas a reescribirlos: sigue con los archivos que "
                "aún no has revisado (o con lo siguiente que pidió el señor).]"]

    def _written_paths(self, turn_start: int) -> list[str]:
        """Archivos creados o ampliados en este turno."""
        paths = []
        for m in self.history[turn_start:]:
            for tc in m.get("tool_calls") or []:
                if tc["function"]["name"] in ("write_file", "append_file", "edit_file", "replace_lines"):
                    try:
                        pth = json.loads(tc["function"]["arguments"] or "{}").get("path", "")
                    except ValueError:
                        continue
                    if pth:
                        from .paths import resolve
                        full = str(resolve(pth))
                        if full not in paths:
                            paths.append(full)
        return paths

    def _repair_calls(self, calls: list[dict]) -> list[dict]:
        self._discarded = []
        return self._repair_calls_inner(calls)

    def _repair_calls_inner(self, calls: list[dict]) -> list[dict]:
        """Valida los argumentos de cada llamada. Un archivo cortado (por longitud, tiempo o troceo) se guarda
        hasta su última línea completa y se anota para que el modelo continúe con append_file."""
        out = []
        for c in calls:
            fn = c["function"]
            raw = fn.get("arguments") or ""
            try:
                if isinstance(json.loads(raw or "{}"), dict):
                    out.append(c)
                    continue
            except ValueError:
                pass
            fixed = lenient_json(raw)
            complete = raw.rstrip().endswith("}")       # un archivo cortado no se da por completo: se trocea abajo
            if fixed is not None and (fn["name"] not in ("write_file", "append_file", "office_create") or ("content" in fixed and complete)):
                fn["arguments"] = json.dumps(fixed, ensure_ascii=False)
                log.info("Argumentos de %s reparados (JSON mal formado)", fn["name"])
                out.append(c)
                continue
            if fn["name"] in ("write_file", "append_file"):
                code = partial_json_str(raw, "content") or ""
                path = partial_json_str(raw, "path") or ""
                nl = code.rfind("\n")
                if path and nl > 0:
                    part = code[:nl + 1]
                    fn["arguments"] = json.dumps({"path": path, "content": part}, ensure_ascii=False)
                    tail = "\n".join(part.rstrip("\n").splitlines()[-4:])
                    self._chunk_notes.append((path, part.count("\n"), tail))
                    log.info("Archivo largo troceado: %s (%d líneas en esta parte)", path, part.count("\n"))
                    out.append(c)
                    continue
            log.warning("Llamada %s descartada: argumentos incompletos", fn["name"])
            self._discarded.append(fn["name"])
        return out

    def estimate_need(self, user_text: str) -> int:
        """Tokens que necesitará esta orden: system + herramientas + orden + historial mínimo + respuesta."""
        e = self.active
        sys_chars = len(build_system_prompt())
        tools_chars = len(json.dumps(tools.schemas(), ensure_ascii=False)) if e and self.supports_tools.get(e.key, True) else 0
        reserve = profile_for(e)["reserve"] if _BUILD_RX.search(user_text) or len(user_text) > 1500 else 2048
        return int((sys_chars + tools_chars + len(user_text)) / 3.0) + reserve + 1500

    async def _fit_context(self, user_text: str, extra: int = 0) -> None:
        """Órdenes largas (p. ej. un prompt de proyecto): amplía el contexto del motor si hace falta y cabe."""
        e = self.active
        if not e or e.key != "ik_llama":
            return
        from .llm_server import manager as ik
        need = self.estimate_need(user_text) + extra
        if need > ik.ctx_active and await ik.ensure_ctx(need):
            await self.detect(announce=False)

    async def _save_pasted_code(self, content: str) -> str:
        """Red de seguridad: si el modelo pegó el código en el chat en vez de crear los archivos, se guardan
        en la carpeta de trabajo. Devuelve el aviso para el señor ('' si no había código que guardar)."""
        files = extract_code_files(content or "")
        if not files or sum(len(c) for _, c in files) < 800:
            return ""
        from .paths import default_work_dir, writable_check
        first_user = next((m.get("content") for m in reversed(self.history) if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
        words = re.findall(r"[a-záéíóúñ0-9]+", re.sub(r"\[Nota interna.*?\]", "", first_user or "", flags=re.S).lower())
        key = next((w for w in words if w in ("erp", "dashboard", "panel", "tienda", "landing", "api", "juego", "app", "web", "sistema", "factura", "facturacion", "inventario", "blog", "portfolio")), "proyecto")
        root = Path(default_work_dir()) / f"{key}_{datetime.now():%Y%m%d_%H%M}"
        if writable_check(root):
            return ""
        written = []
        for rel, code in files:
            dest = root / rel
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(code, encoding="utf-8")
                written.append(rel)
                await hub.code(dest.name, code, "write", str(dest))
            except OSError as e:
                log.warning("No se pudo guardar %s: %s", dest, e)
        if not written:
            return ""
        self._note_action("write_file", {"path": str(root)}, {"ok": True})
        log.info("Código pegado en el chat guardado en %s: %s", root, written)
        return f"\n\n[Guardé {len(written)} archivo(s) en {root}: {', '.join(written)}]"

    async def _remember_turn(self, user_text: str, answer: str) -> None:
        """Guarda la respuesta y, si hubo acciones, un recuerdo de lo realizado."""
        try:
            await asyncio.to_thread(memory.log_message, "assistant", answer or "")
            acts = getattr(self, "actions", [])
            if acts:
                await asyncio.to_thread(memory.add_activity, user_text, acts, answer or "")
                await hub.emit("memory", count=memory.count())
        except Exception as e:   # la memoria nunca debe romper una respuesta
            log.warning("No se pudo guardar el turno en la memoria: %s", e)

    async def _agent_loop(self, turn_start: int) -> str:
        e = self.active
        assert e
        final = ""
        truncated = 0
        timeouts = 0
        crashes = 0
        limited = 0
        promised = 0
        mid_promised = 0
        degenerate = 0
        degen_files: dict[str, int] = {}  # repeticiones por archivo: uno difícil no detiene todo el proyecto
        rewrites = self._rewrite_log()    # archivo reescrito entero → paso global (sobrevive a «continúa» y órdenes nuevas)
        self._rewrite_warns = 0
        self._antiloop = False            # muestreo DRY tras una repetición (solo esta orden)
        parts: dict[str, int] = {}        # partes continuadas por archivo (tope: evita archivos infinitos)
        pending: dict[str, str] = {}      # archivos troceados que el modelo aún no ha terminado → últimas líneas
        nudges = 0
        cross_nudges = 0
        web_nudges = 0
        build_nudges = 0
        rounds = 0
        # nube agotada hace poco: ir directo al motor local en vez de perder ~20 s reintentando en cada orden
        if not e.local and time.monotonic() < getattr(self, "_cloud_cooldown", 0):
            for cand in self.engines:
                if cand.local and await self._probe(cand):
                    left = int(self._cloud_cooldown - time.monotonic())
                    await hub.action(f"La nube sigue en pausa por su límite de uso (~{left} s): uso {cand.name}")
                    e = cand
                    break
        budget = config.MAX_TOOL_ROUNDS + 6
        limit_hit = False
        self._last_progress = 0
        while True:
            if rounds >= budget:
                # margen adaptable: si sigue avanzando (escribe/corrige archivos o tiene partes pendientes), se amplía
                pf = profile_for(e)
                advancing = rounds - self._last_progress <= pf["window"] or bool(pending)
                if advancing and budget < pf["hard"]:
                    budget = min(budget + pf["extra"], pf["hard"])
                    log.info("Margen de pasos ampliado a %d (sigue avanzando)", budget)
                    await hub.action(f"La tarea sigue avanzando: amplío el margen a {budget} pasos")
                else:
                    limit_hit = True
                    break
            rounds += 1
            self._gstep = getattr(self, "_gstep", 0) + 1
            if rounds == 2:
                self.think = False        # razona al planificar (primer paso); los pasos siguientes van directos
            try:
                content, tool_calls = await self._complete(e, self._messages(e, turn_start))
            except (httpx.ReadError, httpx.RemoteProtocolError, httpx.ConnectError) as err:
                # el motor local se cayó a mitad de respuesta: se espera a que el reinicio automático termine y se reintenta
                from .llm_server import manager as ik
                crashes += 1
                if e.key != "ik_llama" or crashes > 1:
                    raise
                log.warning("Conexión con el motor perdida (%s): espero al reinicio y reintento", type(err).__name__)
                await hub.action("Se perdió la conexión con el motor: espero a que se recupere y reintento")
                for _ in range(10):                    # el vigilante tarda ~2 s en notar la caída y empezar el reinicio
                    if ik.status != "ready" or ik.proc is None:
                        break
                    await asyncio.sleep(0.5)
                if not await ik.wait_ready():
                    raise
                await self.detect(announce=False)
                e = self.active or e
                continue
            except RateLimited as rl:
                if e.local:                     # el ajuste de límites es SOLO para la nube: el motor local no se toca
                    raise httpx.HTTPError(f"El motor local devolvió un límite de uso: {str(rl)[:200]}")
                limited += 1
                low = str(rl).lower()
                if limited <= 2 and any(k in low for k in ("max_tokens", "output tokens", "otpm", "tokens per minute")):
                    m_lim = re.search(r"limit[^0-9]{0,12}(\d{3,7})", low)
                    current = self._cloud_cap(e) or CLOUD_MAX_TOKENS
                    # se ajusta al límite exacto que indica el proveedor («Limit 1000» → 900); si no lo dice, a la mitad
                    target = int(int(m_lim.group(1)) * 0.9) if m_lim else current // 2
                    self._cloud_max = max(256, min(target, current - 1))
                    log.warning("Límite de tokens de la nube: reintento con max_tokens=%d", self._cloud_max)
                    await hub.action(f"La nube limita la respuesta: reintento pidiendo menos ({self._cloud_max} tokens)")
                    continue
                if limited <= 2:
                    wait = min(rl.retry_after or 8.0, 20.0)
                    await hub.action(f"La nube pide esperar: reintento en {wait:.0f} s")
                    await asyncio.sleep(wait)
                    continue
                local = None
                for cand in self.engines:
                    if cand.local and await self._probe(cand):
                        local = cand
                        break
                if not local:
                    raise httpx.HTTPError(f"Límite de uso de la nube: {str(rl)[:200]}")
                log.warning("La nube sigue limitada: continúo con %s", local.name)
                await hub.action(f"La nube alcanzó su límite de uso: sigo esta orden con {local.name}")
                self._cloud_cooldown = time.monotonic() + CLOUD_COOLDOWN   # las próximas órdenes van directas al local
                e = local
                continue
            except httpx.ReadTimeout:
                timeouts += 1
                if timeouts > 1:
                    raise
                log.warning("El motor no envió nada en %ss: reintento", self._client.timeout.read)
                await hub.action("El motor tardó demasiado sin responder: reintento la petición")
                continue
            except Degenerate as d:
                pth, why = str(d).split("|", 1)
                pending.pop(pth, None)
                degenerate += 1
                n_file = degen_files[pth] = degen_files.get(pth, 0) + 1
                self._ftcache = {}
                self._antiloop = True
                log.warning("Código degenerado en %s (%s): se descarta esa parte", pth, why)
                await hub.action(f"El modelo se repetía escribiendo {Path(pth).name} ({why}): descarto esa parte")
                if degenerate > 6:
                    final = (f"Detuve la escritura de {Path(pth).name}: el modelo estaba repitiendo código ({why}). "
                             "El archivo quedó como estaba antes de esa parte, señor.")
                    await hub.emit("chat", text=final)
                    break
                if n_file >= 3:
                    note = (f"[Nota del sistema: {pth} se ha repetido {n_file} veces y NO se guardó. Déjalo para más tarde: "
                            "NO lo vuelvas a escribir ahora y continúa con los siguientes archivos pendientes.]")
                    await hub.action(f"Dejo {Path(pth).name} para el final y sigo con los demás archivos")
                elif n_file == 2:
                    note = (f"[Nota del sistema: al escribir {pth} volviste a repetir código ({why}); NO se guardó. Escríbelo "
                            "más corto y por partes (write_file con la primera parte, luego append_file): usa bucles "
                            "(foreach) sobre arrays en vez de repetir bloques de HTML o código, y no copies secciones.]")
                else:
                    note = (f"[Nota del sistema: al escribir {pth} estabas repitiendo código ya escrito ({why}); esa parte NO "
                            "se guardó y el archivo quedó como estaba. No lo amplíes más con funciones repetidas: si ya está "
                            "completo, continúa con la siguiente tarea o termina; si falta algo concreto, añádelo una sola vez.]")
                self.history.append({"role": "user", "content": note})
                continue
            except ToolCallTruncated:
                truncated += 1
                if truncated > 2:
                    raise
                log.warning("Llamada a herramienta cortada por longitud: pido archivos por partes (%d)", truncated)
                await hub.action("El archivo era demasiado largo para una sola respuesta: lo escribo por partes")
                self.history.append({"role": "user", "content": TRUNCATED_NOTE})
                continue
            except ContextOverflow:
                from .llm_server import manager as ik
                if e.key == "ik_llama" and await ik.ensure_ctx(int(ik.ctx_active * 1.5)):
                    await self.detect(announce=False)
                    e = self.active or e
                    content, tool_calls = await self._complete(e, self._messages(e, turn_start))
                else:
                    if not e.local:   # nube: recordar el tamaño que sí acepta este modelo (plan gratuito, TPM...)
                        self._learn_cloud_ctx(e, str(getattr(self, "_last_overflow", "")))
                    log.warning("Contexto desbordado: recortando historial y reintentando")
                    await hub.action("Contexto lleno: resumiendo el historial antiguo y reintentando")
                    self.history = self.history[turn_start:] if turn_start else self.history
                    self._cmark = -1              # marca de compactación (índices del historial): se reinicia
                    turn_start = 0
                    content, tool_calls = await self._complete(e, self._messages(e, turn_start, shrink=0.5))
            except Runaway:
                log.warning("Razonamiento desbocado: reintentando sin razonar")
                await hub.action("El razonamiento se alargó demasiado: respondo directamente")
                self.think = False
                content, tool_calls = await self._complete(e, self._messages(e, turn_start))
            except NoVision:
                await hub.action("El modelo cargado no admite imágenes: continúo sin la captura")
                for m in self.history:
                    if isinstance(m.get("content"), list):    # se conserva el texto de la orden, se quitan las imágenes
                        texts = [p.get("text", "") for p in m["content"] if p.get("type") == "text"]
                        m["content"] = "\n".join(t for t in texts if t) + "\n[imagen no disponible: el modelo actual no tiene visión]"
                content, tool_calls = await self._complete(e, self._messages(e, turn_start))
            assistant: dict[str, Any] = {"role": "assistant", "content": content or None}
            if tool_calls:
                assistant["tool_calls"] = tool_calls
            self.history.append(assistant)

            if self._abort:            # el señor dio otra orden: se deja esta aquí (se revisará en el próximo turno)
                self._unreviewed.update(self._written_paths(turn_start))
                final = content
                break
            # archivo troceado sin terminar y el modelo da la tarea por acabada → se le pide que continúe
            done_paths = {json.loads(tc["function"]["arguments"] or "{}").get("path", "") for tc in tool_calls
                          if tc["function"]["name"] == "append_file"}
            for pth in list(pending):
                if pth in done_paths:
                    pending.pop(pth)
                    self._half_written.pop(pth, None)
                elif pth.lower().endswith((".html", ".htm")) and Path(pth).exists() and \
                        "</html>" in Path(pth).read_text(encoding="utf-8", errors="replace")[-400:].lower():
                    pending.pop(pth)          # la página ya está cerrada: no forzar más contenido
                    self._half_written.pop(pth, None)
            if not tool_calls and not pending and nudges < 4:
                issues = []
                self._unreviewed.update(self._written_paths(turn_start))
                for pth in sorted(self._unreviewed):
                    probs = await asyncio.to_thread(review_file, pth)
                    if probs:
                        issues.append((pth, probs))
                    else:
                        self._unreviewed.discard(pth)
                if issues:
                    nudges += 1
                    lines = []
                    for pth, probs in issues[:3]:
                        log.info("Revisión de %s: %s", pth, probs)
                        await hub.action(f"Reviso {Path(pth).name}: " + "; ".join(probs)[:220])
                        lines.append(f"- {pth}: " + "; ".join(probs))
                    self.history.append({"role": "user", "content": (
                        "[Nota del sistema: la revisión automática encontró problemas:\n" + "\n".join(lines) +
                        "\nCorrígelos con edit_file (lee antes las líneas indicadas con read_file; no reescribas archivos enteros) "
                        "y luego responde al señor.]")})
                    continue
                # revisión ENTRE archivos de lo escrito en esta orden (require rotos, funciones o clases inexistentes...)
                cross = await asyncio.to_thread(self._cross_issues, self._written_paths(turn_start))
                if cross and cross_nudges < 2:
                    cross_nudges += 1
                    nudges += 1
                    log.info("Revisión entre archivos: %s", cross)
                    await hub.action("Reviso el proyecto entre archivos: " + "; ".join(cross)[:220])
                    self.history.append({"role": "user", "content": (
                        "[Nota del sistema: la revisión entre archivos encontró problemas (cosas que se usan pero no "
                        "existen):\n" + "\n".join(f"- {c}" for c in cross) + "\nCorrígelos: crea la función/clase/archivo "
                        "que falta o corrige el nombre o la ruta para que coincida con lo que ya existe (usa search_code o "
                        "read_file para ver cómo se llama de verdad). Si es una web PHP, termina probándola con test_web.]")})
                    continue
                # prueba REAL de la web tocada en esta orden: se abren sus páginas y se devuelven los errores de PHP
                web = await asyncio.to_thread(self._web_issues, self._written_paths(turn_start)) if web_nudges < 2 else None
                if web:
                    web_nudges += 1
                    nudges += 1
                    errs, hints = web
                    log.info("Prueba real de la web: %s", errs)
                    await hub.action(f"Pruebo la web: {len(errs)} error(es) — " + "; ".join(errs)[:200])
                    self.history.append({"role": "user", "content": (
                        "[Nota del sistema: he probado la web de verdad (abriendo sus páginas) y PHP da estos errores:\n"
                        + "\n".join(f"- {x}" for x in errs) + ("\nConsejo: " + " ".join(hints) if hints else "") +
                        "\nCorrige la causa en el archivo y la línea indicados (léelos antes). Si el error es de la base de "
                        "datos parada (no del código), no cambies código: díselo al señor.]")})
                    continue
                # cualquier otro lenguaje: se compila/verifica de verdad (dotnet build, cargo check, go vet, tsc...)
                built = await asyncio.to_thread(self._build_issues, self._written_paths(turn_start)) if build_nudges < 2 else None
                if built:
                    build_nudges += 1
                    nudges += 1
                    kind, errs = built
                    log.info("Compilación de comprobación (%s): %s", kind, errs)
                    await hub.action(f"Compilo para comprobar ({kind}): {len(errs)} error(es) — " + "; ".join(errs)[:200])
                    self.history.append({"role": "user", "content": (
                        f"[Nota del sistema: he compilado el proyecto ({kind}) para comprobarlo y da estos errores:\n"
                        + "\n".join(f"- {x}" for x in errs) + "\nCorrígelos en los archivos y líneas indicados (léelos "
                        "antes) y vuelve a comprobar con build_project.]")})
                    continue
            # anunció lo que va a hacer pero no hizo nada (típico de modelos sin llamadas a funciones)
            if (not tool_calls and not getattr(self, "actions", []) and content and _PROMISE_RX.search(content[:400])
                    and promised < 2):
                promised += 1
                if promised == 2 and not e.local:
                    local = None
                    for cand in self.engines:
                        if cand.local and await self._probe(cand):
                            local = cand
                            break
                    if local:
                        log.warning("%s anuncia acciones pero no usa herramientas: sigo con %s", e.name, local.name)
                        await hub.action(f"{e.name} ({e.model}) no está usando herramientas: continúo esta orden con "
                                         f"{local.name}. Elija en ⚙ → NUBE un modelo concreto que admita herramientas.")
                        e = local
                        continue
                log.info("Respuesta que anuncia acciones sin ejecutarlas: se pide actuar")
                self.history.append({"role": "user", "content": (
                    "[Nota del sistema: has anunciado lo que vas a hacer pero NO has llamado a ninguna herramienta, así que "
                    "no se ha hecho nada. Empieza ya usando las herramientas (list_dir, write_file, read_file...); no lo "
                    "vuelvas a anunciar.]")})
                continue
            # a mitad de una tarea: termina el turno con «Voy a verificar…:» o «Corrijo:» sin llamar a nada
            if (not tool_calls and getattr(self, "actions", []) and content and mid_promised < 4
                    and _midtask_promise(content)):
                mid_promised += 1
                log.info("Anuncia el siguiente paso a mitad de la tarea sin ejecutarlo: se pide seguir")
                self.history.append({"role": "user", "content": (
                    "[Nota del sistema: has dicho lo que vas a hacer a continuación pero NO has llamado a ninguna "
                    "herramienta, así que la tarea se ha quedado parada. Hazlo ya con la herramienta que toque; "
                    "no lo anuncies.]")})
                continue
            if not tool_calls and getattr(self, "_discarded", None) and nudges < 4:
                nudges += 1
                names = ", ".join(dict.fromkeys(self._discarded))
                log.info("Llamada %s descartada y el turno se quedaría a medias: se pide repetirla", names)
                self.history.append({"role": "user", "content": (
                    f"[Nota del sistema: tu llamada a {names} llegó incompleta o mal formada y no se ejecutó. "
                    "Repítela con argumentos JSON válidos (en las rutas de Windows usa / o \\\\).]")})
                self._discarded = []
                continue
            if not tool_calls and pending and nudges < 4:
                nudges += 1
                pth, tail = next(iter(pending.items()))
                log.info("El modelo dio por terminado %s pero está a medias: se le pide continuar", pth)
                await hub.action(f"{Path(pth).name} aún está a medias: continúo escribiéndolo")
                self.history.append({"role": "user", "content": (
                    f"[Nota del sistema: {pth} NO está terminado; ahora mismo termina así:\n{tail}\n"
                    "Continúa EXACTAMENTE desde ahí con append_file hasta cerrar el archivo por completo, sin repetir nada.]")})
                continue
            if not tool_calls and not any(a.startswith(("Creando", "Reescribiendo", "Escribiendo", "Editando", "Añadiendo")) for a in getattr(self, "actions", [])):
                saved = await self._save_pasted_code(content)
                if saved:
                    content += saved
                    self.history[-1]["content"] = content
                    await hub.emit("chat", text=saved.strip())
            if not tool_calls:
                final = content
                if not final.strip():   # el modelo terminó sin decir nada: no dejar la interfaz esperando
                    final = "He terminado la tarea, señor." if len(self.history) - turn_start > 2 else "Disculpe, señor: el modelo no generó respuesta. ¿Puede repetir la orden?"
                    await hub.emit("chat", text=final)
                break

            images: list[str] = []
            for tc in tool_calls:
                await self._place_in_structure(tc)
                blocked = (self._structure_first(tc) or self._finish_first(tc, pending) or self._too_big(tc)
                           or self._repeat_block(tc, rewrites, self._gstep) or await asyncio.to_thread(self._map_first, tc))
                result = blocked or await tools.call(tc["function"]["name"], tc["function"]["arguments"])
                if tc["function"]["name"] in ("write_file", "append_file", "edit_file", "replace_lines") and not (
                        isinstance(result, dict) and (result.get("error") or result.get("cancelled"))):
                    self._last_progress = rounds      # avance real: el margen de pasos se puede ampliar
                self._capture_structure(tc, result)
                self._note_action(tc["function"]["name"], tc["function"]["arguments"], result)
                self._check_rewrite(tc, result, rewrites, self._gstep)
                result = await self._lint_now(tc, result, pending)
                if isinstance(result, dict) and result.get("_image_b64"):
                    images.append(result.pop("_image_b64"))
                text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
                mtc = int(MAX_TOOL_CHARS * profile_for(e)["tool_chars"])
                if len(text) > mtc:  # salidas enormes desbordan el contexto: se conserva inicio y final
                    text = text[:mtc * 2 // 3] + f"\n…[{len(text) - mtc} caracteres omitidos]…\n" + text[-mtc // 3:]
                self.history.append({"role": "tool", "tool_call_id": tc["id"], "content": text})
            self._ftcache = {}
            for path, nlines, tail in getattr(self, "_chunk_notes", []):
                parts[path] = parts.get(path, 0) + 1
                if parts[path] > profile_for(e)["parts"] or len(self._file_text(path)) > profile_for(e)["file"]:
                    pending.pop(path, None)
                    self._half_written.pop(path, None)
                    log.warning("%s ya lleva %d partes: no se continúa más", path, parts[path])
                    await hub.action(f"{Path(path).name} ya es demasiado largo: dejo de ampliarlo")
                    self.history.append({"role": "user", "content": (
                        f"[Nota del sistema: {path} ya es demasiado largo; no lo amplíes más. Ciérralo si le falta "
                        "el final (máximo unas líneas) y continúa con lo siguiente.]")})
                    continue
                pending[path] = tail
                self._half_written[path] = (tail, time.time())
                await hub.action(f"Archivo largo: guardada una parte de {Path(path).name} ({nlines} líneas), continúo")
                self.history.append({"role": "user", "content": (
                    f"[Nota del sistema: {path} era demasiado largo para una sola llamada; se guardaron sus primeras "
                    f"{nlines} líneas, que terminan así:\n{tail}\nContinúa EXACTAMENTE desde ahí con append_file "
                    f"(sin repetir nada de lo ya escrito) hasta terminar el archivo.]")})
            self._chunk_notes = []
            for n in getattr(self, "_late_notes", []):
                self.history.append({"role": "user", "content": n})
            self._late_notes = []
            if images:  # visión: se adjunta la captura para modelos multimodales
                self.history.append({"role": "user", "content": [
                    {"type": "text", "text": "Captura de pantalla adjunta para tu análisis."},
                    *({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b}"}} for b in images),
                ]})
            await hub.set_state("thinking")
        if limit_hit:
            final = self._limit_summary(rounds, stuck=rounds < profile_for(e)["hard"])
            await hub.emit("chat", text=final)
        return final

    async def opinion(self, lines: list[str]) -> str:
        """Conversación escuchada entre personas conocidas: una aportación breve (sugerencia u opinión) o '' si no
        hay nada útil que decir. No usa herramientas ni altera la conversación con el señor."""
        e = self.active
        if not e or not lines:
            return ""
        prompt = ("Eres Ultron, el asistente de la casa. Estas personas (a las que conoces) están conversando entre "
                  "ellas cerca de ti y no te han hablado directamente:\n" + "\n".join(lines[-12:]) +
                  "\n\nSi puedes aportar algo realmente útil o interesante (una sugerencia, un dato, una opinión breve), "
                  "dilo en una o dos frases, dirigiéndote a ellos por su nombre (al señor, «señor»). Si no tienes nada "
                  "valioso que aportar o es una conversación privada, responde exactamente: (nada)")
        body: dict[str, Any] = {"model": e.model or "default", "stream": False, "temperature": 0.7, "max_tokens": 220,
                                "messages": [{"role": "user", "content": prompt}]}
        if e.key == "ik_llama":
            body["chat_template_kwargs"] = {"enable_thinking": False}
        headers = {"Authorization": f"Bearer {e.api_key}", **e.extra_headers}
        try:
            r = await self._client().post(f"{e.base_url.rstrip('/')}/chat/completions", json=body, headers=headers,
                                          timeout=60)
            r.raise_for_status()
            text = r.json()["choices"][0]["message"].get("content") or ""
        except Exception as ex:
            log.debug("Aportación a la conversación no disponible: %s", ex)
            return ""
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
        if not text or "(nada)" in text.lower() or len(text) < 8:
            return ""
        return text[:400]

    async def ask(self, system: str, user: str, max_tokens: int = 1500) -> str:
        """Pregunta suelta al motor activo (sin herramientas ni historial). Una orden nueva la corta: InterruptedError."""
        e = self.active
        if not e:
            raise RuntimeError("No hay ningún motor en línea")
        body: dict[str, Any] = {"model": e.model or "default", "stream": False, "temperature": 0.2, "max_tokens": max_tokens,
                                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if e.key == "ik_llama":
            body.update(await self._no_think(e))
        else:
            body["max_tokens"] += 2000                 # otros motores pueden razonar antes de contestar
        headers = {"Authorization": f"Bearer {e.api_key}", **e.extra_headers}
        job = asyncio.create_task(self._client.post(f"{e.base_url.rstrip('/')}/chat/completions", json=body, headers=headers, timeout=600))
        try:
            while not job.done():
                await asyncio.wait({job}, timeout=0.3)
                if self._abort:
                    raise InterruptedError
        finally:
            if not job.done():
                job.cancel()                           # al cerrar la conexión el motor deja de generar
        r = job.result()
        r.raise_for_status()
        text = r.json()["choices"][0]["message"].get("content") or ""
        return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()

    async def _no_think(self, e: Engine) -> dict:
        """Parámetros para que el motor local responda sin razonar.

        Algunas plantillas (Qwen4) escriben el nivel de razonamiento al PRINCIPIO del prompt: apagarlo con enable_thinking
        en el segundo paso de una orden obliga al motor a releerlo todo. Con ellas, y solo con llama.cpp oficial, se deja
        el prompt igual y se cierra el razonamiento nada más empezar (thinking_budget_tokens=0)."""
        off = {"chat_template_kwargs": {"enable_thinking": False}}
        from .llm_server import manager as m
        if m.engine != "llama":
            return off
        key = (e.base_url, m.model_path or e.model)
        cache = self.__dict__.setdefault("_think_at_top", {})
        if key not in cache:
            url = f"{e.base_url.rstrip('/').removesuffix('/v1')}/apply-template"
            msgs = [{"role": "system", "content": "Instrucciones."}, {"role": "user", "content": "Hola."}]
            try:
                out = []
                for extra in ({}, off):
                    r = await self._client.post(url, json={"messages": msgs, **extra}, timeout=5)
                    r.raise_for_status()
                    out.append(r.json()["prompt"])
                same = len(os.path.commonprefix(out))
                cache[key] = same < out[0].index("Instrucciones.") and out[0].rstrip().endswith("<think>")
            except Exception as ex:
                log.debug("No se pudo comparar la plantilla del modelo: %s", ex)
                return off            # sin confirmarlo se apaga como siempre (se vuelve a mirar en la próxima petición)
        return {"thinking_budget_tokens": 0} if cache[key] else off

    async def _complete(self, e: Engine, messages: list[dict]) -> tuple[str, list[dict]]:
        """Petición al motor; con un modelo local avisa si otro programa ocupa la gráfica y por eso tarda."""
        if not e.local:
            return await self._stream_complete(e, messages)
        guard = asyncio.create_task(gpu_busy.watch(gpu_busy.own_pids()))
        try:
            return await self._stream_complete(e, messages)
        finally:
            guard.cancel()

    async def _stream_complete(self, e: Engine, messages: list[dict]) -> tuple[str, list[dict]]:
        """Llamada en streaming a /chat/completions. Emite texto en vivo al HUD."""
        use_tools = self.supports_tools.get(e.key, True)
        # el motor local SIEMPRE pide MAX_TOKENS; la nube usa el máximo de su modelo (o el que imponga el proveedor)
        body: dict[str, Any] = {"model": e.model or "default", "messages": messages, "stream": True, "temperature": 0.6}
        pf = self._prof = profile_for(e)
        cap = min(pf["max_tokens"], max(MAX_TOKENS, self._ctx_tokens(e) // 2)) if e.local else self._cloud_cap(e)
        if cap:
            body["max_tokens"] = cap
        if use_tools:
            body["tools"] = tools.schemas()
            body["tool_choice"] = "auto"
        if e.key == "ik_llama":
            body["cache_prompt"] = True   # reutiliza el prefijo ya procesado (system + historial)
            if getattr(self, "_antiloop", False):   # tras repetir código: DRY castiga secuencias largas ya escritas
                body.update(dry_multiplier=0.8, dry_base=1.75, dry_allowed_length=8, dry_penalty_last_n=4096)
            if not getattr(self, "think", True):   # charla: sin razonamiento → respuesta en 1-2 s
                body.update(await self._no_think(e))
        headers = {"Authorization": f"Bearer {e.api_key}", **e.extra_headers}
        if "openrouter" in e.base_url:
            headers.update({"HTTP-Referer": "http://localhost", "X-Title": "ULTRON"})

        content = ""
        calls: dict[int, dict] = {}
        started = False
        live_sent: dict[int, tuple[float, int]] = {}
        reasoning = ""
        lf = LineFilter()    # el inicio de cada línea se retiene un instante para limpiar muletillas
        t_end = time.monotonic() + pf["gen"]
        t_start = time.monotonic()
        t_first = 0.0
        timings: dict = {}
        finish = ""
        n_chunks = 0
        cut = False
        try:
            meter = TokenMeter(e.name, self._ctx_tokens(e), int(getattr(self, "_last_chars", 0) / max(self._cpt(e), 1.0)))
        except Exception:
            meter = TokenMeter(e.name, 0, 0)
        await hub.emit("tokens", **meter.payload("leyendo"))
        self._chunk_notes = []
        async with self._client.stream("POST", f"{e.base_url}/chat/completions", json=body, headers=headers) as r:
            if r.status_code >= 400:
                err = (await r.aread()).decode("utf-8", "replace")[:500]
                low = err.lower()
                if r.status_code in (400, 413, 500) and any(k in low for k in ("context", "exceed", "too long", "n_ctx",
                                                                             "maximum", "too large", "payload")):
                    self._last_overflow = err
                    mt = re.search(r"request \((\d+) tokens\)", err)
                    if mt:      # el motor dijo cuántos tokens eran de verdad: se calibra la estimación
                        self._calibrate(e, getattr(self, "_last_chars", 0), int(mt.group(1)))
                    raise ContextOverflow(err)
                if r.status_code == 429:
                    ra = r.headers.get("retry-after", "")
                    raise RateLimited(err, float(ra) if ra.replace(".", "", 1).isdigit() else None)
                if r.status_code in (502, 503, 504) and not e.local:
                    raise RateLimited(err, 3.0)       # fallo temporal del proveedor/gateway: esperar, reintentar, o local
                if r.status_code >= 500 and "tool call" in low and ("json" in low or "parse" in low):
                    raise ToolCallTruncated(err)
                if r.status_code in (400, 500) and any(k in low for k in ("image", "multimodal", "vision", "mmproj")):
                    raise NoVision(err)
                if use_tools and r.status_code in (400, 422, 500) and "tool" in low:
                    log.warning("%s no admite tools; reintentando sin ellas", e.name)
                    self.supports_tools[e.key] = False
                    return await self._stream_complete(e, messages)
                raise httpx.HTTPStatusError(f"{r.status_code}: {err}", request=r.request, response=r)
            async for line in r.aiter_lines():
                # salir del bucle cierra la conexión y el motor deja de generar al instante
                if self._abort:
                    log.info("Generación interrumpida por una orden nueva")
                    break
                if time.monotonic() > t_end:
                    log.warning("Generación cortada: superó %d s", pf["gen"])
                    await hub.action("La respuesta se alargó demasiado: la corto")
                    break
                n_chunks += 1
                if n_chunks % 40 == 0:
                    reason_cap = pf["reason"] if e.local else pf["reason"] * 4   # la nube razona mucho más rápido
                    if reasoning and not content and not calls and (len(reasoning) > reason_cap or is_looping(reasoning)):
                        if getattr(self, "think", True):
                            raise Runaway(f"{len(reasoning)} caracteres de razonamiento")
                        log.warning("Razonamiento desbocado incluso sin razonar: se corta")
                        break
                    for slot in calls.values():
                        if slot["function"]["name"] in ("write_file", "append_file"):
                            code = partial_json_str(slot["function"]["arguments"], "content") or ""
                            if len(code) > 1500:
                                prev = ""
                                if slot["function"]["name"] == "append_file":
                                    pth = partial_json_str(slot["function"]["arguments"], "path") or ""
                                    prev = self._file_text(pth)
                                why = code_degenerate(prev[-20000:] + code)
                                if why:
                                    raise Degenerate(f"{partial_json_str(slot['function']['arguments'], 'path') or 'archivo'}|{why}")
                    if content and content.count("```") % 2 == 0 and is_looping(content):   # dentro de código se repite legítimamente
                        log.warning("Respuesta en bucle: se corta")
                        content = content[:-100]
                        break
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if not t_first:
                    t_first = time.monotonic() - t_start
                if chunk.get("timings"):
                    timings = chunk["timings"]
                if (chunk.get("choices") or [{}])[0].get("finish_reason"):
                    finish = chunk["choices"][0]["finish_reason"]
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                thought = delta.get("reasoning_content") or delta.get("reasoning")
                if thought:
                    reasoning += thought  # modelos con razonamiento (Qwen3, DeepSeek-R1...): se muestra en vivo
                    await hub.emit("reasoning", text=thought)
                    meter.add("pensando")
                if delta.get("content"):
                    meter.add("escribiendo")
                if delta.get("tool_calls"):
                    meter.add("herramienta")
                if meter.due():
                    await hub.emit("tokens", **meter.payload())
                piece = delta.get("content")
                if piece:
                    piece = lf.feed(piece)
                if piece:
                    if not started:
                        started = True
                        await hub.emit("chat_start")
                    content += piece
                    await hub.emit("chat_delta", text=piece)
                    if self.on_delta:
                        self.on_delta(piece)
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(tc.get("index", 0), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    slot["function"]["name"] += fn.get("name") or ""
                    slot["function"]["arguments"] += fn.get("arguments") or ""
                    # código en vivo: el modelo está escribiendo un archivo token a token
                    key = _LIVE_KEYS.get(slot["function"]["name"])
                    if key:
                        idx = tc.get("index", 0)
                        last_t, last_len = live_sent.get(idx, (0.0, 0))
                        raw = slot["function"]["arguments"]
                        if time.monotonic() - last_t > 0.08 and len(raw) - last_len > 12:
                            code = partial_json_str(raw, key)
                            if code is not None:
                                live_sent[idx] = (time.monotonic(), len(raw))
                                path = partial_json_str(raw, "path") or "archivo"
                                if hub.state != "coding":
                                    await hub.set_state("coding")
                                await hub.code(Path(path).name, code, "write", path, live=True)
                        if slot["function"]["name"] in ("write_file", "append_file") and len(raw) > pf["chunk"]:
                            code = partial_json_str(raw, "content") or ""
                            if len(code) >= pf["chunk"] and partial_json_str(raw, "path"):
                                cut = True     # archivo largo: se guarda esta parte y el modelo continúa con append_file
                if cut:
                    break

        total = time.monotonic() - t_start
        fin = {"phase": "listo"}
        if timings:
            pn, cn, gn = int(timings.get("prompt_n") or 0), int(timings.get("cache_n") or 0), int(timings.get("predicted_n") or 0)
            fin.update({"read": pn, "cached": cn, "read_s": round((timings.get("prompt_ms") or 0) / 1000, 1),
                        "read_tps": round(timings.get("prompt_per_second") or 0, 1), "gen": gn,
                        "tps": round(timings.get("predicted_per_second") or 0, 1)})
            if pn or cn:
                fin["prompt"] = pn + cn
                fin["ctx_used"] = pn + cn + gn
        await hub.emit("tokens", **meter.payload(final=fin))
        log.info("Motor %s: lee %s tok en %.1fs · genera %s tok a %s t/s · primer dato %.1fs · total %.1fs · fin=%s",
                 e.key, timings.get("prompt_n", "?"), (timings.get("prompt_ms") or 0) / 1000, timings.get("predicted_n", "?"),
                 round(timings.get("predicted_per_second") or 0, 1), t_first, total, finish or "corte")
        if t_first > 60:
            log.warning("El motor tardó %.0fs en empezar a responder (¿contexto muy grande o GPU saturada?)", t_first)
        if timings.get("prompt_n") and not timings.get("cache_n") and int(timings["prompt_n"]) * 1.8 > getattr(self, "_last_chars", 0) / 4.5:
            self._calibrate(e, getattr(self, "_last_chars", 0), int(timings["prompt_n"]))
        piece = lf.flush()           # lo retenido al final (respuestas cortas, última línea)
        if piece:
            if True:
                if not started:
                    started = True
                    await hub.emit("chat_start")
                content += piece
                await hub.emit("chat_delta", text=piece)
                if self.on_delta:
                    self.on_delta(piece)
        if (e.local and reasoning and not finish and not timings and not cut and not self._abort and not content.strip()
                and not calls and "<tool_call>" not in reasoning and time.monotonic() <= t_end):
            # el motor cerró el flujo sin terminar ni responder: casi siempre es que el razonamiento llenó el contexto
            log.warning("El motor cortó la respuesta sin terminar (%d caracteres de razonamiento): contexto lleno",
                        len(reasoning))
            raise ContextOverflow("el motor cortó la respuesta: contexto lleno")
        tool_calls = [c for _, c in sorted(calls.items()) if c["function"]["name"]]
        tool_calls = self._repair_calls(tool_calls)
        if calls and not tool_calls and not content.strip():
            raise ToolCallTruncated("llamada cortada sin datos recuperables")
        # Rescate: algunos modelos (Qwen3.5/Qwen3-Coder) escriben la llamada en XML dentro del razonamiento
        # o en el texto, y el servidor no la convierte en tool_calls. Se extrae aquí para no perder la orden.
        if not tool_calls and "<tool_call>" in (content + reasoning) and (not content.strip() or "<tool_call>" in content):
            tool_calls = parse_text_tool_calls(content if "<tool_call>" in content else reasoning)
            if tool_calls:
                log.info("Llamada a herramienta rescatada del texto del modelo: %s", [c["function"]["name"] for c in tool_calls])
                content = re.sub(r"<tool_call>.*?(</tool_call>|$)", "", content, flags=re.S).strip()
        for i, c in enumerate(tool_calls):
            c["id"] = c["id"] or f"call_{int(time.time()*1000)}_{i}"
        if started:
            await hub.emit("chat_end", text=content, speak=not tool_calls, audio_handled=_voice_handles_audio())
        return content, tool_calls


class TokenMeter:
    """Tokens en vivo para el HUD: fase (leyendo/pensando/escribiendo/herramienta), cuántos se han pensado y
    escrito, velocidad y contexto ocupado. Cada fragmento del stream equivale a ~1 token."""

    def __init__(self, engine: str, ctx_max: int, prompt_est: int) -> None:
        self.engine, self.ctx_max, self.prompt = engine, int(ctx_max or 0), int(prompt_est or 0)
        self.t0 = time.monotonic()
        self.t_first = 0.0
        self.think = self.out = 0
        self.phase = "leyendo"
        self._last = 0.0

    def add(self, kind: str, n: int = 1) -> None:
        if not self.t_first:
            self.t_first = time.monotonic()
        if kind == "pensando":
            self.think += n
        else:
            self.out += n
        self.phase = kind

    def payload(self, phase: str | None = None, final: dict | None = None) -> dict:
        now = time.monotonic()
        gen = self.think + self.out
        tps = gen / (now - self.t_first) if self.t_first and now - self.t_first > 0.3 else 0.0
        d = {"phase": phase or self.phase, "engine": self.engine, "think": self.think, "out": self.out,
             "tps": round(tps, 1), "prompt": self.prompt, "ctx_max": self.ctx_max,
             "ctx_used": min(self.prompt + gen, self.ctx_max) if self.ctx_max else self.prompt + gen,
             "elapsed": round(now - self.t0, 1)}
        if final:
            d.update(final)
        return d

    def due(self) -> bool:
        now = time.monotonic()
        if now - self._last >= 0.4:
            self._last = now
            return True
        return False


def parse_text_tool_calls(text: str) -> list[dict]:
    """Convierte llamadas escritas como texto en tool_calls estándar.

    Formatos: XML de Qwen3-Coder (<function=x><parameter=y>v</parameter>) y JSON de Hermes ({"name":..,"arguments":..}).
    """
    calls = []
    for i, block in enumerate(re.findall(r"<tool_call>(.*?)(?:</tool_call>|$)", text, re.S)):
        name, args = None, {}
        fm = re.search(r"<function=([\w.-]+)>", block)
        if fm:
            name = fm.group(1)
            for k, v in re.findall(r"<parameter=([\w.-]+)>\s*(.*?)\s*</parameter>", block, re.S):
                try:
                    args[k] = json.loads(v) if re.fullmatch(r"-?\d+(\.\d+)?|true|false|null|[\[{].*", v, re.S) else v
                except ValueError:
                    args[k] = v
        else:
            try:
                obj = json.loads(block.strip())
                name, args = obj.get("name"), obj.get("arguments") or obj.get("parameters") or {}
                if isinstance(args, str):
                    args = json.loads(args)
            except ValueError:
                continue
        if name and name in tools.REGISTRY:
            calls.append({"id": f"call_txt_{int(time.time() * 1000)}_{i}", "type": "function",
                          "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}})
    return calls


_ESC = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_LIVE_KEYS = {"write_file": "content", "append_file": "content", "edit_file": "new_text", "office_create": "content"}


def _compact_tool_calls(m: dict) -> dict:
    """Quita del historial el contenido de archivos ya escritos (ya está en disco) y repara argumentos
    inválidos: un proyecto de varios archivos no debe llenar el contexto con su propio código, y una
    llamada cortada no debe reenviarse (el motor rechaza la petición entera)."""
    calls = []
    changed = False
    for tc in m["tool_calls"]:
        fn = tc.get("function") or {}
        raw = fn.get("arguments") or ""
        try:
            args = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            args = None
        if not isinstance(args, dict):
            tc = {**tc, "function": {**fn, "arguments": "{}"}}
            changed = True
        elif fn.get("name") in _LIVE_KEYS and len(raw) > 600:
            # solo la ruta: el resumen no debe parecer contenido (el modelo lo copiaba dentro de los archivos)
            tc = {**tc, "function": {**fn, "arguments": json.dumps({"path": args.get("path", "")}, ensure_ascii=False)}}
            changed = True
        calls.append(tc)
    return {**m, "tool_calls": calls} if changed else m


_FENCE_RX = re.compile(r"```([\w+#.-]*)[^\n]*\n(.*?)```", re.S)
_FNAME_RX = re.compile(r"([\w.\-]+(?:[/\\][\w.\-]+)*\.(?:php|html?|css|js|mjs|ts|tsx|jsx|json|sql|py|md|txt|xml|yml|yaml|ini|env|sh|bat|ps1|vue|java|cs|go|rs|c|cpp|h))\b", re.I)
_LANG_EXT = {"php": "php", "html": "html", "css": "css", "javascript": "js", "js": "js", "typescript": "ts", "ts": "ts",
             "json": "json", "sql": "sql", "python": "py", "py": "py", "bash": "sh", "sh": "sh", "powershell": "ps1",
             "ps1": "ps1", "xml": "xml", "yaml": "yml", "yml": "yml", "bat": "bat", "jsx": "jsx", "tsx": "tsx"}


def extract_code_files(text: str, min_chars: int = 300) -> list[tuple[str, str]]:
    """Bloques de código pegados en el chat → [(ruta relativa, contenido)], usando el nombre de archivo
    que el modelo mencione justo antes de cada bloque (p. ej. «**Archivo:** `api/index.php`»)."""
    files: list[tuple[str, str]] = []
    used: set[str] = set()
    last = 0
    for i, mt in enumerate(_FENCE_RX.finditer(text)):
        lang, code = mt.group(1).lower(), mt.group(2)
        before = text[last:mt.start()][-300:]
        last = mt.end()
        if len(code.strip()) < min_chars or lang in ("text", "txt", "plaintext", "") and "├" in code:
            continue
        names = _FNAME_RX.findall(before)
        name = names[-1].replace("\\", "/").lstrip("/") if names else ""
        if not name:
            ext = _LANG_EXT.get(lang)
            if not ext:
                continue
            name = f"archivo_{i + 1}.{ext}"
        name = re.sub(r"\.\.+/", "", name)          # sin escapar de la carpeta del proyecto
        base, n = name, 2
        while name in used:
            stem, dot, ext = base.rpartition(".")
            name = f"{stem}_{n}.{ext}"
            n += 1
        used.add(name)
        files.append((name, code.rstrip() + "\n"))
    return files


def partial_json_str(raw: str, key: str) -> str | None:
    """Extrae el valor (posiblemente incompleto) de una cadena JSON mientras se transmite."""
    m = re.search(rf'"{key}"\s*:\s*"', raw)
    if not m:
        return None
    out, i, n = [], m.end(), len(raw)
    while i < n:
        c = raw[i]
        if c == '"':
            break
        if c == "\\":
            if i + 1 >= n:
                break
            e = raw[i + 1]
            if e == "u":
                if i + 6 > n:
                    break
                try:
                    out.append(chr(int(raw[i + 2:i + 6], 16)))
                except ValueError:
                    pass
                i += 6
                continue
            out.append(_ESC.get(e, e))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _voice_handles_audio() -> bool:
    from ..tools import voice
    return voice.backend_tts_enabled()


brain = NeuralRouter()
