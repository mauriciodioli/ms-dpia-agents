"""Owner-scoped business planning using the existing scheduler and job records."""
import json
from datetime import timedelta
from hashlib import sha256
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import or_, select, update
from . import models as m
from .api import engine
from .auth import Principal, SCOPES, active_user, now_utc
from .business_video import MEDIA_ERROR, OPERATION as VIDEO, schedule_video
from .dispatcher import Dispatcher, public_schedule
from .contracts import SCHEDULE_CREATE, iso
from .errors import EngineError
from .management import locked_agent

ACTOR = 'business-creation'
PREPARATION = 'business-content-preparation'
CONTENT = 34
IMAGES = 35
PUBLICATION = 10
DEPENDENCIES = ('7', '8', '9')
FOLLOWUPS = {
    23: ((34,), 'Prepará un borrador de campaña con mensajes y canales. No actives campañas.'),
    24: ((34, 23), 'Prepará un calendario basado en la campaña existente. No programes publicaciones.'),
    25: ((34,), 'Identificá segmentos y oportunidades usando la evidencia. No recopiles datos personales.'),
}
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

def operation_for_schedule(schedule):
    definition = schedule['definition']
    monitor = definition.get('business_monitor')
    if monitor:
        return monitor['operation']
    if definition.get('business_content_parent'):
        return definition.get('business_operation_id', CONTENT)
    if definition.get('author', {}).get('actor_id') == ACTOR:
        return 1
    return None


def _schedule_error(conn, schedule):
    failure = conn.execute(select(m.agent_events.c.details).where(
        m.agent_events.c.owner_id == schedule['owner_id'], m.agent_events.c.agent_id == schedule['agent_id'],
        m.agent_events.c.action == 'SCHEDULE_RUN_FAILED',
        m.agent_events.c.details['schedule_id'].as_string() == schedule['id'])
        .order_by(m.agent_events.c.created_at.desc()).limit(1)).scalar()
    return (failure or {}).get('reason_code')


def execution_details(conn, job, operation_id=None):
    from .repository import public_job
    from .result_assessment import inspect
    owner, job_id = job['owner_id'], job['id']
    tasks = conn.execute(select(m.tasks).where(m.tasks.c.owner_id == owner,
        m.tasks.c.job_id == job_id).order_by(m.tasks.c.position)).mappings().all()
    attempts = {}
    if tasks:
        for attempt in conn.execute(select(m.attempts).where(m.attempts.c.owner_id == owner,
                m.attempts.c.task_id.in_([task['id'] for task in tasks]))
                .order_by(m.attempts.c.number)).mappings():
            elapsed = ((attempt['finished_at'] - attempt['started_at']).total_seconds()
                       if attempt['finished_at'] is not None else None)
            attempts.setdefault(attempt['task_id'], []).append({
                **{key: attempt[key] for key in ('id', 'number', 'worker_id', 'provider_id', 'state', 'error_code')},
                'started_at': iso(attempt['started_at']), 'finished_at': iso(attempt['finished_at']),
                'duration_seconds': elapsed,
            })
    projected = []
    for task in tasks:
        history = attempts.get(task['id'], [])
        projected.append({
            'id': task['id'], 'job_id': job_id, 'schedule_id': job['schedule_id'],
            'operation_id': operation_id, 'tool': task['tool_id'], 'state': task['state'],
            'attempts': history, 'worker_id': history[-1]['worker_id'] if history else None,
            'error': history[-1]['error_code'] if history else None, 'output': task['output'],
            'provider_submission_state': task['provider_submission_state'],
        })
    usage = select(m.usage.c.provider_id, m.usage.c.calls, m.usage.c.input_tokens, m.usage.c.output_tokens,
        m.usage.c.verified, m.usage.c.cost, m.usage.c.currency).where(
        m.usage.c.owner_id == owner, m.usage.c.job_id == job_id)
    assessment = inspect(conn, job)
    results = conn.execute(select(m.results).where(m.results.c.owner_id == owner,
        m.results.c.job_id == job_id).order_by(m.results.c.version)).mappings()
    duration = ((job['finished_at'] - job['started_at']).total_seconds()
                if job['started_at'] and job['finished_at'] else None)
    return {
        **public_job(job), 'schedule_id': job['schedule_id'], 'operation_id': operation_id,
        'error': job['error_code'], 'engine': job['configuration_snapshot'].get('reasoning_provider'),
        'result_id': assessment['result_id'], 'assessment': assessment, 'tasks': projected,
        'duration_seconds': duration,
        'results': [{**{key: result[key] for key in ('id', 'version', 'evidence_status')},
                     'created_at': iso(result['created_at']), 'payload': result['payload']} for result in results],
        'consumption': [dict(row) for row in conn.execute(usage).mappings()],
    }


