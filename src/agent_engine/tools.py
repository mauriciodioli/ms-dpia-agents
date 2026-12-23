"""Declarative allowlist. Registration never imports or invokes provider code."""
from dataclasses import dataclass
from types import MappingProxyType
from .contracts import validate
from .errors import EngineError


@dataclass(frozen=True)
class ToolSpec:
    id: str
    provider: str
    capability: str
    input_schema: dict
    implementation_status: str
    contract_reference: str


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, ToolSpec] = {}

    def register(self, tool: ToolSpec) -> None:
        if tool.id in self._tools:
            raise EngineError('duplicate_tool', 409)
        self._tools[tool.id] = tool

    @property
    def tools(self):
        return MappingProxyType(self._tools)

    def validate_step(self, step: dict, allowed: set[str]) -> None:
        tool = self._tools.get(step.get('tool'))
        if tool is None or tool.id not in allowed:
            raise EngineError('tool_not_authorized', 403)
        validate(tool.input_schema, step.get('parameters'))

    def validate_agent(self, definition: dict) -> None:
        from .contracts import AGENT_CREATE
        validate(AGENT_CREATE, definition)
        allowed = set(definition['capabilities'])
        from .direct_operations import by_tool
        if any(map(by_tool, allowed)) or not allowed.issubset(self._tools):
            raise EngineError('unknown_capability')
        for tool_id, parameters in definition.get('tool_parameters', {}).items():
            self.validate_step({'tool': tool_id, 'parameters': parameters}, allowed)


CATALOG_ELEMENT_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': ['tipo', 'estado', 'nombre', 'descripcion', 'precio', 'precio_promocional',
                 'moneda', 'sku', 'imagen', 'destacado'],
    'properties': {
        'tipo': {'enum': ['fisico', 'digital', 'servicio']},
        'estado': {'enum': ['borrador', 'publicado']},
        'nombre': {'type': 'string', 'minLength': 1, 'maxLength': 150},
        'descripcion': {'type': 'string', 'maxLength': 4000},
        'precio': {'type': 'string', 'pattern': r'^[0-9]+(\.[0-9]{1,2})?$'},
        'precio_promocional': {'type': ['string', 'null'], 'pattern': r'^[0-9]+(\.[0-9]{1,2})?$'},
        'moneda': {'enum': ['EUR', 'USD', 'MXN', 'ARS', 'COP', 'CLP', 'PEN', 'BRL']},
        'sku': {'type': 'string', 'minLength': 1, 'maxLength': 100},
        'imagen': {'type': 'string', 'minLength': 1, 'maxLength': 1000},
        'destacado': {'type': 'boolean'},
    },
}
CATALOG_IMAGE_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': ['reference', 'sha256', 'size_bytes', 'task_id', 'illustrative', 'catalog_sku'],
    'properties': {
        'reference': {'type': 'string', 'pattern': '^[0-9a-f]{32}$'},
        'sha256': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'},
        'size_bytes': {'type': 'integer', 'minimum': 1, 'maximum': 8 * 1024 * 1024},
        'task_id': {'type': 'string', 'format': 'uuid'},
        'illustrative': {'const': True},
        'catalog_sku': {'type': 'string', 'minLength': 1, 'maxLength': 100},
    },
}


