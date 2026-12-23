"""Operations requested by another DPIA service, with their own tool and a registered input.

Each module declares OPERATION, TOOL, KIND, ACCEPTED, REJECTED, enabled, authorize_subject,
service_principal, input_valid and result_valid. One that also declares SKILL is planned: the Planner
works with that skill and may only fill the PLANNED fields; the registered input is never rewritten.
"""


def operations():
    from . import quote_draft, script_adjustment
    return (script_adjustment, quote_draft)


def by_tool(tool):
    return next((item for item in operations() if item.TOOL == tool), None)


def by_kind(kind):
    return next((item for item in operations() if item.KIND == kind), None)


def same_request(operation, parameters, registered):
    """The task still carries exactly what the service registered, apart from what the Planner added."""
    planned = getattr(operation, 'PLANNED', ())
    return isinstance(parameters, dict) and {
        key: value for key, value in parameters.items() if key not in planned} == registered


def accepted(job, tasks):
    """The Manager accepted the only step of a direct operation."""
    operation = by_tool(tasks[0]['tool_id']) if len(tasks) == 1 else None
    decision = job['configuration_snapshot'].get('manager_latest_decision') or {}
    return operation is not None and decision.get('reason') == operation.ACCEPTED
