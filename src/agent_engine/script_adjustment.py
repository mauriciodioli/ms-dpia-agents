"""Private Bot421 adapter for the existing one-shot scheduler."""
import hashlib
import hmac
import os
import re
import time
from datetime import timezone
from uuid import NAMESPACE_URL, UUID, uuid5

from flask import current_app, request
from redis.exceptions import RedisError
from sqlalchemy import insert, select

from model.publicaciones.publicaciones import Publicacion
from utils.db_session import get_db_session
from . import models as m
from .api import admin, engine
from .auth import Principal, active_user, now_utc
from .errors import EngineError
from .management import audit_agent, locked_agent
from .repository import ReadRepository
from .streams import RedisStreams

PATH = '/api/internal/bot421/video/adjust-script'
TOOL = 'dpia.script.adjust'
OPERATION = 'bot421_script_adjustment'
KIND = 'BOT421_SERVICE'
ACCEPTED, REJECTED = 'SCRIPT_ADJUSTED', 'SCRIPT_ADJUSTMENT_INVALID'
SUBJECT = {'usuario_id', 'publicacion_id', 'session_ref', 'jwt_exp'}
TERMINAL = ('DELIVERED', 'FAILED', 'CANCELLED')
SCOPES = frozenset({'jobs:create', 'jobs:read', 'results:read'})


def enabled():
    return os.environ.get('DPIA_AGENTS_SCRIPT_ADJUST_ENABLED', '').lower() == 'true'


def uuid_string(value):
    try:
        return str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def verified_body():
    secret = os.environ.get('DPIA_BOT421_B2B_HMAC_SECRET', '').encode()
    if not enabled() or len(secret) < 32:
        raise EngineError('adjust_disabled', 503)
    stamp = request.headers.get('X-DPIA-Timestamp', '')
    nonce = request.headers.get('X-DPIA-Request-ID', '')
    signature = request.headers.get('X-DPIA-Signature', '')
    if (not re.fullmatch(r'[0-9]{1,12}', stamp) or abs(int(time.time()) - int(stamp)) > 60
            or not uuid_string(nonce) or not re.fullmatch(r'[0-9a-f]{64}', signature)):
        raise EngineError('invalid_signature', 401)
    if not request.is_json or not 0 < (request.content_length or 0) <= 90000:
        raise EngineError('invalid_request', 400)
    raw = request.get_data(cache=True)
    signed = '\n'.join(('POST', request.path, stamp, nonce)).encode() + b'\n' + raw
    if not hmac.compare_digest(signature, hmac.new(secret, signed, hashlib.sha256).hexdigest()):
        raise EngineError('invalid_signature', 401)
    try:
        redis = RedisStreams.from_config(current_app.config).client
        if not redis.set('dpia:agents:bot421-adjust:nonce:' + nonce, '1', ex=125, nx=True):
            raise EngineError('replay', 409)
    except RedisError:
        raise EngineError('adjust_unavailable', 503) from None
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise EngineError('invalid_request', 400)
    return data


