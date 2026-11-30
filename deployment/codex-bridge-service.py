#!/usr/bin/env python3
"""Codex Bridge Service - Private Unix domain socket bridge to Codex CLI.

Runs in a sandboxed environment with:
- Read-only filesystem
- No network access
- No shell execution
- No privilege escalation
- No Docker socket access
- Bounded concurrency and timeout
- Process group cleanup
"""
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from dataclasses import dataclass
from typing import Optional
import struct

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(name)s] %(levelname)s: %(message)s',
    stream=sys.stderr
)
logger = logging.getLogger('codex-bridge')


@dataclass
class CodexBridgeConfig:
    """Configuration for Codex Bridge."""
    socket_path: str = '/run/dpia-codex/bridge.sock'
    model: str = 'gpt-6.2-sol'
    timeout_seconds: int = 120
    max_concurrent: int = 1
    max_request_bytes: int = 262144  # 256 KB
    max_response_bytes: int = 1048576  # 1 MB
    
    @classmethod
    def from_env(cls):
        """Load configuration from environment variables."""
        return cls(
            socket_path=os.getenv('DPIA_CODEX_SOCKET', cls.socket_path),
            model=os.getenv('DPIA_CODEX_MODEL', cls.model),
            timeout_seconds=int(os.getenv('DPIA_CODEX_TIMEOUT_SECONDS', cls.timeout_seconds)),
            max_concurrent=int(os.getenv('DPIA_CODEX_MAX_CONCURRENT', cls.max_concurrent)),
            max_request_bytes=int(os.getenv('DPIA_CODEX_MAX_REQUEST_BYTES', cls.max_request_bytes)),
            max_response_bytes=int(os.getenv('DPIA_CODEX_MAX_RESPONSE_BYTES', cls.max_response_bytes)),
        )

    def validate(self):
        """Validate configuration."""
        if not 5 <= self.timeout_seconds <= 300:
            raise ValueError('timeout_seconds must be 5-300')
        if not 1 <= self.max_concurrent <= 10:
            raise ValueError('max_concurrent must be 1-10')
        if not 1024 <= self.max_request_bytes <= 10_000_000:
            raise ValueError('max_request_bytes must be 1KB-10MB')
        if not 1024 <= self.max_response_bytes <= 100_000_000:
            raise ValueError('max_response_bytes must be 1KB-100MB')
        # Validate model name: alphanumeric, dash, dot, colon, underscore
        if not all(c.isalnum() or c in '.-_:' for c in self.model):
            raise ValueError('model contains invalid characters')


