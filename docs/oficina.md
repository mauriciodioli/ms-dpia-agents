# Oficina de Agents (`/oficina`)

Muestra en vivo por qué salas pasa cada tarea del usuario. Usa el dibujo de la oficina de DPIA B2B (3D, 2D y Pasillo).

## De dónde sale cada movimiento

| Sala | Registro del motor |
|---|---|
| Recepción | evento `CREATED` y programaciones activas |
| Dispatcher | `CREATED` (recibe, valida y guarda), `SCHEDULED`, `QUEUED`, `REVIEWING` (guarda el resultado), `DELIVERED` (entrega directa o confirma la entrega), `READY_FOR_DELIVERY` (autoriza), `FAILED` cuando lo registra él y cancelaciones |
| Manager | `CREATED` (`prepare`), intento completado, `MANAGER_CONTINUE` y `REVIEWING` (`advance`). “Evalúa con IA” si hay `manager_pending` |
| Planner | consumo en `ae_usage` registrado al crear la tarea: solo aparece si se lo llamó y su consumo quedó guardado |
| Cola | `QUEUED`, `MANAGER_CONTINUE`, `TASK_RETRY_SCHEDULED`, `TASK_RECOVERED`, `TASK_INTEGRATION_DEFERRED` |
| TaskBox | inicio y fin de cada intento de `ae_attempts` |
| Workers: Investigación, Imagen, Video, Publicación | intentos de `ae_attempts`, según la capacidad de la herramienta. Cada paso dice qué herramienta usó |
| Revisión | `REVIEWING`, `APPROVED`, `CORRECTION_REQUIRED`, rechazos del Reviewer y la aceptación de una persona (`result_reviews`) |
| Entregas | `READY_FOR_DELIVERY`, `DELIVERED` |
| Incidencias | `FAILED`, `CANCELLED`, `TASK_UNCERTAIN` |

Las fechas se guardan en segundos, unas truncadas y otras redondeadas. Por eso el orden sale de la secuencia de eventos y no de la hora.

## Después de la revisión

| Qué pasa | Quién decide | Recorrido |
|---|---|---|
| Entrega directa (`INFORMATIONAL_UNVERIFIED`) | Dispatcher, si nadie tiene que revisar | Revisión → Dispatcher → Entregas |
| Una persona acepta el resultado | la persona; el estado no cambia y el Dispatcher entrega en su próxima vuelta | Revisión → Dispatcher → Entregas |
| Una persona rechaza el resultado | la persona; sigue en `REVIEWING` y no se entrega | queda en Revisión |
| Aprobación con evidencia `VERIFIED` | Reviewer, y después el Dispatcher | Revisión → Dispatcher → Entregas → Dispatcher → Entregas |
| Corrección (`CORRECTION_REQUIRED`) | Reviewer; no vuelve sola a la cola | queda en Revisión |
| Rechazo del Reviewer | Reviewer | Revisión → Incidencias |
| Parte de un negocio que el Manager aceptó | Dispatcher, a DPIA B2B que la pidió | Revisión → Dispatcher → Entregas |

`REVIEWING` no significa que alguien esté trabajando: el resultado ya está guardado. `hold` dice qué espera cada tarea (`title`, `text`) y quién tiene que actuar (`who`: `person`, `dispatcher`, `b2b` o `nobody`). `explain_hold` se lo pregunta a las reglas del motor (`eligible_result`, `inspect`), solo en lectura. “En revisión” se cuenta aparte de “En curso”.

Dos límites del motor que la oficina muestra pero no cambia: ningún componente marca hoy la evidencia como `VERIFIED`, y una entrega autorizada solo se completa sola en las tareas configuradas.

## Consulta

`GET /api/agents/v1/office?version=<última>` solo acepta sesión de usuario, y devuelve las tareas de ese usuario: hasta 40 abiertas y 30 terminadas en las últimas 24 horas. Los totales las cuentan todas.

- Solo lee, mediante `get_db_session()`.
- La página consulta cada 5 segundos, y no lo hace si la pestaña está oculta. Los datos se comparten 4 segundos por usuario.
- Si nada cambió desde `version`, responde `unchanged: true` sin repetir los datos.
- Estas consultas no se guardan en la tabla de actividad.

## Movimiento

El muñeco no muestra el instante exacto: repite lo registrado a velocidad humana hasta alcanzar a la tarea real.

