"""Crear, leer y editar Documentos, Hojas y Presentaciones de Google en su propio sitio.

Al crear, se sube el documento y Google lo convierte. Al editar se usan las API de cada programa: solo se cambian los textos y
celdas necesarios, así que el enlace, los permisos, los comentarios y el historial de versiones se conservan.
"""
from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
import webbrowser
from pathlib import Path

from ..core import google as g
from ..core.events import hub
from .word_edit import _VERB, Par, _modify, _rewrite_all, instructions

DOCS = "https://docs.googleapis.com/v1/documents"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
SLIDES = "https://slides.googleapis.com/v1/presentations"
_LETTER = re.compile(r"[^\W\d_]")
STYLE = ("bold", "italic", "underline", "strikethrough", "smallCaps", "baselineOffset", "foregroundColor", "backgroundColor", "fontSize",
         "weightedFontFamily", "link")


def _u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


# ---------------------------------------------------------------- párrafos de Documentos y Presentaciones
class Bit:
    """Un trozo de texto con su sitio en el archivo de Google."""

    def __init__(self, text: str, start: int, style: dict):
        self.text, self.start, self.style = text, start, style


class GPar(Par):
    """Un párrafo de Google con la misma forma que los de Word: en vez de tocar XML, apunta los cambios que hay que pedir."""

    def __init__(self, file, seg: dict, start: int, end: int, parts: list[tuple[int, str | None, dict]], heading=False, named="", clear_only=False):
        self.file, self.seg, self.start, self.end = file, seg, start, end          # end incluye el salto de línea final
        self.heading, self.named, self.clear_only = heading, named, clear_only
        self.p, self.slide, self.table = self, 0, None
        self.items = []
        for at, text, style in parts:
            if text is None:
                if not (self.items and "el" in self.items[-1]):
                    self.items.append({"el": at})
                continue
            for k, piece in enumerate(re.split("(\v)", text)):      # salto de línea dentro del párrafo: es un elemento fijo
                if piece == "\v":
                    self.items.append({"el": at})
                elif piece:
                    f = repr(sorted((x, style[x]) for x in STYLE if style.get(x)))
                    last = self.items[-1] if self.items else None
                    if last and "ts" in last and (last["f"] == f or not piece.strip()):
                        last["ts"].append(Bit(piece, at, style))
                    else:
                        self.items.append({"ts": [Bit(piece, at, style)], "f": f})
                at += _u16(piece)
        self._finish()

    def _put(self, it: dict, text: str) -> None:
        for k, t in enumerate(it["ts"]):
            self.file.replace(self.seg, t.start, t.text, text if k == 0 else "")

    def _reorder(self, out, dry: bool) -> bool:
        if any("ts" not in i for i in self.items):
            return False
        styles = {i["n"]: i["ts"][0].style for i in self.items}
        if 0 not in styles:
            return False
        if dry:
            return True
        bits = [t for i in self.items for t in i["ts"]]
        old, new = "".join(t.text for t in bits), "".join(t or "" for _, t in out)
        reqs = self.file.swap(self.seg, bits[0].start, old, new)
        at = bits[0].start
        for n, t in out:
            if t:
                reqs.append(self.file.restyle(self.seg, at, at + _u16(t), styles[n]))
                at += _u16(t)
        self.file.edit(self.seg, bits[0].start, 1, reqs)
        return True

    def is_heading(self) -> bool:
        return self.heading

    def delete(self) -> None:
        if self.clear_only or any("el" in i for i in self.items):
            for it in self.items:
                if "ts" in it:
                    self._put(it, "")
        else:
            self.file.edit(self.seg, self.start, 1, [self.file.cut(self.seg, self.start, self.end)])

    def table_anchor(self):
        return self.table

    def _plain(self, text: str) -> str:
        return re.sub(r"</?\d+>|\[\[\d+\]\]|\*\*", "", text)

    def insert_after(self, anchor, text: str):
        text = self._plain(text)
        if not isinstance(anchor, GPar):                           # tras una tabla: al principio de lo que la sigue
            self.file.edit(self.seg, anchor, 0, [self.file.put(self.seg, anchor, text + "\n")])
            return anchor
        at = anchor.end - 1
        reqs = [self.file.put(anchor.seg, at, "\n" + text)]
        if anchor is not self:                                     # bajo un título: con el aspecto del texto normal
            base = next((i["ts"][0].style for i in self.items if "ts" in i and not i["n"]), {})
            reqs += self.file.look(anchor.seg, at + 1, at + 1 + _u16(text), self.named, base)
        self.file.edit(anchor.seg, at, 0, reqs)
        return anchor

    def insert_first(self, _made, text: str):
        self.file.edit(self.seg, self.start, 0, [self.file.put(self.seg, self.start, self._plain(text) + "\n")])
        return self


