"""Publish a business gallery through authenticated B2B persistence."""
import json

from .contracts import RESULT
from .errors import EngineError
from .image_worker import signed_request
from .worker import Handler, HandlerRegistry

TOOL = 'dpia.business.publication'
OPERATION = 10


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
        body = {**params, 'owner_id': context.lease.owner_id}
        # B2B serializes on owner and deduplicates by the original business UUID.
        result = signed_request(config, json.dumps(body, ensure_ascii=False).encode(),
                                'application/vnd.dpia.business-publication+json')
        encoded = json.dumps(result)
        if publication_finding(encoded) is None:
            raise EngineError('business_microsite_unavailable', 503)
        return {'schema_version': 'agents.result.v1', 'summary': result['url'],
                'findings': [{'text': encoded, 'source_ids': []}], 'sources': [], 'warnings': []}

    registry = HandlerRegistry()
    registry.register(TOOL, Handler(publish, RESULT, requires_provider_grant=False))
    return registry
