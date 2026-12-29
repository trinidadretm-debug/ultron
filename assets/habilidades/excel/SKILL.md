---
name: excel
description: Crear, corregir, traducir y modificar hojas de cálculo de Excel con fórmulas y gráficos.
---
# Hojas de Excel

## Crear: office_create con path .xlsx
content: un título `## Nombre` por hoja y debajo su tabla. La PRIMERA tabla empieza en A1: la fila 1 son los encabezados y los datos empiezan en la fila 2.

## Ventas
| Mes | Ventas | Costo | Ganancia | Margen |
|---|---|---|---|---|
| Enero | $12,500 | $8,000 | =[@Ventas]-[@Costo] | =[@Ganancia]/[@Ventas] |
| Febrero | $15,200 | $9,100 | =[@Ventas]-[@Costo] | =[@Ganancia]/[@Ventas] |
| Total | =SUM(ARRIBA) | =SUM(ARRIBA) | =SUM(ARRIBA) | =[@Ganancia]/[@Ventas] |

[gráfico columnas A1:C3 Ventas y costos]

- Toda cuenta va con fórmula, nunca calculada por ti, y escrita por NOMBRE para no contar filas:
  - `[@Costo]` = la columna Costo en esa misma fila.
  - `ARRIBA` = las celdas de encima hasta el título o total anterior: `=SUM(ARRIBA)`.
  - `{Total gastos}` = la fila que se llama así, en la misma columna (también si está en otra hoja): `={Total ingresos}-{Total gastos}`. Con otra columna: `{Total gastos;Costo}`.
- Funciones en inglés y comas: `=IF([@Costo]>10,"Sí","No")`, `=SUMIF(A2:A9,"Ana",B2:B9)`.
- Otra hoja: `=Ventas!B2`, o `='Mi hoja'!B2` si lleva espacios.
- Datos que cambian (tasas, precios, metas): en su propia celda o en una hoja «Datos», y las fórmulas la usan con `$`: `=B2*Datos!$B$1`.
- Números con su formato: `$1,200`, `15%`, `2026-12-31`. Códigos y teléfonos se guardan como texto.
- Gráficos: `[gráfico columnas|barras|lineas|pastel RANGO Título]`. La primera columna son los nombres; no metas la fila de totales ni columnas de otra escala.
- Un tema por hoja. Los textos sueltos bajo la tabla quedan como notas.
- Más hojas a un libro que existe: append=true.

El resultado trae los valores que calculó Excel («resultados»): úsalos al contestar. Si trae «errores», corrígelos con office_edit antes de decir que terminaste.

## Cambiar uno que existe: office_edit
action=modificar con task concreto: hoja, columna o celda y qué hacer («en Ventas añade una columna Margen = Ganancia / Ventas en porcentaje», «ordena por fecha», «pon un gráfico de barras»). Conserva fórmulas y formatos. traducir y corregir cambian solo los textos.
Para contestar preguntas sobre los datos usa read_file.

## Modelos útiles
- Presupuesto de casa: Ingresos y Gastos en dos bloques con su total, y al final `={Total ingresos}-{Total gastos}`.
- Control de gastos: Concepto, Previsto, Real, Diferencia (=[@Real]-[@Previsto]) y total.
- Inventario: Código, Producto, Cantidad, Mínimo, Precio, Valor (=[@Cantidad]*[@Precio]), Estado (=IF([@Cantidad]<[@Mínimo],"Pedir","Bien")).
- Factura: Descripción, Cantidad, Precio, Importe; debajo Subtotal, Impuesto (tasa en su celda) y Total.
- Préstamo: datos arriba en su hoja y cuota con `=PMT(tasa/12,meses,-capital)`.
