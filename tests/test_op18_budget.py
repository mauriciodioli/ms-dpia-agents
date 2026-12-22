"""Operation 18: budget built from Business figures, saved and verified in Business.

Disposable SQLite and synthetic task outputs. No provider, MCP peer or network.
"""
import json
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import create_engine, select, text

from agent_engine import init_app, models as m
from agent_engine.auth import now_utc
from agent_engine.business_budget import advance, build_payload, normalize_draft, verify
from agent_engine.business_progress import ACTOR, BUDGET, RELATIONSHIPS, _project
from agent_engine.business_workflows import of as workflow_of
from agent_engine.errors import EngineError
from agent_engine.result_assessment import classification, relationships_result

API = '/api/agents/v1'
HEADERS = {'X-DPIA-Action': 'manage-agents', 'Origin': 'http://localhost'}
LIMITS = {'max_tool_calls': 12, 'max_output_tokens': 4000, 'max_duration_seconds': 300, 'max_corrections': 0}
TOOLS = {'business_costs': 'mcp.costs', 'business_profitability': 'mcp.profit',
         'business_get_budget': 'mcp.get', 'business_save_budget': 'mcp.save'}


def profitability():
    return [
        {'producto_id': 4, 'nombre': 'Empanada de carne', 'moneda': 'MXN', 'costo_total': '12.50',
         'estado_calculo': 'calculado', 'precio_equilibrio': '12.50', 'precio_venta_sugerido': '17.86',
         'venta_normal': {'precio_venta': '30', 'beneficio_unitario': '17.50', 'margen_porcentual': '58.33'}},
        {'producto_id': 5, 'nombre': 'Empanada de queso', 'moneda': 'MXN', 'costo_total': '10',
         'estado_calculo': 'calculado', 'venta_normal': {'precio_venta': '25'}},
        {'producto_id': 6, 'nombre': 'Combo', 'moneda': 'MXN', 'costo_total': None, 'estado_calculo': 'incompleto'},
    ]


def draft(**changes):
    value = {'escenarios': [
        {'nombre': 'bajo', 'evidencia': 'Operación 17', 'unidades': [{'producto_id': 4, 'cantidad_mensual': '100'},
                                                                     {'producto_id': 5, 'cantidad_mensual': '50'}]},
        {'nombre': 'medio', 'evidencia': 'Operación 16', 'unidades': [{'producto_id': 4, 'cantidad_mensual': '300'},
                                                                      {'producto_id': 5, 'cantidad_mensual': '100'}]},
        {'nombre': 'alto', 'evidencia': 'Operación 16', 'unidades': [{'producto_id': 4, 'cantidad_mensual': '600'},
                                                                     {'producto_id': 5, 'cantidad_mensual': '200'}]}],
        'supuestos': ['Ticket promedio de la operación 16'], 'pendientes': []}
    value.update(changes)
    return value


WORKFLOW = {'publication_id': 1521, 'evidence': {'16': 'precios', '17': 'caja'}}


def test_payload_uses_business_figures_and_estimated_units():
    payload = build_payload(WORKFLOW, profitability(), draft())
    datos = payload['datos']
    assert payload['publicacion_id'] == 1521 and datos['schema_version'] == 'presupuesto.v1'
    assert [line['producto_id'] for line in datos['lineas']] == [4, 5]
    carne = datos['lineas'][0]
    assert (carne['costo_unitario'], carne['precio_unitario'], carne['ganancia_unitaria']) == ('12.50', '30.00', '17.50')
    assert carne['cantidad_mensual'] == {'bajo': '100', 'medio': '300', 'alto': '600'}
    medio = next(row for row in datos['escenarios'] if row['nombre'] == 'medio')
    assert medio == {'nombre': 'medio', 'ingresos_mensuales': '11500.00', 'costos_mensuales': '4750.00',
                     'ganancia_mensual': '6750.00', 'evidencia': 'Operación 16'}
    assert any('Combo' in item for item in datos['pendientes'])  # not calculated in Business
    assert datos['moneda'] == 'MXN' and datos['clave_idempotencia'].startswith('agents-op18-')
    assert build_payload(WORKFLOW, profitability(), draft())['datos']['clave_idempotencia'] == datos['clave_idempotencia']
    changed = draft()
    changed['escenarios'][1]['unidades'][0]['cantidad_mensual'] = '301'
    assert build_payload(WORKFLOW, profitability(), changed)['datos']['clave_idempotencia'] != datos['clave_idempotencia']


