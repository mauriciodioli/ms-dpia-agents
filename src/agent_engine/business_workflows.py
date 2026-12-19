"""Business workflows that read and write Business through MCP (operations 13 and 18).

Each one stores its state under its own key in the job snapshot and exposes the
same hooks: evidence_contract, minimal_analysis_context, INSTRUCTIONS, advance.
"""
KEYS = ('business_relationships', 'business_budget')


def module(key):
    if key == 'business_relationships':
        from . import business_relationships
        return business_relationships
    if key == 'business_budget':
        from . import business_budget
        return business_budget
    raise KeyError(key)


def of(snapshot):
    """(key, module, workflow) for the job's business workflow, or (None, None, None)."""
    for key in KEYS:
        workflow = (snapshot or {}).get(key)
        if workflow:
            return key, module(key), workflow
    return None, None, None