- Una tarea que entra con la página abierta sale siempre de Recepción, venga de donde venga, y se avisa con un botón para seguirla. Si entran varias, salen de a una (hasta 5 a la vez).
- Las que ya estaban al abrir la página aparecen en su última sala registrada, sin animar lo anterior. Lo anterior queda en la computadora de la sala, con su horario.
- En cada sala se queda según lo que tardó de verdad: entre 2 y 8 segundos a velocidad 1x (2 s más 0,4 por cada segundo real). La velocidad (0,5x a 5x) cambia solo el dibujo. Las horas se guardan en segundos, así que todo lo que tardó menos se ve igual.
- Si la tarea real espera o falla, el muñeco la alcanza y se queda con ella. Cuando se reanuda, sigue desde ahí. La barra dice cuántos pasos le faltan.
- Al empezar a seguir una tarea se reproduce todo lo registrado desde Recepción, con las visitas repetidas. **Desde Recepción** lo repite, también en tareas terminadas (en la computadora de la sala). Tocar un muñeco no lo reinicia: lo detiene donde está.
- Con movimiento reducido no camina: pasa de sala en sala en el mismo orden.

### Seguir una tarea

La tarea que se inicia desde la página se sigue sola: muñeco dorado y más grande, con el camino que le falta, la sala marcada cuando está adentro y una barra que dice dónde está. Las demás se atenúan. También se puede seguir otra tocando su muñeco o su fila en la lista, y dejar de seguirla desde la barra.

### Pausar y examinar

Tocar un muñeco lo sigue y detiene la oficina; tocarlo otra vez la deja continuar. En pausa, la barra permite ir al paso anterior o al siguiente, con el número de paso y la hora registrada. En vivo la pausa es solo del dibujo: Agents sigue trabajando y al continuar se recorren los pasos que faltan. En la demo se detiene también el tiempo.

### Copiar un recorrido

La barra de seguimiento y la computadora de cada sala copian el recorrido en JSON (`dpia-oficina-v1`): identificadores, estado, horas exactas (UTC), códigos de error, skill, workers conectados y si es demo o en vivo. Incluye el nombre de la tarea, que puede ser el objetivo que escribió el usuario. No incluye resultados ni credenciales.

El recorrido se reconstruye con eventos e intentos, así que algunas paradas son inferidas: todo lo anterior a la cola sale de `CREATED`, porque el motor lo hace en una sola transacción. Ninguna se agrega sin un registro que la respalde.

## Iniciar una tarea

“Nueva tarea” pide la operación, los datos y una confirmación. La operación se elige en Recepción: una vez que el Dispatcher guardó la tarea, sus pasos no cambian.

| Operación | Cómo se crea |
|---|---|
| Scraping de productos | `POST /agents/<id>/requests` con el paso `dpia.amazon.search`, sin Planner |
| Búsqueda y análisis | `POST /agents/<id>/requests` con el objetivo y, si se elige, una skill |
| Video | `POST /office/videos/<tarea>/run`, que usa `schedule_now` con las mismas reglas que DPIA B2B |
| Imagen y Publicación | solo en la demo: hoy el motor las admite dentro del armado de un negocio |

Reintentar un pedido que falló usa la misma clave y no lo duplica. `GET /office/operations` informa agentes y videos disponibles, sin llamar a proveedores.

Las skills del usuario y las de Agents se ven en la computadora del Planner.

## Alternativas de cada worker

La computadora y la pizarra de una sala de workers muestran todo lo que ese worker puede hacer, qué se está usando y si la conexión está activa. “Sin comprobar” significa que no se puede saber sin llamar al proveedor. “Investigación” es un solo worker (`agents-worker-scraper`) con varias herramientas: scraping, análisis y conexiones MCP. Hace un paso por vez.

Los nombres están en `TOOLS` y `MCP_TOOLS` de `office.py`. Una prueba falla si aparece una herramienta nueva sin nombre.

## Demo

El botón **Ver demo** muestra tareas de ejemplo, con el cartel “Demostración” siempre visible. La página abre siempre en vivo, la demo no consulta a Agents y no se mezcla con las tareas reales.

Los recorridos no están escritos a mano: `tests/office_recorder.py` corre cada operación por el Dispatcher, el Manager y el TaskBox de este repositorio, toma las decisiones de una persona por los endpoints reales (`/assessment` y `/review`) y guarda el resultado en `demo-recorridos.json`. Si el motor cambia, `tests/test_office_demo.py` falla hasta que se vuelva a grabar:

    PYTHONPATH=src python tests/office_recorder.py --write

Sirve para comprobar el recorrido y las decisiones del motor. **No comprueba** la respuesta de los proveedores, el plan que arma la IA, su evaluación, las credenciales, Redis ni el outbox: eso está simulado. La duración de cada paso también es inventada.

## Cámara

