"""Schedule the approved business cover through the configured video pipeline."""
from hashlib import sha256
import logging
from http.client import HTTPException
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import insert, select, update
from sqlalchemy.exc import SQLAlchemyError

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
    from .business_progress import PUBLICATION, _project, _schedules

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
    if not entry.get('schedule_id') and not entry.get('waiting_for'):
        schedule_video(conn, root, operations, now)


def schedule_video(conn, root, operations, now, *, manual=False):
    from .business_progress import CONTENT, PUBLICATION
    from .immediate_tasks import schedule_now
    from .pause_control import require_unpaused

    owner, agent_id = root['owner_id'], root['agent_id']
    publication_entry = operations[str(PUBLICATION)]
    publication = publication_entry.get('publication') or {}
    order = publication.get('video_order')
    publication_id = publication.get('publication_id')
    previous = operations[str(OPERATION)].get('schedule_id')
    seed = f'business-video:{root["id"]}'
    if previous:
        seed += f':retry:{previous}'
    key = str(uuid5(NAMESPACE_URL, seed))
    schedule_id = str(uuid5(NAMESPACE_URL, f'immediate-task:{owner}:{key}'))
    if conn.execute(select(m.schedules.c.id).where(m.schedules.c.id == schedule_id,
            m.schedules.c.owner_id == owner).with_for_update()).scalar_one_or_none():
        return
    content = operations[str(CONTENT)].get('content') or {}
    source = {'type': 'publication', 'application': 'bot421', 'publication_id': publication_id}
    failure = None
    try:
        with conn.begin_nested():
            if order is None:
                if not manual:
                    raise EngineError('business_video_order_missing', 409)
                # A legacy, accepted operation 10 did not include a separate video order.
                from .video_sources import publication_context
                publication_context(conn, owner, source)
            elif order != {'owner_id': owner, 'agent_id': agent_id, 'publication_id': publication_id}:
                raise EngineError('VIDEO_PARENT_NOT_AUTHORIZED', 403)
            if not content.get('video_script'):
                raise EngineError('VIDEO_SCRIPT_SOURCE_INSUFFICIENT', 422)
            principal = Principal(owner, 'PWA_SERVICE', 'business-creation', SCOPES, True, frozenset())
            agent = locked_agent(conn, principal, agent_id)
            require_unpaused(conn, agent)
            language = content['language'].split('-')[0]
            publication_schedule = conn.execute(select(m.schedules.c.definition).where(
                m.schedules.c.id == publication_entry.get('schedule_id'), m.schedules.c.owner_id == owner,
                m.schedules.c.agent_id == agent_id)).scalar_one_or_none() or {}
            published_language = publication_schedule.get('business_publication', {}).get('content', {}).get('language')
            if published_language:
                language = published_language.split('-')[0]
            production = production_policy(conn, agent, 'en' if language == 'in' else language, now)
            repo = ConfiguredTaskRepository(conn)
            task = repo.table()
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
        failure = error
    except SQLAlchemyError:
        logging.getLogger(__name__).exception('Failed to schedule video for business %s', root['id'])
        failure = EngineError('business_video_schedule_storage_failed', 503)
    else:
        definition = {**root['definition'], 'business_video_schedule_id': schedule_id}
        definition.pop('business_video_error', None)
    if failure:
        definition = {**root['definition'], 'business_video_error': failure.code}
    conn.execute(update(m.schedules).where(m.schedules.c.id == root['id'], m.schedules.c.owner_id == owner)
                 .values(definition=definition))
    return failure


MEDIA_ERROR = 'business_video_media_unavailable'
MEDIA_ROOT = 'https://storage.googleapis.com/bucket_202404/business/'


def store_cover(config, owner, task, url, heartbeat=None):
    from .image_worker import signed_media_request
    from .mcp_oauth.http import secure_url
    from .mcp_transport import PinnedHTTPS, public_addresses

    limit = config['MAX_CONTENT_LENGTH']
    try:
        target = urlsplit(secure_url(url, query=True))
        path = target.path or '/'
        if target.query:
            path += '?' + target.query
        address = public_addresses(target.hostname)[0]
        connection = PinnedHTTPS(target.hostname, address, 10)
        data = bytearray()
        try:
            connection.request('GET', path)
            with connection.getresponse() as response:
                if response.status != 200:
                    raise ValueError
                while chunk := response.read(256 * 1024):
                    if len(data) + len(chunk) > limit:
                        raise ValueError
                    data.extend(chunk)
                    if heartbeat:
                        heartbeat()
        finally:
            connection.close()
        if len(data) < 16 or data[4:8] != b'ftyp':
            raise ValueError
        digest = sha256(data).hexdigest()
        result = signed_media_request(config, owner, task, digest, bytes(data),
                                      'application/vnd.dpia.business-video', limit=limit)
    except (ValueError, OSError, HTTPException, EngineError) as error:
        if isinstance(error, EngineError) and error.code == 'lease_lost':
            raise
        raise EngineError(MEDIA_ERROR, 503) from None
    expected = f'{MEDIA_ROOT}{owner}/{task}-{digest}.mp4'
    if result.get('url') != expected or result.get('sha256') != digest:
        raise EngineError(MEDIA_ERROR, 503)
    return expected
