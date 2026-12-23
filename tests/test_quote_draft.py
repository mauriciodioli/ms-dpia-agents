"""Quote draft requested by DPIA B2B: signed request, real Dispatcher, worker and delivery. The AI is simulated."""
from dataclasses import asdict
import hashlib
import hmac
import json
import time
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from flask import Flask
from sqlalchemy import create_engine, insert, select, text

from agent_engine import init_app, models, quote_draft
from agent_engine.auth import now_utc
from agent_engine.dispatcher import Dispatcher
from agent_engine.integration_models import integrations
from agent_engine.outbox import OutboxPublisher
from agent_engine.provider_handlers import provider_handlers
from agent_engine.pwa_activation import PATH, QUOTES_PATH
from agent_engine.task_box import TaskBox
from agent_engine.worker import Worker

SECRET = 'test-secret-' * 4
BUSINESS = 'business-key-' * 4
CATALOG = [{'ref': 'p4', 'nombre': 'Docena de empanadas de carne', 'precio': '180.00'},
           {'ref': 'p5', 'nombre': 'Docena de empanadas de pollo', 'precio': '170.00'},
           {'ref': 'r40', 'nombre': 'Hielo', 'precio': None}]
DRAFT = {'items': [{'ref': 'p4', 'cantidad': 3}, {'ref': 'p5', 'cantidad': '1.0'}],
         'faltantes': [{'nombre': 'Gaseosa 2 litros', 'cantidad': 10}], 'preguntas': ['¿Algún invitado es vegetariano?'],
         'mensaje': 'Puse 4 docenas. La gaseosa no está en tu catálogo.'}


@pytest.fixture
def services():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOLEAN, roll VARCHAR(20))'))
        conn.execute(text("INSERT INTO usuarios VALUES (1,1,'regular'),(2,1,'regular')"))
        conn.execute(text('CREATE TABLE publicacion (id INTEGER PRIMARY KEY, user_id INTEGER)'))
        conn.execute(text('INSERT INTO publicacion VALUES (7,1),(8,2)'))
    models.metadata.create_all(engine)
    integrations.metadata.create_all(engine)
    now = now_utc()
    with engine.begin() as conn:
        conn.execute(insert(models.agents).values(id=str(uuid4()), owner_id=1, name='Agent', description='',
            instructions='Process requests', timezone='UTC', configuration_state='ENABLED', revision=1, search_parameters={},
            limits=dict(max_tool_calls=2, max_output_tokens=2000, max_duration_seconds=300, max_corrections=0),
            created_at=now, updated_at=now))
        conn.execute(insert(integrations).values(id='codex', enabled=True, revision=1, diagnostic={},
            config=dict(model='gpt-6.2-sol', timeout_seconds=30, max_output_tokens=2000), updated_at=now))
    app = Flask(__name__)
    app.config.update(PWA_ACTIVATION_SECRET=SECRET, DPIA_BUSINESS_HMAC_SECRET=BUSINESS, DPIA_CODEX_ENABLED=True)
    app.extensions['agent_engine_engine'] = engine
    init_app(app)
    with app.app_context():  # As the Dispatcher command runs.
        yield app.test_client(), engine


def post(client, body, secret=SECRET, path=PATH):
    raw, stamp = json.dumps(body).encode(), str(int(time.time()))
    sign = hmac.new(secret.encode(), stamp.encode() + b'\n' + path.encode() + b'\n' + raw, hashlib.sha256).hexdigest()
    return client.post(path, data=raw, content_type='application/json',
                       headers={'X-DPIA-Timestamp': stamp, 'X-DPIA-Signature': sign})


def order(**changes):
    return {'operation': 'quote_draft', 'owner_id': 1, 'publicacion_id': 7, 'request_id': str(uuid4()),
            'pedido': '40 empanadas y 10 gaseosas para un cumpleaños', 'catalogo': CATALOG, 'borrador': [], **changes}


def lookup(draft_id, **changes):
    return {'operation': 'quote_draft_status', 'owner_id': 1, 'publicacion_id': 7, 'draft_id': draft_id, **changes}


PLAN = {'steps': [{'tool': quote_draft.TOOL, 'parameters_json': json.dumps({'enfoque': 'Buscar las empanadas y avisar la gaseosa.'})}]}


def plan(engine, reply=PLAN):
    """Dispatcher -> Manager -> Planner with the skill -> Dispatcher. Returns the prompt and the round report."""
    with patch('agent_engine.codex_transport.CodexBridgeHTTP.request', return_value={'output': reply}) as bridge, engine.begin() as conn:
        report = Dispatcher(conn, now=now_utc().replace(microsecond=0)).tick()
    return bridge, report