class GFile:
    """Lista de cambios. Se piden del final al principio: así cada posición sigue siendo válida cuando le toca."""

    toc = False
    url = ""

    def __init__(self):
        self.pars: list[GPar] = []
        self.edits: list[tuple[dict, int, int, int, list[dict]]] = []

    def edit(self, seg: dict, at: int, prio: int, reqs: list[dict]) -> None:
        if reqs:
            self.edits.append((seg, at, prio, len(self.edits), reqs))

    def requests(self) -> list[dict]:
        return [r for *_, reqs in sorted(self.edits, key=lambda e: (-e[1], -e[2], -e[3])) for r in reqs]

    def swap(self, seg: dict, start: int, old: str, new: str) -> list[dict]:
        """Cambia solo lo distinto. El texto nuevo entra detrás de una letra del viejo para heredar su formato."""
        a = 0
        while a < min(len(old), len(new)) and old[a] == new[a]:
            a += 1
        z = 0
        while z < min(len(old), len(new)) - a and old[-1 - z] == new[-1 - z]:
            z += 1
        gone, mid = old[a:len(old) - z], new[a:len(new) - z]
        at = start + _u16(old[:a])
        if not mid:
            return [self.cut(seg, at, at + _u16(gone))] if gone else []
        if a or not gone:
            if not a:                                              # solo añade al principio: se rehace la primera letra
                gone, mid = old[:1], mid + old[:1]
            else:
                return [self.put(seg, at, mid)] + ([self.cut(seg, at + _u16(mid), at + _u16(mid) + _u16(gone))] if gone else [])
        one = _u16(gone[0])
        rest = _u16(gone) - one
        return [self.put(seg, at + one, mid)] + ([self.cut(seg, at + one + _u16(mid), at + one + _u16(mid) + rest)] if rest else []) \
            + [self.cut(seg, at, at + one)]

    def replace(self, seg: dict, start: int, old: str, new: str) -> None:
        self.edit(seg, start, 1, self.swap(seg, start, old, new))

    def look(self, seg, a, z, named, style) -> list[dict]:
        return [self.restyle(seg, a, z, style)]


class GDoc(GFile):
    """Documento de Google: cuerpo, tablas, encabezados, pies y notas de todas sus pestañas."""

    def __init__(self, data: dict):
        super().__init__()
        self.id, self.rev = data["documentId"], data.get("revisionId")
        tabs = list(data.get("tabs") or [])
        while tabs:
            t = tabs.pop(0)
            tabs = list(t.get("childTabs") or []) + tabs
            tab, d = t["tabProperties"]["tabId"], t.get("documentTab") or {}
            self._content(d.get("body", {}).get("content", []), {"tabId": tab}, "", None)
            for key, name in (("headers", "encabezado"), ("footers", "pie de página"), ("footnotes", "nota al pie")):
                for sid, part in (d.get(key) or {}).items():
                    self._content(part.get("content", []), {"tabId": tab, "segmentId": sid}, name, None)

    def _content(self, content: list[dict], seg: dict, where: str, table: int | None) -> None:
        for k, el in enumerate(content):
            if "table" in el:
                for row in el["table"].get("tableRows", []):
                    for cell in row.get("tableCells", []):
                        self._content(cell.get("content", []), seg, where or "tabla", table or el["endIndex"])
            elif "tableOfContents" in el:
                self.toc = True
            elif "paragraph" in el:
                par, parts = el["paragraph"], []
                for e in par.get("elements", []):
                    run = e.get("textRun")
                    hard = run is None or run.get("suggestedInsertionIds") or run.get("suggestedDeletionIds")
                    text = None if hard else run.get("content", "").rstrip("\n")
                    if text != "" and not (hard and run and run.get("content") == "\n"):
                        parts.append((e.get("startIndex", 0), text, (run or {}).get("textStyle") or {}))
                named = (par.get("paragraphStyle") or {}).get("namedStyleType", "")
                last = k + 1 == len(content) or "paragraph" not in content[k + 1]
                q = GPar(self, seg, el.get("startIndex", 0), el["endIndex"], parts, named.startswith(("HEADING", "TITLE")), named, last)
                q.where, q.table = where, table
                if q.plain.strip():
                    self.pars.append(q)

    def put(self, seg, at, text):
        return {"insertText": {"location": {**seg, "index": at}, "text": text}}

    def cut(self, seg, a, z):
        return {"deleteContentRange": {"range": {**seg, "startIndex": a, "endIndex": z}}}

    def restyle(self, seg, a, z, style):
        return {"updateTextStyle": {"range": {**seg, "startIndex": a, "endIndex": z}, "fields": ",".join(STYLE),
                                    "textStyle": {k: style[k] for k in STYLE if k in style}}}

    def look(self, seg, a, z, named, style):
        return [{"updateParagraphStyle": {"range": {**seg, "startIndex": a, "endIndex": z}, "fields": "namedStyleType",
                                          "paragraphStyle": {"namedStyleType": named or "NORMAL_TEXT"}}}, self.restyle(seg, a, z, style)]

    def save(self, ops: list[dict]) -> list[str]:
        g.call("POST", f"{DOCS}/{self.id}:batchUpdate", json={"requests": self.requests(), **({"writeControl": {"requiredRevisionId": self.rev}} if self.rev else {})})
        return []


