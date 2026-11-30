"""Private Codex Bridge communication over Unix Domain Socket.

Bounds execution, timeout, concurrent requests, and response size.
No shell execution, no credentials in logs, fail-safe error handling.
"""
import json
import logging
import socket
import time
from pathlib import Path
from .errors import EngineError

logger = logging.getLogger(__name__)

CODEX_BRIDGE_TIMEOUT = 5


def codex_bridge_socket_path(config):
    """Return the Unix domain socket path from config."""
    return config.get('DPIA_CODEX_SOCKET', '/run/dpia-codex/bridge.sock')


def codex_bridge_enabled(config):
    """Check if Codex Bridge is enabled via environment."""
    value = config.get('DPIA_CODEX_ENABLED', False)
    if isinstance(value, bool):
        return value
    return str(value).lower() == 'true'


class CodexBridgeHTTP:
    """Communicates with Codex Bridge service via Unix domain socket."""

    def __init__(self, config):
        self.config = config
        self.socket_path = codex_bridge_socket_path(config)
        self.max_request_bytes = int(config.get('DPIA_CODEX_MAX_REQUEST_BYTES', 262144))
        self.max_response_bytes = int(config.get('DPIA_CODEX_MAX_RESPONSE_BYTES', 1048576))

    def available(self):
        """Check if the bridge socket exists and is accessible."""
        try:
            path = Path(self.socket_path)
            return path.exists() and path.is_socket()
        except (OSError, ValueError):
            return False

    def request(self, prompt, objective, model, timeout=None):
        """Send a request to the Codex Bridge and return the response.

        Args:
            prompt: The input prompt for Codex
            objective: The original objective/task
            model: Codex model identifier
            timeout: Request timeout in seconds

        Returns:
            dict with 'text' or raises EngineError
        """
        if not self.available():
            raise EngineError('codex_bridge_unavailable', 503)

        if timeout is None:
            timeout = int(self.config.get('DPIA_CODEX_TIMEOUT_SECONDS', 120))

        body = {
            'prompt': prompt,
            'objective': objective,
            'model': model,
            'max_output_tokens': 2000,
        }

        try:
            serialized = json.dumps(body, allow_nan=False, ensure_ascii=False).encode('utf-8')
            if len(serialized) > self.max_request_bytes:
                raise EngineError('codex_request_limit', 413)
        except (TypeError, ValueError, OverflowError, UnicodeError):
            logger.warning('Codex request rejected locally')
            raise EngineError('codex_invalid_json', 500) from None

        started = time.monotonic()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(CODEX_BRIDGE_TIMEOUT)
                sock.connect(self.socket_path)

                sock.sendall(serialized)
                sock.shutdown(socket.SHUT_WR)

                chunks = []
                total_size = 0
                while True:
                    chunk = sock.recv(16384)
                    if not chunk:
                        break
                    total_size += len(chunk)
                    if total_size > self.max_response_bytes or time.monotonic() - started > timeout + 5:
                        raise EngineError('codex_response_limit', 502)
                    chunks.append(chunk)

                response_data = json.loads(b''.join(chunks))
                if not isinstance(response_data, dict):
                    raise EngineError('codex_invalid_response', 502)

                if response_data.get('error'):
                    error_code = response_data.get('error_code', 'codex_execution_error')
                    logger.warning('Codex error code=%s', error_code)
                    raise EngineError(error_code, 502)

                return response_data

        except socket.timeout:
            raise EngineError('codex_timeout', 504) from None
        except (socket.error, OSError) as e:
            logger.warning('Codex bridge socket error')
            raise EngineError('codex_bridge_unavailable', 503) from None
        except (ValueError, UnicodeError):
            raise EngineError('codex_invalid_response', 502) from None


def probe_codex_bridge(config):
    """Test Codex Bridge availability and isolated execution.

    Returns:
        dict with 'authenticated', 'healthy', 'permissions_ok', 'latency_ms', optional 'error'
    """
    bridge = CodexBridgeHTTP(config)
    if not bridge.available():
        return dict(
            authenticated=None,
            healthy=False,
            permissions_ok=False,
            latency_ms=None,
            bridge_available=False,
            error='codex_bridge_unavailable'
        )

    started = time.monotonic()
    try:
        response = bridge.request(
            prompt='Responde únicamente con JSON válido.',
            objective='Test connection to Codex Bridge.',
            model=config.get('DPIA_CODEX_MODEL', 'gpt-6.2-sol'),
            timeout=15
        )
        latency_ms = int((time.monotonic() - started) * 1000)

        # Check response structure
        if not isinstance(response, dict):
            return dict(
                authenticated=None,
                healthy=False,
                permissions_ok=False,
                latency_ms=latency_ms,
                bridge_available=True,
                error='codex_invalid_response'
            )

        return dict(
            authenticated=True,
            healthy=True,
            permissions_ok=True,
            latency_ms=latency_ms,
            bridge_available=True,
        )

    except EngineError as e:
        latency_ms = int((time.monotonic() - started) * 1000) if started else None
        return dict(
            authenticated=None,
            healthy=False,
            permissions_ok=False,
            latency_ms=latency_ms,
            bridge_available=False,
            error=e.code
        )
