"""Read-only view of the Business database for operation 13 traceability.

By default it reuses the database connection Agents already has (Business
tables live on the same production MySQL), so no new credentials are needed.
Each read runs inside a READ ONLY transaction that is rolled back, and only the
literal SELECTs below are executed. Optional settings:
  BUSINESS_DB_SCHEMA        schema name when Business tables are in another database
  BUSINESS_READONLY_DB_URL  separate SELECT-only connection, if preferred
"""
import json
import os
import re
from datetime import datetime, timedelta
from decimal import Decimal

from flask import current_app
from sqlalchemy import create_engine, event, text

EXTENSION = 'agent_engine_business_readonly_engine'
WINDOW = timedelta(minutes=10)
QUERIES = {
    'perfil': "SELECT publicacion_id, slug FROM micrositio_perfil WHERE publicacion_id = :p",
    'productos': "SELECT id, nombre, estado FROM micrositio_catalogo_elemento WHERE publicacion_id = :p ORDER BY id",
    'recursos': """SELECT id, nombre, unidad_medida, activo, created_at, updated_at FROM recurso_comercial
                   WHERE publicacion_id = :p ORDER BY id""",
    'proveedores': """SELECT rp.id, rp.recurso_id, rp.comercio_id, c.nombre AS comercio, rp.precio_actual, rp.moneda,
                      rp.activo, rp.created_at, rp.updated_at FROM recurso_proveedor rp
                      JOIN recurso_comercial r ON r.id = rp.recurso_id LEFT JOIN comercios c ON c.id = rp.comercio_id
                      WHERE r.publicacion_id = :p ORDER BY rp.id""",
    'composicion': """SELECT id, catalogo_elemento_id, recurso_id, cantidad, porcentaje_merma, activo, created_at,
                      updated_at FROM producto_recurso WHERE publicacion_id = :p ORDER BY id""",
    'costos': """SELECT h.id, h.catalogo_elemento_id, h.costo_anterior, h.costo_nuevo, h.moneda, h.agents_execution_id,
                 h.clave_idempotencia, h.created_at FROM producto_costo_historial h
                 JOIN micrositio_catalogo_elemento e ON e.id = h.catalogo_elemento_id
                 WHERE e.publicacion_id = :p ORDER BY h.id DESC LIMIT 300""",
    'precios': """SELECT h.id, h.recurso_proveedor_id, h.precio_anterior, h.precio_nuevo, h.moneda,
                  h.agents_execution_id, h.clave_idempotencia, h.created_at FROM recurso_precio_historial h
                  JOIN recurso_proveedor rp ON rp.id = h.recurso_proveedor_id
                  JOIN recurso_comercial r ON r.id = rp.recurso_id
                  WHERE r.publicacion_id = :p ORDER BY h.id DESC LIMIT 300""",
    'operaciones': """SELECT id, tipo, clave_idempotencia, resultado, created_at FROM operacion_comercial
                      WHERE publicacion_id = :p ORDER BY id DESC LIMIT 100""",
}


def _guard(sql):
    if not re.match(r'^\s*SELECT\b', sql, re.I) or ';' in sql:
        raise RuntimeError('business_readonly_statement_forbidden')
    return sql


def _setting(name):
    return current_app.config.get(name) or os.environ.get(name)


def engine():
    """Dedicated read-only engine if configured, otherwise Agents' own engine."""
    configured = current_app.extensions.get(EXTENSION)
    if configured is not None:
        return configured
    url = _setting('BUSINESS_READONLY_DB_URL')
    if not url:
        from .api import engine as agents_engine
        return agents_engine()
    built = create_engine(url, pool_pre_ping=True, pool_recycle=280, pool_size=2, max_overflow=1)
    if built.dialect.name == 'mysql':
        @event.listens_for(built, 'connect')
        def _read_only(dbapi_connection, _):
            cursor = dbapi_connection.cursor()
            cursor.execute('SET SESSION TRANSACTION READ ONLY')
            cursor.close()
    current_app.extensions[EXTENSION] = built
    return built


