"""Compila el instalador completo de Ultron.

    .venv\\Scripts\\python installer\\build_installer.py            → sube el parche: 1.0.3 → 1.0.4
    .venv\\Scripts\\python installer\\build_installer.py --minor    → 1.0.4 → 1.1.0
    .venv\\Scripts\\python installer\\build_installer.py --major    → 1.1.0 → 2.0.0
    .venv\\Scripts\\python installer\\build_installer.py --no-bump  → recompila la misma versión

Cada compilación sube la versión en el archivo VERSION (fuente única: HUD, ventana, Ultron.exe,
instalador, banners y personalidad la leen de ahí) y añade una línea a CHANGELOG.md.

Pasos:
  1. Genera logo, icono y banners (make_assets.py).
  2. Empaqueta Ultron.exe con PyInstaller (build/dist/Ultron).
  3. Prepara los motores: llama.cpp oficial (principal) e ik_llama.cpp (respaldo): compilación CUDA para todas las GPU + DLL de CUDA 12
     y compilación CPU, ambas con el runtime de Visual C++ junto al ejecutable.
  4. Compila el instalador con Inno Setup 7 (ventana oscura completa) → build/Ultron-Setup-<versión>.exe
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
STAGE = BUILD / "stage"
PY = sys.executable

IK_ROOT = Path(os.getenv("IK_LLAMA_ROOT", r"J:\Asistente Jarvis\build\ik_llama.cpp"))
CUDA_BUILD = IK_ROOT / os.getenv("IK_CUDA_BUILD", "build-cuda-all") / "bin" / "llama-server.exe"
CPU_BUILD = IK_ROOT / "build-cpu" / "bin" / "llama-server.exe"
# llama.cpp oficial (motor principal): paquete CUDA 12 ya compilado; usa las mismas DLL de CUDA que ik_llama.cpp
LLAMA_ROOT = Path(os.getenv("LLAMA_CPP_ROOT", str(Path.home() / "LlamaDesk" / "engine" / "cuda")))
CUDA_DLLS = ["cudart64_12.dll", "cublas64_12.dll", "cublasLt64_12.dll"]
VC_DLLS = ["msvcp140.dll", "msvcp140_codecvt_ids.dll", "msvcp140_atomic_wait.dll", "vcomp140.dll",
           "vcruntime140.dll", "vcruntime140_1.dll"]
ISCC = shutil.which("iscc") or next((p for p in glob.glob(r"C:\Program Files*\Inno Setup *\ISCC.exe")), "")


def step(msg: str) -> None:
    print(f"\n=== {msg} ===", flush=True)


def find_cuda_bin() -> Path:
    cands = [os.getenv("CUDA_PATH", "")] + sorted(glob.glob(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA\v12*"), reverse=True)
    for c in cands:
        b = Path(c) / "bin"
        if c and all((b / d).exists() or (b / "x64" / d).exists() for d in CUDA_DLLS):
            return b
    sys.exit("No encuentro las DLL de CUDA 12 (cudart64_12, cublas64_12, cublasLt64_12).")


def bump_version(part: str | None) -> str:
    """Sube la versión en VERSION (major.minor.patch) y la devuelve."""
    vf = ROOT / "VERSION"
    major, minor, patch = (int(x) for x in vf.read_text(encoding="utf-8").strip().split("."))
    if part == "major":
        major, minor, patch = major + 1, 0, 0
    elif part == "minor":
        minor, patch = minor + 1, 0
    elif part == "patch":
        patch += 1
    version = f"{major}.{minor}.{patch}"
    vf.write_text(version + "\n", encoding="utf-8")
    return version


def write_version_info(version: str) -> None:
    """Metadatos de Ultron.exe (Propiedades → Detalles en Windows)."""
    nums = ", ".join(version.split(".") + ["0"])
    (ROOT / "installer" / "version_info.txt").write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({nums}), prodvers=({nums}), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('0C0A04B0', [
      StringStruct('CompanyName', 'Ultron'),
      StringStruct('FileDescription', 'ULTRON - Asistente de IA para Windows 11'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'Ultron'),
      StringStruct('OriginalFilename', 'Ultron.exe'),
      StringStruct('ProductName', 'U.L.T.R.O.N.'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [3082, 1200])])
  ]
)
""", encoding="utf-8")


def add_changelog(version: str, note: str) -> None:
    import datetime
    cl = ROOT / "CHANGELOG.md"
    head = "# Historial de versiones de Ultron\n\n"
    old = cl.read_text(encoding="utf-8").replace(head, "") if cl.exists() else ""
    entry = f"## {version} — {datetime.date.today():%d/%m/%Y}\n- {note or 'Compilación de actualización.'}\n\n"
    cl.write_text(head + entry + old, encoding="utf-8")


