# Oficina de Agents (`/oficina`)

Muestra en vivo por qué salas pasa cada tarea del usuario. Usa el dibujo de la oficina de DPIA B2B (3D, 2D y Pasillo).

## De dónde sale cada movimiento

| Sala | Registro del motor |
|---|---|
| Recepción | evento `CREATED` y programaciones activas |
| Planner | evento `CREATED`: aparece como “plan listo” |
| Dispatcher | eventos `SCHEDULED` y `QUEUED` |
| Cola | `QUEUED`, `MANAGER_CONTINUE`, `TASK_RETRY_SCHEDULED`, `TASK_RECOVERED`, `TASK_INTEGRATION_DEFERRED` |
| Búsqueda, Imagen, Video, Publicación | intentos de `ae_attempts`, según la capacidad de la herramienta |
| Manager | intento completado, `MANAGER_CONTINUE` y `REVIEWING` |
| Revisión | `REVIEWING`, `APPROVED`, `CORRECTION_REQUIRED` |
| Entregas | `READY_FOR_DELIVERY`, `DELIVERED` |
| Incidencias | `FAILED`, `CANCELLED`, `TASK_UNCERTAIN` |

Las fechas se guardan en segundos, unas truncadas y otras redondeadas. Por eso el orden sale de la secuencia de eventos y no de la hora.

## Consulta

`GET /api/agents/v1/office?version=<última>` solo acepta sesión de usuario, y devuelve las tareas de ese usuario: hasta 40 abiertas y 30 terminadas en las últimas 24 horas. Los totales las cuentan todas.

- Solo lee, mediante `get_db_session()`. No cambia tablas ni el motor.
- La página consulta cada 5 segundos, y no lo hace si la pestaña está oculta. Los datos se comparten 4 segundos por usuario.
- Si nada cambió desde `version`, responde `unchanged: true` sin repetir los datos.
- Estas consultas no se guardan en la tabla de actividad.

## Movimiento

- Una tarea que se ve por primera vez aparece en su última sala registrada, sin repetir su recorrido. Lo anterior queda en la computadora de la sala, con su horario.
- Los pasos que llegan después se animan en orden, uno por uno.

El recorrido se reconstruye con eventos e intentos, así que algunas paradas son inferidas: “Planner” sale del mismo evento que “Recepción”, “Cola” del evento que habilita cada paso, y “Manager” del momento en que un intento se completa. Ninguna se agrega sin un registro que la respalde.

## Demo

El botón **Ver demo** muestra tareas de ejemplo, con el cartel “Demostración” siempre visible. La página abre siempre en vivo. La demo se genera en el navegador (`demo.js`), no consulta a Agents y se vacía al salir, sin mezclarse con las tareas reales.

## Límites

- El Planner trabaja antes de que la tarea exista en la base: no se ve mientras planifica, y si falla ahí no queda ninguna tarea para mostrar.
- El worker comercial y la bandeja de entrada (`agent-inbox`) no tienen sala porque el despliegue no los levanta.

## Pruebas

`PYTHONPATH=src python -m pytest tests/test_office.py tests/test_office_browser.py`. La segunda usa Playwright y Chromium; si no están instalados, se omite. Para MySQL, `OFFICE_TEST_DATABASE_URL` debe apuntar a una base descartable cuyo nombre empiece con `test_`: la prueba la borra y la vuelve a crear.
