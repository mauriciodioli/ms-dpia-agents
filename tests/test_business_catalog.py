"""Offline Operación 11 checks: contract validation, Manager gates, worker, chain.

Simulated only: no real credits, no network, no B2B/Bot421 calls. The B2B
POST is mocked at the signed_request boundary; the sqlite chain test uses
the same offline fixture style as scripts/check_business_content.py.
"""
import hashlib
import json
from dataclasses import asdict
from datetime import timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from flask import Flask
from sqlalchemy import create_engine, insert, select, text, update

from agent_engine import models as m
from agent_engine.auth import now_utc
from agent_engine.business_progress import ACTOR, PREPARATION, _definition, business_progress, CONTENT_FIELDS
from agent_engine.catalog import (TOOL as CATALOG_TOOL, build_payload, catalog_finding,
                                  catalog_idempotency_key, images_by_sku, validate_catalog,
                                  verify_persisted)
from agent_engine.dispatcher import Dispatcher
from agent_engine.errors import EngineError
from agent_engine.execution_manager import ExecutionManager
from agent_engine.integration_models import integrations
from agent_engine.image_worker import TOOL as IMAGE_TOOL, image_handlers
from agent_engine.outbox import OutboxPublisher
from agent_engine.planner import Planner
from agent_engine.publication_worker import publication_handlers
from agent_engine.task_box import TaskBox
from agent_engine.tools import default_registry
from agent_engine.worker import Worker

ELEMENTS = [
    {'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de carne',
     'descripcion': 'Empanada horneada de carne.', 'precio': 12.50, 'precio_promocional': 10.00,
     'moneda': 'MXN', 'sku': 'EMP-1',
     'imagen': 'Empanada dorada horneada sobre tabla de madera, vista cenital.', 'destacado': True},
    {'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de queso',
     'descripcion': 'Empanada horneada de queso.', 'precio': 11, 'precio_promocional': None,
     'moneda': 'MXN', 'sku': 'EMP-2',
     'imagen': 'Empanada de queso con queso fundido, fondo claro.', 'destacado': False},
]
CATALOG_JSON = json.dumps({'elementos': ELEMENTS}, ensure_ascii=False)
DIGEST = hashlib.sha256(b'fake-png-bytes').hexdigest()


def element(**overrides):
    item = dict(ELEMENTS[0])
    item.update(overrides)
    return item


def picture(sku, task_id=None, reference='a' * 32):
    return {'reference': reference, 'sha256': DIGEST, 'size_bytes': len(b'fake-png-bytes'),
            'task_id': task_id or str(uuid4()), 'illustrative': True, 'catalog_sku': sku}


def test_valid_catalog_normalizes_prices_and_keeps_skus():
    catalog = validate_catalog(CATALOG_JSON)
    assert [item['sku'] for item in catalog['elementos']] == ['EMP-1', 'EMP-2']
    assert catalog['elementos'][0]['precio'] == '12.5'
    assert catalog['elementos'][0]['precio_promocional'] == '10.0'
    assert catalog['elementos'][1]['precio'] == '11'
    assert catalog['elementos'][1]['precio_promocional'] is None


def test_catalog_rejects_every_bot421_rule():
    cases = [
        {'elementos': []},
        {'elementos': [element(moneda='XXX')]},
        {'elementos': [element(tipo='alquiler')]},
        {'elementos': [element(estado='archivado')]},
        {'elementos': [element(nombre='x' * 151)]},
        {'elementos': [element(descripcion='x' * 4001)]},
        {'elementos': [element(precio=-1)]},
        {'elementos': [element(precio=12.555)]},
        {'elementos': [element(precio=1000000000000)]},
        {'elementos': [element(precio_promocional=99)]},
        {'elementos': [element(sku='')]},
        {'elementos': [element(imagen='')]},
        {'elementos': [element(destacado=1)]},
        {'elementos': [element(), element(sku='EMP-1')]},
        {'elementos': [element(), element(extra='no')]},
        {'elementos': [element() for _ in range(11)]},
        {'otro': []},
        'no es json',
    ]
    for case in cases:
        try:
            validate_catalog(case)
        except EngineError as error:
            assert error.code == 'business_catalog_invalid', case
        else:
            raise AssertionError(f'catalog accepted: {case!r}')