def _project(conn, schedule):
    owner = schedule['owner_id']
    root = schedule['id']
    children = conn.execute(select(m.schedules).where(
        m.schedules.c.owner_id == owner, m.schedules.c.agent_id == schedule['agent_id'],
        or_(m.schedules.c.definition['business_content_parent'].as_string() == root,
            m.schedules.c.definition['business_monitor']['parent'].as_string() == root))
        .order_by(m.schedules.c.created_at, m.schedules.c.id)).mappings().all()
    plan = {'schedule': public_schedule(schedule), 'job': None, 'tasks': [], 'operations': {},
            'consumption': [], 'monitors': {}, 'executions': [], 'error': None}
    operations = plan['operations']
    current_video = schedule['definition'].get('business_video_schedule_id')
    for registration in [schedule, *children]:
        operation = operation_for_schedule(registration)
        is_root = registration['id'] == root
        # The root pipeline serves several report sections, with links added
        # below only where the persisted output identifies the section.
        jobs = conn.execute(select(m.jobs).where(m.jobs.c.owner_id == owner,
            m.jobs.c.schedule_id == registration['id'])
            .order_by(m.jobs.c.created_at, m.jobs.c.id)).mappings()
        runs = [execution_details(conn, job, None if is_root else operation) for job in jobs]
        last = runs[-1] if runs else None
        failure = _schedule_error(conn, registration) if not last else None
        state = last['state'] if last else 'FAILED' if failure else 'SCHEDULED' if registration['enabled'] else 'CANCELLED'
        for run in runs:
            plan['executions'].append(run)
            plan['tasks'].extend(run['tasks'])
            plan['consumption'].extend(dict(usage, job_id=run['id']) for usage in run['consumption'])
        if operation == VIDEO and current_video and registration['id'] != current_video:
            continue
        entry = operations.setdefault(str(operation), {})
        entry.update(state=state, schedule_id=registration['id'], job_id=last['id'] if last else None,
                     error=last['error'] if last else failure)
        if registration['definition'].get('business_monitor'):
            plan['monitors'][str(operation)] = public_schedule(registration)
        if is_root:
            plan['job'], plan['error'] = last, failure
        if not last:
            continue
        assessment = last['assessment']
        row_assessment = {key: assessment.get(key) for key in (
            'manager_decision', 'result_classification', 'classification_reason',
            'review_status', 'review_required', 'review_reason', 'evidence_status')}
        # A bridge invalid_request rejects the request before launching Codex.
        # Only allow a fresh image run when no image task has produced output
        # and every uncertain submission was explicitly rejected.
        uncertain = [task for task in last['tasks']
                     if task['provider_submission_state'] == 'SUBMISSION_UNCERTAIN']
        rejected_before_execution = (
            operation == IMAGES and state == 'FAILED' and bool(uncertain)
            and all(task['error'] == 'invalid_request' and task['attempts']
                    and all(attempt['error_code'] == 'invalid_request'
                            and attempt['finished_at'] is not None
                            for attempt in task['attempts']) for task in uncertain)
            and all(not task['output'] and task['state'] != 'COMPLETED'
                    and (not task['attempts'] or task in uncertain)
                    for task in last['tasks']))
        entry.update(assessment=row_assessment, result_id=last['result_id'],
            submission_uncertain=bool(uncertain) and not rejected_before_execution)
        decision = assessment.get('manager_decision')
        if is_root:
            if last['tasks']:
                entry['text'] = 'Objetivo planificado por Agents.'
            if last['result_id'] and decision != 'REJECT':
                for task in last['tasks']:
                    if task['tool'] != 'openai.analysis' or task['state'] != 'COMPLETED':
                        continue
                    summary = (task['output'] or {}).get('summary', '')
                    for code, text in TAG.findall(summary) if isinstance(summary, str) else ():
                        if int(code) in OPERATIONS and text.strip() and text.strip() != 'SIN EVIDENCIA':
                            operations[str(int(code))] = {
                                'task_id': task['id'], 'result_id': last['result_id'],
                                'job_id': last['id'], 'schedule_id': root, 'state': last['state'],
                                'assessment': row_assessment, 'text': text[:1800],
                            }
        elif operation == IMAGES:
            from .image_worker import image_finding
            result = assessment.get('result') or {}
            pictures = [image_finding(finding['text']) for finding in result.get('findings', [])]
            task_ids = {task['id'] for task in last['tasks'] if task['state'] == 'COMPLETED'}
            owner_prefix = f'https://storage.googleapis.com/bucket_202404/business/{owner}/'
            if (decision == 'ACCEPT' and len(pictures) == 3 and all(picture and (
                    picture.get('task_id') in task_ids if picture.get('reference')
                    else picture['url'].startswith(owner_prefix)) for picture in pictures)):
                entry.update(images=pictures, text='Tres imágenes comerciales ilustrativas.')
        elif operation == PUBLICATION:
            from .publication_worker import publication_finding
            result = assessment.get('result') or {}
            published = next((publication_finding(finding['text']) for finding in result.get('findings', [])
                              if publication_finding(finding['text'])), None)
            if decision == 'ACCEPT' and published:
                entry.update(publication=published, text=published['url'])
        elif operation == VIDEO:
            entry['provider_submission_state'] = next(
                (task['provider_submission_state'] for task in last['tasks'] if task['tool'] == 'dpia.video.produce'),
                'NOT_SUBMITTED')
            if not entry['error'] and state == 'FAILED':
                entry['error'] = next((task['error'] for task in reversed(last['tasks']) if task['error']), None)
            video = (assessment.get('result') or {}).get('video') or {}
            if decision == 'ACCEPT' and video.get('state') == 'COMPLETED':
                entry.update(video_url=video['url'], text=video['url'])
        elif not registration['definition'].get('business_monitor'):
            summary = (assessment.get('result') or {}).get('summary')
            if decision == 'ACCEPT' and isinstance(summary, str) and summary.strip():
                content = content_from_summary(summary) if operation == CONTENT else None
                if operation != CONTENT or content is not None:
                    entry['text'] = summary
                    entry['content'] = content
                    entry['task_id'] = last['tasks'][-1]['id'] if last['tasks'] else None

    # Commercial operation completion is distinct from verification of the
    # whole business report. Preserve the underlying job and assessment.
    for entry in operations.values():
        assessment = entry.get('assessment') or {}
        entry['execution_state'] = entry.get('state')
        if (entry.get('state') in ('REVIEWING', 'APPROVED', 'READY_FOR_DELIVERY')
                and entry.get('text') and assessment.get('manager_decision') == 'ACCEPT'
                and assessment.get('review_status') != 'REJECTED'):
            entry['state'] = 'COMPLETED'
            entry['completion_basis'] = 'MANAGER_ACCEPTED'
    for operation in (CONTENT, IMAGES, PUBLICATION, *FOLLOWUPS):
        entry = operations.setdefault(str(operation), {})
        dependencies = (tuple(map(int, DEPENDENCIES)) if operation == CONTENT
                        else (CONTENT,) if operation == IMAGES else (CONTENT, IMAGES) if operation == PUBLICATION else FOLLOWUPS[operation][0])
        missing = [key for key in dependencies if not _dependency_ready(operations.get(str(key), {}), key)]
        registered = bool(entry.get('schedule_id')) and entry.get('schedule_id') != root
        entry['continuation_supported'] = True
        entry['dependencies'] = list(dependencies)
        entry['waiting_for'] = missing
        entry['can_continue'] = (not missing and not entry.get('text') and not entry.get('submission_uncertain') and
            (not registered or entry.get('state') in ('FAILED', 'CANCELLED')))
        if operation == IMAGES:
            from .image_worker import configured
            if not configured():
                entry['can_continue'] = False
                entry.setdefault('state', 'PENDING_INTEGRATION')
                entry.setdefault('error', 'business_image_disabled')
            elif not missing and not (operations[str(CONTENT)].get('content') or {}).get('visual_direction'):
                entry['can_continue'] = False
                entry.setdefault('state', 'WAITING_DEPENDENCY')
        if operation == PUBLICATION:
            from .commercial import configured as publication_configured
            if not publication_configured():
                entry['can_continue'] = False
                entry.setdefault('state', 'PENDING_INTEGRATION')
            confirmed = schedule['definition'].get('business_publication_context')
            entry['confirmed_context'] = confirmed
            entry['needs_confirmation'] = entry['can_continue'] and not confirmed
            if entry['needs_confirmation']:
                entry['error'] = 'business_publication_context_missing'
        if not entry.get('state'):
            entry['state'] = 'WAITING_DEPENDENCY' if missing else 'PENDING'
    _project_video(operations, schedule['definition'])
    content = operations[str(CONTENT)]
    plan['content'] = {'available': not content['waiting_for'], 'state': content['state'], 'error': content.get('error')}
    return plan


