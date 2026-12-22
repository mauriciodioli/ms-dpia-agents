"""Operation 11: a catalog checked by the Manager is not "insufficient evidence"."""
import pytest
from agent_engine.result_assessment import _corrected, classification


def classify(reason, decision='ACCEPT'):
    return classification({'configuration_snapshot': {
        'manager_latest_decision': {'decision': decision, 'reason': reason}}}, {})


@pytest.mark.parametrize('reason', ['BUSINESS_CATALOG_IMAGES_READY', 'BUSINESS_CATALOG_PERSISTED'])
def test_checked_catalog_is_satisfied(reason):
    result = classify(reason)
    assert result['result_classification'] == 'SATISFIED'
    assert result['review_required'] is False
    assert 'No hay una evaluación' not in result['classification_reason']


@pytest.mark.parametrize('reason', ['BUSINESS_CATALOG_IMAGES_READY', 'BUSINESS_CATALOG_PERSISTED'])
def test_catalog_stored_before_the_fix_is_shown_satisfied(reason):
    stored = {**classify(reason), 'result_classification': 'INSUFFICIENT_EVIDENCE', 'review_required': True,
              'classification_reason': 'No hay una evaluación suficiente del cumplimiento del objetivo.'}
    shown = _corrected(stored)
    assert (shown['result_classification'], shown['review_required']) == ('SATISFIED', False)
    assert shown['classification_reason'] == classify(reason)['classification_reason']
    assert stored['result_classification'] == 'INSUFFICIENT_EVIDENCE'


def test_catalog_draft_still_needs_review():
    result = classify('BUSINESS_CATALOG_PREPARED')
    assert result['review_required'] is True
    assert 'pendiente de revisión' in result['classification_reason']


@pytest.mark.parametrize('reason', ['BUSINESS_CATALOG_INVALID', 'BUSINESS_CATALOG_IMAGE_INVALID'])
def test_rejected_catalog_is_never_satisfied(reason):
    result = classify(reason, 'REJECT')
    assert result['result_classification'] != 'SATISFIED'
    assert result['review_required'] is True
