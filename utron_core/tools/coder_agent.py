"""Agente de Programación Senior: lee, crea, edita y busca en proyectos; ejecuta pruebas.

Todo lo que escribe se envía en vivo al panel «Síntesis de Código LIVE» del HUD.
"""
from __future__ import annotations

import difflib
import fnmatch
import os
import re
from pathlib import Path

from .. import config
from ..core import google
from ..core.events import hub
from . import tool
from .terminal import run

IGNORED_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".idea", ".vs", "target"}


def _short(p) -> str:
    """Solo el nombre del archivo o carpeta (para el registro y la voz: «Creando pagos.php»)."""
    s = str(p or "").rstrip("\\/")
    if google.is_ref(s):
        return google.split_ref(s)[0] or "archivo de Google"
    return Path(s).name or s or "archivo"


def _write_label(a: dict) -> str:
    try:
        exists = _path(a.get("path", "")).exists()
    except Exception:
        exists = False
    return f"{'Reescribiendo' if exists else 'Creando'} {_short(a.get('path'))}"


def _path(p: str) -> Path:
    from ..core.paths import resolve   # Documentos/Escritorio reales (OneDrive incluido)
    return resolve(p)


def _show(path: Path, content: str, kind: str = "file") -> None:
    hub.emit_threadsafe("state", state="coding")
    hub.code_threadsafe(path.name, content, kind, str(path))


