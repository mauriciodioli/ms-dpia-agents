"""Offline TaskBox authorization for business image/catalog tools.

Operación 11 (catálogo) reuses dpia.business.image — one step per element,
with subject/catalog_sku — and persists with dpia.business.catalog. Both
must pass TaskBox.authorized() for a job whose business_operation_id is 11,
otherwise the catalog flow fails at claim time with tool_not_authorized
(images) or tool_authorization_revoked (persist) and the job is failed
before any image is generated. Operación 35 (galería) keeps working and
any other operation still fails closed. No network, no B2B/Bot421 calls.
"""
from uuid import uuid4

import pytest
from flask import Flask
from sqlalchemy import create_engine, insert, select, text

from agent_engine import models as m
from agent_engine.auth import now_utc
from agent_engine.business_progress import PREPARATION
from agent_engine.errors import EngineError
from agent_engine.integration_models import integrations
from agent_engine.task_box import TaskBox

IMAGE = 'dpia.business.image'
CATALOG = 'dpia.business.catalog'
PUBLISH = 'dpia.business.publication'
OWNER = 42


def _database():
    database = create_engine('sqlite://')
    now = now_utc()
    agent_id = str(uuid4())
    m.metadata.create_all(database)
    integrations.metadata.create_all(database)
    limits = dict(max_tool_calls=4, max_duration_seconds=300, max_output_tokens=2500, max_corrections=0)
    with database.begin() as conn:
        conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOLEAN, roll VARCHAR(30))'))
        conn.execute(text("INSERT INTO usuarios VALUES (42, 1, 'regular')"))
        conn.execute(insert(m.agents).values(id=agent_id, owner_id=OWNER, name='Comercial', description='',
            instructions='Investigar con evidencia.', timezone='UTC', configuration_state='ENABLED',
            revision=1, limits=limits, search_parameters={}, created_at=now, updated_at=now))
        conn.execute(insert(integrations).values(id='codex', enabled=True, revision=1, diagnostic={},
            config=dict(model='gpt-6.2-sol', timeout_seconds=30, max_output_tokens=2000), updated_at=now))
    return database, agent_id, now


def _authorized(database, agent_id, now, operation_id, tool_id, capabilities,
                reasoning_provider='openai.codex'):
    schedule_id, job_id, task_id = (str(uuid4()) for _ in range(3))
    parameters = ({'position': 0, 'direction': 'Empanada dorada horneada.',
                   'subject': 'Empanada dorada horneada sobre tabla de madera.',
                   'catalog_sku': 'EMP-1'} if tool_id == IMAGE else
                  {'business_id': str(uuid4()), 'publication_id': 9,
                   'idempotency_key': 'k' * 64, 'content': {},
                   'elementos': [], 'images': []} if tool_id == CATALOG else
                  {'business_id': str(uuid4()), 'content': {}, 'photos': []})
    with database.begin() as conn:
        conn.execute(insert(m.schedules).values(id=schedule_id, agent_id=agent_id, owner_id=OWNER,
            timezone='UTC', definition={'author': {'kind': 'SESSION', 'actor_id': str(OWNER)}},
            enabled=False, revision=2, created_at=now))
        conn.execute(insert(m.jobs).values(id=job_id, owner_id=OWNER, agent_id=agent_id,
            schedule_id=schedule_id, idempotency_key=str(uuid4()), request_hash='a' * 64,
            correlation_id=str(uuid4()), state='QUEUED', priority=0, revision=1, agent_revision=1,
            request_snapshot={'objective': 'Empanadas'},
            configuration_snapshot={'business_author': PREPARATION, 'business_operation_id': operation_id,
                                    'reasoning_provider': reasoning_provider, 'capabilities': capabilities},
            created_at=now, updated_at=now))
        conn.execute(insert(m.tasks).values(id=task_id, owner_id=OWNER, job_id=job_id,
            tool_id=tool_id, position=0, state='PENDING', input_snapshot={'parameters': parameters}))
    with database.connect() as conn:
        job = conn.execute(select(m.jobs).where(m.jobs.c.id == job_id)).mappings().one()
        task = conn.execute(select(m.tasks).where(m.tasks.c.id == task_id)).mappings().one()
        return TaskBox(database).authorized(conn, job, task)


def _image_app():
    app = Flask(__name__)
    app.config['DPIA_BUSINESS_IMAGE_ENABLED'] = True
    app.config['DPIA_CODEX_ENABLED'] = True
    return app


def test_image_authorized_for_operation_11():
    database, agent_id, now = _database()
    with _image_app().app_context():
        spec = _authorized(database, agent_id, now, 11, IMAGE, [IMAGE])
    assert spec.id == IMAGE


def test_image_still_authorized_for_operation_35():
    database, agent_id, now = _database()
    with _image_app().app_context():
        spec = _authorized(database, agent_id, now, 35, IMAGE, [IMAGE])
    assert spec.id == IMAGE


def test_image_rejected_for_other_operations():
    database, agent_id, now = _database()
    with _image_app().app_context():
        for operation_id in (34, 10, 23):
            with pytest.raises(EngineError, match='tool_not_authorized'):
                _authorized(database, agent_id, now, operation_id, IMAGE, [IMAGE])


def test_image_rejected_when_not_configured():
    database, agent_id, now = _database()
    with pytest.raises(EngineError, match='tool_not_authorized'):
        _authorized(database, agent_id, now, 11, IMAGE, [IMAGE])


def test_catalog_authorized_for_operation_11():
    database, agent_id, now = _database()
    spec = _authorized(database, agent_id, now, 11, CATALOG, [CATALOG])
    assert spec.id == CATALOG


def test_catalog_rejected_for_other_operations():
    database, agent_id, now = _database()
    for operation_id in (10, 35, 34):
        with pytest.raises(EngineError, match='tool_not_authorized'):
            _authorized(database, agent_id, now, operation_id, CATALOG, [CATALOG])


def test_publication_still_authorized_for_operation_10():
    database, agent_id, now = _database()
    spec = _authorized(database, agent_id, now, 10, PUBLISH, [PUBLISH])
    assert spec.id == PUBLISH
