"""Schedule the approved business cover through the configured video pipeline."""
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import insert, select, update

from . import models as m
from .auth import Principal, SCOPES
from .configured_task_repository import ConfiguredTaskRepository
from .errors import EngineError
from .management import locked_agent

OPERATION = 36
DURATION = 15


def production_policy(conn, agent, language, now):
    from .point_ledger import policy
    from .video_configuration import configuration
    from services.agent_point_status import point_status

    budget = policy(conn, agent)
    if not budget or budget['presupuesto_puntos_periodo'] < 1:
        raise EngineError('AGENT_BUDGET_MISSING', 409)
    activation = conn.execute(select(m.agent_events.c.details).where(
        m.agent_events.c.owner_id == agent['owner_id'], m.agent_events.c.agent_id == agent['id'],
        m.agent_events.c.action == 'PWA_ACTIVATED').order_by(m.agent_events.c.created_at.desc()).limit(1)).scalar()
    if activation and activation.get('execution_enabled') is False:
        raise EngineError('AUTOMATIC_EXECUTION_DISABLED', 409)
    status = point_status(conn, agent['owner_id'], agent['id'], budget['presupuesto_puntos_periodo'],
                          budget['periodo_presupuesto'], budget['zona_horaria'], now)
    check_funds(status, 1)
    for task in ConfiguredTaskRepository(conn).rows(agent):
        params = task['parametros'] or {}
        if task['tipo'] != 'VIDEO_GENERAR' or not task['habilitada'] or params.get('_deleted_at') or params.get('business_video_request'):
            continue
        production = configuration(params)['production']
        if (production.get('commercial_approval') is True and production.get('automatic_production') is True
                and production['provider'] == 'heygen'
                and (params.get('video', {}).get('production', {}).get('budget_credits') or 0) > 0):
            break
    else:
        raise EngineError('VIDEO_PRODUCTION_APPROVAL_REQUIRED', 409)

    return {**production, 'duration_seconds': DURATION, 'language': language}


def check_funds(status, points):
    if status['user_available'] < points:
        raise EngineError('INSUFFICIENT_POINTS', 409)
    if status['budget_remaining'] < points:
        raise EngineError('AGENT_BUDGET_EXHAUSTED', 409)


def schedule_after_publication(dispatcher, job):
    from .business_progress import CONTENT, PUBLICATION, _project, _schedules
    from .immediate_tasks import schedule_now
    from .pause_control import require_unpaused

    conn, owner, now = dispatcher.conn, job['owner_id'], dispatcher.now
    child = conn.execute(select(m.schedules.c.definition).where(
        m.schedules.c.id == job['schedule_id'], m.schedules.c.owner_id == owner,
        m.schedules.c.agent_id == job['agent_id'])).scalar_one_or_none() or {}
    if child.get('business_operation_id') != PUBLICATION:
        return
    root = conn.execute(_schedules(owner).where(
        m.schedules.c.id == child['business_content_parent'], m.schedules.c.agent_id == job['agent_id']
    ).with_for_update()).mappings().one()
    operations = _project(conn, root)['operations']
    entry = operations[str(OPERATION)]
    publication = operations[str(PUBLICATION)].get('publication') or {}
    order = publication.get('video_order')
    if entry.get('schedule_id') or not order:
        return
    publication_id = publication['publication_id']
    key = str(uuid5(NAMESPACE_URL, f'business-video:{root["id"]}'))
    schedule_id = str(uuid5(NAMESPACE_URL, f'immediate-task:{owner}:{key}'))
    if conn.execute(select(m.schedules.c.id).where(m.schedules.c.id == schedule_id,
            m.schedules.c.owner_id == owner).with_for_update()).scalar_one_or_none():
        return
    if order != {'owner_id': owner, 'agent_id': job['agent_id'], 'publication_id': publication_id}:
        raise EngineError('VIDEO_PARENT_NOT_AUTHORIZED', 403)
    content = operations[str(CONTENT)].get('content') or {}
    try:
        with conn.begin_nested():
            if not content.get('video_script'):
                raise EngineError('VIDEO_SCRIPT_SOURCE_INSUFFICIENT', 422)
            principal = Principal(owner, 'PWA_SERVICE', 'business-creation', SCOPES, True, frozenset())
            agent = locked_agent(conn, principal, job['agent_id'])
            require_unpaused(conn, agent)
            language = (child['business_publication']['content'].get('language') or content['language']).split('-')[0]
            production = production_policy(conn, agent, 'en' if language == 'in' else language, now)
            repo = ConfiguredTaskRepository(conn)
            task = repo.table()
            source = {'type': 'publication', 'application': 'bot421', 'publication_id': publication_id}
            task_id = conn.execute(insert(task).values(
                agente_id=agent['legacy_agent_id'], tipo='VIDEO_GENERAR',
                nombre=f'Portada DPIA #{publication_id}', habilitada=True, creado_en=now, actualizado_en=now,
                parametros={'schema_version': 2, 'source': source, 'business_video_request': key,
                            'video': {'script': {'custom_script': content['video_script']}, 'production': production}},
            )).inserted_primary_key[0]
            queued = schedule_now(conn, {'operation': 'run_existing_task_now', 'owner_id': owner,
                'source_agent_id': agent['legacy_agent_id'], 'task_id': task_id, 'request_id': key})
            schedule_id = queued['schedule']['id']
            definition = conn.execute(select(m.schedules.c.definition).where(m.schedules.c.id == schedule_id)).scalar_one()
            conn.execute(update(m.schedules).where(m.schedules.c.id == schedule_id, m.schedules.c.owner_id == owner)
                .values(definition={**definition, 'business_content_parent': root['id'],
                                    'business_operation_id': OPERATION}))
    except EngineError as error:
        definition = {**root['definition'], 'business_video_error': error.code}
        conn.execute(update(m.schedules).where(m.schedules.c.id == root['id'], m.schedules.c.owner_id == owner)
                     .values(definition=definition))
