// Demostración de la oficina. Los recorridos los grabó el motor real de Agents con proveedores simulados
// (tests/office_recorder.py -> demo-recorridos.json): acá solo se les pone horario y nombre.
// No consulta ni envía nada a Agents, y solo se usa cuando la persona la abre.
window.createOfficeDemo = recorded => {
  'use strict';
  // Segundos que se queda en cada sala. La duración es inventada; el orden, las herramientas y los motivos, no.
  const SECONDS = { recepcion: 2, dispatcher: 3, manager: 4, planner: 5, cola: 3, taskbox: 2, busca: 8, imagen: 9, video: 12, publica: 9, revision: 6, entregas: 0, incidencias: 0 };
  const EXAMPLES = [
    ['Buscar proveedores de harina', 'busqueda', 'bien'], ['Crear imágenes del menú', 'imagen', 'bien'], ['Precios de envases', 'scraping', 'reintento'],
    ['Video de presentación', 'video', 'bien'], ['Publicar el negocio', 'publicacion', 'bien'], ['Comparar harinas', 'scraping', 'rechazo'],
    ['Proveedores de cajas', 'busqueda', 'aceptada'], ['Precios de levadura', 'scraping', 'correccion'],
  ];
  const EVERY = 16, KEEP = 90, FINAL = ['DELIVERED', 'FAILED'], HELD = ['REVIEWING', 'CORRECTION_REQUIRED'];
  const find = (operation, outcome) => recorded.recorridos.find(x => x.operacion === operation && x.resultado === outcome);
  // Arranca con trabajo en marcha.
  const began = Date.now() - 70000, mine = [];
  // En pausa el tiempo de la demo no corre.
  let stopped = 0, skipped = 0;
  const time = () => (stopped || Date.now()) - skipped;

  function build([label, operation, outcome], id, start, now) {
    const route = find(operation, outcome), stops = [];
    let at = start;
    for (const { sala, texto, resultado, motivo, herramienta } of route.recorrido) {
      if (at > now) break;
      stops.push({ room: sala, at: new Date(at).toISOString(), text: texto, reason: motivo, result: resultado, tool: herramienta });
      at += SECONDS[sala] * 1000;
    }
    const complete = stops.length === route.recorrido.length, last = stops[stops.length - 1];
    if (!complete) Object.assign(last, { reason: null, result: ['cola', 'revision'].includes(last.room) ? 'waiting' : 'active' });
    return { id, agent_id: null, schedule_id: null, skill: route.skill, label, stops, hold: complete ? route.espera : null,
      state: complete ? route.estado : last.room === 'cola' ? 'QUEUED' : last.room === 'revision' ? 'REVIEWING' : 'RUNNING', ended: complete ? Date.parse(last.at) : null };
  }

  return {
    tools: recorded.herramientas,
    has: (operation, outcome) => !!find(operation, outcome),
    launch({ operation, label, outcome }) {
      const id = 'd' + String(mine.length + 1).padStart(3, '0') + '-demo';
      mine.push([[label, operation, outcome || 'bien'], id, time()]);
      return id;
    },
    pause(on) {
      if (on) stopped = stopped || Date.now(); else if (stopped) { skipped += Date.now() - stopped; stopped = 0; }
    },
    snapshot() {
      const now = time(), count = Math.floor((now - began) / (EVERY * 1000)) + 1;
      const all = [...Array.from({ length: count }, (_, n) => build(EXAMPLES[n % EXAMPLES.length], String(n + 1).padStart(4, '0') + '-demo', began + n * EVERY * 1000, now)),
        ...mine.map(([model, id, at]) => build(model, id, at, now))];
      const jobs = all.filter(job => !job.ended || now - job.ended < KEEP * 1000), open = jobs.filter(job => !FINAL.includes(job.state));
      const waiting = open.filter(job => job.state === 'QUEUED').length, reviewing = open.filter(job => HELD.includes(job.state)).length, total = state => all.filter(job => job.state === state).length;
      return {
        jobs, totals: { active: open.length - waiting - reviewing, waiting, reviewing, delivered: total('DELIVERED'), failed: total('FAILED'), cancelled: 0 },
        truncated: false, workers: { busca: true, imagen: true, video: true, publica: true },
        upcoming: [{ label: 'Resumen semanal de precios', at: new Date(began + 7 * 86400000).toISOString() }],
      };
    },
  };
};
