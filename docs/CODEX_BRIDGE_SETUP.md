# OpenAI Codex Bridge Installation Guide

## Overview

The Codex Bridge is a private systemd service that provides a Unix domain socket interface to the Codex CLI. It allows DPIA Agents to execute reasoning tasks using OpenAI Codex while maintaining security isolation and resource control.

**Status:** Experimental, internal use only

## Prerequisites

- Ubuntu 24.04 or compatible
- Codex CLI >= 0.172.0 installed and authenticated
- `codex login status` returns `Logged in using ChatGPT`
- Python 3.10+
- Bubblewrap sandbox available

## Security Architecture

```
┌──────────────────────────────────────┐
│   DPIA Agents Container (Docker)     │
│    (unprivileged user)               │
└────────────┬─────────────────────────┘
             │ Unix Domain Socket
             │ /run/dpia-codex/bridge.sock
             ▼
┌──────────────────────────────────────┐
│   Codex Bridge Service (systemd)     │
│    - dpia-codex user (no sudo)       │
│    - Read-only filesystem            │
│    - No network access               │
│    - Bounded concurrency (1)         │
│    - Bounded timeout (120s)          │
└────────────┬─────────────────────────┘
             │ subprocess
             ▼
┌──────────────────────────────────────┐
│   Codex CLI (sandboxed)              │
│    - Bubblewrap isolation            │
│    - ChatGPT authentication          │
└──────────────────────────────────────┘
```

## Installation Steps

### 1. Create Dedicated User and Group

```bash
sudo useradd --system --shell /usr/sbin/nologin \
  --home-dir /nonexistent --comment "DPIA Codex Bridge" dpia-codex

sudo usermod -aG docker $USER  # If needed for bridge debugging
```

### 2. Create Socket Directory

```bash
sudo mkdir -p /run/dpia-codex
sudo chown dpia-codex:dpia-codex /run/dpia-codex
sudo chmod 750 /run/dpia-codex
```

### 3. Install Service File

```bash
sudo cp deployment/dpia-codex-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload
```

### 4. Configure Bridge Socket Permissions

Add Docker group to allow containers to access the socket:

```bash
# If running DPIA Agents in Docker
sudo usermod -aG dpia-codex docker

# Configure AppArmor to allow socket access (if needed)
# Check: sudo aa-status | grep -E "dpia|codex"
```

### 5. Create Systemd Target (Optional)

Create a dependency target for grouped startup:

```bash
cat | sudo tee /etc/systemd/system/dpia-agents.target > /dev/null <<'EOF'
[Unit]
Description=DPIA Agents System
Documentation=file:///opt/dpia-agents/docs/

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
```

## Manual Service Management

### Start the Bridge

```bash
sudo systemctl start dpia-codex-bridge
```

### Check Status

```bash
sudo systemctl status dpia-codex-bridge
journalctl -u dpia-codex-bridge -f  # Follow logs
```

### Verify Socket Creation

```bash
ls -la /run/dpia-codex/bridge.sock
getfacl /run/dpia-codex/bridge.sock
```

### Stop the Bridge

```bash
sudo systemctl stop dpia-codex-bridge
```

### View Recent Logs

```bash
journalctl -u dpia-codex-bridge -n 50
```

## Configuration

### Environment Variables

Configure in `/etc/systemd/system/dpia-codex-bridge.service.d/override.conf`:

```bash
sudo systemctl edit dpia-codex-bridge
```

**Available variables:**

```
DPIA_CODEX_ENABLED=true|false          # Enable/disable the service
DPIA_CODEX_SOCKET=/run/dpia-codex/bridge.sock  # Socket path
DPIA_CODEX_TIMEOUT_SECONDS=120         # Request timeout
DPIA_CODEX_MODEL=gpt-6.2-sol           # Codex model
DPIA_CODEX_MAX_CONCURRENT=1            # Max concurrent requests
DPIA_CODEX_MAX_REQUEST_BYTES=262144    # Max request size
DPIA_CODEX_MAX_RESPONSE_BYTES=1048576  # Max response size
DPIA_CODEX_INTERNAL_ONLY=true          # Internal use only flag
```

### Example Override

```ini
[Service]
Environment="DPIA_CODEX_TIMEOUT_SECONDS=180"
Environment="DPIA_CODEX_MODEL=gpt-6.2-sol"
```

## Validation Checklist

### 1. Bridge Connectivity

