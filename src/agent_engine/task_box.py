"""MySQL task ownership, fencing and recovery using the installed 20 tables.

No DDL, provider calls or Redis connections. Construction performs no I/O.
"""
from dataclasses import dataclass
from datetime import timedelta
import json
import logging
import re
from uuid import uuid4
from sqlalchemy import select, insert, update, func, and_
from model.usuario import Usuario
from utils.db_session import get_db_session
from . import models as m
from .auth import now_utc
from .dispatcher import Dispatcher
from .errors import EngineError, LOCAL_NON_RETRYABLE
from .state_store import transition_job
from .tools import default_registry


def attempts_used(conn, job, task=None):
    """Count work attempts, keeping lease/attempt numbers monotonic across deferrals."""
    scope = [m.tasks.c.owner_id == job['owner_id'], m.tasks.c.job_id == job['id']]
    if task is not None:
        scope.append(m.tasks.c.id == task['id'])
    attempted = conn.execute(select(func.sum(m.tasks.c.attempt_count)).where(*scope)).scalar() or 0
    deferred = conn.execute(select(func.count()).select_from(m.attempts.join(m.tasks, and_(
        m.tasks.c.owner_id == m.attempts.c.owner_id, m.tasks.c.id == m.attempts.c.task_id)))
        .where(*scope, m.attempts.c.state == 'DEFERRED')).scalar() or 0
    return max(0, attempted - deferred)


@dataclass(frozen=True)
class QueuePolicy:
    lease_seconds: int = 30
    max_attempts: int = 3
    republish_seconds: int = 60

    def __post_init__(self):
        if not 5 <= self.lease_seconds <= 60 or not 1 <= self.max_attempts <= 10 or self.republish_seconds < 60:
            raise ValueError('invalid_queue_policy')


@dataclass(frozen=True)
class Lease:
    owner_id: int
    job_id: str
    task_id: str
    worker_id: str
    token: str
    version: int
    attempt_id: str
    tool_id: str
    parameters: dict
    previous_outputs: tuple


