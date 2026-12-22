"""Configuración de pruebas: datos aislados en una carpeta temporal (no toca los ajustes reales)."""
import os
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="ultron_tests_"))
os.environ["UTRON_DATA_DIR"] = str(_TMP / "data")
os.environ["UTRON_TTS"] = "none"
os.environ["UTRON_NO_WAKE"] = "1"      # sin escucha real de micrófono durante las pruebas
os.environ["UTRON_NO_AUTOLOAD"] = "1"  # sin arrancar ik_llama.cpp real durante las pruebas
os.environ.setdefault("UTRON_PORT", "47899")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
