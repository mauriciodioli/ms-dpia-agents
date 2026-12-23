"""Read-only traceability report for one operation 13 execution.

Built only from what Agents already persisted for the job: its configuration
snapshot, tasks, attempts, events, results and the Business MCP responses
stored as task outputs (including the read-back after business_initialize).
It performs SELECTs only: no writes, no provider or MCP calls, no retries.
"""
import json
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select

from . import models as m
from .business_relationships import _decimal, _normalized
from .errors import EngineError

# Mirror of result_assessment.classification(): reasons with an explicit category.
CLASSIFIED_REASONS = {
    'PARTIAL_JOB_RESULTS': 'PARTIAL', 'SEARCH_NO_MATCH': 'NO_MATCH',
    'STRUCTURED_JOB_OBJECTIVE_SATISFIED': 'SATISFIED', 'STRUCTURED_COMMERCIAL_OBJECTIVE_SATISFIED': 'SATISFIED',
    'VIDEO_COMPLETED': 'SATISFIED', 'SCRIPT_ADJUSTED': 'SATISFIED', 'QUOTE_DRAFT_PREPARED': 'SATISFIED',
}
VISIBLE = ('REVIEWING', 'APPROVED', 'READY_FOR_DELIVERY', 'DELIVERED')
MAX_TEXT = 1500


