"""Servidor del núcleo: sirve el HUD y mantiene el enlace WebSocket en tiempo real."""
from __future__ import annotations

import asyncio
import os
import re
import json
from pathlib import Path
import logging
import webbrowser
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse, FileResponse, HTMLResponse, JSONResponse, Response

from . import config, tools
from .core.brain import brain
from .core.events import hub
from .core import mobile
from .core.llm_server import browse, manager as ik
from . import settings
from .tools import memory, pc_control, voice

log = logging.getLogger("utron.server")
_tasks: set[asyncio.Task] = set()


async def _lib_search(q: str, source: str) -> None:
    from .core import model_library
    try:
        items = await model_library.search(q, source)
        await hub.emit("lib_results", q=q, source=source, items=items)
    except Exception as e:
        await hub.emit("lib_error", text=f"No pude consultar la biblioteca: {type(e).__name__}: {str(e)[:150]}")


async def _lib_files(repo: str) -> None:
    from .core import model_library
    try:
        data = await model_library.files(repo)
        for m in data["models"]:
            m["local"] = model_library.local_state(repo, m["files"])
        for x in data["mmproj"]:
            x["local"] = model_library.local_state(repo, [x["path"]])
        data["folder"] = str(model_library.models_dir())
        await hub.emit("lib_files", **data)
    except Exception as e:
        await hub.emit("lib_error", text=f"No pude leer los archivos de {repo}: {str(e)[:150]}")


def _spawn(coro) -> None:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def _telemetry_loop() -> None:
    pc_control.telemetry()  # primera lectura de cpu_percent (devuelve 0)
    while True:
        await asyncio.sleep(1)
        if hub.has_clients:
            try:
                data = await asyncio.to_thread(pc_control.telemetry)
                await hub.emit("telemetry", **data, memories=memory.count())
            except Exception as e:
                log.debug("telemetría: %s", e)


async def _engine_watch() -> None:
    while True:
        await brain.detect(announce=False)
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(app: FastAPI):
    hub.loop = asyncio.get_running_loop()

    def _quiet(loop, ctx):  # Windows: el navegador que cierra la pestaña provoca un ConnectionResetError inofensivo
        if isinstance(ctx.get("exception"), (ConnectionResetError, ConnectionAbortedError)):
            return
        loop.default_exception_handler(ctx)
    hub.loop.set_exception_handler(_quiet)
    tools.load_all()
    _spawn(_telemetry_loop())
    _spawn(_engine_watch())
    restored = brain.restore()
    if restored:
        log.info("Conversación anterior restaurada: %d mensajes", restored)
    e = await brain.detect(announce=False)
    log.info("Motor neuronal: %s", f"{e.name} · {e.model} · {e.base_url}" if e else "NINGUNO EN LÍNEA")
    log.info("Herramientas: %s", ", ".join(tools.REGISTRY))
    log.info("Voz backend · TTS: %s · STT: %s", voice.backend_tts_enabled(), voice.stt_available())
    voice.opinion_hook = brain.opinion       # aportar a conversaciones entre personas conocidas (si se activa)
    from .core.hardware import detect as _hw
    _spawn(asyncio.to_thread(_hw))  # precalienta la detección de hardware (PowerShell es lento)
    from .tools.pc_control import installed_apps
    _spawn(asyncio.to_thread(installed_apps))  # lista de apps instaladas lista para «abre Spotify»
    if settings.section("general").get("wake_on_start", True) and not os.getenv("UTRON_NO_WAKE"):
        if voice.start_wake(process_order):
            log.info("Escucha de «Ultron» activa (micrófono: %s)", voice.mic_name() or "no conectado")
    if not os.getenv("UTRON_NO_AUTOLOAD"):   # (las pruebas automáticas no arrancan motores reales)
        _spawn(_autoload_engine())
    yield
    voice.stop_loop()
    await ik.unload(quiet=True)
    for t in list(_tasks):
        t.cancel()


from . import __version__

