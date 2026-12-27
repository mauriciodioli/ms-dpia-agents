"""PR-A: explicit owner authorization per owner, agent, business and operation.

Disposable SQLite database. Exercises the real grant/revoke/validity functions and the
audit table; no schema change.
"""
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, func, select

from agent_engine import models as m
from agent_engine.auth import Principal, now_utc
from agent_engine.errors import EngineError
from agent_engine.operation_authorization import (
    GRANTED, REVOKED, grant, operation_authorization, revoke, scope_fingerprint,
)

LIMITS = {'max_tool_calls': 12, 'max_output_tokens': 4000, 'max_duration_seconds': 300, 'max_corrections': 0}
OWNER = Principal(99, 'SESSION', '99', frozenset({'agents:write'}), True, frozenset())
STRANGER = Principal(98, 'SESSION', '98', frozenset({'agents:write'}), True, frozenset())
READ_ONLY = Principal(99, 'SESSION', '99', frozenset({'agents:read'}), True, frozenset())
BUSINESS_A = str(uuid4())
BUSINESS_B = str(uuid4())
TIMETABLE = {'timezone': 'UTC', 'frequency': 'DAILY', 'weekdays': [1, 2, 3, 4, 5, 6, 7], 'execution_time': '09:00', 'delivery_time': '09:30', 'dst_policy': 'REJECT_AMBIGUOUS_OR_NONEXISTENT'}
RECURRING_30 = {'operation': 30, 'recurring': True, 'timing': TIMETABLE}


