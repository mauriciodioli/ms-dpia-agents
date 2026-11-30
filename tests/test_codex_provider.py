"""Tests for OpenAI Codex provider integration."""
import json
import unittest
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


class CodexReasonerTests(unittest.TestCase):
    """Test Codex as a reasoning provider."""

    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        metadata.create_all(self.engine)
        self.config = {
            'AGENTS_INTEGRATION_MASTER_KEY': Fernet.generate_key().decode(),
            'DPIA_CODEX_ENABLED': True,
            'DPIA_CODEX_SOCKET': '/tmp/test-codex.sock',
            'MANAGER_REASONING_PROVIDER': 'codex',
        }
        self.service = IntegrationService(self.engine, self.config)

    def test_codex_reasoner_selection(self):
        """Manager should select Codex reasoner when configured."""
        from agent_engine.manager_reasoning import reasoner
        
        row = {
            'config': {
                'model': 'gpt-6.2-sol',
                'timeout_seconds': 30,
                'max_output_tokens': 2000
            }
        }
        
        with patch.dict('agent_engine.manager_reasoning.current_app.config', self.config):
            with patch('agent_engine.manager_reasoning.IntegrationService', return_value=self.service):
                from agent_engine.manager_reasoning import CodexReasoner
                r = reasoner(self.service, row, None)
                self.assertIsInstance(r, CodexReasoner)

    def test_codex_reasoner_disabled_raises_error(self):
        """Manager should raise error when Codex disabled."""
        from agent_engine.manager_reasoning import reasoner
        
        config = self.config.copy()
        config['DPIA_CODEX_ENABLED'] = False
        service = IntegrationService(self.engine, config)
        
        row = {'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30}}
        
        with self.assertRaises(EngineError) as ctx:
            reasoner(service, row, None)
        self.assertEqual(ctx.exception.code, 'MANAGER_REASONING_PROVIDER_UNAVAILABLE')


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


if __name__ == '__main__':
    unittest.main()
