"""Corregir, traducir y modificar documentos de Word: el formato se conserva y nada se queda atrás en silencio."""
import asyncio
import re
import zipfile

import pytest

from utron_core.tools import word, word_edit as we

NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def run(text, pr=""):
    return f'<w:r>{f"<w:rPr>{pr}</w:rPr>" if pr else ""}<w:t xml:space="preserve">{text}</w:t></w:r>'


def par(*runs, style=""):
    return f'<w:p>{f"""<w:pPr><w:pStyle w:val="{style}"/></w:pPr>""" if style else ""}{"".join(runs)}</w:p>'


def make(path, *pars, extra=None):
    body = f'<w:document {NS}><w:body>{"".join(pars)}<w:sectPr/></w:body></w:document>'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", '<?xml version="1.0" encoding="UTF-8"?>' + body)
        z.writestr("word/media/foto.png", b"\x89PNG")
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return path


def xml(path, part="word/document.xml"):
    with zipfile.ZipFile(path) as z:
        return z.read(part).decode("utf-8")


class Fake:
    """Modelo simulado: aplica `f` a cada párrafo que recibe."""
    def __init__(self, f):
        self.f, self.calls = f, []

    async def ask(self, system, user, max_tokens=0):
        self.calls.append((system, user))
        out = [f"{m[1]}| {t}" for m in re.finditer(r"^(\d+)\| (.*)$", user.split("Párrafos:\n")[-1], re.M)
               if (t := self.f(m[2], len(self.calls))) is not None]
        return "\n".join(out)


@pytest.fixture
def edit(tmp_path, monkeypatch):
    from utron_core.core import paths
    from utron_core.core.brain import brain
    opened = []
    monkeypatch.setattr(paths, "writable_check", lambda p: None)
    monkeypatch.setattr(we, "_open", opened.append)
    monkeypatch.setattr(we, "mark_own", lambda p: None)
    monkeypatch.setattr(we, "backup_version", lambda p: "copia.docx")
    monkeypatch.setattr(word, "_is_open", lambda p: False)

    def go(path, action, task, ask, **kw):
        monkeypatch.setattr(brain, "ask", ask)
        r = asyncio.run(we.office_edit(str(path), action, task, **kw))
        r["_opened"] = opened
        return r
    return go


def test_fragmentos_iguales_se_unen_y_los_distintos_se_marcan(tmp_path):
    p = make(tmp_path / "a.docx", par(run("Ho"), run("la", '<w:lang w:val="es-ES"/>'), run(" "), run("mundo", "<w:b/>"), run(" cruel y largo")))
    d = we.Doc(p)
    assert d.pars[0].source == "Hola <1>mundo</1> cruel y largo"


def test_traducir_conserva_negrita_imagenes_y_deja_el_original(tmp_path, edit):
    p = make(tmp_path / "carta.docx", par(run("Título"), style="Ttulo1"), par(run("Un "), run("coche rojo", "<w:b/>"), run(" pasa por la calle")), par(run("2026")),
             extra={"word/header1.xml": f'<w:hdr {NS}>{par(run("Cabecera"))}</w:hdr>',
                    "word/styles.xml": f'<w:styles {NS}><w:docDefaults><w:rPrDefault><w:rPr><w:lang w:val="es-ES"/></w:rPr></w:rPrDefault></w:docDefaults></w:styles>'})
    before = p.read_bytes()
    table = {"Título": "Title", "Cabecera": "Header", "Un <1>coche rojo</1> pasa por la calle": "A <1>red car</1> goes down the street"}
    r = edit(p, "traducir", "al inglés", Fake(lambda t, n: table[t]).ask)
    out = tmp_path / "carta_traducido.docx"
    assert r["guardado"] == str(out) and r["cambios"] == 3 and "sin_hacer" not in r and r["_opened"] == [out]
    x = xml(out)
    assert "<w:b/></w:rPr><w:t xml:space=\"preserve\">red car</w:t>" in x and "goes down" in x and "2026" in x and "Ttulo1" in x
    assert "Header" in xml(out, "word/header1.xml") and "en-US" in xml(out, "word/styles.xml")
    assert zipfile.ZipFile(out).read("word/media/foto.png") == b"\x89PNG" and p.read_bytes() == before


