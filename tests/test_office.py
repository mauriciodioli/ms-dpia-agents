"""Oficina de Agents: recorrido real de las tareas, aislado por usuario y de solo lectura."""
from datetime import datetime, timedelta
import os
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from flask import Flask
from sqlalchemy import event, func, select, text, update

from agent_engine import init_app, models as m, office
from agent_engine.auth import Principal, SCOPES, now_utc
from agent_engine import integration_models
from agent_engine.demo_handler import demo_handlers
from agent_engine.dispatcher import Dispatcher
from agent_engine.state_store import transition_job
from agent_engine.task_box import TaskBox
from model.logs import Logs, init_request_logging
from routes.main_routes import main_bp
from services.agent_configuration import metadata as legacy_metadata, agentes, tareas
from utils.db import db

URL = '/api/agents/v1/office'
HEADERS = {'X-DPIA-Action': 'manage-agents', 'Origin': 'http://localhost'}
LIMITS = {'max_tool_calls': 4, 'max_output_tokens': 1000, 'max_duration_seconds': 300, 'max_corrections': 1}
T0 = datetime(2026, 12, 22, 10, 0, 0)


def step(task_id, position=0, tool='dpia.amazon.search'):
    return {'id': task_id, 'position': position, 'tool_id': tool}


def attempt(task_id, state='COMPLETED', number=1, at=0, error=None):
    return {'task_id': task_id, 'number': number, 'state': state, 'error_code': error,
            'started_at': T0 + timedelta(seconds=at), 'finished_at': None if state == 'RUNNING' else T0 + timedelta(seconds=at)}


def log(*items):
    """(tipo, segundo[, motivo]) -> eventos numerados como los guarda el motor."""
    return [{'sequence': i + 1, 'type': item[0], 'created_at': T0 + timedelta(seconds=item[1]),
             'reason_code': item[2] if len(item) > 2 else None} for i, item in enumerate(items)]


# El pedido traía sus pasos, así que el Manager no llamó al Planner.
ENTRY = ['recepcion', 'dispatcher', 'manager', 'dispatcher']
RUN = ['taskbox', 'busca', 'taskbox', 'manager']


def rooms(stops):
    return [stop['room'] for stop in stops]


