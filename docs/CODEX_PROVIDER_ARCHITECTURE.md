# OpenAI Codex Provider Architecture

## Overview

The Codex provider integrates OpenAI Codex as an experimental native agent provider, complementing the existing OpenAI API provider. It uses a private Unix domain socket bridge to communicate with Codex CLI, maintaining security isolation while enabling advanced reasoning capabilities.

## Component Diagram

```
┌─────────────────────────────────────────────────────────────────┐
│                      DPIA Agents System                         │
│  (Web Dashboard, API, Workers in Docker containers)             │
└──────────────────────────┬──────────────────────────────────────┘
                           │
                    /run/dpia-codex/bridge.sock
                    (Unix Domain Socket)
                           │
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│          Codex Bridge Service (systemd)                         │
│  ┌─────────────────────────────────────────────────────────┐  │
│  │ • Run as dpia-codex user (unprivileged)               │  │
│  │ • Listen on Unix domain socket                        │  │
│  │ • Enforce read-only filesystem                        │  │
│  │ • Limit concurrency (max 1)                           │  │
│  │ • Enforce timeout (120s default)                      │  │
│  │ • Validate request/response sizes                     │  │
│  └─────────────────────────────────────────────────────────┘  │
└──────────────────────────┬──────────────────────────────────────┘
                           │
                     subprocess (no shell)
                           │
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│          Codex CLI (sandboxed with Bubblewrap)                  │
│  ┌─────────────────────────────────────────────────────────┐  │
│  │ • Authentication: ChatGPT Plus account                 │  │
│  │ • Sandbox: read-only by default                        │  │
│  │ • No network access outside OpenAI                     │  │
│  │ • No privilege escalation                              │  │
│  └─────────────────────────────────────────────────────────┘  │
└──────────────────────────┬──────────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                    OpenAI API                                   │
│           (via Codex CLI authentication)                        │
└─────────────────────────────────────────────────────────────────┘
```

## Module Structure

### Core Integration Modules

```
src/agent_engine/
├── integrations.py                 # Main integration service
│   ├── PROVIDERS dict              # Define 'codex' provider
│   ├── IntegrationService          # Manages provider configuration
│   └── defaults(), valid_config()  # Codex-specific config
├── provider_transport.py           # Network transport layer
│   └── probe()                     # Diagnostic probe for all providers
├── provider_access.py              # Access control
│   └── can_use()                   # Check if Codex available
├── codex_transport.py              # NEW: Codex-specific transport
│   ├── CodexBridgeHTTP            # Unix socket client
│   ├── probe_codex_bridge()        # Health check for bridge
│   └── Bounded execution & timeout
├── manager_reasoning.py            # Reasoning provider selection
│   ├── OpenAIReasoner              # Existing OpenAI reasoner
│   ├── CodexReasoner               # NEW: Codex reasoner
│   └── reasoner()                  # Provider selection logic
└── config.py                       # Environment configuration
    └── DPIA_CODEX_* variables
```

### Deployment Modules

```
deployment/
├── agent-integrations.sql          # Schema (unchanged)
├── codex-bridge-service.py         # NEW: Service implementation
└── dpia-codex-bridge.service       # NEW: systemd unit file
```

## Data Flow: Planning

```
Client Request
    │
    ▼
Dispatcher (existing)
    │ Validates limits, budget, permissions
    ▼
Planner.__init__(reasoning_provider='openai.codex')
    │
    ├─── Retrieve provider config (openai vs codex)
    │
    ├─── OpenAI API: /v1/responses endpoint
    │    └─ Request: objective, tools, instructions
    │       Response: JSON structured plan
    │
    └─── Codex (via Bridge):
         └─ Request: objectives, tools, instructions
            Response: JSON structured plan
```

## Data Flow: Manager Reasoning

```
Execution Manager (after tool execution)
    │
    ├─── Need reasoning decision?
    │
    ▼
reasoner(provider='openai.codex')
    │
    ├─── OpenAI: HTTP request to /v1/responses
    │
    └─── Codex:
         ├─ Connect to /run/dpia-codex/bridge.sock
         ├─ Send: prompt, objective, model
         ├─ Receive: JSON decision
         └─ Return: formatted response
```

## Security Model

### Threat: Arbitrary Code Execution

**Mitigation:**
- No shell invocation (`shell=False` in subprocess)
- Explicit argument list (no interpolation)
- No user input in command construction
- Codex sandboxed with bubblewrap

### Threat: Credential Leakage

**Mitigation:**
- No ChatGPT credentials in DPIA agents
- Codex authentication pre-configured on host
- No credential logging
- Request/response bodies truncated in logs

### Threat: Resource Exhaustion

**Mitigation:**
- Bounded concurrency (semaphore max=1)
- Timeout enforcement (default 120s)
- Request size limit (256 KB)
- Response size limit (1 MB)

### Threat: Unauthorized Access to Bridge

**Mitigation:**
- Unix domain socket (no network)
- Socket permissions (660, dpia-codex:docker)
- Read-only filesystem for service
- No privilege escalation (unprivileged user)

### Threat: Fallback to Insecure Provider

**Mitigation:**
- No silent fallback to OpenAI API
- Explicit error on Codex failure
- Configuration-based provider selection

## Configuration

### Environment Variables

