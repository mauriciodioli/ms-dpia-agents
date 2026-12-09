"""Publish a business gallery through authenticated B2B persistence."""
import json
import hashlib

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

    registry = HandlerRegistry()
    registry.register(TOOL, Handler(publish, RESULT, requires_provider_grant=False))
    return registry