def test_catalog_finding_accepts_persisted_elements_only():
    url = 'https://storage.googleapis.com/bucket_202404/business/42/x.png'
    persisted = {'publication_id': 9, 'elementos': [
        {'id': 101, 'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de carne',
         'precio': '12.5', 'moneda': 'MXN', 'sku': 'EMP-1', 'imagenes': [url], 'destacado': True}]}
    assert catalog_finding(json.dumps(persisted))['publication_id'] == 9
    assert catalog_finding(json.dumps({**persisted, 'publication_id': 0})) is None
    assert catalog_finding(json.dumps({**persisted, 'elementos': []})) is None
    bad_url = {**persisted, 'elementos': [{**persisted['elementos'][0], 'imagenes': ['http://example.com/x.png']}]}
    assert catalog_finding(json.dumps(bad_url)) is None
    assert catalog_finding('no es json') is None


def test_images_by_sku_requires_one_image_per_element():
    catalog = validate_catalog(CATALOG_JSON)
    images = [picture('EMP-1'), picture('EMP-2', reference='b' * 32)]
    assert set(images_by_sku(images, catalog)) == {'EMP-1', 'EMP-2'}
    for bad in ([picture('EMP-1')], [picture('EMP-1'), picture('EMP-1', reference='b' * 32)],
                [picture('EMP-1'), picture('OTRO', reference='b' * 32)],
                [picture('EMP-1'), {**picture('EMP-2', reference='b' * 32), 'reference': None}]):
        try:
            images_by_sku(bad, catalog)
        except EngineError as error:
            assert error.code == 'business_catalog_image_missing'
        else:
            raise AssertionError(f'images accepted: {bad!r}')


def test_idempotency_key_is_deterministic_and_content_bound():
    catalog = validate_catalog(CATALOG_JSON)
    key = catalog_idempotency_key('business-1', 9, catalog)
    assert key == catalog_idempotency_key('business-1', 9, catalog)
    assert key != catalog_idempotency_key('business-1', 10, catalog)
    changed = validate_catalog({'elementos': [element(precio=13.50), ELEMENTS[1]]})
    assert key != catalog_idempotency_key('business-1', 9, changed)


def test_build_payload_uses_bot421_field_names_only():
    catalog = validate_catalog(CATALOG_JSON)
    urls = {'EMP-1': ['https://storage.googleapis.com/bucket_202404/business/42/1.png'],
            'EMP-2': ['https://storage.googleapis.com/bucket_202404/business/42/2.png']}
    payload = build_payload(42, 'business-1', 9, {'country': 'México'}, catalog, urls)
    assert payload['idempotency_key'] == catalog_idempotency_key('business-1', 9, catalog)
    assert payload['publication_id'] == 9
    for item in payload['elementos']:
        assert set(item) == {'tipo', 'estado', 'nombre', 'descripcion', 'precio', 'precio_promocional',
                             'moneda', 'sku', 'imagenes', 'destacado'}
        assert item['imagenes'] == urls[item['sku']]
        assert 'categoria_id' not in item and 'created_at' not in item


def test_verify_persisted_rejects_any_mismatch():
    catalog = validate_catalog(CATALOG_JSON)
    urls = {'EMP-1': ['https://storage.googleapis.com/bucket_202404/business/42/1.png'],
            'EMP-2': ['https://storage.googleapis.com/bucket_202404/business/42/2.png']}
    expected = build_payload(42, 'business-1', 9, {}, catalog, urls)
    persisted = {'publication_id': 9, 'elementos': [
        {'id': 101, 'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de carne',
         'precio': '12.5', 'moneda': 'MXN', 'sku': 'EMP-1', 'imagenes': urls['EMP-1'], 'destacado': True},
        {'id': 102, 'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de queso',
         'precio': '11', 'moneda': 'MXN', 'sku': 'EMP-2', 'imagenes': urls['EMP-2'], 'destacado': False}]}
    assert verify_persisted(persisted, expected)['publication_id'] == 9
    for bad in ({**persisted, 'publication_id': 10},
                {**persisted, 'elementos': persisted['elementos'][:1]},
                {'publication_id': 9, 'elementos': [
                    {**persisted['elementos'][0], 'precio': '13.5'}, persisted['elementos'][1]]},
                {'publication_id': 9, 'elementos': [
                    {**persisted['elementos'][0], 'imagenes': urls['EMP-2']}, persisted['elementos'][1]]}):
        try:
            verify_persisted(bad, expected)
        except EngineError as error:
            assert error.code == 'business_catalog_unverified'
        else:
            raise AssertionError(f'persisted mismatch accepted: {bad!r}')