class OperationAuthorization(unittest.TestCase):

    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        m.metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(m.agents.insert().values(**self.agent_row()))

    def agent_row(self):
        columns = {column.name for column in m.agents.columns}
        row = {'id': 'ag', 'owner_id': 99, 'limits': LIMITS}
        defaults = {'name': 'a', 'instructions': 'x', 'timezone': 'UTC', 'capabilities': [], 'state': 'ACTIVE',
                    'revision': 1, 'created_at': now_utc(), 'updated_at': now_utc()}
        row.update({key: value for key, value in defaults.items() if key in columns})
        for column in m.agents.columns:
            if column.name not in row and not column.nullable and column.server_default is None:
                row[column.name] = {'JSON': {}, 'BOOLEAN': False, 'INTEGER': 0}.get(str(column.type), 'x')
        return row

    def revision(self):
        with self.engine.connect() as conn:
            return conn.execute(select(m.agents.c.revision).where(m.agents.c.id == 'ag')).scalar()

    def body(self, business=BUSINESS_A, operation=30, scope=RECURRING_30, expected=None, operation_id=None):
        return {'business_id': business, 'operation': operation, 'scope': scope,
                'operation_id': operation_id or str(uuid4()),
                'expected_revision': expected if expected is not None else self.revision()}

    def valid(self, business=BUSINESS_A, operation=30, scope=RECURRING_30):
        with self.engine.connect() as conn:
            return operation_authorization(conn, 99, 'ag', business, operation, scope)

    def grant(self, **kwargs):
        with self.engine.begin() as conn:
            return grant(conn, OWNER, 'ag', self.body(**kwargs))

    def count_events(self):
        with self.engine.connect() as conn:
            return conn.execute(select(func.count()).select_from(m.agent_events).where(
                m.agent_events.c.action.in_((GRANTED, REVOKED)))).scalar()

    # Grant and validity

    def test_grant_covers_exactly_its_business_operation_and_scope(self):
        self.grant()
        self.assertIsNotNone(self.valid())

    def test_grant_never_extends_to_another_business(self):
        self.grant()
        self.assertIsNone(self.valid(business=BUSINESS_B))

    def test_grant_never_extends_to_another_operation(self):
        self.grant()
        self.assertIsNone(self.valid(operation=26))

    def test_changed_scope_requires_renewed_authorization(self):
        self.grant()
        renewed = {**RECURRING_30, 'limit_points': 50}
        self.assertIsNone(self.valid(scope=renewed))

    def test_one_time_authorization_does_not_cover_recurring_execution(self):
        self.grant(scope={'operation': 30, 'recurring': False})
        self.assertIsNone(self.valid())
        self.assertIsNotNone(self.valid(scope={'operation': 30, 'recurring': False}))

    def test_nothing_is_valid_without_a_grant(self):
        self.assertIsNone(self.valid())

    # Revocation

    def test_owner_can_revoke_future_execution(self):
        self.grant()
        with self.engine.begin() as conn:
            revoke(conn, OWNER, 'ag', {'business_id': BUSINESS_A, 'operation': 30, 'operation_id': str(uuid4()),
                                       'expected_revision': self.revision()})
        self.assertIsNone(self.valid())

    def test_regranting_after_revocation_is_valid_again(self):
        self.grant()
        with self.engine.begin() as conn:
            revoke(conn, OWNER, 'ag', {'business_id': BUSINESS_A, 'operation': 30, 'operation_id': str(uuid4()),
                                       'expected_revision': self.revision()})
        self.grant()
        self.assertIsNotNone(self.valid())

    def test_revoking_one_business_keeps_the_other(self):
        self.grant()
        self.grant(business=BUSINESS_B)
        with self.engine.begin() as conn:
            revoke(conn, OWNER, 'ag', {'business_id': BUSINESS_A, 'operation': 30, 'operation_id': str(uuid4()),
                                       'expected_revision': self.revision()})
        self.assertIsNone(self.valid(business=BUSINESS_A))
        self.assertIsNotNone(self.valid(business=BUSINESS_B))

    # Idempotency, revisions and writes

    def test_same_operation_id_replays_without_a_second_event(self):
        body = self.body()
        with self.engine.begin() as conn:
            grant(conn, OWNER, 'ag', body)
        with self.engine.begin() as conn:
            grant(conn, OWNER, 'ag', body)
        self.assertEqual(self.count_events(), 1)

    def test_same_operation_id_with_a_different_request_conflicts(self):
        body = self.body()
        with self.engine.begin() as conn:
            grant(conn, OWNER, 'ag', body)
        changed = {**body, 'scope': {**RECURRING_30, 'limit_points': 50}, 'expected_revision': self.revision()}
        with self.engine.begin() as conn:
            with self.assertRaises(EngineError) as raised:
                grant(conn, OWNER, 'ag', changed)
        self.assertEqual(raised.exception.code, 'idempotency_conflict')

    def test_stale_revision_is_rejected(self):
        with self.engine.begin() as conn:
            with self.assertRaises(EngineError) as raised:
                grant(conn, OWNER, 'ag', self.body(expected=99))
        self.assertEqual(raised.exception.code, 'revision_conflict')

    def test_each_change_increments_the_agent_revision(self):
        before = self.revision()
        self.grant()
        self.assertEqual(self.revision(), before + 1)

    def test_validity_check_is_read_only(self):
        self.grant()
        with self.engine.connect() as conn:
            before = conn.execute(select(func.count()).select_from(m.agent_events)).scalar()
        self.valid()
        self.valid(business=BUSINESS_B)
        with self.engine.connect() as conn:
            after = conn.execute(select(func.count()).select_from(m.agent_events)).scalar()
        self.assertEqual(before, after)

    def test_recurring_grant_without_timetable_is_rejected(self):
        with self.engine.begin() as conn:
            with self.assertRaises(EngineError) as raised:
                grant(conn, OWNER, 'ag', self.body(scope={'operation': 30, 'recurring': True}))
        self.assertEqual(raised.exception.code, 'invalid_contract')

    def test_timetable_outside_the_schedule_contract_is_rejected(self):
        scope = {**RECURRING_30, 'timing': {**RECURRING_30['timing'], 'cron': '* * * * *'}}
        with self.engine.begin() as conn:
            with self.assertRaises(EngineError):
                grant(conn, OWNER, 'ag', self.body(scope=scope))

    def test_grant_returns_the_approved_timetable_for_its_business_only(self):
        self.grant(scope=RECURRING_30)
        with self.engine.connect() as conn:
            found = operation_authorization(conn, 99, 'ag', BUSINESS_A, 30)
            other = operation_authorization(conn, 99, 'ag', BUSINESS_B, 30)
        self.assertEqual(found['scope']['timing']['execution_time'], '09:00')
        self.assertIsNone(other)

    # Permissions and ownership

    def test_read_only_principal_cannot_grant(self):
        with self.engine.begin() as conn:
            with self.assertRaises(EngineError) as raised:
                grant(conn, READ_ONLY, 'ag', self.body())
        self.assertEqual(raised.exception.code, 'insufficient_scope')

    def test_another_owner_cannot_grant_or_revoke(self):
        with self.engine.begin() as conn:
            with self.assertRaises(EngineError) as raised:
                grant(conn, STRANGER, 'ag', self.body())
        self.assertEqual(raised.exception.code, 'agent_not_found')
        self.assertIsNone(self.valid())

    def test_malformed_scope_is_rejected(self):
        with self.engine.begin() as conn:
            with self.assertRaises(EngineError):
                grant(conn, OWNER, 'ag', self.body(scope={'operation': 30, 'recurring': 'yes'}))

    def test_scope_fingerprint_is_stable_and_order_independent(self):
        self.assertEqual(scope_fingerprint({'a': 1, 'b': 2}), scope_fingerprint({'b': 2, 'a': 1}))
        self.assertNotEqual(scope_fingerprint({'a': 1}), scope_fingerprint({'a': 2}))



