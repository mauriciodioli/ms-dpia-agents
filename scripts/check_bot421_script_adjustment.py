from dataclasses import asdict
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from flask import Flask
from sqlalchemy import create_engine, insert, select, text

from agent_engine import init_app, models
from agent_engine.auth import now_utc
from agent_engine.dispatcher import Dispatcher
from agent_engine.integration_models import integrations
from agent_engine.outbox import OutboxPublisher
from agent_engine.provider_handlers import provider_handlers
from agent_engine.script_adjustment import PATH, TOOL
from agent_engine.task_box import TaskBox
from agent_engine.worker import Worker

SECRET = 'test-secret-' * 4


@pytest.fixture
def services(monkeypatch):
    monkeypatch.setenv('DPIA_AGENTS_SCRIPT_ADJUST_ENABLED', 'true')
    monkeypatch.setenv('DPIA_BOT421_B2B_HMAC_SECRET', SECRET)
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOLEAN, roll VARCHAR(20))'))
        conn.execute(text("INSERT INTO usuarios VALUES (1,1,'regular'),(2,1,'regular')"))
        conn.execute(text('CREATE TABLE publicacion (id INTEGER PRIMARY KEY, user_id INTEGER)'))
        conn.execute(text('INSERT INTO publicacion VALUES (7,1)'))
    models.metadata.create_all(engine)
    integrations.metadata.create_all(engine)
    now = now_utc()
    with engine.begin() as conn:
        conn.execute(insert(models.agents).values(id=str(uuid4()), owner_id=1,
            name='Agent', description='', instructions='Process requests', timezone='UTC',
            configuration_state='ENABLED', revision=1, search_parameters={},
            limits=dict(max_tool_calls=2, max_output_tokens=2000, max_duration_seconds=300, max_corrections=0),
            created_at=now, updated_at=now))
        conn.execute(insert(integrations).values(id='codex', enabled=True, revision=1, diagnostic={},
            config=dict(model='gpt-6.2-sol', timeout_seconds=30, max_output_tokens=2000), updated_at=now))
    fake_redis = Mock()
    nonces = set()

    def claim(key, *_args, **_kwargs):
        if key in nonces:
            return False
        nonces.add(key)
        return True

    fake_redis.set.side_effect = claim
    monkeypatch.setattr('agent_engine.script_adjustment.RedisStreams.from_config',
                        lambda config: SimpleNamespace(client=fake_redis))
    app = Flask(__name__)
    app.extensions['agent_engine_engine'] = engine
    init_app(app)
    return app.test_client(), engine


def signed_post(client, body, path=PATH, *, nonce=None, signer=SECRET):
    stamp = str(int(time.time()))
    nonce = nonce or str(uuid4())
    raw = json.dumps(body, separators=(',', ':'), sort_keys=True).encode()
    message = '\n'.join(('POST', path, stamp, nonce)).encode() + b'\n' + raw
    signature = hmac.new(signer.encode(), message, hashlib.sha256).hexdigest()
    return client.post(path, data=raw, content_type='application/json', headers={
        'X-DPIA-Timestamp': stamp, 'X-DPIA-Request-ID': nonce, 'X-DPIA-Signature': signature,
    })


def request_data():
    subject = dict(usuario_id=1, publicacion_id=7, session_ref='a' * 64, jwt_exp=int(time.time()) + 600)
    return subject, dict(subject, script='Un texto original.', duration_seconds=15, language='es',
                         idempotency_key=str(uuid4()))


