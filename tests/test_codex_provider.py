"""Tests for OpenAI Codex provider integration."""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock
from uuid import uuid4
from cryptography.fernet import Fernet
from sqlalchemy import delete, create_engine

from agent_engine import models as m
from agent_engine.integration_models import metadata
from agent_engine.integrations import IntegrationService
from agent_engine.errors import EngineError
from agent_engine.codex_transport import CodexBridgeHTTP, probe_codex_bridge
from agent_engine.provider_transport import probe


class CodexTransportTests(unittest.TestCase):
    """Test Codex Bridge transport layer."""

    def setUp(self):
        self.config = {
            'DPIA_CODEX_ENABLED': True,
            'DPIA_CODEX_SOCKET': '/tmp/test-codex.sock',
            'DPIA_CODEX_TIMEOUT_SECONDS': 30,
            'DPIA_CODEX_MODEL': 'gpt-6.2-sol',
            'DPIA_CODEX_MAX_REQUEST_BYTES': 262144,
            'DPIA_CODEX_MAX_RESPONSE_BYTES': 1048576,
        }

    def test_codex_bridge_unavailable_when_socket_missing(self):
        """Bridge should report unavailable when socket doesn't exist."""
        bridge = CodexBridgeHTTP(self.config)
        self.assertFalse(bridge.available())

    def test_codex_bridge_request_fails_when_unavailable(self):
        """Bridge request should fail with proper error when unavailable."""
        bridge = CodexBridgeHTTP(self.config)
        with self.assertRaises(EngineError) as ctx:
            bridge.request('test prompt', 'test objective', 'gpt-6.2-sol')
        self.assertEqual(ctx.exception.code, 'codex_bridge_unavailable')

    @patch('socket.socket')
    def test_codex_bridge_timeout(self, mock_socket_class):
        """Bridge should handle socket timeout properly."""
        import socket
        mock_socket = MagicMock()
        mock_socket_class.return_value.__enter__.return_value = mock_socket
        mock_socket.connect.side_effect = socket.timeout()

        # Create a mock socket path
        with patch('pathlib.Path.exists', return_value=True):
            with patch('pathlib.Path.is_socket', return_value=True):
                bridge = CodexBridgeHTTP(self.config)
                with self.assertRaises(EngineError) as ctx:
                    bridge.request('test prompt', 'test objective', 'gpt-6.2-sol')
                self.assertEqual(ctx.exception.code, 'codex_timeout')

    def test_probe_codex_bridge_unavailable(self):
        """Probe should report bridge unavailable when socket missing."""
        result = probe_codex_bridge(self.config)
        self.assertFalse(result['healthy'])
        self.assertFalse(result['bridge_available'])
        self.assertEqual(result['error'], 'codex_bridge_unavailable')