def _project_video(operations, definition):
    video = operations.setdefault(str(VIDEO), {})
    dependencies = [CONTENT, PUBLICATION]
    waiting = [key for key in dependencies if not _dependency_ready(operations.get(str(key), {}), key)]
    started = bool(video.get('schedule_id'))
    video.update(dependencies=dependencies, waiting_for=waiting, can_continue=not waiting and not started,
                 can_retry=not waiting and started and video.get('state') == 'FAILED')
    error = definition.get('business_video_error')
    if not started:
        if not waiting and not error:
            if not (operations.get(str(CONTENT), {}).get('content') or {}).get('video_script'):
                error = 'VIDEO_SCRIPT_SOURCE_INSUFFICIENT'
            else:
                error = 'business_video_not_scheduled'
        video.update(state='WAITING_DEPENDENCY' if waiting else 'PENDING', error=None if waiting else error)
    elif video.get('video_url') and video['state'] == 'DELIVERED':
        video['state'] = 'COMPLETED'
    elif video['can_retry'] and error:
        video['execution_error'] = video.get('error')
        video['error'] = error


def _dependency_ready(entry, operation):
    if not entry.get('text'):
        return False
    if operation in (CONTENT, 23):
        assessment = entry.get('assessment') or {}
        return (assessment.get('review_status') != 'REJECTED' and
                (assessment.get('manager_decision') == 'ACCEPT' or
                 assessment.get('review_status') == 'ACCEPTED' or entry.get('state') == 'APPROVED'))
    return True


