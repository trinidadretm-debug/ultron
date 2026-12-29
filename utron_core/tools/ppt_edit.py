"""Editar presentaciones de PowerPoint: los textos se cambian en el propio .pptx y las diapositivas enteras, con PowerPoint.

Reutiliza el sistema de Word (word_edit): cada párrafo se numera, conserva sus marcas de formato y vuelve a su sitio.
"""
from __future__ import annotations

import copy
import posixpath
import re
import zipfile
from pathlib import Path

from lxml import etree

from .office import _PS_HEAD, PS_SLIDES, slides
from .word_edit import Doc, Par, _batches, _retag, parse_reply

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_NOT_FMT = {"lang", "altLang", "dirty", "err", "noProof", "smtClean"}


def _loc(e) -> str:
    return etree.QName(e).localname if isinstance(e.tag, str) else ""


class APar(Par):
    NS = A
    PRESERVE = False                                               # en PowerPoint el espacio se conserva siempre

    slide = 0
    twins: list = []

    @staticmethod
    def _fmt(run) -> bytes:
        pr = run.find(f"{{{A}}}rPr")
        if pr is None:
            return b""
        attrs = sorted((k, v) for k, v in pr.attrib.items() if k not in _NOT_FMT)
        return repr(attrs).encode() + b"".join(etree.tostring(x) for x in pr)

    def _walk(self, node, link, state: dict) -> None:
        for ch in node:
            if _loc(ch) == "r":
                self._run(ch, link, state)
            elif _loc(ch) in ("br", "fld"):
                self._fixed(ch)

    def is_heading(self) -> bool:
        sp = next((a for a in self.p.iterancestors() if _loc(a) == "sp"), None)
        ph = next((x for x in sp.iter(f"{{{P}}}ph")), None) if sp is not None else None
        return ph is not None and ph.get("type") in ("title", "ctrTitle")

    def apply(self, new: str, dry: bool = False) -> bool:
        ok = super().apply(new, dry)
        if ok and not dry:
            for t in self.twins:                                   # el dibujo guardado de un diagrama SmartArt
                t.apply(new)
        return ok

    def delete(self) -> None:
        body = self.p.getparent()
        if len(body.findall(f"{{{A}}}p")) == 1 or any("el" in i for i in self.items):
            for it in self.items:
                if "ts" in it:
                    self._put(it, "")
        else:
            body.remove(self.p)

    def insert_first(self, made, text: str):
        """Al principio del cuadro (o tras lo que ya se añadió ahí)."""
        p = self.insert_after(made if made is not None else self.p, text)
        if made is None:
            self.p.addprevious(p)
        return p

    def insert_after(self, anchor, text: str):
        p = etree.Element(f"{{{A}}}p", nsmap=self.p.nsmap)
        if (ppr := self.p.find(f"{{{A}}}pPr")) is not None:
            p.append(copy.deepcopy(ppr))
        r = etree.SubElement(p, f"{{{A}}}r")
        src = next((i["ts"][0].getparent() for i in self.items if "ts" in i and not i["n"]), None)
        if src is not None and src.find(f"{{{A}}}rPr") is not None:
            r.append(copy.deepcopy(src.find(f"{{{A}}}rPr")))
        etree.SubElement(r, f"{{{A}}}t").text = re.sub(r"</?\d+>|\[\[\d+\]\]|\*\*", "", text)
        anchor.addnext(p)
        return p


