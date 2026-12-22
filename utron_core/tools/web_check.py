"""Verificaciones de proyecto que un archivo suelto no revela:

- cross_check: revisión ENTRE archivos (require/include a archivos que no existen, funciones, clases y métodos que se
  llaman pero no están definidos en ningún archivo ni en PHP, enlaces/fetch/src a archivos inexistentes).
- test_web: prueba REAL de una web PHP: arranca un servidor oculto, abre cada página y recoge los errores de PHP
  (Fatal error, Warning, excepciones, 500, redirecciones a páginas que no existen).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

from ..core.events import hub
from ..core.paths import resolve
from . import tool

IGNORED = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".idea", ".vs", "target",
           "vendor", "_pruebas"}
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_MAX_FILES = 400

# ---------------------------------------------------------------------------------------------------- utilidades

def _files(root: Path, exts: tuple[str, ...]) -> list[Path]:
    out = []
    for dirpath, dirnames, files in os.walk(root):      # sin entrar en vendor/, node_modules/… (mucho más rápido)
        dirnames[:] = [d for d in dirnames if d not in IGNORED]
        for name in files:
            if os.path.splitext(name)[1].lower() in exts:
                out.append(Path(dirpath) / name)
                if len(out) >= _MAX_FILES:
                    return out
    return out


def _rel(f: Path, root: Path) -> str:
    try:
        return f.relative_to(root).as_posix()
    except ValueError:
        return f.name


def _read(f: Path) -> str:
    try:
        return f.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _blank(s: str) -> str:
    """Mismo largo y mismos saltos de línea, sin contenido (las posiciones siguen sirviendo para dar la línea)."""
    return re.sub(r"[^\n]", " ", s)


_PHP_BLOCK_RX = re.compile(r"<\?(?:php\b|=)?(.*?)(?:\?>|\Z)", re.S | re.I)
_PHP_NOISE_RX = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|//[^\n]*?(?=\?>|\n|$)|#(?!\[)[^\n]*|/\*.*?\*/", re.S)


def php_code(text: str) -> str:
    """Solo el código PHP (sin HTML, cadenas ni comentarios), con las mismas posiciones que el original."""
    out = list(_blank(text))
    for m in _PHP_BLOCK_RX.finditer(text):
        a, b = m.span(1)
        seg = _PHP_NOISE_RX.sub(lambda x: x.group(0)[0] + _blank(x.group(0)[1:-1]) + x.group(0)[-1]
                                if x.group(0)[0] in "'\"" else _blank(x.group(0)), text[a:b])
        out[a:b] = seg
    return "".join(out)


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


# ---------------------------------------------------------------------------------------- lo que trae PHP de serie

_builtin_cache: dict | None = None


def php_builtins() -> dict | None:
    """Funciones, clases y métodos internos del PHP instalado (None si no hay PHP)."""
    global _builtin_cache
    if _builtin_cache is not None:
        return _builtin_cache or None
    from .terminal import find_php
    php = find_php()
    if not php:
        _builtin_cache = {}
        return None
    code = ("$m=[];foreach(get_declared_classes() as $c){foreach(get_class_methods($c) as $x){$m[strtolower($x)]=1;}}"
            "echo json_encode(['f'=>get_defined_functions()['internal'],"
            "'c'=>array_merge(get_declared_classes(),get_declared_interfaces()),'m'=>array_keys($m)]);")
    try:
        r = subprocess.run([php, "-r", code], capture_output=True, text=True, timeout=30, encoding="utf-8",
                           errors="replace", creationflags=_NO_WINDOW)
        data = json.loads(r.stdout)
        _builtin_cache = {"f": {x.lower() for x in data["f"]}, "c": {x.lower().rsplit("\\", 1)[-1] for x in data["c"]},
                          "m": set(data["m"])}
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        _builtin_cache = {}
    return _builtin_cache or None


# extensiones que a veces el PHP de consola no carga aunque el del servidor sí
_EXT_PREFIX_RX = re.compile(r"^(mysqli?_|mb_|curl_|image|gd_|openssl_|pg_|sqlite|intl|json_|xml|zip_|sodium_|bc|gmp_|"
                            r"iconv|exif_|finfo_|ldap_|imap_|ctype_|grapheme_|idn_|pdo|oci|sqlsrv_|mcrypt_|apcu?_|"
                            r"xdebug_|opcache_|simplexml_|dom|libxml_|hash|password_|random_|gettext|ftp_|socket_)", re.I)
_KEYWORDS = {"if", "elseif", "else", "while", "for", "foreach", "switch", "match", "array", "list", "isset", "empty",
             "unset", "echo", "print", "return", "include", "include_once", "require", "require_once", "die", "exit",
             "eval", "catch", "fn", "function", "use", "declare", "and", "or", "xor", "new", "clone", "throw", "yield",
             "global", "static", "self", "parent", "case", "default", "do", "try", "finally", "instanceof", "insteadof",
             "namespace", "class", "interface", "trait", "enum", "extends", "implements", "const", "var", "public",
             "private", "protected", "abstract", "final", "readonly", "goto", "break", "continue", "endif",
             "endwhile", "endfor", "endforeach", "endswitch", "int", "float", "string", "bool", "object", "mixed",
             "void", "null", "true", "false", "callable", "iterable", "never", "__halt_compiler"}

_FUNC_DEF_RX = re.compile(r"\bfunction\s+&?\s*([A-Za-z_]\w*)\s*\(", re.I)
_CLASS_DEF_RX = re.compile(r"(?<!::)(?<!->)\b(?:class|interface|trait|enum)\s+([A-Za-z_]\w*)", re.I)
_USE_RX = re.compile(r"^\s*use\s+([\w\\]+)(?:\s+as\s+(\w+))?\s*;", re.M | re.I)
_CALL_RX = re.compile(r"(?<![\w$\\])(\\?[A-Za-z_][\w\\]*)\s*\(")
_NEW_RX = re.compile(r"\bnew\s+\\?([A-Za-z_][\w\\]*)", re.I)
_STATIC_RX = re.compile(r"(?<![\w$\\>:])\\?([A-Za-z_][\w\\]*)\s*::\s*(?!class\b)")
_METHOD_RX = re.compile(r"(?:->|::)\s*([A-Za-z_]\w*)\s*\(")
_INCLUDE_RX = re.compile(r"\b(?:require|include)(?:_once)?\b\s*\(?\s*([^;]+?)\s*\)?\s*;", re.I)
_INC_EXPR_RX = re.compile(r"\(?\s*(?:(__DIR__|dirname\s*\(\s*__FILE__\s*\)|dirname\s*\(\s*__DIR__\s*(?:,\s*(\d+))?\s*\))"
                          r"\s*\.\s*)?(['\"])([^'\"$]+)\3\s*\)?", re.I)


def _php_checks(root: Path, php_files: list[Path]) -> list[tuple[Path, int, str]]:
    probs: list[tuple[Path, int, str]] = []
    codes = {f: php_code(_read(f)) for f in php_files}
    raws = {f: _read(f) for f in php_files}
    has_vendor = (root / "vendor").is_dir() or (root / "composer.json").exists()

    # --- require / include a archivos que no existen
    for f, raw in raws.items():
        code = codes[f]
        for m in _INCLUDE_RX.finditer(raw):
            if not code[m.start():m.start() + 7].strip():     # está en un comentario, cadena o HTML
                continue
            e = _INC_EXPR_RX.fullmatch(m.group(1).strip())
            if not e:
                continue                                       # ruta con variables o constantes: no se puede saber
            base, levels, _, rel = e.group(1), e.group(2), e.group(3), e.group(4).strip()
            if base:
                start = f.parent
                if "dirname" in base.lower() and "__dir__" in base.lower():
                    for _ in range(int(levels or 1)):
                        start = start.parent
                cands = [start / rel.lstrip("/\\")]
            elif re.match(r"^[A-Za-z]:[\\/]|^/", rel):
                cands = [Path(rel)]
            else:
                cands = [f.parent / rel, root / rel]
            if not any(c.exists() for c in cands):
                hint = " (falta ejecutar «composer install»)" if "vendor/autoload" in rel.replace("\\", "/") else ""
                probs.append((f, _line(raw, m.start()), f"incluye «{rel}», que no existe{hint}"))

    builtins = php_builtins()
    if not builtins:
        return probs
    defined_f, defined_c = set(), set()
    magic_call = False
    for code in codes.values():
        defined_f |= {n.lower() for n in _FUNC_DEF_RX.findall(code)}
        defined_c |= {n.lower() for n in _CLASS_DEF_RX.findall(code)}
        for full, alias in _USE_RX.findall(code):
            defined_c.add((alias or full.rsplit("\\", 1)[-1]).lower())
        magic_call = magic_call or bool(re.search(r"function\s+__call(?:static)?\s*\(", code, re.I))
    known_f = defined_f | builtins["f"] | _KEYWORDS
    known_c = defined_c | builtins["c"] | {"self", "static", "parent"}
    known_m = defined_f | builtins["m"]

    for f, code in codes.items():
        seen: set[str] = set()
        for m in _CALL_RX.finditer(code):
            name = m.group(1).rsplit("\\", 1)[-1]
            low = name.lower()
            before = code[max(0, m.start() - 12):m.start()].rstrip()
            if (low in known_f or low in seen or before.endswith(("->", "::", "function", "new", "fn", "&"))
                    or _EXT_PREFIX_RX.match(low) or low in known_c):
                continue
            seen.add(low)
            probs.append((f, _line(code, m.start()), f"llama a la función {name}() que no está definida en el proyecto "
                                                    "ni existe en PHP"))
        if not has_vendor:
            for rx in (_NEW_RX, _STATIC_RX):
                for m in rx.finditer(code):
                    name = m.group(1).rsplit("\\", 1)[-1]
                    if name.lower() in known_c or name.lower() in seen:
                        continue
                    seen.add(name.lower())
                    probs.append((f, _line(code, m.start()), f"usa la clase {name}, que no está definida en ningún "
                                                            "archivo del proyecto (¿falta el require?)"))
            if not magic_call:
                for m in _METHOD_RX.finditer(code):
                    name = m.group(1)
                    if name.lower() in known_m or ("m:" + name.lower()) in seen:
                        continue
                    seen.add("m:" + name.lower())
                    probs.append((f, _line(code, m.start()), f"llama al método {name}() que no existe en ninguna clase "
                                                            "del proyecto"))
    return probs


# ------------------------------------------------------------------------------------------- enlaces y recursos

_LINK_RXS = [
    re.compile(r"""\b(?:href|src|action)\s*=\s*["']([^"'#?{}<>$`\s][^"'#?{}<>$`]*?)(?:[?#][^"']*)?["']""", re.I),
    re.compile(r"""\bfetch\(\s*["'`]([^"'`$?#{}]+)""", re.I),
    re.compile(r"""\bheader\(\s*["']Location:\s*([^"'?#$\s]+)""", re.I),
    re.compile(r"""\b(?:window\.)?location(?:\.href)?\s*=\s*["']([^"'?#$]+)""", re.I),
    re.compile(r"""\burl\(\s*['"]?([^'")?#$]+)""", re.I),
]
_LINK_EXT = {".php", ".html", ".htm", ".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
             ".json", ".pdf", ".mjs"}


