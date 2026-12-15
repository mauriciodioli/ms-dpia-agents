"""Decode MCP JSON evidence without inferring a schema from tool names."""
import json


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate JSON key')
    return obj


def _decode(block):
    if not isinstance(block, dict) or block.get('type') != 'text' or not isinstance(block.get('text'), str):
        raise ValueError('expected JSON text')
    return json.loads(block['text'], object_pairs_hook=_unique)


def normalize_json(result, *, collection=False, envelope=None):
    """Select one representation. The caller declares row cardinality and optional wrapper."""
    if 'structuredContent' in result:
        value = result['structuredContent']
    else:
        blocks = result['content']
        if len(blocks) == 1:
            value = _decode(blocks[0])
        elif collection:
            value = [_decode(block) for block in blocks]
        else:
            raise ValueError('expected one JSON document')

    if envelope and isinstance(value, dict) and set(value) == {envelope}:
        if collection and not isinstance(value[envelope], list):
            raise ValueError('expected an array in the collection envelope')
        value = value[envelope]
    if collection:
        if isinstance(value, dict):
            value = [value]
        if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
            raise ValueError('expected a collection of records')
    elif not isinstance(value, (dict, list)):
        raise ValueError('expected JSON object or array')
    return value


def evidence_summary(result, secret, **contract):
    value = normalize_json(result, **contract)
    summary = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    if len(summary) > 20000 or (secret and secret in summary):
        raise ValueError('invalid evidence')
    summary.encode('utf-8')
    return summary
