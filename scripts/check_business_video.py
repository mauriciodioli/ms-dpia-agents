"""Offline checks for the business video registration and existing video worker."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert, select, text

from agent_engine import models as m
from agent_engine.business_video import check_funds, schedule_after_publication
from agent_engine.errors import EngineError
from agent_engine.video_worker import VideoHandlers

NOW = datetime(2026, 12, 8)
PRODUCTION = {'duration_seconds': 15, 'language': 'es', 'format': '16:9', 'provider': 'heygen',
              'automatic_production': True, 'commercial_approval': True, 'budget_credits': 10}


@pytest.mark.parametrize('available,budget,error', [(2, 2, None), (1, 2, 'INSUFFICIENT_POINTS'),
                                                     (2, 1, 'AGENT_BUDGET_EXHAUSTED')])
def test_preflight_distinguishes_funding_limits(available, budget, error):
    status = {'user_available': available, 'budget_remaining': budget}
    if not error:
        check_funds(status, 2)
        return
    with pytest.raises(EngineError) as failure:
        check_funds(status, 2)
    assert failure.value.code == error


@pytest.mark.parametrize('failure', [None, 'INSUFFICIENT_POINTS', 'AGENT_BUDGET_EXHAUSTED'])
def test_scheduler_reuses_video_plan_and_registers_only_once(failure):
    database = create_engine('sqlite://')
    m.metadata.create_all(database)
    agent, root, publication = (str(uuid4()) for _ in range(3))
    limits = {'max_tool_calls': 4, 'max_output_tokens': 2000, 'max_duration_seconds': 300, 'max_corrections': 0}
    order = {'owner_id': 42, 'agent_id': agent, 'publication_id': 17}
    operations = {'10': {'publication': {'publication_id': 17, 'video_order': order}},
                  '34': {'content': {'video_script': 'Probá nuestras empanadas.', 'language': 'es'}}, '36': {}}
    with database.begin() as conn:
        conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOLEAN, roll VARCHAR(30))'))
        conn.execute(text("INSERT INTO usuarios VALUES (42, 1, 'regular')"))
        conn.execute(text('CREATE TABLE agentes (id INTEGER PRIMARY KEY, usuario_id INTEGER, configuracion JSON)'))
        conn.execute(text("INSERT INTO agentes VALUES (5, 42, '{}')"))
        conn.execute(text('CREATE TABLE agente_tareas (id INTEGER PRIMARY KEY, agente_id INTEGER, tipo TEXT, nombre TEXT, habilitada BOOLEAN, parametros JSON, creado_en DATETIME, actualizado_en DATETIME)'))
        conn.execute(insert(m.agents).values(id=agent, owner_id=42, legacy_agent_id=5, name='Comercial',
            description='', instructions='Investigar.', timezone='UTC', configuration_state='ENABLED',
            revision=1, limits=limits, search_parameters={}, created_at=NOW, updated_at=NOW))
        for schedule, definition in (
            (root, {'author': {'actor_id': 'business-creation'}, 'request': {'skill_id': 'business-creation'}}),
            (publication, {'business_content_parent': root, 'business_operation_id': 10,
                           'business_publication': {'content': {'language': 'es'}}}),
        ):
            conn.execute(insert(m.schedules).values(id=schedule, agent_id=agent, owner_id=42, timezone='UTC',
                definition=definition, enabled=False, revision=1, created_at=NOW))
        dispatcher = SimpleNamespace(conn=conn, now=NOW)
        job = {'schedule_id': publication, 'agent_id': agent, 'owner_id': 42}
        with patch('agent_engine.business_progress._project', return_value={'operations': operations}), \
                patch('agent_engine.pause_control.require_unpaused'), \
                patch('agent_engine.immediate_tasks.default_registry'), \
                patch('agent_engine.immediate_tasks.allowed_tools'), \
                patch('agent_engine.business_video.production_policy', return_value=PRODUCTION,
                      side_effect=EngineError(failure, 409) if failure else None):
            schedule_after_publication(dispatcher, job)
            schedule_after_publication(dispatcher, job)
        rows = list(conn.execute(select(m.schedules.c.definition)).scalars())
        if failure:
            assert len(rows) == 2 and any(row.get('business_video_error') == failure for row in rows)
            assert conn.execute(text('SELECT COUNT(*) FROM agente_tareas')).scalar_one() == 0
        else:
            assert len(rows) == 3
            video = next(row for row in rows if row.get('business_operation_id') == 36)
            assert [step['tool'] for step in video['request']['pipeline']] == ['dpia.video.script', 'dpia.video.produce']
            task_json = conn.execute(text('SELECT parametros FROM agente_tareas')).scalar_one()
            assert 'custom_script' in task_json and '"duration_seconds": 15' in task_json


@pytest.mark.parametrize('state', ['completed', 'failed', 'storage_failed'])
def test_confirmed_provider_reference_never_resubmits(state):
    database = create_engine('sqlite://')
    m.metadata.create_all(database)
    owner, job_id, task_id = 42, str(uuid4()), str(uuid4())
    job = {'id': job_id, 'owner_id': owner}
    checkpoint = {'provider_id': 'fixture', 'estimate': {'account_id': 'fixture'},
                  'reservation': {'operation': str(uuid4()), 'reserved_credits': 2}}
    task = {'id': task_id, 'output': checkpoint, 'provider_job_id': 'remote-1'}
    worker = VideoHandlers(database, {}, providers=Mock(), rest=Mock())
    worker.rest.secrets.decrypt.return_value = '"fixture-secret"'
    worker.context = Mock(return_value=(job, task, {'business_video': True, 'video': {'production': PRODUCTION}}))
    worker.provider = Mock(return_value={'id': 'fixture'})
    provider_result = {'id': 'remote-1', 'status': 'completed' if state == 'storage_failed' else state, 'duration': 15,
                       'video_url': 'https://provider.test/video.mp4'}
    worker.request = Mock(side_effect=lambda *args: {'username': 'fixture'} if args[2].endswith('/me') else provider_result)
    context = Mock()
    context.box.now.return_value = NOW
    context.previous_outputs = [{'video_script': {'title': 'Empanadas', 'description': 'Promocional'}}]
    with patch('agent_engine.video_operations.require'), \
            patch('agent_engine.video_costs.transition') as transition, \
            patch('agent_engine.business_video.store_cover') as upload:
        upload.return_value = 'https://storage.googleapis.com/bucket_202404/business/42/video.mp4'
        if state == 'storage_failed':
            upload.side_effect = EngineError('business_video_media_unavailable', 503)
        if state == 'failed':
            with pytest.raises(EngineError) as error:
                worker.produce(context, {})
            assert error.value.code == 'VIDEO_PROVIDER_GENERATION_FAILED'
            transition.assert_not_called()
            upload.assert_not_called()
        elif state == 'storage_failed':
            with pytest.raises(EngineError, match='business_video_media_unavailable'):
                worker.produce(context, {})
            transition.assert_not_called()
        else:
            for _ in range(2):
                result = worker.produce(context, {})
                assert result['video']['url'] == upload.return_value
                assert result['video']['remote_id'] == 'remote-1'
            upload.assert_called_with({}, owner, task_id, provider_result['video_url'], context.heartbeat)
            assert transition.call_args.args[3] == 'pending'
        worker.rest.http.post_video.assert_not_called()
    with database.connect() as conn:
        assert len(conn.execute(select(m.usage)).all()) == 1


def test_cover_checks_signed_object_and_blocks_private_hosts():
    from hashlib import sha256
    from agent_engine.business_video import MEDIA_ROOT, store_cover

    config = {'MAX_CONTENT_LENGTH': 10 * 1024 * 1024}
    data = b'\x00\x00\x00\x10ftypmp42\x00\x00\x00\x00'
    digest = sha256(data).hexdigest()
    task = str(uuid4())
    url = 'https://provider.test/video.mp4?signature=fixture'
    expected = f'{MEDIA_ROOT}42/{task}-{digest}.mp4'
    with patch('agent_engine.mcp_transport.PinnedHTTPS') as factory, \
            patch('agent_engine.mcp_transport.public_addresses', return_value=['203.1.1.1']) as resolve, \
            patch('agent_engine.image_worker.signed_media_request') as upload:
        with pytest.raises(EngineError, match='business_video_media_unavailable'):
            store_cover(config, 42, task, 'https://127.0.0.1/video.mp4')
        factory.assert_not_called()
        connection = factory.return_value
        response = connection.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.side_effect = [data, b'', data, b'']
        upload.return_value = {'url': expected, 'sha256': digest}
        assert store_cover(config, 42, task, url) == expected
        resolve.assert_called_once_with('provider.test')
        factory.assert_called_once_with('provider.test', '203.1.1.1', 10)
        connection.request.assert_called_once_with('GET', '/video.mp4?signature=fixture')
        upload.assert_called_once_with(config, 42, task, digest, data, 'application/vnd.dpia.business-video',
                                       limit=config['MAX_CONTENT_LENGTH'])
        upload.return_value['url'] = url
        with pytest.raises(EngineError, match='business_video_media_unavailable'):
            store_cover(config, 42, task, url)


def test_failed_recovery_upload_does_not_finalize():
    from agent_engine.video_reconcile import recover_video

    job_id, task_id = str(uuid4()), str(uuid4())
    database = create_engine('sqlite://')
    m.metadata.create_all(database)
    report = {'eligible': True, 'mode': 'dry-run'}
    data = {'business_video': True, 'job': {'owner_id': 42},
            'task': {'id': task_id, 'provider_job_id': 'remote-1'},
            'checkpoint': {'reservation': {}}, 'provider_result': {},
            'url': 'https://provider.test/video.mp4'}
    with patch('agent_engine.video_reconcile.inspect_video', return_value=(report, data)), \
            patch('agent_engine.video_reconcile.store_cover', side_effect=EngineError('business_video_media_unavailable', 503)) as upload, \
            patch('agent_engine.state_store.reopen_timed_out_video') as reopen:
        assert recover_video(database, {}, job_id) == report
        upload.assert_not_called()
        with pytest.raises(EngineError, match='business_video_media_unavailable'):
            recover_video(database, {}, job_id, apply=True)
        upload.assert_called_once_with({}, 42, task_id, data['url'])
        reopen.assert_not_called()


@pytest.mark.parametrize('state,ready,continue_allowed,retry_allowed', [
    (None, False, False, False), (None, True, True, False),
    ('SCHEDULED', True, False, False), ('QUEUED', True, False, False),
    ('RUNNING', True, False, False), ('DELIVERED', True, False, False),
    ('COMPLETED', True, False, False), ('FAILED', True, False, True),
])
def test_video_actions_follow_progress(state, ready, continue_allowed, retry_allowed):
    from agent_engine.business_progress import _project_video

    operations = {'34': {'text': 'Guion', 'assessment': {'manager_decision': 'ACCEPT'}},
                  '10': {'text': 'Micrositio'} if ready else {}}
    if state:
        operations['36'] = {'schedule_id': 'video', 'state': state}
    _project_video(operations, {'business_video_error': 'INSUFFICIENT_POINTS'})
    entry = operations['36']
    assert (entry['can_continue'], entry['can_retry']) == (continue_allowed, retry_allowed)
    if continue_allowed:
        assert entry['error'] == 'INSUFFICIENT_POINTS'
    if not ready:
        assert entry['waiting_for'] == [10]


@pytest.mark.parametrize('submission,error,recovery,requeue', [
    ('NOT_SUBMITTED', 'INSUFFICIENT_POINTS', None, True),
    ('SUBMITTED', 'business_video_media_unavailable', 'job', False),
    ('SUBMITTED', 'JOB_DEADLINE_EXCEEDED', 'job', False),
    ('SUBMITTED', 'VIDEO_PROVIDER_GENERATION_FAILED', None, True),
    ('SUBMISSION_UNCERTAIN', 'VIDEO_SUBMISSION_UNCERTAIN', None, False),
])
def test_video_retry_uses_the_existing_submission_state(submission, error, recovery, requeue):
    from agent_engine.business_progress import _continue_operation

    plan = {'operations': {'36': {'can_continue': False, 'can_retry': True,
            'provider_submission_state': submission, 'error': error, 'job_id': 'job'}}}
    with patch('agent_engine.business_progress.schedule_video') as schedule:
        if submission == 'SUBMISSION_UNCERTAIN':
            with pytest.raises(EngineError, match=error):
                _continue_operation(None, {}, plan, 36)
        else:
            assert _continue_operation(None, {}, plan, 36) == recovery
        assert schedule.called is requeue