def run(engine, reply):
    """One real round: Dispatcher and Planner -> outbox -> TaskBox and analysis worker -> Dispatcher."""
    _, planned = plan(engine)
    with engine.begin() as conn:
        job_id, = planned['scheduled']
        assert conn.execute(select(models.tasks.c.tool_id).where(models.tasks.c.job_id == job_id)).scalar_one() == quote_draft.TOOL
    streams, box = Mock(), TaskBox(engine)
    streams.publish.return_value = '1-0'
    assert OutboxPublisher(box, streams).publish_batch()['published'] == 1
    capability, message = streams.publish.call_args.args
    worker = Worker(box, streams, provider_handlers(engine, {'DPIA_CODEX_ENABLED': True}), [capability], auto_heartbeat=False)
    worker.start()
    with patch('agent_engine.codex_transport.CodexBridgeHTTP.request', return_value={'output': reply}) as bridge:
        state = worker._handle(capability, '1-0', {key: str(value) for key, value in asdict(message).items()})
    with engine.begin() as conn:
        report = Dispatcher(conn, now=now_utc().replace(microsecond=0)).tick()
    return job_id, state, bridge, report


def test_request_is_signed_owned_and_idempotent(services):
    client, engine = services
    body = order()
    assert post(client, body, secret='x' * 40).status_code == 401
    for bad in (order(pedido='  '), order(catalogo=[]), order(borrador=[{'ref': 'p4', 'cantidad': '-1'}]), order(request_id='1'),
                order(catalogo=[{'ref': '4', 'nombre': 'x', 'precio': None}]), {**body, 'extra': 1}, order(owner_id='1')):
        assert post(client, bad).status_code == 400, bad
    assert post(client, order(publicacion_id=8)).status_code == 403
    assert post(client, order(owner_id=2, publicacion_id=8)).status_code == 404  # That owner has no agent.
    accepted = post(client, body)
    assert accepted.status_code == 200
    assert post(client, body).json == accepted.json
    assert post(client, {**body, 'pedido': 'otra cosa'}).status_code == 409
    assert post(client, order()).status_code == 409  # One at a time for each business.
    draft_id = accepted.json['draft_id']
    assert post(client, lookup(draft_id)).json == {'estado': 'en_curso'}
    assert post(client, lookup(str(uuid4()))).status_code == 404
    assert post(client, lookup(draft_id, owner_id=2, publicacion_id=8)).status_code == 404
    with engine.connect() as conn:
        assert len(conn.execute(select(models.schedules)).all()) == 1


def test_business_channel_has_its_own_key_and_only_quotes(services):
    client, engine = services
    body, channel = order(), dict(secret=BUSINESS, path=QUOTES_PATH)
    assert post(client, body, path=QUOTES_PATH).status_code == 401  # The B2B key does not open it...
    assert post(client, body, secret=BUSINESS).status_code == 401   # ...nor the Business key the B2B channel.
    assert post(client, {'operation': 'billing_policy', 'owner_id': 1}, **channel).status_code == 400
    assert post(client, order(publicacion_id=8), **channel).status_code == 403
    draft_id = post(client, body, **channel).json['draft_id']
    assert post(client, lookup(draft_id), **channel).json == {'estado': 'en_curso'}
    _, state, _, _ = run(engine, DRAFT)
    assert state == 'COMPLETED' and post(client, lookup(draft_id), **channel).json['estado'] == 'listo'
    client.application.config['DPIA_BUSINESS_HMAC_SECRET'] = ''
    assert post(client, body, secret='', path=QUOTES_PATH).status_code == 401


def test_draft_goes_through_the_dispatcher_and_back(services):
    client, engine = services
    draft_id = post(client, order()).json['draft_id']
    job_id, state, bridge, report = run(engine, DRAFT)
    assert state == 'COMPLETED' and job_id in report['informational_delivered']
    assert bridge.call_args.kwargs['text_only'] is True and '40 empanadas' in bridge.call_args.kwargs['prompt']
    assert post(client, lookup(draft_id)).json == {'estado': 'listo', 'borrador': {
        **DRAFT, 'items': [{'ref': 'p4', 'cantidad': '3'}, {'ref': 'p5', 'cantidad': '1'}],
        'faltantes': [{'nombre': 'Gaseosa 2 litros', 'cantidad': '10'}]}}
    # The next correction is a new order that carries the current draft.
    again = post(client, order(pedido='una docena más de carne', borrador=[{'ref': 'p4', 'cantidad': '3'}]))
    assert again.status_code == 200 and again.json['draft_id'] != draft_id


