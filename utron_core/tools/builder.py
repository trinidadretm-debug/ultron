"""Compilar y probar proyectos de CUALQUIER lenguaje: detecta el tipo de proyecto, comprueba que estén instaladas sus
herramientas y ejecuta la comprobación, las pruebas o la compilación (.exe de Windows, .apk de Android, etc.),
devolviendo los errores con archivo y línea para que el modelo los corrija."""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from ..core.events import hub
from ..core.paths import resolve
from . import tool

_SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target", "bin", "obj", ".gradle",
         ".dart_tool", "_pruebas", "vendor", ".idea", ".vs"}

# herramienta → cómo instalarla (el modelo se lo propone al señor; instalar pide confirmación)
INSTALL = {
    "python": "winget install -e --id Python.Python.3.12",
    "node": "winget install -e --id OpenJS.NodeJS.LTS",
    "npm": "winget install -e --id OpenJS.NodeJS.LTS",
    "dotnet": "winget install -e --id Microsoft.DotNet.SDK.8",
    "go": "winget install -e --id GoLang.Go",
    "cargo": "winget install -e --id Rustlang.Rustup",
    "java": "winget install -e --id EclipseAdoptium.Temurin.17.JDK",
    "mvn": "winget install -e --id Apache.Maven",
    "gradle": "winget install -e --id Gradle.Gradle",
    "flutter": "winget install -e --id Google.Flutter (y después: flutter doctor)",
    "cmake": "winget install -e --id Kitware.CMake",
    "g++": "winget install -e --id MSYS2.MSYS2 (y en MSYS2: pacman -S mingw-w64-ucrt-x86_64-gcc)",
    "gcc": "winget install -e --id MSYS2.MSYS2 (y en MSYS2: pacman -S mingw-w64-ucrt-x86_64-gcc)",
    "php": "winget install -e --id ApacheFriends.Xampp.8.2",
    "android-sdk": "winget install -e --id Google.AndroidStudio (abre Android Studio una vez para instalar el SDK)",
}


def _which(name: str) -> str | None:
    if name == "python":
        for n in ("python", "py", "python3"):
            p = shutil.which(n)
            if p and "WindowsApps" not in p:          # el alias de la Tienda no es un Python instalado
                return p
        if not getattr(sys, "frozen", False):
            return sys.executable
        return None
    if name == "php":
        from .terminal import find_php
        return find_php()
    return shutil.which(name)


def _files(root: Path, pattern: str, limit: int = 200) -> list[Path]:
    out = []
    for f in root.rglob(pattern):
        if f.is_file() and not any(p in _SKIP for p in f.relative_to(root).parts[:-1]):
            out.append(f)
            if len(out) >= limit:
                break
    return out


def detect(root: Path) -> str | None:
    """Tipo de proyecto según sus archivos."""
    has = lambda *names: any((root / n).exists() for n in names)
    gradle = next((root / n for n in ("build.gradle", "build.gradle.kts", "app/build.gradle", "app/build.gradle.kts")
                   if (root / n).exists()), None)
    if has("pubspec.yaml"):
        return "flutter"
    if gradle and ("com.android" in gradle.read_text(encoding="utf-8", errors="replace") or _files(root, "AndroidManifest.xml", 1)):
        return "android"
    if _files(root, "*.sln", 1) or _files(root, "*.csproj", 1) or _files(root, "*.fsproj", 1) or _files(root, "*.vbproj", 1):
        return "dotnet"
    if has("Cargo.toml"):
        return "rust"
    if has("go.mod"):
        return "go"
    if has("pom.xml"):
        return "maven"
    if gradle:
        return "gradle"
    if has("package.json"):
        return "node"
    if has("CMakeLists.txt"):
        return "cmake"
    if _files(root, "*.cpp", 1) or _files(root, "*.c", 1):
        return "c"
    if has("pyproject.toml", "requirements.txt", "setup.py") or _files(root, "*.py", 1):
        return "python"
    if _files(root, "*.php", 1):
        return "php"
    if _files(root, "*.html", 1):
        return "web"
    return None


