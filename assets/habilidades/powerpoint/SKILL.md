---
name: powerpoint
description: Crear, corregir, traducir y modificar presentaciones de PowerPoint.
---
# Presentaciones de PowerPoint

## Crear: office_create con path .pptx
content: cada `# Título` empieza una diapositiva. La primera, sin viñetas, es la portada.

Diseño: Ion

# Título de la presentación
Subtítulo o autor y fecha

# La idea de esta diapositiva
- Punto corto
  - Detalle
- Otro punto
Notas: lo que dirá el orador, con frases completas.

# Comparación
| Opción | Costo | Plazo |
|---|---|---|
| A | $100 | 2 días |

# Con imagen
- Un punto o dos
![descripción](C:\ruta\foto.png)

- La línea `Diseño:` es opcional y va la primera. Sin ella sale un diseño limpio azul y blanco. Otros: Ion (oscuro), Facet (verde), Gallery, Integral, Organic, Retrospect, Slice, Wisp, Office Theme.
- Imágenes: solo archivos que existan en el equipo. Si faltan, puedes crearlas antes con tus herramientas de imagen.
- **negrita** para el dato clave.

Cómo hacerla buena:
- Una idea por diapositiva; el título la dice completa («Las ventas crecieron 20 %», no «Ventas»).
- 3 a 5 puntos de menos de 12 palabras. Los párrafos largos van en Notas.
- Orden: portada, problema o contexto, 3-6 diapositivas de contenido, conclusión y qué se pide.
- Cuenta: una diapositiva por minuto. Si el señor no dice cuántas, entre 6 y 10.
- Usa una tabla para comparar y no inventes cifras.
- Muchas diapositivas: crea las primeras 8 y sigue con append=true.

## Cambiar una que existe: office_edit
action=modificar con task concreto: textos, puntos, notas, diapositivas nuevas («añade tras la 3 una sobre costos con…»), borrarlas, moverlas o cambiar el diseño. traducir y corregir recorren todo el texto, con notas y diagramas.
Para saber qué contiene usa read_file.