class Route(unittest.TestCase):
    def stops(self, state, events, tasks, attempts, schedule=None, **extra):
        return office.build_stops({'state': state, 'schedule_id': schedule}, events, tasks, attempts, **extra)

    def test_two_steps_in_the_same_second_keep_the_real_order(self):
        # MySQL guarda segundos: todo empata y solo el orden de los eventos lo aclara.
        stops = self.stops('DELIVERED', log(('CREATED', 0), ('QUEUED', 0), ('RUNNING', 0), ('MANAGER_CONTINUE', 0),
            ('REVIEWING', 0), ('DELIVERED', 0)), [step('a'), step('b', 1, 'dpia.codex.unknown')],
            [attempt('b'), attempt('a')])
        self.assertEqual(rooms(stops), [*ENTRY, 'cola', *RUN, 'cola', *RUN, 'dispatcher', 'revision', 'dispatcher', 'entregas'])
        self.assertEqual([s['text'] for s in stops if s['room'] == 'busca'], ['Paso 1 de 2 · Scraping de productos', 'Paso 2 de 2 · dpia.codex.unknown'])
        self.assertEqual({s['result'] for s in stops}, {'done'})

    def test_rounded_dates_do_not_move_an_attempt_before_its_queue(self):
        # MySQL redondea el evento a 10:00:01 y el motor trunca el intento a 10:00:00.
        stops = self.stops('RUNNING', log(('CREATED', 1), ('QUEUED', 1), ('RUNNING', 0)), [step('a')], [attempt('a', 'RUNNING')])
        self.assertEqual(rooms(stops), [*ENTRY, 'cola', 'taskbox', 'busca'])

    def test_retry_returns_to_the_queue_and_keeps_the_reason(self):
        stops = self.stops('RUNNING', log(('CREATED', 0), ('QUEUED', 0), ('RUNNING', 5), ('TASK_RETRY_SCHEDULED', 9, 'HANDLER_FAILED')),
            [step('a')], [attempt('a', 'RETRYABLE_ERROR', 1, 5, 'HANDLER_FAILED'), attempt('a', 'RUNNING', 2, 14)])
        self.assertEqual(rooms(stops)[4:], ['cola', 'taskbox', 'busca', 'cola', 'taskbox', 'busca'])
        self.assertEqual((stops[6]['result'], stops[6]['reason']), ('error', 'HANDLER_FAILED'))
        self.assertEqual(stops[-1]['result'], 'active')

    def test_failure_without_attempts_and_manager_rejection_end_in_incidents(self):
        early = self.stops('FAILED', log(('CREATED', 0), ('QUEUED', 0), ('FAILED', 60, 'JOB_DEADLINE_EXCEEDED')), [step('a')], [])
        self.assertEqual(rooms(early), [*ENTRY, 'cola', 'incidencias'])
        rejected = self.stops('FAILED', log(('CREATED', 0), ('QUEUED', 0), ('RUNNING', 1), ('FAILED', 3, 'RESULT_OBJECTIVE_NOT_SATISFIED')),
            [step('a')], [attempt('a', at=1)])
        self.assertEqual(rooms(rejected)[-4:], ['busca', 'taskbox', 'manager', 'incidencias'])
        self.assertEqual([s['result'] for s in rejected[-2:]], ['error', 'error'])

    def test_current_stop_says_if_it_works_or_waits(self):
        created = [('CREATED', 0), ('QUEUED', 0)]
        self.assertEqual(self.stops('QUEUED', log(*created), [step('a')], [])[-1]['result'], 'waiting')
        thinking = self.stops('RUNNING', log(*created, ('RUNNING', 1)), [step('a')], [attempt('a', at=1)])[-1]
        self.assertEqual((thinking['room'], thinking['result']), ('manager', 'active'))
        scheduled = self.stops('SCHEDULED', log(('CREATED', 0), ('SCHEDULED', 0)), [step('a')], [], 'schedule')
        self.assertEqual((scheduled[0]['text'], scheduled[-1]['room'], scheduled[-1]['result']),
                         ('Llegó la hora programada', 'dispatcher', 'waiting'))
        approved = self.stops('APPROVED', log(*created, ('REVIEWING', 2), ('APPROVED', 3)), [step('a')], [attempt('a', at=1)])[-1]
        self.assertEqual((approved['room'], approved['result']), ('revision', 'waiting'))

    def after_review(self, state, *events, **extra):
        base = [('CREATED', 0), ('QUEUED', 0), ('RUNNING', 1), ('REVIEWING', 2)]
        rows = log(*base, *[item[:3] for item in events])
        for row, item in zip(rows[4:], events):
            row['actor_id'] = item[3]
        stops = self.stops(state, rows, [step('a')], [attempt('a', at=1)], **extra)
        return [(s['room'], s['text'], s['result']) for s in stops[-(len(stops) - rooms(stops).index('revision')):]]

    def test_the_dispatcher_appears_every_time_it_acts_after_the_review(self):
        direct = ('DELIVERED', 3, 'INFORMATIONAL_UNVERIFIED', 'dispatcher')
        self.assertEqual(self.after_review('DELIVERED', direct), [('revision', 'Comprueba si se puede entregar', 'done'),
            ('dispatcher', 'Autorizó la entrega directa', 'done'), ('entregas', 'Tarea entregada', 'done')])
        self.assertEqual(self.after_review('DELIVERED', direct, feedback={'decision': 'ACCEPTED'})[0][1], 'Una persona aceptó el resultado')
        self.assertEqual([x[:2] for x in self.after_review('DELIVERED', ('APPROVED', 3, None, 'automatic-task-review'),
            ('READY_FOR_DELIVERY', 3, None, 'dispatcher'), ('DELIVERED', 4, 'AUTOMATIC_TASK_REVIEW_APPROVED', 'dispatcher'))],
            [('revision', 'Aprobado automáticamente'), ('dispatcher', 'Autorizó la entrega'), ('entregas', 'Lista para entregar'),
             ('dispatcher', 'Confirmó la entrega'), ('entregas', 'Tarea entregada')])

    def test_rejection_and_correction_do_not_invent_the_dispatcher(self):
        rejected = self.after_review('FAILED', ('FAILED', 3, 'RESULT_OUTPUT_MISMATCH', 'automatic-task-review'))
        self.assertEqual([x[0] for x in rejected], ['revision', 'incidencias'])
        self.assertEqual(rejected[0][1:], ('Resultado rechazado', 'error'))
        closed = self.after_review('FAILED', ('FAILED', 3, 'AUTOMATIC_REVIEW_RESULT_MISSING', 'dispatcher'))
        self.assertEqual([x[0] for x in closed], ['revision', 'dispatcher', 'incidencias'])
        again = self.after_review('QUEUED', ('CORRECTION_REQUIRED', 3, 'X', '99'), ('QUEUED', 4, 'CORRECTION_RETRY', '99'))
        self.assertEqual([x[0] for x in again], ['revision', 'cola'])

    def test_planner_appears_only_when_it_was_called(self):
        events = log(('CREATED', 0), ('QUEUED', 0))
        stops = self.stops('QUEUED', events, [step('a')], [], planned=True, skill='commercial-search')
        self.assertEqual(rooms(stops), ['recepcion', 'dispatcher', 'manager', 'planner', 'manager', 'dispatcher', 'cola'])
        self.assertEqual(stops[3]['text'], 'Armó un plan de 1 paso con la skill commercial-search')
        self.assertNotIn('planner', rooms(self.stops('QUEUED', events, [step('a')], [])))

    def test_manager_says_when_it_reasons_and_dispatcher_authorizes_approved_deliveries(self):
        events = [('CREATED', 0), ('QUEUED', 0), ('RUNNING', 1)]
        self.assertEqual(self.stops('RUNNING', log(*events), [step('a')], [attempt('a', at=1)], reasoning=True)[-1]['text'],
                         'Evalúa el resultado con IA')
        stops = self.stops('READY_FOR_DELIVERY', log(*events, ('REVIEWING', 2), ('APPROVED', 3), ('READY_FOR_DELIVERY', 4)),
                           [step('a')], [attempt('a', at=1)])
        self.assertEqual(rooms(stops)[-3:], ['revision', 'dispatcher', 'entregas'])
        self.assertEqual(stops[-1]['result'], 'waiting')

    def test_every_tool_goes_to_the_worker_that_really_runs_it(self):
        found = {tool: office.worker_room(tool) for tool in office.TOOL_CAPABILITY}
        self.assertEqual(found['dpia.video.produce'], 'video')
        self.assertEqual(found['openai.analysis'], 'busca')
        self.assertEqual({found[t] for t, c in office.TOOL_CAPABILITY.items() if c == 'image'}, {'imagen'})
        self.assertEqual({found[t] for t, c in office.TOOL_CAPABILITY.items() if c == 'publication'}, {'publica'})
        self.assertEqual(office.worker_room('mcp.cualquiera'), 'busca')
        self.assertEqual(set(office.TOOLS), set(office.TOOL_CAPABILITY))  # Ninguna herramienta queda sin nombre.

    def test_each_step_says_which_tool_was_used(self):
        events = log(('CREATED', 0), ('QUEUED', 0), ('RUNNING', 1), ('MANAGER_CONTINUE', 2))
        stops = self.stops('RUNNING', events, [step('a', 0, 'mcp.uno'), step('b', 1, 'mcp.dos')], [attempt('a', at=1), attempt('b', 'RUNNING', at=3)],
                           mcp_names={'mcp.uno': 'web_search_exa', 'mcp.dos': 'otra'})
        self.assertEqual([(s['text'], s['tool']) for s in stops if s['room'] == 'busca'],
                         [('Paso 1 de 2 · Búsqueda web', 'mcp.uno'), ('Paso 2 de 2 · Conexión MCP: otra', 'mcp.dos')])