def _link_checks(root: Path, files: list[Path]) -> list[tuple[Path, int, str]]:
    probs = []
    page_dirs = {f.parent for f in files if f.suffix.lower() in (".php", ".html", ".htm")} | {root}
    for f in files:
        raw = _read(f)
        seen = set()
        for rx in _LINK_RXS:
            for m in rx.finditer(raw):
                target = m.group(1).strip()
                low = target.lower()
                if (not target or low.startswith(("http:", "https:", "//", "mailto:", "tel:", "javascript:", "data:",
                                                   "#", "about:", "blob:")) or "<?" in target or "${" in target
                        or Path(target.split("?")[0]).suffix.lower() not in _LINK_EXT or target in seen):
                    continue
                seen.add(target)
                clean = target.split("?")[0].split("#")[0]
                if clean.startswith("/"):
                    cands = [root / clean.lstrip("/")]
                else:
                    bases = [f.parent, *[p for p in f.parents if root in (p, *p.parents)], *page_dirs]
                    cands = [b / clean for b in bases]
                if not any(c.exists() for c in cands):
                    probs.append((f, _line(raw, m.start()), f"enlaza a «{clean}», que no existe"))
    return probs


# ------------------------------------------------------------------------------------------- vistas (MVC)

_VIEW_DIRS = ("app/Views", "app/views", "views", "resources/views", "templates", "src/Views", "Views")
_VIEW_CALL_RX = re.compile(r"""(?:\bview|->view|::view|\brender|->render|::render|\bdisplay|::make|->make|\btemplate)"""
                           r"""\(\s*['"]([A-Za-z0-9_\-./]+)['"]""")
