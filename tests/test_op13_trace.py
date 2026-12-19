"""Operation 13 traceability button: read-only report served to the result modal.

Disposable SQLite with synthetic task outputs. No provider, MCP peer or network.
"""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import create_engine, func, select, text

from agent_engine import init_app, models as m
from agent_engine.auth import now_utc
from agent_engine.business_progress import ACTOR, RELATIONSHIPS
from agent_engine.execution_manager import ExecutionManager
from agent_engine.result_assessment import classification

API = '/api/agents/v1'
HEADERS = {'X-DPIA-Action': 'manage-agents', 'Origin': 'http://localhost'}
LIMITS = {'max_tool_calls': 12, 'max_output_tokens': 4000, 'max_duration_seconds': 300, 'max_corrections': 0}
SECRET_SUPPLIER = 'Molino Confidencial SA'
STATIC = Path(__file__).resolve().parent.parent / 'src' / 'static'
TABLES = (m.jobs, m.tasks, m.attempts, m.events, m.results, m.schedules)


class OperationThirteenTrace(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOL, roll VARCHAR(30))'))
            conn.execute(text("INSERT INTO usuarios VALUES (99,1,'admin'),(98,1,'admin')"))
        m.metadata.create_all(self.engine)
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY='test-session-only',
                               AGENTS_INTEGRATION_MASTER_KEY=Fernet.generate_key().decode())
        self.app.extensions['agent_engine_engine'] = self.engine
        init_app(self.app)
        for target in ('pymysql.connections.Connection.connect', 'requests.sessions.Session.request'):
            guard = patch(target, side_effect=AssertionError('External I/O forbidden'))
            guard.start()
            self.addCleanup(guard.stop)
        self.client = self.client_for(99)
        created = self.client.post(API + '/agents', headers=HEADERS, json={
            'name': 'Business agent', 'instructions': 'Use authorized evidence', 'timezone': 'UTC',
            'capabilities': ['openai.analysis'], 'limits': LIMITS})
        self.assertEqual(created.status_code, 201, created.json)
        self.agent = created.json['agent']

    def client_for(self, owner):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session['user_id'] = owner
        return client

    def schedule(self, conn, definition):
        schedule_id = str(uuid4())
        base = {'author': {'actor_id': ACTOR}, 'request': {'skill_id': ACTOR, 'objective': 'Empanadas GDL'}}
        conn.execute(m.schedules.insert().values(id=schedule_id, owner_id=99, agent_id=self.agent['id'],
            timezone='UTC', definition={**base, **definition}, enabled=False, revision=1, created_at=now_utc()))
        return schedule_id

    def job(self, conn, schedule_id, state, snapshot, error_code=None):
        job_id, now = str(uuid4()), now_utc()
        conn.execute(m.jobs.insert().values(id=job_id, owner_id=99, agent_id=self.agent['id'], schedule_id=schedule_id,
            idempotency_key=job_id, request_hash='x' * 64, correlation_id=job_id, state=state, revision=1,
            agent_revision=1, request_snapshot={'objective': 'Relacionar productos', 'limits': LIMITS},
            configuration_snapshot=snapshot, priority=0, progress=0, error_code=error_code,
            started_at=now, finished_at=now, created_at=now, updated_at=now))
        return job_id

    def task(self, conn, job_id, position, label, tool, summary, provider='business-mcp', parameters=None):
        task_id = str(uuid4())
        conn.execute(m.tasks.insert().values(id=task_id, owner_id=99, job_id=job_id, position=position,
            tool_id=tool, state='COMPLETED', input_snapshot={'business_step': label, 'tool': tool,
                                                             'parameters': parameters or {'publicacion_id': 1521}},
            output={'summary': json.dumps(summary)}, attempt_count=1))
        conn.execute(m.attempts.insert().values(id=str(uuid4()), owner_id=99, task_id=task_id, number=1,
            worker_id='w', lease_token=str(uuid4()), provider_id=provider, state='SUCCEEDED',
            started_at=now_utc(), finished_at=now_utc()))
        return task_id

    def business_tables(self, operations=()):
        """Business tables on the same database Agents already uses."""
        with self.engine.begin() as conn:
            for ddl in ('micrositio_perfil(publicacion_id INTEGER, slug TEXT)',
                        'micrositio_catalogo_elemento(id INTEGER, publicacion_id INTEGER, nombre TEXT, estado TEXT)',
                        'recurso_comercial(id INTEGER, publicacion_id INTEGER, nombre TEXT, unidad_medida TEXT, activo BOOL, created_at DATETIME, updated_at DATETIME)',
                        'recurso_proveedor(id INTEGER, recurso_id INTEGER, comercio_id INTEGER, precio_actual NUMERIC, moneda TEXT, activo BOOL, created_at DATETIME, updated_at DATETIME)',
                        'comercios(id INTEGER, nombre TEXT)',
                        'producto_recurso(id INTEGER, publicacion_id INTEGER, catalogo_elemento_id INTEGER, recurso_id INTEGER, cantidad NUMERIC, porcentaje_merma NUMERIC, activo BOOL, created_at DATETIME, updated_at DATETIME)',
                        'producto_costo_historial(id INTEGER, catalogo_elemento_id INTEGER, costo_anterior NUMERIC, costo_nuevo NUMERIC, moneda TEXT, agents_execution_id TEXT, clave_idempotencia TEXT, created_at DATETIME)',
                        'recurso_precio_historial(id INTEGER, recurso_proveedor_id INTEGER, precio_anterior NUMERIC, precio_nuevo NUMERIC, moneda TEXT, agents_execution_id TEXT, clave_idempotencia TEXT, created_at DATETIME)',
                        'operacion_comercial(id INTEGER, publicacion_id INTEGER, tipo TEXT, clave_idempotencia TEXT, resultado TEXT, created_at DATETIME)'):
                conn.execute(text('CREATE TABLE ' + ddl))
            conn.execute(text("INSERT INTO micrositio_perfil VALUES (1521,'empanadas-del-horno-gdl')"))
            conn.execute(text("INSERT INTO micrositio_catalogo_elemento VALUES (100,1521,'Empanada','activo')"))
            conn.execute(text("INSERT INTO recurso_comercial VALUES (1,1521,'Harina','kg',1,:t,:t)"), {'t': now_utc()})
            conn.execute(text("INSERT INTO comercios VALUES (5,'Molino GDL')"))
            conn.execute(text("INSERT INTO recurso_proveedor VALUES (7,1,5,20,'MXN',1,:t,:t)"), {'t': now_utc()})
            conn.execute(text("INSERT INTO producto_recurso VALUES (1,1521,100,1,0.25,0,1,:t,:t)"), {'t': now_utc()})
            for index, key in enumerate(operations, start=1):
                conn.execute(text("INSERT INTO operacion_comercial VALUES (:i,1521,'inicializacion',:k,'{\"estado\": \"completado\"}',:t)"),
                             {'i': index, 'k': key, 't': now_utc()})

    def trace(self, job_id, client=None, status=200):
        response = (client or self.client).get('/workspace/executions/' + job_id + '/trace', headers=HEADERS)
        self.assertEqual(response.status_code, status, response.json)
        return response.json.get('trace')

    def counts(self):
        with self.engine.connect() as conn:
            return {table.name: conn.execute(select(func.count()).select_from(table)).scalar() for table in TABLES}

    def accepted_without_write(self, historical=True):
        """Verified ACCEPT where every relationship already existed: initialize is skipped."""
        payload = {'publicacion_id': 1521, 'datos': {'clave_idempotencia': 'agents-op13-k1',
            'recursos': [{'referencia': 'r1', 'nombre': 'Harina', 'unidad_medida': 'kg',
                          'proveedores': [{'comercio_id': 5, 'precio': '20', 'moneda': 'MXN'}]}],
            'productos': [{'catalogo_elemento_id': 100,
                           'recursos': [{'referencia': 'r1', 'cantidad': '0.2', 'porcentaje_merma': '0'}]}]}}
        workflow = {'active': True, 'publication_id': 1521, 'products': [{'id': 100, 'nombre': 'Empanada'}],
                    'tools': {'business_list_resources': 'mcp.res', 'business_get_composition': 'mcp.comp',
                              'business_costs': 'mcp.costs', 'business_list_suppliers': 'mcp.sup',
                              'business_initialize': 'mcp.init'},
                    'draft': {'recursos': []}, 'payload': payload, 'coverage': {'cobertura': '0.85', 'confirmados': 17,
                                                                               'total': 20},
                    'pending': ['Queso: sin precio confirmado'], 'write_confirmed': True, 'no_write_required': True,
                    'verified': {'publication_id': 1521, 'product_ids': [100], 'resource_ids': [1]}}
        with self.engine.begin() as conn:
            root = self.schedule(conn, {})
            child = self.schedule(conn, {'business_content_parent': root, 'business_operation_id': RELATIONSHIPS})
            older = self.job(conn, child, 'FAILED', {'business_relationships': {'publication_id': 1521}},
                             error_code='business_relationships_pending')
            job_id = self.job(conn, child, 'REVIEWING', {})
            self.task(conn, job_id, 0, 'draft', 'openai.analysis', {'recursos': []}, 'openai')
            self.task(conn, job_id, 1, 'resources_after', 'mcp.res',
                      {'result': [{'id': 1, 'nombre': 'Harina', 'unidad_medida': 'kg', 'activo': True,
                                   'publicacion_id': 1521}]})
            self.task(conn, job_id, 2, 'composition:100', 'mcp.comp',
                      {'producto_id': 100, 'publicacion_id': 1521, 'recursos': [
                          {'recurso_id': 1, 'cantidad': '0.25', 'porcentaje_merma': '0', 'activo': True,
                           'recurso_activo': True}]})
            self.task(conn, job_id, 3, 'costs_after', 'mcp.costs',
                      [{'producto_id': 100, 'costo_total': '5.00', 'estado_calculo': 'calculado'}])
            last = self.task(conn, job_id, 4, 'supplier_after:1', 'mcp.sup',
                             [{'id': 7, 'recurso_id': 1, 'comercio_id': 5, 'precio_actual': '20', 'moneda': 'MXN',
                               'activo': True}], parameters={'publicacion_id': 1521, 'recurso_id': 1})
            snapshot = {'business_relationships': workflow,
                        'manager_latest_decision': {'task_id': last, 'decision': 'ACCEPT',
                                                    'reason': 'BUSINESS_RELATIONSHIPS_PERSISTED'}}
            # Stored before the fix, or produced by the real (fixed) classifier.
            snapshot['result_assessment'] = ({'result_classification': 'INSUFFICIENT_EVIDENCE', 'manager_decision': 'ACCEPT',
                'reason_code': 'BUSINESS_RELATIONSHIPS_PERSISTED', 'review_required': True, 'requirements_pending': [],
                'requirements_satisfied': [], 'classification_reason': 'No hay una evaluación suficiente del cumplimiento del objetivo.',
                'result_id': 'res-1'} if historical else {**classification({'configuration_snapshot': snapshot}, {'items': []}),
                                                       'result_id': 'res-1'})
            conn.execute(m.results.insert().values(id='res-1', owner_id=99, job_id=job_id, version=1,
                schema_version='agents.result.v1', evidence_status='UNVERIFIED', created_at=now_utc(),
                payload={'schema_version': 'agents.result.v1', 'summary': '[]', 'findings': [], 'sources': [],
                         'warnings': ['Respuesta de una herramienta MCP autorizada; costos no informados por el proveedor.']}))
            conn.execute(m.jobs.update().where(m.jobs.c.id == job_id).values(configuration_snapshot=snapshot))
        return older, job_id

    def test_historical_insufficient_evidence_is_shown_corrected_and_write_skip_reported(self):
        older, job_id = self.accepted_without_write()
        before = self.counts()
        trace = self.trace(job_id)
        self.assertEqual(self.counts(), before)  # read-only

        agents = trace['agents']
        self.assertEqual((agents['decision_manager'], agents['motivo_decision']),
                         ('ACCEPT', 'BUSINESS_RELATIONSHIPS_PERSISTED'))
        self.assertEqual(agents['clasificacion_guardada'], 'INSUFFICIENT_EVIDENCE')
        self.assertEqual(agents['clasificacion_mostrada'], 'SATISFIED')
        self.assertIn('antes de la corrección', agents['nota_clasificacion'])
        self.assertEqual(agents['cobertura']['confirmados'], 17)
        self.assertIsNone(trace['flujo_interrumpido_en'])
        self.assertTrue(all(stage['ok'] for stage in trace['etapas']))

        self.assertTrue(trace['business_mcp']['business_initialize'].startswith('Omitido'))
        self.assertEqual([step['herramienta'] for step in trace['dispatcher']],
                         ['openai.analysis', 'business_list_resources', 'business_get_composition',
                          'business_costs', 'business_list_suppliers'])

        readback = trace['lectura_business']
        self.assertTrue(readback['disponible'])
        self.assertEqual(readback['insumos_activos_leidos'], 1)
        self.assertEqual(len(readback['discrepancias']), 1)
        self.assertIn('Cantidad o merma distinta', readback['discrepancias'][0])
        self.assertTrue(trace['vista_business']['es_esta_ejecucion'])
        self.assertEqual([run['id'] for run in trace['ejecuciones']], [older, job_id])
        self.assertEqual(trace['identificadores']['clave_idempotencia'], 'agents-op13-k1')
        self.assertEqual(trace['identificadores']['publicacion_id'], 1521)

    def test_rejected_draft_values_are_never_served(self):
        workflow = {'active': True, 'publication_id': 9, 'products': [{'id': 5, 'nombre': 'Pan'}],
                    'tools': {}, 'supplier_evidence': ''}
        with self.engine.begin() as conn:
            root = self.schedule(conn, {})
            child = self.schedule(conn, {'business_content_parent': root, 'business_operation_id': RELATIONSHIPS})
            job_id = self.job(conn, child, 'RUNNING', {'business_relationships': workflow})
            self.task(conn, job_id, 0, 'businesses', 'mcp.business.list', [{'publicacion_id': 9}])
            self.task(conn, job_id, 1, 'resources_before', 'mcp.business.resources', [])
            self.task(conn, job_id, 2, 'costs_before', 'mcp.business.costs', [{'producto_id': 5, 'nombre': 'Pan'}])
            draft = {'recursos': [{'nombre': 'Harina', 'tipo': 'otro', 'unidad_medida': 'kg', 'comercio_id': 3,
                                   'proveedor': SECRET_SUPPLIER, 'precio': '1.50', 'moneda': 'US$',
                                   'evidencia_precio': ''}], 'productos': [], 'pendientes': []}
            draft_id = self.task(conn, job_id, 3, 'draft', 'openai.analysis', draft, 'openai')
            job = conn.execute(select(m.jobs).where(m.jobs.c.id == job_id)).mappings().one()
            task = conn.execute(select(m.tasks).where(m.tasks.c.id == draft_id)).mappings().one()
            box = Mock()
            box.now.return_value = now_utc()
            ExecutionManager(conn, Mock()).advance(box, conn, job, task, task['output'])
        trace = self.trace(job_id)
        self.assertNotIn(SECRET_SUPPLIER, json.dumps(trace, ensure_ascii=False))
        self.assertIn('No se muestra', trace['agents']['borrador'])
        self.assertIsNone(trace['dispatcher'][3]['respuesta'])
        self.assertEqual(trace['agents']['diagnostico_fallo']['code'], 'business_relationships_invalid_plan')
        self.assertEqual(trace['flujo_interrumpido_en'], 'Agents: payload con cobertura suficiente')
        self.assertTrue(trace['business_mcp']['business_initialize'].startswith('No alcanzado'))

    def test_access_and_method_limits(self):
        _, job_id = self.accepted_without_write()
        with self.engine.begin() as conn:
            other = self.job(conn, self.schedule(conn, {}), 'DELIVERED', {})
        self.assertEqual(self.client.get('/workspace/executions/' + other + '/trace', headers=HEADERS).status_code, 409)
        self.assertEqual(self.client_for(98).get('/workspace/executions/' + job_id + '/trace',
                                                 headers=HEADERS).status_code, 404)
        self.assertEqual(self.client.post('/workspace/executions/' + job_id + '/trace', headers=HEADERS,
                                          json={}).status_code, 405)

    def test_modal_offers_trace_button_for_operation_13(self):
        script = (STATIC / 'agents-workspace.js').read_text(encoding='utf-8')
        self.assertIn("data.business.operation_id===13", script)
        self.assertIn("'Actualizar trazabilidad'", script)
        self.assertIn('run.onclick()', script)  # loads by itself when the modal opens
        self.assertIn("'Base de Business ahora'", script)
        self.assertIn("'/trace'", script)
        self.assertIn('function traceView(trace)', script)
        self.assertIn('.trace-table', (STATIC / 'agents-workspace.css').read_text(encoding='utf-8'))

    def test_live_business_read_uses_existing_connection_and_proves_the_write(self):
        self.business_tables(operations=['agents-op13-k1'])
        _, job_id = self.accepted_without_write()
        before = self.counts()
        trace = self.trace(job_id)
        self.assertEqual(self.counts(), before)
        live = trace['base_business']
        self.assertNotIn('error', live)
        self.assertEqual(live['micrositio'][0]['slug'], 'empanadas-del-horno-gdl')
        self.assertTrue(live['prueba_escritura']['escritura_confirmada_en_base'])
        self.assertEqual(live['estado_actual'], {'productos': 1, 'insumos_activos': 1, 'proveedores_activos': 1,
                                                 'lineas_receta_activas': 1})
        self.assertEqual(len(live['cambios_en_ventana']['insumos']), 1)
        self.assertEqual(live['proveedores'][0]['comercio'], 'Molino GDL')

    def test_invoked_write_without_business_record_is_flagged(self):
        self.business_tables(operations=[])
        _, job_id = self.accepted_without_write()
        with self.engine.begin() as conn:
            snap = conn.execute(select(m.jobs.c.configuration_snapshot).where(m.jobs.c.id == job_id)).scalar()
            snap['business_relationships'] = {**snap['business_relationships'], 'no_write_required': False}
            conn.execute(m.jobs.update().where(m.jobs.c.id == job_id).values(configuration_snapshot=snap))
            self.task(conn, job_id, 5, 'initialize', 'mcp.init', {'estado': 'completado', 'publicacion_id': 1521})
        trace = self.trace(job_id)
        self.assertTrue(trace['business_mcp']['business_initialize'].startswith('Ejecutado'))
        self.assertFalse(trace['base_business']['prueba_escritura']['escritura_confirmada_en_base'])
        self.assertTrue(any('operacion_comercial' in err['detalle'] for err in trace['errores']))
        self.assertEqual(trace['flujo_interrumpido_en'], 'Base de datos: escritura comprobada en Business')

    def test_missing_business_tables_are_reported_not_fatal(self):
        _, job_id = self.accepted_without_write()
        trace = self.trace(job_id)
        self.assertIn('error', trace['base_business'])
        self.assertTrue(any(err['servicio'] == 'Base de datos' and 'No se pudo leer' in err['detalle']
                            for err in trace['errores']))