def test_plan_catalog_images_is_one_step_per_element():
    catalog = validate_catalog(CATALOG_JSON)
    plan = __import__('agent_engine.catalog', fromlist=['plan_catalog_images']).plan_catalog_images(
        {'objective': 'Empanadas'}, 'Dirección visual común', catalog['elementos'])
    assert [step['tool'] for step in plan['pipeline']] == ['dpia.business.image'] * 2
    assert [step['parameters']['position'] for step in plan['pipeline']] == [0, 1]
    assert [step['parameters']['catalog_sku'] for step in plan['pipeline']] == ['EMP-1', 'EMP-2']
    assert plan['pipeline'][0]['parameters']['subject'] == ELEMENTS[0]['imagen']
    assert all(step['parameters']['direction'] == 'Dirección visual común' for step in plan['pipeline'])
    single = __import__('agent_engine.catalog', fromlist=['plan_business_catalog']).plan_business_catalog(
        {'objective': 'Empanadas'}, {'business_id': str(uuid4())})
    assert [step['tool'] for step in single['pipeline']] == [CATALOG_TOOL]


def test_plan_business_images_still_three_steps_operation_35():
    plan = Planner.plan_business_images({'objective': 'Empanadas'}, 'Identidad común')
    assert [step['parameters']['position'] for step in plan['pipeline']] == [0, 1, 2]
    assert all(step['tool'] == 'dpia.business.image' for step in plan['pipeline'])
    assert all('subject' not in step['parameters'] for step in plan['pipeline'])


def test_registry_registers_catalog_and_per_item_image():
    registry = default_registry()
    assert registry.tools[CATALOG_TOOL].capability == 'publication'
    assert registry.tools[CATALOG_TOOL].provider == 'dpia.b2b'
    catalog = validate_catalog(CATALOG_JSON)
    params = {'business_id': str(uuid4()), 'publication_id': 9,
              'idempotency_key': catalog_idempotency_key('business-1', 9, catalog),
              'content': {}, 'elementos': catalog['elementos'], 'images': [picture('EMP-1'), picture('EMP-2', reference='b' * 32)]}
    registry.validate_step({'tool': CATALOG_TOOL, 'parameters': params}, {CATALOG_TOOL})
    registry.validate_step({'tool': 'dpia.business.image',
                            'parameters': {'position': 19, 'direction': 'x', 'subject': 'y', 'catalog_sku': 'EMP-1'}},
                           {'dpia.business.image'})
    try:
        registry.validate_step({'tool': 'dpia.business.image',
                                'parameters': {'position': 20, 'direction': 'x'}},
                               {'dpia.business.image'})
    except EngineError:
        pass
    else:
        raise AssertionError('image position 20 accepted')


def test_publication_worker_registers_both_publication_tools():
    handlers = publication_handlers({})
    assert set(handlers.handlers) == {'dpia.business.publication', CATALOG_TOOL}


def _manager_job(operation_id):
    return {'configuration_snapshot': {'business_author': PREPARATION, 'business_operation_id': operation_id},
            'request_snapshot': {'objective': 'Empanadas'}}


def _result(summary, findings=()):
    return {'schema_version': 'agents.result.v1', 'summary': summary,
            'findings': [{'text': text, 'source_ids': []} for text in findings],
            'sources': [], 'warnings': []}


def test_manager_accepts_only_a_valid_catalog():
    manager = ExecutionManager(Mock(), default_registry())
    task = {'tool_id': 'openai.analysis', 'input_snapshot': {'parameters': {}}}
    assert manager.evaluate_step(_manager_job(11), task, _result(CATALOG_JSON), False) == (
        'ACCEPT', 'BUSINESS_CATALOG_PREPARED')
    assert manager.evaluate_step(_manager_job(11), task, _result('no es un catálogo'), False) == (
        'REJECT', 'BUSINESS_CATALOG_INVALID')


def test_manager_checks_image_sku_and_persisted_catalog():
    manager = ExecutionManager(Mock(), default_registry())
    image_task = {'tool_id': 'dpia.business.image',
                  'input_snapshot': {'parameters': {'position': 0, 'direction': 'x', 'catalog_sku': 'EMP-1'}}}
    output = _result('Imagen comercial ilustrativa', [json.dumps(picture('EMP-1'))])
    assert manager.evaluate_step(_manager_job(11), image_task, output, True) == (
        'CONTINUE', 'BUSINESS_CATALOG_IMAGE_READY')
    assert manager.evaluate_step(_manager_job(11), image_task, output, False) == (
        'ACCEPT', 'BUSINESS_CATALOG_IMAGES_READY')
    wrong = _result('Imagen comercial ilustrativa', [json.dumps(picture('EMP-2', reference='b' * 32))])
    assert manager.evaluate_step(_manager_job(11), image_task, wrong, False) == (
        'REJECT', 'BUSINESS_CATALOG_IMAGE_INVALID')
    catalog = validate_catalog(CATALOG_JSON)
    params = {'business_id': str(uuid4()), 'publication_id': 9, 'elementos': catalog['elementos']}
    persisted = {'publication_id': 9, 'elementos': [
        {'id': 101, 'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de carne',
         'precio': '12.5', 'moneda': 'MXN', 'sku': 'EMP-1', 'imagenes': ['https://storage.googleapis.com/x/1.png'], 'destacado': True},
        {'id': 102, 'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de queso',
         'precio': '11', 'moneda': 'MXN', 'sku': 'EMP-2', 'imagenes': ['https://storage.googleapis.com/x/2.png'], 'destacado': False}]}
    catalog_task = {'tool_id': CATALOG_TOOL, 'input_snapshot': {'parameters': params}}
    assert manager.evaluate_step(_manager_job(11), catalog_task, _result('ok', [json.dumps(persisted)]), False) == (
        'ACCEPT', 'BUSINESS_CATALOG_PERSISTED')
    assert manager.evaluate_step(_manager_job(11), catalog_task,
                                 _result('ok', [json.dumps({**persisted, 'publication_id': 8})]), False) == (
        'REJECT', 'BUSINESS_CATALOG_INVALID')


