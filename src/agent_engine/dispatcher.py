"""Transactional Dispatcher with read-only scheduled connection preflight."""
from datetime import timedelta
from hashlib import sha256
import json
import logging
import re
from uuid import uuid4, uuid5, NAMESPACE_URL
from sqlalchemy import or_, select, insert, update, and_, func
from model.usuario import Usuario
from . import models as m
from .auth import Principal, SCOPES, now_utc
from .contracts import REQUEST_CREATE, SCHEDULE_REQUEST, REVISION, validate, utc, iso
from .errors import EngineError
from .management import locked_agent, audit_agent
from .repository import ReadRepository
from .scheduling import next_occurrence, delivery_time
from .state_store import transition_job
from .tools import default_registry


def request_hash(body):
    try:
        return sha256(json.dumps(body, sort_keys=True, separators=(',', ':'),
                                 allow_nan=False).encode()).hexdigest()
    except (ValueError, TypeError):
        raise EngineError('invalid_contract') from None


def idempotency_key(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,128}', value):
        raise EngineError('idempotency_key_required')
    return value


def validate_request_budget(agent, body):
    """Shared preflight for saved schedules and dispatch; never invokes tools."""
    for name, value in body['limits'].items():
        if value > agent['limits'].get(name, 0):
            raise EngineError('agent_budget_exceeded', 403)
    if 'pipeline' in body and len(body['pipeline']) > body['limits']['max_tool_calls']:
        raise EngineError('tool_call_budget_exceeded')


