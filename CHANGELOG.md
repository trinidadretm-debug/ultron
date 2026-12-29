# Historial de versiones de Ultron

## 1.0.61 — 28/12/2026
- Voz: botón GUARDAR MI VOZ (⚙ → VOZ), registro del señor aunque la frase se oiga mal y transcripción más precisa.

## 1.0.60 — 28/12/2026
- Conexión con Google: crear, leer, corregir, traducir y modificar Documentos, Hojas y Presentaciones de Google (⚙ → GOOGLE), solo con los archivos que usted elija.

## 1.0.59 — 28/12/2026
- Crea, corrige, traduce y modifica hojas de Excel (con fórmulas y gráficos) y presentaciones de PowerPoint, además de Word. Habilidades incluidas para documentos, hojas y presentaciones.

## 1.0.58 — 28/12/2026
- Word: redacta documentos a la vista del señor y corrige, traduce o modifica los que ya existen conservando su formato; read_file lee .docx. El aviso de gráfica ocupada ya no confunde la ventana de Ultron con otro programa

## 1.0.57 — 28/12/2026
- Corregida la fecha: al retomar una conversación de otro día, Ultron ya no toma aquel día por el de hoy

## 1.0.56 — 27/12/2026
- Avisa en pantalla y por voz cuando otro programa ocupa la tarjeta gráfica y por eso el modelo local responde lento

## 1.0.55 — 26/12/2026
- Clics y lectura de ventanas sin la espera de unos 25 s: la ventana se busca directamente en Windows, sin consultar a todos los programas abiertos

## 1.0.54 — 26/12/2026
- Trabaja sin mover el ratón del señor: pulsa botones y rellena campos en segundo plano, y vuelve al ratón si el programa no lo admite; clics por nombre mucho más rápidos. Al pedirle leer el correo abre Gmail o Aurora Mail y resume la bandeja

## 1.0.53 — 26/12/2026
- Más rápido en órdenes de varios pasos: con modelos como Qwen4, dejar de razonar tras el primer paso ya no obliga al motor local a releer todas las instrucciones

## 1.0.52 — 26/12/2026
- Habilidades: tras buscar una, el motor local ya no relee todas las instrucciones desde cero (la lista de herramientas queda fija durante la orden) y las descripciones de herramientas ocupan menos contexto

## 1.0.51 — 25/12/2026
- Habilidades: Ultron busca guías de terceros en el catálogo de vercel-labs/skills (skills.sh) cuando le falta una, enseña nombre, origen, qué hace y avisos de seguridad, y la instala solo con permiso; ejecutar sus scripts o modificarla también pide permiso. No necesita Node. El aviso de permiso ya no corta las rutas largas

## 1.0.50 — 21/12/2026
- Móvil: corregido el micrófono (el PC no podía leer los audios), botón de un toque o mantenido, y responde a «Ultron» con manos libres y la pantalla encendida.

## 1.0.49 — 21/12/2026
- Motor principal: llama.cpp oficial (más rápido); ik_llama.cpp queda de respaldo automático si no carga un modelo o se cae dos veces. Los modelos MoE grandes reparten solos sus expertos entre la VRAM y la RAM.

## 1.0.48 — 21/12/2026
- Modo móvil: la sesión permanece al cerrar y abrir la app (cookie Lax y restauración con la clave guardada en el móvil); no vuelve a pedir el PIN

## 1.0.47 — 21/12/2026
- Modo móvil por Tailscale: app instalable (PWA) con chat, fotos, notas de voz, botón de parar y permisos; manos libres con la pantalla apagada (botón de auriculares o pantalla de bloqueo) y la voz de Ultron; vinculación por PIN con bloqueo de intentos y revocación; desde fuera solo la página móvil. Pestaña MÓVIL en Configuración

## 1.0.46 — 21/12/2026
- Las tareas interrumpidas se retoman solas al terminar de atender la interrupción (hasta 3 anidadas), salvo si se pide parar o cambiar de tarea; «para» como preposición ya no detiene a Ultron

