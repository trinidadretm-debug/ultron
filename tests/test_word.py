"""Redactar en Microsoft Word: conversión del texto, permisos y errores (sin abrir Word)."""
import json
import subprocess

import pytest

from utron_core import tools as T
from utron_core.tools import office as o, word as w


@pytest.fixture
def job(tmp_path, monkeypatch):
    """Word simulado: guarda el archivo y recuerda lo que se le pidió."""
    seen = {}

    def fake(j, timeout, script=""):
        seen.update(j)
        from pathlib import Path
        p = Path(j["path"])
        p.write_bytes((p.read_bytes() if j["append"] else b"") + b"docx")
        return 0, "PAGINAS=2\n", ""
    monkeypatch.setattr(w, "_run", fake)
    monkeypatch.setattr(w, "installed", lambda app="Word": True)
    monkeypatch.setattr(w, "backup_version", lambda p: "copia.docx")
    monkeypatch.setattr(w, "mark_own", lambda p: None)
    import utron_core.core.paths as paths
    monkeypatch.setattr(paths, "writable_check", lambda p: None)
    return seen


def test_titulos_listas_y_parrafos():
    b = w.blocks("# Informe\n\nUna línea\nque sigue.\n\n## Datos\n- uno\n- dos\n\n1. a\n2. b\n\nOtro.\n\n1. c\n\n> cita\n---\n")
    assert [x["k"] for x in b] == ["title", "p", "h1", "ul", "ul", "ol", "ol", "p", "ol", "quote"]
    assert b[1]["t"] == "Una línea que sigue."
    assert [x["new"] for x in b if x["k"] == "ol"] == [True, False, True]      # cada lista vuelve a empezar en 1


def test_al_anadir_no_se_pone_otro_titulo():
    assert w.blocks("# Capítulo\n## Parte", append=True)[0]["k"] == "h1"


def test_negrita_y_cursiva_con_posiciones_de_word():
    t, r = w.inline("😀 **muy *bien*** y *ya*, 2*3*4 y `código`")
    assert "**" not in t and "`" not in t and "2*3*4" in t
    u = t.encode("utf-16-le")
    marked = {(k, u[a * 2:(a + n) * 2].decode("utf-16-le")) for a, n, k in r}
    assert ("i", "ya") in marked and any(k == "b" and s.startswith("muy") for k, s in marked)


def test_tabla_con_filas_desiguales():
    b = w.blocks("| Año | **Dato** |\n|---|:---:|\n| 2025 |\n| 2026 | a\\|b |\n\nfin")
    assert b[0]["rows"] == [["Año", "Dato"], ["2025", ""], ["2026", "a|b"]] and b[1]["t"] == "fin"


def test_crea_y_anade(tmp_path, job):
    r = o.office_create(str(tmp_path / "carta.txt"), "# Hola\n\nTexto")
    assert r["guardado"].endswith("carta.docx") and r["paginas"] == 2 and "version_anterior" not in r
    assert not job["append"] and not job["open"]
    r = o.office_create(str(tmp_path / "carta.docx"), "Más", append=True)
    assert job["append"] and r["version_anterior"] == "copia.docx"


def test_anadir_a_uno_que_no_existe_lo_crea(tmp_path, job):
    assert "guardado" in o.office_create(str(tmp_path / "n.docx"), "Texto", append=True) and not job["append"]


def test_reemplazar_uno_existente_pide_permiso(tmp_path):
    p = tmp_path / "tesis.docx"
    assert o._guard({"path": str(p)}) is None
    p.write_bytes(b"x")
    assert "tesis.docx" in o._guard({"path": str(p)})
    assert o._guard({"path": str(p), "append": True}) is None


@pytest.mark.parametrize("err,frase", [("... CAMBIOS_SIN_GUARDAR", "sin guardar"), ("SOLO_LECTURA", "solo se puede leer"), ("raro", "no pudo guardar")])
def test_errores_claros(tmp_path, job, monkeypatch, err, frase):
    monkeypatch.setattr(w, "_run", lambda j, t, s="": (1, "", err))
    assert frase in o.office_create(str(tmp_path / "a.docx"), "x")["error"]


def test_word_esperando_y_carpeta_sincronizada(tmp_path, job, monkeypatch):
    def slow(j, t, s=""):
        raise subprocess.TimeoutExpired("powershell", t)
    monkeypatch.setattr(w, "_run", slow)
    assert "ventana" in o.office_create(str(tmp_path / "a.docx"), "x")["error"]
    import utron_core.core.paths as paths
    monkeypatch.setattr(paths, "writable_check", lambda p: {"error": "sincronizada"})
    assert o.office_create(str(tmp_path / "a.docx"), "x") == {"error": "sincronizada"}


def test_sin_word_el_modelo_no_ve_la_herramienta(monkeypatch):
    T.load_all()
    t = T.REGISTRY["office_create"]
    monkeypatch.setattr(t, "visible", lambda: False)
    assert "office_create" not in {s["function"]["name"] for s in T.schemas()}


def test_un_documento_cortado_no_se_guarda_a_medias():
    from utron_core.core.brain import NeuralRouter
    b = NeuralRouter()
    call = {"id": "1", "type": "function", "function": {"name": "office_create", "arguments": '{"path": "a.docx", "content": "# Hola\\nmitad'}}
    assert b._repair_calls([call]) == [] and b._discarded == ["office_create"]


def test_el_texto_del_documento_no_llena_el_contexto():
    from utron_core.core.brain import _compact_tool_calls
    m = {"role": "assistant", "tool_calls": [{"id": "1", "function": {"name": "office_create", "arguments": json.dumps({"path": "a.docx", "content": "x" * 5000})}}]}
    assert len(json.dumps(_compact_tool_calls(m))) < 300