class GDeck(GFile):
    """Presentación de Google, en el orden en que se ve."""

    def __init__(self, data: dict):
        super().__init__()
        self.id, self.rev = data["presentationId"], data.get("revisionId")
        self.slides = [s["objectId"] for s in data.get("slides", [])]
        self.count, self.layouts = len(self.slides), data.get("layouts", [])
        for n, s in enumerate(data.get("slides", []), 1):
            self._elements(s.get("pageElements", []), n, "")
            notes = (s.get("slideProperties") or {}).get("notesPage") or {}
            nid = (notes.get("notesProperties") or {}).get("speakerNotesObjectId")
            self._elements([e for e in notes.get("pageElements", []) if e.get("objectId") == nid], n, "notas")

    def _elements(self, els: list[dict], n: int, where: str) -> None:
        for e in els:
            if "elementGroup" in e:
                self._elements(e["elementGroup"].get("children", []), n, where)
            elif "table" in e:
                for y, row in enumerate(e["table"].get("tableRows", [])):
                    for x, cell in enumerate(row.get("tableCells", [])):
                        at = cell.get("location") or {}
                        loc = {"rowIndex": at.get("rowIndex", y), "columnIndex": at.get("columnIndex", x)}
                        self._text(cell.get("text"), {"objectId": e["objectId"], "cellLocation": loc}, n, "tabla", False)
            elif "shape" in e:
                kind = (e["shape"].get("placeholder") or {}).get("type", "")
                self._text(e["shape"].get("text"), {"objectId": e["objectId"]}, n, where, kind in ("TITLE", "CENTERED_TITLE"))

    def _text(self, text: dict | None, seg: dict, n: int, where: str, heading: bool) -> None:
        groups: list[tuple[int, int, list]] = []
        for e in (text or {}).get("textElements", []):
            a, z = e.get("startIndex", 0), e.get("endIndex", 0)
            if "paragraphMarker" in e:
                groups.append((a, z, []))
            elif groups:
                run = e.get("textRun")
                t = run.get("content", "").rstrip("\n") if run else None
                if t != "":
                    groups[-1][2].append((a, t, (run or {}).get("style") or {}))
        for k, (a, z, parts) in enumerate(groups):
            q = GPar(self, seg, a, z, parts, heading, "", k + 1 == len(groups))
            q.slide, q.where = n, where
            if q.plain.strip():
                self.pars.append(q)

    def put(self, seg, at, text):
        return {"insertText": {**seg, "insertionIndex": at, "text": text}}

    def cut(self, seg, a, z):
        return {"deleteText": {**seg, "textRange": {"type": "FIXED_RANGE", "startIndex": a, "endIndex": z}}}

    def restyle(self, seg, a, z, style):
        return {"updateTextStyle": {**seg, "textRange": {"type": "FIXED_RANGE", "startIndex": a, "endIndex": z}, "fields": ",".join(STYLE),
                                    "style": {k: style[k] for k in STYLE if k in style}}}

    def _layout(self, body: bool) -> tuple[str, list[tuple[str, dict]]] | None:
        """El diseño de esta presentación que tenga título (y cuadro de texto), con sus huecos."""
        best = None
        for lay in self.layouts:
            ph = {}
            for e in lay.get("pageElements", []):
                p = (e.get("shape") or {}).get("placeholder") or {}
                if p.get("type") in ("TITLE", "CENTERED_TITLE", "BODY"):
                    ph.setdefault("BODY" if p["type"] == "BODY" else "TITLE", []).append({"type": p["type"], "index": p.get("index", 0)})
            if "TITLE" not in ph or (body and "BODY" not in ph):
                continue
            name = (lay.get("layoutProperties") or {}).get("name", "")
            score = (name == ("TITLE_AND_BODY" if body else "TITLE_ONLY"), -len(ph.get("BODY", [])))
            if best is None or score > best[0]:
                best = (score, lay["objectId"], [(k, v[0]) for k, v in ph.items() if k == "TITLE" or body])
        return best[1:] if best else None

    def slide_requests(self, ops: list[dict]) -> tuple[list[dict], dict[str, str], list[str]]:
        """(peticiones, notas de las nuevas, lo que no se puede)."""
        order, reqs, notes, bad, after = list(self.slides), [], {}, [], {}
        mark = f"ultron_{id(self) & 0xffffff:x}"
        for o in ops:
            if o["op"] == "theme":
                bad.append(f"{o['src']} (en Google el diseño se cambia en Diapositiva → Cambiar tema)")
                continue
            if not 0 <= o["n"] <= self.count or (o["n"] == 0 and o["op"] != "new"):
                bad.append(f"no existe la diapositiva {o['n']}")
                continue
            sid = self.slides[o["n"] - 1] if o["n"] else None
            if o["op"] == "delete":
                if sid in order and len(order) > 1:
                    order.remove(sid)
                    reqs.append({"deleteObject": {"objectId": sid}})
            elif o["op"] == "move":
                if not 0 <= o["to"] <= self.count:
                    bad.append(f"no existe la diapositiva {o['to']}")
                elif o["to"] != o["n"]:
                    to = order.index(self.slides[o["to"] - 1]) + 1 if o["to"] else 0
                    reqs.append({"updateSlidesPosition": {"slideObjectIds": [sid], "insertionIndex": to}})
                    here = order.index(sid)
                    order.pop(here)
                    order.insert(to - (here < to), sid)
            else:
                for s in o["slides"]:
                    lay = self._layout(bool(s["body"]))
                    if not lay:
                        bad.append(f"{o['src']} (la presentación no tiene un diseño con título y texto)")
                        continue
                    new, prev = f"{mark}_{len(notes)}_{len(reqs)}", after.get(o["n"], sid)
                    at = order.index(prev) + 1 if prev else 0
                    order.insert(at, new)
                    after[o["n"]] = new
                    reqs.append({"createSlide": {"objectId": new, "insertionIndex": at, "slideLayoutReference": {"layoutId": lay[0]},
                                                 "placeholderIdMappings": [{"layoutPlaceholder": p, "objectId": f"{new}_{k}"} for k, p in lay[1]]}})
                    if s["title"]:
                        reqs.append(self.put({"objectId": f"{new}_TITLE"}, 0, s["title"]))
                    if s["body"]:
                        box = {"objectId": f"{new}_BODY"}
                        reqs.append(self.put(box, 0, "\n".join("\t" * (b["l"] - 1) + b["t"] for b in s["body"])))
                        if any(b["b"] for b in s["body"]):
                            reqs.append({"createParagraphBullets": {**box, "textRange": {"type": "ALL"}, "bulletPreset": "BULLET_DISC_CIRCLE_SQUARE"}})
                        pos = 0
                        for b in s["body"]:
                            tabs = 0 if any(x["b"] for x in s["body"]) else b["l"] - 1        # las viñetas se comen los tabuladores
                            for a, n, kind in b["r"]:
                                prop = "bold" if kind == "b" else "italic"
                                reqs.append({"updateTextStyle": {**box, "fields": prop, "style": {prop: True}, "textRange": {
                                    "type": "FIXED_RANGE", "startIndex": pos + tabs + a, "endIndex": pos + tabs + a + n}}})
                            pos += tabs + _u16(b["t"]) + 1
                    if s["table"]:
                        t = {"objectId": f"{new}_tabla"}
                        reqs.append({"createTable": {**t, "rows": len(s["table"]), "columns": len(s["table"][0]), "elementProperties": {"pageObjectId": new}}})
                        reqs += [self.put({**t, "cellLocation": {"rowIndex": y, "columnIndex": x}}, 0, v)
                                 for y, row in enumerate(s["table"]) for x, v in enumerate(row) if v]
                    if s["image"]:
                        bad.append(f"la imagen {s['image']} (súbala a mano en Google: Insertar → Imagen)")
                    if s["notes"]:
                        notes[new] = s["notes"].replace("\r", "\n")
        return reqs, notes, bad

    def save(self, ops: list[dict]) -> list[str]:
        more, notes, bad = self.slide_requests(ops)
        reqs = self.requests() + more
        if reqs:
            g.call("POST", f"{SLIDES}/{self.id}:batchUpdate", json={"requests": reqs, **({"writeControl": {"requiredRevisionId": self.rev}} if self.rev else {})})
        if notes:                                                  # el cuadro de notas solo existe después de crear la diapositiva
            try:
                now, puts = g.call("GET", f"{SLIDES}/{self.id}"), []
                for s in now.get("slides", []):
                    if s["objectId"] in notes:
                        nid = s["slideProperties"]["notesPage"]["notesProperties"]["speakerNotesObjectId"]
                        puts.append(self.put({"objectId": nid}, 0, notes[s["objectId"]]))
                g.call("POST", f"{SLIDES}/{self.id}:batchUpdate", json={"requests": puts})
            except (g.GoogleError, KeyError):
                bad.append("las notas del orador de las diapositivas nuevas")
        return bad


