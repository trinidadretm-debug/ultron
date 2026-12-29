"""Reconocimiento de quién habla (huella de voz con el modelo CAM++ de 3D-Speaker vía sherpa-onnx).

* El señor guarda su voz diciendo «soy tu señor»; a él se le sigue llamando «señor».
* A una voz desconocida Ultron le pregunta el nombre, la guarda y después la llama por su nombre.
* En conversación solo atiende a la voz de quien le está hablando (la tele u otras voces se ignoran).
* Antes de transcribir se descarta lo que no es voz humana (golpes, música, ruido) con el detector Silero.
Las huellas son vectores numéricos (no audio) y se guardan solo en este equipo (voces.json).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from .. import config, settings

log = logging.getLogger("utron.voz")

MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
             "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx")
MODEL_NAME = "campplus_sv_16k.onnx"
VOICES_FILE = config.DATA_DIR / "voces.json"
MAX_SAMPLES = 10
SR = 16000

_extractor = None
_lock = threading.Lock()
_download_failed = 0.0


def available() -> bool:
    try:
        import sherpa_onnx  # noqa: F401
        return True
    except Exception:
        return False


def enabled() -> bool:
    return bool(settings.section("voice").get("speaker_id", True)) and available()


def threshold() -> float:
    return max(30, min(90, int(settings.section("voice").get("speaker_threshold", 55)))) / 100


def model_path() -> Path | None:
    """Modelo junto al programa, en la carpeta de datos o en UTRON_SPEAKER_MODEL."""
    import sys
    cands = [os.getenv("UTRON_SPEAKER_MODEL", ""), config.DATA_DIR / "modelos" / MODEL_NAME]
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
    cands.append(base / "assets" / "voz" / MODEL_NAME)
    for c in cands:
        if c and Path(c).is_file() and Path(c).stat().st_size > 1_000_000:
            return Path(c)
    return None


def ensure_model() -> Path | None:
    """Descarga el modelo (~28 MB) la primera vez que se usa el reconocimiento de voces."""
    global _download_failed
    p = model_path()
    if p or time.time() - _download_failed < 600:
        return p
    import urllib.request
    dest = config.DATA_DIR / "modelos" / MODEL_NAME
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    try:
        from ..core.events import hub
        hub.emit_threadsafe("action", text="Descargando el modelo de reconocimiento de voces (28 MB, una sola vez)…")
        with urllib.request.urlopen(MODEL_URL, timeout=60) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        if tmp.stat().st_size < 1_000_000:
            raise OSError("descarga incompleta")
        tmp.replace(dest)
        return dest
    except Exception as e:
        _download_failed = time.time()
        log.warning("No se pudo descargar el modelo de voces: %s", e)
        tmp.unlink(missing_ok=True)
        return None


def _get_extractor():
    global _extractor
    with _lock:
        if _extractor is None:
            path = ensure_model()
            if not path:
                return None
            import sherpa_onnx as so
            cfg = so.SpeakerEmbeddingExtractorConfig(model=str(path), num_threads=2, provider="cpu")
            _extractor = so.SpeakerEmbeddingExtractor(cfg)
            log.info("Reconocimiento de voces listo (%s)", path.name)
        return _extractor


def set_extractor(fn) -> None:
    """Pruebas: sustituye el extractor por una función audio → vector."""
    global _extractor
    _extractor = fn


def embed(audio):
    """Huella de voz normalizada (np.ndarray) o None si no hay modelo o el audio es muy corto."""
    import numpy as np
    if audio is None or len(audio) < SR * 0.5:
        return None
    ex = _get_extractor()
    if ex is None:
        return None
    if callable(ex) and not hasattr(ex, "create_stream"):
        v = np.asarray(ex(audio), dtype=np.float32)
    else:
        s = ex.create_stream()
        s.accept_waveform(SR, np.asarray(audio, dtype=np.float32))
        s.input_finished()
        v = np.asarray(ex.compute(s), dtype=np.float32)
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else None


# ---------------------------------------------------------------------------------------- voces guardadas

def load() -> list[dict]:
    try:
        return json.loads(VOICES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save(voices: list[dict]) -> None:
    VOICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = VOICES_FILE.with_suffix(".tmp")                          # de una vez: quien lea a la vez nunca ve la lista a medias
    tmp.write_text(json.dumps(voices, ensure_ascii=False), encoding="utf-8")
    tmp.replace(VOICES_FILE)


def summary() -> list[dict]:
    return [{"name": v["name"], "owner": v.get("owner", False), "samples": len(v.get("embs", [])),
             "ts": v.get("ts", 0)} for v in load()]


def has_owner() -> bool:
    return any(v.get("owner") for v in load())


def _score(emb, prof: dict) -> float:
    import numpy as np
    embs = np.asarray(prof.get("embs") or [], dtype=np.float32)
    if emb is None or not len(embs):
        return 0.0
    sims = embs @ emb
    centroid = embs.mean(axis=0)
    centroid /= (np.linalg.norm(centroid) or 1)
    return float(max(float(centroid @ emb), float(np.sort(sims)[-2:].mean()) if len(sims) > 1 else float(sims[0])))


def identify(emb) -> tuple[dict | None, float]:
    """(perfil, parecido) de la voz más parecida si supera el umbral; (None, mejor parecido) si no."""
    best, best_s = None, 0.0
    for prof in load():
        s = _score(emb, prof)
        if s > best_s:
            best, best_s = prof, s
    return (best, best_s) if best is not None and best_s >= threshold() else (None, best_s)


def same_speaker(emb, prof: dict | None) -> bool:
    return prof is not None and emb is not None and _score(emb, prof) >= threshold() * 0.9


def enroll(name: str, embs: list, owner: bool = False, replace: bool = False) -> dict:
    """Guarda (o amplía) la voz de una persona. owner=True: es la voz del señor (solo puede haber una);
    replace=True: la nueva sustituye a la que hubiera."""
    voices = [v for v in load() if not (replace and v.get("owner"))]
    name = (name or "").strip()[:40] or "Desconocido"
    if owner:
        for v in voices:
            v["owner"] = False
        name = "Señor"
        import numpy as np
        mine = [np.asarray(e, dtype=np.float32) for e in embs if e is not None]
        voices = [v for v in voices if not mine or not any(_score(e, v) >= threshold() for e in mine)]
    prof = next((v for v in voices if v["name"].lower() == name.lower() or (owner and v.get("owner"))), None)
    if prof is None:
        prof = {"name": name, "owner": owner, "embs": [], "ts": time.time()}
        voices.append(prof)
    prof["owner"] = owner or prof.get("owner", False)
    prof["embs"] = (prof.get("embs", []) + [list(map(float, e)) for e in embs if e is not None])[-MAX_SAMPLES:]
    prof["ts"] = time.time()
    save(voices)
    return prof


def learn(prof: dict, emb) -> None:
    """Con cada orden reconocida se añade una muestra nueva (la voz cambia según el día y el micrófono)."""
    if emb is None or not prof:
        return
    voices = load()
    for v in voices:
        if v["name"] == prof["name"]:
            v["embs"] = (v.get("embs", []) + [list(map(float, emb))])[-MAX_SAMPLES:]
            v["ts"] = time.time()
    save(voices)


def forget(name: str) -> bool:
    voices = load()
    keep = [v for v in voices if v["name"].lower() != (name or "").lower()]
    save(keep)
    return len(keep) != len(voices)


def clear() -> None:
    VOICES_FILE.unlink(missing_ok=True)


# ---------------------------------------------------------------------------------------- frases

_OWNER_RX = re.compile(r"\b(yo\s+)?soy\s+(tu|su)\s+(se[ñn]or|amo|due[ñn]o|creador|jefe)\b", re.I)
_NAME_RX = re.compile(r"(?:me\s+llamo|mi\s+nombre\s+es|soy(?:\s+el|\s+la)?|ll[aá]mame|dime)\s+([A-Za-zÁÉÍÓÚÑáéíóúñü]+"
                      r"(?:\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñü]+)?)", re.I)
_NOT_NAMES = {"tu", "su", "el", "la", "yo", "un", "una", "de", "señor", "senor", "ultron", "nadie", "nada", "aquí",
              "aqui", "hola", "bien", "no", "sí", "si", "pues", "bueno", "este", "esta", "eh", "ah", "mm", "ok", "okay",
              "vale", "claro", "que", "qué", "como", "cómo", "ya", "oye", "mira", "perdón", "perdon", "disculpa",
              "gracias", "nombre", "llamo", "soy", "es", "y", "o", "pero", "porque", "entonces", "ahora", "todo",
              "elimina", "abre", "busca", "dame", "haz", "pon", "dime", "quiero", "puedes", "analiza"}


def is_owner_claim(text: str) -> bool:
    return bool(_OWNER_RX.search(text or ""))


def _sound(text: str) -> str:
    """Cómo suena, más o menos, en español latino: sin espacios, tildes ni letras que se confunden."""
    import unicodedata
    t = "".join(c for c in unicodedata.normalize("NFD", (text or "").lower()) if c.isalpha())
    for a, b in (("ny", "n"), ("ll", "y"), ("ce", "se"), ("ci", "si"), ("z", "s"), ("h", ""), ("v", "b"), ("i", "y")):
        t = t.replace(a, b)
    return t


def sounds_like_owner_claim(text: str) -> bool:
    """«soltuceñora», «soltamos en yor»: así oye a veces el reconocimiento «soy tu señor». Solo se usa si aún no hay voz del señor."""
    from difflib import SequenceMatcher
    t = _sound(text)
    return len(text.split()) <= 5 and t.startswith("so") and "sen" in t and any(
        SequenceMatcher(None, t, _sound(p), autojunk=False).ratio() >= 0.72 for p in ("soy tu señor", "soy su señor"))


def strip_owner_claim(text: str) -> str:
    return _OWNER_RX.sub("", text or "").strip(" ,.;:!¡¿?")


def parse_name(text: str) -> str | None:
    """«Me llamo Ana», «soy Carlos», «Ana» → nombre con mayúscula inicial."""
    t = (text or "").strip(" .,!¡¿?")
    m = _NAME_RX.search(t)
    cand = m.group(1) if m else (t if len(t.split()) <= 2 else "")
    cand = re.sub(r"[^A-Za-zÁÉÍÓÚÑáéíóúñü ]", "", cand).strip()
    words = [w for w in cand.split() if w.lower() not in ("de", "del")][:2]
    if len(words) == 2 and words[1].lower() in _NOT_NAMES:
        words = words[:1]            # «me llamo Ana pues» → Ana
    if not words or any(w.lower() in _NOT_NAMES for w in words) or not (2 <= len(words[0]) <= 15):
        return None
    return " ".join(w.capitalize() for w in words)


# ---------------------------------------------------------------------------------------- solo voz humana

def speech_ratio(audio) -> float:
    """Fracción del audio que el detector Silero considera voz humana (0-1). 1.0 si no se puede medir."""
    try:
        from faster_whisper.vad import VadOptions, get_speech_timestamps
        ts = get_speech_timestamps(audio, VadOptions(threshold=0.5, min_speech_duration_ms=200,
                                                     min_silence_duration_ms=300, speech_pad_ms=100))
        return min(1.0, sum(t["end"] - t["start"] for t in ts) / max(1, len(audio)))
    except Exception as e:
        log.debug("VAD no disponible: %s", e)
        return 1.0


# ---------------------------------------------------------------------------------------- presentaciones

_INTRO_RX = re.compile(r"\b(?:te|le|les)\s+presento\s+a\s+(?:mi\s+\w+\s+)?([A-Za-zÁÉÍÓÚÑáéíóúñü]+(?:\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñü]+)?)"
                       r"|\b(?:este|esta|él|ella)\s+es\s+(?:mi\s+\w+\s+)?([A-ZÁÉÍÓÚÑ][a-záéíóúñü]+)", re.I)
_SELF_INTRO_RX = re.compile(r"\b(?:me\s+llamo|mi\s+nombre\s+es|(?:hola|mucho\s+gusto|encantad[oa])[,\s]+soy)\s+"
                            r"([A-Za-zÁÉÍÓÚÑáéíóúñü]+)", re.I)


def introduced_name(text: str) -> str | None:
    """«Ultron, te presento a María» / «ella es Ana» → nombre de la persona presentada."""
    m = _INTRO_RX.search(text or "")
    if not m:
        return None
    name = m.group(1) or m.group(2)
    return parse_name(name)


def self_introduction(text: str) -> str | None:
    """«Hola, me llamo Pedro» / «mucho gusto, soy Laura» → nombre de quien se presenta."""
    m = _SELF_INTRO_RX.search(text or "")
    return parse_name(m.group(1)) if m else None