class CodexProviderTests(unittest.TestCase):
    """Test Codex provider integration."""

    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        m.metadata.create_all(self.engine)
        metadata.create_all(self.engine)
        self.config = {
            'AGENTS_INTEGRATION_MASTER_KEY': Fernet.generate_key().decode(),
            'DPIA_CODEX_ENABLED': True,
            'DPIA_CODEX_SOCKET': '/tmp/test-codex.sock',
            'DPIA_CODEX_TIMEOUT_SECONDS': 30,
            'DPIA_CODEX_MODEL': 'gpt-6.2-sol',
        }
        self.service = IntegrationService(self.engine, self.config)

    def test_codex_provider_registered(self):
        """Codex should be registered in PROVIDERS."""
        from agent_engine.integrations import PROVIDERS
        self.assertIn('codex', PROVIDERS)
        self.assertEqual(PROVIDERS['codex']['provider'], 'openai.codex')
        self.assertEqual(PROVIDERS['codex']['tool'], 'openai.analysis')
        self.assertEqual(PROVIDERS['codex']['capability'], 'analysis')

    def test_codex_defaults_configuration(self):
        """Codex should have proper default configuration."""
        with self.engine.connect() as conn:
            defaults = self.service.defaults('codex')
        self.assertEqual(defaults['model'], 'gpt-6.2-sol')
        self.assertEqual(defaults['timeout_seconds'], 30)
        self.assertEqual(defaults['max_output_tokens'], 2000)

    def test_codex_valid_config(self):
        """Codex should validate configuration properly."""
        config = {
            'model': 'gpt-6.2-sol',
            'timeout_seconds': 60,
            'max_output_tokens': 2000
        }
        result = self.service.valid_config('codex', config)
        self.assertEqual(result['model'], 'gpt-6.2-sol')
        self.assertEqual(result['timeout_seconds'], 60)

    def test_codex_invalid_timeout(self):
        """Codex should reject invalid timeout."""
        config = {
            'model': 'gpt-6.2-sol',
            'timeout_seconds': 2,  # Too low
            'max_output_tokens': 2000
        }
        with self.assertRaises(EngineError):
            self.service.valid_config('codex', config)

    def test_codex_provider_in_response(self):
        """Provider info should identify Codex properly."""
        with self.engine.connect() as conn:
            row = self.service.row(conn, 'codex')
            public = self.service.public(conn, 'codex', row)
        self.assertEqual(public['provider'], 'openai.codex')
        self.assertTrue(public['internal_only'])
        self.assertEqual(public['diagnostic_scope'], 'codex_bridge_only')

    def test_codex_disabled_by_default(self):
        """Codex should be disabled by default."""
        with self.engine.connect() as conn:
            row = self.service.row(conn, 'codex')
        self.assertFalse(row['enabled'])

    def test_codex_provider_probe_with_mock(self):
        """Probe should work with mocked bridge."""
        config = {
            'model': 'gpt-6.2-sol',
            'timeout_seconds': 30,
            'max_output_tokens': 2000
        }

        with patch('agent_engine.provider_transport.probe_codex_bridge') as mock_probe:
            mock_probe.return_value = {
                'authenticated': True,
                'healthy': True,
                'permissions_ok': True,
                'latency_ms': 150,
                'bridge_available': True,
            }

            http = Mock()
            result = probe('codex', config, None, http)
            self.assertTrue(result['healthy'])
            self.assertTrue(result['permissions_ok'])

    def test_provider_access_check_codex(self):
        """Provider access should handle Codex properly."""
        from agent_engine.provider_access import can_use, available
        
        with self.engine.connect() as conn:
            # Codex not configured initially
            self.assertFalse(available(conn, 'codex'))
            
            # Create a mock agent
            agent = {
                'owner_id': 'test-owner',
                'id': str(uuid4()),
            }
            self.assertFalse(can_use(conn, agent, 'codex'))


