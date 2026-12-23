"""Oficina de Agents: por qué salas pasó cada tarea del usuario y cómo iniciar una nueva.

El recorrido sale de los registros que el motor ya guarda (ae_events, ae_attempts, ae_tasks,
ae_usage, ae_workers): no se muestra nada que no esté registrado. Iniciar una tarea usa los
mismos caminos que ya existen en Agents, con sus permisos, límites y control de duplicados.
"""
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256
import json
from threading import Lock
from time import monotonic

from flask import current_app, jsonify, request
from sqlalchemy import func, select

from utils.db_session import get_db_session
from . import models as m
from .api import api, arguments, json_body
from .auth import authenticate, now_utc, require_session_write
from .contracts import API_VERSION, iso
from .errors import EngineError
from .informational_delivery import REASON as INFORMATIONAL
from .repository import ReadRepository
from .tools import default_registry

TERMINAL = ('DELIVERED', 'FAILED', 'CANCELLED')
# El trabajo ya terminó y el resultado está guardado: falta revisarlo, corregirlo o entregarlo.
HELD = ('REVIEWING', 'CORRECTION_REQUIRED', 'APPROVED', 'READY_FOR_DELIVERY')
ACTIVE_LIMIT, FINISHED_LIMIT, SCHEDULE_LIMIT = 40, 30, 10
CACHE_SECONDS = 4
CLOCK_MARGIN = timedelta(seconds=1)
WORKER_TIMEOUT = timedelta(seconds=60)
CAPABILITY_ROOM = {'image': 'imagen', 'video': 'video', 'publication': 'publica'}
REQUEUED = {
    'TASK_RETRY_SCHEDULED': 'Reintento en la cola',
    'TASK_RECOVERED': 'Se recuperó y volvió a la cola',
    'TASK_INTEGRATION_DEFERRED': 'Espera a que la conexión esté disponible',
    'VIDEO_RECOVERY_STARTED': 'Se retoma el video',
}
TOOL_CAPABILITY = {name: spec.capability for name, spec in default_registry().tools.items()}

# Qué puede hacer cada worker, con el nombre que ve el usuario y la operación del menú que lo usa.
TOOLS = {
    'dpia.amazon.search': ('Scraping de productos', 'Busca productos en Amazon, con precios y enlaces.', 'scraping'),
    'openai.analysis': ('Análisis con IA', 'Compara, resume y ordena los resultados de los pasos anteriores.', 'busqueda'),
    'dpia.script.adjust': ('Ajuste de guion', 'Adapta un guion a la duración pedida. Lo solicita Bot421.', None),
    'dpia.quote.draft': ('Borrador de presupuesto', 'Elige productos y cantidades del catálogo para un cliente. Lo solicita DPIA B2B.', None),
    'dpia.business.image': ('Generación de imagen', 'Crea las imágenes de un negocio.', 'imagen'),
    'dpia.video.script': ('Guion del video', 'Escribe el guion según la configuración.', 'video'),
    'dpia.video.produce': ('Producción del video', 'Produce el video con HeyGen a partir del guion.', 'video'),
    'dpia.business.publication': ('Publicación del negocio', 'Publica el micrositio del negocio en B2B.', 'publicacion'),
    'dpia.business.catalog': ('Publicación del catálogo', 'Guarda los productos y sus imágenes en el micrositio.', 'publicacion'),
    'dpia.commercial.search': ('Búsqueda comercial', 'Prepara la búsqueda en B2B y consulta los productos.', None),
    'dpia.test.echo': ('Prueba interna', 'Comprueba el circuito sin llamar a proveedores.', None),
}
MCP_TOOLS = {
    'web_search_exa': ('Búsqueda web', 'Busca páginas en internet, por ejemplo de proveedores locales.', 'busqueda'),
    'web_fetch_exa': ('Lectura de páginas web', 'Lee el contenido de las páginas encontradas.', 'busqueda'),
}
# No tienen un worker desplegado o son solo para pruebas: no se ofrecen como alternativas.
HIDDEN_TOOLS = {'dpia.commercial.search', 'dpia.test.echo'}

_cache, _holds, _cache_lock = {}, {}, Lock()


