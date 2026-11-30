# Codex Provider Implementation - Testing & Validation Guide

## Quick Start

### 1. Verify Provider Registration

```bash
cd /workspaces/ms-dpia-agents
python -c "
import sys
sys.path.insert(0, 'src')
from agent_engine.integrations import PROVIDERS
print('Registered providers:', list(PROVIDERS.keys()))
print('Codex spec:', PROVIDERS['codex'])
"
```

**Expected Output:**
```
Registered providers: ['dpia-scraper', 'openai', 'codex']
Codex spec: {'provider': 'openai.codex', 'tool': 'openai.analysis', 'capability': 'analysis'}
```

### 2. Verify Config Variables

```bash
python -c "
import sys
sys.path.insert(0, 'src')
import config
vars = ['DPIA_CODEX_ENABLED', 'DPIA_CODEX_SOCKET', 'DPIA_CODEX_TIMEOUT_SECONDS', 'DPIA_CODEX_MODEL']
for v in vars:
    print(f'{v}: {getattr(config, v)}')
"
```

**Expected Output:**
```
DPIA_CODEX_ENABLED: False
DPIA_CODEX_SOCKET: /run/dpia-codex/bridge.sock
DPIA_CODEX_TIMEOUT_SECONDS: 120
DPIA_CODEX_MODEL: gpt-6.2-sol
```

### 3. Test CodexBridgeHTTP Class

```bash
python << 'EOF'
import sys
sys.path.insert(0, 'src')
from agent_engine.codex_transport import CodexBridgeHTTP

config = {
    'DPIA_CODEX_SOCKET': '/tmp/nonexistent.sock',
    'DPIA_CODEX_TIMEOUT_SECONDS': 30,
}

bridge = CodexBridgeHTTP(config)
print(f'Bridge available: {bridge.available()}')  # Should be False
print('✓ CodexBridgeHTTP works correctly')
EOF
```

### 4. Test Provider Configuration

```bash
python << 'EOF'
import sys
sys.path.insert(0, 'src')
from sqlalchemy import create_engine
from agent_engine.integration_models import metadata
from agent_engine.integrations import IntegrationService
from cryptography.fernet import Fernet

engine = create_engine('sqlite:///:memory:')
metadata.create_all(engine)

config = {
    'AGENTS_INTEGRATION_MASTER_KEY': Fernet.generate_key().decode(),
    'DPIA_CODEX_ENABLED': False,
}

service = IntegrationService(engine, config)
defaults = service.defaults('codex')
print('Codex defaults:', defaults)
print('✓ Configuration works correctly')
EOF
```

## Running Tests

### Unit Tests (Mocked)

```bash
cd /workspaces/ms-dpia-agents

# Note: Tests in tests/ are normally excluded from git
# Run with explicit path to Python
python -m unittest -v 2>&1 | grep -E "test_codex|OK|FAILED"
```

### Manual Integration Test

```bash
python << 'EOF'
import sys
sys.path.insert(0, 'src')

# Test 1: Provider in PROVIDERS dict
from agent_engine.integrations import PROVIDERS, BY_PROVIDER
assert 'codex' in PROVIDERS, "Codex not in PROVIDERS"
assert PROVIDERS['codex']['provider'] == 'openai.codex'
assert 'openai.codex' in BY_PROVIDER
print("✓ Test 1: Provider registration - PASSED")

# Test 2: Config defaults
from agent_engine.integrations import IntegrationService
from agent_engine.integration_models import metadata
from sqlalchemy import create_engine
from cryptography.fernet import Fernet

engine = create_engine('sqlite:///:memory:')
metadata.create_all(engine)
config = {
    'AGENTS_INTEGRATION_MASTER_KEY': Fernet.generate_key().decode(),
    'DPIA_CODEX_MODEL': 'gpt-6.2-sol',
    'DPIA_CODEX_TIMEOUT_SECONDS': 120,
}
service = IntegrationService(engine, config)
defaults = service.defaults('codex')
assert defaults['model'] == 'gpt-6.2-sol'
assert defaults['timeout_seconds'] == 120
print("✓ Test 2: Configuration defaults - PASSED")

# Test 3: Valid config validation
valid_config = {
    'model': 'gpt-6.2-sol',
    'timeout_seconds': 60,
    'max_output_tokens': 2000
}
result = service.valid_config('codex', valid_config)
assert result['model'] == 'gpt-6.2-sol'
print("✓ Test 3: Config validation - PASSED")

# Test 4: Manager reasoning integration
from agent_engine.manager_reasoning import reasoner, CodexReasoner, OpenAIReasoner
from unittest.mock import Mock

service_mock = Mock()
service_mock.config = {'DPIA_CODEX_ENABLED': True}

row_mock = {'config': {'model': 'gpt-6.2-sol', 'timeout_seconds': 30}}
r = reasoner(service_mock, row_mock, None, 'openai.codex')
assert isinstance(r, CodexReasoner)
print("✓ Test 4: Manager reasoning selection - PASSED")

# Test 5: Provider doesn't break OpenAI
assert PROVIDERS['openai']['provider'] == 'openai.responses'
print("✓ Test 5: OpenAI provider unchanged - PASSED")

print("\n✓✓✓ All integration tests PASSED ✓✓✓")
EOF
```

