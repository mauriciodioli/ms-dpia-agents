// Demostración de la oficina: tareas de ejemplo con el mismo formato que /api/agents/v1/office.
// No consulta ni envía nada a Agents, y solo se usa cuando la persona la abre.
window.createOfficeDemo = () => {
  'use strict';
  // Cada parada: [sala, segundos que dura, texto, motivo si falló]
  const start = first => [['recepcion', 3, first], ['planner', 5, 'Plan listo'], ['dispatcher', 4, 'Tarea autorizada'], ['cola', 4, 'Espera un worker libre']];
  const end = [['manager', 5, 'Resultado aceptado'], ['revision', 7, 'Se revisa el resultado'], ['entregas', 0, 'Tarea entregada']];
  const MODELS = [
    ['Buscar proveedores de harina', [...start('Pedido recibido'), ['busca', 10, 'Paso 1 de 2'], ['manager', 4, 'Paso aceptado, sigue el próximo'], ['cola', 4, 'Espera un worker libre'], ['busca', 9, 'Paso 2 de 2'], ...end]],
    ['Crear imagen del menú', [...start('Pedido recibido'), ['imagen', 14, 'Paso 1 de 1'], ...end]],
    ['Resumen semanal de precios', [...start('Llegó la hora programada'), ['busca', 7, 'Paso 1 de 1', 'HANDLER_FAILED'], ['cola', 5, 'Reintento en la cola'], ['busca', 9, 'Paso 1 de 1'], ...end]],
    ['Video de presentación', [...start('Pedido recibido'), ['video', 22, 'Paso 1 de 1'], ...end]],
    ['Publicar el catálogo', [...start('Pedido recibido'), ['publica', 11, 'Paso 1 de 1'], ...end]],
    ['Comparar costos de envases', [...start('Pedido recibido'), ['busca', 9, 'Paso 1 de 1'], ['manager', 5, 'No se pudo continuar', 'RESULT_OBJECTIVE_NOT_SATISFIED'], ['incidencias', 0, 'Tarea fallida', 'RESULT_OBJECTIVE_NOT_SATISFIED']]],
  ];
  const EVERY = 11, KEEP = 90;
  // Arranca con trabajo en marcha.
  const began = Date.now() - 55000;

  function build(n, now) {
    const [label, plan] = MODELS[n % MODELS.length], stops = [];
    let at = began + n * EVERY * 1000;
    for (const [room, seconds, text, reason] of plan) {
      if (at > now) break;
      stops.push({ room, at: new Date(at).toISOString(), text, reason: reason || null, result: reason ? 'error' : 'done' });
      at += seconds * 1000;
    }
    const last = stops[stops.length - 1], final = stops.length === plan.length;
    if (!final) Object.assign(last, { reason: null, result: last.room === 'cola' ? 'waiting' : 'active' });
    return { id: String(n + 1).padStart(4, '0') + '-demo', agent_id: null, label, stops,
      state: !final ? 'RUNNING' : last.room === 'entregas' ? 'DELIVERED' : 'FAILED', ended: final ? Date.parse(last.at) : null };
  }

  return { snapshot() {
    const now = Date.now(), count = Math.floor((now - began) / (EVERY * 1000)) + 1;
    const all = Array.from({ length: count }, (_, n) => build(n, now)), open = all.filter(job => !job.ended);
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
