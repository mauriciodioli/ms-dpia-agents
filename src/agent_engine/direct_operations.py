"""One-step operations requested by another DPIA service.

The request itself fixes the tool and its input, so there is nothing to plan. Each module declares
OPERATION, TOOL, KIND, ACCEPTED, REJECTED, enabled, authorize_subject, service_principal, input_valid
and result_valid.
"""


def operations():
    from . import quote_draft, script_adjustment
    return (script_adjustment, quote_draft)


def by_tool(tool):
    return next((item for item in operations() if item.TOOL == tool), None)


def by_kind(kind):
    return next((item for item in operations() if item.KIND == kind), None)


def accepted(job, tasks):
    """The Manager accepted the only step of a direct operation."""
    operation = by_tool(tasks[0]['tool_id']) if len(tasks) == 1 else None
    decision = job['configuration_snapshot'].get('manager_latest_decision') or {}
    return operation is not None and decision.get('reason') == operation.ACCEPTED