En escritorio se ve toda la oficina hasta que se sigue una tarea. Desde ahí la cámara acompaña al muñeco y centra cada sala al llegar, en 2D y 3D. **Ver toda la oficina** sigue la tarea con la cámara quieta, y **Acercar** la vuelve a acompañar. Dejar de seguir vuelve al plano general. En el celular, si la tarea que se sigue sola termina o queda esperando, la cámara pasa a otra en marcha.

### En el celular

En un teléfono de 390 px, ajustar las 13 salas a la pantalla dejaba unos 130 px por sala. La cámara ahora encuadra una sala y acompaña al muñeco entre paradas. Se activa hasta 600 px de ancho y también en pantallas táctiles de hasta 980 × 540 px en horizontal. 

- Deslizá sobre la escena para recorrer salas en orden de lectura o tocá una en el plano. El borde dorado indica la vista, el punto indica la tarea y el trazo une las salas visitadas en orden. **Volver a seguir** devuelve la cámara al recorrido.
- **Inspeccionar** pausa el recorrido seguido y abre la computadora de la sala. El detalle muestra el texto, el estado del paso y el motivo cuando existe. Los resultados completos se consultan en Ejecuciones. Cerrá la computadora y tocá **Continuar** para reanudar.
- En vivo, la consulta versionada sigue funcionando durante la pausa. El navegador conserva las respuestas con cambios en memoria y las aplica en orden cuando termina de representar la anterior. Cada respuesta reemplaza el recorrido completo por identificador. No se concatenan historiales. Cambiar de modo o cerrar sesión descarta la cola. En demo se usa el reloj de `demo.js`.

`camara.js` recibe la geometría, la proyección, la interpolación del camino y las acciones de la página. Ajusta `state.view` para el Canvas 2D y la cámara ortográfica existente de `escena.js`. El panel queda fuera del área de dibujo y se oculta en Pasillo. La cámara no conoce endpoints ni depende de B2B.

### Evidencias en Edge con Playwright

| Vista | Vertical | Horizontal |
|---|---|---|
| Antes | [390 × 844](office-mobile/before-390.jpg) | [844 × 390](office-mobile/before-844.jpg) |
| Demo | [360 × 800](office-mobile/demo-360.jpg) | [800 × 360](office-mobile/landscape-360.jpg) |
| Demo | [390 × 844](office-mobile/demo-390.jpg) | [844 × 390](office-mobile/landscape-390.jpg) |
| Demo | [430 × 932](office-mobile/demo-430.jpg) | [932 × 430](office-mobile/landscape-430.jpg) |

Se comprobó la selección de Imagen, el gesto hasta Video, el regreso al seguimiento, la inspección y la reanudación. [Selección manual](office-mobile/manual-390.jpg) · [Escritorio 1024 × 768](office-mobile/desktop-1024.jpg) · [Escritorio 1440 × 900](office-mobile/desktop-1440.jpg).

En la página Flask con sesión de prueba y SQLite temporal, el motor asignó la tarea mientras la vista seguía en Cola. La respuesta del endpoint incluyó TaskBox y el worker. El navegador recorrió las siete paradas al continuar. El worker de prueba usa la capacidad local de prueba, por eso aparecen indicadores de desconexión de las capacidades comerciales. [Pausa](office-mobile/engine-paused.jpg) · [Inspección](office-mobile/engine-inspect.jpg) · [Movimiento](office-mobile/engine-walk.jpg) · [Llegada](office-mobile/engine-resumed.jpg).

Las capturas corresponden al entorno local con ventanas emuladas. No se usaron cuentas de producción ni dispositivos físicos. La prueba `test_mobile_pause_preserves_versions_and_manual_focus` verifica en 2D que las actualizaciones repetidas no dupliquen visitas.

## Límites

- El Dispatcher, el Manager y el Planner preparan el pedido antes de que la tarea exista en la base. Ese tramo no se ve en vivo, y si falla ahí no queda ninguna tarea para mostrar.
- Una tarea sin programación aprobada en Revisión queda en `READY_FOR_DELIVERY`: no hay código que la pase a `DELIVERED`.
- El worker comercial y la bandeja de entrada (`agent-inbox`) no tienen sala porque el despliegue no los levanta.

## Pruebas

`PYTHONPATH=src python -m pytest tests/test_office.py tests/test_office_demo.py tests/test_office_browser.py`. La última usa Playwright y Chromium; si no están instalados, se omite. Para MySQL, `OFFICE_TEST_DATABASE_URL` debe apuntar a una base descartable cuyo nombre empiece con `test_`: la prueba la borra y la vuelve a crear.
