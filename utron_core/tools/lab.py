"""Laboratorio aislado y fijo para probar webs PHP con base de datos.

Un MySQL/MariaDB PRIVADO de Ultron (su propia carpeta de datos, puerto 47306, solo 127.0.0.1) y un servidor PHP fijo
(puerto 47380) que sirven una COPIA del proyecto con la conexión apuntando al laboratorio. Así Ultron carga el panel,
importa el esquema .sql y prueba por sí mismo sin tocar la base de datos real del señor ni su XAMPP.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from .. import config
from ..core.paths import resolve
from . import tool

LAB_DIR = config.DATA_DIR / "laboratorio"
DB_PORT = 47306
WEB_PORT = 47380
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_DETACHED = 0x00000008 | 0x00000200 if os.name == "nt" else 0
_SKIP_DIRS = {".git", ".svn", "node_modules", ".idea", ".vscode", "__pycache__", "_pruebas"}
_MYSQL_BINS = (r"C:\xampp\mysql\bin", r"C:\laragon\bin\mysql", r"C:\wamp64\bin\mysql")
_lock = threading.RLock()
_procs: dict[str, subprocess.Popen] = {}       # procesos que ha arrancado ESTE Ultron (solo esos se detienen)
_state: dict = {}


# ───────────────────────── utilidades ─────────────────────────
def _port_open(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _mysql_bin() -> Path | None:
    for base in _MYSQL_BINS:
        p = Path(base)
        if (p / "mysqld.exe").exists():
            return p
        if p.is_dir():                                   # laragon/wamp: <base>\<versión>\bin
            found = sorted(p.glob("*/bin/mysqld.exe"), reverse=True)
            if found:
                return found[0].parent
    return None


def _data_dir() -> Path:
    return LAB_DIR / "mysql"


def _www(name: str) -> Path:
    return LAB_DIR / "www" / re.sub(r"[^\w.-]+", "_", name)


def _run(argv: list[str], stdin: str | None = None, timeout: float = 120) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=_NO_WINDOW)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


# ───────────────────────── configuración de la base de datos del proyecto ─────────────────────────
_ENV_KEYS = {"host": ("DB_HOST",), "port": ("DB_PORT",), "name": ("DB_NAME", "DB_DATABASE"),
             "user": ("DB_USER", "DB_USERNAME"), "pass": ("DB_PASS", "DB_PASSWORD")}


def _project_root(path: Path) -> Path:
    """Raíz del proyecto (si se da public/, la carpeta de arriba cuando allí está la configuración)."""
    p = path if path.is_dir() else path.parent
    if p.name.lower() in ("public", "public_html", "www", "htdocs") and any(
            (p.parent / x).exists() for x in (".env", "app", "config", "composer.json", "database")):
        return p.parent
    return p


def db_settings(root: Path) -> dict | None:
    """Base de datos que usa el proyecto (de .env o de la configuración PHP). None si no usa MySQL."""
    env = root / ".env"
    out: dict = {}
    if env.exists():
        text = env.read_text(encoding="utf-8", errors="replace")
        for key, names in _ENV_KEYS.items():
            for n in names:
                m = re.search(rf"^\s*{n}\s*=\s*['\"]?([^'\"\r\n#]*)", text, re.M)
                if m:
                    out[key] = m.group(1).strip()
                    break
    if not out.get("name"):
        for f in list(root.glob("config*.php")) + list(root.glob("*/config*.php")) + list(root.glob("*/*/database.php")):
            text = f.read_text(encoding="utf-8", errors="replace")[:20000]
            for key, rx in (("name", r"(?:DB_NAME|dbname|database)['\"]?\s*(?:,|=>|=)\s*['\"]([\w-]+)"),
                            ("user", r"(?:DB_USER|username|user)['\"]?\s*(?:,|=>|=)\s*['\"]([^'\"]*)"),
                            ("pass", r"(?:DB_PASS|password|pass)['\"]?\s*(?:,|=>|=)\s*['\"]([^'\"]*)")):
                if key not in out and (m := re.search(rx, text, re.I)):
                    out[key] = m.group(1)
    if not out.get("name"):
        return None
    out.setdefault("user", "root")
    out.setdefault("pass", "")
    if (out.get("host") or "localhost").lower() not in ("localhost", "127.0.0.1", "::1", ""):
        out["remoto"] = True
    return out


def _sql_files(root: Path) -> list[Path]:
    """Esquema primero (schema/estructura/install/dump) y después datos (seed/datos/demo)."""
    found = [f for d in ("database", "db", "sql", "install", "") for f in sorted((root / d).glob("*.sql"))
             if "vendor" not in f.parts]
    found = list(dict.fromkeys(found))
    rank = lambda f: (0 if re.search(r"schema|estructura|structure|install|tables|dump", f.stem, re.I) else
                      2 if re.search(r"seed|datos|data|demo|sample|ejemplo", f.stem, re.I) else 1, f.name)
    return sorted(found, key=rank)


# ───────────────────────── MySQL privado ─────────────────────────
def _client(db: str | None = None) -> list[str] | None:
    b = _mysql_bin()
    if not b:
        return None
    argv = [str(b / "mysql.exe"), "-h", "127.0.0.1", "-P", str(DB_PORT), "-u", "root", "--default-character-set=utf8mb4"]
    return argv + ([db] if db else [])


def start_db() -> str:
    """Arranca el MySQL del laboratorio (lo crea la primera vez). Devuelve '' si va bien o el motivo del fallo."""
    with _lock:
        if _port_open(DB_PORT):
            return ""
        b = _mysql_bin()
        if not b:
            return "no encuentro MySQL/MariaDB (XAMPP, Laragon o WAMP) para montar el laboratorio"
        data = _data_dir()
        if not (data / "mysql").is_dir():
            data.parent.mkdir(parents=True, exist_ok=True)
            if data.exists():
                shutil.rmtree(data, ignore_errors=True)
            code, out = _run([str(b / "mysql_install_db.exe"), f"--datadir={data}", f"--port={DB_PORT}"], timeout=180)
            if code or not (data / "mysql").is_dir():
                return f"no pude crear la base de datos del laboratorio: {out[-400:]}"
        ini = data / "my.ini"
        argv = [str(b / "mysqld.exe")] + ([f"--defaults-file={ini}"] if ini.exists() else [f"--datadir={data}"]) + [
            f"--port={DB_PORT}", "--bind-address=127.0.0.1", "--standalone", "--skip-name-resolve"]
        try:
            _procs["db"] = subprocess.Popen(argv, cwd=str(b.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW | _DETACHED)
        except OSError as e:
            return f"no pude arrancar el MySQL del laboratorio: {e}"
        for _ in range(60):
            if _port_open(DB_PORT):
                return ""
            if _procs["db"].poll() is not None:
                break
            time.sleep(0.5)
        errs = sorted(data.glob("*.err"), key=lambda f: f.stat().st_mtime)
        tail = errs[-1].read_text(encoding="utf-8", errors="replace")[-500:] if errs else ""
        return f"el MySQL del laboratorio no responde en el puerto {DB_PORT}. {tail}".strip()


def sql(query: str, db: str | None = None) -> tuple[bool, str]:
    argv = _client(db)
    if not argv:
        return False, "no hay cliente mysql.exe"
    if err := start_db():
        return False, err
    code, out = _run(argv + ["--batch", "--table"], stdin=query, timeout=120)
    return code == 0, out


def _sql_hash(files: list[Path], cfg: dict) -> str:
    h = hashlib.sha1(json.dumps(cfg, sort_keys=True).encode())
    for f in files:
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def prepare_db(root: Path, cfg: dict, fresh: bool = False) -> dict:
    """Crea la base de datos y el usuario del proyecto en el laboratorio e importa sus .sql (si cambiaron)."""
    name = cfg["name"]
    files = _sql_files(root)
    marker = LAB_DIR / f"esquema_{re.sub(r'[^\w-]', '_', name)}.sha1"
    digest = _sql_hash(files, cfg)
    if not fresh and marker.exists() and marker.read_text() == digest:
        ok, _ = sql(f"USE `{name}`;")
        if ok:
            return {"base_de_datos": name, "importado": "sin cambios desde la última vez"}
    stmts = [f"DROP DATABASE IF EXISTS `{name}`;",
             f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"]
    user, pw = cfg.get("user") or "root", (cfg.get("pass") or "").replace("'", "''")
    if user != "root":
        for host in ("localhost", "127.0.0.1"):
            stmts += [f"CREATE USER IF NOT EXISTS '{user}'@'{host}' IDENTIFIED BY '{pw}';",
                      f"ALTER USER '{user}'@'{host}' IDENTIFIED BY '{pw}';",
                      f"GRANT ALL PRIVILEGES ON `{name}`.* TO '{user}'@'{host}';"]
    ok, out = sql("\n".join(stmts))
    if not ok:
        return {"error": f"no pude crear la base de datos {name} en el laboratorio: {out[-400:]}"}
    report = {"base_de_datos": name, "importado": [], "errores_sql": []}
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"(?im)^\s*(CREATE\s+(DATABASE|SCHEMA)|DROP\s+(DATABASE|SCHEMA)|USE)\s+[^;]*;", "", text)    # siempre en la base del laboratorio
        ok, out = sql(text, name)
        rel = f.relative_to(root).as_posix()
        if ok:
            report["importado"].append(rel)
        else:
            report["errores_sql"].append(f"{rel}: {out[-300:]}")
    if not files:
        report["nota"] = "el proyecto no tiene ningún .sql: la base de datos está vacía (crea database/schema.sql)"
    if not report["errores_sql"]:
        report.pop("errores_sql")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(digest)
    return report


# ───────────────────────── copia del proyecto ─────────────────────────
def _skip(rel: Path, light: bool) -> bool:
    """En la copia rápida (vigilante) no se recorre vendor/, salvo vendor/composer (los mapas del autoload)."""
    parts = rel.parts
    if not light or not parts:
        return False
    if parts[0] == "node_modules":
        return True
    return parts[0] == "vendor" and len(parts) >= 2 and parts[1] != "composer"


def sync_copy(root: Path, light: bool = False) -> tuple[Path, list[str]]:
    """Copia incremental del proyecto en el laboratorio (solo los archivos cambiados; borra los que ya no existen).
    Devuelve la carpeta de la copia y los archivos copiados (rutas relativas)."""
    dest = _www(root.name)
    seen: set[Path] = set()
    changed: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel = Path(dirpath).relative_to(root)
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not _skip(rel / d, light)]
        for fn in filenames:
            src = Path(dirpath) / fn
            dst = dest / rel / fn
            seen.add(dst)
            try:
                st = src.stat()
                if _patched.get(str(dst)) == int(st.st_mtime) and dst.exists():
                    continue                  # adaptado al laboratorio y el original no ha cambiado
                _patched.pop(str(dst), None)
                if dst.exists():
                    dt = dst.stat()
                    if dt.st_size == st.st_size and int(dt.st_mtime) == int(st.st_mtime):
                        continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                changed.append((rel / fn).as_posix())
            except OSError:
                continue
    for dirpath, dirnames, filenames in os.walk(dest):
        rel = Path(dirpath).relative_to(dest)
        dirnames[:] = [d for d in dirnames if not _skip(rel / d, light)]
        for fn in filenames:
            p = Path(dirpath) / fn
            if p not in seen and p.name != ".env.laboratorio":
                try:
                    p.unlink()
                    changed.append((rel / fn).as_posix())
                except OSError:
                    pass
    return dest, changed


_patched: dict[str, int] = {}     # archivos de la copia adaptados al laboratorio → fecha del original al adaptarlos
_watch_stop = threading.Event()
_watch_thread: threading.Thread | None = None


def _watch_loop(interval: float = 1.5) -> None:
    """Mientras el servidor del laboratorio está en marcha, cada cambio del proyecto real pasa a la copia al momento
    (si no, se probaría código viejo: el archivo ya corregido seguiría fallando en el laboratorio)."""
    while not _watch_stop.wait(interval):
        try:
            with _lock:
                root, cfg = _state.get("root"), _state.get("cfg")
                web = _procs.get("web")
                if not root or not cfg or not web or web.poll() is not None:
                    return
                copy, changed = sync_copy(Path(root), light=True)
                if ".env" in changed or any(c.endswith(("config.php", "database.php")) for c in changed):
                    _point_to_lab(copy, cfg, Path(root))
        except Exception:   # el vigilante nunca debe tumbar nada
            pass


def _start_watch() -> None:
    global _watch_thread
    if _watch_thread and _watch_thread.is_alive():
        return
    _watch_stop.clear()
    _watch_thread = threading.Thread(target=_watch_loop, name="lab-sync", daemon=True)
    _watch_thread.start()


def _mark_patched(f: Path, copy: Path, root: Path | None) -> None:
    src = (root / f.relative_to(copy)) if root else None
    try:
        _patched[str(f)] = int(src.stat().st_mtime) if src else 0
    except OSError:
        pass


def _point_to_lab(copy: Path, cfg: dict, root: Path | None = None) -> None:
    """En la COPIA, la conexión va al MySQL del laboratorio (127.0.0.1:47306)."""
    env = copy / ".env"
    if env.exists():
        text = env.read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"(?m)^(\s*DB_HOST\s*=).*$", r"\g<1>127.0.0.1", text)
        if re.search(r"(?m)^\s*DB_PORT\s*=", text):
            text = re.sub(r"(?m)^(\s*DB_PORT\s*=).*$", rf"\g<1>{DB_PORT}", text)
        else:
            text += f"\nDB_PORT={DB_PORT}\n"
        env.write_text(text, encoding="utf-8")
        _mark_patched(env, copy, root)   # no se vuelve a copiar mientras el .env original no cambie
        return
    for f in list(copy.glob("config*.php")) + list(copy.glob("*/config*.php")) + list(copy.glob("*/*/database.php")):
        text = f.read_text(encoding="utf-8", errors="replace")
        new = re.sub(r"(['\"](?:DB_)?HOST['\"]?\s*(?:,|=>)\s*['\"])(localhost|127\.0\.0\.1)(['\"])",
                     rf"\g<1>127.0.0.1\g<3>", text, flags=re.I)
        new = re.sub(r"(['\"](?:DB_)?PORT['\"]?\s*(?:,|=>)\s*['\"]?)3306", rf"\g<1>{DB_PORT}", new, flags=re.I)
        if str(DB_PORT) not in new:   # sin puerto en la configuración: mysqli/PDO usan el predeterminado de php.ini
            new = new.replace("<?php", f"<?php ini_set('mysqli.default_port', '{DB_PORT}'); "
                                        f"ini_set('pdo_mysql.default_port', '{DB_PORT}');", 1)
        if new != text:
            f.write_text(new, encoding="utf-8")
            _mark_patched(f, copy, root)


def docroot(base: Path) -> Path:
    for d in ("public", "public_html", "www", "htdocs"):
        if (base / d / "index.php").exists():
            return base / d
    return base


def prepare(path: str | Path, fresh: bool = False) -> dict:
    """Deja listo el laboratorio para el proyecto: MySQL privado + base importada + copia apuntando a él."""
    with _lock:
        root = _project_root(resolve(str(path)))
        cfg = db_settings(root)
        if not cfg:
            return {"error": "el proyecto no usa una base de datos MySQL (no encuentro DB_NAME en .env ni en la "
                             "configuración)"}
        if err := start_db():
            return {"error": err}
        db = prepare_db(root, cfg, fresh)
        if "error" in db:
            return db
        copy, _ = sync_copy(root)
        _point_to_lab(copy, cfg, root)
        _state.update({"root": str(root), "copy": str(copy), "cfg": cfg})
        return {"root": root, "copy": copy, "docroot": docroot(copy), **db}


def start_web(info: dict) -> str:
    """Servidor PHP fijo del laboratorio en 127.0.0.1:47380 sirviendo la copia."""
    from .terminal import _clean_env, find_php
    with _lock:
        old = _procs.get("web")
        if old and old.poll() is None and _state.get("web_root") == str(info["docroot"]):
            _start_watch()
            return ""
        if old and old.poll() is None:
            old.terminate()
            try:
                old.wait(timeout=5)
            except subprocess.TimeoutExpired:
                old.kill()
        if _port_open(WEB_PORT):
            return f"el puerto {WEB_PORT} lo usa otro programa"
        php = find_php()
        if not php:
            return "no encuentro php.exe"
        log = LAB_DIR / "php_errores.log"
        dr = Path(info["docroot"])

        argv = [php, "-d", "display_errors=1", "-d", "error_reporting=E_ALL", "-d", "log_errors=1", "-d",
                f"error_log={log}", "-S", f"127.0.0.1:{WEB_PORT}", "-t", str(dr)]
        _procs["web"] = subprocess.Popen(argv, cwd=str(dr), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW, env=_clean_env())
        _state["web_root"] = str(dr)
        for _ in range(40):
            if _port_open(WEB_PORT):
                _start_watch()
                return ""
            time.sleep(0.1)
        return "el servidor PHP del laboratorio no arrancó"


def stop() -> list[str]:
    """Detiene SOLO lo que arrancó este Ultron (por su proceso)."""
    stopped = []
    _watch_stop.set()
    with _lock:
        for key in ("web", "db"):
            p = _procs.pop(key, None)
            if p and p.poll() is None:
                if key == "db" and (b := _mysql_bin()):
                    _run([str(b / "mysqladmin.exe"), "-h", "127.0.0.1", "-P", str(DB_PORT), "-u", "root", "shutdown"],
                         timeout=20)
                    try:
                        p.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        pass
                if p.poll() is None:
                    p.terminate()
                stopped.append("servidor PHP" if key == "web" else "MySQL del laboratorio")
        _state.pop("web_root", None)
    return stopped


atexit.register(stop)


def to_original(obj, copy: Path, root: Path):
    """Cambia las rutas de la copia por las del proyecto real (para que se corrijan los archivos buenos)."""
    pairs = [(str(copy), str(root)), (copy.as_posix(), root.as_posix())]
    if isinstance(obj, str):
        for a, b in pairs:
            obj = obj.replace(a, b)
        return obj
    if isinstance(obj, list):
        return [to_original(x, copy, root) for x in obj]
    if isinstance(obj, dict):
        return {k: to_original(v, copy, root) for k, v in obj.items()}
    return obj


# ───────────────────────── herramienta ─────────────────────────
@tool("laboratorio",
      "Web PHP+MySQL aislada: copia el proyecto, importa sus .sql en un MySQL privado y la sirve en "
      "http://127.0.0.1:47380. sql: consulta su base.",
      {"accion": {"type": "string", "enum": ["iniciar", "sql", "reiniciar_bd", "parar"]},
       "path": {"type": "string"}, "consulta": {"type": "string"}},
      ["accion"], state="coding", describe=lambda a: f"Laboratorio: {a.get('accion', '')}")
def laboratorio(accion: str, path: str = "", consulta: str = ""):
    accion = (accion or "").strip().lower()
    if accion == "parar":
        done = stop()
        return {"ok": True, "nota": ("Detenido: " + ", ".join(done)) if done else "No había nada en marcha."}
    if accion == "sql":
        cfg = _state.get("cfg") or (db_settings(_project_root(resolve(path))) if path else None)
        if not cfg:
            return {"error": "Inicia antes el laboratorio con accion='iniciar' y la carpeta del proyecto."}
        if not consulta.strip():
            return {"error": "Falta la consulta SQL."}
        ok, out = sql(consulta, cfg["name"])
        return {"ok": ok, "resultado": out[-6000:]} if ok else {"error": out[-1500:]}
    if accion in ("iniciar", "reiniciar_bd"):
        if not path and not _state.get("root"):
            return {"error": "Falta path: la carpeta del proyecto."}
        info = prepare(path or _state["root"], fresh=accion == "reiniciar_bd")
        if "error" in info:
            return info
        if err := start_web(info):
            return {"error": err}
        out = {k: v for k, v in info.items() if k not in ("root", "copy", "docroot")}
        out.update({"url": f"http://127.0.0.1:{WEB_PORT}/", "mysql": f"127.0.0.1:{DB_PORT} (privado del laboratorio)",
                    "nota": "Es una COPIA: corrige siempre los archivos del proyecto real; la copia se actualiza sola "
                            "al volver a iniciar o al usar test_web/view_web."})
        return to_original(out, Path(info["copy"]), Path(info["root"]))
    return {"error": "accion debe ser iniciar, sql, reiniciar_bd o parar"}
