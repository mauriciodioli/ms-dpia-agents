"""Owner-scoped business planning using the existing scheduler and job records."""
import json
from datetime import timedelta
from hashlib import sha256
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select, update
from . import models as m
from .api import engine
from .auth import Principal, SCOPES, active_user, now_utc
from .dispatcher import Dispatcher, public_schedule
from .contracts import SCHEDULE_CREATE
from .errors import EngineError
from .management import locked_agent

ACTOR = 'business-creation'
PREPARATION = 'business-content-preparation'
CONTENT = 34
DEPENDENCIES = ('7', '8', '9')
BUSY = ('CREATED', 'SCHEDULED', 'QUEUED', 'RUNNING', 'REVIEWING', 'APPROVED', 'READY_FOR_DELIVERY')
CONTENT_FIELDS = {
    'identity', 'title', 'description', 'country', 'city', 'postal_code', 'scope',
    'category', 'language', 'offers', 'currency', 'visual_direction', 'video_script',
}
CONTENT_INSTRUCTIONS = (
    'Prepará contenido comercial usando exclusivamente la evidencia suministrada. '
    'Identificá faltantes de país, ciudad, código postal, ámbito, categoría e idioma. '
    'Incluí título, descripción, identidad, productos, servicios, precios y moneda solamente si hay respaldo. '
    'Proponé una dirección visual coherente de imágenes ilustrativas y un guion de 15 segundos '
    'de hasta 60 palabras. No inventes datos, no hagas nuevas búsquedas ni afirmes haber publicado nada. '
    'Devuelve un objeto JSON sin markdown con estas claves exactas: '
    + ', '.join(sorted(CONTENT_FIELDS))
    + '. Usa null cuando falte un dato. offers debe ser una lista de textos con la evidencia de precios disponible.'

)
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


def content_from_summary(summary):
    if not isinstance(summary, str) or len(summary) > 16000:
        return None
    try:
        values = json.loads(summary)
    except (ValueError, RecursionError):
        return None
    if not isinstance(values, dict) or set(values) != CONTENT_FIELDS:
        return None
    offers = values['offers']
    if (not isinstance(offers, list) or len(offers) > 40
            or any(not isinstance(offer, str) or not offer.strip() or len(offer) > 500 for offer in offers)):
        return None
    for key in CONTENT_FIELDS - {'offers'}:
        value = values[key]
        limit = 120 if key == 'title' else 1500
        if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > limit):
            return None
    if values['video_script'] and len(values['video_script'].split()) > 60:
        return None
    if values['currency'] and not re.fullmatch('[A-Z]{3}', values['currency']):
        return None
    return values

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


def _business_reference(owner, reference):
    # Historical links can refer either to the ONCE registration or its job.
    return _schedules(owner).where(
        (m.schedules.c.id == reference) |
        select(m.jobs.c.id).where(m.jobs.c.id == reference, m.jobs.c.owner_id == owner,
            m.jobs.c.schedule_id == m.schedules.c.id).exists())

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
    children = conn.execute(select(m.schedules).where(
        m.schedules.c.owner_id == owner, m.schedules.c.agent_id == schedule['agent_id'],
        m.schedules.c.definition['business_content_parent'].as_string() == schedule['id'])
        .order_by(m.schedules.c.created_at, m.schedules.c.id)).mappings().all()
    plan['content'] = {'available': all(key in plan['operations'] for key in DEPENDENCIES)}
    if children:
        child = children[-1]
        child_job = conn.execute(select(m.jobs).where(
            m.jobs.c.owner_id == owner, m.jobs.c.schedule_id == child['id'])
            .order_by(m.jobs.c.created_at.desc()).limit(1)).mappings().first()
        if child_job:
            plan['content']['state'] = child_job['state']
            plan['content']['error'] = child_job['error_code']
            stored = conn.execute(select(m.results).where(
                m.results.c.owner_id == owner, m.results.c.job_id == child_job['id'])
                .order_by(m.results.c.version.desc()).limit(1)).mappings().first()
            decision = child_job['configuration_snapshot'].get('manager_latest_decision') or {}
            content = content_from_summary(stored['payload'].get('summary')) if stored else None
            if (content is not None and child_job['state'] in ('REVIEWING', 'APPROVED', 'READY_FOR_DELIVERY', 'DELIVERED')
                    and decision.get('decision') == 'ACCEPT'):
                plan['operations'][str(CONTENT)] = {
                    'task_id': decision.get('task_id'), 'result_id': stored['id'],
                    'text': stored['payload']['summary'], 'content': content}
        else:
            plan['content']['state'] = 'SCHEDULED' if child['enabled'] else 'FAILED'
    return _with_usage(conn, job, plan)