def tool_card(tool_id, mcp_names=None):
    """(nombre, descripción, operación del menú) de una herramienta, incluidas las MCP."""
    if tool_id.startswith('mcp.'):
        name = (mcp_names or {}).get(tool_id)
        return MCP_TOOLS.get(name) or (f'Conexión MCP: {name}' if name else 'Conexión MCP', 'Herramienta de una conexión MCP.', 'busqueda')
    return TOOLS.get(tool_id) or (tool_id, '', None)


def mcp_tool_names(session, tool_ids):
    from .mcp_catalog import uuid_for_tool
    from .mcp_models import tools
    wanted = {uuid_for_tool(tool): tool for tool in tool_ids if tool.startswith('mcp.')}
    if not wanted:
        return {}
    return {wanted[key]: name for key, name in session.execute(
        select(tools.c.id, tools.c.tool_name).where(tools.c.id.in_(wanted))).all()}


def worker_room(tool_id):
    """Las herramientas MCP y las de búsqueda y análisis las atiende el mismo worker."""
    return CAPABILITY_ROOM.get(TOOL_CAPABILITY.get(tool_id), 'busca')


def build_stops(job, events, tasks, attempts, *, planned=False, skill=None, reasoning=False, mcp_names=None,
                feedback=None, hold=None):
    """Reconstruye el recorrido en orden.

    Las fechas se guardan en segundos, unas truncadas y otras redondeadas, así que no
    alcanzan para ordenar: cada intento se ubica después del evento que lo puso en la cola.

    Orden del motor: Dispatcher.submit -> ExecutionManager.prepare -> Planner (solo si el
    pedido no traía pasos) -> Dispatcher guarda -> cola -> TaskBox asigna -> worker ->
    TaskBox recibe -> ExecutionManager.advance -> más pasos, o Dispatcher.complete_result.
    Después de la revisión decide otra vez el Dispatcher: entrega directa (informativa), o
    aprobación -> autoriza -> confirma. Una corrección no vuelve sola a la cola.

    `feedback` es la última opinión de una persona sobre el resultado: no cambia el estado
    del trabajo ni crea un evento. `hold` dice qué espera una tarea que no terminó.
    """
    steps = {task['id']: task for task in tasks}
    pending = sorted(attempts, key=lambda a: (a['started_at'], steps[a['task_id']]['position'], a['number']))
    stops, queued = [], False

    def add(room, at, text, result='done', reason=None, tool=None):
        stop = {'room': room, 'at': iso(at), 'text': text, 'result': result, 'reason': reason, 'tool': tool}
        if stops and stops[-1]['room'] == room:
            stop['at'] = stops[-1]['at']
            stops[-1] = stop
        else:
            stops.append(stop)

    def place():
        attempt = pending.pop(0)
        task = steps[attempt['task_id']]
        result = {'RUNNING': 'active', 'COMPLETED': 'done', 'DEFERRED': 'waiting'}.get(attempt['state'], 'error')
        number = f"paso {task['position'] + 1} de {len(steps)}"
        add('taskbox', attempt['started_at'], f'Autoriza y asigna el {number}')
        add(worker_room(task['tool_id']), attempt['started_at'], number.capitalize() + ' · ' + tool_card(task['tool_id'], mcp_names)[0],
            result, attempt['error_code'], task['tool_id'])
        if attempt['state'] == 'COMPLETED':
            add('taskbox', attempt['finished_at'] or attempt['started_at'], f'Recibe el resultado del {number}')
            add('manager', attempt['finished_at'] or attempt['started_at'], 'Evalúa el resultado del paso')

    def queue(at, text):
        nonlocal queued
        queued = True
        add('cola', at, text)
        if pending:
            place()

    for event in sorted(events, key=lambda e: e['sequence']):
        kind, at, reason = event['type'], event['created_at'], event['reason_code']
        # Un intento sin evento propio se ubica por fecha, solo si la diferencia es clara.
        while queued and pending and pending[0]['started_at'] + CLOCK_MARGIN < at:
            place()
        if kind == 'CREATED':
            add('recepcion', at, 'Llegó la hora programada' if job['schedule_id'] else 'Pedido recibido')
            add('dispatcher', at, 'Recibió y validó el pedido')
            add('manager', at, 'Preparó la ejecución')
            if planned:
                total = '1 paso' if len(steps) == 1 else f'{len(steps)} pasos'
                add('planner', at, f'Armó un plan de {total}' + (f' con la skill {skill}' if skill else ''))
                add('manager', at, 'Recibió el plan')
            add('dispatcher', at, 'Validó y guardó la tarea')
        elif kind == 'SCHEDULED':
            add('dispatcher', at, 'Espera su hora de inicio')
        elif kind == 'QUEUED':
            if reason == 'CORRECTION_RETRY':  # Lo pide una persona: no interviene el Dispatcher.
                add('revision', at, 'Una persona pidió repetirla')
            else:
                add('dispatcher', at, 'Autorizó y encoló la tarea')
            queue(at, 'Espera un worker libre')
        elif kind == 'MANAGER_CONTINUE':
            add('manager', at, 'Paso aceptado, sigue el próximo')
            queue(at, 'Espera un worker libre')
        elif kind in REQUEUED:
            queue(at, REQUEUED[kind])
        elif kind == 'TASK_UNCERTAIN':
            add('incidencias', at, 'El proveedor no confirmó el resultado', 'error', reason)
        elif kind == 'REVIEWING':
            add('manager', at, 'El resultado necesita revisión' if reason == 'MANAGER_RESULT_REQUIRES_REVIEW'
                else 'Resultado aceptado')
            add('dispatcher', at, 'Guardó el resultado final')
            add('revision', at, 'Comprueba si se puede entregar')
        elif kind == 'APPROVED':
            add('revision', at, 'Aprobado automáticamente' if event.get('actor_id') == 'automatic-task-review' else 'Aprobado por una persona')
        elif kind == 'CORRECTION_REQUIRED':
            add('revision', at, 'Necesita una corrección', 'error', reason)
        elif kind == 'READY_FOR_DELIVERY':
            add('dispatcher', at, 'Autorizó la entrega')
            add('entregas', at, 'Lista para entregar')
        elif kind == 'DELIVERED':
            if reason == INFORMATIONAL:
                if (feedback or {}).get('decision') == 'ACCEPTED':
                    add('revision', at, 'Una persona aceptó el resultado')
                add('dispatcher', at, 'Autorizó la entrega directa')
            else:
                add('dispatcher', at, 'Confirmó la entrega')
            add('entregas', at, 'Entregada a DPIA B2B' if job.get('business') is not None else 'Tarea entregada')
        elif kind == 'FAILED':
            if stops and stops[-1]['room'] == 'manager':
                add('manager', at, 'No se pudo continuar', 'error', reason)
            elif stops and stops[-1]['room'] == 'revision' and event.get('actor_id') != 'dispatcher':
                add('revision', at, 'Resultado rechazado', 'error', reason)
            if event.get('actor_id') == 'dispatcher':
                add('dispatcher', at, 'Cerró la tarea con error', 'error', reason)
            add('incidencias', at, 'Tarea fallida', 'error', reason)
        elif kind == 'CANCELLED':
            if reason is None:
                add('dispatcher', at, 'Canceló la tarea a pedido de una persona')
            add('incidencias', at, 'Tarea cancelada', 'error', reason)
    while pending:
        place()

    if stops and job['state'] not in TERMINAL and stops[-1]['result'] == 'done':
        last = stops[-1]
        if reasoning and last['room'] == 'manager':
            last['text'] = 'Evalúa el resultado con IA'
        # En Revisión nadie está trabajando: la tarea espera una decisión o al Dispatcher.
        waiting = last['room'] in ('dispatcher', 'cola', 'revision', 'entregas')
        last['result'] = 'waiting' if waiting else 'active'
    if stops and hold:
        stops[-1]['text'] = hold['title']
    return stops