def test_si_cambia_el_orden_la_negrita_va_con_su_palabra(tmp_path):
    p = make(tmp_path / "a.docx", par(run("the "), run("red", "<w:b/>"), run(" and "), run("old", "<w:i/>"), run(" car of my father")))
    d = we.Doc(p)
    assert d.pars[0].apply("el coche <2>viejo</2> y <1>rojo</1> de mi padre")
    d.save(tmp_path / "b.docx")
    q = we.Doc(tmp_path / "b.docx").pars[0]
    assert q.plain == "el coche viejo y rojo de mi padre"
    assert re.search(r"<w:i/></w:rPr><w:t[^>]*>viejo", xml(tmp_path / "b.docx")) and re.search(r"<w:b/></w:rPr><w:t[^>]*>rojo", xml(tmp_path / "b.docx"))


def test_una_nota_al_pie_no_se_pierde(tmp_path):
    p = make(tmp_path / "a.docx", par(run("Dato importante"), '<w:r><w:footnoteReference w:id="1"/></w:r>', run(" del informe anual")))
    q = we.Doc(p).pars[0]
    assert q.source == "Dato importante[[1]] del informe anual"
    assert not q.fits("Key fact of the annual report") and q.fits("Key fact[[1]] of the annual report")


def test_los_campos_automaticos_no_se_tocan(tmp_path):
    f = lambda k: f'<w:r><w:fldChar w:fldCharType="{k}"/></w:r>'
    p = make(tmp_path / "a.docx", par(run("Página "), f("begin"), '<w:r><w:instrText>PAGE</w:instrText></w:r>', f("separate"), run("7"), f("end"), run(" de hoy")))
    assert we.Doc(p).pars[0].source == "Página [[1]] de hoy"


def test_lo_que_falta_se_reintenta_y_lo_que_no_sale_se_dice(tmp_path, edit):
    p = make(tmp_path / "a.docx", par(run("primera frase")), par(run("segunda frase")), par(run("tercera frase")))
    f = Fake(lambda t, n: None if t.startswith("tercera") or (t.startswith("segunda") and n == 1) else t.upper())
    r = edit(p, "traducir", "al inglés", f.ask)
    x = xml(tmp_path / "a_traducido.docx")
    assert "PRIMERA" in x and "SEGUNDA" in x and "tercera frase" in x
    assert r["sin_hacer"] == ["tercera frase"] and r["sin_hacer_total"] == 1


def test_corregir_cambia_el_original_con_copia_y_rechaza_inventos(tmp_path, edit):
    p = make(tmp_path / "a.docx", par(run("El arbol esta en la montaña mas alta")), par(run("Este otro parrafo habla de barcos")))
    r = edit(p, "corregir", "", Fake(lambda t, n: "El árbol está en la montaña más alta" if "arbol" in t else "Receta de tarta de manzana con canela").ask)
    x = xml(p)
    assert "árbol está" in x and "barcos" in x and r["version_anterior"] == "copia.docx" and r["sin_hacer_total"] == 1


def test_sin_errores_no_se_guarda_nada(tmp_path, edit):
    p = make(tmp_path / "a.docx", par(run("Todo bien escrito aquí")))
    assert edit(p, "corregir", "", Fake(lambda t, n: t).ask).get("sin_cambios")


def reply(*texts):
    left = list(texts)

    async def ask(system, user, max_tokens=0):
        return left.pop(0)
    return ask


def test_modificar_sustituye_borra_y_anade(tmp_path, edit):
    p = make(tmp_path / "a.docx", par(run("Contrato"), style="Heading1"), par(run("Fecha: 1 de enero", "<w:i/>")), par(run("Sobra")), par(run("Firma")))
    r = edit(p, "modificar", "…", reply("2| Fecha: 3 de enero\n3| (borrar)\n1+| Cláusula nueva\n1+| Otra más\nFIN"))
    d = we.Doc(p)
    assert [q.plain for q in d.pars] == ["Contrato", "Cláusula nueva", "Otra más", "Fecha: 3 de enero", "Firma"]
    assert not d.pars[1].is_heading() and r["cambios"] == 4


