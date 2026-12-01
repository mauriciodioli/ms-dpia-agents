"""Owner-scoped business planning using the existing scheduler and job records."""
from datetime import timedelta
from hashlib import sha256
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select
from . import models as m
from .api import engine
from .auth import Principal, SCOPES, active_user, now_utc
from .dispatcher import Dispatcher, public_schedule
from .contracts import SCHEDULE_CREATE
from .errors import EngineError
from .management import locked_agent

ACTOR = 'business-creation'
OPERATIONS = {
    2: 'Mercado, demanda y tendencias', 3: 'Competidores, precios y promociones',
    4: 'Reputación y necesidades insatisfechas', 5: 'Viabilidad, inversión y riesgos',
    6: 'Requisitos legales y habilitaciones', 7: 'Proveedores, productos e insumos',
    8: 'Selección preliminar de productos y categorías', 9: 'Borrador de identidad y posicionamiento',
    14: 'Inversión inicial y capital de trabajo', 15: 'Estimación de costos unitarios y recetas',
    16: 'Estimación de precios, márgenes y equilibrio', 17: 'Proyección de caja',
    19: 'Opciones de entregas y cobros', 20: 'Diagnóstico SEO y posicionamiento',
    23: 'Borrador de campaña publicitaria', 24: 'Borrador del calendario de marketing',
    25: 'Segmentos y oportunidades de clientes, sin datos personales',
    33: 'Oportunidades de expansión y optimización',
}
MONITORS = {
    26: (7, 'Actualizá el listado de proveedores e insumos con fuentes vigentes.'),
    27: (16, 'Monitoreá cambios de costos, precios y disponibilidad con fuentes vigentes.'),
    30: (3, 'Compará competidores, precios y promociones con fuentes vigentes.'),
}
TAG = re.compile(r'^\[op-(\d{2})\]\s+(.+)$', re.MULTILINE)


def _definition(objective, limits, when):
    return {'timezone': 'UTC', 'frequency': 'ONCE', 'weekdays': [],
            'execution_date': when.date().isoformat(),
            'execution_time': when.strftime('%H:%M'), 'delivery_time': when.strftime('%H:%M'),
            'dst_policy': 'REJECT_AMBIGUOUS_OR_NONEXISTENT',
            'request': {'objective': objective, 'skill': True, 'skill_id': ACTOR, 'limits': limits}}


def _schedules(owner):
    return select(m.schedules).where(m.schedules.c.owner_id == owner,
        m.schedules.c.definition['author']['actor_id'].as_string() == ACTOR,
        m.schedules.c.definition['request']['skill_id'].as_string() == ACTOR)


def _project(conn, schedule):
    owner = schedule['owner_id']
    job = conn.execute(select(m.jobs).where(m.jobs.c.owner_id == owner,
        m.jobs.c.schedule_id == schedule['id']).order_by(m.jobs.c.created_at.desc()).limit(1)).mappings().first()
    plan = {'schedule': public_schedule(schedule), 'job': None, 'tasks': [], 'operations': {},
            'consumption': [], 'monitors': {}, 'error': None}
    if not job:
        failure = conn.execute(select(m.agent_events.c.details).where(
            m.agent_events.c.owner_id == owner, m.agent_events.c.agent_id == schedule['agent_id'],
            m.agent_events.c.action == 'SCHEDULE_RUN_FAILED',
            m.agent_events.c.details['schedule_id'].as_string() == schedule['id'])
            .order_by(m.agent_events.c.created_at.desc()).limit(1)).scalar()
        plan['error'] = (failure or {}).get('reason_code')
        return plan
    result = conn.execute(select(m.results.c.id).where(m.results.c.owner_id == owner,
        m.results.c.job_id == job['id']).order_by(m.results.c.version.desc()).limit(1)).scalar()
    tasks = conn.execute(select(m.tasks).where(m.tasks.c.owner_id == owner,
        m.tasks.c.job_id == job['id']).order_by(m.tasks.c.position)).mappings().all()
    plan['job'] = {'id': job['id'], 'state': job['state'], 'error': job['error_code'],
                   'engine': job['configuration_snapshot'].get('reasoning_provider'), 'result_id': result}
    plan['tasks'] = [{'id': task['id'], 'tool': task['tool_id'], 'state': task['state']} for task in tasks]
    if tasks:
        plan['operations']['1'] = {'task_id': tasks[0]['id'], 'text': 'Objetivo planificado por Agents.'}
    decision = job['configuration_snapshot'].get('manager_latest_decision') or {}
    if result and decision.get('decision') != 'REJECT' and job['state'] not in (
            'FAILED', 'CANCELLED', 'CORRECTION_REQUIRED'):
        for task in tasks:
            if task['tool_id'] != 'openai.analysis' or task['state'] != 'COMPLETED':
                continue
            summary = (task['output'] or {}).get('summary', '')
            if isinstance(summary, str):
                for code, text in TAG.findall(summary):
                    if int(code) in OPERATIONS and text.strip() and text.strip() != 'SIN EVIDENCIA':
                        plan['operations'][str(int(code))] = {
                            'task_id': task['id'], 'result_id': result, 'text': text[:1800]}
    monitors = conn.execute(select(m.schedules).where(m.schedules.c.owner_id == owner,
        m.schedules.c.agent_id == schedule['agent_id'],
        m.schedules.c.definition['business_monitor']['parent'].as_string() == schedule['id'])).mappings()
    for monitor in monitors:
        code = str(monitor['definition']['business_monitor']['operation'])
        plan['monitors'][code] = public_schedule(monitor)
    return _with_usage(conn, job, plan)