def explain_hold(session, job, now):
    """Qué espera una tarea con el resultado ya guardado y cómo puede seguir.

    Solo lee: le pregunta a las mismas reglas que usa el Dispatcher, sin cambiar nada.
    `who` es quién tiene que actuar: una persona, el Dispatcher, B2B o nadie.
    """
    from .automatic_task_review import automatic_task
    from .informational_delivery import accepted_video, eligible_result
    from .result_assessment import human_review_allows_delivery, inspect
    def hold(who, title, text):
        return {'who': who, 'title': title, 'text': text}

    later = job['deliver_not_before'] is not None and job['deliver_not_before'] > now and not accepted_video(job)
    if job['state'] == 'CORRECTION_REQUIRED':
        return hold('person', 'Necesita una corrección', 'No se repite sola: hay que iniciar la tarea de nuevo con el cambio pedido.')
    if job['state'] == 'READY_FOR_DELIVERY':
        return (hold('dispatcher', 'Lista para entregar', 'El Dispatcher la entrega en su próxima vuelta.') if automatic_task(session, job)
                else hold('nobody', 'Lista, sin entrega automática', 'El Dispatcher ya autorizó la entrega, pero solo entrega solas las tareas programadas en Mis tareas.'))
    assessment = inspect(session, job)
    review, why = assessment['review_status'], (assessment.get('classification_reason') or '').strip()
    why += '' if not why or why[-1] in '.!?' else '.'
    if review == 'REJECTED':
        return hold('nobody', 'Rechazaste el resultado', 'No se entrega ni se repite sola. Si la necesitás, iniciá la tarea de nuevo.')
    snapshot = job['configuration_snapshot']
    if snapshot.get('business_operation_id') is not None:
        if eligible_result(session, job) is not None:
            return hold('dispatcher', 'Espera la entrega', 'El Dispatcher se la entrega a DPIA B2B ' + (
                'cuando llega su hora.' if later else 'en su próxima vuelta.'))
        return hold('b2b', 'Resultado guardado para DPIA B2B', 'B2B ya puede usarlo, pero no pasó la comprobación para entregarlo.')
    if job['state'] == 'APPROVED':
        if not human_review_allows_delivery(job):
            return hold('person', 'Espera tu revisión', why)
        return hold('dispatcher', 'Aprobada, espera la entrega', 'El Dispatcher la autoriza cuando llega su hora de entrega.' if later
                    else 'El Dispatcher autoriza la entrega en su próxima vuelta.')
    # Lo mismo que comprobaría el Dispatcher si el resultado ya estuviera aceptado.
    accepted = {**job, 'configuration_snapshot': {**snapshot, 'result_assessment': {**snapshot.get('result_assessment', {}), 'review_required': False}}}
    deliverable = eligible_result(session, accepted) is not None
    if review == 'PENDING_REVIEW':
        if later:
            return hold('person', 'Espera su hora de entrega', why + ' Cuando llegue la hora vas a poder aceptarlo o rechazarlo.')
        return hold('person', 'Espera tu revisión', why + (' Si lo aceptás, el Dispatcher lo entrega.' if deliverable
                    else ' Aceptarlo o rechazarlo deja registrada tu opinión, pero esta tarea no tiene entrega automática.'))
    if not deliverable:
        return hold('nobody', 'Terminó, sin entrega automática', 'El resultado está guardado y no necesita tu revisión, pero el Dispatcher no entrega solo este tipo de tarea.')
    return hold('dispatcher', 'Espera la entrega', 'El Dispatcher la entrega cuando llega su hora.' if later else 'El Dispatcher la entrega en su próxima vuelta.')


