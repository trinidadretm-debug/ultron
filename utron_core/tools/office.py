"""Crear documentos de Word, hojas de Excel y presentaciones de PowerPoint con los programas de Office, a la vista.

El modelo escribe en Markdown y la extensión del archivo decide el programa. Las instrucciones detalladas de cada formato
están en las habilidades incluidas (assets/habilidades): el modelo las lee solo cuando le hacen falta.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import subprocess
from pathlib import Path

from . import tool, word
from .coder_agent import _path, _short, backup_version, mark_own
from .word import inline
from ..core import google
from ..core.events import hub

APPS = {".docx": "Word", ".xlsx": "Excel", ".pptx": "PowerPoint"}
_ALIAS = {".doc": ".docx", ".xls": ".xlsx", ".csv": ".xlsx", ".ppt": ".pptx", ".txt": ".docx", ".md": ".docx"}
MAX_CELLS = 20000


def available() -> bool:
    return any(word.installed(a) for a in APPS.values())


# ---------------------------------------------------------------- Excel: texto → celdas

_FUNCS = {"SUMA": "SUM", "PROMEDIO": "AVERAGE", "SI": "IF", "CONTAR": "COUNT", "CONTARA": "COUNTA", "CONTAR.SI": "COUNTIF",
          "SUMAR.SI": "SUMIF", "SUMAR.SI.CONJUNTO": "SUMIFS", "CONTAR.SI.CONJUNTO": "COUNTIFS", "BUSCARV": "VLOOKUP", "BUSCARX": "XLOOKUP",
          "INDICE": "INDEX", "ÍNDICE": "INDEX", "COINCIDIR": "MATCH", "REDONDEAR": "ROUND", "HOY": "TODAY", "AHORA": "NOW", "FECHA": "DATE",
          "AÑO": "YEAR", "MES": "MONTH", "DIA": "DAY", "DÍA": "DAY", "Y": "AND", "O": "OR", "NO": "NOT", "SI.ERROR": "IFERROR",
          "MAX": "MAX", "MIN": "MIN", "PAGO": "PMT", "CONCATENAR": "CONCATENATE", "IZQUIERDA": "LEFT", "DERECHA": "RIGHT",
          "LARGO": "LEN", "MAYUSC": "UPPER", "MINUSC": "LOWER", "SUMAPRODUCTO": "SUMPRODUCT", "MEDIANA": "MEDIAN", "ENTERO": "INT"}
_CUR_RX = re.compile(r"(-?)(RD\$|US\$|MX\$|\$|€|£)\s?(-?)([\d,.]*\d)")
_NUM_RX = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|-?\d+,\d{1,2}|-?\d{1,3}(?:\.\d{3})+,\d+")


def formula(text: str) -> str:
    """Fórmula en el idioma interno de Excel (funciones en inglés y comas), aunque el modelo la escriba en español."""
    out = []
    for k, part in enumerate(re.split(r'("(?:[^"]|"")*"|\'[^\']+\')', text)):      # los textos y nombres de hoja no se tocan
        if k % 2 == 0:
            part = re.sub(r"([A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑ.]*)(?=\()", lambda m: _FUNCS.get(m[1].upper(), m[1]), part, flags=re.I)
            part = re.sub(r";(?![^{}]*\})", ",", part)
        out.append(part)
    return "".join(out)


def _number(s: str) -> float | None:
    if not _NUM_RX.fullmatch(s):
        return None
    if re.search(r",\d{1,2}$", s) and s.count(",") == 1:            # 4,5 y 1.234,56 (coma decimal)
        s = s.replace(".", "").replace(",", ".")
    return float(s.replace(",", ""))


def cell(text: str) -> dict:
    """«$1,200» → número con formato de moneda; «=A1*2» → fórmula; lo demás, texto tal cual."""
    t = text.strip()
    if m := re.fullmatch(r"([`*_]{1,3})(=?.+?)\1", t):              # `=B2*2` o **$50**: el formato no es parte del dato
        t = m[2].strip() if m[2][0] in "=$" or _number(m[2].strip()) is not None else t
    if t.startswith("=") and len(t) > 1:
        return {"k": "f", "v": formula(t)}
    if m := _CUR_RX.fullmatch(t):
        if (n := _number(m[4])) is not None:
            return {"k": "n", "v": -n if m[1] or m[3] else n, "f": f'"{m[2]}"#,##0.00'}
    if t.endswith("%") and (n := _number(t[:-1].strip())) is not None:
        return {"k": "n", "v": round(n / 100, 10), "f": "0%" if n == int(n) else "0.0#%"}
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})|(\d{1,2})/(\d{1,2})/(\d{4})", t):
        try:
            d = dt.date(int(m[1]), int(m[2]), int(m[3])) if m[1] else dt.date(int(m[6]), int(m[5]), int(m[4]))
            return {"k": "n", "v": (d - dt.date(1899, 12, 30)).days, "f": "dd/mm/yyyy"}
        except ValueError:
            pass
    digits = re.sub(r"\D", "", t)
    if not re.match(r"-?0\d", t) and len(digits) <= 15 and (n := _number(t)) is not None:      # 007 y tarjetas son texto
        big = "," in t or "." in t
        return {"k": "n", "v": n, "f": ("#,##0.00" if n != int(n) else "#,##0") if big else ""}
    return {"k": "s", "v": inline(t)[0]} if t else {"k": "", "v": ""}


_CHART_RX = re.compile(r"\[\s*gr[aá]fic[oa]\s+(?:de\s+)?(\w+)\s+([A-Z]{1,3}\d+:[A-Z]{1,3}\d+)\s*:?\s*(.*?)\s*\]", re.I)
_CHARTS = {"col": 51, "bar": 57, "lin": 4, "lín": 4, "pas": 5, "cir": 5, "tar": 5, "are": 1, "áre": 1}


def sheets(md: str) -> list[dict]:
    """Markdown → hojas. Cada título es una hoja; su primera tabla empieza siempre en A1."""
    out: list[dict] = []

    def new(name: str) -> dict:
        base = re.sub(r"[\[\]:*?/\\]", " ", re.sub(r"^hoja\s*:\s*", "", inline(name)[0], flags=re.I)).strip(" '")[:31] or f"Hoja{len(out) + 1}"
        n, k = base, 2
        while n.lower() in {s["name"].lower() for s in out}:
            n = f"{base[:28]} {k}"
            k += 1
        out.append({"name": n, "tables": [], "notes": [], "charts": []})
        return out[-1]

    lines = (md or "").replace("\r\n", "\n").split("\n")
    if "|" not in md:                                               # sin tablas: quizá vino como CSV
        rows = [r for r in csv.reader(io.StringIO(md.strip()), delimiter="\t" if "\t" in md else ";" if md.count(";") > md.count(",") else ",") if r]
        if len(rows) > 1 and len(rows[0]) > 1 and len({len(r) for r in rows}) == 1:
            s = new("Hoja1")
            s["tables"].append([[cell(c) for c in r] for r in rows])
            lines = []
    table: list | None = None
    for ln in lines:
        t = ln.strip()
        if m := re.match(r"#{1,6}\s+(.*)", t):
            if not out or out[-1]["tables"] or out[-1]["notes"] or out[-1]["charts"]:
                new(m[1])
            else:                                                   # título general seguido del nombre de la hoja
                name = m[1]
                out.pop()
                new(name)
            table = None
            continue
        if not t:
            table = None
            continue
        s = out[-1] if out else new("Hoja1")
        if m := _CHART_RX.fullmatch(t):
            s["charts"].append({"type": _CHARTS.get(m[1].lower()[:3], 51), "range": m[2].upper(), "title": inline(m[3])[0]})
            table = None
        elif t.startswith("|"):
            if re.fullmatch(r"\|?[\s:|-]*-[\s:|-]*\|?", t):
                continue
            if table is None:
                table = []
                s["tables"].append(table)
            table.append([cell(c.strip().replace(r"\|", "|")) for c in re.split(r"(?<!\\)\|", re.sub(r"^\||(?<!\\)\|$", "", t))])
        else:
            s["notes"].append(inline(re.sub(r"^[-*]\s+", "", t))[0])
            table = None
    return [s for s in out if s["tables"] or s["notes"]]


_REF_RX = re.compile(r"(?<![A-Za-z0-9_.!$'])([A-Z]{1,3})(\d{1,7})(?![A-Za-z0-9_(!.])")
_NAME_RX = re.compile(r"\[@\[?([^\[\]]+)\]?\]|\{([^{}]+)\}")


def col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _outside_text(f: str, change) -> str:
    """Aplica un cambio a la fórmula sin tocar los textos entre comillas ni los nombres de hoja."""
    return "".join(p if k % 2 else change(p) for k, p in enumerate(re.split(r'("(?:[^"]|"")*"|\'[^\']+\'![$A-Z0-9:]*)', f)))


def shift_rows(f: str, by: int) -> str:
    return _outside_text(f, lambda p: re.sub(r"(?<![A-Za-z0-9_.!])(\$?[A-Z]{1,3}\$?)(\d{1,7})(?![A-Za-z0-9_(!.])",
                                             lambda m: f"{m[1]}{max(1, int(m[2]) + by)}", p))


def lone_row(f: str) -> tuple[int, set[str]] | None:
    """(fila, columnas) si la fórmula solo mira celdas de una misma fila de su hoja; None si no."""
    refs: list[tuple[str, str]] = []
    if ":" in f or "!" in f:
        return None
    _outside_text(f, lambda p: refs.extend(_REF_RX.findall(p)) or p)
    return (int(refs[0][1]), {c for c, _ in refs}) if refs and len({r for _, r in refs}) == 1 else None


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s)).strip().casefold()


def _resolve(t: list[list[dict]], top: int, others: list[tuple[str, int, list]] = ()) -> tuple[int, list[str]]:
    """Fórmulas por nombre → direcciones; y si todas miran la fila equivocada, las corrige. (desfase, nombres que no existen)

    [@Columna] = esa columna en la misma fila; {Fila} o {Fila;Columna} = la fila que empieza por ese texto
    (si no está en esta tabla, en las demás del libro); ARRIBA = lo de encima."""
    heads = {_norm(c["v"]): i + 1 for i, c in reversed(list(enumerate(t[0])))}
    rows = {_norm(r[0]["v"]): top + y for y, r in reversed(list(enumerate(t))) if r}
    missing: list[str] = []
    is_total = lambda y: bool(re.match(r"(sub)?total|suma|saldo", _norm(t[y][0]["v"]))) if t[y] else False
    filled = lambda y, c: c < len(t[y]) and t[y][c]["k"] != ""
    for y, row in enumerate(t):
        for c, x in enumerate(row):
            if x["k"] != "f":
                continue

            def name(m):
                if m[1]:
                    if (i := heads.get(_norm(m[1]))) is None:
                        missing.append(f"[@{m[1]}]")
                        return m[0]
                    return f"{col_letter(i)}{top + y}"
                label, _, col = m[2].partition(";" if ";" in m[2] else ",")
                r, i = rows.get(_norm(label)), heads.get(_norm(col)) if col.strip() else c + 1
                if r is None:
                    for sheet, first, tab in others:
                        y2 = next((k for k, q in enumerate(tab) if q and _norm(q[0]["v"]) == _norm(label)), None)
                        if y2 is None:
                            continue
                        want = _norm(col) if col.strip() else _norm(t[0][c]["v"]) if c < len(t[0]) else ""
                        h = [_norm(q["v"]) for q in tab[0]]
                        i = h.index(want) if want in h else None if col.strip() else \
                            next((k for k, q in enumerate(tab[y2]) if k and q["k"] in ("f", "n")), None)
                        if i is not None:
                            quoted = sheet.replace("'", "''")
                            return f"'{quoted}'!{col_letter(i + 1)}{first + y2}"
                    i = None
                if r is None or i is None:
                    missing.append(m[0])
                    return m[0]
                return f"{col_letter(i)}{r}"

            def above(_):
                end = y - 1
                while end > 0 and (not filled(end, c) or is_total(end)):
                    end -= 1
                first = end
                while first > 1 and filled(first - 1, c) and not is_total(first - 1):
                    first -= 1
                return f"{col_letter(c + 1)}{top + max(first, 1)}:{col_letter(c + 1)}{top + max(end, 1)}"

            named = _outside_text(x["v"], lambda p: re.sub(r"\bARRIBA\b", above, _NAME_RX.sub(name, p), flags=re.I))
            x["named"], x["v"] = named != x["v"], named
    # el modelo cuenta mal las filas: si TODAS las fórmulas de fila miran la misma cantidad de filas más arriba, es un desfase
    seen = [(lone_row(x["v"]), top + y, col_letter(c + 1)) for y, r in enumerate(t[1:], 1) for c, x in enumerate(r)
            if x["k"] == "f" and not x["named"]]
    lone = [(s[0] - r, own in s[1]) for s, r, own in seen if s and s[1]]
    off = {d for d, _ in lone}
    by = -off.pop() if len(lone) >= 2 and len(off) == 1 and not any(o for _, o in lone) else 0
    if by:
        for r in t:
            for x in r:
                if x["k"] == "f" and not x["named"]:
                    x["v"] = shift_rows(x["v"], by)
    return by, missing


def _excel_job(items: list[dict]) -> tuple[list[dict], int]:
    """Coloca las tablas y da a cada fórmula el formato de su columna."""
    total, job, missing = 0, [], []
    where = []                                                     # dónde quedará cada tabla: (hoja, primera fila, tabla)
    for s in items:
        r = 1
        for t in s["tables"]:
            where.append((s["name"], r, t))
            r += len(t) + 1
    for s in items:
        cells, heads, r = [], [], 1
        for t in s["tables"]:
            w = max(len(x) for x in t)
            heads.append([r, w, len(t)])
            by, lost = _resolve(t, r, [x for x in where if x[2] is not t])
            missing += lost
            if by > 0:                                              # el gráfico del modelo tiene el mismo desfase
                for g in s["charts"]:
                    a, _, z = g["range"].partition(":")
                    g["range"] = f"{a}:{re.sub(r'[0-9]+$', lambda m: str(int(m[0]) + by), z)}" if a.endswith("1") and not a[-2].isdigit() \
                        else shift_rows(g["range"], by)
            for c in range(w):
                col = [row[c] for row in t[1:] if c < len(row)]
                fmt = next((x["f"] for x in col if x.get("f")), "")
                if not fmt and t[0][c:c + 1] and re.search(r"%|margen|porcentaje|tasa|variaci[oó]n|crecimiento", str(t[0][c]["v"]), re.I) \
                        and all(x["k"] != "n" for x in col):
                    fmt = "0.0%"
                years = col and all(x["k"] != "n" or 1900 <= x["v"] <= 2100 for x in col)
                if not fmt and not years and any(x["k"] == "n" and abs(x["v"]) >= 1000 for x in col):
                    fmt = "#,##0"
                if fmt.startswith("#") and any(x["k"] == "n" and x["v"] != int(x["v"]) for x in col):
                    fmt = "#,##0.00"
                for x in col:
                    if x["k"] in "nf" and x["k"] and not x.get("f") and fmt and not (x["k"] == "f" and fmt == "dd/mm/yyyy"):
                        x["f"] = fmt
            for y, row in enumerate(t):
                for c, x in enumerate(row):
                    if x["k"]:
                        cells.append([r + y, c + 1, x["k"], x["v"], x.get("f", "")])
            r += len(t) + 1
        for n in s["notes"]:
            cells.append([r, 1, "t", n, ""])
            r += 1
        total += len(cells)
        job.append({"name": s["name"], "cells": cells, "heads": heads, "charts": s["charts"]})
    if missing:
        raise ValueError("No existen estas columnas o filas en la tabla: " + ", ".join(dict.fromkeys(missing)) + ". Usa los textos exactos.")
    return job, total


# Con la cultura de Windows en español, Excel leería los formatos y fórmulas en español (y «yyyy» saldría tal cual).
_PS_HEAD = r"""
$ErrorActionPreference = 'Stop'
[Threading.Thread]::CurrentThread.CurrentCulture = [Globalization.CultureInfo]::GetCultureInfo('en-US')
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
$j = Get-Content -LiteralPath $env:ULTRON_WORD_JOB -Raw -Encoding UTF8 | ConvertFrom-Json
# formato con los códigos del idioma de este Excel (en español el año es «a») y gráficos con cada columna como serie
function Fix-Format($x, $f) {
    if ($f -match 'yyyy') { $f = $f.Replace('yyyy', [string]$x.International(19) * 4).Replace('mm', [string]$x.International(20) * 2).Replace('dd', [string]$x.International(21) * 2) }
    $f
}
function Add-UltronChart($ws, $g, $left, $up) {
    if ($null -eq $left) {
        $left = $ws.UsedRange.Left + $ws.UsedRange.Width + 24; $up = 8
        foreach ($o in $ws.ChartObjects()) { $up = [math]::Max($up, $o.Top + $o.Height + 16) }
    }
    $r = $ws.Range($g.range); $n = $r.Rows.Count
    $sh = $ws.Shapes.AddChart2(201, $g.type, $left, $up, 460, 270); $ch = $sh.Chart
    while ($ch.SeriesCollection().Count) { [void]$ch.SeriesCollection(1).Delete() }
    for ($c = 2; $c -le $r.Columns.Count; $c++) {
        $se = $ch.SeriesCollection().NewSeries()
        $se.Name = "='" + $ws.Name.Replace("'", "''") + "'!" + $r.Cells.Item(1, $c).Address()
        $se.XValues = $ws.Range($r.Cells.Item(2, 1), $r.Cells.Item($n, 1))
        $se.Values = $ws.Range($r.Cells.Item(2, $c), $r.Cells.Item($n, $c))
    }
    if ($g.title) { $ch.HasTitle = $true; $ch.ChartTitle.Text = $g.title }
    $ch.HasLegend = ($r.Columns.Count -gt 2 -or $g.type -eq 5)
    if ($g.type -eq 5) { $ch.SeriesCollection(1).HasDataLabels = $true; $ch.SeriesCollection(1).DataLabels().ShowPercentage = $true; $ch.SeriesCollection(1).DataLabels().ShowValue = $false
        $ch.SeriesCollection(1).DataLabels().Font.Color = 0xFFFFFF; $ch.SeriesCollection(1).DataLabels().Font.Bold = $true }
}
"""

_PS_EXCEL = _PS_HEAD + r"""
if ($j.open) {
    $b = [Runtime.InteropServices.Marshal]::BindToMoniker($j.path); $x = $b.Application
    if ($b.ReadOnly) { throw 'SOLO_LECTURA' }
    if (-not $j.append -and -not $b.Saved) { throw 'CAMBIOS_SIN_GUARDAR' }
    if (-not $j.append) { throw 'ABIERTO' }
} else {
    $x = New-Object -ComObject Excel.Application
    $x.DisplayAlerts = $false
    if ($j.append) { $b = $x.Workbooks.Open($j.path) } else { $b = $x.Workbooks.Add(-4167) }
    if ($b.ReadOnly) { $b.Close($false); $x.Quit(); throw 'SOLO_LECTURA' }
    if (-not $j.hidden) { $x.Visible = $true; $x.UserControl = $true }
}
$made = @()
foreach ($s in $j.sheets) {
    if ($made.Count -eq 0 -and -not $j.append) { $ws = $b.Worksheets.Item(1) }
    else { $ws = $b.Worksheets.Add([Type]::Missing, $b.Worksheets.Item($b.Worksheets.Count)) }
    $name = $s.name; $k = 2
    while ($true) { try { $ws.Name = $name; break } catch { if ($k -gt 9) { break }; $name = "$($s.name) $k"; $k++ } }
    $made += $ws
    "HOJA=$($ws.Name)"
}
# primero todas las hojas y luego las celdas: una fórmula puede mirar otra hoja que viene después
for ($i = 0; $i -lt $made.Count; $i++) {
    $ws = $made[$i]; $s = $j.sheets[$i]; $ws.Activate()
    if ($s.cells.Count -gt 1500) { $x.ScreenUpdating = $false }
    foreach ($c in $s.cells) {
        $q = $ws.Cells.Item($c[0], $c[1])
        if ($c[4]) { $q.NumberFormat = Fix-Format $x $c[4] }
        if ($c[2] -eq 'f') { try { $q.Formula2 = $c[3] } catch { $q.NumberFormat = '@'; $q.Value2 = $c[3]; "MAL=$($ws.Name)!$($q.Address($false, $false))|$($c[3])|no es una formula valida" } }
        elseif ($c[2] -eq 'n') { $q.Value2 = [double]$c[3] }
        else { if ($c[3] -match '^[\d+\-=@./:$%(]') { $q.NumberFormat = '@' }; $q.Value2 = [string]$c[3] }
    }
    foreach ($h in $s.heads) {
        $all = $ws.Range($ws.Cells.Item($h[0], 1), $ws.Cells.Item($h[0] + $h[2] - 1, $h[1]))
        $all.Borders.LineStyle = 1; $all.Borders.Color = 0xD9D9D9
        $top = $all.Rows.Item(1)
        $top.Font.Bold = $true; $top.Font.Color = 0xFFFFFF; $top.Interior.Color = 0x5B3A1F; $top.VerticalAlignment = -4108
        if ($h[2] -gt 2 -and [string]$all.Cells.Item($h[2], 1).Text -match '^\s*total') {
            $all.Rows.Item($h[2]).Font.Bold = $true; $all.Rows.Item($h[2]).Interior.Color = 0xF7EBDD
        }
    }
    $x.ScreenUpdating = $true
    if ($s.heads.Count) {
        [void]$ws.Range($ws.Cells.Item(1, 1), $ws.Cells.Item(($s.heads[-1][0] + $s.heads[-1][2] - 1), 60)).Columns.AutoFit()
        for ($c = 1; $c -le $ws.UsedRange.Columns.Count; $c++) {
            $col = $ws.Columns.Item($c)
            if ($col.ColumnWidth -gt 60) { $col.ColumnWidth = 60; $col.WrapText = $true } else { $col.ColumnWidth = $col.ColumnWidth + 2 }
        }
        if ($s.heads[0][2] -gt 12) { $x.ActiveWindow.SplitRow = 1; $x.ActiveWindow.FreezePanes = $true }
    }
    $left = $ws.UsedRange.Left + $ws.UsedRange.Width + 24; $up = 8
    foreach ($g in $s.charts) {
        try {
            Add-UltronChart $ws $g $left $up
            $up += 286; 'GRAFICO=1'
        } catch { "MAL=$($ws.Name)!$($g.range)|grafico|$($_.Exception.Message)" }
    }
    [void]$ws.Range('A1').Select()
    if ($s.charts.Count -or $ws.UsedRange.Columns.Count -gt 7) {          # que se imprima entera a lo ancho
        try { $ws.PageSetup.Orientation = 2; $ws.PageSetup.Zoom = $false; $ws.PageSetup.FitToPagesWide = 1; $ws.PageSetup.FitToPagesTall = $false } catch {}
    }
}
$made[0].Activate()
$x.Calculate()
foreach ($ws in $made) {
    foreach ($q in $ws.UsedRange.Cells) { if ($q.HasFormula) {
        $a = "$($ws.Name)!$($q.Address($false, $false))"
        if ($q.NumberFormat -in 'General', $x.International(26) -and $q.Value2 -is [double] -and $q.Value2 -ne [math]::Floor($q.Value2)) { $q.NumberFormat = '#,##0.00' }
        if ($q.Value2 -is [int]) { "MAL=$a|$($q.Formula)|da $($q.Text)" } else { "VALOR=$a|$($q.Text)" }
    } }
}
if ($j.append) { $b.Save() } else { $b.SaveAs($j.path, 51) }
$b.Saved = $true
if ($j.hidden) { $b.Close($false); $x.Quit() } else { $x.DisplayAlerts = $true }
"""

# ---------------------------------------------------------------- PowerPoint: texto → diapositivas

MAX_BULLETS, MAX_CHARS = 8, 620


def slides(md: str, append: bool = False) -> tuple[str, list[dict]]:
    """Markdown → (tema, diapositivas). Cada título empieza una; lo que no cabe pasa a otra con el mismo título."""
    theme, out, notes = "", [], False
    table: list | None = None

    def new(title: str) -> dict:
        out.append({"title": inline(title)[0], "body": [], "tables": [], "images": [], "notes": []})
        return out[-1]

    for ln in (md or "").replace("\r\n", "\n").split("\n"):
        t = ln.strip()
        if not out and (m := re.match(r"(?:diseño|diseno|tema)\s*:\s*(.+)", t, re.I)):
            theme = m[1].strip()
            continue
        if m := re.match(r"(#{1,2})\s+(.*)", t):
            new(re.sub(r"^diapositiva\s*\d*\s*[:.-]\s*", "", m[2], flags=re.I) or m[2])
            notes, table = False, None
            continue
        if not t or re.fullmatch(r"([-*_])(\s*\1){2,}", t):
            table = None
            continue
        s = out[-1] if out else new("")
        if m := re.match(r"\**notas?(?: del orador)?\s*:\**\s*(.*)", t, re.I):
            notes = True
            if m[1]:
                s["notes"].append(inline(m[1])[0])
        elif notes:
            s["notes"].append(inline(re.sub(r"^[-*]\s+", "", t))[0])
        elif m := re.fullmatch(r"!\[[^\]]*\]\((.+?)\)", t):
            s["images"].append(m[1].strip("<>\"' "))
        elif t.startswith("|"):
            if re.fullmatch(r"\|?[\s:|-]*-[\s:|-]*\|?", t):
                continue
            if table is None:
                table = []
                s["tables"].append(table)
            table.append(word._cells(t))
        else:
            table = None
            m = re.match(r"(?:[-*•+]|\d{1,2}[.)])\s+(.*)", t)
            level = min(3, 1 + (len(ln.expandtabs(4)) - len(ln.expandtabs(4).lstrip())) // 2) if m else 1
            text, runs = inline(m[1] if m else re.sub(r"^#+\s+", "", t))
            if t.startswith("#"):
                runs = [[0, word._u16(text), "b"]]
            s["body"].append({"t": text, "r": runs, "l": level, "b": bool(m)})
    done = []
    for i, s in enumerate(out):
        for t in s["tables"]:
            w = max(len(r) for r in t)
            t[:] = [r + [""] * (w - len(r)) for r in t]
        plain = not s["tables"] and not s["images"]
        s["cover"] = bool(i == 0 and not append and plain and len(s["body"]) <= 3 and not any(b["b"] for b in s["body"]))
        parts, cur, size = [], [], 0
        for b in s["body"]:
            if cur and (len(cur) >= MAX_BULLETS or size + len(b["t"]) > MAX_CHARS):
                parts.append(cur)
                cur, size = [], 0
            cur.append(b)
            size += len(b["t"])
        parts.append(cur)
        if (s["tables"] or len(s["images"]) > 1) and parts != [[]]:         # texto en una, tabla o fotos en otras
            parts.append([])
        rest_t, rest_i = list(s["tables"]), list(s["images"])
        for k, p in enumerate(parts):
            last = k == len(parts) - 1
            done.append({**s, "title": s["title"], "body": p, "notes": s["notes"] if k == 0 else [], "cover": s["cover"] and k == 0,
                         "table": rest_t.pop(0) if last and rest_t else None, "image": rest_i.pop(0) if last and rest_i else None})
        for t in rest_t:
            done.append({**s, "body": [], "notes": [], "cover": False, "table": t, "image": None})
        for im in rest_i:
            done.append({**s, "body": [], "notes": [], "cover": False, "table": None, "image": im})
    for s in done:
        s.pop("tables", None)
        s.pop("images", None)
        s["notes"] = "\r".join(s["notes"])
    return theme, done


# Funciones compartidas con la edición de presentaciones: poner una diapositiva y buscar un tema de Office.
PS_SLIDES = r"""
function Get-OpenPresentation($app, $path) {      # GetObject abriría una copia sin ventana: se busca entre las abiertas
    foreach ($q in $app.Presentations) { if ($q.FullName -eq $path) { return $q } }
}
function Get-ThemeFile($app, $name) {
    $dir = Join-Path (Split-Path $app.Path) 'Document Themes 16'
    if (-not (Test-Path $dir)) { $dir = Join-Path $app.Path '..\Document Themes 16' }
    $all = @(Get-ChildItem $dir -Filter *.thmx -ErrorAction SilentlyContinue)
    $hit = $all | Where-Object { $_.BaseName -eq $name } | Select-Object -First 1
    if (-not $hit) { $hit = $all | Where-Object { $_.BaseName -like "*$name*" } | Select-Object -First 1 }
    if ($hit) { $hit.FullName }
}
function Set-UltronDesign($p) {
    $p.Tags.Add('ULTRON', '1')
    $c = $p.SlideMaster.Theme.ThemeColorScheme
    $c.Colors(3).RGB = 0x5B3A1F; $c.Colors(5).RGB = 0x5B3A1F; $c.Colors(6).RGB = 0x1E7FE8      # texto 2, acento 1 y acento 2 (BGR)
    $t = $p.SlideMaster.Shapes.Title.TextFrame.TextRange.Font
    $t.Bold = -1; $t.Color.RGB = 0x5B3A1F; $t.Size = 36
    $b = $p.SlideMaster.Shapes.AddShape(1, 0, 0, 12, $p.PageSetup.SlideHeight)
    $b.Fill.ForeColor.RGB = 0x1E7FE8; $b.Line.Visible = 0; $b.Name = 'Barra'
}
function Add-UltronSlide($p, $s, $at) {
    $W = $p.PageSetup.SlideWidth; $H = $p.PageSetup.SlideHeight
    $kind = if ($s.cover) { 1 } elseif ($s.body.Count) { 2 } else { 11 }
    $sl = $p.Slides.Add($at, $kind)
    if ($sl.Shapes.HasTitle) { $sl.Shapes.Title.TextFrame.TextRange.Text = [string]$s.title }
    $box = $null
    foreach ($q in $sl.Shapes.Placeholders) { if ($q.PlaceholderFormat.Type -in 2, 4, 7) { $box = $q; break } }
    if ($s.body.Count -and $box) {
        $tr = $box.TextFrame.TextRange
        $tr.Text = (@($s.body | ForEach-Object { [string]$_.t }) -join "`r")
        for ($i = 0; $i -lt $s.body.Count; $i++) {
            $g = $tr.Paragraphs($i + 1); $b = $s.body[$i]
            if (-not $s.cover) { $g.IndentLevel = [int]$b.l }
            foreach ($f in $b.r) { $z = $g.Characters($f[0] + 1, $f[1]); if ($f[2] -eq 'b') { $z.Font.Bold = -1 } else { $z.Font.Italic = -1 } }
        }
        $chars = $tr.Text.Length
        if (-not $s.cover -and $chars -lt 330) {              # poco texto: letra que se lea desde el fondo de la sala
            foreach ($g in $tr.Paragraphs()) { $want = if ($g.IndentLevel -le 1) { 24 } else { 20 }; if ($g.Font.Size -lt $want) { $g.Font.Size = $want } }
        }
        $box.TextFrame2.AutoSize = 2
    } elseif ($box) { $box.Delete() }
    $top = if ($sl.Shapes.HasTitle) { $sl.Shapes.Title.Top + $sl.Shapes.Title.Height + 12 } else { 40 }
    $left = if ($sl.Shapes.HasTitle) { $sl.Shapes.Title.Left } else { 48 }
    $wide = if ($sl.Shapes.HasTitle) { $sl.Shapes.Title.Width } else { $W - 96 }
    if ($top -gt $H * 0.55) { $top = $H * 0.3 }
    if ($p.Tags.Item('ULTRON') -and $s.cover) {
        $sl.FollowMasterBackground = 0; $sl.Background.Fill.Solid(); $sl.Background.Fill.ForeColor.RGB = 0x5B3A1F
        foreach ($q in $sl.Shapes.Placeholders) { $q.TextFrame.TextRange.Font.Color.RGB = 0xFFFFFF }
    }
    if ($s.table) {
        $n = $s.table.Count; $m = $s.table[0].Count
        $size = if ($n -gt 12) { 11 } elseif ($n -gt 8 -or $m -gt 5) { 14 } else { 18 }
        $t = $sl.Shapes.AddTable($n, $m, $left, $top, $wide, ($size * 2) * $n)
        for ($y = 0; $y -lt $n; $y++) { for ($c = 0; $c -lt $m; $c++) {
            $z = $t.Table.Cell($y + 1, $c + 1).Shape.TextFrame.TextRange; $z.Text = [string]$s.table[$y][$c]; $z.Font.Size = $size
        } }
    }
    if ($s.image) {
        if (Test-Path -LiteralPath $s.image) {
            $x0 = $left; $w0 = $wide
            if ($s.body.Count -and $box) { $box.Width = $wide * 0.52; $x0 = $left + $wide * 0.56; $w0 = $wide * 0.44 }
            $h0 = $H - $top - 30
            $i = $sl.Shapes.AddPicture($s.image, 0, -1, $x0, $top)
            $i.LockAspectRatio = -1
            $k = [math]::Min($w0 / $i.Width, $h0 / $i.Height); $i.Width = $i.Width * $k
            $i.Left = $x0 + ($w0 - $i.Width) / 2; $i.Top = if ($s.body.Count) { $top + 8 } else { $top + ($h0 - $i.Height) / 2 }
        } else { "FALTA=$($s.image)" }
    }
    if ($s.notes) { $sl.NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text = [string]$s.notes }
    $sl
}
"""

_PS_PPT = _PS_HEAD + PS_SLIDES + r"""
$a = New-Object -ComObject PowerPoint.Application
$p = Get-OpenPresentation $a $j.path
if ($p) {
    if ($p.ReadOnly) { throw 'SOLO_LECTURA' }
    if (-not $j.append -and -not $p.Saved) { throw 'CAMBIOS_SIN_GUARDAR' }
    if (-not $j.append) { throw 'ABIERTO' }
} else {
    if ($j.open) { throw 'SOLO_LECTURA' }
    $alone = $a.Presentations.Count -eq 0
    if (-not $j.hidden) { $a.Visible = -1 }
    if ($j.append) { $p = $a.Presentations.Open($j.path) } else { $p = $a.Presentations.Add($(if ($j.hidden) { 0 } else { -1 })) }
    if ($p.ReadOnly) { $p.Close(); throw 'SOLO_LECTURA' }
    if (-not $j.append) {
        $p.PageSetup.SlideSize = 15; $p.PageSetup.SlideWidth = 960; $p.PageSetup.SlideHeight = 540
        $f = if ($j.asked) { Get-ThemeFile $a $j.theme }
        if (-not $f) { Set-UltronDesign $p }
        if ($f) { $p.ApplyTemplate($f) } elseif ($j.asked) { "SINTEMA=$($j.theme)" }
    }
}
foreach ($s in $j.slides) {
    Add-UltronSlide $p $s ($p.Slides.Count + 1) | Where-Object { $_ -is [string] }
    try { $p.Windows.Item(1).View.GotoSlide($p.Slides.Count) } catch {}
    Start-Sleep -Milliseconds 120
}
if ($j.append) { $p.Save() } else { $p.SaveAs($j.path, 24) }
try { $p.Windows.Item(1).View.GotoSlide(1) } catch {}
$p.Saved = -1
"DIAPOSITIVAS=$($p.Slides.Count)"
if ($j.hidden) { $p.Close(); if ($alone -and $a.Presentations.Count -eq 0) { $a.Quit() } }
"""


# ---------------------------------------------------------------- herramienta

def target(path: str) -> Path:
    p = _path(path)
    ext = p.suffix.lower()
    return p if ext in APPS else p.with_suffix(_ALIAS[ext]) if ext in _ALIAS else p.with_name(p.name + ".docx")


def _guard(a: dict) -> str | None:
    if google.is_ref(a.get("path")):                               # en Google siempre se crea uno nuevo
        return None
    p = target(a.get("path", ""))
    if a.get("append") or not p.exists():
        return None
    return f"Reemplazar {p.name} de la carpeta {p.parent.name}: ya existe y se perderá su contenido actual (queda una copia)"


@tool("office_create",
      "Crea un documento (.docx), hoja de cálculo (.xlsx) o presentación (.pptx) en Office, a la vista; no uses Python ni "
      "write_file. content en Markdown. Lee antes skill_use word, excel o powerpoint. append=true añade al final. En Google: "
      "path «google:Nombre.docx» (skill_use google).",
      {"path": {"type": "string"}, "content": {"type": "string"}, "append": {"type": "boolean"}},
      ["path", "content"], state="coding", guard=_guard, visible=available,
      describe=lambda a: f"{'Añadiendo a' if a.get('append') else 'Creando en ' + APPS.get(target(str(a.get('path') or 'x')).suffix.lower(), 'Office')} "
                         f"{_short(a.get('path'))}")
def office_create(path: str, content: str, append: bool = False):
    if google.is_ref(path):
        from . import google_docs
        return google_docs.create(path, content, append)
    p = target(path)
    app = APPS[p.suffix.lower()]
    if not word.installed(app):
        return {"error": f"Microsoft {app} no está instalado en este equipo."}
    from ..core.paths import writable_check
    if (aviso := writable_check(p)):
        hub.emit_threadsafe("action", text=f"⚠ {aviso['error']} Pido otra carpeta al señor.")
        return aviso
    if app == "Word":
        return word.create(p, content, append)
    return _make(p, app, content, append)


def _make(p: Path, app: str, content: str, append: bool, hidden: bool = False) -> dict:
    """Crea la hoja o la presentación. hidden=True: sin enseñarla ni dejarla abierta (para subirla a Google)."""
    extra: dict = {}
    if app == "Excel":
        try:
            job, n = _excel_job(sheets(content))
        except ValueError as e:
            return {"error": str(e)}
        if not n:
            return {"error": "No hay datos: escribe en content una tabla Markdown (| Columna | … |) por hoja. Lee skill_use excel."}
        if n > MAX_CELLS:
            return {"error": f"Son {n} celdas, demasiadas para escribirlas así: hazlo por partes con append=true."}
        body, script, limit = {"sheets": job}, _PS_EXCEL, 90 + n * 0.05
    else:
        theme, items = slides(content, append)
        if not items:
            return {"error": "No hay diapositivas: empieza cada una con «# Título» y sus puntos con «- ». Lee skill_use powerpoint."}
        for s in items:
            if s["image"]:
                s["image"] = str(_path(s["image"]))
        body, script, limit = {"slides": items, "theme": theme or DEFAULT_THEME, "asked": bool(theme)}, _PS_PPT, 90 + len(items) * 3
    p.parent.mkdir(parents=True, exist_ok=True)
    exists = p.exists()
    append = bool(append and exists)
    prev = backup_version(p) if exists else None
    before = p.stat().st_mtime_ns if exists else 0
    try:
        code, out, err = word._run({"path": str(p), "append": append, "open": exists and word._is_open(p), "hidden": hidden, **body}, limit, script)
    except subprocess.TimeoutExpired:
        return {"error": f"{app} no terminó en {int(limit)} s. Puede que tenga una ventana esperando respuesta: pídele al señor que la mire."}
    if code or not p.exists() or p.stat().st_mtime_ns == before:
        why = next((v for k, v in word._ERRORS.items() if k in err), None)
        return {"error": (why or f"{app} no pudo guardar el archivo: {err.strip()[:400] or 'sin detalle'}").replace("Word", app)}
    if not exists and not hidden:
        mark_own(p)
    got = lambda k: re.findall(rf"^{k}=(.*?)\r?$", out, re.M)
    if app == "Excel":
        extra["hojas"] = got("HOJA")
        if v := got("VALOR"):
            extra["resultados"] = v[:25]                            # lo que calculó Excel: el modelo no tiene que inventarlo
        if bad := got("MAL"):
            extra["errores"] = bad[:15]
            extra["siguiente"] = "Hay fórmulas o gráficos mal: corrígelos ya con office_edit (action=modificar), indicando celda y fórmula correcta."
    else:
        extra["diapositivas"] = int((got("DIAPOSITIVAS") or ["0"])[0])
        if f := got("FALTA"):
            extra["imagenes_que_no_existen"] = f
        if got("SINTEMA"):
            extra["aviso"] = f"No existe el diseño «{theme}» en este Office: se usó el normal."
    return {"guardado": str(p), "abierto_en": app, **extra, **({"version_anterior": prev} if prev else {})}


DEFAULT_THEME = "Ultron"                                             # el diseño propio (Set-UltronDesign)