def _plain(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _when(value):
    if isinstance(value, datetime) or value is None:
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


TABLES = ('micrositio_perfil', 'micrositio_catalogo_elemento', 'recurso_comercial', 'recurso_proveedor',
          'comercios', 'producto_recurso', 'producto_costo_historial', 'recurso_precio_historial',
          'operacion_comercial')


def _qualified(sql):
    schema = _setting('BUSINESS_DB_SCHEMA')
    if not schema:
        return sql
    if not re.fullmatch(r'[A-Za-z0-9_]+', schema):
        raise RuntimeError('business_db_schema_invalid')
    for table in TABLES:
        sql = re.sub(r'\b(FROM|JOIN) ' + table + r'\b', r'\1 `' + schema + '`.' + table, sql)
    return sql


def snapshot(eng, pub):
    data = {}
    with eng.connect() as conn:
        if conn.dialect.name == 'mysql':
            # Applies to the transaction that the SELECTs below open; rolled back after.
            conn.execute(text('SET TRANSACTION READ ONLY'))
        try:
            for key, sql in QUERIES.items():
                data[key] = [dict(row) for row in conn.execute(text(_guard(_qualified(sql))), {'p': pub}).mappings()]
        finally:
            conn.rollback()
    for row in data['operaciones']:
        if isinstance(row['resultado'], str):
            try:
                row['resultado'] = json.loads(row['resultado'])
            except ValueError:
                pass
    return data


def report(job, workflow):
    """Live Business state for the job: proof of write, changes in its window and current totals."""
    eng = engine()
    pub = workflow.get('publication_id')
    if not isinstance(pub, int):
        return {'configurado': True, 'nota': 'El job no tiene publicacion_id.'}
    try:
        data = snapshot(eng, pub)
    except Exception as error:  # report, never break the modal
        return {'configurado': True, 'error': type(error).__name__ + ': ' + str(error)[:300]}
    claves = {value for value in (((workflow.get('payload') or {}).get('datos') or {}).get('clave_idempotencia'),
                                  ((workflow.get('write_payload') or {}).get('datos') or {}).get('clave_idempotencia'))
              if value}
    ids = {job['id'], job['correlation_id']}
    start = _when(job['started_at'] or job['created_at'])
    end = _when(job['finished_at']) or datetime.max - WINDOW

    def window(rows):
        if not start:
            return []
        return [_plain(row) for row in rows if any(
            isinstance(_when(row.get(key)), datetime) and start - WINDOW <= _when(row.get(key)) <= end + WINDOW
            for key in ('created_at', 'updated_at'))]

    operations = [_plain(row) for row in data['operaciones'] if row['clave_idempotencia'] in claves]
    return {
        'configurado': True, 'micrositio': _plain(data['perfil']),
        'prueba_escritura': {'operacion_comercial': operations,
                             'escritura_confirmada_en_base': bool(operations),
                             'claves_buscadas': sorted(claves)},
        'historial_de_esta_ejecucion': {
            'costos': [_plain(r) for r in data['costos'] if r['agents_execution_id'] in ids or r['clave_idempotencia'] in claves],
            'precios': [_plain(r) for r in data['precios'] if r['agents_execution_id'] in ids or r['clave_idempotencia'] in claves]},
        'cambios_en_ventana': {'nota': 'Filas creadas o modificadas entre el inicio y el fin del job (±10 min). '
                                       'Depende de que Agents y Business usen la misma zona horaria.',
                               'insumos': window(data['recursos']), 'proveedores': window(data['proveedores']),
                               'composicion': window(data['composicion'])},
        'estado_actual': {'productos': len(data['productos']),
                          'insumos_activos': sum(1 for r in data['recursos'] if r['activo']),
                          'proveedores_activos': sum(1 for r in data['proveedores'] if r['activo']),
                          'lineas_receta_activas': sum(1 for r in data['composicion'] if r['activo'])},
        'insumos': _plain(data['recursos']), 'proveedores': _plain(data['proveedores']),
        'composicion': _plain(data['composicion']),
    }
