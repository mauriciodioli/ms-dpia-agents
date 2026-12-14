"""Plan and run against disposable SQL with simulated Codex and MCP peers."""
from collections import deque
from datetime import timedelta
import json
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import create_engine, event, select, text

from agent_engine import init_app, models as m, mcp_models as mm
from agent_engine.auth import now_utc
from agent_engine.contracts import RESULT
from agent_engine.integration_models import integrations
from agent_engine.manager_reasoning import SCHEMA
from agent_engine.mcp_repository import tool_id
from agent_engine.mcp_runtime import MCPHandler
from agent_engine.mcp_service import MCPService
from agent_engine.mcp_transport import MCPClient, VERSION
from agent_engine.outbox import OutboxPublisher
from agent_engine.streams import RedisStreams
from agent_engine.task_box import TaskBox
from agent_engine.worker import Handler, HandlerRegistry, Worker

API = '/api/agents/v1'
HEADERS = {'X-DPIA-Action': 'manage-agents', 'Origin': 'http://localhost'}
MCP_HEADERS = {**HEADERS, 'X-DPIA-Action': 'manage-mcp'}
LIMITS = {'max_tool_calls': 4, 'max_output_tokens': 4000, 'max_duration_seconds': 300, 'max_corrections': 0}
URL = 'https://catalog.example.org.uk/item/9'
EXA_SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['query'],
              'properties': {'query': {'type': 'string'}}}
BUSINESS_SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['publicacion_id'],
                   'properties': {'publicacion_id': {'type': 'integer', 'minimum': 1}}}
GUIDANCE = 'Cross-check persisted product and supplier identifiers. ' * 26


def decision(**changes):
    return {'schema_version': 'manager.reasoning.v1', 'decision': 'ACCEPT',
            'reason': 'Verified persisted records', 'objective_satisfied': True,
            'evidence_urls': [], 'next_action': None, 'missing_information': [], **changes}


class DynamicMCPPlanningTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)

        @event.listens_for(self.engine, 'before_cursor_execute', retval=True)
        def sqlite_skill_lock(conn, cursor, statement, parameters, context, executemany):
            # SkillRepository uses textual MySQL locking SQL. SQLite's
            # isolated, single-threaded fixture does not need row locks.
            if 'FROM ae_skills s JOIN ae_skill_versions' in statement:
                statement = statement.removesuffix(' FOR UPDATE')
            return statement, parameters

        with self.engine.begin() as conn:
            conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOL, roll VARCHAR(30))'))
            conn.execute(text("INSERT INTO usuarios VALUES (99,1,'admin'), (22,1,'regular')"))
            conn.execute(text('CREATE TABLE ae_skills (id VARCHAR(36) PRIMARY KEY, owner_id INTEGER, '
                              'slug TEXT, name TEXT, description TEXT, enabled BOOL, current_version INTEGER)'))
            conn.execute(text('CREATE TABLE ae_skill_versions (skill_id VARCHAR(36), version INTEGER, instructions TEXT, '
                              'PRIMARY KEY (skill_id, version))'))
        m.metadata.create_all(self.engine)
        mm.metadata.create_all(self.engine)
        integrations.metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(integrations.insert().values(id='codex', enabled=True, revision=1, diagnostic={},
                updated_at=now_utc(), config={'model': 'gpt-6.2-sol', 'timeout_seconds': 5, 'max_output_tokens': 4000}))
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY='test-session-only', DPIA_CODEX_ENABLED=True,
                               AGENTS_INTEGRATION_MASTER_KEY=Fernet.generate_key().decode())
        self.app.extensions['agent_engine_engine'] = self.engine
        init_app(self.app)

        self.client = self.app.test_client()
        self.login(99)
        self.calls = []
        self.remote_tools = {}
        self.app.extensions['mcp_service'] = MCPService(self.engine, self.app.config, client_factory=self.mcp_client)
        for target in ('pymysql.connections.Connection.connect', 'requests.sessions.Session.request',
                       'agent_engine.mcp_transport.PinnedHTTPS.connect'):
            guard = patch(target, side_effect=AssertionError('External I/O forbidden'))
            guard.start()
            self.addCleanup(guard.stop)
        self.agent = self.create_agent('Planning agent')
        self.other_agent = self.create_agent('Other agent')
        self.login(22)
        other_owner_agent = self.create_agent('Other owner agent')
        self.login(99)
        self.exa = self.register('exa', {'web_search_exa': EXA_SCHEMA})
        self.business = self.register('business', {'business_summary': BUSINESS_SCHEMA,
                                                  'business_initialize': BUSINESS_SCHEMA,
                                                  'business_costs': BUSINESS_SCHEMA})
        self.grant(self.business, 'business_summary', self.agent, approved=False, expected=403)
        self.grant(self.business, 'business_summary', self.agent)
        self.grant(self.business, 'business_initialize', self.other_agent)
        self.grant(self.business, 'business_costs', other_owner_agent, owner_id=22)
        created = self.client.post(API + '/skills', headers=HEADERS,
            json={'slug': 'commercial-fixture', 'name': 'Commercial fixture', 'instructions': GUIDANCE})
        self.assertEqual(created.status_code, 201, created.json)

    def mcp_client(self, server, credential):
        def fake_http(url, timeout):
            def post(headers, body, notification=False):
                self.assertEqual(headers['Authorization'], 'Bearer fixture-mcp-token')
                method = body['method']
                if notification:
                    return {}, {}
                if method == 'initialize':
                    result = {'protocolVersion': VERSION, 'capabilities': {'tools': {}}}
                elif method == 'tools/list':
                    result = {'tools': self.remote_tools[url]}
                else:
                    self.assertEqual(method, 'tools/call')
                    name = body['params']['name']
                    self.calls.append((name, body['params']['arguments']))
                    record = {'title': 'Persisted catalog', 'publicacion_id': 9}
                    if name == 'web_search_exa':
                        record['url'] = URL
                    structured = {'items': [record]} if name == 'web_search_exa' else record
                    result = {'content': [{'type': 'text', 'text': json.dumps(structured)}], 'structuredContent': structured}
                return {'jsonrpc': '2.0', 'id': body['id'], 'result': result}, {}
            return Mock(post=post)
        return MCPClient(server, credential, http_factory=fake_http)

    def login(self, owner):
        with self.client.session_transaction() as session:
            session['user_id'] = owner

    def create_agent(self, name):
        response = self.client.post(API + '/agents', headers=HEADERS,
            json={'name': name, 'instructions': 'Use authorized evidence', 'timezone': 'UTC',
                  'capabilities': ['openai.analysis'], 'limits': LIMITS})
        self.assertEqual(response.status_code, 201, response.json)
        agent = response.json['agent']
        activated = self.client.post(API + '/agents/' + agent['id'] + '/activate', headers=HEADERS,
                                     json={'expected_revision': agent['revision']})
        self.assertEqual(activated.status_code, 200, activated.json)
        return agent

    def register(self, host, definitions):
        endpoint = f'https://{host}.example.org.uk/mcp'
        self.remote_tools[endpoint] = [{'name': name, 'description': 'Fixture ' + name, 'inputSchema': schema}
                                       for name, schema in definitions.items()]
        response = self.client.post(API + '/mcp/servers', headers=MCP_HEADERS,
            json={'name': host, 'endpoint_url': endpoint, 'transport': 'streamable_http',
                  'auth_type': 'bearer', 'credential': 'fixture-mcp-token', 'enabled': False,
                  'priority': 10, 'timeout_seconds': 5})
        self.assertEqual(response.status_code, 201, response.json)
        server = response.json['server']
        tools = {}
        for tool in response.json['tools']:
            name = tool['tool_name']
            configured = self.client.patch(API + '/mcp/tools/' + tool['id'], headers=MCP_HEADERS,
                json={'expected_revision': server['revision'], 'enabled': True,
                      'risk_level': 'LOW' if name == 'web_search_exa' else 'HIGH'})
            self.assertEqual(configured.status_code, 200, configured.json)
            server = configured.json['server']
            tools[name] = tool['id']
        enabled = self.client.patch(API + '/mcp/servers/' + server['id'] + '/status', headers=MCP_HEADERS,
            json={'expected_revision': server['revision'], 'enabled': True})
        self.assertEqual(enabled.status_code, 200, enabled.json)
        return {'server': enabled.json['server'], 'tools': tools}

    def grant(self, provider, name, agent, owner_id=99, expected=200, approved=True):
        response = self.client.put(API + '/mcp/tools/' + provider['tools'][name] + '/grants/' + agent['id'],
            headers=MCP_HEADERS, json={'expected_revision': provider['server']['revision'], 'enabled': True,
                                      'approved': approved, 'owner_id': owner_id})
        self.assertEqual(response.status_code, expected, response.json)
        if expected == 200:
            provider['server'] = response.json['server']

    def submit(self, agent=None, explicit=True):
        agent = agent or self.agent
        return self.client.post(API + '/agents/' + agent['id'] + '/requests',
            headers={**HEADERS, 'Idempotency-Key': str(uuid4())},
            json={'skill': True, 'objective': 'Verificar productos del catálogo comercial',
                  'limits': LIMITS, **({'skill_id': 'commercial-fixture'} if explicit else {})})

    @staticmethod
    def planned_step(tool, **params):
        return {'tool': tool_id(tool), 'parameters_json': json.dumps(params)}

    def worker(self):
        messages = deque()
        redis = Mock()
        redis.xadd.side_effect = lambda key, fields: (messages.append(('1-0', fields)) or '1-0')
        redis.xautoclaim.return_value = ('0-0', [])
        redis.xreadgroup.side_effect = lambda *args, **kwargs: [('mcp', [messages.popleft()])] if messages else []
        streams = RedisStreams(redis)
        box = TaskBox(self.engine, clock=lambda: now_utc() + timedelta(seconds=1))
        handlers = HandlerRegistry()
        handlers.mcp_handler = Handler(MCPHandler(self.engine, self.app.config, client_factory=self.mcp_client),
                                       RESULT, requires_provider_grant=False)
        return Worker(box, streams, handlers, ['mcp'], auto_heartbeat=False), OutboxPublisher(box, streams)

    def test_planner_worker_and_codex_use_authorized_tools_and_frozen_skill(self):
        exa_id = self.exa['tools']['web_search_exa']
        business_id = self.business['tools']['business_summary']
        calls = []

        def codex(prompt, objective, **kwargs):
            calls.append(prompt)
            if objective == 'Execution planning':
                payload = json.loads(prompt.split('\n\nInput:\n', 1)[1].split('\n\nRespond', 1)[0])
                offered = {tool['id']: tool for tool in payload['available_tools']}
                self.assertIn(GUIDANCE, payload['task_instructions'])
                self.assertEqual(offered[tool_id(exa_id)]['schema'], EXA_SCHEMA)
                self.assertEqual(offered[tool_id(business_id)]['schema'], BUSINESS_SCHEMA)
                self.assertEqual(offered[tool_id(business_id)]['description'], 'Fixture business_summary')
                self.assertNotIn(tool_id(self.business['tools']['business_initialize']), offered)
                self.assertNotIn(tool_id(self.business['tools']['business_costs']), offered)
                return {'output': {'steps': [self.planned_step(exa_id, query='supplier catalog'),
                                             self.planned_step(business_id, publicacion_id=9)]}}
            inputs, schema = prompt.split('\n\nInput:\n', 1)[1].rsplit('\n', 1)
            context = json.loads(inputs.split('\n\nReturn a single JSON object', 1)[0])
            self.assertEqual(json.loads(schema), SCHEMA)
            self.assertEqual(context['request']['planning_skill'],
                             {'id': 'commercial-fixture', 'version': '1', 'instructions': GUIDANCE})
            if len(context['previous_results']) == 1:
                return {'output': decision(decision='CONTINUE', objective_satisfied=False, evidence_urls=[URL],
                                           next_action=self.planned_step(business_id, publicacion_id=9))}
            return {'output': decision()}

        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request', side_effect=codex):
            submitted = self.submit()
            self.assertEqual(submitted.status_code, 202, submitted.json)
            job_id = submitted.json['job']['id']
            edited = self.client.patch(API + '/skills/commercial-fixture', headers=HEADERS,
                json={'expected_version': 1, 'name': 'Commercial fixture', 'instructions': 'Version two only'})
            self.assertEqual(edited.status_code, 200, edited.json)
            with self.app.app_context():
                worker, publisher = self.worker()
                for _ in range(2):
                    self.assertEqual(publisher.publish_batch()['published'], 1)
                    self.assertEqual(worker.work_once(), ['COMPLETED'])

        self.assertEqual(len(calls), 3)
        self.assertEqual(self.calls, [('web_search_exa', {'query': 'supplier catalog'}),
                                      ('business_summary', {'publicacion_id': 9})])
        with self.engine.connect() as conn:
            job = conn.execute(select(m.jobs).where(m.jobs.c.id == job_id)).mappings().one()
            self.assertIsNone(job.error_code)
            self.assertEqual(job.configuration_snapshot['manager_semantic_decision']['decision'], 'ACCEPT')
            self.assertEqual(job.configuration_snapshot['planning_skill']['version'], '1')

    def test_rejects_ungranted_tool_and_parameters_outside_mcp_schema(self):
        for step in (self.planned_step(self.business['tools']['business_initialize'], publicacion_id=9),
                     self.planned_step(self.business['tools']['business_summary'], publicacion_id='9')):
            with self.subTest(step=step), patch('agent_engine.codex_transport.CodexBridgeHTTP.request',
                                               return_value={'output': {'steps': [step]}}):
                rejected = self.submit()
                self.assertEqual(rejected.status_code, 502, rejected.json)
                self.assertEqual(rejected.json['error'], 'planner_invalid_response')
        self.assertEqual(self.calls, [])

    def test_auto_selection_sends_and_persists_full_skill(self):
        def codex(prompt, **kwargs):
            context = json.loads(prompt.split('\n\nInput:\n', 1)[1].split('\n\nRespond', 1)[0])
            selected = next(skill for skill in context['available_skills'] if skill['id'] == 'commercial-fixture')
            self.assertEqual(selected['guidance'], GUIDANCE)
            return {'output': {'steps': [self.planned_step(self.business['tools']['business_summary'], publicacion_id=9)],
                               'skill_id': selected['id']}}
        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request', side_effect=codex):
            submitted = self.submit(explicit=False)
        self.assertEqual(submitted.status_code, 202, submitted.json)
        with self.engine.connect() as conn:
            snapshot = conn.execute(select(m.jobs.c.configuration_snapshot)).scalar_one()
        self.assertEqual(snapshot['planning_skill']['instructions'], GUIDANCE)

    def test_invalid_codex_response_persists_path_without_provider_data(self):
        marker = 'fixture-sensitive-value'
        output = decision(next_action={'tool': 'mcp.fixture', 'parameters_json': {'token': marker}},
                          **{marker: marker})
        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request', side_effect=[
            {'output': {'steps': [self.planned_step(self.business['tools']['business_summary'], publicacion_id=9)]}},
            {'output': output},
        ]), self.assertLogs(self.app.logger, level='WARNING') as logs:
            submitted = self.submit()
            self.assertEqual(submitted.status_code, 202, submitted.json)
            with self.app.app_context():
                worker, publisher = self.worker()
                self.assertEqual(publisher.publish_batch()['published'], 1)
                self.assertEqual(worker.work_once(), ['COMPLETED'])
        with self.engine.connect() as conn:
            job = conn.execute(select(m.jobs)).mappings().one()
        self.assertEqual(job.error_code, 'MANAGER_REASONING_INVALID_RESPONSE')
        failure = job.configuration_snapshot['manager_failure']
        self.assertIn({'stage': 'codex_adapter', 'path': '/next_action/parameters_json', 'violation': 'type'},
                      failure['diagnostics'])
        self.assertIn({'stage': 'codex_adapter', 'path': '/', 'violation': 'additionalProperties'},
                      failure['diagnostics'])
        self.assertNotIn(marker, json.dumps(failure))
        self.assertNotIn(marker, '\n'.join(logs.output))
