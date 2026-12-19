"""Operation 12: enable the shopping cart of the microsite in Bot421.

Bot421 already implements the cart, checkout and payment providers. Agents
does not configure anything here: it verifies, read-only, whether the
microsite already has checkout enabled and, if not, tells B2B where the owner
configures payments. The operation completes only when Bot421 itself reports
checkout as enabled (BOT421_CHECKOUT_READBACK), so it cannot be skipped.
Payment credentials never pass through Agents or B2B: they are entered in
Bot421, whose payment endpoints reject cross-site requests.
"""
import os
import re
import time

import requests
from flask import current_app
from sqlalchemy import text

CART = 12
SITE = 'https://dpia.site'
CACHE_SECONDS = 15
_cache = {}


def _base():
    configured = (current_app.config.get('BOT421_PUBLIC_URL') or os.environ.get('BOT421_PUBLIC_URL') or SITE).rstrip('/')
    return configured if re.fullmatch(r'https://[A-Za-z0-9.-]+(:\d+)?', configured) else SITE


def availability(publication_id):
    """Bot421's own public answer (same rule as its microsite cart and checkout)."""
    cached = _cache.get(publication_id)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]
    response = requests.get(_base() + '/api/publicaciones/' + str(publication_id) + '/checkout-availability',
                            timeout=(3.05, 5), allow_redirects=False, headers={'Accept': 'application/json'})
    data = response.json() if response.headers.get('Content-Type', '').startswith('application/json') else {}
    if response.status_code != 200 or not isinstance(data, dict) or data.get('success') is not True:
        raise ValueError('bot421_checkout_availability_' + str(response.status_code))
    result = {key: data.get(key) is True for key in ('payments_authorized', 'checkout_enabled', 'cart_enabled')}
    _cache[publication_id] = (time.monotonic(), result)
    return result


def _providers(conn, publication_id):
    """Configured providers without any credential column; None if not readable."""
    try:
        with conn.begin_nested():
            rows = conn.execute(text(
                'SELECT provider, environment, enabled, verified_at FROM micrositio_payment_provider '
                'WHERE publicacion_id = :pid ORDER BY provider, environment'), {'pid': publication_id}).mappings().all()
            slug = conn.execute(text('SELECT slug FROM micrositio_perfil WHERE publicacion_id = :pid'),
                                {'pid': publication_id}).scalar()
    except Exception:
        return None, None
    return [{'provider': row['provider'], 'environment': row['environment'], 'enabled': bool(row['enabled']),
             'verified': row['verified_at'] is not None} for row in rows], slug


def entry(conn, operations):
    """Projection of operation 12 for the business plan."""
    publication = (operations.get('10') or {}).get('publication') or {}
    publication_id = publication.get('publication_id')
    catalog_ready = bool((operations.get('11') or {}).get('catalog_persisted'))
    result = {'dependencies': [10, 11], 'can_continue': False, 'continuation_supported': False,
              'waiting_for': [key for key, ready in ((10, bool(publication_id)), (11, catalog_ready)) if not ready]}
    if not publication_id:
        result['state'] = 'WAITING_DEPENDENCY'
        return result
    try:
        status = availability(publication_id)
    except Exception:
        result.update(state='PENDING', error='business_cart_unverified')
        return result
    providers, slug = _providers(conn, publication_id)
    valid_slug = isinstance(slug, str) and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', slug)
    result.update(payments={**status, 'providers': providers}, publication_id=publication_id,
                  configure_url=(_base() + '/p/' + slug + '/administrar#micro-payment-editor') if valid_slug
                  else _base() + '/publicacion/' + str(publication_id))
    if status['checkout_enabled']:
        # Already enabled (also when the microsite was created before this flow).
        active = [row['provider'] for row in providers or [] if row['enabled'] and row['verified']
                  and row['environment'] == 'production']
        result.update(state='COMPLETED', completion_basis='BOT421_CHECKOUT_READBACK', waiting_for=[],
                      text='Carrito y checkout habilitados en Bot421 para la publicación ' + str(publication_id) +
                           ('. Medios de pago activos: ' + ', '.join(active) if active else '') + '.')
        return result
    if result['waiting_for']:
        result['state'] = 'WAITING_DEPENDENCY'
        return result
    result.update(state='PENDING', needs_payment_setup=True,
                  error='business_cart_payments_missing' if not status['payments_authorized']
                  else 'business_cart_catalog_not_public')
    return result
