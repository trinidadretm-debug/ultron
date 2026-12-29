"""Google: permiso, archivos y edición. Un simulador aplica las peticiones como los servidores de Google (sin red)."""
import asyncio
import json
import re
import threading
import urllib.parse
import urllib.request

import pytest

from utron_core import settings
from utron_core import tools as T
from utron_core.core import google as g
from utron_core.tools import excel_edit as xe, google_docs as gd, office, word_edit as we

CID = "123-abc.apps.googleusercontent.com"


@pytest.fixture(autouse=True)
def cuenta(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "_PATH", tmp_path / "settings.json")
    g._token.clear()
    monkeypatch.setattr(g.time, "sleep", lambda s: None)
    monkeypatch.setattr(gd.webbrowser, "open", lambda u: None)


def credencial():
    return g.save_credential(json.dumps({"installed": {"client_id": CID, "client_secret": "SECRETO"}}))


def conectado():
    credencial()
    settings.update("google", {"refresh": g.protect("LLAVE")})
    g._token.update(value="t", until=9e12)


# ---------------------------------------------------------------- permiso
def test_credencial_solo_de_escritorio_y_cifrada():
    assert "App de escritorio" in g.save_credential('{"web": {"client_id": "x"}}')["error"]
    assert "error" in g.save_credential("hola") and "error" in g.save_credential("[]") and not g.info()["ready"]
    assert credencial() == {"ready": True, "connected": False, "account": ""}
    raw = settings._PATH.read_text(encoding="utf-8")
    assert "SECRETO" not in raw and CID in raw


def test_iniciar_sesion_y_elegir_archivo(monkeypatch):
    credencial()
    seen, sent = {}, {}

    def browser(url):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        seen.update(q)

        def visit():
            bad = urllib.request.Request(q["redirect_uri"] + "/?code=robado&state=otro")
            with pytest.raises(urllib.error.HTTPError):            # sin el sello de esta petición no vale
                urllib.request.urlopen(bad, timeout=5)
            urllib.request.urlopen(q["redirect_uri"] + "/?" + urllib.parse.urlencode({"code": "bueno", "state": q["state"], "picked_file_ids": "a1,b2"}), timeout=5).read()
        threading.Thread(target=visit).start()

    class R:
        status_code = 200

        def json(self):
            return {"access_token": "acc", "refresh_token": "LLAVE", "expires_in": 3600, "scope": g.SCOPE}
    monkeypatch.setattr(g.webbrowser, "open", browser)
    monkeypatch.setattr(g.httpx, "post", lambda url, data=None, timeout=0: (sent.update(data), R())[1])
    monkeypatch.setattr(g, "call", lambda *a, **k: {"user": {"emailAddress": "yo@ejemplo.test"}})
    assert g.authorize("sheet") == ["a1", "b2"]
    assert seen["scope"] == g.SCOPE and seen["trigger_onepick"] == "true" and seen["code_challenge_method"] == "S256" and seen["redirect_uri"].startswith("http://127.0.0.1:")
    assert sent["code"] == "bueno" and g.base64.urlsafe_b64encode(g.hashlib.sha256(sent["code_verifier"].encode()).digest()).rstrip(b"=").decode() == seen["code_challenge"]
    assert g.info() == {"ready": True, "connected": True, "account": "yo@ejemplo.test"} and "LLAVE" not in settings._PATH.read_text(encoding="utf-8")


def test_interrumpir_y_permiso_caducado(monkeypatch):
    credencial()
    monkeypatch.setattr(g.webbrowser, "open", lambda u: None)
    with pytest.raises(InterruptedError):
        g.authorize(aborted=lambda: True)
    settings.update("google", {"refresh": g.protect("vieja")})

    class R:
        status_code = 400

        def json(self):
            return {"error": "invalid_grant"}
    monkeypatch.setattr(g.httpx, "post", lambda *a, **k: R())
    with pytest.raises(g.GoogleError, match="7 días"):
        g._access()
    assert not g.info()["connected"]


