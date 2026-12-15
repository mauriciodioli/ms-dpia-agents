#!/usr/bin/env python3
"""Private Unix socket bridge for Codex CLI text and App Server image operations."""
import base64
import hashlib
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
import uuid
import zlib
from contextlib import contextmanager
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


def codex_failure_code(output):
    """Classify only CLI error events, never assistant messages or prompt text."""
    for line in output.splitlines():
        try:
            event = strict_json(line)
        except (ValueError, UnicodeError, RecursionError):
            continue
        if not isinstance(event, dict) or event.get('type') not in ('error', 'turn.failed'):
            continue
        detail = event.get('error', event)
        if not isinstance(detail, dict):
            continue
        code = detail.get('code')
        message = detail.get('message')
        message = message.lower() if isinstance(message, str) else ''
        if code in ('insufficient_quota', 'usage_limit_reached', 'billing_hard_limit_reached') or any(
                phrase in message for phrase in ('you have hit your usage limit', "you've hit your usage limit",
                    'you exceeded your current quota', 'insufficient_quota', 'usage_limit_reached')):
            return 'insufficient_quota'
    return 'codex_execution_error'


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
    image_enabled: bool = False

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
            image_enabled=os.getenv('DPIA_CODEX_IMAGE_ENABLED', 'false').strip().lower() == 'true',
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


IMAGE_BYTES = 8 * 1024 * 1024
IMAGE_OUTPUT_BYTES = 16 * 1024 * 1024
ARTIFACT_TTL = 3600
ARTIFACT_LIMIT = 128
ARTIFACT_NAME = re.compile(r'[0-9a-f]{32}\.png')
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'


class ImageProtocolError(ValueError):
    pass


