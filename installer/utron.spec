# -*- mode: python ; coding: utf-8 -*-
# Empaquetado de ULTRON con PyInstaller (carpeta única, sin consola).
#   .venv\Scripts\python -m PyInstaller installer\utron.spec --noconfirm --distpath build\dist --workpath build\work
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).parent
datas = [(str(ROOT / "utron_hud.html"), "."), (str(ROOT / "utron_movil.html"), "."), (str(ROOT / "assets"), "assets"), (str(ROOT / "VERSION"), ".")]
binaries, hidden = [], []
hidden += collect_submodules("utron_core") + collect_submodules("uvicorn") + ["websockets", "httptools"]
for pkg in ("webview", "faster_whisper", "ctranslate2", "onnxruntime", "_sounddevice_data", "edge_tts", "sherpa_onnx",
            "trafilatura", "justext", "courlan", "htmldate", "ddgs", "primp", "tokenizers", "miniaudio", "pynvml"):
    try:
        d, b, h = collect_all(pkg)
        datas += d; binaries += b; hidden += h
    except Exception as e:  # paquete opcional ausente
        print("aviso:", pkg, e)

a = Analysis([str(ROOT / "launcher.py")], pathex=[str(ROOT)], binaries=binaries, datas=datas,
             hiddenimports=hidden, excludes=["matplotlib", "IPython", "pytest", "tkinter.test"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Ultron", console=False,
          icon=str(ROOT / "assets" / "utron.ico"), version=str(ROOT / "installer" / "version_info.txt"),
          upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Ultron")
