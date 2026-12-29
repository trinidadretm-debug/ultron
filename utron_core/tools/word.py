"""Redactar en Microsoft Word: el documento se escribe a la vista del señor y se guarda como .docx.

El texto llega en Markdown sencillo; aquí se convierte en bloques y un guion de PowerShell los pone en Word con sus
estilos (Título, Título 1, listas, tablas). Se usa siempre una ventana de Word propia, salvo que el documento ya esté
abierto: entonces se escribe en esa misma ventana.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from .coder_agent import backup_version, mark_own

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


@lru_cache(maxsize=8)
def installed(app: str = "Word") -> bool:
    if os.name != "nt":
        return False
    import winreg
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{app}.Application\CLSID"))
        return True
    except OSError:
        return False


_INLINE_RX = re.compile(r"\*\*(?P<b>\S(?:.*?\S)?)\*\*|(?<![\w*])\*(?P<i>[^\s*](?:[^*]*[^\s*])?)\*(?![\w*])|`(?P<c>[^`]+)`"
                        r"|\[(?P<t>[^\]]+)\]\((?P<u>https?://[^)\s]+)\)")


def _u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2        # Word cuenta las posiciones en UTF-16 (un emoji ocupa dos)


def inline(text: str) -> tuple[str, list]:
    """«Texto **así**» → («Texto así», [[inicio, largo, 'b']])."""
    out, runs, pos = "", [], 0
    for m in _INLINE_RX.finditer(text):
        out += text[pos:m.start()]
        if m["b"] is not None:
            piece, sub = inline(m["b"])
            runs += [[_u16(out) + a, n, k] for a, n, k in sub]
            kind = "b"
        elif m["i"] is not None:
            piece, kind = m["i"], "i"
        elif m["c"] is not None:
            piece, kind = m["c"], ""
        else:
            piece, kind = f"{m['t']} ({m['u']})" if m["t"] != m["u"] else m["u"], ""
        if kind:
            runs.append([_u16(out), _u16(piece), kind])
        out += piece
        pos = m.end()
    return out + text[pos:], runs


def _cells(line: str) -> list[str]:
    return [inline(c.strip().replace(r"\|", "|"))[0] for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def blocks(md: str, append: bool = False) -> list[dict]:
    """Markdown → bloques {k: tipo, t: texto, r: negritas y cursivas} o {k: 'table', rows: [[…]]}."""
    out: list[dict] = []
    lines = (md or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    first = next((ln for ln in lines if ln.strip()), "")
    titled = bool(re.match(r"#\s", first.strip()))
    para: list[str] = []

    def add(kind: str, text: str, **extra) -> None:
        t, r = inline(text)
        out.append({"k": kind, "t": t, "r": r, **extra})

    def flush() -> None:
        if para:
            add("p", " ".join(para))
            para.clear()

    i, prev_ol = 0, False
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        i += 1
        if s.startswith("|") and i < len(lines) and re.fullmatch(r"\|?[\s:|-]*-[\s:|-]*\|?", lines[i].strip()):
            flush()
            rows = [_cells(s)]
            i += 1
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            w = max(len(r) for r in rows)
            out.append({"k": "table", "rows": [r + [""] * (w - len(r)) for r in rows]})
            prev_ol = False
            continue
        if not s or re.fullmatch(r"([-*_])(\s*\1){2,}", s):
            flush()
            continue
        if m := re.match(r"(#{1,6})\s+(.*?)\s*#*$", s):
            flush()
            n = len(m[1])
            if titled and not append and not out:
                add("title", m[2])
            else:
                add(f"h{min(3, max(1, n - 1 if titled or append else n))}", m[2])
            prev_ol = False
        elif m := re.match(r"[-*•+]\s+(.*)", s):
            flush()
            add("ul", m[1])
        elif m := re.match(r"\d{1,3}[.)]\s+(.*)", s):
            flush()
            add("ol", m[1], new=not prev_ol)
            prev_ol = True
        elif m := re.match(r">\s?(.*)", s):
            flush()
            add("quote", m[1])
        else:
            para.append(s)
            prev_ol = False
            if raw.endswith("  "):
                flush()
    flush()
    return out


_PS = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
$j = Get-Content -LiteralPath $env:ULTRON_WORD_JOB -Raw -Encoding UTF8 | ConvertFrom-Json
$styles = @{ title = -63; h1 = -2; h2 = -3; h3 = -4; p = -1; ul = -49; ol = -50; quote = -181 }
$w = $null
if ($j.open) {
    $d = [Runtime.InteropServices.Marshal]::BindToMoniker($j.path)
    if ($d.ReadOnly) { throw 'SOLO_LECTURA' }
    if (-not $j.append -and -not $d.Saved) { throw 'CAMBIOS_SIN_GUARDAR' }
    if (-not $j.append) { [void]$d.Content.Delete() }
} else {
    $w = New-Object -ComObject Word.Application
    $w.DisplayAlerts = 0
    if ($j.append) { $d = $w.Documents.Open($j.path, $false, $false, $false) } else { $d = $w.Documents.Add() }
    if ($d.ReadOnly) { $d.Close(0); throw 'SOLO_LECTURA' }
    $w.Visible = $true
}
# Se escribe con rangos y no con el cursor: si el señor hace clic en el documento mientras tanto, no se mezcla nada.
$first = $d.Content.End -le 1
foreach ($b in $j.blocks) {
    if (-not $first) { $d.Content.InsertParagraphAfter() }
    $first = $false
    $s = $d.Content.End - 1
    $r = $d.Range($s, $s)
    $r.Style = -1
    if ($b.k -eq 'table') {
        $t = $d.Tables.Add($r, $b.rows.Count, $b.rows[0].Count)
        $t.Borders.Enable = 1
        $t.Range.ParagraphFormat.SpaceAfter = 0
        for ($y = 0; $y -lt $b.rows.Count; $y++) {
            for ($x = 0; $x -lt $b.rows[$y].Count; $x++) { $t.Cell($y + 1, $x + 1).Range.Text = [string]$b.rows[$y][$x] }
        }
        $t.Rows.Item(1).Range.Font.Bold = 1
        $t.Rows.Item(1).HeadingFormat = -1
    } else {
        $r.InsertAfter([string]$b.t)
        $r = $d.Range($s, $d.Content.End - 1)
        $r.Style = $styles[$b.k]
        if ($b.k -eq 'ol' -and $b.new) { $r.ListFormat.ApplyListTemplate($r.ListFormat.ListTemplate, $false, 1) }
        foreach ($f in $b.r) {
            $q = $d.Range($s + $f[0], $s + $f[0] + $f[1])
            if ($f[2] -eq 'b') { $q.Font.Bold = 1 } else { $q.Font.Italic = 1 }
        }
    }
    try { $d.ActiveWindow.ScrollIntoView($d.Range($d.Content.End - 1, $d.Content.End - 1), $true) } catch {}
    Start-Sleep -Milliseconds $j.pause
}
$pages = $d.ComputeStatistics(2)
if ($j.append -or $j.open) { $d.Save() } else { $d.SaveAs2($j.path, 16) }
$d.Saved = $true                    # recolocar páginas no es un cambio del señor: Word no debe preguntar al cerrar
if ($w) { $w.DisplayAlerts = -1 }
"PAGINAS=$pages"
"""