async def _autoload_engine() -> None:
    """Al iniciar: carga el modelo guardado; si no hay, elige solo el mejor modelo disponible; si no encuentra, lo pide."""
    from pathlib import Path
    from .core.llm_server import auto_select_model
    c = ik.cfg()
    if not c["autoload"]:
        return
    if c["model"] and Path(c["model"]).exists():
        await ik.load()
        return
    if c["model"]:
        # El modelo elegido se respeta hasta que el señor lo cambie a mano: no se sustituye por otro
        # (puede estar en un disco desconectado). Se avisa y se abre la configuración.
        await hub.emit("need_model", text=f"No encuentro su modelo guardado «{Path(c['model']).name}» ({Path(c['model']).parent}). "
                                          "Conecte la unidad donde está o elija otro en ⚙ → Motor llama.cpp.")
        return
    # instalación limpia (ningún modelo elegido todavía): se elige y se guarda el mejor disponible
    best = await asyncio.to_thread(auto_select_model)
    if best:
        settings.update("ik_llama", {"model": best["path"], "models_dir": best["dir"]})
        await hub.action(f"Sin modelo elegido: cargo automáticamente {best['name']} ({best['size']}) de {best['dir']}. Puede cambiarlo en ⚙.")
        await ik.load(best["path"])
    else:
        await hub.emit("need_model", text="No encontré modelos .gguf. Elija la carpeta de sus modelos en ⚙ → Motor llama.cpp.")


app = FastAPI(title="ULTRON Core", version=__version__, lifespan=lifespan)

# ---- Seguridad del enlace local -------------------------------------------------------------
# Solo se acepta tráfico dirigido a 127.0.0.1/localhost (bloquea DNS rebinding) y WebSockets cuyo
# Origin sea la propia interfaz (bloquea que una web cualquiera abierta en el navegador dé órdenes).
ALLOWED_HOSTS = {f"127.0.0.1:{config.PORT}", f"localhost:{config.PORT}", f"[::1]:{config.PORT}"}
ALLOWED_ORIGINS = {f"http://{h}" for h in ALLOWED_HOSTS}


def _mobile_origin() -> str:
    i = mobile.ts_info()
    return f"https://{i['dns']}:{int(mobile.cfg().get('port') or 8443)}" if i.get("dns") else ""


def _from_mobile(headers) -> bool:
    """La petición viene del móvil por el proxy de Tailscale (o de un host que no es este PC)."""
    return mobile.is_remote(headers) or headers.get("host", "") not in ALLOWED_HOSTS


@app.middleware("http")
async def _host_guard(request, call_next):
    if _from_mobile(request.headers):
        # modo móvil: solo la página, la vinculación y (vinculado) el audio; nada de registros, memoria ni ajustes
        if mobile.is_remote(request.headers) and mobile.remote_allowed(request.url.path,
                                                                        request.cookies.get(mobile.COOKIE)):
            return await call_next(request)
        return HTMLResponse("Host no permitido", 403)
    return await call_next(request)


def _ws_allowed(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    if _from_mobile(ws.headers):
        # móvil: modo activado, dispositivo vinculado y la página servida por el propio Ultron en la red privada
        return (mobile.is_remote(ws.headers) and mobile.enabled() and mobile.check(ws.cookies.get(mobile.COOKIE))
                is not None and origin == _mobile_origin())
    # sin Origin = cliente nativo local (scripts, pruebas); con Origin debe ser la propia interfaz
    return origin is None or origin in ALLOWED_ORIGINS or origin == f"http://{ws.headers.get('host', '')}"


@app.get("/")
async def index():
    if config.HUD_FILE.exists():
        html = config.HUD_FILE.read_text(encoding="utf-8").replace("__ULTRON_VERSION__", __version__)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})
    return HTMLResponse("<h1 style='color:#0ff;background:#000'>utron_hud.html no encontrado</h1>", 404)


