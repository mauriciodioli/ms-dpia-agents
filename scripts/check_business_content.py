"""Offline recovery and ONCE idempotency checks for business preparation."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from flask import Flask
from sqlalchemy import create_engine, insert, select, text

from agent_engine import models as m
from agent_engine.auth import now_utc
from agent_engine.dispatcher import Dispatcher
from agent_engine.integration_models import integrations
from agent_engine.task_box import TaskBox
from agent_engine.business_progress import ACTOR, PREPARATION, _definition, business_progress


def test_preparation_preserves_historical_job_and_reuses_one_child_registration():
    database = create_engine('sqlite://')
    now = now_utc()
    owner = 42
    agent_id, schedule_id, job_id, task_id, result_id = (str(uuid4()) for _ in range(5))
    limits = dict(max_tool_calls=4, max_duration_seconds=300, max_output_tokens=2500, max_corrections=0)
    m.metadata.create_all(database)
    integrations.metadata.create_all(database)
    historical_evidence = {
        'schema_version': 'agents.result.v1', 'summary': (
            '[op-07] Proveedores existentes en Guadalajara.\n'
            '[op-08] Empanadas argentinas horneadas.\n'
            '[op-09] Identidad comercial de elaboración artesanal.'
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
        conn.execute(insert(m.schedules).values(id=schedule_id, agent_id=agent_id, owner_id=owner,
            timezone='UTC', definition=definition, enabled=False, revision=2, created_at=now))
        conn.execute(insert(m.jobs).values(id=job_id, owner_id=owner, agent_id=agent_id, schedule_id=schedule_id,
            idempotency_key='legacy-business', request_hash='a'*64, correlation_id=str(uuid4()),
            state='DELIVERED', priority=0, revision=1, agent_revision=1, request_snapshot=definition['request'],
            configuration_snapshot={}, created_at=now, updated_at=now))
        conn.execute(insert(m.tasks).values(id=task_id, owner_id=owner, job_id=job_id,
            tool_id='openai.analysis', position=0, state='COMPLETED', input_snapshot={}, output=historical_evidence))
        conn.execute(insert(m.results).values(id=result_id, owner_id=owner, job_id=job_id, version=1,
            schema_version='agents.result.v1', payload=historical_evidence,
            evidence_status='UNVERIFIED', created_at=now))
    app = Flask(__name__)
    app.config['DPIA_CODEX_ENABLED'] = True
    app.extensions['agent_engine_engine'] = database
    historical_lookup = {'operation': 'business_progress', 'owner_id': owner, 'schedule_id': job_id}
    resume = {**historical_lookup, 'operation': 'continue_business'}
    with app.app_context(), patch('agent_engine.provider_access.can_use', return_value=True):
        assert business_progress({**historical_lookup, 'owner_id': 43})['business'] is None
        before = business_progress(historical_lookup)['business']
        assert {'7', '8', '9'} <= before['operations'].keys()
        assert before['content']['available'] is True
        first = business_progress(resume)['business']
        second = business_progress(resume)['business']
        assert first['content']['state'] == 'SCHEDULED'
        assert second['operations'] == before['operations']
    with database.connect() as conn:
        registrations = conn.execute(select(m.schedules.c.definition)).scalars().all()
        assert len(registrations) == 2
        child, = [item for item in registrations if item.get('business_content_parent') == schedule_id]
        assert child['author']['actor_id'] == PREPARATION
        assert child['frequency'] == 'ONCE'
        assert child['request']['limits']['max_tool_calls'] == 1
        assert 'Proveedores existentes en Guadalajara' in child['request']['instructions']
        assert conn.execute(select(m.results.c.payload)).scalar_one() == historical_evidence
        assert conn.execute(select(m.jobs.c.id)).scalar_one() == job_id

    responses = {'steps': [{'tool': 'openai.analysis', 'parameters_json': '{}'}]}
    with app.app_context(), patch('agent_engine.planner.Planner._plan_via_codex', return_value=responses), \
            patch('agent_engine.codex_transport.CodexBridgeHTTP.available', return_value=True):
        with database.begin() as conn:
            report = Dispatcher(conn, now=now + timedelta(minutes=2)).tick()
            child_id, = report['queued']
            box = TaskBox(database)
            job = conn.execute(select(m.jobs).where(m.jobs.c.id == child_id)).mappings().one()
            task = conn.execute(select(m.tasks).where(m.tasks.c.job_id == child_id)).mappings().one()
            assert job['configuration_snapshot']['reasoning_provider'] == 'openai.codex'
            assert box.authorized(conn, job, task).provider == 'openai.codex'
            assert conn.execute(select(m.outbox.c.job_id)).scalar_one() == child_id


def test_content_validation_keeps_missing_facts_and_checks_video_duration():
    import json
    from agent_engine.business_progress import CONTENT_FIELDS, content_from_summary

    content = dict.fromkeys(CONTENT_FIELDS)
    content.update(title='Empanadas', offers=[], video_script='Empanadas horneadas a pedido.')
    assert content_from_summary(json.dumps(content)) == content
    content['video_script'] = ' '.join(['empanada'] * 61)
    assert content_from_summary(json.dumps(content)) is None
