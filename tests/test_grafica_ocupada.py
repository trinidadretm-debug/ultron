"""Aviso cuando otro programa ocupa la gráfica mientras responde el modelo local."""
import asyncio

import pytest

from utron_core.core import gpu_busy as g

PMON = """# gpu         pid   type     sm    mem    enc    dec    jpg    ofa    command 
# Idx           #    C/G      %      %      %      %      %      %    name 
    0       3656   C+G      -      -      -      -      -      -    ShellExperience
    0       5536   C+G     12      3      -      -      -      -    chrome.exe     
    0        777     C     20      5      -      -      -      -    llama-server.exe
    0      29940     C     99     15      -      -      -      -    python.exe     
"""


def test_lee_la_salida_de_nvidia():
    assert g.parse_pmon(PMON) == [(29940, 99, "python.exe"), (777, 20, "llama-server.exe"), (5536, 12, "chrome.exe")]
    assert g.parse_pmon("") == [] and g.parse_pmon("Unable to determine the device handle") == []


def test_nombre_reconocible():
    py = r"J:\VideoForja Local\motor\python_embeded\python.exe"
    assert g.friendly("python.exe", py, r"J:\VideoForja Local\motor\ComfyUI\main.py") == "VideoForja Local"
    assert g.friendly("python.exe", r"C:\Users\ana\Python312\python.exe", r"C:\Users\ana\ComfyUI\main.py") == "ComfyUI"
    assert g.friendly("Annke Vision.V", r"C:\Program Files\Annke\Annke Vision.exe") == "Annke Vision"
    assert g.friendly("python.exe") == "un programa de python"


def test_no_cuenta_lo_propio_ni_un_uso_pequeno(monkeypatch):
    out = {"t": PMON}
    monkeypatch.setattr(g.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": out["t"]})())
    assert g.rival(set())[0] == 29940
    assert g.rival({29940}) is None                                # solo quedan el motor y Chrome al 12 %
    out["t"] = PMON.replace("python.exe      ", "ollama.exe").replace("python.exe", "ollama.exe")
    assert g.rival(set()) is None

    def sin_nvidia(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(g.subprocess, "run", sin_nvidia)
    assert g.rival(set()) is None


@pytest.fixture
def rapido(monkeypatch):
    dichos = []

    async def notify(n):
        dichos.append(n)
    monkeypatch.setattr(g, "FIRST_WAIT_S", 0.01)
    monkeypatch.setattr(g, "EVERY_S", 0.01)
    monkeypatch.setattr(g, "_told", {})
    monkeypatch.setattr(g, "_notify", notify)
    return dichos


def test_avisa_una_sola_vez_por_programa(rapido, monkeypatch):
    monkeypatch.setattr(g, "rival", lambda own: (5, "VideoForja Local"))
    asyncio.run(asyncio.wait_for(g.watch(set()), 3))
    asyncio.run(asyncio.wait_for(g.watch(set()), 3))
    assert rapido == ["VideoForja Local"]


def test_un_pico_suelto_no_avisa(rapido, monkeypatch):
    seq = iter([(5, "Juego"), (5, "Juego"), None, (6, "Otro"), (5, "Juego")] + [None] * 500)
    monkeypatch.setattr(g, "rival", lambda own: next(seq))

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(g.watch(set()), 0.4)
    asyncio.run(go())
    assert rapido == []


def test_un_fallo_al_mirar_no_estropea_la_respuesta(rapido, monkeypatch):
    def rompe(own):
        raise RuntimeError("x")
    monkeypatch.setattr(g, "rival", rompe)
    asyncio.run(asyncio.wait_for(g.watch(set()), 3))
    assert rapido == []


def test_solo_vigila_modelos_locales_y_para_al_terminar(monkeypatch):
    from utron_core.core.brain import NeuralRouter
    estado = []

    async def watch(own):
        estado.append("vigila")
        try:
            await asyncio.sleep(60)
        finally:
            estado.append("para")

    async def stream(self, e, m):
        await asyncio.sleep(0.01)
        return "hola", []
    monkeypatch.setattr(g, "watch", watch)
    monkeypatch.setattr(NeuralRouter, "_stream_complete", stream)
    b = NeuralRouter.__new__(NeuralRouter)

    async def go(local):
        e = type("E", (), {"local": local})()
        assert await b._complete(e, []) == ("hola", [])
        await asyncio.sleep(0.02)
    asyncio.run(go(False))
    assert estado == []
    asyncio.run(go(True))
    assert estado == ["vigila", "para"]


def test_la_ventana_de_ultron_no_es_otro_programa():
    """La 1.0.57 avisó de «msedgewebview2»: era su propia ventana, que se dibuja en procesos hijos."""
    import subprocess
    import sys
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
    try:
        assert child.pid in g.own_pids()
    finally:
        child.kill()
        child.wait()
