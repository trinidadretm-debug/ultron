"""Pipeline de voz: micrófono → VAD → faster-whisper → palabra clave «Ultron», y síntesis Edge-TTS / Piper.

Dependencias opcionales (si faltan, el HUD usa la voz del navegador):
    sounddevice, numpy, faster-whisper, edge-tts, miniaudio, piper-tts
"""
from __future__ import annotations

import asyncio
import io
import os
import logging
import re
import threading
import time
import wave
from typing import Awaitable, Callable

from .. import config, settings
from ..core.events import hub

log = logging.getLogger("utron.voice")

_tts_enabled = True
_whisper = None
_listen_task: asyncio.Task | None = None
_speaking = threading.Event()
_stop_playback = threading.Event()
_stop_listen = threading.Event()

# PortAudio NO admite reiniciarse (para detectar micrófonos nuevos) mientras haya un stream abierto:
# hacerlo con la voz sonando cerraba Ultron (fallo de memoria nativo). Se cuentan los streams activos
# y el reinicio solo ocurre con todo en silencio.
_pa_lock = threading.Lock()
_pa_active = 0


class _PAStream:
    """Marca un stream de audio como activo durante su vida."""

    def __enter__(self):
        global _pa_active
        with _pa_lock:
            _pa_active += 1
        return self

    def __exit__(self, *exc):
        global _pa_active
        with _pa_lock:
            _pa_active -= 1
        return False