class OperationThirteenTraceLog(OperationThirteenTrace):
    """Append-only log: MCP request/response/error, Manager decision and classification."""

    def handler_call(self, result=None, error=None, label='initialize'):
        from unittest.mock import MagicMock
        from agent_engine.mcp_runtime import MCPHandler
        context, factory = MagicMock(), MagicMock()
        job = {'id': 'job-log', 'owner_id': 99, 'correlation_id': 'corr-log', 'deadline_at': None, 'agent_id': 'a',
               'configuration_snapshot': {'mcp_tools': {'fixture': {'enabled': True}},
                                          'business_relationships': {'active': True}}}
        context.lease.tool_id, context.lease.task_id = 'fixture', 'task-log'
        context.box._owned.return_value = job, {'input_snapshot': {'business_step': label}}
        parameters = {'publicacion_id': 1521, 'datos': {'clave_idempotencia': 'agents-op13-log', 'recursos': []}}

        def call(name, params, before_call):
            before_call()
            if error:
                raise error
            return {'isError': False, 'content': [{'type': 'text', 'text': json.dumps(result)}]}

        factory.return_value.initialize.return_value.call.side_effect = call
        with patch('agent_engine.mcp_runtime.require_tool',
                   return_value=({'timeout_seconds': 5, 'revision': 1}, {'tool_name': 'business_initialize', 'id': 't'}, None)), \
                patch('agent_engine.mcp_runtime.MCPRepository'):
            handler = MCPHandler(self.engine, {}, client_factory=factory)
            handler.service = MagicMock()
            handler.service.credential.return_value = 'fixture-secret'
            return handler(context, parameters)

    def lines(self, job_id):
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(select(m.trace_log).where(m.trace_log.c.job_id == job_id)
                                                      .order_by(m.trace_log.c.created_at, m.trace_log.c.id)).mappings()]

    def test_mcp_write_logs_request_and_response_with_idempotency_key(self):
        self.handler_call(result={'estado': 'completado', 'publicacion_id': 1521})
        rows = self.lines('job-log')
        self.assertEqual([row['phase'] for row in rows], ['REQUEST', 'RESPONSE'])
        self.assertTrue(all(row['clave_idempotencia'] == 'agents-op13-log' and row['tool_name'] == 'business_initialize'
                            and row['correlation_id'] == 'corr-log' and row['task_id'] == 'task-log' for row in rows))
        self.assertEqual(rows[0]['mcp_execution_id'], rows[1]['mcp_execution_id'])
        self.assertEqual(rows[0]['detail']['parametros']['publicacion_id'], 1521)
        self.assertEqual(rows[1]['detail']['respuesta']['estado'], 'completado')
        self.assertEqual(len(rows[1]['digest']), 64)
        self.assertNotIn('fixture-secret', json.dumps([row['detail'] for row in rows]))

    def test_mcp_failure_is_logged_and_still_raised(self):
        from agent_engine.errors import EngineError
        with self.assertRaises(EngineError):
            self.handler_call(error=EngineError('mcp_timeout', 504))
        rows = self.lines('job-log')
        self.assertEqual([row['phase'] for row in rows], ['REQUEST', 'ERROR'])
        self.assertEqual(rows[1]['status'], 'mcp_timeout')
        self.assertTrue(rows[1]['detail']['enviado'])

    def test_missing_table_never_breaks_the_call_and_view_says_so(self):
        with self.engine.begin() as conn:
            conn.execute(text('DROP TABLE ae_trace_log'))
        output = self.handler_call(result={'estado': 'completado', 'publicacion_id': 1521})
        self.assertIn('completado', output['summary'])
        _, job_id = self.accepted_without_write()
        registro = self.trace(job_id)['registro']
        self.assertFalse(registro['disponible'])
        self.assertIn('ae_trace_log', registro['nota'])

    def test_manager_decision_and_classification_are_logged_and_served(self):
        from agent_engine.result_assessment import persist
        self.test_rejected_draft_values_are_never_served()
        with self.engine.connect() as conn:
            job_id = conn.execute(select(m.jobs.c.id).where(m.jobs.c.state == 'FAILED')
                                  .order_by(m.jobs.c.created_at.desc())).scalars().first()
        decision = [row for row in self.lines(job_id) if row['phase'] == 'DECISION']
        self.assertEqual(len(decision), 1)
        self.assertEqual((decision[0]['step'], decision[0]['status']), ('draft', 'REJECT'))
        self.assertEqual(decision[0]['detail']['fallo'], 'business_relationships_invalid_plan')
        self.assertNotIn(SECRET_SUPPLIER, json.dumps(decision[0]['detail'], ensure_ascii=False))
        _, accepted = self.accepted_without_write()
        with self.engine.begin() as conn:
            job = conn.execute(select(m.jobs).where(m.jobs.c.id == accepted)).mappings().one()
            persist(conn, job, 'res-1', {'items': []})
        classified = [row for row in self.lines(accepted) if row['phase'] == 'CLASSIFICATION']
        self.assertEqual(classified[0]['status'], 'SATISFIED')
        self.assertEqual(classified[0]['detail']['reason_code'], 'BUSINESS_RELATIONSHIPS_PERSISTED')
        served = self.trace(accepted)['registro']
        self.assertTrue(served['disponible'])
        self.assertEqual([line['phase'] for line in served['lineas']], ['CLASSIFICATION'])