def _continue_operation(conn, schedule, plan, operation, publication_context=None):
    entry = plan['operations'][str(operation)]
    if operation == VIDEO:
        if entry['can_continue']:
            return schedule_video(conn, schedule, plan['operations'], now_utc(), manual=True)
        elif entry['can_retry']:
            state = entry.get('provider_submission_state', 'NOT_SUBMITTED')
            reason = entry.get('execution_error', entry.get('error'))
            if (state == 'NOT_SUBMITTED' or (state == 'SUBMITTED'
                    and reason == 'VIDEO_PROVIDER_GENERATION_FAILED')):
                return schedule_video(conn, schedule, plan['operations'], now_utc(), manual=True)
            elif state == 'SUBMITTED' and reason in (MEDIA_ERROR, 'JOB_DEADLINE_EXCEEDED'):
                return entry['job_id']
            else:
                raise EngineError(entry.get('error') or 'VIDEO_SUBMISSION_UNCERTAIN', 409)
        elif entry.get('waiting_for'):
            raise EngineError('business_dependencies_pending', 409)
        return
    if not entry['can_continue']:
        if entry.get('submission_uncertain'):
            raise EngineError('business_operation_not_ready', 409)
        if entry.get('text') or entry.get('state') in BUSY:
            return
        raise EngineError('business_dependencies_pending', 409)
    if operation == PUBLICATION:
        publication_context = publication_context or entry.get('confirmed_context')
        if not publication_context:
            raise EngineError('business_publication_context_missing', 409)
    owner = schedule['owner_id']
    principal = Principal(owner, 'PWA_SERVICE', PREPARATION, SCOPES, True, frozenset())
    agent = locked_agent(conn, principal, schedule['agent_id'])
    from .pause_control import require_unpaused
    from .provider_access import can_use
    require_unpaused(conn, agent)
    if operation != PUBLICATION and not can_use(conn, agent, 'codex'):
        raise EngineError('business_codex_unavailable', 409)
    root = schedule['id']
    attempts = conn.execute(select(m.schedules.c.id).where(
        m.schedules.c.owner_id == owner,
        m.schedules.c.definition['business_content_parent'].as_string() == root,
        or_(m.schedules.c.definition['business_operation_id'].as_integer() == operation,
            m.schedules.c.definition['business_operation_id'].as_integer().is_(None) if operation == CONTENT else False))
        .with_for_update()).scalars().all()
    dependencies = {str(key): plan['operations'][str(key)] for key in entry['dependencies']}
    evidence = '\n'.join(f'Operación {key}: {value["text"][:1500]}' for key, value in dependencies.items())
    objective = schedule['definition']['request']['objective']
    now = now_utc()
    when = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    definition = _definition(objective, {**agent['limits'], 'max_tool_calls': 1, 'max_corrections': 0}, when)
    if operation == IMAGES:
        if agent['limits']['max_tool_calls'] < 3:
            raise EngineError('business_budget_insufficient', 409)
        definition['request']['limits']['max_tool_calls'] = 3
        instruction = 'Generar tres imágenes ilustrativas usando la dirección visual aprobada.'
    elif operation == PUBLICATION:
        instruction = 'Publicar el micrositio con la galería ilustrativa verificada.'
    else:
        instruction = CONTENT_INSTRUCTIONS if operation == CONTENT else FOLLOWUPS[operation][1]
    definition['request']['instructions'] = (instruction + '\nLa ubicación explícita del objetivo pertenece al negocio. '
        'Distinguila de la ubicación de proveedores y de una ubicación verificada.\n'
        + 'Objetivo original: ' + objective + '\n' + evidence)[:8000]
    child, created = Dispatcher(conn, now=now).create_schedule(principal, agent['id'], definition,
        f'business-content:{root}:{operation}:{len(attempts)}')
    if created:
        metadata = {**child['definition'], 'business_content_parent': root, 'business_operation_id': operation,
                    'business_input_results': {key: value.get('result_id') for key, value in dependencies.items()}}
        if operation == IMAGES:
            content = dependencies[str(CONTENT)]['content']
            metadata['business_image_direction'] = json.dumps(content, ensure_ascii=False)[:8000]
        if operation == PUBLICATION:
            images = dependencies[str(IMAGES)]['images']
            metadata['business_publication'] = {
                'business_id': root,
                'content': {**dependencies[str(CONTENT)]['content'], **publication_context},
                'photos': [json.dumps(image) if image.get('reference') else image['url'] for image in images],
            }
        conn.execute(update(m.schedules).where(m.schedules.c.owner_id == owner, m.schedules.c.id == child['id'])
            .values(definition=metadata))
        if operation == PUBLICATION:
            definition = {**schedule['definition'], 'business_publication_context': publication_context}
            conn.execute(update(m.schedules).where(m.schedules.c.owner_id == owner,
                m.schedules.c.id == root).values(definition=definition))