def _q(p) -> str:
    return f'"{p}"'


def _py_entry(root: Path) -> Path | None:
    for n in ("main.py", "app.py", "__main__.py", "run.py", "gui.py", f"{root.name}.py"):
        if (root / n).exists():
            return root / n
    mains = [f for f in _files(root, "*.py", 100) if "__name__" in f.read_text(encoding="utf-8", errors="replace")]
    return mains[0] if len(mains) == 1 else (mains[0] if mains else None)


def plan(root: Path, kind: str, action: str) -> tuple[list[str], list[str]] | str:
    """(comandos, herramientas necesarias) o un texto de error."""
    win = os.name == "nt"
    if kind == "python":
        py = _q(_which("python") or "python")
        if action == "check":
            return [f"{py} -m compileall -q -x \"(venv|\\.venv|node_modules|_pruebas)\" ."], ["python"]
        if action == "test":
            return [f"{py} -m pytest -q"], ["python"]
        if action == "run":
            e = _py_entry(root)
            return ([f"{py} {_q(e.relative_to(root))}"], ["python"]) if e else "No encuentro el archivo principal (main.py)."
        e = _py_entry(root)
        if not e:
            return "No encuentro el archivo principal (main.py) para generar el .exe."
        cmds = []
        if (root / "requirements.txt").exists():
            cmds.append(f"{py} -m pip install -r requirements.txt")
        cmds.append(f"{py} -m pip install pyinstaller")
        gui = "--noconsole " if re.search(r"tkinter|PyQt|PySide|customtkinter|wx\b|kivy|pygame|flet",
                                          e.read_text(encoding="utf-8", errors="replace")) else ""
        cmds.append(f"{py} -m PyInstaller --noconfirm --onefile {gui}--distpath dist --workpath build "
                    f"--specpath build {_q(e.relative_to(root))}")
        return cmds, ["python"]
    if kind == "node":
        import json
        try:
            pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
        except ValueError as ex:
            return f"package.json inválido: {ex}"
        scripts = pkg.get("scripts", {})
        deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
        cmds = [] if (root / "node_modules").exists() else ["npm install"]
        if action == "check":
            if "build" in scripts:
                cmds.append("npm run build")
            elif (root / "tsconfig.json").exists():
                cmds.append("npx tsc --noEmit")
            else:
                js = [f for f in _files(root, "*.js", 60)]
                cmds += [f"node --check {_q(f.relative_to(root))}" for f in js[:40]]
            if "lint" in scripts:
                cmds.append("npm run lint")
        elif action == "test":
            cmds.append("npm test" if "test" in scripts else "echo Sin script de pruebas en package.json")
        elif action == "run":
            cmds.append("npm start" if "start" in scripts else "npm run dev" if "dev" in scripts else "node .")
        elif action in ("exe", "build"):
            if "electron" in deps:
                cmds.append("npx electron-builder --win portable" if "electron-builder" in deps else
                            "npx --yes electron-packager . --platform=win32 --arch=x64 --out=dist --overwrite")
            elif "build" in scripts:
                cmds.append("npm run build")
            else:
                cmds.append("npx --yes pkg . --targets node18-win-x64 --out-path dist")
        elif action == "apk":
            if "@capacitor/core" in deps:
                cmds += ["npm run build", "npx cap sync android", (r"cd android && gradlew.bat assembleDebug" if win
                                                                   else "cd android && ./gradlew assembleDebug")]
                return cmds, ["npm", "java", "android-sdk"]
            return "Para un .apk desde un proyecto web usa Capacitor (npm i @capacitor/core @capacitor/cli @capacitor/android)."
        return cmds, ["npm"]
    if kind == "dotnet":
        target = next(iter(_files(root, "*.sln", 1) + _files(root, "*.csproj", 1)), None)
        t = _q(target.relative_to(root)) if target else ""
        return {"check": [f"dotnet build {t} -nologo -clp:NoSummary"], "test": [f"dotnet test {t} -nologo"],
                "run": [f"dotnet run --project {t}"] if target and target.suffix != ".sln" else [f"dotnet run"],
                "build": [f"dotnet build {t} -c Release -nologo"],
                "exe": [f"dotnet publish {t} -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -o dist -nologo"],
                "apk": [f"dotnet publish {t} -f net8.0-android -c Release -o dist -nologo"]}.get(action, []), ["dotnet"]
    if kind == "go":
        return {"check": ["go vet ./..."], "test": ["go test ./..."], "run": ["go run ."],
                "build": [f"go build -o dist/{root.name}.exe ."], "exe": [f"go build -o dist/{root.name}.exe ."]}.get(
            action, ["go vet ./..."]), ["go"]
    if kind == "rust":
        return {"check": ["cargo check"], "test": ["cargo test"], "run": ["cargo run"],
                "build": ["cargo build --release"], "exe": ["cargo build --release"]}.get(action, ["cargo check"]), ["cargo"]
    if kind == "maven":
        return {"check": ["mvn -q compile"], "test": ["mvn -q test"], "build": ["mvn -q package"],
                "exe": ["mvn -q package"], "run": ["mvn -q exec:java"]}.get(action, ["mvn -q compile"]), ["mvn", "java"]
    if kind in ("gradle", "android"):
        gw = ("gradlew.bat" if win else "./gradlew") if (root / ("gradlew.bat" if win else "gradlew")).exists() else "gradle"
        need = ["java"] + (["gradle"] if gw == "gradle" else []) + (["android-sdk"] if kind == "android" else [])
        if kind == "android":
            return {"check": [f"{gw} compileDebugSources"], "test": [f"{gw} testDebugUnitTest"],
                    "build": [f"{gw} assembleDebug"], "apk": [f"{gw} assembleDebug"],
                    "release": [f"{gw} assembleRelease"]}.get(action, [f"{gw} assembleDebug"]), need
        return {"check": [f"{gw} compileJava"], "test": [f"{gw} test"], "build": [f"{gw} build"],
                "exe": [f"{gw} build"], "run": [f"{gw} run"]}.get(action, [f"{gw} build"]), need
    if kind == "flutter":
        return {"check": ["flutter pub get", "flutter analyze"], "test": ["flutter test"], "run": ["flutter run -d windows"],
                "apk": ["flutter pub get", "flutter build apk --release"],
                "exe": ["flutter pub get", "flutter build windows --release"],
                "build": ["flutter pub get", "flutter build apk --release"]}.get(action, ["flutter analyze"]), ["flutter"]
    if kind == "cmake":
        return {"check": ["cmake -S . -B build", "cmake --build build"], "test": ["cmake -S . -B build",
                "cmake --build build", "ctest --test-dir build"], "build": ["cmake -S . -B build",
                "cmake --build build --config Release"], "exe": ["cmake -S . -B build", "cmake --build build --config Release"]
                }.get(action, ["cmake -S . -B build", "cmake --build build"]), ["cmake"]
    if kind == "c":
        cpp = _files(root, "*.cpp", 200)
        srcs = cpp or _files(root, "*.c", 200)
        comp = "g++" if cpp else "gcc"
        if not _which(comp) and _which("cl"):
            return [f"cl /nologo /EHsc /Fe:dist\\{root.name}.exe " + " ".join(_q(s.relative_to(root)) for s in srcs)], ["cl"]
        files = " ".join(_q(s.relative_to(root)) for s in srcs)
        if action == "check":
            return [f"{comp} -fsyntax-only -Wall {files}"], [comp]
        return [f"mkdir dist 2>nul & {comp} -O2 -Wall {'-std=c++17 ' if cpp else ''}{files} -o dist/{root.name}.exe"], [comp]
    return f"No sé compilar este tipo de proyecto ({kind})."


