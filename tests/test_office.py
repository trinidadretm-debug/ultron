"""Excel y PowerPoint: conversión del texto, fórmulas, órdenes de edición y habilidades incluidas (sin abrir Office)."""
import asyncio
import json
import zipfile

import pytest

from utron_core import tools as T
from utron_core.tools import excel_edit as xe, office as o, ppt_edit as pe, skills, word, word_edit as we


def formulas(md):
    job, _ = o._excel_job(o.sheets(md))
    return {f"{s['name']}!{o.col_letter(c[1])}{c[0]}": c[3] for s in job for c in s["cells"] if c[2] == "f"}, job


# ---------------------------------------------------------------- crear hojas
@pytest.mark.parametrize("text,kind,value,fmt", [
    ("$1,200", "n", 1200, '"$"#,##0.00'), ("-RD$50.5", "n", -50.5, '"RD$"#,##0.00'), ("15%", "n", 0.15, "0%"), ("4,5", "n", 4.5, "#,##0.00"),
    ("4,500", "n", 4500, "#,##0"), ("2026-12-28", "n", 46384, "dd/mm/yyyy"), ("31/02/2026", "s", "31/02/2026", None), ("007", "s", "007", None),
    ("1234567890123456", "s", "1234567890123456", None), ("**Total**", "s", "Total", None), ("`=B2*2`", "f", "=B2*2", None), ("**$50**", "n", 50, '"$"#,##0.00'),
    ("=SUMA(A1;\"a;b\")", "f", "=SUM(A1,\"a;b\")", None), ("", "", "", None)])
def test_celdas(text, kind, value, fmt):
    c = o.cell(text)
    assert (c["k"], c["v"], c.get("f")) == (kind, value, fmt)


def test_formulas_por_nombre_tambien_entre_hojas():
    f, _ = formulas("## Ing\n| C | Monto |\n|--|--|\n| Sal | $5 |\n| Extra | $2 |\n| Total ingresos | =SUM(ARRIBA) |\n"
                    "## Los gastos\n| C | Monto | Doble |\n|--|--|--|\n| Luz | $1 | =[@Monto]*2 |\n| Total gastos | =SUM(ARRIBA) | |\n"
                    "## Fin\n| C | Valor |\n|--|--|\n| Queda | ={Total ingresos}-{Total gastos;Monto} |")
    assert f == {"Ing!B4": "=SUM(B2:B3)", "Los gastos!C2": "=B2*2", "Los gastos!B3": "=SUM(B2:B2)", "Fin!B2": "='Ing'!B4-'Los gastos'!B3"}
    with pytest.raises(ValueError, match="Precio"):
        formulas("| A | B |\n|--|--|\n| x | =[@Precio]*2 |")


def test_desfase_de_filas_se_corrige_y_los_acumulados_no():
    f, job = formulas("| C | P | R | D |\n|--|--|--|--|\n| ING | | | |\n| Sal | 5 | 5 | =C2-B2 |\n| Ex | 1 | 1 | =C3-B3 |\n| T | =SUM(B2:B3) | 1 | =C4-B4 |\n[gráfico barras A1:C4 x]")
    assert f["Hoja1!D3"] == "=C3-B3" and f["Hoja1!B5"] == "=SUM(B3:B4)" and job[0]["charts"][0]["range"] == "A1:C5"
    f, _ = formulas("| N | V | S |\n|--|--|--|\n| 1 | 5 | =B2 |\n| =A2+1 | 6 | =C2+B3 |\n| =A3+1 | 6 | =C3+B4 |")
    assert f["Hoja1!A3"] == "=A2+1" and f["Hoja1!C4"] == "=C3+B4"


def test_hojas_con_nombres_validos_y_csv():
    s = o.sheets("## Hoja: A/B\n| a | b |\n|--|--|\n| 1 | 2 |\n## a b\n| a | b |\n|--|--|\n| 1 | 2 |\nnota")
    assert [x["name"] for x in s] == ["A B", "a b 2"] and s[1]["notes"] == ["nota"]
    assert len(o.sheets("a,b\n1,2\n3,4")[0]["tables"][0]) == 3


