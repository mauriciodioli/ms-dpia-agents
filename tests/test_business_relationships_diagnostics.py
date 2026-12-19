"""Operation 13 failure diagnostics: error -> persistence -> Agents API -> presentation.

Everything runs against disposable SQLite with synthetic task outputs. No
provider, MCP peer, payment integration or network is contacted.
"""
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import create_engine, select, text

from agent_engine import init_app, models as m
from agent_engine.auth import now_utc
from agent_engine.business_progress import ACTOR, RELATIONSHIPS, _project
from agent_engine.business_relationships import _path, build_payload
from agent_engine.errors import EngineError
from agent_engine.execution_manager import ExecutionManager

API = '/api/agents/v1'
HEADERS = {'X-DPIA-Action': 'manage-agents', 'Origin': 'http://localhost'}
LIMITS = {'max_tool_calls': 12, 'max_output_tokens': 4000, 'max_duration_seconds': 300, 'max_corrections': 0}
SECRET_SUPPLIER = 'Molino Confidencial SA'
SECRET_NOTE = 'nota privada del proveedor'
JS = Path(__file__).resolve().parent.parent / 'src' / 'static' / 'agents-workspace.js'


def valid_draft(**changes):
    draft = {'recursos': [], 'productos': [], 'pendientes': []}
    draft.update(changes)
    return draft


# --- build_payload: field/rule diagnostics without values -------------------

def test_invalid_proposal_reports_field_and_rule_without_leaking_value():
    proposal = {'recursos': [], 'productos': [], 'pendientes': ['private supplier note'],
                'unexpected_secret': 'never expose this'}
    with pytest.raises(EngineError) as raised:
        build_payload({'products': []}, proposal, {}, {}, [])
    error = raised.value
    assert error.code == 'business_relationships_invalid_plan'
    assert error.status == 422
    assert any(item['rule'] == 'additionalProperties' for item in error.details['validation_errors'])
    assert 'never expose this' not in str(error.details)
    assert 'private supplier note' not in str(error.details)


def test_invalid_nested_field_reports_json_path():
    proposal = valid_draft(productos=[{'catalogo_elemento_id': 'bad', 'recursos': []}])
    with pytest.raises(EngineError) as raised:
        build_payload({'products': []}, proposal, {}, {}, [])
    assert {'path': '/productos/0/catalogo_elemento_id', 'rule': 'type'} in raised.value.details['validation_errors']


def test_pattern_violation_reports_rule_but_not_value():
    proposal = valid_draft(recursos=[{'nombre': 'Harina', 'tipo': 'otro', 'unidad_medida': 'kg', 'comercio_id': 3,
                                      'proveedor': SECRET_SUPPLIER, 'precio': '1.50', 'moneda': 'US$',
                                      'evidencia_precio': ''}])
    with pytest.raises(EngineError) as raised:
        build_payload({'products': []}, proposal, {}, {}, [])
    assert raised.value.details['validation_errors'] == [{'path': '/recursos/0/moneda', 'rule': 'pattern'}]
    assert SECRET_SUPPLIER not in str(raised.value.details) and 'US$' not in str(raised.value.details)


def test_semantic_rejections_also_report_field_and_rule():
    unknown = valid_draft(productos=[{'catalogo_elemento_id': 77, 'recursos': []}])
    with pytest.raises(EngineError) as raised:
        build_payload({'products': [{'id': 5, 'nombre': 'Pan'}]}, unknown, {}, {}, [])
    assert raised.value.details['validation_errors'] == [
        {'path': '/productos/0/catalogo_elemento_id', 'rule': 'catalog_product_exists'}]
    resource = {'tipo': 'otro', 'unidad_medida': 'kg', 'comercio_id': 3, 'proveedor': 'P',
                'precio': '1', 'moneda': 'USD', 'evidencia_precio': ''}
    duplicated = valid_draft(recursos=[dict(resource, nombre='Sal'), dict(resource, nombre=' sal ')])
    with pytest.raises(EngineError) as raised:
        build_payload({'products': []}, duplicated, {}, {}, [])
    assert raised.value.details['validation_errors'] == [{'path': '/recursos/1/nombre', 'rule': 'unique_non_empty_name'}]


