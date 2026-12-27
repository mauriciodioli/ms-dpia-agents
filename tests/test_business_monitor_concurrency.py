"""Concurrent continuation of operation 30 on a real MySQL-compatible engine.

Runs only when PR1_TEST_DATABASE_URL points to a disposable database (never production). The
test drops and recreates the tables of that database. Authorization and the operation-3 result
are supplied at their module boundaries; the locking, the session lifecycle and the scheduler run.
"""
import os
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import create_engine, select, text

from agent_engine import business_progress, init_app, models as m
from agent_engine.auth import now_utc
from agent_engine.business_progress import ACTOR, business_progress as continue_business

URL = os.environ.get('PR1_TEST_DATABASE_URL')
LIMITS = {'max_tool_calls': 12, 'max_output_tokens': 4000, 'max_duration_seconds': 300, 'max_corrections': 0}
TIMING = {'timezone': 'UTC', 'frequency': 'DAILY', 'weekdays': [1, 2, 3, 4, 5, 6, 7], 'execution_time': '09:00',
          'delivery_time': '09:00', 'dst_policy': 'REJECT_AMBIGUOUS_OR_NONEXISTENT'}
GRANT = {'business_id': 'b', 'operation': 30, 'scope': {'operation': 30, 'recurring': True, 'timing': TIMING}}
THREADS = 6


@pytest.mark.skipif(not URL, reason='PR1_TEST_DATABASE_URL not set: no disposable database available')
class ConcurrentContinuation(unittest.TestCase):

    def setUp(self):
        self.engine = create_engine(URL, pool_size=THREADS + 2, max_overflow=0)
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            conn.execute(text('SET FOREIGN_KEY_CHECKS=0'))
            m.metadata.drop_all(conn)
            conn.execute(text('DROP TABLE IF EXISTS usuarios'))
            conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOL, roll VARCHAR(30))'))
            conn.execute(text("INSERT INTO usuarios VALUES (99,1,'admin')"))
            conn.execute(text('SET FOREIGN_KEY_CHECKS=1'))
        m.metadata.create_all(self.engine)
        self.root = str(uuid4())
        with self.engine.begin() as conn:
            conn.execute(m.agents.insert().values(**self.agent_row()))
            conn.execute(m.schedules.insert().values(id=self.root, owner_id=99, agent_id='ag', timezone='UTC',
                definition={'author': {'kind': 'PWA_SERVICE', 'actor_id': ACTOR},
                            'request': {'skill': True, 'skill_id': ACTOR, 'objective': 'Empanadas', 'limits': LIMITS}},
                enabled=False, revision=1, created_at=now_utc()))
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY='test', AGENTS_INTEGRATION_MASTER_KEY=Fernet.generate_key().decode())
        self.app.extensions['agent_engine_engine'] = self.engine
        init_app(self.app)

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

    def run_concurrently(self, count):
        original = business_progress._project_monitor

        def with_operation_3_result(conn, operations, schedule):
            # Operation 3 is a report section whose evidence is outside this test; mark it accepted.
            operations.setdefault('3', {})['text'] = 'Competidores analizados'
            return original(conn, operations, schedule)

        barrier = threading.Barrier(count)
        outcomes = []

        def request():
            barrier.wait()
            try:
                with self.app.app_context():
                    continue_business({'operation': 'continue_business', 'owner_id': 99,
                                       'schedule_id': self.root, 'operation_id': 30})
                outcomes.append('ok')
            except Exception as error:  # recorded and asserted below, never ignored
                outcomes.append(f'{type(error).__name__}: {str(error)[:200]}')

        # Authorization is granted by patch: the PR-A record is not merged yet.
        with patch.object(business_progress, '_project_monitor', with_operation_3_result), \
                patch.object(business_progress, '_authorized_timing', return_value=TIMING), \
                patch.object(business_progress, '_explicit_authorization', return_value=GRANT):
            workers = [threading.Thread(target=request) for _ in range(count)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=120)
        return outcomes

    def monitor_count(self):
        with self.engine.connect() as conn:
            return len(conn.execute(select(m.schedules).where(
                m.schedules.c.definition['business_monitor']['parent'].as_string() == self.root)).mappings().all())

    def test_concurrent_requests_never_create_duplicate_monitors(self):
        outcomes = self.run_concurrently(THREADS)
        self.assertEqual(self.monitor_count(), 1, f'outcomes={outcomes}')

    def test_a_retry_after_concurrent_requests_succeeds_without_duplicates(self):
        outcomes = self.run_concurrently(THREADS)
        for _ in range(len(outcomes) - outcomes.count('ok')):
            with self.app.app_context(), patch.object(business_progress, '_authorized_timing', return_value=TIMING), \
                    patch.object(business_progress, '_explicit_authorization', return_value=GRANT):
                continue_business({'operation': 'continue_business', 'owner_id': 99,
                                   'schedule_id': self.root, 'operation_id': 30})
        self.assertEqual(self.monitor_count(), 1)

    def test_contention_fails_only_by_deadlock_never_by_other_errors(self):
        # KNOWN FINDING (PR #80): under 6-way contention on MySQL 8 some requests end in InnoDB
        # deadlock 1213 (uq_ae_schedules_owner_id). That is the only failure mode observed; the
        # number of successful requests varies between runs. Not fixed in this PR.
        outcomes = self.run_concurrently(THREADS)
        for outcome in outcomes:
            self.assertTrue(outcome == 'ok' or '(1213,' in outcome, outcome)
        self.assertLessEqual(self.monitor_count(), 1)