_SKIP_DIRS = {"vendor", "node_modules", ".git", "storage", "cache"}


def _view_dir(root: Path) -> Path | None:
    for d in _VIEW_DIRS:
        if (root / d).is_dir():
            return root / d
    return None


def view_calls(root: Path, php_files: list[Path] | None = None) -> list[tuple[Path, int, str, Path]]:
    """Vistas que el código pide (view('admin/clients/index'), render('x.y')…) y no existen: (archivo, línea, nombre, ruta)."""
    vdir = _view_dir(root)
    if not vdir:
        return []
    out = []
    for f in php_files if php_files is not None else _files(root, (".php",)):
        if _SKIP_DIRS & {part.lower() for part in f.relative_to(root).parts}:
            continue
        raw = _read(f)
        for m in _VIEW_CALL_RX.finditer(raw):
            name = m.group(1).strip("/")
            if not name or name.startswith(("http", ".")) or "/" not in name and "." not in name and len(name) < 3:
                continue
            base = name[:-4] if name.endswith(".php") else (name.replace(".", "/") if "/" not in name else name)
            cands = [vdir / (base + ext) for ext in (".php", ".html", ".twig", ".blade.php", ".phtml")]
            if not any(c.exists() for c in cands):
                out.append((f, _line(raw, m.start()), name, cands[0]))
    return out


def missing_views(root: str | Path) -> list[str]:
    """Rutas (relativas al proyecto) de las vistas que se piden en el código y no existen."""
    root = Path(root)
    if not root.is_dir():
        return []
    seen, out = set(), []
    for _, _, _, target in view_calls(root):
        rel = target.relative_to(root).as_posix()
        if rel not in seen:
            seen.add(rel)
            out.append(rel)
    return out


def cross_check(path: str | Path, only: set[str] | None = None, limit: int = 40) -> list[str]:
    """Problemas ENTRE archivos de un proyecto. `only`: rutas de archivos de los que interesa informar."""
    root = Path(path)
    if root.is_file():
        root = root.parent
    if not root.is_dir():
        return []
    php_files = _files(root, (".php",))
    web_files = _files(root, (".php", ".html", ".htm", ".js", ".mjs", ".css"))
    probs = _php_checks(root, php_files) + _link_checks(root, web_files)
    probs += [(f, line, f"usa la vista «{name}», que no existe (crea {target.relative_to(root).as_posix()})")
              for f, line, name, target in view_calls(root, php_files)]
    if only is not None:
        keep = {str(Path(p).resolve()).lower() for p in only}
        probs = [p for p in probs if str(p[0].resolve()).lower() in keep]
    out, seen = [], set()
    for f, line, msg in sorted(probs, key=lambda p: (_rel(p[0], root), p[1])):
        key = (f, msg)
        if key in seen:
            continue
        seen.add(key)
        out.append(f"{_rel(f, root)} (línea {line}): {msg}")
    return out[:limit] + ([f"… y {len(out) - limit} más"] if len(out) > limit else [])


# ------------------------------------------------------------------------------------------ prueba real de la web

_DANGER_RX = re.compile(r"install|setup|instal|migra|seed|reset|delete|elimin|borrar|drop|truncat|backup|respald|"
                        r"restor|restaur|cron|logout|salir|cerrar|vaciar|purge|import", re.I)
_PARTIAL_DIRS = {"includes", "include", "inc", "partials", "partial", "layouts", "layout", "templates", "template",
                 "views", "components", "_pruebas"}
_PARTIAL_RX = re.compile(r"^(header|footer|sidebar|navbar|nav|menu|layout|head|topbar|aside)\b", re.I)
_ERR_RX = re.compile(r"(?:PHP\s+)?(Fatal error|Parse error|Warning|Notice|Deprecated|Recoverable fatal error)\s*:\s*"
                     r"(.+?)(?:\s+in\s+(\S+?\.php)(?:\s+on\s+line\s+|:)(\d+))?(?=\s*(?:Stack trace|thrown|$|\n))",
                     re.I | re.M)


def _pages(root: Path) -> list[str]:
    out = []
    for f in _files(root, (".php", ".html", ".htm")):
        rel = f.relative_to(root)
        if any(p.lower() in _PARTIAL_DIRS for p in rel.parts[:-1]) or _PARTIAL_RX.match(f.stem) or _DANGER_RX.search(f.stem):
            continue
        out.append(rel.as_posix())
    prio = ("index", "login", "dashboard", "inicio", "home")
    out.sort(key=lambda r: (r.count("/"), not any(Path(r).stem.lower().startswith(p) for p in prio), r))
    return out[:60]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _hint(msg: str) -> str:
    low = msg.lower()
    if "[2002]" in low or "connection refused" in low or "no connection could be made" in low or \
            "actively refused" in low:
        return ("MySQL/MariaDB no está en marcha: NO es un fallo del código; usa la herramienta laboratorio "
                "y vuelve a probar")
    if "unknown database" in low:
        return "la base de datos no existe: créala o importa el esquema .sql del proyecto"
    if "base table or view not found" in low or "doesn't exist" in low:
        return "falta una tabla: revisa el esquema .sql (créala o corrige el nombre en la consulta)"
    if "access denied for user" in low:
        return "usuario o contraseña de la base de datos incorrectos en la configuración"
    if "headers already sent" in low:
        return "hay salida (espacios, BOM o echo) antes de header()/session_start(): quítala"
    return ""


def _short_file(p: str, root: Path) -> str:
    try:
        return Path(p).resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return Path(p).name


