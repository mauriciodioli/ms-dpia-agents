// Ventana para iniciar una tarea desde Recepción: elegir la operación, completar los datos y confirmar.
// En vivo crea una tarea real con los mismos pedidos que usa «Mis tareas». En la demo no envía nada.
window.createNewTask = ({ demo, call, skills, launchDemo, sending, sent }) => {
  const $ = id => document.getElementById(id), dialog = $('newTask'), body = $('newTaskBody'), next = $('newTaskNext'), back = $('newTaskBack');
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const INSIDE = 'Por ahora solo se crea al armar un negocio. Podés verlo en la demo.';
  const OPERATIONS = [
    ['scraping', 'Scraping de productos', 'Busca productos y precios. Va directo al worker, sin Planner.'],
    ['busqueda', 'Búsqueda y análisis', 'Escribís el objetivo y el Planner elige los pasos. Puede usar skills.'],
    ['video', 'Video', 'Ejecuta un video que ya configuraste en Mis tareas.'],
    ['imagen', 'Imagen', 'Genera una imagen para el negocio.'],
    ['publicacion', 'Publicación', 'Prepara y publica en B2B.'],
  ];
  const ERRORS = {
    agent_disabled: 'El agente está deshabilitado.', agent_paused: 'El agente está en pausa.', provider_access_revoked: 'El agente no tiene acceso a ese proveedor. Podés habilitarlo en Integraciones.',
    provider_not_authorized: 'El agente no tiene acceso a ese proveedor. Podés habilitarlo en Integraciones.', planner_no_available_tools: 'No hay conexiones disponibles para esta tarea.',
    planner_invalid_response: 'El Planner no pudo armar un plan válido. Probá con un objetivo más concreto.', VIDEO_EXECUTION_ALREADY_PENDING: 'Ese video ya se está ejecutando o está por empezar.',
    insufficient_quota: 'Se agotó el saldo o la cuota del proveedor.', task_not_found: 'La tarea ya no existe o está deshabilitada.', authentication_required: 'Tu sesión terminó. Volvé a iniciar sesión.',
    engine_storage_unavailable: 'El almacenamiento no está disponible. Probá en unos momentos.', skills_disabled: 'Las skills están deshabilitadas.',
  };
  // Pregunta y ejemplo de cada operación.
  const ASK = {
    scraping: ['¿Qué producto buscás?', 'Harina 000 de 25 kg'], busqueda: ['¿Qué querés averiguar?', 'Compará proveedores de harina en Guadalajara'],
    video: ['¿De qué trata el video?', 'Presentación del local, 30 segundos'], imagen: ['¿Qué debe mostrar la imagen?', 'Empanadas recién horneadas sobre una mesa'],
    publicacion: ['¿Qué querés publicar?', 'El menú de empanadas con sus precios'],
  };
  const nameOf = operation => OPERATIONS.find(o => o[0] === operation)[1];
  // En la demo se elige qué tiene que pasar. El recorrido de cada caso lo grabó el motor real.
  const OUTCOMES = [['bien', 'Sale bien'], ['reintento', 'Falla una vez'], ['falla', 'Falla siempre'], ['rechazo', 'Queda esperando tu revisión'],
    ['aceptada', 'Revisás y aceptás el resultado'], ['rechazada', 'Revisás y rechazás el resultado'], ['correccion', 'Pedís una corrección']];
  let step, choice, options, library, busy = false, attempt = null;

  const field = (label, input) => { const l = el('label', 'new-field', label); l.append(input); return l; };
  const select = items => { const s = el('select'); items.forEach(([value, text]) => s.append(new Option(text, value))); return s; };
  const agentsFor = operation => options.agents.filter(a => operation === 'scraping' ? a.scraping : a.planning);
  // Motivo por el que una operación no se puede iniciar ahora, o vacío.
  function blocked(operation) {
    if (demo()) return '';
    if (operation === 'imagen' || operation === 'publicacion') return INSIDE;
    if (!options.agents.length) return 'Necesitás un agente habilitado y sin pausa.';
    if (operation === 'video') return options.videos.length ? '' : 'No tenés videos configurados y habilitados.';
    return agentsFor(operation).length ? '' : 'Ningún agente tiene acceso a esa conexión.';
  }
  function show(name) {
    step = name; $('newTaskError').textContent = '';
    back.textContent = name === 'choose' ? 'Cancelar' : 'Volver';
    next.textContent = name === 'confirm' ? (demo() ? 'Iniciar en la demo' : 'Confirmar y ejecutar') : 'Continuar';
    $('newTaskTitle').textContent = 'Nueva tarea' + (name === 'choose' ? '' : ' · ' + nameOf(choice.operation));
    $('newTaskHelp').hidden = !(demo() && name === 'details');
    $('newTaskHelp').textContent = 'Es una demostración: escribí lo que quieras. No se envía ni se publica nada.';
    ({ choose, details, confirm })[name]();
  }
  function choose() {
    const cards = OPERATIONS.map(([key, title, text]) => {
      const reason = blocked(key), card = el('label', 'new-op'), radio = el('input');
      Object.assign(radio, { type: 'radio', name: 'operation', value: key, disabled: !!reason, checked: choice.operation === key && !reason });
      card.append(radio, el('b', null, title), el('small', null, reason || text)); return card;
    });
    body.replaceChildren(...cards);
    next.disabled = !body.querySelector('input:enabled');
    (body.querySelector('input:checked') || body.querySelector('input:enabled'))?.focus();
  }
  function details() {
    const inputs = choice.inputs = {}, op = choice.operation, live = !demo();
    if (op === 'video' && live) inputs.video = select(options.videos.map(v => [v.id, v.name]));
    else {
      inputs.text = el(op === 'busqueda' ? 'textarea' : 'input');
      inputs.text.maxLength = op === 'busqueda' ? 4000 : op === 'scraping' ? 500 : 150; inputs.text.value = choice.text || ''; inputs.text.placeholder = 'Ej.: ' + ASK[op][1];
    }
    const nodes = [field(inputs.video ? 'Elegí el video' : ASK[op][0], inputs.video || inputs.text)];
    if (op === 'scraping') { inputs.country = select((options?.countries || ['Argentina']).map(c => [c, c])); if (choice.country) inputs.country.value = choice.country; nodes.push(field('País', inputs.country)); }
    if (op === 'busqueda' && live) {
      inputs.skill = select([['', 'Sin skills'], ['auto', 'Que el Planner elija'], ...library.map(s => [s.slug, s.name])]);
      inputs.skill.value = choice.skill || ''; nodes.push(field('Skill', inputs.skill));
    }
    if (live && op !== 'video') { inputs.agent = select(agentsFor(op).map(a => [a.id, a.name])); if (choice.agent) inputs.agent.value = choice.agent; nodes.push(field('Agente', inputs.agent)); }
    if (!live) {
      inputs.outcome = select(OUTCOMES.filter(([key]) => demo().has(op, key))); inputs.outcome.value = choice.outcome || 'bien';
      nodes.push(field('Qué querés simular', inputs.outcome));
    }
    body.replaceChildren(...nodes); next.disabled = false; nodes[0].firstElementChild.focus();
  }
  function read() {
    const { text, video, country, skill, agent, outcome } = choice.inputs, chosen = input => input?.selectedOptions[0].textContent;
    if (text && !text.value.trim()) { $('newTaskError').textContent = 'Completá este dato para continuar.'; text.focus(); return false; }
    Object.assign(choice, { text: text?.value.trim(), video: video?.value, videoName: chosen(video), country: country?.value, skill: skill?.value, skillName: chosen(skill), agent: agent?.value, agentName: chosen(agent), outcome: outcome?.value, outcomeName: chosen(outcome) });
    return true;
  }
  function confirm() {
    const list = el('dl', 'new-sum'), rows = [['Operación', nameOf(choice.operation)], ['Qué', choice.text || choice.videoName]];
    if (choice.country) rows.push(['País', choice.country]);
    if (choice.skillName) rows.push(['Skill', choice.skillName]);
    if (choice.outcomeName) rows.push(['Qué se simula', choice.outcomeName]);
    if (choice.agentName) rows.push(['Agente', choice.agentName]);
    rows.forEach(([k, v]) => list.append(el('dt', null, k), el('dd', null, v)));
    body.replaceChildren(list, el('p', 'new-warn', demo() ? 'Es una demostración: no se envía nada a Agents.' : 'Se va a crear una tarea real. Puede gastar puntos o saldo de los proveedores.'));
    next.focus();
  }
  function request() {
    if (choice.operation === 'video') return ['/office/videos/' + choice.video + '/run', {}];
    const limits = options.agents.find(a => a.id === choice.agent).limits, path = '/agents/' + choice.agent + '/requests';
    if (choice.operation === 'scraping') return [path, { instructions: 'Buscar productos: ' + choice.text, limits,
      pipeline: [{ tool: 'dpia.amazon.search', parameters: { query: choice.text, country: choice.country } }] }];
    return [path, { objective: choice.text, limits, skill: !!choice.skill, ...(choice.skill && choice.skill !== 'auto' ? { skill_id: choice.skill } : {}) }];
  }
  async function send() {
    if (demo()) { dialog.close(); launchDemo({ operation: choice.operation, label: choice.text, outcome: choice.outcome }); return; }
    const [path, content] = request(), print = path + JSON.stringify(content);
    // Reintentar el mismo pedido usa la misma clave, así Agents no crea la tarea dos veces.
    if (attempt?.print !== print) attempt = { print, key: crypto.randomUUID() };
    busy = next.disabled = back.disabled = true; next.textContent = 'Preparando…'; sending(true);
    try {
      const video = choice.operation === 'video';
      const result = await call(path, { method: 'POST', headers: video ? {} : { 'Idempotency-Key': attempt.key },
        body: JSON.stringify(video ? { request_id: attempt.key } : content) });
      attempt = null; dialog.close(); sent(result.job?.id || result.schedule_id);
    } catch (error) {
      $('newTaskError').textContent = ERRORS[error.message] || (error.status ? 'Agents no aceptó la tarea. Código: ' + error.message : 'Se cortó la conexión. Podés confirmar otra vez: no se va a duplicar.');
      next.textContent = 'Confirmar y ejecutar';
    } finally { busy = next.disabled = back.disabled = false; sending(false); }
  }
  $('newTaskForm').onsubmit = event => {
    event.preventDefault();
    if (busy) return;
    if (step === 'choose') {
      const picked = body.querySelector('input:checked');
      if (!picked) { $('newTaskError').textContent = 'Elegí una operación.'; return; }
      if (picked.value !== choice.operation) choice = { operation: picked.value };
      show('details');
    } else if (step === 'details') { if (read()) show('confirm'); } else send();
  };
  back.onclick = () => step === 'choose' ? dialog.close() : show(step === 'confirm' ? 'details' : 'choose');
  dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });

  return { async open(operation) {
    if (dialog.open) return;
    choice = operation ? { operation } : {}; step = 'choose'; back.textContent = 'Cancelar'; next.textContent = 'Continuar'; next.disabled = true;
    $('newTaskTitle').textContent = 'Nueva tarea'; $('newTaskHelp').hidden = true;
    $('newTaskError').textContent = ''; body.replaceChildren(el('p', null, 'Leyendo tus conexiones…'));
    dialog.showModal();
    try {
      [options, library] = await Promise.all([demo() ? null : call('/office/operations'), skills()]);
      if (dialog.open) show('choose');
    } catch (error) { body.replaceChildren(); $('newTaskError').textContent = ERRORS[error.message] || 'No se pudieron leer tus conexiones. Probá de nuevo.'; }
  } };
};
