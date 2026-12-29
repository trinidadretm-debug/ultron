---
name: word
description: Crear, corregir, traducir y modificar documentos de Word (cartas, informes, contratos, currículums).
---
# Documentos de Word

## Crear: office_create con path .docx
content es Markdown y debe ser el texto completo y definitivo, sin huecos tipo «[tu nombre]» salvo datos que solo el señor sabe.
- `# Título` del documento, `## Sección`, `### Apartado`.
- `**negrita**`, `*cursiva*`, listas `- ` y `1. `, tablas `| A | B |`, enlaces `[texto](dirección)`.
- Salto de página: una línea con `---`.

Qué lleva cada uno:
- Carta: lugar y fecha, destinatario, asunto, saludo, 2-4 párrafos, despedida y firma. Sin títulos ni listas.
- Informe: título, resumen de un párrafo, secciones con hechos y cifras, conclusiones y próximos pasos.
- Contrato o acuerdo: partes, cláusulas numeradas, firmas. Di al señor que lo revise un profesional.
- Currículum: nombre y contacto, perfil en 2 líneas, experiencia (lo último primero), estudios, habilidades. Una página o dos.

Frases cortas, un tema por párrafo. No inventes datos, nombres ni cifras: si faltan, pregúntalos en un solo mensaje o déjalos marcados y dilo.
Documento largo (más de 3 páginas): crea la primera parte y sigue por secciones con append=true.

## Cambiar uno que existe: office_edit
- action=corregir: ortografía y gramática sin cambiar el sentido.
- action=traducir: task es el idioma («al inglés»); crea una copia.
- action=modificar: task con el cambio exacto, con los textos literales («cambia la fecha del 3 de mayo por 10 de mayo»).
No lo leas ni lo reescribas entero: office_edit conserva formato, imágenes y tablas. read_file solo si te preguntan por su contenido.

## Al terminar
Di en una frase qué hiciste y dónde quedó. Si el resultado trae «sin_hacer», dilo.