## 1.0.45 — 21/12/2026
- Laboratorio: la copia se mantiene al día mientras sirve (vigilante); la comprobación automática tras editar prueba desde public/index.php y en el laboratorio (sin errores falsos); proyectores mmproj de nombre genérico junto a su modelo y descarga automática del proyector en la biblioteca; aviso de modelo sin visión

## 1.0.44 — 20/12/2026
- Detección de modelos MoE por el número de expertos de la cabecera GGUF (gpt-oss, Mixtral, DeepSeek… reciben el reparto equilibrado GPU/RAM aunque su nombre no lleve A3B)

## 1.0.43 — 20/12/2026
- Biblioteca de modelos en Configuración: busca GGUF en Hugging Face, LM Studio, Hermes, Unsloth y bartowski con visión, herramientas y MoE, indica si caben en el equipo y los descarga en la carpeta de modelos en segundo plano (reanudar/cancelar); bloqueo de PowerShell ampliado a WriteAllText, StreamWriter y redirecciones

## 1.0.42 — 20/12/2026
- Laboratorio aislado PHP+MySQL (puertos 47306/47380) usado por test_web y view_web en cualquier proyecto; no se queda parado tras anunciar un paso; registro de reescrituras entre órdenes y bloqueo tras avisos ignorados; carga real de clases en test_web; scripts de _pruebas sin exigir lógica real

## 1.0.41 — 20/12/2026
- Sintaxis comprobada al momento tras cada escritura; append_file mete los métodos dentro de la clase; se bloquean reescrituras masivas con PowerShell (rompen tildes); aviso si vuelve a reescribir archivos ya revisados

## 1.0.40 — 20/12/2026
- Nueva herramienta view_web: Ultron mira el diseño de las webs en escritorio y móvil y lo corrige. Las rutas con el nombre del proyecto mal escrito van a la carpeta real. Menos relecturas de contexto en auditorías largas

## 1.0.39 — 20/12/2026
- Si una charla de fondo se toma como orden a mitad de un proyecto, Ultron contesta y retoma el proyecto solo

## 1.0.38 — 20/12/2026
- El gráfico de modulación acústica queda siempre visible: la telemetría se desplaza y el HUD se compacta en ventanas bajas

## 1.0.37 — 20/12/2026
- Un archivo que se repite ya no detiene todo el proyecto: se reintenta por partes o se deja para el final, con freno anti-repetición (DRY) en el motor local

## 1.0.36 — 20/12/2026
- Panel TOKENS EN VIVO en el HUD (fase, contexto ocupado, lectura, pensando, escribiendo, velocidad); retoma el proyecto solo tras responder una pregunta; con el disco lleno avisa en vez de borrar archivos.

## 1.0.35 — 20/12/2026
- Detecta vistas que el código pide y no existen (MVC) y las añade a lo pendiente; responde a preguntas hechas a mitad de un trabajo y luego continúa; recorrido de archivos más rápido (sin vendor/).

## 1.0.34 — 20/12/2026
- La voz sigue escuchando mientras Ultron trabaja en una orden larga y no se escucha a sí mismo; aviso cuando php -r / python -c / node -e en PowerShell pierden sus $variables.

## 1.0.33 — 20/12/2026
- Estructura del prompt con varios archivos por línea; no se recoloca un archivo puesto en una carpeta concreta del proyecto (fin del bucle de backup.php); compactación estable del historial para aprovechar la caché del motor.

## 1.0.32 — 20/12/2026
- Contexto que se amplía midiendo la VRAM real; reintento automático cuando el razonamiento llena el contexto; modelos MoE más rápidos (expertos en GPU si caben, lotes grandes); búsqueda web reintenta sin fechas; registro de voz descartada.

## 1.0.31 — 19/12/2026
- Voz: se descartan las frases que Whisper inventa con ruido («¡Suscríbete!»), el botón del micrófono ya no graba a la vez que la escucha permanente, sin señor registrado no pregunta nombres y los nombres se validan mejor; recuerdos e historial de carpetas borradas ya no se dan por existentes; los modelos «borrador» (DFlash/EAGLE) se detectan y no se cargan; los modelos que no caben en la VRAM se reparten entre GPU y RAM (MoE: expertos en la RAM)

