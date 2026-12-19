"""Operation 13 suppliers from existing DPIA data: published catalogs first, then the web.

Only existing shared tables are used (``comercios``, ``publicacion``,
``micrositio_catalogo_elemento``). DPIA suppliers are active commerces whose
owner publishes a catalog item matching the resource. Suppliers found on the
web by operation 7 are registered as public commerces (``user_id`` NULL), the
same for every client, and reused by name.
"""
from datetime import datetime, timezone

from sqlalchemy import MetaData, Table, and_, func, inspect, insert, select

TABLES = ('comercios', 'publicacion', 'micrositio_catalogo_elemento')
PUBLISHED = ('publicado', 'activo', 'published')


def _normalized(value):
    return ' '.join(value.casefold().split()) if isinstance(value, str) else ''


def _tables(conn):
    if not all(inspect(conn).has_table(name) for name in TABLES):
        return None
    metadata = MetaData()
    return {name: Table(name, metadata, autoload_with=conn, resolve_fks=False) for name in TABLES}


def _like(value):
    escaped = value.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return f'%{escaped}%'


def dpia_offers(conn, owner, publication_id, names):
    """Cheapest published catalog item per resource from another owner's active commerce."""
    tables = _tables(conn)
    if tables is None:
        return {}
    commerce, publication, item = tables['comercios'], tables['publicacion'], tables['micrositio_catalogo_elemento']
    offers = {}
    for name in dict.fromkeys(_normalized(name) for name in names if _normalized(name)):
        row = conn.execute(
            select(commerce.c.id.label('comercio_id'), commerce.c.nombre, item.c.precio, item.c.moneda,
                   item.c.publicacion_id, item.c.nombre.label('producto'))
            .select_from(item.join(publication, publication.c.id == item.c.publicacion_id)
                         .join(commerce, and_(commerce.c.user_id == publication.c.user_id, commerce.c.activo == 1)))
            .where(func.lower(item.c.nombre).like(_like(name), escape='\\'),
                   func.lower(item.c.estado).in_(PUBLISHED),
                   item.c.publicacion_id != publication_id, publication.c.user_id != owner)
            .order_by(item.c.precio, commerce.c.id).limit(1)).mappings().first()
        if row:
            offers[name] = {'comercio_id': row['comercio_id'], 'proveedor': row['nombre'],
                            'precio': str(row['precio']), 'moneda': row['moneda'],
                            'publicacion_id': row['publicacion_id'], 'origen': 'dpia'}
    return offers


def register_web_supplier(conn, name, *, scope=None, phone=None, address=None, email=None):
    """Reuse or create the public commerce for a supplier found on the web."""
    tables = _tables(conn)
    clean = ' '.join(name.split())[:255] if isinstance(name, str) else ''
    if tables is None or not clean:
        return None
    commerce = tables['comercios']
    existing = conn.execute(select(commerce.c.id).where(
        func.lower(commerce.c.nombre) == clean.casefold(), commerce.c.activo == 1,
        commerce.c.user_id.is_(None)).order_by(commerce.c.id).limit(1)).scalar()
    if existing is not None:
        return existing
    values = {'user_id': None, 'nombre': clean, 'activo': 1,
              'fecha_alta': datetime.now(timezone.utc).replace(tzinfo=None)}
    for column, value, limit in (('ambito', scope, 100), ('telefono', phone, 50),
                                 ('direccion', address, 500), ('email', email, 255)):
        if column in commerce.c and isinstance(value, str) and value.strip():
            values[column] = value.strip()[:limit]
    return conn.execute(insert(commerce).values(**values)).inserted_primary_key[0]


def resolve(conn, owner, workflow, draft, supported_price):
    """Supplier per draft resource: a DPIA catalog offer first, otherwise the web supplier."""
    resources = draft.get('recursos') if isinstance(draft, dict) else None
    if not isinstance(resources, list):
        return {}
    names = [item.get('nombre') for item in resources if isinstance(item, dict)]
    offers = dpia_offers(conn, owner, workflow['publication_id'], names)
    scope = (workflow.get('supplier_scope') or {}).get('ambito')
    resolved = {}
    for item in resources:
        if not isinstance(item, dict) or not _normalized(item.get('nombre')):
            continue
        name = _normalized(item['nombre'])
        if name in resolved:
            continue
        if name in offers:
            resolved[name] = offers[name]
            continue
        if item.get('comercio_id') is not None or not isinstance(item.get('proveedor'), str):
            continue
        commerce_id = register_web_supplier(conn, item['proveedor'], scope=scope,
                                            phone=item.get('proveedor_telefono'),
                                            address=item.get('proveedor_direccion'))
        if commerce_id is None:
            continue
        price = item.get('precio') if supported_price(item.get('precio')) else None
        site = item.get('proveedor_sitio')
        resolved[name] = {'comercio_id': commerce_id, 'proveedor': ' '.join(item['proveedor'].split()),
                          'precio': price, 'moneda': item.get('moneda') if price else None,
                          'url_fuente': site if isinstance(site, str) and site.startswith(('http://', 'https://'))
                          and len(site) <= 2048 else None, 'origen': 'internet'}
    return resolved
