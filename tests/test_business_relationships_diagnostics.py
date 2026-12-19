"""Regression coverage for operation 13 validation diagnostics."""
import pytest

from agent_engine.business_relationships import build_payload
from agent_engine.errors import EngineError


def test_invalid_proposal_reports_field_and_rule_without_leaking_value():
    proposal = {'recursos': [], 'productos': [], 'pendientes': ['private supplier note'],
                'unexpected_secret': 'never expose this'}
    with pytest.raises(EngineError) as raised:
        build_payload({'products': []}, proposal, {}, {}, [])
    error = raised.value
    assert error.code == 'business_relationships_invalid_plan'
    assert error.status == 422
    assert error.details['validation_errors']
    assert any(item['rule'] == 'additionalProperties' for item in error.details['validation_errors'])
    assert 'never expose this' not in str(error.details)
    assert 'private supplier note' not in str(error.details)


def test_invalid_nested_field_reports_json_path():
    proposal = {'recursos': [], 'productos': [{'catalogo_elemento_id': 'bad', 'recursos': []}], 'pendientes': []}
    with pytest.raises(EngineError) as raised:
        build_payload({'products': []}, proposal, {}, {}, [])
    assert {'path': '/productos/0/catalogo_elemento_id', 'rule': 'type'} in raised.value.details['validation_errors']
