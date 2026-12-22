"""Graba los recorridos de la demo de la oficina con el motor real.

Corre cada operación por el Dispatcher, el Manager y el TaskBox de este repositorio, en una base
descartable. Solo se simula lo externo: la respuesta de cada proveedor, el plan que devuelve la IA
y la autorización de credenciales. Lo que se graba es lo que mostraría la oficina en vivo.

    PYTHONPATH=src python tests/office_recorder.py --write
"""
from contextlib import ExitStack
from datetime import timedelta
import json
import logging
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import insert, select, update

from agent_engine import integration_models, manager_reasoning, mcp_models, models as m, office
from agent_engine.auth import Principal, SCOPES, now_utc
from agent_engine.business_progress import PREPARATION
from agent_engine.dispatcher import Dispatcher
from agent_engine.image_worker import OPERATION as IMAGES
from agent_engine.immediate_tasks import schedule_now
from agent_engine.mcp_repository import tool_id
from agent_engine.planner import Planner
from agent_engine.publication_worker import OPERATION as PUBLICATION
from agent_engine.task_box import TaskBox
from services.agent_configuration import agentes, tareas
from test_office import Endpoint, HEADERS

FILE = Path(__file__).resolve().parent.parent / 'src' / 'static' / 'oficina' / 'demo-recorridos.json'
OPERATIONS = ('scraping', 'busqueda', 'video', 'imagen', 'publicacion')
OUTCOMES = ('bien', 'reintento', 'falla', 'rechazo', 'aceptada', 'rechazada', 'correccion')
# Resultados que el Manager no da por buenos, y qué decide después una persona.
REVIEWED = {'rechazo': None, 'aceptada': 'ACCEPTED', 'rechazada': 'REJECTED', 'correccion': 'CORRECTION_REQUIRED'}
WEB_SEARCH = '11111111-1111-4111-8111-111111111111'
URL = 'https://example.com/proveedor'
LIMITS = {'max_tool_calls': 4, 'max_output_tokens': 4000, 'max_duration_seconds': 3600, 'max_corrections': 1}


def result(text='Resultado de ejemplo', **extra):
    return {'schema_version': 'agents.result.v1', 'summary': 'Resultado de ejemplo',
            'findings': [{'text': text, 'source_ids': ['s1']}],
            'sources': [{'id': 's1', 'url': URL, 'title': 'Proveedor', 'retrieved_at': '2026-01-01T00:00:00Z'}], 'warnings': [], **extra}


def answer(tool):
    """Respuesta válida de cada proveedor, según el contrato que comprueba el Manager."""
    if tool == 'dpia.business.image':
        return result(json.dumps({'illustrative': True, 'reference': 'a' * 32, 'sha256': 'b' * 64, 'size_bytes': 1000, 'task_id': str(uuid4())}))
    if tool == 'dpia.business.publication':
        return result(json.dumps({'publication_id': 9, 'microsite_id': 9, 'url': 'https://dpia.site/publicacion/9'}))
    if tool == 'dpia.video.script':
        return result(video_script={'text': 'Guion de ejemplo'})
    if tool == 'dpia.video.produce':
        return result(video={'url': 'https://example.com/v.mp4', 'provider': 'heygen', 'remote_id': 'v1', 'state': 'COMPLETED', 'script': {}, 'cost': {}})
    return result(items=[{'title': 'Harina 000', 'url': URL, 'description': 'Precio: 10 USD'}])


