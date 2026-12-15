"""Synthetic MCP responses. No network, external process or database required."""
import json
from unittest import TestCase
from unittest.mock import MagicMock, patch

from agent_engine.business_relationships import _rows, evidence_contract
from agent_engine.contracts import RESULT, validate
from agent_engine.errors import EngineError
from agent_engine.mcp_content import evidence_summary, normalize_json
from agent_engine.mcp_runtime import EMPTY_MCP_SUMMARY, MCPHandler, presentation_content
from agent_engine.mcp_transport import SafeHTTP
from agent_engine.task_box import TaskBox


def blocks(*values):
    return {'isError': False, 'content': [
        {'type': 'text', 'text': json.dumps(value, indent=2)} for value in values]}


def product(key):
    return dict(producto_id=key, nombre=f'Fixture {key}', moneda='USD',
                precio_venta='2.00', precio_promocional=None, costo_recursos='0.123456789012345678',
                costo_componentes='0.00', costo_total='0.123456789012345678',
                recursos=[{'recurso_id': key}], componentes=[], proveedores=[], estado_calculo='calculado')


class ContentTests(TestCase):
    def run_handler(self, result, label='costs_before'):
        context, engine, factory = MagicMock(), MagicMock(), MagicMock()
        job = {'configuration_snapshot': {'mcp_tools': {'fixture': {'enabled': True}},
                                          'business_relationships': {'active': True}},
               'deadline_at': None, 'agent_id': 'a'}
        context.lease.tool_id = 'fixture'
        context.box._owned.return_value = job, {'input_snapshot': {'business_step': label}}
        server = {'timeout_seconds': 5, 'revision': 1}
        tool = {'tool_name': 'unrelated_fixture', 'id': 't'}

        def call(name, parameters, before_call):
            before_call()
            return result

        factory.return_value.initialize.return_value.call.side_effect = call
        with patch('agent_engine.mcp_runtime.require_tool', return_value=(server, tool, None)):
            handler = MCPHandler(engine, {}, client_factory=factory)
            handler.service = MagicMock()
            handler.service.credential.return_value = 'fixture-secret'
            return handler(context, {})

    def test_four_text_blocks_through_handler(self):
        rows = [product(i) for i in (9, 3, 5, 1)]
        response = blocks(*rows)
        output = self.run_handler(response)
        validate(RESULT, output)
        self.assertEqual(json.loads(output['summary']), rows)
        self.assertEqual(list(_rows(json.loads(output['summary']), 'producto_id')), [9, 3, 5, 1])
        self.assertEqual(response, blocks(*rows))

    def test_collection_contracts(self):
        for label in ('businesses', 'resources_before', 'resources_after', 'costs_before',
                      'costs_after', 'supplier_before:7', 'supplier_after:8'):
            for rows in ([], [product(2)], [product(7), product(4)]):
                for response in (blocks(*rows), blocks(rows), blocks({'result': rows}),
                                 dict(blocks(*rows), structuredContent={'result': rows})):
                    with self.subTest(label=label, count=len(rows)):
                        self.assertEqual(normalize_json(response, **evidence_contract(label)), rows)

    def test_preserve_object_and_select_authoritative_representation(self):
        obj = {'result': [{'id': 8}]}
        result = dict(blocks({'id': 1}), structuredContent=obj)
        for label in ('composition:1', 'initialize'):
            self.assertEqual(normalize_json(result, **evidence_contract(label)), obj)
        self.assertEqual(normalize_json(result, collection=True), [obj])
        self.assertEqual(normalize_json(result, collection=True, envelope='result'), obj['result'])
        self.assertEqual(normalize_json(blocks(obj['result'])), obj['result'])
        self.assertEqual(normalize_json(blocks({'result': [], 'id': 2}), collection=True,
                                        envelope='result'), [{'result': [], 'id': 2}])
        with self.assertRaises(ValueError):
            normalize_json(dict(blocks(obj), structuredContent=None), collection=True)

    def test_consumer_validates_ids(self):
        for rows in ([{}, {}], [{'id': 1}, {'id': 1}], [{'id': True}]):
            decoded = normalize_json(blocks(*rows), collection=True)
            self.assertEqual(decoded, rows)
            with self.assertRaises(EngineError):
                _rows(decoded, 'id')

    def test_no_partial_or_ambiguous_evidence(self):
        for invalid in ('free text', '{', 'null', '[]', '{"id":1,"id":2}', '2'):
            result = blocks({'id': 1})
            result['content'].append({'type': 'text', 'text': invalid})
            with self.assertRaises(ValueError):
                normalize_json(result, collection=True)
        for result in (blocks(), blocks({}, {})):
            with self.assertRaises(ValueError):
                normalize_json(result)

    def test_rich_content_and_free_text(self):
        for kind in ('image', 'audio', 'resource', 'resource_link'):
            result = {'content': [{'type': kind}]}
            self.assertEqual(presentation_content(result, None)[0], EMPTY_MCP_SUMMARY)
            result['content'].append({'type': 'text', 'text': 'hello fixture-secret'})
            self.assertEqual(presentation_content(result, 'fixture-secret')[0], 'hello [REDACTADO]')
            with self.assertRaises(ValueError):
                normalize_json(result, collection=True)
        row = {'title': 'fixture', 'url': 'https://example.org'}
        result = dict(blocks(row), structuredContent=row)
        result['content'].append({'type': 'text', 'text': 'additional note'})
        summary, structured = presentation_content(result, None)
        self.assertEqual(summary.count('fixture'), 1)
        self.assertIn('additional note', summary)
        self.assertEqual(structured, row)

    def test_fail_closed(self):
        for value in (float('nan'), float('inf'), -float('inf'), 'fixture-secret', 'z' * 20001):
            for result in (blocks({'field': value}), dict(blocks(), structuredContent={'field': value})):
                with self.assertRaises(EngineError) as error:
                    self.run_handler(result)
                self.assertEqual(error.exception.code, 'business_relationships_invalid_evidence')
                self.assertNotIn('fixture-secret', str(error.exception))

    def test_unicode_character_boundary(self):
        overhead = len(evidence_summary(blocks({'v': ''}), None))
        text = 'á' * (20000 - overhead)
        summary = evidence_summary(blocks({'v': text}), None)
        self.assertEqual(len(summary), 20000)
        self.assertGreater(len(summary.encode()), 20000)
        with self.assertRaises(ValueError):
            evidence_summary(blocks({'v': text + 'á'}), None)

    def test_persistence_limit(self):
        box = MagicMock()
        with self.assertRaises(EngineError) as error:
            TaskBox.complete(box, None, {'summary': 'x' * 262144})
        self.assertEqual(error.exception.code, 'invalid_task_output')
        box.engine.begin.assert_not_called()

    def test_transport_limit(self):
        with patch('agent_engine.mcp_transport.public_addresses', return_value=['127.0.0.1']), \
                patch('agent_engine.mcp_transport.PinnedHTTPS') as http:
            response = http.return_value.getresponse.return_value
            response.status = 200
            response.getheader.return_value = 'application/json'
            response.read1.side_effect = [b'x' * 16384] * 64 + [b'x', b'']
            with self.assertRaises(EngineError) as error:
                SafeHTTP('https://example.org/mcp', 5).post({}, {})
            self.assertEqual(error.exception.code, 'mcp_response_limit')

    def test_collection_wrapper_must_contain_an_array(self):
        for value in (None, {}, 'invalid'):
            with self.assertRaises(ValueError):
                normalize_json(blocks({'result': value}), collection=True, envelope='result')

    def test_mixed_record_and_image_never_becomes_partial_evidence(self):
        result = blocks({'id': 8})
        result['content'].append({'type': 'image', 'data': 'AA==', 'mimeType': 'image/png'})
        with self.assertRaises(EngineError):
            self.run_handler(result)
        result['structuredContent'] = {'result': [{'id': 8}]}
        self.assertEqual(json.loads(self.run_handler(result)['summary']), [{'id': 8}])
