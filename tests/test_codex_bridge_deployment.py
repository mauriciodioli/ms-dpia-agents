import importlib.util
import json
import os
from pathlib import Path
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

import pytest

from agent_engine.codex_transport import CodexBridgeHTTP

path = Path(__file__).resolve().parents[1] / 'deployment/codex-bridge-service.py'
spec = importlib.util.spec_from_file_location('dpia_codex_bridge_service', path)
bridge_module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = bridge_module
spec.loader.exec_module(bridge_module)


def events(reply):
    return b'\n'.join(json.dumps(event).encode() for event in (
        {'type': 'thread.started', 'thread_id': 'local'},
        {'type': 'turn.started'},
        {'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'internal'}},
        {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': reply}},
        {'type': 'turn.completed', 'usage': {'input_tokens': 2, 'output_tokens': 1}},
    ))


@pytest.fixture
def bridge(tmp_path):
    cli = tmp_path / 'codex'
    cli.write_text('#!/usr/bin/python3\n')
    cli.chmod(0o700)
    config = bridge_module.CodexBridgeConfig(
        socket_path=str(tmp_path / 'run/bridge.sock'), cli=str(cli),
        workdir=str(tmp_path), model='gpt-6.2-astra',
    )
    return bridge_module.CodexBridgeService(config)


def test_disabled_and_unverified_never_execute(bridge, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('CLI was executed')

    monkeypatch.setattr(bridge, '_run', forbidden)
    assert bridge._execute_codex({'prompt': 'test'})['error_code'] == 'codex_disabled'
    bridge.config.enabled = True
    assert bridge._execute_codex({'prompt': 'test'})['error_code'] == 'isolation_unavailable'


def test_failed_sandbox_probe_blocks_execution(bridge, monkeypatch, tmp_path):
    monkeypatch.setenv('HOME', str(tmp_path))
    Path(bridge.config.cli).write_text('#!/usr/bin/python3\nraise SystemExit(1)\n')
    bridge.config.enabled = True
    bridge.isolation_verified = bridge._verify_isolation()
    assert bridge.isolation_verified is False
    assert bridge._execute_codex({'prompt': 'test'})['error_code'] == 'isolation_unavailable'


def test_model_and_prompt_use_separate_cli_channels(bridge, monkeypatch, caplog):
    bridge.config.enabled = bridge.isolation_verified = True
    bridge.supported_models = {bridge.config.model}
    prompt = '--model=do-not-interpret\nprivate fixture'
    captured = []

    def run(args, data, timeout, limit):
        captured.append((args, data, timeout, limit))
        return 0, events('{"summary":"private result"}')

    monkeypatch.setattr(bridge, '_run', run)
    assert bridge._execute_codex({'prompt': prompt, 'model': 'gpt-6.2-sol'})['error_code'] == 'invalid_model'
    assert bridge._execute_codex({'prompt': '\ud800'})['error_code'] == 'invalid_prompt'
    assert bridge._execute_codex({'prompt': prompt, 'timeout_seconds': True})['error_code'] == 'invalid_timeout'
    assert bridge._execute_codex([prompt])['error_code'] == 'invalid_request'
    assert bridge._execute_codex({'prompt': prompt, 'model': bridge.config.model, 'timeout_seconds': 12})['output'] == {
        'summary': 'private result',
    }
    bridge.supported_models.add('gpt-6.2-sol')
    assert bridge._execute_codex({'prompt': prompt, 'model': 'gpt-6.2-sol'})['model'] == 'gpt-6.2-sol'
    assert captured[1][0][captured[1][0].index('--model') + 1] == 'gpt-6.2-sol'
    args, data, timeout, limit = captured[0]
    assert args[args.index('--model') + 1:] == [bridge.config.model, '-']
    assert '--json' in args and '--ephemeral' in args and 'read-only' in args
    assert data == prompt.encode() and timeout == 12 and limit == bridge.config.max_response_bytes
    assert prompt not in caplog.text and 'private result' not in caplog.text


@pytest.mark.parametrize('output', [
    b'{}', b'\xff', b'{"type":"turn.failed"}', events('Text before {"summary":"answer"}'), events('[]'),
    events('{"a":NaN}'), events('{"a":1,"a":2}'), events('{"a":"\\ud800"}'),
    events('{}').rsplit(b'\n', 1)[0],
])
def test_invalid_cli_responses_fail_closed(bridge, monkeypatch, output):
    bridge.config.enabled = bridge.isolation_verified = True
    bridge.supported_models = {bridge.config.model}
    monkeypatch.setattr(bridge, '_run', lambda *args: (0, output))
    assert bridge._execute_codex({'prompt': 'test'})['error_code'] == 'codex_invalid_json'


def test_cli_error_does_not_log_raw_output(bridge, monkeypatch, caplog):
    bridge.config.enabled = bridge.isolation_verified = True
    bridge.supported_models = {bridge.config.model}
    monkeypatch.setattr(bridge, '_run', lambda *args: (1, b'private fixture output'))
    assert bridge._execute_codex({'prompt': 'private fixture input'})['error_code'] == 'codex_execution_error'
    assert 'private fixture' not in caplog.text


def test_timeout_kills_group_with_exited_leader_and_reaps_cli(bridge, tmp_path):
    pids = tmp_path / 'pids'
    Path(bridge.config.cli).write_text(
        '#!/usr/bin/python3\nimport os,time\nfrom pathlib import Path\n'
        'child = os.fork()\n'
        'if child == 0:\n    time.sleep(30)\n    os._exit(0)\n'
        f'Path({str(pids)!r}).write_text(f"{{os.getpid()}} {{child}}")\n'
        'os._exit(0)\n'
    )
    with pytest.raises(subprocess.TimeoutExpired):
        bridge._run(['exec'], b'', 0.5, 1024)
    leader, child = map(int, pids.read_text().split())
    assert not Path(f'/proc/{leader}').exists()
    assert not bridge.active_processes
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        try:
            state = Path(f'/proc/{child}/stat').read_text().rsplit(')', 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            break
        if state == 'Z':
            break
        time.sleep(.01)
    else:
        pytest.fail('descendant still running after timeout')


def test_stdout_limit_kills_and_reaps_cli(bridge):
    Path(bridge.config.cli).write_text('#!/usr/bin/python3\nimport os\nos.write(1, b"x" * 2048)\n')
    with pytest.raises(bridge_module.OutputLimitError):
        bridge._run(['exec'], b'', 2, 1024)
    assert not bridge.active_processes


def test_unix_roundtrip_and_concurrency(bridge, monkeypatch):
    bridge.config.enabled = True
    monkeypatch.setattr(bridge, '_verify_isolation', lambda: True)
    monkeypatch.setattr(bridge, '_supported_models', lambda: {bridge.config.model})
    reply = events('{"summary":"ok"}')
    Path(bridge.config.cli).write_text(
        '#!/usr/bin/python3\nimport sys\n'
        'assert sys.argv[sys.argv.index("--model") + 1] == "gpt-6.2-astra"\n'
        'assert sys.stdin.buffer.read() == b"test"\n'
        f'sys.stdout.buffer.write({reply!r})\n'
    )
    server = threading.Thread(target=bridge.start)
    server.start()
    try:
        client = CodexBridgeHTTP({'DPIA_CODEX_SOCKET': bridge.config.socket_path})
        deadline = time.monotonic() + 3
        while not bridge.running:
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert client.request('test', '', bridge.config.model, timeout=7)['output'] == {'summary': 'ok'}
        assert stat.S_IMODE(os.stat(bridge.config.socket_path).st_mode) == 0o660
        assert stat.S_IMODE(Path(bridge.config.socket_path).parent.stat().st_mode) == 0o750
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as held:
            held.connect(bridge.config.socket_path)
            deadline = time.monotonic() + 3
            while bridge.slots.acquire(blocking=False):
                bridge.slots.release()
                assert time.monotonic() < deadline
                time.sleep(.01)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as second:
                second.settimeout(2)
                second.connect(bridge.config.socket_path)
                with second.makefile('rb') as stream:
                    size, = struct.unpack('<I', stream.read(4))
                    assert json.loads(stream.read(size))['error_code'] == 'codex_busy'
            held.sendall(struct.pack('<I', bridge.config.max_request_bytes + 1))
            with held.makefile('rb') as stream:
                size, = struct.unpack('<I', stream.read(4))
                assert json.loads(stream.read(size))['error_code'] == 'request_too_large'
    finally:
        bridge.stop()
        server.join(timeout=3)
    assert not server.is_alive()


@pytest.mark.parametrize('event,expected', [
    ({'type': 'error', 'message': "You've hit your usage limit. Try again later."}, 'insufficient_quota'),
    ({'type': 'turn.failed', 'error': {'code': 'insufficient_quota'}}, 'insufficient_quota'),
    ({'type': 'item.completed', 'item': {'text': 'insufficient_quota'}}, 'codex_execution_error'),
    ({'type': 'error', 'message': 'temporary rate limit'}, 'codex_execution_error'),
])
def test_codex_failure_classification(event, expected):
    assert bridge_module.codex_failure_code(json.dumps(event).encode()) == expected
