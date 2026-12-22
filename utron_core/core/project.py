"""Estructura del proyecto en curso: se guarda la que da el señor (árbol de carpetas en el prompt) o la que
diseña el modelo en ESTRUCTURA.md antes de programar, y se hace cumplir en cada orden.

* `capture(text)`   detecta un árbol (├── / └── / │) y lo guarda como plan del proyecto actual.
* `context_note()`  recordatorio para el modelo: árbol + qué archivos existen y cuáles faltan.
* `redirect(path)`  coloca un archivo del plan en su ruta aunque el modelo lo escriba en otro sitio.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .. import config

PLAN_FILE = config.DATA_DIR / "proyecto_actual.json"
PLAN_TTL = 14 * 24 * 3600          # un plan sin usar en 2 semanas se olvida

_TREE_LINE = re.compile(r"^(?P<prefix>(?:[│|]\s{1,4}|\s{2,4})*)(?:[├└]──|[|`+]--)\s*(?P<name>[^#\n]+?)\s*(?:#.*)?$")
_ROOT_LINE = re.compile(r"^\s*(?P<name>[\w.\-]+)[/\\]\s*(?:#.*)?$")


def parse_tree(text: str) -> dict | None:
    """Árbol de carpetas en texto → {root, files, dirs, tree}. None si no hay un árbol."""
    lines = [l.rstrip() for l in (text or "").replace("\t", "    ").splitlines()]
    start = next((i for i, l in enumerate(lines) if _TREE_LINE.match(l)), None)
    if start is None:
        return None
    root = ""
    if start > 0 and (m := _ROOT_LINE.match(lines[start - 1])):
        root = m.group("name")
    stack: list[tuple[int, str]] = []
    files: list[str] = []
    dirs: list[str] = []
    end = start
    for i in range(start, len(lines)):
        m = _TREE_LINE.match(lines[i])
        if not m:
            if lines[i].strip() and not re.match(r"^[\s│|]*$", lines[i]):
                break
            continue
        end = i
        depth = len(m.group("prefix").replace("│", " ").replace("|", " ")) // 4
        name = m.group("name").strip().strip("`*")
        while stack and stack[-1][0] >= depth:
            stack.pop()
        base = [s for _, s in stack]
        # «css/  (web.css, admin.css)»: carpeta con su lista de archivos entre paréntesis
        if (pm := re.match(r"^(?P<d>[^()]+?)[/\\]\s*\((?P<items>[^)]*)\)\s*$", name)):
            d = pm.group("d").strip()
            dirs.append("/".join(base + [d]))
            files += ["/".join(base + [d, f]) for f in _names(pm.group("items")) if "." in f]
            continue
        names = _names(name)          # «User.php, Role.php (roles), Client.php,»: varios archivos en una línea
        if len(names) > 1:
            for n in names:
                rel = "/".join(base + [n.rstrip("/\\")])
                (files if "." in n and not n.endswith(("/", "\\")) else dirs).append(rel)
            continue
        name = names[0] if names else ""
        is_dir = name.endswith(("/", "\\"))
        name = name.rstrip("/\\")
        if not name or name in (".", ".."):
            continue
        rel = "/".join(base + [name])
        if is_dir or ("." not in name and not name.startswith(".")):
            dirs.append(rel)
            stack.append((depth, name))
        else:
            files.append(rel)
    if len(files) < 2:
        return None
    tree = "\n".join(lines[start - 1 if root else start:end + 1])
    return {"root": root, "files": files, "dirs": dirs, "tree": tree}


def _names(text: str) -> list[str]:
    """Nombres de una línea del árbol: sin comentarios entre paréntesis y separados por comas."""
    text = re.sub(r"\s*\([^)]*\)", "", text)
    return [n.strip().strip("`*") for n in text.split(",") if n.strip().strip("`*")]


# ------------------------------------------------------------------ plan persistente
def load() -> dict | None:
    try:
        plan = json.loads(PLAN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if time.time() - plan.get("ts", 0) > PLAN_TTL:
        return None
    # un plan de un proyecto BORRADO no puede imponer su estructura al nuevo: si la carpeta ya no existe, o no queda
    # ninguno de sus archivos y el plan tiene más de una hora, se descarta
    d = Path(plan.get("dir") or "")
    old = time.time() - plan.get("ts", 0) > 3600           # un plan recién dado vale aunque la carpeta aún no exista
    if plan.get("dir") and old and (not d.exists() or not any((d / f).exists() for f in plan.get("files", []))):
        return None
    return plan


def save(plan: dict) -> None:
    plan["ts"] = time.time()
    PLAN_FILE.parent.mkdir(parents=True, exist_ok=True)
    PLAN_FILE.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")


def clear() -> None:
    PLAN_FILE.unlink(missing_ok=True)
    STYLE_FILE.unlink(missing_ok=True)


# ------------------------------------------------------------------ estilo pedido por el señor
STYLE_FILE = config.DATA_DIR / "estilo_actual.json"
_STYLE_WORD_RX = re.compile(r"\b(estilo|dise[ñn]o|colou?r(?:es)?|tema|oscuro|claro|dark|light|fuente|tipograf[ií]a|"
                            r"moderno|minimalista|elegante|profesional|responsive|responsiv[oa]|glass\w*|gradiente|"
                            r"degradado|sombras?|bordes?|redondead[oa]s?|iconos?|look|apariencia|interfaz|ui\b|ux\b|"
                            r"sidebar|barra lateral|tarjetas|cards?|bootstrap|tailwind|bulma|material|adminlte|"
                            r"font ?awesome|animaci[oó]n\w*|paleta|azul|rojo|verde|negro|blanco|gris|morado|naranja|#[0-9a-f]{3,6})\b", re.I)
# framework pedido → patrón que debe aparecer en las páginas
FRAMEWORKS = {
    "Bootstrap": (r"\bbootstrap\b", r"bootstrap(?:\.min)?\.css|bootstrap@|/bootstrap/"),
    "Tailwind CSS": (r"\btailwind", r"tailwind"),
    "Bulma": (r"\bbulma\b", r"bulma"),
    "Materialize/Material": (r"\bmateriali[sz]e\b|material design|\bmdb\b", r"materiali[sz]e|mdb|material"),
    "AdminLTE": (r"\badminlte\b", r"adminlte"),
    "Font Awesome": (r"font ?awesome", r"font-?awesome|fontawesome"),
    "Bootstrap Icons": (r"bootstrap icons|bi-\w", r"bootstrap-icons"),
    "Chart.js": (r"chart\.?js", r"chart(?:\.umd)?(?:\.min)?\.js|chart\.js"),
}


def extract_style(text: str) -> dict | None:
    """Frases del prompt que describen el estilo y frameworks de diseño pedidos."""
    if not text:
        return None
    parts = [p.strip(" -•*\t") for p in re.split(r"(?<=[.;!?])\s+|\n+", text) if p.strip()]
    lines = [p for p in parts if _STYLE_WORD_RX.search(p) and len(p) < 400 and not parse_tree(p)]
    fws = [name for name, (ask, _) in FRAMEWORKS.items() if re.search(ask, text, re.I)]
    if not lines and not fws:
        return None
    desc = " ".join(dict.fromkeys(lines))
    return {"desc": desc[:1200], "frameworks": fws}


def save_style(style: dict) -> None:
    STYLE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STYLE_FILE.write_text(json.dumps({**style, "ts": time.time()}, ensure_ascii=False), encoding="utf-8")


def load_style() -> dict | None:
    try:
        st = json.loads(STYLE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return st if time.time() - st.get("ts", 0) <= PLAN_TTL else None


def style_note(style: dict | None = None) -> str:
    style = style or load_style()
    if not style:
        return ""
    note = "[Estilo que pidió el señor: respétalo en TODAS las páginas y hojas de estilo, igual en todas"
    if style.get("frameworks"):
        note += f"; usa obligatoriamente {', '.join(style['frameworks'])} (enlázalo por CDN en el <head> de cada página o del header común) y sus clases/componentes, sin inventar otro diseño"
    if style.get("desc"):
        note += f". Lo que dijo: «{style['desc']}»"
    return note + ".]\n"


def style_problems(path: str | Path, style: dict | None = None) -> list[str]:
    """Una página con <head> que no carga el framework de diseño pedido."""
    style = style or load_style()
    p = Path(path)
    if not style or not style.get("frameworks") or p.suffix.lower() not in (".html", ".htm", ".php") or not p.exists():
        return []
    text = p.read_text(encoding="utf-8", errors="replace")
    if "<head" not in text.lower():
        return []
    missing = [n for n in style["frameworks"] if not re.search(FRAMEWORKS[n][1], text, re.I)]
    if not missing:
        return []
    return [f"{p.name}: el señor pidió {', '.join(missing)} y esta página no lo carga; enlázalo en el <head> y usa sus "
            "clases (mismo diseño que las demás páginas)"]


def _work_dir() -> Path:
    from .paths import default_work_dir
    return Path(default_work_dir())


def capture(text: str, base: str | None = None) -> dict | None:
    """Si el texto trae un árbol de proyecto, lo guarda como plan actual y lo devuelve."""
    tree = parse_tree(text)
    if not tree:
        return None
    root = tree["root"] or (Path(base).name if base else f"proyecto_{time.strftime('%Y%m%d_%H%M')}")
    project_dir = Path(base) if base else _work_dir() / root
    plan = {**tree, "root": root, "dir": str(project_dir)}
    old = load()
    if old and Path(old.get("dir", "")) == project_dir and base:
        # el modelo amplía la estructura del señor en ESTRUCTURA.md: se conserva todo lo que él definió
        plan["files"] = old["files"] + [f for f in tree["files"] if f not in old["files"]]
        plan["dirs"] = old["dirs"] + [d for d in tree["dirs"] if d not in old["dirs"]]
        plan["root"] = old["root"]
    save(plan)
    return plan


def project_dir(plan: dict) -> Path:
    return Path(plan.get("dir") or _work_dir() / plan["root"])


_BINARY = (".sqlite", ".sqlite3", ".db", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".zip", ".woff", ".woff2", ".ttf")


def status(plan: dict) -> tuple[list[str], list[str]]:
    """(existentes, faltantes) · los binarios (base de datos, imágenes) no se cuentan como pendientes de escribir."""
    d = project_dir(plan)
    have = [f for f in plan["files"] if (d / f).exists()]
    missing = [f for f in plan["files"] if not (d / f).exists() and not f.lower().endswith(_BINARY)]
    try:     # vistas que el código ya pide aunque la estructura solo nombrara su carpeta (admin/clients/index…)
        from ..tools.web_check import missing_views
        missing += [v for v in missing_views(d) if v not in missing]
    except Exception:
        pass
    return have, missing


def context_note(plan: dict | None = None) -> str:
    plan = plan or load()
    if not plan:
        return ""
    have, missing = status(plan)
    d = project_dir(plan)
    extra = []
    if d.exists():
        planned = set(plan["files"])
        for p in d.rglob("*"):
            rel = p.relative_to(d).as_posix()
            if (p.is_file() and rel not in planned and not rel.startswith(".") and p.name != "ESTRUCTURA.md"
                    and rel.split("/", 1)[0] not in ("vendor", "node_modules")):
                extra.append(rel)
    note = (f"[Estructura del proyecto «{plan['root']}» (carpeta {d}). Respétala: cada archivo en su ruta exacta. "
            f"Si hacen falta archivos que no están, amplíala primero en ESTRUCTURA.md (árbol completo, sin cambiar lo ya "
            f"definido) y luego créalos.\n{plan['tree']}\n"
            f"Ya existen: {', '.join(have) or 'ninguno'}. Faltan: {', '.join(missing) or 'ninguno'}.")
    if extra:
        note += f" Archivos fuera de la estructura: {', '.join(sorted(extra)[:15])}."
    return note + "]\n"


def _similar_name(a: str, b: str) -> bool:
    """«servicio-tecnica» / «servicio-tecnic» frente a «servicio-tecnico»: el mismo proyecto mal escrito."""
    import difflib
    a, b = a.lower(), b.lower()
    if a == b or min(len(a), len(b)) < 5:
        return False
    if (a.startswith(b) or b.startswith(a)) and abs(len(a) - len(b)) <= 3:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.88


def fix_root(path: str, plan: dict | None = None) -> str | None:
    """Ruta dentro de una carpeta hermana con el nombre del proyecto mal escrito → la misma ruta en el proyecto real."""
    plan = plan or load()
    if not plan or not path:
        return None
    from .paths import resolve
    target = Path(resolve(path))
    d = project_dir(plan)
    try:
        target.relative_to(d)
        return None
    except ValueError:
        pass
    for base in {d.parent, _work_dir()}:
        try:
            parts = target.relative_to(base).parts
        except ValueError:
            continue
        if len(parts) >= 1 and parts[0] != d.name and _similar_name(parts[0], d.name):
            return str(d.joinpath(*parts[1:]))
    return None


def redirect(path: str, plan: dict | None = None) -> str | None:
    """Si el modelo escribe un archivo del plan fuera de su sitio, devuelve la ruta correcta (o None)."""
    plan = plan or load()
    if not plan or not path:
        return None
    from .paths import resolve
    fixed = fix_root(path, plan)              # carpeta del proyecto mal escrita: primero, a la carpeta real
    target = Path(fixed or resolve(path))
    d = project_dir(plan)
    try:
        rel = target.relative_to(d).as_posix()
        if rel in plan["files"]:
            return str(target) if fixed else None     # ya está en su sitio
    except ValueError:
        rel = None
    if rel is not None and "/" in rel:
        parent = rel.rsplit("/", 1)[0]
        if parent in plan.get("dirs", []) or any(f.startswith(parent + "/") for f in plan["files"]):
            return str(target) if fixed else None   # carpeta concreta de la estructura: no se le cambia
    matches = [f for f in plan["files"] if Path(f).name.lower() == target.name.lower()]
    exact = [f for f in matches if Path(f).name == target.name]
    matches = exact or matches
    work = _work_dir()
    inside_projects = rel is not None or target.parent == work or target.parent.parent == work
    if len(matches) == 1 and inside_projects:
        new = d / matches[0]
        return str(new) if new != target or fixed else None
    return str(target) if fixed else None
