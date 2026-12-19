"""Session-only workspace surface for stage 1; public/PWA APIs are unchanged."""
from flask import request
from .api import admin, endpoint, arguments, identifier, json_body, engine_write
from .errors import EngineError
from .result_assessment import inspect, review


@admin.route('/workspace/executions/<job_id>/assessment', methods=['GET','POST'])
@endpoint('jobs:read',write=True)
def execution_assessment(conn,principal,repo,job_id):
    arguments()
    if principal.kind!='SESSION':raise EngineError('reviewer_session_required',403)
    principal.require('results:read')
    job=repo.job(identifier(job_id))
    if request.method=='POST':
        engine_write(principal)
        body=json_body()
        if set(body)!={'result_id','decision','reason'}:raise EngineError('invalid_contract')
        return {'assessment':review(conn,principal,job['id'],identifier(body['result_id']),body['decision'],body['reason'])}
    data=inspect(conn,job)
    from .video_result_url import refresh
    data=refresh(conn,job,data)
    from sqlalchemy import select
    from . import models as m
    from .business_progress import _project, _schedules, operation_for_schedule
    if job['schedule_id']:
        registration = conn.execute(select(m.schedules).where(
            m.schedules.c.owner_id == job['owner_id'], m.schedules.c.agent_id == job['agent_id'],
            m.schedules.c.id == job['schedule_id'])).mappings().first()
        if registration:
            operation = operation_for_schedule(registration)
            definition = registration['definition']
            parent = (definition.get('business_content_parent')
                or (definition.get('business_monitor') or {}).get('parent') or registration['id'])
            if operation is not None:
                root = conn.execute(_schedules(job['owner_id']).where(
                    m.schedules.c.id == parent, m.schedules.c.agent_id == job['agent_id'])).mappings().first()
                if root:
                    plan = _project(conn, root)
                    data['business'] = {
                        'operation_id': operation, 'schedule_id': parent,
                        'objective': root['definition']['request']['objective'],
                        'operations': {key: {field: value.get(field) for field in ('state','job_id','waiting_for')}
                                       for key, value in plan['operations'].items()},
                    }
                    data['tasks'] = [task for task in plan['tasks'] if task['job_id'] == job['id']]
                    # Same view as the B2B history: every run of this
                    # operation's registration, failed ones included, with
                    # its persisted diagnostic and task trail (no outputs).
                    runs = [run for run in plan['executions'] if run['schedule_id'] == job['schedule_id']]
                    current = next((run for run in runs if run['id'] == job['id']), None)
                    data['business']['failure_details'] = current['failure_details'] if current else None
                    rejected = (data['business']['failure_details'] or {}).get('task_id')
                    # The rejected provider draft is untrusted content: the
                    # diagnostic names its fields and rules, never its values.
                    data['tasks'] = [{**task, 'output': None} if task['id'] == rejected else task
                                     for task in data['tasks']]
                    data['business']['executions'] = [{
                        'id': run['id'], 'current': run['id'] == job['id'], 'operation_id': operation,
                        'state': run['state'], 'error': run['error'], 'created_at': run['created_at'],
                        'started_at': run['started_at'], 'finished_at': run['finished_at'],
                        'duration_seconds': run['duration_seconds'], 'failure_details': run['failure_details'],
                        'tasks': [{key: task[key] for key in ('id', 'tool', 'state', 'error', 'attempts')}
                                  for task in run['tasks']],
                    } for run in runs]
    data['agent_id']=job['agent_id'];data['task_id']=job['legacy_task_id']
    return {'assessment':data}


@admin.post('/workspace/executions/<job_id>/remove-no-match-task')
@endpoint('agents:write',write=True)
def remove_no_match_task(conn,principal,repo,job_id):
    from sqlalchemy import select,update
    from . import models as m
    from .auth import now_utc
    from .contracts import iso
    from .configured_tasks import ConfiguredTaskManager
    from .management import audit_agent
    arguments();engine_write(principal)
    if principal.kind!='SESSION':raise EngineError('reviewer_session_required',403)
    job=repo.job(identifier(job_id))
    body=json_body()
    if set(body)!={'confirm'} or body['confirm'] is not True:raise EngineError('confirmation_required')
    from .result_assessment import remove_no_match
    return remove_no_match(conn,principal,job)


@admin.route('/workspace/executions/<job_id>/trace', methods=['GET'])
@endpoint('jobs:read')
def execution_trace(conn,principal,repo,job_id):
    """Read-only operation 13 traceability built from what Agents persisted."""
    arguments()
    if principal.kind!='SESSION':raise EngineError('reviewer_session_required',403)
    principal.require('results:read')
    from .op13_trace import build
    return {'trace':build(conn,repo.job(identifier(job_id)))}
