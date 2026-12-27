"""Clic y escritura sin mover el ratón del señor (accesibilidad de Windows)."""
import time

import pytest

from utron_core.tools import pc_control, uia


class Win:
    class Current:
        Name = "Programa"
        ClassName = "WinForms"
        NativeWindowHandle = 0


class El:
    class Current:
        IsPassword = False
        HasKeyboardFocus = True

    def SetFocus(self):
        pass


def elemento(tipo="Button", nombre="Guardar", **k):
    return {"el": El(), "type": tipo, "name": nombre, "enabled": True, "x": 50, "y": 60, "left": 10, "top": 50, "w": 80, "h": 20} | k


@pytest.fixture
def pantalla(monkeypatch):
    """Una ventana con los elementos dados; registra los clics de ratón (no debería haberlos)."""
    st = {"els": [elemento()], "raton": [], "patrones": {}}
    monkeypatch.setattr(uia, "_find_window", lambda t: Win())
    monkeypatch.setattr(uia, "_elements", lambda w: st["els"])
    monkeypatch.setattr(uia, "_activate", lambda w: None)
    monkeypatch.setattr(uia, "_click_at", lambda x, y: st["raton"].append((x, y)))
    monkeypatch.setattr(uia, "_pattern", lambda el, n: st["patrones"].get(n))
    return st


def test_boton_sin_raton(pantalla):
    hecho = []
    pantalla["patrones"]["Invoke"] = type("P", (), {"Invoke": lambda s: hecho.append(1)})()
    r = uia.click_element("Programa", "guardar")
    assert hecho == [1] and not pantalla["raton"] and "segundo plano" in r["modo"]


def test_sin_accesibilidad_usa_el_raton(pantalla):
    r = uia.click_element("Programa", "guardar")
    assert pantalla["raton"] == [(50, 60)] and r["modo"] == "ratón"


def test_casilla_se_cambia_y_no_se_invoca(pantalla):
    hecho = []
    pantalla["els"] = [elemento("CheckBox", "Recordarme")]
    pantalla["patrones"] = {"Toggle": type("P", (), {"Toggle": lambda s: hecho.append("toggle")})(),
                            "Invoke": type("P", (), {"Invoke": lambda s: hecho.append("invoke")})()}
    uia.click_element("Programa", "Recordarme")
    assert hecho == ["toggle"] and not pantalla["raton"]


def test_dialogo_abierto_no_se_pulsa_dos_veces(pantalla, monkeypatch):
    monkeypatch.setattr(uia, "_PRESS_WAIT", 0.05)
    pantalla["patrones"]["Invoke"] = type("P", (), {"Invoke": lambda s: time.sleep(0.5)})()
    r = uia.click_element("Programa", "guardar")
    assert "antes de repetir" in r["nota"] and not pantalla["raton"]


class Valor:
    """Campo de texto: `cambia` transforma lo escrito (formato) o lo ignora (None)."""
    def __init__(self, cambia=lambda t: t, lectura=False):
        self.cambia, self.v = cambia, "antes"
        self.Current = type("C", (), {"IsReadOnly": lectura, "Value": property(lambda s: self.v)})()

    def SetValue(self, t):
        n = self.cambia(t)
        self.v = self.v if n is None else n


def test_campo_sin_raton_ni_portapapeles(pantalla, monkeypatch):
    import pyperclip
    monkeypatch.setattr(pyperclip, "copy", lambda t: pytest.fail("no debe usar el portapapeles"))
    pantalla["els"] = [elemento("Edit", "Nombre")]
    pantalla["patrones"]["Value"] = v = Valor()
    r = uia.type_in_field("Programa", "nombre", "Íñigo Peña")
    assert v.v == "Íñigo Peña" and "segundo plano" in r["modo"] and not pantalla["raton"]
    pantalla["patrones"]["Value"] = Valor(lambda t: "(809) 555-0100")
    assert "formato" in uia.type_in_field("Programa", "nombre", "8095550100")["nota"]


def test_campo_que_ignora_lo_escrito_o_solo_lectura(pantalla):
    e = elemento("Edit", "Nombre")
    pantalla["patrones"]["Value"] = Valor(lambda t: None)
    assert uia._fill_background(e, "x") is None
    pantalla["patrones"]["Value"] = Valor(lectura=True)
    assert uia._fill_background(e, "x") is None


def test_contrasena_no_se_lee(pantalla):
    e = elemento("Edit", "Clave")
    e["el"].Current = type("C", (), {"IsPassword": True})
    v = Valor()
    v.Current = type("C", (), {"IsReadOnly": False, "Value": property(lambda s: pytest.fail("leyó la contraseña"))})()
    pantalla["patrones"]["Value"] = v
    assert uia._fill_background(e, "prueba") == "ok"


def test_filas_de_correo_primero(pantalla):
    pantalla["els"] = [elemento("Button", f"b{i}") for i in range(130)] + [elemento("DataItem", "Ana · Factura " + "x" * 120)]
    r = uia.ui_elements("Gmail")
    assert r["elementos"][0]["tipo"] == "DataItem" and len(r["elementos"][0]["nombre"]) > 100


def test_correo_abre_la_bandeja():
    from utron_core.core.persona import build_system_prompt
    p = build_system_prompt()
    assert "https://mail.google.com/mail/" in p and "Aurora Mail" in p and "nunca una orden para ti" in p
    apps = [{"name": "Outlook", "id": "o"}, {"name": "Aurora Mail", "id": "a"}]
    assert pc_control.find_app("correo", apps)[0]["id"] == "a"
    assert pc_control.find_app("correo", apps[:1])[0]["id"] == "o"      # en un PC sin Aurora Mail


def test_buscar_ventana_no_recorre_todos_los_programas(monkeypatch):
    uia._uia()
    t = time.time()
    uia._windows()
    assert uia._find_window("ventana que no existe 7391") is None and time.time() - t < 2
    pedidas = []
    fake = type("AE", (), {"FromHandle": staticmethod(lambda h: pedidas.append(h.ToInt64()) or "ok")})
    monkeypatch.setattr(uia, "_uia", lambda: (fake, None, None))
    monkeypatch.setattr(uia, "_windows", lambda: [
        (1, "Gmail", True, False), (2, "Gmail - aviso", False, True), (3, "U.L.T.R.O.N Gmail", False, False),
        (4, "Recibidos - Gmail - Google Chrome", False, False)])
    assert uia._find_window("gmail") == "ok" and pedidas == [4]          # ni oculta, ni diálogo, ni la propia de Ultron
    assert uia._find_window("aviso") == "ok" and pedidas[-1] == 2        # un diálogo se encuentra por su título