def _parse_errors(text: str, root: Path) -> list[str]:
    out = []
    plain = re.sub(r"<[^>]+>", "", text)
    for m in _ERR_RX.finditer(plain):
        kind, msg, file, line = m.group(1), " ".join(m.group(2).split())[:260], m.group(3), m.group(4)
        where = f" ({_short_file(file, root)} línea {line})" if file else ""
        out.append(f"{kind}: {msg}{where}")
    if not out and re.search(r"Uncaught\s+[\w\\]+", plain):
        out.append(" ".join(re.search(r"Uncaught[^\n]{0,260}", plain).group(0).split()))
    return out


_MYSQLD_CANDIDATES = (
    (r"C:\xampp\mysql\bin\mysqld.exe", r"C:\xampp\mysql\bin\my.ini"),
    (r"C:\wamp64\bin\mysql", None),
    (r"C:\laragon\bin\mysql", None),
)


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) == 0


def _find_mysqld() -> tuple[str, str | None] | None:
    for exe, ini in _MYSQLD_CANDIDATES:
        p = Path(exe)
        if p.suffix.lower() == ".exe":
            if p.exists():
                return str(p), (ini if ini and Path(ini).exists() else None)
            continue
        if p.is_dir():          # wamp/laragon: bin\mysql\<versión>\bin\mysqld.exe (la más reciente)
            found = sorted(p.glob("*/bin/mysqld.exe"), reverse=True)
            if found:
                ini = found[0].parent.parent / "my.ini"
                return str(found[0]), (str(ini) if ini.exists() else None)
    return None