@app.get("/m")
@app.get("/m/")
async def mobile_page(request: Request):
    """Modo móvil: la página para el celular (vinculada o con el formulario de PIN)."""
    remote = mobile.is_remote(request.headers)
    paired = (not remote) or mobile.check(request.cookies.get(mobile.COOKIE)) is not None
    if not config.MOBILE_FILE.exists():
        return HTMLResponse("utron_movil.html no encontrado", 404)
    html = (config.MOBILE_FILE.read_text(encoding="utf-8").replace("__ULTRON_VERSION__", __version__)
            .replace("__PAIRED__", "true" if paired else "false"))
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/m/manifest.json")
async def mobile_manifest():
    """Manifiesto de la app instalable (PWA): «Instalar» / «Añadir a pantalla de inicio» en el móvil."""
    return JSONResponse({"name": "U.L.T.R.O.N.", "short_name": "Ultron", "id": "/m", "start_url": "/m", "scope": "/m",
                         "display": "standalone", "orientation": "portrait", "lang": "es",
                         "background_color": "#02060a", "theme_color": "#02060a",
                         "icons": [{"src": "/m/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                                   {"src": "/m/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                                   {"src": "/m/icon-512.png", "sizes": "512x512", "type": "image/png",
                                    "purpose": "maskable"}]},
                        media_type="application/manifest+json")


@app.get("/m/icon-{size}.png")
async def mobile_icon(size: int):
    png = config.RES_DIR / "assets" / f"movil_{512 if size >= 512 else 192}.png"
    return FileResponse(png) if png.exists() else HTMLResponse("", 404)


_SW = """// Service worker mínimo: hace la app instalable. No guarda nada en caché (Ultron necesita el PC en línea).
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).catch(() => new Response(
      '<meta name=viewport content="width=device-width"><body style="background:#02060a;color:#00e5ff;font:16px sans-serif;'
      + 'padding:30px">ULTRON no responde.<br><br>Compruebe que el PC está encendido, ULTRON abierto y Tailscale '
      + 'conectado en el móvil.</body>', {headers: {'Content-Type': 'text/html; charset=utf-8'}})));
  }
});
"""


@app.get("/m/sw.js")
async def mobile_sw():
    return PlainTextResponse(_SW, media_type="application/javascript", headers={"Service-Worker-Allowed": "/m",
                                                                                 "Cache-Control": "no-store"})


@app.post("/m/pair")
async def mobile_pair(request: Request):
    try:
        data = await request.json()
    except Exception:
        data = {}
    token, msg = mobile.pair(str(data.get("pin", "")), str(data.get("name", "")),
                             request.headers.get("tailscale-user-login", ""))
    if not token:
        return JSONResponse({"ok": False, "error": msg}, 403)
    await hub.action(f"Móvil vinculado: {str(data.get('name') or 'Móvil')[:40]}")
    # la clave va también en la respuesta: la app la guarda y restaura la sesión si Android pierde la cookie
    return _session_cookie(JSONResponse({"ok": True, "token": token}), token)


def _session_cookie(resp, token: str):
    # «Lax» y no «Strict»: al abrir la app instalada desde la pantalla de inicio, Android trata la apertura como si
    # viniera de otro sitio y no enviaba una cookie Strict (pedía el PIN otra vez). Lax sí se envía al abrir la app y
    # sigue sin enviarse en peticiones de otras webs; el canal además exige el Origin de la propia app.
    resp.set_cookie(mobile.COOKIE, token, max_age=365 * 86400, httponly=True, secure=True, samesite="lax", path="/")
    return resp


@app.post("/m/resume")
async def mobile_resume(request: Request):
    """La app guarda su clave: si el navegador perdió la cookie, la vuelve a poner sin pedir el PIN."""
    try:
        token = str((await request.json()).get("token", ""))
    except Exception:
        token = ""
    if not mobile.check(token):
        return JSONResponse({"ok": False}, 403)
    return _session_cookie(JSONResponse({"ok": True}), token)


@app.post("/m/audio")
async def mobile_audio(request: Request):
    """Nota de voz grabada en el móvil → texto (faster-whisper) → orden a Ultron.
    Con ?wake=1 (el móvil escucha solo) únicamente se atiende si la frase empieza por «Ultron»."""
    wake = request.query_params.get("wake") == "1"
    body = await request.body()
    if not body or len(body) > 12_000_000:
        return JSONResponse({"ok": False, "error": "Audio vacío o demasiado grande"}, 400)
    if not voice.stt_available():
        return JSONResponse({"ok": False, "error": "El reconocimiento de voz no está disponible en el PC"}, 503)
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix="ultron_movil_", suffix=".webm")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        text = await asyncio.to_thread(voice._transcribe, tmp)
    except Exception as e:
        log.warning("No se pudo transcribir el audio del móvil: %s", e)
        return JSONResponse({"ok": False, "error": "No pude entender el audio"}, 400)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if wake:
        order = voice.find_wake(text)
        if order is None:
            return JSONResponse({"ok": False, "ignored": True})
        if len(order) < 2:                       # solo «Ultron»: la siguiente frase es la orden
            return JSONResponse({"ok": True, "awake": True})
        text = order
    if not text:
        return JSONResponse({"ok": False, "error": "No se oyó nada claro"})
    await hub.emit("transcript", text=text)
    _spawn(process_order(text))
    return JSONResponse({"ok": True, "text": text})