def default_registry(*, conn=None, engine=None, owner=None) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ToolSpec(
        id='dpia.test.echo', provider='local.test', capability='local-test',
        implementation_status='LOCAL_TEST_ONLY',
        contract_reference='agent_engine.demo_handler; no external network calls',
        input_schema={'type': 'object', 'additionalProperties': False,
                      'properties': {'message': {'type': 'string', 'maxLength': 500}}},
    ))
    registry.register(ToolSpec(
        id='dpia.amazon.search', provider='dpia.scraper', capability='search',
        implementation_status='IMPLEMENTED',
        contract_reference='agent_engine.provider_handlers; DPIA Scraper /base44/scraping',
        input_schema={
            'type': 'object', 'additionalProperties': False,
            'required': ['query', 'country'],
            'properties': {
                'query': {'type': 'string', 'minLength': 1, 'maxLength': 500},
                'max_products': {'type': 'integer', 'minimum': 1, 'maximum': 10},
                'country': {'enum': ['Argentina', 'Italia', 'España', 'Polonia', 'México', 'Uruguay']},
                'city': {'type': 'string', 'minLength': 1, 'maxLength': 100},
                'postal_id': {'type': 'integer', 'minimum': 1},
                'scope_id': {'type': 'integer', 'minimum': 1},
                'category_id': {'type': 'integer', 'minimum': 1},
                'language': {'enum': ['es', 'en', 'it', 'pl']},
            },
        },
    ))
    registry.register(ToolSpec(
        id='openai.analysis', provider='openai.responses', capability='analysis',
        implementation_status='IMPLEMENTED',
        contract_reference='agent_engine.provider_handlers; OpenAI /responses',
        input_schema={'type': 'object', 'additionalProperties': False,
                      'properties': {'instructions': {'type': 'string', 'maxLength': 8000}}},
    ))
    from .script_adjustment import TOOL
    registry.register(ToolSpec(id=TOOL, provider='openai.codex', capability='analysis',
        implementation_status='IMPLEMENTED', contract_reference='Bot421 script adjustment',
        input_schema={'type': 'object', 'additionalProperties': False,
                      'required': ['script', 'duration_seconds', 'language'],
                      'properties': {'script': {'type': 'string', 'minLength': 1, 'maxLength': 20000},
                                     'duration_seconds': {'enum': [15, 30, 60]},
                                     'language': {'enum': ['es', 'en', 'it']}}}))
    from .quote_draft import INPUT, TOOL as QUOTE
    registry.register(ToolSpec(id=QUOTE, provider='openai.codex', capability='analysis',
        implementation_status='IMPLEMENTED', contract_reference='B2B customer quote draft', input_schema=INPUT))
    from .image_worker import TOOL as IMAGE
    registry.register(ToolSpec(id=IMAGE, provider='openai.codex', capability='image',
        implementation_status='IMPLEMENTED', contract_reference='Codex business gallery',
        input_schema={'type': 'object', 'additionalProperties': False, 'required': ['position','direction'],
            'properties': {'position': {'enum': list(range(20))},
                           'direction': {'type': 'string', 'minLength': 1, 'maxLength': 8000},
                           # Operación 11: dirección visual propia del elemento y su sku.
                           # Sin subject, el worker usa VIEWS[position] (operación 35).
                           'subject': {'type': 'string', 'minLength': 1, 'maxLength': 8000},
                           'catalog_sku': {'type': 'string', 'minLength': 1, 'maxLength': 100}}}))
    from .publication_worker import TOOL as PUBLICATION
    registry.register(ToolSpec(id=PUBLICATION, provider='dpia.b2b', capability='publication',
        implementation_status='IMPLEMENTED', contract_reference='B2B business publication',
        input_schema={'type': 'object', 'additionalProperties': False, 'required': ['business_id','content','photos'],
            'properties': {'business_id': {'type': 'string', 'format': 'uuid'}, 'content': {'type': 'object'},
                           'photos': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'string'}}}}))
    from .catalog import TOOL as CATALOG
    registry.register(ToolSpec(id=CATALOG, provider='dpia.b2b', capability='publication',
        implementation_status='IMPLEMENTED',
        contract_reference='B2B business catalog; Bot421 micrositio_catalogo_elemento',
        input_schema={'type': 'object', 'additionalProperties': False,
            'required': ['business_id', 'publication_id', 'idempotency_key', 'content', 'elementos', 'images'],
            'properties': {'business_id': {'type': 'string', 'format': 'uuid'},
                           'publication_id': {'type': 'integer', 'minimum': 1},
                           'idempotency_key': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                           'content': {'type': 'object'},
                           'elementos': {'type': 'array', 'minItems': 1, 'maxItems': 10,
                                          'items': CATALOG_ELEMENT_SCHEMA},
                           'images': {'type': 'array', 'minItems': 1, 'maxItems': 10,
                                       'items': CATALOG_IMAGE_SCHEMA}}}))
    from .video_plan import SCRIPT,PRODUCE,INPUT
    for identifier,provider in ((SCRIPT,'openai.responses'),(PRODUCE,'heygen.rest')):
        registry.register(ToolSpec(id=identifier,provider=provider,capability='video',
            input_schema=INPUT,implementation_status='IMPLEMENTED',contract_reference='agent_engine.video_worker'))
    # Composite capability: execution requires BOTH existing provider grants.
    from .commercial import TOOL, INPUT_SCHEMA
    registry.register(ToolSpec(id=TOOL, provider='dpia.scraper', capability='commercial',
        input_schema=INPUT_SCHEMA, implementation_status='IMPLEMENTED',
        contract_reference='B2B internal commercial operation; dpia.results.v2 -> agents.result.v1'))
    if conn is not None or engine is not None:
        from .mcp_catalog import LiveRegistry
        return LiveRegistry(registry,conn,engine,owner)
    return registry