class Dispatcher:
    def __init__(self, conn, *, now=None, registry=None):
        self.conn = conn
        self.now = now or now_utc()
        self.registry = registry or default_registry(conn=conn)

    def _prepare(self, agent, body, *, check_budget=True, script_adjustment=False, business_tool=None):
        from .pause_control import require_unpaused
        require_unpaused(self.conn, agent)
        validate(REQUEST_CREATE, body)
        from .script_adjustment import TOOL as ADJUST
        if script_adjustment:
            validate_request_budget(agent, body)
            if len(body['pipeline']) != 1 or body['pipeline'][0]['tool'] != ADJUST:
                raise EngineError('invalid_script_adjustment_plan', 403)
            self.registry.validate_step(body['pipeline'][0], {ADJUST})
            return body, {ADJUST}
        from .image_worker import TOOL as IMAGE
        from .publication_worker import TOOL as PUBLICATION
        if business_tool:
            validate_request_budget(agent, body)
            for step in body['pipeline']:
                self.registry.validate_step(step, {business_tool})
            return body, {business_tool}
        if any(step['tool'] in (ADJUST, IMAGE, PUBLICATION) for step in body['pipeline']):
            raise EngineError('tool_not_authorized', 403)
        allowed = set(self.conn.execute(select(m.agent_capabilities.c.tool_id).where(
            m.agent_capabilities.c.owner_id == agent['owner_id'],
            m.agent_capabilities.c.agent_id == agent['id'])).scalars())
        from .commercial import TOOL, DEPENDENCIES, configured
        if configured() and DEPENDENCIES.issubset(allowed):
            allowed.add(TOOL)
        # Centrally enabled LOW MCP tools do not require per-agent capability rows.
        from .mcp_repository import MCPRepository, tool_id
        allowed.update(tool_id(row['id']) for row in MCPRepository(self.conn).catalog(agent['owner_id'])
                       if row['risk_level']=='LOW' and row['tool_name'] in ('web_search_exa','web_fetch_exa'))
        from .task_sources import allowed_tools
        selected = allowed_tools(self.conn, agent, self.registry)
        if selected is not None:
            allowed.intersection_update(selected)
        if check_budget:
            validate_request_budget(agent,body)
        from .video_plan import is_plan,TOOLS,authorize
        if any(step['tool'] in TOOLS for step in body['pipeline']):
            if not is_plan(body) or not agent.get('_video_task_id'):raise EngineError('VIDEO_TASK_NOT_AUTHORIZED',403)
            for step in body['pipeline']:
                if step['parameters'].get('task_id')!=agent['_video_task_id']:raise EngineError('VIDEO_TASK_NOT_AUTHORIZED',403)
                authorize(self.conn,agent,agent['_video_task_id'],step['parameters'].get('revision'))
            allowed.update(TOOLS)
        pipeline = []
        for step in body['pipeline']:
            effective = {'tool': step['tool'], 'parameters': {
                **agent['search_parameters'].get(step['tool'], {}), **step['parameters']}}
            if step['tool'].startswith('mcp.'):
                from .mcp_catalog import require_tool
                require_tool(self.conn,agent['owner_id'],agent['id'],step['tool'])
            from .adaptive_steps import real_reference, references
            if any(not real_reference(url) for url in references(effective['parameters'])):
                raise EngineError('unsafe_planned_reference',422)
            self.registry.validate_step(effective, allowed)
            pipeline.append(effective)
        return {**body, 'pipeline': pipeline}, allowed

    def complete_result(self, job, output, *, reason='MANAGER_ACCEPTED'):
        """Single finalization path, called after the Manager accepts a stage."""
        version = (self.conn.execute(select(func.max(m.results.c.version)).where(
            m.results.c.owner_id==job['owner_id'],m.results.c.job_id==job['id'])).scalar() or 0)+1
        result_id = str(uuid4())
        self.conn.execute(insert(m.results).values(id=result_id,owner_id=job['owner_id'],
            job_id=job['id'],version=version,schema_version='agents.task-output.v1',payload=output,
            evidence_status='UNVERIFIED',created_at=self.now,approved_at=None))
        from .result_assessment import persist
        persist(self.conn,job,result_id,output)
        from .recurring_results import record_success
        record_success(self.conn,job,result_id,output,self.now)
        revision = self._transition(job,'REVIEWING',reason=reason)
        self.conn.execute(update(m.jobs).where(m.jobs.c.owner_id==job['owner_id'],
            m.jobs.c.id==job['id'],m.jobs.c.revision==revision).values(progress=100))
        if job.get('schedule_id') and job['request_snapshot'].get('skill_id') == 'business-creation':
            from .business_progress import schedule_monitors
            from sqlalchemy.exc import SQLAlchemyError
            try:
                with self.conn.begin_nested():
                    schedule_monitors(self, {**job, 'state': 'REVIEWING'})
            except (EngineError, SQLAlchemyError, ValueError) as error:
                logging.getLogger(__name__).warning('Business monitors unavailable job=%s reason=%s',
                    job['id'], error.code if isinstance(error, EngineError) else type(error).__name__)

    def _transition(self, row, target, principal=None, reason=None):
        revision = transition_job(self.conn, owner_id=row['owner_id'], job_id=row['id'],
            expected_revision=row['revision'], target=target,
            actor_id=principal.actor_id if principal else 'dispatcher',
            actor_type=principal.kind if principal else 'SYSTEM', reason_code=reason, now=self.now)
        if target == 'DELIVERED':
            from .product_reconciliation.service import reconcile_delivered
            reconcile_delivered(self.conn,row['owner_id'],row['agent_id'],row['id'])
        return revision

    def _queue(self, row):
        task = self.conn.execute(select(m.tasks).where(m.tasks.c.owner_id == row['owner_id'],
            m.tasks.c.job_id == row['id'], m.tasks.c.position == 0)).mappings().first()
        if task is None or task['tool_id'] not in self.registry.tools:
            raise EngineError('job_tool_unavailable', 409)
        capability = self.registry.tools[task['tool_id']].capability
        self._transition(row, 'QUEUED')
        self.conn.execute(insert(m.outbox).values(id=str(uuid4()), owner_id=row['owner_id'],
            job_id=row['id'], task_id=task['id'], capability=capability,
            event_key='job:'+row['id']+':step:0', available_at=self.now))

    def _fail(self, row, reason='DISPATCH_DEADLINE_EXCEEDED'):
        revision = self._transition(row, 'FAILED', reason=reason)
        self.conn.execute(update(m.jobs).where(m.jobs.c.owner_id == row['owner_id'],
            m.jobs.c.id == row['id'], m.jobs.c.revision == revision).values(error_code=reason))
        self.conn.execute(update(m.tasks).where(m.tasks.c.owner_id == row['owner_id'],
            m.tasks.c.job_id == row['id'], m.tasks.c.state.in_(['PENDING', 'WAITING_DEPENDENCY'])).values(state='FAILED'))

    def submit(self, principal, agent_id, body, key, *, schedule_id=None, slot=None):
        principal.require('jobs:create')
        validate(REQUEST_CREATE, body)
        key = idempotency_key(key)
        fingerprint = request_hash(body)
        agent = locked_agent(self.conn, principal, agent_id)
        previous = self.conn.execute(select(m.jobs).where(m.jobs.c.owner_id == principal.owner_id,
            m.jobs.c.agent_id == agent_id, m.jobs.c.idempotency_key == key).with_for_update()).mappings().first()
        if previous:
            if previous['request_hash'] != fingerprint:
                raise EngineError('idempotency_conflict', 409)
            return previous, False
        if agent['configuration_state'] != 'ENABLED':
            raise EngineError('agent_disabled', 409)
        from .integrations import active_reasoning_provider
        from .script_adjustment import OPERATION, authorize_subject, enabled
        from .business_progress import CONTENT, PREPARATION
        adjustment = None
        business_author = None
        business_operation = None
        legacy_task_id=None
        if schedule_id is not None:
            schedule=self.conn.execute(select(m.schedules).where(m.schedules.c.id==schedule_id,
                m.schedules.c.owner_id==principal.owner_id,m.schedules.c.agent_id==agent_id).with_for_update()).mappings().first()
            if schedule is None:raise EngineError('schedule_not_found',404)
            legacy_task_id=schedule['legacy_task_id']
            if legacy_task_id is not None:
                from .configured_task_repository import ConfiguredTaskRepository
                tasks=ConfiguredTaskRepository(self.conn).rows(agent,legacy_task_id)
                if not tasks or not tasks[0]['habilitada'] or (tasks[0]['parametros'] or {}).get('_deleted_at'):
                    raise EngineError('task_paused',409)
                from .task_schedules import execution_agent
                agent = execution_agent(tasks[0], agent)
                if tasks[0]['tipo']=='VIDEO_GENERAR':
                    from .video_plan import is_plan
                    from .task_schedules import VIDEO_EXECUTION_SECONDS
                    if is_plan(body) and 'deadline_at' not in body:
                        body={**body,'limits':{**body['limits'],
                            'max_duration_seconds':max(body['limits']['max_duration_seconds'],VIDEO_EXECUTION_SECONDS)}}
        definition = schedule['definition'] if schedule_id is not None else {}
        if principal.kind == 'BOT421_SERVICE':
            if (not enabled() or definition.get('operation') != OPERATION
                    or authorize_subject(self.conn, definition['subject'], self.now) != principal.owner_id):
                raise EngineError('tool_not_authorized', 403)
            adjustment = definition
        author = definition.get('author', {})
        if (body.get('skill_id') == 'business-creation' and author.get('kind') == 'PWA_SERVICE'
                and author.get('actor_id') == PREPARATION and definition.get('business_content_parent')):
            business_author = PREPARATION
            business_operation = definition.get('business_operation_id', CONTENT)
        from .image_worker import OPERATION as IMAGES, TOOL as IMAGE_TOOL
        from .publication_worker import OPERATION as PUBLICATION, TOOL as PUBLICATION_TOOL
        from .catalog import OPERATION as CATALOG_OPERATION, TOOL as CATALOG_TOOL
        business_images = definition.get('business_image_direction') if business_operation == IMAGES else None
        business_publication = definition.get('business_publication') if business_operation == PUBLICATION else None
        business_catalog_images = definition.get('business_catalog_images') if business_operation == CATALOG_OPERATION else None
        business_catalog_persist = definition.get('business_catalog_persist') if business_operation == CATALOG_OPERATION else None
        if business_catalog_persist is not None:
            business_tool = CATALOG_TOOL
        elif business_catalog_images is not None:
            business_tool = IMAGE_TOOL
        elif business_images is not None:
            business_tool = IMAGE_TOOL
        elif business_publication is not None:
            business_tool = PUBLICATION_TOOL
        else:
            business_tool = None

        reasoning_provider = ('openai.codex' if adjustment or business_author
                              else active_reasoning_provider(self.conn))
        from .execution_manager import ExecutionManager
        # Generate job_id early for planner token tracking
        job_id = str(uuid4())
        manager = ExecutionManager(self.conn, self.registry)
        manager.business_author = business_author
        manager.business_operation = business_operation
        from .result_assessment import previous_feedback
        manager.prior_user_feedback = previous_feedback(self.conn, dict(id=job_id,owner_id=principal.owner_id,agent_id=agent_id,legacy_task_id=legacy_task_id,schedule_id=schedule_id,created_at=self.now))
        if adjustment:
            from .provider_access import can_use
            if not can_use(self.conn, agent, 'codex'):
                raise EngineError('provider_not_authorized', 403)
        agent, context_match = (agent, {}) if adjustment else manager.resolve_context(agent, body)
        automatic = legacy_task_id is not None
        if business_catalog_persist is not None:
            effective_body = manager.prepare(agent, body, business_catalog_persist=business_catalog_persist)
        elif business_catalog_images is not None:
            effective_body = manager.prepare(agent, body, business_catalog_images=business_catalog_images)
        elif business_publication is not None:
            effective_body = manager.prepare(agent, body, business_publication=business_publication)
        elif business_images is not None:
            effective_body = manager.prepare(agent, body, business_images=business_images)
        elif adjustment:
            effective_body = manager.prepare(agent, body, script_adjustment=adjustment)
        else:
            effective_body = manager.prepare(agent, body, job_id=job_id, automatic=automatic,
                                             reasoning_provider=reasoning_provider)
        if any(step['tool'].startswith('mcp.') for step in effective_body['pipeline']):principal.require('mcp:execute')
        from .video_plan import is_plan
        if is_plan(effective_body):principal.require('rest:write')
        prepared, allowed = self._prepare(agent, effective_body, check_budget=schedule_id is None,
                                          script_adjustment=bool(adjustment), business_tool=business_tool)
        if not adjustment and not business_tool:
            prepared = manager.finalize(agent, prepared, scheduled=schedule_id is not None, automatic=automatic,
                                        reasoning_provider=reasoning_provider)
        skipped, no_sources = manager.skipped, manager.no_sources
        if not no_sources:
            # Revalidate optimized parameters and authorization before persistence.
            prepared, allowed = self._prepare(agent, prepared, script_adjustment=bool(adjustment), business_tool=business_tool)
        else:
            validate_request_budget(agent, {**prepared, 'pipeline': []})
        execution = utc(body['execute_at']) if 'execute_at' in body else self.now
        if schedule_id is None and 'execute_at' in body and execution < self.now:
            raise EngineError('execution_time_in_past')
        deadline = utc(body['deadline_at']) if 'deadline_at' in body else execution+timedelta(seconds=prepared['limits']['max_duration_seconds'])
        if deadline <= execution:
            raise EngineError('invalid_deadline')
        mcp_versions={}
        for step in prepared['pipeline']:
            if step['tool'].startswith('mcp.'):
                from .mcp_catalog import require_tool
                mcp_versions[step['tool']]=require_tool(self.conn,agent['owner_id'],agent['id'],step['tool'])[2]
        values = dict(id=job_id, owner_id=principal.owner_id, agent_id=agent_id,
            client_id=principal.actor_id if principal.kind == 'API_CLIENT' else None,
            schedule_id=schedule_id, schedule_slot=slot, legacy_task_id=legacy_task_id, idempotency_key=key, request_hash=fingerprint,
            correlation_id=str(uuid4()), state='CREATED', revision=1, agent_revision=agent['revision'],
            request_snapshot=prepared, configuration_snapshot={
                'name': agent['name'], 'instructions': agent['instructions'], 'limits': agent['limits'],
                'execution_sources': agent.get('_execution_sources'),
                'prior_user_feedback':manager.prior_user_feedback,
                'context_matching': {**context_match, 'tool_contexts': [] if adjustment else prepared['pipeline']},
                'plan_omissions':getattr(manager,'plan_omissions',[]),
                'planning_skill':manager.planning_skill,
                'capabilities': sorted(allowed), 'revision': agent['revision'], 'mcp_tools':mcp_versions,
                # Snapshotted once at creation from the global engine toggle in
                # /integrations; in-flight jobs keep this value for their entire
                # lifecycle even if an admin later flips the global switch.
                'reasoning_provider': reasoning_provider,
                **({'business_author': business_author, 'business_operation_id': business_operation} if business_author else {})},
            priority=body.get('priority', 0), progress=None, execute_at=execution,
            deliver_not_before=utc(body['deliver_not_before']) if 'deliver_not_before' in body else execution,
            deadline_at=deadline, created_at=self.now, updated_at=self.now)
        self.conn.execute(insert(m.jobs).values(**values))
        if manager.planner_usage:
            self.conn.execute(insert(m.usage).values(id=str(uuid4()),
                owner_id=principal.owner_id, job_id=job_id,
                created_at=self.now, **manager.planner_usage))
        self.conn.execute(insert(m.events).values(id=str(uuid4()), owner_id=principal.owner_id,
            job_id=job_id, sequence=1, type='CREATED', actor_type=principal.kind,
            actor_id=principal.actor_id, correlation_id=values['correlation_id'], created_at=self.now))
        if manager.optimized:
            audit_agent(self.conn, principal, agent, 'TASK_PLAN_OPTIMIZED', {
                'job_id':job_id,'legacy_task_id':legacy_task_id,'schedule_id':schedule_id,
                'planned_calls':len(prepared['pipeline'])}, self.now)
        logging.getLogger(__name__).info('Execution plan job=%s engine=%s tools=%s skill=%s',
            job_id, reasoning_provider, [step['tool'] for step in prepared['pipeline']] if not no_sources else [],
            manager.planning_skill)
        if skipped:
            audit_agent(self.conn, principal, agent, 'SCHEDULE_CONNECTIONS_CHECKED', {
                'schedule_id': schedule_id, 'job_id': job_id, 'skipped': skipped,
                'reason_code': 'no_sources_available' if no_sources else 'connections_skipped',
                'reasoning_provider': reasoning_provider,
                'available_tools': [] if no_sources else [step['tool'] for step in prepared['pipeline']]}, self.now)
        for position, step in enumerate([] if no_sources else prepared['pipeline']):
            self.conn.execute(insert(m.tasks).values(id=str(uuid4()), owner_id=principal.owner_id,
                job_id=job_id, position=position, tool_id=step['tool'],
                state='PENDING' if position == 0 else 'WAITING_DEPENDENCY', input_snapshot=step))
        if no_sources:
            self._fail(values, 'no_sources_available')
        elif deadline <= self.now:
            self._fail(values)
        elif execution <= self.now and schedule_id is None:
            self._queue(values)
        else:
            self._transition(values, 'SCHEDULED', principal)
        row = self.conn.execute(select(m.jobs).where(m.jobs.c.id == job_id,
            m.jobs.c.owner_id == principal.owner_id)).mappings().one()
        return row, True

    def create_schedule(self, principal, agent_id, body, key):
        principal.require('jobs:create')
        validate(SCHEDULE_REQUEST, body)
        key = idempotency_key(key)
        fingerprint = request_hash(body)
        schedule_id = str(uuid5(NAMESPACE_URL, f'ms-dpia-agents:{principal.owner_id}:{agent_id}:{key}'))
        agent = locked_agent(self.conn, principal, agent_id)
        previous = self.conn.execute(select(m.schedules).where(m.schedules.c.owner_id == principal.owner_id,
            m.schedules.c.id == schedule_id).with_for_update()).mappings().first()
        if previous:
            if previous['definition']['request_hash'] != fingerprint:
                raise EngineError('idempotency_conflict', 409)
            return previous, False
        template = body['request']
        if any(name in template for name in ('execute_at', 'deadline_at', 'deliver_not_before')):
            raise EngineError('recurrence_requires_relative_times')
        # Scheduled objective-only requests are planned when their execution becomes due.
        if 'pipeline' in template:
            if any(step['tool'].startswith('mcp.') for step in template['pipeline']):principal.require('mcp:execute')
            self._prepare(agent, template)
        definition = {key: value for key, value in body.items() if key != 'request'}
        due = next_occurrence(definition, self.now)
        if due is None:raise EngineError('execution_time_in_past',422)
        delivery_time(definition, due)  # Reject an invalid first delivery date too.
        definition.update(request=template, request_hash=fingerprint,
                          author={'kind': principal.kind, 'actor_id': principal.actor_id})
        row = dict(id=schedule_id, owner_id=principal.owner_id, agent_id=agent_id,
            timezone=body['timezone'], definition=definition, enabled=True, revision=1,
            next_run_at=due, created_at=self.now)
        self.conn.execute(insert(m.schedules).values(**row))
        audit_agent(self.conn, principal, agent, 'SCHEDULE_CREATED', {'schedule_id': schedule_id}, self.now)
        return row, True

    def deactivate_schedule(self, principal, agent_id, body):
        pass
