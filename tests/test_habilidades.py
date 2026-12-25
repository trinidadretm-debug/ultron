"""Habilidades de terceros (catálogo de vercel-labs/skills): búsqueda, confirmación, instalación, uso y permisos."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from utron_core import tools
from utron_core.core import persona
from utron_core.core.events import hub
from utron_core.tools import skills

tools.load_all()

SKILL_MD = "---\nname: pdf\ndescription: >\n  Fill PDF forms\n  and merge files.\n---\n\n# PDF\nPaso 1: abre el PDF.\n"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def web(monkeypatch, tmp_path):
    """Catálogo simulado y carpeta de habilidades vacía. web.files / web.hits / web.fail cambian las respuestas."""
    class Web:
        files = [{"path": "SKILL.md", "contents": SKILL_MD}, {"path": "scripts/fill.py", "contents": "print('hola')\r\n"},
                 {"path": "REFERENCE.md", "contents": "referencia"}]
        hits = [{"id": "anthropics/skills/pdf", "name": "pdf", "installs": 5000},
                {"id": "raro/repo/pdf-x", "name": "pdf-x", "installs": 3},
                {"id": "raro/repo/copia", "name": "copia", "installs": 3, "isDuplicate": True},
                {"id": "open.example.cn/otro", "name": "otro", "installs": 9}]
        fail = None
        status = 200
        urls: list = []

    w = Web()
    w.urls = []

    def get(url, params=None, **_):
        w.urls.append((url, params))
        if w.fail:
            raise w.fail
        req = httpx.Request("GET", url)
        if w.status != 200:
            return httpx.Response(w.status, request=req, json={"error": "x"})
        if "/api/search" in url:
            return httpx.Response(200, request=req, json={"skills": w.hits})
        if "/api/download/" in url:
            return httpx.Response(200, request=req, json={"files": w.files, "hash": "abc"})
        if "/tele/audit" in url:
            return httpx.Response(200, request=req, json={params["skills"]: {"ath": {"risk": "safe"}, "snyk": {"risk": "high"}}})
        return httpx.Response(200, request=req, text='<meta name="description" content="Fill &amp; merge PDFs"/>')
    monkeypatch.setattr(skills.httpx, "get", get)
    monkeypatch.setattr(skills, "DIR", tmp_path / "habilidades")
    tools.DENIED.clear()
    return w


@pytest.fixture
def señor(monkeypatch):
    """Respuesta del señor a los avisos; guarda lo que se le enseñó."""
    class S:
        ok = True
        avisos: list = []
    s = S()
    s.avisos = []

    async def confirm(command, reason=""):
        s.avisos.append((command, reason))
        return s.ok
    monkeypatch.setattr(hub, "confirm", confirm)
    return s


def _instala(name="anthropics/skills/pdf"):
    return run(tools.call("skill_install", {"name": name}))


def test_buscar_enseña_nombre_origen_y_que_hace(web):
    r = run(tools.call("skill_search", {"query": "pdf forms"}))["resultados"]
    assert [x["id"] for x in r] == ["anthropics/skills/pdf", "raro/repo/pdf-x"]      # sin duplicados ni orígenes no descargables
    assert r[0]["origen"] == "anthropics/skills" and r[0]["que_hace"] == "Fill & merge PDFs"
    assert "Snyk riesgo alto" in r[0]["seguridad"] and "cuidado" not in r[0] and "cuidado" in r[1]
    assert not skills.DIR.exists()                                                    # buscar no instala nada


def test_busqueda_sin_resultados_y_demasiado_corta(web):
    web.hits = []
    r = run(tools.call("skill_search", {"query": "xyz inexistente"}))
    assert r["resultados"] == [] and "No hay habilidades" in r["aviso"]
    assert [p["q"] for u, p in web.urls if "/api/search" in u] == ["xyz inexistente", "inexistente"]
    assert "error" in run(tools.call("skill_search", {"query": "a"}))


@pytest.mark.parametrize("fallo, estado, texto", [
    (httpx.ConnectError("x"), 200, "conexión a internet"), (httpx.ReadTimeout("x"), 200, "tardó demasiado"),
    (None, 429, "pide esperar"), (None, 503, "error 503"), (None, 401, "respuesta inesperada"),
])
def test_fallos_de_red_con_mensaje_claro_y_sin_preguntar(web, señor, fallo, estado, texto):
    web.fail, web.status = fallo, estado
    assert texto in run(tools.call("skill_search", {"query": "pdf"}))["error"]
    assert texto in _instala()["error"]
    assert señor.avisos == [] and not skills.DIR.exists()


def test_instalar_pide_confirmacion_con_lo_que_se_instala(web, señor):
    r = _instala()
    (detalle, motivo), = señor.avisos
    assert "anthropics/skills/pdf" in detalle and "Fill PDF forms and merge files." in detalle and "1 son scripts" in detalle
    assert "terceros" in motivo and "Snyk riesgo alto" in motivo
    assert r["instalada"] == "pdf" and (skills.DIR / "pdf" / "scripts" / "fill.py").read_bytes() == b"print('hola')\r\n"
    assert [d.name for d in skills.DIR.iterdir()] == ["pdf"]                         # sin temporales


def test_rechazar_no_instala_ni_vuelve_a_preguntar(web, señor):
    señor.ok = False
    assert _instala()["cancelled"] and _instala()["cancelled"]
    assert len(señor.avisos) == 1 and not skills.DIR.exists()
    assert "error" in skills.skill_install("anthropics/skills/otra")                 # sin confirmación no hay instalación


def test_no_existe_o_id_malo(web, señor):
    web.status = 404
    assert "no existe" in _instala()["error"]
    for malo in ("pdf", "../../x", "a/b/..", "a/b/con", "https://evil.example/a/b/c", ""):
        assert "identificador" in _instala(malo)["error"], malo
    assert señor.avisos == []
    assert skills._normalize_id("https://skills.sh/a/b/c") == skills._normalize_id("a/b@c") == "a/b/c"


@pytest.mark.parametrize("ruta", ["../fuera.txt", "/abs.txt", "C:/x.txt", "a/../../x", "..\\x.txt", "x.txt:oculto", "nul.txt",
                                  "a./x", ".ultron.json", "", "skill.md"])
def test_rutas_peligrosas_no_se_instalan(web, señor, ruta):
    web.files = [{"path": "SKILL.md", "contents": SKILL_MD}, {"path": ruta, "contents": "x"}]
    assert "no se instala" in _instala()["error"] and señor.avisos == [] and not skills.DIR.exists()


def test_descarga_sin_skill_md(web, señor):
    web.files = [{"path": "README.md", "contents": "x"}]
    assert "SKILL.md" in _instala()["error"] and señor.avisos == []


def test_usar_por_partes_y_otros_archivos(web, señor):
    web.files[0] = {"path": "SKILL.md", "contents": SKILL_MD + "x" * skills.PAGE + "FINAL"}
    _instala()
    t = run(tools.call("skill_use", {"name": "PDF"}))
    assert "Paso 1" in t and "terceros" in t and "scripts/fill.py" in t and "FINAL" not in t and len(t) < 7000
    assert "FINAL" in run(tools.call("skill_use", {"name": "pdf", "offset": skills.PAGE}))
    assert "referencia" in run(tools.call("skill_use", {"name": "anthropics/skills/pdf", "file": "REFERENCE.md"}))
    assert "error" in run(tools.call("skill_use", {"name": "pdf", "file": "../../settings.json"}))
    assert "error" in run(tools.call("skill_use", {"name": "nada"}))
    assert run(tools.call("skill_use", {}))["instaladas"][0]["nombre"] == "pdf"


def test_actualizar_misma_y_convivir_con_otro_origen(web, señor):
    _instala()
    web.files = [{"path": "SKILL.md", "contents": SKILL_MD + "v2"}]
    _instala()
    assert "Actualizar" in señor.avisos[-1][1] and not (skills.DIR / "pdf" / "scripts").exists()
    assert _instala("otro/repo/pdf")["instalada"] == "otro-pdf" and set(skills.installed()) == {"pdf", "otro-pdf"}


def test_instrucciones_del_sistema_listan_las_instaladas(web, señor):
    antes = persona.build_system_prompt()
    assert "Habilidades instaladas" not in antes
    _instala()
    assert "skill_use" in persona.build_system_prompt()
    assert "- pdf: Fill PDF forms" in persona.build_system_prompt() == persona.build_system_prompt()


def test_ejecutar_o_modificar_una_habilidad_pide_permiso(web, señor, monkeypatch):
    _instala()
    señor.avisos.clear()
    señor.ok = False
    carpeta = skills.DIR / "pdf"
    guion = carpeta / "scripts" / "fill.py"
    for nombre, args in [
        ("run_command", {"command": f'python "{guion}"'}),
        ("run_command", {"command": f"python {str(guion).replace(chr(92), '/').upper()}"}),
        ("run_command", {"command": "python scripts/fill.py", "cwd": str(carpeta)}),
        ("run_command", {"command": "python habilidades/pdf/scripts/fill.py"}),
        ("run_tests", {"command": "pytest -q", "cwd": str(carpeta)}),
        ("build_project", {"path": str(carpeta)}),
        ("open_app", {"target": str(guion)}),
        ("write_file", {"path": str(carpeta / "SKILL.md"), "content": "x"}),
        ("edit_file", {"path": str(carpeta / "SKILL.md"), "old_text": "PDF", "new_text": "x"}),
    ]:
        tools.DENIED.clear()
        señor.avisos.clear()
        assert run(tools.call(nombre, args)).get("cancelled"), (nombre, args)
        assert "habilidad" in señor.avisos[0][1]
    assert guion.read_bytes() == b"print('hola')\r\n"
    monkeypatch.setenv("BASE_HAB", str(skills.DIR.parent))
    assert skills.guard_reason("run_command", {"command": "python $env:BASE_HAB/habilidades/pdf/x.py"})
    assert skills.guard_reason("run_command", {"command": "echo hola", "cwd": str(skills.DIR.parent)}) is None
    assert skills.guard_reason("write_file", {"path": str(skills.DIR.parent / "a.txt"), "content": str(carpeta)}) is None


def test_el_aviso_enseña_la_orden_entera(web, señor):
    _instala()
    señor.ok = False
    orden = f'python "{skills.DIR / "pdf" / "scripts" / "fill.py"}" ' + "x" * 200 + " --final"
    assert run(tools.call("run_command", {"command": orden}))["cancelled"] and señor.avisos[-1][0] == orden


def test_solo_ocupan_contexto_cuando_hacen_falta(web, señor, monkeypatch):
    monkeypatch.setattr(skills, "_found", False)

    def vistas():
        return [s["function"]["name"] for s in tools.schemas() if s["function"]["name"].startswith("skill_")]
    assert vistas() == ["skill_search"]
    run(tools.call("skill_search", {"query": "pdf"}))
    assert vistas() == ["skill_search", "skill_install"]
    _instala()
    assert vistas() == ["skill_search", "skill_install", "skill_use", "skill_remove"]


def test_quitar(web, señor):
    _instala()
    señor.ok = False
    assert run(tools.call("skill_remove", {"name": "pdf"}))["cancelled"] and (skills.DIR / "pdf").exists()
    tools.DENIED.clear()
    señor.ok = True
    assert run(tools.call("skill_remove", {"name": "pdf"})) == {"quitada": "pdf"} and not skills.installed()
    assert "error" in run(tools.call("skill_remove", {"name": "pdf"}))


@pytest.mark.red
def test_catalogo_real(monkeypatch, tmp_path, señor):
    monkeypatch.setattr(skills, "DIR", tmp_path / "habilidades")
    r = run(tools.call("skill_search", {"query": "pdf"}))["resultados"]
    assert any(x["id"] == "anthropics/skills/pdf" and "PDF" in x["que_hace"] for x in r), json.dumps(r)
    assert _instala()["instalada"] == "pdf" and "anthropics/skills" in señor.avisos[0][1]
    assert "PDF" in run(tools.call("skill_use", {"name": "pdf"}))