class CodexBridgeService:
    """Service that bridges requests to Codex CLI via Unix domain socket."""

    def __init__(self, config: CodexBridgeConfig):
        self.config = config
        self.socket_path = Path(config.socket_path)
        self.semaphore = threading.Semaphore(config.max_concurrent)
        self.server_socket: Optional[socket.socket] = None
        self.running = False
        self.active_processes = {}
        self.process_lock = threading.Lock()

    def _ensure_socket_dir(self):
        """Ensure socket directory exists with proper permissions."""
        try:
            self.socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            logger.info(f'Socket directory ready: {self.socket_path.parent}')
        except OSError as e:
            logger.error(f'Failed to create socket directory: {e}')
            raise

    def _remove_stale_socket(self):
        """Remove stale socket file if it exists."""
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
                logger.info(f'Removed stale socket: {self.socket_path}')
            except OSError as e:
                logger.warning(f'Failed to remove stale socket: {e}')

    def _create_socket(self):
        """Create and bind the Unix domain socket."""
        self._ensure_socket_dir()
        self._remove_stale_socket()

        try:
            self.server_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.server_socket.bind(str(self.socket_path))
            self.server_socket.listen(5)
            self.socket_path.chmod(0o660)
            logger.info(f'Socket bound to: {self.socket_path} (mode 660)')
        except OSError as e:
            logger.error(f'Failed to bind socket: {e}')
            raise

    def _kill_process_group(self, pid):
        """Kill process and all its children."""
        try:
            with self.process_lock:
                if pid in self.active_processes:
                    del self.active_processes[pid]
            os.killpg(os.getpgid(pid), signal.SIGKILL)
            logger.debug(f'Killed process group for pid {pid}')
        except (OSError, ProcessLookupError):
            pass

    def _execute_codex(self, request: dict, timeout_sec: int) -> dict:
        """Execute Codex CLI with the given request.
        
        Args:
            request: JSON request with 'prompt', 'model' (optional)
            timeout_sec: Timeout in seconds
            
        Returns:
            JSON response from Codex
        """
        prompt = request.get('prompt', '')
        if not isinstance(prompt, str) or not prompt.strip():
            return {
                'error': True,
                'error_code': 'invalid_prompt',
                'message': 'prompt must be a non-empty string'
            }

        model = request.get('model', self.config.model)
        if not isinstance(model, str) or not model:
            model = self.config.model

        # Validate model is in configured model
        if model != self.config.model and model != 'gpt-6.2-sol':
            return {
                'error': True,
                'error_code': 'invalid_model',
                'message': f'model must be {self.config.model}'
            }

        try:
            # Build Codex command using documented arguments
            # Arguments verified as working: --skip-git-repo-check, --sandbox read-only
            cmd = [
                'codex', 'exec',
                '--skip-git-repo-check',
                '--sandbox', 'read-only',
                prompt  # Prompt is the last positional argument
            ]

            logger.info(f'Executing Codex with model {model}: prompt length {len(prompt)}')

            # Execute subprocess without shell, in separate process group for cleanup
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=False,  # Read bytes first
                timeout=timeout_sec,
                preexec_fn=os.setsid  # Create new process group
            )

            with self.process_lock:
                self.active_processes[proc.pid] = proc

            try:
                stdout_data, stderr_data = proc.communicate(timeout=timeout_sec)
                
                with self.process_lock:
                    if proc.pid in self.active_processes:
                        del self.active_processes[proc.pid]

            except subprocess.TimeoutExpired:
                self._kill_process_group(proc.pid)
                logger.error(f'Codex timeout after {timeout_sec}s')
                return {
                    'error': True,
                    'error_code': 'codex_timeout',
                    'message': f'Codex execution exceeded {timeout_sec}s'
                }

            # Decode output safely
            try:
                stdout_text = stdout_data.decode('utf-8', errors='replace')
                stderr_text = stderr_data.decode('utf-8', errors='replace')
            except Exception as e:
                return {
                    'error': True,
                    'error_code': 'codex_decode_error',
                    'message': 'Failed to decode Codex output'
                }

            # Check return code
            if proc.returncode != 0:
                # Log stderr but don't expose it to client
                logger.warning(f'Codex returned {proc.returncode}: {stderr_text[:200]}')
                return {
                    'error': True,
                    'error_code': 'codex_execution_error',
                    'message': f'Codex exited with status {proc.returncode}'
                }

            # Validate JSON output
            if not stdout_text.strip():
                return {
                    'error': True,
                    'error_code': 'codex_empty_output',
                    'message': 'Codex returned empty output'
                }

            # Try to parse as JSON
            try:
                output_obj = json.loads(stdout_text)
            except json.JSONDecodeError as e:
                # Codex returned non-JSON output
                logger.warning(f'Codex output not JSON: {stdout_text[:100]}')
                return {
                    'error': True,
                    'error_code': 'codex_invalid_json',
                    'message': 'Codex returned non-JSON output'
                }

            # Return success with parsed JSON
            return {
                'error': False,
                'output': output_obj,
                'model': model,
                'latency_ms': int(proc.communicate.__self__.__dict__.get('elapsed_ms', 0)) if hasattr(proc, 'communicate') else 0
            }

        except FileNotFoundError:
            logger.error('Codex CLI not found in PATH')
            return {
                'error': True,
                'error_code': 'codex_not_found',
                'message': 'Codex CLI not installed or not in PATH'
            }
        except Exception as e:
            logger.error(f'Codex execution error: {e}')
            return {
                'error': True,
                'error_code': 'codex_execution_error',
                'message': str(e)[:100]
            }

    def _read_exact(self, sock: socket.socket, n: int) -> Optional[bytes]:
        """Read exactly n bytes from socket with size limit."""
        data = b''
        while len(data) < n:
            chunk = sock.recv(n - len(data))
            if not chunk:
                return None
            if len(data) + len(chunk) > self.config.max_request_bytes:
                return None
            data += chunk
        return data

    def _handle_client(self, client_socket: socket.socket, addr):
        """Handle a client connection with explicit framing."""
        with self.semaphore:  # Limit concurrent requests
            try:
                client_socket.settimeout(self.config.timeout_seconds)

                # Read 4-byte length prefix (little-endian)
                length_data = self._read_exact(client_socket, 4)
                if length_data is None:
                    logger.warning('Failed to read request length')
                    return

                request_len = struct.unpack('<I', length_data)[0]
                if request_len > self.config.max_request_bytes:
                    logger.warning(f'Request too large: {request_len} > {self.config.max_request_bytes}')
                    response = json.dumps({
                        'error': True,
                        'error_code': 'request_too_large'
                    }).encode('utf-8')
                    client_socket.sendall(struct.pack('<I', len(response)))
                    client_socket.sendall(response)
                    return

                # Read request data
                request_data = self._read_exact(client_socket, request_len)
                if request_data is None:
                    logger.warning('Failed to read request data')
                    return

                # Parse request
                try:
                    request = json.loads(request_data.decode('utf-8'))
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    logger.warning(f'Invalid JSON request: {e}')
                    response = json.dumps({
                        'error': True,
                        'error_code': 'invalid_json'
                    }).encode('utf-8')
                    client_socket.sendall(struct.pack('<I', len(response)))
                    client_socket.sendall(response)
                    return

                # Execute Codex
                response_dict = self._execute_codex(request, self.config.timeout_seconds)

                # Encode and send response with length prefix
                response_json = json.dumps(response_dict, ensure_ascii=False)
                response_bytes = response_json.encode('utf-8')
                
                if len(response_bytes) > self.config.max_response_bytes:
                    logger.warning(f'Response too large: {len(response_bytes)}')
                    response_bytes = json.dumps({
                        'error': True,
                        'error_code': 'response_too_large'
                    }).encode('utf-8')

                client_socket.sendall(struct.pack('<I', len(response_bytes)))
                client_socket.sendall(response_bytes)

            except socket.timeout:
                logger.warning('Client connection timeout')
            except OSError as e:
                logger.warning(f'Socket error: {e}')
            except Exception as e:
                logger.error(f'Unexpected error handling client: {e}')
            finally:
                try:
                    client_socket.close()
                except:
                    pass

    def _accept_loop(self):
        """Main accept loop."""
        logger.info('Starting request handler loop')
        while self.running:
            try:
                client_socket, addr = self.server_socket.accept()
                thread = threading.Thread(target=self._handle_client, args=(client_socket, addr), daemon=True)
                thread.start()
            except socket.timeout:
                continue
            except OSError as e:
                if self.running:
                    logger.error(f'Accept error: {e}')

    def start(self):
        """Start the bridge service."""
        try:
            self.config.validate()
            self._create_socket()
            self.running = True
            logger.info(f'Codex Bridge started (timeout={self.config.timeout_seconds}s, concurrent={self.config.max_concurrent})')
            
            self.server_socket.settimeout(1.0)
            self._accept_loop()
        except KeyboardInterrupt:
            logger.info('Received SIGINT, shutting down')
        except Exception as e:
            logger.error(f'Fatal error: {e}')
            sys.exit(1)
        finally:
            self.stop()

    def stop(self):
        """Stop the bridge service."""
        self.running = False
        if self.server_socket:
            try:
                self.server_socket.close()
            except:
                pass
        logger.info('Codex Bridge stopped')


if __name__ == '__main__':
    config = CodexBridgeConfig.from_env()
    service = CodexBridgeService(config)
    service.start()