def start_local_db(port: int = 3306, wait: float = 25) -> str:
    """Arranca el MySQL/MariaDB local (XAMPP, WAMP o Laragon) si está apagado. Devuelve 'ya', 'arrancado' o el motivo."""
    if _port_open(port):
        return "ya"
    found = _find_mysqld()
    if not found:
        return "no encuentro mysqld.exe (XAMPP, WAMP o Laragon)"
    exe, ini = found
    argv = [exe] + ([f"--defaults-file={ini}"] if ini else []) + ["--standalone"]
    try:   # proceso independiente y oculto: sigue en marcha para el proyecto, como si se pulsara Start en XAMPP
        subprocess.Popen(argv, cwd=str(Path(exe).parent.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW | 0x00000008 | 0x00000200)
    except OSError as e:
        return f"no pude arrancar {exe}: {e}"
    end = time.time() + wait
    while time.time() < end:
        if _port_open(port):
            return "arrancado"
        time.sleep(0.5)
    return f"lancé {Path(exe).name} pero no responde en el puerto {port} (mire C:\\xampp\\mysql\\data\\*.err)"


def _db_port(root: Path) -> int:
    """Puerto de la base de datos local que usa el proyecto (por defecto 3306); 0 si apunta a un servidor remoto."""
    text = ""
    for rel in (".env", "app/Config/database.php", "config/database.php", "config.php", "includes/config.php"):
        f = root / rel
        if not f.exists():
            f = root.parent / rel
        if f.exists():
            try:
                text += f.read_text(encoding="utf-8", errors="replace")[:20000]
            except OSError:
                pass
    m = re.search(r"DB_HOST\s*=\s*['\"]?([\w.\-]+)", text)
    if m and m.group(1).lower() not in ("127.0.0.1", "localhost", "::1"):
        return 0
    m = re.search(r"DB_PORT\s*=\s*['\"]?(\d{2,5})", text) or re.search(r"['\"]port['\"]\s*=>\s*\D{0,40}?(\d{4,5})", text)
    return int(m.group(1)) if m else 3306


_DB_DOWN = "MySQL/MariaDB no está en marcha"


def run_web_test(root: Path, pages: list[str] | None = None, timeout: float = 20, _db_retry: bool = True) -> dict:
    from .terminal import _clean_env, find_php, free_port
    php = find_php()
    if not php:
        return {"error": "El proyecto es PHP pero no encuentro php.exe (instale PHP o XAMPP)."}
    port = free_port(8790)
    fd, log_path = tempfile.mkstemp(prefix="ultron_php_", suffix=".log")
    os.close(fd)
    cmd = [php, "-d", "display_errors=1", "-d", "error_reporting=E_ALL", "-d", "html_errors=0", "-d", "log_errors=1",
           "-d", f"error_log={log_path}", "-S", f"127.0.0.1:{port}", "-t", str(root)]
    proc = subprocess.Popen(cmd, cwd=str(root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=_NO_WINDOW, env=_clean_env())
    import socket
    try:
        for _ in range(60):
            with socket.socket() as s:
                s.settimeout(0.3)
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            if proc.poll() is not None:
                return {"error": "No se pudo arrancar el servidor PHP de prueba."}
            time.sleep(0.1)
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), _NoRedirect)
        pages = pages or _pages(root)
        errors: dict[str, list[str]] = {}
        redirects, ok = {}, []
        for page in pages:
            url = f"http://127.0.0.1:{port}/{page.lstrip('/')}"
            status, body, location = 0, "", ""
            try:
                with opener.open(url, timeout=timeout) as r:
                    status, body = r.status, r.read(400_000).decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                status, location = e.code, e.headers.get("Location", "") or ""
                try:
                    body = e.read(400_000).decode("utf-8", "replace")
                except Exception:
                    body = ""
            except Exception as e:
                errors.setdefault(f"no responde ({type(e).__name__}: {str(e)[:120]})", []).append(page)
                continue
            found = _parse_errors(body, root)
            for err in found:
                errors.setdefault(err, []).append(page)
            if 300 <= status < 400:
                target = location.split("?")[0].split("#")[0]
                target = re.sub(r"^https?://[^/]+", "", target)
                redirects[page] = location
                if target and not target.startswith(("http:", "https:")):
                    base = root if target.startswith("/") else (root / page).parent
                    if Path(target).suffix and not (base / target.lstrip("/")).exists():
                        errors.setdefault(f"redirige a «{target}», que no existe", []).append(page)
            elif status == 404:
                errors.setdefault("la página no existe (404)", []).append(page)
            elif status >= 500 and not found:
                errors.setdefault(f"error {status} sin mensaje visible", []).append(page)
            elif not found:
                ok.append(page)
        time.sleep(0.2)
        try:
            log_text = Path(log_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            log_text = ""
        known = " ".join(errors)
        for err in _parse_errors(log_text, root):
            if err.split(" (")[0][:80] not in known:
                errors.setdefault(err, []).append("(registro de PHP)")
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            pass
        try:
            os.unlink(log_path)
        except OSError:
            pass
    lines = []
    hints = []
    for err, where in errors.items():
        uniq = list(dict.fromkeys(where))
        lines.append(f"{err} — en {', '.join(uniq[:6])}{' …' if len(uniq) > 6 else ''}")
        if (h := _hint(err)) and h not in hints:
            hints.append(h)
    db_note = None
    if any(h.startswith(_DB_DOWN) for h in hints) and _db_retry and (port_db := _db_port(root)):
        how = start_local_db(port_db)
        if how in ("arrancado", "ya"):
            again = run_web_test(root, pages, timeout, _db_retry=False)
            again["base_de_datos"] = ("He arrancado MySQL/MariaDB (estaba apagado) y he repetido la prueba."
                                      if how == "arrancado" else "MySQL/MariaDB ya respondía; he repetido la prueba.")
            return again
        db_note = f"MySQL/MariaDB está apagado y no he podido arrancarlo: {how}"
        hints = [db_note if h.startswith(_DB_DOWN) else h for h in hints]
    return {"probadas": len(pages), "sin_errores": len(ok), "errores": lines[:40], "redirecciones": redirects,
            **({"consejo": hints} if hints else {})}


_NS_RX = re.compile(r"^\s*namespace\s+([\w\\]+)\s*;", re.M)
_CLS_RX = re.compile(r"^\s*(?:abstract\s+|final\s+|readonly\s+)*(?:class|trait|interface|enum)\s+(\w+)", re.M)


def class_load_errors(root: Path, limit: int = 12) -> list[str]:
    """Carga DE VERDAD cada clase del proyecto con su autoload (un proceso PHP por clase) y devuelve los errores fatales
    que php -l no ve: herencia incompatible («Type of X::$table must not be defined»), métodos abstractos sin
    implementar, interfaces o clases padre inexistentes..."""
    from concurrent.futures import ThreadPoolExecutor
    from .terminal import _clean_env, find_php
    auto = root / "vendor" / "autoload.php"
    php = find_php()
    if not auto.is_file() or not php:
        return []
    classes = []
    for f in _files(root, (".php",)):
        if any(part in _SKIP_DIRS for part in f.relative_to(root).parts):
            continue
        text = _read(f)
        ns, cls = _NS_RX.search(text), _CLS_RX.search(text)
        if ns and cls:
            classes.append((f, f"{ns.group(1)}\\{cls.group(1)}"))
    if not classes:
        return []

    def load(item):
        f, fq = item
        code = f"require {json.dumps(str(auto))}; class_exists({json.dumps(fq)}) || interface_exists({json.dumps(fq)}) || trait_exists({json.dumps(fq)});"
        try:
            r = subprocess.run([php, "-d", "display_errors=1", "-d", "html_errors=0", "-r", code], capture_output=True,
                               text=True, timeout=20, cwd=str(root), creationflags=_NO_WINDOW, env=_clean_env())
        except (subprocess.TimeoutExpired, OSError):
            return None
        out = (r.stdout + r.stderr).strip()
        m = re.search(r"(?:PHP\s+)?Fatal error:\s*(.+?)\s+in\s+(\S+\.php)\s+on line\s+(\d+)", out)
        if not m:
            return None
        return f"{_short_file(m.group(2), root)} (línea {m.group(3)}): {m.group(1)[:220]}"

    with ThreadPoolExecutor(max_workers=6) as pool:
        found = [x for x in pool.map(load, classes[:300]) if x]
    # el mismo fallo en muchas clases (p. ej. todas heredan mal de la misma base) se resume en una línea
    groups: dict[str, list[str]] = {}
    for x in found:
        key = re.sub(r"[\w\\]+::", "X::", re.sub(r"^\S+ \(línea \d+\): ", "", x))
        key = re.sub(r"Type of \S+", "Type of X", key)
        groups.setdefault(key, []).append(x)
    out = []
    for key, items in groups.items():
        out.append(items[0] if len(items) == 1 else f"{items[0]} — y el mismo error en {len(items) - 1} clases más")
    return out[:limit]


def _use_lab(root: Path) -> tuple[Path, dict] | None:
    """Si la web usa MySQL local, la prueba en el laboratorio aislado (copia + MySQL privado con sus .sql)."""
    try:
        from . import lab
        proj = lab._project_root(root)
        cfg = lab.db_settings(proj)
        if not cfg or cfg.get("remoto"):
            return None
        info = lab.prepare(proj)
        if "error" in info:
            log_lab = info["error"]
            return (root, {"error": log_lab})
        rel = root.resolve().relative_to(Path(info["root"]).resolve())
        return (Path(info["copy"]) / rel, info)
    except Exception as e:     # el laboratorio es una ayuda: si falla, se prueba como siempre
        return (root, {"error": f"laboratorio no disponible: {e}"})


def web_test_project(root: Path, pages: list[str] | None = None, timeout: float = 20) -> dict:
    """Prueba real de una web PHP como la usaría el navegador: desde su controlador frontal (public/index.php, si lo
    hay: abrir app/Models/X.php suelto da «Class not found» falsos) y, si usa MySQL local, en el laboratorio aislado.
    La usan test_web y la comprobación automática tras cada edición, para que ambas vean lo mismo."""
    web_root = web_docroot(root)
    lab_use = _use_lab(web_root)
    if lab_use and "error" not in lab_use[1]:
        from .lab import to_original
        info = lab_use[1]
        result = to_original(run_web_test(lab_use[0], pages, timeout, _db_retry=False), Path(info["copy"]),
                             Path(info["root"]))
        result["laboratorio"] = (f"Probado en el laboratorio aislado: copia del proyecto con la base "
                                 f"{info.get('base_de_datos')} en un MySQL privado (127.0.0.1:47306).")
        if info.get("errores_sql"):
            result.setdefault("errores", []).extend(f"al importar SQL — {x}" for x in info["errores_sql"])
        if info.get("nota"):
            result.setdefault("consejo", []).append(info["nota"])
        return result
    result = run_web_test(web_root, pages, timeout)
    if lab_use:
        result["laboratorio"] = lab_use[1]["error"]
    return result


@tool("test_web",
      "Prueba DE VERDAD una web PHP en un servidor oculto: errores reales de PHP (Fatal, Warning, 500, redirecciones "
      "rotas) con archivo y línea, y fallos entre archivos (require, funciones, clases o métodos inexistentes, enlaces). "
      "Úsala al terminar o corregir una web y corrige todo lo que informe.",
      {"path": {"type": "string", "description": "Carpeta raíz del proyecto web."},
       "pages": {"type": "string", "description": "Páginas concretas separadas por comas, p. ej. 'index.php, "
                                                  "productos.php?id=1' (opcional; por defecto todas las páginas)."}},
      ["path"], state="coding", describe=lambda a: f"Probando la web {Path(str(a.get('path', ''))).name or ''}".strip())
def test_web(path: str, pages: str = ""):
    root = resolve(path)
    if root.is_file():
        root = root.parent
    if not root.is_dir():
        return {"error": f"No existe la carpeta {root}"}
    cross = cross_check(root)
    has_php = bool(_files(root, (".php",)))
    if not has_php:
        result = {"nota": "Proyecto sin PHP: revisados los enlaces y archivos entre sí.", "entre_archivos": cross}
    else:
        wanted = [p.strip() for p in pages.split(",") if p.strip()] if pages else None
        result = web_test_project(root, wanted)
        if "error" in result:
            return result
        result["entre_archivos"] = cross
    loads = class_load_errors(root) if has_php else []
    if loads:
        result["carga_de_clases"] = loads
    n_err = len(result.get("errores", [])) + len(cross) + len(loads)
    summary = [f"Prueba de {root.name}: {result.get('probadas', 0)} páginas · {n_err} problemas"]
    summary += [f"✖ {x}" for x in result.get("errores", [])] + [f"✖ {x}" for x in cross] + [f"✖ {x}" for x in loads]
    summary += [f"ℹ {x}" for x in result.get("consejo", [])]
    try:
        from .coder_agent import _show
        _show(root / "prueba_web.txt", "\n".join(summary), "output")
    except Exception:
        pass
    hub.emit_threadsafe("action", text=summary[0])
    result["resumen"] = ("Todo correcto: ninguna página dio errores." if not n_err else
                         "Corrige cada problema (lee las líneas indicadas y usa edit_file/replace_lines) y vuelve a "
                         "llamar a test_web hasta que no quede ninguno.")
    return result


# ------------------------------------------------------------------------------------------- mapa del proyecto

_SIG_RX = re.compile(r"\bfunction\s+&?\s*([A-Za-z_]\w*)\s*\(([^)]{0,120})\)", re.I)
_JS_SIG_RX = re.compile(r"\b(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]{0,80})\)|"
                        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\s*)?\(([^)]{0,80})\)\s*=?>?")
