"""Operation 30 (competitor benchmarking): individual continuation of its recurring monitor.

Disposable SQLite database. The authorized recurring timetable is supplied by
patching _recurring_timing; no provider, MCP peer or network is used.
"""
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, func, select

from agent_engine import models as m
from agent_engine.auth import now_utc
from agent_engine.business_progress import (
    ACTOR, CONTINUABLE_MONITORS, MONITORS, _continue_monitor, _business_reference,
    _project_monitor, business_progress,
)
from agent_engine.errors import EngineError

LIMITS = {'max_tool_calls': 12, 'max_output_tokens': 4000, 'max_duration_seconds': 300, 'max_corrections': 0}
TIMING = {'timezone': 'UTC', 'frequency': 'DAILY', 'weekdays': [1, 2, 3, 4, 5, 6, 7], 'execution_time': '09:00',
          'delivery_time': '09:00', 'dst_policy': 'REJECT_AMBIGUOUS_OR_NONEXISTENT'}
GRANT = {'business_id': 'b', 'operation': 30, 'scope': {'operation': 30, 'recurring': True, 'timing': TIMING}}


class MonitorContinuation(unittest.TestCase):

    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        m.metadata.create_all(self.engine)
        self.root = self.add_root(owner=99, objective='Empanadas')
        self.other_root = self.add_root(owner=99, objective='Helados')
        with self.engine.begin() as conn:
            conn.execute(m.agents.insert().values(**self.agent_row()))

    def add_root(self, owner, objective):
        root = str(uuid4())
        with self.engine.begin() as conn:
            conn.execute(m.schedules.insert().values(id=root, owner_id=owner, agent_id='ag', timezone='UTC',
                definition={'author': {'kind': 'PWA_SERVICE', 'actor_id': ACTOR},
                            'request': {'skill': True, 'skill_id': ACTOR, 'objective': objective, 'limits': LIMITS}},
                enabled=False, revision=1, created_at=now_utc()))
        return root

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

    def root_row(self, conn, schedule_id):
        return conn.execute(select(m.schedules).where(m.schedules.c.id == schedule_id)).mappings().one()

    def monitors(self, parent):
        with self.engine.connect() as conn:
            rows = conn.execute(select(m.schedules).where(
                m.schedules.c.definition['business_monitor']['parent'].as_string() == parent)).mappings().all()
        return rows

    def continue_30(self, root, timing=TIMING, operations=None, authorized=True):
        """Run the continuation exactly as business_progress does. Authorization is granted by patch: PR-A is not merged."""
        with patch('agent_engine.business_progress._authorized_timing', return_value=timing), \
                patch('agent_engine.business_progress._explicit_authorization', return_value=(GRANT if authorized else None)):
            with self.engine.begin() as conn:
                schedule = conn.execute(_business_reference(99, root).with_for_update()).mappings().first()
                entry = dict(operations or self.projection(root)['30'])
                _continue_monitor(conn, schedule, entry, 30)

    def projection(self, root, operations=None, authorized=True):
        ops = operations if operations is not None else {'3': {'text': 'Competidores analizados'}}
        with patch('agent_engine.business_progress._explicit_authorization', return_value=(GRANT if authorized else None)), \
                self.engine.connect() as conn:
            _project_monitor(conn, ops, {'id': root, 'owner_id': 99, 'agent_id': 'ag'})
        return ops

    def test_business_plan_exposes_operation_30_waiting_for_operation_3(self):
        from agent_engine.business_progress import _project
        with self.engine.connect() as conn:
            root = self.root_row(conn, self.root)
            entry = _project(conn, root)['operations']['30']
        self.assertEqual(entry['waiting_for'], [3])
        self.assertFalse(entry['can_continue'])
        self.assertEqual(entry['state'], 'WAITING_DEPENDENCY')

    # Projection and validation

    def test_operation_30_waits_for_operation_3(self):
        entry = self.projection(self.root, {})['30']
        self.assertEqual(entry['waiting_for'], [3])
        self.assertEqual(entry['state'], 'WAITING_DEPENDENCY')
        self.assertFalse(entry['can_continue'])

    def test_operation_30_can_continue_once_operation_3_has_results_and_it_is_authorized(self):
        entry = self.projection(self.root)['30']
        self.assertEqual(entry['waiting_for'], [])
        self.assertEqual(entry['state'], 'PENDING')
        self.assertTrue(entry['can_continue'])
        self.assertTrue(entry['continuation_supported'])
        self.assertEqual(entry['authorization']['state'], 'VALID')

    def test_without_authorization_operation_30_waits_for_the_owner(self):
        entry = self.projection(self.root, authorized=False)['30']
        self.assertEqual(entry['waiting_for'], [])
        self.assertEqual(entry['state'], 'PENDING')
        self.assertEqual(entry['authorization'], {'state': 'REQUIRED', 'recurring': True, 'revision': 1,
                         'scope': {'business_id': self.root, 'operation': 30}})
        self.assertFalse(entry['can_continue'])

    def test_no_authorization_means_no_schedule_even_with_a_valid_timetable(self):
        with self.assertRaises(EngineError) as raised:
            self.continue_30(self.root, authorized=False)
        self.assertEqual(raised.exception.code, 'business_authorization_required')
        self.assertEqual(self.monitors(self.root), [])

    def test_authorization_never_extends_to_another_business(self):
        def only_first_business(conn, schedule, operation):
            return GRANT if schedule['id'] == self.root and operation == 30 else None
        self.continue_30(self.root)
        with patch('agent_engine.business_progress._explicit_authorization', side_effect=only_first_business):
            with self.assertRaises(EngineError) as raised:
                with patch('agent_engine.business_progress._authorized_timing', return_value=TIMING):
                    with self.engine.begin() as conn:
                        schedule = self.root_row(conn, self.other_root)
                        _continue_monitor(conn, schedule, self.projection(self.other_root)['30'], 30)
        self.assertEqual(raised.exception.code, 'business_authorization_required')
        self.assertEqual(self.monitors(self.other_root), [])

    def test_projection_is_read_only(self):
        with self.engine.connect() as conn:
            before = conn.execute(select(func.count()).select_from(m.schedules)).scalar()
        self.projection(self.root)
        with self.engine.connect() as conn:
            after = conn.execute(select(func.count()).select_from(m.schedules)).scalar()
        self.assertEqual(before, after)

    def test_operations_26_and_27_are_not_continuable(self):
        self.assertEqual(CONTINUABLE_MONITORS, (30,))
        for operation in (26, 27):
            with self.assertRaises(EngineError) as raised:
                business_progress({'operation': 'continue_business', 'owner_id': 99,
                                   'schedule_id': self.root, 'operation_id': operation})
            self.assertEqual(raised.exception.code, 'business_operation_continuation_unavailable')

    def test_schedule_of_another_owner_is_not_found(self):
        other_owner = self.add_root(owner=98, objective='Ajeno')
        with self.engine.connect() as conn:
            found = conn.execute(_business_reference(99, other_owner)).mappings().first()
        self.assertIsNone(found)

    # Continuation

    def test_successful_continuation_creates_one_recurring_monitor_for_operation_30(self):
        self.continue_30(self.root)
        monitors = self.monitors(self.root)
        self.assertEqual(len(monitors), 1)
        definition = monitors[0]['definition']
        self.assertEqual(definition['business_monitor'], {'parent': self.root, 'operation': 30})
        self.assertEqual(definition['frequency'], 'DAILY')
        self.assertTrue(definition['request']['objective'].startswith(MONITORS[30][1]))
        self.assertIn('\nNegocio: Empanadas', definition['request']['objective'])

    def test_repeated_continuation_does_not_duplicate_the_schedule(self):
        self.continue_30(self.root)
        # A second request sees no schedule_id in its projection, so the same idempotency key is replayed.
        self.continue_30(self.root)
        self.assertEqual(len(self.monitors(self.root)), 1)

    def test_already_registered_monitor_is_left_untouched(self):
        self.continue_30(self.root)
        registered = self.monitors(self.root)[0]
        entry = {'schedule_id': registered['id'], 'state': 'SCHEDULED', 'waiting_for': []}
        with self.engine.begin() as conn:
            schedule = self.root_row(conn, self.root)
            _continue_monitor(conn, schedule, entry, 30)
        self.assertEqual(len(self.monitors(self.root)), 1)

    def test_missing_operation_3_blocks_continuation(self):
        entry = self.projection(self.root, {})['30']
        with patch('agent_engine.business_progress._authorized_timing', return_value=TIMING):
            with self.engine.begin() as conn:
                schedule = self.root_row(conn, self.root)
                with self.assertRaises(EngineError) as raised:
                    _continue_monitor(conn, schedule, entry, 30)
        self.assertEqual(raised.exception.code, 'business_dependencies_pending')
        self.assertEqual(self.monitors(self.root), [])

    def test_missing_authorized_recurring_configuration_is_rejected(self):
        entry = self.projection(self.root)['30']
        with patch('agent_engine.business_progress._authorized_timing', return_value=None), \
                patch('agent_engine.business_progress._explicit_authorization', return_value=GRANT):
            with self.engine.begin() as conn:
                schedule = self.root_row(conn, self.root)
                with self.assertRaises(EngineError) as raised:
                    _continue_monitor(conn, schedule, entry, 30)
        self.assertEqual(raised.exception.code, 'business_monitor_not_authorized')
        self.assertEqual(self.monitors(self.root), [])

    def test_businesses_of_the_same_owner_get_separate_monitors(self):
        self.continue_30(self.root)
        self.continue_30(self.other_root)
        self.assertEqual(len(self.monitors(self.root)), 1)
        self.assertEqual(len(self.monitors(self.other_root)), 1)
        self.assertNotEqual(self.monitors(self.root)[0]['id'], self.monitors(self.other_root)[0]['id'])

    def test_monitor_request_keeps_the_owner_and_agent_of_the_business(self):
        self.continue_30(self.root)
        monitor = self.monitors(self.root)[0]
        self.assertEqual(monitor['owner_id'], 99)
        self.assertEqual(monitor['agent_id'], 'ag')
        with self.engine.connect() as conn:
            total = conn.execute(select(func.count()).select_from(m.schedules)).scalar()
        self.assertEqual(total, 3)  # two business roots and one monitor