def test_admission_replay_idempotency_scope_and_disabled(services, monkeypatch):
    client, engine = services
    subject, body = request_data()
    assert signed_post(client, body, signer='invalid').status_code == 401
    assert signed_post(client, dict(body, jwt_exp=int(time.time()) - 1)).status_code == 401
    assert signed_post(client, dict(body, duration_seconds=True)).status_code == 400
    assert signed_post(client, dict(body, script=' ')).status_code == 400
    assert signed_post(client, dict(body, usuario_id=2)).status_code == 403
    nonce = str(uuid4())
    accepted = signed_post(client, body, nonce=nonce)
    assert accepted.status_code == 202
    assert signed_post(client, body, nonce=nonce).status_code == 409
    assert signed_post(client, body).json == accepted.json
    assert signed_post(client, dict(body, script='Nuevo.')).status_code == 409
    assert signed_post(client, dict(body, idempotency_key=str(uuid4()))).status_code == 409
    lookup = dict(subject, **accepted.json)
    assert signed_post(client, lookup, PATH + '/status').json == {'state': None}
    assert signed_post(client, dict(lookup, session_ref='b' * 64), PATH + '/status').status_code == 403
    with engine.connect() as conn:
        assert len(conn.execute(select(models.schedules)).all()) == 1
        assert conn.execute(select(models.jobs)).first() is None
        assert conn.execute(select(models.outbox)).first() is None
    monkeypatch.delenv('DPIA_AGENTS_SCRIPT_ADJUST_ENABLED')
    assert signed_post(client, body).status_code == 503


def test_existing_dispatch_outbox_worker_and_delivered_result(services):
    client, engine = services
    subject, body = request_data()
    accepted = signed_post(client, body)
    assert accepted.status_code == 202
    lookup = dict(subject, **accepted.json)
    with engine.begin() as conn:
        report = Dispatcher(conn, now=now_utc().replace(microsecond=0)).tick()
        job_id, = report['scheduled']
        assert job_id in report['queued']
        assert conn.execute(select(models.tasks.c.tool_id)).scalar_one() == TOOL
    assert signed_post(client, lookup, PATH + '/status').json == {'state': 'QUEUED', 'job_id': job_id}
    with engine.begin() as conn:
        assert Dispatcher(conn).tick()['scheduled'] == []
        assert len(conn.execute(select(models.outbox)).all()) == 1

    streams = Mock()
    streams.publish.return_value = '1-0'
    box = TaskBox(engine)
    report = OutboxPublisher(box, streams).publish_batch()
    with engine.connect() as conn:
        assert report['published'] == 1, (report, conn.execute(select(models.jobs.c.error_code)).scalar_one())
    capability, message = streams.publish.call_args.args
    assert capability == 'analysis'
    worker = Worker(box, streams, provider_handlers(engine, {'DPIA_CODEX_ENABLED': True}), [capability], auto_heartbeat=False)
    worker.start()
    reply = {'output': {'script': 'Texto ajustado.'}, 'model': 'gpt-6.2-sol', 'text_only_verified': True}
    with patch('agent_engine.codex_transport.CodexBridgeHTTP.request', return_value=reply) as bridge:
        assert worker._handle(capability, '1-0', {key: str(value) for key, value in asdict(message).items()}) == 'COMPLETED'
        assert bridge.call_args.kwargs['text_only'] is True
    with engine.begin() as conn:
        assert job_id in Dispatcher(conn, now=now_utc().replace(microsecond=0)).tick()['informational_delivered']
        assert conn.execute(select(models.usage.c.provider_id)).scalar_one() == 'openai.codex'
    assert signed_post(client, lookup, PATH + '/status').json == {
        'state': 'DELIVERED', 'job_id': job_id, 'duration_seconds': 15, 'script': 'Texto ajustado.',
    }


def test_bridge_rejects_text_without_verified_isolation():
    path = Path(__file__).resolve().parents[1] / 'deployment/codex-bridge-service.py'
    spec = importlib.util.spec_from_file_location('test_script_bridge', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    service = module.CodexBridgeService(SimpleNamespace(socket_path='/tmp/unused', max_concurrent=1, enabled=True))
    service.isolation_verified = True
    with patch.object(service, '_run') as command:
        assert service._execute_codex({'text_only': True, 'prompt': 'test'})['error_code'] == 'isolation_unavailable'
        command.assert_not_called()
