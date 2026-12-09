"""Existing execution limit routes against isolated SQLite."""
from flask import Flask
from sqlalchemy import create_engine, select, text, update

from agent_engine import init_app, models as m
from agent_engine.configured_task_repository import ConfiguredTaskRepository
from agent_engine.task_schedules import execution_agent, task_request

HEADERS = {'X-DPIA-Action': 'manage-agents', 'Origin': 'http://localhost'}
LIMITS = dict(max_tool_calls=3, max_corrections=1, max_output_tokens=2000, max_duration_seconds=300)


def test_agent_and_task_limits_persist_and_inherit():
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE usuarios (id INTEGER PRIMARY KEY, activo BOOLEAN, roll TEXT, correo_electronico TEXT)'))
        conn.execute(text("INSERT INTO usuarios VALUES (1, 1, 'regular', 'owner@example.test')"))
        conn.execute(text("""CREATE TABLE agente_tareas (
            id INTEGER PRIMARY KEY, agente_id INTEGER, ae_agent_id TEXT, tipo TEXT,
            nombre TEXT, habilitada BOOLEAN, parametros JSON, actualizado_en DATETIME
        )"""))
        conn.execute(text("""INSERT INTO agente_tareas VALUES
            (1, 11, NULL, 'PRODUCTOS_NUEVOS', 'Productos', 1, '{}', NULL),
            (2, 11, NULL, 'VIDEO_GENERAR', 'Video', 1, '{}', NULL)"""))
    m.metadata.create_all(engine)
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='test')
    app.extensions['agent_engine_engine'] = engine
    init_app(app)
    client = app.test_client()
    with client.session_transaction() as session:
        session['user_id'] = 1

    definition = dict(name='Prueba', description='', instructions='Usar datos de prueba.',
                      timezone='UTC', capabilities=['openai.analysis'], limits=LIMITS)
    agents = '/api/agents/v1/agents'
    created = client.post(agents, json=definition, headers=HEADERS)
    assert created.status_code == 201, created.json
    agent_id = created.json['agent']['id']
    with engine.begin() as conn:
        conn.execute(update(m.agents).where(m.agents.c.id == agent_id).values(legacy_agent_id=11))
    agent_path = f'{agents}/{agent_id}'
    task_path = agent_path + '/configured-tasks/1'
    video_path = agent_path + '/configured-tasks/2/video/settings'
    inherited = client.get(task_path).json['task']
    assert inherited['limit_overrides'] == {}
    assert inherited['configuration']['limits'] == LIMITS

    authorized = dict(max_tool_calls=4, max_corrections=2, max_output_tokens=2500, max_duration_seconds=600)
    identity = {key: definition[key] for key in ('name', 'description', 'instructions', 'timezone')}
    saved = client.patch(agent_path + '/identity',
                         json={**identity, 'expected_revision': 1, 'limits': authorized}, headers=HEADERS)
    assert saved.status_code == 200, saved.json
    assert client.get(agent_path).json['agent']['limits'] == authorized
    assert client.get(task_path).json['task']['configuration']['limits'] == authorized

    overrides = dict(max_tool_calls=2, max_corrections=0, max_output_tokens=2200, max_duration_seconds=450)
    for key, ceiling in authorized.items():
        bad = client.patch(task_path, json={**definition, 'expected_revision': 1,
                                            'limits': {key: ceiling + 1}}, headers=HEADERS)
        assert bad.status_code == (403 if key != 'max_corrections' else 400), bad.json
    updated = client.patch(task_path, json={**definition, 'expected_revision': 1, 'limits': overrides},
                           headers=HEADERS)
    assert updated.status_code == 200, updated.json
    reloaded = client.get(task_path).json['task']
    assert reloaded['limit_overrides'] == reloaded['configuration']['limits'] == overrides

    video = client.get(video_path).json['task']
    updated = client.patch(video_path, headers=HEADERS, json={
        **video['settings'], 'objective': 'Video de prueba', 'limits': {'max_duration_seconds': 200},
        'expected_revision': video['revision'],
    })
    assert updated.status_code == 200, updated.json
    assert client.get(video_path).json['task']['limit_overrides'] == {'max_duration_seconds': 200}

    cleared = client.patch(task_path, headers=HEADERS, json={
        **definition, 'expected_revision': reloaded['revision'], 'limits': {'max_tool_calls': 2},
    })
    assert cleared.status_code == 200, cleared.json
    with engine.connect() as conn:
        agent = conn.execute(select(m.agents)).mappings().one()
        task, video = ConfiguredTaskRepository(conn).rows(agent)
        assert task_request(task, agent)['limits'] == {**authorized, 'max_tool_calls': 2}
        effective = execution_agent(video, agent)
        assert task_request(video, effective)['limits'] == {**authorized, 'max_duration_seconds': 200}
        assert conn.execute(select(m.jobs.c.id)).first() is None