class Recorder(Endpoint):
    def runTest(self):
        pass

    def prepare(self):
        """Conexiones y tareas mínimas para que el motor acepte las cinco operaciones."""
        now = now_utc()
        for table in (mcp_models.servers, mcp_models.tools):
            table.create(self.engine, checkfirst=True)
        with self.engine.begin() as conn:
            for key in ('dpia-scraper', 'openai'):
                conn.execute(insert(integration_models.integrations).values(id=key, config={}, enabled=True, credential_ciphertext='x',
                                                                            revision=1, diagnostic={}, updated_at=now))
            conn.execute(insert(mcp_models.servers).values(id='22222222-2222-4222-8222-222222222222', name='Exa', endpoint_url='https://example.com/mcp',
                transport='streamable_http', auth_type='none', enabled=True, priority=1, timeout_seconds=5, revision=1,
                last_health_status='OK', created_by='test', created_at=now, updated_at=now))
            conn.execute(insert(mcp_models.tools).values(id=WEB_SEARCH, server_id='22222222-2222-4222-8222-222222222222', tool_name='web_search_exa',
                input_schema={'type': 'object', 'properties': {'query': {'type': 'string'}}}, enabled=True, risk_level='LOW',
                discovered_at=now, updated_at=now))
            conn.execute(insert(agentes).values(id=7, usuario_id=99, zona_horaria='UTC'))
            conn.execute(insert(tareas).values(id=5, agente_id=7, tipo='VIDEO_GENERAR', nombre='Video de presentación', habilitada=True, parametros={}))
            conn.execute(update(m.agents).where(m.agents.c.id == self.agent).values(legacy_agent_id=7, limits=LIMITS))

    # --- Cómo entra cada pedido -------------------------------------------------
    def start(self, operation):
        if operation in ('scraping', 'busqueda'):
            body = {'limits': LIMITS, 'instructions': 'Buscar productos: harina 000',
                    'pipeline': [{'tool': 'dpia.amazon.search', 'parameters': {'query': 'harina 000', 'country': 'Italia'}}]}
            if operation == 'busqueda':
                body = {'limits': LIMITS, 'objective': 'Comparar proveedores de productos de harina', 'skill': True, 'skill_id': 'commercial-search'}
            sent = self.client.post(f'/api/agents/v1/agents/{self.agent}/requests', headers={**HEADERS, 'Idempotency-Key': str(uuid4())}, json=body)
            assert sent.status_code == 202, sent.json
            return
        with self.engine.begin() as conn:
            if operation == 'video':
                schedule_now(conn, {'operation': 'run_existing_task_now', 'owner_id': 99, 'source_agent_id': 7, 'task_id': 5, 'request_id': str(uuid4())})
                return
            # Así los crea el armado de un negocio (business_progress).
            when = now_utc().replace(second=0, microsecond=0) + timedelta(minutes=1)
            principal = Principal(99, 'PWA_SERVICE', PREPARATION, SCOPES, True, frozenset())
            schedule, _ = Dispatcher(conn).create_schedule(principal, self.agent, {
                'timezone': 'UTC', 'frequency': 'ONCE', 'weekdays': [], 'execution_date': when.date().isoformat(),
                'execution_time': when.strftime('%H:%M'), 'delivery_time': when.strftime('%H:%M'),
                'dst_policy': 'REJECT_AMBIGUOUS_OR_NONEXISTENT',
                'request': {'objective': 'Armar el negocio', 'skill': True, 'skill_id': 'business-creation',
                            'limits': {**LIMITS, 'max_corrections': 0, 'max_tool_calls': 3 if operation == 'imagen' else 1}}}, str(uuid4()))
            extra = {'business_operation_id': IMAGES, 'business_image_direction': 'Empanadas'} if operation == 'imagen' else {
                'business_operation_id': PUBLICATION, 'business_publication': {'business_id': str(uuid4()), 'content': {}, 'photos': ['a', 'b', 'c']}}
            conn.execute(update(m.schedules).where(m.schedules.c.id == schedule['id']).values(
                definition={**schedule['definition'], 'business_content_parent': 'negocio', **extra}))

    def plan(self, planner, objective, agent, limits, job_id=None):
        planner.usage_record = dict(provider_id='openai.responses', provider_record_id='resp_x', verified=True,
                                    evidence_source='PROVIDER_RESPONSE', calls=1, input_tokens=1, output_tokens=1)
        planner.omitted_steps = []
        return [{'tool': tool_id(WEB_SEARCH), 'parameters': {'query': objective}}, {'tool': 'openai.analysis', 'parameters': {'instructions': 'Comparar'}}]

    # --- Respuestas simuladas ----------------------------------------------------
    def reason(self, box, owner, job_id):
        """La IA del Manager ya respondió; la decisión la aplica el código real."""
        with self.engine.begin() as conn:
            job = box._job(conn, owner, job_id)
            if not (job['configuration_snapshot'] or {}).get('manager_pending'):
                return
            _, _, following = manager_reasoning._state(conn, job)
            kind = 'REJECT' if self.outcome in REVIEWED else 'CONTINUE' if following else 'ACCEPT'
            action = {'tool': following[0]['tool_id'], 'parameters_json': json.dumps(following[0]['input_snapshot']['parameters'])} if kind == 'CONTINUE' else None
            decision = {'schema_version': 'manager.reasoning.v1', 'decision': kind, 'reason': 'Evaluación de ejemplo', 'objective_satisfied': kind == 'ACCEPT',
                        'evidence_urls': [URL], 'next_action': action, 'missing_information': []}
            pending = {**job['configuration_snapshot']['manager_pending'], 'state': 'RESPONDED', 'fingerprint': str(uuid4()), 'response_status': 'completed',
                       'response_text': json.dumps(decision), 'reported_output_tokens': 1, 'output_budget': 100}
            conn.execute(update(m.jobs).where(m.jobs.c.id == job_id).values(configuration_snapshot={**job['configuration_snapshot'], 'manager_pending': pending}))
        manager_reasoning.apply(box, owner, job_id)

    def decide(self, decision):
        """La persona decide por los mismos endpoints que usa la página de Ejecuciones y la API."""
        with self.engine.connect() as conn:
            job = conn.execute(select(m.jobs)).mappings().one()
            result_id = conn.execute(select(m.results.c.id)).scalar_one()
        path = f"/api/agents/v1/jobs/{job['id']}/"
        if decision == 'CORRECTION_REQUIRED':
            sent = self.client.post(path + 'review', headers=HEADERS, json={'decision': decision, 'expected_revision': job['revision'],
                                                                          'reason_codes': ['RESULT_OBJECTIVE_NOT_SATISFIED']})
        else:
            sent = self.client.post(path + 'assessment', headers=HEADERS, json={'result_id': result_id, 'decision': decision})
        assert sent.status_code == 200, sent.json

    def tick(self):
        with self.engine.begin() as conn:
            Dispatcher(conn, now=self.clock()).tick()

    def record(self, operation, outcome):
        self.outcome, self.delay = outcome, timedelta(0)
        self.clock = lambda: (now_utc() + self.delay).replace(microsecond=0)
        with self.engine.begin() as conn:
            for table in (m.deliveries, m.reviews, m.outbox, m.usage, m.events, m.results, m.workers, m.attempts, m.tasks, m.jobs, m.schedules):
                conn.execute(table.delete())
        box = TaskBox(self.engine, clock=self.clock)
        capability = lambda tool: 'mcp' if tool.startswith('mcp.') else office.TOOL_CAPABILITY[tool]
        with ExitStack() as stack:
            stack.enter_context(patch.object(Planner, 'plan', lambda planner, *args, **options: self.plan(planner, *args, **options)))
            stack.enter_context(patch.object(TaskBox, 'authorized', lambda b, conn, job, task, **options: SimpleNamespace(
                capability=capability(task['tool_id']), provider='simulado')))
            stack.enter_context(patch.object(manager_reasoning, 'resume', self.reason))
            self.start(operation)
            self.delay = timedelta(minutes=2)  # Pasa la hora de las programadas.
            for _ in range(2):
                self.tick()
            for turn in range(30):
                with self.engine.connect() as conn:
                    job = conn.execute(select(m.jobs)).mappings().one()
                    row = conn.execute(select(m.outbox, m.tasks.c.tool_id).join(m.tasks, m.tasks.c.id == m.outbox.c.task_id)
                                       .where(m.tasks.c.state == 'PENDING').order_by(m.tasks.c.position)).mappings().first()
                if job['state'] not in ('QUEUED', 'RUNNING') or row is None:
                    break
                worker = f'worker-{turn}'
                box.register_worker(worker, [row['capability']])
                self.delay += timedelta(seconds=65)  # Espera del reintento.
                message = SimpleNamespace(owner_id=99, job_id=job['id'], task_id=row['task_id'], outbox_id=row['id'])
                decision, lease = box.claim(worker, row['capability'], message)
                if decision != 'LEASE':
                    break
                self.delay += timedelta(seconds=2)
                if outcome == 'falla' or (outcome == 'reintento' and turn == 0):
                    box.failed(lease, error_code='HANDLER_FAILED')
                else:
                    box.complete(lease, answer(row['tool_id']))
                self.delay += timedelta(seconds=2)
            for _ in range(3):
                self.tick()
            if REVIEWED.get(outcome):
                self.decide(REVIEWED[outcome])
                for _ in range(3):
                    self.tick()
        office._cache.clear()
        data = self.client.get('/api/agents/v1/office').json['jobs'][0]
        return {'operacion': operation, 'resultado': outcome, 'estado': data['state'], 'skill': data['skill'], 'espera': data['hold'],
                'recorrido': [{'sala': s['room'], 'texto': s['text'], 'resultado': s['result'], 'motivo': s['reason'],
                               'herramienta': s['tool']} for s in data['stops']]}

    def everything(self):
        self.prepare()
        with patch('agent_engine.owner_identity.owner_email', return_value='demo@example.com'):
            tools = self.client.get('/api/agents/v1/office/operations').json['tools']
        routes = [self.record(operation, outcome) for operation in OPERATIONS for outcome in OUTCOMES
                  # Solo hay evaluación con IA donde el Manager la usa: scraping y búsquedas.
                  if outcome not in REVIEWED or operation in ('scraping', 'busqueda')]
        return {'nota': 'Generado por tests/office_recorder.py con el motor real. No editar a mano.',
                'herramientas': [{**tool, 'enabled': True} for tool in tools], 'recorridos': routes}


def record():
    logging.disable(logging.ERROR)
    case = Recorder()
    case.setUp()
    try:
        return case.everything()
    finally:
        case.doCleanups()
        logging.disable(logging.NOTSET)


if __name__ == '__main__':
    data = record()
    for route in data['recorridos']:
        print(route['operacion'], route['resultado'], route['estado'], ' > '.join(s['sala'] + ('!' if s['resultado'] == 'error' else '') for s in route['recorrido']))
    if '--write' in sys.argv:
        FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
