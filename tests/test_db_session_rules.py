"""Toda conexión a la base pasa por utils.db_session.get_db_session(). Sin excepciones."""
import ast
import os
import pathlib
import re
import subprocess
import sys
import threading

import pytest
from flask import Flask
from sqlalchemy import create_engine, text

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from utils.db import db
from utils.db_session import get_db_session

SRC = ROOT / 'src'
MANAGER = SRC / 'utils' / 'db_session.py'
OPENERS = {'create_engine', 'sessionmaker', 'scoped_session', 'raw_connection'}


def violations(trees):
    models = {n.name for tree in trees.values() for n in ast.walk(tree) if isinstance(n, ast.ClassDef)
              and any(isinstance(b, ast.Attribute) and b.attr == 'Model' for b in n.bases)}
    found = []
    for name, tree in trees.items():
        for node in ast.walk(tree):
            what = None
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == 'db' and node.attr in {'session', 'engine', 'engines', 'create_all', 'drop_all'}:
                    what = 'db.' + node.attr
                elif node.attr == 'query' and node.value.id in models:
                    what = node.value.id + '.query'
            elif isinstance(node, ast.Call):
                called = getattr(node.func, 'id', getattr(node.func, 'attr', ''))
                if called in OPENERS or getattr(node.func, 'id', '') == 'Session':
                    what = called + '()'
                elif isinstance(node.func, ast.Attribute):
                    if called in {'commit', 'rollback'}:
                        what = '.' + called + '()'
                    elif called in {'begin', 'connect'} and not node.args and not node.keywords:
                        what = ast.unparse(node.func) + '()'
            if what:
                found.append(f'{name}:{node.lineno} {what}')
    return found


def test_no_hay_acceso_a_la_base_fuera_de_get_db_session():
    trees = {str(p.relative_to(ROOT)): ast.parse(p.read_text(encoding='utf-8'))
             for p in [*SRC.rglob('*.py'), *(ROOT / 'scripts').glob('*.py')]
             if p.resolve() != MANAGER.resolve() and not p.name.startswith('check_')}  # check_*: pruebas
    assert len(trees) > 100
    assert violations(trees) == []


def test_todos_los_modulos_y_la_aplicacion_cargan():
    """Un import roto en un archivo heredado no lo detecta ninguna otra prueba y evita que Agents arranque."""
    config = (SRC / 'config.py').read_text(encoding='utf-8')
    env = {**os.environ, **{name: '1' for name in re.findall(r'os\.environ\["(\w+)"\]', config)}}
    code = ("import importlib, pathlib\nfor p in sorted(pathlib.Path('.').rglob('*.py')):\n"
            "    importlib.import_module('.'.join(p.with_suffix('').parts).replace('.__init__', ''))")
    done = subprocess.run([sys.executable, '-c', code], cwd=SRC, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-1500:]


@pytest.mark.parametrize('code', [
    'with self.engine.begin() as c: pass', 'with engine().connect() as c: pass', 'db.session.get(1)',
    'db.engine', 'create_engine(u)', 'conn.commit()', 'Session(bind=e)', 'class A(db.Model): pass\nA.query.all()'])
def test_la_regla_detecta_cada_forma_prohibida(code):
    assert violations({'x.py': ast.parse(code)})


@pytest.fixture()
def app(tmp_path):
    app = Flask(__name__)
    app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///' + str(tmp_path / 'sessions.sqlite'))
    db.init_app(app)
    with app.app_context():
        with get_db_session() as session:
            session.execute(text('CREATE TABLE prueba (id INTEGER PRIMARY KEY, valor TEXT)'))
        yield app
        assert db.engine.pool.checkedout() == 0
        db.engine.dispose()


def add(session, value):
    session.connection().execute(text('INSERT INTO prueba (valor) VALUES (:v)'), {'v': value})


def rows():
    with get_db_session() as session:
        return session.execute(text('SELECT valor FROM prueba ORDER BY id')).scalars().all()


def test_confirma_al_salir_y_revierte_ante_un_error(app):
    with get_db_session() as session:
        add(session, 'ok')
    with pytest.raises(RuntimeError):
        with get_db_session() as session:
            add(session, 'parcial')
            raise RuntimeError
    assert rows() == ['ok']


def test_read_only_no_confirma(app):
    with get_db_session(read_only=True) as session:
        add(session, 'x')
    assert rows() == []


def test_anidado_participa_y_solo_confirma_el_externo(app):
    with pytest.raises(RuntimeError):
        with get_db_session() as outer:
            add(outer, 'externo')
            with get_db_session(db.engine) as inner:
                assert inner is outer
                add(inner, 'interno')
            assert db.engine.pool.checkedout() == 1
            raise RuntimeError
    assert rows() == []


def test_un_fallo_interno_atendido_deshace_solo_su_parte(app):
    with get_db_session() as outer:
        add(outer, 'externo')
        with pytest.raises(RuntimeError):
            with get_db_session() as inner:
                add(inner, 'interno')
                raise RuntimeError
    assert rows() == ['externo']


def test_independiente_queda_confirmado_aunque_el_externo_falle(app):
    with pytest.raises(RuntimeError):
        with get_db_session() as outer:
            outer.execute(text('SELECT 1'))
            with get_db_session(independent=True) as own:
                assert own is not outer
                add(own, 'token')
            raise RuntimeError
    assert rows() == ['token']


def test_otra_base_es_otra_transaccion(app):
    other = create_engine('sqlite://')
    with get_db_session() as main, get_db_session(other) as session:
        assert session is not main and session.connection().engine is other
    other.dispose()


def test_hilo_sin_contexto_flask_tiene_su_propia_transaccion(app):
    engine, seen, errors = db.engine, [], []

    def heartbeat():
        try:
            for _ in range(20):
                with get_db_session(engine) as session:
                    seen.append(session)
                    session.execute(text('SELECT 1'))
        except Exception as error:
            errors.append(error)

    with get_db_session() as outer:
        threads = [threading.Thread(target=heartbeat) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors and len(seen) == 80 and all(s is not outer for s in seen)