def holds(session, rows, now):
    """La explicación solo cambia con el trabajo, la opinión de una persona o la hora de entrega."""
    found, missing = {}, {}
    for row in rows:
        if row['state'] not in HELD:
            continue
        later = row['deliver_not_before'] is not None and row['deliver_not_before'] > now
        key = (id(current_app._get_current_object()), row['id'], row['revision'], json.dumps(row['reviews'], sort_keys=True), later)
        with _cache_lock:
            known = _holds.get(key)
        if known is None:
            missing[row['id']] = key
        found[row['id']] = known
    if missing:
        for job in session.execute(select(m.jobs).where(m.jobs.c.id.in_(missing))).mappings().all():
            found[job['id']] = explain_hold(session, dict(job), now)
            with _cache_lock:
                if len(_holds) >= 2000:
                    _holds.clear()
                _holds[missing[job['id']]] = found[job['id']]
    return found


def job_label(row, names):
    name = names.get(row['legacy_task_id']) or row['objective'] or row['instructions'] or 'Tarea sin nombre'
    name = ' '.join(name.split())
    return name if len(name) <= 90 else name[:89].rstrip() + '…'


def snapshot(session, principal, now):
    """Tareas en curso y terminadas en las últimas 24 horas, solo las del usuario."""
    repo, since = ReadRepository(session, principal), now - timedelta(hours=24)
    columns = [m.jobs.c[name] for name in ('id', 'agent_id', 'schedule_id', 'legacy_task_id', 'state', 'created_at', 'revision', 'deliver_not_before')]
    columns += [m.jobs.c.request_snapshot['objective'].as_string().label('objective'),
                m.jobs.c.request_snapshot['instructions'].as_string().label('instructions'),
                m.jobs.c.configuration_snapshot['planning_skill']['id'].as_string().label('skill'),
                m.jobs.c.configuration_snapshot['manager_pending']['task_id'].as_string().label('reasoning'),
                m.jobs.c.configuration_snapshot['business_operation_id'].as_integer().label('business'),
                m.jobs.c.configuration_snapshot['result_reviews'].label('reviews')]
    active = session.execute(select(*columns).where(repo.job_filter(), m.jobs.c.state.not_in(TERMINAL))
        .order_by(m.jobs.c.created_at.desc(), m.jobs.c.id).limit(ACTIVE_LIMIT)).mappings().all()
    finished = session.execute(select(*columns).where(repo.job_filter(), m.jobs.c.state.in_(TERMINAL),
        m.jobs.c.finished_at >= since)
        .order_by(m.jobs.c.finished_at.desc(), m.jobs.c.id).limit(FINISHED_LIMIT)).mappings().all()
    # Los totales no dependen de cuántas tareas se dibujan.
    open_counts = dict(session.execute(select(m.jobs.c.state, func.count()).where(
        repo.job_filter(), m.jobs.c.state.not_in(TERMINAL)).group_by(m.jobs.c.state)).all())
    done_counts = dict(session.execute(select(m.jobs.c.state, func.count()).where(
        repo.job_filter(), m.jobs.c.state.in_(TERMINAL), m.jobs.c.finished_at >= since)
        .group_by(m.jobs.c.state)).all())
    rows = sorted([*active, *finished], key=lambda row: (row['created_at'], row['id']))
    ids = [row['id'] for row in rows]

    events, tasks, attempts, names = defaultdict(list), defaultdict(list), defaultdict(list), {}
    planned, mcp_names = set(), {}
    if ids:
        owner = principal.owner_id
        for row in session.execute(select(m.events.c.job_id, m.events.c.sequence, m.events.c.type,
                m.events.c.reason_code, m.events.c.actor_id, m.events.c.created_at).where(
                m.events.c.owner_id == owner, m.events.c.job_id.in_(ids))).mappings():
            events[row['job_id']].append(row)
        for row in session.execute(select(m.tasks.c.id, m.tasks.c.job_id, m.tasks.c.position, m.tasks.c.tool_id)
                .where(m.tasks.c.owner_id == owner, m.tasks.c.job_id.in_(ids))).mappings():
            tasks[row['job_id']].append(row)
        mcp_names = mcp_tool_names(session, {task['tool_id'] for found in tasks.values() for task in found})
        for row in session.execute(select(m.tasks.c.job_id, m.attempts.c.task_id, m.attempts.c.number,
                m.attempts.c.state, m.attempts.c.error_code, m.attempts.c.started_at, m.attempts.c.finished_at)
                .join(m.tasks, (m.tasks.c.id == m.attempts.c.task_id) & (m.tasks.c.owner_id == m.attempts.c.owner_id))
                .where(m.attempts.c.owner_id == owner, m.tasks.c.job_id.in_(ids))).mappings():
            attempts[row['job_id']].append(row)
        # El Planner deja su consumo registrado en el mismo instante en que se guarda la tarea.
        planned = set(session.execute(select(m.usage.c.job_id).join(m.jobs, (m.jobs.c.id == m.usage.c.job_id)
            & (m.jobs.c.owner_id == m.usage.c.owner_id)).where(m.usage.c.owner_id == owner, m.usage.c.job_id.in_(ids),
            m.usage.c.created_at <= m.jobs.c.created_at)).scalars())
        legacy = {row['legacy_task_id'] for row in rows if row['legacy_task_id'] is not None}
        if legacy:
            from services.agent_configuration import agentes, tareas
            names = dict(session.execute(select(tareas.c.id, tareas.c.nombre).join(
                agentes, agentes.c.id == tareas.c.agente_id).where(
                agentes.c.usuario_id == owner, tareas.c.id.in_(legacy))).all())

    capabilities = set()
    for value in session.execute(select(m.workers.c.capabilities).where(
            m.workers.c.heartbeat_at >= now - WORKER_TIMEOUT)).scalars():
        capabilities.update(value or [])
    upcoming = session.execute(select(m.schedules.c.legacy_task_id, m.schedules.c.next_run_at,
        m.schedules.c.definition['request']['objective'].as_string().label('objective'),
        m.schedules.c.definition['request']['instructions'].as_string().label('instructions')).where(
        m.schedules.c.owner_id == principal.owner_id, m.schedules.c.enabled.is_(True),
        m.schedules.c.next_run_at.is_not(None)).order_by(m.schedules.c.next_run_at).limit(SCHEDULE_LIMIT)).mappings().all()

    held = holds(session, rows, now)
    opinions = {row['id']: max((row['reviews'] or {}).values(), key=lambda entry: entry.get('reviewed_at') or '', default=None) for row in rows}
    reviewing = sum(open_counts.get(state, 0) for state in HELD)
    return {
        'jobs': [{'id': row['id'], 'agent_id': row['agent_id'], 'state': row['state'],
                  'label': job_label(row, names), 'schedule_id': row['schedule_id'], 'skill': row['skill'], 'hold': held.get(row['id']),
                  'stops': build_stops(row, events[row['id']], tasks[row['id']], attempts[row['id']],
                                       planned=row['id'] in planned, skill=row['skill'],
                                       reasoning=row['reasoning'] is not None, mcp_names=mcp_names,
                                       feedback=opinions[row['id']], hold=held.get(row['id']))} for row in rows],
        'totals': {'active': sum(open_counts.values()) - open_counts.get('QUEUED', 0) - open_counts.get('SCHEDULED', 0) - reviewing,
                   'reviewing': reviewing,
                   'waiting': open_counts.get('QUEUED', 0) + open_counts.get('SCHEDULED', 0),
                   'delivered': done_counts.get('DELIVERED', 0),
                   'failed': done_counts.get('FAILED', 0), 'cancelled': done_counts.get('CANCELLED', 0)},
        'truncated': sum(open_counts.values()) > len(active),
        'workers': {'busca': bool(capabilities & {'search', 'analysis', 'mcp'}), 'imagen': 'image' in capabilities,
                    'video': 'video' in capabilities, 'publica': 'publication' in capabilities},
        'upcoming': [{'label': job_label(row, names), 'at': iso(row['next_run_at'])} for row in upcoming],
    }


