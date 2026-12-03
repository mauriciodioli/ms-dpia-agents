"""Offline gallery transport and commercial pipeline regressions."""
import importlib.util
import json
from pathlib import Path
import socket
import struct
import sys
import threading
from unittest.mock import patch

from agent_engine.image_worker import TOOL, image_finding
from agent_engine.planner import Planner
from agent_engine.publication_worker import publication_finding


def test_private_bridge_reads_generated_artifact_by_opaque_reference(tmp_path):
    path = Path(__file__).resolve().parents[1] / 'deployment/codex-bridge-service.py'
    spec = importlib.util.spec_from_file_location('business_bridge_fixture', path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {spec.name: module}):
        spec.loader.exec_module(module)
    import zlib
    def chunk(kind, value):
        return struct.pack('>I', len(value)) + kind + value + struct.pack('>I', zlib.crc32(kind + value))
    data = (module.PNG_SIGNATURE + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b'\x00\x00\x00\x00')) + chunk(b'IEND', b''))
    bridge = module.CodexBridgeService(module.CodexBridgeConfig(enabled=True, image_enabled=True))
    bridge.isolation_verified = True
    artifact = bridge._store_image(tmp_path, data)
    with patch.object(bridge, '_cli_environment', return_value={'HOME': str(tmp_path)}):
        peer, server = socket.socketpair()
        with peer:
            peer.settimeout(3)
            assert bridge.slots.acquire()
            thread = threading.Thread(target=bridge._handle_client, args=(server,))
            thread.start()
            payload = json.dumps({'operation': 'read_image', 'reference': artifact['reference']}).encode()
            peer.sendall(struct.pack('<I', len(payload)) + payload)
            deadline = module.time.monotonic() + 3
            length, = struct.unpack('<I', bridge._read_exact(peer, 4, deadline))
            assert bridge._read_exact(peer, length, deadline) == data
            thread.join(3)
            assert not thread.is_alive()


def test_gallery_plan_is_three_steps_and_result_references_are_validated():
    plan = Planner.plan_business_images({'objective': 'Empanadas'}, 'Identidad común')
    assert [step['parameters']['position'] for step in plan['pipeline']] == [0, 1, 2]
    assert all(step['tool'] == TOOL and step['parameters']['direction'] == 'Identidad común' for step in plan['pipeline'])
    digest = 'a' * 64
    photo = {'url': f'https://storage.googleapis.com/bucket_202404/business/42/57a74b01-8e37-4153-b76d-9aa6c3d42be2-{digest}.png',
             'sha256': digest, 'illustrative': True}
    assert image_finding(json.dumps(photo)) == photo
    assert image_finding(json.dumps({**photo, 'url': 'https://example.test/untrusted.png'})) is None
    site = {'publication_id': 9, 'microsite_id': 9, 'url': 'https://dpia.site/publicacion/9'}
    assert publication_finding(json.dumps(site)) == site
    assert publication_finding(json.dumps({**site, 'microsite_id': 42})) is None
