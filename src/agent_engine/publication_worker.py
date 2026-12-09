"""Publish a business gallery through authenticated B2B persistence.

Operación 11 (dpia.business.catalog) se ejecuta en este mismo worker y
con este mismo registry: no hay worker ni contenedor nuevos. El handler
transfiere primero cada imagen de referencia a su URL definitiva
(reutiliza transfer() y la verificación sha256/tamaño de la publicación)
y solo después de tener todas las URLs hace el POST firmado del catálogo
completo a B2B. B2B verifica propietario-micrositio, persiste el
catálogo entero o nada (rollback integral) y deduplica por
idempotency_key y por (publicacion_id, sku); Agents verifica la
respuesta elemento por elemento antes de dar la operación por hecha.
"""
import json
import hashlib

from .catalog import (CATALOG_CONTENT_TYPE, TOOL as CATALOG_TOOL,
                      build_payload, catalog_idempotency_key, images_by_sku,
                      validate_catalog, verify_persisted)
from .codex_transport import CodexBridgeHTTP

from .contracts import RESULT
from .errors import EngineError
from .image_worker import signed_request, transfer, image_finding
from .worker import Handler, HandlerRegistry

TOOL = 'dpia.business.publication'
OPERATION = 10
CONTENT_FIELDS = ('title', 'description', 'language', 'country', 'city', 'postal_code',
                  'scope', 'category', 'codigo_postal_id', 'ambito_id', 'categoria_id')


def publication_finding(text):
    try:
        result = json.loads(text)
        identifier = result['publication_id']
        if (type(identifier) is int and identifier > 0 and result['microsite_id'] == identifier
                and result['url'] == f'https://dpia.site/publicacion/{identifier}'):
            return result
    except (ValueError, KeyError, TypeError):
        pass
    return None


def publication_handlers(config):
    def publish(context, params):
        context.heartbeat()
        owner = context.lease.owner_id
        content = {key: params['content'][key] for key in CONTENT_FIELDS if key in params['content']}
        lookup = {'owner_id': owner, 'business_id': params['business_id'], 'content': content}
        result = signed_request(config, json.dumps(lookup).encode(),
                                'application/vnd.dpia.business-publication-lookup+json')
        if result == {'found': False}:
            result = create_publication(context, lookup, params['photos'])
        encoded = json.dumps(result)
        if publication_finding(encoded) is None:
            raise EngineError('business_microsite_unavailable', 503)
        return {'schema_version': 'agents.result.v1', 'summary': result['url'],
                'findings': [{'text': encoded, 'source_ids': []}], 'sources': [], 'warnings': []}

    def create_publication(context, publication, photo_inputs):
        photos = []
        for value in photo_inputs:
            if value.startswith('{'):
                picture = image_finding(value)
                if not picture or not picture.get('reference'):
                    raise EngineError('image_artifact_unavailable', 502)
                data = CodexBridgeHTTP(config).image_bytes(picture['reference'])
                if hashlib.sha256(data).hexdigest() != picture['sha256'] or len(data) != picture['size_bytes']:
                    raise EngineError('image_artifact_unavailable', 502)
                context.heartbeat()
                uploaded = transfer(config, publication['owner_id'], picture['task_id'], picture['sha256'], data)
                photos.append(uploaded['url'])
            else:
                photos.append(value)
        body = {**publication, 'photos': photos}
        # B2B serializes on owner and deduplicates by the original business UUID.
        return signed_request(config, json.dumps(body, ensure_ascii=False).encode(),
                              'application/vnd.dpia.business-publication+json')

    def persist_catalog(context, params):
        context.heartbeat()
        owner = context.lease.owner_id
        catalog = validate_catalog(params.get('elementos') if isinstance(params, dict) else None
                                   if False else {'elementos': params['elementos']})
        if params.get('idempotency_key') != catalog_idempotency_key(
                params['business_id'], params['publication_id'], catalog):
            raise EngineError('business_catalog_invalid', 422)
        pictures = images_by_sku(params['images'], catalog)
        # Primero todas las URLs definitivas; el POST del catálogo solo se
        # hace cuando ninguna imagen falta. Si una transferencia falla, no
        # se persiste nada y el reintento reutiliza lo ya transferido.
        urls = {}
        for element in catalog['elementos']:
            picture = pictures[element['sku']]
            data = CodexBridgeHTTP(config).image_bytes(picture['reference'])
            if hashlib.sha256(data).hexdigest() != picture['sha256'] or len(data) != picture['size_bytes']:
                raise EngineError('image_artifact_unavailable', 502)
            context.heartbeat()
            uploaded = transfer(config, owner, picture['task_id'], picture['sha256'], data)
            urls[element['sku']] = [uploaded['url']]
        body = build_payload(owner, params['business_id'], params['publication_id'],
                             params['content'], catalog, urls)
        result = signed_request(config, json.dumps(body, ensure_ascii=False).encode(),
                                CATALOG_CONTENT_TYPE)
        persisted = verify_persisted(result, body)
        return {'schema_version': 'agents.result.v1',
                'summary': (f"Catálogo persistido: {len(persisted['elementos'])} elementos "
                            f"en la publicación {persisted['publication_id']}"),
                'findings': [{'text': json.dumps(persisted, ensure_ascii=False), 'source_ids': []}],
                'sources': [], 'warnings': []}

    registry = HandlerRegistry()
    registry.register(TOOL, Handler(publish, RESULT, requires_provider_grant=False))
    registry.register(CATALOG_TOOL, Handler(persist_catalog, RESULT, requires_provider_grant=False))
    return registry
