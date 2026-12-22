"""Memoria persistente de ULTRON en SQLite (con búsqueda de texto completo FTS5)."""
from __future__ import annotations

import re
from pathlib import Path
import sqlite3
import threading
from datetime import datetime

from .. import config
from . import tool

_lock = threading.Lock()
_conn = sqlite3.connect(config.MEMORY_DB, check_same_thread=False)
_conn.execute("PRAGMA journal_mode=WAL")
_conn.executescript("""
CREATE TABLE IF NOT EXISTS memories(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    category TEXT DEFAULT 'general',
    created TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(content, category, content='memories', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS mem_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, content, category) VALUES (new.id, new.content, new.category);
END;
CREATE TABLE IF NOT EXISTS conversation(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    ts TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS mem_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content, category) VALUES('delete', old.id, old.content, old.category);
END;
""")
_conn.commit()


# ---------------------------------------------------------------- conversación persistente
def _current_session() -> int:
    row = _conn.execute("SELECT MAX(session) FROM conversation").fetchone()
    return row[0] or 1


def log_message(role: str, content: str) -> None:
    """Guarda cada mensaje al momento: si Ultron se cierra o se cae, la conversación no se pierde."""
    if not content or not content.strip():
        return
    with _lock:
        _conn.execute("INSERT INTO conversation(session, role, content, ts) VALUES (?,?,?,?)",
                      (_current_session(), role, content.strip()[:8000], datetime.now().isoformat(timespec="seconds")))
        _conn.commit()


def new_session() -> None:
    """«Reiniciar núcleo»: la conversación siguiente empieza de cero (lo anterior queda archivado)."""
    with _lock:
        _conn.execute("INSERT INTO conversation(session, role, content, ts) VALUES (?,?,?,?)",
                      (_current_session() + 1, "system", "— nueva conversación —", datetime.now().isoformat(timespec="seconds")))
        _conn.commit()


def recent_conversation(limit: int = 24) -> list[dict]:
    """Últimos mensajes de la conversación actual (para restaurarla al abrir Ultron)."""
    with _lock:
        session = _current_session()
        rows = _conn.execute("SELECT role, content, ts FROM conversation WHERE session=? AND role IN ('user','assistant') "
                             "ORDER BY id DESC LIMIT ?", (session, limit)).fetchall()
    return [dict(role=r[0], content=r[1], ts=r[2]) for r in reversed(rows)]


_ABS_PATH_RX = re.compile(r"[A-Za-z]:\\[^\s\"'|,;:*?<>()\[\]]+")


def still_true(text: str) -> bool:
    """Un recuerdo que nombra una carpeta o archivo que YA NO EXISTE (el señor lo borró) no se usa: haría que el modelo
    hablara de proyectos inexistentes como si siguieran ahí."""
    for raw in _ABS_PATH_RX.findall(text or ""):
        path = Path(raw.rstrip(".\\/"))
        probe = path if path.suffix or path.exists() else path
        # se comprueba la ruta o, si es de un archivo, su carpeta
        if not probe.exists() and not (probe.suffix and probe.parent.exists() and probe.parent != Path(probe.anchor)):
            return False
    return True


def recent_activities(limit: int = 6) -> list[str]:
    """Últimas actividades realizadas (para responder «¿qué estuvimos haciendo?»)."""
    with _lock:
        rows = _conn.execute("SELECT content FROM memories WHERE category='actividad' ORDER BY id DESC LIMIT ?",
                             (limit * 3,)).fetchall()
    return [r[0] for r in reversed(rows) if still_true(r[0])][-limit:]


_RECALL_RX = re.compile(r"(recuerd|estuvimos|hicimos|hablamos|quedamos|tratamos|trabajamos|anterior|antes de|ayer|"
                        r"la última vez|la ultima vez|qué pasó|que paso|qué estaba|que estaba|retom|contin[uú]|seguimos|reanud)", re.I)


def is_recall(text: str) -> bool:
    return bool(_RECALL_RX.search(text))


def message_count() -> int:
    with _lock:
        return _conn.execute("SELECT COUNT(*) FROM conversation WHERE role IN ('user','assistant')").fetchone()[0]


def add_activity(user_text: str, actions: list[str], answer: str) -> int | None:
    """Recuerdo automático de lo REALIZADO en una tarea (archivos, comandos, búsquedas…)."""
    if not actions:
        return None
    hechos = "; ".join(dict.fromkeys(a.strip() for a in actions if a.strip()))[:600]
    resumen = (answer or "").strip().split("\n")[0][:220]
    texto = f"{datetime.now():%d/%m/%Y %H:%M} · El señor pidió: «{user_text.strip()[:160]}». Ultron hizo: {hechos}."
    if resumen:
        texto += f" Resultado: {resumen}"
    return add(texto, "actividad")


def count() -> int:
    with _lock:
        return _conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]


def add(content: str, category: str = "general") -> int:
    with _lock:
        cur = _conn.execute("INSERT INTO memories(content, category, created) VALUES (?,?,?)",
                            (content.strip(), category, datetime.now().isoformat(timespec="seconds")))
        _conn.commit()
        return cur.lastrowid


# palabras que no sirven para decidir si un recuerdo es relevante
_STOP = set("""hola buenos buenas dias días tardes noches señor senor ultron gracias favor por para pero como cómo
que qué cual cuál esto esta este eso esa ese aquí alli allí ahora hoy dime puedes podrías quiero tengo hacer haz
una uno unos unas los las del con sin sobre muy más mas bien mal sí también todo nada algo solo sólo""".split())


