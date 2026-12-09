"""Operación 11: catálogo de productos/servicios para el micrositio.

Contrato Bot421 (solo lectura; verificado en mauriciodioli/bot421):
- Modelo micrositio_catalogo_elemento: publicacion_id, categoria_id,
  tipo, estado, nombre, descripcion, precio, precio_promocional, moneda,
  sku, imagenes (TEXT con JSON), destacado, created_at.
- POST /api/micrositios/<pid>/catalogo exige JWT del propietario, tipo en
  (fisico, digital, servicio), estado en (borrador, publicado), nombre
  <= 150, descripcion <= 4000, sku <= 100, moneda en (EUR, USD, MXN, ARS,
  COP, CLP, PEN, BRL), precio Decimal >= 0 con como máximo 2 decimales y
  <= 999999999999.99, precio_promocional <= precio, imagenes: lista de
  como máximo 5 URLs https de como máximo 1000 caracteres, destacado
  booleano. Límite de elementos por plan (409 si se alcanza).
- categoria_id NO se acepta en creación (elementos() lo fuerza a None y
  preserva el histórico en PUT) y created_at lo pone el servidor: ninguno
  de los dos se envía en el payload, aunque existan en el modelo.
- No existe endpoint bulk: B2B persiste elemento por elemento contra ese
  POST, en una sola operación atómica, y devuelve los elementos creados.

Agents nunca toca Bot421 ni su base de datos. La persistencia va por el
canal interno autenticado existente (B2B, mismo PATH y HMAC que la
publicación), con el Content-Type application/vnd.dpia.business-catalog+json.
B2B debe verificar propietario-micrositio, respetar el contrato anterior,
deduplicar por idempotency_key y por (publicacion_id, sku), y persistir el
catálogo completo o nada (rollback integral). Sin esa rama B2B, la
operación falla cerrada con business_catalog_service_unavailable.

Tampoco se usa utils.db_session.get_db_session() aquí: ese helper es el
scoped_session Flask y ningún módulo de agent_engine lo usa; el engine
usa engine()/TaskBox y la persistencia comercial vive en B2B, que sí lo
usa en su lado. Usarlo en un worker crearía una sesión independiente.

Límite: 10 elementos por catálogo. Acota el JSON a un finding RESULT
(<= 8000 caracteres) y las imágenes a una llamada por elemento dentro del
presupuesto del agente. Un elemento sin precio o moneda respaldados se
omite: no se inventa ni se usa null, porque Bot421 exige precio NOT NULL.
"""
import hashlib
import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

from .errors import EngineError

TOOL = 'dpia.business.catalog'
OPERATION = 11
CATALOG_CONTENT_TYPE = 'application/vnd.dpia.business-catalog+json'
MAX_ELEMENTS = 10
MAX_JSON_CHARS = 7000
CURRENCIES = frozenset({'EUR', 'USD', 'MXN', 'ARS', 'COP', 'CLP', 'PEN', 'BRL'})
TYPES = frozenset({'fisico', 'digital', 'servicio'})
STATES = frozenset({'borrador', 'publicado'})
PRICE_MAX = Decimal('999999999999.99')
ELEMENT_FIELDS = frozenset({'tipo', 'estado', 'nombre', 'descripcion', 'precio',
                            'precio_promocional', 'moneda', 'sku', 'imagen', 'destacado'})


def _price(value):
    """Precio Bot421: Decimal finito, >= 0, <= PRICE_MAX, 2 decimales como máximo."""
    if type(value) is bool or not isinstance(value, (int, float, str)):
        return None
    try:
        price = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        return None
    if not price.is_finite() or price < 0 or price > PRICE_MAX or price.as_tuple().exponent < -2:
        return None
    return price