def valid_publication_context(context):
    ids = ('codigo_postal_id', 'ambito_id', 'categoria_id')
    limits = {'country': 100, 'city': 100, 'postal_code': 20, 'scope': 200, 'category': 200,
              'language': 20, 'title': 120, 'description': 1000}
    return (isinstance(context, dict) and set(context) == set(ids) | set(limits)
            and all(type(context[key]) is int and 0 < context[key] <= 2147483647 for key in ids)
            and all(isinstance(context[key], str) and 0 < len(context[key].strip()) <= limit
                    for key, limit in limits.items()))


def business_progress(body):
    owner = body.get('owner_id')
    start = body.get('operation') == 'start_business'
    resume = body.get('operation') == 'continue_business'
    if resume and 'schedule_id' not in body:
        raise EngineError('invalid_contract')
    operation = body.get('operation_id', CONTENT)
    fields = {'operation', 'owner_id'}
    if resume and 'operation_id' in body:
        fields.add('operation_id')
        if type(operation) is not int or operation not in (CONTENT, IMAGES, PUBLICATION, VIDEO, *FOLLOWUPS):
            raise EngineError('business_operation_continuation_unavailable', 409)
    publication_context = body.get('publication_context')
    if 'publication_context' in body:
        fields.add('publication_context')
        if not resume or operation != PUBLICATION or not valid_publication_context(publication_context):
            raise EngineError('invalid_contract')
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
    if resume:
        reference = _business_reference(owner, body['schedule_id'])
        with engine().begin() as conn:
            # Lock before the first consistent read to serialize ONCE registrations.
            schedule = conn.execute(reference.with_for_update()).mappings().first()
            active_user(conn, owner)
            if schedule is None:
                raise EngineError('schedule_not_found', 404)
            continuation = _continue_operation(conn, schedule, _project(conn, schedule), operation, publication_context)
            if continuation is None:
                schedule = conn.execute(reference).mappings().one()
                return {'owner_id': owner, 'business': _project(conn, schedule)}
        # Keep the new diagnostic committed even though the POST failed.
        if isinstance(continuation, EngineError):
            raise continuation
        from flask import current_app
        from .video_reconcile import recover_video
        report = recover_video(engine(), current_app.config, continuation, apply=True)
        if report.get('provider_status'):
            reason = ('VIDEO_PROVIDER_GENERATION_FAILED' if report['provider_status'] in ('failed', 'error')
                      else 'business_video_provider_pending')
            raise EngineError(reason, 409)
        with engine().begin() as conn:
            schedule = conn.execute(reference).mappings().one()
            return {'owner_id': owner, 'business': _project(conn, schedule)}
    with engine().begin() as conn:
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