class Deck(Doc):
    """Los textos de una presentación, en el orden en que se ven: diapositiva, sus diagramas y gráficos, y sus notas."""

    toc = False

    def __init__(self, path: Path):
        self.path = path
        self.trees = {}
        self.pars = []
        self.count = 0
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "ppt/presentation.xml" not in names:
                raise ValueError("no es una presentación de PowerPoint")

            def rels(part: str) -> list[tuple[str, str, str]]:
                f = f"{posixpath.dirname(part)}/_rels/{posixpath.basename(part)}.rels"
                if f not in names:
                    return []
                return [(r.get("Id"), r.get("Type", "").rsplit("/", 1)[-1],
                         posixpath.normpath(posixpath.join(posixpath.dirname(part), r.get("Target", ""))).lstrip("/")
                         if not r.get("Target", "").startswith("/") else r.get("Target").lstrip("/"))
                        for r in etree.fromstring(z.read(f), parser) if r.get("TargetMode") != "External"]

            def load(part: str) -> list[APar]:
                self.trees[part] = etree.fromstring(z.read(part), parser).getroottree()
                state: dict = {}
                return [APar(p, state) for p in self.trees[part].getroot().iter(f"{{{A}}}p")]

            where = {i: t for i, _, t in rels("ppt/presentation.xml")}
            for sid in etree.fromstring(z.read("ppt/presentation.xml"), parser).iter(f"{{{P}}}sldId"):
                part = where.get(next((v for k, v in sid.attrib.items() if k.endswith("}id")), ""), "")
                if part not in names:
                    continue
                self.count += 1
                groups = [("", load(part))]
                twins: dict[str, list] = {}
                for _, kind, target in rels(part):
                    if target not in names or target in self.trees:
                        continue
                    if kind == "diagramDrawing":
                        for q in load(target):
                            twins.setdefault(q.source, []).append(q)
                    elif kind in ("diagramData", "chart", "notesSlide"):
                        groups.append(({"diagramData": "diagrama", "chart": "gráfico"}.get(kind, "notas"), load(target)))
                for label, pars in groups:
                    for q in pars:
                        if q.plain.strip():
                            q.slide, q.twins = self.count, twins.get(q.source, []) if label == "diagrama" else []
                            inside = any(_loc(a) == "tbl" for a in q.p.iterancestors())
                            q.where = label or ("tabla" if inside else "")
                            self.pars.append(q)

    def set_language(self, code: str) -> None:
        for t in self.trees.values():
            for tag in ("rPr", "endParaRPr", "defRPr"):
                for x in t.getroot().iter(f"{{{A}}}{tag}"):
                    if x.get("lang"):
                        x.set("lang", code)


def plain(path: Path) -> str:
    out, last = [], 0
    for p in Deck(path).pars:
        if p.slide != last:
            last = p.slide
            out.append(f"## Diapositiva {last}")
        out.append((f"[{p.where}] " if p.where else "") + p.plain)
    return "\n".join(out)


# ---------------------------------------------------------------- modificar

_EXTRA = """
Para presentaciones tienes además estas órdenes, cada una en su línea (los números de diapositiva son siempre los originales):
(diapositiva nueva tras 3)
# Título
- punto
  - subpunto
Notas: lo que dirá el orador
(fin de diapositiva)
(borrar diapositiva 4)
(mover diapositiva 5 tras 1)   → tras 0 la pone la primera
(diseño Ion)   → otros: Facet, Gallery, Integral, Retrospect, Organic, Slice, Wisp, Office Theme
Para añadir un punto a una diapositiva usa «N+| texto» tras uno de sus párrafos. Para añadir una diapositiva usa solo su orden."""
_NEW_RX = re.compile(r"^\s*\(diapositiva nueva(?: tras (?:la )?(\d+))?[^)]*\)\s*$(.*?)^\s*\(fin(?: de)?(?: la)? diapositiva\)\s*$", re.I | re.M | re.S)
_CMD_RX = re.compile(r"^\s*\((borrar|quitar|mover|diseño|diseno)\s*([^)]*)\)\s*$", re.I | re.M)

