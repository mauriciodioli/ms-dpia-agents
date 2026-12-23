# src/utils/db_session.py
"""Único acceso a la base de datos de Agents: páginas, API, Dispatcher y workers.

Es el único lugar que abre, confirma (commit), revierte (rollback) y devuelve conexiones.
Lo verifica tests/test_db_session_rules.py.

    with get_db_session() as db_session:
        conn = db_session.connection()   # tablas SQLAlchemy Core
        db_session.query(Usuario)        # modelos ORM

- `engine` solo indica qué base usar (por defecto, la de la aplicación). Hace falta en los procesos
  del motor, en el hilo que renueva los trabajos (no tiene contexto Flask) y en las pruebas.
- Anidado: si el hilo ya tiene una transacción abierta en esa base, el bloque interno participa en
  ella con un savepoint: si falla se deshace solo su parte, y confirma únicamente el bloque externo.
- `independent=True` abre una transacción propia, que queda confirmada aunque la externa se revierta.
  Reservado para lo que ya ocurrió fuera del sistema (p. ej. un token OAuth que el proveedor rotó).
- `read_only=True` no confirma nada: al salir se descarta.
- No llamar a servicios externos dentro del bloque: retendría una conexión del pool mientras tanto.
"""
import threading
from contextlib import contextmanager

from flask import current_app
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from utils.db import db

_state = threading.local()


def database():
    """La base configurada para la aplicación. Es una referencia: no abre conexiones."""
    configured = current_app.extensions.get('agent_engine_engine')
    return configured if configured is not None else db.engine


def other_database(url, read_only=False):
    """Otra base (la de Business, o la indicada a un script manual). No abre conexiones: se usa con
    get_db_session(). Con `read_only`, MySQL rechaza cualquier escritura en sus sesiones."""
    engine = create_engine(url, pool_pre_ping=True, pool_recycle=280, pool_size=2, max_overflow=1)
    if read_only and engine.dialect.name == 'mysql':
        @event.listens_for(engine, 'connect')
        def _read_only(dbapi_connection, _):
            cursor = dbapi_connection.cursor()
            cursor.execute('SET SESSION TRANSACTION READ ONLY')
            cursor.close()
    return engine


@contextmanager
def get_db_session(engine=None, *, independent=False, read_only=False):
    default = engine is None
    if default:
        engine = db.engine
    active = _state.__dict__.setdefault('sessions', {})
    outer = active.get(engine)
    if outer is not None and not independent:
        with outer.begin_nested():
            yield outer
        return

    # La sesión de Flask se usa solo en el bloque externo por defecto; el resto usa una propia.
    shared = default and outer is None
    session = db.session() if shared else Session(bind=engine)
    active[engine] = session
    try:
        yield session
        if read_only:
            session.rollback()
        else:
            session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        if outer is None:
            active.pop(engine, None)
        else:
            active[engine] = outer
        session.close()
        if shared:
            db.session.remove()