def _plain(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _text(value, limit=MAX_TEXT):
    if value is None:
        return None
    raw = value if isinstance(value, str) else json.dumps(_plain(value), ensure_ascii=False)
    return raw if len(raw) <= limit else raw[:limit] + '… (+' + str(len(raw) - limit) + ' caracteres)'


def _read(task):
    """Decoded Business/analysis response, tolerant of the FastMCP list envelope."""
    output = task.get('output')
    if not isinstance(output, dict) or 'summary' not in output:
        return None
    try:
        value = json.loads(output['summary'])
    except (TypeError, ValueError, RecursionError):
        return output.get('summary')
    if isinstance(value, dict) and set(value) == {'result'} and isinstance(value['result'], list):
        return value['result']
    return value


def _records(value, key):
    if not isinstance(value, list):
        return {}
    return {row.get(key): row for row in value if isinstance(row, dict) and row.get(key) is not None}


def _latest_decision(snapshot, tasks):
    last = snapshot.get('manager_latest_decision')
    if last:
        return last
    decisions = snapshot.get('manager_decisions') or {}
    for task in sorted(tasks, key=lambda row: -row['position']):
        if task['id'] in decisions:
            return {'task_id': task['id'], **decisions[task['id']]}
    return {}


def _readback(workflow, by_step, pub):
    """What Business returned after the write, compared with the frozen payload."""
    datos = (workflow.get('payload') or {}).get('datos') or {}
    resources = _records(_read(by_step['resources_after']), 'id') if 'resources_after' in by_step else {}
    costs = _records(_read(by_step['costs_after']), 'producto_id') if 'costs_after' in by_step else {}
    suppliers = {}
    for label, task in by_step.items():
        if label and label.startswith('supplier_after:'):
            suppliers.update(_records(_read(task), 'id'))
    compositions = {}
    for label, task in by_step.items():
        if label and label.startswith('composition:'):
            value = _read(task)
            if isinstance(value, dict):
                compositions[value.get('producto_id')] = value
    names = {_normalized(row.get('nombre')): row for row in resources.values()
             if row.get('activo') is True and row.get('publicacion_id') in (None, pub)}
    rows, issues, matched = [], [], 0
    refs = {}
    for expected in datos.get('recursos', []):
        row = names.get(_normalized(expected.get('nombre')))
        refs[expected.get('referencia')] = row.get('id') if row else None
        if not row:
            issues.append('Insumo ausente o inactivo en Business: ' + str(expected.get('nombre')))
            continue
        if row.get('unidad_medida') != expected.get('unidad_medida'):
            issues.append('Unidad distinta para ' + str(expected.get('nombre')) + ': Business ' +
                          str(row.get('unidad_medida')) + ' / payload ' + str(expected.get('unidad_medida')))
        for provider in expected.get('proveedores', []):
            found = [item for item in suppliers.values() if item.get('recurso_id') == row.get('id')
                     and item.get('comercio_id') == provider.get('comercio_id') and item.get('activo') is True]
            if not found:
                issues.append('Proveedor ' + str(provider.get('comercio_id')) + ' no asociado a ' + str(expected.get('nombre')))
            elif 'precio' in provider and _decimal(found[0].get('precio_actual')) != _decimal(provider.get('precio')):
                issues.append('Precio distinto ' + str(expected.get('nombre')) + '/' + str(provider.get('comercio_id')) +
                              ': Business ' + str(found[0].get('precio_actual')) + ' / payload ' + str(provider.get('precio')))
            else:
                matched += 1
            rows.append({'tipo': 'proveedor', 'insumo': expected.get('nombre'), 'recurso_id': row.get('id'),
                         'comercio_id': provider.get('comercio_id'), 'precio_payload': provider.get('precio'),
                         'precio_business': found[0].get('precio_actual') if found else None,
                         'moneda': (found[0].get('moneda') if found else provider.get('moneda'))})
    for product in datos.get('productos', []):
        pid = product.get('catalogo_elemento_id')
        lines = _records((compositions.get(pid) or {}).get('recursos'), 'recurso_id')
        for line in product.get('recursos', []):
            rid = refs.get(line.get('referencia'))
            actual = lines.get(rid) or {}
            same = (actual.get('activo') is True and _decimal(actual.get('cantidad')) == _decimal(line.get('cantidad'))
                    and _decimal(actual.get('porcentaje_merma')) == _decimal(line.get('porcentaje_merma')))
            if same:
                matched += 1
            elif not actual:
                issues.append('Línea de composición ausente: producto ' + str(pid) + ' / ' + str(line.get('referencia')))
            else:
                issues.append('Cantidad o merma distinta: producto ' + str(pid) + ' recurso ' + str(rid) + ': Business ' +
                              str(actual.get('cantidad')) + '/' + str(actual.get('porcentaje_merma')) + ' / payload ' +
                              str(line.get('cantidad')) + '/' + str(line.get('porcentaje_merma')))
            rows.append({'tipo': 'composicion', 'producto_id': pid, 'recurso_id': rid,
                         'cantidad_payload': line.get('cantidad'), 'cantidad_business': actual.get('cantidad'),
                         'merma_payload': line.get('porcentaje_merma'), 'merma_business': actual.get('porcentaje_merma')})
        cost = costs.get(pid) or {}
        if pid in costs or 'costs_after' in by_step:
            if cost.get('estado_calculo') != 'calculado':
                issues.append('Costo no calculado para producto ' + str(pid))
            rows.append({'tipo': 'costo', 'producto_id': pid, 'costo_total': cost.get('costo_total'),
                         'estado_calculo': cost.get('estado_calculo')})
    available = bool(resources or compositions or costs)
    return {'disponible': available, 'filas': _plain(rows), 'coincidencias': matched, 'discrepancias': issues,
            'insumos_activos_leidos': len([row for row in resources.values() if row.get('activo') is True]),
            'proveedores_leidos': len(suppliers), 'composiciones_leidas': len(compositions)}


def _registro(conn, owner, job_id):
    from .trace_log import read
    lines = read(conn, owner, job_id)
    if lines is None:
        return {'disponible': False, 'nota': 'El registro todavía no está activado: falta crear la tabla ae_trace_log '
                                             '(deployment/op13-trace-log.sql).'}
    return {'disponible': True, 'lineas': _plain(lines),
            'nota': None if lines else 'Esta ejecución es anterior al registro o no dejó líneas.'}


def _attempts(conn, job):
    """All executions of this operation 13, across the schedules that retries create."""
    if not job['schedule_id']:
        return []
    definition = conn.execute(select(m.schedules.c.definition).where(
        m.schedules.c.owner_id == job['owner_id'], m.schedules.c.id == job['schedule_id'])).scalar() or {}
    root = definition.get('business_content_parent')
    ids = [job['schedule_id']]
    if root:
        rows = conn.execute(select(m.schedules.c.id, m.schedules.c.definition).where(
            m.schedules.c.owner_id == job['owner_id'],
            m.schedules.c.definition['business_content_parent'].as_string() == root)).mappings().all()
        ids = [row['id'] for row in rows if (row['definition'] or {}).get('business_operation_id') == 13] or ids
    return conn.execute(select(m.jobs.c.id, m.jobs.c.schedule_id, m.jobs.c.state, m.jobs.c.error_code,
                               m.jobs.c.created_at).where(m.jobs.c.owner_id == job['owner_id'],
                        m.jobs.c.schedule_id.in_(ids)).order_by(m.jobs.c.created_at, m.jobs.c.id)).mappings().all()


def _earlier_step(conn, owner, jobs, job_id, step):
    """Most recent earlier attempt that ran the step; (job_id, task) or (None, None)."""
    earlier = [row['id'] for row in jobs if row['id'] != job_id]
    for other in reversed(earlier):
        task = conn.execute(select(m.tasks).where(m.tasks.c.owner_id == owner, m.tasks.c.job_id == other,
                            m.tasks.c.input_snapshot['business_step'].as_string() == step)
                            .order_by(m.tasks.c.position.desc())).mappings().first()
        if task:
            return other, dict(task)
    return None, None


def build(conn, job):
    """Assemble the report for an operation 13 job owned by the caller."""
    snapshot = job['configuration_snapshot'] or {}
    workflow = snapshot.get('business_relationships')
    if not isinstance(workflow, dict):
        raise EngineError('trace_not_operation_13', 409)
    owner, job_id = job['owner_id'], job['id']
    tasks = [dict(row) for row in conn.execute(select(m.tasks).where(
        m.tasks.c.owner_id == owner, m.tasks.c.job_id == job_id).order_by(m.tasks.c.position)).mappings()]
    attempts = conn.execute(select(m.attempts).where(m.attempts.c.owner_id == owner,
        m.attempts.c.task_id.in_([task['id'] for task in tasks]) if tasks else False)
        .order_by(m.attempts.c.started_at, m.attempts.c.number)).mappings().all()
    events = conn.execute(select(m.events).where(m.events.c.owner_id == owner, m.events.c.job_id == job_id)
                          .order_by(m.events.c.sequence)).mappings().all()
    results = conn.execute(select(m.results).where(m.results.c.owner_id == owner, m.results.c.job_id == job_id)
                           .order_by(m.results.c.version)).mappings().all()
    siblings = conn.execute(select(m.jobs.c.id, m.jobs.c.state, m.jobs.c.error_code, m.jobs.c.created_at).where(
        m.jobs.c.owner_id == owner, m.jobs.c.schedule_id == job['schedule_id'])
        .order_by(m.jobs.c.created_at, m.jobs.c.id)).mappings().all() if job['schedule_id'] else []

    pub = workflow.get('publication_id')
    tool_names = {value: key for key, value in (workflow.get('tools') or {}).items()}
    by_step = {(task['input_snapshot'] or {}).get('business_step'): task for task in tasks}
    by_task = {}
    for attempt in attempts:
        by_task.setdefault(attempt['task_id'], []).append({key: _plain(attempt[key]) for key in (
            'number', 'provider_id', 'state', 'error_code', 'started_at', 'finished_at')})
    failure = workflow.get('failure_details') or {}
    attempts_all = _attempts(conn, job)
    inherited = bool(workflow.get('payload')) and 'draft' not in by_step
    draft_job, _ = _earlier_step(conn, owner, attempts_all, job_id, 'draft') if inherited else (None, None)
    init_job, init_task = (_earlier_step(conn, owner, attempts_all, job_id, 'initialize')
                           if 'initialize' not in by_step and workflow.get('write_confirmed') else (None, None))
    retry = {'es_reintento': inherited, 'heredado_de': workflow.get('inherited_from_job') or draft_job,
             'borrador_en': draft_job, 'escritura_en': init_job}
    # Same rule as the assessment view: a rejected provider draft is untrusted
    # content, so its values are never served; field/rule diagnostics are.
    rejected = failure.get('task_id')
    decision = _latest_decision(snapshot, tasks)
    reason = decision.get('reason') or ''
    from .result_assessment import _corrected
    saved = snapshot.get('result_assessment') or {}
    stored = _corrected(saved)
    expected = CLASSIFIED_REASONS.get(reason) or (
        'INSUFFICIENT_EVIDENCE o DIVERGENT (decisión semántica)' if reason == 'MANAGER_SEMANTIC_REJECT'
        else 'INSUFFICIENT_EVIDENCE (motivo sin categoría propia)' if reason else None)
    datos = (workflow.get('payload') or {}).get('datos') or {}
    write = (workflow.get('write_payload') or {}).get('datos') or {}
    errors = []

    draft = by_step.get('draft')
    agents = {
        'estado_job': job['state'], 'error_code': job['error_code'],
        'decision_manager': decision.get('decision'), 'motivo_decision': reason or None,
        'cobertura': _plain(workflow.get('coverage') or {}), 'pendientes': _plain(workflow.get('pending') or []),
        'borrador': ('No se muestra: borrador rechazado (solo diagnóstico de campos y reglas).'
                     if draft and draft['id'] == rejected else _text(_read(draft)) if draft else
                     ('Heredado del snapshot (continuación)' if workflow.get('draft') else
                      'Reintento: el borrador se hizo en la ejecución ' + str(draft_job) if draft_job else
                      'Reintento: payload heredado de una ejecución anterior' if inherited else None)),
        'diagnostico_fallo': _plain(failure) or None,
        'clasificacion_mostrada': stored.get('result_classification'),
        'clasificacion_guardada': saved.get('result_classification'),
        'motivo_clasificacion': stored.get('classification_reason'),
        'clasificacion_esperada': expected,
        'resultados': [{'version': row['version'], 'evidence_status': row['evidence_status'],
                        'items': len((row['payload'] or {}).get('items') or []),
                        'findings': len((row['payload'] or {}).get('findings') or [])} for row in results],
    }
    if saved.get('result_classification') != stored.get('result_classification'):
        agents['nota_clasificacion'] = ('Guardada como ' + str(saved.get('result_classification')) +
                                        ' antes de la corrección; se muestra como ' + str(stored.get('result_classification')) + '.')
    if decision.get('decision') == 'ACCEPT' and stored.get('result_classification') == 'INSUFFICIENT_EVIDENCE':
        errors.append({'servicio': 'Agents', 'detalle': 'ACCEPT con motivo ' + reason + ' se muestra como Evidencia '
                       'insuficiente: el motivo no tiene categoría en result_assessment.classification().'})

    dispatcher = []
    for task in tasks:
        step = (task['input_snapshot'] or {}).get('business_step')
        hidden = task['id'] == rejected
        dispatcher.append({'posicion': task['position'], 'paso': step,
                           'herramienta': tool_names.get(task['tool_id'], task['tool_id']), 'tool_id': task['tool_id'],
                           'estado': task['state'], 'intentos': by_task.get(task['id'], []),
                           'parametros': _text((task['input_snapshot'] or {}).get('parameters'), 400),
                           'respuesta': None if hidden else _text(_read(task), 400)})
        for attempt in by_task.get(task['id'], []):
            if attempt['error_code']:
                errors.append({'servicio': 'Dispatcher', 'detalle': 'Paso ' + str(step) + ' intento ' +
                               str(attempt['number']) + ': ' + attempt['error_code']})

    initialize = by_step.get('initialize')
    response = _read(initialize) if initialize else None
    if initialize:
        status = ('Ejecutado: Business respondió completado' if isinstance(response, dict)
                  and response.get('estado') == 'completado' else 'Invocado, estado de la tarea ' + initialize['state'])
    elif init_task:
        earlier = _read(init_task)
        status = ('Ejecutado en el intento anterior (' + init_job + ')' + (': Business respondió completado'
                  if isinstance(earlier, dict) and earlier.get('estado') == 'completado' else ''))
        response = earlier
    elif workflow.get('no_write_required'):
        status = 'Omitido: las relaciones ya existían (no_write_required)'
    elif not workflow.get('payload'):
        status = 'No alcanzado: no se construyó payload'
    else:
        status = 'No ejecutado'
    mcp = {'business_initialize': status, 'write_confirmed': workflow.get('write_confirmed'),
           'no_write_required': workflow.get('no_write_required'),
           'autorizaciones_pendientes': list((workflow.get('blocked_tools') or {}).values()),
           'respuesta': _plain(response) if isinstance(response, (dict, list)) else _text(response)}
    if initialize and status.startswith('Invocado'):
        errors.append({'servicio': 'Business MCP', 'detalle': 'business_initialize no devolvió estado completado.'})

    readback = _readback(workflow, by_step, pub)
    from .business_readonly import report as business_report
    live = business_report(job, workflow)
    proof = (live.get('prueba_escritura') or {}).get('escritura_confirmada_en_base')
    if live.get('error'):
        errors.append({'servicio': 'Base de datos', 'detalle': 'No se pudo leer Business: ' + live['error']})
    elif (initialize or init_task) and proof is False:
        errors.append({'servicio': 'Base de datos', 'detalle': 'business_initialize se invocó pero no hay fila en '
                       'operacion_comercial con la clave de idempotencia de este job.'})
    elif not initialize and not init_task and proof and not inherited:
        errors.append({'servicio': 'Base de datos', 'detalle': 'Hay operacion_comercial con la clave de este job '
                       'pero no hay paso initialize registrado en Agents.'})
    if readback['discrepancias']:
        errors.append({'servicio': 'Base de datos', 'detalle': str(len(readback['discrepancias'])) +
                       ' discrepancias entre lo enviado y lo leído de Business.'})

    shown = siblings[-1]['id'] if siblings else None
    verified = workflow.get('verified')
    view = {'job_mostrado': shown, 'es_esta_ejecucion': shown == job_id if shown else None,
            'texto': (_text(verified, 600) if verified and job['state'] in VISIBLE else
                      'Falla business_relationships_unverified' if not verified and job['state'] in VISIBLE + ('COMPLETED',)
                      else 'Sin datos verificados (estado ' + str(job['state']) + ')')}
    if shown and shown != job_id:
        errors.append({'servicio': 'Business', 'detalle': 'La vista de progreso muestra otra ejecución (' + shown + ').'})

    stages = [
        ('Agents: borrador del modelo', bool(workflow.get('draft')) or inherited
         or bool(draft and draft['state'] == 'COMPLETED')),
        ('Agents: payload con cobertura suficiente', bool(workflow.get('payload'))),
        ('Business MCP: escritura confirmada', bool(workflow.get('write_confirmed'))),
        ('Base de datos: escritura comprobada en Business', bool(workflow.get('no_write_required')) or bool(proof)
         or proof is None and bool(workflow.get('write_confirmed'))),
        ('Dispatcher: lecturas de verificación', any(str(key).startswith('supplier_after:') for key in by_step)),
        ('Agents: verificación y ACCEPT', bool(verified) and decision.get('decision') == 'ACCEPT'),
        ('Presentación coherente con la decisión', not (decision.get('decision') == 'ACCEPT' and
                                                       stored.get('result_classification') in (None, 'INSUFFICIENT_EVIDENCE'))),
    ]
    return {
        'identificadores': {'job_id': job_id, 'correlation_id': job['correlation_id'], 'schedule_id': job['schedule_id'],
                            'publicacion_id': pub, 'clave_idempotencia': datos.get('clave_idempotencia'),
                            'clave_escritura': write.get('clave_idempotencia'),
                            'creado': _plain(job['created_at']), 'inicio': _plain(job['started_at']),
                            'fin': _plain(job['finished_at'])},
        'agents': agents, 'dispatcher': dispatcher,
        'b2b': 'B2B solo reenvía la solicitud a Agents y no guarda esta operación; no hay registro propio que cruzar.',
        'business_mcp': mcp, 'lectura_business': readback, 'base_business': live, 'vista_business': view,
        'etapas': [{'etapa': name, 'ok': ok} for name, ok in stages],
        'flujo_interrumpido_en': next((name for name, ok in stages if not ok), None),
        'errores': errors,
        'registro': _registro(conn, owner, job_id),
        'eventos': [{key: _plain(row[key]) for key in ('sequence', 'type', 'reason_code', 'created_at')} for row in events],
        'reintento': retry,
        'ejecuciones': [{**{key: _plain(row[key]) for key in ('id', 'state', 'error_code', 'created_at')},
                         'esta': row['id'] == job_id} for row in (attempts_all or siblings)],
    }