def load(f: dict) -> GFile:
    if g.KIND[f["mimeType"]] == "doc":
        return GDoc(g.call("GET", f"{DOCS}/{f['id']}", params={"includeTabsContent": "true"}))
    return GDeck(g.call("GET", f"{SLIDES}/{f['id']}"))


# ---------------------------------------------------------------- Hojas de cálculo
_DOT = ("en", "ja", "ko", "zh", "th", "he", "es_MX", "es_DO", "es_US", "es_GT", "es_HN", "es_NI", "es_PA", "es_PE", "es_PR", "es_SV")


def localize(f: str, locale: str, out: bool) -> str:
    """Con coma decimal (España, Argentina…) Hojas separa los argumentos con «;». out=True: de la forma interna a la suya."""
    if not locale or locale.startswith(_DOT):
        return f
    parts = re.split(r'("(?:[^"]|"")*"|\'[^\']+\')', f)
    if not out and not any(";" in p for p in parts[::2]):
        return f
    for k in range(0, len(parts), 2):
        if out:
            parts[k] = re.sub(r"(?<=\d)\.(?=\d)", "\0", parts[k]).replace(",", ";").replace("\0", ",")
        else:
            parts[k] = parts[k].replace(",", ".").replace(";", ",")
    return "".join(parts)


def _num(col: str) -> int:
    n = 0
    for ch in col:
        n = n * 26 + ord(ch) - 64
    return n


def _rgb(v: int) -> dict:
    return {"red": (v & 255) / 255, "green": (v >> 8 & 255) / 255, "blue": (v >> 16 & 255) / 255}