# ---------------------------------------------------------------- presentaciones
def test_diapositivas():
    theme, s = o.slides("Diseño: Ion\n# Portada\nAutor\n# Uno\n- a\n  - **b**\nNotas: decir algo\n- más\n# Tabla\n- x\n| A | B |\n|--|--|\n| 1 |\n")
    assert theme == "Ion" and [x["title"] for x in s] == ["Portada", "Uno", "Tabla", "Tabla"] and s[0]["cover"] and not s[1]["cover"]
    assert [b["l"] for b in s[1]["body"]] == [1, 2] and s[1]["notes"] == "decir algo\rmás" and s[3]["table"] == [["A", "B"], ["1", ""]]


def test_demasiado_texto_se_reparte():
    _, s = o.slides("# T\n" + "\n".join(f"- punto {i}" for i in range(20)))
    assert [len(x["body"]) for x in s] == [8, 8, 4] and {x["title"] for x in s} == {"T"}


def test_crear_pide_permiso_y_avisa(tmp_path, monkeypatch):
    import utron_core.core.paths as paths
    monkeypatch.setattr(paths, "writable_check", lambda p: None)
    monkeypatch.setattr(o, "mark_own", lambda p: None)
    monkeypatch.setattr(word, "installed", lambda app="Word": app != "PowerPoint")

    def fake(job, limit, script=""):
        (tmp_path / "v.xlsx").write_bytes(b"x")
        return 0, "HOJA=V\r\nVALOR=V!B3|$3\r\nMAL=V!C1|=X()|da #¿NOMBRE?\r\n", ""
    monkeypatch.setattr(word, "_run", fake)
    r = o.office_create(str(tmp_path / "v.xls"), "| a | b |\n|--|--|\n| 1 | 2 |")
    assert r["guardado"].endswith("v.xlsx") and r["resultados"] == ["V!B3|$3"] and "office_edit" in r["siguiente"]
    assert "v.xlsx" in o._guard({"path": str(tmp_path / "v.xlsx")})
    assert "tabla Markdown" in o.office_create(str(tmp_path / "w.xlsx"), "")["error"]
    assert "PowerPoint no está instalado" in o.office_create(str(tmp_path / "p.pptx"), "# a")["error"]


# ---------------------------------------------------------------- editar Excel
def test_ordenes_de_excel():
    ops, bad, done = xe.parse_ops("HOJA Ventas\nD8:D9 = =C2/$C$16\nINSERTAR FILA 5\nBORRAR COLUMNA C\nFORMATO B2:B9 moneda, negrita, fondo amarillo\n"
                                  "ORDENAR A3:E20 por B desc\nGRAFICO barras A1:B4 Hola\nBORRAR HOJA Vieja\ncualquier cosa\nFIN")
    assert [x["op"] for x in ops] == ["sheet", "set", "insrow", "delcol", "format", "sort", "chart", "delsheet"] and done and bad == ["cualquier cosa"]
    assert ops[1]["v"] == "=C8/$C$16" and ops[5]["by"] == "B3" and ops[5]["desc"] and ops[4]["bold"]
    assert xe.parse_ops("D3:D9 = =D2+1")[0][0]["v"] == "=D2+1" and not xe.parse_ops("B1 = 2")[2]


DUMP = "\n".join(json.dumps(x) for x in (["H", 1, "Ventas", False, 0], ["C", 1, 1, 1, "s", "Mes", ""], ["C", 1, 2, 1, "s", "Enero", ""],
                                        ["C", 1, 2, 2, "n", "5", ""], ["C", 1, 3, 2, "f", '=COUNTIF(A1:A2,"Enero")', "1"]))