def _persist_params(business_id):
    catalog = validate_catalog(CATALOG_JSON)
    return {'business_id': business_id, 'publication_id': 9,
            'idempotency_key': catalog_idempotency_key(business_id, 9, catalog),
            'content': {'country': 'México'}, 'elementos': catalog['elementos'],
            'images': [picture('EMP-1'), picture('EMP-2', reference='b' * 32)]}


def _transfer_url(owner, task_id, digest):
    return f'https://storage.googleapis.com/bucket_202404/business/{owner}/{task_id}-{digest}.png'


def test_persist_catalog_transfers_every_image_before_posting():
    business_id = str(uuid4())
    params = _persist_params(business_id)
    urls = {image['catalog_sku']: _transfer_url(42, image['task_id'], DIGEST) for image in params['images']}
    persisted = {'publication_id': 9, 'elementos': [
        {'id': 101, 'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de carne',
         'precio': '12.5', 'moneda': 'MXN', 'sku': 'EMP-1', 'imagenes': [urls['EMP-1']], 'destacado': True},
        {'id': 102, 'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de queso',
         'precio': '11', 'moneda': 'MXN', 'sku': 'EMP-2', 'imagenes': [urls['EMP-2']], 'destacado': False}]}
    context = Mock()
    context.lease.owner_id = 42
    handler = publication_handlers({}).handlers[CATALOG_TOOL].run
    with patch('agent_engine.publication_worker.CodexBridgeHTTP') as bridge, \
            patch('agent_engine.publication_worker.transfer') as transfer, \
            patch('agent_engine.publication_worker.signed_request', return_value=persisted) as posted:
        bridge.return_value.image_bytes.return_value = b'fake-png-bytes'
        transfer.side_effect = lambda config, owner, task, digest, data: {
            'url': _transfer_url(owner, task, digest), 'sha256': digest, 'illustrative': True}
        output = handler(context, params)
    assert transfer.call_count == 2
    assert posted.call_count == 1
    body = json.loads(posted.call_args.args[1].decode())
    assert posted.call_args.args[2] == 'application/vnd.dpia.business-catalog+json'
    assert body['idempotency_key'] == params['idempotency_key']
    assert [item['imagenes'] for item in body['elementos']] == [[urls['EMP-1']], [urls['EMP-2']]]
    assert output['summary'] == 'Catálogo persistido: 2 elementos en la publicación 9'
    assert json.loads(output['findings'][0]['text'])['publication_id'] == 9


def test_persist_catalog_posts_nothing_when_a_transfer_fails():
    business_id = str(uuid4())
    params = _persist_params(business_id)
    context = Mock()
    context.lease.owner_id = 42
    handler = publication_handlers({}).handlers[CATALOG_TOOL].run
    with patch('agent_engine.publication_worker.CodexBridgeHTTP') as bridge, \
            patch('agent_engine.publication_worker.transfer') as transfer, \
            patch('agent_engine.publication_worker.signed_request') as posted:
        bridge.return_value.image_bytes.return_value = b'fake-png-bytes'
        transfer.side_effect = [ {'url': 'https://storage.googleapis.com/x/1.png', 'sha256': DIGEST, 'illustrative': True},
                                 EngineError('business_media_unavailable', 503) ]
        try:
            handler(context, params)
        except EngineError as error:
            assert error.code == 'business_media_unavailable'
        else:
            raise AssertionError('persist accepted a failed transfer')
    posted.assert_not_called()


