"""Punto de entrada de ULTRON.

    python -m utron_core               → app nativa de Windows (ventana propia WebView2, pantalla completa)
    python -m utron_core --window      → app nativa en ventana normal
    python -m utron_core --browser     → abre la interfaz en el navegador predeterminado
    python -m utron_core --headless    → solo el núcleo (http://127.0.0.1:47800)

Desde la app nativa, el botón «Abrir en navegador» de la barra superior abre la misma
interfaz en el navegador; ambas comparten el mismo núcleo en tiempo real.
"""
from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
import webbrowser

import uvicorn

from . import __version__, config


def _serve() -> uvicorn.Server:
    from .server import app
    server = uvicorn.Server(uvicorn.Config(app, host=config.HOST, port=config.PORT, log_config=None,
                                           log_level="warning", ws_ping_interval=20))
    server.thread = threading.Thread(target=server.run, daemon=True, name="utron-core")
    server.thread.start()
    for _ in range(200):  # espera a que el núcleo arranque (máx. 20 s)
        if server.started:
            break
        time.sleep(0.1)
    return server


def _shutdown(server: uvicorn.Server) -> None:
    """Cierre inmediato y COMPLETO al cerrar la ventana: sin procesos en segundo plano.

    Antes, la escucha del micrófono (un hilo esperando sonido) retrasaba la salida ~20 s
    con el motor cargado y el micrófono abierto.
    """
    try:
        from .tools.terminal import stop_web_servers
        stop_web_servers()
    except Exception:
        pass
    import os
    try:
        from .tools import voice
        voice.stop_wake()                      # suelta el micrófono y la voz
        voice.speaker.stop()
    except Exception:
        pass
    server.should_exit = True                  # cierre ordenado del núcleo (guarda, descarga el modelo)
    t = getattr(server, "thread", None)
    if t:
        t.join(timeout=6)
    try:
        from .core.llm_server import manager
        manager._kill_sync()                   # por si el motor sigue vivo
    except Exception:
        pass
    logging.shutdown()
    os._exit(0)                                # no esperar a hilos que bloquean leyendo el micrófono


def main() -> None:
    ap = argparse.ArgumentParser(prog="utron", description=f"ULTRON V{__version__} — Asistente mayordomo para Windows 11")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--window", action="store_true", help="ventana nativa normal (por defecto, maximizada)")
    mode.add_argument("--fullscreen", action="store_true", help="ventana nativa a pantalla completa (F11 alterna)")
    mode.add_argument("--browser", action="store_true", help="abrir la interfaz en el navegador")
    mode.add_argument("--headless", action="store_true", help="solo el núcleo, sin interfaz")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    # Sin consola (pythonw o Ultron.exe instalado): la salida va a un archivo de registro
    if sys.stdout is None or sys.stderr is None:
        logf = open(config.DATA_DIR / "utron.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or logf
        sys.stderr = sys.stderr or logf
    log_kw = {}
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(name)-14s %(levelname)-7s %(message)s", datefmt="%H:%M:%S", **log_kw)
    url = f"http://{config.HOST}:{config.PORT}/"

    if args.headless:
        print(f"ULTRON núcleo en {url}  (Ctrl+C para salir)")
        from .server import app
        uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info")
        return

    server = _serve()
    if not server.started:
        sys.exit(f"No se pudo iniciar el núcleo en {url} (¿puerto {config.PORT} ocupado?)")

    if not args.browser:
        try:
            import webview  # pywebview → Microsoft Edge WebView2 en Windows 11
        except ImportError:
            logging.warning("pywebview no está instalado: abriendo en el navegador (pip install pywebview)")
            args.browser = True
        else:
            class WindowApi:
                """Controles de ventana llamados desde el HUD (F11 = pantalla completa)."""
                def toggle_fullscreen(self):
                    win.toggle_fullscreen()

                def minimize(self):
                    win.minimize()

            win = webview.create_window(f"U.L.T.R.O.N. V{__version__}", url, js_api=WindowApi(),
                                        fullscreen=args.fullscreen, maximized=not args.fullscreen,
                                        width=1600, height=950, min_size=(1100, 700), background_color="#000000",
                                        text_select=True)
            webview.start(private_mode=False)
            _shutdown(server)

    webbrowser.open(url)
    print(f"ULTRON en {url}  (Ctrl+C para salir)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        _shutdown(server)


if __name__ == "__main__":
    main()