_CLASS_BLOCK_RX = re.compile(r"\bclass\s+([A-Za-z_]\w*)[^{]*\{", re.I)
_GLOBAL_RX = re.compile(r"^\s*\$([A-Za-z_]\w*)\s*=\s*new\s+(PDO|mysqli)\b|^\s*\$([A-Za-z_]\w*)\s*=\s*(?:mysqli_connect|db|getDB|"
                        r"get_db|conectar|conexion)\w*\s*\(", re.I | re.M)
_DEFINE_RX = re.compile(r"\bdefine\s*\(\s*['\"](\w+)['\"]|\bconst\s+([A-Z_][A-Z0-9_]+)\s*=", re.I)
_SESSION_RX = re.compile(r"\$_SESSION\s*\[\s*['\"](\w+)['\"]\s*\]")
_TABLE_RX = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"]?(\w+)[`\"]?\s*\((.*?)\)\s*(?:ENGINE|DEFAULT|;)",
                       re.I | re.S)
_COL_RX = re.compile(r"^\s*[`\"]?(\w+)[`\"]?\s+(?!KEY\b|INDEX\b|CONSTRAINT\b)[A-Za-z]", re.I | re.M)


def project_map(path: str | Path, limit: int = 4000) -> str:
    """Resumen de lo que YA existe en el proyecto (funciones con sus parámetros, clases y métodos, conexión a la base de
    datos, constantes, claves de sesión y tablas con columnas) para que lo nuevo siga la misma lógica."""
    root = Path(path)
    if not root.is_dir():
        return ""
    php = _files(root, (".php",))
    js = _files(root, (".js", ".mjs"))
    sql = _files(root, (".sql",))
    if len(php) + len(js) < 2 and not sql:
        return ""
    included = {}
    for f in php:
        for m in _INC_EXPR_RX.finditer(_read(f)):
            included[Path(m.group(4)).name.lower()] = included.get(Path(m.group(4)).name.lower(), 0) + 1
    php.sort(key=lambda f: (-included.get(f.name.lower(), 0), len(f.relative_to(root).parts), f.name))
    lines, sessions, consts = [], set(), set()
    for f in php:
        raw = _read(f)
        code = php_code(raw)
        sessions |= set(_SESSION_RX.findall(raw))
        consts |= {a or b for a, b in _DEFINE_RX.findall(raw)}
        bits = []
        for m in _GLOBAL_RX.finditer(raw):
            bits.append(f"${m.group(1) or m.group(3)} (conexión {m.group(2) or 'BD'})")
        classes = list(_CLASS_BLOCK_RX.finditer(code))
        in_class = set()
        for i, c in enumerate(classes):
            end = classes[i + 1].start() if i + 1 < len(classes) else len(code)
            meths = [f"{n}({' '.join(a.split())})" for n, a in _SIG_RX.findall(code[c.end():end])]
            in_class |= {n for n, _ in _SIG_RX.findall(code[c.end():end])}
            bits.append(f"clase {c.group(1)}: " + ", ".join(meths[:14]))
        funcs = [f"{n}({' '.join(a.split())})" for n, a in _SIG_RX.findall(code) if n not in in_class]
        if funcs:
            bits.append("funciones " + ", ".join(funcs[:16]))
        if bits:
            lines.append(f"- {_rel(f, root)}: " + "; ".join(bits))
    for f in js:
        raw = _read(f)
        sigs = [f"{a or c}({' '.join((b or d).split())})" for a, b, c, d in _JS_SIG_RX.findall(raw)]
        if sigs:
            lines.append(f"- {_rel(f, root)}: funciones " + ", ".join(dict.fromkeys(sigs[:14])))
    tables = []
    for f in sql:
        for name, body in _TABLE_RX.findall(_read(f)):
            cols = [c for c in _COL_RX.findall(body) if c.upper() not in ("PRIMARY", "UNIQUE", "FOREIGN", "KEY", "INDEX")]
            tables.append(f"{name}({', '.join(cols[:20])})")
    head = []
    if tables:
        head.append("Tablas: " + "; ".join(tables))
    if consts:
        head.append("Constantes: " + ", ".join(sorted(consts)[:25]))
    if sessions:
        head.append("Claves de $_SESSION: " + ", ".join(sorted(sessions)[:20]))
    text = "\n".join(head + lines)
    if not text:
        return ""
    if len(text) > limit:
        text = text[:limit].rsplit("\n", 1)[0] + "\n- …"
    return text


