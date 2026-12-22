"""Bus de eventos entre el núcleo y la interfaz HUD (WebSocket).

Todo lo que el cerebro o las herramientas quieran mostrar (estado de la matriz,
texto, código en vivo, acciones, peticiones de confirmación) pasa por aquí.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections import deque
from typing import Any, Awaitable, Callable

from .. import config

log = logging.getLogger("utron.events")

Sender = Callable[[str], Awaitable[None]]

STATES = {"idle", "listening", "thinking", "speaking", "coding", "executing", "alert"}


class Hub:
    def __init__(self) -> None:
        self._clients: set[Sender] = set()
        self._pending: dict[str, asyncio.Future[bool]] = {}
        self.state = "idle"
        self.loop: asyncio.AbstractEventLoop | None = None
        # Historial real del panel «Síntesis de Código» (archivos, comandos, salidas, logs)
        self.code_history: deque[dict] = deque(maxlen=10)

    # --- clientes -------------------------------------------------------
    def add(self, sender: Sender) -> None:
        self._clients.add(sender)

    def remove(self, sender: Sender) -> None:
        self._clients.discard(sender)

    @property
    def has_clients(self) -> bool:
        return bool(self._clients)

    # --- emisión --------------------------------------------------------
    async def emit(self, type_: str, **data: Any) -> None:
        if type_ == "chat" and "audio_handled" not in data:
            from ..tools.voice import backend_tts_enabled  # import diferido (evita ciclo)
            data["audio_handled"] = backend_tts_enabled()
        msg = json.dumps({"type": type_, **data}, ensure_ascii=False, default=str)
        dead = []
        for send in list(self._clients):
            try:
                await send(msg)
            except Exception:  # cliente desconectado
                dead.append(send)
        for d in dead:
            self._clients.discard(d)

    def emit_threadsafe(self, type_: str, **data: Any) -> None:
        """Para herramientas que corren en hilos (to_thread)."""
        if self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(self.emit(type_, **data), self.loop)

    # --- panel de código --------------------------------------------
    def _code_item(self, file: str, content: str, kind: str, path: str = "") -> dict:
        item = {"file": file, "content": content[-60000:], "kind": kind, "path": path, "ts": time.time()}
        # el mismo archivo/canal reemplaza su entrada anterior
        for i, old in enumerate(self.code_history):
            if old["file"] == file and old.get("path", "") == path:
                del self.code_history[i]
                break
        self.code_history.append(item)
        return item

    async def code(self, file: str, content: str, kind: str = "file", path: str = "", live: bool = False) -> None:
        if path:  # misma ruta escrita con / o \ → misma pestaña
            import os
            path = os.path.normpath(path)
        if live:  # fragmento en curso: no se guarda en el historial hasta completarse
            await self.emit("code_live", file=file, content=content[-60000:], kind=kind, path=path)
            return
        await self.emit("code", **self._code_item(file, content, kind, path))

    def code_threadsafe(self, file: str, content: str, kind: str = "file", path: str = "", live: bool = False) -> None:
        if self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(self.code(file, content, kind, path, live), self.loop)

    async def set_state(self, state: str) -> None:
        if state in STATES and state != self.state:
            self.state = state
            await self.emit("state", state=state)

    async def action(self, text: str) -> None:
        log.info("ACCIÓN: %s", text)
        await self.emit("action", text=text)

    # --- protocolo de seguridad ----------------------------------------
    async def confirm(self, command: str, reason: str = "") -> bool:
        """Pide confirmación explícita al usuario. Sin HUD conectado, se pregunta por consola."""
        previous = self.state
        await self.set_state("alert")
        if not self.has_clients:
            def ask() -> bool:
                try:
                    return input(f"\n[ULTRON · ALERTA] {reason}\n  {command}\n¿Autoriza? (s/N): ").strip().lower() in {"s", "si", "sí", "y", "yes"}
                except (EOFError, OSError, RuntimeError):  # sin consola (pythonw): denegar
                    return False
            ok = await asyncio.to_thread(ask)
        else:
            cid = uuid.uuid4().hex
            fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            self._pending[cid] = fut
            from ..tools import voice   # import diferido (evita ciclo)
            spoken = voice.backend_tts_enabled()
            if spoken:  # el aviso lo dice la voz de Ultron (el HUD no debe leerlo también con la voz de Windows)
                voice.speaker.stop()
                voice.speaker.feed(f"Señor, necesito su autorización: {reason or 'acción delicada'}.")
                voice.speaker.flush()
            await self.emit("confirm", id=cid, command=command, reason=reason, audio_handled=spoken)
            try:
                ok = await asyncio.wait_for(fut, timeout=config.CONFIRM_TIMEOUT)
            except asyncio.TimeoutError:
                ok = False
                await self.action("Confirmación expirada: acción cancelada por seguridad.")
            finally:
                self._pending.pop(cid, None)
        await self.set_state("executing" if ok else previous)
        return ok

    def resolve_confirm(self, cid: str, ok: bool) -> None:
        fut = self._pending.get(cid)
        if fut and not fut.done():
            fut.set_result(bool(ok))


hub = Hub()