@pytest.mark.parametrize('broken, rule', [
    (draft(escenarios=draft()['escenarios'][:2]), 'minItems'),
    (draft(extra='x'), 'additionalProperties'),
    (draft(escenarios=[{**row, 'nombre': 'medio'} for row in draft()['escenarios']]), 'scenario_names'),
])
def test_invalid_drafts_report_rules(broken, rule):
    with pytest.raises(EngineError) as raised:
        normalize_draft(broken)
    assert raised.value.code == 'business_budget_invalid_plan'
    assert any(item['rule'] == rule for item in raised.value.details['validation_errors'])


def test_units_for_products_outside_the_budget_are_skipped_and_reported():
    value = draft()
    value['escenarios'][1]['unidades'] += [{'producto_id': 6, 'cantidad_mensual': '40'},   # no cost in Business
                                           {'producto_id': 99, 'cantidad_mensual': '1'}]  # not in Business
    datos = build_payload(WORKFLOW, profitability(), value)['datos']
    assert [line['producto_id'] for line in datos['lineas']] == [4, 5]
    medio = next(row for row in datos['escenarios'] if row['nombre'] == 'medio')
    assert medio['ganancia_mensual'] == '6750.00'  # unchanged: skipped units never count
    assert any('Combo' in item and 'no se incluyó' in item for item in datos['pendientes'])
    assert any('99' in item for item in datos['pendientes'])


def test_draft_without_any_budgetable_unit_and_no_calculated_product_are_rejected():
    only_unknown = draft(escenarios=[{'nombre': name, 'evidencia': '', 'unidades': [
        {'producto_id': 6, 'cantidad_mensual': '5'}]} for name in ('bajo', 'medio', 'alto')])
    with pytest.raises(EngineError) as raised:
        build_payload(WORKFLOW, profitability(), only_unknown)
    assert raised.value.details['validation_errors'][0]['rule'] == 'budgetable_product_required'
    with pytest.raises(EngineError) as raised:
        build_payload(WORKFLOW, [profitability()[2]], draft(escenarios=[
            {'nombre': name, 'evidencia': '', 'unidades': []} for name in ('bajo', 'medio', 'alto')]))
    assert raised.value.code == 'business_budget_pending'


def test_analysis_only_sees_budgetable_products():
    from agent_engine.business_budget import minimal_analysis_context
    task = {'state': 'COMPLETED', 'input_snapshot': {'business_step': 'profitability'},
            'output': {'summary': json.dumps(profitability())}}
    raw, _ = minimal_analysis_context(WORKFLOW, [task], 20000)
    value = json.loads(raw)
    assert [row['producto_id'] for row in value['productos']] == [4, 5]
    assert value['productos_sin_costo_o_precio'] == [{'producto_id': 6, 'nombre': 'Combo'}]


def test_verify_requires_the_exact_saved_budget():
    workflow = {**WORKFLOW, 'payload': build_payload(WORKFLOW, profitability(), draft())}
    datos = workflow['payload']['datos']
    readback = {'encontrado': True, 'publicacion_id': 1521, 'clave_idempotencia': datos['clave_idempotencia'],
                'presupuesto': json.loads(json.dumps(datos)), 'operacion_id': 41}
    verified = verify(workflow, readback)
    assert verified['ganancia_mensual_medio'] == '6750.00' and verified['operacion_id'] == 41
    for broken in ({**readback, 'encontrado': False}, {**readback, 'publicacion_id': 9},
                   {**readback, 'presupuesto': {**datos, 'moneda': 'USD'}}):
        with pytest.raises(EngineError):
            verify(workflow, broken)