def office_user(session, scope):
    principal = authenticate(session)
    if principal.kind != 'SESSION':
        raise EngineError('session_required', 403)
    principal.require(scope)
    return principal


@api.get('/office')
def office_snapshot():
    """La página pregunta cada pocos segundos: se comparte la respuesta por usuario y,
    si nada cambió desde `version`, no se la vuelve a enviar."""
    arguments({'version'})
    with get_db_session() as session:
        # El permiso se comprueba en cada pedido; solo se comparten los datos.
        principal = office_user(session, 'jobs:read')
        key = (id(current_app._get_current_object()), principal.owner_id)
        with _cache_lock:
            cached = _cache.get(key)
        if cached is None or monotonic() - cached[0] > CACHE_SECONDS:
            data = snapshot(session, principal, now_utc())
            version = sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]
            cached = (monotonic(), version, data)
            with _cache_lock:
                if len(_cache) >= 500:
                    _cache.clear()
                _cache[key] = cached
    _, version, data = cached
    if request.args.get('version') == version:
        return jsonify(api_version=API_VERSION, version=version, unchanged=True)
    return jsonify(api_version=API_VERSION, version=version, unchanged=False, **data)


def room_tools(session, owner_id, reasoner):
    """Alternativas de cada sala. `enabled` es None cuando no se puede saber sin llamar al proveedor."""
    from .mcp_repository import MCPRepository, tool_id
    from .provider_access import available
    scraper, planner = available(session, 'dpia-scraper'), available(session, reasoner)
    enabled = {'dpia.amazon.search': scraper, 'openai.analysis': planner, 'dpia.video.script': planner,
               'dpia.business.image': available(session, 'codex'), 'dpia.script.adjust': available(session, 'codex'),
               'dpia.quote.draft': available(session, 'codex')}
    names = {}
    for row in MCPRepository(session.connection()).catalog(owner_id):
        names[tool_id(row['id'])] = row['tool_name']
    found = [(tool, enabled.get(tool)) for tool in TOOL_CAPABILITY if tool not in HIDDEN_TOOLS]
    found += [(tool, True) for tool in names]
    result = []
    for tool, state in found:
        name, text, operation = tool_card(tool, names)
        result.append({'id': tool, 'room': worker_room(tool), 'name': name, 'text': text, 'operation': operation, 'enabled': state})
    return result