class Endpoint(unittest.TestCase):
    def setUp(self):
        office._cache.clear()
        self.app = Flask(__name__, root_path=os.path.join(os.path.dirname(__file__), '..', 'src'))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app.config.update(TESTING=True, SECRET_KEY='test-session-only',
            SQLALCHEMY_DATABASE_URI=os.environ.get('OFFICE_TEST_DATABASE_URL') or 'sqlite:///' + os.path.join(folder.name, 'office.db'))
        db.init_app(self.app)
        init_request_logging(self.app)
        self.app.register_blueprint(main_bp)
        init_app(self.app)
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.engine = db.engine
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            if self.engine.dialect.name == 'mysql':
                name = conn.execute(text('SELECT DATABASE()')).scalar()
                self.assertTrue(name.startswith('test_'), 'Solo se usa una base de prueba')
                conn.execute(text(f'DROP DATABASE {name}'))
                conn.execute(text(f'CREATE DATABASE {name}'))
                conn.execute(text(f'USE {name}'))
            conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOL, roll VARCHAR(30))'))
            conn.execute(text("INSERT INTO usuarios VALUES (99,1,'usuario'),(98,1,'admin'),(97,0,'usuario')"))
        self.engine.dispose()
        m.metadata.create_all(self.engine)
        legacy_metadata.create_all(self.engine)
        integration_models.metadata.create_all(self.engine)
        Logs.__table__.create(self.engine)
        self.box = TaskBox(self.engine)
        self.client = self.client_for(99)
        self.agent = self.agent_for(self.client)

    def client_for(self, owner):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session['user_id'] = owner
        return client

    def agent_for(self, client):
        created = client.post('/api/agents/v1/agents', headers=HEADERS, json={'name': 'Agente', 'instructions': 'Prueba',
            'timezone': 'UTC', 'capabilities': ['dpia.test.echo'], 'limits': LIMITS})
        self.assertEqual(created.status_code, 201, created.json)
        agent = created.json['agent']
        enabled = client.post('/api/agents/v1/agents/' + agent['id'] + '/activate', headers=HEADERS,
                              json={'expected_revision': agent['revision']})
        self.assertEqual(enabled.status_code, 200, enabled.json)
        return agent['id']

    def submit(self, client=None, agent=None, steps=1):
        response = (client or self.client).post(f'/api/agents/v1/agents/{agent or self.agent}/requests',
            headers={**HEADERS, 'Idempotency-Key': str(uuid4())}, json={'instructions': 'Verificar el circuito',
                'pipeline': [{'tool': 'dpia.test.echo', 'parameters': {'message': 'hola'}}] * steps, 'limits': LIMITS})
        self.assertLess(response.status_code, 300, response.json)
        return response.json['job']['id']

    def look(self, client=None, **query):
        office._cache.clear()
        response = (client or self.client).get(URL, query_string=query)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json

    def claim(self, job_id, worker='worker-1'):
        with self.engine.connect() as conn:
            row = conn.execute(select(m.outbox).join(m.tasks, m.tasks.c.id == m.outbox.c.task_id).where(
                m.outbox.c.job_id == job_id, m.tasks.c.state == 'PENDING')).mappings().one()
        decision, lease = self.box.claim(worker, 'local-test', SimpleNamespace(owner_id=row['owner_id'], job_id=job_id,
            task_id=row['task_id'], outbox_id=row['id']), require_provider=False)
        self.assertEqual(decision, 'LEASE')
        return lease

    def test_the_real_engine_moves_a_task_from_reception_to_delivery(self):
        # La herramienta de prueba no tiene proveedor: se omite solo ese permiso.
        authorized = TaskBox.authorized
        patcher = patch.object(TaskBox, 'authorized', lambda box, conn, job, task, **options:
                               authorized(box, conn, job, task, **{**options, 'require_provider': False}))
        patcher.start()
        self.addCleanup(patcher.stop)
        output = demo_handlers().handlers['dpia.test.echo'].run(None, {'message': 'hola'})
        job = self.submit(steps=2)
        self.box.register_worker('worker-1', ['local-test'])
        seen = []

        def here():
            data = self.look()
            stop = data['jobs'][0]['stops'][-1]
            seen.append((stop['room'], stop['result']))
            return data

        self.assertEqual(here()['totals']['waiting'], 1)
        first = self.claim(job)
        self.assertEqual(here()['totals']['active'], 1)
        self.box.complete(first, output, require_provider=False)
        self.box.idle('worker-1')
        here()
        second = self.claim(job)
        here()
        self.box.complete(second, output, require_provider=False)
        self.box.idle('worker-1')
        here()
        self.assertEqual(seen, [('cola', 'waiting'), ('busca', 'active'), ('cola', 'waiting'), ('busca', 'active'), ('revision', 'waiting')])
        with self.engine.begin() as conn:
            row = conn.execute(select(m.jobs).where(m.jobs.c.id == job)).mappings().one()
            Dispatcher(conn)._fail(row, 'RESULT_OBJECTIVE_NOT_SATISFIED')
        data = here()
        self.assertEqual(rooms(data['jobs'][0]['stops']), [*ENTRY, 'cola', *RUN, 'cola', *RUN,
            'dispatcher', 'revision', 'dispatcher', 'incidencias'])
        self.assertEqual((data['totals']['failed'], data['totals']['active']), (1, 0))

    # --- Después de la revisión, con el Reviewer y el Dispatcher reales ---
    def reviewed(self, evidence='UNVERIFIED', assessment=None, tool='dpia.amazon.search', **job):
        """Un trabajo terminado, tal como lo deja el Manager al pasar a revisión."""
        # MySQL redondea la hora de entrega hasta un segundo adelante: acá ya se cumplió.
        job.setdefault('deliver_not_before', None)
        job_id = self.submit()
        payload = {'schema_version': 'agents.result.v1', 'summary': 'x', 'findings': [], 'sources': [], 'warnings': [], 'items': []}
        with self.engine.begin() as conn:
            row = conn.execute(select(m.jobs).where(m.jobs.c.id == job_id)).mappings().one()
            conn.execute(update(m.tasks).where(m.tasks.c.job_id == job_id).values(state='COMPLETED', output=payload, tool_id=tool))
            transition_job(conn, owner_id=99, job_id=job_id, expected_revision=row['revision'], target='RUNNING', actor_id='worker-1')
            row = conn.execute(select(m.jobs).where(m.jobs.c.id == job_id)).mappings().one()
            Dispatcher(conn).complete_result(row, payload)
            row = conn.execute(select(m.jobs).where(m.jobs.c.id == job_id)).mappings().one()
            snapshot = {**row['configuration_snapshot'], **job.pop('snapshot', {})}
            snapshot['result_assessment'] = {**snapshot['result_assessment'], 'review_required': False, **(assessment or {})}
            conn.execute(update(m.jobs).where(m.jobs.c.id == job_id).values(configuration_snapshot=snapshot, **job))
            conn.execute(update(m.results).where(m.results.c.job_id == job_id).values(evidence_status=evidence))
        return job_id

    def tick(self):
        # Dos segundos después: MySQL puede redondear la hora de aprobación hacia adelante.
        with self.engine.begin() as conn:
            Dispatcher(conn, now=now_utc() + timedelta(seconds=2)).tick()

    def decide(self, job, decision, codes):
        with self.engine.connect() as conn:
            revision = conn.execute(select(m.jobs.c.revision).where(m.jobs.c.id == job)).scalar_one()
        sent = self.client.post(f'/api/agents/v1/jobs/{job}/review', headers=HEADERS,
                                json={'decision': decision, 'reason_codes': codes, 'expected_revision': revision})
        self.assertEqual(sent.status_code, 200, sent.json)

    def now(self):
        found = self.look()
        return found['jobs'][0], found['totals']

    def test_what_a_reviewed_task_waits_for_comes_from_the_engine_rules(self):
        job = self.reviewed()
        shown, totals = self.now()
        self.assertEqual((shown['hold']['who'], shown['stops'][-1]['result']), ('dispatcher', 'waiting'))
        self.assertEqual((totals['reviewing'], totals['active']), (1, 0))
        self.tick()
        shown, totals = self.now()
        self.assertEqual((shown['state'], shown['hold']), ('DELIVERED', None))
        self.assertEqual(rooms(shown['stops'])[-4:], ['dispatcher', 'revision', 'dispatcher', 'entregas'])
        self.assertEqual((totals['reviewing'], totals['delivered']), (0, 1))

    def test_a_person_decides_and_the_office_says_what_follows(self):
        job = self.reviewed(assessment={'review_required': True, 'classification_reason': 'Faltan precios'})
        self.tick()
        shown, _ = self.now()
        self.assertEqual((shown['state'], shown['hold']['title']), ('REVIEWING', 'Espera tu revisión'))
        self.assertEqual(shown['hold']['text'], 'Faltan precios. Si lo aceptás, el Dispatcher lo entrega.')
        with self.engine.connect() as conn:
            result = conn.execute(select(m.results.c.id).where(m.results.c.job_id == job)).scalar_one()
        path = f'/api/agents/v1/jobs/{job}/assessment'
        with patch('agent_engine.result_review_api.project', return_value={}):
            sent = self.client.post(path, headers=HEADERS, json={'result_id': result, 'decision': 'ACCEPTED'})
        self.assertEqual(sent.status_code, 200, sent.json)
        self.assertEqual(self.now()[0]['hold']['who'], 'dispatcher')
        self.tick()
        shown, _ = self.now()
        self.assertEqual([s['text'] for s in shown['stops'][-3:]], ['Una persona aceptó el resultado', 'Autorizó la entrega directa', 'Tarea entregada'])

    def test_verified_evidence_is_approved_and_the_dispatcher_only_authorizes(self):
        job = self.reviewed('VERIFIED')
        self.decide(job, 'APPROVED', [])
        self.assertEqual(self.now()[0]['hold']['who'], 'dispatcher')
        self.tick()
        shown, _ = self.now()
        self.assertEqual(rooms(shown['stops'])[-3:], ['revision', 'dispatcher', 'entregas'])
        self.assertEqual((shown['state'], shown['hold']['who']), ('READY_FOR_DELIVERY', 'nobody'))

    def test_correction_and_rejection_by_a_person(self):
        job = self.reviewed()
        self.decide(job, 'CORRECTION_REQUIRED', ['FALTAN_DATOS'])
        shown, totals = self.now()
        self.assertEqual((shown['state'], shown['hold']['title'], totals['reviewing']), ('CORRECTION_REQUIRED', 'Necesita una corrección', 1))
        self.tick()
        self.assertEqual(self.now()[0]['state'], 'CORRECTION_REQUIRED')  # No se repite sola.
        other = self.reviewed()
        self.decide(other, 'REJECTED', ['NO_SIRVE'])
        shown = next(x for x in self.look()['jobs'] if x['id'] == other)
        self.assertEqual((rooms(shown['stops'])[-2:], shown['stops'][-1]['reason']), (['revision', 'incidencias'], 'NO_SIRVE'))

    def part(self, decision='ACCEPT', **options):
        snapshot = {'business_operation_id': 35, 'manager_latest_decision': {'decision': decision, 'reason': 'X'}}
        return self.reviewed(tool='dpia.business.image', snapshot=snapshot, **options)

    def test_the_dispatcher_delivers_the_parts_of_a_business_to_b2b(self):
        # Un borrador que figura para revisar también se entrega: se revisa en B2B.
        job = self.part(assessment={'review_required': True, 'classification_reason': 'Borrador'})
        shown, _ = self.now()
        self.assertEqual((shown['state'], shown['hold']['who']), ('REVIEWING', 'dispatcher'))
        with patch('agent_engine.product_reconciliation.service.reconcile_delivered') as news:
            self.tick()
            news.assert_not_called()  # No es una novedad de productos.
        shown, totals = self.now()
        self.assertEqual((shown['state'], shown['hold'], totals['reviewing'], totals['delivered']), ('DELIVERED', None, 0, 1))
        self.assertEqual([(s['room'], s['text']) for s in shown['stops'][-3:]], [('revision', 'Comprueba si se puede entregar'),
            ('dispatcher', 'Autorizó la entrega directa'), ('entregas', 'Entregada a DPIA B2B')])
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(m.deliveries.c.state).where(m.deliveries.c.job_id == job)).scalars().all(), ['DELIVERED'])
        self.tick()  # Otra vuelta no la entrega dos veces.
        with patch('agent_engine.repository.now_utc', lambda: now_utc() + timedelta(seconds=5)):
            self.assertEqual(self.client.get(f'/api/agents/v1/jobs/{job}/result').status_code, 200)
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(func.count()).select_from(m.deliveries)).scalar(), 1)

    def test_a_delivered_budget_keeps_its_readable_result(self):
        from agent_engine.repository import ReadRepository
        from agent_engine.result_channels import project
        job = self.reviewed(tool='mcp.budget', snapshot={'business_operation_id': 18, 'business_budget': {'verified': {'publication_id': 1521, 'productos': 2, 'moneda': 'MXN'}},
                                                         'manager_latest_decision': {'decision': 'ACCEPT', 'reason': 'BUSINESS_BUDGET_PERSISTED'}})
        self.tick()
        with self.engine.connect() as conn, patch('agent_engine.repository.now_utc', lambda: now_utc() + timedelta(seconds=5)):
            repo = ReadRepository(conn, Principal(99, 'SESSION', '99', SCOPES, True, frozenset()))
            shown = project(conn, repo, repo.job(job))
        self.assertEqual((shown['job_status'], shown['delivery_kind']), ('DELIVERED', 'INFORMATIONAL'))
        self.assertIn('Presupuesto guardado en Business para la publicación 1521', shown['result']['summary'])

    def test_a_business_part_that_was_not_accepted_or_is_damaged_is_not_delivered(self):
        refused, damaged, rejected, good = self.part('REJECT'), self.part(), self.part(), self.part()
        with self.engine.begin() as conn:
            conn.execute(update(m.tasks).where(m.tasks.c.job_id == damaged).values(output={'roto': True}))
            row = conn.execute(select(m.jobs.c.configuration_snapshot).where(m.jobs.c.id == damaged)).scalar_one()
            conn.execute(update(m.jobs).where(m.jobs.c.id == damaged).values(configuration_snapshot={**row, 'canonical_result_version': 1}))
            row = conn.execute(select(m.jobs.c.configuration_snapshot).where(m.jobs.c.id == rejected)).scalar_one()
            result = row['result_assessment']['result_id']
            conn.execute(update(m.jobs).where(m.jobs.c.id == rejected).values(configuration_snapshot={**row, 'result_reviews': {
                result: {'result_id': result, 'decision': 'REJECTED', 'reason': '', 'reviewed_at': '2026-12-22T10:00:00Z', 'reviewed_by': '99'}}}))
        self.tick()
        states = {x['id']: x['state'] for x in self.look()['jobs']}
        self.assertEqual([states[x] for x in (refused, damaged, rejected, good)], ['REVIEWING', 'REVIEWING', 'REVIEWING', 'DELIVERED'])

    def test_tasks_without_automatic_delivery_say_so(self):
        manual = self.reviewed(tool='openai.analysis')
        later = self.reviewed(deliver_not_before=now_utc() + timedelta(hours=1))
        self.tick()
        held = {x['id']: (x['state'], x['hold']['who'], x['hold']['title']) for x in self.look()['jobs']}
        self.assertEqual(held[manual], ('REVIEWING', 'nobody', 'Terminó, sin entrega automática'))
        self.assertEqual(held[later], ('REVIEWING', 'dispatcher', 'Espera la entrega'))

    def test_only_the_owner_sees_the_task(self):
        job = self.submit()
        other = self.client_for(98)
        self.assertEqual([x['id'] for x in self.look()['jobs']], [job])
        mine = self.look(other)
        self.assertEqual((mine['jobs'], mine['totals']['waiting']), ([], 0))
        # Tampoco por la respuesta compartida: primero el dueño, después el otro, sin vaciarla.
        self.client.get(URL)
        self.assertEqual(other.get(URL).json['jobs'], [])

    def test_access_is_checked_on_every_request(self):
        self.assertEqual(self.app.test_client().get(URL).status_code, 401)
        self.assertEqual(self.client_for(97).get(URL).status_code, 401)
        self.assertEqual(self.client.get(URL).status_code, 200)
        with self.engine.begin() as conn:
            conn.execute(text('UPDATE usuarios SET activo=0 WHERE id=99'))
        self.assertEqual(self.client.get(URL).status_code, 401)
        self.assertEqual(self.client_for(98).get(URL, query_string={'owner_id': 99}).status_code, 400)

    def test_api_clients_cannot_read_the_office(self):
        principal = SimpleNamespace(kind='API_CLIENT', owner_id=99, require=lambda scope: None)
        with patch.object(office, 'authenticate', return_value=principal):
            self.assertEqual(self.client.get(URL).status_code, 403)

    def test_only_reads_and_shares_the_answer(self):
        self.submit()
        self.look()
        statements = []
        listener = lambda conn, cursor, statement, *rest: statements.append(statement.lstrip().split()[0].upper())
        event.listen(self.engine, 'before_cursor_execute', listener)
        self.addCleanup(event.remove, self.engine, 'before_cursor_execute', listener)
        first = self.client.get(URL).json
        self.assertEqual(statements, ['SELECT'])  # Solo el permiso: los datos ya estaban.
        again = self.client.get(URL, query_string={'version': first['version']}).json
        self.assertTrue(again['unchanged'])
        self.assertNotIn('jobs', again)
        self.look()
        self.assertEqual(set(statements), {'SELECT'})
        self.assertLessEqual(len(statements), 15)

    def test_polling_does_not_fill_the_activity_table(self):
        remote = {'REMOTE_ADDR': '203.0.113.9'}
        self.client.get(URL, environ_base=remote)
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(func.count()).select_from(Logs.__table__)
                .where(Logs.__table__.c.path == URL)).scalar(), 0)
        self.client.get('/oficina', environ_base=remote)
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(func.count()).select_from(Logs.__table__)
                .where(Logs.__table__.c.path == '/oficina')).scalar(), 1)

    def test_old_finished_tasks_leave_and_worker_connection_is_real(self):
        job = self.submit()
        self.assertFalse(self.look()['workers']['video'])
        with self.engine.begin() as conn:
            conn.execute(update(m.jobs).where(m.jobs.c.id == job).values(state='FAILED', finished_at=now_utc() - timedelta(hours=25)))
            conn.execute(m.workers.insert().values(id='v', capabilities=['video'], reported_state='AVAILABLE', heartbeat_at=now_utc()))
            conn.execute(m.workers.insert().values(id='viejo', capabilities=['image'], reported_state='AVAILABLE',
                                                   heartbeat_at=now_utc() - timedelta(minutes=5)))
        data = self.look()
        self.assertEqual((data['jobs'], data['totals']['failed']), ([], 0))
        self.assertEqual(data['workers'], {'busca': False, 'imagen': False, 'video': True, 'publica': False})

    def test_names_come_from_the_users_own_configured_task(self):
        job = self.submit()
        with self.engine.begin() as conn:
            conn.execute(agentes.insert().values(id=7, usuario_id=99))
            conn.execute(tareas.insert().values(id=5, agente_id=7, tipo='PRECIOS', nombre='Precios de harina'))
            conn.execute(update(m.jobs).where(m.jobs.c.id == job).values(legacy_task_id=5))
        self.assertEqual(self.look()['jobs'][0]['label'], 'Precios de harina')
        with self.engine.begin() as conn:
            conn.execute(update(agentes).values(usuario_id=98))
        self.assertEqual(self.look()['jobs'][0]['label'], 'Verificar el circuito')

    def video(self, owner=99, enabled=True):
        with self.engine.begin() as conn:
            conn.execute(agentes.insert().values(id=7, usuario_id=owner, zona_horaria='UTC'))
            conn.execute(tareas.insert().values(id=5, agente_id=7, tipo='VIDEO_GENERAR', nombre='Video del menú',
                                                habilitada=enabled, parametros={}))
            conn.execute(update(m.agents).where(m.agents.c.id == self.agent).values(legacy_agent_id=7))

    def test_operations_list_only_what_the_user_can_start(self):
        self.video()
        with self.engine.begin() as conn:
            conn.execute(integration_models.integrations.insert().values(id='dpia-scraper', config={}, enabled=True,
                credential_ciphertext='x', revision=1, diagnostic={}, updated_at=now_utc()))
        with patch('agent_engine.owner_identity.owner_email', return_value='yo@example.com'):
            data = self.client.get(URL + '/operations').json
            self.assertEqual([(a['id'], a['name'], a['limits']) for a in data['agents']], [(self.agent, 'yo@example.com', LIMITS)])
            self.assertEqual((data['agents'][0]['scraping'], data['agents'][0]['planning']), (True, False))
            self.assertEqual(data['videos'], [{'id': 5, 'name': 'Video del menú'}])
            self.assertIn('Argentina', data['countries'])
            state = {x['id']: (x['room'], x['enabled']) for x in data['tools']}
            self.assertEqual((state['dpia.amazon.search'], state['openai.analysis'], state['dpia.video.produce']),
                             (('busca', True), ('busca', False), ('video', None)))
            self.assertFalse(office.HIDDEN_TOOLS & set(state))
            other = self.client_for(98).get(URL + '/operations').json
            self.assertEqual((other['agents'], other['videos']), ([], []))
        self.assertEqual(self.app.test_client().get(URL + '/operations').status_code, 401)

    def test_running_a_video_reuses_the_existing_rules_for_its_owner(self):
        self.video()
        url, body = URL + '/videos/5/run', {'request_id': str(uuid4())}
        answer = {'schedule': {'id': 's1'}, 'replayed': False}
        with patch('agent_engine.immediate_tasks.schedule_now', return_value=answer) as run:
            self.assertEqual(self.client.post(url, json=body).status_code, 403)  # Falta la cabecera de la página.
            self.assertEqual(self.client_for(98).post(url, json=body, headers=HEADERS).status_code, 404)
            self.assertEqual(self.client.post(url, json={**body, 'owner_id': 98}, headers=HEADERS).status_code, 400)
            run.assert_not_called()
            sent = self.client.post(url, json=body, headers=HEADERS)
            self.assertEqual((sent.status_code, sent.json['schedule_id']), (202, 's1'))
            self.assertEqual(run.call_args.args[1], {'operation': 'run_existing_task_now', 'owner_id': 99,
                                                     'source_agent_id': 7, 'task_id': 5, **body})

    def test_a_refused_video_leaves_nothing_behind(self):
        self.video(enabled=False)
        sent = self.client.post(URL + '/videos/5/run', json={'request_id': str(uuid4())}, headers=HEADERS)
        self.assertEqual((sent.status_code, sent.json['error']), (404, 'task_not_found'))
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(func.count()).select_from(m.schedules)).scalar(), 0)

    def test_page_has_no_data_and_a_strict_policy(self):
        page = self.app.test_client().get('/oficina')
        self.assertEqual(page.status_code, 200)
        self.assertIn("script-src 'self'", page.headers['Content-Security-Policy'])
        self.assertNotIn('<script>', page.get_data(as_text=True))
        self.assertNotIn(' style="', page.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