class EngineSelectionTests(unittest.TestCase):
    """Global reasoning engine selection: OpenAI Responses and Codex are
    mutually exclusive, selected via /integrations, and persisted in the DB
    (no container restart required)."""

    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        m.metadata.create_all(self.engine)
        metadata.create_all(self.engine)
        self.config = {
            'AGENTS_INTEGRATION_MASTER_KEY': Fernet.generate_key().decode(),
            'DPIA_CODEX_ENABLED': True,
        }
        self.service = IntegrationService(self.engine, self.config)

    def _enable(self, provider):
        with self.engine.connect() as conn:
            row = self.service.row(conn, provider)
        return self.service.mutate(provider, row['revision'], {'enabled': True}, 'admin-test', 'ENABLED')

    def test_active_reasoning_provider_defaults_to_openai(self):
        """With neither engine toggled, OpenAI Responses remains the default
        (matches pre-Codex behavior; no change for existing deployments)."""
        from agent_engine.integrations import active_reasoning_provider
        with self.engine.connect() as conn:
            self.assertEqual(active_reasoning_provider(conn), 'openai.responses')

    def test_active_reasoning_provider_switches_to_codex_when_enabled(self):
        from agent_engine.integrations import active_reasoning_provider
        self._enable('codex')
        with self.engine.connect() as conn:
            self.assertEqual(active_reasoning_provider(conn), 'openai.codex')

    def test_enabling_codex_disables_openai(self):
        """Toggling Codex on in /integrations must untick OpenAI automatically,
        atomically (same transaction as _switch_engine, mirroring diagnose())."""
        self._enable('openai')
        with self.engine.connect() as conn:
            self.assertTrue(self.service.row(conn, 'openai')['enabled'])
            codex_row = self.service.row(conn, 'codex')
        self.service._switch_engine('codex', codex_row['revision'], {'enabled': True}, 'admin-test', 'ENABLED')
        with self.engine.connect() as conn:
            self.assertFalse(self.service.row(conn, 'openai')['enabled'])
            self.assertTrue(self.service.row(conn, 'codex')['enabled'])

    def test_enabling_openai_disables_codex(self):
        """Toggling OpenAI back on must untick Codex automatically, atomically."""
        self._enable('codex')
        with self.engine.connect() as conn:
            self.assertTrue(self.service.row(conn, 'codex')['enabled'])
            openai_row = self.service.row(conn, 'openai')
        self.service._switch_engine('openai', openai_row['revision'], {'enabled': True}, 'admin-test', 'ENABLED')
        with self.engine.connect() as conn:
            self.assertFalse(self.service.row(conn, 'codex')['enabled'])
            self.assertTrue(self.service.row(conn, 'openai')['enabled'])

    def test_engine_switch_rolls_back_atomically_on_revision_conflict(self):
        """A failure mid-switch (stale/incorrect expected revision for the
        provider being enabled) must leave the PRIOR state fully intact: the
        counterpart's disable step must roll back together with the failed
        update, never leaving both engines disabled nor a half-applied
        switch."""
        self._enable('openai')
        with self.engine.connect() as conn:
            codex_row = self.service.row(conn, 'codex')
        with self.assertRaises(EngineError) as ctx:
            self.service._switch_engine('codex', codex_row['revision'] + 5, {'enabled': True}, 'admin-test', 'ENABLED')
        self.assertEqual(ctx.exception.code, 'revision_conflict')
        with self.engine.connect() as conn:
            self.assertTrue(self.service.row(conn, 'openai')['enabled'])
            self.assertFalse(self.service.row(conn, 'codex')['enabled'])

    def test_require_any_engine_enabled_blocks_when_neither_enabled(self):
        """The shared Analysis capability stays fail-closed, as before, when
        no admin has enabled either reasoning engine."""
        from agent_engine.integrations import require_any_engine_enabled
        with self.engine.connect() as conn:
            with self.assertRaises(EngineError) as ctx:
                require_any_engine_enabled(conn)
        self.assertEqual(ctx.exception.code, 'integration_disabled')

    def test_require_any_engine_enabled_passes_with_codex_alone(self):
        """Analysis must keep working when Codex is the selected engine, even
        though OpenAI Responses itself is disabled by the mutual exclusion."""
        from agent_engine.integrations import require_any_engine_enabled
        self._enable('codex')
        with self.engine.connect() as conn:
            require_any_engine_enabled(conn)  # must not raise