@api.get('/office/operations')
def office_operations():
    """Qué puede iniciar el usuario desde la oficina. No llama a ningún proveedor."""
    from services.agent_configuration import agentes, tareas
    from .integrations import BY_PROVIDER, active_reasoning_provider
    from .owner_identity import owner_email
    from .pause_control import pause_state
    from .provider_access import can_use
    arguments()
    with get_db_session() as session:
        principal = office_user(session, 'jobs:create')
        repo, agents, videos = ReadRepository(session, principal), [], []
        reasoner = BY_PROVIDER[active_reasoning_provider(session.connection())]
        rows = session.execute(select(m.agents).where(repo.agent_filter(), m.agents.c.configuration_state == 'ENABLED')
            .order_by(m.agents.c.updated_at.desc(), m.agents.c.id).limit(20)).mappings().all()
        usable = [row for row in rows if not any(pause_state(session, row).values())]
        for row in usable:
            name = row['name']
            if row['legacy_agent_id'] is not None:
                try:
                    name = owner_email(session, row['owner_id'])
                except EngineError:
                    pass  # Sin correo válido alcanza con el nombre guardado.
            agents.append({'id': row['id'], 'name': name, 'limits': row['limits'],
                           'scraping': can_use(session, row, 'dpia-scraper'), 'planning': can_use(session, row, reasoner)})
        linked = [row['legacy_agent_id'] for row in usable if row['legacy_agent_id'] is not None]
        if linked:
            for task in session.execute(select(tareas.c.id, tareas.c.nombre).join(agentes, agentes.c.id == tareas.c.agente_id)
                    .where(agentes.c.usuario_id == principal.owner_id, tareas.c.agente_id.in_(linked),
                           tareas.c.tipo == 'VIDEO_GENERAR', tareas.c.habilitada.is_(True),
                           tareas.c.parametros['_deleted_at'].as_string().is_(None))
                    .order_by(tareas.c.id.desc()).limit(50)).mappings():
                videos.append({'id': task['id'], 'name': task['nombre'] or 'Video sin nombre'})
        tools = room_tools(session, principal.owner_id, reasoner)
    schema = default_registry().tools['dpia.amazon.search'].input_schema['properties']
    return jsonify(api_version=API_VERSION, agents=agents, videos=videos, tools=tools, countries=schema['country']['enum'])


@api.post('/office/videos/<int:task_id>/run')
def office_run_video(task_id):
    """Ejecuta ahora un video ya configurado, con las mismas reglas que usa DPIA B2B."""
    from services.agent_configuration import agentes, tareas
    from .immediate_tasks import schedule_now
    arguments()
    body = json_body()
    if set(body) != {'request_id'}:
        raise EngineError('invalid_contract')
    with get_db_session() as session:
        principal = office_user(session, 'jobs:create')
        require_session_write(principal, 'manage-agents')
        principal.require('rest:write')
        source = session.execute(select(tareas.c.agente_id).join(agentes, agentes.c.id == tareas.c.agente_id).where(
            tareas.c.id == task_id, agentes.c.usuario_id == principal.owner_id)).scalar()
        if source is None:
            raise EngineError('task_not_found', 404)
        result = schedule_now(session.connection(), {'operation': 'run_existing_task_now', 'owner_id': principal.owner_id,
            'source_agent_id': source, 'task_id': task_id, 'request_id': body['request_id']})
    return jsonify(api_version=API_VERSION, schedule_id=result['schedule']['id'], replayed=result['replayed']), 202
