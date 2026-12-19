"""Operation 12: Bot421 cart verification. SQLite + mocked Bot421 endpoint; no network."""
import unittest
from unittest.mock import Mock, patch

from flask import Flask
from sqlalchemy import create_engine, text

from agent_engine import business_cart
from agent_engine.business_cart import availability, entry

PUBLISHED = {'10': {'publication': {'publication_id': 1521, 'microsite_id': 1521,
                                    'url': 'https://dpia.site/publicacion/1521'}},
             '11': {'catalog_persisted': {'elementos': [{'id': 4}]}}}


def bot421(status=200, **data):
    response = Mock(status_code=status, headers={'Content-Type': 'application/json'})
    response.json.return_value = {'success': status == 200, **data}
    return response


class CartVerification(unittest.TestCase):
    def setUp(self):
        business_cart._cache.clear()
        self.app = Flask(__name__)
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            conn.execute(text('CREATE TABLE micrositio_payment_provider (id INTEGER, publicacion_id INTEGER, provider TEXT, '
                              'environment TEXT, enabled BOOL, verified_at DATETIME, credentials_encrypted TEXT)'))
            conn.execute(text('CREATE TABLE micrositio_perfil (publicacion_id INTEGER, slug TEXT)'))
            conn.execute(text("INSERT INTO micrositio_perfil VALUES (1521, 'empanadas-del-horno-gdl')"))

    def project(self, operations, **bot):
        with patch('agent_engine.business_cart.requests.get', return_value=bot421(**bot)) as call, \
                self.engine.connect() as conn:
            return entry(conn, operations), call

    def test_waits_for_microsite_without_calling_bot421(self):
        result, call = self.project({}, checkout_enabled=True)
        self.assertEqual(result['state'], 'WAITING_DEPENDENCY')
        self.assertEqual(result['waiting_for'], [10, 11])
        self.assertFalse(result['can_continue'])
        call.assert_not_called()

    def test_existing_enabled_checkout_completes_even_before_catalog(self):
        with self.engine.begin() as conn:
            conn.execute(text("INSERT INTO micrositio_payment_provider VALUES (1, 1521, 'paguelofacil', 'production', 1, "
                              "'2026-12-01 10:00:00', 'SECRETO-CIFRADO')"))
        operations = {'10': PUBLISHED['10']}
        result, call = self.project(operations, payments_authorized=True, checkout_enabled=True, cart_enabled=True)
        self.assertEqual(result['state'], 'COMPLETED')
        self.assertEqual(result['completion_basis'], 'BOT421_CHECKOUT_READBACK')
        self.assertEqual(result['waiting_for'], [])
        self.assertIn('paguelofacil', result['text'])
        self.assertNotIn('SECRETO', str(result))
        self.assertEqual(call.call_args.args[0], 'https://dpia.site/api/publicaciones/1521/checkout-availability')
        self.assertFalse(call.call_args.kwargs['allow_redirects'])

    def test_missing_payments_asks_for_setup_with_bot421_link(self):
        with self.engine.begin() as conn:
            conn.execute(text("INSERT INTO micrositio_payment_provider VALUES (1, 1521, 'mercado_pago', 'production', 1, "
                              "'2026-12-01 10:00:00', 'x')"))
        result, _ = self.project(PUBLISHED, payments_authorized=False, checkout_enabled=False, cart_enabled=False)
        self.assertEqual(result['state'], 'PENDING')
        self.assertTrue(result['needs_payment_setup'])
        self.assertEqual(result['error'], 'business_cart_payments_missing')
        self.assertEqual(result['configure_url'], 'https://dpia.site/p/empanadas-del-horno-gdl/administrar#micro-payment-editor')
        self.assertEqual(result['payments']['providers'],
                         [{'provider': 'mercado_pago', 'environment': 'production', 'enabled': True, 'verified': True}])
        self.assertNotIn('text', result)

    def test_authorized_but_catalog_not_public_is_reported(self):
        result, _ = self.project(PUBLISHED, payments_authorized=True, checkout_enabled=False, cart_enabled=False)
        self.assertEqual(result['error'], 'business_cart_catalog_not_public')
        self.assertTrue(result['needs_payment_setup'])

    def test_payments_ready_but_catalog_pending_waits(self):
        result, _ = self.project({'10': PUBLISHED['10']}, payments_authorized=True, checkout_enabled=False)
        self.assertEqual(result['state'], 'WAITING_DEPENDENCY')
        self.assertEqual(result['waiting_for'], [11])

    def test_bot421_unavailable_never_completes(self):
        result, _ = self.project(PUBLISHED, status=503)
        self.assertEqual(result['state'], 'PENDING')
        self.assertEqual(result['error'], 'business_cart_unverified')
        self.assertNotIn('completion_basis', result)

    def test_missing_tables_fall_back_to_microsite_url(self):
        with self.engine.begin() as conn:
            conn.execute(text('DROP TABLE micrositio_payment_provider'))
        result, _ = self.project(PUBLISHED, payments_authorized=False, checkout_enabled=False)
        self.assertIsNone(result['payments']['providers'])
        self.assertEqual(result['configure_url'], 'https://dpia.site/publicacion/1521')

    def test_availability_is_cached_briefly_and_rejects_non_json(self):
        with patch('agent_engine.business_cart.requests.get', return_value=bot421(checkout_enabled=True)) as call:
            self.assertTrue(availability(7)['checkout_enabled'])
            self.assertTrue(availability(7)['checkout_enabled'])
        self.assertEqual(call.call_count, 1)
        html = Mock(status_code=200, headers={'Content-Type': 'text/html'})
        with patch('agent_engine.business_cart.requests.get', return_value=html), self.assertRaises(ValueError):
            availability(8)

    def test_unsafe_base_url_falls_back_to_dpia(self):
        self.app.config['BOT421_PUBLIC_URL'] = 'http://evil.example/x'
        with patch('agent_engine.business_cart.requests.get', return_value=bot421(checkout_enabled=False)) as call:
            availability(9)
        self.assertTrue(call.call_args.args[0].startswith('https://dpia.site/'))