def _with_usage(conn, job, plan):
    owner = job['owner_id']
    usage = select(m.usage.c.provider_id, m.usage.c.calls, m.usage.c.input_tokens, m.usage.c.output_tokens,
                   m.usage.c.verified, m.usage.c.cost, m.usage.c.currency).where(
                   m.usage.c.owner_id == owner, m.usage.c.job_id == job['id'])
    plan['consumption'] = [dict(row) for row in conn.execute(usage).mappings()]
    return plan


def _continue_content(conn, schedule, plan):
    if (str(CONTENT) in plan['operations'] or plan.get('content', {}).get('state') in BUSY):
        return
    if not plan.get('content', {}).get('available'):
        raise EngineError('business_dependencies_pending', 409)
    owner = schedule['owner_id']
    principal = Principal(owner, 'PWA_SERVICE', PREPARATION, SCOPES, True, frozenset())
    agent = locked_agent(conn, principal, schedule['agent_id'])
    from .pause_control import require_unpaused
    require_unpaused(conn, agent)
    from .provider_access import can_use
    if not can_use(conn, agent, 'codex'):
        raise EngineError('business_codex_unavailable', 409)
    # This row lock serializes continuation and preserves all previous attempts.
    plan = _project(conn, schedule)
    if str(CONTENT) in plan['operations'] or plan.get('content', {}).get('state') in BUSY:
        return
    attempts = conn.execute(select(m.schedules.c.id).where(
        m.schedules.c.owner_id == owner,
        m.schedules.c.definition['business_content_parent'].as_string() == schedule['id'])
        .with_for_update()).scalars().all()
    evidence = '\n'.join(f'{OPERATIONS[int(key)]}: {plan["operations"][key]["text"][:1500]}'
                         for key in DEPENDENCIES)
    now = now_utc()
    when = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    definition = _definition('Preparar contenido comercial a partir de resultados existentes.', agent['limits'], when)
    definition['request'].update(instructions=CONTENT_INSTRUCTIONS + '\n' + evidence)
    definition['request']['limits'] = {**agent['limits'], 'max_tool_calls': 1, 'max_corrections': 0}
    child, created = Dispatcher(conn, now=now).create_schedule(principal, agent['id'], definition,
        f'business-content:{schedule["id"]}:{len(attempts)}')
    if created:
        conn.execute(update(m.schedules).where(m.schedules.c.owner_id == owner, m.schedules.c.id == child['id'])
            .values(definition={**child['definition'], 'business_content_parent': schedule['id']}))


def business_progress(body):
    owner = body.get('owner_id')
    start = body.get('operation') == 'start_business'
    resume = body.get('operation') == 'continue_business'
    if resume and 'schedule_id' not in body:
        raise EngineError('invalid_contract')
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
        if resume:
            # Lock before the first consistent read. A concurrent caller then
            # sees the ONCE registration committed by the owner of the lock.
            schedule = conn.execute(_business_reference(owner, body['schedule_id']).with_for_update()).mappings().first()
            active_user(conn, owner)
            if schedule is None:
                raise EngineError('schedule_not_found', 404)
            _continue_content(conn, schedule, _project(conn, schedule))
            return {'owner_id': owner, 'business': _project(conn, schedule)}
        active_user(conn, owner)
        if not start:
            query = _schedules(owner)
            if 'schedule_id' in body:
                query = _business_reference(owner, body['schedule_id'])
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