def test_no_repite_escrituras_que_fallan(monkeypatch):
    conectado()
    calls = []

    class R:
        status_code, content, headers = 503, b"{}", {"content-type": "application/json"}

        def json(self):
            return {"error": {"message": "caído"}}
    monkeypatch.setattr(g.httpx, "request", lambda m, u, **k: (calls.append(m), R())[1])
    for m in ("POST", "GET"):
        with pytest.raises(g.GoogleError):
            g.call(m, "https://x")
    assert calls == ["POST"] + ["GET"] * 4


# ---------------------------------------------------------------- archivos
def test_referencias():
    assert g.split_ref("google:Mis gastos.xlsx") == ("Mis gastos", "sheet", "") and g.split_ref("Google: Carta") == ("Carta", "", "")
    assert g.split_ref("https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUv/edit#x") == ("", "doc", "1AbCdEfGhIjKlMnOpQrStUv")
    assert not g.is_ref("C:/google/a.docx") and not g.is_ref("https://evil.test/docs.google.com/")
    r = asyncio.run(T.call("write_file", {"path": "google:a.txt", "content": "x"}))
    assert "office_create" in str(r)


def test_buscar_elige_o_pregunta(monkeypatch):
    conectado()
    f = lambda n, i="x": {"id": i, "name": n, "mimeType": g.MIME["doc"], "modifiedTime": "2026-12-28T10:00:00Z", "webViewLink": "https://docs.google.com/" + i}
    monkeypatch.setattr(g, "files", lambda n="", k="": [f("Carta", "1"), f("Carta larga", "2")])
    assert g.find("google:carta")["id"] == "1"
    with pytest.raises(g.GoogleError, match="varios"):
        g.find("google:car")
    monkeypatch.setattr(g, "files", lambda n="", k="": [])
    monkeypatch.setattr(g, "get", lambda i: f("Otra", i))
    monkeypatch.setattr(g, "authorize", lambda kind, fid, ab: ["elegido"])
    said = []
    assert g.find("google:Otra", said.append)["id"] == "elegido" and "Otra" in said[0]
    monkeypatch.setattr(g, "authorize", lambda *a: [])
    with pytest.raises(g.GoogleError, match="No se eligió"):
        g.find("google:Otra")


def test_sin_preparar_lo_dice_claro():
    assert "⚙ → GOOGLE" in office.office_create("google:Carta.docx", "hola")["error"]
    assert "⚙ → GOOGLE" in asyncio.run(we.office_edit("google:Carta", "corregir"))["error"]
    from utron_core.tools.coder_agent import list_dir, read_file
    assert "⚙ → GOOGLE" in read_file("google:Carta")["error"] and "⚙ → GOOGLE" in list_dir("google:")["error"]


def test_crear_sube_el_markdown(monkeypatch):
    conectado()
    up = []
    monkeypatch.setattr(g, "upload", lambda *a: (up.append(a), {"name": a[0], "webViewLink": "https://docs.google.com/x"})[1])
    r = office.office_create("google:Mi carta.docx", "# Hola")
    assert r["enlace"] and up == [("Mi carta", "doc", b"# Hola", "text/markdown")]
    assert "office_edit" in office.office_create("google:Mi carta.docx", "más", append=True)["error"]