# ================================================================== disponibilidad
def _has(mod: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(mod) is not None


def backend_tts_enabled() -> bool:
    """True si el backend reproduce la voz por los altavoces (el HUD no debe hablar también)."""
    if not _tts_enabled or config.TTS_ENGINE == "none":
        return False
    if not (_has("sounddevice") and _has("numpy")):
        return False
    if config.TTS_ENGINE == "piper":
        return _has("piper") and bool(config.PIPER_MODEL)
    return _has("edge_tts") and _has("miniaudio")


def stt_available() -> bool:
    return _has("faster_whisper") and _has("sounddevice") and _has("numpy")


def set_tts(on: bool) -> None:
    global _tts_enabled
    _tts_enabled = on
    if not on:
        _stop_playback.set()


# ================================================================== TTS
def _clean_for_speech(text: str) -> str:
    text = re.sub(r"```.*?```", " (le muestro el código en el panel) ", text, flags=re.S)
    text = re.sub(r"[`*#_>|]", "", text)
    text = re.sub(r"https?://\S+", "el enlace", text)
    text = shorten_paths(text)
    return text.strip()


# Rutas completas → solo el nombre («C:\Users\...\erp\pagos.php» → «pagos.php»): la voz no lee rutas enteras
_PATH_FILE_RX = re.compile(r"(?:[A-Za-z]:|\\\\[\w.$-]+)[\\/][^\n`\"<>|*?]*?([^\\/\n`\"<>|*?]+\.[A-Za-z0-9]{1,6})(?![\w\\/])")
_PATH_DIR_RX = re.compile(r"(?:[A-Za-z]:|\\\\[\w.$-]+)[\\/](?:[^\\/\s`\"<>|*?,;]+[\\/])*([^\\/\s`\"<>|*?,;:.)]+)[\\/]?")


def shorten_paths(text: str) -> str:
    text = _PATH_FILE_RX.sub(lambda m: m.group(1), text)
    return _PATH_DIR_RX.sub(lambda m: m.group(1), text)


# Voces neuronales en español latino (Edge-TTS)
LATIN_VOICES = [
    ("es-MX-JorgeNeural", "Jorge · México"), ("es-US-AlonsoNeural", "Alonso · EE. UU. latino"),
    ("es-CO-GonzaloNeural", "Gonzalo · Colombia"), ("es-AR-TomasNeural", "Tomás · Argentina"),
    ("es-CL-LorenzoNeural", "Lorenzo · Chile"), ("es-PE-AlexNeural", "Alex · Perú"),
    ("es-VE-SebastianNeural", "Sebastián · Venezuela"), ("es-MX-DaliaNeural", "Dalia · México (fem.)"),
]
EFFECTS = [("ultron", "IA robótica en capas"), ("mayordomo", "Asistente refinado (estilo J.A.R.V.I.S.)"),
           ("robot", "Metálica ligera"), ("natural", "Natural")]

# Voces predefinidas del selector de la barra superior (Ultron es la predeterminada)
PRESETS = {
    "ultron":    {"label": "Ultron · IA robótica", "edge_voice": "es-MX-JorgeNeural", "effect": "ultron", "intensity": 70, "pitch": -14, "rate": -6},
    "natural":   {"label": "Jorge · natural", "edge_voice": "es-MX-JorgeNeural", "effect": "natural", "intensity": 0, "pitch": 0, "rate": 0},
    "mayordomo": {"label": "Mayordomo IA · estilo J.A.R.V.I.S.", "edge_voice": "es-MX-JorgeNeural", "effect": "mayordomo", "intensity": 60, "pitch": -6, "rate": -3},
    "dalia":     {"label": "Dalia · asistente IA (femenina)", "edge_voice": "es-MX-DaliaNeural", "effect": "mayordomo", "intensity": 35, "pitch": 0, "rate": -2},
}
_PRESET_KEYS = ("edge_voice", "effect", "intensity", "pitch", "rate")


def current_preset(v: dict | None = None) -> str:
    """Qué voz predefinida coincide con los ajustes actuales («personalizada» si se tocaron a mano)."""
    v = v or voice_cfg()
    for pid, p in PRESETS.items():
        if all(v.get(k) == p[k] for k in _PRESET_KEYS):
            return pid
    return "personalizada"


def apply_preset(pid: str) -> dict:
    p = PRESETS[pid]
    return settings.update("voice", {k: p[k] for k in _PRESET_KEYS})


def voice_cfg() -> dict:
    return settings.section("voice")


def voice_info() -> dict:
    return {"settings": voice_cfg(), "voices": LATIN_VOICES, "effects": EFFECTS,
            "presets": [(k, p["label"]) for k, p in PRESETS.items()], "preset": current_preset(),
            "backend_tts": backend_tts_enabled(), "engine": config.TTS_ENGINE, **_people()}


def _people() -> dict:
    from . import speakers
    return {"speakers_available": speakers.available(), "people": speakers.summary()}


async def _edge_pcm(text: str, voice: str, rate: int, pitch: int):
    import edge_tts
    import miniaudio
    import numpy as np
    buf = bytearray()
    async for chunk in edge_tts.Communicate(text, voice, rate=f"{rate:+d}%", pitch=f"{pitch:+d}Hz").stream():
        if chunk["type"] == "audio":
            buf.extend(chunk["data"])
    dec = miniaudio.decode(bytes(buf), output_format=miniaudio.SampleFormat.FLOAT32, nchannels=1, sample_rate=24000)
    return np.frombuffer(dec.samples, dtype=np.float32).copy()


async def _synth_edge(text: str):
    v = voice_cfg()
    voice = v["edge_voice"] or config.EDGE_VOICE
    if v["effect"] == "ultron":
        # Dos capas sintetizadas a la vez: la voz principal y una sub-voz mucho más grave
        main, deep = await asyncio.gather(_edge_pcm(text, voice, v["rate"], v["pitch"]),
                                          _edge_pcm(text, voice, v["rate"], v["pitch"] - 28))
        return robot_fx(main, 24000, v["intensity"] / 100, deep=deep, layered=True), 24000
    pcm = await _edge_pcm(text, voice, v["rate"], v["pitch"])
    if v["effect"] == "mayordomo":
        pcm = butler_fx(pcm, 24000, v["intensity"] / 100)
    if v["effect"] == "robot":
        pcm = robot_fx(pcm, 24000, v["intensity"] / 100 * 0.6)
    return pcm, 24000


def _delay(x, samples: int):
    import numpy as np
    if samples <= 0:
        return x
    return np.concatenate([np.zeros(samples, dtype=x.dtype), x[:-samples]]) if samples < len(x) else np.zeros_like(x)


def butler_fx(x, sr: int, amount: float):
    """Asistente de IA refinado: voz limpia y cercana con presencia, un leve desdoblamiento y una sala corta.

    Sin modulación ni resonancias metálicas: suena a IA elegante, no a robot.
    """
    import numpy as np
    a = float(max(0.0, min(1.0, amount)))
    x = x.astype(np.float32)
    # presencia: realce suave de agudos (claridad en la dicción)
    diff = np.concatenate([[0.0], np.diff(x)]).astype(np.float32)
    x = x + 0.22 * a * diff
    # cuerpo: refuerzo leve de graves (media móvil corta)
    k = max(1, int(sr * 0.0012))
    low = np.convolve(x, np.ones(k, dtype=np.float32) / k, mode="same")
    x = x + 0.18 * a * low
    # desdoblamiento sutil (sensación de voz «procesada» de alta gama)
    x = x + 0.10 * a * _delay(x, int(sr * 0.011))
    # sala corta y discreta
    for ms, gain in ((19, 0.09), (31, 0.07), (47, 0.05), (73, 0.03)):
        x = x + gain * a * _delay(x, int(sr * ms / 1000))
    peak = float(np.max(np.abs(x))) or 1.0
    x = np.tanh(1.15 * x / peak) / np.tanh(1.15)
    return (0.9 * x).astype(np.float32)


def robot_fx(x, sr: int, amount: float, deep=None, layered: bool = False):
    """Cadena DSP de IA robótica: capas graves, modulación en anillo, resonancia metálica, coro y eco de sala."""
    import numpy as np
    a = float(max(0.0, min(1.0, amount)))
    x = x.astype(np.float32)
    if layered and deep is not None:
        n = max(len(x), len(deep))
        x = np.pad(x, (0, n - len(x)))
        deep = np.pad(deep.astype(np.float32), (0, n - len(deep)))
        x = x + deep * (0.35 + 0.4 * a)          # sub-voz grave: presencia imponente
    t = np.arange(len(x), dtype=np.float32) / sr
    # Modulación en anillo suave (timbre sintético)
    ring = 0.22 * a
    x = x * (1 - ring + ring * np.sin(2 * np.pi * 48 * t))
    # Resonancia metálica: filtro peine con 4 ecos muy cortos
    d = int(sr * 0.0055)
    g = 0.42 * a
    comb = x.copy()
    for k in range(1, 5):
        comb += (g ** k) * _delay(x, d * k)
    x = comb
    # Coro: dos copias ligeramente retrasadas
    x = x + 0.28 * a * _delay(x, int(sr * 0.017)) + 0.2 * a * _delay(x, int(sr * 0.029))
    # Eco de sala amplia
    for ms, gain in ((53, 0.22), (97, 0.15), (151, 0.10), (223, 0.06)):
        x = x + gain * a * _delay(x, int(sr * ms / 1000))
    # Normalización y saturación suave
    peak = float(np.max(np.abs(x))) or 1.0
    x = np.tanh(1.4 * x / peak) / np.tanh(1.4)
    return (0.92 * x).astype(np.float32)


def _synth_piper(text: str):
    import numpy as np
    from piper import PiperVoice
    voice = PiperVoice.load(config.PIPER_MODEL)
    mem = io.BytesIO()
    with wave.open(mem, "wb") as wf:
        voice.synthesize_wav(text, wf)
    mem.seek(0)
    with wave.open(mem, "rb") as wf:
        sr = wf.getframerate()
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    v = voice_cfg()
    if v["effect"] == "mayordomo":
        pcm = butler_fx(pcm, sr, v["intensity"] / 100)
    elif v["effect"] != "natural":
        pcm = robot_fx(pcm, sr, v["intensity"] / 100 * (1 if v["effect"] == "ultron" else 0.6))
    return pcm, sr


def _play(samples, sr: int) -> None:
    """Reproduce y emite el nivel de audio al HUD (ecualizador + pulso del núcleo)."""
    import numpy as np
    import sounddevice as sd
    _stop_playback.clear()
    block = int(sr * 0.05)
    with _PAStream(), sd.OutputStream(samplerate=sr, channels=1, dtype="float32") as out:
        for i in range(0, len(samples), block):
            if _stop_playback.is_set():
                break
            chunk = samples[i:i + block]
            out.write(chunk.reshape(-1, 1))
            level = float(min(1.0, np.sqrt(np.mean(chunk ** 2)) * 6)) if len(chunk) else 0.0
            hub.emit_threadsafe("audio_level", level=round(level, 3))
    hub.emit_threadsafe("audio_level", level=0)


class Speaker:
    """Voz en streaming: habla frase a frase MIENTRAS el modelo genera la respuesta.

    Dos etapas en paralelo: la síntesis de la frase siguiente ocurre mientras suena la actual,
    así la primera frase empieza a oírse en ~1 s en lugar de esperar a la respuesta completa.
    Una orden nueva interrumpe lo que se esté diciendo (stop).
    """
    _SPLIT = re.compile(r"(.+?[.!?…:;](?=\s)|.+?\n)", re.S)

    def __init__(self) -> None:
        self.buf = ""
        self.in_code = False
        self.gen = 0
        self.text_q: asyncio.Queue | None = None
        self.audio_q: asyncio.Queue | None = None
        self.pending = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._tasks: list[asyncio.Task] = []

    def _ensure(self) -> None:
        loop = asyncio.get_running_loop()
        if self._tasks and getattr(self, "_loop", None) is not loop:   # otro bucle de eventos: recrear
            self._tasks, self.pending = [], 0
            self._idle = asyncio.Event()
            self._idle.set()
        self._loop = loop
        if not self._tasks:
            self.text_q, self.audio_q = asyncio.Queue(), asyncio.Queue(maxsize=2)
            self._tasks = [asyncio.create_task(self._synth_worker()), asyncio.create_task(self._play_worker())]

    # ---- entrada de texto
    def feed(self, piece: str) -> None:
        if not backend_tts_enabled():
            return
        self._ensure()
        self.buf += piece
        # los bloques de código no se leen en voz alta
        while "```" in self.buf:
            before, _, after = self.buf.partition("```")
            if not self.in_code:
                self._push(before)
                self._push("Le muestro el código en el panel.")
            self.in_code = not self.in_code
            self.buf = after
        if self.in_code:
            return
        while True:
            m = self._SPLIT.match(self.buf)
            if not m or len(m.group(1).strip()) < 3:
                break
            sentence = m.group(1)
            if len(sentence) < 28 and len(self.buf) < 200:   # frases muy cortas se juntan con la siguiente
                nxt = self._SPLIT.match(self.buf, m.end())
                if not nxt:
                    break
                sentence = self.buf[:nxt.end()]
            self.buf = self.buf[len(sentence):]
            self._push(sentence)

    def flush(self) -> None:
        if self.buf.strip() and not self.in_code:
            self._push(self.buf)
        self.buf, self.in_code = "", False

    def _push(self, text: str) -> None:
        text = _clean_for_speech(text)
        if not text or not re.search(r"\w", text):
            return
        self._ensure()
        self.pending += 1
        self._idle.clear()
        self.text_q.put_nowait((self.gen, text))

    def stop(self) -> None:
        """Interrumpe la locución actual y descarta lo pendiente."""
        self.gen += 1
        self.buf, self.in_code = "", False
        _stop_playback.set()
        for q in (self.text_q, self.audio_q):
            while q and not q.empty():
                q.get_nowait()
        self.pending = 0
        self._idle.set()

    async def wait_idle(self) -> None:
        if self.pending == 0:
            return
        await self._idle.wait()

    # ---- trabajadores
    async def _synth_worker(self) -> None:
        while True:
            gen, text = await self.text_q.get()
            if gen != self.gen:
                continue
            try:
                if config.TTS_ENGINE == "piper":
                    samples, sr = await asyncio.to_thread(_synth_piper, text)
                else:
                    samples, sr = await _synth_edge(text)
            except Exception as e:  # sin internet o voz no disponible → el HUD habla con la voz del sistema
                log.warning("TTS falló (%s): se usa la voz del HUD", e)
                await hub.emit("tts_fallback", text=text)
                self._done()
                continue
            if gen == self.gen:
                await self.audio_q.put((gen, samples, sr))
            else:
                self._done()

    async def _play_worker(self) -> None:
        while True:
            gen, samples, sr = await self.audio_q.get()
            if gen != self.gen:
                self._done()
                continue
            _speaking.set()
            if hub.state != "alert":   # durante un aviso de permiso la matriz sigue en rojo
                await hub.set_state("speaking")
            try:
                await asyncio.to_thread(_play, samples, sr)
            except Exception as e:
                log.warning("Reproducción falló: %s", e)
            self._done()

    def _done(self) -> None:
        self.pending = max(0, self.pending - 1)
        if self.pending == 0:
            _speaking.clear()
            self._idle.set()
            if hub.state == "speaking":
                asyncio.create_task(hub.set_state("listening" if _listen_task and not _listen_task.done() else "idle"))


speaker = Speaker()


async def speak(text: str) -> None:
    """Dice un texto completo y espera a terminar (prueba de voz, «¿Señor?»...)."""
    if not backend_tts_enabled() or not text.strip():
        return
    speaker.feed(text)
    speaker.flush()
    await speaker.wait_idle()


# ================================================================== STT
def _model():
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        device = config.WHISPER_DEVICE
        if device == "auto":
            try:
                import ctranslate2
                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:
                device = "cpu"
        _whisper = WhisperModel(config.WHISPER_MODEL, device=device, compute_type="float16" if device == "cuda" else "int8")
        log.info("faster-whisper '%s' cargado en %s", config.WHISPER_MODEL, device)
    return _whisper


class AdaptiveVad:
    """Detector de voz por energía con SUELO DE RUIDO ADAPTATIVO.

    Un umbral fijo falla con micrófonos ruidosos (p. ej. el de una cámara USB, que marca 0.03-0.2 en silencio):
    todo parecía voz y las frases nunca terminaban. Aquí se mide el ruido de fondo de forma continua
    (percentil bajo de los últimos ~3 s sin voz) y solo cuenta como voz lo que destaca claramente sobre él.
    """

    def __init__(self, base: float = 0.012):
        from collections import deque
        self.base = base
        self.hist = deque(maxlen=100)     # ~3 s de bloques de 30 ms sin voz
        self.floor: float | None = None

        self.hi = None                     # nivel alto habitual del ruido (percentil 80)
        self.peak = None                   # picos del ruido (percentil 95)
        self.smooth = 0.0                  # energía suavizada (~100 ms) para ignorar picos sueltos
        self._n = 0

    def smoothen(self, rms: float) -> float:
        self.smooth = rms if self.smooth == 0 else self.smooth * 0.7 + rms * 0.3
        return self.smooth

    def update_floor(self, rms: float) -> None:
        import numpy as np
        self.hist.append(rms)
        self._n += 1
        if len(self.hist) >= 10 and (self.floor is None or self._n % 5 == 0):
            self.floor, self.hi, self.peak = (float(x) for x in np.percentile(self.hist, [30, 80, 95]))

    @property
    def calibrated(self) -> bool:
        """Ya escuchó suficiente ambiente (~0.6 s) para saber cuánto ruido hay."""
        return self.floor is not None and len(self.hist) >= 20

    def thresholds(self) -> tuple[float, float]:
        """(umbral para empezar a considerar voz, umbral por debajo del cual hay silencio)."""
        f = self.floor or self.base
        hi = self.hi or f
        pk = self.peak or f
        on = max(self.base, f * 2.2, pk * 1.25)
        off = max(self.base * 0.8, hi * 1.2)
        return on, min(off, on * 0.85)

    def level(self, rms: float) -> float:
        """Nivel 0-1 para el ecualizador del HUD, relativo al ruido de fondo."""
        on, off = self.thresholds()
        return round(max(0.0, min(1.0, (rms - off) / (on * 2.5))), 3)


_vad = AdaptiveVad()


def _record_utterance(max_seconds: float = 12, silence_s: float = 0.8, threshold: float = 0.012, wait_s: float | None = None):
    """Graba una frase: empieza cuando la voz destaca sobre el ruido de fondo y termina tras un silencio.

    Devuelve np.ndarray float32 a 16 kHz, o None (sin voz dentro de wait_s, o detenido).
    """
    import numpy as np
    import sounddevice as sd
    sr, block = 16000, 480  # 30 ms
    _vad.base = threshold
    frames, voiced, silent, waited, on_count = [], False, 0, 0, 0
    with _PAStream(), sd.InputStream(samplerate=sr, channels=1, dtype="float32", blocksize=block) as stream:
        while True:
            if _stop_listen.is_set():
                return None
            data, _ = stream.read(block)
            if _speaking.is_set():        # no escucharse a sí mismo
                frames, voiced, silent, on_count = [], False, 0, 0
                continue
            raw = float(np.sqrt(np.mean(data ** 2)))
            rms = _vad.smoothen(raw)                    # energía suavizada: los picos sueltos no cuentan
            thr_on, thr_off = _vad.thresholds()
            if not voiced:
                _vad.update_floor(raw)
                if not _vad.calibrated:                # primero se mide el ruido de la sala
                    continue
                on_count = on_count + 1 if rms > thr_on else 0
                frames = frames[-12:] + [data.copy()]          # pre-roll (~0.36 s antes de la voz)
                if on_count >= 2:                              # 60 ms seguidos: no un golpe suelto
                    voiced, silent = True, 0
                else:
                    waited += 1
                    if wait_s and waited * 0.03 > wait_s:
                        return None
                continue
            frames.append(data.copy())
            hub.emit_threadsafe("audio_level", level=_vad.level(rms))
            if rms < thr_off:
                silent += 1
                if silent * 0.03 >= silence_s:
                    break
            else:
                silent = 0
            if len(frames) * 0.03 > max_seconds:
                break
    hub.emit_threadsafe("audio_level", level=0)
    audio = np.concatenate(frames).flatten() if frames else None
    return audio if audio is not None and len(audio) > sr * 0.4 else None


def decode_audio_file(path: str):
    """Audio grabado (webm/opus, mp4, wav…) → muestras float32 mono a 16 kHz.
    Se hace aquí y no en faster-whisper: su lector no es compatible con las versiones nuevas de PyAV."""
    import av
    import numpy as np
    rs, out = av.AudioResampler(format="s16", layout="mono", rate=16000), []
    with av.open(path) as f:
        for frame in f.decode(audio=0):
            frame.pts = None
            out += [r.to_ndarray().reshape(-1) for r in rs.resample(frame)]
    out += [r.to_ndarray().reshape(-1) for r in rs.resample(None)]
    return np.concatenate(out).astype(np.float32) / 32768 if out else np.zeros(0, np.float32)


def _transcribe(audio) -> str:
    if isinstance(audio, (str, os.PathLike)):
        audio = decode_audio_file(str(audio))
        if len(audio) < 1600:
            return ""
    # El filtro VAD interno de faster-whisper descartaba voz real en micrófonos ruidosos (cámara USB):
    # nuestro detector adaptativo ya entrega solo frases, así que se usa un filtro mucho más permisivo.
    vad = os.getenv("UTRON_WHISPER_VAD", "suave")
    kw = {"vad_filter": False} if vad == "no" else {
        "vad_filter": True, "vad_parameters": {"threshold": 0.25, "min_speech_duration_ms": 120, "speech_pad_ms": 400}}
    segments, _ = _model().transcribe(audio, language="es", beam_size=5, condition_on_previous_text=False,
                                      initial_prompt="Ultron, asistente. Órdenes para Windows, programación y búsqueda.", **kw)
    # Whisper «inventa» frases con ruido (las despedidas de YouTube): se descartan los segmentos sin voz real
    keep = [s.text for s in segments
            if not (getattr(s, "no_speech_prob", 0) > 0.6 and getattr(s, "avg_logprob", 0) < -0.7)
            and getattr(s, "compression_ratio", 1) < 2.4]
    return clean_hallucination(" ".join(keep).strip())


_HALLUCINATION_RX = re.compile(
    r"^[\s¡!¿?.,…-]*(suscr[ií]bete|suscr[ií]banse|dale like|gracias por ver|gracias por mirar|no olvides suscribirte|"
    r"subt[ií]tulos?(?: realizados| por| hechos)?|amara\.org|m[uú]sica|\[m[uú]sica\]|aplausos|risas|gracias|"
    r"hasta la pr[oó]xima|nos vemos en el pr[oó]ximo|y eso es todo|bienvenidos a mi canal|chao|adi[oó]s)\b[^\n]{0,60}$",
    re.I)


def clean_hallucination(text: str) -> str:
    """Quita las frases típicas que Whisper se inventa con silencio o ruido («¡Suscríbete!», «Gracias por ver»...)."""
    t = (text or "").strip()
    if not t or _HALLUCINATION_RX.match(t) or re.fullmatch(r"[\W_]+", t):
        return ""
    return t


def _debug_heard(audio, text: str) -> None:
    """Diagnóstico (solo con UTRON_VOICE_DEBUG=1): registra lo oído y guarda el audio. Desactivado por defecto."""
    if not os.getenv("UTRON_VOICE_DEBUG"):
        return
    try:
        import numpy as np
        d = config.DATA_DIR / "voz_debug"
        d.mkdir(exist_ok=True)
        n = len(list(d.glob("*.wav"))) + 1
        with wave.open(str(d / f"{n:03d}.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        rms = float(np.sqrt(np.mean(audio ** 2)))
        log.info("OÍDO %03d (%.1f s, rms %.3f, suelo %.3f): %r", n, len(audio) / 16000, rms, _vad.floor or 0, text)
    except Exception as e:
        log.debug("debug voz: %s", e)


# El nombre debe ir AL PRINCIPIO de la frase («Ultron, abre…», «Oye Ultron…»); a mitad de frase se ignora.
_WAKE_NAMES = rf"(?:{re.escape(config.WAKE_WORD)}|ultr[oó]n|u?tr[oó]n|eutron|hutron|ultra[nm])"
_WAKE_RX = re.compile(rf"^[\W_]*(?:(?:oye|hey|ok|eh|hola)[\s,]+)?{_WAKE_NAMES}\b[\s,.:;!¡¿?]*(.*)$", re.I | re.S)
FOLLOW_S = 12          # voz continua: segundos que sigue escuchando tras responder, sin necesidad del nombre

_voice = {"wake": False, "continuous": False, "mic": None}


def find_wake(text: str) -> str | None:
    """Si alguna FRASE empieza por «Ultron», devuelve lo que sigue (la orden, quizá vacía); si no, None.

    «Ultron, abre…» → «abre…» · «bla bla. Ultron, ¿qué hora es?» → «¿qué hora es?» ·
    «le pregunté a Ultron si…» → None (a mitad de frase se ignora).
    """
    text = (text or "").strip()
    starts = [0] + [m.end() for m in re.finditer(r"[.!?…]\s+|\n+", text)]
    for pos in starts:
        m = _WAKE_RX.match(text[pos:])
        if m:
            return m.group(1).strip()
    return None


def mic_name() -> str | None:
    try:
        import sounddevice as sd
        with _pa_lock:
            return sd.query_devices(kind="input")["name"]
    except Exception:
        return None


def _refresh_audio_devices() -> bool:
    """Vuelve a enumerar los dispositivos (p. ej. al conectar unos auriculares Bluetooth).

    Solo si no hay NINGÚN stream abierto ni voz sonando; si no, se deja para el siguiente intento.
    """
    try:
        import sounddevice as sd
    except Exception:
        return False
    with _pa_lock:
        if _pa_active or _speaking.is_set() or _stop_listen.is_set():   # sonando, grabando o cerrando la app
            return False
        try:
            sd._terminate()
            sd._initialize()
            return True
        except Exception:
            return False


async def publish_status() -> None:
    await hub.emit("voice_status", **_voice)


async def listen_once(on_text: Callable[[str], Awaitable[None]]) -> None:
    """Botón del micrófono: graba UNA orden (no necesita el nombre)."""
    if not stt_available():
        await hub.emit("error", text="Reconocimiento de voz no disponible: instale faster-whisper y sounddevice.")
        return
    if not mic_name():
        await hub.emit("error", text="No hay ningún micrófono disponible. Conecte uno y vuelva a intentarlo.")
        return
    if _ptt.is_set():
        return                                   # ya está escuchando por el botón: no grabar dos veces
    _ptt.set()
    try:
        await _listen_once(on_text)
    finally:
        _ptt.clear()


ENROLL_PHRASES = ("Ultron, soy tu señor y esta es mi voz.", "Ultron, abre la carpeta de mis proyectos, por favor.",
                  "Ultron, ¿qué tenemos para hoy? Dame las noticias.")


async def enroll_owner(record=None) -> None:
    """⚙ → VOZ → GUARDAR MI VOZ: el señor lee tres frases. No depende de que se transcriban bien, solo de cómo suenan."""
    from . import speakers
    say = lambda text, **kw: hub.emit("voice_enroll", text=text, **kw)
    if not speakers.available() or not mic_name():
        return await say("No hay micrófono o el reconocimiento de voces no está instalado.", error=True)
    if _ptt.is_set():
        return await say("Ya estoy escuchando por el botón del micrófono; inténtelo al terminar.", error=True)
    record = record or (lambda: asyncio.to_thread(_record_utterance, 12, 1.0, 0.012, 10))
    _ptt.set()
    _stop_listen.clear()
    embs, fails = [], 0
    try:
        speaker.stop()
        await speaker.wait_idle()
        while len(embs) < len(ENROLL_PHRASES):
            again = "No le oí bien. Otra vez, más cerca del micrófono. " if fails else ""
            await say(f"{again}Lea en voz alta ({len(embs) + 1} de {len(ENROLL_PHRASES)}): «{ENROLL_PHRASES[len(embs)]}»")
            audio = await record()
            spoken = 0 if audio is None else len(audio) / 16000 * await asyncio.to_thread(speakers.speech_ratio, audio)
            emb = await asyncio.to_thread(speakers.embed, audio) if spoken >= 1 else None
            if emb is None or (embs and max(float(emb @ e) for e in embs) < 0.35):      # silencio, ruido u otra persona
                fails += 1
                if fails >= 4:
                    return await say("No conseguí oírle con claridad; no cambié nada. Revise el micrófono y que no haya otra voz de fondo.", error=True)
                continue
            embs.append(emb)
        await asyncio.to_thread(speakers.enroll, "Señor", embs, True, True)
        await say("Listo, señor: ya reconozco su voz.", done=True)
        await hub.emit("voice_settings", **voice_info())
    except Exception as e:
        log.warning("No se pudo guardar la voz: %s", e)
        await say(f"No se pudo usar el micrófono: {e}", error=True)
    finally:
        _ptt.clear()


_ptt = threading.Event()                         # escucha por el botón en curso (la escucha permanente se aparta)


async def _listen_once(on_text: Callable[[str], Awaitable[None]]) -> None:
    _stop_listen.clear()
    await hub.set_state("listening")
    audio = await asyncio.to_thread(_record_utterance, 15, 0.9, 0.012, 8)
    if audio is None:
        await hub.set_state("idle")
        return
    await hub.set_state("thinking")
    text = await asyncio.to_thread(_transcribe, audio)
    if text:
        await hub.emit("transcript", text=text)
        await on_text(text)
    else:
        await hub.set_state("idle")


_UNKNOWN_ASKED: dict[str, float] = {}
opinion_hook = None                     # el núcleo pone aquí brain.opinion (aportar a conversaciones escuchadas)
_talk: list[tuple[float, str, str]] = []   # (momento, persona, frase) solo de voces conocidas, solo en memoria
_talk_state = {"last": 0.0, "since": 0}
TALK_GAP_S = 45                         # como mucho una aportación cada 45 s


_intro: dict = {}                       # {"name": ..., "t": ...}: alguien presentó a una persona nueva


async def _greet_new(name: str, embs: list) -> dict:
    from . import speakers
    prof = await asyncio.to_thread(speakers.enroll, name, embs, False)
    await hub.action(f"Voz nueva guardada: {name}")
    await speak(f"Encantado de conocerle, {name}. Es un placer; desde ahora reconoceré su voz.")
    return prof


async def _handle_intros(text: str, emb, known) -> bool:
    """Presentaciones: «te presento a María» (la siguiente voz desconocida será María) o «hola, me llamo Pedro» dicho
    por una voz desconocida. Devuelve True si se atendió una presentación."""
    from . import speakers
    if known is not None:
        name = speakers.introduced_name(text)
        if name and not any(p["name"].lower() == name.lower() for p in speakers.summary()):
            _intro.update(name=name, t=time.monotonic())
            await speak(f"Mucho gusto, {name}. Salúdeme cuando quiera para que pueda reconocer su voz.")
            return True
        return False
    if emb is None:
        return False
    if _intro and time.monotonic() - _intro.get("t", 0) < 180:
        name = _intro.pop("name")
        _intro.clear()
        await _greet_new(name, [emb])
        return True
    name = speakers.self_introduction(text)
    if name:
        await _greet_new(name, [emb])
        return True
    return False


def _join_enabled() -> bool:
    return bool(_voice.get("continuous") and voice_cfg().get("join_talk"))


async def _maybe_join(text: str, prof: dict) -> None:
    """Dos o más personas conocidas conversan (sin hablarle a Ultron): de vez en cuando aporta algo breve."""
    now = time.monotonic()
    name = "Señor" if prof.get("owner") else prof["name"]
    _talk.append((now, name, text))
    del _talk[:-16]
    while _talk and now - _talk[0][0] > 180:
        _talk.pop(0)
    _talk_state["since"] += 1
    people = {n for _, n, _ in _talk[-8:]}
    if (len(people) < 2 or now - _talk_state["last"] < TALK_GAP_S or opinion_hook is None
            or not (_talk_state["since"] >= 4 or ("?" in text and _talk_state["since"] >= 2))
            or hub.state in ("thinking", "coding", "speaking")):
        return
    _talk_state["since"] = 0
    _talk_state["last"] = now
    say = await opinion_hook([f"{n}: {t}" for _, n, t in _talk])
    if say:
        _talk_state["last"] = time.monotonic()
        await hub.emit("chat", text=say)
        await speak(say)


async def _resolve_speaker(order: str, emb, record, transcribe):
    """Quién habla: (orden sin la frase de registro, perfil o None).
    «soy tu señor» registra la voz del señor; a una voz desconocida se le pregunta el nombre y se guarda."""
    from . import speakers
    if emb is None:
        return order, None
    prof, _ = await asyncio.to_thread(speakers.identify, emb)
    if speakers.is_owner_claim(order):
        rest = speakers.strip_owner_claim(order)
        if prof and prof.get("owner"):
            await asyncio.to_thread(speakers.learn, prof, emb)
            return rest, prof
        if await asyncio.to_thread(speakers.has_owner):
            await speak("Ya tengo registrada la voz de mi señor. Si es usted y no le reconozco, borre su voz en "
                        "Configuración, pestaña Voz, y vuelva a decírmelo.")
            return "", None
        prof = await asyncio.to_thread(speakers.enroll, "Señor", [emb], True)
        await speak("Entendido, señor. Desde ahora reconoceré su voz.")
        return rest, prof
    if prof:
        await asyncio.to_thread(speakers.learn, prof, emb)
        return order, prof
    owner = await asyncio.to_thread(speakers.has_owner)
    if not owner and speakers.sounds_like_owner_claim(order):
        prof = await asyncio.to_thread(speakers.enroll, "Señor", [emb], True)
        await speak("Entendido, señor. Desde ahora reconoceré su voz.")
        return "", prof
    if not owner:
        # aún no hay voz del señor: se le trata como el señor (no se pregunta a nadie) y se le sugiere registrarse una vez
        if not _UNKNOWN_ASKED.get("hint"):
            _UNKNOWN_ASKED["hint"] = 1
            await hub.action("Para que reconozca su voz: ⚙ → VOZ → GUARDAR MI VOZ, o diga «Ultron, soy tu señor»")
        return order, None
    # voz desconocida: se pregunta el nombre (como mucho una vez por minuto, para no insistir con ruido de fondo)
    if time.monotonic() - _UNKNOWN_ASKED.get("t", 0) < 60:
        return order, None
    _UNKNOWN_ASKED["t"] = time.monotonic()
    await speak("Disculpe, no reconozco su voz. ¿Cómo se llama?")
    await hub.set_state("listening")
    try:
        a2 = await record(wait_s=7)
    except Exception:
        a2 = None
    answer = ((await transcribe(a2)) or "").strip() if a2 is not None else ""
    emb2 = await asyncio.to_thread(speakers.embed, a2) if a2 is not None else None
    if speakers.is_owner_claim(answer):
        if owner:
            await speak("Ya tengo registrada la voz de mi señor; no puedo registrar otra.")
            return order, None
        prof = await asyncio.to_thread(speakers.enroll, "Señor", [emb, emb2], True)
        await speak("Entendido, señor. Desde ahora reconoceré su voz.")
        return order, prof
    name = speakers.parse_name(answer)
    if not name:
        await speak("No he entendido su nombre; continúo igualmente.")
        return order, None
    prof = await asyncio.to_thread(speakers.enroll, name, [emb, emb2], False)
    await speak(f"Encantado, {name}. Le reconoceré la próxima vez.")
    return order, prof


ORDER_WAIT_S = 25        # tras este tiempo una orden se considera larga y se vuelve a escuchar sin esperarla
_order_tasks: set = set()


async def wake_loop(on_text: Callable[[str], Awaitable[None]], record=None, transcribe=None, sleep=asyncio.sleep,
                    speaker_id: bool | None = None) -> None:
    """Escucha permanente de la palabra clave «Ultron».

    * Esperando su nombre: la matriz en cian (espera). Solo se transcribe el inicio de cada frase.
    * «Ultron, <orden>» → ejecuta la orden. «Ultron» solo → «¿Señor?» y escucha la orden (verde).
    * Con voz continua: tras responder sigue escuchando FOLLOW_S segundos sin necesidad del nombre.
    `record`/`transcribe` se pueden inyectar (pruebas).
    """
    real = record is None
    record = record or (lambda **kw: asyncio.to_thread(_record_utterance, **kw))
    transcribe = transcribe or (lambda audio: asyncio.to_thread(_transcribe, audio))
    follow_until = 0.0
    sr = 16000
    from . import speakers
    use_id = (real and speakers.enabled()) if speaker_id is None else speaker_id
    current = None                      # perfil de quien está hablando en esta conversación
    if real:   # precarga de faster-whisper para que la primera detección sea rápida
        try:
            await asyncio.to_thread(_model)
        except Exception as e:
            log.warning("No se pudo cargar faster-whisper: %s", e)
    while True:
        await speaker.wait_idle()             # nunca escuchar mientras Ultron habla (no oírse a sí mismo)
        dialog = _voice["continuous"] and time.monotonic() < follow_until
        try:
            audio = await (record(wait_s=max(1.0, follow_until - time.monotonic())) if dialog else record())
            if _voice["mic"] is None:
                _voice["mic"] = mic_name() or "micrófono"
                await publish_status()
        except Exception as e:   # sin micrófono (auriculares desconectados...): reintentar en silencio
            if _voice["mic"] is not None or not getattr(wake_loop, "_warned", False):
                wake_loop._warned = True
                _voice["mic"] = None
                await publish_status()
                log.info("Micrófono no disponible (%s); reintento cada 8 s", e)
            await sleep(8)
            _refresh_audio_devices()
            continue
        if _ptt.is_set():
            continue                  # el señor está usando el botón del micrófono: esa grabación la atiende él
        if audio is None:
            if dialog:                # terminó la ventana de conversación
                follow_until = 0.0
                current = None
                if hub.state == "listening":
                    await hub.set_state("idle")
            continue

        emb = None
        if use_id:
            # solo voz humana: golpes, música o ruido no llegan a transcribirse
            if await asyncio.to_thread(speakers.speech_ratio, audio) < 0.25:
                continue
        if dialog:
            if use_id:
                emb = await asyncio.to_thread(speakers.embed, audio)
                if current is not None and emb is not None and not speakers.same_speaker(emb, current):
                    other = (await asyncio.to_thread(speakers.identify, emb))[0]
                    if other is not None or _intro:          # otra persona conocida (o recién presentada) conversando
                        heard = (await transcribe(audio) or "").strip()
                        if heard and not await _handle_intros(heard, emb, other) and other and _join_enabled():
                            await _maybe_join(heard, other)
                    else:
                        log.info("Voz ajena durante la conversación con %s: ignorada", current["name"])
                    continue           # la tele u otra persona: solo se atiende a quien está hablando
            order = (await transcribe(audio) or "").strip()
            w = find_wake(order)
            if w is not None:
                order = w
        else:
            text = (await transcribe(audio) or "").strip()
            _debug_heard(audio, text)
            order = find_wake(text)
            if order is None:
                # conversación entre personas CONOCIDAS (nunca la tele ni desconocidos): puede intervenir si se activó
                if use_id and text and (_join_enabled() or _intro):
                    e2 = await asyncio.to_thread(speakers.embed, audio)
                    known = (await asyncio.to_thread(speakers.identify, e2))[0] if e2 is not None else None
                    if await _handle_intros(text, e2, known):
                        continue
                    if known and _join_enabled():
                        await _maybe_join(text, known)
                if text:   # diagnóstico sin guardar lo dicho: solo cuántas palabras
                    log.info("Oído sin «Ultron» (%d palabras): descartado", len(text.split()))
                continue                       # conversación ajena: se descarta sin guardar nada
            await hub.set_state("listening")
            if use_id:
                emb = await asyncio.to_thread(speakers.embed, audio)
            if not re.search(r"\w", order):   # solo dijo «Ultron»: pedir la orden
                known = (await asyncio.to_thread(speakers.identify, emb))[0] if emb is not None else None
                if use_id and emb is not None and known is None and _intro:   # la persona recién presentada saluda
                    await _handle_intros(text, emb, None)
                    continue
                await speak(f"¿Sí, {known['name']}?" if known and not known.get("owner") else "¿Señor?")
                await hub.set_state("listening")
                try:
                    a2 = await record(wait_s=7)
                except Exception:
                    a2 = None
                order = ((await transcribe(a2)) or "").strip() if a2 is not None else ""
                w = find_wake(order)
                if w is not None:
                    order = w
        who = None
        if use_id and re.search(r"\w", order or "") and emb is not None:
            known = (await asyncio.to_thread(speakers.identify, emb))[0]
            if (speakers.introduced_name(order) and known) or (not known and _intro):
                if await _handle_intros(order, emb, known):
                    order = "" if known or len(order.split()) <= 4 else order
        if use_id and re.search(r"\w", order or ""):
            order, who = await _resolve_speaker(order, emb, record, transcribe)
            if who is not None:
                current = who
        if not re.search(r"\w", order or ""):
            if hub.state == "listening":
                await hub.set_state("idle")
            continue
        await hub.emit("transcript", text=order if not (who and not who.get("owner")) else f"{who['name']}: {order}")
        # la orden corre aparte: si es un trabajo largo (programar un proyecto…) se sigue escuchando mientras tanto,
        # para que el señor pueda hablarle o detenerlo; las respuestas cortas se esperan como antes
        task = asyncio.create_task(on_text(f"[Habla: {who['name']}] {order}" if who and not who.get("owner") else order))
        _order_tasks.add(task)
        task.add_done_callback(_order_tasks.discard)
        done, _ = await asyncio.wait({task}, timeout=ORDER_WAIT_S)
        if task not in done:
            log.info("Orden larga en marcha: sigo escuchando mientras trabaja")
            follow_until, current = 0.0, None
            if hub.state == "listening":
                await hub.set_state("idle")
            continue
        await speaker.wait_idle()             # que termine de hablar antes de volver a escuchar
        if _voice["continuous"]:
            follow_until = time.monotonic() + FOLLOW_S
            await hub.set_state("listening")


def start_wake(on_text: Callable[[str], Awaitable[None]]) -> bool:
    """Activa la escucha de «Ultron» (siempre, aunque la voz continua esté apagada)."""
    global _listen_task
    if not stt_available():
        return False
    if _listen_task is None or _listen_task.done():
        _stop_listen.clear()
        _listen_task = asyncio.create_task(wake_loop(on_text))
    _voice["wake"] = True
    asyncio.create_task(publish_status())
    return True


def stop_wake() -> None:
    global _listen_task
    _voice["wake"] = False
    _voice["continuous"] = False
    _stop_listen.set()
    if _listen_task:
        _listen_task.cancel()
        _listen_task = None


def set_continuous(on: bool, on_text: Callable[[str], Awaitable[None]]) -> bool:
    """Voz continua = conversación seguida sin repetir el nombre. Necesita la escucha activa."""
    _voice["continuous"] = bool(on)
    ok = start_wake(on_text) if on else True
    asyncio.create_task(publish_status())
    return ok


# compatibilidad con llamadas anteriores
start_loop = start_wake
stop_loop = stop_wake