# ------------------------------------------------------------------------------------------- revisión visual

_SHOT_PAGES = 3                      # páginas por llamada: cada una es una imagen que el modelo debe leer
_DESK = (1366, 1000)
_MOBILE = (390, 1000)
_SHOT_SCALE = 0.72
_HREF_RX = re.compile(r"""<a\b[^>]*\bhref\s*=\s*["']([^"'#]+)["']""", re.I)
_SKIP_LINK_RX = re.compile(r"logout|salir|cerrar-?sesion|signout|delete|eliminar|borrar|destroy|\.(?:pdf|zip|png|jpe?g|"
                           r"gif|svg|webp|ico|css|js|xlsx?|csv|docx?)(?:\?|$)", re.I)


def find_browser() -> str | None:
    """Edge o Chrome instalados (se usan sin ventana para fotografiar páginas)."""
    env = os.environ
    cands = [Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
             Path(env.get("ProgramFiles", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
             Path(env.get("ProgramFiles", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
             Path(env.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
             Path(env.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe"]
    return next((str(p) for p in cands if p.is_file()), None)


def web_docroot(root: Path) -> Path:
    """Carpeta que se sirve: public/ en proyectos MVC (index.php como front controller), si no la raíz."""
    for sub in ("public", "public_html", "www", "htdocs"):
        if (root / sub / "index.php").is_file() or (root / sub / "index.html").is_file():
            return root / sub
    return root


def nav_links(html: str, limit: int = _SHOT_PAGES) -> list[str]:
    """Enlaces internos de una página (menú, botones) para fotografiar también esas páginas; nunca salir/borrar."""
    out: list[str] = []
    for href in _HREF_RX.findall(html or ""):
        href = href.strip()
        if re.match(r"^(?:[a-z]+:|//)", href, re.I) and not re.match(r"^https?://(?:127\.0\.0\.1|localhost)[:/]", href, re.I):
            continue                                     # externo, mailto:, tel:, javascript:
        href = re.sub(r"^https?://[^/]+", "", href) or "/"
        if _SKIP_LINK_RX.search(href) or _DANGER_RX.search(href):
            continue
        if not href.startswith("/"):
            href = "/" + href
        if href not in out:
            out.append(href)
        if len(out) >= limit:
            break
    return out


def blank_ratio(img) -> float:
    """Proporción del color dominante: ~1.0 = página en blanco (o de un solo color)."""
    small = img.convert("RGB").resize((64, 64))
    colors = small.getcolors(64 * 64) or []
    return max((c for c, _ in colors), default=0) / (64 * 64)


def browser_profile() -> Path:
    """Perfil propio del navegador oculto, siempre el mismo: el navegador protege sus archivos y no siempre se pueden
    borrar al momento, así que se reutiliza en vez de crear uno nuevo en cada llamada."""
    from .. import config
    p = config.DATA_DIR / "navegador_vista"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _shoot(browser: str, url: str, size: tuple[int, int], out: Path, profile: Path) -> bool:
    cmd = [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
           "--no-default-browser-check", "--disable-extensions", "--mute-audio", f"--user-data-dir={profile}",
           f"--window-size={size[0]},{size[1]}", "--virtual-time-budget=5000", f"--screenshot={out}", url]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45, creationflags=_NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return out.is_file() and out.stat().st_size > 0


def _fetch(url: str) -> tuple[int, str]:
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    try:
        with opener.open(url, timeout=20) as r:
            return r.status, r.read(400_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(400_000).decode("utf-8", "replace")
        except Exception:
            return e.code, ""
    except Exception:
        return 0, ""


def compose_shots(pairs: list[tuple[Path, Path | None]], scale: float = _SHOT_SCALE):
    """Una sola imagen: cada página en una fila, escritorio a la izquierda y móvil a la derecha."""
    from PIL import Image
    rows = []
    for desk, mob in pairs:
        d = Image.open(desk).convert("RGB")
        d = d.resize((int(d.width * scale), int(d.height * scale)))
        m = None
        if mob is not None and mob.is_file():
            m = Image.open(mob).convert("RGB")
            m = m.resize((int(m.width * scale), int(m.height * scale)))
        w = d.width + (m.width + 14 if m else 0)
        row = Image.new("RGB", (w, max(d.height, m.height if m else 0)), (90, 90, 90))
        row.paste(d, (0, 0))
        if m:
            row.paste(m, (d.width + 14, 0))
        rows.append(row)
    W = max(r.width for r in rows)
    canvas = Image.new("RGB", (W, sum(r.height for r in rows) + 14 * (len(rows) - 1)), (90, 90, 90))
    y = 0
    for r in rows:
        canvas.paste(r, (0, y))
        y += r.height + 14
    return canvas


@tool("view_web",
      "MIRA cómo se ve una web: la fotografía en un navegador oculto en escritorio (1366 px) y móvil (390 px) y te pasa "
      "la imagen. Úsala tras test_web y tras cambiar estilos; corrige lo que se vea mal y vuelve a mirarla.",
      {"path": {"type": "string", "description": "Carpeta raíz del proyecto web (o un archivo .html)."},
       "pages": {"type": "string", "description": "Rutas separadas por comas, p. ej. '/, /login' (opcional: portada y "
                                                  "primeros enlaces del menú; máximo 3)."},
       "mobile": {"type": "boolean", "description": "Fotografiar también en móvil (por defecto sí)."}},
      ["path"], state="coding", describe=lambda a: f"Mirando el diseño de {Path(str(a.get('path', ''))).name or 'la web'}")
def view_web(path: str, pages: str = "", mobile: bool = True):
    import base64
    import io
    import shutil
    import socket
    target = resolve(path)
    root = target.parent if target.is_file() else target
    if not root.is_dir():
        return {"error": f"No existe la carpeta {root}"}
    browser = find_browser()
    if not browser:
        return {"error": "No encuentro Microsoft Edge ni Google Chrome para fotografiar la web."}
    wanted = [p.strip() for p in pages.split(",") if p.strip()] if pages else []
    if target.is_file() and not wanted:
        wanted = [target.name]
    has_php = bool(_files(root, (".php",)))
    work = Path(tempfile.mkdtemp(prefix="ultron_vista_"))
    proc = None
    lab_use = None
    try:
        if has_php:
            from .terminal import _clean_env, find_php, free_port
            php = find_php()
            if not php:
                return {"error": "El proyecto es PHP pero no encuentro php.exe (instale PHP o XAMPP)."}
            lab_use = _use_lab(root)
            docroot = web_docroot(lab_use[0] if lab_use and "error" not in lab_use[1] else root)
            port = free_port(8830)
            proc = subprocess.Popen([php, "-d", "display_errors=1", "-d", "html_errors=0", "-S", f"127.0.0.1:{port}",
                                     "-t", str(docroot)], cwd=str(docroot), stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW, env=_clean_env())
            for _ in range(60):
                with socket.socket() as s:
                    s.settimeout(0.3)
                    if s.connect_ex(("127.0.0.1", port)) == 0:
                        break
                if proc.poll() is not None:
                    return {"error": "No se pudo arrancar el servidor PHP para mirar la web."}
                time.sleep(0.1)
            base = f"http://127.0.0.1:{port}"
            if not wanted:
                status, html = _fetch(base + "/")
                wanted = ["/"] + [h for h in nav_links(html, _SHOT_PAGES + 2) if h not in ("/", "/index.php")]
            urls = [(p, base + "/" + p.lstrip("/")) for p in wanted[:_SHOT_PAGES]]
        else:
            if not wanted:
                first = next((n for n in ("index.html", "index.htm") if (root / n).is_file()), None)
                htmls = [first] if first else [f.relative_to(root).as_posix() for f in _files(root, (".html", ".htm"))[:1]]
                wanted = [h for h in htmls if h]
                if wanted:
                    wanted += [h.lstrip("/") for h in nav_links(_read(root / wanted[0]), _SHOT_PAGES + 2)
                               if (root / h.lstrip("/")).is_file() and h.lstrip("/") != wanted[0]]
            if not wanted:
                return {"error": "No hay páginas .html ni .php que mirar en esa carpeta."}
            urls = [(p, (root / p.lstrip("/")).as_uri()) for p in wanted[:_SHOT_PAGES]]
        pairs, info, notes = [], [], []
        profile = browser_profile()
        for i, (label, url) in enumerate(urls):
            status, html = _fetch(url) if url.startswith("http") else (200, "")
            desk, mob = work / f"p{i}_escritorio.png", work / f"p{i}_movil.png"
            if not _shoot(browser, url, _DESK, desk, profile):
                notes.append(f"{label}: el navegador no pudo fotografiarla")
                continue
            if mobile and not _shoot(browser, url, _MOBILE, mob, profile):
                mob = None
            from PIL import Image
            ratio = blank_ratio(Image.open(desk))
            entry = {"pagina": label, **({"http": status} if status else {})}
            if ratio >= 0.998:
                entry["aviso"] = "parece EN BLANCO (todo de un color): no se muestra nada"
            elif ratio > 0.985:
                entry["aviso"] = "casi vacía: apenas muestra contenido (¿falta el CSS, los datos o la vista?)"
            errs = _parse_errors(html, root) if html else []
            if errs:
                entry["errores_php"] = errs[:5]
            if status >= 400:
                entry["aviso"] = (entry.get("aviso", "") + f" · responde {status}").strip(" ·")
            info.append(entry)
            pairs.append((desk, mob if mobile else None))
        if not pairs:
            return {"error": "No se pudo fotografiar ninguna página.", "detalles": notes}
        img = compose_shots(pairs)
        if img.width > 1600:
            img = img.resize((1600, int(img.height * 1600 / img.width)))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=82)
        hub.emit_threadsafe("action", text=f"Diseño revisado: {len(pairs)} página(s) en escritorio y móvil")
        if lab_use and "error" not in lab_use[1]:
            from .lab import to_original
            info = to_original(info, Path(lab_use[1]["copy"]), Path(lab_use[1]["root"]))
        return {"paginas": info, **({"no_fotografiadas": notes} if notes else {}),
                "_image_b64": base64.b64encode(buf.getvalue()).decode(),
                "como_leer_la_imagen": ("Una fila por página, en el orden de 'paginas'; en cada fila, a la izquierda "
                                        "escritorio (1366 px) y a la derecha móvil (390 px)."),
                "revisa": ("Mira la imagen y busca: estilos que no cargan (texto negro sobre blanco con letra Times = "
                           "falta el CSS o el CDN), textos cortados o encima de otros, poco contraste, elementos "
                           "desalineados o fuera de la pantalla, imágenes rotas, menús o tablas que no caben en móvil, "
                           "columnas que no se apilan, huecos enormes, avisos o errores de PHP visibles. Corrige el "
                           "CSS/HTML concreto y vuelve a llamar a view_web; si todo se ve bien, dilo en una frase.")}
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
        for _ in range(20):                  # el navegador tarda un instante en soltar su perfil temporal
            shutil.rmtree(work, ignore_errors=True)
            if not work.exists():
                break
            time.sleep(0.25)