def search(query: str, limit: int = 8, fallback: bool = True) -> list[dict]:
    words = [w for w in re.findall(r"\w{4,}", query.lower()) if w not in _STOP][:12]
    with _lock:
        if words:
            q = " OR ".join(f'"{w}"' for w in words)
            rows = _conn.execute(
                "SELECT m.id, m.content, m.category, m.created FROM memories_fts f JOIN memories m ON m.id=f.rowid "
                "WHERE memories_fts MATCH ? ORDER BY rank LIMIT ?", (q, limit)).fetchall()
        else:
            rows = []
        if not rows and fallback:   # solo para búsquedas explícitas (herramienta memory_search)
            rows = _conn.execute("SELECT id, content, category, created FROM memories ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(id=r[0], content=r[1], category=r[2], created=r[3]) for r in rows]


def relevant(query: str, limit: int = 6) -> list[str]:
    """Recuerdos que de verdad tienen que ver con la frase (sin relleno: un «Buenos días» no trae ninguno)."""
    try:
        return [m["content"] for m in search(query, limit * 2, fallback=False) if still_true(m["content"])][:limit]
    except sqlite3.Error:
        return []


def delete(memory_id: int) -> bool:
    with _lock:
        cur = _conn.execute("DELETE FROM memories WHERE id=?", (memory_id,))
        _conn.commit()
        return cur.rowcount > 0


# ---------------------------------------------------------------- herramientas
@tool("memory_save", "Guarda en la memoria persistente un dato duradero sobre el señor (preferencias, proyectos, datos útiles).",
      {"content": {"type": "string", "description": "El dato a recordar, en una frase autocontenida."},
       "category": {"type": "string", "description": "preferencia | proyecto | persona | sistema | general"}},
      ["content"], state="thinking", describe=lambda a: f"Memoria ← «{a.get('content','')[:70]}»")
def memory_save(content: str, category: str = "general"):
    mid = add(content, category)
    from ..core.events import hub
    hub.emit_threadsafe("memory", count=count())
    return {"saved": mid}


@tool("memory_search", "Busca en la memoria persistente recuerdos relacionados con una consulta.",
      {"query": {"type": "string"}}, ["query"], state="thinking")
def memory_search(query: str):
    return search(query)


@tool("memory_forget", "Elimina un recuerdo por su id.", {"memory_id": {"type": "integer"}}, ["memory_id"],
      state="thinking", guard=lambda a: "Borrado de un recuerdo")
def memory_forget(memory_id: int):
    return {"deleted": delete(memory_id)}


# ------------------------------------------------------------------ respaldo, restauración y limpieza (⚙ → MEMORIA)
def stats() -> dict:
    """Resumen de la memoria para la configuración."""
    with _lock:
        msgs = _conn.execute("SELECT COUNT(*) FROM conversation").fetchone()[0]
        acts = _conn.execute("SELECT COUNT(*) FROM memories WHERE category='actividad'").fetchone()[0]
        mems = _conn.execute("SELECT COUNT(*) FROM memories WHERE category<>'actividad'").fetchone()[0]
    try:
        size = sum(p.stat().st_size for p in config.MEMORY_DB.parent.glob(config.MEMORY_DB.name + "*"))
    except OSError:
        size = 0
    return {"mensajes": msgs, "recuerdos": mems, "actividades": acts, "bytes": size, "archivo": str(config.MEMORY_DB)}


def backup(dest: str) -> dict:
    """Copia consistente de la memoria (API de respaldo de SQLite: funciona con Ultron en marcha)."""
    from pathlib import Path
    p = Path(dest)
    p.parent.mkdir(parents=True, exist_ok=True)
    target = sqlite3.connect(str(p))
    try:
        with _lock:
            _conn.commit()
            _conn.backup(target)
    finally:
        target.close()
    return {"respaldo": str(p), "bytes": p.stat().st_size, **{k: v for k, v in stats().items() if k != "archivo"}}


def _is_memory_db(path: str) -> bool:
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            c.close()
        return {"memories", "conversation"} <= names
    except sqlite3.Error:
        return False


def restore(src: str, safety_dir: str | None = None) -> dict:
    """Reemplaza la memoria por la de un respaldo. Antes guarda un respaldo automático de la actual."""
    from datetime import datetime
    from pathlib import Path
    if not Path(src).is_file():
        return {"error": f"No existe el archivo {src}"}
    if not _is_memory_db(src):
        return {"error": "Ese archivo no es un respaldo de la memoria de Ultron."}
    safety = Path(safety_dir or config.MEMORY_DB.parent / "respaldos") / f"antes_de_restaurar_{datetime.now():%Y%m%d_%H%M%S}.sqlite3"
    backup(str(safety))
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        with _lock:
            source.backup(_conn)
            _conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
            _conn.commit()
    finally:
        source.close()
    return {"restaurado": src, "respaldo_previo": str(safety), **{k: v for k, v in stats().items() if k != "archivo"}}


def clear(kind: str) -> dict:
    """Limpia la memoria: 'conversacion', 'recuerdos' (recuerdos y actividades) o 'todo'."""
    if kind not in ("conversacion", "recuerdos", "todo"):
        return {"error": "Tipo de limpieza no válido"}
    with _lock:
        if kind in ("conversacion", "todo"):
            _conn.execute("DELETE FROM conversation")
        if kind in ("recuerdos", "todo"):
            _conn.execute("DELETE FROM memories")
            _conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
        _conn.commit()
        _conn.execute("VACUUM")
    if kind in ("recuerdos", "todo"):
        try:                                  # el plan de proyecto también es «memoria» de trabajo
            from ..core import project
            project.clear()
        except Exception:
            pass
    if kind == "todo":
        try:
            from . import speakers
            speakers.clear()
        except Exception:
            pass
    return {"limpiado": kind, **{k: v for k, v in stats().items() if k != "archivo"}}