def authorize_subject(conn, subject, now, *, lock_owner=False):
    if (any(type(subject.get(key)) is not int or subject[key] <= 0
            for key in ('usuario_id', 'publicacion_id', 'jwt_exp'))
            or not isinstance(subject.get('session_ref'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', subject['session_ref'])):
        raise EngineError('invalid_request', 400)
    if subject['jwt_exp'] <= int(now.replace(tzinfo=timezone.utc).timestamp()):
        raise EngineError('session_expired', 401)
    owner = subject['usuario_id']
    if lock_owner:
        from model.usuario import Usuario
        # Acquire the owner lock before any consistent read in this transaction.
        if not conn.execute(select(Usuario.id).where(
                Usuario.id == owner, Usuario.activo.is_(True)).with_for_update()).first():
            raise EngineError('forbidden', 403)
    active_user(conn, owner)
    if not conn.execute(select(Publicacion.id).where(
            Publicacion.id == subject['publicacion_id'], Publicacion.user_id == owner)).first():
        raise EngineError('forbidden', 403)
    return owner


def input_valid(params):
    text = params.get('script')
    return (set(params) == {'script', 'duration_seconds', 'language'}
            and isinstance(text, str) and 0 < len(text) <= 20000 and bool(text.strip())
            and '\0' not in text and not any(0xd800 <= ord(char) <= 0xdfff for char in text)
            and type(params.get('duration_seconds')) is int
            and params['duration_seconds'] in (15, 30, 60) and params.get('language') in ('es', 'en', 'it'))


def output_valid(text, seconds):
    return isinstance(text, str) and bool(text.strip()) and len(text) <= 20000 and len(text.split()) <= 4 * seconds


def result_valid(output, parameters):
    return output_valid(output.get('summary'), parameters['duration_seconds'])


def adjust_principal(owner, agent_id):
    return Principal(owner, KIND, 'bot421-video', SCOPES, False, frozenset({agent_id}))


service_principal = adjust_principal


def schedule_job(conn, schedule):
    return conn.execute(select(m.jobs.c.id, m.jobs.c.state).where(
        m.jobs.c.owner_id == schedule['owner_id'], m.jobs.c.agent_id == schedule['agent_id'],
        m.jobs.c.schedule_id == schedule['id'])).mappings().one_or_none()


@admin.post(PATH)
def register_script_adjustment():
    from .dispatcher import request_hash, validate_request_budget
    from .contracts import REQUEST_CREATE, SCHEDULE_CREATE, validate
    from .provider_access import can_use
    from .pause_control import require_unpaused

    data = verified_body()
    if set(data) != SUBJECT | {'script', 'duration_seconds', 'language', 'idempotency_key'}:
        raise EngineError('invalid_request', 400)
    params = {key: data[key] for key in ('script', 'duration_seconds', 'language')}
    if not input_valid(params) or not uuid_string(data['idempotency_key']):
        raise EngineError('invalid_request', 400)
    now = now_utc()
    with get_db_session(engine()) as db_session:
        conn = db_session.connection()
        owner = authorize_subject(conn, data, now, lock_owner=True)
        schedule_id = str(uuid5(NAMESPACE_URL, f"bot421-script-adjust:{owner}:{data['idempotency_key']}"))
        fingerprint = request_hash(data)
        previous = conn.execute(select(m.schedules).where(
            m.schedules.c.owner_id == owner, m.schedules.c.id == schedule_id)).mappings().first()
        if previous:
            if previous['definition'].get('request_hash') != fingerprint:
                raise EngineError('idempotency_conflict', 409)
            return {'schedule_id': schedule_id}, 202
        active = conn.execute(select(m.schedules).where(m.schedules.c.owner_id == owner,
            m.schedules.c.definition['operation'].as_string() == OPERATION,
            m.schedules.c.definition['subject']['publicacion_id'].as_integer() == data['publicacion_id'])).mappings()
        for row in active:
            job = schedule_job(conn, row)
            if (job and job['state'] not in TERMINAL) or (not job and row['enabled']
                    and row['definition']['subject']['jwt_exp'] > int(now.replace(tzinfo=timezone.utc).timestamp())):
                raise EngineError('adjustment_already_pending', 409)
        agent_id = conn.execute(select(m.agents.c.id).where(
            m.agents.c.owner_id == owner, m.agents.c.configuration_state == 'ENABLED')
            .order_by(m.agents.c.created_at, m.agents.c.id).limit(1)).scalar()
        if agent_id is None:
            raise EngineError('agent_not_found', 404)
        principal = adjust_principal(owner, agent_id)
        agent = locked_agent(conn, principal, agent_id)
        require_unpaused(conn, agent)
        if not can_use(conn, agent, 'codex'):
            raise EngineError('provider_not_authorized', 403)
        limits = dict(max_tool_calls=1, max_output_tokens=min(agent['limits']['max_output_tokens'], 2000),
                      max_duration_seconds=min(agent['limits']['max_duration_seconds'], 300), max_corrections=0)
        template = dict(objective='Adjust the supplied script for its requested duration and language.', limits=limits)
        validate(REQUEST_CREATE, template)
        validate_request_budget(agent, template)
        due = now.replace(second=0, microsecond=0)
        timing = dict(timezone='UTC', frequency='ONCE', weekdays=[], execution_date=due.date().isoformat(),
                      execution_time=due.strftime('%H:%M'), delivery_time=due.strftime('%H:%M'),
                      dst_policy='REJECT_AMBIGUOUS_OR_NONEXISTENT')
        validate(SCHEDULE_CREATE, timing)
        definition = {**timing, 'request': template, 'request_hash': fingerprint, 'operation': OPERATION,
                      'parameters': params, 'subject': {key: data[key] for key in SUBJECT},
                      'author': {'kind': principal.kind, 'actor_id': principal.actor_id}}
        conn.execute(insert(m.schedules).values(id=schedule_id, owner_id=owner, agent_id=agent_id,
            timezone='UTC', definition=definition, enabled=True, revision=1, next_run_at=due, created_at=now))
        audit_agent(conn, principal, agent, 'TASK_SCHEDULE_CREATED',
                    {'schedule_id': schedule_id, 'operation': OPERATION}, now)
    return {'schedule_id': schedule_id}, 202


@admin.post(PATH + '/status')
def script_adjustment_status():
    data = verified_body()
    if set(data) != SUBJECT | {'schedule_id'} or not uuid_string(data['schedule_id']):
        raise EngineError('invalid_request', 400)
    with get_db_session(engine()) as db_session:
        conn = db_session.connection()
        owner = authorize_subject(conn, data, now_utc())
        schedule = conn.execute(select(m.schedules).where(
            m.schedules.c.owner_id == owner, m.schedules.c.id == data['schedule_id'])).mappings().first()
        if schedule is None or schedule['definition'].get('operation') != OPERATION:
            raise EngineError('schedule_not_found', 404)
        if schedule['definition']['subject'] != {key: data[key] for key in SUBJECT}:
            raise EngineError('forbidden', 403)
        job = schedule_job(conn, schedule)
        if job is None:
            agent = ReadRepository(conn, adjust_principal(owner, schedule['agent_id'])).agent(schedule['agent_id'])
            pending = schedule['enabled'] and agent['configuration_state'] == 'ENABLED'
            return {'state': None if pending else 'FAILED'}
        response = {'job_id': job['id'], 'state': job['state']}
        if job['state'] == 'DELIVERED':
            repository = ReadRepository(conn, adjust_principal(owner, schedule['agent_id']))
            response['script'] = repository.result(job['id'])['result']['summary']
            response['duration_seconds'] = schedule['definition']['parameters']['duration_seconds']
        return response
