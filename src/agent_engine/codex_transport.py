"""Private Codex Bridge communication over Unix Domain Socket.

Bounds execution, timeout, concurrent requests, and response size.
No shell execution, no credentials in logs, fail-safe error handling.
Uses explicit message framing (4-byte length prefix) for reliable communication.
"""
import json
import logging
import re
import socket
import struct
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
    return str(value).strip().lower() == 'true'


class CodexBridgeHTTP:
    """Communicates with Codex Bridge service via Unix domain socket.

    Protocol:
    - Request: [4-byte length LE][JSON payload]
    - Response: [4-byte length LE][JSON payload]
    """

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

    def _read_exact(self, sock, n, deadline):
        data = bytearray()
        while len(data) < n:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout
            sock.settimeout(remaining)
            chunk = sock.recv(min(65536, n - len(data)))
            if not chunk:
                return None
            data.extend(chunk)
        return data

    def request(self, prompt, objective, model, timeout=None, *, text_only=False, image=False):
        """Send a request to the Codex Bridge and return the response.

        Args:
            prompt: The input prompt for Codex
            objective: The original objective/task
            model: Codex model identifier
            timeout: Request timeout in seconds

        Returns:
            dict with 'output' (parsed JSON) or raises EngineError
        """
        if not self.available():
            raise EngineError('codex_bridge_unavailable', 503)

        if timeout is None:
            timeout = int(self.config.get('DPIA_CODEX_TIMEOUT_SECONDS', 120))

        if type(timeout) is not int or not 1 <= timeout <= 300:
            raise EngineError('codex_invalid_timeout', 400)

        body = {
            'prompt': prompt,
            'model': model,
            'timeout_seconds': timeout,
        }

        if image:
            body['operation'] = 'generate_image'
        if text_only:
            body['text_only'] = True

        try:
            serialized = json.dumps(body, allow_nan=False, ensure_ascii=False).encode('utf-8')
            if len(serialized) > self.max_request_bytes:
                raise EngineError('codex_request_limit', 413)
        except (TypeError, ValueError, OverflowError, UnicodeError):
            logger.warning('Codex request rejected locally')
            raise EngineError('codex_invalid_json', 500) from None

        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(CODEX_BRIDGE_TIMEOUT)
                sock.connect(self.socket_path)

                # Send request with length prefix
                length_bytes = struct.pack('<I', len(serialized))
                sock.sendall(length_bytes + serialized)
                sock.shutdown(socket.SHUT_WR)

                # Leave time for the server's process-group cleanup and framing.
                response_deadline = time.monotonic() + timeout + 2
                length_data = self._read_exact(sock, 4, response_deadline)
                if length_data is None:
                    raise EngineError('codex_bridge_disconnected', 503)

                response_len = struct.unpack('<I', length_data)[0]
                if not 0 < response_len <= self.max_response_bytes:
                    raise EngineError('codex_response_limit', 502)

                # Read response data
                response_bytes = self._read_exact(sock, response_len, response_deadline)
                if response_bytes is None:
                    raise EngineError('codex_bridge_disconnected', 503)

                # Parse response
                try:
                    response_data = json.loads(response_bytes.decode('utf-8'))
                except (ValueError, UnicodeDecodeError, RecursionError):
                    raise EngineError('codex_invalid_response', 502)

                if not isinstance(response_data, dict):
                    raise EngineError('codex_invalid_response', 502)

                # Check for error
                if response_data.get('error'):
                    error_code = response_data.get('error_code')
                    if not isinstance(error_code, str) or not re.fullmatch(r'[a-z_]{1,64}', error_code):
                        raise EngineError('codex_invalid_response', 502)
                    status = {'codex_timeout': 504, 'codex_busy': 503,
                              'codex_disabled': 503, 'isolation_unavailable': 503}.get(error_code, 502)
                    raise EngineError(error_code, status)

                # Validate response has 'output'
                if not isinstance(response_data.get('output'), dict) or response_data.get('model') != model:
                    raise EngineError('codex_invalid_response', 502)

                if text_only and response_data.get('text_only_verified') is not True:
                    raise EngineError('isolation_unavailable', 503)
                return response_data

        except socket.timeout:
            raise EngineError('codex_timeout', 504) from None
        except OSError:
            logger.warning('Codex bridge socket operation failed')
            raise EngineError('codex_bridge_unavailable', 503) from None


    def image_bytes(self, reference):
        if not isinstance(reference, str) or not re.fullmatch(r'[0-9a-f]{32}', reference):
            raise EngineError('codex_invalid_response', 502)
        request = json.dumps({'operation': 'read_image', 'reference': reference}).encode()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(CODEX_BRIDGE_TIMEOUT)
                sock.connect(self.socket_path)
                sock.sendall(struct.pack('<I', len(request)) + request)
                sock.shutdown(socket.SHUT_WR)
                deadline = time.monotonic() + 10
                header = self._read_exact(sock, 4, deadline)
                size = struct.unpack('<I', header)[0] if header else 0
                if 0 < size <= 8 * 1024 * 1024:
                    data = self._read_exact(sock, size, deadline)
                    if data and data.startswith(b'\x89PNG\r\n\x1a\n'):
                        return bytes(data)
        except OSError:
            pass
        raise EngineError('image_artifact_unavailable', 502)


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
            prompt='Responde únicamente con un JSON válido que contenga {"status":"ok"}.',
            objective='Test connection to Codex Bridge.',
            model=config.get('model') or config.get('DPIA_CODEX_MODEL', 'gpt-6.2-sol'),
            timeout=min(config.get('timeout_seconds', 45), 45)
        )
        latency_ms = int((time.monotonic() - started) * 1000)

        # Check response has valid output
        if response['output'].get('status') != 'ok':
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
            bridge_available=e.code != 'codex_bridge_unavailable',
            error=e.code
        )
