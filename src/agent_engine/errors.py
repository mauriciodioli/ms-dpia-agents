class EngineError(Exception):
    """Only fixed public messages belong in this exception."""

    def __init__(self, code: str, status: int = 400, *, details=None):
        self.code = code
        self.status = status
        self.details = details or {}
        super().__init__(code)


# Deterministic local failures: repeating the same input cannot repair them.
LOCAL_NON_RETRYABLE = frozenset({
    'VIDEO_RESOURCE_ID_INVALID','VIDEO_CATALOG_SEARCH_LIMIT','VIDEO_CATALOG_PAGINATION_LOOP','VIDEO_RESOURCE_NOT_FOUND',
    'VIDEO_CATALOG_PAGE_LIMIT',
    'VIDEO_AVATAR_UNAVAILABLE','VIDEO_VOICE_UNAVAILABLE','VIDEO_VOICE_LANGUAGE_UNSUPPORTED','VIDEO_PROVIDER_INVALID_REQUEST',
    'VIDEO_TASK_NOT_AUTHORIZED','VIDEO_PARENT_NOT_AUTHORIZED',
    'VIDEO_CONFIGURATION_INVALID','VIDEO_OPERATION_DISABLED',
    'VIDEO_PROVIDER_NOT_SENT',
    'VIDEO_RESERVATION_LIMIT','VIDEO_RESERVATION_CONFLICT','VIDEO_OPERATION_NOT_REPLAYABLE',
    'VIDEO_COST_EXCEEDS_RESERVATION',
    'VIDEO_PREVIOUS_OPERATION_UNRESOLVED',
    'VIDEO_SCRIPT_SOURCE_INSUFFICIENT','VIDEO_SCRIPT_SOURCE_LIMIT','VIDEO_SCRIPT_INVALID_RESPONSE',
    'VIDEO_SCRIPT_INVALID_REFERENCE','VIDEO_SCRIPT_DURATION_EXCEEDED','VIDEO_CONFIGURATION_CHANGED',
    'VIDEO_COST_RATE_NOT_CONFIGURED','VIDEO_COST_NOT_VERIFIABLE','VIDEO_PROVIDER_BALANCE_INSUFFICIENT','VIDEO_BUDGET_INSUFFICIENT',
    'VIDEO_PRODUCTION_APPROVAL_REQUIRED','VIDEO_LEDGER_SCHEMA_INCOMPATIBLE','VIDEO_RESOURCE_UNAVAILABLE',
    'VIDEO_PROVIDER_SELECTION_REQUIRED','VIDEO_CATALOG_INVALID','VIDEO_SCRIPT_NOT_PERSISTED',
    'mcp_authorization_pending', 'insufficient_quota',
    'provider_invalid_json', 'invalid_evidence_json', 'invalid_token_usage',
    'analysis_input_limit', 'commercial_request_mismatch', 'output_token_budget_exceeded',
    'commercial_integration_unavailable', 'provider_deadline_insufficient',
})


class ProviderNotSent(EngineError):
    """Trusted transport proof: failure occurred before the HTTP request call."""