def _element(value):
    if not isinstance(value, dict) or set(value) != ELEMENT_FIELDS:
        return None
    if value['tipo'] not in TYPES or value['estado'] not in STATES:
        return None
    nombre = value['nombre']
    if not isinstance(nombre, str) or not 1 <= len(nombre.strip()) <= 150:
        return None
    description = value['descripcion']
    if not isinstance(description, str) or len(description) > 4000:
        return None
    price = _price(value['precio'])
    if price is None:
        return None
    promo_raw = value['precio_promocional']
    promo = None if promo_raw is None else _price(promo_raw)
    if promo_raw is not None and promo is None:
        return None
    if promo is not None and promo > price:
        return None
    if value['moneda'] not in CURRENCIES:
        return None
    sku = value['sku']
    if not isinstance(sku, str) or not 1 <= len(sku.strip()) <= 100:
        return None
    image = value['imagen']
    if not isinstance(image, str) or not 1 <= len(image.strip()) <= 1000:
        return None
    if type(value['destacado']) is not bool:
        return None
    return {'tipo': value['tipo'], 'estado': value['estado'], 'nombre': nombre.strip(),
            'descripcion': description.strip(), 'precio': str(price),
            'precio_promocional': str(promo) if promo is not None else None,
            'moneda': value['moneda'], 'sku': sku.strip(), 'imagen': image.strip(),
            'destacado': value['destacado']}