class AuthorizeBusinessOperationRequest(unittest.TestCase):
    """The owner action validates the browser request before any database work."""

    def body(self, **changes):
        from agent_engine.business_progress import AUTHORIZE_FIELDS
        base = {'operation': 'authorize_business_operation', 'owner_id': 99, 'schedule_id': str(uuid4()),
                'operation_id': 30, 'authorization_id': str(uuid4()), 'expected_revision': 1}
        base.update(changes)
        return {key: value for key, value in base.items() if key in AUTHORIZE_FIELDS | {'operation'}}

    def test_only_the_declared_fields_are_accepted(self):
        from agent_engine.business_progress import authorize_business_operation
        with self.assertRaises(EngineError) as raised:
            authorize_business_operation({**self.body(), 'timing': {'frequency': 'DAILY'}})
        self.assertEqual(raised.exception.code, 'invalid_contract')

    def test_only_continuable_monitors_can_be_authorized_here(self):
        from agent_engine.business_progress import authorize_business_operation
        with self.assertRaises(EngineError) as raised:
            authorize_business_operation(self.body(operation_id=26))
        self.assertEqual(raised.exception.code, 'business_operation_continuation_unavailable')

    def test_ids_and_revision_are_checked(self):
        from agent_engine.business_progress import authorize_business_operation
        for changes in ({'schedule_id': 'not-a-uuid'}, {'authorization_id': 'x'}, {'expected_revision': 0},
                        {'owner_id': 'self'}):
            with self.subTest(changes=changes):
                with self.assertRaises(EngineError) as raised:
                    authorize_business_operation(self.body(**changes))
                self.assertEqual(raised.exception.code, 'invalid_contract')

    def test_the_timetable_is_built_by_the_server_from_the_agent_timezone(self):
        from agent_engine.business_progress import _owner_timetable
        timing = _owner_timetable({'timezone': 'Europe/Rome'})
        self.assertEqual((timing['frequency'], timing['execution_time'], timing['timezone']),
                         ('DAILY', '09:00', 'Europe/Rome'))
        self.assertEqual(_owner_timetable({'timezone': None})['timezone'], 'UTC')