def copy_vc(dst: Path) -> None:
    for d in VC_DLLS:
        src = Path(os.environ["SystemRoot"]) / "System32" / d
        if src.exists():
            shutil.copy2(src, dst / d)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-pyinstaller", action="store_true")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--minor", action="store_true", help="sube la versión menor (1.0.x → 1.1.0)")
    g.add_argument("--major", action="store_true", help="sube la versión mayor (1.x → 2.0.0)")
    g.add_argument("--no-bump", action="store_true", help="recompila sin cambiar la versión")
    ap.add_argument("-m", "--nota", default="", help="qué cambia en esta versión (va al CHANGELOG)")
    args = ap.parse_args()

    part = None if args.no_bump else "major" if args.major else "minor" if args.minor else "patch"
    version = bump_version(part)
    write_version_info(version)
    if part:
        add_changelog(version, args.nota)
    step(f"Versión {version}")

    step("1/4 Logo, icono y banners")
    subprocess.run([PY, str(ROOT / "installer" / "make_assets.py")], check=True)

    if not args.skip_pyinstaller:
        step("2/4 Empaquetando Ultron.exe (PyInstaller)")
        subprocess.run([PY, "-m", "PyInstaller", str(ROOT / "installer" / "utron.spec"), "--noconfirm",
                        "--distpath", str(BUILD / "dist"), "--workpath", str(BUILD / "work")], check=True, cwd=ROOT)

    step("3/4 Preparando los motores: llama.cpp (principal) e ik_llama.cpp (respaldo y CPU)")
    for p in (CUDA_BUILD, CPU_BUILD):
        if not p.exists():
            sys.exit(f"Falta la compilación de ik_llama.cpp: {p}")
    for f in ("llama-server.exe", "ggml-cuda.dll"):
        if not (LLAMA_ROOT / f).exists():
            sys.exit(f"Falta el llama.cpp oficial con CUDA: {LLAMA_ROOT / f} (indique otra carpeta con LLAMA_CPP_ROOT)")
    shutil.rmtree(STAGE, ignore_errors=True)
    app = STAGE / "app"
    shutil.copytree(BUILD / "dist" / "Ultron", app)
    cuda, cpu = STAGE / "motor" / "cuda", STAGE / "motor" / "cpu"
    cuda.mkdir(parents=True)
    cpu.mkdir(parents=True)
    shutil.copy2(CUDA_BUILD, cuda / "llama-server.exe")
    cuda_bin = find_cuda_bin()
    for d in CUDA_DLLS:
        src = cuda_bin / d if (cuda_bin / d).exists() else cuda_bin / "x64" / d
        shutil.copy2(src, cuda / d)
    copy_vc(cuda)
    llama = STAGE / "motor" / "llama"
    llama.mkdir()
    for f in LLAMA_ROOT.iterdir():                 # solo el servidor y sus bibliotecas
        if f.is_file() and (f.name == "llama-server.exe" or f.suffix.lower() == ".dll" or f.name.startswith("LICENSE")):
            shutil.copy2(f, llama / f.name)
    copy_vc(llama)
    shutil.copy2(CPU_BUILD, cpu / "llama-server.exe")
    copy_vc(cpu)
    lic = IK_ROOT / "LICENSE"
    (STAGE / "motor" / "LICENCIAS.txt").write_text(
        "Motor neuronal incluido con Ultron\n"
        "==================================\n\n"
        "llama.cpp (https://github.com/ggml-org/llama.cpp) — licencia MIT, Copyright (c) 2023-2026 The ggml authors.\n"
        "Mismo texto de licencia MIT que figura a continuación.\n\n"
        "ik_llama.cpp (https://github.com/ikawrakow/ik_llama.cpp) — licencia MIT:\n\n"
        + (lic.read_text(encoding="utf-8", errors="replace") if lic.exists() else "(ver repositorio)\n")
        + "\n\nBibliotecas NVIDIA CUDA 12 (cudart, cuBLAS, cuBLASLt) redistribuidas según el\n"
          "CUDA Toolkit EULA, Attachment A (componentes redistribuibles).\n"
          "Runtime de Microsoft Visual C++ redistribuido según sus términos de licencia.\n"
          "Modelo de reconocimiento de hablante CAM++ (3D-Speaker, Alibaba DAMO) y sherpa-onnx (k2-fsa), licencia Apache-2.0.\n",
        encoding="utf-8")
    # instalación limpia: el paquete NUNCA debe llevar datos de este equipo (memoria, ajustes, planes, registros, claves)
    forbidden = ("*.sqlite3", "*.sqlite3-*", "settings.json", "proyecto_actual.json", "estilo_actual.json", "archivos_de_ultron.json", "voces.json", "utron.log", ".env", "*.wav")
    leaked = [f for pat in forbidden for f in STAGE.rglob(pat) if "_sounddevice_data" not in f.parts]
    if leaked:
        sys.exit("ABORTADO: el instalador llevaría datos de este equipo: " + ", ".join(str(f.relative_to(STAGE)) for f in leaked[:10]))
    size = sum(f.stat().st_size for f in STAGE.rglob("*") if f.is_file()) / 1024**3
    print(f"Contenido a instalar: {size:.2f} GB")

    step("4/4 Compilando el instalador (Inno Setup, compresión LZMA2: puede tardar varios minutos)")
    if not ISCC or not Path(ISCC).exists():
        sys.exit("No encuentro ISCC.exe (Inno Setup 7).")
    out = BUILD / f"Ultron-Setup-{version}.exe"
    out.unlink(missing_ok=True)
    subprocess.run([ISCC, "/Q", f"/DStage={STAGE}", f"/DAppVersion={version}", f"/O{BUILD}", f"/FUltron-Setup-{version}",
                    str(ROOT / "installer" / "ultron.iss")], check=True)
    print(f"\nInstalador listo: {out}  ({out.stat().st_size / 1024**2:.0f} MB)")


if __name__ == "__main__":
    main()