def test_anadir_al_final_no_cae_en_el_encabezado_ni_en_la_tabla(tmp_path, edit):
    p = make(tmp_path / "a.docx", par(run("Texto normal")), f"<w:tbl><w:tr><w:tc>{par(run('Celda'))}</w:tc></w:tr></w:tbl>", par(),
             extra={"word/header1.xml": f'<w:hdr {NS}>{par(run("Cabecera"))}</w:hdr>'})
    seen = []

    async def ask(system, user, max_tokens=0):
        seen.append(user)
        return "2+| Cierre\nFIN"
    edit(p, "modificar", "añade un cierre al final", ask)
    assert "Su texto termina en el 2." in seen[0] and "2 [tabla]| Celda" in seen[0] and "3 [encabezado]| Cabecera" in seen[0]
    assert re.search(r"</w:tbl><w:p[ >].*Cierre", xml(p), re.S)


def test_modificar_respuesta_cortada_no_se_aplica(tmp_path, edit):
    p = make(tmp_path / "a.docx", par(run("Uno")), par(run("Dos")))
    r = edit(p, "modificar", "…", reply("1| Un", "1| U"))
    assert r["sin_cambios"] and r["sin_hacer_total"] == 1 and "Uno" in xml(p)


def test_no_se_vacia_una_celda_de_tabla(tmp_path):
    p = make(tmp_path / "a.docx", f"<w:tbl><w:tr><w:tc>{par(run('Celda'))}</w:tc></w:tr></w:tbl>")
    d = we.Doc(p)
    d.pars[0].delete()
    d.save(p)
    assert "<w:tc><w:p>" in xml(p) and "Celda" not in xml(p)


def test_interrumpir_deja_el_original_intacto(tmp_path, edit):
    p = make(tmp_path / "a.docx", par(run("Uno dos tres")))
    before = p.read_bytes()

    async def ask(*a):
        raise InterruptedError
    assert edit(p, "corregir", "", ask)["cancelled"] and p.read_bytes() == before


def test_si_el_senor_lo_guarda_mientras_tanto_no_se_pisa(tmp_path, edit):
    import os
    p = make(tmp_path / "a.docx", par(run("El arbol verde")))

    async def ask(*a):
        os.utime(p, ns=(1, 1))
        return "1| El árbol verde"
    r = edit(p, "corregir", "", ask)
    assert r["guardado"].endswith("a_corregido.docx") and "arbol" in xml(p) and "nota" in r


def test_errores_claros_y_permiso(tmp_path, edit):
    ask = reply("")
    make(tmp_path / "informe.docx", par(run("x")))
    assert "informe.docx" in edit(tmp_path / "infrme.docx", "corregir", "", ask)["error"]
    (tmp_path / "mal.docx").write_bytes(b"nada")
    assert "dañado" in edit(tmp_path / "mal.docx", "corregir", "", ask)["error"]
    assert "Falta task" in edit(tmp_path / "informe.docx", "traducir", "", ask)["error"]
    make(tmp_path / "otro.docx", par(run("y")))
    assert "otro.docx" in we._guard({"path": str(tmp_path / "informe.docx"), "save_as": "otro.docx"})
    assert we._guard({"path": str(tmp_path / "informe.docx")}) is None


def test_read_file_lee_documentos_de_word(tmp_path):
    from utron_core.tools.coder_agent import read_file
    make(tmp_path / "a.docx", par(run("Hola")), par(run("Adiós")))
    assert "Adiós" in read_file(str(tmp_path / "a.docx"))["content"]


def test_preguntar_al_motor_se_corta_con_una_orden_nueva(brain_mock=None):
    from utron_core.config import Engine
    from utron_core.core.brain import NeuralRouter

    async def go():
        async def slow(reader, writer):
            await reader.read(10)
            await asyncio.sleep(20)
        srv = await asyncio.start_server(slow, "127.0.0.1", 0)
        b = NeuralRouter()
        b.active = Engine("mock", "Local", f"http://127.0.0.1:{srv.sockets[0].getsockname()[1]}/v1", "m")
        asyncio.get_running_loop().call_later(0.3, lambda: setattr(b, "_abort", True))
        with pytest.raises(InterruptedError):
            await asyncio.wait_for(b.ask("s", "u"), 5)
        srv.close()
    asyncio.run(go())