class TaskBox:
    def __init__(self, engine, *, registry=None, policy=None, clock=now_utc):
        self.engine = engine
        self.registry = registry or default_registry(engine=engine)
        self.policy = policy or QueuePolicy()
        self.clock = clock

    def now(self):
        # Installed columns are DATETIME(0); avoid fractional lease comparisons.
        return self.clock().replace(microsecond=0)

    def register_worker(self, worker_id, capabilities):
        if not worker_id or len(worker_id) > 120 or not capabilities or not set(capabilities).issubset(
                ({tool.capability for tool in self.registry.tools.values()} | {'mcp'})):
            raise EngineError('invalid_worker')
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            if conn.execute(select(m.workers.c.id).where(m.workers.c.id == worker_id).with_for_update()).first():
                raise EngineError('worker_id_already_used', 409)
            conn.execute(insert(m.workers).values(id=worker_id, capabilities=sorted(set(capabilities)),
                reported_state='AVAILABLE', heartbeat_at=self.now(), current_task_id=None))

    def idle(self, worker_id, task_id=None):
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            predicate = m.workers.c.current_task_id.is_(None) if task_id is None else m.workers.c.current_task_id == task_id
            conn.execute(update(m.workers).where(m.workers.c.id == worker_id, predicate)
                .values(reported_state='AVAILABLE', heartbeat_at=self.now(), current_task_id=None))

    def _authorize_catalog_task(self, conn, job, task, *, image):
        from .business_progress import PREPARATION, _schedules
        from .catalog import OPERATION, plan_catalog_images

        snapshot = job['configuration_snapshot']
        if (task['owner_id'] != job['owner_id'] or task['job_id'] != job['id']
                or snapshot.get('business_author') != PREPARATION or snapshot.get('business_operation_id') != OPERATION
                or task['tool_id'] not in snapshot.get('capabilities', [])):
            raise EngineError('tool_not_authorized', 403)
        definition = conn.execute(select(m.schedules.c.definition).where(
            m.schedules.c.id == job['schedule_id'], m.schedules.c.owner_id == job['owner_id'],
            m.schedules.c.agent_id == job['agent_id'])).scalar_one_or_none() or {}
        root = definition.get('business_content_parent')
        stage = 'business_catalog_images' if image else 'business_catalog_persist'
        other_stage = 'business_catalog_persist' if image else 'business_catalog_images'
        metadata = definition.get(stage)
        if (not root or not isinstance(metadata, dict) or metadata.get('business_id') != root
                or other_stage in definition or definition.get('business_operation_id') != OPERATION
                or definition.get('author') != {'kind': 'PWA_SERVICE', 'actor_id': PREPARATION}
                or definition.get('request', {}).get('skill_id') != 'business-creation'):
            raise EngineError('tool_not_authorized', 403)
        if conn.execute(_schedules(job['owner_id']).where(
                m.schedules.c.id == root, m.schedules.c.agent_id == job['agent_id'])).first() is None:
            raise EngineError('tool_not_authorized', 403)
        parameters = task['input_snapshot'].get('parameters')
        try:
            if image:
                position = task['position']
                if type(position) is not int or position < 0:
                    raise ValueError
                step = plan_catalog_images({}, metadata['direction'], metadata['elementos'])['pipeline'][position]
                expected = step['parameters']
                if not isinstance(expected['catalog_sku'], str) or not expected['catalog_sku'].strip():
                    raise ValueError
            else:
                if task['position'] != 0:
                    raise ValueError
                expected = metadata
        except (EngineError, IndexError, KeyError, TypeError, ValueError):
            raise EngineError('tool_not_authorized', 403) from None
        if parameters != expected:
            raise EngineError('tool_not_authorized', 403)

    def authorized(self, conn, job, task, *, require_provider=True, check_integration=True):
        user = conn.execute(select(Usuario.id).where(Usuario.id == job['owner_id'],
            Usuario.activo.is_(True)).with_for_update()).first()
        if user is None:
            raise EngineError('owner_inactive', 403)
        principal = Dispatcher(conn, now=self.now())._scheduled_author({
            'owner_id': job['owner_id'], 'definition': {'author': {
                'kind': 'API_CLIENT' if job['client_id'] else 'SESSION',
                'actor_id': job['client_id'] or str(job['owner_id'])}}})
        from .management import locked_agent
        agent = locked_agent(conn, principal, job['agent_id'])
        from .pause_control import require_unpaused
        require_unpaused(conn,agent)
        if agent['configuration_state'] != 'ENABLED':
            raise EngineError('agent_paused', 409)
        from .publication_worker import OPERATION as PUBLICATION, TOOL as PUBLISH
        if task['tool_id'] == PUBLISH:
            snapshot = job['configuration_snapshot']
            if snapshot.get('business_operation_id') != PUBLICATION or PUBLISH not in snapshot.get('capabilities', []):
                raise EngineError('tool_not_authorized', 403)
            return self.registry.tools[PUBLISH]
        from .catalog import OPERATION as CATALOG_OPERATION, TOOL as CATALOG
        from .image_worker import OPERATION as IMAGES, TOOL as IMAGE, configured as images_configured
        if task['tool_id'] == CATALOG:
            self._authorize_catalog_task(conn, job, task, image=False)
            from .commercial import configured as commercial_configured
            if not commercial_configured():
                raise EngineError('commercial_integration_unavailable', 503)
            return self.registry.tools[CATALOG]
        if task['tool_id'] == IMAGE:
            snapshot = job['configuration_snapshot']
            operation = snapshot.get('business_operation_id')
            if (not images_configured() or operation not in (IMAGES, CATALOG_OPERATION)
                    or snapshot.get('reasoning_provider') != 'openai.codex'
                    or IMAGE not in snapshot.get('capabilities', [])):
                raise EngineError('tool_not_authorized', 403)
            if operation == CATALOG_OPERATION:
                self._authorize_catalog_task(conn, job, task, image=True)
            elif any(key in task['input_snapshot'].get('parameters', {}) for key in ('catalog_sku', 'subject')):
                raise EngineError('tool_not_authorized', 403)
            from .provider_access import revoked
            from .integrations import require_enabled
            if revoked(conn, agent, 'codex'):
                raise EngineError('provider_access_revoked', 403)
            if check_integration:
                require_enabled(conn, 'openai.codex')
            return self.registry.tools[IMAGE]
        from .direct_operations import by_tool, same_request
        direct = by_tool(task['tool_id'])
        if direct:
            schedule = conn.execute(select(m.schedules.c.definition).where(
                m.schedules.c.owner_id == job['owner_id'], m.schedules.c.agent_id == job['agent_id'],
                m.schedules.c.id == job['schedule_id'])).scalar()
            if (not direct.enabled() or not schedule or schedule.get('operation') != direct.OPERATION
                    or direct.authorize_subject(conn, schedule['subject'], self.now()) != job['owner_id']
                    or job['configuration_snapshot'].get('reasoning_provider') != 'openai.codex'
                    or job['configuration_snapshot'].get('capabilities') != [direct.TOOL]
                    or not same_request(direct, task['input_snapshot'].get('parameters'), schedule['parameters'])):
                raise EngineError('tool_not_authorized', 403)
            from .provider_access import revoked
            from .integrations import require_enabled
            if revoked(conn, agent, 'codex'):
                raise EngineError('provider_access_revoked', 403)
            if check_integration:
                require_enabled(conn, 'openai.codex')
            return self.registry.tools[direct.TOOL]
        from .video_plan import TOOLS,SCRIPT,authorize
        if task['tool_id'] in TOOLS:
            if task['tool_id'] not in job['configuration_snapshot'].get('capabilities',[]):raise EngineError('tool_authorization_revoked',403)
            parameters=task['input_snapshot'].get('parameters',{})
            if job.get('legacy_task_id')!=parameters.get('task_id'):raise EngineError('VIDEO_TASK_NOT_AUTHORIZED',403)
            row=authorize(conn,agent,parameters['task_id'],parameters.get('revision'))
            # Video tasks use an administrator-managed provider. The user needs
            # execution scope, not permission to administer REST credentials.
            principal.require('rest:write')
            if not row['habilitada']:raise EngineError('VIDEO_TASK_NOT_AUTHORIZED',403)
            if task['tool_id']==SCRIPT and not ((row['parametros'] or {}).get('video') or {}).get('script',{}).get('custom_script','').strip():
                self.authorized(conn,job,{**task,'tool_id':'openai.analysis'},require_provider=True,check_integration=check_integration)
            return (self.registry.using(conn) if hasattr(self.registry,'using') else self.registry).tools[task['tool_id']]
        from .commercial import TOOL, DEPENDENCIES, configured
        if task['tool_id'] == TOOL:
            if not configured() or TOOL not in job['configuration_snapshot'].get('capabilities', []):
                raise EngineError('tool_authorization_revoked', 403)
            for dependency in sorted(DEPENDENCIES):
                self.authorized(conn, job, {**task, 'tool_id':dependency},
                    require_provider=require_provider, check_integration=check_integration)
            return self.registry.tools[TOOL]
        capability = conn.execute(select(m.agent_capabilities.c.tool_id).where(
            m.agent_capabilities.c.owner_id == job['owner_id'], m.agent_capabilities.c.agent_id == job['agent_id'],
            m.agent_capabilities.c.tool_id == task['tool_id']).with_for_update()).first()
        centrally_enabled_mcp = False
        if task['tool_id'].startswith('mcp.'):
            from .mcp_catalog import uuid_for_tool
            from .mcp_repository import MCPRepository
            server, mcp_tool = MCPRepository(conn).authorized(job['owner_id'], job['agent_id'], uuid_for_tool(task['tool_id']))
            centrally_enabled_mcp = True
        if (capability is None and not centrally_enabled_mcp) or task['tool_id'] not in job['configuration_snapshot'].get('capabilities', []):
            raise EngineError('tool_authorization_revoked', 403)
        registry=self.registry.using(conn) if hasattr(self.registry,'using') else self.registry
        spec = registry.tools.get(task['tool_id'])
        if spec is None:
            raise EngineError('unknown_tool', 403)
        business_codex = (task['tool_id'] == 'openai.analysis'
                          and job['configuration_snapshot'].get('business_author')
                          and job['configuration_snapshot'].get('reasoning_provider') == 'openai.codex')
        if business_codex:
            from dataclasses import replace
            spec = replace(spec, provider='openai.codex')
        if task['tool_id'].startswith('mcp.'):
            principal.require('mcp:execute')
            from .mcp_catalog import require_tool
            expected=job['configuration_snapshot'].get('mcp_tools',{}).get(task['tool_id'])
            if expected is None:raise EngineError('mcp_catalog_changed',409)
            require_tool(conn,job['owner_id'],job['agent_id'],task['tool_id'],expected)
            return spec
        from .integrations import BY_PROVIDER, job_reasoning_provider, require_enabled
        shared_analysis = task['tool_id'] == 'openai.analysis'
        provider = job_reasoning_provider(job) if shared_analysis else spec.provider
        if provider in BY_PROVIDER:
            from .provider_access import revoked
            if revoked(conn, agent, BY_PROVIDER[provider]):
                raise EngineError('provider_access_revoked', 403)
        if check_integration:
            require_enabled(conn, provider)
        if require_provider:
            providers = ('openai.responses', 'openai.codex') if shared_analysis else (provider,)
            credential_filter = (m.connections.c.credential_ref.in_(
                ['integration:' + BY_PROVIDER[item] for item in providers])
                if provider in BY_PROVIDER else True)
            permitted = conn.execute(select(m.connections.c.id).join(m.tool_grants, and_(
                m.connections.c.owner_id == m.tool_grants.c.owner_id,
                m.connections.c.id == m.tool_grants.c.connection_id)).where(
                    m.tool_grants.c.owner_id == job['owner_id'], m.tool_grants.c.agent_id == job['agent_id'],
                    m.tool_grants.c.tool_id == task['tool_id'], m.connections.c.enabled.is_(True),
                    m.connections.c.provider_id.in_(providers), credential_filter).with_for_update()).first()
            if permitted is None:
                raise EngineError('provider_not_authorized', 403)
        return spec

    def _job(self, conn, owner, job_id):
        return conn.execute(select(m.jobs).where(m.jobs.c.owner_id == owner,
            m.jobs.c.id == job_id).with_for_update()).mappings().first()

    def _task(self, conn, owner, task_id):
        return conn.execute(select(m.tasks).where(m.tasks.c.owner_id == owner,
            m.tasks.c.id == task_id).with_for_update()).mappings().first()

    def _event(self, conn, job, event_type, *, reason_code=None, **changes):
        revision = job['revision']+1
        count = conn.execute(update(m.jobs).where(m.jobs.c.owner_id == job['owner_id'],
            m.jobs.c.id == job['id'], m.jobs.c.revision == job['revision']).values(
                revision=revision, updated_at=self.now(), **changes)).rowcount
        if count != 1:
            raise EngineError('revision_conflict', 409)
        conn.execute(insert(m.events).values(id=str(uuid4()), owner_id=job['owner_id'], job_id=job['id'],
            sequence=revision, type=event_type, actor_type='SYSTEM', actor_id='task-box', reason_code=reason_code,
            correlation_id=job['correlation_id'], created_at=self.now()))

    def _fail(self, conn, job, code):
        if job['state'] in ('QUEUED', 'RUNNING'):
            revision = transition_job(conn, owner_id=job['owner_id'], job_id=job['id'],
                expected_revision=job['revision'], target='FAILED', actor_id='task-box',
                reason_code=code, now=self.now())
            conn.execute(update(m.jobs).where(m.jobs.c.owner_id == job['owner_id'],
                m.jobs.c.id == job['id'], m.jobs.c.revision == revision).values(error_code=code))
        ids = select(m.tasks.c.id).where(m.tasks.c.owner_id == job['owner_id'], m.tasks.c.job_id == job['id'])
        conn.execute(update(m.workers).where(m.workers.c.current_task_id.in_(ids))
            .values(current_task_id=None, reported_state='AVAILABLE', heartbeat_at=self.now()))
        conn.execute(update(m.attempts).where(m.attempts.c.owner_id == job['owner_id'],
            m.attempts.c.task_id.in_(ids), m.attempts.c.state == 'RUNNING')
            .values(state='FAILED', error_code=code, finished_at=self.now()))
        conn.execute(update(m.tasks).where(m.tasks.c.owner_id == job['owner_id'], m.tasks.c.job_id == job['id'],
            m.tasks.c.state.not_in(['COMPLETED', 'FAILED', 'CANCELLED'])).values(
                state='FAILED', lease_token=None, lease_until=None, lease_version=m.tasks.c.lease_version+1))

    def _rearm(self, conn, job, task, available):
        key = f"job:{job['id']}:step:{task['position']}"
        row = conn.execute(select(m.outbox.c.id).where(m.outbox.c.owner_id == job['owner_id'],
            m.outbox.c.event_key == key).with_for_update()).first()
        values = dict(available_at=available, published_at=None, stream_message_id=None)
        if row:
            conn.execute(update(m.outbox).where(m.outbox.c.id == row.id,
                m.outbox.c.owner_id == job['owner_id']).values(**values))
        else:
            conn.execute(insert(m.outbox).values(id=str(uuid4()), owner_id=job['owner_id'], job_id=job['id'],
                task_id=task['id'], event_key=key, capability=(self.registry.using(conn) if hasattr(self.registry,'using') else self.registry).tools[task['tool_id']].capability, **values))

    def claim(self, worker_id, capability, message, *, require_provider=True):
        """Return (LEASE|DEFER|ACK, lease). Redis supplies references, never input."""
        def outcome(decision, reason, task=None, job=None):
            from .integrations import job_reasoning_provider
            logging.getLogger(__name__).info(
                'Task claim status=%s reason=%s job=%s task=%s tool=%s engine=%s',
                'SKIPPED' if decision == 'ACK' else decision, reason, message.job_id, message.task_id,
                task['tool_id'] if task else None,
                job_reasoning_provider(job) if job else None)
            return decision, None

        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            job = self._job(conn, message.owner_id, message.job_id)
            if job is None or job['state'] not in ('QUEUED', 'RUNNING'):
                return outcome('ACK', 'job_not_runnable', job=job)
            task = self._task(conn, job['owner_id'], message.task_id)
            source = conn.execute(select(m.outbox).where(m.outbox.c.owner_id == job['owner_id'],
                m.outbox.c.id == message.outbox_id, m.outbox.c.job_id == job['id'],
                m.outbox.c.task_id == message.task_id).with_for_update()).mappings().first()
            if task is None or task['job_id'] != job['id'] or source is None or source['capability'] != capability:
                return outcome('ACK', 'invalid_outbox_reference', task, job)
            if task['state'] in ('COMPLETED', 'FAILED', 'CANCELLED'):
                return outcome('ACK', 'task_already_terminal', task, job)
            if job['deadline_at'] and job['deadline_at'] <= self.now():
                self._fail(conn, job, 'JOB_DEADLINE_EXCEEDED')
                return outcome('ACK', 'JOB_DEADLINE_EXCEEDED', task, job)
            if task['state'] != 'PENDING':
                return outcome('DEFER', 'task_' + task['state'].lower(), task, job)
            if task['next_attempt_at'] and task['next_attempt_at'] > self.now():
                return outcome('DEFER', 'retry_not_due', task, job)
            if (task['provider_submission_state'] != 'NOT_SUBMITTED' and not
                    (task['tool_id'] == 'dpia.video.produce' and task['provider_job_id'])):
                return outcome('DEFER', 'provider_submission_already_recorded', task, job)
            try:
                spec = self.authorized(conn, job, task, require_provider=require_provider)
            except EngineError as error:
                if error.code in ('agent_paused', 'integration_disabled'):
                    return outcome('DEFER', error.code, task, job)
                self._fail(conn, job, error.code)
                return outcome('ACK', error.code, task, job)
            if spec.capability != capability:
                return outcome('ACK', 'capability_mismatch', task, job)
            previous = conn.execute(select(m.tasks).where(m.tasks.c.owner_id == job['owner_id'],
                m.tasks.c.job_id == job['id'], m.tasks.c.position < task['position'])
                .order_by(m.tasks.c.position).with_for_update()).mappings().all()
            skipped=job['configuration_snapshot'].get('dependency_bindings',{})
            if any(row['state'] != 'COMPLETED' and not (row['state']=='CANCELLED' and skipped.get(row['id'],{}).get('skipped')) for row in previous):
                return outcome('DEFER', 'dependencies_not_ready', task, job)
            worker = conn.execute(select(m.workers).where(m.workers.c.id == worker_id).with_for_update()).mappings().first()
            if worker is None or capability not in worker['capabilities'] or worker['current_task_id'] is not None:
                return outcome('DEFER', 'worker_not_available', task, job)
            used = attempts_used(conn, job)
            budget = job['request_snapshot'].get('limits', {}).get('max_tool_calls', 0)
            if task['tool_id'] == 'dpia.test.echo':
                budget *= (1 + min(job['correction_count'],
                    job['request_snapshot'].get('limits', {}).get('max_corrections', 0)))
            if attempts_used(conn, job, task) >= self.policy.max_attempts or used >= budget:
                self._fail(conn, job, 'TASK_ATTEMPT_BUDGET_EXCEEDED')
                return outcome('ACK', 'TASK_ATTEMPT_BUDGET_EXCEEDED', task, job)
            token, attempt_id = str(uuid4()), str(uuid4())
            version, number = task['lease_version']+1, task['attempt_count']+1
            conn.execute(update(m.tasks).where(m.tasks.c.owner_id == job['owner_id'], m.tasks.c.id == task['id'])
                .values(state='RUNNING', lease_token=token, lease_version=version, attempt_count=number,
                        lease_until=self.now()+timedelta(seconds=self.policy.lease_seconds), next_attempt_at=None))
            from .integrations import job_reasoning_provider
            provider = (job_reasoning_provider(job) if task['tool_id'] == 'openai.analysis'
                        else spec.provider)
            conn.execute(insert(m.attempts).values(id=attempt_id, owner_id=job['owner_id'], task_id=task['id'],
                number=number, worker_id=worker_id, lease_token=token, provider_id=provider,
                state='RUNNING', started_at=self.now()))
            conn.execute(update(m.workers).where(m.workers.c.id == worker_id).values(
                reported_state='BUSY', heartbeat_at=self.now(), current_task_id=task['id']))
            if job['state'] == 'QUEUED':
                transition_job(conn, owner_id=job['owner_id'], job_id=job['id'], expected_revision=job['revision'],
                    target='RUNNING', actor_id=worker_id, now=self.now())
            logging.getLogger(__name__).info('Task leased job=%s task=%s tool=%s provider=%s engine=%s',
                job['id'], task['id'], task['tool_id'], provider, job_reasoning_provider(job))
            return 'LEASE', Lease(job['owner_id'], job['id'], task['id'], worker_id, token, version,
                attempt_id, task['tool_id'], task['input_snapshot'].get('parameters', {}),
                tuple(row['output'] for row in previous if row['state']=='COMPLETED'))

    def _owned(self, conn, lease):
        job = self._job(conn, lease.owner_id, lease.job_id)
        task = self._task(conn, lease.owner_id, lease.task_id)
        attempt = conn.execute(select(m.attempts).where(m.attempts.c.owner_id == lease.owner_id,
            m.attempts.c.id == lease.attempt_id, m.attempts.c.worker_id == lease.worker_id,
            m.attempts.c.lease_token == lease.token, m.attempts.c.state == 'RUNNING').with_for_update()).first()
        if (job is None or job['state'] != 'RUNNING' or task is None or attempt is None or
                task['state'] != 'RUNNING' or task['lease_token'] != lease.token or
                task['lease_version'] != lease.version or task['lease_until'] is None or task['lease_until'] <= self.now()):
            raise EngineError('lease_lost', 409)
        if job['deadline_at'] and job['deadline_at'] <= self.now():
            raise EngineError('lease_lost', 409)
        return job, task

    def heartbeat(self, lease):
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            self._owned(conn, lease)
            conn.execute(update(m.tasks).where(m.tasks.c.owner_id == lease.owner_id, m.tasks.c.id == lease.task_id)
                .values(lease_until=self.now()+timedelta(seconds=self.policy.lease_seconds)))
            conn.execute(update(m.workers).where(m.workers.c.id == lease.worker_id,
                m.workers.c.current_task_id == lease.task_id).values(heartbeat_at=self.now(), reported_state='BUSY'))

    def mark_submitting(self, lease, expected_integration_revision=None):
        """Persist BEFORE any externally billable action. Recovery then fails closed."""
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            job, task = self._owned(conn, lease)
            spec = self.authorized(conn, job, task, require_provider=lease.tool_id != 'dpia.test.echo')
            if task['tool_id']=='dpia.video.produce':
                other=conn.execute(select(m.tasks.c.id).join(m.jobs,
                    (m.tasks.c.job_id==m.jobs.c.id)&(m.tasks.c.owner_id==m.jobs.c.owner_id)).where(
                    m.jobs.c.owner_id==job['owner_id'],m.jobs.c.agent_id==job['agent_id'],
                    m.jobs.c.legacy_task_id==job['legacy_task_id'],m.tasks.c.tool_id=='dpia.video.produce',
                    m.tasks.c.id!=task['id'],m.tasks.c.state!='COMPLETED',
                    ((m.tasks.c.provider_submission_state!='NOT_SUBMITTED') |
                     ((m.tasks.c.state=='RUNNING') & m.tasks.c.output.is_not(None)))).limit(1)).first()
                if other:raise EngineError('VIDEO_PREVIOUS_OPERATION_UNRESOLVED',409)
            if expected_integration_revision is not None:
                from .integrations import BY_PROVIDER, job_reasoning_provider
                from .integration_models import integrations
                from .video_plan import SCRIPT
                provider = (job_reasoning_provider(job) if task['tool_id'] in ('openai.analysis', SCRIPT)
                            else spec.provider)
                current = conn.execute(select(integrations.c.revision).where(
                    integrations.c.id == BY_PROVIDER.get(provider)).with_for_update()).scalar()
                if current != expected_integration_revision:
                    raise EngineError('revision_conflict', 409)
                if task['tool_id'] == SCRIPT:
                    conn.execute(update(m.attempts).where(m.attempts.c.owner_id == lease.owner_id,
                        m.attempts.c.id == lease.attempt_id).values(provider_id=provider))
            if task['provider_submission_state'] != 'NOT_SUBMITTED':
                raise EngineError('provider_already_submitted', 409)
            conn.execute(update(m.tasks).where(m.tasks.c.owner_id == lease.owner_id,
                m.tasks.c.id == lease.task_id).values(provider_submission_state='SUBMITTING'))

    def mark_submitted(self, lease, provider_job_id):
        if not isinstance(provider_job_id, str) or not 1 <= len(provider_job_id) <= 160:
            raise EngineError('invalid_provider_reference')
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            job, task = self._owned(conn, lease)
            if task['provider_submission_state'] != 'SUBMITTING':
                raise EngineError('provider_submission_not_recorded', 409)
            conn.execute(update(m.tasks).where(m.tasks.c.owner_id == lease.owner_id, m.tasks.c.id == lease.task_id)
                .values(provider_submission_state='SUBMITTED', provider_job_id=provider_job_id))
            conn.execute(update(m.attempts).where(m.attempts.c.owner_id == lease.owner_id,
                m.attempts.c.id == lease.attempt_id).values(provider_request_id=provider_job_id))

    def complete(self, lease, output, *, require_provider=True):
        try:
            serialized = json.dumps(output, allow_nan=False)
            if not isinstance(output, dict) or len(serialized.encode()) > 262144:
                raise ValueError
        except (ValueError, TypeError):
            raise EngineError('invalid_task_output') from None
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            job, task = self._owned(conn, lease)
            try:
                self.authorized(conn, job, task, require_provider=require_provider,
                    check_integration=task['provider_submission_state'] == 'NOT_SUBMITTED')
            except EngineError as error:
                self._fail(conn, job, error.code)
                return
            conn.execute(update(m.tasks).where(m.tasks.c.owner_id == lease.owner_id, m.tasks.c.id == lease.task_id)
                .values(state='COMPLETED', output=output, lease_token=None, lease_until=None))
            conn.execute(update(m.attempts).where(m.attempts.c.id == lease.attempt_id,
                m.attempts.c.owner_id == lease.owner_id).values(state='COMPLETED', finished_at=self.now()))
            from .execution_manager import ExecutionManager
            ExecutionManager(conn, self.registry).advance(self,conn,job,task,output)
            conn.execute(update(m.workers).where(m.workers.c.id == lease.worker_id,
                m.workers.c.current_task_id == lease.task_id).values(
                    current_task_id=None, reported_state='AVAILABLE', heartbeat_at=self.now()))
        # Semantic provider I/O starts only AFTER raw output and intent commit.
        from .manager_reasoning import resume
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            current = conn.execute(select(m.jobs.c.configuration_snapshot).where(
                m.jobs.c.id==lease.job_id,m.jobs.c.owner_id==lease.owner_id)).scalar_one()
        if current.get('manager_pending'):
            resume(self,lease.owner_id,lease.job_id)

    def _retry_or_block(self, conn, job, task, *, recovery=False, error_code=None):
        uncertain = task['provider_submission_state'] != 'NOT_SUBMITTED'
        if error_code == 'insufficient_quota':
            # Explicit provider rejection: do not automatically submit again.
            self._fail(conn, job, error_code)
            return
        from .quote_draft import TOOL as QUOTE
        if uncertain and task['tool_id'] == QUOTE:
            # A draft only reads text and changes nothing outside: close it so the merchant can ask again.
            self._fail(conn, job, error_code or 'PROVIDER_CONFIRMATION_REQUIRED')
            return
        if uncertain and task['tool_id']=='dpia.video.script' and task['provider_job_id'] and error_code in ('VIDEO_SCRIPT_INVALID_RESPONSE','VIDEO_SCRIPT_INVALID_REFERENCE','VIDEO_SCRIPT_DURATION_EXCEEDED','VIDEO_SCRIPT_SOURCE_LIMIT','invalid_token_usage','invalid_task_output','invalid_contract'):
            self._fail(conn,job,error_code);return
        if uncertain and task['tool_id']=='dpia.video.produce' and task['provider_job_id']:
            # A confirmed remote ID permits GET-only monitoring, never another POST.
            used = attempts_used(conn, job)
            if (error_code in ('VIDEO_PROVIDER_GENERATION_FAILED','VIDEO_PROVIDER_INVALID_RESPONSE','VIDEO_CONFIGURATION_CHANGED')
                    or attempts_used(conn, job, task)>=self.policy.max_attempts or used>=job['request_snapshot']['limits']['max_tool_calls']):
                self._fail(conn,job,error_code or 'TASK_ATTEMPT_BUDGET_EXCEEDED');return
            due=self.now()+timedelta(seconds=2)
            conn.execute(update(m.tasks).where(m.tasks.c.id==task['id'],m.tasks.c.owner_id==job['owner_id']).values(
                state='PENDING',lease_token=None,lease_until=None,lease_version=task['lease_version']+1,
                next_attempt_at=due))
            conn.execute(update(m.attempts).where(m.attempts.c.task_id==task['id'],m.attempts.c.owner_id==job['owner_id'],
                m.attempts.c.state=='RUNNING').values(state='RETRYABLE_ERROR',error_code=error_code or 'LEASE_EXPIRED',finished_at=self.now()))
            conn.execute(update(m.workers).where(m.workers.c.current_task_id==task['id']).values(current_task_id=None,reported_state='AVAILABLE'))
            self._rearm(conn,job,task,due)
            self._event(conn,job,'TASK_RETRY_SCHEDULED',reason_code=error_code or 'LEASE_EXPIRED')
            return
        if not uncertain and error_code in LOCAL_NON_RETRYABLE:
            self._fail(conn,job,error_code)
            return
        if not uncertain and attempts_used(conn, job, task) >= self.policy.max_attempts:
            self._fail(conn, job, error_code or 'TASK_ATTEMPTS_EXHAUSTED')
            return
        if not uncertain:
            used = conn.execute(select(func.sum(m.tasks.c.attempt_count)).where(
                m.tasks.c.owner_id==job['owner_id'], m.tasks.c.job_id==job['id'])).scalar() or 0
            if used >= job['request_snapshot']['limits']['max_tool_calls']:
                # No retry can be admitted. Keep the technical cause instead of
                # rearming a task only to overwrite it with budget exhaustion.
                self._fail(conn,job,error_code or 'TASK_ATTEMPT_BUDGET_EXCEEDED')
                return
        delay = min(60, 2**min(task['attempt_count'], 6))
        due = self.now()+timedelta(seconds=delay)
        conn.execute(update(m.tasks).where(m.tasks.c.owner_id == task['owner_id'], m.tasks.c.id == task['id'])
            .values(state='BLOCKED_UNCERTAIN' if uncertain else 'PENDING', lease_token=None, lease_until=None,
                    lease_version=task['lease_version']+1, next_attempt_at=None if uncertain else due,
                    provider_submission_state='SUBMISSION_UNCERTAIN' if uncertain else 'NOT_SUBMITTED'))
        conn.execute(update(m.attempts).where(m.attempts.c.owner_id == task['owner_id'],
            m.attempts.c.task_id == task['id'], m.attempts.c.state == 'RUNNING').values(
                state='UNCERTAIN' if uncertain else 'RETRYABLE_ERROR',
                error_code=error_code or ('PROVIDER_CONFIRMATION_REQUIRED' if uncertain else
                                          'LEASE_EXPIRED' if recovery else 'HANDLER_FAILED'),
                finished_at=self.now()))
        conn.execute(update(m.workers).where(m.workers.c.current_task_id == task['id']).values(
            current_task_id=None, reported_state='AVAILABLE'))
        if not uncertain:
            self._rearm(conn, job, task, due)
        self._event(conn, job, 'TASK_UNCERTAIN' if uncertain else 'TASK_RECOVERED' if recovery else 'TASK_RETRY_SCHEDULED',
                    reason_code=error_code or ('LEASE_EXPIRED' if recovery else 'HANDLER_FAILED'))
        if uncertain and any(job['configuration_snapshot'].get(key)
                             for key in ('business_relationships', 'business_budget')):
            # Explicit retry uses the immutable Business payload or only reads.
            # Never republish an ambiguous write automatically.
            current = self._job(conn, job['owner_id'], job['id'])
            self._fail(conn, current, error_code or 'PROVIDER_CONFIRMATION_REQUIRED')


    def defer_integration(self, lease, reason_code='integration_disabled'):
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            job, task = self._owned(conn, lease)
            if task['provider_submission_state'] != 'NOT_SUBMITTED':
                raise EngineError('provider_already_submitted', 409)
            due = self.now() + timedelta(seconds=2)
            conn.execute(update(m.tasks).where(m.tasks.c.id == lease.task_id,
                m.tasks.c.owner_id == lease.owner_id).values(state='PENDING', lease_token=None,
                    lease_until=None, lease_version=m.tasks.c.lease_version + 1, next_attempt_at=due))
            conn.execute(update(m.attempts).where(m.attempts.c.id == lease.attempt_id,
                m.attempts.c.owner_id == lease.owner_id).values(state='DEFERRED', error_code=reason_code, finished_at=self.now()))
            conn.execute(update(m.workers).where(m.workers.c.id == lease.worker_id,
                m.workers.c.current_task_id == lease.task_id).values(current_task_id=None, reported_state='AVAILABLE'))
            self._rearm(conn, job, task, due)
            self._event(conn, job, 'TASK_INTEGRATION_DEFERRED', reason_code=reason_code)

    def failed(self, lease, *, error_code=None):
        if error_code is not None and (not isinstance(error_code,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}',error_code)):
            error_code='HANDLER_FAILED'
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            job, task = self._owned(conn, lease)
            if error_code:
                conn.execute(update(m.attempts).where(m.attempts.c.owner_id==lease.owner_id,m.attempts.c.id==lease.attempt_id).values(error_code=error_code))
            from .execution_manager import ExecutionManager
            ExecutionManager(conn,self.registry).handle_failure(self,conn,job,task,error_code)

    def recover(self, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise EngineError('invalid_batch_size')
        count = 0
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            expired_task = select(m.tasks.c.id).where(m.tasks.c.owner_id == m.jobs.c.owner_id,
                m.tasks.c.job_id == m.jobs.c.id, m.tasks.c.state == 'RUNNING',
                m.tasks.c.lease_until <= self.now()).exists()
            lost_distribution = select(m.outbox.c.id).join(m.tasks, and_(
                m.tasks.c.owner_id == m.outbox.c.owner_id, m.tasks.c.id == m.outbox.c.task_id)).where(
                    m.outbox.c.owner_id == m.jobs.c.owner_id, m.outbox.c.job_id == m.jobs.c.id,
                    m.outbox.c.published_at <= self.now()-timedelta(seconds=self.policy.republish_seconds),
                    m.tasks.c.state == 'PENDING', ((m.tasks.c.provider_submission_state == 'NOT_SUBMITTED') | ((m.tasks.c.tool_id=='dpia.video.produce') & m.tasks.c.provider_job_id.is_not(None)))).exists()
            rows = conn.execute(select(m.jobs).where(m.jobs.c.state.in_(['QUEUED', 'RUNNING']))
                .where((m.jobs.c.deadline_at <= self.now()) | expired_task | lost_distribution)
                .order_by(m.jobs.c.updated_at, m.jobs.c.id).limit(limit)
                .with_for_update(skip_locked=True)).mappings().all()
            for job in rows:
                if job['deadline_at'] and job['deadline_at'] <= self.now():
                    self._fail(conn, job, 'JOB_DEADLINE_EXCEEDED')
                    count += 1
                    continue
                expired = conn.execute(select(m.tasks).where(m.tasks.c.owner_id == job['owner_id'],
                    m.tasks.c.job_id == job['id'], m.tasks.c.state == 'RUNNING',
                    m.tasks.c.lease_until <= self.now()).with_for_update()).mappings().all()
                for task in expired:
                    current = self._job(conn, job['owner_id'], job['id'])
                    self._retry_or_block(conn, current, task, recovery=True)
                    count += 1
                # Redis loss, deleted PEL entries or a crash between stores cannot
                # strand ready MySQL work. Duplicates remain fenced by claim().
                ready = conn.execute(select(m.tasks).where(m.tasks.c.owner_id == job['owner_id'],
                    m.tasks.c.job_id == job['id'], m.tasks.c.state == 'PENDING',
                    ((m.tasks.c.provider_submission_state == 'NOT_SUBMITTED') | ((m.tasks.c.tool_id=='dpia.video.produce') & m.tasks.c.provider_job_id.is_not(None)))).with_for_update()).mappings().all()
                for task in ready:
                    old = conn.execute(select(m.outbox).where(m.outbox.c.owner_id == job['owner_id'],
                        m.outbox.c.task_id == task['id']).with_for_update()).mappings().first()
                    if old and old['published_at'] and old['published_at'] <= self.now()-timedelta(seconds=self.policy.republish_seconds):
                        self._rearm(conn, job, task, max(self.now(), task['next_attempt_at'] or self.now()))
                        count += 1
        return count