class Sheets:
    """Hace para excel_edit lo que hace Excel: contar lo que hay y aplicar las órdenes. Primero, siempre, en una copia de ensayo."""

    def __init__(self, f: dict):
        self.f = f
        self.info: dict = {}

    def _read(self, fid: str) -> dict:
        return g.call("GET", f"{SHEETS}/{fid}", params={"includeGridData": "true", "fields":
                      "properties.locale,sheets(properties,charts(chartId),protectedRanges(range,warningOnly),data(startRow,startColumn,"
                      "rowData(values(userEnteredValue,effectiveValue,formattedValue,effectiveFormat.numberFormat))))"})

    def rows(self, info: dict) -> list[list]:
        from .excel_edit import dt
        loc, out = info["properties"].get("locale", ""), []
        for k, s in enumerate(info["sheets"], 1):
            p = s["properties"]
            locked = any(not r.get("warningOnly") and not {"startRowIndex", "startColumnIndex"} & set(r.get("range", {})) for r in s.get("protectedRanges", []))
            out.append(["H", k, p["title"], locked, len(s.get("charts", []))])
            for d in s.get("data", []):
                for y, row in enumerate(d.get("rowData", [])):
                    for x, c in enumerate(row.get("values", [])):
                        v = c.get("userEnteredValue")
                        if not v:
                            continue
                        eff, show, kind = c.get("effectiveValue") or {}, "", "s"
                        if "formulaValue" in v:
                            a, show = localize(v["formulaValue"], loc, False), c.get("formattedValue", "")
                            kind = "e" if "errorValue" in eff else "f"
                        elif "numberValue" in v:
                            a, kind = f"{v['numberValue']:.15g}", "n"
                            if (((c.get("effectiveFormat") or {}).get("numberFormat") or {}).get("type") or "").startswith("DATE"):
                                when = dt.datetime(1899, 12, 30) + dt.timedelta(days=min(max(v["numberValue"], 0), 2900000))
                                a = when.strftime("%Y-%m-%d" if v["numberValue"] == int(v["numberValue"]) else "%Y-%m-%d %H:%M")
                        elif "boolValue" in v:
                            a, kind = "TRUE" if v["boolValue"] else "FALSE", "n"
                        else:
                            a = v.get("stringValue", "")
                        if a:
                            out.append(["C", k, d.get("startRow", 0) + y + 1, d.get("startColumn", 0) + x + 1, kind, a, show])
        return out

    async def dump(self) -> list[list]:
        self.info = await asyncio.to_thread(self._read, self.f["id"])
        return self.rows(self.info)

    def build(self, ops: list[dict]) -> list[dict]:
        """Órdenes de excel_edit → peticiones de Hojas de cálculo."""
        loc = self.info["properties"].get("locale", "")
        sheets = {}
        for k, s in enumerate(self.info["sheets"]):
            p = s["properties"]
            gp = p.get("gridProperties", {})
            sheets[p["title"]] = {"id": p["sheetId"], "rows": gp.get("rowCount", 1000), "cols": gp.get("columnCount", 26), "charts": len(s.get("charts", [])), "last": 0}
        by_n = list(sheets.values())
        dump = self.rows(self.info)
        formats = {}
        for r in dump:
            if r[0] == "C":
                by_n[r[1] - 1]["last"] = max(by_n[r[1] - 1]["last"], r[3])
        for k, s in enumerate(self.info["sheets"]):
            for d in s.get("data", []):
                for y, row in enumerate(d.get("rowData", [])):
                    for x, c in enumerate(row.get("values", [])):
                        if (c.get("effectiveFormat") or {}).get("numberFormat"):
                            formats[by_n[k]["id"], d.get("startRow", 0) + y, d.get("startColumn", 0) + x] = True
        cur, out, used = by_n[0], [], {s["id"] for s in by_n}

        def grid(a: str) -> dict:
            m = re.fullmatch(r"([A-Z]+)(\d*)(?::([A-Z]+)(\d*))?", a)
            c0, c1 = sorted((_num(m[1]), _num(m[3] or m[1])))
            box = {"sheetId": cur["id"], "startColumnIndex": c0 - 1, "endColumnIndex": c1}
            if c1 > cur["cols"]:
                out.append({"appendDimension": {"sheetId": cur["id"], "dimension": "COLUMNS", "length": c1 - cur["cols"]}})
                cur["cols"] = c1
            if m[2]:
                r0, r1 = sorted((int(m[2]), int(m[4] or m[2])))
                box.update(startRowIndex=r0 - 1, endRowIndex=r1)
                if r1 > cur["rows"]:
                    out.append({"appendDimension": {"sheetId": cur["id"], "dimension": "ROWS", "length": r1 - cur["rows"]}})
                    cur["rows"] = r1
            return box

        def fmt(p: str) -> dict:
            return {"type": "CURRENCY" if "$" in p or "€" in p or "£" in p else "PERCENT" if "%" in p else "DATE" if "yy" in p else "NUMBER", "pattern": p}

        for o in ops:
            k = o["op"]
            if k == "sheetn":
                cur = by_n[o["a"] - 1]
            elif k in ("sheet", "delsheet"):
                hit = next((n for n in sheets if n.casefold() == o["a"].casefold()), None)
                if hit is None:
                    raise g.GoogleError(f"no existe la hoja «{o['a']}»; hay: {', '.join(sheets)}")
                if k == "sheet":
                    cur = sheets[hit]
                else:
                    out.append({"deleteSheet": {"sheetId": sheets.pop(hit)["id"]}})
                    cur = next(iter(sheets.values()), cur)
            elif k == "newsheet":
                sid = next(i for i in range(700001, 800000) if i not in used)
                used.add(sid)
                cur = sheets[o["a"]] = {"id": sid, "rows": 1000, "cols": 26, "charts": 0, "last": 0}
                out.append({"addSheet": {"properties": {"sheetId": sid, "title": o["a"]}}})
            elif k == "rename":
                out.append({"updateSheetProperties": {"properties": {"sheetId": cur["id"], "title": o["a"]}, "fields": "title"}})
                sheets = {(o["a"] if v is cur else n): v for n, v in sheets.items()}
            elif k == "set":
                box = grid(o["a"])
                c0, one = box["startColumnIndex"], box["endColumnIndex"] - box["startColumnIndex"] == 1
                if one and c0 and c0 == cur["last"] and o["k"]:      # columna nueva: con el aspecto de la de al lado
                    left = {**box, "startColumnIndex": c0 - 1, "endColumnIndex": c0}
                    out.append({"copyPaste": {"source": left, "destination": box, "pasteType": "PASTE_FORMAT"}})
                    out.append({"repeatCell": {"range": box, "cell": {}, "fields": "userEnteredFormat.numberFormat"}})
                val = {"f": lambda: {"formulaValue": localize(o["v"], loc, True)}, "n": lambda: {"numberValue": o["v"]},
                       "s": lambda: {"stringValue": o["v"]}}.get(o["k"])
                cell, fields = {"userEnteredValue": val()} if val else {}, "userEnteredValue"
                if o.get("f") and (cur["id"], box.get("startRowIndex", 0), c0) not in formats:
                    cell["userEnteredFormat"] = {"numberFormat": fmt(o["f"])}
                    fields += ",userEnteredFormat.numberFormat"
                out.append({"repeatCell": {"range": box, "cell": cell, "fields": fields}})
            elif k in ("insrow", "inscol", "delrow", "delcol"):
                a, _, z = o["a"].partition(":")
                rows = k.endswith("row")
                a, z = (int(a), int(z)) if rows else (_num(a), _num(z))
                span = {"sheetId": cur["id"], "dimension": "ROWS" if rows else "COLUMNS", "startIndex": a - 1, "endIndex": z}
                n, side = z - a + 1, "rows" if rows else "cols"
                if k.startswith("ins"):
                    out.append({"insertDimension": {"range": span, "inheritFromBefore": a > 1 + rows}})     # bajo el encabezado no se hereda su color
                    cur[side] += n
                    cur["last"] += 0 if rows else n
                else:
                    out.append({"deleteDimension": {"range": span}})
                    cur[side] -= n
                    cur["last"] -= 0 if rows else n
            elif k == "format":
                box, f, fields = grid(o["a"]), {}, []
                if o.get("num"):
                    f["numberFormat"] = fmt(o["num"])
                    fields.append("numberFormat")
                text = {**({"bold": o["bold"]} if o.get("bold") is not None else {}), **({"italic": True} if o.get("italic") else {}),
                        **({"foregroundColor": _rgb(o["color"])} if o.get("color") is not None else {})}
                if text:
                    f["textFormat"] = text
                    fields += [f"textFormat.{x}" for x in text]
                if o.get("fill") is not None:
                    f["backgroundColor"] = _rgb(o["fill"])
                    fields.append("backgroundColor")
                if o.get("align"):
                    f["horizontalAlignment"] = {-4108: "CENTER", -4152: "RIGHT", -4131: "LEFT"}[o["align"]]
                    fields.append("horizontalAlignment")
                if fields:
                    out.append({"repeatCell": {"range": box, "cell": {"userEnteredFormat": f}, "fields": f"userEnteredFormat({','.join(fields)})"}})
                if o.get("border"):
                    line = {"style": "SOLID", "color": _rgb(0xBFBFBF)}
                    out.append({"updateBorders": {"range": box, **{x: line for x in ("top", "bottom", "left", "right", "innerHorizontal", "innerVertical")}}})
            elif k == "sort":
                box = grid(o["a"])
                box["startRowIndex"] += 1                            # los encabezados se quedan
                out.append({"sortRange": {"range": box, "sortSpecs": [{"dimensionIndex": _num(re.sub(r"\d", "", o["by"])) - 1,
                                                                       "sortOrder": "DESCENDING" if o["desc"] else "ASCENDING"}]}})
            elif k == "chart":
                box = grid(o["range"])
                cols = [{"sourceRange": {"sources": [{**box, "startColumnIndex": c, "endColumnIndex": c + 1}]}}
                        for c in range(box["startColumnIndex"], box["endColumnIndex"])]
                if len(cols) < 2:
                    raise g.GoogleError(f"{o['src']}: el gráfico necesita al menos dos columnas")
                if o["type"] == 5:
                    spec = {"pieChart": {"legendPosition": "RIGHT_LEGEND", "domain": cols[0], "series": cols[1]}}
                else:
                    kind = {57: "BAR", 4: "LINE", 1: "AREA"}.get(o["type"], "COLUMN")
                    axis = "BOTTOM_AXIS" if kind == "BAR" else "LEFT_AXIS"
                    spec = {"basicChart": {"chartType": kind, "headerCount": 1, "legendPosition": "BOTTOM_LEGEND", "domains": [{"domain": cols[0]}],
                                           "series": [{"series": c, "targetAxis": axis} for c in cols[1:]]}}
                at = max(cur["last"], box["endColumnIndex"]) + 1
                grid(f"{_letters(at + 1)}{18 * cur['charts'] + 1}")
                out.append({"addChart": {"chart": {"spec": {"title": o.get("title") or "", **spec}, "position": {"overlayPosition": {
                    "anchorCell": {"sheetId": cur["id"], "rowIndex": 18 * cur["charts"], "columnIndex": at}}}}}})
                cur["charts"] += 1
        return out

    def _apply(self, ops: list[dict]) -> tuple[int, str, str]:
        def bad(info):
            names = {}
            title = ""
            for r in self.rows(info):
                if r[0] == "H":
                    title = r[2]
                elif r[4] == "e":
                    names[f"{title}!{_letters(r[3])}{r[2]}"] = f"{r[5]} da {r[6]}"
            return names
        try:
            reqs = self.build(ops)
            body = {"requests": reqs}
            before = bad(self.info)
            test = g.copy(self.f["id"], f"(ensayo de Ultron) {self.f['name']}"[:200])
            try:
                g.call("POST", f"{SHEETS}/{test['id']}:batchUpdate", json=body)
                after = bad(self._read(test["id"]))
            finally:
                g.remove_own_copy(test["id"])
            if len(after) > len(before):
                return 0, "\n".join(f"MAL={k}|{v}" for k, v in after.items() if k not in before) or "MAL=hay más errores que antes", ""
            now = self._read(self.f["id"])
            if self.rows(now) != self.rows(self.info):               # alguien la cambió mientras tanto: las direcciones ya no valen
                self.info = now
                return 1, "", "La hoja cambió mientras yo trabajaba: vuelva a pedírmelo."
            g.call("POST", f"{SHEETS}/{self.f['id']}:batchUpdate", json=body)
            return 0, "\n".join(self._report(ops) + ["HECHO=1"]), ""
        except g.GoogleError as e:
            return 1, "", str(e)

    def _report(self, ops: list[dict]) -> list[str]:
        """Los valores calculados en las celdas que se cambiaron, para que el modelo no los invente."""
        old = {(r[1], f"{_letters(r[3])}{r[2]}"): r[6] or r[5] for r in self.rows(self.info) if r[0] == "C"}
        names = [s["properties"]["title"] for s in self.info["sheets"]]
        cur, moved, ask, out = names[0], False, [], []
        for o in ops:
            if o["op"] in ("sheet", "newsheet", "rename"):
                cur = o["a"]
            elif o["op"] == "sheetn":
                cur = names[o["a"] - 1]
            elif o["op"] in ("insrow", "inscol", "delrow", "delcol", "sort", "delsheet"):
                moved = True
            elif o["op"] == "set":
                if o["k"] == "f":
                    ask.append(f"'{cur.replace(chr(39), chr(39) * 2)}'!{o['a']}")
                was = old.get((names.index(cur) + 1 if cur in names else 0, o["a"]))
                if not moved and was:
                    label = old.get((names.index(cur) + 1, "A" + re.sub(r"\D", "", o["a"])), "")
                    out.append(f"CAMBIO={cur}!{o['a']} (fila «{label}»): {was} → {o['v']}")
        try:
            got = g.call("GET", f"{SHEETS}/{self.f['id']}/values:batchGet", params={"ranges": ask[:12], "valueRenderOption": "FORMATTED_VALUE"}) if ask else {}
        except g.GoogleError:
            return out                                               # el cambio ya está hecho; solo falta el resumen
        for r in got.get("valueRanges", []):
            out.append(f"VALOR={r['range']}|" + ", ".join(str(v) for row in r.get("values", [])[:5] for v in row[:3]))
        return out

    async def apply(self, ops: list[dict]) -> tuple[int, str, str]:
        return await asyncio.to_thread(self._apply, ops)


