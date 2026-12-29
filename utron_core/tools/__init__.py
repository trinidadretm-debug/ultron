"""Registro de herramientas (Function Calling, formato OpenAI).

Cada herramienta se declara con el decorador @tool. El registro:
  * genera el esquema JSON para el modelo,
  * cambia el estado visual de la matriz mientras se ejecuta,
  * aplica el Protocolo de Seguridad (confirmación) antes de acciones destructivas,
  * ejecuta funciones síncronas en un hilo para no bloquear el núcleo.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
import sys
import logging
import traceback
from dataclasses import dataclass
from typing import Any, Callable

from ..core.events import hub

log = logging.getLogger("utron.tools")


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: Callable[..., Any]
    state: str = "executing"
    # Recibe los argumentos y devuelve un motivo (str) si requiere confirmación, o None. Puede ser asíncrono y devolver
    # (motivo, detalle) para que el aviso enseñe el detalle en vez de la etiqueta.
    guard: Callable[[dict], Any] | None = None
    # Texto legible de la acción para el HUD.
    describe: Callable[[dict], str] | None = None
    # Si devuelve False, el modelo no la ve todavía (cada herramienta ocupa contexto en TODAS las órdenes).
    visible: Callable[[], bool] | None = None

    def schema(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}


last_label = ""
DENIED: set = set()      # acciones rechazadas por el señor en la orden actual (se vacía en cada orden nueva)


def _action_key(name: str, args: dict) -> str:
    """Misma acción = misma herramienta sobre el mismo objetivo (ruta, comando o proceso), aunque cambie el contenido."""
    target = args.get("path") or args.get("command") or args.get("pid") or args.get("name") or args.get("title") or ""
    return f"{name}:{str(target).strip().lower()}"
REGISTRY: dict[str, Tool] = {}


def tool(name: str, description: str, properties: dict | None = None, required: list[str] | None = None, *,
         state: str = "executing", guard=None, describe=None, visible=None):
    def deco(func):
        REGISTRY[name] = Tool(
            name=name,
            description=description,
            parameters={"type": "object", "properties": properties or {}, **({"required": required} if required else {})},
            func=func, state=state, guard=guard, describe=describe, visible=visible,
        )
        return func
    return deco


def schemas() -> list[dict]:
    return [t.schema() for t in REGISTRY.values() if t.visible is None or t.visible()]


async def call(name: str, raw_args: str | dict) -> Any:
    """Ejecuta una herramienta y devuelve su resultado (str o dict serializable)."""
    t = REGISTRY.get(name)
    if not t:
        return {"error": f"Herramienta desconocida: {name}"}
    try:
        args = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
    except json.JSONDecodeError as e:
        return {"error": f"Argumentos JSON inválidos: {e}"}

    if name in ("write_file", "append_file", "edit_file", "replace_lines") and re.match(r"\s*google\s*:", str(args.get("path") or ""), re.I):
        return {"error": "Los archivos de Google se crean con office_create y se cambian con office_edit."}
    label = t.describe(args) if t.describe else f"{name}({', '.join(f'{k}={str(v)[:60]!r}' for k, v in args.items())})"
    global last_label
    last_label = label                 # el registro de actividades usa la etiqueta de ANTES de ejecutar
    await hub.action(label)

    from .skills import guard_reason      # código o archivos de habilidades de terceros: siempre con permiso
    skill_reason = guard_reason(name, args)
    if t.guard or skill_reason:
        reason = t.guard(args) if t.guard else None
        if inspect.isawaitable(reason):
            reason = await reason
        if isinstance(reason, tuple):
            reason, label = reason
        if skill_reason and args.get("command"):
            label = str(args["command"])[:2000]      # el señor debe ver la orden entera antes de autorizarla
        reason = " · ".join(r for r in (reason, skill_reason) if r)
        if reason:
            key = _action_key(name, args)
            if key in DENIED:          # ya la rechazó en esta orden: no se le vuelve a preguntar
                return {"cancelled": True, "message": "El señor YA rechazó esta acción en esta orden. No la repitas: "
                                                      "explícale qué querías hacer y pregúntale cómo prefiere seguir."}
            if not await hub.confirm(label, reason):
                DENIED.add(key)
                return {"cancelled": True, "message": "El usuario DENEGÓ la autorización. No reintentes esta acción ni la disfraces."}

    await hub.set_state(t.state)
    try:
        if inspect.iscoroutinefunction(t.func):
            result = await t.func(**args)
        else:
            result = await asyncio.to_thread(t.func, **args)
        result = result if result is not None else {"ok": True}
        await _show_result(name, args, result)
        return result
    except TypeError as e:
        return {"error": f"Parámetros incorrectos para {name}: {e}"}
    except Exception as e:  # la herramienta falla, el núcleo no
        log.warning("Fallo en %s: %s", name, traceback.format_exc())
        if isinstance(e, OSError) and (getattr(e, "errno", None) == 28 or getattr(e, "winerror", None) in (112, 39)):
            await hub.action("¡El disco está lleno! Detengo el trabajo y aviso al señor")
            return {"error": f"{type(e).__name__}: {e}",
                    "disco_lleno": ("El disco está LLENO. NO borres ningún archivo (ni del proyecto ni del sistema) para "
                                    "hacer sitio: detén el trabajo y dile al señor que libere espacio en el disco; cuando "
                                    "lo haga, vuelve a escribir este archivo.")}
        return {"error": f"{type(e).__name__}: {e}"}


_CODER_TOOLS = {"read_file", "write_file", "edit_file", "run_tests"}  # ya publican su propio contenido


async def _show_result(name: str, args: dict, result: Any) -> None:
    """Publica en el panel de código la salida REAL de la herramienta."""
    if name in _CODER_TOOLS:
        return
    try:
        if name == "run_command" and isinstance(result, dict):
            shell = args.get("shell", "powershell")
            prompt = "C:\\>" if shell == "cmd" else "PS>"
            body = (result.get("stdout") or "") + (("\n[stderr]\n" + result["stderr"]) if result.get("stderr") else "")
            if result.get("error"):
                body += f"\n[error] {result['error']}"
            text = f"{prompt} {args.get('command', '')}\n\n{body.rstrip()}\n\n# código de salida: {result.get('exit_code')}"
            await hub.code(f"{shell}.log", text, "output")
            return
        clean = {k: v for k, v in result.items() if k != "_image_b64"} if isinstance(result, dict) else result
        text = json.dumps({"herramienta": name, "argumentos": args, "resultado": clean}, ensure_ascii=False, indent=2, default=str)
        await hub.code(f"{name}.json", text[:30000], "tool")
    except Exception as e:  # nunca romper la ejecución por la vista
        log.debug("No se pudo mostrar %s: %s", name, e)


def load_all() -> None:
    """Importa los módulos de herramientas (cada uno se registra solo)."""
    from . import builder, coder_agent, lab, memory, pc_control, skills, terminal, vision, web_check, web_search, office, word_edit  # noqa: F401
    if sys.platform == "win32":
        try:
            from . import uia  # noqa: F401  (clic y escritura por nombre con la accesibilidad de Windows)
        except Exception as e:      # sin pythonnet: Ultron sigue funcionando con ratón y capturas
            log.warning("Clic por nombre no disponible: %s", e)
    from ..core import llm_server  # noqa: F401  (herramientas de modelos ik_llama.cpp)
