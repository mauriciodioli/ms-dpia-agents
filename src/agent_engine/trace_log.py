"""Append-only traceability log for operation 13 (Agents -> Business).

Every line carries the job id, its correlation id and, for Business writes,
the clave_idempotencia that Business stores in operacion_comercial, so one
execution can be followed end to end. Writing a line must never change the
outcome of a job: failures (e.g. the table not created yet) are swallowed.
"""
import hashlib
import json
import logging
from uuid import uuid4

from sqlalchemy import select

from utils.db_session import get_db_session
from . import models as m
from .auth import now_utc

LOG = logging.getLogger(__name__)
MAX_DETAIL = 16000
PHASES = ('REQUEST', 'RESPONSE', 'ERROR', 'DECISION', 'CLASSIFICATION')


def _bounded(value):
    """JSON-safe detail capped in size; the digest always covers the full value."""
    raw = json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
    digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
    if len(raw) <= MAX_DETAIL:
        return json.loads(raw), digest
    return {'truncado': True, 'tamano': len(raw), 'inicio': raw[:MAX_DETAIL]}, digest


def _row(job, phase, *, task_id=None, step=None, tool_id=None, tool_name=None, mcp_execution_id=None,
         clave=None, status=None, detail=None):
    if phase not in PHASES:
        raise ValueError(phase)
    bounded, digest = _bounded(detail) if detail is not None else (None, None)
    return dict(id=str(uuid4()), owner_id=job['owner_id'], job_id=job['id'], task_id=task_id,
                correlation_id=job.get('correlation_id'), step=(str(step)[:120] if step else None), phase=phase,
                tool_id=tool_id, tool_name=(tool_name or '')[:120] or None, mcp_execution_id=mcp_execution_id,
                clave_idempotencia=(clave or '')[:128] or None, status=(str(status)[:40] if status else None),
                detail=bounded, digest=digest, created_at=now_utc())


def record(conn, job, phase, **fields):
    """Insert inside the caller's transaction, isolated in a savepoint."""
    try:
        with conn.begin_nested():
            conn.execute(m.trace_log.insert().values(**_row(job, phase, **fields)))
    except Exception as error:  # never alter the job because of the log
        LOG.warning('trace_log_skipped %s %s: %s', job.get('id'), phase, type(error).__name__)


def record_detached(engine, job, phase, **fields):
    """Insert in its own short transaction (used around external calls)."""
    try:
        with get_db_session(engine) as db_session:
            conn = db_session.connection()
            conn.execute(m.trace_log.insert().values(**_row(job, phase, **fields)))
    except Exception as error:
        LOG.warning('trace_log_skipped %s %s: %s', job.get('id'), phase, type(error).__name__)


def clave_of(parameters):
    datos = (parameters or {}).get('datos') if isinstance(parameters, dict) else None
    return datos.get('clave_idempotencia') if isinstance(datos, dict) else None


def read(conn, owner_id, job_id):
    """Lines of one execution in order; None when the table does not exist yet."""
    try:
        with conn.begin_nested():
            rows = conn.execute(select(m.trace_log).where(m.trace_log.c.owner_id == owner_id,
                                m.trace_log.c.job_id == job_id)
                                .order_by(m.trace_log.c.created_at, m.trace_log.c.id)).mappings().all()
    except Exception:
        return None
    return [{key: (row[key].isoformat() if hasattr(row[key], 'isoformat') else row[key]) for key in (
        'created_at', 'phase', 'step', 'tool_name', 'tool_id', 'task_id', 'mcp_execution_id', 'clave_idempotencia',
        'status', 'detail', 'digest')} for row in rows]