class CodexReasonerTests(unittest.TestCase):
    """Test Codex as a reasoning provider."""

    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        metadata.create_all(self.engine)
        self.config = {
            'AGENTS_INTEGRATION_MASTER_KEY': Fernet.generate_key().decode(),
            'DPIA_CODEX_ENABLED': True,
            'DPIA_CODEX_SOCKET': '/tmp/test-codex.sock',
        }
        self.service = IntegrationService(self.engine, self.config)

    def test_codex_reasoner_selection(self):
        """reasoner() selects CodexReasoner for the resolved global engine."""
        from agent_engine.manager_reasoning import reasoner, CodexReasoner

        row = {
            'config': {
                'model': 'gpt-6.2-sol',
                'timeout_seconds': 30,
                'max_output_tokens': 2000
            }
        }

        r = reasoner(self.service, row, None, 'openai.codex')
        self.assertIsInstance(r, CodexReasoner)

    def test_codex_reasoner_disabled_raises_error(self):
        """Manager should raise error when Codex disabled, even if selected."""
        from agent_engine.manager_reasoning import reasoner
        
        config = self.config.copy()
        config['DPIA_CODEX_ENABLED'] = False
        service = IntegrationService(self.engine, config)
        
        row = {'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30}}
        
        with self.assertRaises(EngineError) as ctx:
            reasoner(service, row, None, 'openai.codex')
        self.assertEqual(ctx.exception.code, 'MANAGER_REASONING_PROVIDER_UNAVAILABLE')

    def test_codex_reasoner_decide_parses_bridge_output_field(self):
        """The Bridge always wraps Codex's parsed stdout as {'output': ...},
        never as {'text': ...}; decide() must read 'output', not 'text'."""
        from agent_engine.manager_reasoning import CodexReasoner
        decision = {
            'schema_version': 'manager.reasoning.v1', 'decision': 'ACCEPT', 'reason': 'Evidencia suficiente.',
            'objective_satisfied': True, 'evidence_urls': [], 'next_action': None, 'missing_information': []
        }
        row = {'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30}}
        instance = CodexReasoner(self.service, row, self.config)
        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request') as mock_request:
            mock_request.return_value = {'error': False, 'output': decision, 'model': 'gpt-6.2-sol', 'latency_ms': 42}
            result = instance.decide('some compacted input', 500)
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(result['id'].startswith('resp_'))
        self.assertIsInstance(result['usage']['input_tokens'], int)
        self.assertIsInstance(result['usage']['output_tokens'], int)
        parsed_back = json.loads(result['output'][0]['content'][0]['text'])
        self.assertEqual(parsed_back, decision)

    def test_codex_reasoner_decide_rejects_schema_mismatch(self):
        """A Bridge response whose parsed output does not match the manager
        reasoning schema must be rejected, not silently accepted."""
        from agent_engine.manager_reasoning import CodexReasoner
        row = {'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30}}
        instance = CodexReasoner(self.service, row, self.config)
        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request') as mock_request:
            mock_request.return_value = {'error': False, 'output': {'unexpected': 'shape'}, 'model': 'gpt-6.2-sol'}
            with self.assertRaises(EngineError) as ctx:
                instance.decide('some compacted input', 500)
        self.assertEqual(ctx.exception.code, 'MANAGER_REASONING_INVALID_RESPONSE')


class AnalysisEngineSelectionTests(unittest.TestCase):
    """The Analysis worker tool (openai.analysis) must also honor the selected
    global engine, and never depend on an OpenAI credential when Codex is
    selected."""

    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        m.metadata.create_all(self.engine)
        metadata.create_all(self.engine)
        self.config = {'AGENTS_INTEGRATION_MASTER_KEY': Fernet.generate_key().decode(), 'DPIA_CODEX_ENABLED': True}
        self.service = IntegrationService(self.engine, self.config)

    def test_codex_analysis_extracts_summary_field(self):
        """_codex_analysis must read the Bridge's {'output': {'summary': ...}}
        and never require an OpenAI secret/model."""
        from agent_engine.provider_handlers import ProviderHandlers
        handlers = ProviderHandlers(self.service)
        context = MagicMock()
        row = {'revision': 3, 'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30, 'max_output_tokens': 2000}}
        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request') as mock_request:
            mock_request.return_value = {'error': False, 'output': {'summary': 'Análisis de la evidencia.'}}
            text = handlers._codex_analysis(row, 'instructions', {'k': 'v'}, 500, context)
        self.assertEqual(text, 'Análisis de la evidencia.')
        context.mark_submitting.assert_called_once_with(3)
        context.mark_submitted.assert_called_once()
        self.assertTrue(context.mark_submitted.call_args[0][0].startswith('codex_'))

    def test_codex_analysis_rejects_response_without_summary(self):
        from agent_engine.provider_handlers import ProviderHandlers
        handlers = ProviderHandlers(self.service)
        context = Mock()
        row = {'revision': 1, 'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30, 'max_output_tokens': 2000}}
        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request') as mock_request:
            mock_request.return_value = {'error': False, 'output': {'wrong_key': 'x'}}
            with self.assertRaises(EngineError) as ctx:
                handlers._codex_analysis(row, 'instructions', {'k': 'v'}, 500, context)
        self.assertEqual(ctx.exception.code, 'provider_invalid_response')

    def test_codex_analysis_records_usage_under_codex_provider_id(self):
        """Consumption must be attributed to 'openai.codex', never silently
        recorded as 'openai.responses' regardless of which engine answered,
        and the estimated token counts must never be marked verified."""
        from agent_engine.provider_handlers import ProviderHandlers
        handlers = ProviderHandlers(self.service)
        context = Mock()
        row = {'revision': 1, 'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30, 'max_output_tokens': 2000}}
        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request') as mock_request, \
             patch.object(ProviderHandlers, 'record_usage') as mock_record:
            mock_request.return_value = {'error': False, 'output': {'summary': 'ok'}}
            handlers._codex_analysis(row, 'instructions', {'k': 'v'}, 500, context)
        mock_record.assert_called_once()
        self.assertEqual(mock_record.call_args[0][1], 'openai.codex')
        self.assertFalse(mock_record.call_args.kwargs['verified'])
        self.assertEqual(mock_record.call_args.kwargs['evidence_source'], 'CODEX_ESTIMATED')

    def test_record_usage_defaults_remain_verified_for_other_providers(self):
        """Regression guard: the new verified/evidence_source parameters must
        default to the prior behavior (verified=True, PROVIDER_RESPONSE) for
        every other existing caller (scraper, OpenAI analysis, etc.)."""
        from agent_engine.provider_handlers import ProviderHandlers
        handlers = ProviderHandlers(self.service)
        context = MagicMock()
        with patch('agent_engine.provider_handlers.get_db_session') as opened:
            handlers.record_usage(context, 'dpia.scraper', 'ref-1')
        opened.assert_called_once_with(context.box.engine)
        conn = opened.return_value.__enter__.return_value.connection.return_value
        inserted = conn.execute.call_args[0][0]
        compiled = inserted.compile().params
        self.assertTrue(compiled['verified'])
        self.assertEqual(compiled['evidence_source'], 'PROVIDER_RESPONSE')

    def test_effective_analysis_provider_resolves_codex_from_job_snapshot(self):
        """The Analysis tool must resolve to Codex purely from the job's own
        snapshot, never depending on an OpenAI credential/model to do so."""
        from agent_engine.provider_handlers import effective_analysis_provider
        job = {'configuration_snapshot': {'reasoning_provider': 'openai.codex'}}
        self.assertEqual(effective_analysis_provider('openai', job), 'codex')

    def test_effective_analysis_provider_defaults_to_openai(self):
        from agent_engine.provider_handlers import effective_analysis_provider
        job = {'configuration_snapshot': {}}
        self.assertEqual(effective_analysis_provider('openai', job), 'openai')
        job_responses = {'configuration_snapshot': {'reasoning_provider': 'openai.responses'}}
        self.assertEqual(effective_analysis_provider('openai', job_responses), 'openai')

    def test_effective_analysis_provider_leaves_other_tools_untouched(self):
        """Only the shared 'openai' analysis binding is ever substituted; other
        providers like dpia-scraper must never be affected."""
        from agent_engine.provider_handlers import effective_analysis_provider
        job = {'configuration_snapshot': {'reasoning_provider': 'openai.codex'}}
        self.assertEqual(effective_analysis_provider('dpia-scraper', job), 'dpia-scraper')


class CodexIntegrationTests(unittest.TestCase):
    """Integration tests for Codex provider."""

    def test_codex_provider_does_not_break_openai(self):
        """Adding Codex should not affect OpenAI provider."""
        from agent_engine.integrations import PROVIDERS
        self.assertIn('openai', PROVIDERS)
        self.assertEqual(PROVIDERS['openai']['provider'], 'openai.responses')

    def test_codex_provider_does_not_break_scraper(self):
        """Adding Codex should not affect scraper provider."""
        from agent_engine.integrations import PROVIDERS
        self.assertIn('dpia-scraper', PROVIDERS)
        self.assertEqual(PROVIDERS['dpia-scraper']['provider'], 'dpia.scraper')

    def test_all_providers_have_required_fields(self):
        """All providers should have required fields."""
        from agent_engine.integrations import PROVIDERS
        for provider_id, spec in PROVIDERS.items():
            self.assertIn('provider', spec)
            self.assertIn('tool', spec)
            self.assertIn('capability', spec)


class CodexEnginePolicyTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        m.metadata.create_all(self.engine)
        metadata.create_all(self.engine)
        self.service = IntegrationService(self.engine, {'DPIA_CODEX_ENABLED': True})
        self.addCleanup(self.engine.dispose)

    def test_responses_has_priority_when_both_engines_are_enabled(self):
        from agent_engine.integrations import active_reasoning_provider
        for provider in ('openai', 'codex'):
            with self.engine.begin() as conn:
                revision = self.service.row(conn, provider)['revision']
            self.service.mutate(provider, revision, {'enabled': True}, 'admin-test', 'ENABLED')
        with self.engine.connect() as conn:
            self.assertEqual(active_reasoning_provider(conn), 'openai.responses')

    def test_codex_still_requires_a_server_opt_in(self):
        from agent_engine.integrations import require_reasoning_engine
        with self.engine.begin() as conn:
            revision = self.service.row(conn, 'codex')['revision']
        self.service.mutate('codex', revision, {'enabled': True}, 'admin-test', 'ENABLED')
        with self.engine.connect() as conn:
            with self.assertRaises(EngineError) as raised:
                require_reasoning_engine(conn, 'openai.codex', {})
            self.assertEqual(raised.exception.code, 'codex_disabled')
            require_reasoning_engine(conn, 'openai.codex', self.service.config)
    def test_scheduled_preflight_uses_bridge_without_inference_or_openai_credentials(self):
        from flask import Flask
        from agent_engine.connection_preflight import ConnectionPreflight
        app = Flask(__name__)
        app.config.update(DPIA_CODEX_ENABLED=True)
        with self.engine.begin() as conn:
            revision = self.service.row(conn, 'codex')['revision']
        self.service.mutate('codex', revision, {'enabled': True}, 'admin-test', 'ENABLED')
        spec = Mock(provider='openai.responses')
        with self.engine.connect() as conn, app.app_context(), patch(
            'agent_engine.connection_preflight.probe'
        ) as probe, patch.object(CodexBridgeHTTP, 'available', return_value=True), patch.object(
            CodexBridgeHTTP, 'request'
        ) as inference:
            preflight = ConnectionPreflight(conn, Mock(tools={'openai.analysis': spec}),
                                            reasoning_provider='openai.codex')
            self.assertEqual(preflight.check({}, {'tool': 'openai.analysis'}), ('provider', 'codex'))
        probe.assert_not_called()
        inference.assert_not_called()


class PlannerEngineSelectionTests(unittest.TestCase):
    """The Planner must use the globally selected engine (OpenAI or Codex),
    never hard-coded to OpenAI only, and never depend on OpenAI being
    configured when Codex is selected."""

    def setUp(self):
        self.service = Mock()
        self.service.config = {'DPIA_CODEX_ENABLED': True}

    def test_engine_key_defaults_to_openai(self):
        from agent_engine.planner import Planner
        engine = create_engine('sqlite:///:memory:')
        self.addCleanup(engine.dispose)
        with engine.connect() as conn:
            planner = Planner(conn, service=self.service, registry=Mock())
            self.assertEqual(planner.engine_key, 'openai')

    def test_engine_key_switches_to_codex(self):
        from agent_engine.planner import Planner
        planner = Planner(Mock(), service=self.service, registry=Mock())
        planner.reasoning_provider = 'openai.codex'
        self.assertEqual(planner.engine_key, 'codex')

    def test_plan_via_codex_never_touches_openai_http(self):
        """_plan_via_codex must call the Bridge, never service.http (the
        OpenAI transport), and must mark its usage estimate unverified."""
        from agent_engine.planner import Planner
        planner = Planner(Mock(), service=self.service, registry=Mock())
        schema = {'type': 'object', 'additionalProperties': False, 'required': ['steps'],
                  'properties': {'steps': {'type': 'array', 'minItems': 1, 'maxItems': 1,
                  'items': {'type': 'object', 'additionalProperties': False, 'required': ['tool', 'parameters_json'],
                  'properties': {'tool': {'type': 'string', 'enum': ['dpia.amazon.search']},
                                 'parameters_json': {'type': 'string'}}}}}}
        config = {'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30, 'max_output_tokens': 2000}}
        plan_payload = {'steps': [{'tool': 'dpia.amazon.search', 'parameters_json': '{}'}]}
        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request') as mock_request:
            mock_request.return_value = {'error': False, 'output': plan_payload}
            parsed = planner._plan_via_codex(config, 'instructions', {'objective': 'x'}, schema)
        self.assertEqual(parsed, plan_payload)
        self.service.http.request.assert_not_called()
        self.assertFalse(planner.usage_record['verified'])
        self.assertEqual(planner.usage_record['evidence_source'], 'CODEX_ESTIMATED')
        self.assertEqual(planner.usage_record['provider_id'], 'openai.codex')

    def test_plan_via_codex_rejects_schema_mismatch(self):
        from agent_engine.planner import Planner
        planner = Planner(Mock(), service=self.service, registry=Mock())
        schema = {'type': 'object', 'additionalProperties': False, 'required': ['steps'],
                  'properties': {'steps': {'type': 'array', 'minItems': 1, 'items': {'type': 'object'}}}}
        config = {'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30, 'max_output_tokens': 2000}}
        with patch('agent_engine.codex_transport.CodexBridgeHTTP.request') as mock_request:
            mock_request.return_value = {'error': False, 'output': {'wrong': 'shape'}}
            with self.assertRaises(EngineError) as ctx:
                planner._plan_via_codex(config, 'instructions', {'objective': 'x'}, schema)
        self.assertEqual(ctx.exception.code, 'planner_invalid_response')

    def test_plan_via_openai_records_verified_usage(self):
        """OpenAI's real, provider-confirmed usage must remain verified=True,
        unaffected by the new Codex estimation path."""
        from agent_engine.planner import Planner
        planner = Planner(Mock(), service=self.service, registry=Mock())
        schema = {'type': 'object', 'additionalProperties': False, 'required': ['steps'],
                  'properties': {'steps': {'type': 'array', 'minItems': 1, 'items': {'type': 'object'}}}}
        config = {'config': {'model': 'gpt-5', 'timeout_seconds': 30, 'max_output_tokens': 2000}}
        plan_payload = {'steps': [{'tool': 'dpia.amazon.search', 'parameters_json': '{}'}]}
        self.service.http.request.return_value = {
            'status': 'completed', 'id': 'resp_abc123',
            'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(plan_payload)}]}],
            'usage': {'input_tokens': 10, 'output_tokens': 5}}
        parsed = planner._plan_via_openai(config, 'secret-key', 'instructions', {'objective': 'x'}, schema, 500)
        self.assertEqual(parsed, plan_payload)
        self.assertTrue(planner.usage_record['verified'])
        self.assertEqual(planner.usage_record['evidence_source'], 'PLANNER_RESPONSE')
        self.assertEqual(planner.usage_record['provider_id'], 'openai.responses')


class ProviderAccessCodexAvailabilityTests(unittest.TestCase):
    """provider_access.available() must not require a stored credential for
    Codex (it authenticates via CLI on the host and never has one), or its
    'analysis' capability would be permanently unavailable even when Codex is
    correctly enabled and healthy."""

    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        m.metadata.create_all(self.engine)
        metadata.create_all(self.engine)
        self.config = {'AGENTS_INTEGRATION_MASTER_KEY': Fernet.generate_key().decode()}
        self.service = IntegrationService(self.engine, self.config)

    def test_codex_available_without_credential_when_enabled(self):
        from agent_engine.provider_access import available
        with self.engine.connect() as conn:
            row = self.service.row(conn, 'codex')
        self.service.mutate('codex', row['revision'], {'enabled': True}, 'admin-test', 'ENABLED')
        with self.engine.connect() as conn:
            self.assertTrue(available(conn, 'codex'))

    def test_codex_unavailable_when_disabled(self):
        from agent_engine.provider_access import available
        with self.engine.connect() as conn:
            self.assertFalse(available(conn, 'codex'))

    def test_openai_still_requires_credential(self):
        """Regression guard: the fix must not relax the requirement for
        OpenAI (or any other non-Codex provider) to have a stored
        credential."""
        from agent_engine.provider_access import available
        with self.engine.connect() as conn:
            row = self.service.row(conn, 'openai')
        self.service.mutate('openai', row['revision'], {'enabled': True}, 'admin-test', 'ENABLED')
        with self.engine.connect() as conn:
            # Enabled but no credential_ciphertext ever set.
            self.assertFalse(available(conn, 'openai'))


class CodexConfigFormRegressionTests(unittest.TestCase):
    """The Codex configuration form must submit `model` and
    `max_output_tokens`, matching what IntegrationService.valid_config
    requires for the 'codex' provider (set(config) == {'model',
    'timeout_seconds', 'max_output_tokens'})."""

    def test_codex_form_submits_all_three_required_fields(self):
        js_path = Path(__file__).resolve().parent.parent / 'src' / 'static' / 'agents-workspace.js'
        source = js_path.read_text(encoding='utf-8')
        # The old, buggy body only ever sent timeout_seconds for codex.
        self.assertNotIn("state.id === 'codex' ? {timeout_seconds: Number(timeout.value)}", source)
        self.assertIn(
            "state.id === 'codex' ? {model: model.value, timeout_seconds: Number(timeout.value), "
            "max_output_tokens: Number(maxTokens.value)}", source)
        # The form must actually collect a model input and a max-tokens input
        # for Codex (not just reuse OpenAI's dropdown, which Codex has none of).
        self.assertIn("inputField(form, 'Modelo Codex', 'text', state.config.model", source)


if __name__ == '__main__':
    unittest.main()