## 1.0.30 — 19/12/2026
- Reconocimiento de voces: «Ultron, soy tu señor» guarda la voz del señor; a voces desconocidas les pregunta el nombre y las llama por él; presentaciones («te presento a María») con saludo; descarta ruidos que no son voz e ignora la tele y voces ajenas durante la conversación; opción de participar con sugerencias en conversaciones entre personas conocidas (voz continua); voces conocidas en ⚙ → VOZ

## 1.0.29 — 19/12/2026
- Ultron revisa su trabajo al terminar cada orden: revisión entre archivos, prueba real de webs PHP y compilación de cualquier lenguaje (build_project: comprobar, probar, .exe, .apk); install_tool instala lo que falte; mapa del proyecto para seguir la misma lógica; respeta el estilo pedido (p. ej. Bootstrap); termina los archivos a medias antes de empezar otros; perfil de agente completo para modelos de 10B o más; más autonomía al programar con copia de versiones anteriores; pestaña ⚙ → MEMORIA con respaldar, restaurar y limpiar; instalación limpia sin datos del equipo

## 1.0.28 — 19/12/2026
- Cuando la nube agota su cupo, queda en pausa 3 minutos y las órdenes siguientes van directas al motor local (antes perdía ~20 s reintentando en cada orden).

## 1.0.27 — 19/12/2026
- La estructura de un proyecto borrado ya no se impone al nuevo (antes movió archivos bien ordenados a la raíz). La revisión automática detecta código sin implementar —funciones vacías con solo un return y comentarios de relleno como «// Lógica para…» o «// Aquí se guardaría…»— y obliga a escribir la lógica real. Regla: código completo y funcional, sin esqueletos, y sin usar el puerto 8080 del motor en los proyectos web. list_dir de una carpeta que no existe da un aviso claro.

## 1.0.26 — 19/12/2026
- Si el modelo anuncia lo que va a hacer pero no usa ninguna herramienta (típico de FreeLLMAPI en modo «auto», que reparte las peticiones entre modelos sin llamadas a funciones), Ultron le pide actuar; si sigue sin hacerlo y es la nube, continúa la orden con el motor local y avisa para elegir un modelo concreto.

## 1.0.25 — 19/12/2026
- Protección de archivos: New-Item -Force, Clear-Content y redirecciones que vacían archivos ahora piden permiso (antes un New-Item -Force dejó api.php en 0 bytes sin preguntar). Si el señor rechaza una acción, no se le vuelve a preguntar por lo mismo en esa orden y el modelo debe preguntarle cómo seguir (antes repetía la petición cada pocos segundos). Rellenar un archivo vacío no pide permiso.