@pytest.fixture
def excel(tmp_path, monkeypatch):
    """Excel simulado: `out` es lo que contesta a cada aplicación de órdenes."""
    jobs, out = [], ["HECHO=1"]

    def fake(job, limit, script=""):
        if script is xe._PS_DUMP:
            return 0, DUMP, ""
        jobs.append(job["ops"])
        return 0, out.pop(0) if len(out) > 1 else out[0], ""
    monkeypatch.setattr(word, "_run", fake)
    f = tmp_path / "a.xlsx"
    f.write_bytes(b"x")

    async def nada(x):
        pass

    def go(action, *replies):
        rs, asked = list(replies), []

        async def ask(s, u, n=0):
            asked.append(u)
            return rs.pop(0)
        return asyncio.run(xe.edit(xe.Local(f), action, "x", ask, nada)), asked
    return go, jobs, out


def test_traducir_cambia_tambien_los_textos_de_las_formulas(excel):
    go, jobs, _ = excel
    r, _ = go("traducir", "1| Month\n2| January\n3| Sales")
    assert r["changed"] == 3
    assert ("=COUNTIF(A1:A2,\"January\")" in [x.get("v") for x in jobs[0]]) and jobs[0][-1]["op"] == "rename" and jobs[0][-1]["a"] == "Sales"


def test_modificar_reintenta_y_si_no_sale_no_cambia_nada(excel):
    go, jobs, out = excel
    out[:] = ["MAL=Ventas!B1|=A1*2 da #¡VALOR!\nHECHO=1", "CAMBIO=Ventas!B2 (fila «Enero»): 5 → 6\nHECHO=1"]
    r, asked = go("modificar", "B1 = =A1*2\nFIN", "B2 = 6\nFIN")
    assert "#¡VALOR!" in asked[1] and r["examples"] == ["Ventas!B2 (fila «Enero»): 5 → 6"]
    out[:] = ["FALLO=x|no\nHECHO=1"]
    assert "queda como estaba" in go("modificar", *["B2 = 6\nFIN"] * 3)[0]["error"]
    r, _ = go("modificar", "NO: no hay ninguna fila de luz")
    assert "Enero" in r["error"] and "luz" in r["error"]


def test_leer_un_libro(tmp_path):
    from utron_core.tools.coder_agent import read_file
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    with zipfile.ZipFile(tmp_path / "a.xlsx", "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns}><sheets><sheet name="Uno" sheetId="1" r:id="r1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/sharedStrings.xml", f"<sst {ns}><si><t>Hola</t></si></sst>")
        z.writestr("xl/styles.xml", f'<styleSheet {ns}><cellXfs><xf numFmtId="0"/><xf numFmtId="14"/></cellXfs></styleSheet>')
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" s="1"><v>46384</v></c>'
                                               '<c r="C1"><f>B1+1</f><v>46385</v></c></row></sheetData></worksheet>')
    assert "1| A=Hola | B=2026-12-28 | C=46385 (=B1+1)" in read_file(str(tmp_path / "a.xlsx"))["content"]


# ---------------------------------------------------------------- editar PowerPoint
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def deck(path, *slides):
    """Cada diapositiva: (título, [párrafos en XML])."""
    with zipfile.ZipFile(path, "w") as z:
        ids = "".join(f'<p:sldId id="{256 + i}" r:id="r{i}"/>' for i in range(len(slides)))
        z.writestr("ppt/presentation.xml", f"<p:presentation {A}><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>")
        z.writestr("ppt/_rels/presentation.xml.rels", "<Relationships>" + "".join(
            f'<Relationship Id="r{i}" Type="x/slide" Target="slides/slide{9 - i}.xml"/>' for i in range(len(slides))) + "</Relationships>")
        for i, (title, body) in enumerate(slides):
            z.writestr(f"ppt/slides/slide{9 - i}.xml", f'<p:sld {A}><p:sp><p:nvPr><p:ph type="title"/></p:nvPr><p:txBody>{ap(title)}</p:txBody></p:sp>'
                                                       f"<p:sp><p:txBody>{''.join(body)}</p:txBody></p:sp></p:sld>")
    return path


def ap(text, attrs='lang="es-ES" dirty="0"'):
    return f"<a:p><a:r><a:rPr {attrs}/><a:t>{text}</a:t></a:r></a:p>"