_PS_OPS = _PS_HEAD + PS_SLIDES + r"""
$a = New-Object -ComObject PowerPoint.Application
$mine = $a.Presentations.Count -eq 0 -and -not $a.Visible
$p = $a.Presentations.Open($j.path, 0, 0, 0)
try {
    $ids = @{ 0 = 0 }; foreach ($s in $p.Slides) { $ids[[int]$s.SlideIndex] = $s.SlideID }
    $after = @{}
    foreach ($o in $j.ops) {
        if ($o.op -ne 'theme') {
            if (-not $ids.ContainsKey([int]$o.n)) { "FALLO=no existe la diapositiva $($o.n)"; continue }
        }
        switch ($o.op) {
            'new' {
                foreach ($s in $o.slides) {
                    $id = if ($after[[int]$o.n]) { $after[[int]$o.n] } else { $ids[[int]$o.n] }
                    $at = if ($id) { $p.Slides.FindBySlideID($id).SlideIndex + 1 } else { 1 }
                    $sl = Add-UltronSlide $p $s $at | Where-Object { $_ -isnot [string] } | Select-Object -Last 1
                    $after[[int]$o.n] = $sl.SlideID
                }
            }
            'delete' { $p.Slides.FindBySlideID($ids[[int]$o.n]).Delete() }
            'move' {
                $s = $p.Slides.FindBySlideID($ids[[int]$o.n])
                $to = if ([int]$o.to) { $p.Slides.FindBySlideID($ids[[int]$o.to]).SlideIndex } else { 0 }
                $s.MoveTo($(if ($s.SlideIndex -gt $to) { $to + 1 } else { $to }))
            }
            'theme' { $f = Get-ThemeFile $a $o.name; if ($f) { $p.ApplyTemplate($f) } else { "FALLO=no existe el diseño $($o.name)" } }
        }
    }
    $p.Save()
    "HECHO=$($p.Slides.Count)"
} finally { $p.Close(); if ($mine -and $a.Presentations.Count -eq 0) { $a.Quit() } }
"""

PS_RELOAD = _PS_HEAD + PS_SLIDES + r"""
$a = New-Object -ComObject PowerPoint.Application
$p = Get-OpenPresentation $a $j.path
if (-not $p) { throw 'SOLO_LECTURA' }
if (-not $p.Saved) { throw 'CAMBIOS_SIN_GUARDAR' }
$p.Close()
$p = $null; [GC]::Collect(); [GC]::WaitForPendingFinalizers()
for ($i = 0; $i -lt 20; $i++) { try { Copy-Item -LiteralPath $j.fresh -Destination $j.path -Force; $ok = $true; break } catch { Start-Sleep -Milliseconds 250 } }
[void]$a.Presentations.Open($j.path)
if (-not $ok) { throw 'SOLO_LECTURA' }
"""
PS_CHECK = _PS_HEAD + PS_SLIDES + r"""
$a = New-Object -ComObject PowerPoint.Application
$p = Get-OpenPresentation $a $j.path
if ($p -and -not $p.Saved) { 'CAMBIOS_SIN_GUARDAR' } else { 'GUARDADO' }
"""


def slide_ops(text: str) -> tuple[list[dict], str]:
    """Saca de la respuesta las órdenes sobre diapositivas enteras; devuelve el resto para los párrafos."""
    ops: list[dict] = []

    def new(m) -> str:
        _, items = slides(m[2].strip("\n"), append=True)
        if items:
            ops.append({"op": "new", "n": int(m[1]) if m[1] else -1, "slides": items, "src": f"diapositiva nueva: {items[0]['title']}"})
        return ""

    def cmd(m) -> str:
        kind, rest = m[1].lower(), m[2].strip()
        nums = [int(x) for x in re.findall(r"\d+", rest)]
        if kind.startswith("dise"):
            ops.append({"op": "theme", "name": rest.strip(" :«»\""), "src": f"diseño {rest}"})
        elif kind == "mover" and len(nums) == 2:
            ops.append({"op": "move", "n": nums[0], "to": nums[1], "src": f"mover la diapositiva {nums[0]} tras la {nums[1]}"})
        elif kind in ("borrar", "quitar") and nums and "diap" in rest.lower():
            ops.extend({"op": "delete", "n": n, "src": f"borrar la diapositiva {n}"} for n in nums)
        else:
            return m[0]
        return ""

    text = _CMD_RX.sub(cmd, _NEW_RX.sub(new, text))
    order = {"new": 0, "move": 1, "delete": 2, "theme": 3}         # borrar al final: las demás aún pueden apoyarse en ella
    return sorted(ops, key=lambda o: order[o["op"]]), text