def test_classification_and_readable_result():
    snapshot = {'manager_latest_decision': {'task_id': 't', 'decision': 'ACCEPT', 'reason': 'BUSINESS_BUDGET_PERSISTED'}}
    data = classification({'configuration_snapshot': snapshot}, {})
    assert data['result_classification'] == 'SATISFIED' and data['review_required'] is False
    verified = {'publication_id': 1521, 'productos': 2, 'moneda': 'MXN', 'idempotency_key': 'agents-op18-x',
                'escenarios': [{'nombre': 'medio', 'ingresos_mensuales': '1', 'costos_mensuales': '1',
                                'ganancia_mensual': '6750.00'}], 'pendientes': ['Combo']}
    result = relationships_result({'business_budget': {'verified': verified}}, {'summary': '[]'})
    assert 'ganancia mensual 6750.00' in result['summary'] and 'Combo' in result['summary']
    assert workflow_of({'business_budget': {'x': 1}})[0] == 'business_budget'


class BudgetFlow(unittest.TestCase):
    """The real manager step, task by task, against a disposable database."""

    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOL, roll VARCHAR(30))'))
            conn.execute(text("INSERT INTO usuarios VALUES (99,1,'admin')"))
        m.metadata.create_all(self.engine)
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY='test', AGENTS_INTEGRATION_MASTER_KEY=Fernet.generate_key().decode())
        self.app.extensions['agent_engine_engine'] = self.engine
        init_app(self.app)
        for target in ('pymysql.connections.Connection.connect', 'requests.sessions.Session.request'):
            guard = patch(target, side_effect=AssertionError('External I/O forbidden'))
            guard.start()
            self.addCleanup(guard.stop)
        client = self.app.test_client()
        with client.session_transaction() as session:
            session['user_id'] = 99
        created = client.post(API + '/agents', headers=HEADERS, json={
            'name': 'Business agent', 'instructions': 'x', 'timezone': 'UTC',
            'capabilities': ['openai.analysis'], 'limits': LIMITS})
        self.agent = created.json['agent']
        self.job_id = str(uuid4())
        snapshot = {'capabilities': ['openai.analysis'], 'business_budget': {
            **WORKFLOW, 'tools': TOOLS, 'blocked_tools': {}, 'skill': {'id': 's', 'version': '1', 'instructions': ''}}}
        with self.engine.begin() as conn:
            conn.execute(m.jobs.insert().values(id=self.job_id, owner_id=99, agent_id=self.agent['id'], schedule_id=None,
                idempotency_key=self.job_id, request_hash='x' * 64, correlation_id=self.job_id, state='RUNNING',
                revision=1, agent_revision=1, request_snapshot={'limits': LIMITS}, configuration_snapshot=snapshot,
                priority=0, progress=0, created_at=now_utc(), updated_at=now_utc()))
        self.box = Mock()
        # The dispatcher creates both initial reads; profitability waits behind costs.
        with self.engine.begin() as conn:
            conn.execute(m.tasks.insert().values(id=str(uuid4()), owner_id=99, job_id=self.job_id, position=1,
                tool_id='mcp.profit', state='WAITING_DEPENDENCY',
                input_snapshot={'business_step': 'profitability', 'tool': 'mcp.profit'}))
        self.position = 0

    def task(self, label, tool, output):
        task_id = str(uuid4())
        with self.engine.begin() as conn:
            existing = conn.execute(select(m.tasks).where(m.tasks.c.job_id == self.job_id,
                                    m.tasks.c.input_snapshot['business_step'].as_string() == label)).mappings().first()
            if existing:
                task_id = existing['id']
                conn.execute(m.tasks.update().where(m.tasks.c.id == task_id).values(
                    state='COMPLETED', output={'summary': json.dumps(output)}))
            else:
                conn.execute(m.tasks.insert().values(id=task_id, owner_id=99, job_id=self.job_id, position=self.position,
                    tool_id=tool, state='COMPLETED', input_snapshot={'business_step': label, 'tool': tool},
                    output={'summary': json.dumps(output)}, attempt_count=1))
        return task_id

    def step(self, label, tool, output):
        task_id = self.task(label, tool, output)
        with self.engine.begin() as conn:
            job = conn.execute(select(m.jobs).where(m.jobs.c.id == self.job_id)).mappings().one()
            task = conn.execute(select(m.tasks).where(m.tasks.c.id == task_id)).mappings().one()
            completed = conn.execute(select(m.tasks).where(m.tasks.c.job_id == self.job_id,
                                     m.tasks.c.state == 'COMPLETED').order_by(m.tasks.c.position)).mappings().all()
            following = conn.execute(select(m.tasks).where(m.tasks.c.job_id == self.job_id,
                                     m.tasks.c.position > task['position'],
                                     m.tasks.c.state.in_(['WAITING_DEPENDENCY', 'PENDING']))).mappings().all()
            job, decision = advance(self.box, conn, job, task, completed, following)
            waiting = [row['input_snapshot'] for row in conn.execute(select(m.tasks).where(
                m.tasks.c.job_id == self.job_id, m.tasks.c.state == 'WAITING_DEPENDENCY')
                .order_by(m.tasks.c.position)).mappings()]
            self.position = 1 + max(row['position'] for row in conn.execute(select(m.tasks.c.position).where(
                m.tasks.c.job_id == self.job_id)).mappings())
        return job['configuration_snapshot']['business_budget'], decision, waiting

    def test_full_flow_reads_estimates_saves_and_verifies(self):
        _, decision, _ = self.step('costs', 'mcp.costs', {'result': [{'producto_id': 4}, {'producto_id': 5}]})
        self.assertEqual(decision[0], 'CONTINUE')
        _, decision, waiting = self.step('profitability', 'mcp.profit', profitability())
        self.assertEqual([row['business_step'] for row in waiting], ['draft'])
        workflow, decision, waiting = self.step('draft', 'openai.analysis', draft())
        self.assertEqual([row['business_step'] for row in waiting], ['draft', 'save', 'readback'][1:])
        datos = workflow['payload']['datos']
        self.assertEqual(waiting[0]['parameters'], workflow['payload'])
        self.assertEqual(waiting[1]['parameters'], {'publicacion_id': 1521, 'clave_idempotencia': datos['clave_idempotencia']})
        workflow, decision, _ = self.step('save', 'mcp.save', {'estado': 'completado', 'publicacion_id': 1521,
                                          'clave_idempotencia': datos['clave_idempotencia'], 'presupuesto': datos})
        self.assertTrue(workflow['write_confirmed'])
        workflow, decision, _ = self.step('readback', 'mcp.get', {'encontrado': True, 'publicacion_id': 1521,
                                          'clave_idempotencia': datos['clave_idempotencia'], 'presupuesto': datos,
                                          'operacion_id': 7})
        self.assertEqual(decision, ('ACCEPT', 'BUSINESS_BUDGET_PERSISTED'))
        self.assertEqual(workflow['verified']['ganancia_mensual_medio'], '6750.00')
        with self.engine.connect() as conn:
            phases = [row['status'] for row in conn.execute(select(m.trace_log).where(m.trace_log.c.job_id == self.job_id)
                      .order_by(m.trace_log.c.created_at, m.trace_log.c.id)).mappings()]
        self.assertEqual(phases[-1], 'ACCEPT')

    def test_bad_draft_rejects_with_field_diagnostics_and_writes_nothing(self):
        self.step('costs', 'mcp.costs', [])
        self.step('profitability', 'mcp.profit', profitability())
        workflow, decision, waiting = self.step('draft', 'openai.analysis', draft(extra='no'))
        self.assertEqual(decision, ('REJECT', 'business_budget_invalid_plan'))
        self.assertEqual(workflow['failure_details']['step'], 'draft')
        self.assertIn({'path': '/', 'rule': 'additionalProperties'}, workflow['failure_details']['validation_errors'])
        self.assertNotIn('save', [row['business_step'] for row in waiting])

    def test_save_with_other_key_is_not_confirmed(self):
        self.step('costs', 'mcp.costs', [])
        self.step('profitability', 'mcp.profit', profitability())
        self.step('draft', 'openai.analysis', draft())
        workflow, decision, _ = self.step('save', 'mcp.save', {'estado': 'completado', 'publicacion_id': 1521,
                                                               'clave_idempotencia': 'otra'})
        self.assertEqual(decision, ('REJECT', 'business_budget_unverified'))
        self.assertFalse(workflow.get('write_confirmed'))