def _letters(n: int) -> str:
    from .office import col_letter
    return col_letter(n)


# ---------------------------------------------------------------- operaciones
def _aborted() -> bool:
    from ..core.brain import brain
    return brain._abort


def _notify(text: str) -> None:
    hub.emit_threadsafe("action", text=text)


def create(path: str, content: str, append: bool) -> dict:
    from . import office, word
    try:
        if append:
            return {"error": "Para añadir a un archivo de Google usa office_edit con action=modificar y di qué añadir y dónde."}
        name, kind, fid = g.split_ref(path)
        if fid or not name:
            return {"error": "Para crear un archivo de Google usa path «google:Nombre.docx», «google:Nombre.xlsx» o «google:Nombre.pptx»."}
        kind = kind or "doc"
        if not content.strip():
            return {"error": "El documento está vacío: escribe el texto completo en content."}
        extra: dict = {}
        app = {"sheet": "Excel", "slides": "PowerPoint"}.get(kind)
        if app and not word.installed(app):
            return {"error": f"Para crear {g.NAMES[kind]} hace falta tener Microsoft {app} en este equipo: Ultron prepara el archivo con él."}
        if not g.info()["ready"]:
            raise g.GoogleError(g.NOT_READY)
        if not g.info()["connected"]:
            _notify("Inicie sesión en la ventana de Google que se abrió en su navegador")
            g.authorize(aborted=_aborted)
        if app:
            work = Path(tempfile.mkdtemp(prefix="ultron_google_"))
            try:
                p = work / ("a.xlsx" if kind == "sheet" else "a.pptx")
                made = office._make(p, app, content, False, hidden=True)
                if made.get("error"):
                    return made
                extra = {k: v for k, v in made.items() if k not in ("guardado", "abierto_en", "version_anterior")}
                data = p.read_bytes()
            finally:
                shutil.rmtree(work, ignore_errors=True)
            mime = "application/vnd.openxmlformats-officedocument." + ("spreadsheetml.sheet" if kind == "sheet" else "presentationml.presentation")
        else:
            data, mime = content.encode("utf-8"), "text/markdown"
        f = g.upload(name, kind, data, mime)
        webbrowser.open(f["webViewLink"])
        return {"creado_en_google": f["name"], "tipo": g.NAMES[kind], "enlace": f["webViewLink"], **extra}
    except InterruptedError:
        return {"cancelled": True, "message": "Interrumpido por el señor: no se creó nada en Google."}
    except g.GoogleError as e:
        return {"error": str(e)}