def validate_catalog(value):
    """Valida el contrato JSON de la operación 11. Devuelve el catálogo normalizado.

    Acepta el texto JSON del análisis o el dict ya parseado. Los precios se
    normalizan a str (Decimal canónico) para no arrastrar floats. Un solo
    elemento inválido invalida todo el catálogo: el Manager rechaza la etapa
    antes de autorizar ninguna imagen.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise EngineError('business_catalog_invalid', 422) from None
    if not isinstance(value, dict) or set(value) != {'elementos'}:
        raise EngineError('business_catalog_invalid', 422)
    elementos = value['elementos']
    if not isinstance(elementos, list) or not 1 <= len(elementos) <= MAX_ELEMENTS:
        raise EngineError('business_catalog_invalid', 422)
    normalized, skus = [], set()
    for item in elementos:
        element = _element(item)
        if element is None or element['sku'] in skus:
            raise EngineError('business_catalog_invalid', 422)
        skus.add(element['sku'])
        normalized.append(element)
    catalog = {'elementos': normalized}
    if len(json.dumps(catalog, ensure_ascii=False)) > MAX_JSON_CHARS:
        raise EngineError('business_catalog_invalid', 422)
    return catalog


def _https_url(value):
    if not isinstance(value, str) or len(value) > 1000:
        return False
    parsed = urlparse(value)
    return parsed.scheme == 'https' and bool(parsed.netloc)


def catalog_finding(text):
    """Parsea y valida la respuesta de persistencia B2B. None si no es válida."""
    try:
        result = json.loads(text)
        publication_id = result['publication_id']
        elementos = result['elementos']
        if type(publication_id) is not int or publication_id <= 0:
            return None
        if not isinstance(elementos, list) or not 1 <= len(elementos) <= MAX_ELEMENTS:
            return None
        rows = []
        for item in elementos:
            if (not isinstance(item, dict) or type(item.get('id')) is not int or item['id'] <= 0
                    or item.get('tipo') not in TYPES or item.get('estado') not in STATES
                    or not isinstance(item.get('nombre'), str) or not item['nombre'].strip()
                    or _price(item.get('precio')) is None or item.get('moneda') not in CURRENCIES
                    or not isinstance(item.get('sku'), str) or not item['sku'].strip()
                    or not isinstance(item.get('imagenes'), list)
                    or not 1 <= len(item['imagenes']) <= 5
                    or any(not _https_url(url) for url in item['imagenes'])):
                return None
            highlighted = item.get('destacado')
            if type(highlighted) is not bool and highlighted not in (0, 1):
                return None
            rows.append({'id': item['id'], 'tipo': item['tipo'], 'estado': item['estado'],
                         'nombre': item['nombre'], 'precio': str(_price(item['precio'])),
                         'moneda': item['moneda'], 'sku': item['sku'],
                         'imagenes': list(item['imagenes']), 'destacado': bool(highlighted)})
        return {'publication_id': publication_id, 'elementos': rows}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def images_by_sku(images, catalog):
    """Asocia cada imagen generada con su elemento por sku. Cobertura total o error.

    Cada imagen debe ser un finding válido de dpia.business.image con su
    catalog_sku y su referencia opaca (para transferirla después). Ante un
    reintento, las imágenes ya completadas y validadas se reutilizan: esta
    función solo exige que todas estén, no que se regeneren.
    """
    from .image_worker import image_finding
    if not isinstance(images, list):
        raise EngineError('business_catalog_image_missing', 409)
    expected = {element['sku'] for element in catalog['elementos']}
    found = {}
    for item in images:
        text = item if isinstance(item, str) else json.dumps(item) if isinstance(item, dict) else None
        picture = image_finding(text) if text is not None else None
        sku = picture.get('catalog_sku') if picture else None
        if not picture or not picture.get('reference') or sku not in expected or sku in found:
            raise EngineError('business_catalog_image_missing', 409)
        found[sku] = picture
    if set(found) != expected:
        raise EngineError('business_catalog_image_missing', 409)
    return found


def catalog_idempotency_key(business_id, publication_id, catalog):
    """Clave determinista negocio+micrositio+contenido: reintentos no duplican."""
    canonical = {'business_id': business_id, 'publication_id': publication_id,
                 'elementos': [{'sku': element['sku'], 'nombre': element['nombre'],
                               'precio': element['precio'], 'moneda': element['moneda']}
                              for element in catalog['elementos']]}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False).encode()).hexdigest()


def build_payload(owner_id, business_id, publication_id, content, catalog, urls_by_sku):
    """Payload B2B con los nombres exactos de Bot421. Sin categoria_id ni created_at."""
    if type(owner_id) is not int or owner_id < 1 or not isinstance(content, dict):
        raise EngineError('business_catalog_invalid', 422)
    elementos = []
    for element in catalog['elementos']:
        urls = urls_by_sku.get(element['sku'])
        if not isinstance(urls, list) or len(urls) != 1 or not _https_url(urls[0]):
            raise EngineError('business_catalog_image_missing', 409)
        elementos.append({'tipo': element['tipo'], 'estado': element['estado'],
                          'nombre': element['nombre'], 'descripcion': element['descripcion'],
                          'precio': element['precio'],
                          'precio_promocional': element['precio_promocional'],
                          'moneda': element['moneda'], 'sku': element['sku'],
                          'imagenes': [urls[0]], 'destacado': element['destacado']})
    return {'owner_id': owner_id, 'business_id': business_id,
            'publication_id': publication_id,
            'idempotency_key': catalog_idempotency_key(business_id, publication_id, catalog),
            'content': content, 'elementos': elementos}


def verify_persisted(result, expected):
    """Comprueba que B2B persistió exactamente el catálogo pedido. Si no, 502."""
    text = result if isinstance(result, str) else json.dumps(result) if isinstance(result, dict) else ''
    found = catalog_finding(text)
    if found is None or found['publication_id'] != expected['publication_id']:
        raise EngineError('business_catalog_unverified', 502)
    wanted = {element['sku']: element for element in expected['elementos']}
    got = {element['sku']: element for element in found['elementos']}
    if set(got) != set(wanted):
        raise EngineError('business_catalog_unverified', 502)
    for sku, element in wanted.items():
        row = got[sku]
        if (row['nombre'] != element['nombre'] or row['moneda'] != element['moneda']
                or row['estado'] != element['estado'] or row['imagenes'] != element['imagenes']
                or _price(row['precio']) != _price(element['precio'])):
            raise EngineError('business_catalog_unverified', 502)
    return found


def plan_catalog_images(body, direction, elementos):
    """Plan determinista: un paso dpia.business.image por elemento del catálogo.

    Sin planificación por LLM: el Manager ya validó el catálogo y cada paso
    lleva su dirección visual (subject) y su sku, que es lo que ata la
    imagen generada con su elemento. No toca la operación 35.
    """
    from .image_worker import TOOL as IMAGE_TOOL
    if not isinstance(direction, str) or not direction.strip():
        raise EngineError('business_catalog_invalid', 422)
    return {**body, 'pipeline': [
        {'tool': IMAGE_TOOL, 'parameters': {'position': index, 'direction': direction,
                                            'subject': element['imagen'],
                                            'catalog_sku': element['sku']}}
        for index, element in enumerate(elementos)]}


def plan_business_catalog(body, parameters):
    """Plan determinista: un solo paso dpia.business.catalog."""
    return {**body, 'pipeline': [{'tool': TOOL, 'parameters': parameters}]}
