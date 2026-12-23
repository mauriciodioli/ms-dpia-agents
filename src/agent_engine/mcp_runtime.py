"""Trusted generic MCP handler. Tool discovery never installs executable code."""
import json
import time
from uuid import uuid4
from utils.db_session import get_db_session
from .mcp_content import evidence_summary
from .mcp_catalog import require_tool
from .mcp_repository import MCPRepository
from .mcp_service import MCPService
from .mcp_transport import MCPClient
from .auth import now_utc
from .contracts import RESULT, validate, iso
from .errors import EngineError
from . import mcp_models as mm
from . import models as m


EMPTY_MCP_SUMMARY = 'La herramienta MCP devolvió contenido sin representación textual.'


def presentation_content(result, secret):
    """Keep the text fallback for rich content and the existing redaction limits."""
    from .provider_handlers import clean_text
    from .result_presentation import text_records

    texts = [block['text'] for block in result['content'] if isinstance(block, dict)
             and block.get('type') == 'text' and isinstance(block.get('text'), str)]
    structured = None
    if 'structuredContent' in result:
        encoded = json.dumps(result['structuredContent'], ensure_ascii=False)
        try:
            structured = json.loads(clean_text(encoded, secret, 200000))
        except (ValueError, TypeError):
            pass
        # Prefer the authoritative document over its text mirror. Keep other notes.
        texts = [encoded] + [text for text in texts if not _same_json(text, result['structuredContent'])]
    text = '\n'.join(texts)
    if not structured:
        structured = text_records(clean_text(text, secret, 200000) or '')
    return clean_text(text, secret, 20000) or EMPTY_MCP_SUMMARY, structured


def _same_json(text, value):
    try:
        decoded = json.loads(text)
        return json.dumps(decoded, sort_keys=True) == json.dumps(value, sort_keys=True)
    except (ValueError, RecursionError):
        return False


class MCPHandler:
    def __init__(self,engine,config,*,client_factory=MCPClient):
        self.service=MCPService(engine,config,client_factory=client_factory)
        self.engine,self.config,self.client_factory=engine,config,client_factory

    def __call__(self,context,parameters):
        lease=context.lease
        with get_db_session(self.engine) as db_session:
            conn = db_session.connection()
            job,task=context.box._owned(conn,lease)
            expected=job['configuration_snapshot'].get('mcp_tools',{}).get(lease.tool_id)
            if not expected:raise EngineError('mcp_catalog_changed',409)
            server,tool,_=require_tool(conn,lease.owner_id,job['agent_id'],lease.tool_id,expected)
            server,tool=dict(server),dict(tool)
            remaining=(job['deadline_at']-context.box.now()).total_seconds() if job['deadline_at'] else server['timeout_seconds']
            if remaining<server['timeout_seconds']:raise EngineError('provider_deadline_insufficient',409)
        secret=self.service.credential(server)
        started=time.monotonic();execution_id=str(uuid4());submitted=False
        from .business_workflows import of as business_workflow
        _,workflow_module,_=business_workflow(job['configuration_snapshot'])
        traced=bool(workflow_module)
        if traced:
            from .trace_log import clave_of, record_detached
            step=task['input_snapshot'].get('business_step')
            trace=dict(task_id=lease.task_id,step=step,tool_id=lease.tool_id,tool_name=tool['tool_name'],
                       mcp_execution_id=execution_id,clave=clave_of(parameters))
            record_detached(self.engine,job,'REQUEST',status='SENT',detail={'parametros':parameters},**trace)
        def before_call():
            nonlocal submitted
            # Linearization point shared with revocation; initialization cannot invoke tools.
            context.mark_submitting()
            with get_db_session(self.engine) as db_session:
                conn = db_session.connection()
                context.box._owned(conn,lease)
                require_tool(conn,lease.owner_id,job['agent_id'],lease.tool_id,expected)
                MCPRepository(conn).insert(mm.executions,dict(id=execution_id,owner_id=lease.owner_id,
                    agent_id=job['agent_id'],job_id=lease.job_id,tool_id=tool['id'],server_revision=server['revision'],
                    status='STARTED',started_at=now_utc()))
            submitted=True
        try:
            result=self.client_factory(server,secret).initialize().call(tool['tool_name'],parameters,before_call=before_call)
            value = secret['value'] if isinstance(secret, dict) else secret
            relationships = workflow_module
            if relationships:
                contract = workflow_module.evidence_contract(task['input_snapshot']['business_step'])
                try:
                    summary = evidence_summary(result, value, **contract)
                except (ValueError, TypeError, RecursionError, OverflowError):
                    raise EngineError('business_relationships_invalid_evidence', 502) from None
            else:
                summary, structured = presentation_content(result, value)
            output=dict(schema_version='agents.result.v1',summary=summary,findings=[],sources=[],
                        warnings=['Respuesta de una herramienta MCP autorizada; costos no informados por el proveedor.'])
            if not relationships:
                from .result_presentation import present_result
                output = present_result(output, structured, retrieved_at=iso(now_utc()))
            validate(RESULT,output)
            context.mark_submitted(execution_id)
            if traced:
                try:received=json.loads(summary)
                except (TypeError,ValueError):received=summary
                record_detached(self.engine,job,'RESPONSE',status='SUCCEEDED',detail={'respuesta':received,
                    'duracion_ms':int((time.monotonic()-started)*1000)},**trace)
            with get_db_session(self.engine) as db_session:
                conn = db_session.connection()
                context.box._owned(conn,lease);repo=MCPRepository(conn)
                repo.execution(execution_id,status='SUCCEEDED',duration_ms=int((time.monotonic()-started)*1000),finished_at=now_utc())
                repo.insert(m.usage,dict(id=str(uuid4()),owner_id=lease.owner_id,job_id=lease.job_id,provider_id='mcp',
                    provider_record_id=execution_id,verified=True,evidence_source='PROVIDER_RESPONSE',calls=1,created_at=now_utc()))
            return output
        except Exception as exc:
            if submitted:
                with get_db_session(self.engine) as db_session:
                    conn = db_session.connection()
                    repo=MCPRepository(conn)
                    repo.execution(execution_id,status='TIMED_OUT' if isinstance(exc,EngineError) and exc.code=='mcp_timeout' else 'FAILED',
                        duration_ms=int((time.monotonic()-started)*1000),error_code=exc.code if isinstance(exc,EngineError) else 'mcp_execution_failed',finished_at=now_utc())
                    repo.insert(m.usage,dict(id=str(uuid4()),owner_id=lease.owner_id,job_id=lease.job_id,provider_id='mcp',
                        provider_record_id=execution_id,verified=False,evidence_source='SUBMISSION_UNCERTAIN',calls=1,created_at=now_utc()))
            if traced:
                record_detached(self.engine,job,'ERROR',status=exc.code if isinstance(exc,EngineError) else 'mcp_execution_failed',
                    detail={'enviado':submitted,'duracion_ms':int((time.monotonic()-started)*1000)},**trace)
            if isinstance(exc,EngineError):raise
            raise EngineError('mcp_execution_failed',502) from None