def _with_usage(conn, job, plan):
    owner = job['owner_id']
    usage = select(m.usage.c.provider_id, m.usage.c.calls, m.usage.c.input_tokens, m.usage.c.output_tokens,
                   m.usage.c.verified, m.usage.c.cost, m.usage.c.currency).where(
                   m.usage.c.owner_id == owner, m.usage.c.job_id == job['id'])
    plan['consumption'] = [dict(row) for row in conn.execute(usage).mappings()]
    return plan


def business_progress(body):
    owner = body.get('owner_id')
    start = body.get('operation') == 'start_business'
    fields = {'operation', 'owner_id'}
    if start:
        fields.add('objective')
    elif 'schedule_id' in body:
        fields.add('schedule_id')
        try:
            if str(UUID(body['schedule_id'])) != body['schedule_id']:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise EngineError('invalid_contract') from None
    if type(owner) is not int or owner < 1 or set(body) != fields:
        raise EngineError('invalid_contract')
    with engine().begin() as conn:
        active_user(conn, owner)
        if not start:
            query = _schedules(owner)
            if 'schedule_id' in body:
                query = query.where(m.schedules.c.id == body['schedule_id'])
            schedule = conn.execute(query.order_by(m.schedules.c.created_at.desc(),
                m.schedules.c.id.desc()).limit(1)).mappings().first()
            return {'owner_id': owner, 'business': _project(conn, schedule) if schedule else None}
        objective = body['objective']
        if not isinstance(objective, str) or not 1 <= len(objective.strip()) <= 4000:
            raise EngineError('invalid_objective')
        objective = objective.strip()
        principal = Principal(owner, 'PWA_SERVICE', ACTOR, SCOPES, True, frozenset())
        candidates = conn.execute(select(m.agents.c.id).where(m.agents.c.owner_id == owner,
            m.agents.c.configuration_state == 'ENABLED', m.agents.c.legacy_agent_id.is_not(None),
            ~select(m.agent_deletions.c.agent_id).where(
                m.agent_deletions.c.agent_id == m.agents.c.id).exists()).order_by(m.agents.c.id).limit(2)).scalars().all()
        if len(candidates) != 1:
            raise EngineError('business_agent_required', 409)
        agent = locked_agent(conn, principal, candidates[0])
        from .pause_control import require_unpaused
        require_unpaused(conn, agent)
        key = 'business:' + sha256(objective.encode()).hexdigest()
        schedule_id = str(uuid5(NAMESPACE_URL, f'ms-dpia-agents:{owner}:{agent["id"]}:{key}'))
        schedule = conn.execute(_schedules(owner).where(m.schedules.c.id == schedule_id)).mappings().first()
        if not schedule:
            if agent['limits']['max_tool_calls'] < 2:
                raise EngineError('business_budget_insufficient', 409)
            now = now_utc()
            when = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
            schedule, _ = Dispatcher(conn, now=now).create_schedule(principal, agent['id'],
                _definition(objective, agent['limits'], when), key)
        return {'owner_id': owner, 'business': _project(conn, schedule)}

def schedule_monitors(dispatcher, job):
    """Reuse an existing authorized recurring timetable after its dependency exists."""
    conn = dispatcher.conn
    owner = job['owner_id']
    root = conn.execute(_schedules(owner).where(m.schedules.c.id == job['schedule_id'])).mappings().first()
    if not root:
        return
    operations = _project(conn, root)['operations']
    if not operations:
        return
    principal = dispatcher._scheduled_author(root)
    agent = locked_agent(conn, principal, job['agent_id'])
    from .pause_control import require_unpaused
    from .point_ledger import policy
    from services.agent_point_status import point_status
    require_unpaused(conn, agent)
    source = policy(conn, agent)
    if not source or not source['presupuesto_puntos_periodo']:
        return
    activation = conn.execute(select(m.agent_events.c.details).where(m.agent_events.c.owner_id == owner,
        m.agent_events.c.agent_id == agent['id'], m.agent_events.c.action == 'PWA_ACTIVATED').limit(1)).scalar()
    if activation and activation.get('execution_enabled') is False:
        return
    balance = point_status(conn, owner, agent['id'], source['presupuesto_puntos_periodo'],
                          source['periodo_presupuesto'], source['zona_horaria'], dispatcher.now)
    if balance['effective_remaining'] < 1:
        return
    candidates = conn.execute(select(m.schedules).where(m.schedules.c.owner_id == owner,
        m.schedules.c.agent_id == agent['id'], m.schedules.c.enabled.is_(True),
        m.schedules.c.legacy_task_id.is_not(None),
        m.schedules.c.definition['frequency'].as_string().in_(('DAILY', 'WEEKLY')))
        .order_by(m.schedules.c.created_at.desc()).limit(1)).mappings().first()
    if not candidates:
        return
    from .configured_task_repository import ConfiguredTaskRepository
    configured = ConfiguredTaskRepository(conn).rows(agent, candidates['legacy_task_id'])
    if not configured or not configured[0]['habilitada'] or (configured[0]['parametros'] or {}).get('_deleted_at'):
        return
    timing = {key: value for key, value in candidates['definition'].items()
              if key in SCHEDULE_CREATE['properties']}
    for operation, (dependency, objective) in MONITORS.items():
        if str(dependency) not in operations:
            continue
        request = {**root['definition']['request'],
                   'objective': objective + '\nNegocio: ' + root['definition']['request']['objective']}
        if len(request['objective']) > 4000:
            continue
        saved, created = dispatcher.create_schedule(principal, agent['id'], {**timing, 'request': request},
                                                   f'business-monitor:{root["id"]}:{operation}')
        if created:
            definition = {**saved['definition'], 'business_monitor': {'parent': root['id'], 'operation': operation}}
            from sqlalchemy import update
            conn.execute(update(m.schedules).where(m.schedules.c.owner_id == owner,
                m.schedules.c.id == saved['id']).values(definition=definition))