class OperationThirteenPresentation(OperationThirteenTrace):
    """Fixed classification, readable result, retries and what B2B receives."""

    def assessment(self, job_id):
        response = self.client.get('/workspace/executions/' + job_id + '/assessment', headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json['assessment']

    def test_new_classification_is_satisfied_without_human_review(self):
        _, job_id = self.accepted_without_write(historical=False)
        data = self.assessment(job_id)
        self.assertEqual(data['result_classification'], 'SATISFIED')
        self.assertFalse(data['review_required'])
        self.assertEqual(data['review_status'], 'NOT_REQUIRED')
        self.assertIn('quedaron registradas en Business', data['classification_reason'])

    def test_historical_result_is_corrected_on_read_and_unblocks_delivery(self):
        from agent_engine.result_assessment import human_review_allows_delivery
        _, job_id = self.accepted_without_write(historical=True)
        data = self.assessment(job_id)
        self.assertEqual(data['result_classification'], 'SATISFIED')
        self.assertFalse(data['review_required'])
        with self.engine.connect() as conn:
            job = conn.execute(select(m.jobs).where(m.jobs.c.id == job_id)).mappings().one()
            stored = job['configuration_snapshot']['result_assessment']['result_classification']
        self.assertEqual(stored, 'INSUFFICIENT_EVIDENCE')  # nothing rewritten on read
        self.assertTrue(human_review_allows_delivery(job))

    def test_result_shows_verified_relationships_instead_of_raw_last_read(self):
        _, job_id = self.accepted_without_write()
        result = self.assessment(job_id)['result']
        self.assertNotEqual(result['summary'], '[]')
        self.assertIn('publicación 1521', result['summary'])
        self.assertIn('1 productos (100)', result['summary'])
        self.assertIn('Cobertura: 0.85', result['summary'])
        self.assertIn('Queso: sin precio confirmado', result['summary'])
        self.assertIn('agents-op13-k1', result['summary'])
        self.assertEqual(result['warnings'], [])

    def test_b2b_progress_receives_the_corrected_assessment(self):
        from agent_engine.business_progress import _project
        _, job_id = self.accepted_without_write()
        with self.engine.connect() as conn:
            child = conn.execute(select(m.jobs.c.schedule_id).where(m.jobs.c.id == job_id)).scalar()
            root_id = conn.execute(select(m.schedules.c.definition).where(m.schedules.c.id == child)).scalar()['business_content_parent']
            root = conn.execute(select(m.schedules).where(m.schedules.c.id == root_id)).mappings().one()
            plan = _project(conn, root)
        entry = plan['operations'][str(RELATIONSHIPS)]
        self.assertEqual(entry['assessment']['result_classification'], 'SATISFIED')
        self.assertEqual(entry['assessment']['manager_decision'], 'ACCEPT')
        self.assertEqual(entry['state'], 'COMPLETED')
        self.assertEqual(json.loads(entry['text'])['product_ids'], [100])
        self.assertEqual(plan['operations']['12']['state'], 'WAITING_DEPENDENCY')  # op 12 projected, no microsite yet
        script = (Path(__file__).resolve().parent.parent.parent / 'dpia-scraping-b2b' / 'src' / 'static' / 'intent-chat-gate.js')
        if script.exists():  # B2B renders SATISFIED with its own label
            self.assertIn("SATISFIED:'Objetivo satisfecho'", script.read_text(encoding='utf-8'))

    def test_retry_is_recognized_and_earlier_write_is_attributed(self):
        self.business_tables(operations=['agents-op13-k1'])
        first_job, job_id = self.accepted_without_write()
        with self.engine.begin() as conn:
            first_schedule = conn.execute(select(m.jobs.c.schedule_id).where(m.jobs.c.id == job_id)).scalar()
            root = conn.execute(select(m.schedules.c.definition).where(m.schedules.c.id == first_schedule)).scalar()['business_content_parent']
            # The earlier attempt on the same schedule ran the draft and the write.
            self.task(conn, first_job, 0, 'draft', 'openai.analysis', {'recursos': []}, 'openai')
            self.task(conn, first_job, 1, 'initialize', 'mcp.init', {'estado': 'completado', 'publicacion_id': 1521})
            # The retry lives on a new schedule under the same root, with the inherited payload.
            retry_schedule = self.schedule(conn, {'business_content_parent': root, 'business_operation_id': RELATIONSHIPS})
            conn.execute(m.jobs.update().where(m.jobs.c.id == job_id).values(schedule_id=retry_schedule))
            conn.execute(m.tasks.delete().where(m.tasks.c.job_id == job_id, m.tasks.c.input_snapshot['business_step'].as_string() == 'draft'))
            snap = conn.execute(select(m.jobs.c.configuration_snapshot).where(m.jobs.c.id == job_id)).scalar()
            workflow = dict(snap['business_relationships'])
            workflow.pop('draft'); workflow.pop('no_write_required')
            conn.execute(m.jobs.update().where(m.jobs.c.id == job_id).values(
                configuration_snapshot={**snap, 'business_relationships': workflow}))
        trace = self.trace(job_id)
        self.assertTrue(trace['reintento']['es_reintento'])
        self.assertEqual(trace['reintento']['borrador_en'], first_job)
        self.assertEqual(trace['reintento']['escritura_en'], first_job)
        self.assertIn('intento anterior', trace['business_mcp']['business_initialize'])
        self.assertTrue(trace['etapas'][0]['ok'])
        self.assertIsNone(trace['flujo_interrumpido_en'])
        self.assertFalse(any('no hay paso initialize' in err['detalle'] for err in trace['errores']))
        self.assertEqual([run['id'] for run in trace['ejecuciones']], [first_job, job_id])
        self.assertEqual([run['esta'] for run in trace['ejecuciones']], [False, True])