def test_untrusted_keys_are_masked_in_paths():
    assert _path(['productos', 0, 'recursos']) == '/productos/0/recursos'
    assert _path(['productos', '<img src=x>', 'Molino Confidencial SA']) == '/productos/*/*'


# --- end to end -------------------------------------------------------------

class OperationThirteenDiagnosticsFlow(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOL, roll VARCHAR(30))'))
            conn.execute(text("INSERT INTO usuarios VALUES (99,1,'admin')"))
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
        base = {'author': {'actor_id': ACTOR}, 'request': {'skill_id': ACTOR, 'objective': 'Panadería de prueba'}}
        conn.execute(m.schedules.insert().values(id=schedule_id, owner_id=99, agent_id=self.agent['id'],
            timezone='UTC', definition={**base, **definition}, enabled=False, revision=1, created_at=now_utc()))
        return schedule_id

    def job(self, conn, schedule_id, state, snapshot, error_code=None):
        job_id, now = str(uuid4()), now_utc()
        conn.execute(m.jobs.insert().values(id=job_id, owner_id=99, agent_id=self.agent['id'], schedule_id=schedule_id,
            idempotency_key=job_id, request_hash='x' * 64, correlation_id=job_id, state=state, revision=1,
            agent_revision=1, request_snapshot={'objective': 'Relacionar productos', 'limits': LIMITS},
            configuration_snapshot=snapshot, priority=0, progress=0, error_code=error_code,
            started_at=now, finished_at=now if state in ('FAILED', 'DELIVERED') else None,
            created_at=now, updated_at=now))
        return job_id

    def task(self, conn, job_id, position, label, tool, summary, provider, error_code=None):
        task_id = str(uuid4())
        conn.execute(m.tasks.insert().values(id=task_id, owner_id=99, job_id=job_id, position=position,
            tool_id=tool, state='COMPLETED', input_snapshot={'business_step': label, 'tool': tool},
            output={'summary': json.dumps(summary)}, attempt_count=1))
        started = now_utc()
        conn.execute(m.attempts.insert().values(id=str(uuid4()), owner_id=99, task_id=task_id, number=1,
            worker_id='worker-' + str(position), lease_token=str(uuid4()), provider_id=provider,
            state='SUCCEEDED', error_code=error_code, started_at=started, finished_at=started))
        return task_id

    def fail_operation_thirteen(self, draft=None):
        """Run the real Manager path on a draft that violates the operation 13 contract."""
        workflow = {'active': True, 'publication_id': 9, 'products': [{'id': 5, 'nombre': 'Pan'}],
                    'tools': {}, 'supplier_evidence': ''}
        with self.engine.begin() as conn:
            root = self.schedule(conn, {})
            child = self.schedule(conn, {'business_content_parent': root, 'business_operation_id': RELATIONSHIPS})
            earlier = self.job(conn, child, 'FAILED', {'business_relationships': workflow},
                               error_code='business_budget_insufficient')
            self.task(conn, earlier, 0, 'businesses', 'mcp.business.list', [{'publicacion_id': 9}], 'business-mcp')
            job_id = self.job(conn, child, 'RUNNING', {'business_relationships': workflow})
            self.task(conn, job_id, 0, 'businesses', 'mcp.business.list', [{'publicacion_id': 9}], 'business-mcp')
            self.task(conn, job_id, 1, 'resources_before', 'mcp.business.resources', [], 'business-mcp')
            self.task(conn, job_id, 2, 'costs_before', 'mcp.business.costs',
                      [{'producto_id': 5, 'nombre': 'Pan'}], 'business-mcp')
            draft = draft or {'recursos': [{'nombre': 'Harina', 'tipo': 'otro', 'unidad_medida': 'kg', 'comercio_id': 3,
                                   'proveedor': SECRET_SUPPLIER, 'precio': '1.50', 'moneda': 'US$',
                                   'evidencia_precio': ''}],
                     'productos': [], 'pendientes': [], 'nota': SECRET_NOTE}
            draft_id = self.task(conn, job_id, 3, 'draft', 'openai.analysis', draft, 'openai')
            job = conn.execute(select(m.jobs).where(m.jobs.c.id == job_id)).mappings().one()
            task = conn.execute(select(m.tasks).where(m.tasks.c.id == draft_id)).mappings().one()
            box = Mock()
            box.now.return_value = now_utc()
            ExecutionManager(conn, Mock()).advance(box, conn, job, task, task['output'])
        return root, earlier, job_id, draft_id

    def assessment(self, client, job_id):
        response = client.get('/workspace/executions/' + job_id + '/assessment', headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json['assessment']

    def test_failure_is_persisted_served_and_rendered_with_full_history(self):
        root, earlier, job_id, draft_id = self.fail_operation_thirteen()

        # 1. Persistence: job failed and the diagnostic is stored on the job.
        with self.engine.connect() as conn:
            job = conn.execute(select(m.jobs).where(m.jobs.c.id == job_id)).mappings().one()
        self.assertEqual(job['state'], 'FAILED')
        self.assertEqual(job['error_code'], 'business_relationships_invalid_plan')
        stored = job['configuration_snapshot']['business_relationships']['failure_details']
        self.assertEqual(stored['step'], 'draft')
        self.assertEqual(stored['task_id'], draft_id)
        self.assertEqual(stored['tool'], 'openai.analysis')
        self.assertEqual(stored['code'], 'business_relationships_invalid_plan')
        self.assertIn({'path': '/', 'rule': 'additionalProperties'}, stored['validation_errors'])
        self.assertIn({'path': '/recursos/0/moneda', 'rule': 'pattern'}, stored['validation_errors'])

        # 2. Agents API: read twice with fresh sessions (a page reload).
        first = self.assessment(self.client, job_id)
        reloaded = self.assessment(self.client_for(99), job_id)
        self.assertEqual(first, reloaded)
        self.assertEqual(first['job_status'], 'FAILED')
        self.assertIsNone(first['result'])  # no successful final answer is needed
        business = first['business']
        self.assertEqual(business['operation_id'], RELATIONSHIPS)
        self.assertEqual(business['failure_details']['task_id'], draft_id)
        self.assertEqual(business['failure_details']['message'],
                         'La propuesta de OpenAI no cumple el contrato de la operación 13.')
        self.assertEqual([task['tool'] for task in first['tasks']],
                         ['mcp.business.list', 'mcp.business.resources', 'mcp.business.costs', 'openai.analysis'])
        self.assertTrue(all(task['state'] == 'COMPLETED' and task['attempts'] for task in first['tasks']))
        self.assertEqual(first['tasks'][3]['attempts'][0]['provider_id'], 'openai')
        self.assertIsNotNone(first['tasks'][3]['attempts'][0]['duration_seconds'])
        self.assertEqual([run['id'] for run in business['executions']], [earlier, job_id])
        self.assertEqual([run['current'] for run in business['executions']], [False, True])
        self.assertEqual(business['executions'][0]['error'], 'business_budget_insufficient')
        self.assertNotIn('output', business['executions'][1]['tasks'][0])
        self.assertIsNone(first['tasks'][3]['output'])  # rejected draft is not served
        self.assertIsNotNone(first['tasks'][2]['output'])  # earlier successful reads still are

        # The B2B history endpoint projects the same diagnostic.
        with self.engine.connect() as conn:
            schedule = conn.execute(select(m.schedules).where(m.schedules.c.id == root)).mappings().one()
            plan = _project(conn, schedule)
        b2b = next(run for run in plan['executions'] if run['id'] == job_id)
        self.assertEqual(b2b['failure_details'], business['failure_details'])

        # No provider content leaves the server.
        served = json.dumps(first)
        for secret in (SECRET_SUPPLIER, SECRET_NOTE, 'US$'):
            self.assertNotIn(secret, served)

        # 3. Presentation: the real renderer from agents-workspace.js.
        texts = render(first)
        joined = '\n'.join(texts)
        for expected in ('Diagnóstico de la falla', 'Operación', '13', 'Paso', 'draft', 'Herramienta',
                         'openai.analysis', 'business_relationships_invalid_plan',
                         'La propuesta de OpenAI no cumple el contrato de la operación 13.',
                         'Campo / · Regla additionalProperties', 'Campo /recursos/0/moneda · Regla pattern',
                         'openai.analysis · Completada · Paso que falló', 'mcp.business.list · Completada',
                         'Intento 1', 'Proveedor openai', 'Duración 0 s',
                         'Historial de ejecuciones de la operación 13 (2)', 'Código business_budget_insufficient',
                         'Esta ejecución'):
            self.assertIn(expected, joined)
        for secret in (SECRET_SUPPLIER, SECRET_NOTE):
            self.assertNotIn(secret, joined)

    def test_pending_failure_lists_what_is_missing_and_the_coverage(self):
        draft = {'recursos': [{'nombre': 'Harina', 'tipo': 'materia_prima', 'unidad_medida': 'kg', 'comercio_id': 99,
                               'proveedor': 'Proveedor no registrado', 'precio': '10', 'moneda': 'ARS',
                               'evidencia_precio': ''}],
                 'productos': [{'catalogo_elemento_id': 5, 'recursos': [
                     {'nombre': 'Harina', 'cantidad': '0', 'evidencia_cantidad': ''}]}], 'pendientes': []}
        _, _, job_id, draft_id = self.fail_operation_thirteen(draft)
        data = self.assessment(self.client, job_id)
        failure = data['business']['failure_details']
        self.assertEqual(failure['code'], 'business_relationships_pending')
        self.assertEqual(failure['pending'], ['Cantidad no válida: Pan · Harina', 'Composición pendiente: Pan',
                                              'Proveedor por registrar en Business: Harina (Proveedor no registrado)'])
        self.assertEqual(failure['coverage'], {'cobertura': '0.50', 'confirmados': 1, 'total': 2, 'minimo': '0.8'})
        joined = '\n'.join(render(data))
        self.assertIn('Datos confirmados: 1 de 2 (50%). Mínimo para guardar: 80%.', joined)
        self.assertIn('Proveedor por registrar en Business: Harina', joined)

    def test_manager_path_registers_the_web_supplier_in_the_shared_commerce_table(self):
        with self.engine.begin() as conn:
            conn.execute(text('CREATE TABLE comercios (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, '
                              'nombre VARCHAR(255) NOT NULL, ambito VARCHAR(100), activo BOOL NOT NULL, fecha_alta DATETIME)'))
            conn.execute(text('CREATE TABLE publicacion (id INTEGER PRIMARY KEY, user_id INTEGER)'))
            conn.execute(text('CREATE TABLE micrositio_catalogo_elemento (id INTEGER PRIMARY KEY, publicacion_id INTEGER, '
                              'estado VARCHAR(20), nombre VARCHAR(150), precio DECIMAL(14,2), moneda VARCHAR(3))'))
        draft = {'recursos': [{'nombre': 'Harina', 'tipo': 'materia_prima', 'unidad_medida': 'kg', 'comercio_id': None,
                               'proveedor': 'Harinas Guadalupe', 'precio': None, 'moneda': None,
                               'evidencia_precio': ''}],
                 'productos': [{'catalogo_elemento_id': 5, 'recursos': [
                     {'nombre': 'Harina', 'cantidad': '0', 'evidencia_cantidad': ''}]}], 'pendientes': []}
        self.fail_operation_thirteen(draft)
        with self.engine.connect() as conn:
            rows = conn.execute(text('SELECT nombre, user_id, activo FROM comercios')).all()
        self.assertEqual([tuple(row) for row in rows], [('Harinas Guadalupe', None, 1)])

    def test_other_operations_keep_their_view(self):
        with self.engine.begin() as conn:
            root = self.schedule(conn, {})
            child = self.schedule(conn, {'business_content_parent': root, 'business_operation_id': 23})
            job_id = self.job(conn, child, 'FAILED', {}, error_code='JOB_DEADLINE_EXCEEDED')
            self.task(conn, job_id, 0, 'campaign', 'openai.analysis', {'ok': True}, 'openai')
        data = self.assessment(self.client, job_id)
        self.assertIsNone(data['business']['failure_details'])
        self.assertEqual(len(data['business']['executions']), 1)
        texts = render(data)
        self.assertNotIn('Diagnóstico de la falla', '\n'.join(texts))
        self.assertIn('openai.analysis · Completada', '\n'.join(texts))


def render(assessment):
    """Execute businessDiagnostics() from the shipped JS with a minimal DOM."""
    node = shutil.which('node')
    if node is None:
        pytest.skip('node is required to execute the Agents renderer')
    source = JS.read_text(encoding='utf-8')
    start, end = source.index('// business-diagnostics:start'), source.index('// business-diagnostics:end')
    harness = r'''
const make=tag=>({tag,children:[],dataset:{},textContent:'',open:false,className:'',
  append(...items){this.children.push(...items);}});
const document={createElement:make};
const node=(tag,text,cls)=>{const n=make(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
const states={COMPLETED:'Completada',FAILED:'Fallida',SUCCEEDED:'Exitoso'};
const errors={};
const date=v=>v?'FECHA':'';
''' + source[start:end] + r'''
const data=JSON.parse(require('fs').readFileSync(0,'utf8'));
const lines=[];
const walk=n=>{if(n.textContent)lines.push(n.textContent);for(const c of n.children)walk(c);};
for(const n of businessDiagnostics(data,new Set()))walk(n);
process.stdout.write(JSON.stringify(lines));
'''
    completed = subprocess.run([node, '-e', harness], input=json.dumps(assessment), capture_output=True,
                               text=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_both_agents_dialogs_use_the_persisted_diagnostic():
    source = JS.read_text(encoding='utf-8')
    failed_dialog = source[source.index('function jobFailureDetails'):source.index('function jobFailureCell')]
    assert 'request(assessmentPath(job.id))' in failed_dialog
    assert 'businessDiagnostics(fresh.assessment' in failed_dialog
    result_dialog = source[source.index('async function assessedResult'):]
    assert 'businessDiagnostics(data,openTasks)' in result_dialog
    assert 'data.business.executions' not in source  # the PR's unreachable branch is gone


# --- representation-only repairs before strict validation --------------------

def test_normalize_draft_repairs_representation_without_inventing_values():
    from agent_engine.business_relationships import DRAFT, normalize_draft
    from agent_engine.contracts import validate
    raw = {'recursos': [
               {'nombre': 'Harina', 'tipo': 'Materia Prima', 'unidad_medida': 'kg', 'comercio_id': '12',
                'proveedor': 'Molino', 'precio': 1.5, 'moneda': 'ars ', 'evidencia_precio': None},
               {'nombre': 'Sal', 'tipo': 'otro', 'unidad_medida': 'kg', 'comercio_id': None,
                'proveedor': 'Sin confirmar', 'precio': '2', 'moneda': 'ARS', 'evidencia_precio': ''}],
           'productos': [{'catalogo_elemento_id': '5',
                          'recursos': [{'nombre': 'Harina', 'cantidad': 0.25, 'evidencia_cantidad': None}]}],
           'pendientes': ['x' * 300]}
    draft = normalize_draft(raw)
    validate(DRAFT, draft)
    resource = draft['recursos'][0]
    assert (resource['comercio_id'], resource['precio'], resource['moneda'], resource['tipo']) == \
        (12, '1.5', 'ARS', 'materia_prima')
    assert len(draft['recursos']) == 2 and draft['recursos'][1]['comercio_id'] is None  # kept, supplier to register
    assert draft['productos'][0] == {'catalogo_elemento_id': 5, 'recursos': [
        {'nombre': 'Harina', 'cantidad': '0.25', 'evidencia_cantidad': ''}]}
    assert len(draft['pendientes'][0]) == 250
    assert raw['recursos'][0]['precio'] == 1.5  # the stored draft is not mutated


def test_normalize_draft_leaves_real_contract_violations_for_the_diagnostic():
    from agent_engine.business_relationships import normalize_draft
    proposal = valid_draft(recursos=[{'nombre': 'Gas', 'tipo': 'combustible', 'unidad_medida': 'm3',
                                      'comercio_id': 4, 'proveedor': 'P', 'precio': '1e3', 'moneda': 'ARS',
                                      'evidencia_precio': '', 'extra': 1}])
    with pytest.raises(EngineError) as raised:
        build_payload({'products': []}, normalize_draft(proposal), {}, {}, [])
    rules = {(item['path'], item['rule']) for item in raised.value.details['validation_errors']}
    assert ('/recursos/0/tipo', 'enum') in rules
    assert ('/recursos/0/precio', 'pattern') in rules
    assert ('/recursos/0', 'additionalProperties') in rules


# --- partial acceptance: estimates, relaxed price evidence, 80% threshold ------

EVIDENCE = ('Proveedores en Córdoba: Molino Norte vende harina a 1.200,50 ARS el kilo; '
            'Sal Fina SA sal 300 ARS; Levaduras Sur levadura 950 ARS; Aceites Centro aceite 2100 ARS; '
            'Azúcar Ya azúcar 800 ARS.')
SUPPLIERS = [{'comercio_id': i, 'nombre_comercio': name, 'activo': True, 'recurso_id': 100 + i}
             for i, name in enumerate(('Molino Norte', 'Sal Fina SA', 'Levaduras Sur', 'Aceites Centro',
                                       'Azúcar Ya'), start=1)]


def resource(name, supplier, commerce, price):
    return {'nombre': name, 'tipo': 'materia_prima', 'unidad_medida': 'kg', 'comercio_id': commerce,
            'proveedor': supplier, 'precio': price, 'moneda': 'ARS', 'evidencia_precio': 'operación 7'}


def context():
    return {'products': [{'id': 5, 'nombre': 'Pan'}, {'id': 6, 'nombre': 'Facturas'}],
            'supplier_evidence': EVIDENCE, 'business_id': 'b-1', 'publication_id': 9}


def line(name, quantity):
    return {'nombre': name, 'cantidad': quantity, 'evidencia_cantidad': ''}


def test_resources_and_recipes_are_written_without_a_registered_supplier():
    proposal = valid_draft(
        recursos=[resource('Harina', 'Molino Norte', 1, '1200.50'), resource('Sal', 'Sal Fina SA', 2, '300'),
                  resource('Levadura', 'Levaduras Sur', 3, '950'), resource('Aceite', 'Aceites Centro', 4, '2100'),
                  resource('Azúcar', 'Azúcar Ya', 5, '800'), resource('Manteca', 'Lácteos X', 99, '5000')],
        productos=[{'catalogo_elemento_id': 5, 'recursos': [line('Harina', '0.5'), line('Sal', '0.01')]},
                   {'catalogo_elemento_id': 6, 'recursos': [line('Azúcar', '0.1'), line('Manteca', '0.2')]}])
    payload, pending, report = build_payload(context(), proposal, {}, {5: {}, 6: {}}, SUPPLIERS)
    assert payload is not None
    assert (report['confirmados'], report['total'], report['cobertura']) == (10, 10, '1.00')
    assert pending == ['Proveedor por registrar en Business: Manteca (Lácteos X)']
    assert report['proveedores_por_registrar'] == 1
    written = {row['referencia']: row for row in payload['datos']['recursos']}
    assert set(written) == {'harina', 'sal', 'azúcar', 'manteca'}
    assert written['manteca']['proveedores'] == [] and written['harina']['proveedores'][0]['comercio_id'] == 1
    assert [p['catalogo_elemento_id'] for p in payload['datos']['productos']] == [5, 6]
    assert {'producto': 'Pan', 'recurso': 'Harina', 'cantidad': '0.5'} in report['cantidades_estimadas']
    assert report['origen_precios']['harina'] == 'operacion_7'  # 1.200,50 matched without a literal quote


def test_below_threshold_keeps_blocking_with_the_pending_list():
    proposal = valid_draft(
        recursos=[resource('Harina', 'Molino Norte', 1, '1200.50'), resource('Sal', 'Sal Fina SA', 2, '300')],
        productos=[{'catalogo_elemento_id': 5, 'recursos': [line('Harina', '0.5'), line('Sal', '0')]}])
    payload, pending, report = build_payload(context(), proposal, {}, {5: {}, 6: {}}, SUPPLIERS)
    # 2 resources + 1 valid line of 2 + Facturas missing: 3 of 5 = 60%
    assert payload is None and (report['confirmados'], report['total']) == (3, 5)
    assert 'Composición pendiente: Facturas' in pending and 'Cantidad no válida: Pan · Sal' in pending


def test_eighty_percent_writes_the_confirmed_part():
    lines5 = [line(name, '0.1') for name in ('Harina', 'Sal', 'Levadura', 'Aceite')]
    proposal = valid_draft(
        recursos=[resource('Harina', 'Molino Norte', 1, '1200.50'), resource('Sal', 'Sal Fina SA', 2, '300'),
                  resource('Levadura', 'Levaduras Sur', 3, '950'), resource('Aceite', 'Aceites Centro', 4, '2100')],
        productos=[{'catalogo_elemento_id': 5, 'recursos': lines5},
                   {'catalogo_elemento_id': 6, 'recursos': [line('Harina', '0.2'), line('Sal', '0')]}])
    payload, pending, report = build_payload(context(), proposal, {}, {5: {}, 6: {}}, SUPPLIERS)
    # 4 resources + 5 valid lines of 6 = 9 of 10
    assert (report['confirmados'], report['total'], report['cobertura']) == (9, 10, '0.90')
    assert payload is not None and pending == ['Cantidad no válida: Facturas · Sal']


def test_price_absent_from_supplier_evidence_stays_pending():
    proposal = valid_draft(recursos=[resource('Harina', 'Molino Norte', 1, '999')],
                           productos=[{'catalogo_elemento_id': 5, 'recursos': [line('Harina', '1')]}])
    proposal['productos'].append({'catalogo_elemento_id': 6, 'recursos': [line('Harina', '1')]})
    payload, pending, _ = build_payload(context(), proposal, {}, {5: {}, 6: {}}, SUPPLIERS)
    assert pending == ['Precio de proveedor sin evidencia: Harina']
    assert payload['datos']['recursos'][0]['proveedores'] == []  # resource kept, unsupported price not written


def test_supplier_less_write_passes_readback_and_missing_payload():
    from agent_engine.business_relationships import missing_payload, verify
    existing = {11: {'id': 11, 'nombre': 'Harina', 'unidad_medida': 'kg', 'tipo': 'materia_prima', 'activo': True,
                     'publicacion_id': 9}}
    proposal = valid_draft(recursos=[dict(resource('Harina', None, None, None), proveedor=None, moneda=None)],
                           productos=[{'catalogo_elemento_id': 5, 'recursos': [line('Harina', '0.5')]},
                                      {'catalogo_elemento_id': 6, 'recursos': [line('Harina', '0.2')]}])
    payload, pending, _ = build_payload(context(), proposal, existing, {5: {}, 6: {}}, [])
    assert pending == ['Proveedor por registrar en Business: Harina']
    delta = missing_payload(payload, existing, {5: {}, 6: {}}, [])
    assert [r['proveedores'] for r in delta['datos']['recursos']] == [[]] and len(delta['datos']['productos']) == 2
    evidence = {'resources_after': list(existing.values()), 'supplier_after:11': [],
                'costs_after': [{'producto_id': pid, 'estado_calculo': 'calculado', 'costo_total': '1'} for pid in (5, 6)]}
    for pid, quantity in ((5, '0.5'), (6, '0.2')):
        evidence[f'composition:{pid}'] = {'producto_id': pid, 'publicacion_id': 9, 'recursos': [
            {'recurso_id': 11, 'cantidad': quantity, 'porcentaje_merma': '0', 'activo': True, 'recurso_activo': True}]}
    verified = verify({'payload': payload, 'publication_id': 9}, evidence)
    assert verified['resource_ids'] == [11] and verified['product_ids'] == [5, 6]


# --- suppliers from existing DPIA data, then the web -------------------------

def supplier_db():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE comercios (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, '
                          'nombre VARCHAR(255) NOT NULL, telefono VARCHAR(50), email VARCHAR(255), '
                          'direccion VARCHAR(500), ambito VARCHAR(100), categoria_id INTEGER, '
                          'activo BOOL NOT NULL, fecha_alta DATETIME)'))
        conn.execute(text('CREATE TABLE publicacion (id INTEGER PRIMARY KEY, user_id INTEGER, titulo TEXT)'))
        conn.execute(text('CREATE TABLE micrositio_catalogo_elemento (id INTEGER PRIMARY KEY, publicacion_id INTEGER, '
                          'estado VARCHAR(20), nombre VARCHAR(150), precio DECIMAL(14,2), moneda VARCHAR(3))'))
        conn.execute(text("INSERT INTO comercios (id, user_id, nombre, activo) VALUES "
                          "(70, 7, 'Harinera DPIA', 1), (80, 8, 'Otra DPIA', 1), (90, 99, 'Mi negocio', 1)"))
        conn.execute(text("INSERT INTO publicacion VALUES (700, 7, 'Harinera'), (800, 8, 'Otra'), (9, 99, 'Mío')"))
        conn.execute(text("INSERT INTO micrositio_catalogo_elemento VALUES "
                          "(1, 700, 'publicado', 'Harina de trigo 000 x 25 kg', 15000, 'MXN'), "
                          "(2, 800, 'publicado', 'Harina de trigo integral', 18000, 'MXN'), "
                          "(3, 800, 'borrador', 'Sal fina', 10, 'MXN'), "
                          "(4, 9, 'publicado', 'Harina de trigo propia', 1, 'MXN')"))
    return engine


def test_dpia_catalog_suppliers_come_first_and_web_suppliers_are_public_and_reused():
    from agent_engine.business_suppliers import resolve
    engine = supplier_db()
    workflow = {'publication_id': 9, 'supplier_scope': {'ambito': 'Gastronomía'}}
    draft = valid_draft(recursos=[
        resource('Harina de trigo', 'Harinas Guadalupe', None, '1200.50'),
        dict(resource('Sal', 'Sal Fina SA', None, '999'), proveedor_sitio='https://salfina.example/precios',
             proveedor_telefono='+52 33 1234'),
        dict(resource('Agua', None, None, None), proveedor=None, moneda=None)])
    with engine.begin() as conn:
        first = resolve(conn, 99, workflow, draft, lambda price: price == '1200.50')
        again = resolve(conn, 99, workflow, draft, lambda price: False)
        commerces = conn.execute(text('SELECT id, user_id, nombre, ambito, telefono FROM comercios ORDER BY id')).all()
    harina, sal = first['harina de trigo'], first['sal']
    assert (harina['origen'], harina['comercio_id'], harina['precio']) == ('dpia', 70, '15000.00')  # cheapest, not own
    assert sal['origen'] == 'internet' and sal['precio'] is None  # 999 is not in the evidence
    assert sal['url_fuente'] == 'https://salfina.example/precios'
    assert 'agua' not in first  # no supplier named: nothing invented
    web = [row for row in commerces if row.nombre == 'Sal Fina SA']
    assert len(web) == 1 and web[0].user_id is None and web[0].ambito == 'Gastronomía' and web[0].telefono == '+52 33 1234'
    assert again['sal']['comercio_id'] == sal['comercio_id']  # reused, no duplicate


def test_registered_suppliers_are_written_and_listed_by_origin():
    registered = {'harina': {'comercio_id': 70, 'proveedor': 'Harinera DPIA', 'precio': '15000.00', 'moneda': 'MXN',
                             'origen': 'dpia'},
                  'sal': {'comercio_id': 101, 'proveedor': 'Sal Fina SA', 'precio': None, 'moneda': None,
                          'url_fuente': 'https://salfina.example', 'origen': 'internet'}}
    proposal = valid_draft(
        recursos=[resource('Harina', 'Harinas Guadalupe', None, '1'), resource('Sal', 'Sal Fina SA', None, '2')],
        productos=[{'catalogo_elemento_id': 5, 'recursos': [line('Harina', '0.5'), line('Sal', '0.01')]},
                   {'catalogo_elemento_id': 6, 'recursos': [line('Harina', '0.3')]}])
    payload, pending, report = build_payload(context(), proposal, {}, {5: {}, 6: {}}, [], registered)
    providers = {row['referencia']: row['proveedores'] for row in payload['datos']['recursos']}
    assert providers['harina'] == [{'comercio_id': 70, 'preferido': True, 'precio': '15000.00', 'moneda': 'MXN'}]
    assert providers['sal'] == [{'comercio_id': 101, 'preferido': True, 'url_fuente': 'https://salfina.example'}]
    assert pending == [] and report['proveedores_por_registrar'] == 0
    assert [(row['recurso'], row['origen']) for row in report['proveedores']] == [('Harina', 'dpia'), ('Sal', 'internet')]
