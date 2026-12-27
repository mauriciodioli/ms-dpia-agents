"""Regression for schedule_monitors() after extracting _recurring_timing(), and the authorization branches.

Disposable SQLite database. Point balance, policy and configured-task repository are patched at their
module boundaries; the scheduler (Dispatcher.create_schedule) runs for real.
"""
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import create_engine, select

from agent_engine import models as m
from agent_engine.auth import now_utc
from agent_engine.business_progress import ACTOR, _recurring_timing, schedule_monitors
from agent_engine.dispatcher import Dispatcher

LIMITS = {'max_tool_calls': 12, 'max_output_tokens': 4000, 'max_duration_seconds': 300, 'max_corrections': 0}
TIMING = {'timezone': 'UTC', 'frequency': 'DAILY', 'weekdays': [1, 2, 3, 4, 5, 6, 7], 'execution_time': '09:00',
          'delivery_time': '09:00', 'dst_policy': 'REJECT_AMBIGUOUS_OR_NONEXISTENT'}
POLICY = {'presupuesto_puntos_periodo': 10, 'periodo_presupuesto': 'DAY', 'zona_horaria': 'UTC'}


class MonitorRegression(unittest.TestCase):

    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        m.metadata.create_all(self.engine)
        self.root = str(uuid4())
        self.candidate = str(uuid4())
        with self.engine.begin() as conn:
            conn.execute(m.agents.insert().values(**self.agent_row()))
            conn.execute(m.schedules.insert().values(id=self.root, owner_id=99, agent_id='ag', timezone='UTC',
                definition={'author': {'kind': 'SESSION', 'actor_id': ACTOR},
                            'request': {'skill': True, 'skill_id': ACTOR, 'objective': 'Empanadas', 'limits': LIMITS}},
                enabled=False, revision=1, created_at=now_utc()))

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

    def run_schedule_monitors(self, operations, timing, grant=True):
        """Call schedule_monitors as the dispatcher does after a dependency job is REVIEWING.

        Operation 30 needs the owner's grant, which carries its own timetable; 26 and 27 use the automatic timing.
        """
        now = datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc).replace(tzinfo=None)
        owner_grant = {'scope': {'operation': 30, 'recurring': True, 'timing': timing}} if grant else None
        with patch('agent_engine.business_progress._project', return_value={'operations': operations}), \
                patch('agent_engine.business_progress._recurring_timing', return_value=timing), \
                patch('agent_engine.business_progress._explicit_authorization', return_value=owner_grant), \
                patch('agent_engine.business_progress._authorized_timing', return_value=timing if grant else None):
            with self.engine.begin() as conn:
                dispatcher = Dispatcher(conn, now=now)
                schedule_monitors(dispatcher, {'owner_id': 99, 'schedule_id': self.root, 'agent_id': 'ag'})

    def monitors(self):
        with self.engine.connect() as conn:
            rows = conn.execute(select(m.schedules).where(
                m.schedules.c.definition['business_monitor']['parent'].as_string() == self.root)).mappings().all()
        return sorted(row['definition']['business_monitor']['operation'] for row in rows)

    # schedule_monitors() behaviour, characterized before and after the extraction

    def test_all_monitors_are_scheduled_when_their_dependencies_exist(self):
        self.run_schedule_monitors({'3': {'text': 'x'}, '7': {'text': 'x'}, '16': {'text': 'x'}}, TIMING)
        self.assertEqual(self.monitors(), [26, 27, 30])

    def test_operation_30_is_not_scheduled_from_another_tasks_timetable_without_a_grant(self):
        self.run_schedule_monitors({'3': {'text': 'x'}, '7': {'text': 'x'}, '16': {'text': 'x'}}, TIMING, grant=False)
        self.assertEqual(self.monitors(), [26, 27])

    def test_only_monitors_whose_dependency_exists_are_scheduled(self):
        self.run_schedule_monitors({'3': {'text': 'x'}}, TIMING)
        self.assertEqual(self.monitors(), [30])

    def test_nothing_is_scheduled_without_authorized_recurring_timing(self):
        self.run_schedule_monitors({'3': {'text': 'x'}, '7': {'text': 'x'}, '16': {'text': 'x'}}, None)
        self.assertEqual(self.monitors(), [])

    def test_repeated_runs_do_not_duplicate_monitors(self):
        operations = {'3': {'text': 'x'}, '7': {'text': 'x'}, '16': {'text': 'x'}}
        self.run_schedule_monitors(operations, TIMING)
        self.run_schedule_monitors(operations, TIMING)
        self.assertEqual(self.monitors(), [26, 27, 30])

    def test_monitor_timing_comes_from_the_authorized_timetable(self):
        self.run_schedule_monitors({'3': {'text': 'x'}}, TIMING)
        with self.engine.connect() as conn:
            row = conn.execute(select(m.schedules).where(
                m.schedules.c.definition['business_monitor']['parent'].as_string() == self.root)).mappings().one()
        self.assertEqual(row['definition']['execution_time'], '09:00')
        self.assertEqual(row['definition']['frequency'], 'DAILY')

    # _recurring_timing(): each authorization branch

    def add_candidate(self, habilitada_task=True, enabled=True, frequency='DAILY'):
        with self.engine.begin() as conn:
            conn.execute(m.schedules.insert().values(id=self.candidate, owner_id=99, agent_id='ag', timezone='UTC',
                legacy_task_id=7, definition={**TIMING, 'frequency': frequency, 'request': {'objective': 'x'}},
                enabled=enabled, revision=1, created_at=now_utc()))

    def timing(self, *, policy=POLICY, activation=None, remaining=5, configured=None):
        repository = Mock()
        repository.return_value.rows.return_value = configured if configured is not None else [
            {'habilitada': True, 'parametros': {}}]
        with patch('agent_engine.point_ledger.policy', return_value=policy), \
                patch('services.agent_point_status.point_status', return_value={'effective_remaining': remaining}), \
                patch('agent_engine.configured_task_repository.ConfiguredTaskRepository', repository):
            if activation is not None:
                with self.engine.begin() as conn:
                    conn.execute(m.agent_events.insert().values(id=str(uuid4()), owner_id=99, agent_id='ag',
                        action='PWA_ACTIVATED', details=activation, revision=1, actor_type='SESSION', actor_id='99', created_at=now_utc()))
            with self.engine.begin() as conn:
                agent = conn.execute(select(m.agents).where(m.agents.c.id == 'ag')).mappings().one()
                return _recurring_timing(conn, 99, agent, datetime(2026, 12, 27, 8, 0))

    def test_timing_is_the_authorized_task_timetable(self):
        self.add_candidate()
        self.assertEqual(self.timing(), {k: v for k, v in TIMING.items()})

    def test_no_timing_without_an_active_legacy_policy(self):
        self.add_candidate()
        self.assertIsNone(self.timing(policy=None))

    def test_no_timing_without_a_points_budget(self):
        self.add_candidate()
        self.assertIsNone(self.timing(policy={**POLICY, 'presupuesto_puntos_periodo': 0}))

    def test_no_timing_when_execution_was_disabled_on_activation(self):
        self.add_candidate()
        self.assertIsNone(self.timing(activation={'execution_enabled': False}))

    def test_no_timing_without_remaining_points(self):
        self.add_candidate()
        self.assertIsNone(self.timing(remaining=0))

    def test_no_timing_without_an_enabled_daily_or_weekly_task(self):
        self.assertIsNone(self.timing())
        self.add_candidate(frequency='ONCE')
        self.assertIsNone(self.timing())

    def test_no_timing_when_the_configured_task_is_paused_or_deleted(self):
        self.add_candidate()
        self.assertIsNone(self.timing(configured=[{'habilitada': False, 'parametros': {}}]))
        self.assertIsNone(self.timing(configured=[{'habilitada': True, 'parametros': {'_deleted_at': 'x'}}]))