@tool("read_file", "Lee un archivo de texto (opcionalmente un rango de líneas).",
      {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["path"],
      state="coding", describe=lambda a: f"Leyendo {_short(a.get('path'))}")
def read_file(path: str, start_line: int = 1, end_line: int | None = None):
    if google.is_ref(path):
        from .google_docs import read
        got = read(path)
        if isinstance(got, dict):
            return got
        lines = got[1].splitlines()
        sel = lines[max(0, start_line - 1): end_line or len(lines)]
        return {"file": got[0], "total_lines": len(lines), "content": "\n".join(sel)}
    p = _path(path)
    if not p.exists():
        import difflib
        near = difflib.get_close_matches(p.name, [f.name for f in p.parent.glob("*")] if p.parent.exists() else [], n=4, cutoff=0.5)
        return {"error": f"No existe el archivo {p}." + (f" ¿Quizá: {', '.join(near)}?" if near else "")}
    if p.suffix.lower() in (".docx", ".docm"):
        from .word_edit import plain
        text = plain(p)
    elif p.suffix.lower() in (".xlsx", ".xlsm"):
        from .excel_edit import plain
        text = plain(p)
    elif p.suffix.lower() in (".pptx", ".pptm"):
        from .ppt_edit import plain
        text = plain(p)
    else:
        text = p.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    sel = lines[max(0, start_line - 1): end_line or len(lines)]
    _show(p, "\n".join(sel), "read")
    numbered = "\n".join(f"{i:>5} | {l}" for i, l in enumerate(sel, start=max(1, start_line)))
    return {"path": str(p), "total_lines": len(lines), "content": numbered[:40000]}


_SUMMARY_RX = re.compile(r"\[\d[\d.,]* caracteres, \d+ l[ií]neas")


def _not_a_summary(content: str) -> dict | None:
    """El modelo a veces copia resúmenes del historial en lugar del código: se rechaza antes de escribir."""
    if _SUMMARY_RX.search(content or "") or "ya guardado en disco" in (content or ""):
        return {"error": "El contenido es un resumen del historial, no el código real. No se escribió nada: "
                         "escribe el contenido completo del archivo."}
    return None


_OWN_FILE = config.DATA_DIR / "archivos_de_ultron.json"
_own_cache: set[str] | None = None


def _own() -> set[str]:
    global _own_cache
    if _own_cache is None:
        import json as _json
        try:
            _own_cache = set(_json.loads(_OWN_FILE.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            _own_cache = set()
    return _own_cache


def mark_own(p: Path) -> None:
    """Recuerda que este archivo lo creó Ultron (rehacerlo luego no necesita permiso del señor)."""
    import json as _json
    own = _own()
    key = str(p.resolve()).lower()
    if key in own:
        return
    own.add(key)
    try:
        _OWN_FILE.parent.mkdir(parents=True, exist_ok=True)
        _OWN_FILE.write_text(_json.dumps(sorted(own)[-5000:]), encoding="utf-8")
    except OSError:
        pass


def is_own(p: Path) -> bool:
    try:
        return str(p.resolve()).lower() in _own()
    except OSError:
        return False


def backup_version(p: Path) -> str | None:
    """Copia de la versión anterior antes de reemplazar un archivo (para poder deshacer)."""
    import shutil as _sh
    import time as _t
    try:
        d = config.DATA_DIR / "versiones"
        d.mkdir(parents=True, exist_ok=True)
        dest = d / f"{p.stem}_{_t.strftime('%Y%m%d_%H%M%S')}{p.suffix}"
        _sh.copy2(p, dest)
        olds = sorted(d.glob("*"), key=lambda f: f.stat().st_mtime)
        for f in olds[:-300]:                            # se guardan las 300 versiones más recientes
            f.unlink(missing_ok=True)
        return str(dest)
    except OSError:
        return None


def _overwrite_guard(a: dict) -> str | None:
    p = _path(a.get("path", ""))
    if not p.exists() or "_pruebas" in p.parts:     # los scripts temporales de _pruebas/ no piden permiso
        return None
    if is_own(p):                                    # lo creó Ultron: lo rehace sin preguntar (queda copia)
        return None
    try:
        if p.stat().st_size == 0:                    # archivo vacío: no hay nada que perder
            return None
    except OSError:
        pass
    try:
        import time as _t
        n = len(p.read_text(encoding="utf-8", errors="replace").splitlines())
        when = _t.strftime("%d/%m %H:%M", _t.localtime(p.stat().st_mtime))
        new = len((a.get("content") or "").splitlines())
        return (f"Sobrescribir {p.name} de la carpeta {p.parent.name}: ya existe con {n} líneas (modificado {when}); "
                f"se reemplazará por una versión nueva de {new} líneas y se perderá el contenido actual")
    except OSError:
        return f"Sobrescribir el archivo existente {p}"


@tool("write_file", "Crea o reemplaza por completo un archivo con el contenido dado (se muestra en vivo en el HUD). "
      "Rehacer un archivo que creaste tú no pide permiso (queda copia de la versión anterior); sobrescribir uno del "
      "señor sí. Para cambios parciales usa edit_file.",
      {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"],
      state="coding", guard=_overwrite_guard, describe=_write_label)
def write_file(path: str, content: str):
    p = _path(path)
    if (bad := _not_a_summary(content)):
        return bad
    from ..core.paths import writable_check
    if (aviso := writable_check(p)):          # OneDrive/Dropbox/Google Drive/MEGA: avisar y pedir otra ruta
        hub.emit_threadsafe("action", text=f"⚠ {aviso['error']} Pido otra carpeta al señor.")
        return aviso
    p.parent.mkdir(parents=True, exist_ok=True)
    prev = backup_version(p) if p.exists() and p.stat().st_size else None
    _show(p, content, "write")
    p.write_text(content, encoding="utf-8")
    mark_own(p)
    return {"written": str(p), "lines": content.count("\n") + 1, **({"version_anterior": prev} if prev else {})}


_MEMBER_RX = re.compile(r"^\s*(?:/\*\*.*?\*/\s*|#\[[^\]]*\]\s*|//[^\n]*\n\s*)*(?:(?:public|private|protected|static|"
                        r"abstract|final|async|override|readonly)\s+)+(?:function\b|[\w\\?<>\[\]]+\s+\$?\w+\s*[=;(])", re.S)
_CLASS_EXTS = {".php", ".js", ".mjs", ".ts", ".java", ".cs", ".kt", ".dart"}


def merge_into_class(prev: str, content: str, ext: str) -> str | None:
    """Métodos añadidos al final de un archivo cuya clase ya está cerrada («}» final): quedarían FUERA de la clase
    (error de sintaxis). Devuelve el archivo con los métodos dentro de la clase, o None si no es ese caso."""
    if ext.lower() not in _CLASS_EXTS or not prev.rstrip().endswith("}"):
        return None
    body = re.sub(r"^\s*<\?php\s*", "", content)
    if not _MEMBER_RX.match(body) or body.count("{") != body.count("}"):
        return None
    if prev.count("{") != prev.count("}") or not re.search(r"\b(?:class|trait|interface|enum)\s+\w+", prev):
        return None                                   # archivo a medias (se está escribiendo por partes): append normal
    cut = prev.rstrip().rfind("}")
    head = prev[:cut].rstrip("\n") + "\n\n"
    return head + body.strip("\n") + "\n}\n"


@tool("append_file", "Añade contenido al FINAL de un archivo (lo crea si no existe). Úsalo para escribir archivos "
      "grandes por partes o continuar un archivo que quedó a medias (sin repetir lo ya escrito).",
      {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"],
      state="coding", describe=lambda a: f"Añadiendo a {_short(a.get('path'))}")
def append_file(path: str, content: str):
    p = _path(path)
    if (bad := _not_a_summary(content)):
        return bad
    from ..core.paths import writable_check
    if (aviso := writable_check(p)):
        hub.emit_threadsafe("action", text=f"⚠ {aviso['error']} Pido otra carpeta al señor.")
        return aviso
    p.parent.mkdir(parents=True, exist_ok=True)
    prev = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
    if prev and (merged := merge_into_class(prev, content, p.suffix)) is not None:
        p.write_text(merged, encoding="utf-8")
        _show(p, merged, "write")
        return {"appended": str(p), "nota": "Los métodos se colocaron DENTRO de la clase (antes de su «}» final): "
                                            "al final del archivo habrían quedado fuera y dado error de sintaxis.",
                "total_lines": merged.count("\n") + 1}
    if prev and not prev.endswith("\n") and not content.startswith("\n"):
        content = "\n" + content
    with p.open("a", encoding="utf-8") as f:
        f.write(content)
    if not prev:
        mark_own(p)
    full = prev + content
    _show(p, full, "write")
    return {"appended": str(p), "added_lines": content.count("\n") + 1, "total_lines": full.count("\n") + 1}


@tool("edit_file", "Reemplaza un fragmento exacto de un archivo por otro (old_text debe aparecer una sola vez).",
      {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}}, ["path", "old_text", "new_text"],
      state="coding", describe=lambda a: f"Editando {_short(a.get('path'))}")
def edit_file(path: str, old_text: str, new_text: str):
    p = _path(path)
    from ..core.paths import writable_check
    if (aviso := writable_check(p)):
        hub.emit_threadsafe("action", text=f"⚠ {aviso['error']} Pido otra carpeta al señor.")
        return aviso
    src = p.read_text(encoding="utf-8")
    n = src.count(old_text)
    if n == 1:
        out = src.replace(old_text, new_text)
    elif n > 1:
        return {"error": f"old_text aparece {n} veces; debe ser único. Incluye más contexto o usa replace_lines."}
    else:
        out = _fuzzy_replace(src, old_text, new_text)
        if out is None:
            return {"error": "No encuentro old_text en el archivo (ni ignorando espacios). Lee las líneas con read_file y usa "
                             "replace_lines con los números de línea."}
    p.write_text(out, encoding="utf-8")
    _show(p, out, "edit")
    diff = "".join(difflib.unified_diff(src.splitlines(True), out.splitlines(True), fromfile="antes", tofile="después", n=2))
    return {"edited": str(p), "diff": diff[:6000]}


_CHECK_EXT = {".php", ".js", ".mjs", ".py", ".json", ".html", ".htm"}


@tool("check_code", "Revisa de una vez la sintaxis de un archivo o de TODA una carpeta de proyecto (PHP, JS, Python, JSON, "
      "HTML) y detecta código repetido. Úsala para auditar un proyecto en un solo paso en vez de revisar archivo por archivo.",
      {"path": {"type": "string", "description": "Archivo o carpeta del proyecto."}}, ["path"],
      state="coding", describe=lambda a: f"Revisando el código de {_short(a.get('path'))}")
def check_code(path: str):
    from ..core.brain import review_file
    root = _path(path)
    if not root.exists():
        return {"error": f"No existe {root}"}
    files = [root] if root.is_file() else [
        f for f in root.rglob("*") if f.is_file() and f.suffix.lower() in _CHECK_EXT
        and not any(part in IGNORED_DIRS for part in f.relative_to(root).parts)][:400]
    problems = {}
    for f in files:
        probs = review_file(str(f))
        if probs:
            problems[f.name if root.is_file() else f.relative_to(root).as_posix()] = probs
    result = {"revisados": len(files), "sin_errores": len(files) - len(problems), "con_problemas": problems}
    lines = [f"{len(files)} archivos revisados · {len(problems)} con problemas"] + [f"✖ {k}: {'; '.join(v)}" for k, v in problems.items()]
    if root.is_dir():                       # lo que solo se ve mirando varios archivos a la vez
        from .web_check import cross_check
        cross = cross_check(root)
        result["entre_archivos"] = cross
        lines += [f"✖ {c}" for c in cross]
        if any(f.suffix.lower() == ".php" for f in files):
            result["siguiente"] = "Cuando no queden problemas, prueba la web de verdad con test_web."
    _show(root if root.is_file() else root / "revision.txt", "\n".join(lines), "output")
    return result


def _fuzzy_replace(src: str, old: str, new: str) -> str | None:
    """Coincidencia ignorando espacios al principio/final de cada línea (los modelos pequeños fallan la sangría)."""
    lines = src.split("\n")
    want = [l.strip() for l in old.strip("\n").split("\n")]
    while want and not want[0]:
        want.pop(0)
    while want and not want[-1]:
        want.pop()
    if not want:
        return None
    hits = [i for i in range(len(lines) - len(want) + 1) if [l.strip() for l in lines[i:i + len(want)]] == want]
    if len(hits) != 1:
        return None
    i = hits[0]
    indent = lines[i][:len(lines[i]) - len(lines[i].lstrip())]
    new_lines = new.strip("\n").split("\n") if new.strip() else []
    if new_lines and not new_lines[0].startswith((" ", "\t")) and indent:
        new_lines = [indent + l if l.strip() else l for l in new_lines]   # conserva la sangría original
    return "\n".join(lines[:i] + new_lines + lines[i + len(want):])


@tool("replace_lines", "Reemplaza (o borra, con new_text vacío) las líneas start_line..end_line de un archivo. Usa los "
      "números de línea que muestra read_file. Más fiable que edit_file para borrar o cambiar bloques.",
      {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"},
       "new_text": {"type": "string", "description": "Texto nuevo para esas líneas (vacío = borrarlas)."}},
      ["path", "start_line", "end_line"], state="coding",
      describe=lambda a: f"Editando {_short(a.get('path'))} (líneas {a.get('start_line')}-{a.get('end_line')})")
def replace_lines(path: str, start_line: int, end_line: int, new_text: str = ""):
    p = _path(path)
    from ..core.paths import writable_check
    if (aviso := writable_check(p)):
        return aviso
    if not p.exists():
        return {"error": f"No existe el archivo {p}."}
    src = p.read_text(encoding="utf-8")
    lines = src.split("\n")
    a, b = int(start_line), int(end_line)
    if a < 1 or b < a or a > len(lines):
        return {"error": f"Rango no válido: el archivo tiene {len(lines)} líneas."}
    b = min(b, len(lines))
    new_lines = new_text.split("\n") if new_text else []
    out = "\n".join(lines[:a - 1] + new_lines + lines[b:])
    p.write_text(out, encoding="utf-8")
    _show(p, out, "edit")
    removed = "\n".join(lines[a - 1:b])
    return {"edited": str(p), "replaced_lines": f"{a}-{b}", "removed_preview": removed[:600],
            "total_lines": len(out.split("\n"))}


@tool("list_dir", "Lista el árbol de un directorio (ignora node_modules, .git, venv...).",
      {"path": {"type": "string"}, "depth": {"type": "integer", "description": "Profundidad, por defecto 2."}}, ["path"], state="coding")
def list_dir(path: str, depth: int = 2):
    if google.is_ref(path):
        from .google_docs import listing
        return listing(path)
    root = _path(path)
    if not root.exists():
        return {"error": f"La carpeta {root} no existe (todavía). Créala escribiendo su primer archivo con write_file."}
    out: list[str] = []

    def walk(d: Path, lvl: int):
        if lvl > depth or len(out) > 400:
            return
        try:
            entries = sorted(d.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
        except PermissionError:
            return
        for e in entries:
            if e.name in IGNORED_DIRS:
                continue
            out.append("  " * lvl + (e.name + "/" if e.is_dir() else f"{e.name}  ({e.stat().st_size} B)"))
            if e.is_dir():
                walk(e, lvl + 1)

    walk(root, 0)
    return {"root": str(root), "tree": "\n".join(out)}


@tool("search_code", "Busca un patrón (regex) en los archivos de un proyecto. Devuelve archivo:línea: texto.",
      {"pattern": {"type": "string"}, "path": {"type": "string"}, "glob": {"type": "string", "description": "Filtro, p. ej. '*.py'."}},
      ["pattern", "path"], state="coding", describe=lambda a: f"Buscando «{a.get('pattern')}» en {_short(a.get('path'))}")
def search_code(pattern: str, path: str, glob: str = "*"):
    rx = re.compile(pattern, re.IGNORECASE)
    hits = []
    for dirpath, dirnames, files in os.walk(_path(path)):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
        for f in files:
            if not fnmatch.fnmatch(f, glob):
                continue
            fp = Path(dirpath) / f
            try:
                if fp.stat().st_size > 2_000_000:
                    continue
                for i, line in enumerate(fp.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{fp}:{i}: {line.strip()[:200]}")
                        if len(hits) >= 200:
                            return {"matches": hits, "truncated": True}
            except OSError:
                continue
    return {"matches": hits}


@tool("run_tests", "Ejecuta las pruebas o un comando de verificación en un proyecto (p. ej. 'pytest -q', 'npm test') y devuelve la salida para depurar iterativamente.",
      {"command": {"type": "string"}, "cwd": {"type": "string"}}, ["command", "cwd"],
      state="coding", describe=lambda a: f"Pruebas: `{a.get('command')}` en {_short(a.get('cwd'))}")
def run_tests(command: str, cwd: str):
    from ..core.safety import classify_command
    if classify_command(command):
        return {"error": "Este comando no parece una prueba. Usa run_command (pedirá confirmación)."}
    res = run(command, "powershell", str(_path(cwd)), timeout=600)
    hub.code_threadsafe("pruebas.log", f"PS {cwd}> {command}\n\n" + (res.get("stdout", "") + "\n" + res.get("stderr", ""))[-12000:], "output")
    return res
