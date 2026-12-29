# U.L.T.R.O.N. — Asistente mayordomo de IA para Windows 11

Un mayordomo de IA que vive en su PC: conversa por voz o texto, programa, maneja Windows y busca en Internet, usando modelos que se ejecutan **en su propio equipo**.

[**⬇ Descargar el instalador**](https://github.com/trinidadretm-debug/ultron/releases/latest) · [**📖 Guía de uso**](docs/GUIA.md) · [Novedades](CHANGELOG.md)

![Pantalla principal de Ultron](docs/img/inicio.png)

## Qué puede hacer

- **Conversar por voz en español:** responde al decir «Ultron», con voz latina y efecto robótico.
- **Programar:** crea y corrige proyectos completos, muestra el código en vivo y prueba las webs.
- **Manejar el PC:** abre programas, controla ventanas y ejecuta comandos, y pide permiso antes de las acciones delicadas. Pulsa botones y rellena campos sin mover su ratón cuando el programa lo admite.
- **Trabajar con Word, Excel y PowerPoint:** crea, corrige, traduce y modifica documentos, hojas con fórmulas y gráficos, y presentaciones.
- **Usar archivos de Google:** Documentos, Hojas y Presentaciones, solo los que él crea o usted elige (en pruebas).
- **Leer su correo:** abre Gmail o Aurora Mail y le resume la bandeja.
- **Ver:** analiza imágenes y capturas de pantalla con modelos de visión.
- **Buscar en Internet** y resumir páginas.
- **Aprender habilidades nuevas** del catálogo abierto [skills.sh](https://skills.sh), siempre con su permiso.
- **Recordar** sus preferencias y conversaciones, guardadas en su PC.
- **Acompañarle en el móvil** por Tailscale, con chat, voz y fotos.
- **Descargar modelos** desde su biblioteca, que indica cuáles caben en su equipo.

| Programando | Biblioteca de modelos |
|---|---|
| ![Ultron escribiendo código](docs/img/codigo.png) | ![Biblioteca de modelos](docs/img/biblioteca.png) |
| **Aviso de permiso** | **En el móvil** |
| ![Aviso de permiso](docs/img/permiso.png) | <img src="docs/img/movil.png" alt="Ultron en el móvil" width="230"> |

## Empezar en 3 pasos

1. [Descargue el instalador](https://github.com/trinidadretm-debug/ultron/releases/latest) y ábralo.
2. En **⚙ → BIBLIOTECA**, descargue un modelo que quepa en su equipo.
3. En **⚙ → MOTOR LLAMA.CPP**, pulse **CARGAR MODELO** y diga «Ultron, hola».

Los detalles, el móvil y la solución de problemas están en la [guía de uso](docs/GUIA.md). Lo que sigue es la documentación técnica.

---

## Instalador

`build\Ultron-Setup-1.0.61.exe` instala Ultron para el usuario actual (sin permisos de administrador) en `%LOCALAPPDATA%\Programs\Ultron`:
la app nativa, el motor para **CPU** (ik_llama.cpp, cualquier PC) y, opcionalmente, los motores **CUDA** (llama.cpp oficial, principal, e ik_llama.cpp, respaldo) para GPUs NVIDIA de GTX 10 a RTX 50,
con las bibliotecas CUDA 12 incluidas (no hace falta instalar el CUDA Toolkit, solo el driver). Crea accesos directos en el escritorio y en el menú Inicio, y un desinstalador.
Los ajustes, la memoria y los registros se guardan en `%LOCALAPPDATA%\Ultron`.

El instalador tiene la ventana completamente oscura (negro y naranja, con el logo de Ultron).
Para recompilarlo: `.venv\Scripts\python installer\build_installer.py` (necesita Inno Setup 7 y las compilaciones `build-cuda-all` y `build-cpu` de ik_llama.cpp y el llama.cpp oficial con CUDA 12, cuya carpeta se indica con `LLAMA_CPP_ROOT`).
El logo, el icono y los banners se generan con `installer\make_assets.py`.

## Pruebas

```powershell
.venv\Scripts\python -m pytest
```
392 pruebas: protocolo de seguridad, herramientas reales de Windows, memoria, ajustes, escaneo de modelos, plan por hardware,
voz en streaming, cerebro contra un motor simulado (desbordes de contexto, modelos sin visión, llamadas escritas como texto) y seguridad del enlace local.

## Arranque desde el código

```powershell
.\Ultron.bat              # la primera vez crea .venv (Python 3.12) e instala todo
```

| Comando | Qué hace |
|---|---|
| `python -m utron_core` | App nativa en ventana maximizada (se puede minimizar; **F11** = pantalla completa) |
| `python -m utron_core --fullscreen` | App nativa directamente a pantalla completa |
| `python -m utron_core --browser` | Abre la interfaz en el navegador predeterminado |
| `python -m utron_core --headless` | Solo el núcleo en `http://127.0.0.1:47800` |

En la barra superior, el botón **Abrir en navegador** (a la izquierda de **VOZ CONTINUA**) abre la misma interfaz en el navegador. Las dos ventanas comparten el mismo núcleo en tiempo real.

Todo lo que muestra el HUD es real: telemetría, motor, voz, código que escribe el agente, comandos y su salida, y el registro del motor. Sin núcleo, el HUD indica «DESCONECTADO» y no inventa datos.

## Motor llama.cpp integrado (⚙ Configuración)

ULTRON arranca y detiene `llama-server.exe`. No hace falta lanzarlo a mano. Con GPU NVIDIA usa el **llama.cpp oficial**; si no puede cargar un modelo o se cae dos veces seguidas, pasa solo a **ik_llama.cpp**.

1. Pulse **⚙** en la barra superior → pestaña **MOTOR LLAMA.CPP**.
2. **Carpeta de modelos** → EXAMINAR (abre el selector de carpetas de Windows) o escriba la ruta y pulse ESCANEAR.
3. Elija un modelo de la lista (aparecen su cuantización y tamaño, y se avisa si a un GGUF dividido le faltan partes) → **CARGAR MODELO**.
4. La barra de estado muestra el log en vivo. Cuando el modelo está **EN LÍNEA**, el enrutador lo usa solo.

**Funciona con cualquier GPU o con CPU:** ULTRON detecta el hardware y elige la compilación adecuada del mismo árbol de ik_llama.cpp:
NVIDIA → `build-cuda` (añade las DLL de CUDA al PATH) · AMD / Intel → `build-vulkan` · sin GPU → `build-cpu` con `-ngl 0` y un hilo por núcleo físico.
Si la carga en GPU falla (por ejemplo, por falta de VRAM), reintenta en CPU automáticamente. En «Compilación» y «Dispositivo» puede forzar la opción que quiera.

Otros parámetros: contexto, capas en GPU, hilos, flash-attention, `--jinja`, proyector `mmproj` para visión, argumentos extra y carga automática del último modelo al iniciar.
El servidor se ata a un Job Object de Windows: si ULTRON se cierra, el modelo se descarga y la VRAM queda libre.
Por voz o texto: «¿qué modelos tengo?», «carga el Qwen 9B», «descarga el modelo».

## Voz (⚙ → VOZ)

Voz neuronal en **español latino** (Jorge · México por defecto; también Alonso, Gonzalo, Tomás, Lorenzo, Alex, Sebastián y Dalia) con efecto de **IA robótica**:
una sub-voz grave en capa, modulación en anillo, resonancia metálica, coro y eco de sala. Se ajustan la intensidad, el tono y la velocidad, y hay un botón PROBAR VOZ.
Edge-TTS necesita internet. Para una voz 100 % local, instale `piper-tts` y defina `UTRON_TTS=piper`.

## Motores neuronales (cascada automática)

1. **llama.cpp** (respaldo: ik_llama.cpp): `llama-server -m modelo-IQ4_KS.gguf --jinja --flash-attn -ngl 99 --port 8080`
2. **LM Studio**: servidor local en `:1234`, útil para modelos de visión (Qwen2.5-VL)
3. **Ollama**: `:11434`
4. **Cloud**: OpenRouter / Anthropic / OpenAI / Gemini, según la clave que ponga en `.env`

Para cambiar de motor: el selector de la barra superior, o por voz/texto («usa ollama», «cambia a LM Studio», «modo auto»).
Copie `.env.example` como `.env` para cambiar URLs, modelos, claves y voz.

> Use un modelo con *tool calling* (Qwen3, Qwen2.5-Coder, Llama 3.1+, etc.) y, en llama.cpp, el flag `--jinja`. Si el motor no admite herramientas, ULTRON sigue conversando sin ellas.

## Estructura

```
utron_hud.html            Interfaz Cyber-HUD (canvas holográfico, estados RGB, terminal, código LIVE)
utron_core/
  __main__.py             Lanzador: ventana nativa / navegador / headless
  server.py               FastAPI + WebSocket (/ws), telemetría cada segundo
  config.py               Configuración y cascada de motores
  core/brain.py           Enrutador neuronal + bucle agéntico con streaming y function calling
  core/persona.py         Personalidad del mayordomo
  core/safety.py          Detección de comandos destructivos y procesos críticos
  core/events.py          Bus HUD ↔ núcleo (estados, código, confirmaciones)
  tools/pc_control.py     Ratón, teclado, ventanas, programas, procesos, telemetría CPU/RAM/GPU
  tools/terminal.py       PowerShell / CMD con stdout y stderr
  tools/vision.py         Capturas de pantalla con mss → modelo multimodal
  tools/coder_agent.py    Leer, escribir y editar archivos, buscar, ejecutar pruebas (en vivo en el HUD)
  tools/web_search.py     DuckDuckGo / Tavily / Brave + extracción limpia de páginas
  tools/skills.py         Habilidades de terceros (catálogo de vercel-labs/skills): buscar, instalar, usar y quitar
  tools/voice.py          Palabra clave «Ultron», faster-whisper, Edge-TTS / Piper
  tools/memory.py         Memoria persistente SQLite + FTS5
```

## Terminales de Windows

- **`run_command`**: PowerShell, PowerShell 7 o CMD, con la salida en vivo en el panel de código (hasta 10 min por comando: pip, npm, winget, compilaciones). Con `admin` se ejecuta como administrador y aparece el aviso UAC de Windows.
- **`open_terminal`**: abre una terminal visible (Windows Terminal, PowerShell o CMD) en la carpeta que quiera, opcionalmente con un comando a la vista (servidores, procesos largos).
- **Permisos**: abrir una terminal vacía no pregunta. Sí piden su autorización los comandos destructivos, todo lo que se ejecute como administrador y cualquier comando lanzado en una terminal visible.
- El aviso de permiso lo dice solo la voz de Ultron. La voz de Windows queda como respaldo, por si la de Ultron no está disponible.

## Rendimiento

- Matriz holográfica a 60 FPS: 2–4 ms por fotograma (destellos pre-renderizados, filamentos agrupados, sin `shadowBlur`).
- Respuesta del modelo: el prompt del sistema es estable y se usa `cache_prompt`, así que la primera respuesta tarda unos 3 s y las siguientes empiezan en 1 s.
- Voz en streaming: empieza a hablar en la primera frase, mientras el modelo sigue generando. Una orden nueva la interrumpe.
- El contexto se gestiona solo: presupuesto según el tamaño de contexto, salidas largas recortadas y reintento automático si se desborda.

## Habilidades (skills)

Cuando a Ultron le falta un procedimiento especializado, busca una habilidad en el catálogo abierto de [vercel-labs/skills](https://github.com/vercel-labs/skills): guías `SKILL.md` hechas por terceros.

1. **Busca** y le dice qué encontró: nombre, origen, qué hace, instalaciones y avisos de seguridad publicados.
2. **Pide permiso** antes de instalarla. Instalar solo guarda los archivos en `%LOCALAPPDATA%\Ultron\habilidades`; no ejecuta nada.
3. **La lee y la aplica**. Si quiere ejecutar un script de la habilidad o modificarla, vuelve a pedir permiso.

Por voz o texto: «busca una habilidad para rellenar formularios PDF», «¿qué habilidades tienes?», «quita la habilidad pdf».

- No necesita Node ni `npx`: usa directamente las direcciones públicas de skills.sh. Las habilidades instaladas funcionan sin Internet.
- Al buscar o instalar, skills.sh recibe las palabras de la búsqueda y el nombre de la habilidad.
- El catálogo solo entrega archivos de texto: si una habilidad incluye fuentes o imágenes, no llegan.
- Solo se admiten habilidades alojadas en GitHub.

## Protocolo de seguridad

Las acciones destructivas pasan la matriz al estado **ALERTA** (rojo) y abren un diálogo de confirmación. Si no responde en 120 s, la acción se cancela. Cuentan como destructivas: borrar archivos, tocar el registro, cerrar procesos o servicios, apagar el equipo, trabajar con discos o permisos, sobrescribir archivos, usar git de forma irreversible o borrar bases de datos.
Es una red de seguridad basada en patrones, no un sandbox: ULTRON trabaja con los permisos de su usuario.

## Protocolo WebSocket (para ampliar la interfaz)

HUD → núcleo: `user`, `confirm_reply`, `set_engine`, `reset`, `set_tts`, `open_browser`, `voice_loop`, `listen_once`
Núcleo → HUD: `state`, `telemetry`, `engine`, `chat_start/delta/end`, `chat`, `action`, `code`, `confirm`, `audio_level`, `transcript`, `memory`, `error`

## Licencia

El código de Ultron se publica con licencia [MIT](LICENSE). Los componentes de terceros (llama.cpp, ik_llama.cpp, bibliotecas CUDA, modelos de voz y dependencias de Python) conservan sus propias licencias.