_ERRORS = {
    "SOLO_LECTURA": "El documento está protegido o en uso por otro programa y solo se puede leer. Díselo al señor.",
    "ABIERTO": "El señor tiene ese archivo abierto en Word: pídele que lo cierre para reemplazarlo, o propón otro nombre.",
    "CAMBIOS_SIN_GUARDAR": "El señor tiene ese documento abierto en Word con cambios sin guardar: no lo he tocado. "
                           "Pídele que lo guarde o propón otro nombre.",
}


def _is_open(p: Path) -> bool:
    """Word mantiene bloqueado el archivo mientras lo tiene abierto."""
    try:
        with open(p, "r+b"):
            return False
    except PermissionError:
        return bool(os.access(p, os.W_OK))
    except OSError:
        return False


def _run(job: dict, timeout: float, script: str = "") -> tuple[int, str, str]:
    d = tempfile.mkdtemp(prefix="ultron_word_")
    try:
        (Path(d) / "job.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        (Path(d) / "word.ps1").write_text(script or _PS, encoding="utf-8-sig")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(Path(d) / "word.ps1")],
                           env={**os.environ, "ULTRON_WORD_JOB": str(Path(d) / "job.json")}, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=timeout, creationflags=_NO_WINDOW)
        return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def create(p: Path, content: str, append: bool = False) -> dict:
    """Redacta el documento en Word y lo guarda."""
    items = blocks(content, append)
    if not items:
        return {"error": "El documento está vacío: escribe el texto completo en content."}
    p.parent.mkdir(parents=True, exist_ok=True)
    exists = p.exists()
    append = bool(append and exists)
    prev = backup_version(p) if exists else None
    before = p.stat().st_mtime_ns if exists else 0
    pause = min(60, 6000 // len(items))              # se ve cómo se escribe, sin alargarlo más de unos segundos
    limit = 90 + len(items) * 0.5
    try:
        code, out, err = _run({"path": str(p), "append": append, "open": exists and _is_open(p), "blocks": items, "pause": pause}, limit)
    except subprocess.TimeoutExpired:
        return {"error": f"Word no terminó en {int(limit)} s. Puede que tenga una ventana esperando respuesta: pídele al señor que mire Word."}
    if code or not p.exists() or p.stat().st_mtime_ns == before:
        why = next((v for k, v in _ERRORS.items() if k in err), None)
        return {"error": why or f"Word no pudo guardar el documento: {err.strip()[:400] or 'sin detalle'}"}
    if not exists:
        mark_own(p)
    m = re.search(r"PAGINAS=(\d+)", out)
    return {"guardado": str(p), "paginas": int(m[1]) if m else None, "abierto_en_word": True,
            **({"version_anterior": prev} if prev else {})}