class AuthorizationLifecycle(unittest.TestCase):
    """Record -> authorize -> continue, on one database, through the owner action and the continuation."""

    def setUp(self):
        from contextlib import contextmanager
        from agent_engine import business_progress
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        m.metadata.create_all(self.engine)
        self.root = str(uuid4())
        self.agent_rows()
        with self.engine.begin() as conn:
            conn.execute(m.schedules.insert().values(id=self.root, owner_id=99, agent_id='ag', timezone='UTC',
                definition={'author': {'kind': 'PWA_SERVICE', 'actor_id': 'business-creation'},
                            'request': {'skill': True, 'skill_id': 'business-creation', 'objective': 'Empanadas',
                                        'limits': LIMITS}},
                enabled=False, revision=1, created_at=now_utc()))

        @contextmanager
        def session(_engine):
            class Db:
                def connection(inner):
                    return conn_holder['conn']
            with self.engine.begin() as conn:
                conn_holder['conn'] = conn
                yield Db()
        conn_holder = {}
        patches = [patch.object(business_progress, 'get_db_session', session),
                   patch.object(business_progress, 'engine', lambda: self.engine),
                   patch.object(business_progress, 'active_user', lambda conn, owner: None),
                   patch.object(business_progress, '_project', lambda conn, schedule: {'root': schedule['id']}),
                   patch.object(business_progress, '_recurring_budget_available', lambda *args: True)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.bp = business_progress

    def agent_rows(self):
        columns = {column.name for column in m.agents.columns}
        row = {'id': 'ag', 'owner_id': 99, 'limits': LIMITS}
        defaults = {'name': 'a', 'instructions': 'x', 'timezone': 'Europe/Rome', 'capabilities': [], 'state': 'ACTIVE',
                    'revision': 1, 'created_at': now_utc(), 'updated_at': now_utc()}
        row.update({key: value for key, value in defaults.items() if key in columns})
        for column in m.agents.columns:
            if column.name not in row and not column.nullable and column.server_default is None:
                row[column.name] = {'JSON': {}, 'BOOLEAN': False, 'INTEGER': 0}.get(str(column.type), 'x')
        with self.engine.begin() as conn:
            conn.execute(m.agents.insert().values(**row))

    def revision(self):
        with self.engine.connect() as conn:
            return conn.execute(select(m.agents.c.revision).where(m.agents.c.id == 'ag')).scalar()

    def test_owner_authorizes_then_the_monitor_is_scheduled_once(self):
        authorization = str(uuid4())
        result = self.bp.authorize_business_operation({
            'operation': 'authorize_business_operation', 'owner_id': 99, 'schedule_id': self.root,
            'operation_id': 30, 'authorization_id': authorization, 'expected_revision': self.revision()})
        self.assertEqual(result['owner_id'], 99)
        with self.engine.connect() as conn:
            schedule = conn.execute(select(m.schedules).where(m.schedules.c.id == self.root)).mappings().one()
            grant = self.bp._explicit_authorization(conn, schedule, 30)
            self.assertIsNotNone(grant)
            self.assertEqual(grant['scope']['timing']['timezone'], 'Europe/Rome')
            self.assertIsNone(self.bp._explicit_authorization(conn, schedule, 26))
        entry = {'waiting_for': [], 'schedule_id': None}
        with self.engine.begin() as conn:
            schedule = conn.execute(select(m.schedules).where(m.schedules.c.id == self.root)).mappings().one()
            self.bp._continue_monitor(conn, schedule, entry, 30)
            schedule_after_first = conn.execute(select(m.schedules).where(
                m.schedules.c.definition['business_monitor']['parent'].as_string() == self.root)).mappings().all()
        self.assertEqual(len(schedule_after_first), 1)

    def test_a_stale_revision_is_refused_and_nothing_is_granted(self):
        with self.assertRaises(EngineError) as raised:
            self.bp.authorize_business_operation({
                'operation': 'authorize_business_operation', 'owner_id': 99, 'schedule_id': self.root,
                'operation_id': 30, 'authorization_id': str(uuid4()), 'expected_revision': self.revision() + 5})
        self.assertEqual(raised.exception.code, 'revision_conflict')
        with self.engine.connect() as conn:
            schedule = conn.execute(select(m.schedules).where(m.schedules.c.id == self.root)).mappings().one()
            self.assertIsNone(self.bp._explicit_authorization(conn, schedule, 30))