def read(path: str) -> dict | tuple[str, str]:
    """(nombre, texto) o un error."""
    try:
        f = g.find(path, _notify, _aborted)
        if g.KIND[f["mimeType"]] == "sheet":
            from .excel_edit import Book
            s = Sheets(f)
            return f["name"], Book(s.rows(s._read(f["id"]))).text()
        out, last = [], 0
        for p in load(f).pars:
            if p.slide != last:
                last = p.slide
                out.append(f"## Diapositiva {last}")
            out.append((f"[{p.where}] " if p.where else "") + p.plain)
        return f["name"], "\n".join(out)
    except InterruptedError:
        return {"cancelled": True, "message": "Interrumpido por el señor."}
    except g.GoogleError as e:
        return {"error": str(e)}


def listing(path: str) -> dict:
    try:
        if not g.info()["ready"]:
            return {"error": g.NOT_READY}
        if not g.info()["connected"]:
            return {"error": "Google no está conectado. Pide al señor que pulse CONECTAR en ⚙ → GOOGLE."}
        name, kind, _ = g.split_ref(path)
        return {"archivos": [{"nombre": f["name"], "tipo": g.NAMES[g.KIND[f["mimeType"]]], "modificado": f["modifiedTime"][:10], "enlace": f["webViewLink"]}
                             for f in g.files(name, kind)],
                "nota": "Solo salen los que creó Ultron o eligió el señor. Para otro, usa office_edit o read_file con «google:nombre»: se abrirá el selector."}
    except g.GoogleError as e:
        return {"error": str(e)}


