"""La fecha de hoy acompaña a cada orden: una conversación de ayer no debe hacer creer que sigue siendo ayer."""
from datetime import datetime

from utron_core.core import persona


def test_cada_orden_lleva_el_dia_de_hoy(monkeypatch):
    class Reloj(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 28, 6, 41)
    monkeypatch.setattr(persona, "datetime", Reloj)
    nota = persona.user_context()
    assert "hoy es lunes 28/12/2026" in nota
    assert "es de mañana" in nota