def test_persist_catalog_rejects_a_mismatched_b2b_response():
    business_id = str(uuid4())
    params = _persist_params(business_id)
    context = Mock()
    context.lease.owner_id = 42
    handler = publication_handlers({}).handlers[CATALOG_TOOL].run
    wrong = {'publication_id': 9, 'elementos': [
        {'id': 101, 'tipo': 'fisico', 'estado': 'publicado', 'nombre': 'Empanada de carne',
         'precio': '99', 'moneda': 'MXN', 'sku': 'EMP-1',
         'imagenes': ['https://storage.googleapis.com/x/1.png'], 'destacado': True}]}
    with patch('agent_engine.publication_worker.CodexBridgeHTTP') as bridge, \
            patch('agent_engine.publication_worker.transfer') as transfer, \
            patch('agent_engine.publication_worker.signed_request', return_value=wrong):
        bridge.return_value.image_bytes.return_value = b'fake-png-bytes'
        transfer.side_effect = lambda config, owner, task, digest, data: {
            'url': _transfer_url(owner, task, digest), 'sha256': digest, 'illustrative': True}
        try:
            handler(context, params)
        except EngineError as error:
            assert error.code == 'business_catalog_unverified'
        else:
            raise AssertionError('persist accepted a mismatched response')


# The parts of a business are already delivered by the Dispatcher when B2B asks for the next stage.
@pytest.mark.parametrize('part_state', ['REVIEWING', 'DELIVERED'])
@pytest.mark.parametrize('product_count', [2, 4])
def test_catalog_chain_end_to_end_offline(product_count, part_state):
    database = create_engine('sqlite://')
    now = now_utc().replace(microsecond=0)
    owner = 42
    agent_id, schedule_id, job_id, task_id, result_id = (str(uuid4()) for _ in range(5))
    limits = dict(max_tool_calls=3 if product_count == 4 else 4, max_duration_seconds=300,
                  max_output_tokens=2500, max_corrections=0)
    m.metadata.create_all(database)
    integrations.metadata.create_all(database)
    historical_evidence = {
        'schema_version': 'agents.result.v1', 'summary': (
            '[op-07] Proveedores existentes en Guadalajara.\n'
            '[op-08] Empanadas argentinas horneadas.\n'
            '[op-09] Identidad comercial de elaboración artesanal.\n'
            '[op-15] Costos unitarios con evidencia de proveedores.\n'
            '[op-16] Precios y márgenes con evidencia de proveedores.'
        ), 'sources': [], 'findings': [], 'warnings': [],
    }
    with database.begin() as conn:
        conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOLEAN, roll VARCHAR(30))'))
        conn.execute(text("INSERT INTO usuarios VALUES (42, 1, 'regular'), (43, 1, 'regular')"))
        conn.execute(insert(m.agents).values(id=agent_id, owner_id=owner, name='Comercial', description='',
            instructions='Investigar con evidencia.', timezone='UTC', configuration_state='ENABLED',
            revision=1, limits=limits, search_parameters={}, created_at=now, updated_at=now))
        conn.execute(insert(integrations).values(id='codex', enabled=True, revision=1, diagnostic={},
            config=dict(model='gpt-6.2-sol', timeout_seconds=30, max_output_tokens=2000), updated_at=now))
        definition = _definition('Empanadas argentinas en Guadalajara', limits, now - timedelta(minutes=1))
        definition['author'] = {'kind': 'PWA_SERVICE', 'actor_id': ACTOR}
        context = {'country': 'México', 'city': 'Guadalajara', 'postal_code': '44100', 'language': 'es',
            'scope': 'Gastronomía', 'category': 'Empanadas', 'title': 'Empanadas del Horno GDL',
            'description': 'Empanadas horneadas de tres sabores.', 'codigo_postal_id': 10, 'ambito_id': 11,
            'categoria_id': 12}
        definition['business_publication_context'] = context
        conn.execute(insert(m.schedules).values(id=schedule_id, agent_id=agent_id, owner_id=owner,
            timezone='UTC', definition=definition, enabled=False, revision=2, created_at=now))
        conn.execute(insert(m.jobs).values(id=job_id, owner_id=owner, agent_id=agent_id, schedule_id=schedule_id,
            idempotency_key='legacy-business', request_hash='a' * 64, correlation_id=str(uuid4()),
            state='DELIVERED', priority=0, revision=1, agent_revision=1, request_snapshot=definition['request'],
            configuration_snapshot={}, created_at=now, updated_at=now))
        conn.execute(insert(m.tasks).values(id=task_id, owner_id=owner, job_id=job_id,
            tool_id='openai.analysis', position=0, state='COMPLETED', input_snapshot={}, output=historical_evidence))
        conn.execute(insert(m.results).values(id=result_id, owner_id=owner, job_id=job_id, version=1,
            schema_version='agents.result.v1', payload=historical_evidence,
            evidence_status='UNVERIFIED', created_at=now))
    app = Flask(__name__)
    app.config['DPIA_CODEX_ENABLED'] = True
    app.config['DPIA_BUSINESS_IMAGE_ENABLED'] = True
    app.extensions['agent_engine_engine'] = database
    historical_lookup = {'operation': 'business_progress', 'owner_id': owner, 'schedule_id': job_id}
    resume = {**historical_lookup, 'operation': 'continue_business', 'operation_id': 11}

    def add_child(conn, operation, payload, decision):
        child_schedule, child_job, child_task, child_result = (str(uuid4()) for _ in range(4))
        conn.execute(insert(m.schedules).values(id=child_schedule, agent_id=agent_id, owner_id=owner,
            timezone='UTC', enabled=False, revision=2, created_at=now - timedelta(seconds=1),
            definition={**definition, 'business_content_parent': schedule_id, 'business_operation_id': operation}))
        conn.execute(insert(m.jobs).values(id=child_job, owner_id=owner, agent_id=agent_id,
            schedule_id=child_schedule, idempotency_key=f'child-{operation}-{child_job[:8]}', request_hash='b' * 64,
            correlation_id=str(uuid4()), state=part_state, priority=0, revision=1, agent_revision=1,
            request_snapshot=definition['request'], configuration_snapshot={
                'manager_latest_decision': decision, 'manager_decisions': {child_task: decision}},
            created_at=now, updated_at=now))
        conn.execute(insert(m.tasks).values(id=child_task, owner_id=owner, job_id=child_job,
            tool_id='openai.analysis', position=0, state='COMPLETED', input_snapshot={}, output=payload))
        conn.execute(insert(m.results).values(id=child_result, owner_id=owner, job_id=child_job, version=1,
            schema_version='agents.result.v1', payload=payload, evidence_status='UNVERIFIED', created_at=now))
        conn.execute(update(m.jobs).where(m.jobs.c.id == child_job).values(configuration_snapshot={
            'manager_latest_decision': decision, 'manager_decisions': {child_task: decision},
            'result_reviews': {child_result: {'decision': 'ACCEPTED', 'result_id': child_result}}}))
        return child_schedule, child_job, child_task, child_result

    content = dict.fromkeys(CONTENT_FIELDS)
    content.update(title='Empanadas', offers=[], city='Guadalajara', country='México',
                   visual_direction='Empanadas horneadas, luz cálida, fondo claro.')
    content_payload = {**historical_evidence, 'summary': json.dumps(content)}
    publication_payload = {**historical_evidence, 'summary': 'https://dpia.site/publicacion/9',
        'findings': [{'text': json.dumps({'publication_id': 9, 'microsite_id': 9,
                                           'url': 'https://dpia.site/publicacion/9'}), 'source_ids': []}]}
    items = ELEMENTS if product_count == 2 else ELEMENTS + [
        element(sku='EMP-3', nombre='Empanada de cebolla'),
        element(sku='EMP-4', nombre='Empanada de verduras'),
    ]
    skus = [item['sku'] for item in items]
    catalog_payload = {**historical_evidence, 'summary': json.dumps({'elementos': items})}
    with database.begin() as conn:
        add_child(conn, 34, content_payload,
                  {'decision': 'ACCEPT', 'reason': 'BUSINESS_CONTENT_PREPARED', 'task_id': task_id})
        add_child(conn, 10, publication_payload,
                  {'decision': 'ACCEPT', 'reason': 'BUSINESS_PUBLICATION_READY', 'task_id': task_id})
        add_child(conn, 11, catalog_payload,
                  {'decision': 'ACCEPT', 'reason': 'BUSINESS_CATALOG_PREPARED', 'task_id': task_id})
    with app.app_context(), patch('agent_engine.provider_access.can_use', return_value=True), \
            patch('agent_engine.commercial.configured', return_value=True):
        assert business_progress({**historical_lookup, 'owner_id': 43})['business'] is None
        plan = business_progress(historical_lookup)['business']
        entry = plan['operations']['11']
        assert entry['catalog_stage'] == 'images'
        assert entry['catalog_element_count'] == product_count
        if product_count == 4:
            assert entry['can_continue'] is False
            assert entry['error'] == 'business_budget_insufficient'
            assert (entry['required_tool_calls'], entry['authorized_tool_calls']) == (4, 3)
            with pytest.raises(EngineError) as error:
                business_progress(resume)
            assert error.value.status == 409
            assert error.value.code == 'business_budget_insufficient'
            assert error.value.details['authorized_tool_calls'] == 3
            with database.begin() as conn:
                conn.execute(update(m.agents).where(m.agents.c.id == agent_id).values(
                    limits={**limits, 'max_tool_calls': 4}))
            entry = business_progress(historical_lookup)['business']['operations']['11']
        assert entry['can_continue'] is True
        assert entry['state'] != 'COMPLETED'
        assert plan['operations']['36']['state'] == 'PENDING_INTEGRATION'
        assert plan['operations']['36']['error'] == 'business_video_sponsorship_unavailable'
        first = business_progress(resume)['business']
        second = business_progress(resume)['business']
        assert first['operations']['11'] == second['operations']['11']
        assert first['operations']['11']['state'] == 'SCHEDULED'
    with database.connect() as conn:
        rows = conn.execute(select(m.schedules.c.definition).where(
            m.schedules.c.definition['business_operation_id'].as_integer() == 11)).scalars().all()
        assert len(rows) == 2
        images_meta = [row for row in rows if row.get('business_catalog_images')][0]['business_catalog_images']
        assert [item['sku'] for item in images_meta['elementos']] == skus
        assert images_meta['direction'] == 'Empanadas horneadas, luz cálida, fondo claro.'
    responses = {'steps': [{'tool': 'openai.analysis', 'parameters_json': '{}'}]}
    with app.app_context(), patch('agent_engine.provider_access.can_use', return_value=True), \
            patch('agent_engine.planner.Planner._plan_via_codex', return_value=responses), \
            patch('agent_engine.codex_transport.CodexBridgeHTTP.available', return_value=True):
        with database.begin() as conn:
            report = Dispatcher(conn, now=now + timedelta(minutes=2)).tick()
            assert report['queued']
            images_job = conn.execute(select(m.jobs).where(
                m.jobs.c.schedule_id == first['operations']['11']['schedule_id'])).mappings().one()
            image_tasks = conn.execute(select(m.tasks).where(
                m.tasks.c.job_id == images_job['id']).order_by(m.tasks.c.position)).mappings().all()
            assert [task['tool_id'] for task in image_tasks] == ['dpia.business.image'] * product_count
            assert [task['input_snapshot']['parameters']['catalog_sku'] for task in image_tasks] == skus
            assert [task['input_snapshot']['parameters']['position'] for task in image_tasks] == list(range(product_count))
    clock = [now + timedelta(minutes=2)]
    box = TaskBox(database, registry=default_registry(), clock=lambda: clock[0])
    streams = Mock()
    messages = []

    def publish(capability, message):
        messages.append((capability, asdict(message) | {'owner_id': str(message.owner_id)}))
        return f'{len(messages)}-0'

    streams.publish.side_effect = publish
    outbox = OutboxPublisher(box, streams)
    data = b'fake-png-bytes'

    def fake_generate(*args, **kwargs):
        return {'output': {'image': {'reference': uuid4().hex, 'sha256': DIGEST, 'size_bytes': len(data)}}}

    def fake_persist(_config, raw, _content_type):
        payload = json.loads(raw)
        assert payload['owner_id'] == owner
        assert payload['publication_id'] == 9
        return {'publication_id': 9, 'elementos': [
            {**element, 'id': index + 100} for index, element in enumerate(payload['elementos'])
        ]}

    def tick():
        with database.begin() as conn:
            return Dispatcher(conn, now=clock[0]).tick()

    def process(worker, capability):
        assert outbox.publish_batch()['published'] == 1
        published_capability, fields = messages.pop(0)
        assert published_capability == capability
        assert worker._handle(capability, '1-0', fields) == 'COMPLETED'

    with app.app_context(), patch('agent_engine.provider_access.can_use', return_value=True), \
            patch('agent_engine.commercial.configured', return_value=True), \
            patch('agent_engine.image_worker.ProviderHandlers.prepare',
                  return_value=({'revision': 1, 'config': {'model': 'fixture', 'timeout_seconds': 30}},
                                None, 1000, {}, 'codex')), \
            patch('agent_engine.codex_transport.CodexBridgeHTTP.available', return_value=True), \
            patch('agent_engine.codex_transport.CodexBridgeHTTP.request', side_effect=fake_generate) as generate, \
            patch('agent_engine.codex_transport.CodexBridgeHTTP.image_bytes', return_value=data), \
            patch('agent_engine.publication_worker.transfer', side_effect=lambda config, owner, task, digest, data:
                  {'url': _transfer_url(owner, task, digest)}), \
            patch('agent_engine.publication_worker.signed_request', side_effect=fake_persist) as persist:
        image_worker = Worker(box, streams, image_handlers(database, app.config), ('image',), auto_heartbeat=False)
        image_worker.start()
        first_task = image_tasks[0]
        with database.begin() as conn:
            with pytest.raises(EngineError, match='tool_not_authorized'):
                box.authorized(conn, {**images_job, 'configuration_snapshot': {
                    **images_job['configuration_snapshot'], 'business_operation_id': 34}}, first_task)
            with pytest.raises(EngineError, match='tool_not_authorized'):
                box.authorized(conn, {**images_job, 'configuration_snapshot': {
                    **images_job['configuration_snapshot'], 'business_operation_id': 35}}, first_task)
            gallery_job = {**images_job, 'configuration_snapshot': {
                **images_job['configuration_snapshot'], 'business_operation_id': 35}}
            gallery_task = {**first_task, 'input_snapshot': {
                'parameters': {'position': 0, 'direction': 'Portada'}}}
            assert box.authorized(conn, gallery_job, gallery_task).id == IMAGE_TOOL
            with patch('agent_engine.provider_access.revoked', return_value=True), \
                    pytest.raises(EngineError, match='provider_access_revoked'):
                box.authorized(conn, images_job, first_task)
            with patch('agent_engine.integrations.require_enabled', side_effect=EngineError('integration_disabled')), \
                    pytest.raises(EngineError, match='integration_disabled'):
                box.authorized(conn, images_job, first_task)
            wrong = {**first_task['input_snapshot'], 'parameters': {
                **first_task['input_snapshot']['parameters'], 'catalog_sku': 'SKU-AJENO'}}
            conn.execute(update(m.tasks).where(m.tasks.c.id == first_task['id']).values(input_snapshot=wrong))
        assert outbox.publish_batch()['rejected'] == 1
        generate.assert_not_called()
        failed = business_progress(historical_lookup)['business']['operations']['11']
        assert failed['error'] == 'tool_not_authorized'
        assert failed['can_continue'] is True
        assert failed['catalog_stage'] == 'images'
        assert failed['catalog_element_count'] == product_count

        with patch('agent_engine.business_progress.now_utc', return_value=clock[0]):
            retried = business_progress(resume)['business']['operations']['11']
        assert retried['schedule_id'] != first['operations']['11']['schedule_id']
        clock[0] += timedelta(minutes=1)
        assert tick()['queued']
        for _ in skus:
            process(image_worker, 'image')
        assert generate.call_count == product_count

        next_stage = business_progress(historical_lookup)['business']['operations']['11']
        assert next_stage['catalog_stage'] == 'persist'
        assert set(next_stage['catalog_images']) == set(skus)
        assert next_stage['state'] != 'COMPLETED'
        with patch('agent_engine.business_progress.now_utc', return_value=clock[0]):
            business_progress(resume)
        clock[0] += timedelta(minutes=1)
        assert tick()['queued']
        with database.connect() as conn:
            task, = conn.execute(select(m.tasks).where(m.tasks.c.tool_id == CATALOG_TOOL)).mappings()
            job = conn.execute(select(m.jobs).where(m.jobs.c.id == task['job_id'])).mappings().one()
            for wrong_job, wrong_task in (
                ({**job, 'schedule_id': retried['schedule_id']}, task),
                (job, {**task, 'input_snapshot': {'parameters': {**task['input_snapshot']['parameters'],
                                                                'publication_id': 10}}}),
            ):
                with pytest.raises(EngineError, match='tool_not_authorized'):
                    box.authorized(conn, wrong_job, wrong_task)
            with pytest.raises(EngineError, match='agent_not_found'):
                box.authorized(conn, {**job, 'owner_id': 43}, task)

        publication_worker = Worker(box, streams, publication_handlers(app.config), ('publication',), auto_heartbeat=False)
        publication_worker.start()
        process(publication_worker, 'publication')
        persist.assert_called_once()
        plan = business_progress(historical_lookup)['business']
        entry = plan['operations']['11']
        assert entry['catalog_stage'] == 'done'
        assert entry['state'] == 'COMPLETED'
        assert entry['can_continue'] is False
        assert entry['catalog_persisted']['publication_id'] == 9
        assert [element['sku'] for element in entry['catalog_persisted']['elementos']] == skus
        with database.connect() as conn:
            assert len(conn.execute(select(m.tasks.c.id).where(m.tasks.c.tool_id == 'openai.analysis')).all()) == 4
            schedules_before = conn.execute(select(m.schedules.c.id)).all()
        business_progress(resume)
        with database.connect() as conn:
            assert conn.execute(select(m.schedules.c.id)).all() == schedules_before

        if product_count == 4:
            with patch('agent_engine.business_progress.now_utc', return_value=clock[0]):
                business_progress({**resume, 'operation_id': 35})
            clock[0] += timedelta(minutes=1)
            assert tick()['queued']
            for _ in range(3):
                process(image_worker, 'image')
            gallery = business_progress(historical_lookup)['business']['operations']['35']
            assert gallery['state'] == 'COMPLETED'
            assert len(gallery['images']) == 3