def test_products_outside_the_catalog_are_never_delivered(services):
    client, engine = services
    draft_id = post(client, order()).json['draft_id']
    _, state, _, _ = run(engine, {**DRAFT, 'items': [{'ref': 'p99', 'cantidad': 1}]})
    assert state != 'COMPLETED'
    # It closes at once, says why, and the merchant can ask again.
    assert post(client, lookup(draft_id)).json == {'estado': 'fallido', 'motivo': 'respuesta_invalida'}
    assert post(client, order()).status_code == 200


@pytest.mark.parametrize('raw', [None, [], {}, {**DRAFT, 'total': 5}, {**DRAFT, 'mensaje': ''}, {**DRAFT, 'items': None},
    {**DRAFT, 'items': [{'ref': 'p4', 'cantidad': 0}]}, {**DRAFT, 'items': [{'ref': 'p4', 'cantidad': 'dos'}]},
    {**DRAFT, 'items': [{'ref': 'p4', 'cantidad': 1}] * 2}, {**DRAFT, 'items': [{'ref': ['p4'], 'cantidad': 1}]}])
def test_malformed_answers_are_rejected(raw):
    assert quote_draft.clean(raw, {'catalogo': CATALOG}) is None


def test_planner_works_with_the_skill_and_cannot_rewrite_the_request(services):
    client, engine = services
    body = order()
    post(client, body)
    bridge, report = plan(engine)
    job_id, = report['scheduled']
    prompt = bridge.call_args.kwargs['prompt']
    assert 'Prepare the draft of a quote' in prompt and '40 empanadas' in prompt and 'dpia.amazon.search' not in prompt
    with engine.connect() as conn:
        job = conn.execute(select(models.jobs).where(models.jobs.c.id == job_id)).mappings().one()
        assert job['configuration_snapshot']['planning_skill']['id'] == 'customer-quote'
        assert conn.execute(select(models.tasks.c.input_snapshot)).scalar_one()['parameters'] == {
            'pedido': body['pedido'], 'catalogo': CATALOG, 'borrador': [], 'enfoque': 'Buscar las empanadas y avisar la gaseosa.'}
        assert len(conn.execute(select(models.usage)).all()) == 1  # The planning call is recorded.
        jobs = {'job': job, 'events': conn.execute(select(models.events)).mappings().all(),
                'tasks': conn.execute(select(models.tasks)).mappings().all(), 'attempts': []}
    from agent_engine.office import build_stops
    rooms = [stop['room'] for stop in build_stops(**jobs, planned=True, skill='customer-quote')]
    assert rooms == ['recepcion', 'dispatcher', 'manager', 'planner', 'manager', 'dispatcher', 'cola']


@pytest.mark.parametrize('proposal', [{}, {'enfoque': ''}, {'enfoque': 'x', 'catalogo': []}, {'enfoque': 'x', 'pedido': 'otro'}])
def test_a_plan_that_touches_the_request_is_discarded(services, proposal):
    client, engine = services
    draft_id = post(client, order()).json['draft_id']
    _, report = plan(engine, {'steps': [{'tool': quote_draft.TOOL, 'parameters_json': json.dumps(proposal)}]})
    assert report['scheduled'] == []
    assert post(client, lookup(draft_id)).json == {'estado': 'fallido', 'motivo': 'planificacion'}
    assert post(client, order()).status_code == 200


def test_the_skill_is_reserved_for_quotes():
    from agent_engine import skills
    assert skills.REGISTRY['customer-quote'].reserved
    with patch('agent_engine.skills.SkillRepository', create=True), create_engine('sqlite://').connect() as conn:
        assert set(skills.planning_catalog(conn, 1)) == {'business-creation', 'commercial-search'}


def test_worker_receives_the_skill_and_the_plan(services):
    client, engine = services
    post(client, order())
    _, _, bridge, _ = run(engine, DRAFT)
    prompt = bridge.call_args.kwargs['prompt']
    assert 'Prepare the draft of a quote' in prompt and 'avisar la gaseosa' in prompt


def test_a_silent_provider_also_closes_the_draft(services):
    client, engine = services
    draft_id = post(client, order()).json['draft_id']
    from agent_engine.errors import EngineError
    with patch('agent_engine.provider_handlers.uuid4', side_effect=EngineError('codex_bridge_disconnected', 503)):
        run(engine, DRAFT)
    assert post(client, lookup(draft_id)).json == {'estado': 'fallido', 'motivo': 'sin_respuesta'}