def system(base: str) -> str:
    return base + _EXTRA


async def modify(doc: Deck, sys_msg: str, ask, progress) -> dict:
    """Como el «modificar» de Word, con el texto agrupado por diapositivas."""
    changed, examples, failed, ops = 0, [], [], []
    heads = [f"{p.slide}. {p.plain[:80]}" for p in doc.pars if p.is_heading()][:80]
    batches = _batches(doc.pars, 9000)
    sys_msg = system(sys_msg)
    for b, idx in enumerate(batches):
        await progress(b / len(batches))
        lines, last = [], 0
        for i in idx:
            p = doc.pars[i]
            if p.slide != last:
                last = p.slide
                lines.append(f"--- diapositiva {last}")
            tag = p.where or ("título" if p.is_heading() else "")
            lines.append(f"{i + 1}{f' [{tag}]' if tag else ''}| {p.source}")
        src = "\n".join(lines)
        where = f"Presentación de {doc.count} diapositivas."
        if len(batches) > 1:
            where += (f" Aquí van de la {doc.pars[idx[0]].slide} a la {doc.pars[idx[-1]].slide}; las diapositivas nuevas y el diseño, "
                      f"ordénalos solo si van en esta parte. Títulos de todas:\n" + "\n".join(heads))
        for _ in range(2):
            reply = await ask(sys_msg, f"{where}\n\nPárrafos:\n{src}", int(len(src) * 0.6) + 1800)
            if re.search(r"^\s*FIN\.?\s*$", reply, re.M):
                break
        else:
            failed.append(f"diapositivas {doc.pars[idx[0]].slide} a {doc.pars[idx[-1]].slide}")
            continue
        mine, rest = slide_ops(reply)
        for o in mine:
            if o["op"] == "new" and o["n"] < 0:
                o["n"] = doc.count
            if o not in ops:
                ops.append(o)
        got, _ = parse_reply(re.sub(r"^\s*---.*$", "", rest, flags=re.M))
        after: dict[int, object] = {}
        gone = []
        for n, new, text in got:
            i = n - 1
            if i not in idx or not text:
                continue
            p = doc.pars[i]
            if new:
                look, anchor = p, p.p
                if p.is_heading():                                 # tras el título: al principio del cuerpo de esa diapositiva
                    look = next((q for q in doc.pars if q.slide == p.slide and not q.is_heading() and not q.where), None)
                    if look is None:
                        failed.append(f"añadir «{text[:60]}» (la diapositiva {p.slide} no tiene cuadro de texto)")
                        continue
                    after[i] = look.insert_first(after.get(i), text)
                elif p.where in ("tabla", "gráfico", "diagrama"):
                    failed.append(f"añadir «{text[:60]}» dentro de una tabla, un gráfico o un diagrama")
                    continue
                else:
                    after[i] = look.insert_after(after.get(i, anchor), text)
                examples.append(f"añadido: {text[:90]}")
            elif text.strip("().").lower() == "borrar":
                gone.append(p)
                examples.append(f"borrado: {p.plain[:90]}")
            elif text == p.source:
                continue
            else:
                before = p.plain
                clean = re.sub(r"</?\d+>|\[\[\d+\]\]", "", text)
                if not p.apply(text) and (any("el" in it for it in p.items) or not p.apply(_retag(p, text))):
                    failed.append(before[:80])
                    continue
                examples.append(f"{before[:90]} → {clean[:90]}")
            changed += 1
        for p in gone:
            p.delete()
    return {"changed": changed, "examples": examples[:10], "failed": failed, "ops": ops}


