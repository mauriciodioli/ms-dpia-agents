#!/usr/bin/env python3
"""Private, bounded Unix socket bridge for the noninteractive Codex CLI."""
import json
import logging
import os
import re
import selectors
import signal
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger('codex-bridge')
FRAME = struct.Struct('<I')
MODEL_ID = re.compile(r'[a-z0-9][a-z0-9._-]{0,79}', re.ASCII)
SANDBOX_SETTINGS = (
    '-c', 'sandbox_mode="read-only"',
    '-c', 'approval_policy="never"',
    '-c', 'web_search="disabled"',
)
EXEC_SETTINGS = (
    '--skip-git-repo-check', '--sandbox', 'read-only', '--ephemeral',
    '--ignore-user-config', '--ignore-rules', '--color', 'never',
    '--disable', 'shell_tool', '--disable', 'unified_exec',
    '--disable', 'apps', '--disable', 'hooks', '--disable', 'multi_agent', '--disable', 'multi_agent_v2',
)
# Run inside the CLI's sandbox. The host file is writable by this service and
# the host-only listener is bound before entering the sandbox.
ISOLATION_PROBE = """
import os, socket, sys
if os.readlink('/proc/self/ns/user') == sys.argv[1]:
    sys.exit(1)
try:
    fd = os.open(sys.argv[2], os.O_WRONLY)
except OSError:
    pass
else:
    os.close(fd)
    sys.exit(2)
try:
    with socket.create_connection(('127.0.0.1', int(sys.argv[3])), timeout=1):
        sys.exit(3)
except OSError:
    pass
"""