## 1.0.24 — 19/12/2026
- El teclado pega desde el portapapeles cualquier texto con símbolos, tildes o ñ (con distribución española «#», «!», «@» se tecleaban mal y las contraseñas llegaban cambiadas). Errores temporales de la nube o del gateway (502/503/504, p. ej. FreeLLMAPI saturado): espera, reintenta y si persisten continúa con el motor local. Reescribir scripts temporales de _pruebas/ ya no pide permiso.
- El teclado solo escribe en la ventana objetivo (la indicada o la última con la que trabajó): la pone al frente y comprueba que es la activa antes de escribir; si no, no escribe (antes podía escribir en la ventana activa, p. ej. el chat del señor). Para abrir páginas web usa open_app con la URL.

## 1.0.23 — 19/12/2026
- Clic y escritura por nombre con la accesibilidad de Windows: click_element pulsa botones o enlaces por su texto (p. ej. «Iniciar Sesión»), type_in_field escribe en un campo localizado por su etiqueta (admite tildes y ñ) y ui_elements lista lo que hay en una ventana; funciona con Chrome, Edge y la mayoría de programas. El ratón acepta coordenadas de la última captura (coords='captura') y las convierte solo. Los modelos de la nube que razonan tienen más margen de razonamiento (el motor local no cambia).

## 1.0.22 — 19/12/2026
- Las órdenes largas ya no desbordan el contexto del motor local: lo acumulado dentro de la orden se compacta (salidas antiguas recortadas, los 4 últimos mensajes intactos) y, si aun así no cabe, se omiten los pasos más antiguos con aviso al modelo; la estimación de tokens se calibra con lo que el motor dice haber leído y las imágenes cuentan su coste real; margen fijo del 72 % del contexto.

## 1.0.21 — 18/12/2026
- Nube: nuevo proveedor FreeLLMAPI (gateway local de modelos gratuitos, http://127.0.0.1:31415/v1); cada modelo de la nube usa su máximo de respuesta publicado (visible al cargar modelos) y, si el proveedor impone un límite menor (p. ej. Groq «Limit 1000»), se ajusta a ese límite exacto o continúa la orden con el motor local; el motor local no cambia (8192). Edición más fiable: coincidencia tolerante a espacios y nueva herramienta replace_lines para reemplazar o borrar un rango de líneas; si un archivo no existe se sugieren nombres parecidos.
- El contexto de cada modelo de la nube se ajusta solo: usa el que publica el proveedor al cargar modelos y, si rechaza una petición por tamaño (413, límite por minuto), recuerda lo que sí acepta para no volver a fallar.

## 1.0.20 — 18/12/2026
- Autoprotección: Ultron se niega a cerrar sus propios procesos (su motor llama-server, la aplicación, su ventana) por PID o nombre; el aviso de cierre dice qué programa es. Reinicio automático del motor si se cierra inesperadamente (máx. 2 cada 10 min) y la orden en curso se reintenta; se registran las últimas líneas del motor. Nueva pestaña ⚙ → NUBE (API): proveedor (OpenRouter, OpenAI, Anthropic, Gemini, Groq, DeepSeek, Mistral, xAI o personalizado), clave cifrada con DPAPI de Windows, cargar la lista de modelos para escoger, probar conexión; respaldo en AUTO o forzado con «Cloud API».

## 1.0.19 — 18/12/2026
- Ya no se para a mitad de tarea por llamadas mal formadas: repara rutas de Windows sin escapar, comas finales y cierres que faltan, y si no puede, pide al modelo repetir la acción. Comprobación de puertos también en IPv6 (localhost puede escuchar solo en ::1) y los servidores usan 127.0.0.1 sin ambigüedad. Los scripts de prueba van en la subcarpeta _pruebas/ del proyecto y se borran al terminar.

## 1.0.18 — 18/12/2026
- Los comandos de servidor (php -S, npm run dev, python -m http.server, flask run, uvicorn...) se abren en su propia ventana y siguen funcionando sin bloquear a Ultron (antes se quedaba esperando hasta agotar el tiempo y mataba el servidor, y la web se quedaba cargando sin fin); con php -S comprueba antes que el puerto esté libre y, si no, usa otro.

## 1.0.17 — 18/12/2026
- La muletilla «Permiso concedido…» se limpia en cualquier línea de la respuesta, no solo al principio. Una orden nueva del señor detiene también el comando que esté ejecutándose; límite por comando de 3 minutos (hasta 30 solo para instalaciones o compilaciones). Si un archivo está en uso por otro programa, Ultron pide cerrarlo en vez de reintentar en bucle.
- Capturas recortadas: Ultron captura solo la ventana que necesita (por su título, p. ej. «Chrome») o una zona concreta, en vez de toda la pantalla: más detalle y análisis más rápido; nunca se captura a sí mismo por error; devuelve el desplazamiento para hacer clic en la posición correcta.
- Pegar imágenes para que Ultron las analice: Ctrl+V, arrastrar y soltar o el botón 📎 (hasta 4 por orden, reducidas a 1024 px); van al modelo con visión junto con la orden; si el modelo no tiene visión se conserva el texto; las capturas de pantalla también se reducen a 1024 px para analizarse más rápido.
- Probar webs en el navegador: nueva herramienta que arranca un servidor PHP (o estático) en un puerto libre y abre la página; Ultron sabe que el 8080 es su motor y el 47800 su interfaz (un 404 en localhost:8080 no es el proyecto); al cerrar Ultron se detienen sus servidores; antes de arrancar comprueba que el puerto esté libre de verdad (también en otras interfaces) y, si no, usa el siguiente libre; si no logra arrancar, reintenta en otro puerto.

## 1.0.16 — 18/12/2026
- «Continúa» ya no mezcla tareas viejas: solo usa la última actividad (o la del proyecto en curso) y no activa razonamiento extra; «continúa» y «continua» se tratan igual. Si el motor se queda sin responder más de 5 minutos, reintenta una vez. Registro de tiempos del motor por respuesta (tokens leídos, velocidad, tiempo hasta el primer dato) y consulta local del registro en /api/logs para diagnóstico.

## 1.0.15 — 18/12/2026
- Nueva herramienta check_code: revisa de una vez la sintaxis de un proyecto entero (PHP, JS, Python, JSON, HTML) y el código repetido, en un solo paso en lugar de archivo por archivo; mensajes de revisión adecuados a cada problema (listas repetitivas, funciones casi idénticas, duplicados).

## 1.0.14 — 18/12/2026
- Hasta 56 pasos por orden; al llegar al límite dice qué hizo, qué falta de la estructura y que se diga «continúa»; cuando el señor pide corregir algo concreto hace solo eso; el registro de actividades ya no anota «Reescribiendo» un archivo nuevo.
- Margen de pasos adaptable: si la tarea sigue avanzando (crea o corrige archivos) amplía el margen de 20 en 20 pasos hasta un tope de seguridad de 160; si da vueltas 10 pasos sin cambiar nada, se detiene y explica qué hizo.

## 1.0.13 — 18/12/2026
- Más protección contra código en bucle: detecta variantes sin fin (muchas funciones con el mismo cuerpo) y listas sin fin (20+ líneas casi iguales seguidas); ningún archivo se amplía por encima de ~80 mil caracteres ni más de 3 continuaciones.

## 1.0.12 — 18/12/2026
- Proyectos estructurados: si el señor da una estructura de carpetas (árbol ├──), Ultron la guarda y la hace cumplir en cada orden (recuerda al modelo qué existe y qué falta, y coloca cada archivo en su ruta aunque el modelo lo escriba en otro sitio); si no la da o es poco clara, el modelo debe diseñar primero una estructura ordenada en ESTRUCTURA.md antes de escribir código (lo exige el sistema); puede ampliar la estructura del señor sin cambiar lo que él definió.
- Protección contra código en bucle: si el modelo repite funciones o bloques al escribir, se descarta esa parte (el archivo queda como estaba) y se le pide continuar; máximo 4 partes largas por archivo; la revisión final detecta funciones duplicadas.

## 1.0.11 — 18/12/2026
- Proyectos largos: hasta 36 pasos por orden; los archivos de un turno interrumpido se revisan en el siguiente; aviso de sobrescritura con líneas y fecha del archivo actual y lo que se perdería; en proyectos existentes revisa qué archivos hay y crea solo los que faltan.
- Acciones con nombres cortos: «Creando pagos.php», «Leyendo api.php», «Editando index.php» (sin la ruta completa); la voz dice solo el nombre del archivo o carpeta.

## 1.0.10 — 18/12/2026
- Revisión automática de sintaxis de cada archivo que escribe (PHP con php -l y JavaScript con node --check si están instalados; Python, JSON y HTML con comprobaciones propias): si hay errores, el modelo los corrige con la línea exacta antes de dar la tarea por terminada; también detecta resúmenes internos copiados en el código.

## 1.0.9 — 18/12/2026
- Proyectos de código fiables: archivos muy largos se guardan y continúan solos donde quedaron (sin cortes prematuros ni secciones repetidas); las llamadas cortadas ya no rompen la conversación (antes daban «Failed to parse tool call arguments»); el modelo ya no puede copiar resúmenes internos dentro de los archivos; si da por terminado un archivo a medias se le pide terminarlo; revisión automática de páginas HTML (cierre del documento, contenido duplicado y elementos que usa el JavaScript); razona solo al planificar, los pasos siguientes van directos.

## 1.0.8 — 18/12/2026
- Archivos grandes por partes: nueva herramienta append_file y máximo ~200 líneas por llamada; si una llamada se corta por longitud (error «Failed to parse tool call arguments»), Ultron se recupera solo y continúa escribiendo por partes.

## 1.0.7 — 18/12/2026
- Proyectos de código: Ultron crea los archivos de verdad (una carpeta por proyecto, un archivo por paso) en vez de pegar el código en el chat; si lo pega, lo guarda solo como archivos; el código ya escrito no llena el contexto. Contexto adaptable: caché KV q8_0 (mitad de VRAM por token) y ampliación automática del contexto con órdenes largas según la memoria libre (⚙ → Motor). Avisos de error del motor más claros. El detector de bucles ya no corta código con líneas repetidas.

## 1.0.6 — 18/12/2026
- Ultron ya no se queda atascado generando: detector de bucles, límite al razonamiento (pasado ~1 min responde directamente), tope de 8192 tokens y 4 min por respuesta; una orden nueva interrumpe la respuesta en curso y libera el motor al instante.

## 1.0.5 — 18/12/2026
- Escucha de voz adaptativa al ruido del micrófono; «Ultron» al inicio de cualquier frase; la app se cierra al instante y por completo al cerrar la ventana.
- «Abre Spotify / Discord / Steam / un juego…»: Ultron busca entre todas las apps instaladas del menú Inicio (también las de Microsoft Store), tolera erratas y nombres en español («bloc de notas», «calculadora»); si no la encuentra lo dice y sugiere nombres parecidos en vez de afirmar que la abrió.

## 1.0.4 — 17/12/2026
- Corregido el cierre de Ultron al empezar a hablar: el sistema de audio ya no se reinicia (para detectar micrófonos nuevos) mientras suena la voz o se graba.
- Memoria persistente: la conversación se guarda en SQLite mensaje a mensaje y se restaura al abrir Ultron (también tras un cierre inesperado); cada tarea realizada queda registrada como recuerdo con fecha; «¿qué estuvimos haciendo?» responde con las actividades reales.

## 1.0.3 — 17/12/2026
- Decir «Ultron» activa el modo escucha siempre, aunque la voz continua esté apagada (el nombre debe ir al principio; se ignoran conversaciones ajenas); voz continua = conversación seguida sin repetir el nombre; aviso de «SIN MICRÓFONO» y detección automática al conectarlo; opción en ⚙ → GENERAL.
- Arranque con motor: carga el modelo guardado (se conserva al actualizar); el modelo elegido persiste hasta que se cambie a mano (si no está disponible, avisa en vez de sustituirlo); en una instalación limpia elige y carga automáticamente el mejor modelo .gguf que quepa en la GPU con ik_llama.cpp; si no hay modelos, abre la configuración.
- Visión automática: detecta y carga el proyector mmproj de cada modelo (también si está en otra carpeta, p. ej. LM Studio); selector Automático / Sin visión / manual; indicador 👁 en el HUD.
- El reloj del HUD y la hora que dice Ultron usan el formato configurado en Windows (12 h con a. m./p. m. o 24 h).
- Selector de voz en la barra superior: Ultron (IA robótica, por defecto), Jorge natural, Mayordomo IA (estilo J.A.R.V.I.S., sin imitar a ningún actor) y Dalia (voz femenina latina); los ajustes manuales aparecen como «Personalizada».
- Saludos naturales y rápidos: ya no empieza las respuestas con «Permiso concedido» (solo se usan recuerdos relacionados con lo que dice el señor; reglas de estilo; salvaguarda que limpia esas muletillas); saluda solo cuando el señor saluda; saluda según la hora; razonamiento automático: responde en ~1 s a la charla y razona en las tareas (⚙ → GENERAL).

## 1.0.2 — 17/12/2026
- Carpetas reales de Windows (respeta la redirección a OneDrive); no escribe en carpetas sincronizadas (OneDrive, Dropbox, Google Drive, MEGA): avisa y pide otra ruta; carpeta de trabajo local configurable (⚙ → GENERAL); corregido el nombre del grupo del menú Inicio que cancelaba el instalador.

## 1.0.1 — 16/12/2026
- Terminales de Windows visibles y como administrador con permiso; salida de comandos en vivo; aviso de permiso con una sola voz; ventana maximizada (F11 pantalla completa); instalador oscuro que actualiza encima; versión automática.

## 1.0.0 — 16/12/2026
- Primera versión: HUD holográfico, núcleo agéntico, motor ik_llama.cpp integrado (CUDA y CPU), voz robótica latina, terminales de Windows con permisos, instalador oscuro.