```bash
# Enable/disable Codex provider
DPIA_CODEX_ENABLED=false              # Default: false (disabled)

# Bridge socket configuration
DPIA_CODEX_SOCKET=/run/dpia-codex/bridge.sock
DPIA_CODEX_TIMEOUT_SECONDS=120        # Default: 120s

# Model configuration
DPIA_CODEX_MODEL=gpt-6.2-sol          # Default: gpt-6.2-sol

# Concurrency and size limits
DPIA_CODEX_MAX_CONCURRENT=1           # Default: 1
DPIA_CODEX_MAX_REQUEST_BYTES=262144   # Default: 256 KB
DPIA_CODEX_MAX_RESPONSE_BYTES=1048576 # Default: 1 MB

# Internal use flag
DPIA_CODEX_INTERNAL_ONLY=true         # Default: true
```

### Database Configuration

No database migrations required. Codex provider uses existing `ae_integrations` table:

```sql
INSERT INTO ae_integrations (
  id, config, credential_ciphertext, enabled, revision, diagnostic, checked_at, last_success_at, updated_at
) VALUES (
  'codex',
  JSON_OBJECT('model', 'gpt-6.2-sol', 'timeout_seconds', 120, 'max_output_tokens', 2000),
  NULL,
  FALSE,
  1,
  JSON_OBJECT(),
  NULL,
  NULL,
  NOW()
);
```

## Provider Registration

### PROVIDERS Dictionary

```python
PROVIDERS = {
    'codex': {
        'provider': 'openai.codex',
        'tool': 'openai.analysis',
        'capability': 'analysis',
    }
}
```

**Fields:**
- `provider`: Globally unique provider ID
- `tool`: Tool registry key (shared with OpenAI)
- `capability`: Reasoning/analysis type

## Integration Points

### 1. Planner (Automatic Planning)

The Planner optionally uses Codex for generating execution plans:

```python
# Select provider based on request
if request.get('reasoning_provider') == 'openai.codex':
    provider_config = service.row(conn, 'codex')
    secret = service.decrypt(provider_config)  # Unused for Codex
    # Execute plan via Codex...
else:
    provider_config = service.row(conn, 'openai')
    secret = service.decrypt(provider_config)
    # Execute plan via OpenAI API...
```

### 2. Manager Reasoning (Decision-Making)

The Manager optionally uses Codex for evaluating execution results:

```python
# Selection via config
provider = config.get('MANAGER_REASONING_PROVIDER', 'openai')
if provider == 'codex':
    r = CodexReasoner(service, row, config)
else:
    r = OpenAIReasoner(service, row, secret)

# Unified interface
response = r.decide(inputs, budget)
```

### 3. Skills Testing

The Skills testing interface allows selecting Codex:

```json
{
  "skill": true,
  "skill_id": "commercial-search",
  "objective": "...",
  "reasoning_provider": "openai.codex"
}
```

## Backward Compatibility

- **Existing requests:** Continue using OpenAI API (default)
- **No schema changes:** ae_integrations table structure unchanged
- **No credential migration:** ChatGPT auth managed separately
- **No fallback:** Explicit error if Codex unavailable
- **Opt-in only:** Disabled by default

## Limitations

### Current (By Design)

1. **Internal use only:** No commercial production deployment
2. **Single concurrency:** Maximum 1 concurrent request
3. **Fixed model:** Cannot override gpt-6.2-sol in production
4. **ChatGPT auth:** Requires personal ChatGPT Plus account
5. **Admin access:** Only administrators can test/enable

### Future Considerations

1. Increase concurrency (requires locking strategy)
2. Support multiple Codex models
3. Add caching layer for identical prompts
4. Implement request deduplication
5. Add cost tracking/billing

## Testing Strategy

### Unit Tests

- Provider registration
- Configuration validation
- Transport layer (mocked socket)
- Manager reasoning selection
- Error handling

### Integration Tests

- End-to-end Skills testing with Codex
- Fallback behavior verification
- Concurrency limits
- Timeout enforcement

### Manual Validation

1. Install bridge service
2. Navigate to Integrations > OpenAI Codex
3. Click "Test Connection"
4. Verify status shows bridge available
5. Test Skills with reasoning_provider=openai.codex

## Monitoring and Logging

### Service Logs

```bash
journalctl -u dpia-codex-bridge -f
# Output: 2024-11-30T09:49:54.241Z - INFO - Socket bound to: /run/dpia-codex/bridge.sock
#         2024-11-30T09:49:55.123Z - INFO - Executing Codex with model: gpt-6.2-sol
#         2024-11-30T09:49:56.456Z - INFO - Latency: 1150ms
```

### Diagnostic Metrics

Captured in provider diagnostics:

```json
{
  "healthy": true,
  "authenticated": true,
  "permissions_ok": true,
  "bridge_available": true,
  "latency_ms": 1150,
  "last_success_at": "2024-11-30T09:49:56Z"
}
```

### Never Logged

- ChatGPT credentials
- Request/response text (> 500 chars truncated)
- User prompts or objectives
- Model internals

## Deployment Checklist

- [ ] Review security hardening in service file
- [ ] Verify Codex CLI authentication
- [ ] Create dpia-codex user and group
- [ ] Install systemd service
- [ ] Configure socket permissions
- [ ] Test bridge connectivity
- [ ] Enable in DPIA Agents config
- [ ] Verify Skills testing works
- [ ] Monitor logs for errors
- [ ] Document integration for ops team

## Rollback Procedure

If Codex integration causes issues:

```bash
# Stop the bridge
sudo systemctl stop dpia-codex-bridge

# Disable in config (set DPIA_CODEX_ENABLED=false)
# Or remove provider from database:
DELETE FROM ae_integrations WHERE id = 'codex';

# Redeploy DPIA Agents (existing code handles missing provider)
```

No code rollback required—the feature is completely isolated.