def strict_json(data):
    def reject_constant(_value):
        raise ValueError('non-JSON constant')

    def unique_object(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('duplicate JSON key')
        return result

    return json.loads(data.decode('utf-8'), parse_constant=reject_constant, object_pairs_hook=unique_object)


def error(code):
    return {'error': True, 'error_code': code}


@dataclass
class CodexBridgeConfig:
    socket_path: str = '/run/dpia-codex/bridge.sock'
    model: str = 'gpt-6.2-sol'
    timeout_seconds: int = 120
    max_concurrent: int = 1
    max_request_bytes: int = 262144
    max_response_bytes: int = 1048576
    enabled: bool = False
    cli: str = '/opt/dpia-codex/runtime/bin/codex'
    workdir: str = '/opt/dpia-codex/workspace'

    @classmethod
    def from_env(cls):
        return cls(
            socket_path=os.getenv('DPIA_CODEX_SOCKET', cls.socket_path),
            model=os.getenv('DPIA_CODEX_MODEL', cls.model),
            timeout_seconds=int(os.getenv('DPIA_CODEX_TIMEOUT_SECONDS', cls.timeout_seconds)),
            max_concurrent=int(os.getenv('DPIA_CODEX_MAX_CONCURRENT', cls.max_concurrent)),
            max_request_bytes=int(os.getenv('DPIA_CODEX_MAX_REQUEST_BYTES', cls.max_request_bytes)),
            max_response_bytes=int(os.getenv('DPIA_CODEX_MAX_RESPONSE_BYTES', cls.max_response_bytes)),
            enabled=os.getenv('DPIA_CODEX_ENABLED', 'false').strip().lower() == 'true',
        )

    def validate(self):
        if not Path(self.socket_path).is_absolute():
            raise ValueError('socket path must be absolute')
        if not 5 <= self.timeout_seconds <= 300:
            raise ValueError('invalid timeout')
        if not 1 <= self.max_concurrent <= 10:
            raise ValueError('invalid concurrency')
        if not 1024 <= self.max_request_bytes <= 1048576:
            raise ValueError('invalid request limit')
        if not 1024 <= self.max_response_bytes <= 4194304:
            raise ValueError('invalid response limit')
        if not MODEL_ID.fullmatch(self.model):
            raise ValueError('invalid model identifier')


class OutputLimitError(Exception):
    pass


def parse_codex_events(stdout):
    """Extract the final assistant message of a successful Codex exec turn."""
    message = None
    completed = False
    for line in stdout.splitlines():
        if not line.strip():
            continue
        event = strict_json(line)
        if not isinstance(event, dict) or not isinstance(event.get('type'), str):
            raise ValueError('invalid JSONL event')
        kind = event['type']
        if kind in ('turn.failed', 'error') or completed:
            raise ValueError('invalid turn completion')
        if kind == 'turn.completed':
            completed = True
        if kind == 'item.completed':
            item = event.get('item')
            if not isinstance(item, dict) or not isinstance(item.get('type'), str):
                raise ValueError('invalid item')
            if item['type'] == 'agent_message':
                message = item.get('text')
    if not completed or not isinstance(message, str):
        raise ValueError('no final assistant message')
    result = strict_json(message.encode('utf-8'))
    if not isinstance(result, dict):
        raise ValueError('expected a JSON object')
    json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8')
    return result


class CodexBridgeService:
    def __init__(self, config):
        self.config = config
        self.socket_path = Path(config.socket_path)
        self.slots = threading.BoundedSemaphore(config.max_concurrent)
        self.server_socket = None
        self.socket_identity = None
        self.running = False
        self.isolation_verified = False
        self.supported_models = set()
        self.active_processes = set()
        self.process_lock = threading.Lock()
        self.stopping = threading.Event()

    def _cli_environment(self):
        # Give the CLI only the dedicated account's environment. In particular
        # do not inherit API keys, proxy variables, or development credentials.
        return {name: os.environ[name] for name in ('HOME', 'CODEX_HOME', 'PATH', 'LANG') if name in os.environ}

    @staticmethod
    def _kill_group(proc):
        # With start_new_session=True, the initial PID is the PGID even after
        # the leader exits. Never depend on getpgid(leader_pid) during cleanup.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def _run(self, args, data, timeout, output_limit, *, env=None):
        deadline = time.monotonic() + timeout
        with self.process_lock:
            if self.stopping.is_set():
                raise OSError('bridge stopping')
            proc = subprocess.Popen(
                [self.config.cli, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=True, cwd=self.config.workdir,
                env=self._cli_environment() if env is None else env,
            )
            self.active_processes.add(proc)
        output = bytearray()
        pending = memoryview(data)
        try:
            with selectors.DefaultSelector() as selector:
                os.set_blocking(proc.stdout.fileno(), False)
                selector.register(proc.stdout, selectors.EVENT_READ)
                if pending:
                    os.set_blocking(proc.stdin.fileno(), False)
                    selector.register(proc.stdin, selectors.EVENT_WRITE)
                else:
                    proc.stdin.close()
                while selector.get_map():
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise subprocess.TimeoutExpired(args[0], timeout)
                    for key, ready in selector.select(left):
                        stream = key.fileobj
                        if ready == selectors.EVENT_WRITE:
                            try:
                                pending = pending[os.write(key.fd, pending[:65536]):]
                            except BlockingIOError:
                                continue
                            except BrokenPipeError:
                                pending = pending[len(pending):]
                            if not pending:
                                selector.unregister(stream)
                                stream.close()
                        else:
                            try:
                                chunk = os.read(key.fd, min(65536, output_limit - len(output) + 1))
                            except BlockingIOError:
                                continue
                            if not chunk:
                                selector.unregister(stream)
                            elif len(output) + len(chunk) > output_limit:
                                raise OutputLimitError
                            else:
                                output.extend(chunk)
            while True:
                # Keep the leader unreaped until the process group is killed.
                result = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
                if result is not None:
                    code = result.si_status if result.si_code == os.CLD_EXITED else -result.si_status
                    return code, bytes(output)
                left = deadline - time.monotonic()
                if left <= 0:
                    raise subprocess.TimeoutExpired(args[0], timeout)
                time.sleep(min(left, .01))
        finally:
            with self.process_lock:
                try:
                    self._kill_group(proc)
                    proc.wait()
                finally:
                    self.active_processes.discard(proc)
                    proc.stdin.close()
                    proc.stdout.close()

    def _verify_isolation(self):
        try:
            with tempfile.TemporaryDirectory(dir=os.environ['HOME']) as directory, socket.socket() as listener:
                marker = Path(directory) / 'writable-probe'
                marker.touch()
                listener.bind(('127.0.0.1', 0))
                listener.listen()
                code, _ = self._run([
                    'sandbox', *SANDBOX_SETTINGS, '--', '/usr/bin/python3', '-I', '-c', ISOLATION_PROBE,
                    os.readlink('/proc/self/ns/user'), str(marker), str(listener.getsockname()[1]),
                ], b'', 10, 65536, env={**self._cli_environment(), 'CODEX_HOME': directory})
        except (OSError, KeyError, subprocess.TimeoutExpired, OutputLimitError):
            logger.error('CLI isolation self-test could not run')
            return False
        if code:
            logger.error('CLI isolation self-test failed (exit=%d)', code)
        return code == 0

    def _supported_models(self):
        try:
            with tempfile.TemporaryDirectory(dir=os.environ['HOME']) as directory:
                code, data = self._run(['debug', 'models', '--bundled'], b'', 10, 4194304,
                                       env={**self._cli_environment(), 'CODEX_HOME': directory})
            if not code:
                return {item['slug'] for item in strict_json(data)['models']
                        if item.get('visibility') == 'list' and MODEL_ID.fullmatch(item['slug'])}
        except (OSError, KeyError, TypeError, AttributeError, ValueError, RecursionError,
                subprocess.TimeoutExpired, OutputLimitError):
            pass
        return set()

    def _execute_codex(self, request):
        if not self.config.enabled:
            return error('codex_disabled')
        if not self.isolation_verified:
            return error('isolation_unavailable')
        # The installed CLI profile verifies read-only access and shell-network
        # isolation. It cannot certify tool-free execution or deny file reads.
        # Fail before launching a subprocess whenever the worker requires it.
        if isinstance(request, dict) and request.get('text_only') is True:
            return error('isolation_unavailable')
        if not isinstance(request, dict) or request.keys() - {'prompt', 'model', 'timeout_seconds'}:
            return error('invalid_request')
        prompt = request.get('prompt')
        if not isinstance(prompt, str) or not prompt.strip() or '\0' in prompt:
            return error('invalid_prompt')
        try:
            data = prompt.encode('utf-8')
        except UnicodeError:
            return error('invalid_prompt')
        if len(data) > self.config.max_request_bytes:
            return error('request_too_large')
        model = request.get('model', self.config.model)
        if not isinstance(model, str) or model not in self.supported_models:
            return error('invalid_model')
        timeout = request.get('timeout_seconds', self.config.timeout_seconds)
        if type(timeout) is not int or not 1 <= timeout <= 300:
            return error('invalid_timeout')

        started = time.monotonic()
        try:
            code, output = self._run(
                ['exec', *SANDBOX_SETTINGS, *EXEC_SETTINGS, '--json', '--model', model, '-'],
                data, min(timeout, self.config.timeout_seconds), self.config.max_response_bytes,
            )
            if code:
                logger.warning('Codex CLI exited with status %d', code)
                return error('codex_execution_error')
            payload = parse_codex_events(output)
            return {'error': False, 'output': payload, 'model': model,
                    'latency_ms': int((time.monotonic() - started) * 1000)}
        except subprocess.TimeoutExpired:
            logger.warning('Codex CLI execution timed out')
            return error('codex_timeout')
        except OutputLimitError:
            return error('response_too_large')
        except (ValueError, UnicodeError, RecursionError):
            return error('codex_invalid_json')
        except OSError:
            logger.warning('Could not execute Codex CLI')
            return error('codex_execution_error')

    def _create_socket(self):
        directory = self.socket_path.parent
        directory.mkdir(parents=True, exist_ok=True, mode=0o750)
        st = directory.lstat()
        if (not stat.S_ISDIR(st.st_mode) or (st.st_uid, st.st_gid) != (os.geteuid(), os.getegid())
                or st.st_mode & 0o027):
            raise OSError('unsafe socket directory')
        try:
            existing = self.socket_path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != os.geteuid():
                raise OSError('unsafe socket path')
            self.socket_path.unlink()
        self.server_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server_socket.bind(str(self.socket_path))
        bound = self.socket_path.lstat()
        self.socket_identity = (bound.st_dev, bound.st_ino)
        self.socket_path.chmod(0o660)
        self.server_socket.listen(self.config.max_concurrent)
        self.server_socket.settimeout(1)

    @staticmethod
    def _read_exact(sock, count, deadline):
        data = bytearray()
        while len(data) < count:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            sock.settimeout(left)
            chunk = sock.recv(min(65536, count - len(data)))
            if not chunk:
                raise EOFError
            data.extend(chunk)
        return bytes(data)

    def _send(self, client, response):
        payload = json.dumps(response, ensure_ascii=True, allow_nan=False).encode()
        if len(payload) > self.config.max_response_bytes:
            payload = json.dumps(error('response_too_large')).encode()
        client.settimeout(1)
        client.sendall(FRAME.pack(len(payload)) + payload)

    def _handle_client(self, client):
        try:
            with client:
                deadline = time.monotonic() + 5
                size, = FRAME.unpack(self._read_exact(client, FRAME.size, deadline))
                if not 0 < size <= self.config.max_request_bytes:
                    self._send(client, error('request_too_large' if size else 'invalid_json'))
                    return
                try:
                    request = strict_json(self._read_exact(client, size, deadline))
                except (ValueError, UnicodeError, RecursionError):
                    self._send(client, error('invalid_json'))
                    return
                self._send(client, self._execute_codex(request))
        except (EOFError, OSError):
            pass
        finally:
            self.slots.release()

    def start(self):
        self.config.validate()
        self.isolation_verified = self._verify_isolation()
        bundled_models = self._supported_models()
        # The installed CLI may support an account model absent from its bundled catalog.
        self.supported_models = bundled_models | {self.config.model}
        self._create_socket()
        self.running = not self.stopping.is_set()
        logger.info('Codex Bridge started (enabled=%s, isolation_verified=%s, model_in_bundled_catalog=%s)',
                    self.config.enabled, self.isolation_verified, self.config.model in bundled_models)
        while self.running:
            try:
                client, _ = self.server_socket.accept()
            except TimeoutError:
                continue
            except OSError:
                if self.running:
                    raise
                break
            if not self.slots.acquire(blocking=False):
                # A bounded reply without creating unbounded waiting threads.
                try:
                    with client:
                        client.setblocking(False)
                        payload = b'{"error":true,"error_code":"codex_busy"}'
                        client.sendall(FRAME.pack(len(payload)) + payload)
                except OSError:
                    pass
                continue
            threading.Thread(target=self._handle_client, args=(client,), daemon=True).start()

    def stop(self):
        self.running = False
        self.stopping.set()
        if self.server_socket:
            self.server_socket.close()
        if self.socket_identity is not None:
            try:
                bound = self.socket_path.lstat()
                if (bound.st_dev, bound.st_ino) == self.socket_identity:
                    self.socket_path.unlink()
            except FileNotFoundError:
                pass
        with self.process_lock:
            for proc in self.active_processes:
                self._kill_group(proc)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s: %(message)s')
    try:
        bridge = CodexBridgeService(CodexBridgeConfig.from_env())
        def request_stop(*_):
            bridge.stopping.set()
            bridge.running = False

        signal.signal(signal.SIGTERM, request_stop)
        try:
            bridge.start()
        finally:
            bridge.stop()
    except (ValueError, OSError):
        logger.error('Bridge startup or socket operation failed')
        raise SystemExit(1) from None
