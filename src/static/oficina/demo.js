// Demostración de la oficina: tareas de ejemplo con el mismo formato que /api/agents/v1/office.
// No consulta ni envía nada a Agents, y solo se usa cuando la persona la abre.
window.createOfficeDemo = () => {
  'use strict';
  // Cada parada: [sala, segundos que dura, texto, motivo si falló]
  const start = (first, plan) => [['recepcion', 2, first], ['dispatcher', 3, 'Recibió y validó el pedido'], ['manager', 3, 'Preparó la ejecución'],
    ...(plan ? [['planner', 5, plan], ['manager', 2, 'Recibió el plan']] : []), ['dispatcher', 3, 'Autorizó y encoló la tarea']];
  const work = (room, seconds, n, of) => [['cola', 3, 'Espera un worker libre'], ['taskbox', 2, `Autoriza y asigna el paso ${n} de ${of}`],
    [room, seconds, `Paso ${n} de ${of}`], ['taskbox', 2, `Recibe el resultado del paso ${n} de ${of}`]];
  const next = ['manager', 4, 'Paso aceptado, sigue el próximo'];
  const end = [['manager', 5, 'Resultado aceptado'], ['dispatcher', 2, 'Guardó el resultado final'], ['revision', 6, 'Se revisa el resultado'], ['entregas', 0, 'Tarea entregada']];
  const PLAN = 'Armó un plan de 1 paso', SKILL = 'commercial-search';
  // Los mismos recorridos se usan para las tareas de ejemplo y para las que se inician desde el menú.
  const FLOWS = {
    scraping: () => [...start('Pedido recibido'), ...work('busca', 9, 1, 1), ...end],
    busqueda: skill => [...start('Pedido recibido', 'Armó un plan de 2 pasos' + (skill ? ' con la skill ' + skill : '')), ...work('busca', 9, 1, 2), next, ...work('busca', 8, 2, 2), ...end],
    imagen: () => [...start('Pedido recibido', PLAN), ...work('imagen', 13, 1, 1), ...end],
    video: () => [...start('Pedido recibido'), ...work('video', 6, 1, 2), next, ...work('video', 16, 2, 2), ...end],
    publicacion: () => [...start('Pedido recibido'), ...work('publica', 10, 1, 1), ...end],
  };
  const retry = () => { const steps = [...start('Llegó la hora programada', PLAN), ...work('busca', 7, 1, 1)];
    steps.splice(-1, 1); steps[steps.length - 1] = ['busca', 7, 'Paso 1 de 1', 'HANDLER_FAILED'];
    return [...steps, ['cola', 4, 'Reintento en la cola'], ...work('busca', 8, 1, 1).slice(1), ...end]; };
  const rejected = () => [...start('Pedido recibido', PLAN), ...work('busca', 9, 1, 1), ['manager', 5, 'No se pudo continuar', 'RESULT_OBJECTIVE_NOT_SATISFIED'],
    ['incidencias', 0, 'Tarea fallida', 'RESULT_OBJECTIVE_NOT_SATISFIED']];
  const MODELS = [
    ['Buscar proveedores de harina', FLOWS.busqueda(SKILL), SKILL], ['Crear imagen del menú', FLOWS.imagen()], ['Resumen semanal de precios', retry()],
    ['Video de presentación', FLOWS.video()], ['Publicar el catálogo', FLOWS.publicacion()], ['Comparar costos de envases', rejected()],
  ];
  const EVERY = 16, KEEP = 90;
  // Arranca con trabajo en marcha.
  const began = Date.now() - 70000, mine = [];
  // En pausa el tiempo de la demo no corre.
  let stopped = 0, skipped = 0;
  const time = () => (stopped || Date.now()) - skipped;

  function build([label, plan, skill], id, at, now) {
    const stops = [];
    for (const [room, seconds, text, reason] of plan) {
      if (at > now) break;
      stops.push({ room, at: new Date(at).toISOString(), text, reason: reason || null, result: reason ? 'error' : 'done' });
      at += seconds * 1000;
    }
    const last = stops[stops.length - 1], final = stops.length === plan.length;
    if (!final) Object.assign(last, { reason: null, result: last.room === 'cola' ? 'waiting' : 'active' });
    return { id, agent_id: null, schedule_id: null, skill: skill || null, label, stops,
      state: !final ? 'RUNNING' : last.room === 'entregas' ? 'DELIVERED' : 'FAILED', ended: final ? Date.parse(last.at) : null };
  }

  return { launch({ operation, label, skill }) {
    const id = 'd' + String(mine.length + 1).padStart(3, '0') + '-demo';
    mine.push([[label, FLOWS[operation](skill), skill], id, time()]);
    return id;
  }, pause(on) {
    if (on) stopped = stopped || Date.now(); else if (stopped) { skipped += Date.now() - stopped; stopped = 0; }
  }, snapshot() {
    const now = time(), count = Math.floor((now - began) / (EVERY * 1000)) + 1;
    const all = [...Array.from({ length: count }, (_, n) => build(MODELS[n % MODELS.length], String(n + 1).padStart(4, '0') + '-demo', began + n * EVERY * 1000, now)),
      ...mine.map(([model, id, at]) => build(model, id, at, now))], open = all.filter(job => !job.ended);
    const waiting = open.filter(job => job.stops[job.stops.length - 1].room === 'cola').length;
    return {
      jobs: all.filter(job => !job.ended || now - job.ended < KEEP * 1000),
      totals: { active: open.length - waiting, waiting, delivered: all.filter(job => job.state === 'DELIVERED').length,
        failed: all.filter(job => job.state === 'FAILED').length, cancelled: 0 },
      truncated: false, workers: { busca: true, imagen: true, video: true, publica: true },
      upcoming: [{ label: 'Resumen semanal de precios', at: new Date(began + 7 * 86400000).toISOString() }],
    };
  } };
};
