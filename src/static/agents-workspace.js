(() => {
  'use strict';
  const root = document.querySelector('#content'),
    base = '/api/agents/v1';
  let context, abort, version = 0,
    toastTimer, taskDraft = '', draftOwner;
  const titles = {
    '/': 'Inicio',
    '/tasks': 'Mis tareas',
    '/settings': 'Configuración',
    '/agents': 'Mis agentes',
    '/skills': 'Skills',
    '/schedules': 'Programaciones',
    '/executions': 'Ejecuciones',
    '/integrations': 'Integraciones',
    '/administration': 'Administración',
    '/billing': 'Billing & Analytics'
  };
  const states = {
    COMPLETED: 'Completada',
    PENDING: 'Pendiente',
    WAITING_DEPENDENCY: 'Esperando paso anterior',
    LEASED: 'En proceso',
    SUCCEEDED: 'Exitoso',
    TIMED_OUT: 'Tiempo agotado',
    ENABLED: 'Habilitado',
    DISABLED: 'Deshabilitado',
    IDLE: 'Sin actividad',
    WAITING: 'En espera',
    WORKING: 'Trabajando',
    CREATED: 'Creada',
    SCHEDULED: 'Programada',
    QUEUED: 'En cola',
    RUNNING: 'En ejecución',
    REVIEWING: 'En revisión',
    CORRECTION_REQUIRED: 'Requiere corrección',
    APPROVED: 'Aprobada',
    READY_FOR_DELIVERY: 'Lista para entrega',
    DELIVERED: 'Entregada',
    FAILED: 'Fallida',
    CANCELLED: 'Cancelada',
    AVAILABLE: 'Disponible',
    BUSY: 'Ocupado',
    DISCONNECTED: 'Desconectado'
  };
  const names = {
    'openai.analysis': 'Análisis con OpenAI',
    'dpia.amazon.search': 'Búsqueda de productos',
    'dpia.test.echo': 'Prueba interna (sin APIs)'
  };
  const errors = {
    business_relationships_invalid_plan: 'La propuesta de OpenAI no cumple el contrato de la operación 13.',
    business_relationships_invalid_evidence: 'Las lecturas de Business no tienen la forma esperada.',
    business_relationships_pending: 'Faltan datos confirmados para relacionar productos, insumos y proveedores.',
    business_relationships_unverified: 'La escritura no pudo verificarse con una lectura posterior.',
    business_relationships_catalog_unverified: 'El catálogo persistido no coincide con la publicación.',
    insufficient_quota: 'Saldo o cuota del proveedor de IA agotados. Volvé a intentar cuando haya cuota disponible.',
    VIDEO_COST_NOT_VERIFIABLE:'No se pudo verificar el costo del video. Contactá al administrador para revisar la configuración.',
    VIDEO_COST_RATE_NOT_CONFIGURED:'Falta configurar el valor de un punto en USD.',
    VIDEO_PROVIDER_BALANCE_INSUFFICIENT:'No se puede generar el video en este momento. Contactá al administrador.',
    VIDEO_LEDGER_SCHEMA_INCOMPATIBLE:'El esquema de puntos no admite esta operación. Consultá al administrador.',
    VIDEO_OPERATION_DISABLED:'Esta operación de video está deshabilitada.',
    selected_sources_unavailable:'Una conexión elegida para esta tarea ya no está disponible o autorizada. Revisá la selección de conexiones.',
    invalid_execution_sources:'Revisá las conexiones elegidas para esta tarea.',
    JOB_DEADLINE_EXCEEDED: 'La ejecución superó su fecha u hora límite y se detuvo antes de completarse.',
    DISPATCH_DEADLINE_EXCEEDED: 'El trabajo no pudo iniciarse antes de su fecha u hora límite.',
    TASK_ATTEMPT_BUDGET_EXCEEDED: 'Se agotó el límite de intentos permitido para completar la tarea.',
    HANDLER_FAILED: 'Un paso de la tarea falló. No se registró una causa más específica.',
    provider_access_revoked: 'Quitaste el acceso de este agente al proveedor. Podés restablecerlo desde Integraciones.',
    mcp_server_not_found:'El servidor MCP no existe o no tenés acceso.',
    mcp_not_ready:'Probá la conexión y descubrí herramientas antes de activar el MCP.',
    mcp_approval_required:'La herramienta requiere aprobación explícita de un administrador.',
    mcp_role_required:'Esta operación MCP requiere un rol autorizado.',
    mcp_catalog_changed:'Cambió la versión del catálogo MCP. Creá una nueva ejecución.',
    mcp_ssrf_blocked:'La URL MCP resuelve a una dirección privada o reservada.',
    mcp_invalid_url:'Ingresá una URL HTTPS pública válida, sin credenciales ni parámetros.',
    revision_conflict: 'La configuración cambió en otra sesión. Recargá el agente antes de guardar.',
    invalid_contract: 'Revisá los campos y los límites de la configuración.',
    invalid_timezone: 'Ingresá una zona horaria IANA válida.',
    agent_not_found: 'El agente no existe o no tenés acceso.',
    task_not_found: 'La tarea no existe o fue eliminada.',
    task_agent_mismatch: 'Los vínculos de la tarea requieren revisión.',
    task_schedule_conflict:'La tarea tiene varias programaciones vinculadas. Requiere revisión.',
    task_paused:'Activá la tarea antes de habilitar su programación.',
    no_sources_available: 'Ninguna fuente está disponible',
    planner_no_available_tools: 'No hay conexiones disponibles para preparar la tarea.',
    planner_openai_not_configured: 'El servicio de planificación no está disponible. Reintentá más tarde.',
    planner_codex_not_configured: 'El servicio de planificación con Codex no está disponible. Reintentá más tarde.',
    codex_restricted_to_admin_tests: 'Codex está activo como motor global, pero su ejecución está restringida a pruebas administrativas interactivas. Esta solicitud no califica; deshabilitá Codex o enviala como administrador.',
    connections_skipped: 'Se omitieron conexiones no disponibles; continúa con las restantes',
    tool_call_budget_exceeded:'El plan anterior excedió el límite de ejecución. El manager prepara automáticamente los nuevos intentos.',
    agent_budget_exceeded:'Los límites de esta tarea superan los límites del agente.',
    execution_time_in_past:'La próxima ejecución debe estar en el futuro.',
    ambiguous_or_nonexistent_local_time:'La hora elegida es ambigua o inexistente por el cambio de horario. Elegí otra hora.',
    administrator_session_required: 'Se requiere una sesión de administrador.',
    engine_storage_unavailable: 'El almacenamiento no está disponible. Reintentá en unos momentos.',
    result_not_delivered: 'El resultado todavía no está aprobado y entregado.'
  };
  const node = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };

  function btn(text, fn, cls = 'secondary') {
    const b = node('button', text, cls);
    b.type = 'button';
    b.onclick = fn;
    return b;
  }

  function link(text, path, cls = 'primary') {
    const a = node('a', text, cls);
    a.href = path;
    a.dataset.nav = '';
    return a;
  }

  function badge(value) {
    return node('span', states[value] || value, 'badge' + (['ENABLED', 'DELIVERED'].includes(value) ?
      ' active' : ''));
  }

  function pending() {
    return node('span', 'Pendiente', 'badge pending');
  }

  function icon(kind = 'agent', className = '') {
    const wrap = node('span', undefined, className),
      svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.6');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', kind === 'integration' ? 'M8 3v4m8-4v4M6 7h12v4a6 6 0 0 1-12 0V7Zm6 10v4' :
      'M8 3h8l5 9-5 9H8l-5-9 5-9Zm0 0 4 9 4-9M3 12h18M8 21l4-9 4 9');
    svg.append(path);
    wrap.append(svg);
    return wrap;
  }

  function notify(text) {
    const n = document.querySelector('#notice');
    n.textContent = text;
    n.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => n.hidden = true, 6000);
  }
  async function request(path, options = {}) {
    const r = await fetch(path, {
      credentials: 'same-origin',
      cache: 'no-store',
      ...options,
      headers: {
        Accept: 'application/json',
        ...(options.body ? {
          'Content-Type': 'application/json',
          'X-DPIA-Action': 'manage-agents'
        } : {}),
        ...options.headers
      }
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const translate = text => window.DPIAI18N?.translate(text) || text;
      const budgetMessage = Number.isInteger(data.required_tool_calls) && Number.isInteger(data.authorized_tool_calls)
        ? translate('Llamadas necesarias: {required}. Llamadas autorizadas: {authorized}.')
          .replace('{required}', data.required_tool_calls).replace('{authorized}', data.authorized_tool_calls)
        : null;
      const e = new Error(budgetMessage || translate(errors[data.error] || (r.status === 403 ?
        'No tenés permisos para esta acción.' : 'No se pudo completar la solicitud. Reintentá.')));
      e.status = r.status;
      e.data = data;
      throw e;
    }
    return data;
  }
  const api = (path, options = {}) => request(base + path, {
    signal: abort.signal,
    ...options
  });

  function heading(title, subtitle, action) {
    const row = node('div', undefined, 'section-head'),
      copy = node('div');
    copy.append(node('h1', title));
    if (subtitle) copy.append(node('p', subtitle, 'subheading'));
    row.append(copy);
    const actions=node('div',undefined,'actions');
    if (action) actions.append(action);
    const livePages=['/','/tasks','/agents','/skills','/schedules','/executions','/integrations','/administration','/admin/agents','/billing'];
    let refresh;
    if(livePages.includes(location.pathname)){
      refresh=btn('↻ Actualizar',async()=>{
        if(refresh.disabled)return;
        refresh.disabled=true;refresh.textContent='Actualizando…';
        try{await (refresh.reload || render)();}
        catch(e){showError(e);}
        finally{refresh.disabled=false;refresh.textContent='↻ Actualizar';}
      },'secondary');
      refresh.setAttribute('aria-label','Actualizar estado');actions.append(refresh);
    }
    if(actions.childNodes.length)row.append(actions);
    root.append(row);
    return refresh;
  }

  function empty(host, title, description, action) {
    const box = node('div', undefined, 'empty');
    box.append(icon('agent', 'empty-icon'), node('h3', title), node('p', description));
    if (action) box.append(action);
    host.append(box);
  }
  const banner = text => node('p', text, 'banner');

  function table(host, headers, rows) {
    const wrap = node('div', undefined, 'table-wrap'),
      t = node('table'),
      head = node('thead'),
      hr = node('tr');
    headers.forEach(h => {
      const th = node('th', h);
      th.scope = 'col';
      hr.append(th);
    });
    head.append(hr);
    t.append(head);
    const body = node('tbody');
    rows.forEach(row => {
      const tr = node('tr');
      row.forEach(v => {
        const td = node('td');
        td.append(v instanceof Node ? v : document.createTextNode(String(v ?? 'No disponible')));
        tr.append(td);
      });
      body.append(tr);
    });
    t.append(body);
    wrap.append(t);
    host.append(wrap);
  }
  const date = v => v ? new Intl.DateTimeFormat('es', {
    dateStyle: 'medium',
    timeStyle: 'short'
  }).format(new Date(v)) : 'Sin fecha';

  function scheduleText(s){
    const c=s.configuration||{},days=(c.weekdays||[]).map(d=>['','lunes','martes','miércoles','jueves','viernes','sábado','domingo'][d]).join(', ');
    return (c.frequency==='ONCE'?'Una vez · '+c.execution_date:c.frequency==='DAILY'?'Diaria':'Semanal · '+days)+' · '+(c.execution_time||'')+' · '+s.timezone;
  }
  function scheduleDate(value,zone){
    if(!value)return 'Sin fecha';
    return new Intl.DateTimeFormat('es',{dateStyle:'medium',timeStyle:'short',timeZone:zone}).format(new Date(value));
  }
  function taskScheduleCell(task){
    const cell=node('div');
    if(!task.schedules?.length){cell.append(node('p','Sin programación'));return cell;}
    for(const schedule of task.schedules){
      cell.append(node('p',schedule.enabled?'Programación habilitada':'Programación deshabilitada'),node('p',scheduleText(schedule),'help'),
        node('p','Próxima ejecución: '+scheduleDate(schedule.next_run_at,schedule.timezone),'help'),
        node('p','Última ejecución: '+scheduleDate(schedule.last_run_at,schedule.timezone),'help'));
      if(schedule.last_failure){const failure=schedule.last_failure;cell.append(node('p',
        'Último intento fallido: '+scheduleDate(failure.at,schedule.timezone)+' · '+(errors[failure.reason_code]||failure.reason_code||'Motivo no disponible')+' · El trabajo no llegó a crearse en ese intento.','error'));}
    }
    return cell;
  }
  function editTaskSchedule(host,task,agentId,administrative,onSaved){
    if(document.querySelector('.task-schedule-dialog'))return;
    const saved=task.schedules?.[0],timing=saved?.configuration||{};
    if(task.schedules?.length>1){host.append(node('p','Hay más de una programación vinculada. No se puede elegir automáticamente.','error'));return;}
    const dialog=node('dialog',undefined,'task-schedule-dialog'),form=node('form'),grid=node('div',undefined,'form-grid');dialog.setAttribute('aria-label','Editar programación');
    const enabled=field(grid,'Habilitar programación','edit-schedule-enabled','select',saved?.enabled?'Sí':'No',{values:['No','Sí']}),
      frequency=field(grid,'Frecuencia','edit-schedule-frequency','select',timing.frequency||'DAILY',{values:['ONCE','DAILY','WEEKLY']}),
      executionDate=field(grid,'Fecha de ejecución','edit-schedule-date','date',timing.execution_date||''),
      time=field(grid,'Hora de ejecución','edit-schedule-time','time',timing.execution_time||'09:00',{required:true}),
      zone=field(grid,'Zona horaria','edit-schedule-zone','text',saved?.timezone||'Europe/Rome',{required:true});
    const days=node('fieldset',undefined,'schedule-weekdays'),choices=node('div',undefined,'schedule-weekday-options'),checks=[];
    days.append(node('legend','Días de la semana'),choices);
    ['lunes','martes','miércoles','jueves','viernes','sábado','domingo'].forEach((name,index)=>{const label=node('label'),check=document.createElement('input');check.type='checkbox';check.value=index+1;check.checked=(timing.weekdays||[1]).includes(index+1);label.append(check,node('span',name));choices.append(label);checks.push(check);});
    [...frequency.options].forEach((option,i)=>option.textContent=['Una vez','Diaria','Semanal'][i]);
    const visibility=()=>{executionDate.parentElement.hidden=frequency.value!=='ONCE';executionDate.required=frequency.value==='ONCE';days.hidden=frequency.value!=='WEEKLY';};
    frequency.onchange=visibility;visibility();
    const status=node('p');status.setAttribute('role','alert');
    const save=node('button','Guardar programación','primary');save.type='submit';
    const cancel=btn('Cancelar',()=>dialog.close(),'secondary'),actions=node('div',undefined,'form-actions');actions.append(cancel,save);
    form.append(grid,days,node('p','La próxima ejecución se calcula con la hora y zona elegidas. Para una fecha concreta, seleccioná Una vez.','help'),status,actions);
    dialog.append(node('h2','Editar programación'),node('p',task.name,'help'),form);document.body.append(dialog);dialog.showModal();
    dialog.addEventListener('cancel',event=>{if(save.disabled)event.preventDefault();});dialog.addEventListener('close',()=>{dialog.remove();host.querySelector('button')?.focus();});
    form.onsubmit=async event=>{event.preventDefault();if(save.disabled)return;if(frequency.value==='WEEKLY'&&!checks.some(check=>check.checked)){status.textContent='Seleccioná al menos un día.';status.className='error';checks[0].focus();return;}save.disabled=true;cancel.disabled=true;status.textContent='Guardando…';
      const command={enabled:enabled.value==='Sí',expected_revision:saved?.revision||0,timezone:zone.value.trim(),frequency:frequency.value,
        weekdays:frequency.value==='DAILY'?[1,2,3,4,5,6,7]:frequency.value==='WEEKLY'?checks.filter(check=>check.checked).map(check=>Number(check.value)):[],
        execution_time:time.value,delivery_time:time.value,dst_policy:'REJECT_AMBIGUOUS_OR_NONEXISTENT'};
      if(frequency.value==='ONCE')command.execution_date=executionDate.value;
      try{const data=await api((administrative?'/admin':'')+'/agents/'+agentId+'/configured-tasks/'+task.id+'/schedule',{
        method:'PATCH',body:JSON.stringify(command)});task.schedules=data.task.schedules;
        host.replaceChildren(...taskScheduleCell(task).childNodes,btn('✎',()=>editTaskSchedule(host,task,agentId,administrative)));
        host.lastChild.setAttribute('aria-label','Editar programación de '+task.name);dialog.close();
        if (onSaved) await onSaved();
      }catch(e){status.textContent=e.message;status.className='error';}finally{save.disabled=false;cancel.disabled=false;}
    };
  }
  function taskScheduleTable(host,tasks,agentId,administrative=false,editable=true){
    if(!tasks.length){host.append(node('p','Sin tareas configuradas.'));return;}
    table(host,['Tarea','Programación'],tasks.map(task=>{
      const cell=taskScheduleCell(task);
      if(editable){const pencil=btn('✎',()=>editTaskSchedule(cell,task,agentId,administrative));pencil.setAttribute('aria-label','Editar programación de '+task.name);cell.append(pencil);}
      return [editable?link(task.name,(administrative?'/administration':'')+'/agents/'+agentId+'/tasks/'+task.id+'/edit','quiet'):node('span',task.name),cell];
    }));
  }

  function pages(host, prev, next) {
    const row = node('div', undefined, 'pagination');
    if (prev) row.append(btn('Anterior', prev));
    if (next) row.append(btn('Siguiente', next));
    host.append(row);
  }

  async function toggleAgent(a, button) {
    const enabling = a.configuration_state !== 'ENABLED';
    button.disabled = true;
    try {
      const result = await api('/agents/' + encodeURIComponent(a.id) +
        (enabling ? '/activate' : '/deactivate'), {
          method: 'POST',
          body: JSON.stringify({expected_revision: a.revision})
        });
      notify(result.agent.configuration_state === 'ENABLED' ?
        'Agente habilitado. Ya puede recibir solicitudes.' :
        'Agente deshabilitado. No se admitirán nuevas solicitudes.');
      await render();
    } catch (e) {
      button.disabled = false;
      if (e.name === 'AbortError') return;
      if (e.status === 401) { await render(); return; }
      notify(e.message || 'No se pudo cambiar el estado del agente.');
      if (e.status === 409) await render();
    }
  }

 function pauseOperationId(){
  if(typeof crypto.randomUUID==='function')return crypto.randomUUID();
  const bytes=crypto.getRandomValues(new Uint8Array(16));bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;
  const hex=[...bytes].map(b=>b.toString(16).padStart(2,'0')).join('');
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
 }
  const pauseOperations = new Map();
  function pauseButton(a, administrative = false) {
    const flags=a.pause||{user_paused:false,admin_paused:false};
    const paused=administrative?flags.admin_paused:flags.user_paused;
    const button=btn(paused?'Reanudar agente':'Pausar agente',async function(){
      this.disabled=true;
      const key=(administrative?'admin:':'owner:')+a.id;
      const body=pauseOperations.get(key)||{paused:!paused,expected_revision:a.revision,operation_id:pauseOperationId()};
      pauseOperations.set(key,body);
      try{
        await api((administrative?'/admin':'')+'/agents/'+encodeURIComponent(a.id)+'/pause',{method:'POST',body:JSON.stringify(body)});
        pauseOperations.delete(key);await render();
      }catch(e){
        this.disabled=false;
        if([401,403,409].includes(e.status)){pauseOperations.delete(key);await render();}
        notify(e.message||'No se confirmó la pausa. Reintentá.');
      }
    },'secondary');
    if(!administrative&&flags.admin_paused&&flags.user_paused)button.disabled=true;
    return button;
  }

  const deleteOperations=new Map();
  function deleteButton(a,administrative=false){
    return btn('Eliminar agente',()=>{
      const dialog=document.createElement('dialog'),message=node('p'),actions=node('div',undefined,'agent-actions');
      dialog.append(node('h2','Eliminar agente'),node('p','¿Eliminar «'+a.name+'»? Se conservará el historial y se cancelarán los trabajos no iniciados.'),message,actions);
      let busy=false;
      const cancel=btn('Cancelar',()=>dialog.close(),'secondary');
      const confirm=btn('Eliminar agente',async()=>{
        busy=true;confirm.disabled=true;cancel.disabled=true;message.textContent='Eliminando…';
        const body=deleteOperations.get(a.id)||{confirm:true,expected_revision:a.revision,operation_id:pauseOperationId()};deleteOperations.set(a.id,body);
        try{
          await api((administrative?'/admin':'')+'/agents/'+encodeURIComponent(a.id),{method:'DELETE',body:JSON.stringify(body)});
          deleteOperations.delete(a.id);dialog.close();await render();notify('Agente eliminado.');
        }catch(e){
          if([400,401,403,404,409].includes(e.status))deleteOperations.delete(a.id);
          message.textContent=e.data?.error==='agent_has_active_jobs'?'No se puede eliminar mientras haya trabajos iniciados.':e.message||'No se confirmó la eliminación. Reintentá.';
          busy=false;confirm.disabled=false;cancel.disabled=false;
        }
      },'agent-delete');
      actions.append(cancel,confirm);dialog.addEventListener('cancel',e=>{if(busy)e.preventDefault();});
      dialog.addEventListener('close',()=>dialog.remove());document.body.append(dialog);dialog.showModal();
    },'agent-delete');
  }

  function adminPauseCell(a) {
    const cell=node('div'),flags=a.pause||{};
    const states=[];
    if(flags.user_paused)states.push('Pausa del usuario');
    if(flags.admin_paused)states.push('Pausa administrativa');
    cell.append(node('small',states.join(' · ')||'Sin pausa'),pauseButton(a,true),deleteButton(a,true));
    return cell;
  }

  function card(a) {
    const c = node('article', undefined, 'agent-card'),
      top = node('div', undefined, 'card-top');
    top.append(icon('agent', 'agent-icon'), badge(a.configuration_state));
    const meta = node('div', undefined, 'meta');
    meta.append(badge(a.activity_state), node('span', a.timezone));
    if(a.pause?.admin_paused)meta.append(node('span','Pausa administrativa'));
    if(a.pause?.user_paused)meta.append(node('span','Pausa del usuario'));
    const bottom = node('div', undefined, 'card-bottom');
    const actions = node('div', undefined, 'agent-actions');
    const enabled = a.configuration_state === 'ENABLED';
    actions.append(btn(enabled ? 'Deshabilitar' : 'Habilitar',
      function () { return toggleAgent(a, this); },
      enabled ? 'secondary' : 'primary'));
    actions.append(pauseButton(a),deleteButton(a));
    actions.append(link('Configurar →', '/agents/' + a.id + '/edit', 'quiet'));
    bottom.append(node('span', 'Revisión ' + a.revision, 'muted'), actions);
    c.append(top, node('h3', a.name), node('p', a.description || 'Sin descripción'), meta);
    if(a.points){
      const p=a.points,summary=node('div',undefined,'agent-point-summary'),status=node('span',undefined,'agent-point-status'),dot=node('span',undefined,'agent-point-dot');
      const amount=value=>new Intl.NumberFormat('es',{maximumFractionDigits:3}).format(Number(value));
      dot.dataset.color=p.color;dot.setAttribute('aria-hidden','true');status.append(dot,node('span',amount(p.effective_remaining)+' puntos disponibles para este agente'));
      summary.append(status,node('small','Saldo disponible de la cuenta: '+amount(p.user_available)+' · Límite del agente: '+amount(p.budget)),
        node('small','Gastados por el agente: '+amount(p.budget_consumed)+' · Reservados por el agente: '+amount(p.budget_reserved)));c.append(summary);
    }
    const tasks=node('details',undefined,'configured-task-list'),summary=node('summary','Tareas configuradas'),host=node('div');tasks.append(summary,host);
    let loaded=false;
    tasks.addEventListener('toggle',async()=>{
      if(!tasks.open||loaded)return;loaded=true;host.replaceChildren(node('p','Cargando tareas…','help'));
      try{const data=await api('/agents/'+a.id+'/configured-tasks');host.replaceChildren();
        summary.textContent='Tareas configuradas ('+data.items.length+')';
        if(!data.items.length)host.append(node('p','No hay tareas configuradas.','help'));
        else taskScheduleTable(host,data.items,a.id);
      }catch(e){loaded=false;showError(e,host);}
    });
    c.append(tasks,bottom);
    return c;
  }

  function showError(e, host = root) {
    if (e.name === 'AbortError') return;
    if (e.status === 401) {
      render();
      return;
    }
    host.replaceChildren(node('p', e.message || 'No se pudo consultar la información.', 'error'), btn(
      'Reintentar', render));
  }
  async function dashboard() {
    const refresh = heading('Inicio');
    const entry = node('form', undefined, 'panel task-entry');
    field(entry, '¿Qué necesitás que haga tu agente?', 'home-objective', 'textarea', taskDraft, {
      maxLength: 4000, rows: 2, required: true,
      placeholder: 'Por ejemplo, buscar oportunidades laborales en mi ciudad'
    });
    const create = node('button', 'Continuar', 'primary');
    create.type = 'submit';
    entry.append(create);
    entry.onsubmit = event => {
      event.preventDefault();
      taskDraft = entry.elements['home-objective'].value.trim();
      navigate('/tasks?view=new');
    };
    entry.hidden = !context.session.scopes.includes('jobs:create');
    const stats = node('dl', undefined, 'stats');
    const recent = node('section', undefined, 'panel');
    const header = node('div', undefined, 'section-head');
    header.append(node('h2', 'Mis tareas'), link('Ver todas', '/tasks', 'quiet'));
    const list = node('div', undefined, 'task-list');
    recent.append(header, list);
    const usage = node('details', undefined, 'panel');
    const usageContent = node('div');
    usage.append(node('summary', 'Consumo verificado'), usageContent);
    root.append(entry, stats, recent, usage);

    async function load() {
      const [metrics, agents] = await Promise.all([api('/metrics'), api('/agents?limit=8')]);
      const counts = metrics.jobs_by_state;
      const tiles = [
        ['Programadas', counts.SCHEDULED || 0],
        ['En ejecución', counts.RUNNING || 0],
        ['Resultados entregados', counts.DELIVERED || 0]
      ];
      stats.replaceChildren(...tiles.map(([label, count]) => {
        const tile = node('div', undefined, 'stat');
        tile.append(node('dt', label), node('dd', String(count)));
        return tile;
      }));
      usageContent.replaceChildren();
      if (metrics.usage_status === 'UNAVAILABLE') {
        usageContent.append(node('p', 'Todavía no hay mediciones verificadas de proveedores.', 'muted'));
      } else {
        table(usageContent, ['Proveedor', 'Llamadas', 'Tokens de entrada', 'Tokens de salida', 'Costo'],
          (metrics.provider_usage || []).map(u => [u.provider_id, u.calls, u.input_tokens, u.output_tokens,
            u.cost === null ? 'No disponible' : u.cost + ' ' + u.currency]));
      }
      await showTaskRows(list, agents.items, 5);
    }
    refresh.reload = load;
    await load();
  }

  function sectionNav(label, items, selected) {
    const nav = node('nav', undefined, 'workspace-tabs');
    nav.setAttribute('aria-label', label);
    for (const [name, path] of items) {
      const item = link(name, path, 'quiet');
      if (path === selected) item.setAttribute('aria-current', 'page');
      nav.append(item);
    }
    root.append(nav);
  }

  function taskTabs(selected) {
    sectionNav('Mis tareas', [
      ['Tareas', '/tasks'], ['Programaciones', '/schedules'], ['Ejecuciones y resultados', '/executions']
    ], selected);
  }

  async function showTaskRows(host, agents, limit = Infinity) {
    const groups = await Promise.allSettled(agents.map(async agent => {
      const data = await api('/agents/' + encodeURIComponent(agent.id) + '/configured-tasks');
      return data.items.map(task => ({task, agent}));
    }));
    if (!host.isConnected) return;
    const complete = groups.filter(group => group.status === 'fulfilled');
    const tasks = complete.flatMap(group => group.value).slice(0, limit);
    host.replaceChildren();
    if (complete.length < groups.length) {
      host.append(node('p', 'Hay tareas que no se pudieron consultar. Volvé a actualizar.', 'error'));
    }
    if (!tasks.length && complete.length === groups.length) {
      host.append(node('p', 'Todavía no hay tareas configuradas.', 'muted'));
    }
    for (const {task, agent} of tasks) {
      const row = node('details', undefined, 'task-row');
      const summary = node('summary'), name = node('div');
      name.append(node('strong', task.name), node('small', agent.name));
      const active = task.schedules?.find(schedule => schedule.enabled);
      summary.append(name, node('span', active ? scheduleText(active) : 'Sin horario activo', 'task-timing'),
        badge(task.enabled ? 'ENABLED' : 'DISABLED'));
      const details = node('div', undefined, 'task-row-details');
      const schedule = taskScheduleCell(task);
      const actions = node('div', undefined, 'form-actions');
      if (context.session.scopes.includes('agents:write')) {
        actions.append(link('Editar tarea', '/agents/' + agent.id + '/tasks/' + task.id + '/edit?from=tasks', 'secondary'),
          btn('Programar', () => editTaskSchedule(schedule, task, agent.id, false, render)));
        if (active?.configuration?.dst_policy && task.schedules.length === 1) {
          actions.append(btn('Pausar programación', async function () {
            this.disabled = true;
            const configuration = active.configuration;
            const timing = Object.fromEntries(['frequency', 'weekdays', 'execution_time', 'delivery_time',
              'dst_policy', 'execution_date'].filter(key => key in configuration).map(key => [key, configuration[key]]));
            try {
              await api('/agents/' + agent.id + '/configured-tasks/' + task.id + '/schedule', {
                method: 'PATCH',
                body: JSON.stringify({...timing, timezone: active.timezone, enabled: false, expected_revision: active.revision})
              });
              notify('Programación pausada.');
              await render();
            } catch (e) { notify(e.message); this.disabled = false; }
          }));
        }
      }
      actions.append(link('Ver ejecuciones del agente', '/executions?agent=' + encodeURIComponent(agent.id), 'quiet'));
      details.append(schedule, actions);
      row.append(summary, details);
      host.append(row);
    }
  }

  async function tasksPage(view) {
    const canCreate = context.session.scopes.includes('jobs:create');
    const refresh = heading('Mis tareas', undefined, canCreate && view !== 'new' ?
      link('Nueva tarea', '/tasks?view=new') : null);
    taskTabs('/tasks');
    if (view === 'new' && canCreate) {
      await taskComposer();
      return;
    }
    const panel = node('section', undefined, 'panel task-list');
    root.append(panel);
    let cursor = null;
    async function load() {
      panel.replaceChildren(node('p', 'Cargando tareas…', 'muted'));
      const data = await api('/agents?limit=8' + (cursor ? '&after=' + encodeURIComponent(cursor) : ''));
      await showTaskRows(panel, data.items);
      if (cursor) panel.append(btn('Volver al inicio del listado', () => { cursor = null; load().catch(e => showError(e, panel)); }));
      if (data.next_cursor) panel.append(btn('Más tareas', () => {
        cursor = data.next_cursor;
        load().catch(e => showError(e, panel));
      }));
    }
    refresh.reload = load;
    await load();
  }

  async function taskComposer() {
    const panel = node('section', undefined, 'panel task-composer');
    panel.append(node('h2', 'Nueva tarea'));
    root.append(panel);
    const agents = [];
    let cursor;
    do {
      const data = await api('/agents?limit=100' + (cursor ? '&after=' + encodeURIComponent(cursor) : ''));
      agents.push(...data.items.filter(agent => agent.configuration_state === 'ENABLED' &&
        !agent.pause?.user_paused && !agent.pause?.admin_paused));
      cursor = data.next_cursor;
    } while (cursor);
    if (!panel.isConnected) return;
    if (!agents.length) {
      empty(panel, 'Necesitás un agente habilitado', 'Elegí un agente activo en Configuración para ejecutar tareas.',
        link('Abrir Mis agentes', '/agents'));
      return;
    }
    const form = node('form'), advanced = node('details', undefined, 'task-advanced');
    const objective = field(form, 'Objetivo', 'task-objective', 'textarea', taskDraft, {maxLength: 4000, rows: 4, required: true});
    objective.oninput = () => { taskDraft = objective.value; };
    const mode = field(form, 'Cuándo ejecutar', 'task-timing', 'select', 'now', {values: ['now', 'once', 'daily', 'weekly']});
    ['Ejecutar ahora', 'Una vez más adelante', 'Todos los días', 'Todas las semanas'].forEach((label, index) => {
      mode.options[index].textContent = label;
    });
    const skills = field(form, 'Usar Skills', 'task-skills', 'select', 'no', {values: ['no', 'yes']});
    skills.options[0].textContent = 'No usar Skills';
    skills.options[1].textContent = 'Sí, elegir según el objetivo';
    const timing = node('div', undefined, 'form-grid');
    const day = field(timing, 'Fecha', 'task-date', 'date', '');
    const time = field(timing, 'Hora', 'task-time', 'time', '09:00');
    const weekday = field(timing, 'Día de la semana', 'task-weekday', 'select', '1',
      {values: ['1', '2', '3', '4', '5', '6', '7']});
    ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo'].forEach((label, index) => {
      weekday.options[index].textContent = label;
    });
    const summary = node('summary', 'Opciones avanzadas');
    advanced.append(summary);
    const agent = field(advanced, 'Agente', 'task-agent', 'select', '');
    for (const item of agents) agent.append(new Option(item.name, item.id));
    const timezone = field(advanced, 'Zona horaria', 'task-timezone', 'text',
      Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC', {maxLength: 64});
    const selectedAgent = node('p', undefined, 'help');
    const status = node('p', undefined, 'error');
    status.setAttribute('role', 'alert');
    const action = node('button', 'Continuar', 'primary');
    action.type = 'submit';
    const actions = node('div', undefined, 'form-actions');
    actions.append(link('Cancelar', '/tasks', 'quiet'), action);
    function displayTiming() {
      timing.hidden = mode.value === 'now';
      time.required = mode.value !== 'now';
      day.required = mode.value === 'once';
      day.parentElement.hidden = !day.required;
      weekday.parentElement.hidden = mode.value !== 'weekly';
      timezone.parentElement.hidden = mode.value === 'now';
      timezone.required = mode.value !== 'now';
      selectedAgent.textContent = 'Agente: ' + agent.selectedOptions[0].textContent +
        (mode.value === 'now' ? '' : ' · ' + timezone.value);
    }
    mode.onchange = agent.onchange = timezone.oninput = displayTiming;
    displayTiming();
    form.append(timing, selectedAgent, advanced, status, actions);
    panel.append(form);
    let lastAttempt;
    form.onsubmit = event => {
      event.preventDefault();
      const text = objective.value.trim();
      if (!text) {
        status.textContent = 'Escribí el objetivo de la tarea.';
        objective.focus();
        return;
      }
      const confirmation = node('dialog', undefined, 'task-confirm');
      confirmation.setAttribute('aria-label', 'Confirmar tarea');
      const feedback = node('p', undefined, 'error');
      feedback.setAttribute('role', 'alert');
      const send = btn(mode.value === 'now' ? 'Confirmar y ejecutar' : 'Confirmar programación', async () => {
        send.disabled = back.disabled = true;
        try {
          const id = encodeURIComponent(agent.value);
          const selected = (await api('/agents/' + id)).agent;
          const requestBody = {objective: text, limits: selected.limits, skill: skills.value === 'yes'};
          const schedule = mode.value !== 'now';
          const body = schedule ? {
            request: requestBody,
            frequency: mode.value.toUpperCase(),
            weekdays: mode.value === 'once' ? [] : mode.value === 'daily' ? [1, 2, 3, 4, 5, 6, 7] : [Number(weekday.value)],
            execution_time: time.value,
            delivery_time: time.value,
            timezone: timezone.value.trim(),
            dst_policy: 'REJECT_AMBIGUOUS_OR_NONEXISTENT',
            ...(mode.value === 'once' ? {execution_date: day.value} : {})
          } : requestBody;
          const serialized = JSON.stringify(body);
          const fingerprint = id + serialized;
          if (lastAttempt?.fingerprint !== fingerprint) lastAttempt = {fingerprint, key: crypto.randomUUID()};
          await api('/agents/' + id + (schedule ? '/schedules' : '/requests'), {
            method: 'POST', headers: {'Idempotency-Key': lastAttempt.key}, body: serialized
          });
          taskDraft = '';
          confirmation.close();
          notify(schedule ? 'Programación creada.' : 'Ejecución solicitada.');
          navigate(schedule ? '/schedules' : '/executions');
        } catch (e) {
          feedback.textContent = e.message;
          send.disabled = back.disabled = false;
        }
      }, 'primary');
      const back = btn('Volver', () => confirmation.close());
      const confirmActions = node('div', undefined, 'form-actions');
      confirmActions.append(back, send);
      const when = mode.value === 'now' ? '' : ' · ' + (mode.value === 'once' ? day.value + ' · ' :
        mode.value === 'weekly' ? weekday.selectedOptions[0].textContent + ' · ' : '') + time.value;
      confirmation.append(node('h2', 'Confirmar tarea'), node('p', text, 'task-objective-preview'),
        node('p', mode.selectedOptions[0].textContent + when),
        node('p', skills.value === 'yes' ? 'Skills: selección automática' : 'Skills: desactivadas'),
        node('p', selectedAgent.textContent, 'help'),
        feedback, confirmActions);
      panel.append(confirmation);
      confirmation.addEventListener('cancel', e => { if (send.disabled) e.preventDefault(); });
      confirmation.addEventListener('close', () => { confirmation.remove(); action.focus(); });
      confirmation.showModal();
    };
  }

  async function settingsPage(section) {
    heading('Configuración');
    const items = [['Mis agentes', '/agents'], ['Skills', '/skills'], ['Integraciones', '/integrations?section=providers']];
    if (context.session.mcp_manage) items.push(['MCP', '/settings?section=mcp']);
    if (context.session.mcp_manage && context.session.scopes.includes('rest:read')) {
      items.push(['Proveedores API REST', '/settings?section=rest']);
    }
    if (context.session.admin) items.push(['Administración', '/administration'], ['Billing & Analytics', '/billing']);
    if (section) {
      const selected = '/settings?section=' + section;
      sectionNav('Configuración', [['General', '/settings'], ...items], selected);
      if (items.some(([, path]) => path === selected)) {
        if (section === 'mcp') await mcpSection();
        if (section === 'rest') await restProvidersSection();
        return;
      }
      root.append(banner('No tenés acceso a esta sección.'));
      return;
    }
    const panel = node('section', undefined, 'panel settings-links');
    const developer = link('API / Desarrolladores', '/developers', 'secondary');
    delete developer.dataset.nav;
    panel.append(...items.map(([name, path]) => link(name, path, 'secondary')), developer);
    root.append(panel);
  }

  async function agentsPage() {
    const refresh=heading('Mis agentes', 'Configuraciones propias, con estados informados por el motor.', link(
      '+ Crear agente', '/agents/new'));
    refresh.reload=()=>load();
    const host = node('section');
    root.append(host);
    const cursors = [null];
    async function load() {
      host.replaceChildren(node('p', 'Cargando agentes…', 'muted'));
      try {
        const cursor = cursors.at(-1),
          data = await api('/agents?limit=12' + (cursor ? '&after=' + encodeURIComponent(cursor) : ''));
        host.replaceChildren();
        if (!data.items.length) empty(host, 'Todavía no tenés agentes',
          'Creá una configuración para empezar.', link('Crear agente', '/agents/new'));
        else {
          const cards = node('div', undefined, 'cards');
          data.items.forEach(a => cards.append(card(a)));
          host.append(cards);
        }
        pages(host, cursors.length > 1 ? () => {
          cursors.pop();
          load();
        } : null, data.next_cursor ? () => {
          cursors.push(data.next_cursor);
          load();
        } : null);
      } catch (e) {
        showError(e, host);
      }
    }
    await load();
  }

  function field(host, label, name, type, value, props = {}) {
    const wrap = node('div', undefined, 'field'), caption = node('label', label),
      input = node(type === 'textarea' ? 'textarea' : type === 'select' ? 'select' : 'input');
    if (input.tagName === 'INPUT') input.type = type;
    input.name = name;
    input.id = 'field-' + name.replace(/[^a-zA-Z0-9_-]/g, '-');
    caption.htmlFor = input.id;
    const {
      values,
      ...attributes
    } = props;
    Object.assign(input, attributes);
    (values || []).forEach(v => {
      const o = node('option', v);
      o.value = v;
      input.append(o);
    });
    input.value = value ?? '';
    wrap.append(caption, input);
    host.append(wrap);
    return input;
  }
  const executionLimitFields = {
    max_tool_calls: ['Máximo de llamadas a herramientas', 3, 1, 100],
    max_corrections: ['Máximo de correcciones', 1, 0, 2],
    max_output_tokens: ['Máximo de tokens de salida', 2000, 1, 16000],
    max_duration_seconds: ['Duración máxima (segundos)', 300, 1, 3600]
  };
  function executionLimits(form, values, agentLimits = null) {
    const panel = node('section', undefined, 'panel');
    const grid = node('div', undefined, 'form-grid');
    panel.append(node('h2', 'Límites de ejecución'));
    if (agentLimits) panel.append(node('p', 'Dejá los campos vacíos para heredar los límites del agente.', 'help'));
    const controls = Object.entries(executionLimitFields).map(([key, [title, initial, min, maximum]]) => {
      const inherited = agentLimits?.[key];
      const input = field(grid, title, key, 'number', values?.[key] ?? (agentLimits ? '' : initial), {
        required: !agentLimits, min, max: inherited ?? maximum, step: 1
      });
      if (agentLimits) input.placeholder = String(inherited);
      return [key, input];
    });
    panel.append(grid);
    form.append(panel);
    return {panel, values: () => Object.fromEntries(controls.filter(([, input]) => input.value !== '')
      .map(([key, input]) => [key, Number(input.value)]))};
  }
  const videoResourceMessages={VIDEO_AVATAR_UNAVAILABLE:'No hay un avatar disponible compatible con Avatar IV.',VIDEO_VOICE_UNAVAILABLE:'No hay una voz disponible para el idioma seleccionado.',VIDEO_VOICE_LANGUAGE_UNSUPPORTED:'HeyGen Voice no ofrece una configuración compatible con este idioma.',VIDEO_CATALOG_PAGE_LIMIT:'El catálogo supera el límite de consulta; requiere revisión.',VIDEO_PROVIDER_INVALID_REQUEST:'La configuración no cumple el contrato de generación de HeyGen.'};
  Object.assign(videoResourceMessages,{VIDEO_RESOURCE_ID_INVALID:'El identificador del recurso no es válido.',VIDEO_CATALOG_SEARCH_LIMIT:'No se encontró un recurso en las páginas consultadas. Indicá un ID concreto para validarlo.',VIDEO_CATALOG_PAGINATION_LOOP:'HeyGen repitió un cursor de paginación. La consulta se detuvo para evitar un ciclo.'});
  Object.assign(errors,videoResourceMessages);
  function resourceSummary(data){return data.ready?'Recursos compatibles disponibles. Se buscaron solo los necesarios; no se generó ningún video.':data.errors.map(code=>videoResourceMessages[code]||code).join(' ');}
  async function videoEditor(task, taskPath, administrative, fromTasks) {
    const data=await api(taskPath+'/video/settings');let revision=data.task.revision;
    const values=data.task.settings,back=administrative?'/administration':fromTasks?'/tasks':'/agents';
    heading('Configurar video','Tarea VIDEO_GENERAR · DPIA Agents',link(administrative?'Volver a Administración':fromTasks?'Volver a mis tareas':'Volver a mis agentes',back,'secondary'));
    const form=node('form'),controls={},feedback=node('p',undefined,'help');feedback.setAttribute('role','status');
    function section(title){const panel=node('section',undefined,'panel'),grid=node('div',undefined,'form-grid');panel.append(node('h2',title),grid);form.append(panel);return grid;}
    function input(grid,label,key,type='text',options){const el=field(grid,label,key,type,values[key],{...(options?{values:options}:{}),required:!['script'].includes(key)});controls[key]=el;return el;}
    function choice(grid,label,key,options){const el=input(grid,label,key,'select',options.map(x=>x[0]));for(let i=0;i<options.length;i++)el.options[i].textContent=options[i][1];return el;}
    let grid=section('01 — Contenido del video');
    input(grid,'Nombre de la tarea','name').maxLength=120;
    input(grid,'¿Qué video querés generar?','objective','textarea').maxLength=4000;
    choice(grid,'Tipo de video','kind',[['news','Noticiero'],['explanatory','Explicativo'],['promotional','Promocional'],['summary','Resumen']]);
    const duration=input(grid,'Duración objetivo (segundos)','duration_seconds','number');duration.min=1;duration.max=3600;
    input(grid,'Idioma','language');choice(grid,'Formato','aspect_ratio',[['16:9','Horizontal · 16:9'],['9:16','Vertical · 9:16'],['1:1','Cuadrado · 1:1']]);
    grid=section('02 — Guion y fuentes');
    choice(grid,'Origen del contenido','content_source',[['agent','Resultados e investigaciones del agente'],['user','Solo instrucciones del usuario']]);
    const mode=choice(grid,'Generación del guion','script_mode',[['automatic','Generar automáticamente con IA'],['custom','Escribir mi propio guion']]);
    const script=input(grid,'Guion personalizado','script','textarea');script.maxLength=20000;
    const updateScript=()=>{script.parentElement.hidden=mode.value!=='custom';script.required=mode.value==='custom';};mode.onchange=updateScript;updateScript();
    choice(grid,'Estilo narrativo','tone',[['professional','Profesional'],['friendly','Cercano'],['informative','Informativo'],['enthusiastic','Entusiasta']]);
    grid=section('03 — Producción audiovisual');
    const provider=field(grid,'Proveedor de video','video-provider','text','HeyGen Video AI');provider.readOnly=true;
    const avatar=choice(grid,'Presentador','avatar',[[values.avatar||'auto',values.avatar==='auto'?'Automático':values.avatar]]);
    const voice=choice(grid,'Voz','voice',[[values.voice||'auto',values.voice==='auto'?'Automática':values.voice]]);
    const specific=node('details'),specificFields=node('div',undefined,'form-grid');specific.append(node('summary','Usar identificadores específicos'),specificFields);grid.append(specific);
    for(const [select,key,label] of [[avatar,'avatar','ID de presentador'],[voice,'voice','ID de voz']]){
      const id=field(specificFields,label,'specific-'+key,'text',select.value==='auto'?'':select.value,{maxLength:160});
      id.placeholder='Opcional';id.oninput=()=>{const value=id.value.trim()||'auto';if(!Array.from(select.options).some(o=>o.value===value))select.append(new Option(value,value));select.value=value;};
      select.onchange=()=>{id.value=select.value==='auto'?'':select.value;};
    }
    grid.append(node('p','La selección automática se resolverá con el catálogo autorizado al preparar la producción. Guardar no consulta proveedores.','help'));
    const resourceStatus=node('p',undefined,'help');resourceStatus.setAttribute('role','status');
    const resourceButton=btn('Comprobar avatares y voces',async()=>{
      resourceButton.disabled=true;resourceStatus.textContent='Consultando recursos de HeyGen…';
      try{
        const data=await api(taskPath+'/video-resources',{method:'POST',headers:{'X-DPIA-Action':'manage-agents'},body:JSON.stringify({language:controls.language.value.trim(),avatar_id:avatar.value==='auto'?'':avatar.value,voice_id:voice.value==='auto'?'':voice.value})});
        for(const [control,rows,label] of [[avatar,data.avatars,'Automático'],[voice,data.voices,'Automática']]){
          const selected=control.value;control.replaceChildren(new Option(label,'auto'));
          rows.forEach(row=>control.append(new Option(row.name,row.id)));
          if(selected!=='auto'&&!rows.some(row=>row.id===selected))control.append(new Option(selected+' · No disponible',selected));
          control.value=selected;
        }
        resourceStatus.textContent=resourceSummary(data);
      }catch(e){resourceStatus.textContent=e.message;}finally{resourceButton.disabled=false;}
    },'secondary');grid.append(resourceButton,resourceStatus);
    grid=section('04 — Ejecución y presupuesto');
    const scheduleHost=node('div',undefined,'video-task-schedule');
    scheduleHost.append(...taskScheduleCell(task).childNodes,btn('Editar programación',()=>editTaskSchedule(scheduleHost,task,taskPath.split('/agents/')[1].split('/')[0],administrative),'secondary'));
    grid.append(scheduleHost);
    choice(grid,'Autorización de producción','approval',[['manual','Revisar y aprobar antes de generar'],['automatic','Automática, dentro del presupuesto autorizado']]);
    const budget=input(grid,'Límite de gasto por ejecución (créditos DPIA)','max_cost','number');budget.min=0;budget.max=1000000;budget.step=1;
    grid.append(node('p','El límite predeterminado es de 20 puntos por ejecución. El consumo se descuenta del saldo disponible. Guardar no inicia la producción ni cambia las programaciones existentes.','help'));
    const commercialLabel = node('label', ' Autorizar el cobro a la tarifa vigente por la duración entregada, hasta el límite de créditos indicado');
    const commercial = node('input');commercial.type='checkbox';commercial.checked=!administrative && values.commercial_approval===true;commercial.disabled=administrative;
    commercialLabel.prepend(commercial);grid.append(commercialLabel);
    const execution = executionLimits(form, data.task.limit_overrides, data.task.agent_limits);
    function payload(){return {limits:execution.values(),schedule:'manual',time:'00:00',timezone:'UTC',commercial_approval:commercial.checked,...Object.fromEntries(Object.entries(controls).map(([k,v])=>[k,k==='duration_seconds'?Number(v.value):v.value]))};}
    const actions=node('div',undefined,'actions'),copy=btn('Copiar configuración JSON',async()=>{try{await navigator.clipboard.writeText(JSON.stringify(payload(),null,2));feedback.textContent='Configuración copiada.';}catch(e){feedback.textContent='No se pudo copiar al portapapeles.';}}),save=node('button','Guardar configuración','primary');save.type='submit';
    actions.append(link('Cancelar',back,'secondary'),copy,save);form.append(feedback,actions);root.append(form);
    form.onsubmit=async event=>{event.preventDefault();save.disabled=true;try{const result=await api(taskPath+'/video/settings',{method:'PATCH',headers:{'X-DPIA-Action':'manage-agents'},body:JSON.stringify({...payload(),expected_revision:revision})});revision=result.task.revision;feedback.textContent='Configuración guardada. No se inició la producción.';}catch(e){feedback.textContent=e.message;}finally{save.disabled=false;}};
  }

  async function editor(id, taskId=null, administrative=false, fromTasks=false) {
    const taskPath=taskId?(administrative?'/admin':'')+'/agents/'+encodeURIComponent(id)+'/configured-tasks/'+taskId:null;
    const task=taskPath?(await api(taskPath)).task:null;
    if(task?.type==='VIDEO_GENERAR')return videoEditor(task,taskPath,administrative,fromTasks);
    const a=task?{...task.configuration,id,revision:task.revision,search_parameters:task.configuration.tool_parameters}:
      id?(await api('/agents/'+encodeURIComponent(id))).agent:null;
    const tasks=id&&!taskId?(await api('/agents/'+encodeURIComponent(id)+'/configured-tasks')).items:[];
    const generalOnly=!!a&&!taskId&&tasks.length>0;
    const back=administrative?'/administration':fromTasks?'/tasks':'/agents';
    heading(task ? 'Configurar tarea' : a ? 'Configurar agente' : 'Crear un agente', a ? 'Guardá cambios sobre la revisión ' + a
      .revision + '.' : 'Dale un propósito y ajustá sus límites.', link(administrative?'Volver a Administración':fromTasks?'Volver a mis tareas':'Volver a mis agentes',
        back, 'secondary'));
    if(task)root.append(banner('Configuración independiente de esta tarea. Guardar no ejecuta herramientas ni genera cargos.'));
    if(tasks.length){const taskSection=node('section',undefined,'panel');taskSection.append(node('h2','Configuración de tareas'));table(taskSection,['Tarea'],tasks.map(t=>[link(t.name,'/agents/'+id+'/tasks/'+t.id+'/edit','quiet')]));root.append(taskSection);}
    const form = node('form');
    form.id = 'agent-form';
    const general = node('section', undefined, 'panel'),
      grid = node('div', undefined, 'form-grid');
    general.append(node('h2', '01 · Identidad y propósito'), node('p',
      'Definí el objetivo, el contexto y cómo debería responder.', 'help'));
    field(grid, 'Nombre', 'name', 'text', a?.name, {
      required: true,
      maxLength: 120
    });
    field(grid, 'Zona horaria IANA', 'timezone', 'text', a?.timezone || Intl.DateTimeFormat()
      .resolvedOptions().timeZone || 'UTC', {
        required: true,
        maxLength: 64
      });
    field(grid, 'Descripción', 'description', 'textarea', a?.description, {
      maxLength: 1000
    }).parentElement.className = 'full';
    field(grid, task ? 'Instrucciones de la tarea' : 'Instrucciones del agente', 'instructions', 'textarea', a?.instructions, {
      required: true,
      maxLength: 8000
    }).parentElement.className = 'full';
    general.append(grid);
    form.append(general);
    const toolPanel = node('fieldset', undefined, 'panel');
    toolPanel.append(node('legend', '02 · Herramientas y parámetros'), node('p',
      'Seleccioná las herramientas del agente. Para usar APIs, autorizá el agente en Integraciones.', 'help'));
    const selected = [];
    (generalOnly?[]:context.tools).forEach(t => {
      const label = node('label', undefined, 'tool-choice'),
        check = node('input');
      check.type = 'checkbox';
      check.name = 'capability';
      check.value = t.id;
      check.checked = a ? a.capabilities.includes(t.id) : false;
      label.append(check, node('span', names[t.id] || t.id),
        t.id === 'dpia.test.echo' ? node('span', 'Local', 'badge active') :
        t.implementation_status === 'IMPLEMENTED' ? node('span', 'Disponible', 'badge active') : pending());
      toolPanel.append(label);
      const host = node('div', undefined, 'tool-fields');
      host.hidden = !check.checked;
      toolPanel.append(host);
      const savedParams = a?.search_parameters?.[t.id];
      const params = t.provider === 'mcp' && (!savedParams || !Object.keys(savedParams).length) ? (t.parameter_template || {}) : (savedParams || {}),
        controls = [];
      const labels = {
        instructions: 'Instrucciones adicionales',
        query: 'Búsqueda',
        country: 'País',
        city: 'Ciudad',
        postal_id: 'ID de código postal',
        scope_id: 'ID de ámbito',
        category_id: 'ID de categoría',
        language: 'Idioma'
      };
      if(t.provider==='mcp'){
        const input=field(host,'Parámetros JSON de '+t.id,t.id+':json','textarea',JSON.stringify(params,null,2),{disabled:!check.checked,maxLength:65536});
        controls.push({key:'$json',input,rawJSON:true,schema:{}});
      }else if (t.id === 'dpia.amazon.search') {
        const schema = t.input_schema.properties;
        const initial = params;
        const inputs = {};
        const add = (key, label, type = 'select') => {
          const required = (t.input_schema.required || []).includes(key);
          inputs[key] = field(host, label, t.id + ':' + key, type, initial[key] ?? '', {
            required: check.checked && required, disabled: !check.checked
          });
          controls.push({key, input: inputs[key], required, schema: schema[key]});
          return inputs[key];
        };
        const options = (input, items, placeholder, saved) => {
          input.replaceChildren();
          const blank = node('option', placeholder);
          blank.value = '';
          input.append(blank);
          items.forEach(([value, label]) => {
            const opt = node('option', label);
            opt.value = String(value);
            input.append(opt);
          });
          input.value = items.some(([v]) => String(v) === String(saved)) ? String(saved) : '';
        };
        add('country', 'País');
        add('city', 'Ciudad');
        add('scope_id', 'Ámbito');
        add('category_id', 'Categoría');
        add('postal_id', 'Código postal');
        add('language', 'Idioma');
        add('query', 'Búsqueda', 'text');
        inputs.query.maxLength = 500;
        inputs.country.required = true;
        let cities = [], catalog = null, serial = 0;
        const setBusy = (busy) => {
          ['city', 'scope_id', 'category_id', 'postal_id'].forEach(k => {
            inputs[k].disabled = !check.checked || busy;
          });
        };
        const loadCity = async (savedScope = '', savedCategory = '', savedPostal = '') => {
          const token = ++serial;
          catalog = null;
          options(inputs.scope_id, [], 'Elegí un ámbito');
          options(inputs.category_id, [], 'Elegí una categoría');
          options(inputs.postal_id, [], 'Elegí un código postal');
          if (!inputs.city.value) return;
          setBusy(true);
          try {
            const q = new URLSearchParams({
              pais: inputs.country.value, ciudad: inputs.city.value,
              idioma: inputs.language.value
            });
            const data = await request('/api/catalogos/ubicacion?' + q);
            if (token !== serial) return;
            if (!data.success) throw new Error('No se pudo cargar el catálogo.');
            catalog = data;
            options(inputs.scope_id, data.ambitos.map(x => [x.ambito_id, x.nombre]),
              'Elegí un ámbito', savedScope);
            const postal = data.codigos_postales.map(x => [x.id, x.codigoPostal]);
            options(inputs.postal_id, postal, 'Elegí un código postal', savedPostal);
            if (postal.length === 1) inputs.postal_id.value = String(postal[0][0]);
            updateCategories(savedCategory);
          } catch (e) {
            if (token === serial) notify('No se pudo cargar la ubicación: ' + e.message);
          } finally {
            if (token === serial) setBusy(false);
          }
        };
        const updateCategories = (saved = '') => {
          const scope = Number(inputs.scope_id.value);
          const matches = catalog && scope ? catalog.categorias.filter(x =>
            (x.ambito_ids || []).map(Number).includes(scope)) : [];
          options(inputs.category_id, matches.map(x => [x.categoria_id, x.nombre]),
            'Elegí una categoría', saved);
        };
        const loadCountry = async (savedCity = '', savedScope = '',
          savedCategory = '', savedPostal = '') => {
          const token = ++serial;
          cities = [];
          options(inputs.city, [], 'Cargando ciudades…');
          options(inputs.scope_id, [], 'Elegí un ámbito');
          options(inputs.category_id, [], 'Elegí una categoría');
          options(inputs.postal_id, [], 'Elegí un código postal');
          if (!inputs.country.value) return;
          setBusy(true);
          try {
            const data = await request('/api/catalogos/ciudades?pais=' +
              encodeURIComponent(inputs.country.value));
            if (token !== serial) return;
            if (!data.success) throw new Error('No se pudieron cargar las ciudades.');
            cities = data.ciudades;
            options(inputs.city, cities.map(x => [x.nombre, x.nombre]),
              'Elegí una ciudad', savedCity);
            if (inputs.city.value) await loadCity(savedScope, savedCategory, savedPostal);
          } catch (e) {
            if (token === serial) notify('No se pudieron cargar las ciudades: ' + e.message);
          } finally {
            if (token === serial) setBusy(false);
          }
        };
        options(inputs.country, schema.country.enum.map(x => [x, x]),
          'Elegí un país', initial.country || 'Argentina');
        options(inputs.language, schema.language.enum.map(x => [x, x]),
          'Elegí un idioma', initial.language || 'es');
        inputs.country.onchange = () => loadCountry();
        inputs.city.onchange = () => loadCity();
        inputs.scope_id.onchange = () => updateCategories();
        inputs.language.onchange = () => loadCity();
        loadCountry(initial.city, initial.scope_id, initial.category_id, initial.postal_id);
      } else Object.entries(t.input_schema.properties).forEach(([key, schema]) => {
        const required = (t.input_schema.required || []).includes(key),
          input = field(host, labels[key] || key, t.id + ':' + key, schema.enum ? 'select' :
            schema.type === 'integer' ? 'number' : key === 'instructions' ? 'textarea' : 'text',
            params[key] ?? schema.enum?.[0], {
              required: check.checked && required,
              disabled: !check.checked,
              ...(schema.enum ? {
                values: schema.enum
              } : {}),
              ...(schema.minimum !== undefined ? {
                min: schema.minimum
              } : {}),
              ...(schema.maxLength ? {
                maxLength: schema.maxLength
              } : {}),
              ...(schema.type === 'integer' ? {
                step: 1
              } : {})
            });
        controls.push({
          key,
          input,
          required,
          schema
        });
      });
      check.onchange = () => {
        host.hidden = !check.checked;
        controls.forEach(c => {
          c.input.disabled = !check.checked;
          c.input.required = check.checked && c.required;
        });
      };
      selected.push({
        check,
        controls
      });
    });
    toolPanel.hidden=generalOnly;
    if(generalOnly)toolPanel.querySelectorAll('input,select,textarea').forEach(el=>el.disabled=true);
    form.append(toolPanel);
    const execution = executionLimits(form, task ? task.limit_overrides : a?.limits, task?.agent_limits);
    const panel = execution.panel;
    if (task && fromTasks) {
      const advanced = node('details', undefined, 'task-advanced');
      advanced.append(node('summary', 'Opciones avanzadas'), grid.querySelector('[name="timezone"]').parentElement, toolPanel, panel);
      form.append(advanced);
      advanced.addEventListener('invalid', () => { advanced.open = true; }, true);
    }
    let scheduleCommand=null;
    if(task){
      const section=node('fieldset',undefined,'panel'),grid=node('div',undefined,'form-grid');
      section.append(node('legend','04 — Programación automática'),node('p','Los resultados se revisan y entregan automáticamente. Los datos sin verificación se muestran como información no verificada.','help'));
      const saved=task.schedules?.[0],timing=saved?.configuration||{};
      const enabled=field(grid,'Habilitar programación','schedule-enabled','select',saved?.enabled?'Sí':'No',{values:['No','Sí']}),
        frequency=field(grid,'Frecuencia','schedule-frequency','select',timing.frequency==='ONCE'?'Una vez':timing.frequency==='DAILY'?'Diaria':'Semanal',{values:['Una vez','Diaria','Semanal']}),
        day=field(grid,'Día de la semana','schedule-day','select',String(timing.weekdays?.[0]||1),{values:['1','2','3','4','5','6','7']}),
        executionDate=field(grid,'Fecha de ejecución','schedule-date','date',timing.execution_date||''),
        executionTime=field(grid,'Hora de ejecución','schedule-time','time',timing.execution_time||'09:00',{required:true}),
        zone=field(grid,'Zona horaria de ejecución IANA','schedule-timezone','text',saved?.timezone||a.timezone,{required:true,maxLength:64});
      [...day.options].forEach((option,index)=>{option.textContent=['lunes','martes','miércoles','jueves','viernes','sábado','domingo'][index];});
      const preview=node('p','Próxima ejecución: '+scheduleDate(saved?.next_run_at,saved?.timezone||a.timezone),'help');preview.setAttribute('role','status');preview.setAttribute('aria-live','polite');preview.tabIndex=-1;
      section.append(grid,preview);form.append(section);
      let dirty=false,sequence=0,timer;
      function command(){
        const c={enabled:enabled.value==='Sí',expected_revision:saved?.revision||0,timezone:zone.value.trim(),
          frequency:frequency.value==='Una vez'?'ONCE':frequency.value==='Diaria'?'DAILY':'WEEKLY',
          weekdays:frequency.value==='Semanal'?[Number(day.value)]:frequency.value==='Diaria'?[1,2,3,4,5,6,7]:[],
          execution_time:executionTime.value,delivery_time:executionTime.value,dst_policy:'REJECT_AMBIGUOUS_OR_NONEXISTENT'};
        // Preserve multi-day weekly schedules unless the user explicitly changes days/frequency.
        if(c.frequency==='WEEKLY'&&!day.dataset.changed&&!frequency.dataset.changed&&timing.weekdays?.length)c.weekdays=[...timing.weekdays];
        if(c.frequency==='ONCE')c.execution_date=executionDate.value;
        return c;
      }
      function visibility(){day.parentElement.hidden=frequency.value!=='Semanal';executionDate.parentElement.hidden=frequency.value!=='Una vez';executionDate.required=frequency.value==='Una vez';}
      async function calculate(explicit=false){
        clearTimeout(timer);const serial=++sequence;
        preview.className='help';preview.textContent='Calculando próxima ejecución…';preview.setAttribute('aria-busy','true');
        calculateButton.disabled=true;
        if(explicit){preview.focus({preventScroll:true});preview.scrollIntoView({block:'nearest'});}
        try{
          const data=await api(taskPath+'?schedule_preview='+encodeURIComponent(JSON.stringify(command())),{
            signal:AbortSignal.any([abort.signal,AbortSignal.timeout(10000)])
          });
          if(serial!==sequence)return;
          if(!data.preview)throw Error('La API no devolvió el cálculo de la próxima ejecución. Reintentá.');
          const value=data.preview.candidate_run_at??data.preview.next_run_at;
          if(value){
            preview.textContent=(enabled.value==='Sí'?'Próxima ejecución calculada: ':'Vista previa con programación deshabilitada: ')+
              scheduleDate(value,zone.value.trim())+' · '+zone.value.trim()+'. Guardá los cambios para aplicar la programación.';
          }else{
            preview.textContent=enabled.value==='Sí'?'No hay una próxima ejecución válida. Revisá la fecha y la hora.':
              'Programación deshabilitada. La fecha seleccionada ya pasó; elegí una fecha futura para calcular la vista previa.';
          }
        }catch(e){
          if(serial===sequence&&!abort.signal.aborted){preview.className='error';preview.textContent=
            e.name==='TimeoutError'?'El cálculo tardó demasiado. Volvé a intentarlo.':e.message||'No se pudo calcular la próxima ejecución. Reintentá.';}
        }finally{if(serial===sequence){calculateButton.disabled=false;preview.removeAttribute('aria-busy');}}
      }
      for(const input of [enabled,frequency,day,executionDate,executionTime,zone])input.addEventListener('input',()=>{
        dirty=true;input.dataset.changed='true';visibility();clearTimeout(timer);timer=setTimeout(calculate,300);
      });
      const calculateButton=btn('Calcular próxima ejecución',()=>calculate(true));
      section.append(calculateButton);visibility();
      scheduleCommand=()=>dirty?command():null;
      if(task.schedules?.length>1){section.append(banner('Hay más de una programación vinculada. Requiere revisión antes de editar.'));section.querySelectorAll('input,select,button').forEach(input=>input.disabled=true);}
    }
    const message = node('p', undefined, 'error');
    message.hidden = true;
    message.setAttribute('role', 'alert');
    message.tabIndex = -1;
    form.append(message, banner(a ?
      'Guardar conserva el estado actual. Las APIs requieren autorización en Integraciones.' :
      'El agente se creará deshabilitado. Guardar no ejecuta herramientas ni programa tareas.'));
    const actions = node('div', undefined, 'form-actions'),
      save = node('button', a ? 'Guardar cambios' : 'Crear agente', 'primary');
    save.type = 'submit';
    actions.append(link('Cancelar', back, 'secondary'), save);
    form.append(actions);
    form.onsubmit = async event => {
      event.preventDefault();
      if (save.disabled) return;
      message.hidden = true;
      const chosen = selected.filter(t => t.check.checked);
      if (!generalOnly && !chosen.length) {
        message.textContent = 'Elegí al menos una herramienta.';
        message.hidden = false;
        message.focus();
        return;
      }
      const values = new FormData(form),
        body = {
          name: values.get('name').trim(),
          description: values.get('description'),
          instructions: values.get('instructions'),
          timezone: values.get('timezone').trim(),
          capabilities: chosen.map(t => t.check.value),
          limits: execution.values(),
          tool_parameters: {}
        };
      let parameterError=false;
      chosen.forEach(t => {
        const params = {};
        t.controls.forEach(({
          key,
          input,
          schema,rawJSON
        }) => {
          if(rawJSON){try{const value=JSON.parse(input.value);if(!value||Array.isArray(value)||typeof value!=='object')throw Error();Object.assign(params,value);}catch(_){parameterError=true;}return;}
          if (input.value !== '') params[key] = schema.type === 'integer' ? Number(input
            .value) : input.value;
        });
        body.tool_parameters[t.check.value] = params;
      });
      if(parameterError){message.textContent='Revisá los parámetros JSON de las herramientas MCP.';message.hidden=false;message.focus();return;}
      if (a) body.expected_revision = a.revision;
      const timing=scheduleCommand?.();if(timing)body.schedule=timing;
      save.disabled = true;
      try {
        const payload=generalOnly?Object.fromEntries(['name','description','instructions','timezone','expected_revision','limits'].map(k=>[k,body[k]])):body;
        await api(taskPath || (generalOnly?'/agents/'+a.id+'/identity':a ? '/agents/' + a.id : '/agents'), {
          method: a ? 'PATCH' : 'POST',
          body: JSON.stringify(payload)
        });
        notify(a ? 'Configuración guardada.' : 'Agente creado y deshabilitado.');
        navigate(back);
      } catch (e) {
        if (e.status === 401) {
          render();
          return;
        }
        if (e.name !== 'AbortError') {
          message.textContent = e.message;
          message.hidden = false;
          message.focus();
        }
        save.disabled = false;
      }
    };
    root.append(form);
  }
  function standaloneScheduleActions(schedule, agent) {
    const actions = node('div', undefined, 'form-actions');
    const requestBody = schedule.configuration?.request;
    if (agent.owner_id !== context.session.owner_id || !context.session.scopes?.includes('jobs:create') ||
        schedule.legacy_task_id != null || !requestBody?.objective) return actions;
    let idempotencyKey;
    const run = btn('Ejecutar ahora', async () => {
      if (!window.confirm('¿Ejecutar ahora «' + requestBody.objective + '»?')) return;
      run.disabled = true;
      try {
        await api('/agents/' + encodeURIComponent(agent.id) + '/requests', {
          method: 'POST', headers: {'Idempotency-Key': idempotencyKey ??= crypto.randomUUID()},
          body: JSON.stringify(requestBody)
        });
        notify('Ejecución solicitada.');
        navigate('/executions?agent=' + encodeURIComponent(agent.id));
      } catch (e) { notify(e.message); run.disabled = false; }
    });
    actions.append(run);
    if (schedule.enabled) {
      const pause = btn('Pausar programación', async () => {
        pause.disabled = true;
        try {
          await api('/schedules/' + encodeURIComponent(schedule.id) + '/deactivate', {
            method: 'POST', body: JSON.stringify({expected_revision: schedule.revision})
          });
          notify('Programación pausada.');
          await render();
        } catch (e) { notify(e.message); pause.disabled = false; }
      });
      actions.append(pause);
    }
    return actions;
  }

  async function schedulesPage() {
    heading('Programaciones');
    taskTabs('/schedules');
    const list=node('div',undefined,'schedule-agent-list');root.append(list);
    let cursor=null;
    const more=btn('Cargar más agentes',load);root.append(more);
    async function load(){
      more.disabled=true;
      try{
        const data=await api('/schedule-view'+(cursor?'?after='+encodeURIComponent(cursor):''));
        if(!data.items.length&&!cursor)empty(list,'Sin agentes','No hay agentes disponibles para tu cuenta.');
        for(const agent of data.items){
          const card=node('details',undefined,'panel schedule-agent-card'),summary=node('summary');
          summary.append(node('strong',agent.name),node('span','Agente','schedule-item-type'),node('p','Propietario #'+agent.owner_id,'muted'));
          summary.append(node('p',agent.next_run_at?'Próxima corrida: '+date(agent.next_run_at):'Sin corrida habilitada','help'));
          for(const task of (agent.tasks||[])){
            const taskItem=node('div',undefined,'schedule-task');
            taskItem.append(node('strong',task.name),node('span','Tarea','schedule-item-type'),taskScheduleCell(task));
            summary.append(taskItem);
          }
          agent.schedules.filter(s => s.legacy_task_id == null).forEach(s => summary.append(node('p',
            (s.configuration?.request?.objective || 'Programación sin tarea asignada') + ' · ' + scheduleText(s) +
            (s.enabled ? '' : ' · Deshabilitada'), 'help')));
          if(!agent.schedules.length)summary.append(node('p','Sin programaciones','help'));
          card.append(summary);const content=node('div');card.append(content);list.append(card);
          let loaded=false;
          card.addEventListener('toggle',async()=>{
            if(!card.open||loaded)return;loaded=true;content.replaceChildren(node('p','Cargando historial…','muted'));
            try{
              const detail=await api('/schedule-view/'+agent.id);content.replaceChildren();
              content.append(node('h3','Programaciones'));
              taskScheduleTable(content,detail.tasks||[],agent.id,context.session.admin,agent.can_edit!==false);
              const mapped=new Set((detail.tasks||[]).map(task=>task.id));
              const legacy=detail.schedules.filter(schedule=>!mapped.has(schedule.legacy_task_id));
              if (legacy.length) {
                content.append(node('h3', 'Otras programaciones'));
                table(content, ['Tarea', 'Horario', 'Estado', 'Próxima ejecución', 'Acciones'], legacy.map(s => [
                  s.configuration?.request?.objective || 'Programación sin tarea asignada', scheduleText(s),
                  s.enabled ? 'Habilitada' : s.preference_only ? 'Preferencia guardada' : 'Deshabilitada',
                  scheduleDate(s.next_run_at, s.timezone), standaloneScheduleActions(s, agent)
                ]));
              }
              content.append(node('h3','Historial de ejecuciones'));
              if(detail.jobs.length)table(content,['Creada','Estado','Inicio','Finalización','Motivo'],detail.jobs.map(j=>[date(j.created_at),badge(j.state),date(j.started_at),date(j.finished_at),j.state === 'FAILED' ? jobFailureCell(j) : j.error_code?(errors[j.error_code]||j.error_code):'—']));
              else content.append(node('p','Sin ejecuciones.'));
              content.append(node('h3','Historial de programación'));
              if(detail.events.length)table(content,['Fecha','Acción','Motivo','Actor'],detail.events.map(e=>[date(e.created_at),e.action,e.reason_code?(errors[e.reason_code]||e.reason_code)+' ('+e.reason_code+')':'—',e.actor_type+' · '+e.actor_id]));
              else content.append(node('p','Sin eventos registrados.'));
              content.append(node('p','Hasta '+detail.list_limit+' registros recientes por historial.','help'));
            }catch(e){loaded=false;content.replaceChildren();showError(e,content);}
          });
        }
        cursor=data.next_cursor;more.hidden=!cursor;
      }catch(e){showError(e,list);}finally{more.disabled=false;}
    }
    await load();
  }
  function jobFailureMessage(job) {
    return errors[job.error_code] || (job.error_code ?
      'La ejecución falló. Consultá el código del motivo en el detalle.' :
      'La ejecución falló sin un motivo registrado.');
  }

  function jobFailureDetails(job) {
    assessmentSerial++;
    const dialog = document.querySelector('#result-dialog'),
      host = document.querySelector('#result-content');
    host.replaceChildren(node('h3', 'Detalle de la ejecución'),
      node('p', jobFailureMessage(job), 'error'));
    const details = node('dl');
    for (const [label, value] of [
      ['Trabajo', job.id], ['Estado', states[job.state] || job.state],
      ['Motivo', jobFailureMessage(job)], ['Código', job.error_code || 'No registrado'],
      ['Creación', date(job.created_at)], ['Inicio', date(job.started_at)],
      ['Finalización', date(job.finished_at)], ['Fecha límite', date(job.deadline_at)],
      ['Progreso', job.progress === null ? 'No disponible' : job.progress + '%']
    ]) details.append(node('dt', label), node('dd', value));
    host.append(details, node('p', 'Esta corrida no se completó. No hay una respuesta final entregada.', 'help'));
    dialog.showModal();
    // The diagnostic is persisted with the job: read it again on every open
    // (also after a reload) instead of relying on the list row.
    const sequence = assessmentSerial;
    request(assessmentPath(job.id)).then(fresh => {
      if (sequence !== assessmentSerial || !dialog.open) return;
      const diagnostics = businessDiagnostics(fresh.assessment, new Set());
      if (diagnostics.length) host.append(node('h4', 'Diagnóstico e historial'), ...diagnostics);
    }).catch(() => {
      if (sequence === assessmentSerial && dialog.open)
        host.append(node('p', 'No se pudo cargar el diagnóstico detallado de esta ejecución.', 'help'));
    });
  }

  function jobFailureCell(job) {
    const cell = node('div');
    const failure=node('p',jobFailureMessage(job),'result-classification');failure.dataset.classification='TECHNICAL_ERROR';
    cell.append(failure,
      btn('Ver detalle del error', () => jobFailureDetails(job), 'quiet'));
    return cell;
  }

  async function skillsPage() {
    const data = await api('/skills');
    const panel = node('section', undefined, 'panel');
    const editorHost = node('section', undefined, 'panel');
    editorHost.hidden = true;
    heading('Skills', 'Creá instrucciones reutilizables para tus agentes.', btn('+ Crear Skill', () => edit(), 'primary'));
    root.append(panel, editorHost);
    panel.append(node('h2', 'Mis Skills'));
    if (!data.items.length) panel.append(node('p', 'Todavía no tenés Skills propias.', 'help'));
    table(panel, ['Nombre', 'Identificador', 'Versión', 'Estado', 'Acciones'], data.items.map(s => {
      const actions = node('div', undefined, 'actions');
      actions.append(btn('Editar', async () => {
        try { edit((await api('/skills/' + encodeURIComponent(s.slug))).skill); }
        catch(e) { notify(e.message); }
      }));
      if (s.enabled) actions.append(btn('Probar', () => trial(s)));
      return [s.name, s.slug, s.current_version, s.enabled ? 'Habilitada' : 'Deshabilitada', actions];
    }));
    panel.append(node('h2', 'Skills del sistema'));
    table(panel, ['Identificador', 'Versión', 'Acciones'], (data.builtin || []).map(s =>
      [s.slug, s.current_version, btn('Probar', () => trial(s))]));
    function edit(saved) {
      editorHost.hidden = false;
      editorHost.replaceChildren(node('h2', saved ? 'Editar Skill' : 'Nueva Skill'));
      const form = node('form'), grid = node('div', undefined, 'form-grid');
      const slug = field(grid, 'Identificador', 'skill-slug', 'text', saved?.slug || '',
        {required:true, maxLength:80, pattern:'[a-z][a-z0-9-]{1,79}', readOnly:!!saved});
      const name = field(grid, 'Nombre', 'skill-name', 'text', saved?.name || '', {required:true,maxLength:120});
      const description = field(grid, 'Descripción', 'skill-description', 'textarea', saved?.description || '', {maxLength:4000});
      const instructions = field(grid, 'Instrucciones', 'skill-instructions', 'textarea', saved?.instructions || '', {required:true,maxLength:8000,rows:8});
      const enabled = field(grid, 'Estado', 'skill-enabled', 'select', saved && !saved.enabled ? 'Deshabilitada' : 'Habilitada', {values:['Habilitada','Deshabilitada']});
      const submit = node('button', 'Guardar', 'primary'); submit.type = 'submit';
      const status = node('p', '', 'help'); status.setAttribute('role','status');
      form.append(grid, node('p','Guardar una edición crea una nueva versión. No ejecuta herramientas.','help'), submit,
        btn('Cancelar', () => {editorHost.hidden=true;editorHost.replaceChildren();}), status);
      editorHost.append(form);
      form.onsubmit = async e => {
        e.preventDefault(); if(submit.disabled)return; submit.disabled=true;
        try {
          const body = {name:name.value,description:description.value,instructions:instructions.value,enabled:enabled.value==='Habilitada'};
          if(saved) body.expected_version=saved.current_version; else body.slug=slug.value;
          await api('/skills'+(saved?'/'+encodeURIComponent(saved.slug):''), {method:saved?'PATCH':'POST',body:JSON.stringify(body)});
          notify('Skill guardada.'); await render();
        } catch(err) {status.textContent=err.message;} finally {submit.disabled=false;}
      };
      editorHost.scrollIntoView({block:'nearest'});
    }
    async function trial(skill) {
      editorHost.hidden=false;
      editorHost.replaceChildren(node('h2','Probar '+skill.slug));
      const form=node('form'), status=node('p','Cargando agentes…','help');
      status.setAttribute('role','status');
      const select=field(form,'Agente habilitado','skill-agent','select','');
      const placeholder=node('option','Elegí un agente');placeholder.value='';select.append(placeholder);select.required=true;
      const objective=field(form,'Objetivo de la prueba','skill-objective','textarea','',{required:true,maxLength:4000,rows:4});
      const consent=node('input');consent.type='checkbox';consent.required=true;
      const label=node('label');label.append(consent,document.createTextNode(' Confirmo una ejecución real que puede consumir puntos y servicios externos.'));
      const submit=node('button','Ejecutar Skill','primary');submit.type='submit';submit.disabled=true;
      form.append(label,submit,btn('Cancelar',()=>{editorHost.hidden=true;editorHost.replaceChildren();}),status);
      editorHost.append(form);
      try {
        let cursor=null;
        do {
          const result=await api('/agents?limit=100'+(cursor?'&after='+encodeURIComponent(cursor):''));
          for(const a of result.items.filter(a=>a.configuration_state==='ENABLED')){
            const option=node('option',a.name);option.value=a.id;select.append(option);
          }
          cursor=result.next_cursor;
        } while(cursor);
        status.textContent=select.options.length>1?'':'No hay agentes habilitados.';
        submit.disabled=select.options.length<=1;
      } catch(e){status.textContent=e.message;}
      let key=null, fingerprint=null;
      form.onsubmit=async e=>{
        e.preventDefault();if(submit.disabled)return;submit.disabled=true;
        try {
          const a=(await api('/agents/'+encodeURIComponent(select.value))).agent;
          if(a.configuration_state!=='ENABLED')throw new Error('El agente ya no está habilitado.');
          const body={skill:true,skill_id:skill.slug,objective:objective.value,limits:{...a.limits}};
          const serialized=JSON.stringify([a.id,body]);
          if(fingerprint!==serialized){key='skill-test-'+crypto.randomUUID();fingerprint=serialized;}
          const result=await api('/agents/'+encodeURIComponent(a.id)+'/requests',{method:'POST',headers:{'Idempotency-Key':key},body:JSON.stringify(body)});
          editorHost.replaceChildren(node('h2','Ejecución creada'),node('p',result.job.id),link('Ver ejecuciones','/executions'));
        }catch(err){status.textContent=err.message;submit.disabled=false;}
      };
      editorHost.scrollIntoView({block:'nearest'});
    }
  }

  function executionLabel(job, agentName) {
    const details = node('details', undefined, 'execution-reference');
    details.append(node('summary', job.task_name || agentName || 'Ejecución'),
      node('p', 'Referencia: ' + job.id, 'help'));
    if (typeof job.progress === 'number') details.append(node('p', 'Progreso: ' + job.progress + '%', 'help'));
    if (!job.started_at && job.created_at) details.append(node('p', 'Creada: ' + date(job.created_at), 'help'));
    return details;
  }

  async function executionsPage(agentFilter) {
    const refresh=heading('Ejecuciones y resultados');
    taskTabs('/executions');
    refresh.reload=()=>load();
    const launch = node('details', undefined, 'panel');
    launch.append(node('summary', 'Prueba interna'),
      node('p', 'Solo usa el adaptador local. No llama a OpenAI ni a Apify. El resultado queda sin verificar.', 'help'));
    const launchForm = node('form', undefined, 'manual-execution-form');
    const agentSelect = field(launchForm, 'Agente habilitado con prueba interna',
      'manual-agent', 'select', '');
    const initial = node('option', 'Elegí un agente');
    initial.value = '';
    agentSelect.append(initial);
    const message = field(launchForm, 'Mensaje de prueba', 'manual-message',
      'text', 'Verificar circuito de DPIA Agents', {maxLength: 500});
    const launchButton = btn('Ejecutar ahora', async () => {
      if (!agentSelect.value) { notify('Elegí un agente con la herramienta de prueba interna.'); return; }
      launchButton.disabled = true;
      try {
        const selected = (await api('/agents/' + encodeURIComponent(agentSelect.value))).agent;
        if (selected.configuration_state !== 'ENABLED' ||
            !Array.isArray(selected.capabilities) ||
            !selected.capabilities.includes('dpia.test.echo')) {
          throw new Error('El agente debe estar habilitado y tener la herramienta Prueba interna.');
        }
        const limits = {
          max_tool_calls: 1,
          max_output_tokens: Math.min(2000, selected.limits.max_output_tokens),
          max_duration_seconds: Math.min(300, selected.limits.max_duration_seconds),
          max_corrections: Math.min(2, selected.limits.max_corrections)
        };
        const key = 'local-test-' + crypto.randomUUID();
        const data = await api('/agents/' + encodeURIComponent(selected.id) + '/requests', {
          method: 'POST',
          headers: {'Idempotency-Key': key},
          body: JSON.stringify({
            instructions: 'Prueba técnica local sin proveedores externos',
            pipeline: [{tool: 'dpia.test.echo', parameters: {message: message.value}}],
            limits
          })
        });
        notify('Trabajo creado: ' + data.job.id + '. Para procesarlo, iniciá el outbox y worker local.');
        await load();
      } catch (e) {
        notify(e.message || 'No se pudo crear el trabajo de prueba.');
      } finally { launchButton.disabled = false; }
    }, 'primary');
    launchForm.append(launchButton);
    launch.append(launchForm);
    root.append(launch);
    (async () => {
      try {
        let cursor = null;
        do {
          const data = await api('/agents?limit=100' +
            (cursor ? '&after=' + encodeURIComponent(cursor) : ''));
          const enabled = data.items.filter(a => a.configuration_state === 'ENABLED');
          const details = await Promise.all(enabled.map(async a => {
            const response = await api('/agents/' + encodeURIComponent(a.id));
            return response.agent;
          }));
          details.filter(a => Array.isArray(a.capabilities) &&
            a.capabilities.includes('dpia.test.echo')).forEach(a => {
            const option = node('option', a.name);
            option.value = a.id;
            agentSelect.append(option);
          });
          cursor = data.next_cursor;
        } while (cursor);
        if (agentSelect.options.length === 1)
          launch.append(banner('Primero agregá Prueba interna al agente desde Configurar y guardá los cambios.'));
      } catch (e) { showError(e, launch); }
    })();
    if (agentFilter) root.append(link('Ver todas las ejecuciones', '/executions', 'quiet'));
    const filters = node('div', undefined, 'filters'),
      state = field(filters, 'Estado', 'state', 'select', ''),
      all = node('option', 'Todos los estados');
    all.value = '';
    state.append(all);
    ['CREATED', 'SCHEDULED', 'QUEUED', 'RUNNING', 'REVIEWING', 'CORRECTION_REQUIRED', 'APPROVED',
      'READY_FOR_DELIVERY', 'DELIVERED', 'FAILED', 'CANCELLED'
    ].forEach(s => {
      const o = node('option', states[s]);
      o.value = s;
      state.append(o);
    });
    root.append(filters);
    const host = node('section', undefined, 'panel');
    root.append(host);
    let cursors = [null],
      sequence = 0, pollTimer;
    const activeStates = new Set(['CREATED','QUEUED','RUNNING','APPROVED','READY_FOR_DELIVERY']);
    const pageSignal = abort.signal;
    pageSignal.addEventListener('abort', () => clearTimeout(pollTimer), {once:true});
    const agentNames = new Map();
    function liveBadge(job) {
      const status = badge(job.state);
      if (!activeStates.has(job.state)) return status;
      const wrap = node('span', undefined, 'execution-live-status');
      const spinner = node('span', undefined, 'execution-spinner');
      spinner.setAttribute('aria-hidden','true');
      wrap.append(spinner,status);
      return wrap;
    }
    let previous = '', hasActive = false;
    async function load(background = false) {
      clearTimeout(pollTimer);
      if (pageSignal.aborted || !host.isConnected) return;
      const run = ++sequence;
      if (!background) host.replaceChildren(node('p', 'Cargando ejecuciones…', 'muted'));
      try {
        const params = new URLSearchParams({
          limit: '25'
        });
        if (state.value) params.set('state', state.value);
        if (agentFilter) params.set('agent_id', agentFilter);
        if (cursors.at(-1)) params.set('after', cursors.at(-1));
        const data = await api('/jobs?' + params);
        const signature = JSON.stringify(data.items);
        hasActive = data.items.some(job => activeStates.has(job.state));
        if (background && signature === previous) return;
        const names = await Promise.all(
          [...new Set(data.items.map(job => job.agent_id).filter(Boolean))].filter(id => !agentNames.has(id)).map(async id => {
            try {
              const {agent} = await api('/agents/' + encodeURIComponent(id));
              return [id, agent.name];
            } catch (_) { return [id, null]; }
          })
        );
        if (run !== sequence || !host.isConnected || pageSignal.aborted) return;
        for (const [id,name] of names) if (name) agentNames.set(id,name);
        previous = signature;
        host.replaceChildren();
        if (!data.items.length) empty(host, 'Sin ejecuciones',
          'No hay trabajos registrados para esta selección.');
        else table(host, ['Ejecución', 'Estado', 'Fecha', 'Resultado'], data.items.map(
          j => [executionLabel(j, agentNames.get(j.agent_id)), liveBadge(j), date(j.started_at || j.created_at), j.state === 'FAILED' ? jobFailureCell(j) : j.state === 'DELIVERED' ? btn('Ver resultado', () => assessedResult(j.id),
              'quiet') : j.state === 'REVIEWING' ? btn('Revisar resultado', () => assessedResult(j.id), 'quiet') : j.state === 'CORRECTION_REQUIRED' ? btn('Ver corrección', () => correctionHistory(j.id), 'quiet') : j.error_code === 'no_sources_available' ? 'Ninguna fuente está disponible' : 'Todavía no disponible'
          ]));
        const rows=host.querySelectorAll('tbody tr');
        await Promise.all(data.items.map(async(j,i)=>{if(!['REVIEWING','DELIVERED'].includes(j.state))return;try{const response=await request(assessmentPath(j.id));if(run!==sequence)return;const info=response.assessment,cell=rows[i]?.lastElementChild;if(cell){const label=node('p',outcomeLabels[info.result_classification]||'Sin evaluación final','result-classification');label.dataset.classification=info.result_classification;cell.prepend(label,node('small',reviewLabels[info.review_status]||''));}}catch{}}));
        pages(host, cursors.length > 1 ? () => {
          cursors.pop();
          load();
        } : null, data.next_cursor ? () => {
          cursors.push(data.next_cursor);
          load();
        } : null);
      } catch (e) {
        if (run === sequence && !pageSignal.aborted && !background) showError(e, host);
      } finally {
        if (run === sequence && !pageSignal.aborted && host.isConnected && hasActive) {
          pollTimer = setTimeout(() => load(true), 5000);
        }
      }
    }
    state.onchange = () => {
      cursors = [null];
      load();
    };
    await load();
  }
  async function correctionHistory(id) {
    const dialog = document.querySelector('#result-dialog');
    const host = document.querySelector('#result-content');
    host.replaceChildren(node('p', 'Cargando historial…'));
    dialog.showModal();
    try {
      const data = await api('/jobs/' + encodeURIComponent(id) + '/review-history');
      host.replaceChildren(node('h3', 'Historial de correcciones'));
      host.append(node('p', 'Correcciones solicitadas: ' + data.correction_count +
        ' / ' + data.max_corrections));
      data.results.forEach(r => {
        host.append(node('h4', 'Versión ' + r.version),
          node('p', r.payload.summary || 'Sin resumen'),
          node('p', 'Evidencia: ' + r.evidence_status));
        if (Array.isArray(r.payload.warnings)) r.payload.warnings.forEach(w => host.append(banner(w)));
      });
      data.reviews.forEach(r => host.append(node('p', 'Revisión ' + r.cycle + ': ' +
        r.decision + ' · Motivos: ' + r.reason_codes.join(', '))));
      if (data.state === 'CORRECTION_REQUIRED') {
        const retry = btn('Reprocesar prueba interna', async () => {
          if (!window.confirm('¿Volver a ejecutar la prueba local? No se usan APIs externas.')) return;
          retry.disabled = true;
          try {
            await api('/jobs/' + encodeURIComponent(id) + '/retry-correction', {
              method: 'POST', body: JSON.stringify({expected_revision: data.revision})
            });
            dialog.close();
            window.location.reload();
          } catch (e) { notify(e.message || 'No se pudo reprocesar.'); retry.disabled = false; }
        }, 'primary');
        if (data.correction_count > data.max_corrections || data.correction_count > 2) {
          retry.disabled = true;
          host.append(banner('Este trabajo no permite más correcciones. Creá una nueva prueba.'));
        }
        host.append(retry);
      }
    } catch (e) { showError(e, host); }
  }

  // business-diagnostics:start
  function businessDiagnostics(data,openTasks){
    const out=[],business=data&&data.business;
    if(!business)return out;
    const keep=(detail,key)=>{detail.dataset.businessTask=key;detail.open=openTasks.has(key);return detail;};
    const seconds=v=>v==null?null:(Math.round(Number(v)*10)/10)+' s';
    const failure=business.failure_details;
    if(failure){
      const panel=node('section',undefined,'panel');panel.dataset.businessFailure=failure.task_id||'job';
      panel.append(node('h4','Diagnóstico de la falla'));
      const facts=node('dl');
      for(const [label,value] of [
        ['Operación',failure.operation_id||business.operation_id],['Paso',failure.step||'No identificado'],
        ['Herramienta',failure.tool||'No registrada'],['Tarea',failure.task_id],
        ['Código',failure.code||'No registrado'],['Descripción',failure.message||errors[failure.code]||'Sin descripción registrada'],
        ['Datos pendientes',failure.pending_count!=null?String(failure.pending_count):null]
      ])if(value!=null&&value!=='')facts.append(node('dt',label),node('dd',String(value)));
      panel.append(facts);
      const invalid=failure.validation_errors||[];
      if(invalid.length){
        panel.append(node('h5','Campos inválidos y reglas de validación'));
        const list=node('ul');
        for(const item of invalid)list.append(node('li','Campo '+(item.path||'/')+' · Regla '+(item.rule||'desconocida')));
        panel.append(list);
      }else panel.append(node('p','No hay campos inválidos registrados para este error.','help'));
      if(failure.coverage&&failure.coverage.total){
        const c=failure.coverage;
        panel.append(node('p','Datos confirmados: '+c.confirmados+' de '+c.total+' ('+Math.round(Number(c.cobertura)*100)+'%). Mínimo para guardar: '+Math.round(Number(c.minimo)*100)+'%.'));
      }
      if((failure.pending||[]).length){
        panel.append(node('h5','Datos pendientes'));
        const list=node('ul');
        for(const item of failure.pending)list.append(node('li',item));
        panel.append(list);
      }
      out.push(panel);
    }
    for(const task of data.tasks||[]){
      const failed=failure&&failure.task_id===task.id;
      const detail=keep(node('details'),task.id);
      detail.append(node('summary',task.tool+' · '+(states[task.state]||task.state)+(failed?' · Paso que falló':'')));
      for(const attempt of task.attempts||[]){
        detail.append(node('p',[
          attempt.number!=null&&'Intento '+attempt.number, attempt.state&&(states[attempt.state]||attempt.state),
          attempt.provider_id&&'Proveedor '+attempt.provider_id, attempt.worker_id&&'Worker '+attempt.worker_id,
          attempt.started_at&&'Inicio '+date(attempt.started_at),
          attempt.finished_at&&'Fin '+date(attempt.finished_at),
          attempt.duration_seconds!=null&&'Duración '+seconds(attempt.duration_seconds),
          attempt.error_code&&'Error '+attempt.error_code
        ].filter(Boolean).join(' · ')));
      }
      if(!(task.attempts||[]).length)detail.append(node('p','Sin intentos registrados.','help'));
      if(failed)detail.append(node('p','La respuesta rechazada del proveedor no se muestra; el diagnóstico indica sus campos y reglas.','help'));
      else if(task.output?.summary)detail.append(node('p',task.output.summary));
      out.push(detail);
    }
    const runs=business.executions||[];
    if(runs.length){
      const history=keep(node('details'),'executions');
      history.append(node('summary','Historial de ejecuciones de la operación '+business.operation_id+' ('+runs.length+')'));
      for(const run of runs){
        const item=node('article');item.dataset.businessExecution=run.id;
        item.append(node('p',[date(run.started_at||run.created_at),states[run.state]||run.state,
          run.duration_seconds!=null&&'Duración '+seconds(run.duration_seconds),
          run.error&&'Código '+run.error,run.current&&'Esta ejecución'].filter(Boolean).join(' · ')));
        if(run.failure_details)item.append(node('p','Falló en '+(run.failure_details.step||'paso no identificado')+
          ' · '+(run.failure_details.tool||'herramienta no registrada')+' · '+(run.failure_details.code||'sin código')));
        for(const task of run.tasks||[])item.append(node('p',task.tool+' · '+(states[task.state]||task.state)+
          ' · '+(task.attempts||[]).length+' intento(s)'+(task.error?' · Error '+task.error:''),'help'));
        history.append(item);
      }
      out.push(history);
    }
    return out;
  }
  // business-diagnostics:end

  // op13-trace:start
  function traceView(trace){
    const out=[],text=v=>v==null||v===''?'—':typeof v==='string'?v:JSON.stringify(v);
    const table=(head,rows)=>{const wrap=node('div',undefined,'trace-scroll'),t=node('table',undefined,'trace-table'),tr=node('tr');
      for(const h of head)tr.append(node('th',h));t.append(tr);
      for(const row of rows){const r=node('tr');for(const cell of row)r.append(node('td',text(cell)));t.append(r);}
      wrap.append(t);return wrap;};
    const fold=(title,...children)=>{const d=node('details');d.append(node('summary',title),...children);return d;};
    out.push(node('h4','Trazabilidad de esta ejecución'));
    out.push(node('p',trace.flujo_interrumpido_en?'Flujo interrumpido en: '+trace.flujo_interrumpido_en:'Flujo completo, sin interrupciones.',trace.flujo_interrumpido_en?'error':'help'));
    if(trace.reintento?.es_reintento)out.push(node('p','Esta ejecución es un reintento: el análisis'+(trace.reintento.borrador_en?' ('+trace.reintento.borrador_en+')':'')+
      (trace.reintento.escritura_en?' y la escritura ('+trace.reintento.escritura_en+')':'')+' se hicieron en un intento anterior; esta corrida verificó.','help'));
    const stages=node('ul');for(const s of trace.etapas||[])stages.append(node('li',(s.ok?'✓ ':'✗ ')+s.etapa));out.push(stages);
    const errs=svc=>(trace.errores||[]).filter(e=>e.servicio===svc).map(e=>e.detalle).join(' · ')||'—';
    const a=trace.agents||{},mcp=trace.business_mcp||{},rb=trace.lectura_business||{},v=trace.vista_business||{},cov=a.cobertura||{};
    out.push(table(['Servicio','Entrada','Salida','Estado','Evidencia','Errores'],[
      ['Agents',a.borrador?'Borrador del modelo':'Sin borrador',(a.decision_manager||'—')+' · '+(a.motivo_decision||'—'),a.estado_job,
        'Cobertura '+text(cov.cobertura)+' ('+text(cov.confirmados)+'/'+text(cov.total)+') · se muestra '+text(a.clasificacion_mostrada),errs('Agents')],
      ['Dispatcher',(trace.dispatcher||[]).length+' pasos',[...new Set((trace.dispatcher||[]).map(t=>t.estado))].join(', '),'—','Tareas e intentos persistidos',errs('Dispatcher')],
      ['B2B','Reenvío a Agents','—','Sin registro propio',trace.b2b,'—'],
      ['Business MCP','business_initialize',mcp.business_initialize,'write_confirmed: '+text(mcp.write_confirmed),text(mcp.respuesta),errs('Business MCP')],
      ['Base de datos','Lectura posterior',rb.disponible?rb.coincidencias+' coincidencias':'Sin lectura posterior',rb.disponible?'Leída por MCP':'—',
        (rb.insumos_activos_leidos||0)+' insumos · '+(rb.proveedores_leidos||0)+' proveedores · '+(rb.composiciones_leidas||0)+' composiciones',errs('Base de datos')],
      ['Business','Vista de progreso',v.texto,v.es_esta_ejecucion===false?'Muestra otra ejecución':'Esta ejecución','—',errs('Business')]]));
    out.push(node('p','Clasificación mostrada: '+text(a.clasificacion_mostrada)+' · esperada por el código: '+text(a.clasificacion_esperada),'help'));
    const lb=trace.base_business||{},pe=lb.prueba_escritura||{},ce=lb.cambios_en_ventana||{};
    const live=[node('p',lb.error?'No se pudo leer Business: '+lb.error:lb.nota||('Escritura comprobada en la base: '+(pe.escritura_confirmada_en_base?'sí':'no')+' · estado actual '+text(lb.estado_actual)),lb.error?'error':'help')];
    if(!lb.error&&!lb.nota){live.push(table(['operacion_comercial','Tipo','Clave','Resultado','Fecha'],(pe.operacion_comercial||[]).map(o=>[o.id,o.tipo,o.clave_idempotencia,o.resultado,o.created_at])));
      live.push(node('p','Cambios durante el job: '+(ce.insumos||[]).length+' insumos, '+(ce.proveedores||[]).length+' proveedores, '+(ce.composicion||[]).length+' líneas de receta. '+(ce.nota||''),'help'));
      live.push(table(['Insumo','Unidad','Activo','Actualizado'],(lb.insumos||[]).map(r=>[r.nombre,r.unidad_medida,r.activo,r.updated_at])));
      live.push(table(['Insumo','Comercio','Precio','Moneda','Activo'],(lb.proveedores||[]).map(r=>[r.recurso_id,r.comercio||r.comercio_id,r.precio_actual,r.moneda,r.activo])));
      live.push(table(['Producto','Insumo','Cantidad','Merma','Activo'],(lb.composicion||[]).map(r=>[r.catalogo_elemento_id,r.recurso_id,r.cantidad,r.porcentaje_merma,r.activo])));}
    out.push(fold('Base de Business ahora',...live));
    const reg=trace.registro||{};
    out.push(fold('Registro de trazabilidad',...(reg.nota?[node('p',reg.nota,'help')]:[]),...((reg.lineas||[]).length?[table(['Hora','Fase','Paso','Herramienta','Estado','Clave','Detalle'],
      reg.lineas.map(l=>[l.created_at,l.phase,l.step,l.tool_name||l.tool_id,l.status,l.clave_idempotencia,text(l.detail).slice(0,300)]))]:[])));
    out.push(fold('Pasos del Dispatcher',table(['#','Paso','Herramienta','Estado','Intentos','Parámetros','Respuesta'],
      (trace.dispatcher||[]).map(t=>[t.posicion,t.paso,t.herramienta,t.estado,(t.intentos||[]).map(i=>i.number+':'+i.state+(i.error_code?' '+i.error_code:'')).join(' '),t.parametros,t.respuesta]))));
    const disc=node('ul');for(const d of rb.discrepancias||[])disc.append(node('li',d));
    out.push(fold('Datos leídos de Business',table(['Tipo','Producto','Insumo / recurso','Comercio','Enviado','Leído','Estado'],
      (rb.filas||[]).map(r=>r.tipo==='proveedor'?[r.tipo,'—',r.insumo,r.comercio_id,r.precio_payload,r.precio_business,r.moneda]
        :r.tipo==='composicion'?[r.tipo,r.producto_id,r.recurso_id,'—',r.cantidad_payload+' / '+text(r.merma_payload),text(r.cantidad_business)+' / '+text(r.merma_business),'—']
        :[r.tipo,r.producto_id,'—','—','—',r.costo_total,r.estado_calculo])),node('h4','Discrepancias'),(rb.discrepancias||[]).length?disc:node('p','Ninguna','help')));
    out.push(fold('Agents: borrador y pendientes',node('pre',text(a.borrador)),node('p','Pendientes: '+text(a.pendientes)),node('p','Diagnóstico: '+text(a.diagnostico_fallo))));
    out.push(fold('Identificadores y ejecuciones',table(['Campo','Valor'],Object.entries(trace.identificadores||{})),
      table(['Ejecución','Estado','Error','Creada'],(trace.ejecuciones||[]).map(r=>[(r.esta?'▶ ':'')+r.id,r.state,r.error_code,r.created_at]))));
    out.push(btn('Descargar JSON',()=>{const blob=new Blob([JSON.stringify(trace,null,2)],{type:'application/json'}),a=document.createElement('a');
      a.href=URL.createObjectURL(blob);a.download='trazabilidad-op13-'+(trace.identificadores?.job_id||'ejecucion')+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);},'quiet'));
    return out;
  }
  // op13-trace:end

  let assessmentSerial=0;
  const outcomeLabels={SATISFIED:'Objetivo satisfecho',PARTIAL:'Resultado parcial',DIVERGENT:'Resultado divergente',INSUFFICIENT_EVIDENCE:'Evidencia insuficiente',NO_MATCH:'Sin coincidencias',TECHNICAL_ERROR:'Error técnico'};
  const reviewLabels={PENDING_REVIEW:'Pendiente de tu revisión',ACCEPTED:'Aceptado por el usuario',REJECTED:'Rechazado por el usuario',NOT_REQUIRED:'No requiere revisión humana'};
  const assessmentPath=id=>'/workspace/executions/'+encodeURIComponent(id)+'/assessment';
  async function assessedResult(id) {
    const dialog=document.querySelector('#result-dialog'),host=document.querySelector('#result-content');
    const sequence=++assessmentSerial;
    if(!dialog.open)dialog.showModal();host.replaceChildren(node('p','Cargando resultado…'));
    let pollTimer, pollInFlight=false, reviewWriting=false, lastData=null;
    let traceData=null,traceRequested=false;
    dialog.addEventListener('close',()=>clearTimeout(pollTimer),{once:true});
    function scheduleAssessment(){
      clearTimeout(pollTimer);
      if(!lastData?.business||!dialog.open||sequence!==assessmentSerial)return;
      pollTimer=setTimeout(async()=>{
        if(sequence!==assessmentSerial||!dialog.open)return;
        if(pollInFlight||reviewWriting){scheduleAssessment();return;}
        pollInFlight=true;
        try{
          const fresh=await request(assessmentPath(id));
          if(sequence===assessmentSerial&&dialog.open&&!reviewWriting&&
             JSON.stringify(fresh.assessment)!==JSON.stringify(lastData))await draw(fresh.assessment);
        }catch(_){/* Keep the last confirmed assessment until the next read. */}
        finally{pollInFlight=false;scheduleAssessment();}
      },6000);
    }
    async function draw(data){
      if(sequence!==assessmentSerial||!dialog.open)return;
      const previousReviewReason=host.querySelector('#result-feedback-reason')?.value;
      const scroll=host.scrollTop;
      const openTasks=new Set(Array.from(host.querySelectorAll('details[open][data-business-task]'),
        detail=>detail.dataset.businessTask));
      lastData=data;
      host.replaceChildren(node('h3',outcomeLabels[data.result_classification]||'Resultado'));
      if(data.business){
        host.append(node('p','Negocio · '+data.business.objective));
        host.append(node('h4','Operación '+data.business.operation_id));
        const overview=node('details');overview.dataset.businessTask='operations';overview.open=openTasks.has('operations');
        overview.append(node('summary','Operaciones del negocio'));
        for(const [operation,entry] of Object.entries(data.business.operations||{})){
          overview.append(node('p',operation+' · '+(states[entry.state]||entry.state||'Pendiente')));
        }
        host.append(overview);
        host.append(...businessDiagnostics(data,openTasks));
        if(data.business.operation_id===13){
          const mount=node('section',undefined,'trace-section');
          const run=btn('Actualizar trazabilidad',async()=>{run.disabled=true;mount.replaceChildren(node('p','Leyendo la trazabilidad…'));
            try{traceData=(await request('/workspace/executions/'+encodeURIComponent(id)+'/trace')).trace;mount.replaceChildren(...traceView(traceData));}
            catch(e){mount.replaceChildren(node('p',e.message,'error'));}finally{run.disabled=false;}},'secondary');
          host.append(run,mount);if(traceData)mount.append(...traceView(traceData));
          else if(!traceRequested){traceRequested=true;run.onclick();}
        }
      }
      scheduleAssessment();
      const details=node('dl');for(const [label,value] of [['Estado técnico',states[data.job_status]||data.job_status],['Clasificación',outcomeLabels[data.result_classification]||'Sin evaluación final'],['Motivo',data.classification_reason],['Decisión del Manager',data.manager_decision||'Sin decisión final'],['Objetivo original',data.objective],['Revisión humana',reviewLabels[data.review_status]],['Revisado por',data.reviewed_by],['Fecha de revisión',data.reviewed_at?date(data.reviewed_at):null],['Motivo de revisión',data.review_reason]])if(value)details.append(node('dt',label),node('dd',value));host.append(details);
      if(data.result_classification==='TECHNICAL_ERROR'){host.append(node('p',data.error_message,'error'),node('p',data.error_code||''),node('p','Esta corrida no se completó. No hay una respuesta final entregada.'));return;}
      if(data.evidence_status==='UNVERIFIED'||data.evidence_status==='SOURCE_REFERENCED')host.append(banner('Resultado informativo no verificado. No implica aprobación ni autorización de publicación.'));
      const payload=data.result;
      if(payload){host.append(node('p',payload.summary||''));
        let videoUrl=null;
        try{const url=new URL(payload.video?.url);if(url.protocol==='https:')videoUrl=url.href;}catch{}
        if(videoUrl){const section=node('section',undefined,'video-result'),player=document.createElement('video'),a=node('a','Abrir video','secondary');
          section.append(node('h4','Video generado'));player.controls=true;player.preload='metadata';player.playsInline=true;player.src=videoUrl;
          a.href=videoUrl;a.target='_blank';a.rel='noopener noreferrer';section.append(player,a);host.append(section);}
        for(const item of payload.items||[]){if(videoUrl&&item.url===videoUrl)continue;const card=node('article',undefined,'panel');card.append(node('h4',item.title||'Resultado'));if(item.description){const detail=node('details'),summary=node('summary','Ver descripción');detail.append(summary,node('p',item.description));card.append(detail);}if(item.published_at)card.append(node('p',date(item.published_at),'help'));try{const url=new URL(item.url);if(['http:','https:'].includes(url.protocol)){const a=node('a','Ver referencia','primary');a.href=url.href;a.target='_blank';a.rel='noopener noreferrer';card.append(a);}}catch{}host.append(card);}
        for(const finding of payload.findings||[])host.append(node('p',finding.text||''));
        for(const warning of payload.warnings||[])host.append(banner(warning));
      }
      if(data.requirements_pending?.length){host.append(node('h4','Requisitos pendientes'));for(const item of data.requirements_pending)host.append(node('p',item));}
      if(data.evidence?.length){host.append(node('h4','Fuentes y evidencias'));for(const source of data.evidence){try{const url=new URL(source.url);if(!['http:','https:'].includes(url.protocol))continue;const a=link(source.title||url.hostname,url.href);a.target='_blank';a.rel='noopener noreferrer';host.append(a);}catch{}}}
      if(data.result_classification==='NO_MATCH'){
        host.append(node('p','No encontramos coincidencias para los criterios de esta tarea.'));
        if(data.task_id)host.append(link('Modificar tarea','/agents/'+encodeURIComponent(data.agent_id)+'/tasks/'+data.task_id+'/edit','secondary'));
        if(data.task_id){const remove=btn('Eliminar tarea',async()=>{if(!window.confirm('¿Eliminar esta tarea y deshabilitar sus programaciones? El historial se conservará.'))return;remove.disabled=true;try{await request('/workspace/executions/'+encodeURIComponent(id)+'/remove-no-match-task',{method:'POST',body:JSON.stringify({confirm:true})});remove.replaceWith(node('p','Tarea eliminada. El historial se conserva.'));}catch(e){notify(e.data?.error==='task_has_active_executions'?'Hay otras ejecuciones activas de esta tarea. Esperá a que terminen.':e.message);remove.disabled=false;}},'secondary');host.append(remove);}
      }
      if(data.job_status==='REVIEWING'&&data.evidence_status==='VERIFIED')host.append(btn('Revisión de evidencia',()=>{dialog.close();reviewResult(id);},'quiet'));
      if(['PARTIAL','DIVERGENT','INSUFFICIENT_EVIDENCE'].includes(data.result_classification))host.append(btn('Actualizar revisión',async()=>{try{const fresh=await request(assessmentPath(id));await draw(fresh.assessment);}catch(e){notify(e.message);}},'quiet'));
      if(data.review_required&&data.review_status==='PENDING_REVIEW'){
        const reason=field(host,'Motivo del rechazo (opcional)','result-feedback-reason','text','',{maxLength:1000}),actions=node('div',undefined,'review-actions'),error=node('p',undefined,'error');error.setAttribute('role','status');
        if(previousReviewReason!=null)reason.value=previousReviewReason;
        async function submit(decision){reviewWriting=true;actions.querySelectorAll('button').forEach(b=>b.disabled=true);
          try{const response=await request(assessmentPath(id),{method:'POST',body:JSON.stringify({result_id:data.result_id,decision,reason:decision==='REJECTED'?reason.value:''})});await draw({...data,...response.assessment});for(const row of root.querySelectorAll('tbody tr'))if(row.firstElementChild?.textContent===id){const label=row.lastElementChild?.querySelector('small');if(label)label.textContent=reviewLabels[response.assessment.review_status]||'';}notify('Revisión guardada.');}
          catch(e){error.textContent=e.data?.error==='result_feedback_conflict'?'Este resultado ya fue revisado desde otra sesión. Actualizá el estado.':e.message;actions.querySelectorAll('button').forEach(b=>b.disabled=false);}
          finally{reviewWriting=false;scheduleAssessment();}
        }
        actions.append(btn('Aceptar resultado',()=>submit('ACCEPTED'),'primary'),btn('Rechazar resultado',()=>submit('REJECTED'),'secondary'));host.append(actions,error);
      }
      host.scrollTop=scroll;
    }
    try{const data=await request(assessmentPath(id));await draw(data.assessment);}catch(e){if(sequence===assessmentSerial&&dialog.open)showError(e,host);}
  }
  async function reviewResult(id) {
    const dialog = document.querySelector('#result-dialog');
    const host = document.querySelector('#result-content');
    host.replaceChildren(node('p', 'Cargando revisión…'));
    dialog.showModal();
    try {
      const data = await api('/jobs/' + encodeURIComponent(id) + '/review');
      const report = data.review;
      host.replaceChildren(node('h3', 'Resultado en revisión'));
      const payload = data.result || {};
      host.append(node('p', payload.summary || 'Sin resumen disponible.'));
      if (Array.isArray(payload.findings) && payload.findings.length) {
        const findings = node('ul');
        payload.findings.forEach(f => findings.append(node('li', f.text || JSON.stringify(f))));
        host.append(node('h4', 'Hallazgos'), findings);
      }
      if (Array.isArray(payload.warnings)) payload.warnings.forEach(w => host.append(banner(w)));
      host.append(node('h4', 'Informe del verificador'));
      const status = node('p', 'Estructura: ' +
        (report.report.structurally_valid ? 'válida' : 'inválida') +
        ' · Evidencia: ' + report.evidence_status +
        ' · Aprobación: ' + (report.ready_for_approval ? 'permitida' : 'bloqueada'));
      host.append(status);
      if (report.report.reason_codes.length)
        host.append(node('p', 'Observaciones: ' + report.report.reason_codes.join(', ')));
      const actions = node('div', undefined, 'review-actions');
      const reason = field(host, 'Motivo (código en mayúsculas, sin espacios)',
        'review-reason', 'text', 'RESULTADO_NO_VERIFICADO',
        {maxLength: 80});
      reason.pattern = '[A-Z0-9_]+';
      const submit = async (decision) => {
        if (!window.confirm('¿Confirmás la decisión ' + decision + '? Esta acción cambia el estado del trabajo.'))
          return;
        const code = reason.value.trim();
        if (decision !== 'APPROVED' && !/^[A-Z0-9_]{1,80}$/.test(code)) {
          notify('Ingresá un motivo válido, por ejemplo RESULTADO_NO_VERIFICADO.');
          return;
        }
        actions.querySelectorAll('button').forEach(b => b.disabled = true);
        try {
          await api('/jobs/' + encodeURIComponent(id) + '/review', {
            method: 'POST',
            body: JSON.stringify({
              decision, reason_codes: decision === 'APPROVED' ? [] : [code],
              expected_revision: report.revision
            })
          });
          dialog.close();
          notify('Decisión registrada: ' + decision + '. Actualizá el historial.');
          window.location.reload();
        } catch (e) {
          notify(e.message || 'No se pudo registrar la revisión.');
          actions.querySelectorAll('button').forEach(b => b.disabled = false);
        }
      };
      actions.append(
        btn('Solicitar corrección', () => submit('CORRECTION_REQUIRED'), 'secondary'),
        btn('Rechazar', () => submit('REJECTED'), 'secondary'),
        btn('Aprobar', () => submit('APPROVED'), 'primary')
      );
      actions.lastChild.disabled = !report.ready_for_approval;
      host.append(actions);
    } catch (e) {
      showError(e, host);
    }
  }
  async function result(id, admin = false) {
    const dialog = document.querySelector('#result-dialog'),
      host = document.querySelector('#result-content');
    host.replaceChildren(node('p', 'Cargando resultado…'));
    dialog.showModal();
    try {
      const data = await api((admin ? '/admin' : '') + '/jobs/' + id + '/result');
      host.replaceChildren(node('p', data.result.summary));
      if (data.evidence_status === 'UNVERIFIED') host.prepend(banner(
        'Resultado informativo no verificado. No implica aprobación ni autorización de publicación.'));
      const list = node('ul');
      data.result.findings.forEach(f => list.append(node('li', f.text)));
      host.append(list, node('h3', 'Fuentes'));
      data.result.sources.forEach(s => {
        try {
          const url = new URL(s.url);
          if (!['https:', 'http:'].includes(url.protocol)) return;
          const a = node('a', s.title);
          a.href = url.href;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          const p = node('p');
          p.append(a);
          host.append(p);
        } catch {}
      });
      data.result.warnings.forEach(w => host.append(banner(w)));
    } catch (e) {
      showError(e, host);
    }
  }

  const integrationErrors = {
    integration_not_configured: 'Guardá una configuración válida antes de activar.',
    integration_encryption_unavailable: 'Falta la clave maestra de cifrado o no permite abrir la credencial guardada.',
    invalid_credential: 'Ingresá una credencial válida, sin espacios.',
    credential_required: 'Ingresá la credencial del proveedor.',
    wrong_credential_system: 'El token de clientes DPIA Agents no sirve como credencial de este proveedor.',
    invalid_provider_url: 'La URL debe usar HTTPS y un host permitido por el servidor.',
    invalid_model: 'El identificador del modelo no es válido.',
    model_not_configured: 'El modelo debe estar autorizado en la configuración del servidor.',
    invalid_credentials: 'Credenciales inválidas, vencidas o revocadas.',
    insufficient_permissions: 'Permisos insuficientes para utilizar el proveedor.',
    provider_resource_unavailable: 'El modelo o recurso no está disponible para esta cuenta.',
    provider_invalid_response: 'El proveedor devolvió una respuesta que no cumple el contrato.',
    provider_timeout: 'La conexión superó el tiempo de espera.',
    provider_unavailable: 'No se pudo conectar con el proveedor.',
    provider_rate_limited: 'El proveedor limitó las solicitudes. Reintentá más tarde.',
    worker_unavailable: 'Worker no disponible. Revisá su proceso y su última señal.',
    adapter_not_implemented: 'El adaptador requerido no está implementado.',
    integration_disabled: 'La integración está desactivada.',
    provider_not_authorized: 'El proveedor no está disponible para este agente.',
    tool_not_authorized: 'El agente no tiene esta herramienta.',
    agent_budget_exceeded: 'La duración o la extensión solicitadas superan el máximo disponible para este agente.',
    cost_confirmation_required: 'La búsqueda requiere confirmación explícita del posible costo.',
    revision_conflict: 'La configuración cambió. Actualizá los datos antes de repetir la acción.'
  };
  Object.assign(errors, integrationErrors);
  Object.assign(errors,{
    mcp_oauth_callback_not_configured:'El callback OAuth no está configurado. Consultá al administrador.',
    mcp_oauth_not_connected:'Conectá tu cuenta con el proveedor antes de descubrir herramientas.',
    mcp_oauth_reconnect_required:'La autorización venció o no pudo renovarse. Volvé a conectar.',
    mcp_oauth_client_configuration_required:'Este proveedor requiere configurar un cliente OAuth previamente.',
    mcp_oauth_resource_metadata_invalid:'No se pudieron validar los metadatos OAuth del servidor.',
    mcp_oauth_registration_failed:'El proveedor no pudo registrar el cliente OAuth.',
    mcp_oauth_access_denied:'No autorizaste la conexión. Podés volver a conectarla cuando quieras.',
    mcp_oauth_authorization_expired:'La solicitud de autorización venció. Volvé a conectar.',
    mcp_oauth_token_exchange_failed:'El proveedor no confirmó la autorización. Volvé a conectar.',
    mcp_oauth_pkce_required:'El proveedor no anuncia soporte PKCE S256.',
    mcp_oauth_endpoint_origin_mismatch:'Los endpoints OAuth no pertenecen al emisor autorizado.',
    mcp_oauth_transport_error:'No se pudo contactar al proveedor OAuth. Reintentá la conexión.'
  });

  async function mcpSection(){
    const section=node('section',undefined,'panel'),list=node('div'),formHost=node('div'),status=node('p',undefined,'help');
    status.setAttribute('role','status');section.id='mcp-servers';
    section.append(node('h2','Servidores MCP'),node('p','Catálogo central de herramientas MCP. Los agentes utilizan las herramientas de bajo riesgo habilitadas según las políticas del motor. Descubrir no ejecuta herramientas.','help'),btn('Agregar servidor MCP',()=>edit()),status,formHost,list);root.append(section);
    const action=(path,method,body)=>api('/mcp'+path,{method,body:JSON.stringify(body),headers:{'X-DPIA-Action':'manage-mcp'}});
    let cursor=null,busy=false;
    const more=btn('Cargar más servidores',()=>load(false));section.append(more);
    async function run(fn, onConflict) {
      if (busy) return;
      busy = true;
      const controls = 'button, input[role="switch"]';
      section.setAttribute('aria-busy', 'true');
      section.querySelectorAll(controls).forEach(control => control.disabled = true);
      status.className = 'help';
      status.textContent = 'Procesando…';
      try {
        await fn();
        await load();
        status.textContent = 'Cambio confirmado.';
      } catch (error) {
        status.className = 'error';
        status.textContent = error.message;
        if (error.data?.error === 'revision_conflict') {
          onConflict?.();
          try {
            await load();
            status.textContent = 'La configuración cambió. Se actualizó el catálogo. Revisá los datos antes de repetir la acción.';
          } catch (refreshError) {
            status.textContent += ' ' + refreshError.message;
          }
        }
      } finally {
        busy = false;
        section.removeAttribute('aria-busy');
        section.querySelectorAll(controls).forEach(control => control.disabled = false);
      }
    }
    async function load(reset=true){
      const after = reset ? null : cursor;
      const data = await api('/mcp/servers?limit=25'+(after?'&after='+encodeURIComponent(after):''));
      if (reset) list.replaceChildren();
      if(!data.items.length&&!after)list.append(node('p','No hay servidores MCP registrados.','help'));
      for(const server of data.items){const card=node('article',undefined,'mcp-server agent-card'),actions=node('div',undefined,'agent-actions');card.dataset.mcpServer=server.id;
        card.append(node('h3',server.name),node('p',server.description||'Sin descripción'),node('p',server.endpoint_url,'help'),node('p',(server.enabled?'Activo':'Pausado')+' · '+server.last_health_status+' · '+(server.last_error_code||'Sin errores')+' · Revisión '+server.revision));
        card.append(node('p','Última comprobación: '+date(server.last_checked_at),'help'));
        const toggle=document.createElement('input'),label=node('label');
        toggle.type='checkbox';toggle.setAttribute('role','switch');toggle.checked=server.enabled;
        toggle.setAttribute('aria-label','Activar / Desactivar MCP '+server.name);
        toggle.addEventListener('change',()=>{const enabled=toggle.checked;toggle.checked=server.enabled;run(()=>action('/servers/'+server.id+'/status','PATCH',{expected_revision:server.revision,enabled}));});
        label.append(toggle,node('span','Activar / Desactivar MCP'));card.append(label);
        if(server.auth_type==='oauth'){
          const state=node('p','Consultando conexión OAuth…','help');state.setAttribute('role','status');card.append(state);
          try{const value=await api('/mcp/servers/'+server.id+'/oauth/status');state.textContent=({DISCONNECTED:'No conectado',CONNECTING:'Conectando',CONNECTED:'Conectado',REFRESHING:'Conectando',ERROR:'Error'})[value.status]||'Error';if(value.error_code)state.textContent+=' · '+(errors[value.error_code]||'Volvé a conectar con el proveedor.');}catch(e){state.textContent=e.message;}
          actions.append(btn('Conectar con proveedor',()=>run(async()=>{const result=await action('/servers/'+server.id+'/oauth/authorize','POST',{});window.location.assign(result.authorization_url);})),btn('Desconectar',()=>run(()=>action('/servers/'+server.id+'/oauth/disconnect','POST',{}))));
        }
        actions.append(btn('Editar configuración',()=>edit(server)),btn('Probar conexión',()=>run(()=>action('/servers/'+server.id+'/test','POST',{expected_revision:server.revision}))),btn('Descubrir herramientas',()=>run(()=>action('/servers/'+server.id+'/discover','POST',{expected_revision:server.revision}))),btn('Eliminar MCP',()=>{if(window.confirm('¿Eliminar este servidor MCP? Se revocarán sus herramientas y se conservará el historial.'))run(()=>action('/servers/'+server.id,'DELETE',{expected_revision:server.revision,confirm:true}));},'agent-delete'));
        card.append(actions);const details=node('details'),summary=node('summary','Herramientas y permisos'),host=node('div');details.append(summary,host);card.append(details);list.append(card);
        details.addEventListener('toggle',async()=>{if(!details.open)return;host.replaceChildren(node('p','Cargando herramientas…'));try{const data=await api('/mcp/servers/'+server.id+'/tools');host.replaceChildren();
          const canApprove=context.session.scopes.includes('mcp:approve');
          const saveAll=(field,value,description)=>{
            if(!window.confirm(server.name+' · '+data.items.length+' herramientas. '+description+
              ' El cambio se aplica a todos los agentes, incluidos los de B2B. Las herramientas LOW habilitadas pueden ejecutarse automáticamente, incluso las de escritura. ¿Guardar?'))return;
            run(()=>action('/servers/'+server.id+'/tools','PATCH',{expected_revision:data.catalog_version,[field]:value}));
          };
          function bulkCheck(title,field,on,off){
            const label=node('label'),check=document.createElement('input');
            check.type='checkbox';
            const reset=()=>{
              check.checked=data.items.every(item=>item[field]===on);
              check.indeterminate=!check.checked&&!data.items.every(item=>item[field]===off);
            };
            reset();
            check.disabled=field==='risk_level'&&!canApprove;
            check.addEventListener('change',()=>{
              const value=check.checked?on:off;
              reset();
              if(!busy)saveAll(field,value,field==='enabled'?(value?'Habilitar todas.':'Deshabilitar todas.'):'Cambiar todas a '+value+'.');
            });
            label.append(check,node('span',title));
            return label;
          }
          if(data.items.length){
            const bulk=node('section',undefined,'panel');
            bulk.append(node('h4','Todas las herramientas de este servidor'),
              bulkCheck('Habilitar todas · desmarcar para deshabilitar todas','enabled',true,false),
              bulkCheck('Todas en LOW · desmarcar para poner todas en HIGH','risk_level','LOW','HIGH'),
              node('p','Una marca parcial indica valores mixtos. Cada casilla guarda solo su ajuste tras confirmar. Afecta a todos los agentes, incluidos los de B2B que pasan por Dispatcher.','help'));
            host.append(bulk);
          }
          for(const tool of data.items){const row=node('section',undefined,'panel'),risk=document.createElement('select');['LOW','MEDIUM','HIGH','CRITICAL'].forEach(value=>{const option=node('option',value);option.value=value;risk.append(option);});risk.value=tool.risk_level;risk.setAttribute('aria-label','Nivel de riesgo de '+tool.tool_name);risk.disabled=!context.session.scopes.includes('mcp:approve');
            const save=(enabled,risk_level)=>run(()=>action('/tools/'+tool.id,'PATCH',{expected_revision:data.catalog_version,enabled,risk_level}));
            row.append(node('h4',tool.tool_name),node('p',tool.description||'Sin descripción'),node('code',tool.catalog_id),risk);
            if(canApprove)row.append(btn('Guardar riesgo',()=>{
              if(risk.value===tool.risk_level)return;
              if(window.confirm('¿Guardar '+risk.value+' para '+tool.tool_name+' en todos los agentes? Las herramientas LOW habilitadas pueden ejecutarse automáticamente.'))save(tool.enabled,risk.value);
            }));
            row.append(btn(tool.enabled?'Deshabilitar herramienta':'Habilitar herramienta',()=>{
              if(risk.value!==tool.risk_level){window.alert('Guardá el riesgo o restaurá el valor anterior antes de cambiar la habilitación.');return;}
              if(!tool.enabled&&!window.confirm('¿Habilitar '+tool.tool_name+' con riesgo '+tool.risk_level+' para todos los agentes?'))return;
              save(!tool.enabled,tool.risk_level);
            }));
            host.append(row);
          }
          if(!data.items.length)host.append(node('p','No hay herramientas descubiertas.'));
        }catch(e){host.replaceChildren(node('p',e.message,'error'));}});
      }cursor=data.next_cursor;more.hidden=!cursor;
    }
    function edit(server=null){
      const form=node('form',undefined,'panel'),grid=node('div',undefined,'form-grid');form.append(node('h3',server?'Editar servidor MCP':'Agregar servidor MCP'),grid);
      const name=field(grid,'Nombre MCP','mcp-name','text',server?.name,{required:true,maxLength:150}),description=field(grid,'Descripción MCP','mcp-description','textarea',server?.description,{maxLength:4000}),url=field(grid,'URL HTTPS del MCP','mcp-url','url',server?.endpoint_url,{required:true,maxLength:2048}),auth=field(grid,'Autenticación MCP','mcp-auth','select',server?.auth_type||'none',{values:['none','bearer','header','oauth']}),credential=field(grid,'Credencial MCP (vacía conserva la actual)','mcp-credential','password','',{maxLength:8192,autocomplete:'new-password'}),timeout=field(grid,'Timeout MCP (segundos)','mcp-timeout','number',server?.timeout_seconds||15,{min:1,max:120,required:true}),priority=field(grid,'Prioridad MCP','mcp-priority','number',server?.priority??100,{min:-32768,max:32767,required:true});
      const oauthState=node('p',server?'Consultando conexión OAuth…':'No conectado','help'),connect=btn('Conectar con proveedor',()=>{connectRequested=true;form.requestSubmit();});let connectRequested=false;
      const updateAuth=()=>{const oauth=auth.value==='oauth';credential.parentElement.hidden=oauth;credential.disabled=oauth;connect.hidden=!oauth;oauthState.hidden=!oauth;};auth.addEventListener('change',updateAuth);form.append(oauthState,connect);updateAuth();
      if(server?.auth_type==='oauth')api('/mcp/servers/'+server.id+'/oauth/status').then(value=>{oauthState.textContent=({DISCONNECTED:'No conectado',CONNECTING:'Conectando',CONNECTED:'Conectado',REFRESHING:'Conectando',ERROR:'Error'})[value.status]||'Error';}).catch(e=>{oauthState.textContent=e.message;});
      const template=field(grid,'Plantillas JSON por herramienta (nombre MCP → argumentos)','mcp-template','textarea',JSON.stringify(server?.connection_template || {},null,2),{maxLength:65536});
      template.parentElement.className='full';
      form.append(node('p','Se guarda pausado. El registro prueba la conexión y descubre herramientas, sin invocarlas. Autenticación header utiliza X-API-Key.','help'));const save=node('button','Guardar MCP','primary');save.type='submit';form.append(save,btn('Cancelar',()=>formHost.replaceChildren()));
      form.onsubmit=event=>{event.preventDefault();const body={name:name.value,description:description.value,endpoint_url:url.value,transport:'streamable_http',auth_type:auth.value,enabled:false,timeout_seconds:Number(timeout.value),priority:Number(priority.value)};
        if(auth.value!=='oauth'&&credential.value)body.credential=auth.value==='header'?{name:'X-API-Key',value:credential.value}:credential.value;
        try { body.connection_template=JSON.parse(template.value); if(!body.connection_template || Array.isArray(body.connection_template) || typeof body.connection_template!=='object' || Object.values(body.connection_template).some(v=>!v || Array.isArray(v) || typeof v!=='object')) throw Error(); }
        catch (_) { status.textContent='La plantilla debe ser un objeto JSON que asocie nombres de herramientas con objetos de argumentos.'; status.className='error'; return; }
        if(server)body.expected_revision=server.revision;
        run(async()=>{const saved=await action('/servers'+(server?'/'+server.id:''),server?'PATCH':'POST',body);credential.value='';if(auth.value==='oauth'&&connectRequested){const result=await action('/servers/'+saved.server.id+'/oauth/authorize','POST',{});window.location.assign(result.authorization_url);}formHost.replaceChildren();}, () => formHost.replaceChildren());};formHost.replaceChildren(form);name.focus();
    }
    await load();
  }
  async function ownProviderAccess() {
    const panel=node('section',undefined,'panel');panel.append(node('h2','Acceso de mis agentes'),node('p','El acceso es automático. Podés quitarlo por agente y proveedor.'));root.append(panel);
    for(const [provider,label] of [['openai','OpenAI'],['dpia-scraper','DPIA Scraper']]){
      try{
        const data=await api('/integrations/'+provider+'/agents');
        const group=node('section');group.append(node('h3',label));panel.append(group);
        for(const agent of data.items){
          const row=node('div'),description=node('p'),control=btn('',null,'quiet');
          const draw=()=>{description.textContent=agent.name+' · '+agent.id.slice(0,8)+' · '+(agent.access_revoked?'Acceso quitado':agent.authorized?'Acceso automático':'Acceso automático cuando el servicio esté disponible');control.textContent=agent.access_revoked?'Restablecer acceso':'Quitar acceso';};
          control.onclick=async()=>{control.disabled=true;try{await api('/integrations/'+provider+'/agents/'+agent.id,{method:'PUT',headers:{'X-DPIA-Action':'manage-integrations'},body:JSON.stringify({authorized:agent.access_revoked,expected_revision:data.integration_revision})});agent.access_revoked=!agent.access_revoked;agent.authorized=!agent.access_revoked&&data.provider_available;draw();}catch(e){notify(e.message);}finally{control.disabled=false;}};
          draw();row.append(description,control);group.append(row);
        }
      }catch(e){showError(e,panel);}
    }
  }

  async function restProvidersSection(){
    const section=node('section',undefined,'panel'),list=node('div',undefined,'cards'),formHost=node('div'),resultHost=node('div'),status=node('p',undefined,'help');
    section.id='rest-providers';status.setAttribute('role','status');section.append(node('h2','Proveedores API REST'),node('p','Conexiones con API Key. El catálogo lo define cada adaptador; no se descubren endpoints automáticamente.','help'),btn('Agregar proveedor',()=>edit()),status,formHost,list,resultHost);root.append(section);
    let adapters=[],busy=false;
    const call=(path,method='GET',body)=>api('/rest/providers'+path,{method,...(body!==undefined?{body:JSON.stringify(body),headers:{'X-DPIA-Action':'manage-rest-providers'}}:{})});
    const messages={rest_storage_not_initialized:'Falta aplicar la migración de proveedores REST. Consultá al administrador.',rest_unauthorized:'API Key inválida o vencida.',rest_forbidden:'La API Key no tiene permiso para esta operación.',rest_rate_limited:'El proveedor limitó las consultas. Intentá más tarde.',rest_upstream_error:'El proveedor está temporalmente fuera de servicio.',rest_timeout:'El proveedor no respondió dentro del tiempo configurado.',rest_transport_error:'No se pudo contactar al proveedor.',rest_provider_not_ready:'Primero guardá una API Key y probá la conexión.',rest_credential_required:'Guardá una API Key antes de probar la conexión.',rest_credential_origin_changed:'Cambiaste el dominio. Reemplazá la API Key para autorizar su uso allí.',rest_invalid_url:'Ingresá una URL base HTTPS pública, sin rutas ni parámetros.',rest_redirect_blocked:'El proveedor intentó redirigir la consulta; no se envió la clave a otro destino.'};
    Object.assign(errors,messages);
    async function run(fn){if(busy)return;busy=true;status.textContent='Procesando…';section.setAttribute('aria-busy','true');section.querySelectorAll('button, input[role="switch"]').forEach(b=>b.disabled=true);
      try{const data=await fn();await load();status.textContent=data?.success===false?(messages[data.provider.error_code]||data.provider.error_code):'Cambio confirmado.';status.className=data?.success===false?'error':'help';}
      catch(e){status.textContent=e.message;status.className='error';}
      finally{busy=false;section.removeAttribute('aria-busy');section.querySelectorAll('button, input[role="switch"]').forEach(b=>b.disabled=false);}}
    async function load(){const data=await call('');adapters=data.adapters;list.replaceChildren();
      if(!data.items.length)list.append(node('p','No hay proveedores REST configurados.'));
      for(const provider of data.items){const card=node('article',undefined,'agent-card'),actions=node('div',undefined,'agent-actions');card.dataset.restProvider=provider.id;
        card.append(node('h3',provider.name),node('p',provider.description||'Sin descripción'),node('p',provider.base_url,'help'),node('p',provider.auth_header+' · '+(provider.has_credential?'API Key guardada':'Sin API Key'),'help'),node('p',(provider.enabled?'Habilitado':'Deshabilitado')+' · '+({UNKNOWN:'Sin comprobar',HEALTHY:'Conectado',ERROR:'Error',DISCONNECTED:'Desconectado'}[provider.health]||provider.health)),node('p','Última comprobación: '+date(provider.checked_at),'help'));
        if(provider.error_code)card.append(node('p',messages[provider.error_code]||provider.error_code,'error'));
        if(provider.has_credential&&!provider.credential_bound)card.append(node('p',messages.rest_credential_origin_changed,'error'));
        const label=node('label',undefined,'integration-toggle'),toggle=node('input');
        toggle.type='checkbox';toggle.setAttribute('role','switch');toggle.checked=provider.enabled;toggle.disabled=busy;
        toggle.setAttribute('aria-label','Activar / Desactivar API '+provider.name);
        toggle.onchange=()=>{const enabled=toggle.checked;toggle.checked=provider.enabled;run(()=>call('/'+provider.id+'/status','PATCH',{expected_revision:provider.revision,enabled}));};
        label.append(toggle,node('span','Activar / Desactivar API'));card.append(label);
        actions.append(btn('Editar proveedor / API Key',()=>edit(provider)),btn('Probar conexión',()=>run(()=>call('/'+provider.id+'/test','POST',{expected_revision:provider.revision}))),btn('Desconectar y quitar API Key',()=>{if(confirm('¿Desconectar y eliminar la API Key guardada? No se elimina la clave en el sitio del proveedor.'))run(()=>call('/'+provider.id+'/disconnect','POST',{expected_revision:provider.revision}));}));card.append(actions);
        if(provider.adapter==='heygen'){
          const diagnostic=node('div'),language=field(diagnostic,'Idioma para comprobar recursos','rest-video-language-'+provider.id,'text','es');
          const specific=node('details');specific.append(node('summary','Validar identificadores específicos'));const inputs=node('div');specific.append(inputs);diagnostic.append(specific);
          const avatarId=field(inputs,'ID de presentador','resource-avatar-'+provider.id,'text','',{maxLength:160}),voiceId=field(inputs,'ID de voz','resource-voice-'+provider.id,'text','',{maxLength:160});
          const check=btn('Comprobar recursos de video',async()=>{check.disabled=true;try{const data=await call('/'+provider.id+'/video-resources','POST',{language:language.value.trim(),avatar_id:avatarId.value.trim(),voice_id:voiceId.value.trim()});diagnostic.querySelector('[role=status]').textContent=resourceSummary(data)+' Avatares: '+data.avatars.length+'. Voces: '+data.voices.length+'.';}catch(e){diagnostic.querySelector('[role=status]').textContent=e.message;}finally{check.disabled=false;}});
          const result=node('p');result.setAttribute('role','status');diagnostic.append(check,result);card.append(diagnostic);
        }
        const details=node('details'),host=node('div');details.append(node('summary','Endpoints soportados'),host);card.append(details);
        details.addEventListener('toggle',async()=>{if(!details.open)return;host.replaceChildren(node('p','Consultando catálogo…'));try{const catalog=await call('/'+provider.id+'/operations');host.replaceChildren();for(const operation of catalog.items){const row=node('section');row.append(node('strong',operation.label),node('p',operation.method+' '+operation.path,'help'));const documentation=link('Documentación oficial',operation.documentation);delete documentation.dataset.nav;documentation.target='_blank';documentation.rel='noopener noreferrer';row.append(documentation);
          if(operation.available)row.append(btn('Consultar '+operation.label.toLowerCase(),()=>run(async()=>{const result=await call('/'+provider.id+'/read/'+operation.id,'POST',{});const output=node('pre',JSON.stringify(result.data,null,2));resultHost.replaceChildren(node('h3',operation.label),output);return result;})));
          else row.append(node('p','Envío no habilitado en esta etapa.','help'));host.append(row);}}catch(e){host.replaceChildren(node('p',e.message,'error'));}});list.append(card);
      }
    }
    function edit(provider=null){if(!adapters.length){status.textContent='No se pudo cargar el catálogo REST. Actualizá la página después de configurar el servicio.';return;}const form=node('form',undefined,'panel'),grid=node('div',undefined,'form-grid');form.append(node('h3',provider?'Editar proveedor REST':'Agregar proveedor REST'),grid);
      const kind=field(grid,'Adaptador REST','rest-adapter','select',provider?.adapter||'heygen',{values:adapters.map(a=>a.id)});kind.disabled=Boolean(provider);
      const initial=adapters.find(a=>a.id===kind.value)||adapters[0],name=field(grid,'Nombre del proveedor REST','rest-name','text',provider?.name||initial.name,{required:true,maxLength:150}),description=field(grid,'Descripción del proveedor REST','rest-description','textarea',provider?.description||'',{maxLength:4000}),url=field(grid,'URL base HTTPS REST','rest-url','url',provider?.base_url||initial.base_url,{required:true,maxLength:2048}),key=field(grid,'API Key (vacía conserva la actual)','rest-key','password','',{maxLength:8192,autocomplete:'new-password'}),timeout=field(grid,'Timeout REST (segundos)','rest-timeout','number',provider?.timeout_seconds||15,{min:1,max:120,required:true});
      form.append(node('p','Autenticación: '+initial.auth_header+'. Se guarda deshabilitado; probá la conexión antes de habilitarlo. Si cambiás de dominio, reemplazá la clave para autorizar su uso.','help'));
      const save=node('button','Guardar proveedor','primary');save.type='submit';form.append(save,btn('Cancelar',()=>{key.value='';formHost.replaceChildren();}));
      form.onsubmit=event=>{event.preventDefault();const body={adapter:kind.value,name:name.value,description:description.value,base_url:url.value,timeout_seconds:Number(timeout.value),...(provider?{expected_revision:provider.revision}:{})};if(key.value)body.credential=key.value;key.value='';run(async()=>{const saved=await call(provider?'/'+provider.id:'',provider?'PATCH':'POST',body);delete body.credential;formHost.replaceChildren();return saved;});};formHost.replaceChildren(form);name.focus();
    }
    try{await load();}catch(e){status.textContent=e.message;status.className='error';}
  }

  async function integrationsPage(providersOnly = false) {
    heading('Integraciones', undefined, link('Volver a Configuración', '/settings', 'quiet'));
    if (!providersOnly) {
      const dev = node('section', undefined, 'panel');
      const portalLink = link('Abrir portal API', '/developers');
      delete portalLink.dataset.nav; // Standalone Flask page, outside the workspace router.
      dev.append(node('h2', 'API / Desarrolladores'), node('p', 'Endpoints, clientes API y permisos.'), portalLink);
      root.append(dev);
      if(context.session.mcp_manage)await mcpSection();
      if(context.session.scopes.includes('rest:read')&&context.session.mcp_manage)await restProvidersSection();
    }
    if (!context.session.admin) {
      await ownProviderAccess();
      root.append(banner('Las credenciales y la configuración global son administradas por DPIA.'));
      return;
    }
    const data = await api('/integrations');
    const engines = node('section', undefined, 'panel'), search = node('section', undefined, 'panel');
    const engineCards = node('div', undefined, 'cards'), searchCards = node('div', undefined, 'cards');
    engines.append(node('h2', 'Motores de razonamiento'), engineCards);
    search.append(node('h2', 'Herramientas de búsqueda'), searchCards);
    root.append(engines, search);
    const operation = (id, action, body, method = 'POST', extraHeaders = {}) => api('/integrations/' + id + action, {
      method, body: JSON.stringify(body), headers: {'X-DPIA-Action': 'manage-integrations', ...extraHeaders}
    });
    // Reasoning engine cards (openai/codex) are mutually exclusive: enabling one
    // automatically disables the other on the backend. Keep both cards in sync.
    const engineRefreshers = {};
    for (const initial of data.items) {
      let state = initial, busy = false;
      const card = node('article', undefined, 'agent-card integration-card');
      card.dataset.provider = initial.id;
      (['openai', 'codex'].includes(initial.id) ? engineCards : searchCards).append(card);
      const title = initial.id === 'openai' ? 'OpenAI' : initial.id === 'codex' ? 'OpenAI Codex' : 'DPIA Scraper';
      async function refresh() {
        const latest = (await api('/integrations/' + initial.id + '/health')).integration;
        if (latest.revision >= state.revision) state = latest;
        draw();
      }
      if (initial.id === 'openai' || initial.id === 'codex') engineRefreshers[initial.id] = refresh;
      async function act(action) {
        if (busy) return;
        busy = true; draw();
        try {
          const result = await operation(state.id, '/' + action, {expected_revision: state.revision});
          state = result.integration;
          if (result.error) notify(integrationErrors[result.error] || 'La verificación falló.');
          else notify(action === 'disable' ? 'Integración desactivada. Las llamadas ya iniciadas podrán finalizar.' :
            action === 'enable' ? 'Integración activada.' : 'Verificación completada sin ejecutar tareas.');
          // Enabling a reasoning engine (OpenAI or Codex) automatically disables
          // the other one server-side; reflect that on the counterpart card too.
          if (!result.error && action === 'enable' && (state.id === 'openai' || state.id === 'codex')) {
            const counterpart = state.id === 'openai' ? 'codex' : 'openai';
            if (engineRefreshers[counterpart]) engineRefreshers[counterpart]().catch(() => {});
          }
        } catch (e) {
          if (e.data?.integration) state = e.data.integration;
          notify(e.message);
        } finally {
          busy = false; draw();
        }
      }
      function draw() {
        card.replaceChildren(); card.setAttribute('aria-busy', String(busy));
        const top = node('div', undefined, 'card-top');
        top.append(icon('integration', 'agent-icon'), badge(state.enabled ? 'ENABLED' : 'Desactivado'));
        const diagnostic = initial.id === 'codex'
          ? (!state.bridge_enabled ? 'Bridge no disponible' : !state.checked_at ? 'Bridge configurado' : state.authenticated === false ? 'Autenticación inválida' : state.healthy ? 'Conectado' : 'Error de conexión')
          : !state.credential_present ? 'Sin configurar' : !state.checked_at ? 'Configurado' :
          state.authenticated === false ? 'Credenciales inválidas' : state.last_error === 'insufficient_permissions' ?
          'Permisos insuficientes' : state.healthy && state.authenticated && state.permissions_ok ? 'Conectado' : 'Error de conexión';
        const label = node('label', undefined, 'integration-toggle'), toggle = node('input');
        toggle.type = 'checkbox'; toggle.setAttribute('role', 'switch'); toggle.checked = state.enabled;
        toggle.disabled = busy; toggle.setAttribute('aria-label', 'Activar / Desactivar API ' + title);
        toggle.onchange = () => act(state.enabled ? 'disable' : 'enable');
        const isEngineCard = initial.id === 'openai' || initial.id === 'codex';
        label.append(toggle, node('span', isEngineCard ? 'Usar como motor de razonamiento' : 'Activar / Desactivar API'));
        const buttons = node('div', undefined, 'actions');
        const test = btn(busy ? 'Verificando…' : 'Probar conexión', () => act('test'));
        const configure = btn('Configurar', () => configureModal());
        test.disabled = configure.disabled = busy;
        buttons.append(test, configure);
        card.append(top, node('h3', title), node('p', state.provider, 'muted'), label,
          node('p', diagnostic, 'integration-diagnostic'),
          node('p', 'Worker ' + state.capability + ': ' + (state.worker_available ? 'Disponible' : 'Worker no disponible')),
          node('p', 'Adaptador: ' + (state.adapter_implemented ? 'Implementado' : 'Pendiente')),
          node('p', 'Última conexión exitosa: ' + (state.last_success_at ? date(state.last_success_at) : 'Sin registro')),
          node('p', 'Última prueba: ' + (state.checked_at ? date(state.checked_at) : 'Sin registro')));
        if (isEngineCard) card.append(node('p', 'Seleccionar este motor desactiva automáticamente el otro proveedor de razonamiento (OpenAI/Codex son mutuamente excluyentes).', 'integration-diagnostic'));
        if (state.latency_ms !== null) card.append(node('p', 'Latencia: ' + state.latency_ms + ' ms'));
        if (state.last_error) card.append(banner(integrationErrors[state.last_error] || 'Error de conexión.'));
        card.append(buttons, node('small', initial.id === 'openai' ?
          'El diagnóstico consulta el modelo; no genera contenido ni garantiza cuota o permisos de inferencia.' :
          initial.id === 'codex' ? 'El diagnóstico verifica disponibilidad del Bridge, autenticación del CLI y estado de aislamiento. Solo para pruebas internas administrativas.' :
          'El diagnóstico verifica API y permisos; no ejecuta scraping ni comprueba Apify.'));
        if (state.id === 'dpia-scraper') {
          const caps = node('details'); caps.append(node('summary', 'Ver capacidades'));
          for (const marketplace of ['amazon', 'mercadolibre', 'ebay', 'aliexpress']) {
            const present = Object.hasOwn(state.marketplaces, marketplace);
            caps.append(node('p', marketplace + ': catálogo ' + (present ? 'disponible' : 'sin confirmar') +
              '; adaptador ' + (marketplace === 'amazon' ? 'implementado' : 'pendiente') + '; búsqueda real no certificada por este diagnóstico.'));
          }
          const trial = btn('Ejecutar búsqueda de prueba', () => trialModal().catch(e => notify(e.message)));
          trial.disabled = busy || !state.enabled || !state.worker_available;
          card.append(caps, trial);
        }
      }
      function modal(name) {
        const dialog = node('dialog', undefined, 'integration-dialog');
        dialog.id = state.id + '-dialog'; dialog.setAttribute('aria-label', name);
        const heading = node('h2', name), message = node('p'); message.setAttribute('role', 'status');
        dialog.append(heading, message); document.body.append(dialog);
        dialog.addEventListener('close', () => { dialog.querySelectorAll('input[type=password]').forEach(x => x.value = ''); dialog.remove(); });
        dialog.showModal();
        return {dialog, message};
      }
      function inputField(form, text, type, value, options = {}) {
        const label = node('label', text), input = node('input');
        input.type = type; input.value = value ?? ''; Object.assign(input, options);
        label.append(input); form.append(label); return input;
      }
      async function configureModal() {
        const {dialog, message} = modal('Configurar ' + title), form = node('form');
        form.autocomplete = 'off'; dialog.append(form);
        let url, model, maxTokens, saving = false;
        if (state.id === 'dpia-scraper') url = inputField(form, 'URL de la API', 'url', state.config.base_url, {required: true});
        // Codex doesn't require credentials; authentication is handled by Codex CLI on the host
        const credential = state.id === 'codex' ? null : inputField(form, state.id === 'openai' ? 'API Key' : 'Token Bearer', 'password', '', {
          required: !state.credential_present, maxLength: 4096, autocomplete: 'new-password',
          placeholder: state.credential_present ? 'Dejar vacío para conservar la credencial' : ''});
        if (credential) {
          const reveal = btn('Mostrar / Ocultar', () => credential.type = credential.type === 'password' ? 'text' : 'password', 'quiet');
          form.append(reveal);
          dialog.addEventListener('close', () => credential.value = '');
        }
        if (state.id === 'openai') {
          const label = node('label', 'Modelo configurado'); model = node('select'); model.required = true;
          model.append(new Option('Seleccioná un modelo', ''));
          for (const id of state.available_models) model.append(new Option(id, id));
          model.value = state.config.model; label.append(model); form.append(label);
          maxTokens = inputField(form, 'Límite de tokens de salida por ejecución', 'number', state.config.max_output_tokens, {min: 16, max: 16000, required: true});
        } else if (state.id === 'codex') {
          model = inputField(form, 'Modelo Codex', 'text', state.config.model, {required: true, maxLength: 120,
            pattern: '[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}', placeholder: 'gpt-6.2-sol'});
          maxTokens = inputField(form, 'Límite de tokens de salida por ejecución', 'number', state.config.max_output_tokens, {min: 16, max: 16000, required: true});
          form.append(node('p', 'Configuración del Bridge:'),
            node('p', 'Socket: ' + (state.config.socket || '/run/dpia-codex/bridge.sock')),
            node('small', 'La autenticación se realiza mediante Codex CLI en el host AWS. No se requieren credenciales en DPIA Agents.'));
        } else form.append(node('p', 'Permisos confirmados: ' + (state.permissions.join(', ') || 'Sin verificar')),
          node('small', 'Se requieren scraper:read y scraper:write. La credencial debe proceder de DPIA Scraper.'));
        const timeout = inputField(form, 'Timeout (segundos)', 'number', state.config.timeout_seconds,
          {min: state.id === 'dpia-scraper' ? 90 : 5, max: 180, required: true});
        form.append(node('p', 'Guardar desactiva la integración hasta verificar y activar la nueva configuración.'));
        const actions = node('div', undefined, 'actions'), save = btn('Guardar', null, 'primary'), cancel = btn('Cancelar', () => dialog.close());
        save.type = 'submit'; actions.append(save, cancel); form.append(actions);
        form.onsubmit = async event => {
          event.preventDefault(); if (saving) return; saving = true; save.disabled = cancel.disabled = true;
          const config = state.id === 'openai' ? {model: model.value, timeout_seconds: Number(timeout.value), max_output_tokens: Number(maxTokens.value)} :
            state.id === 'codex' ? {model: model.value, timeout_seconds: Number(timeout.value), max_output_tokens: Number(maxTokens.value)} :
            {base_url: url.value, timeout_seconds: Number(timeout.value)};
          const body = {expected_revision: state.revision, config};
          if (credential && credential.value) body.credential = credential.value;
          if (credential) credential.value = '';
          message.textContent = 'Guardando…';
          try {
            state = (await operation(state.id, '', body, 'PUT')).integration;
            dialog.close(); draw(); notify('Configuración guardada. Activá la API cuando esté lista.');
          } catch (e) { message.textContent = e.message; }
          finally { if (body.credential) delete body.credential; saving = false; save.disabled = cancel.disabled = false; }
        };
        const assignments = node('section'); assignments.append(node('h3', 'Acceso de mis agentes'));
        dialog.append(assignments);
        try {
          const agents = (await api('/integrations/' + state.id + '/agents')).items;
          if (!agents.length) assignments.append(node('p', 'No hay agentes propios. Creá uno desde Mis agentes.'));
          if (!state.credential_present) assignments.append(node('p', 'El acceso automático estará disponible cuando el servicio esté configurado y habilitado.'));
          for (const agent of agents) {
            const row = node('div'), description = node('p');
            const updateDescription = () => description.textContent = agent.name+' · '+agent.id.slice(0,8)+': '+(agent.access_revoked?'acceso quitado.':agent.authorized?'acceso automático.':'acceso automático cuando el servicio esté disponible.');
            updateDescription();row.append(description);
            const authorize=btn(agent.access_revoked?'Restablecer acceso':'Quitar acceso',async()=>{
              authorize.disabled=true;
              try{
                await operation(state.id,'/agents/'+agent.id,{authorized:agent.access_revoked,expected_revision:state.revision},'PUT');
                agent.access_revoked=!agent.access_revoked;agent.authorized=!agent.access_revoked&&state.enabled&&state.credential_present;updateDescription();
                authorize.textContent=agent.access_revoked?'Restablecer acceso':'Quitar acceso';
              }catch(e){message.textContent=e.message;}finally{authorize.disabled=false;}
            });row.append(authorize);
            assignments.append(row);
          }
        } catch (e) { assignments.append(node('p', e.message)); }
      }
      async function trialModal() {
        const {dialog, message} = modal('Búsqueda de prueba · DPIA Scraper'), form = node('form');
        dialog.append(form);
        form.append(banner('Puede consumir créditos de Apify. Una consulta Amazon, una llamada y hasta 10 resultados del proveedor. No hay un tope monetario por solicitud documentado; configurá un presupuesto en el proveedor antes de continuar.'));
        const agents = (await api('/integrations/dpia-scraper/agents')).items;
        const label = node('label', 'Agente autorizado'), select = node('select'); select.required = true;
        select.append(new Option('Seleccioná un agente', ''));
        agents.forEach(x => select.append(new Option(x.name + (!x.authorized ? ' · acceso quitado o no disponible' : !x.enabled ? ' · deshabilitado' : ''), x.id))); label.append(select); form.append(label);
        const countries = {'argentina':'Argentina','italia':'Italia','espana':'España','polonia':'Polonia','mexico':'México','uruguay':'Uruguay'};
        const countryLabel = node('label', 'País'), country = node('select'); country.required = true;
        for (const key of state.marketplaces.amazon || []) country.append(new Option(countries[key], countries[key]));
        countryLabel.append(country); form.append(countryLabel);
        const query = inputField(form, 'Consulta', 'text', '', {required: true, maxLength: 500});
        const count = inputField(form, 'Máximo de productos conservados (no limita el costo externo)', 'number', 5, {required: true, min: 1, max: 10});
        const confirm = inputField(form, 'Confirmo el posible costo y que revisé el presupuesto del proveedor', 'checkbox', '', {required: true});
        const send = btn('Confirmar y ejecutar una búsqueda', null, 'primary'); send.type = 'submit';
        form.append(send, btn('Cancelar', () => dialog.close()));
        let sending = false;
        const selectionMessage = node('p'), editAgent = link('Configurar agente', '/agents', 'secondary');
        const authorizeAgent = btn('Restablecer acceso', async () => {
          const agent = agents.find(x => x.id === select.value);
          if (!agent) return;
          authorizeAgent.disabled = true; select.disabled = true;
          try {
            await operation(state.id, '/agents/' + agent.id, {authorized: true, expected_revision: state.revision}, 'PUT');
            agent.authorized = true;
            select.selectedOptions[0].textContent = agent.name + (agent.enabled ? '' : ' · deshabilitado');
            message.textContent = 'Agente autorizado.';
          } catch (e) { message.textContent = e.message; }
          finally { authorizeAgent.disabled = false; select.disabled = false; updateSelection(); }
        });
        const updateSelection = () => {
          const agent = agents.find(x => x.id === select.value);
          selectionMessage.textContent = !agents.length ? 'No hay agentes propios. Creá uno con dpia.amazon.search.' :
            !agent ? 'Seleccioná un agente.' :
            !agent.authorized ? 'El acceso de este agente está quitado o el proveedor no está disponible.' :
            !agent.enabled ? 'Habilitá el agente desde Mis agentes.' : 'Agente habilitado y autorizado.';
          authorizeAgent.hidden = !agent || !agent.access_revoked;
          editAgent.hidden = !agent || agent.enabled;
          if (agent) editAgent.href = '/agents/' + agent.id + '/edit';
          send.disabled = sending || !agent || !agent.authorized || !agent.enabled;
        };
        select.onchange = updateSelection;
        form.insertBefore(selectionMessage, send); form.insertBefore(authorizeAgent, send); form.insertBefore(editAgent, send);
        updateSelection();
        const key = crypto.randomUUID();
        form.onsubmit = async event => {
          event.preventDefault(); if (sending || send.disabled) return; sending = true; send.disabled = true;
          try {
            const result = await operation(state.id, '/trial', {expected_revision: state.revision, agent_id: select.value,
              query: query.value, country: country.value, max_products: Number(count.value), confirm_cost: confirm.checked},
              'POST', {'Idempotency-Key': key});
            form.remove(); message.textContent = 'Trabajo creado: ' + result.job.id + '. Estado: ' + (states[result.job.state] || result.job.state);
            dialog.append(node('p', 'Los resultados de búsqueda con estructura válida se entregan como información no verificada, sin aprobación ni publicación.'),
              link('Ver ejecuciones', '/executions'), btn('Cerrar', () => dialog.close()));
          } catch (e) { message.textContent = e.message; sending = false; updateSelection(); }
        };
      }
      draw();
      const timer = setInterval(() => {
        if (!card.isConnected) { clearInterval(timer); return; }
        if (!busy && !document.querySelector('.integration-dialog')) refresh().catch(() => {});
      }, 15000);
      abort.signal.addEventListener('abort', () => clearInterval(timer), {once: true});
    }
  }
  async function billingPage() {
    if (!context.session.admin) { heading('Acceso restringido', 'Esta sección requiere una sesión de administrador.'); return; }
    const [overview, cost, operations] = await Promise.all([api('/admin/overview'), api('/admin/video-cost-policy'), api('/admin/video-operations')]);
    heading('Billing & Analytics', 'Costos registrados, configuración de video y actividad de proveedores.');
    const navigation=node('div',undefined,'billing-navigation');
    for(const [label,id] of [['Billing','billing-costs'],['Usage','billing-usage'],['Spend','billing-spend']]){const a=node('a',label,'secondary');a.href='#'+id;navigation.append(a);}
    root.append(navigation);
    const policy=cost.policy, panel=node('section',undefined,'panel');
    panel.id='billing-costs';
    panel.append(node('h2','Costos de video'),node('p','Valor de un punto: '+(policy.usd_per_credit === null ? 'No configurado' : 'USD '+policy.usd_per_credit)),
      node('p','Tarifas HeyGen verificadas: '+policy.heygen_tariffs.filter(t=>!t.provisional).length+' · Provisionales: '+policy.heygen_tariffs.filter(t=>t.provisional).length),
      node('p','Las tarifas deben corresponder a la cuenta, los recursos y la configuración seleccionados. Un costo desconocido no equivale a cero.','help'));
    const form=node('form'), label=node('label','Valor de un punto en USD'), input=document.createElement('input');
    input.type='text';input.inputMode='decimal';input.placeholder='Sin configurar';input.value=policy.usd_per_credit || '';label.append(input);
    const save=node('button','Guardar valor','primary');save.type='submit';form.append(label,save);
    form.onsubmit=async event=>{event.preventDefault();save.disabled=true;try{await api('/admin/video-cost-policy',{method:'PUT',headers:{'X-DPIA-Action':'manage-integrations'},body:JSON.stringify({expected_revision:policy.revision,usd_per_credit:input.value.trim()||null})});notify('Valor de punto guardado.');await render();}catch(e){showError(e,panel);}finally{save.disabled=false;}};
    panel.append(form);root.append(panel);
    let heygenConnection=null;
    const heygenPanel=node('section',undefined,'panel');heygenPanel.append(node('h2','HeyGen · saldo y consumo'),node('p','Consultando HeyGen…','help'));root.append(heygenPanel);
    try{
      const h=await api('/admin/heygen-usage');heygenPanel.replaceChildren(node('h2','HeyGen · saldo y consumo'));
      heygenConnection=h.connection||null;
      heygenPanel.append(node('p','Saldo de la cuenta: '+(h.balance===null?'Desconocido':h.balance+' '+(h.currency||''))),node('p','Consumo de los últimos 30 días (por producto y tipo de crédito).','help'));
      if(!h.usage_available)heygenPanel.append(node('p','No se pudo consultar el consumo de HeyGen. Revisá los permisos de la clave, incluido usage:read.'));
      else if(!h.usage.length)heygenPanel.append(node('p','No hay consumo registrado en este período.'));
      else table(heygenPanel,['Producto','Fondo','Unidad','Cobrado','Reintegrado','Cargos'],h.usage.map(u=>[u.product||'Desconocido',u.pool||'Desconocido',u.unit||'Desconocido',u.charged??'Desconocido',u.refunded??'Desconocido',u.charge_count??'Desconocido']));
      if(h.has_more)heygenPanel.append(node('p','Se muestra la primera página de resultados.','help'));
    }catch(e){if(e.name==='AbortError')throw e;heygenPanel.replaceChildren(node('h2','HeyGen · saldo y consumo'),node('p','No se pudieron consultar los datos de HeyGen. Revisá la conexión y los permisos.'));}
    const pricing=node('p','Las tarifas públicas por operación se consultan en HeyGen; el consumo anterior proviene de la API. ','help'),pricingLink=document.createElement('a');pricingLink.href='https://platform.heygen.com/pricing';pricingLink.target='_blank';pricingLink.rel='noopener noreferrer';pricingLink.textContent='Ver tarifas de HeyGen';pricing.append(pricingLink);heygenPanel.append(pricing);
    const tariffPanel=node('section',undefined,'panel'), tariffForm=node('form'), grid=node('div',undefined,'form-grid'), tariffFields={};
    tariffPanel.append(node('h2','Agregar tarifa HeyGen'),node('p','Una tarifa provisional se aplica a las ejecuciones compatibles mientras esté vigente y requiere conciliación posterior.','help'));
    for(const [key,title,initial] of [['provider_id','ID de la conexión HeyGen',''],['provider_revision','Revisión de la conexión',''],['account_id','Cuenta HeyGen',''],['avatar_id','ID del avatar',''],['voice_id','ID de la voz',''],['engine','Motor de video','avatar_iv'],['resolution','Resolución','720p'],['aspect_ratio','Formato','16:9'],['voice_engine','Motor de voz','heygen_voice'],['voice_model','Modelo de voz','heygen-voice-1'],['usd_per_second','Tarifa estimada en USD por segundo',''],['valid_until','Válida hasta (UTC, AAAA-MM-DDTHH:MM:SSZ)',''],['reference','Fuente HTTPS','']]){
      const label=node('label',title),control=document.createElement('input');control.type='text';control.value=initial;control.required=key!=='voice_model';label.append(control);grid.append(label);tariffFields[key]=control;
    }
    if(heygenConnection){tariffFields.provider_id.value=heygenConnection.id||'';tariffFields.provider_revision.value=heygenConnection.revision||'';tariffFields.account_id.value=heygenConnection.account_id||'';}
    tariffFields.usd_per_second.value='0.0385';tariffFields.reference.value='https://help.heygen.com/en/articles/10060327-heygen-api-pricing-credits-explained';
    tariffFields.valid_until.value=new Date(Date.now()+24*60*60*1000).toISOString().replace(/\.\d{3}Z$/,'Z');
    tariffPanel.append(node('p','Tarifa sugerida para Avatar IV Photo: USD 0,0385 por segundo. La vigencia sugerida de 24 horas es para revisión; confirmá los valores antes de guardar.','help'));
    const byType=node('label'),byTypeCheck=document.createElement('input');byTypeCheck.type='checkbox';byTypeCheck.checked=true;byType.append(byTypeCheck,document.createTextNode(' Aplicar a Photo Avatar y voz instantánea seleccionados automáticamente'));
    function toggleTypes(){for(const key of ['avatar_id','voice_id']){tariffFields[key].required=!byTypeCheck.checked;tariffFields[key].disabled=byTypeCheck.checked;tariffFields[key].value=byTypeCheck.checked?'auto':'';}}byTypeCheck.onchange=toggleTypes;toggleTypes();
    const provisionalLabel=node('label'),provisional=document.createElement('input');provisional.type='checkbox';provisional.checked=true;provisionalLabel.append(provisional,document.createTextNode(' Estimación provisional; requiere conciliación posterior'));
    const tariffSave=node('button','Guardar tarifa','primary');tariffSave.type='submit';tariffForm.append(byType,grid,provisionalLabel,tariffSave);tariffPanel.append(tariffForm);root.append(tariffPanel);
    tariffForm.onsubmit=async event=>{event.preventDefault();tariffSave.disabled=true;try{
      const tariff=Object.fromEntries(Object.entries(tariffFields).map(([key,control])=>[key,control.value.trim()]));
      tariff.provider_revision=Number(tariff.provider_revision);tariff.provisional=provisional.checked;
      if(byTypeCheck.checked){tariff.avatar_type='photo_avatar';tariff.voice_mode='instant';}
      await api('/admin/video-cost-policy',{method:'PUT',headers:{'X-DPIA-Action':'manage-integrations'},body:JSON.stringify({expected_revision:policy.revision,usd_per_credit:policy.usd_per_credit,heygen_tariffs:[...policy.heygen_tariffs,tariff]})});notify('Tarifa guardada.');await render();
    }catch(e){showError(e,tariffPanel);}finally{tariffSave.disabled=false;}};
    if(policy.heygen_tariffs.length){const section=node('section',undefined,'panel');section.append(node('h2','Tarifas HeyGen configuradas'));table(section,['Cuenta','Motor','Avatar','Tarifa USD/segundo','Tipo','Válida hasta','Fuente'],policy.heygen_tariffs.map(t=>[t.account_id,t.engine,t.avatar_id,t.usd_per_second,t.provisional?'Provisional':'Verificada',t.valid_until,t.reference]));root.append(section);}
    const switches=node('section',undefined,'panel');switches.append(node('h2','Operaciones de video'));
    for(const [key,labelText] of [['custom_script','Guion personalizado'],['openai_script','Guion con OpenAI'],['heygen_produce','Producción con HeyGen']]) switches.append(node('p',labelText+': '+(operations.operations[key]?'Habilitada':'Deshabilitada')));
    root.append(switches);
    const analytics=node('section',undefined,'panel');analytics.id='billing-usage';analytics.append(node('h2','Usage · Consumo por proveedor'),node('p','Los importes incluyen únicamente costos registrados; las operaciones sin costo informado siguen siendo desconocidas.','help'));
    if(overview.provider_usage.length)table(analytics,['Proveedor','Llamadas','Tokens de entrada','Tokens de salida','Costo registrado'],overview.provider_usage.map(u=>[u.provider_id,u.calls??'Desconocido',u.input_tokens??'Desconocido',u.output_tokens??'Desconocido',u.cost===null?'Desconocido':u.cost+' '+u.currency]));
    else analytics.append(node('p','No hay consumo registrado.'));
    analytics.append(node('h3','Ejecuciones por estado'));
    if(Object.keys(overview.jobs_by_state).length)table(analytics,['Estado','Cantidad'],Object.entries(overview.jobs_by_state).map(([state,count])=>[states[state]||state,count]));
    else analytics.append(node('p','No hay ejecuciones registradas.'));
    root.append(analytics);
    const spend=node('section',undefined,'panel');spend.id='billing-spend';spend.append(node('h2','Spend · Gasto registrado'),node('p','Los importes son parciales cuando hay consumos sin costo confirmado.','help'));
    if(overview.provider_usage.length)table(spend,['Proveedor','Gasto registrado'],overview.provider_usage.map(u=>[u.provider_id,u.cost===null?'Desconocido':u.cost+' '+u.currency]));
    else spend.append(node('p','Sin información de gasto.'));
    root.append(spend);
  }
  async function administrationPage() {
    if (!context.session.admin) {
      heading('Acceso restringido', 'Esta sección requiere una sesión de administrador.');
      return;
    }
    const data = await api('/admin/overview');
    const agentNames = new Map(data.agents.map(agent => [agent.id, agent.name]));
    heading('Administración', 'Supervisión global de agentes, trabajos y workers.');
    root.append(banner(
      'La gestión de usuarios y roles está pendiente: todavía no existe una API de administración de usuarios.'
      ));
    for (const [title, headers, items, rows] of [
        ['Agentes', ['Agente', 'Propietario', 'Configuración', 'Actividad', 'Pausa'], data.agents, data.agents.map(
            a => [a.name, 'Usuario ' + a.owner_id, badge(a.configuration_state), badge(a.activity_state), adminPauseCell(a)]
            )],
        ['Trabajos', ['Trabajo', 'Propietario', 'Estado', 'Resultado'], data.jobs, data.jobs.map(j => [executionLabel(j, agentNames.get(j.agent_id)), 'Usuario ' + j.owner_id, badge(j.state), j.state === 'DELIVERED' ? btn('Ver resultado',
            () => result(j.id, true), 'quiet') : 'No disponible'
        ])],
        ['Workers', ['Worker', 'Disponibilidad', 'Última señal'], data.workers, data.workers.map(w => [w
          .id, badge(w.availability), date(w.heartbeat_at)
        ])]
      ]) {
      const p = node('section', undefined, 'panel');
      p.append(node('h2', title));
      if (!items.length) empty(p, 'Sin registros', 'Todavía no hay registros para esta sección.');
      else table(p, headers, rows);
      root.append(p);
    }
    const taskSection=node('section',undefined,'panel'),taskHost=node('div');
    taskSection.append(node('h2','Tareas configuradas'),taskHost);root.append(taskSection);
    let taskCursor=null;
    const more=btn('Cargar más tareas',loadTasks,'secondary');taskSection.append(more);
    async function loadTasks(){more.disabled=true;try{
      const tasks=await api('/admin/configured-tasks?limit=25'+(taskCursor?'&after='+taskCursor:''));
      if(!tasks.items.length&&!taskCursor)empty(taskHost,'Sin tareas','No hay tareas configuradas.');
      if(tasks.items.length)table(taskHost,['Tarea'],tasks.items.map(t=>{
        const cell=node('div');cell.append(link(t.name,'/administration/agents/'+t.agent_id+'/tasks/'+t.id+'/edit','quiet'),node('p',t.agent_name+' · Usuario '+t.owner_id,'help'));return [cell];
      }));
      taskCursor=tasks.next_cursor;more.hidden=!taskCursor;
    }catch(e){showError(e,taskHost);}finally{more.disabled=false;}}
    await loadTasks();
    root.append(node('p', 'Cada listado muestra hasta ' + data.list_limit + ' registros.', 'help'));
  }
  let googleScript;
  async function loginPage() {
    document.querySelector('#billing-nav').hidden = true;
    document.querySelector('#logout').hidden = true;
    document.querySelector('#account-label').textContent = 'Acceso seguro';
    const section = node('section', undefined, 'login'),
      hero = node('div', undefined, 'hero'),
      copy = node('div');
    copy.append(node('p', 'BIENVENIDO A DPIA AGENTS', 'eyebrow'), node('h1',
      'Tus agentes. Tu forma de trabajar.'), node('p',
      'Un espacio propio para configurar, organizar y supervisar tus agentes.'));
    hero.append(copy);
    section.append(hero);
    const panel = node('div', undefined, 'panel'),
      mount = node('div'),
      status = node('p', 'Preparando acceso…', 'help');
    mount.id = 'google-login';
    status.setAttribute('role', 'status');
    const consentKey = 'dpia-session-cookies';
    const consentVersion = 'accepted-v1';
    const consentMessage = 'Aceptá las cookies de sesión para continuar.';
    const consentLabel = node('label', undefined, 'login-cookie-consent');
    const consent = document.createElement('input');
    consent.type = 'checkbox';
    consentLabel.append(consent, node('span', 'Acepto guardar cookies para mantener mi sesión iniciada.'));
    try {
      consent.checked = localStorage.getItem(consentKey) === consentVersion;
    } catch {}
    mount.hidden = !consent.checked;
    consent.onchange = () => {
      mount.hidden = !consent.checked;
      if (consent.checked && status.textContent === consentMessage) status.textContent = '';
      try {
        if (consent.checked) localStorage.setItem(consentKey, consentVersion);
        else localStorage.removeItem(consentKey);
      } catch {}
    };
    function requireCookieConsent() {
      if (consent.checked) return true;
      status.textContent = consentMessage;
      consent.focus();
      return false;
    }
    panel.append(node('h2', 'Ingresá a tu espacio'), node('p',
      'Usá tu cuenta de Google para continuar de forma segura.', 'muted'), consentLabel, mount, status);
    const emailDetails=node('details',undefined,'email-login'), emailSummary=node('summary','Ingresar con correo DPIA'),emailForm=node('form'),emailInput=document.createElement('input'),emailSubmit=node('button','Login','secondary'),codeForm=node('form'),codeInput=document.createElement('input'),codeSubmit=node('button','Ingresar','secondary');
    emailInput.type='email';emailInput.required=true;emailInput.maxLength=120;emailInput.placeholder='Correo electrónico';emailInput.autocomplete='email';
    codeInput.inputMode='numeric';codeInput.pattern='[0-9]{8}';codeInput.maxLength=8;codeInput.required=true;codeInput.placeholder='Código recibido';codeInput.autocomplete='one-time-code';
    emailForm.append(emailInput,emailSubmit);codeForm.append(codeInput,codeSubmit);codeForm.hidden=true;emailDetails.append(emailSummary,emailForm,codeForm);panel.append(emailDetails);
    emailForm.onsubmit=async event=>{event.preventDefault();if(!requireCookieConsent())return;emailSubmit.disabled=true;try{const value=await request('/api/auth/email/start',{method:'POST',headers:{'X-DPIA-Action':'email-login'},body:JSON.stringify({email:emailInput.value})});status.textContent=value.message;codeForm.hidden=false;codeInput.focus();}catch(error){status.textContent=error.message;}finally{emailSubmit.disabled=false;}};
    codeForm.onsubmit=async event=>{event.preventDefault();if(!requireCookieConsent())return;codeSubmit.disabled=true;try{await request('/api/auth/email/verify',{method:'POST',headers:{'X-DPIA-Action':'email-login'},body:JSON.stringify({code:codeInput.value})});await render();}catch(error){status.textContent=error.message;}finally{codeSubmit.disabled=false;}};
    section.append(panel);
    root.replaceChildren(section);
    const run = version;
    try {
      const config = await request('/api/auth/config', {
        signal: abort.signal
      });
      if (!config.client_id) {
        status.textContent = 'El acceso con Google no está configurado. Contactá al administrador.';
        return;
      }
      if (!window.google?.accounts?.id) {
        if (!googleScript) googleScript = new Promise((resolve, reject) => {
          const s = document.createElement('script');
          s.src = 'https://accounts.google.com/gsi/client';
          s.async = true;
          const timeout = setTimeout(() => {
            s.remove();
            googleScript = null;
            reject(new Error('No se pudo cargar Google. Recargá para reintentar.'));
          }, 12000);
          s.onload = () => {
            clearTimeout(timeout);
            resolve();
          };
          s.onerror = () => {
            clearTimeout(timeout);
            s.remove();
            googleScript = null;
            reject(new Error('No se pudo cargar Google. Recargá para reintentar.'));
          };
          document.head.append(s);
        });
        await googleScript;
      }
      if (run !== version) return;
      window.google.accounts.id.initialize({
        client_id: config.client_id,
        callback: async response => {
          if (run !== version || !requireCookieConsent()) return;
          status.textContent = 'Verificando tu cuenta…';
          try {
            await request('/api/auth/google', {
              method: 'POST',
              body: JSON.stringify({
                credential: response.credential
              })
            });
            await render();
          } catch (e) {
            status.textContent = e.message;
          }
        }
      });
      window.google.accounts.id.renderButton(mount, {
        theme: 'outline',
        size: 'large',
        text: 'continue_with',
        locale: 'es',
        width: 260
      });
      status.textContent = 'Tu acceso y tus permisos se validan en el servidor.';
    } catch (e) {
      if (e.name !== 'AbortError' && run === version) status.textContent = e.message;
    }
  }
  async function render() {
    const run = ++version;
    abort?.abort();
    abort = new AbortController();
    context = null;
    document.querySelectorAll('.integration-dialog').forEach(d => d.close());
    document.querySelector('#result-dialog').close();
    document.querySelector('#result-content').replaceChildren();
    root.replaceChildren(node('p', 'Cargando tu espacio…', 'loading'));
    root.setAttribute('aria-busy', 'true');
    const path = location.pathname,
      active = path.startsWith('/administration') ? '/administration' : path.startsWith('/agents') ? '/agents' : path === '/admin/agents' ? '/administration' :
      path;
    const taskEditor = /^\/agents\/[^/]+\/tasks\//.test(path);
    const currentSection = path === '/' ? '/' :
      taskEditor || ['/tasks', '/schedules', '/executions'].includes(active) ? '/tasks' : '/settings';
    const query = new URLSearchParams(location.search);
    document.querySelectorAll('#navigation nav [data-nav]').forEach(a => {
      if (a.pathname === currentSection) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    });
    document.querySelector('#section-label').textContent = titles[currentSection];
    document.title = (titles[active] || 'Configurar agente') + ' · DPIA Agents';
    try {
      const session = await api('/session');
      if (run !== version) return;
      context = session;
      document.querySelector('#billing-nav').hidden = !context.session.admin;
      if (draftOwner !== context.session.owner_id) taskDraft = '';
      draftOwner = context.session.owner_id;
      document.querySelector('#sidebar-user').textContent = context.session.email || ('Usuario #'+context.session.owner_id);
      document.querySelector('#logout').hidden = false;
      document.querySelector('#account-label').textContent = context.session.admin ?
        'Sesión de administrador' : 'Mi espacio personal';
      root.replaceChildren();
      if (path === '/') await dashboard();
      else if (path === '/tasks') await tasksPage(query.get('view'));
      else if (path === '/settings') await settingsPage(query.get('section'));
      else if (path === '/agents') await agentsPage();
      else if (path === '/agents/new') await editor();
      else if (/^\/(administration\/)?agents\/[a-f0-9-]+\/tasks\/\d+\/edit$/.test(path)){const parts=path.split('/');const adminTask=parts[1]==='administration';await editor(parts[adminTask?3:2],parts[adminTask?5:4],adminTask,query.get('from') === 'tasks');}
      else if (/^\/agents\/[a-f0-9-]+\/edit$/.test(path)) await editor(path.split('/')[2]);
      else if (path === '/skills') await skillsPage();
      else if (path === '/schedules') await schedulesPage();
      else if (path === '/executions') await executionsPage(query.get('agent'));
      else if (path === '/integrations') await integrationsPage(query.get('section') === 'providers');
      else if (path === '/billing') await billingPage();
      else if (['/administration', '/admin/agents'].includes(path)) await administrationPage();
      else heading('Página no encontrada', 'Volvé a Mis agentes para continuar.', link('Mis agentes',
        '/agents'));
    } catch (e) {
      if (run !== version || e.name === 'AbortError') return;
      if (e.status === 401) { taskDraft = ''; await loginPage(); }
      else showError(e);
    } finally {
      if (run === version) root.setAttribute('aria-busy', 'false');
    }
  }

  function closeMenu() {
    document.querySelector('#navigation').classList.remove('open');
    document.querySelector('#menu-toggle').setAttribute('aria-expanded', 'false');
  }

  function navigate(path) {
    history.pushState({}, '', path);
    closeMenu();
    render();
    root.focus();
    window.scrollTo(0, 0);
  }
  document.addEventListener('click', event => {
    const a = event.target.closest('a[data-nav]');
    if (a && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey && event.button ===
      0) {
      event.preventDefault();
      navigate(a.getAttribute('href'));
    }
  });
  document.querySelector('#menu-toggle').onclick = () => {
    const open = document.querySelector('#navigation').classList.toggle('open');
    document.querySelector('#menu-toggle').setAttribute('aria-expanded', String(open));
  };
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') closeMenu();
  });
  document.querySelector('#copy-result').onclick = async () => {
    const button = document.querySelector('#copy-result');
    const host = document.querySelector('#result-content');
    const text = ['Resultado', host.innerText, ...Array.from(host.querySelectorAll('input,textarea,select'))
      .filter(input => input.type !== 'hidden' && input.value)
      .map(input => (input.getAttribute('aria-label') || input.name || 'Valor') + ': ' + input.value)]
      .filter(Boolean).join('\n\n');
    button.disabled = true;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = node('textarea');
        area.value = text;
        area.setAttribute('aria-label', 'Contenido para copiar');
        host.append(area);
        area.select();
        try { if (!document.execCommand('copy')) throw new Error('copy_failed'); }
        finally { area.remove(); }
      }
      notify('Contenido copiado al portapapeles.');
    } catch (error) {
      notify('No se pudo copiar. Seleccioná el contenido del modal y copialo manualmente.');
    } finally { button.disabled = false; button.focus(); }
  };
  document.querySelector('#close-result').onclick = () => document.querySelector('#result-dialog').close();
  document.querySelector('#logout').onclick = async () => {
    document.querySelector('#billing-nav').hidden = true;
    taskDraft = '';
    abort?.abort();
    ++version;
    root.replaceChildren(node('p', 'Cerrando sesión…', 'loading'));
    document.querySelectorAll('.integration-dialog').forEach(d => d.close());
    document.querySelector('#result-dialog').close();
    document.querySelector('#result-content').replaceChildren();
    try {
      await request('/api/auth/logout', {
        method: 'POST'
      });
      window.google?.accounts?.id.disableAutoSelect();
      navigate('/');
    } catch (e) {
      showError(e);
    }
  };
  window.addEventListener('popstate', () => {
    closeMenu();
    render();
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) render();
  });
  render();
})();
