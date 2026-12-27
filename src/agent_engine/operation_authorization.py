"""Explicit owner authorization for one operation of one business (PR-A).

Scope: owner, agent, business and operation. A grant never extends to another business,
another operation, or a different scope fingerprint. Stored as agent events through the
existing audit table, so no schema change is needed. Each change increments the agent
revision, as pause changes do, so the latest event per scope is unambiguous.
"""
import json
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select, update

from . import models as m
from .auth import now_utc
from .contracts import SCHEDULE_CREATE
from .errors import EngineError
from .management import audit_agent, locked_agent

GRANTED = 'OPERATION_AUTHORIZED'
REVOKED = 'OPERATION_REVOKED'
ACTIONS = (GRANTED, REVOKED)


def scope_fingerprint(scope):
    canonical = json.dumps(scope, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return sha256(canonical.encode()).hexdigest()


def _history(conn, owner, agent_id):
    """Authorization events of this agent, newest first. The agent revision orders them."""
    return conn.execute(select(m.agent_events.c.action, m.agent_events.c.details).where(
        m.agent_events.c.owner_id == owner, m.agent_events.c.agent_id == agent_id,
        m.agent_events.c.action.in_(ACTIONS))
        .order_by(m.agent_events.c.revision.desc(), m.agent_events.c.created_at.desc())).all()


def operation_authorization(conn, owner, agent_id, business_id, operation, scope=None):
    """Latest grant for this business and operation, or None. Read-only.

    A revoke after the grant wins. With `scope`, the grant must also match that exact scope,
    so changed conditions need a renewal.
    """
    for action, details in _history(conn, owner, agent_id):
        if details.get('business_id') != business_id or details.get('operation') != operation:
            continue
        if action == REVOKED:
            return None
        if scope is not None and details.get('scope_fingerprint') != scope_fingerprint(scope):
            return None
        return details
    return None


def _timing(timing):
    """A recurring grant must carry the approved timetable, limited to the schedule contract."""
    if not isinstance(timing, dict) or set(timing) - set(SCHEDULE_CREATE['properties']):
        raise EngineError('invalid_contract')
    if timing.get('frequency') not in ('DAILY', 'WEEKLY') or not timing.get('weekdays'):
        raise EngineError('invalid_contract')
    return timing


def _uuid(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise EngineError('invalid_operation_id') from None
    return value


def _body(body, *, granting):
    keys = {'business_id', 'operation', 'operation_id', 'expected_revision'} | ({'scope'} if granting else set())
    if not isinstance(body, dict) or set(body) != keys:
        raise EngineError('invalid_contract')
    if type(body['expected_revision']) is not int or body['expected_revision'] < 1:
        raise EngineError('invalid_contract')
    if type(body['operation']) is not int:
        raise EngineError('invalid_contract')
    _uuid(body['business_id'])
    _uuid(body['operation_id'])
    if granting:
        scope = body['scope']
        if not isinstance(scope, dict) or type(scope.get('recurring')) is not bool:
            raise EngineError('invalid_contract')
        if scope.get('operation') != body['operation']:
            raise EngineError('invalid_contract')
        if scope['recurring']:
            _timing(scope.get('timing'))
    return body


def _replay(conn, owner, agent_id, operation_id, identity):
    """Same operation_id replays are idempotent; a different request under it is a conflict."""
    for _, details in _history(conn, owner, agent_id):
        if details.get('operation_id') == operation_id:
            if details.get('request') != identity:
                raise EngineError('idempotency_conflict', 409)
            return True
    return False


def _record(conn, principal, row, action, details, now):
    """Change the agent revision and audit the change, as pause changes do."""
    changed = conn.execute(update(m.agents).where(m.agents.c.id == row['id'],
        m.agents.c.owner_id == row['owner_id'], m.agents.c.revision == row['revision']).values(
            revision=row['revision'] + 1, updated_at=now)).rowcount
    if changed != 1:
        raise EngineError('revision_conflict', 409)
    row = locked_agent(conn, principal, row['id'])
    audit_agent(conn, principal, row, action, details, now)
    return row


def grant(conn, principal, agent_id, body):
    """Owner grants one operation of one business for one exact scope."""
    principal.require('agents:write')
    body = _body(body, granting=True)
    row = locked_agent(conn, principal, agent_id)
    identity = {'business_id': body['business_id'], 'operation': body['operation'], 'scope': body['scope'],
                'scope_fingerprint': scope_fingerprint(body['scope'])}
    if _replay(conn, row['owner_id'], agent_id, body['operation_id'], identity):
        return row
    if row['revision'] != body['expected_revision']:
        raise EngineError('revision_conflict', 409)
    details = {'business_id': body['business_id'], 'operation': body['operation'],
               'recurring': body['scope']['recurring'], 'scope': body['scope'],
               'scope_fingerprint': identity['scope_fingerprint'], 'operation_id': body['operation_id'],
               'request': identity}
    return _record(conn, principal, row, GRANTED, details, now_utc())


def revoke(conn, principal, agent_id, body):
    """Owner revokes future executions of one business operation."""
    principal.require('agents:write')
    body = _body(body, granting=False)
    row = locked_agent(conn, principal, agent_id)
    identity = {'business_id': body['business_id'], 'operation': body['operation']}
    if _replay(conn, row['owner_id'], agent_id, body['operation_id'], identity):
        return row
    if row['revision'] != body['expected_revision']:
        raise EngineError('revision_conflict', 409)
    details = {**identity, 'operation_id': body['operation_id'], 'request': identity}
    return _record(conn, principal, row, REVOKED, details, now_utc())