async def edit(path: str, action: str, task: str, save_as: str = "") -> dict:
    from ..core.brain import brain
    from . import excel_edit, ppt_edit
    try:
        f = await asyncio.to_thread(g.find, path, _notify, _aborted)
        name, kind = f["name"], g.KIND[f["mimeType"]]
        new_name = g.split_ref(save_as)[0] if save_as else f"{name} (traducido)" if action == "traducir" else ""
        copied = None
        if new_name:
            copied = f = await asyncio.to_thread(g.copy, f["id"], new_name)
        elif not (f.get("capabilities") or {}).get("canEdit", True):
            return {"error": f"El señor solo puede ver «{name}», no editarlo. Se puede guardar el cambio en una copia con save_as."}

        async def progress(x: float) -> None:
            if x:
                await hub.action(f"{_VERB[action]} {name}: {int(x * 100)} %")

        done = False
        try:
            if kind == "sheet":
                res = await excel_edit.edit(Sheets(f), action, task, brain.ask, progress)
            else:
                doc = await asyncio.to_thread(load, f)
                if action != "modificar":
                    doc.pars = [q for q in doc.pars if _LETTER.search(q.plain)]
                if not doc.pars and not (kind == "slides" and action == "modificar"):
                    return {"error": f"«{name}» no tiene texto."}
                if action != "modificar":
                    res = await _rewrite_all(doc, action, task, brain.ask, progress)
                elif kind == "doc":
                    res = await _modify(doc, task, brain.ask, progress)
                else:
                    res = await ppt_edit.modify(doc, instructions(action, task), brain.ask, progress)
                ops = res.pop("ops", [])
                if doc.edits or ops:
                    bad = await asyncio.to_thread(doc.save, ops)
                    res["failed"] += bad
                    res["changed"] += max(0, len(ops) - len(bad))
                    res["examples"] = [o["src"] for o in ops] + res["examples"]
            if res.get("error"):
                return {"error": res["error"]}
            left = {"sin_hacer": res["failed"][:10], "sin_hacer_total": len(res["failed"]),
                    "aviso": "Di al señor con claridad qué partes quedaron sin hacer."} if res["failed"] else {}
            if not res["changed"]:
                return {"sin_cambios": True, "mensaje": "No había nada que cambiar; el archivo sigue igual.", **left}
            done = True
        finally:
            if copied and not done:                                # la copia a medias no se deja en su Drive
                await asyncio.to_thread(g.remove_own_copy, copied["id"])
        webbrowser.open(f["webViewLink"])
        return {"guardado_en_google": f["name"], "enlace": f["webViewLink"], "cambios": res["changed"], "ejemplos": res["examples"],
                **({"resultados": res["resultados"]} if res.get("resultados") else {}), **left,
                **({} if copied else {"deshacer": "En Google: Archivo → Historial de versiones."})}
    except InterruptedError:
        return {"cancelled": True, "message": "Interrumpido por el señor: no se cambió nada en Google."}
    except g.GoogleError as e:
        text = str(e)
        if "revision" in text.lower():
            text = "Alguien cambió el archivo mientras yo trabajaba, así que no apliqué nada. Pídamelo otra vez."
        return {"error": text}


