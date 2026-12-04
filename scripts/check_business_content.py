"""Offline recovery and ONCE idempotency checks for business preparation."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from flask import Flask
from sqlalchemy import create_engine, insert, select, text, update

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
    resume = {**historical_lookup, 'operation': 'continue_business', 'operation_id': 34}
    with app.app_context(), patch('agent_engine.provider_access.can_use', return_value=True):
        assert business_progress({**historical_lookup, 'owner_id': 43})['business'] is None
        before = business_progress(historical_lookup)['business']
        assert {'7', '8', '9'} <= before['operations'].keys()
        assert before['content']['available'] is True
        first = business_progress(resume)['business']
        second = business_progress(resume)['business']
        assert first['content']['state'] == 'SCHEDULED'
        assert second['operations']['34'] == first['operations']['34']
        assert all(second['operations'][key] == before['operations'][key] for key in ('7', '8', '9'))
    with database.connect() as conn:
        registrations = conn.execute(select(m.schedules.c.definition)).scalars().all()
        assert len(registrations) == 2
        child, = [item for item in registrations if item.get('business_content_parent') == schedule_id]
        assert child['author']['actor_id'] == PREPARATION
        assert child['frequency'] == 'ONCE'
        assert child['request']['limits']['max_tool_calls'] == 1
        assert 'Proveedores existentes en Guadalajara' in child['request']['instructions']
        assert child['request']['objective'] == definition['request']['objective']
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

    import json
    from agent_engine.business_progress import CONTENT_FIELDS

    with app.app_context():
        pending = business_progress(historical_lookup)['business']
        assert pending['operations']['34']['state'] == 'QUEUED'
        assert {task['job_id'] for task in pending['tasks']} == {job_id, child_id}
        assert pending['operations']['23']['waiting_for'] == [34]
    child_result = str(uuid4())
    content = dict.fromkeys(CONTENT_FIELDS)
    content.update(title='Empanadas', offers=[], city='Guadalajara', country='México')
    draft = {**historical_evidence, 'summary': json.dumps(content)}
    decision = {'decision': 'ACCEPT', 'reason': 'BUSINESS_CONTENT_PREPARED', 'task_id': task['id']}
    with database.begin() as conn:
        conn.execute(insert(m.results).values(id=child_result, owner_id=owner, job_id=child_id, version=1,
            schema_version='agents.result.v1', payload=draft, evidence_status='UNVERIFIED', created_at=now))
        conn.execute(update(m.jobs).where(m.jobs.c.id == child_id).values(state='REVIEWING',
            configuration_snapshot={**job['configuration_snapshot'],
                'manager_latest_decision': decision, 'manager_decisions': {task['id']: decision},
                'result_reviews': {child_result: {'decision': 'ACCEPTED', 'result_id': child_result}}}))
        conn.execute(insert(m.attempts).values(id=str(uuid4()), owner_id=owner, task_id=task['id'], number=1,
            worker_id='worker-fixture', lease_token=str(uuid4()), provider_id='openai.codex',
            state='COMPLETED', started_at=now, finished_at=now + timedelta(seconds=12)))
    with app.app_context():
        reviewed = business_progress(historical_lookup)['business']
        assert reviewed['operations']['34']['state'] == 'COMPLETED'
        assert reviewed['operations']['34']['execution_state'] == 'REVIEWING'
        assert reviewed['operations']['34']['assessment']['review_status'] == 'ACCEPTED'
        assert reviewed['operations']['23']['can_continue'] is True
        assert reviewed['operations']['25']['can_continue'] is True
        assert reviewed['operations']['24']['waiting_for'] == [23]
        child_task, = [item for item in reviewed['tasks'] if item['operation_id'] == 34]
        assert child_task['attempts'][0]['duration_seconds'] == 12
        assert child_task['worker_id'] == 'worker-fixture'
        business_progress({**resume, 'operation_id': 23})
        business_progress({**resume, 'operation_id': 23})
        parallel = business_progress({**resume, 'operation_id': 25})['business']
        assert parallel['operations']['23']['state'] == parallel['operations']['25']['state'] == 'SCHEDULED'
        assert parallel['operations']['24']['state'] == 'WAITING_DEPENDENCY'
    with database.connect() as conn:
        assert len(conn.execute(select(m.schedules.c.id)).all()) == 4
        assert conn.execute(select(m.results.c.payload).where(m.results.c.id == result_id)).scalar_one() == historical_evidence


    gallery_schedule, gallery_job, gallery_result = (str(uuid4()) for _ in range(3))
    photos = [f'https://storage.googleapis.com/bucket_202404/business/{owner}/{uuid4()}-{"f"*64}.png'
              for _ in range(3)]
    artifact_task = str(uuid4())
    artifact = {'reference': 'a'*32, 'sha256': 'f'*64, 'size_bytes': 120,
                'task_id': artifact_task, 'illustrative': True}
    photos[2] = json.dumps(artifact)
    findings = [{'url': url, 'sha256': 'f'*64, 'illustrative': True} for url in photos[:2]] + [artifact]
    gallery = {**historical_evidence, 'summary': 'Galería comercial',
               'findings': [{'text': json.dumps(picture), 'source_ids': []} for picture in findings]}
    with database.begin() as conn:
        conn.execute(insert(m.schedules).values(id=gallery_schedule, agent_id=agent_id, owner_id=owner,
            timezone='UTC', enabled=False, revision=2, created_at=now,
            definition={**definition, 'business_content_parent': schedule_id, 'business_operation_id': 35}))
        conn.execute(insert(m.jobs).values(id=gallery_job, owner_id=owner, agent_id=agent_id,
            schedule_id=gallery_schedule, idempotency_key='existing-gallery', request_hash='b'*64,
            correlation_id=str(uuid4()), state='DELIVERED', priority=0, revision=1, agent_revision=1,
            request_snapshot=definition['request'], configuration_snapshot={
                'manager_latest_decision': decision, 'manager_decisions': {task['id']: decision}},
            created_at=now, updated_at=now))
        conn.execute(insert(m.tasks).values(id=artifact_task, owner_id=owner, job_id=gallery_job,
            tool_id='openai.codex.image', position=2, state='COMPLETED', input_snapshot={}))
        conn.execute(insert(m.results).values(id=gallery_result, owner_id=owner, job_id=gallery_job, version=1,
            schema_version='agents.result.v1', payload=gallery, evidence_status='UNVERIFIED', created_at=now))
    context = {'country': 'México', 'city': 'Guadalajara', 'postal_code': '44100', 'language': 'es',
        'scope': 'Gastronomía', 'category': 'Empanadas', 'title': 'Empanadas del Horno GDL',
        'description': 'Empanadas horneadas de tres sabores.', 'codigo_postal_id': 10, 'ambito_id': 11,
        'categoria_id': 12}
    publish = {**resume, 'operation_id': 10, 'publication_context': context}
    with app.app_context(), patch('agent_engine.commercial.configured', return_value=True):
        before = business_progress(historical_lookup)['business']
        assert before['operations']['10']['needs_confirmation']
        assert before['operations']['10']['can_continue']
        from agent_engine.errors import EngineError
        import pytest
        with pytest.raises(EngineError, match='schedule_not_found'):
            business_progress({**publish, 'owner_id': 43})
        first = business_progress(publish)['business']
        second = business_progress(publish)['business']
        recovered = business_progress(historical_lookup)['business']
        assert first['operations']['10'] == second['operations']['10'] == recovered['operations']['10']
        assert recovered['operations']['10']['state'] == 'SCHEDULED'
        assert recovered['operations']['10']['confirmed_context'] == context
        assert recovered['operations']['34']['content'] == content
        assert recovered['operations']['35']['images'] == before['operations']['35']['images']
    with database.connect() as conn:
        rows = conn.execute(select(m.schedules.c.definition).where(
            m.schedules.c.definition['business_operation_id'].as_integer() == 10)).scalars().all()
        assert len(rows) == 1
        assert rows[0]['business_publication'] == {
            'business_id': schedule_id, 'content': {**content, **context}, 'photos': photos}
        assert rows[0]['request']['objective'] == definition['request']['objective']
        assert conn.execute(select(m.results.c.payload).where(m.results.c.id == gallery_result)).scalar_one() == gallery


    with app.app_context(), patch('agent_engine.commercial.configured', return_value=True), \
            patch('agent_engine.planner.Planner._plan_via_codex', return_value=responses), \
            patch('agent_engine.codex_transport.CodexBridgeHTTP.available', return_value=True):
        with database.begin() as conn:
            Dispatcher(conn, now=now + timedelta(minutes=3)).tick()
            publication_job = conn.execute(select(m.jobs).where(
                m.jobs.c.schedule_id == recovered['operations']['10']['schedule_id'])).mappings().one()
            publication_task = conn.execute(select(m.tasks).where(
                m.tasks.c.job_id == publication_job['id'])).mappings().one()
            assert publication_task['tool_id'] == 'dpia.business.publication'
            assert publication_task['input_snapshot']['parameters']['photos'] == photos
            assert conn.execute(select(m.outbox.c.job_id).where(
                m.outbox.c.job_id == publication_job['id'])).scalar_one() == publication_job['id']


def test_content_validation_keeps_missing_facts_and_checks_video_duration():
    import json
    from agent_engine.business_progress import CONTENT_FIELDS, content_from_summary

    content = dict.fromkeys(CONTENT_FIELDS)
    content.update(title='Empanadas', offers=[], video_script='Empanadas horneadas a pedido.')
    assert content_from_summary(json.dumps(content)) == content
    content['video_script'] = ' '.join(['empanada'] * 61)
    assert content_from_summary(json.dumps(content)) is None