def png_dimensions(data):
    if not data.startswith(PNG_SIGNATURE) or len(data) > IMAGE_BYTES:
        raise ImageProtocolError('invalid PNG')
    offset = len(PNG_SIGNATURE)
    dimensions = None
    compressed = bytearray()
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from('>I4s', data, offset)
        end = offset + 8 + size
        if end + 4 > len(data):
            break
        chunk = memoryview(data)[offset + 8:end]
        if zlib.crc32(chunk, zlib.crc32(kind)) != struct.unpack_from('>I', data, end)[0]:
            raise ImageProtocolError('invalid PNG checksum')
        if kind == b'IHDR' and dimensions is None and offset == 8 and size == 13:
            width, height, depth, color, compression, filtering, interlace = struct.unpack('>IIBBBBB', chunk)
            depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
            if (not 1 <= width <= 4096 or not 1 <= height <= 4096
                    or width * height > 8_388_608 or depth not in depths.get(color, ())
                    or compression or filtering or interlace not in (0, 1)):
                raise ImageProtocolError('invalid PNG header')
            dimensions = (width, height)
        elif dimensions is None or kind == b'IHDR':
            raise ImageProtocolError('invalid PNG header order')
        elif kind == b'IDAT':
            compressed.extend(chunk)
        elif kind == b'IEND' and size == 0 and end + 4 == len(data) and compressed:
            channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
            passes = ((0, 0, 1, 1),) if not interlace else (
                (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
                (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))
            length = 0
            for x, y, dx, dy in passes:
                columns = (width - x + dx - 1) // dx
                rows = (height - y + dy - 1) // dy
                if columns > 0 and rows > 0:
                    length += rows * (1 + (columns * channels * depth + 7) // 8)
            decoder = zlib.decompressobj()
            if len(decoder.decompress(compressed, length + 1)) == length and decoder.eof and not decoder.unused_data:
                return dimensions
            raise ImageProtocolError('invalid PNG raster')
        offset = end + 4
    raise ImageProtocolError('incomplete PNG')


def read_image_path(value, roots):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ImageProtocolError('invalid artifact path')
    path = Path(value)
    for root in roots:
        if not path.is_relative_to(root):
            continue
        parts = path.relative_to(root).parts
        if len(parts) != 1 or parts[0] == '..':
            continue
        # Walk from / so even an intermediate symbolic link is rejected.
        directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in root.parts[1:]:
                following = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = following
            fd = os.open(parts[0], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, 'rb') as image:
                metadata = os.fstat(image.fileno())
                if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                        or metadata.st_nlink != 1 or metadata.st_mode & 0o022
                        or not 0 < metadata.st_size <= IMAGE_BYTES):
                    raise ImageProtocolError('unsafe artifact file')
                data = image.read(IMAGE_BYTES + 1)
                if len(data) != metadata.st_size:
                    raise ImageProtocolError('artifact size changed')
                return data
        finally:
            os.close(directory)
    raise ImageProtocolError('artifact outside output directory')


class ImageAppServer:
    """One bounded JSON-RPC session over the child process pipes."""

    def __init__(self, process, timeout):
        self.process = process
        self.deadline = time.monotonic() + timeout
        self.timeout = timeout
        self.read_bytes = 0
        self.buffer = bytearray()
        os.set_blocking(process.stdin.fileno(), False)
        os.set_blocking(process.stdout.fileno(), False)

    def transfer(self, stream, event, action):
        with selectors.DefaultSelector() as selector:
            selector.register(stream, event)
            while True:
                left = self.deadline - time.monotonic()
                if left <= 0 or not selector.select(left):
                    raise subprocess.TimeoutExpired('app-server', self.timeout)
                try:
                    return action()
                except BlockingIOError:
                    continue

    def send(self, method, params=None, *, identifier=None):
        message = {'jsonrpc': '2.0', 'method': method}
        if params is not None:
            message['params'] = params
        if identifier is not None:
            message['id'] = identifier
        pending = memoryview(json.dumps(message, ensure_ascii=True).encode() + b'\n')
        stream = self.process.stdin
        while pending:
            count = self.transfer(stream, selectors.EVENT_WRITE, lambda: os.write(stream.fileno(), pending[:65536]))
            pending = pending[count:]

    def receive(self):
        stream = self.process.stdout
        while True:
            newline = self.buffer.find(b'\n')
            if newline >= 0:
                value = strict_json(bytes(self.buffer[:newline]))
                del self.buffer[:newline + 1]
                if not isinstance(value, dict) or ('method' in value and 'id' in value):
                    raise ImageProtocolError('unexpected App Server request')
                return value
            chunk = self.transfer(stream, selectors.EVENT_READ, lambda: os.read(stream.fileno(), 65536))
            self.read_bytes += len(chunk)
            if self.read_bytes > IMAGE_OUTPUT_BYTES:
                raise OutputLimitError
            if not chunk:
                raise ImageProtocolError('App Server closed stdout')
            self.buffer.extend(chunk)

    def reply(self, identifier, notifications):
        while True:
            message = self.receive()
            if 'id' in message:
                if (type(message['id']) is not int or message['id'] != identifier
                        or not isinstance(message.get('result'), dict)):
                    raise ImageProtocolError('unexpected App Server reply')
                return message['result']
            if message.get('method') == 'error':
                raise ImageProtocolError('App Server error')
            if message.get('method') in ('item/started', 'item/completed', 'turn/completed'):
                if len(notifications) >= 128:
                    raise OutputLimitError
                notifications.append(message)


class CodexBridgeService:
    def __init__(self, config):
        self.config = config
        self.socket_path = Path(config.socket_path)
        self.slots = threading.BoundedSemaphore(config.max_concurrent)
        self.server_socket = None
        self.socket_identity = None
        self.running = False
        self.isolation_verified = False
        self.artifact_lock = threading.Lock()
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

    @contextmanager
    def _image_app_server(self, timeout, workdir):
        with self.process_lock:
            if self.stopping.is_set():
                raise OSError('bridge stopping')
            process = subprocess.Popen(
                [self.config.cli, 'app-server', '--listen', 'stdio://', *SANDBOX_SETTINGS],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True, cwd=workdir, env=self._cli_environment())
            self.active_processes.add(process)
        try:
            yield ImageAppServer(process, timeout)
        finally:
            with self.process_lock:
                try:
                    self._kill_group(process)
                    process.wait()
                finally:
                    self.active_processes.discard(process)
                    process.stdin.close()
                    process.stdout.close()

    def _read_image_turn(self, server, prompt, model, workdir):
        events = []
        server.send('initialize', {'clientInfo': {'name': 'dpia-codex-bridge', 'version': '1'}}, identifier=1)
        server.reply(1, events)
        server.send('initialized')
        server.send('thread/start', {
            'model': model, 'cwd': str(workdir), 'ephemeral': True,
            'sandbox': 'read-only', 'approvalPolicy': 'never',
            'developerInstructions': 'Generate one PNG with image_gen.imagegen from the supplied image description.',
        }, identifier=2)
        thread = server.reply(2, events)['thread']['id']
        if not isinstance(thread, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', thread) or events:
            raise ImageProtocolError('invalid thread')
        server.send('turn/start', {
            'threadId': thread, 'input': [{'type': 'text', 'text': prompt, 'text_elements': []}],
        }, identifier=3)
        turn = server.reply(3, events)['turn']['id']
        if not isinstance(turn, str) or not turn:
            raise ImageProtocolError('invalid turn')
        image = None
        image_started = None
        while True:
            event = events.pop(0) if events else server.receive()
            method = event.get('method')
            if method == 'error' or 'id' in event:
                raise ImageProtocolError('unexpected turn event')
            if method not in ('item/started', 'item/completed', 'turn/completed'):
                continue
            params = event.get('params')
            if not isinstance(params, dict):
                raise ImageProtocolError('invalid notification parameters')
            event_turn = params['turn']['id'] if method == 'turn/completed' else params.get('turnId')
            if params.get('threadId') != thread or event_turn != turn:
                raise ImageProtocolError('unmatched turn event')
            if method == 'turn/completed':
                if params['turn']['status'] != 'completed' or image is None or events:
                    raise ImageProtocolError('image turn did not complete')
                return thread, image
            item = params['item']
            if item['type'] != 'imageGeneration':
                continue
            item_id = item.get('id')
            if not isinstance(item_id, str) or not item_id:
                raise ImageProtocolError('missing image identifier')
            if method == 'item/started':
                if image_started is not None or image is not None:
                    raise ImageProtocolError('multiple image items')
                image_started = item_id
                continue
            if (image is not None or (image_started is not None and image_started != item_id)
                    or item.get('status') != 'completed' or item.get('failure') is not None):
                raise ImageProtocolError('image generation did not complete')
            image = item

    def _store_image(self, home, data):
        width, height = png_dimensions(data)
        directory = home / 'bridge-image-artifacts'
        reference = uuid.uuid4().hex
        with self.artifact_lock:
            directory.mkdir(mode=0o700, exist_ok=True)
            dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                metadata = os.fstat(dir_fd)
                if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
                    raise ImageProtocolError('unsafe artifact directory')
                with os.scandir(dir_fd) as entries:
                    count = 0
                    for entry in entries:
                        if ARTIFACT_NAME.fullmatch(entry.name):
                            if entry.stat(follow_symlinks=False).st_mtime < time.time() - ARTIFACT_TTL:
                                os.unlink(entry.name, dir_fd=dir_fd)
                            else:
                                count += 1
                if count >= ARTIFACT_LIMIT:
                    raise OutputLimitError
                name = reference + '.png'
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             mode=0o600, dir_fd=dir_fd)
                try:
                    with os.fdopen(fd, 'wb') as artifact:
                        artifact.write(data)
                except OSError:
                    os.unlink(name, dir_fd=dir_fd)
                    raise
            finally:
                os.close(dir_fd)
        return {'reference': reference, 'media_type': 'image/png', 'width': width, 'height': height,
                'size_bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}

    def _execute_image(self, prompt, model, timeout):
        if not self.config.image_enabled:
            return error('codex_image_disabled')
        try:
            environment = self._cli_environment()
            home = Path(environment['HOME']).resolve(strict=True)
            codex_home = Path(environment.get('CODEX_HOME', home / '.codex'))
            if not codex_home.is_absolute():
                raise ImageProtocolError('invalid Codex home')
            with tempfile.TemporaryDirectory(prefix='bridge-image-', dir=home) as workspace:
                workdir = Path(workspace)
                with self._image_app_server(timeout, workdir) as server:
                    thread, item = self._read_image_turn(server, prompt, model, workdir)
                data = None
                if item.get('savedPath') is not None:
                    try:
                        data = read_image_path(item['savedPath'],
                            (codex_home / 'generated_images' / thread, workdir / 'generated_images'))
                    except FileNotFoundError:
                        pass  # The same completed item can supply inline bytes.
                if data is None:
                    inline = item.get('result')
                    if not isinstance(inline, str) or not inline:
                        return error('image_artifact_unavailable')
                    if len(inline) > 4 * ((IMAGE_BYTES + 2) // 3):
                        raise OutputLimitError
                    data = base64.b64decode(inline, validate=True)
                artifact = self._store_image(home, data)
            return {'error': False, 'model': model, 'output': {'image': artifact}}
        except subprocess.TimeoutExpired:
            return error('codex_timeout')
        except OutputLimitError:
            return error('response_too_large')
        except (ValueError, KeyError, TypeError, RecursionError, zlib.error, OSError):
            return error('codex_invalid_image')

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
        if not isinstance(request, dict):
            return error('invalid_request')
        generate_image = request.get('operation') == 'generate_image'
        allowed = {'prompt', 'model', 'timeout_seconds'}
        if generate_image:
            allowed.add('operation')
        if request.keys() - allowed:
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

        if generate_image:
            return self._execute_image(prompt, model, min(timeout, self.config.timeout_seconds))

        started = time.monotonic()
        try:
            code, output = self._run(
                ['exec', *SANDBOX_SETTINGS, *EXEC_SETTINGS, '--json', '--model', model, '-'],
                data, min(timeout, self.config.timeout_seconds), self.config.max_response_bytes,
            )
            if code:
                reason = codex_failure_code(output)
                logger.warning('Codex CLI exited with status %d reason=%s', code, reason)
                return error(reason)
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
                if isinstance(request, dict) and request.get('operation') == 'read_image':
                    reference = request.get('reference')
                    if (set(request) != {'operation', 'reference'} or not self.config.enabled
                            or not self.config.image_enabled or not self.isolation_verified
                            or not isinstance(reference, str) or not re.fullmatch(r'[0-9a-f]{32}', reference)):
                        self._send(client, error('image_artifact_unavailable'))
                        return
                    try:
                        home = Path(self._cli_environment()['HOME']).resolve(strict=True)
                        directory = home / 'bridge-image-artifacts'
                        data = read_image_path(str(directory / (reference + '.png')), (directory,))
                    except (OSError, KeyError, ValueError):
                        self._send(client, error('image_artifact_unavailable'))
                        return
                    client.settimeout(8)
                    client.sendall(FRAME.pack(len(data)) + data)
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


def image_self_test():
    """Offline regression tests. Run with --self-test to avoid starting the bridge."""
    import unittest
    from unittest.mock import Mock, patch

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    png = (PNG_SIGNATURE + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(b'\x00\xff\x00\x00')) + chunk(b'IEND', b''))
    inline = base64.b64encode(png).decode()
    request = {'operation': 'generate_image', 'prompt': 'One red pixel'}

    def event(method, **params):
        return {'method': method, 'params': params}

    def image_event(method, **item):
        return event(method, threadId='thread-01', turnId='turn-01',
                     item={'id': 'image-01', 'type': 'imageGeneration', **item})

    def turn_events(item, *, turn_status='completed'):
        return [
            {'id': 1, 'result': {}},
            {'id': 2, 'result': {'thread': {'id': 'thread-01'}}},
            image_event('item/started', status='inProgress'),
            {'id': 3, 'result': {'turn': {'id': 'turn-01'}}},
            image_event('item/completed', status='completed', **item),
            event('turn/completed', threadId='thread-01',
                  turn={'id': 'turn-01', 'status': turn_status}),
        ]

    class BridgeTests(unittest.TestCase):
        def setUp(self):
            self.bridge = CodexBridgeService(CodexBridgeConfig(enabled=True))
            self.bridge.isolation_verified = True
            self.bridge.supported_models.add(self.bridge.config.model)
            home = tempfile.TemporaryDirectory()
            self.addCleanup(home.cleanup)
            self.home = Path(home.name)
            self.codex_home = self.home / '.codex'
            self.generated = self.codex_home / 'generated_images' / 'thread-01'
            self.generated.mkdir(parents=True)
            env = patch.object(self.bridge, '_cli_environment', return_value={
                'HOME': home.name, 'CODEX_HOME': str(self.codex_home)})
            env.start()
            self.addCleanup(env.stop)

        def run_events(self, messages):
            self.bridge.config.image_enabled = True
            server = ImageAppServer.__new__(ImageAppServer)
            server.receive = Mock(side_effect=messages)
            server.send = Mock()

            @contextmanager
            def session(*_):
                yield server

            with patch.object(self.bridge, '_image_app_server', session):
                response = self.bridge._execute_codex(request)
            self.assertEqual([call.args[0] for call in server.send.call_args_list],
                             ['initialize', 'initialized', 'thread/start', 'turn/start'])
            return response

        def assert_artifact(self, response):
            self.assertFalse(response['error'], response)
            image = response['output']['image']
            self.assertEqual(set(image), {'reference', 'media_type', 'width', 'height', 'size_bytes', 'sha256'})
            self.assertEqual((image['media_type'], image['width'], image['height'], image['size_bytes']),
                             ('image/png', 1, 1, len(png)))
            self.assertEqual(image['sha256'], hashlib.sha256(png).hexdigest())
            self.assertRegex(image['reference'], r'^[0-9a-f]{32}$')
            path = self.home / 'bridge-image-artifacts' / (image['reference'] + '.png')
            self.assertEqual(path.read_bytes(), png)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

        def test_inline_artifact(self):
            self.assert_artifact(self.run_events(turn_events({'result': inline})))

        def test_saved_path_with_file_id(self):
            path = self.generated / 'generated.png'
            path.write_bytes(png)
            self.assert_artifact(self.run_events(turn_events({'savedPath': str(path), 'fileId': 'file-01'})))

        def test_stdio_json_rpc(self):
            script = """
import json
import sys

def expect(method, request_id=None):
    message = json.loads(sys.stdin.readline())
    assert message["method"] == method and message.get("id") == request_id

def send(message):
    print(json.dumps(message), flush=True)

expect("initialize", 1)
send({"id": 1, "result": {}})
expect("initialized")
expect("thread/start", 2)
send({"id": 2, "result": {"thread": {"id": "thread-01"}}})
expect("turn/start", 3)
for message in json.loads(sys.argv[1]):
    send(message)
"""
            popen = subprocess.Popen

            def fake_app_server(args, **kwargs):
                self.assertEqual(args[1:], ['app-server', '--listen', 'stdio://', *SANDBOX_SETTINGS])
                events = turn_events({'result': inline})[2:]
                events.insert(-2, event('item/started', threadId='thread-01', turnId='turn-01',
                                        item={'type': 'mcpToolCall'}))
                messages = json.dumps(events)
                return popen([sys.executable, '-I', '-B', '-c', script, messages], **kwargs)

            with patch.object(subprocess, 'Popen', side_effect=fake_app_server) as child:
                self.assertEqual(self.bridge._execute_codex(request), error('codex_image_disabled'))
                with patch.dict(os.environ, {'DPIA_CODEX_IMAGE_ENABLED': 'true'}):
                    self.bridge.config.image_enabled = CodexBridgeConfig.from_env().image_enabled
                self.bridge.isolation_verified = False
                self.assertEqual(self.bridge._execute_codex(request), error('isolation_unavailable'))
                child.assert_not_called()
                self.bridge.isolation_verified = True
                self.assert_artifact(self.bridge._execute_codex(request))
                child.assert_called_once()
            self.assertFalse(self.bridge.active_processes)

        def test_file_id_without_recoverable_bytes(self):
            self.assertEqual(self.run_events(turn_events({'fileId': 'file-01'})),
                             error('image_artifact_unavailable'))

        def test_unmatched_and_failed_turns(self):
            wrong = turn_events({'result': inline})
            wrong[-2]['params']['turnId'] = 'another-turn'
            for messages in (wrong, turn_events({'result': inline}, turn_status='failed')):
                with self.subTest(messages=messages):
                    self.assertEqual(self.run_events(messages), error('codex_invalid_image'))
            self.assertFalse((self.home / 'bridge-image-artifacts').exists())

        def test_other_tool_events_preserve_image_result(self):
            messages = turn_events({'result': inline})
            messages.insert(-2, event('item/started', threadId='thread-01', turnId='turn-01',
                                       item={'type': 'mcpToolCall'}))
            self.assert_artifact(self.run_events(messages))

        def test_unsafe_saved_path(self):
            outside = self.home / 'outside.png'
            outside.write_bytes(png)
            symlink = self.generated / 'link.png'
            symlink.symlink_to(outside)
            for path in (outside, symlink):
                self.assertEqual(self.run_events(turn_events({'savedPath': str(path), 'result': inline})),
                                 error('codex_invalid_image'))

        def test_invalid_png(self):
            oversized = PNG_SIGNATURE + chunk(b'IHDR', struct.pack('>IIBBBBB', 4097, 1, 8, 2, 0, 0, 0))
            corrupt = png[:-1] + bytes([png[-1] ^ 1])
            for data in (oversized, corrupt, png[:-12]):
                with self.assertRaises(ImageProtocolError):
                    png_dimensions(data)

        def test_production_image_gate_and_text_regression(self):
            stdout = b'\n'.join(json.dumps(message).encode() for message in (
                {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': '{"ok":true}'}},
                {'type': 'turn.completed'},
            ))
            with patch.object(self.bridge, '_run', return_value=(0, stdout)) as runner:
                with patch.object(self.bridge, '_image_app_server') as app_server:
                    self.assertEqual(self.bridge._execute_codex(request), error('codex_image_disabled'))
                    self.assertEqual(app_server.call_count, 0)
                    self.assertEqual(runner.call_count, 0)
                self.assertEqual(self.bridge._execute_codex({'prompt': 'text'})['output'], {'ok': True})
                self.assertEqual(runner.call_args.args[0][0], 'exec')
                self.assertEqual(self.bridge._execute_codex({'prompt': 'text', 'text_only': True}),
                                 error('isolation_unavailable'))
                self.assertEqual(runner.call_count, 1)

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(BridgeTests)
    raise SystemExit(0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1)


if __name__ == '__main__':
    import sys

    if sys.argv[1:] == ['--self-test']:
        image_self_test()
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
