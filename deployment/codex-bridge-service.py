#!/usr/bin/env python3
"""Codex Bridge Service - Private Unix domain socket bridge to Codex CLI.

Runs in a sandboxed environment with:
- Read-only filesystem
- No network access
- No shell execution
- No privilege escalation
- No Docker socket access
- Bounded concurrency and timeout
"""
import json
import logging
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


@dataclass
class CodexBridgeConfig:
    """Configuration for Codex Bridge."""
    socket_path: str = '/run/dpia-codex/bridge.sock'
    model: str = 'gpt-6.2-sol'
    timeout_seconds: int = 120
    max_concurrent: int = 1
    max_request_bytes: int = 262144
    max_response_bytes: int = 1048576
    
    @classmethod
    def from_env(cls):
        """Load configuration from environment variables."""
        import os
        return cls(
            socket_path=os.getenv('DPIA_CODEX_SOCKET', cls.socket_path),
            model=os.getenv('DPIA_CODEX_MODEL', cls.model),
            timeout_seconds=int(os.getenv('DPIA_CODEX_TIMEOUT_SECONDS', cls.timeout_seconds)),
            max_concurrent=int(os.getenv('DPIA_CODEX_MAX_CONCURRENT', cls.max_concurrent)),
            max_request_bytes=int(os.getenv('DPIA_CODEX_MAX_REQUEST_BYTES', cls.max_request_bytes)),
            max_response_bytes=int(os.getenv('DPIA_CODEX_MAX_RESPONSE_BYTES', cls.max_response_bytes)),
        )


class CodexBridgeService:
    """Service that bridges requests to Codex CLI via Unix domain socket."""

    def __init__(self, config: CodexBridgeConfig):
        self.config = config
        self.socket_path = Path(config.socket_path)
        self.semaphore = threading.Semaphore(config.max_concurrent)
        self.server_socket: Optional[socket.socket] = None
        self.running = False

    def _ensure_socket_dir(self):
        """Ensure socket directory exists with proper permissions."""
        self.socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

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

        self.server_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        try:
            self.server_socket.bind(str(self.socket_path))
            self.server_socket.listen(5)
            self.socket_path.chmod(0o660)
            logger.info(f'Socket bound to: {self.socket_path}')
        except OSError as e:
            logger.error(f'Failed to bind socket: {e}')
            raise

    def _execute_codex(self, request: dict) -> dict:
        """Execute Codex CLI with the given request.
        
        Args:
            request: JSON request with 'prompt', 'objective', 'model'
            
        Returns:
            JSON response from Codex
        """
        prompt = request.get('prompt', '')
        model = request.get('model', self.config.model)
        max_tokens = request.get('max_output_tokens', 2000)

        try:
            # Build Codex command - no shell, explicit args only
            cmd = [
                'codex', 'exec',
                '--skip-git-repo-check',
                '--sandbox', 'read-only',
                '--model', model,
                f'--max-tokens={max_tokens}',
                prompt
            ]

            logger.info(f'Executing Codex with model: {model}')

            # Execute subprocess without shell
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.config.timeout_seconds,
                check=False  # Don't raise on non-zero exit
            )

            if result.returncode != 0:
                return {
                    'error': True,
                    'error_code': 'codex_execution_error',
                    'stderr': result.stderr[:500],  # Truncate error output
                }

            # Parse the output
            try:
                output = json.loads(result.stdout)
                return {
                    'error': False,
                    'text': json.dumps(output, ensure_ascii=False),
                    'model': model,
                }
            except json.JSONDecodeError:
                return {
                    'error': False,
                    'text': result.stdout,  # Return raw output if not JSON
                    'model': model,
                }

        except subprocess.TimeoutExpired:
            return {
                'error': True,
                'error_code': 'codex_timeout',
            }
        except Exception as e:
            logger.error(f'Codex execution error: {e}')
            return {
                'error': True,
                'error_code': 'codex_execution_error',
            }

    def _handle_client(self, client_socket: socket.socket, addr):
        """Handle a client connection."""
        with self.semaphore:  # Limit concurrent requests
            try:
                client_socket.settimeout(self.config.timeout_seconds)

                # Read request
                data = b''
                while True:
                    chunk = client_socket.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                    if len(data) > self.config.max_request_bytes:
                        response = json.dumps({
                            'error': True,
                            'error_code': 'codex_request_limit'
                        }).encode('utf-8')
                        client_socket.sendall(response)
                        return

                # Parse request
                try:
                    request = json.loads(data.decode('utf-8'))
                except (json.JSONDecodeError, UnicodeDecodeError):
                    response = json.dumps({
                        'error': True,
                        'error_code': 'codex_invalid_json'
                    }).encode('utf-8')
                    client_socket.sendall(response)
                    return

                # Execute Codex
                response_dict = self._execute_codex(request)

                # Send response
                response = json.dumps(response_dict, ensure_ascii=False).encode('utf-8')
                if len(response) > self.config.max_response_bytes:
                    response = json.dumps({
                        'error': True,
                        'error_code': 'codex_response_limit'
                    }).encode('utf-8')

                client_socket.sendall(response)

            except socket.timeout:
                try:
                    response = json.dumps({
                        'error': True,
                        'error_code': 'codex_timeout'
                    }).encode('utf-8')
                    client_socket.sendall(response)
                except:
                    pass
            except Exception as e:
                logger.error(f'Client handling error: {e}')
                try:
                    response = json.dumps({
                        'error': True,
                        'error_code': 'codex_internal_error'
                    }).encode('utf-8')
                    client_socket.sendall(response)
                except:
                    pass
            finally:
                try:
                    client_socket.shutdown(socket.SHUT_RDWR)
                except:
                    pass
                try:
                    client_socket.close()
                except:
                    pass

    def start(self):
        """Start the Codex Bridge service."""
        try:
            self._create_socket()
            self.running = True
            logger.info('Codex Bridge service started')

            while self.running:
                try:
                    client_socket, addr = self.server_socket.accept()
                    # Handle each client in a thread
                    thread = threading.Thread(
                        target=self._handle_client,
                        args=(client_socket, addr),
                        daemon=True
                    )
                    thread.start()
                except KeyboardInterrupt:
                    logger.info('Received shutdown signal')
                    break
                except Exception as e:
                    logger.error(f'Accept error: {e}')
                    if not self.running:
                        break

        except Exception as e:
            logger.error(f'Fatal error: {e}')
            raise
        finally:
            self.stop()

    def stop(self):
        """Stop the Codex Bridge service."""
        self.running = False
        if self.server_socket:
            try:
                self.server_socket.close()
            except:
                pass
        logger.info('Codex Bridge service stopped')


def main():
    """Main entry point."""
    config = CodexBridgeConfig.from_env()
    service = CodexBridgeService(config)
    
    try:
        service.start()
    except KeyboardInterrupt:
        logger.info('Shutting down...')
    except Exception as e:
        logger.error(f'Startup failed: {e}')
        sys.exit(1)


if __name__ == '__main__':
    main()
