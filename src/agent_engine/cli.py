"""Explicit Dispatcher process. Nothing runs during web application startup."""
import time
import click
from flask import current_app
from flask.cli import with_appcontext
from sqlalchemy.exc import SQLAlchemyError
from utils.db_session import get_db_session
from .api import engine
from .dispatcher import Dispatcher
from .errors import EngineError


@click.command('agent-dispatch')
@click.option('--batch-size', type=click.IntRange(1, 1000), default=100, show_default=True)
@click.option('--watch', is_flag=True, help='Repeat ticks until interrupted; otherwise run one tick.')
@click.option('--interval', type=click.IntRange(1, 60), default=5, show_default=True)
@with_appcontext
def dispatch_command(batch_size, watch, interval):
    """Advance due jobs and schedules using MySQL only. Does not apply migrations."""
    while True:
        try:
            with get_db_session(engine()) as db_session:
                conn = db_session.connection()
                report = Dispatcher(conn).tick(batch_size)
        except SQLAlchemyError:
            raise click.ClickException('engine_storage_unavailable') from None
        except EngineError as error:
            raise click.ClickException(error.code) from None
        click.echo(' '.join(f'{name}={len(rows)}' for name, rows in report.items()))
        if not watch:
            return
        time.sleep(interval)


def _repeat_queue_operation(callback, watch, interval):
    while True:
        try:
            result = callback()
        except SQLAlchemyError:
            raise click.ClickException('engine_storage_unavailable') from None
        except EngineError as error:
            raise click.ClickException(error.code) from None
        click.echo(str(result))  # Counts/fixed outcome codes only, never task data.
        if not watch:
            return
        time.sleep(interval)


@click.command('agent-outbox')
@click.option('--watch', is_flag=True)
@click.option('--interval', type=click.IntRange(1, 60), default=5)
@click.option('--batch-size', type=click.IntRange(1, 1000), default=100)
@with_appcontext
def outbox_command(watch, interval, batch_size):
    """Explicitly publish committed MySQL work to Redis Streams; never runs DDL."""
    from .task_box import TaskBox
    from .streams import RedisStreams
    from .outbox import OutboxPublisher
    box = TaskBox(engine())
    try:
        streams = RedisStreams.from_config(current_app.config)
    except EngineError as error:
        raise click.ClickException(error.code) from None
    publisher = OutboxPublisher(box, streams)
    def cycle():
        box.recover(batch_size)
        published = publisher.publish_batch(batch_size)
        from .video_settlement import recover_isolated
        recover_isolated(box.engine, box.now(), batch_size, current_app.logger)
        return published
    _repeat_queue_operation(cycle, watch, interval)


@click.command('agent-recover')
@click.option('--batch-size', type=click.IntRange(1, 1000), default=100)
@with_appcontext
def recover_command(batch_size):
    """One explicit MySQL reconciliation pass. No Redis or provider calls."""
    from .task_box import TaskBox
    _repeat_queue_operation(lambda: TaskBox(engine()).recover(batch_size), False, 1)


