"""Read-only connectivity checks for scheduled pipelines; never invokes tools."""
from flask import current_app
from .errors import EngineError
from .integrations import IntegrationService, BY_PROVIDER, active_reasoning_provider, require_reasoning_engine
from .provider_transport import probe
from .mcp_catalog import require_tool
from .mcp_service import MCPService
from .mcp_transport import MCPClient


class ConnectionPreflight:
    def __init__(self, conn, registry, *, reasoning_provider=None):
        self.conn, self.registry = conn, registry
        self.service = IntegrationService(conn.engine, current_app.config)
        self.mcp_discovery = {}
        self.reasoning_provider = reasoning_provider

    def check(self, agent, step):
        identifier = step['tool']
        from .commercial import TOOL, DEPENDENCIES
        if identifier == TOOL:
            for dependency in sorted(DEPENDENCIES):self.check(agent,{'tool':dependency,'parameters':{}})
            return ('composite',TOOL)
        if identifier.startswith('mcp.'):
            server, tool, _ = require_tool(self.conn, agent['owner_id'], agent['id'], identifier)
            # Initialization and discovery cannot execute a tool or spend its call budget.
            server = dict(server, timeout_seconds=min(server['timeout_seconds'], 5))
            if server['id'] not in self.mcp_discovery:
                try:
                    secret = MCPService(self.conn.engine, current_app.config).credential(server)
                    self.mcp_discovery[server['id']] = MCPClient(server, secret).initialize().discover()
                except EngineError as error:
                    self.mcp_discovery[server['id']] = error
            tools = self.mcp_discovery[server['id']]
            if isinstance(tools, EngineError):
                raise tools
            if not any(row.get('name') == tool['tool_name'] for row in tools):
                raise EngineError('mcp_tool_unavailable', 502)
            return ('mcp', server['id'])
        provider = self.registry.tools[identifier].provider
        if identifier == 'openai.analysis':
            provider = self.reasoning_provider or active_reasoning_provider(self.conn)
        if provider == 'openai.codex':
            from .codex_transport import CodexBridgeHTTP
            require_reasoning_engine(self.conn, provider, self.service.config)
            self.service.valid_config('codex', self.service.row(self.conn, 'codex')['config'])
            if not CodexBridgeHTTP(self.service.config).available():
                raise EngineError('codex_bridge_unavailable', 503)
            return ('provider', 'codex')
        key = BY_PROVIDER.get(provider)
        if key is None:
            if provider == 'local.test':
                return ('local', provider)
            raise EngineError('provider_unavailable', 502)
        row = self.service.row(self.conn, key)
        if not row['enabled'] or not row['credential_ciphertext']:
            raise EngineError('integration_disabled', 409)
        config = self.service.valid_config(key, row['config'])
        diagnostic = probe(key, config, self.service.decrypt(row), self.service.http)
        if not diagnostic['healthy'] or not diagnostic['permissions_ok']:
            raise EngineError(diagnostic['error'] or 'provider_unavailable', 502)
        return ('provider', key)

    def prepare(self, agent, pipeline):
        available, skipped, cache = [], [], {}
        for step in pipeline:
            identifier = step['tool']
            # Probe a provider once per trigger, retaining every available step in order.
            spec = self.registry.tools[identifier]
            if identifier.startswith('mcp.'):
                key = ('mcp', identifier)
            else:
                from .commercial import TOOL
                key = ('composite',TOOL) if identifier==TOOL else ('provider',spec.provider)
            if key not in cache:
                try:
                    self.check(agent, step)
                    cache[key] = None
                except EngineError as error:
                    cache[key] = error.code
            if cache[key] is None:
                available.append(step)
            else:
                skipped.append({'tool': identifier, 'reason_code': cache[key]})
        return available, skipped
