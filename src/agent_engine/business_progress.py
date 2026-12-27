"""Owner-scoped business planning using the existing scheduler and job records."""
import json
from datetime import timedelta
from hashlib import sha256
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import or_, select, update
from utils.db_session import get_db_session
from . import models as m
from .api import engine
from .auth import Principal, SCOPES, active_user, now_utc
from .dispatcher import Dispatcher, public_schedule
from .contracts import SCHEDULE_CREATE, iso
from .errors import EngineError
from .management import locked_agent

ACTOR = 'business-creation'
PREPARATION = 'business-content-preparation'
CONTENT = 34
IMAGES = 35
PUBLICATION = 10
RELATIONSHIPS = 13
BUDGET = 18
DEPENDENCIES = ('7', '8', '9')
FOLLOWUPS = {
    11: ((8, 10, 15, 16, 34), 'Prepará el catálogo de productos y servicios como un objeto JSON sin markdown con la clave exacta "elementos": una lista de 1 a 10 elementos. Cada elemento debe tener exactamente estas claves: tipo (fisico, digital o servicio), estado (borrador o publicado), nombre (hasta 150 caracteres), descripcion (hasta 4000 caracteres), precio (número mayor o igual a 0, con como máximo 2 decimales), precio_promocional (número menor o igual al precio, o null), moneda (EUR, USD, MXN, ARS, COP, CLP, PEN o BRL), sku (texto único en el catálogo, hasta 100 caracteres), imagen (dirección visual específica para la foto de ese elemento, no una URL) y destacado (true o false). Usá solo precios y monedas respaldados por la evidencia; si un producto no tiene precio o moneda respaldados, omitilo, no inventes datos ni uses null para el precio. No publiques ni generes imágenes en esta etapa.'),
    RELATIONSHIPS: ((7, 10, 11), 'Relacionar productos, insumos y proveedores.'),
    BUDGET: ((13, 16), 'Preparar presupuestos comerciales y ganancias estimadas.'),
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
# Monitors that B2B may continue one at a time. 26 and 27 stay automatic-only.
CONTINUABLE_MONITORS = (30,)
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


FAILURE_FIELDS = ('operation_id', 'step', 'task_id', 'tool', 'code', 'message', 'pending_count')


def public_failure(job):
    """Whitelisted projection of a persisted business failure diagnostic."""
    snapshot = job['configuration_snapshot'] or {}
    stored = (snapshot.get('business_relationships') or snapshot.get('business_budget') or {}).get('failure_details')
    if not isinstance(stored, dict):
        return None
    record = {key: stored[key] for key in FAILURE_FIELDS if key in stored}
    if isinstance(stored.get('pending'), list):
        record['pending'] = [item for item in stored['pending'] if isinstance(item, str)][:30]
    if isinstance(stored.get('coverage'), dict):
        record['coverage'] = {key: stored['coverage'][key] for key in ('cobertura', 'confirmados', 'total', 'minimo')
                              if key in stored['coverage']}
    record['validation_errors'] = [{'path': item.get('path'), 'rule': item.get('rule')}
                                   for item in stored.get('validation_errors') or [] if isinstance(item, dict)]
    return record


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
        'failure_details': public_failure(job),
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
    for registration in [schedule, *children]:
        operation = operation_for_schedule(registration)
        is_root = registration['id'] == root
        # The root pipeline serves several report sections, with links added
        # below only where the persisted output identifies the section.
        jobs = conn.execute(select(m.jobs).where(m.jobs.c.owner_id == owner,
            m.jobs.c.schedule_id == registration['id'])
            .order_by(m.jobs.c.created_at, m.jobs.c.id)).mappings().all()
        runs = [execution_details(conn, job, None if is_root else operation) for job in jobs]
        last = runs[-1] if runs else None
        failure = _schedule_error(conn, registration) if not last else None
        state = last['state'] if last else 'FAILED' if failure else 'SCHEDULED' if registration['enabled'] else 'CANCELLED'
        if operation in (RELATIONSHIPS, BUDGET):
            # Show only the latest attempt's state. Prior tasks/results remain
            # in executions and must not keep a scheduled retry uncertain.
            operations[str(operation)] = {}
        entry = operations.setdefault(str(operation), {})
        entry.update(state=state, schedule_id=registration['id'], job_id=last['id'] if last else None,
                     error=last['error'] if last else failure)
        if registration['definition'].get('business_monitor'):
            plan['monitors'][str(operation)] = public_schedule(registration)
        for run in runs:
            plan['executions'].append(run)
            plan['tasks'].extend(run['tasks'])
            plan['consumption'].extend(dict(usage, job_id=run['id']) for usage in run['consumption'])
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
        elif operation == 11:
            # Etapas del catálogo: el texto queda fijado en el JSON validado
            # de la primera etapa; las imágenes se atan por sku y la
            # persistencia por su finding verificado. Nada de esto se deduce
            # del resumen de una etapa posterior.
            from .catalog import catalog_finding, validate_catalog
            from .image_worker import image_finding
            result = assessment.get('result') or {}
            summary = result.get('summary')
            if decision == 'ACCEPT':
                catalog = None
                if isinstance(summary, str):
                    try:
                        catalog = validate_catalog(summary)
                    except EngineError:
                        catalog = None
                if catalog is not None:
                    entry['catalog'] = catalog
                    entry['text'] = summary
                    entry['task_id'] = last['tasks'][-1]['id'] if last['tasks'] else None
                pictures = {}
                for finding in result.get('findings', []):
                    picture = image_finding(finding['text'])
                    if picture and picture.get('catalog_sku'):
                        pictures[picture['catalog_sku']] = picture
                if pictures:
                    merged = dict(entry.get('catalog_images') or {})
                    merged.update(pictures)
                    entry['catalog_images'] = merged
                persisted = next((catalog_finding(finding['text']) for finding in result.get('findings', [])
                                  if catalog_finding(finding['text'])), None)
                if persisted is not None:
                    entry['catalog_persisted'] = persisted
        elif operation == BUDGET:
            workflow = jobs[-1]['configuration_snapshot'].get('business_budget', {})
            if workflow.get('verified') and state in ('REVIEWING', 'APPROVED', 'READY_FOR_DELIVERY', 'DELIVERED'):
                entry.update(state='COMPLETED', budget_persisted=workflow['verified'],
                             completion_basis='BUSINESS_MCP_READBACK',
                             text=json.dumps(workflow['verified'], ensure_ascii=False))
            elif workflow.get('blocked_tools'):
                entry.update(text=json.dumps({'autorizaciones_pendientes': list(workflow['blocked_tools'].values())},
                                             ensure_ascii=False))
            if not workflow.get('verified') and entry['state'] in (
                    'REVIEWING', 'APPROVED', 'READY_FOR_DELIVERY', 'COMPLETED', 'DELIVERED'):
                entry.update(state='FAILED', error='business_budget_unverified')
        elif operation == RELATIONSHIPS:
            workflow = jobs[-1]['configuration_snapshot'].get('business_relationships', {})
            if workflow.get('verified') and state in ('REVIEWING', 'APPROVED', 'READY_FOR_DELIVERY', 'DELIVERED'):
                verified = workflow['verified']
                entry.update(state='COMPLETED', relationships_persisted=verified,
                             completion_basis='BUSINESS_MCP_READBACK',
                             text=json.dumps(verified, ensure_ascii=False))
            elif workflow.get('pending') or workflow.get('blocked_tools'):
                entry.update(text=json.dumps({'pendientes': workflow.get('pending', []),
                    'autorizaciones_pendientes': list(workflow.get('blocked_tools', {}).values()),
                    'borrador': workflow.get('draft'), 'payload': workflow.get('payload')}, ensure_ascii=False))
            if not workflow.get('verified') and entry['state'] in (
                    'REVIEWING', 'APPROVED', 'READY_FOR_DELIVERY', 'COMPLETED', 'DELIVERED'):
                entry.update(state='FAILED', error='business_relationships_unverified')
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
    for key, entry in operations.items():
        assessment = entry.get('assessment') or {}
        entry['execution_state'] = entry.get('state')
        # La operación 11 solo está completa cuando el catálogo está
        # persistido con sus imágenes definitivas; el análisis aceptado
        # de la primera etapa no basta para darla por completada.
        if key in (str(RELATIONSHIPS), str(BUDGET)):
            continue
        if key == '11' and not entry.get('catalog_persisted'):
            # Una etapa entregada no es el catálogo terminado: B2B la sigue viendo igual que antes.
            if entry.get('state') == 'DELIVERED':
                entry['state'] = 'REVIEWING'
            continue
        if (entry.get('state') in ('REVIEWING', 'APPROVED', 'READY_FOR_DELIVERY', 'DELIVERED')
                and entry.get('text') and assessment.get('manager_decision') == 'ACCEPT'
                and assessment.get('review_status') != 'REJECTED'):
            entry['state'] = 'COMPLETED'
            entry['completion_basis'] = 'MANAGER_ACCEPTED'
    limits = conn.execute(select(m.agents.c.limits).where(
        m.agents.c.owner_id == owner, m.agents.c.id == schedule['agent_id'])).scalar_one()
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
        if operation == BUDGET:
            from .business_budget import context_from_plan as budget_context, request_text as budget_request
            missing = [key for key in dependencies if not (
                operations.get('13', {}).get('relationships_persisted') if key == RELATIONSHIPS
                else operations.get(str(key), {}).get('text'))]
            entry['waiting_for'] = missing
            entry['can_continue'] = False
            if not missing:
                try:
                    entry['request_preview'] = budget_request(budget_context(operations))
                except EngineError as error:
                    entry.update(error=error.code)
                else:
                    # A verified budget can be generated again (new estimate and client templates).
                    entry['can_continue'] = (not registered or entry['state'] in ('FAILED', 'CANCELLED')
                                             or bool(entry.get('budget_persisted')))
                    entry['can_regenerate'] = bool(entry.get('budget_persisted'))
            if not entry.get('state'):
                entry['state'] = 'WAITING_DEPENDENCY' if missing else 'PENDING'
            continue
        if operation == RELATIONSHIPS:
            from .business_relationships import context_from_plan, request_text
            missing = [key for key in dependencies if
                       not operations.get(str(key), {}).get({7: 'text', 10: 'publication', 11: 'catalog_persisted'}[key])]
            entry['waiting_for'] = missing
            if missing:
                entry['can_continue'] = False
            if not missing:
                try:
                    context = context_from_plan(operations)
                    entry['request_preview'] = request_text(context)
                except EngineError as error:
                    entry.update(error=error.code, can_continue=False)
                else:
                    entry['can_continue'] = (not entry.get('relationships_persisted')
                                             and (not registered or entry['state'] in ('FAILED', 'CANCELLED')))
            if not entry.get('state'):
                entry['state'] = 'WAITING_DEPENDENCY' if missing else 'PENDING'
            continue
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
            entry['needs_confirmation'] = entry['can_continue'] and (
                not confirmed or entry.get('error') == 'business_publication_context_missing')
            if entry['needs_confirmation']:
                entry['error'] = 'business_publication_context_missing'
        if operation == 11:
            # La operación 11 avanza por etapas (catálogo, imágenes,
            # persistencia) y no por el texto: el catálogo JSON validado
            # sigue presente mientras falten etapas, sin bloquearlas.
            catalog = entry.get('catalog')
            images = entry.get('catalog_images') or {}
            persisted = entry.get('catalog_persisted')
            publication = operations.get(str(PUBLICATION), {}).get('publication') or {}
            if catalog is None:
                stage = 'catalog'
            elif any(element['sku'] not in images for element in catalog['elementos']):
                stage = 'images'
            elif persisted is None:
                stage = 'persist'
            else:
                stage = 'done'
            entry['catalog_stage'] = stage
            entry['catalog_publication_id'] = publication.get('publication_id')
            entry['catalog_confirmed_context'] = operations.get(str(PUBLICATION), {}).get('confirmed_context')
            entry['catalog_element_count'] = len(catalog['elementos']) if catalog else 0
            if stage == 'done':
                entry['can_continue'] = False
            # REVIEWING/APPROVED significa que la etapa terminó y su resultado
            # está persistido: solo CREATED/SCHEDULED/QUEUED/RUNNING bloquean
            # la etapa siguiente (el child todavía se está ejecutando).
            elif not missing and entry.get('state') not in ('CREATED', 'SCHEDULED', 'QUEUED', 'RUNNING') and not entry.get('submission_uncertain'):
                entry['can_continue'] = True
                if stage == 'images':
                    from .image_worker import configured as image_configured
                    if not image_configured():
                        entry['can_continue'] = False
                        entry.setdefault('state', 'PENDING_INTEGRATION')
                        entry.setdefault('error', 'business_image_disabled')
                if stage == 'persist':
                    from .commercial import configured as publication_configured
                    if not publication_configured():
                        entry['can_continue'] = False
                        entry.setdefault('state', 'PENDING_INTEGRATION')
                        entry.setdefault('error', 'business_publication_context_missing')
                    elif not entry.get('catalog_publication_id') or not entry.get('catalog_confirmed_context'):
                        entry['can_continue'] = False
                        entry.setdefault('error', 'business_publication_context_missing')
            else:
                entry['can_continue'] = False
        if operation == 11 and not missing:
            entry['request_preview'] = _operation_instructions(schedule, operations, operation, dependencies)
        required = (3 if operation == IMAGES else entry['catalog_element_count']
                    if operation == 11 and entry['catalog_stage'] == 'images' else 1)
        if entry['can_continue'] and required > limits['max_tool_calls']:
            entry.update(can_continue=False, error='business_budget_insufficient',
                         **tool_call_budget(required, limits['max_tool_calls']))
        if not entry.get('state'):
            entry['state'] = 'WAITING_DEPENDENCY' if missing else 'PENDING'
    _project_monitor(conn, operations, schedule)
    operations['36'] = {'state': 'PENDING_INTEGRATION', 'dependencies': [CONTENT, PUBLICATION],
        'waiting_for': [operation for operation in (CONTENT, PUBLICATION)
                        if not _dependency_ready(operations.get(str(operation), {}), operation)],
        'can_continue': False, 'error': 'business_video_sponsorship_unavailable'}
    # Operation 12: Bot421 cart and checkout, verified read-only (never configured by Agents).
    from .business_cart import entry as cart_entry
    operations['12'] = cart_entry(conn, operations)
    # A rejected AI request is an operational wait, not a failed business.
    # Keep the terminal execution and its evidence intact; manual continuation
    # follows the existing eligibility/idempotency checks above.
    for entry in operations.values():
        if entry.get('state') == 'FAILED' and entry.get('error') in (
                'insufficient_quota', 'codex_bridge_unavailable', 'codex_disabled',
                'business_codex_unavailable'):
            entry['state'] = 'PENDING_INTEGRATION'
    content = operations[str(CONTENT)]
    plan['content'] = {'available': not content['waiting_for'], 'state': content['state'], 'error': content.get('error')}
    return plan


def _dependency_ready(entry, operation):
    if not entry.get('text'):
        return False
    if operation in (CONTENT, 23):
        assessment = entry.get('assessment') or {}
        return (assessment.get('review_status') != 'REJECTED' and
                (assessment.get('manager_decision') == 'ACCEPT' or
                 assessment.get('review_status') == 'ACCEPTED' or entry.get('state') == 'APPROVED'))
    return True


def _operation_instructions(schedule, operations, operation, dependencies):
    evidence = '\n'.join(f'Operación {key}: {operations[str(key)]["text"][:1500]}' for key in dependencies)
    objective = schedule['definition']['request']['objective']
    return (FOLLOWUPS[operation][1] + '\nLa ubicación explícita del objetivo pertenece al negocio. '
        'Distinguila de la ubicación de proveedores y de una ubicación verificada.\n'
        + 'Objetivo original: ' + objective + '\n' + evidence)[:8000]


def tool_call_budget(required, authorized):
    return {'required_tool_calls': required, 'authorized_tool_calls': authorized,
            'diagnostic': f'Se necesitan {required} llamadas a herramientas y el agente tiene {authorized} autorizadas.'}


def keeps_frozen_budget(previous, publication_id):
    """Operation 18 retry: reuse the frozen budget only when the earlier attempt was not verified."""
    return bool(previous.get('payload')) and not previous.get('verified') and previous.get('publication_id') == publication_id


def _explicit_authorization(conn, schedule, operation):
    """Owner grant for this business and operation, or None (fail closed). Read-only.

    The grant carries the timetable the owner approved. Activation, other businesses and
    other operations never imply one.
    """
    from .operation_authorization import operation_authorization
    grant = operation_authorization(conn, schedule['owner_id'], schedule['agent_id'], schedule['id'], operation)
    if not grant or not grant['scope'].get('recurring'):
        return None
    return grant


def _project_monitor(conn, operations, schedule):
    """Monitors in CONTINUABLE_MONITORS: continuation creates their timetable only once.

    Read-only: it reads authorization, never grants or writes it.
    """
    for operation in CONTINUABLE_MONITORS:
        entry = operations.setdefault(str(operation), {})
        dependencies = (MONITORS[operation][0],)
        missing = [key for key in dependencies if not _dependency_ready(operations.get(str(key), {}), key)]
        registered = bool(entry.get('schedule_id')) and entry.get('schedule_id') != schedule['id']
        grant = _explicit_authorization(conn, schedule, operation)
        authorized = bool(grant)
        revision = conn.execute(select(m.agents.c.revision).where(m.agents.c.id == schedule['agent_id'])).scalar()
        entry.update(continuation_supported=True, dependencies=list(dependencies), waiting_for=missing,
                     authorization={'state': 'VALID' if authorized else 'REQUIRED', 'recurring': True,
                                    'revision': revision,
                                    'scope': {'business_id': schedule['id'], 'operation': operation}},
                     can_continue=not missing and not registered and authorized)
        if not entry.get('state'):
            entry['state'] = 'WAITING_DEPENDENCY' if missing else 'PENDING'


def _continue_monitor(conn, schedule, entry, operation):
    if entry.get('schedule_id') not in (None, schedule['id']):
        return  # Already scheduled: repeated or concurrent requests leave the timetable as it is.
    if entry.get('waiting_for'):
        raise EngineError('business_dependencies_pending', 409)
    if not _explicit_authorization(conn, schedule, operation):
        # Recurring execution always needs explicit owner authorization for this business and operation.
        raise EngineError('business_authorization_required', 409)
    from .pause_control import require_unpaused
    now = now_utc()
    dispatcher = Dispatcher(conn, now=now)
    principal = dispatcher._scheduled_author(schedule)
    agent = locked_agent(conn, principal, schedule['agent_id'])
    require_unpaused(conn, agent)
    timing = _authorized_timing(conn, schedule['owner_id'], agent, _explicit_authorization(conn, schedule, operation), now)
    if timing is None:
        raise EngineError('business_monitor_not_authorized', 409)
    objective = MONITORS[operation][1] + '\nNegocio: ' + schedule['definition']['request']['objective']
    if len(objective) > 4000:
        raise EngineError('invalid_objective')
    request = {**schedule['definition']['request'], 'objective': objective}
    saved, created = dispatcher.create_schedule(principal, agent['id'], {**timing, 'request': request},
                                               f'business-monitor:{schedule["id"]}:{operation}')
    if created:
        definition = {**saved['definition'], 'business_monitor': {'parent': schedule['id'], 'operation': operation}}
        conn.execute(update(m.schedules).where(m.schedules.c.owner_id == schedule['owner_id'],
            m.schedules.c.id == saved['id']).values(definition=definition))


def _continue_operation(conn, schedule, plan, operation, publication_context=None):
    entry = plan['operations'][str(operation)]
    if operation in CONTINUABLE_MONITORS:
        return _continue_monitor(conn, schedule, entry, operation)
    catalog_stage = entry.get('catalog_stage') if operation == 11 else None
    if (operation == 11 and catalog_stage == 'done'
            or operation == RELATIONSHIPS and entry.get('relationships_persisted')):
        return
    if (not entry['can_continue'] and entry.get('error') == 'business_budget_insufficient'):
        details = {}
        if 'required_tool_calls' in entry and 'authorized_tool_calls' in entry:
            details = tool_call_budget(entry['required_tool_calls'], entry['authorized_tool_calls'])
        raise EngineError('business_budget_insufficient', 409, details=details)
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
    if not (operation in (PUBLICATION, RELATIONSHIPS, BUDGET) or (operation == 11 and catalog_stage == 'persist')) and not can_use(conn, agent, 'codex'):
        raise EngineError('business_codex_unavailable', 409)
    root = schedule['id']
    attempts = conn.execute(select(m.schedules.c.id).where(
        m.schedules.c.owner_id == owner,
        m.schedules.c.definition['business_content_parent'].as_string() == root,
        or_(m.schedules.c.definition['business_operation_id'].as_integer() == operation,
            m.schedules.c.definition['business_operation_id'].as_integer().is_(None) if operation == CONTENT else False))
        .with_for_update()).scalars().all()
    dependencies = {str(key): plan['operations'][str(key)] for key in entry['dependencies']}
    if operation == BUDGET:
        from .business_budget import SKILL as BUDGET_SKILL, context_from_plan as budget_context
        from .skills import resolve
        context = budget_context(plan['operations'])
        context['business_id'] = root
        old = conn.execute(select(m.jobs.c.configuration_snapshot).where(
            m.jobs.c.owner_id == owner, m.jobs.c.id == entry.get('job_id'))).scalar() or {}
        previous = old.get('business_budget', {})
        if keeps_frozen_budget(previous, context['publication_id']):
            # A retry of an unfinished attempt keeps the frozen budget; a verified one is generated anew.
            context.update(payload=previous['payload'], write_confirmed=previous.get('write_confirmed', False),
                           skill=previous['skill'], target=previous['target'], inherited_from_job=entry.get('job_id'),
                           pending=previous.get('pending') or [])
        else:
            skill = resolve({'skill': True, 'skill_id': BUDGET_SKILL}, conn, owner)
            context['skill'] = {'id': skill.id, 'version': skill.version, 'instructions': skill.instructions}
        now = now_utc()
        when = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        definition = _definition('Preparar presupuestos comerciales y ganancias estimadas.',
                                 {**agent['limits'], 'max_corrections': 0}, when)
        definition['request'].update(skill_id=BUDGET_SKILL, instructions=entry['request_preview'])
        child, created = Dispatcher(conn, now=now).create_schedule(principal, agent['id'], definition,
            f'business-content:{root}:{operation}:{len(attempts)}')
        if created:
            metadata = {**child['definition'], 'business_content_parent': root, 'business_operation_id': operation,
                        'business_budget': context,
                        'business_input_results': {key: value.get('result_id') for key, value in dependencies.items()}}
            conn.execute(update(m.schedules).where(m.schedules.c.owner_id == owner, m.schedules.c.id == child['id'])
                         .values(definition=metadata))
        return
    if operation == RELATIONSHIPS:
        from .business_relationships import SKILL, context_from_plan
        from .skills import resolve
        context = context_from_plan(plan['operations'])
        context['business_id'] = root
        located = schedule['definition'].get('business_publication_context') or publication_context or {}
        context['supplier_scope'] = {'ambito': located.get('scope'), 'categoria_id': located.get('categoria_id'),
                                     'ciudad': located.get('city')}
        old = conn.execute(select(m.jobs.c.configuration_snapshot).where(
            m.jobs.c.owner_id == owner, m.jobs.c.id == entry.get('job_id'))).scalar() or {}
        previous = old.get('business_relationships', {})
        if previous.get('payload'):
            if previous['publication_id'] != context['publication_id'] or previous['products'] != context['products']:
                raise EngineError('business_relationships_catalog_unverified', 409)
            context.update(payload=previous['payload'], write_confirmed=previous.get('write_confirmed', False),
                           skill=previous['skill'], target=previous['target'])
            # Keep the analysis summary and origin so a retry stays traceable.
            context.update(inherited_from_job=entry.get('job_id'), coverage=previous.get('coverage') or {},
                           pending=previous.get('pending') or [],
                           no_write_required=previous.get('no_write_required', False))
            if 'write_payload' in previous:
                context['write_payload'] = previous['write_payload']
        else:
            skill = resolve({'skill': True, 'skill_id': SKILL}, conn, owner)
            context['skill'] = {'id': skill.id, 'version': skill.version, 'instructions': skill.instructions}
        now = now_utc()
        when = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        definition = _definition('Relacionar productos, insumos y proveedores del negocio.',
                                 {**agent['limits'], 'max_corrections': 0}, when)
        definition['request'].update(skill_id=SKILL, instructions=entry['request_preview'])
        child, created = Dispatcher(conn, now=now).create_schedule(principal, agent['id'], definition,
            f'business-content:{root}:{operation}:{len(attempts)}')
        if created:
            metadata = {**child['definition'], 'business_content_parent': root, 'business_operation_id': operation,
                        'business_relationships': context,
                        'business_input_results': {key: value.get('result_id') for key, value in dependencies.items()}}
            conn.execute(update(m.schedules).where(m.schedules.c.owner_id == owner, m.schedules.c.id == child['id'])
                         .values(definition=metadata))
        return
    evidence = '\n'.join(f'Operación {key}: {value["text"][:1500]}' for key, value in dependencies.items())
    objective = schedule['definition']['request']['objective']
    now = now_utc()
    when = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    definition = _definition(objective, {**agent['limits'], 'max_tool_calls': 1, 'max_corrections': 0}, when)
    if operation == IMAGES:
        if agent['limits']['max_tool_calls'] < 3:
            raise EngineError('business_budget_insufficient', 409, details=tool_call_budget(3, agent['limits']['max_tool_calls']))
        definition['request']['limits']['max_tool_calls'] = 3
        instruction = 'Generar tres imágenes ilustrativas usando la dirección visual aprobada.'
    elif operation == PUBLICATION:
        instruction = 'Publicar el micrositio con la galería ilustrativa verificada.'
    elif operation == 11 and catalog_stage == 'images':
        catalog = entry['catalog']
        required = len(catalog['elementos'])
        if agent['limits']['max_tool_calls'] < required:
            raise EngineError('business_budget_insufficient', 409, details=tool_call_budget(required, agent['limits']['max_tool_calls']))
        definition['request']['limits']['max_tool_calls'] = required
        instruction = 'Generar una imagen comercial específica por cada elemento del catálogo validado, usando su dirección visual.'
    elif operation == 11 and catalog_stage == 'persist':
        instruction = 'Persistir el catálogo validado con sus imágenes definitivas en el micrositio.'
    else:
        instruction = CONTENT_INSTRUCTIONS if operation == CONTENT else FOLLOWUPS[operation][1]
    definition['request']['instructions'] = (instruction + '\nLa ubicación explícita del objetivo pertenece al negocio. '
        'Distinguila de la ubicación de proveedores y de una ubicación verificada.\n'
        + 'Objetivo original: ' + objective + '\n' + evidence)[:8000]
    if operation == 11 and catalog_stage == 'catalog':
        definition['request']['instructions'] = entry['request_preview']
    child, created = Dispatcher(conn, now=now).create_schedule(principal, agent['id'], definition,
        f'business-content:{root}:{operation}:{len(attempts)}')
    if created:
        metadata = {**child['definition'], 'business_content_parent': root, 'business_operation_id': operation,
                    'business_input_results': {key: value.get('result_id') for key, value in dependencies.items()}}
        if operation == IMAGES:
            content = dependencies[str(CONTENT)]['content']
            metadata['business_image_direction'] = json.dumps(content, ensure_ascii=False)[:8000]
        if operation == 11 and catalog_stage == 'images':
            content = dependencies[str(CONTENT)]['content']
            direction = (content or {}).get('visual_direction') or objective
            metadata['business_catalog_images'] = {
                'business_id': root, 'direction': direction,
                'elementos': [{'sku': element['sku'], 'imagen': element['imagen']}
                              for element in entry['catalog']['elementos']]}
        if operation == 11 and catalog_stage == 'persist':
            # Los parámetros de dpia.business.catalog, exactos según su
            # esquema: sin 'catalog' anidado, con idempotency_key y los
            # elementos en el nivel superior. Si se pasa el metadato tal
            # cual, el registro rechaza el paso con invalid_contract.
            from .catalog import catalog_idempotency_key
            metadata['business_catalog_persist'] = {
                'business_id': root, 'publication_id': entry['catalog_publication_id'],
                'idempotency_key': catalog_idempotency_key(
                    root, entry['catalog_publication_id'], entry['catalog']),
                'content': entry['catalog_confirmed_context'],
                'elementos': entry['catalog']['elementos'],
                'images': [entry['catalog_images'][element['sku']]
                           for element in entry['catalog']['elementos']]}
        if operation == PUBLICATION:
            images = dependencies[str(IMAGES)]['images']
            metadata['business_publication'] = {
                'business_id': root,
                'content': publication_context,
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


AUTHORIZE_FIELDS = {'operation', 'owner_id', 'schedule_id', 'operation_id', 'authorization_id', 'expected_revision'}


def _owner_timetable(agent):
    """Default recurrence the owner accepts in the wizard. Built here, never supplied by the browser."""
    return {'timezone': agent['timezone'] or 'UTC', 'frequency': 'DAILY', 'weekdays': [1, 2, 3, 4, 5, 6, 7],
            'execution_time': '09:00', 'delivery_time': '09:30', 'dst_policy': 'REJECT_AMBIGUOUS_OR_NONEXISTENT'}


def authorize_business_operation(body):
    """Owner authorizes one recurring operation of one business. Reuses the operation_authorization grant."""
    from .operation_authorization import grant
    owner = body.get('owner_id')
    operation = body.get('operation_id')
    if set(body) != AUTHORIZE_FIELDS or type(owner) is not int or owner < 1:
        raise EngineError('invalid_contract')
    if type(operation) is not int or operation not in CONTINUABLE_MONITORS:
        raise EngineError('business_operation_continuation_unavailable', 409)
    if type(body['expected_revision']) is not int or body['expected_revision'] < 1:
        raise EngineError('invalid_contract')
    try:
        if str(UUID(body['schedule_id'])) != body['schedule_id'] or str(UUID(body['authorization_id'])) != body['authorization_id']:
            raise ValueError()
    except (TypeError, ValueError, AttributeError):
        raise EngineError('invalid_contract') from None
    with get_db_session(engine()) as db_session:
        conn = db_session.connection()
        active_user(conn, owner)
        schedule = conn.execute(_business_reference(owner, body['schedule_id'])).mappings().first()
        if schedule is None:
            raise EngineError('schedule_not_found', 404)
        agent = conn.execute(select(m.agents).where(m.agents.c.id == schedule['agent_id'],
            m.agents.c.owner_id == owner)).mappings().first()
        if agent is None:
            raise EngineError('schedule_not_found', 404)
        principal = Principal(owner, 'PWA_SERVICE', ACTOR, SCOPES, True, frozenset())
        grant(conn, principal, agent['id'], {'business_id': schedule['id'], 'operation': operation,
            'operation_id': body['authorization_id'], 'expected_revision': body['expected_revision'],
            'scope': {'operation': operation, 'recurring': True, 'timing': _owner_timetable(agent)}})
        schedule = conn.execute(_business_reference(owner, body['schedule_id'])).mappings().one()
        return {'owner_id': owner, 'business': _project(conn, schedule)}


def business_progress(body):
    owner = body.get('owner_id')
    if body.get('operation') == 'authorize_business_operation':
        return authorize_business_operation(body)
    start = body.get('operation') == 'start_business'
    resume = body.get('operation') == 'continue_business'
    if resume and 'schedule_id' not in body:
        raise EngineError('invalid_contract')
    operation = body.get('operation_id', CONTENT)
    fields = {'operation', 'owner_id'}
    if resume and 'operation_id' in body:
        fields.add('operation_id')
        if type(operation) is not int or operation not in (CONTENT, IMAGES, PUBLICATION, *FOLLOWUPS, *CONTINUABLE_MONITORS):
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
    with get_db_session(engine()) as db_session:
        conn = db_session.connection()
        if resume:
            # Lock before the first consistent read. A concurrent caller then
            # sees the ONCE registration committed by the owner of the lock.
            schedule = conn.execute(_business_reference(owner, body['schedule_id']).with_for_update()).mappings().first()
            active_user(conn, owner)
            if schedule is None:
                raise EngineError('schedule_not_found', 404)
            _continue_operation(conn, schedule, _project(conn, schedule), operation, publication_context)
            schedule = conn.execute(_business_reference(owner, body['schedule_id'])).mappings().one()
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
                raise EngineError('business_budget_insufficient', 409, details=tool_call_budget(2, agent['limits']['max_tool_calls']))
            now = now_utc()
            when = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
            schedule, _ = Dispatcher(conn, now=now).create_schedule(principal, agent['id'],
                _definition(objective, agent['limits'], when), key)
        return {'owner_id': owner, 'business': _project(conn, schedule)}


def _recurring_budget_available(conn, owner, agent, now):
    """True when points are configured, activation allows execution, and at least one point remains."""
    from .point_ledger import policy
    from services.agent_point_status import point_status
    source = policy(conn, agent)
    if not source or not source['presupuesto_puntos_periodo']:
        return False
    activation = conn.execute(select(m.agent_events.c.details).where(m.agent_events.c.owner_id == owner,
        m.agent_events.c.agent_id == agent['id'], m.agent_events.c.action == 'PWA_ACTIVATED').limit(1)).scalar()
    if activation and activation.get('execution_enabled') is False:
        return False
    balance = point_status(conn, owner, agent['id'], source['presupuesto_puntos_periodo'],
                          source['periodo_presupuesto'], source['zona_horaria'], now)
    return balance['effective_remaining'] >= 1


def _authorized_timing(conn, owner, agent, grant, now):
    """Timetable the owner approved in this business grant, or None. Never borrowed from another task."""
    if grant is None or not _recurring_budget_available(conn, owner, agent, now):
        return None
    timing = grant['scope'].get('timing')
    if not isinstance(timing, dict):
        return None
    return {key: value for key, value in timing.items() if key in SCHEDULE_CREATE['properties']}


def _recurring_timing(conn, owner, agent, now):
    """Automatic timetable from an enabled task, or None. Still used by the automatic monitors (26, 27)."""
    if not _recurring_budget_available(conn, owner, agent, now):
        return None
    candidates = conn.execute(select(m.schedules).where(m.schedules.c.owner_id == owner,
        m.schedules.c.agent_id == agent['id'], m.schedules.c.enabled.is_(True),
        m.schedules.c.legacy_task_id.is_not(None),
        m.schedules.c.definition['frequency'].as_string().in_(('DAILY', 'WEEKLY')))
        .order_by(m.schedules.c.created_at.desc()).limit(1)).mappings().first()
    if not candidates:
        return None
    from .configured_task_repository import ConfiguredTaskRepository
    configured = ConfiguredTaskRepository(conn).rows(agent, candidates['legacy_task_id'])
    if not configured or not configured[0]['habilitada'] or (configured[0]['parametros'] or {}).get('_deleted_at'):
        return None
    return {key: value for key, value in candidates['definition'].items() if key in SCHEDULE_CREATE['properties']}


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
    require_unpaused(conn, agent)
    automatic = _recurring_timing(conn, owner, agent, dispatcher.now)
    for operation, (dependency, objective) in MONITORS.items():
        if str(dependency) not in operations:
            continue
        if operation in CONTINUABLE_MONITORS:
            timing = _authorized_timing(conn, owner, agent, _explicit_authorization(conn, root, operation), dispatcher.now)
        else:
            timing = automatic
        if timing is None:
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