@click.command('agent-worker')
@click.option('--providers', is_flag=True, help='Install the real search/analysis adapters; requires persisted enablement.')
@click.option('--local-test', is_flag=True, help='Explicitly enable the no-provider demo handler.')
@click.option('--capability', multiple=True, required=True)
@click.option('--watch', is_flag=True)
@click.option('--interval', type=click.IntRange(1, 60), default=5)
@with_appcontext
def worker_command(capability, watch, interval, local_test, providers):
    """Generic runner. Requires explicitly installed trusted Phase D handlers."""
    from .worker import Worker, HandlerRegistry
    from .task_box import TaskBox
    from .streams import RedisStreams
    handlers = current_app.extensions.get('agent_engine_handlers')
    if providers:
        if local_test or not set(capability).issubset({'search', 'analysis', 'mcp', 'commercial', 'video', 'image', 'publication'}):
            raise click.ClickException('invalid_provider_worker_capability')
        from .provider_handlers import provider_handlers
        handlers = provider_handlers(engine(), current_app.config)
        if 'publication' in capability:
            if set(capability) != {'publication'}:
                raise click.ClickException('publication_requires_dedicated_worker')
            from .publication_worker import publication_handlers
            handlers = publication_handlers(current_app.config)
        if 'image' in capability:
            if set(capability) != {'image'}:
                raise click.ClickException('image_requires_dedicated_worker')
            from .image_worker import image_handlers
            handlers = image_handlers(engine(), current_app.config)
        if 'video' in capability:
            if set(capability)!={'video'}:raise click.ClickException('video_requires_dedicated_worker')
            from .video_worker import video_handlers
            handlers=video_handlers(engine(),current_app.config)
        if 'commercial' in capability:
            if set(capability) != {'commercial'}:
                raise click.ClickException('commercial_requires_dedicated_worker')
            from .commercial_worker import commercial_handlers
            handlers = commercial_handlers(engine(), current_app.config)
    if local_test:
        if set(capability) != {'local-test'}:
            raise click.ClickException('local_test_requires_local_test_capability_only')
        from .demo_handler import demo_handlers
        handlers = demo_handlers()
    if not isinstance(handlers, HandlerRegistry) or not handlers.handlers:
        raise click.ClickException('worker_handlers_not_configured')
    try:
        if 'commercial' in capability:
            from .commercial_worker import CommercialWorker
            worker = CommercialWorker(TaskBox(engine()), RedisStreams.from_config(current_app.config), handlers)
        else:
            worker = Worker(TaskBox(engine()), RedisStreams.from_config(current_app.config), handlers, capability)
    except EngineError as error:
        raise click.ClickException(error.code) from None
    _repeat_queue_operation(worker.work_once, watch, interval)


@click.command('agent-inbox')
@click.option('--watch', is_flag=True)
@click.option('--interval', type=click.IntRange(1, 60), default=5)
@click.option('--batch-size', type=click.IntRange(1, 100), default=50)
@with_appcontext
def inbox_command(watch, interval, batch_size):
    """Opt-in DB inbox polling. Requires manual migration 0003."""
    from .inbox import tick
    def cycle():
        with get_db_session(engine()) as db_session:
            conn = db_session.connection()
            return tick(conn, batch_size)
    _repeat_queue_operation(cycle, watch, interval)


@click.command('agent-video-check')
@with_appcontext
def video_check_command():
    """Read-only verification of the real MySQL shared credit ledger; no DDL."""
    from .video_costs import validate_storage
    try:
        with get_db_session(engine()) as db_session:
            conn = db_session.connection()
            if conn.dialect.name!='mysql':raise EngineError('video_mysql_validation_required',503)
            validate_storage(conn)
    except (EngineError,SQLAlchemyError) as error:
        raise click.ClickException(error.code if isinstance(error,EngineError) else 'engine_storage_unavailable') from None
    click.echo('VIDEO_LEDGER_SCHEMA_COMPATIBLE')


@click.command('agent-video-reconcile')
@click.option('--job-id', required=True)
@click.option('--dry-run', is_flag=True, required=True, help='Only inspect the existing video; no changes.')
@with_appcontext
def video_reconcile_command(job_id, dry_run):
    """Inspect a timed-out submitted video without changing data or sending a POST."""
    import json
    from .video_reconcile import inspect_video
    try:
        result=inspect_video(engine(),current_app.config,job_id)
    except (EngineError,SQLAlchemyError) as error:
        raise click.ClickException(error.code if isinstance(error,EngineError) else 'engine_storage_unavailable') from None
    click.echo(json.dumps(result,sort_keys=True))


@click.command('agent-video-recover')
@click.option('--job-id',required=True)
@click.option('--dry-run',is_flag=True)
@click.option('--apply',is_flag=True)
@with_appcontext
def video_recover_command(job_id,dry_run,apply):
    """Inspect or explicitly recover an existing submitted HeyGen video."""
    import json
    from .video_reconcile import recover_video
    if dry_run==apply:raise click.UsageError('Indicá exactamente una opción: --dry-run o --apply.')
    try:result=recover_video(engine(),current_app.config,job_id,apply=apply)
    except (EngineError,SQLAlchemyError) as error:
        raise click.ClickException(error.code if isinstance(error,EngineError) else 'engine_storage_unavailable') from None
    click.echo(json.dumps(result,sort_keys=True))


@click.command('agent-economic-diagnose')
@with_appcontext
def economic_diagnose_command():
    """List shared ledger reservations and their available evidence without writing."""
    import json
    from .video_settlement import diagnose
    with get_db_session(engine()) as db_session:
        conn = db_session.connection()
        for item in diagnose(conn):
            click.echo(json.dumps(item, sort_keys=True))