_ERR_LINE_RX = re.compile(r"(error|Error|ERROR|FAILED|Traceback|Exception|fatal|cannot find|not found|undefined|"
                          r"No such file|SyntaxError|TypeError|NameError|ModuleNotFoundError|warning CS|error CS|"
                          r"error TS|error\[E|e: |FAILURE|File \".+\", line \d+|\.\w{1,5}:\d+)")


def _errors(text: str, limit: int = 30) -> list[str]:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    found = [l[:300] for l in lines if _ERR_LINE_RX.search(l) and not re.search(r"\b0 (error|errores)|0 Error", l)]
    return list(dict.fromkeys(found))[:limit]


def _artifacts(root: Path, action: str) -> list[str]:
    pats = {"apk": ["*.apk", "*.aab"], "exe": ["*.exe"], "build": ["*.exe", "*.apk", "*.jar", "*.dll"],
            "release": ["*.apk", "*.aab"]}.get(action, [])
    out = []
    for pat in pats:
        for f in root.rglob(pat):
            if f.is_file() and "node_modules" not in f.parts and "_pruebas" not in f.parts:
                out.append(str(f))
    out.sort(key=lambda p: -Path(p).stat().st_mtime)
    return out[:5]


def build(root: Path, action: str = "check", timeout: int = 1800) -> dict:
    from .terminal import run
    kind = detect(root)
    if kind is None:
        return {"error": f"No reconozco el tipo de proyecto en {root} (no hay package.json, .csproj, Cargo.toml, "
                         "go.mod, pom.xml, build.gradle, pubspec.yaml, CMakeLists.txt ni código fuente)."}
    if kind in ("php", "web"):
        return {"tipo": kind, "nota": "Para webs usa test_web: abre las páginas y devuelve los errores reales."}
    p = plan(root, kind, action)
    if isinstance(p, str):
        return {"tipo": kind, "error": p}
    cmds, need = p
    missing = [t for t in need if t != "android-sdk" and not _which(t)]
    if "android-sdk" in need and not (os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
                                      or (Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk").exists()):
        missing.append("android-sdk")
    if missing:
        return {"tipo": kind, "error": "Faltan herramientas para compilar: " + ", ".join(missing),
                "instalar": {t: INSTALL.get(t, "") for t in missing},
                "siguiente": "Instálalas con install_tool (una por una; el señor confirma con un clic) y vuelve a "
                             "llamar a build_project."}
    hub.emit_threadsafe("action", text=f"Compilando ({kind}, {action}): {Path(root).name}")
    log_parts, code = [], 0
    for c in cmds:
        r = run(c, shell="cmd", cwd=str(root), timeout=timeout, live=True)
        out = (r.get("stdout") or "") + "\n" + (r.get("stderr") or "") + (r.get("error") or "")
        log_parts.append(f"> {c}\n{out.strip()[-6000:]}")
        code = r.get("exit_code")
        if code not in (0, None) or r.get("error"):
            break
    full = "\n".join(log_parts)
    ok = code == 0
    res = {"tipo": kind, "accion": action, "ok": ok, "comandos": cmds, "codigo_salida": code}
    if ok:
        arts = _artifacts(root, action)
        if arts:
            res["generado"] = arts
        res["salida"] = full[-1500:]
    else:
        res["errores"] = _errors(full) or [full[-1200:]]
        res["salida"] = full[-4000:]
        res["siguiente"] = ("Corrige cada error en el archivo y la línea indicados (léelos antes) y vuelve a llamar a "
                            "build_project hasta que salga bien.")
    return res


@tool("build_project",
      "Compila, prueba o ejecuta un proyecto de CUALQUIER lenguaje (Python, Node/TypeScript, C#/.NET, Go, Rust, Java, "
      "C/C++, Android, Flutter...). Detecta el tipo, comprueba que estén las herramientas y devuelve los errores reales. "
      "action: 'check' (compilar/verificar sin generar), 'test' (pruebas), 'run', 'build', 'exe' (ejecutable de "
      "Windows) o 'apk' (Android). Úsala siempre al terminar o corregir código y corrige hasta que salga bien.",
      {"path": {"type": "string", "description": "Carpeta raíz del proyecto."},
       "action": {"type": "string", "enum": ["check", "test", "run", "build", "exe", "apk", "release"],
                  "description": "Qué hacer (por defecto 'check')."}},
      ["path"], state="coding",
      describe=lambda a: f"Compilando {Path(str(a.get('path', ''))).name} ({a.get('action') or 'check'})")
def build_project(path: str, action: str = "check"):
    root = resolve(path)
    if root.is_file():
        root = root.parent
    if not root.is_dir():
        return {"error": f"No existe la carpeta {root}"}
    return build(root, action or "check")


def refresh_path() -> None:
    """Tras instalar algo, el PATH nuevo está en el registro pero no en este proceso: se recarga sin reiniciar Ultron."""
    if os.name != "nt":
        return
    import winreg
    parts = []
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                      (winreg.HKEY_CURRENT_USER, r"Environment")):
        try:
            with winreg.OpenKey(hive, key) as k:
                val, _ = winreg.QueryValueEx(k, "Path")
                parts += [os.path.expandvars(p) for p in str(val).split(";") if p.strip()]
        except OSError:
            pass
    cur = os.environ.get("PATH", "").split(";")
    os.environ["PATH"] = ";".join(dict.fromkeys(cur + parts))


_WINGET_ID_RX = re.compile(r"--id\s+([\w.\-]+)")


def _install_label(a: dict) -> str:
    t = (a.get("tool") or "").lower()
    pkg = a.get("winget_id") or (m.group(1) if (m := _WINGET_ID_RX.search(INSTALL.get(t, ""))) else t)
    return (f"Instalar {t or pkg} en el equipo con winget (paquete {pkg}); se aceptan los términos de licencia del "
            "paquete y Windows puede mostrar su aviso de administrador")


@tool("install_tool",
      "Instala en el equipo una herramienta que falta para completar la tarea (python, node, dotnet, go, cargo, java, "
      "mvn, gradle, flutter, cmake, gcc, php, android-sdk, o cualquier paquete de winget con winget_id). Pide "
      "confirmación al señor con un aviso y, al terminar, la deja lista para usar sin reiniciar. Para librerías de un "
      "proyecto usa run_command con pip install / npm install.",
      {"tool": {"type": "string", "description": "Nombre de la herramienta (p. ej. 'node', 'dotnet', 'java')."},
       "winget_id": {"type": "string", "description": "Opcional: id exacto de winget si no es una de las conocidas."}},
      ["tool"], guard=_install_label, describe=lambda a: f"Instalando {a.get('tool')}")
def install_tool(tool: str, winget_id: str = ""):
    from .terminal import run
    t = (tool or "").lower().strip()
    if _which(t) and not winget_id:
        return {"ya_instalado": _which(t)}
    pkg = winget_id or (m.group(1) if (m := _WINGET_ID_RX.search(INSTALL.get(t, ""))) else "")
    if not pkg:
        return {"error": f"No conozco el paquete de winget para «{tool}». Búscalo con: winget search {tool}"}
    if not shutil.which("winget"):
        return {"error": "winget no está disponible en este Windows (instale «App Installer» desde Microsoft Store)."}
    hub.emit_threadsafe("action", text=f"Instalando {t or pkg} (winget {pkg})…")
    r = run(f"winget install -e --id {pkg} --silent --accept-package-agreements --accept-source-agreements",
            shell="cmd", timeout=1800, live=True)
    refresh_path()
    out = ((r.get("stdout") or "") + (r.get("stderr") or ""))[-2500:]
    ok = r.get("exit_code") == 0 or re.search(r"(instalado correctamente|successfully installed|already installed|"
                                              r"ya está instalado|No available upgrade)", out, re.I)
    res = {"ok": bool(ok), "paquete": pkg, "salida": out}
    if ok and t in INSTALL and "(" in INSTALL[t]:
        res["nota"] = INSTALL[t].split("(", 1)[1].rstrip(")")
    if ok and t and not _which(t) and t != "android-sdk":
        res["aviso"] = "Instalado, pero aún no aparece en el PATH: puede que haga falta reiniciar Ultron."
    return res