class BudgetProjection(unittest.TestCase):
    """Dependencies (13 persisted, 16 text) and continuation eligibility in the business plan."""

    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        m.metadata.create_all(self.engine)
        self.root = str(uuid4())
        with self.engine.begin() as conn:
            conn.execute(m.agents.insert().values(**self.agent_row()))
            conn.execute(m.schedules.insert().values(id=self.root, owner_id=99, agent_id='ag', timezone='UTC',
                definition={'author': {'actor_id': ACTOR}, 'request': {'skill_id': ACTOR, 'objective': 'Empanadas'}},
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

    def plan(self):
        with self.engine.connect() as conn:
            root = conn.execute(select(m.schedules).where(m.schedules.c.id == self.root)).mappings().one()
            return _project(conn, root)

    def test_waits_for_13_and_16(self):
        entry = self.plan()['operations'][str(BUDGET)]
        self.assertEqual(entry['state'], 'WAITING_DEPENDENCY')
        self.assertEqual(sorted(entry['waiting_for']), [RELATIONSHIPS, 16])
        self.assertFalse(entry['can_continue'])


def test_context_requires_verified_relationships_for_the_same_microsite():
    from agent_engine.business_budget import context_from_plan, request_text
    operations = {'10': {'publication': {'publication_id': 1521}},
                  '13': {'relationships_persisted': {'publication_id': 1521, 'product_ids': [4, 5]}},
                  '16': {'text': 'Precio promedio 30 MXN, 300 unidades por mes'}, '17': {'text': 'Caja positiva al mes 4'}}
    context = context_from_plan(operations)
    assert context['publication_id'] == 1521 and context['product_ids'] == [4, 5]
    preview = request_text(context)
    assert '300 unidades' in preview and 'Caja positiva' in preview and 'publicacion_id: 1521' in preview
    for broken in ({**operations, '13': {}},
                   {**operations, '13': {'relationships_persisted': {'publication_id': 9}}},
                   {**operations, '10': {}}):
        with pytest.raises(EngineError) as raised:
            context_from_plan(broken)
        assert raised.value.code == 'business_budget_relationships_unverified'


TEMPLATES = [{'nombre': 'Cumpleaños 100 empanadas', 'descripcion': 'Fiesta chica',
              'items': [{'producto_id': 4, 'cantidad': '60'}, {'producto_id': 5, 'cantidad': '40'},
                        {'producto_id': 6, 'cantidad': '5'}]},
             {'nombre': 'Evento empresarial', 'items': [{'producto_id': 4, 'cantidad': '200'}]}]


def test_templates_without_quote_tool_use_business_costs_and_skip_invalid_products():
    datos = build_payload(WORKFLOW, profitability(), draft(plantillas=TEMPLATES))['datos']
    first, second = datos['plantillas']
    assert first['nombre'] == 'Cumpleaños 100 empanadas'
    assert [item['producto_id'] for item in first['items']] == [4, 5]  # Combo (no cost) skipped
    assert first['cotizacion']['cliente']['total'] == '2800.00'  # 60 x 30 + 40 x 25
    assert first['cotizacion']['interno']['ganancia_total'] == str(60 * 17.5 + 40 * 15) + '0'
    assert first['cotizacion']['origen'] == 'agents_local'
    assert second['cotizacion']['cliente']['items'][0]['subtotal'] == '6000.00'
    assert any('Cumpleaños' in item and '6' in item for item in datos['pendientes'])
    assert 'costo' not in str(first['cotizacion']['cliente'])


def test_old_drafts_without_templates_still_work():
    datos = build_payload(WORKFLOW, profitability(), draft())['datos']
    assert datos['plantillas'] == []


def test_quote_tool_is_optional():
    from agent_engine import business_budget
    calls = []

    def select(conn, agent, *, pending_write, reads, write):
        calls.append(reads)
        if business_budget.QUOTE in reads:
            raise EngineError('business_relationships_mcp_required', 409)
        return {'business_costs': 'mcp.costs'}, {}, {'server_id': 's'}, {}
    with patch('agent_engine.business_relationships.authorized_tools', side_effect=select):
        tools, _, _, blocked = business_budget.authorized_tools(None, {'owner_id': 1, 'id': 'a'})
    assert len(calls) == 2 and blocked == {}

    def blocked_quote(conn, agent, *, pending_write, reads, write):
        return {'business_costs': 'mcp.costs'}, {}, {'server_id': 's'}, {business_budget.QUOTE: {'risk_level': 'HIGH'}}
    with patch('agent_engine.business_relationships.authorized_tools', side_effect=blocked_quote):
        assert business_budget.authorized_tools(None, {'owner_id': 1, 'id': 'a'})[3] == {}


class BudgetTemplateFlow(BudgetFlow):
    """With business_quote approved: draft -> one quote per template -> save -> readback."""

    def setUp(self):
        super().setUp()
        with self.engine.begin() as conn:
            snapshot = conn.execute(select(m.jobs.c.configuration_snapshot).where(m.jobs.c.id == self.job_id)).scalar()
            snapshot['business_budget'] = {**snapshot['business_budget'],
                                           'tools': {**TOOLS, 'business_quote': 'mcp.quote'}}
            conn.execute(m.jobs.update().where(m.jobs.c.id == self.job_id).values(configuration_snapshot=snapshot))

    def quote(self, total):
        return {'publicacion_id': 1521, 'moneda': 'MXN', 'cliente': {'items': [{'producto': 'x'}], 'total': total},
                'interno': {'ganancia_total': '1.00', 'compras': [{'proveedor': {'nombre': 'Molino GDL'}}]}}

    def test_each_template_is_quoted_in_business_then_saved(self):
        self.step('costs', 'mcp.costs', [])
        self.step('profitability', 'mcp.profit', profitability())
        _, decision, waiting = self.step('draft', 'openai.analysis', draft(plantillas=TEMPLATES))
        self.assertEqual([row['business_step'] for row in waiting], ['quote:0', 'quote:1'])
        self.assertEqual(waiting[0]['parameters'], {'publicacion_id': 1521, 'items': [
            {'producto_id': 4, 'cantidad': '60'}, {'producto_id': 5, 'cantidad': '40'}]})
        workflow, decision, waiting = self.step('quote:0', 'mcp.quote', self.quote('2800.00'))
        self.assertNotIn('payload', workflow)
        workflow, decision, waiting = self.step('quote:1', 'mcp.quote', self.quote('6000.00'))
        self.assertEqual([row['business_step'] for row in waiting], ['save', 'readback'])
        templates = workflow['payload']['datos']['plantillas']
        self.assertEqual([t['cotizacion']['cliente']['total'] for t in templates], ['2800.00', '6000.00'])
        datos = workflow['payload']['datos']
        self.step('save', 'mcp.save', {'estado': 'completado', 'publicacion_id': 1521,
                                       'clave_idempotencia': datos['clave_idempotencia']})
        workflow, decision, _ = self.step('readback', 'mcp.get', {'encontrado': True, 'publicacion_id': 1521,
                                          'clave_idempotencia': datos['clave_idempotencia'], 'presupuesto': datos})
        self.assertEqual(decision, ('ACCEPT', 'BUSINESS_BUDGET_PERSISTED'))
        self.assertEqual([t['nombre'] for t in workflow['verified']['plantillas']],
                         ['Cumpleaños 100 empanadas', 'Evento empresarial'])

    def test_bad_quote_answer_is_rejected(self):
        self.step('costs', 'mcp.costs', [])
        self.step('profitability', 'mcp.profit', profitability())
        self.step('draft', 'openai.analysis', draft(plantillas=TEMPLATES[1:]))
        workflow, decision, _ = self.step('quote:0', 'mcp.quote', {'publicacion_id': 9})
        self.assertEqual(decision, ('REJECT', 'business_budget_invalid_evidence'))


def test_regeneration_starts_fresh_only_after_a_verified_budget():
    from agent_engine.business_progress import keeps_frozen_budget
    frozen = {'payload': {'datos': {}}, 'publication_id': 1521}
    assert keeps_frozen_budget(frozen, 1521) is True                      # unfinished attempt: same budget
    assert keeps_frozen_budget({**frozen, 'verified': {'x': 1}}, 1521) is False  # verified: new estimate + templates
    assert keeps_frozen_budget(frozen, 9) is False                        # other microsite
    assert keeps_frozen_budget({}, 1521) is False


def test_completed_budget_offers_regeneration_in_the_plan():
    import inspect
    from agent_engine import business_progress
    source = inspect.getsource(business_progress._project)
    assert "entry['can_regenerate'] = bool(entry.get('budget_persisted'))" in source
    assert "or bool(entry.get('budget_persisted'))" in source
    assert "operation == BUDGET and entry.get('budget_persisted')" not in inspect.getsource(business_progress._continue_operation)
