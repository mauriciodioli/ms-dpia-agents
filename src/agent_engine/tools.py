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
        from .script_adjustment import TOOL as ADJUST
        if ADJUST in allowed or not allowed.issubset(self._tools):
            raise EngineError('unknown_capability')
        for tool_id, parameters in definition.get('tool_parameters', {}).items():
            self.validate_step({'tool': tool_id, 'parameters': parameters}, allowed)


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
    from .image_worker import TOOL as IMAGE
    registry.register(ToolSpec(id=IMAGE, provider='openai.codex', capability='image',
        implementation_status='IMPLEMENTED', contract_reference='Codex business gallery',
        input_schema={'type': 'object', 'additionalProperties': False, 'required': ['position','direction'],
            'properties': {'position': {'enum': [0,1,2]},
                           'direction': {'type': 'string', 'minLength': 1, 'maxLength': 8000}}}))
    from .publication_worker import TOOL as PUBLICATION
    registry.register(ToolSpec(id=PUBLICATION, provider='dpia.b2b', capability='publication',
        implementation_status='IMPLEMENTED', contract_reference='B2B business publication',
        input_schema={'type': 'object', 'additionalProperties': False, 'required': ['business_id','content','photos'],
            'properties': {'business_id': {'type': 'string', 'format': 'uuid'}, 'content': {'type': 'object'},
                           'photos': {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': {'type': 'string'}}}}))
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