# ---------------------------------------------------------------- simulador de texto
class Text:
    """Texto con formato por letra. Lo insertado hereda el formato de la letra anterior, como en Google."""

    def __init__(self, runs, base=0):
        self.c = [(ch, st) for t, st in runs for u in [t] for ch in u]
        self.base = base

    def _ix(self, at):                                             # posiciones UTF-16
        n = self.base
        for k, (ch, _) in enumerate(self.c):
            if n == at:
                return k
            n += len(ch.encode("utf-16-le")) // 2
        assert n == at, f"posición {at} fuera del texto o en mitad de un emoji"
        return len(self.c)

    def insert(self, at, text):
        k = self._ix(at)
        assert at < self.base + sum(len(c.encode("utf-16-le")) // 2 for c, _ in self.c), "Google no deja escribir tras el último salto"
        st = self.c[k - 1][1] if k and self.c[k - 1][0] != "\n" else self.c[k][1]
        self.c[k:k] = [(ch, st) for ch in text]

    def cut(self, a, z):
        i, j = self._ix(a), self._ix(z)
        assert i < j < len(self.c), "Google no deja borrar el último salto de línea ni rangos vacíos"
        del self.c[i:j]

    def style(self, a, z, st):
        i, j = self._ix(a), self._ix(z)
        assert i < j
        self.c[i:j] = [(ch, st) for ch, _ in self.c[i:j]]

    def __str__(self):
        out, last = "", {}
        for ch, st in self.c:
            if ch != "\n" and st != last:
                out += ("" if st.get("bold") == last.get("bold") else "*")
                last = st
            out += ch
        return out


B, N = {"bold": True}, {}


def doc(*pars):
    """[(estilo, [(texto, formato)…])] → respuesta de la API de Documentos + simulador."""
    at, content, runs = 1, [], []
    for named, bits in pars:
        start, els = at, []
        bits = bits[:-1] + [(bits[-1][0] + "\n", bits[-1][1])]
        for t, st in bits:
            n = len(t.encode("utf-16-le")) // 2
            els.append({"startIndex": at, "endIndex": at + n, "textRun": {"content": t, "textStyle": st}})
            at += n
            runs.append((t, st))
        content.append({"startIndex": start, "endIndex": at, "paragraph": {"elements": els, "paragraphStyle": {"namedStyleType": named}}})
    return {"documentId": "d", "revisionId": "r1", "tabs": [{"tabProperties": {"tabId": "t.0"}, "documentTab": {"body": {"content": content}}}]}, Text(runs, 1)


def play(text, reqs):
    for r in reqs:
        (kind, v), = r.items()
        if kind == "insertText":
            text.insert(v["location"]["index"] if "location" in v else v["insertionIndex"], v["text"])
        elif kind in ("deleteContentRange", "deleteText"):
            x = v.get("range") or v["textRange"]
            text.cut(x["startIndex"], x["endIndex"])
        elif kind == "updateTextStyle":
            x = v.get("range") or v["textRange"]
            text.style(x["startIndex"], x["endIndex"], v.get("textStyle", v.get("style")))
        else:
            assert kind == "updateParagraphStyle"
    return str(text)


async def nada(x):
    pass


def modificar(d, answer):
    async def ask(s, u, n=0):
        return answer
    return asyncio.run(we._modify(d, "x", ask, nada))


def test_documento_cambia_solo_lo_distinto():
    data, sim = doc(("HEADING_1", [("Título 😀 viejo", N)]), ("NORMAL_TEXT", [("Hola ", N), ("mundo", B), (" cruel y muy largo", N)]), ("NORMAL_TEXT", [("Fin", N)]))
    d = gd.GDoc(data)
    assert [p.source for p in d.pars] == ["Título 😀 viejo", "Hola <1>mundo</1> cruel y muy largo", "Fin"]
    r = modificar(d, "1| Título 😀 nuevo\n1+| Primero\n1+| Segundo\n2| Buenas <1>gente</1> cruel y muy largo\n3+| Último\n3| Final\nFIN")
    assert r["changed"] == 6 and not r["failed"]
    assert play(sim, d.requests()) == "Título 😀 nuevo\nPrimero\nSegundo\nBuenas *gente* cruel y muy largo\nFinal\nÚltimo\n"
    assert len(json.dumps(d.requests()[0])) < 300


def test_documento_borrar_y_reordenar():
    data, sim = doc(("NORMAL_TEXT", [("Sobra", N)]), ("NORMAL_TEXT", [("Un ", N), ("coche", B), (" rojo bonito", N)]), ("NORMAL_TEXT", [("Queda", N)]))
    d = gd.GDoc(data)
    modificar(d, "1| (borrar)\n2| A nice red <1>car</1>\n3| (borrar)\nFIN")
    assert play(sim, d.requests()) == "A nice red *car\n\n"          # el último párrafo solo se vacía: Google no deja quitarlo


def test_documento_tablas_notas_y_sugerencias():
    data, _ = doc(("NORMAL_TEXT", [("Antes", N)]))
    body = data["tabs"][0]["documentTab"]["body"]["content"]
    cell = {"content": [{"startIndex": 9, "endIndex": 15, "paragraph": {"elements": [{"startIndex": 9, "endIndex": 15, "textRun": {"content": "$45,0\n"}}]}}]}
    body.append({"startIndex": 7, "endIndex": 16, "table": {"tableRows": [{"tableCells": [cell]}]}})
    body.append({"startIndex": 16, "endIndex": 20, "paragraph": {"elements": [
        {"startIndex": 16, "endIndex": 18, "textRun": {"content": "ab"}}, {"startIndex": 18, "endIndex": 19, "footnoteReference": {}},
        {"startIndex": 19, "endIndex": 20, "textRun": {"content": "\n"}}]}})
    data["tabs"][0]["documentTab"]["headers"] = {"h1": {"content": [{"endIndex": 5, "paragraph": {"elements": [{"endIndex": 5, "textRun": {"content": "Cabe\n"}}]}}]}}
    d = gd.GDoc(data)
    assert [(p.source, p.where) for p in d.pars] == [("Antes", ""), ("$45,0", "tabla"), ("ab", ""), ("Cabe", "encabezado")]
    modificar(d, "2+| Tras la tabla\n4| Cabecera\nFIN")
    reqs = d.requests()
    assert {"insertText": {"location": {"tabId": "t.0", "index": 16}, "text": "Tras la tabla\n"}} in reqs
    assert any(r.get("insertText", {}).get("location", {}).get("segmentId") == "h1" for r in reqs)


def test_cambios_minimos_en_todas_las_posiciones():
    f = gd.GDoc({"documentId": "d", "tabs": []})
    words = ["", "a", "ab", "abc", "xbc", "abx", "xyz", "😀b", "a😀", "😁b", "aba", "abab", "ba"]
    for old in words[1:]:
        for new in words:
            sim = Text([("[", N), (old, B), ("]\n", N)], 1)
            if reqs := f.swap({}, 2, old, new):
                play(sim, reqs)
            assert str(sim) == (f"[*{new}*]\n" if new else "[]\n"), (old, new)


# ---------------------------------------------------------------- presentaciones
def deck():
    def shape(oid, kind, *lines):
        at, els = 0, []
        for ln in lines:
            n = len(ln) + 1
            els += [{"startIndex": at, "endIndex": at + n, "paragraphMarker": {}}, {"startIndex": at, "endIndex": at + n, "textRun": {"content": ln + "\n", "style": {}}}]
            at += n
        return {"objectId": oid, "shape": {"placeholder": {"type": kind}, "text": {"textElements": els}}}
    lay = lambda i, name, *ph: {"objectId": i, "layoutProperties": {"name": name}, "pageElements": [{"shape": {"placeholder": {"type": p}}} for p in ph]}
    slide = lambda i, *els: {"objectId": i, "pageElements": list(els), "slideProperties": {"notesPage": {"notesProperties": {"speakerNotesObjectId": f"n{i}"},
                                                                                                      "pageElements": [shape(f"n{i}", "BODY", f"nota {i}")]}}}
    return {"presentationId": "p", "layouts": [lay("L0", "TITLE", "CENTERED_TITLE"), lay("L1", "TITLE_AND_BODY", "TITLE", "BODY"), lay("L2", "TITLE_ONLY", "TITLE")],
            "slides": [slide("s1", shape("a", "TITLE", "Uno"), shape("b", "BODY", "punto a", "punto b")), slide("s2", shape("c", "TITLE", "Dos")), slide("s3", shape("d", "TITLE", "Tres"))]}


def test_presentacion_textos_y_diapositivas():
    from utron_core.tools import ppt_edit
    d = gd.GDeck(deck())
    assert [(p.source, p.where, p.slide) for p in d.pars][:4] == [("Uno", "", 1), ("punto a", "", 1), ("punto b", "", 1), ("nota s1", "notas", 1)]

    async def ask(s, u, n=0):
        return ("1+| primero\n2| punto A\n3| (borrar)\n(diapositiva nueva tras 1)\n# Nueva\n- **x** y\n  - z\nNotas: hola\n(fin de diapositiva)\n"
                "(mover diapositiva 3 tras 0)\n(borrar diapositiva 2)\n(diseño Ion)\nFIN")
    res = asyncio.run(ppt_edit.modify(d, "", ask, nada))
    sim = Text([("punto a\npunto b\n", N)])
    assert play(sim, [r for r in d.requests() if next(iter(r.values()))["objectId"] == "b"]) == "primero\npunto A\n\n"
    reqs, notes, bad = d.slide_requests(res["ops"])
    kinds = [next(iter(r)) for r in reqs]
    assert kinds[0] == "createSlide" and reqs[0]["createSlide"]["insertionIndex"] == 1 and reqs[0]["createSlide"]["slideLayoutReference"] == {"layoutId": "L1"}
    assert {"updateSlidesPosition": {"slideObjectIds": ["s3"], "insertionIndex": 0}} in reqs and {"deleteObject": {"objectId": "s2"}} in reqs
    assert list(notes.values()) == ["hola"] and "tema" in bad[0]
    text = next(r["insertText"]["text"] for r in reqs if r.get("insertText", {}).get("objectId", "").endswith("BODY"))
    assert text == "x y\n\tz" and "createParagraphBullets" in kinds


# ---------------------------------------------------------------- hojas
def hoja(rows, locale="es_MX"):
    data = []
    for r in rows:
        vals = []
        for v in r:
            if v is None:
                vals.append({})
            elif isinstance(v, str) and v.startswith("="):
                vals.append({"userEnteredValue": {"formulaValue": v}, "effectiveValue": {"errorValue": {}} if "MAL" in v else {"numberValue": 1}, "formattedValue": "#REF!" if "MAL" in v else "1"})
            else:
                vals.append({"userEnteredValue": {"stringValue" if isinstance(v, str) else "numberValue": v}, "formattedValue": str(v)})
        data.append({"values": vals})
    return {"properties": {"locale": locale}, "sheets": [{"properties": {"title": "Gastos", "sheetId": 7, "gridProperties": {"rowCount": 10, "columnCount": 3}}, "data": [{"rowData": data}]}]}


def test_formulas_segun_el_pais():
    assert gd.localize('=IF(A1>0.5,"a,b;c",SUM(A1:A2))', "es_ES", True) == '=IF(A1>0,5;"a,b;c";SUM(A1:A2))'
    assert gd.localize('=IF(A1>0,5;"a,b;c";2)', "es_ES", False) == '=IF(A1>0.5,"a,b;c",2)'
    assert gd.localize("=SUM(A1,B1)", "es_DO", True) == "=SUM(A1,B1)"


def test_ordenes_a_peticiones():
    s = gd.Sheets({"id": "h", "name": "n"})
    s.info = hoja([["Mes", "V"], ["Ene", 5]])
    ops, bad, _ = xe.parse_ops("HOJA gastos\nB12 = $5\nC2:C3 = =B2*2\nINSERTAR FILA 2\nORDENAR A1:C9 por B desc\nFORMATO B:B moneda, negrita, fondo amarillo\n"
                               "GRAFICO barras A1:B3 Hola\nHOJA NUEVA Dos\nA1 = x\nFIN")
    r = s.build(ops)
    kinds = [next(iter(x)) for x in r]
    assert not bad and kinds == ["appendDimension", "repeatCell", "copyPaste", "repeatCell", "repeatCell", "insertDimension", "sortRange", "repeatCell",
                                 "appendDimension", "addChart", "addSheet", "repeatCell"]
    assert r[0]["appendDimension"]["length"] == 2 and r[4]["repeatCell"]["cell"] == {"userEnteredValue": {"formulaValue": "=B2*2"}}
    assert r[6]["sortRange"]["range"]["startRowIndex"] == 1 and r[6]["sortRange"]["sortSpecs"] == [{"dimensionIndex": 1, "sortOrder": "DESCENDING"}]
    assert r[-1]["repeatCell"]["range"]["sheetId"] == r[-2]["addSheet"]["properties"]["sheetId"]
    with pytest.raises(g.GoogleError, match="Gastos"):
        s.build(xe.parse_ops("HOJA Nada\nA1 = 1\nFIN")[0])


def test_hoja_se_ensaya_en_una_copia(monkeypatch):
    conectado()
    log, state = [], {"after": hoja([["Mes", "=MAL"]])}

    def call(method, url, **kw):
        log.append((method, re.sub(r"https://[^/]+", "", url)))
        if url.endswith("/copy"):
            return {"id": "copia"}
        if "/copia" in url and method == "GET":
            return state["after"]
        return hoja([["Mes", 5]]) if method == "GET" and "values" not in url else {}
    monkeypatch.setattr(g, "call", call)
    s = gd.Sheets({"id": "real", "name": "n"})

    async def ask(*a):
        return "B1 = 6\nFIN"
    r = asyncio.run(xe.edit(s, "modificar", "x", ask, nada))
    assert "queda como estaba" in r["error"] and ("POST", "/v4/spreadsheets/real:batchUpdate") not in log and log[-1] == ("DELETE", "/drive/v3/files/copia")
    state["after"] = hoja([["Mes", 6]])
    r = asyncio.run(xe.edit(s, "modificar", "x", ask, nada))
    assert r["changed"] == 1 and "5 → 6" in r["examples"][0] and ("POST", "/v4/spreadsheets/real:batchUpdate") in log


def test_traducir_trabaja_en_una_copia_y_la_quita_si_falla(monkeypatch):
    from utron_core.core.brain import brain
    conectado()
    data, _ = doc(("NORMAL_TEXT", [("Hola", N)]))
    gone, sent = [], []
    monkeypatch.setattr(g, "find", lambda *a: {"id": "o", "name": "Carta", "mimeType": g.MIME["doc"], "webViewLink": "u"})
    monkeypatch.setattr(g, "copy", lambda i, n: {"id": "c", "name": n, "mimeType": g.MIME["doc"], "webViewLink": "v"})
    monkeypatch.setattr(g, "remove_own_copy", gone.append)
    monkeypatch.setattr(g, "call", lambda m, u, **k: data if m == "GET" else (sent.append((u, k["json"])), {})[1])

    async def ask(*a):
        return "1| Hello"
    monkeypatch.setattr(brain, "ask", ask)
    r = asyncio.run(we.office_edit("google:Carta", "traducir", "al inglés"))
    assert r["guardado_en_google"] == "Carta (traducido)" and sent[0][0].endswith("d:batchUpdate") and sent[0][1]["writeControl"] == {"requiredRevisionId": "r1"} and not gone

    async def stop(*a):
        raise InterruptedError
    monkeypatch.setattr(brain, "ask", stop)
    assert asyncio.run(we.office_edit("google:Carta", "traducir", "al inglés"))["cancelled"] and gone == ["c"]
