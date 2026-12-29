# Guía de uso de Ultron

- [1. Requisitos](#1-requisitos)
- [2. Instalar](#2-instalar)
- [3. Cargar un modelo](#3-cargar-un-modelo)
- [4. Dar órdenes](#4-dar-órdenes)
- [5. Hablar con Ultron](#5-hablar-con-ultron)
- [6. Permisos y seguridad](#6-permisos-y-seguridad)
- [7. Usarlo desde el móvil](#7-usarlo-desde-el-móvil)
- [8. Memoria y ajustes](#8-memoria-y-ajustes)
- [9. Problemas frecuentes](#9-problemas-frecuentes)
- [10. Actualizar y desinstalar](#10-actualizar-y-desinstalar)

## 1. Requisitos

| | Recomendado | Mínimo |
|---|---|---|
| Sistema | Windows 11 de 64 bits | Windows 11 de 64 bits |
| Gráfica | NVIDIA con 8 GB o más y driver actualizado | Ninguna: funciona con el procesador, más despacio |
| RAM | 32 GB para modelos grandes (MoE) | 16 GB para modelos pequeños |
| Internet | Para la voz neuronal, buscar en la web y descargar modelos | El modelo local responde sin conexión |

No hace falta instalar Python, CUDA Toolkit ni llama.cpp: van en el instalador. **El modelo de IA no va incluido**; se descarga desde Ultron en el paso 3. Las cifras de RAM son orientativas.

## 2. Instalar

1. Descargue `Ultron-Setup-….exe` desde [Releases](https://github.com/trinidadretm-debug/ultron/releases/latest).
2. Ábralo. No necesita permisos de administrador.
3. El instalador no está firmado, así que Windows puede mostrar «Windows protegió su PC». Compruebe primero que el SHA-256 coincide con el publicado en la Release:

   ```powershell
   Get-FileHash .\Ultron-Setup-1.0.61.exe
   ```

   Si coincide, pulse **Más información → Ejecutar de todas formas**.
4. Elija **Instalación completa** si tiene una gráfica NVIDIA. Sin ella, en **Personalizada** puede desmarcar los motores CUDA.

## 3. Cargar un modelo

### Descargarlo desde Ultron

![Biblioteca de modelos](img/biblioteca.png)

1. Pulse **⚙ → BIBLIOTECA** y busque un modelo (por ejemplo `gemma` o `qwen`).
2. Elíjalo a la izquierda. A la derecha verá sus versiones y si caben en su gráfica.
3. Pulse **DESCARGAR**. Sigue en segundo plano y se puede reanudar.

Las etiquetas significan: **VISIÓN**, puede ver imágenes; **HERRAMIENTAS**, puede usar las de Ultron (recomendado); **MoE**, reparte el trabajo entre la gráfica y la RAM, y va rápido para su tamaño.

### Cargarlo

![Motor llama.cpp](img/motor.png)

1. En **⚙ → MOTOR LLAMA.CPP**, elija la **carpeta de modelos** y pulse **ESCANEAR**.
2. Seleccione el modelo y pulse **CARGAR MODELO**.
3. Cuando el estado sea **EN LÍNEA**, ya puede usarlo. Con la opción de carga automática marcada, se abre solo la próxima vez.

Ultron elige los ajustes según su equipo; normalmente no hay que tocar el resto. También puede usar LM Studio, Ollama o una API en la nube (**⚙ → NUBE**; la clave se guarda cifrada).

## 4. Dar órdenes

Escriba abajo y pulse **Enter** (**Shift+Enter** para saltar de línea). Puede pegar o arrastrar imágenes si el modelo tiene visión.

![Ultron creando un archivo](img/codigo.png)

Ejemplos:

- «Abre Spotify» · «¿Cuánta memoria libre tengo?»
- «Crea una página web con un formulario de contacto»
- «Revisa el proyecto de la carpeta tienda y corrige los errores»
- «Busca las noticias de hoy»
- «Redacta en Word una carta de renuncia y guárdala», «corrige este documento», «tradúcelo al inglés»
- «Haz una hoja de Excel con mis gastos y un gráfico», «añade una columna con el porcentaje»
- «Prepara una presentación de PowerPoint de cinco diapositivas sobre…»
- «Lee mis correos» (abre Gmail, con su sesión ya iniciada en el navegador, o Aurora Mail)
- «Busca una habilidad para rellenar formularios PDF» (pide permiso antes de instalarla)
- «Mira mi pantalla y dime qué error sale»
- «Recuerda que prefiero PHP con MySQL»

El código que escribe aparece en vivo a la derecha. Los proyectos se guardan en la carpeta de trabajo (**⚙ → GENERAL**). Una orden nueva interrumpe a Ultron; si estaba en una tarea, después la retoma.

## 5. Hablar con Ultron

- Diga **«Ultron»** y su orden: «Ultron, ¿qué hora es?».
- Con **VOZ CONTINUA** sigue escuchando tras responder, sin repetir su nombre.
- El botón del micrófono sirve para dictar una sola orden.
- La voz, el efecto, el tono y la velocidad se cambian en **⚙ → VOZ**.
- Diga **«Ultron, soy tu señor»** para que aprenda su voz, o use ⚙ → VOZ → **GUARDAR MI VOZ** y lea tres frases (lo más seguro si no le entiende bien). Las huellas de voz se guardan solo en su equipo.

La primera vez, el reconocimiento de voz puede tardar porque descarga su modelo.

## 6. Permisos y seguridad

Antes de borrar archivos, cerrar programas, ejecutar algo como administrador o hacer otra acción delicada, Ultron pide permiso. Si no responde en 120 segundos, la acción se cancela.

Hay una excepción: dentro de un proyecto en el que está trabajando puede borrar o sobrescribir archivos sin preguntar, porque forma parte de programar. Vaciar el proyecto entero o tocar algo fuera de él sí requiere permiso.

![Aviso de permiso](img/permiso.png)

> [!WARNING]
> Es una protección basada en patrones, no un entorno aislado: Ultron trabaja con los permisos de su usuario de Windows y los modelos pueden equivocarse. Lea lo que va a autorizar y tenga copias de seguridad de lo importante.

## 7. Usarlo desde el móvil

![Configuración del móvil](img/movil_ajustes.png)

1. Instale [Tailscale](https://tailscale.com/download) en el PC y en el móvil, con la misma cuenta.
2. En el PC, active **⚙ → MÓVIL**.
3. Abra en el móvil la dirección que aparece.
4. Pulse **GENERAR PIN** en el PC y escríbalo en el móvil. Vale 5 minutos y un solo uso.
5. En el menú del navegador elija **Instalar aplicación** para tenerlo como una app.

<img src="img/movil.png" alt="Ultron en el móvil" width="300">

- **🎤**: manténgalo pulsado para hablar, o toque una vez para empezar y otra para enviar.
- **🎧**: manos libres. Con la pantalla encendida diga «Ultron, …»; apagada, use el botón de los auriculares o ▶ en la pantalla de bloqueo.
- **📷**: envía una foto. **🔈**: lee las respuestas en voz alta.

La página solo es accesible desde sus dispositivos de Tailscale; no queda abierta a Internet. El PC debe estar encendido y con Ultron abierto.

## 8. Memoria y ajustes

Ultron recuerda conversaciones y preferencias en su PC. En **⚙ → MEMORIA** puede hacer un respaldo, restaurarlo o borrarla. Todo se guarda en `%LOCALAPPDATA%\Ultron`.

**Qué sale de su PC:** con un modelo local, las conversaciones no se envían a ningún proveedor de IA. Sí usan Internet la voz neuronal (Edge-TTS recibe el texto que lee), las búsquedas web, la biblioteca de modelos y, si lo activa, el motor en la nube.

## 9. Problemas frecuentes

| Problema | Solución |
|---|---|
| «No hay ningún motor en línea» | Cargue un modelo en **⚙ → MOTOR LLAMA.CPP** |
| Va muy lento o no carga | Cierre otros programas que usen la gráfica (LM Studio, juegos) o elija un modelo más pequeño. Si otro programa la ocupa mientras responde, Ultron le avisa de cuál es |
| No ve las imágenes | Use un modelo con **VISIÓN** y su proyector `mmproj` |
| Responde, pero no hace nada | Use un modelo con **HERRAMIENTAS** |
| No le oye | Revise el micrófono y el permiso en Windows → Privacidad → Micrófono |
| El móvil no conecta | Compruebe que Ultron está abierto y Tailscale conectado en los dos equipos |

Si no lo resuelve, abra un [issue](https://github.com/trinidadretm-debug/ultron/issues) con la versión, su gráfica, el modelo y lo que ocurrió. No publique claves ni datos personales.

## 10. Actualizar y desinstalar

Para actualizar, cierre Ultron e instale la versión nueva encima: se conservan los ajustes y la memoria. Para quitarlo, use **Desinstalar Ultron** en el menú Inicio.

## Documentos, hojas y presentaciones de Google

Ultron puede crear, leer, corregir, traducir y modificar archivos de Google. Solo ve los que él crea o los que usted elige en el selector de Google; el resto de su Drive, no. La contraseña se escribe en la página de Google y Ultron nunca la ve.

Preparación (una sola vez, gratis):

1. En [console.cloud.google.com](https://console.cloud.google.com) cree un proyecto, por ejemplo «Ultron».
2. En «APIs y servicios → Biblioteca» habilite Google Drive API, Google Docs API, Google Sheets API, Google Slides API y Google Picker API.
3. En «Google Auth Platform» pulse «Comenzar»: nombre «Ultron», su correo y público «Externo».
4. En «Público» pulse «Publicar aplicación». Si se queda «En prueba», Google corta el permiso cada 7 días.
5. En «Clientes → Crear cliente» elija «App de escritorio» y descargue el JSON.
6. En Ultron: ⚙ → GOOGLE → ELEGIR CREDENCIAL, y después CONECTAR.

Ejemplos: «crea un documento de Google con el acta de la reunión», «en mi hoja de Google Gastos añade una columna con el IVA», «traduce esta presentación al inglés: (enlace)».

Crear hojas y presentaciones de Google necesita tener Excel y PowerPoint en el equipo. Los cambios se deshacen en Google con Archivo → Historial de versiones. Para quitar el acceso: ⚙ → GOOGLE → DESCONECTAR.
