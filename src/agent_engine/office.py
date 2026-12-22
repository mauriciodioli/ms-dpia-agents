"""Oficina de Agents: por qué salas pasó cada tarea del usuario. Solo lectura.

Todo sale de los registros que el motor ya guarda (ae_events, ae_attempts, ae_tasks,
ae_workers). No se escribe nada y no se muestra nada que no esté registrado.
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
from .api import api, arguments
from .auth import authenticate, now_utc
from .contracts import API_VERSION, iso
from .errors import EngineError
from .repository import ReadRepository
from .tools import default_registry

TERMINAL = ('DELIVERED', 'FAILED', 'CANCELLED')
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

_cache, _cache_lock = {}, Lock()


def worker_room(tool_id):
    """Las herramientas MCP y las de búsqueda y análisis las atiende el mismo worker."""
    return CAPABILITY_ROOM.get(TOOL_CAPABILITY.get(tool_id), 'busca')


def build_stops(job, events, tasks, attempts):
    """Reconstruye el recorrido en orden.

    Las fechas se guardan en segundos, unas truncadas y otras redondeadas, así que no
    alcanzan para ordenar: cada intento se ubica después del evento que lo puso en la cola.
    """
    steps = {task['id']: task for task in tasks}
    pending = sorted(attempts, key=lambda a: (a['started_at'], steps[a['task_id']]['position'], a['number']))
    stops, queued = [], False

    def add(room, at, text, result='done', reason=None):
        stop = {'room': room, 'at': iso(at), 'text': text, 'result': result, 'reason': reason}
        if stops and stops[-1]['room'] == room:
            stop['at'] = stops[-1]['at']
            stops[-1] = stop
        else:
            stops.append(stop)

    def place():
        attempt = pending.pop(0)
        task = steps[attempt['task_id']]
        result = {'RUNNING': 'active', 'COMPLETED': 'done', 'DEFERRED': 'waiting'}.get(attempt['state'], 'error')
        add(worker_room(task['tool_id']), attempt['started_at'],
            f"Paso {task['position'] + 1} de {len(steps)}", result, attempt['error_code'])
        if attempt['state'] == 'COMPLETED':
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
            add('planner', at, 'Plan listo: 1 paso' if len(steps) == 1 else f'Plan listo: {len(steps)} pasos')
        elif kind == 'SCHEDULED':
            add('dispatcher', at, 'Espera su hora de inicio')
        elif kind == 'QUEUED':
            add('dispatcher', at, 'Tarea autorizada')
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
            add('revision', at, 'Se revisa el resultado')
        elif kind == 'APPROVED':
            add('revision', at, 'Resultado aprobado')
        elif kind == 'CORRECTION_REQUIRED':
            add('revision', at, 'Necesita una corrección', 'error', reason)
        elif kind == 'READY_FOR_DELIVERY':
            add('entregas', at, 'Lista para entregar')
        elif kind == 'DELIVERED':
            add('entregas', at, 'Tarea entregada')
        elif kind == 'FAILED':
            if stops and stops[-1]['room'] == 'manager':
                add('manager', at, 'No se pudo continuar', 'error', reason)
            add('incidencias', at, 'Tarea fallida', 'error', reason)
        elif kind == 'CANCELLED':
            add('incidencias', at, 'Tarea cancelada', 'error', reason)
    while pending:
        place()

    if stops and job['state'] not in TERMINAL and stops[-1]['result'] == 'done':
        last = stops[-1]
        waiting = last['room'] in ('dispatcher', 'cola', 'entregas') or job['state'] == 'APPROVED'
        last['result'] = 'waiting' if waiting else 'active'
    return stops


def job_label(row, names):
    name = names.get(row['legacy_task_id']) or row['objective'] or row['instructions'] or 'Tarea sin nombre'
    name = ' '.join(name.split())
    return name if len(name) <= 90 else name[:89].rstrip() + '…'


def snapshot(session, principal, now):
    """Tareas en curso y terminadas en las últimas 24 horas, solo las del usuario."""
    repo, since = ReadRepository(session, principal), now - timedelta(hours=24)
    columns = [m.jobs.c[name] for name in ('id', 'agent_id', 'schedule_id', 'legacy_task_id', 'state', 'created_at')]
    columns += [m.jobs.c.request_snapshot['objective'].as_string().label('objective'),
                m.jobs.c.request_snapshot['instructions'].as_string().label('instructions')]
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
    if ids:
        owner = principal.owner_id
        for row in session.execute(select(m.events.c.job_id, m.events.c.sequence, m.events.c.type,
                m.events.c.reason_code, m.events.c.created_at).where(
                m.events.c.owner_id == owner, m.events.c.job_id.in_(ids))).mappings():
            events[row['job_id']].append(row)
        for row in session.execute(select(m.tasks.c.id, m.tasks.c.job_id, m.tasks.c.position, m.tasks.c.tool_id)
                .where(m.tasks.c.owner_id == owner, m.tasks.c.job_id.in_(ids))).mappings():
            tasks[row['job_id']].append(row)
        for row in session.execute(select(m.tasks.c.job_id, m.attempts.c.task_id, m.attempts.c.number,
                m.attempts.c.state, m.attempts.c.error_code, m.attempts.c.started_at, m.attempts.c.finished_at)
                .join(m.tasks, (m.tasks.c.id == m.attempts.c.task_id) & (m.tasks.c.owner_id == m.attempts.c.owner_id))
                .where(m.attempts.c.owner_id == owner, m.tasks.c.job_id.in_(ids))).mappings():
            attempts[row['job_id']].append(row)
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

    return {
        'jobs': [{'id': row['id'], 'agent_id': row['agent_id'], 'state': row['state'],
                  'label': job_label(row, names),
                  'stops': build_stops(row, events[row['id']], tasks[row['id']], attempts[row['id']])} for row in rows],
        'totals': {'active': sum(open_counts.values()) - open_counts.get('QUEUED', 0) - open_counts.get('SCHEDULED', 0),
                   'waiting': open_counts.get('QUEUED', 0) + open_counts.get('SCHEDULED', 0),
                   'delivered': done_counts.get('DELIVERED', 0),
                   'failed': done_counts.get('FAILED', 0), 'cancelled': done_counts.get('CANCELLED', 0)},
        'truncated': sum(open_counts.values()) > len(active),
        'workers': {'busca': bool(capabilities & {'search', 'analysis', 'mcp'}), 'imagen': 'image' in capabilities,
                    'video': 'video' in capabilities, 'publica': 'publication' in capabilities},
        'upcoming': [{'label': job_label(row, names), 'at': iso(row['next_run_at'])} for row in upcoming],
    }


@api.get('/office')
def office_snapshot():
    """La página pregunta cada pocos segundos: se comparte la respuesta por usuario y,
    si nada cambió desde `version`, no se la vuelve a enviar."""
    arguments({'version'})
    with get_db_session() as session:
        # El permiso se comprueba en cada pedido; solo se comparten los datos.
        principal = authenticate(session)
        if principal.kind != 'SESSION':
            raise EngineError('session_required', 403)
        principal.require('jobs:read')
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