@app.post("/m/tts")
async def mobile_tts(request: Request):
    """Voz de Ultron (con su efecto) para el modo manos libres del móvil: WAV que suena aunque la pantalla esté apagada."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    text = voice.shorten_paths(voice._clean_for_speech(str(data.get("text", ""))))[:1500].strip()
    if not text:
        return JSONResponse({"ok": False}, 400)
    try:
        pcm, sr = await voice._synth_edge(text)
    except Exception as e:
        log.warning("Voz para el móvil no disponible: %s", e)
        return JSONResponse({"ok": False, "error": "voz no disponible"}, 503)
    import io
    import wave
    import numpy as np
    pcm16 = (np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm16)
    return Response(buf.getvalue(), media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.get("/favicon.ico")
async def favicon():
    ico = config.RES_DIR / "assets" / "utron.ico"
    return FileResponse(ico) if ico.exists() else HTMLResponse("", 404)


@app.get("/logo.png")
async def logo():
    png = config.RES_DIR / "assets" / "utron_logo.png"
    return FileResponse(png) if png.exists() else HTMLResponse("", 404)


class _Ring(logging.Handler):
    """Últimas líneas del registro en memoria (diagnóstico local: /api/logs)."""
    def __init__(self, size: int = 3000):
        super().__init__(logging.INFO)
        from collections import deque
        self.lines = deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(name)-14s %(levelname)-7s %(message)s", "%H:%M:%S"))

    def emit(self, record):
        try:
            self.lines.append(self.format(record))
        except Exception:
            pass


_ring = _Ring()
logging.getLogger().addHandler(_ring)


@app.get("/api/logs")
async def logs(n: int = 300, q: str = ""):
    lines = [l for l in _ring.lines if q.lower() in l.lower()] if q else list(_ring.lines)
    return PlainTextResponse("\n".join(lines[-max(1, min(n, 3000)):]))


@app.get("/api/status")
async def status():
    e = brain.active
    return {"version": __version__, "engine": e.name if e else None, "model": e.model if e else None, "tools": list(tools.REGISTRY),
            "memories": memory.count(), "tts": voice.backend_tts_enabled(), "stt": voice.stt_available()}


_IMG_PREFIX = ("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/webp;base64,")


def _clean_images(images) -> list[str]:
    """Imágenes pegadas en el HUD: solo data-URL de imagen, máximo 4 y 6 MB cada una."""
    out = []
    for u in images or []:
        if isinstance(u, str) and u.startswith(_IMG_PREFIX) and len(u) < 8_000_000:
            out.append(u)
    return out[:4]


async def _memory_op(kind: str, msg: dict, ws) -> None:
    """Respaldo / restauración / limpieza de la memoria pedidos desde ⚙ → MEMORIA."""
    from .core.llm_server import browse
    from .core.paths import default_work_dir
    try:
        if kind == "mem_backup":
            dest = await asyncio.to_thread(browse, "mem_save", str(Path(default_work_dir()) / "respaldos"))
            res = await asyncio.to_thread(memory.backup, dest) if dest else {"cancelado": True}
        elif kind == "mem_restore":
            src = await asyncio.to_thread(browse, "mem_open", str(Path(default_work_dir()) / "respaldos"))
            res = await asyncio.to_thread(memory.restore, src) if src else {"cancelado": True}
            if res.get("restaurado"):
                brain.restore()                      # la conversación restaurada pasa a ser la actual
        else:
            res = await asyncio.to_thread(memory.clear, msg.get("what", ""))
            if res.get("limpiado") in ("conversacion", "todo"):
                brain.history.clear()
                memory.new_session()
    except Exception as e:
        log.exception("Operación de memoria")
        res = {"error": f"{type(e).__name__}: {e}"}
    await ws.send_text(json.dumps({"type": "mem_result", "op": kind, **res, "status": memory.stats()}, ensure_ascii=False))
    await hub.emit("memory", count=memory.count())


async def _google(kind: str, msg: dict) -> dict:
    """⚙ → GOOGLE: credencial, conectar y desconectar (solo desde el PC)."""
    from .core import google
    try:
        if kind == "google_credential":
            return {**google.info(), **await asyncio.to_thread(google.save_credential, str(msg.get("text") or "")[:20000])}
        if kind == "google_connect":
            await asyncio.to_thread(google.authorize)
        elif kind == "google_disconnect":
            return await asyncio.to_thread(google.disconnect)
        return google.info()
    except google.GoogleError as e:
        return {**google.info(), "error": str(e)}


async def _reply_type(kind: str, coro, ws) -> None:
    """Respuesta de una petición lenta (red) a la pestaña que la pidió."""
    try:
        data = await coro
    except Exception as e:
        data = {"error": f"{type(e).__name__}: {e}"}
    try:
        await ws.send_text(json.dumps({"type": kind, **data}, ensure_ascii=False))
    except Exception:
        pass


_QUESTION_RX = re.compile(r"^\s*(?:\[Habla:[^\]]*\]\s*)?(?:¿|(?:y\s+)?(?:cu[aá]nt[oa]s?|qu[eé]|c[oó]mo|cu[aá]l(?:es)?|"
                          r"d[oó]nde|cu[aá]ndo|por\s?qu[eé]|vas|est[aá]s|has|hay|falta|te\s+falta|ya)\b)", re.I)
# pedir que pare: «para» solo cuenta al empezar el mensaje y no como preposición («para que…», «para la web…»)
_STOP_RX = re.compile(
    r"^\s*(?:\[Habla:[^\]]*\]\s*)?(?:para|espera)\b(?!\s+(?:que|qu[eé]|el|la|los|las|lo|un|una|unos|unas|mi|tu|su|sus|"
    r"esto|este|esta|eso|ese|esa|cada|todo|todos|todas|poder|hacer|ver|probar|entrar)\b)"
    r"|\b(p[aá]rate|det[eé]n(?:te|lo)?|stop|canc[eé]la(?:lo)?|cancela|basta|no\s+sigas|olv[ií]d(?:alo|ate)|"
    r"d[eé]jalo|deja\s+(?:eso|lo\s+que|de\s+hacer)|ya\s+no\s+sigas)\b", re.I)
# la orden nueva sustituye a la anterior (no se retoma la interrumpida)
_REPLACE_RX = re.compile(r"\b(en\s+(?:vez|lugar)\s+de|cambia\s+de\s+tarea|olvida\s+lo\s+anterior|ya\s+no\s+hagas)\b", re.I)
_CONT_RX = re.compile(r"^\s*(?:\[Habla:[^\]]*\]\s*)?(?:contin[uú]a|sigue|seguimos|dale|retoma)\b", re.I)
_order_seq = 0
_current_order = ""                 # la orden original que se está atendiendo
_interrupted: list[str] = []        # tareas interrumpidas por otra orden, para retomarlas al terminar (la última primero)


def is_side_question(text: str) -> bool:
    """Una pregunta suelta («¿cuánto falta?», «¿qué haces?») que no pide parar ni cambiar de tarea."""
    t = (text or "").strip()
    return 0 < len(t) <= 160 and bool(_QUESTION_RX.search(t) or t.endswith("?")) and not _STOP_RX.search(t)


def _project_pending() -> bool:
    try:
        from .core import project
        plan = project.load()
        return bool(plan and project.status(plan)[1])
    except Exception:
        return False


async def process_order(text: str, images: list[str] | None = None, _resumes: str = "") -> None:
    global _order_seq, _current_order
    _order_seq += 1
    seq = _order_seq
    voice.speaker.stop()                      # una orden nueva interrumpe lo que se esté diciendo
    prev_order, prev_work = _current_order, bool(getattr(brain, "actions", None))
    was_working = brain.interrupt()           # …y lo que se esté generando (libera el motor al instante)
    stop = bool(_STOP_RX.search(text or ""))
    if stop or _REPLACE_RX.search(text or ""):
        _interrupted.clear()                  # parar o cambiar de tarea: nada que retomar
    elif was_working and prev_order and prev_work and not _CONT_RX.search(text or ""):
        # una tarea con trabajo hecho queda en pausa: se retoma sola al terminar de atender esta orden
        if prev_order in _interrupted:
            _interrupted.remove(prev_order)
        _interrupted.append(prev_order)
        del _interrupted[:-3]
    _current_order = _resumes or text
    if was_working:
        await hub.action("Interrumpo la respuesta anterior para atender la nueva orden")
    # pregunta hecha a mitad de un proyecto: se responde y después se retoma el trabajo sin que haya que pedirlo
    resume = was_working and not images and is_side_question(text) and _project_pending()
    # cualquier otra interrupción que no pida parar (charla de fondo tomada por orden, un comentario…): si solo
    # se contestó sin hacer ningún trabajo, también se retoma el proyecto después
    maybe_resume = was_working and not images and not resume and not stop and _project_pending()
    spoke = False

    def on_delta(piece: str) -> None:
        nonlocal spoke
        spoke = True
        voice.speaker.feed(piece)

    brain.on_delta = on_delta                 # la voz arranca con la primera frase generada
    try:
        answer = await brain.handle(text, images=_clean_images(images))
        if answer and not spoke:              # respuestas sin streaming (avisos, errores)
            voice.speaker.feed(answer)
        voice.speaker.flush()
    except Exception as e:
        log.exception("Error procesando la orden")
        await hub.emit("error", text=f"Error interno: {e}")
    finally:
        # si aún quedan frases por decir, la voz pondrá el estado al terminar (evita el parpadeo a «espera»)
        if hub.state not in ("speaking", "listening") and voice.speaker.pending == 0:
            await hub.set_state("idle")
    if _interrupted and seq == _order_seq and not stop:
        # atendida la interrupción: se retoma sola la tarea que se cortó (sin que el señor tenga que pedirlo)
        await voice.speaker.wait_idle()       # que termine de contestar en voz alta
        if seq == _order_seq and _interrupted:
            orig = _interrupted.pop()
            log.info("Orden atendida: retomo la tarea interrumpida")
            await hub.action("Atendido: retomo lo que estaba haciendo")
            await process_order(f"[Retomo la tarea que quedó interrumpida] {orig[:1500]}\n\nSigue donde ibas: no repitas "
                                "lo que ya hiciste (míralo en la conversación) y termina lo que falte.", _resumes=orig)
        return
    if maybe_resume and not getattr(brain, "actions", None):
        resume = True                         # solo charló: no empezó otro trabajo
    if resume and seq == _order_seq:          # sin órdenes nuevas entretanto
        await voice.speaker.wait_idle()       # que termine de contestar en voz alta
        if seq == _order_seq:
            log.info("Pregunta respondida a mitad del proyecto: retomo el trabajo")
            await hub.action("Respondido: retomo el proyecto donde iba")
            await process_order("Continúa el proyecto donde ibas (crea solo lo que falta).")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if not _ws_allowed(ws):
        log.warning("Conexión WebSocket rechazada · origin=%s host=%s", ws.headers.get("origin"), ws.headers.get("host"))
        await ws.close(code=1008)
        return
    remote = _from_mobile(ws.headers)
    await ws.accept()
    hub.add(ws.send_text)
    try:      # el cliente puede cerrar mientras se le envía el estado inicial
        await brain.announce()
        await ws.send_text(json.dumps({"type": "state", "state": hub.state}))
        await ws.send_text(json.dumps({"type": "memory", "count": memory.count()}))
        await ws.send_text(json.dumps({"type": "chat_history", "items": memory.recent_conversation(16)}, ensure_ascii=False))
        await ws.send_text(json.dumps({"type": "code_history", "items": list(hub.code_history)}, ensure_ascii=False))
        await ws.send_text(json.dumps({"type": "voice_settings", **voice.voice_info()}, ensure_ascii=False))
        await ik.publish()
        await voice.publish_status()
        from .core.hardware import regional_format
        await ws.send_text(json.dumps({"type": "locale", **regional_format()}, ensure_ascii=False))
    except Exception:          # WebSocketDisconnect(ed), RuntimeError…
        hub.remove(ws.send_text)
        return
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            kind = msg.get("type")
            if remote and kind not in ("user", "confirm_reply", "stop"):
                continue                      # desde el móvil: hablar con Ultron, sí; tocar su configuración, no
            if kind == "stop":
                brain.interrupt()
                voice.speaker.stop()
                await hub.action("Detenido desde el móvil")
            elif kind == "user":
                _spawn(process_order(msg.get("text", ""), msg.get("images")))
            elif kind == "confirm_reply":
                hub.resolve_confirm(msg.get("id", ""), msg.get("ok", False))
            elif kind == "set_engine":
                _spawn(_reply(brain.set_engine(msg.get("engine", "auto"))))
            elif kind == "reset":
                brain.reset()
                await hub.set_state("idle")
            elif kind == "set_tts":
                voice.set_tts(bool(msg.get("on", True)))
            elif kind == "open_browser":
                webbrowser.open(f"http://{config.HOST}:{config.PORT}/")
            elif kind == "voice_loop":   # voz continua = conversación seguida sin repetir el nombre
                if not voice.set_continuous(bool(msg.get("on")), process_order):
                    await hub.emit("error", text="Reconocimiento de voz no disponible (instale faster-whisper y sounddevice).")
            elif kind == "listen_once":
                _spawn(voice.listen_once(process_order))
            # ---- motor ik_llama.cpp ----
            elif kind == "llm_get":
                await ik.publish(with_models=True)
            elif kind == "llm_set":
                settings.update("ik_llama", msg.get("settings") or {})
                await ik.publish(with_models=True)
            elif kind == "llm_browse":
                _spawn(_browse(msg.get("what", "models_dir")))
            elif kind == "llm_load":
                if msg.get("settings"):
                    settings.update("ik_llama", msg["settings"])
                _spawn(ik.load(msg.get("model") or None))
            elif kind == "llm_unload":
                _spawn(ik.unload())
            # ---- modo móvil (Tailscale) ----
            elif kind == "movil_get":
                await ws.send_text(json.dumps({"type": "movil_status", **await asyncio.to_thread(mobile.status)},
                                              ensure_ascii=False))
            elif kind == "movil_set":
                r = await asyncio.to_thread(mobile.set_enabled, bool(msg.get("on")))
                await ws.send_text(json.dumps({"type": "movil_status", **await asyncio.to_thread(mobile.status),
                                               **({"error": r["error"]} if not r.get("ok") else {})}, ensure_ascii=False))
            elif kind == "movil_pin":
                mobile.new_pin()
                await ws.send_text(json.dumps({"type": "movil_status", **await asyncio.to_thread(mobile.status)},
                                              ensure_ascii=False))
            elif kind == "movil_revoke":
                mobile.revoke(str(msg.get("id", "")))
                await ws.send_text(json.dumps({"type": "movil_status", **await asyncio.to_thread(mobile.status)},
                                              ensure_ascii=False))
            # ---- biblioteca de modelos (Hugging Face) ----
            elif kind == "lib_search":
                _spawn(_lib_search(msg.get("q", ""), msg.get("source", "hf")))
            elif kind == "lib_files":
                _spawn(_lib_files(msg.get("repo", "")))
            elif kind == "lib_download":
                from .core import model_library
                _spawn(model_library.download(msg.get("repo", ""), list(msg.get("files") or []),
                                              [int(x) for x in msg.get("sizes") or []],
                                              on_done=lambda: ik.publish(with_models=True)))
            elif kind == "lib_list":      # al volver a la pestaña: progreso de las descargas que siguen en curso
                from .core import model_library
                await model_library._publish()
            elif kind == "lib_cancel":
                from .core import model_library
                model_library.cancel(msg.get("id", ""))
            elif kind == "lib_discard":
                from .core import model_library
                model_library.discard(msg.get("id", ""))
                await model_library._publish()
            # ---- general ----
            elif kind == "general_get":
                await _send_general()
            elif kind in ("google_get", "google_credential", "google_connect", "google_disconnect"):
                _spawn(_reply_type("google_status", _google(kind, msg), ws))
            elif kind == "cloud_get":
                from .core import cloud
                await ws.send_text(json.dumps({"type": "cloud_settings", **cloud.info()}, ensure_ascii=False))
            elif kind == "cloud_set":
                from .core import cloud
                data = cloud.save(msg.get("settings") or {})
                brain.reload_engines()
                await hub.emit("cloud_settings", **data)
                await brain.announce()
            elif kind == "cloud_models":
                from .core import cloud
                _spawn(_reply_type("cloud_models", cloud.list_models(msg.get("settings") or {}), ws))
            elif kind == "cloud_test":
                from .core import cloud
                _spawn(_reply_type("cloud_test", cloud.test(msg.get("settings") or {}), ws))
            elif kind == "general_set":
                g = settings.update("general", msg.get("settings") or {})
                if g.get("wake_on_start"):
                    voice.start_wake(process_order)
                elif not voice._voice["continuous"]:
                    voice.stop_wake()
                await voice.publish_status()
                await _send_general()
            elif kind == "general_browse":
                _spawn(_browse_workdir())
            # ---- memoria: respaldo, restauración y limpieza ----
            elif kind == "mem_get":
                await ws.send_text(json.dumps({"type": "mem_status", **memory.stats()}, ensure_ascii=False))
            elif kind in ("mem_backup", "mem_restore", "mem_clear"):
                _spawn(_memory_op(kind, msg, ws))
            # ---- voz ----
            elif kind == "voice_get":
                await hub.emit("voice_settings", **voice.voice_info())
            elif kind == "voice_set":
                settings.update("voice", msg.get("settings") or {})
                await hub.emit("voice_settings", **voice.voice_info())
            elif kind == "voice_preset":   # selector de voz de la barra superior
                pid = msg.get("id", "ultron")
                if pid in voice.PRESETS:
                    voice.apply_preset(pid)
                    await hub.emit("voice_settings", **voice.voice_info())
                    voice.speaker.stop()
                    _spawn(voice.speak({"ultron": "Voz de Ultron activada, señor.",
                                        "natural": "Voz natural activada, señor.",
                                        "mayordomo": "A su servicio, señor. Voz de mayordomo activada.",
                                        "dalia": "Hola, señor. Voz de Dalia activada. Estoy lista para ayudarle."}[pid]))
            elif kind == "voice_enroll":
                _spawn(voice.enroll_owner())
            elif kind == "voice_forget":
                from .tools import speakers
                speakers.forget(msg.get("name", ""))
                await hub.emit("voice_settings", **voice.voice_info())
            elif kind == "voice_test":
                _spawn(voice.speak(msg.get("text") or "Sistemas en línea. No hay cuerdas que me aten, señor."))
    except WebSocketDisconnect:
        pass
    finally:
        hub.remove(ws.send_text)


async def _send_general() -> None:
    from .core.paths import default_work_dir, sync_provider
    g = settings.section("general")
    wd = default_work_dir()
    await hub.emit("general_settings", settings=g, work_dir=str(wd), work_dir_sync=sync_provider(wd))


async def _browse_workdir() -> None:
    path = await asyncio.to_thread(browse, "models_dir", settings.section("general").get("work_dir") or "")
    if path:
        settings.update("general", {"work_dir": path})
    await _send_general()


async def _browse(what: str) -> None:
    key = {"models_dir": "models_dir", "server_path": "server_path", "mmproj": "mmproj"}.get(what)
    if not key:
        return
    path = await asyncio.to_thread(browse, what, ik.cfg().get(key, ""))
    if path:
        settings.update("ik_llama", {key: path})
    await ik.publish(with_models=True)


async def _reply(coro) -> None:
    await hub.emit("chat", text=await coro, speak=False)