```bash
# Test socket exists and is accessible
test -S /run/dpia-codex/bridge.sock && echo "✓ Socket exists"

# Test from Docker container (if applicable)
docker exec <container> test -S /run/dpia-codex/bridge.sock && echo "✓ Socket visible in container"
```

### 2. Isolation Verification

```bash
# Check process runs as unprivileged user
ps aux | grep codex-bridge-service
# Output should show: dpia-codex (not root)

# Verify no shell access
grep dpia-codex /etc/shells
# Output should be empty (user cannot login)
```

### 3. Sandbox Verification

```bash
# Check Bubblewrap is available
which bwrap
# Output: /usr/bin/bwrap

# Monitor resource usage during execution
watch -n 1 'ps aux | grep -E "codex|dpia-codex"'
```

### 4. Test Connection

Enable the bridge in DPIA Agents config and navigate to Integrations:

1. Admin Dashboard > Integrations > OpenAI Codex
2. Click "Test Connection"
3. Expected result: ✓ Connection successful, ✓ Bridge available

## Troubleshooting

### Socket Permission Denied

```bash
# Check permissions
ls -la /run/dpia-codex/bridge.sock

# Fix ownership
sudo chown dpia-codex:dpia-codex /run/dpia-codex/bridge.sock
sudo chmod 660 /run/dpia-codex/bridge.sock

# Verify Docker can access
docker exec <container> touch /run/dpia-codex/bridge.sock 2>&1 | grep -q "Permission denied" && echo "✗ Docker denied" || echo "✓ Docker allowed"
```

### Service Fails to Start

```bash
# Check journalctl
journalctl -u dpia-codex-bridge -n 20 --no-pager

# Common issues:
# - Socket path not writable: Check /run/dpia-codex permissions
# - Codex CLI not in PATH: Verify `which codex` returns a path
# - User doesn't exist: Run step 1 again
```

### Bridge Timeout

Increase timeout if Codex takes longer:

```bash
sudo systemctl edit dpia-codex-bridge
# Add: Environment="DPIA_CODEX_TIMEOUT_SECONDS=180"
sudo systemctl restart dpia-codex-bridge
```

### Codex Authentication Error

Verify Codex authentication:

```bash
sudo -u dpia-codex codex login status
# Should output: Logged in using ChatGPT
```

If not authenticated, re-run:

```bash
sudo -u dpia-codex codex login --device-auth
```

## Disabling the Bridge

To temporarily disable without uninstalling:

```bash
# Disable in DPIA Agents config
# Or stop the service
sudo systemctl stop dpia-codex-bridge
sudo systemctl disable dpia-codex-bridge
```

## Uninstallation

```bash
sudo systemctl stop dpia-codex-bridge
sudo systemctl disable dpia-codex-bridge
sudo rm /etc/systemd/system/dpia-codex-bridge.service*
sudo systemctl daemon-reload
sudo userdel dpia-codex
sudo rm -rf /run/dpia-codex
```

## Monitoring

### Journalctl Pattern Matching

```bash
# View all Codex Bridge logs
journalctl -u dpia-codex-bridge

# View only errors
journalctl -u dpia-codex-bridge -p err

# View last 100 lines
journalctl -u dpia-codex-bridge -n 100

# View with timestamps
journalctl -u dpia-codex-bridge --no-pager -o short-iso
```

### Performance Metrics

The bridge logs:
- Request/response times (latency_ms)
- Concurrency counts (via semaphore)
- Error codes and stack traces (truncated, never credentials)
- Model used and execution status

Monitor via:

```bash
journalctl -u dpia-codex-bridge -f | grep -E "latency|error|model"
```

## Limitations

- **Internal use only:** Not for commercial production
- **Single concurrent request:** Concurrency bounded to 1
- **Response size limit:** 1 MB max response
- **Request size limit:** 256 KB max request
- **Timeout:** Default 120 seconds per request
- **Model:** Only supports specified Codex model

## Documentation References

- [Codex CLI Documentation](https://github.com/openai/codex-cli)
- [systemd Documentation](https://www.freedesktop.org/software/systemd/man/systemd.service.html)
- [AppArmor Documentation](https://gitlab.com/apparmor/apparmor/-/wikis/home)
- [Bubblewrap Documentation](https://github.com/containers/bubblewrap)

## Support

For issues or questions, refer to:
1. Service logs: `journalctl -u dpia-codex-bridge`
2. Deployment guide: `deployment/README.md`
3. Architecture docs: `docs/ARCHITECTURE.md`