@pytest.fixture
def ppt(tmp_path, monkeypatch):
    from utron_core.core import paths
    from utron_core.core.brain import brain
    ran = []
    monkeypatch.setattr(paths, "writable_check", lambda p: None)
    monkeypatch.setattr(we, "_open", lambda p: None)
    monkeypatch.setattr(we, "mark_own", lambda p: None)
    monkeypatch.setattr(we, "backup_version", lambda p: "copia.pptx")
    monkeypatch.setattr(word, "_is_open", lambda p: False)
    monkeypatch.setattr(word, "installed", lambda app="Word": True)
    monkeypatch.setattr(word, "_run", lambda job, limit, script="": (ran.append(job["ops"]), (0, "HECHO=2", ""))[1])

    def go(path, action, answer):
        async def ask(s, u, n=0):
            return answer
        monkeypatch.setattr(brain, "ask", ask)
        return asyncio.run(we.office_edit(str(path), action, "al inglés"))
    return go, ran


def test_traducir_una_presentacion_en_su_orden(tmp_path, ppt):
    go, _ = ppt
    mixed = '<a:p><a:r><a:rPr lang="es-ES"/><a:t>Este es un </a:t></a:r><a:r><a:rPr lang="es-ES" b="1"/><a:t>dato</a:t></a:r></a:p>'
    f = deck(tmp_path / "p.pptx", ("Primera", [mixed]), ("Segunda", [ap("$45")]))
    assert pe.Deck(f).pars[1].source == "Este es un <1>dato</1>"
    r = go(f, "traducir", "1| First\n2| This is a <1>fact</1>\n3| Second")
    text = pe.plain(tmp_path / "p_traducido.pptx")
    assert r["cambios"] == 3 and text == "## Diapositiva 1\nFirst\nThis is a fact\n## Diapositiva 2\nSecond\n$45"
    x = zipfile.ZipFile(tmp_path / "p_traducido.pptx").read("ppt/slides/slide9.xml").decode()
    assert 'b="1"' in x and 'lang="en-US"' in x and "xml:space" not in x


def test_modificar_textos_y_diapositivas(tmp_path, ppt):
    go, ran = ppt
    f = deck(tmp_path / "p.pptx", ("Uno", [ap("a"), ap("b")]), ("Dos", [ap("$45")]))
    r = go(f, "modificar", "1+| primero\n3| (borrar)\n5| $60\n(diapositiva nueva tras 1)\n# Tres\n- x\n(fin de diapositiva)\n(borrar diapositiva 2)\n(diseño Ion)\nFIN")
    assert pe.plain(f) == "## Diapositiva 1\nUno\nprimero\na\n## Diapositiva 2\nDos\n$60" and r["version_anterior"] == "copia.pptx"
    assert [(x["op"], x.get("n")) for x in ran[0]] == [("new", 1), ("delete", 2), ("theme", None)] and ran[0][0]["slides"][0]["title"] == "Tres"


# ---------------------------------------------------------------- habilidades incluidas
def test_habilidades_propias(tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "DIR", tmp_path / "habilidades")
    assert set(skills.builtin()) == {"word", "excel", "powerpoint", "google"} and skills.installed() == {} and skills.prompt_note() == ""
    for name in ("word", "XLSX", "presentación"):
        text = skills.skill_use(name)
        assert "office_create" in text and "office_edit" in text and "terceros" not in text and "\n---\nname" not in text and "Continúa" not in text
    assert "no está instalada" in skills.skill_remove("excel")["error"] and "error" in skills.skill_use("excel", "../word/SKILL.md")
    assert {"word", "excel", "powerpoint"} <= {x["nombre"] for x in skills.skill_use()["instaladas"]}
    d = skills.DIR / "pptx-pro"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("x")
    (d / skills.META).write_text('{"id": "a/b/pptx-pro"}')
    assert "pptx-pro" in skills.skill_use("powerpoint") and "pptx-pro" in skills.prompt_note()


def test_las_herramientas_se_registran():
    T.load_all()
    assert {"office_create", "office_edit"} <= set(T.REGISTRY) and not {"word_document", "word_edit"} & set(T.REGISTRY)