## File Structure

```
/workspaces/ms-dpia-agents/
├── src/agent_engine/
│   ├── integrations.py              # Modified: Added 'codex' provider
│   ├── provider_transport.py        # Modified: Added probe for 'codex'
│   ├── provider_access.py           # Unchanged
│   ├── manager_reasoning.py         # Modified: Added CodexReasoner
│   ├── codex_transport.py           # NEW: Codex Bridge transport
│   └── config.py                    # Modified: Added DPIA_CODEX_* vars
├── deployment/
│   ├── codex-bridge-service.py      # NEW: Bridge service implementation
│   ├── dpia-codex-bridge.service    # NEW: systemd unit file
│   └── agent-integrations.sql       # Unchanged
├── docs/
│   ├── CODEX_BRIDGE_SETUP.md        # NEW: Installation guide
│   └── CODEX_PROVIDER_ARCHITECTURE.md # NEW: Architecture docs
└── tests/
    └── test_codex_provider.py       # NEW: Unit tests
```

## Key Design Decisions

### 1. No Schema Migration Required

The Codex provider reuses the existing `ae_integrations` table. No new tables or columns needed.

```sql
-- Existing table schema supports Codex without changes
CREATE TABLE ae_integrations (
  id VARCHAR(40) PRIMARY KEY,  -- Can be 'codex'
  config JSON,                 -- Stores model, timeout, max_tokens
  credential_ciphertext TEXT,  -- NULL for Codex (uses ChatGPT auth)
  enabled BOOLEAN,
  ...
)
```

### 2. No Fallback to OpenAI

If Codex is selected but unavailable, an error is raised. No automatic fallback to maintain explicit routing.

### 3. Shared Tool ID

Codex shares `'openai.analysis'` tool with OpenAI provider, since both are analysis/reasoning providers.

### 4. Global Engine Selection, Not Per-Request

OpenAI Responses and Codex are selected as mutually exclusive global engines
from the OpenAI/OpenAI Codex cards in `/integrations` (enabling one disables
the other). The active engine is snapshotted once per job at creation time
(`Dispatcher.submit` → `active_reasoning_provider(conn)`), so Planner, Manager
Reasoning and the Analysis worker tool all use it automatically; there is no
per-request `reasoning_provider` selector in Skills or elsewhere.

## Common Issues & Solutions

### Issue: Import Error for codex_transport

**Solution:** Ensure src/ is in Python path
```bash
python -c "import sys; sys.path.insert(0, 'src'); from agent_engine.codex_transport import CodexBridgeHTTP"
```

### Issue: IntegrationService not initialized properly

**Solution:** Create engine and populate metadata first
```python
from sqlalchemy import create_engine
from agent_engine.integration_models import metadata
engine = create_engine('sqlite:///:memory:')
metadata.create_all(engine)
```

### Issue: Fernet key generation

**Solution:** Use proper key generation
```python
from cryptography.fernet import Fernet
key = Fernet.generate_key().decode()
config = {'AGENTS_INTEGRATION_MASTER_KEY': key}
```

## Next Steps

### For Testing
1. Enable bridge service in AWS
2. Configure `DPIA_CODEX_ENABLED=true`
3. Toggle Codex on from the Integrations UI (verify OpenAI gets auto-disabled)
4. Submit a Skill or agent request and verify it is answered by Codex
5. Verify logs and monitoring

### For Documentation
1. Add to deployment README
2. Create troubleshooting guide
3. Add to runbooks for ops

### For Future Work
1. Cost tracking for Codex usage
4. Performance monitoring dashboard

## Quick Reference Commands

```bash
# Check provider is registered
python -c "import sys; sys.path.insert(0, 'src'); from agent_engine.integrations import PROVIDERS; print(PROVIDERS.keys())"

# View git changes
git diff HEAD~2 src/agent_engine/integrations.py

# See all Codex-related files
git ls-files | grep -i codex

# Check config variables
grep DPIA_CODEX src/config.py

# Count lines added
git diff HEAD~2 --stat

# View commit history
git log --oneline -5
```

## Validation Checklist Before PR

- [x] Provider registered in PROVIDERS dict
- [x] Config variables defined in config.py
- [x] Transport layer (codex_transport.py) created
- [x] Probe implemented in provider_transport.py
- [x] Manager reasoning adapter (CodexReasoner) created
- [x] Bridge service implementation (Python script)
- [x] systemd unit file created
- [x] Unit tests written and passing
- [x] No breaking changes to existing providers
- [x] No credentials in logs or commits
- [x] Documentation created
- [x] Code follows repository conventions

---

**Last Updated:** 2024-11-30
**Branch:** feature/native-codex-provider
