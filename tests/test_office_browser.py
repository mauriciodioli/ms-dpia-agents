"""Movimiento de los muñecos en la página real de la oficina.

Usa Chromium con las respuestas del servidor controladas. Sin Chromium instalado, se omite.
"""
import json
import os
import shutil
from threading import Thread
import unittest

from flask import Flask
from werkzeug.serving import make_server

from routes.main_routes import main_bp

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

CHROMIUM = os.environ.get('CHROMIUM_PATH') or next(filter(None, map(shutil.which, (
    'chromium', 'chromium-browser', 'google-chrome'))), None)
TOTALS = {'active': 1, 'waiting': 0, 'reviewing': 2, 'delivered': 0, 'failed': 0, 'cancelled': 0}
BASE = [('recepcion', 'Pedido recibido'), ('dispatcher', 'Recibió y validó el pedido'), ('manager', 'Preparó la ejecución'),
        ('dispatcher', 'Autorizó y encoló la tarea'), ('cola', 'Espera un worker libre'), ('taskbox', 'Autoriza y asigna el paso 1 de 1'),
        ('busca', 'Paso 1 de 1')]
WORKER = 'Investigación'
# Guarda cada texto distinto de «Dónde está cada tarea», en el orden en que se vio.
WATCH = """() => {
  window.seen = {};
  const look = () => document.querySelectorAll('#tasks button').forEach(b => {
    const list = seen[b.children[1].textContent] ??= [], place = b.children[2].textContent;
    if (place && list.at(-1) !== place) list.push(place);
  });
  new MutationObserver(look).observe(document.querySelector('#tasks'), {childList: true, subtree: true, characterData: true});
  look();
}"""


NEW = '00000009-0000-4000-8000-000000000000'


TOOLS = [{'id': 'dpia.amazon.search', 'room': 'busca', 'name': 'Scraping de productos', 'text': 'Busca productos.', 'operation': 'scraping', 'enabled': True},
         {'id': 'openai.analysis', 'room': 'busca', 'name': 'Análisis con IA', 'text': 'Compara.', 'operation': 'busqueda', 'enabled': False},
         {'id': 'dpia.video.produce', 'room': 'video', 'name': 'Producción del video', 'text': 'Produce.', 'operation': 'video', 'enabled': None}]


# Centro del muñeco que se sigue: cuerpo dorado con una cara encima (el cartel «Workers» también es dorado).
FIGURE = """() => {
  const canvas = document.querySelector('#officeCanvas'), box = canvas.getBoundingClientRect();
  const {width, height} = canvas, data = canvas.getContext('2d').getImageData(0, 0, width, height).data;
  const is = (x, y, [r, g, b]) => { const i = 4 * (y * width + x); return Math.abs(data[i] - r) + Math.abs(data[i + 1] - g) + Math.abs(data[i + 2] - b) < 12; };
  for (let y = 60; y < height - 8; y++) for (let x = 8; x < width - 8; x++) {
    if (![-4, 0, 4].every(dx => is(x + dx, y, [255, 187, 41]) && is(x + dx, y + 4, [255, 187, 41]))) continue;
    for (let up = 4; up < 40; up++) if (is(x, y - up, [241, 199, 166])) return [box.x + (x + 2) * box.width / width, box.y + (y + 6) * box.height / height];
  }
  return null;
}"""


def job(number, label, route, state='RUNNING', hold=None):
    return {'hold': hold, 'id': f'{number:08d}-0000-4000-8000-000000000000', 'agent_id': 'a', 'state': state, 'label': label,
            'stops': [{'room': room, 'at': f'2026-12-22T10:{number:02d}:{i:02d}.000000Z', 'text': text, 'reason': None,
                       'result': 'active' if i == len(route) - 1 else 'done'} for i, (room, text) in enumerate(route)]}


@unittest.skipUnless(sync_playwright and CHROMIUM, 'Requiere Playwright y Chromium')
class OfficeMovement(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__, root_path=os.path.join(os.path.dirname(__file__), '..', 'src'))
        app.register_blueprint(main_bp)
        server = make_server('127.0.0.1', 0, app, threaded=True)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        play = sync_playwright().start()
        self.addCleanup(play.stop)
        browser = play.chromium.launch(executable_path=CHROMIUM, args=['--no-sandbox'])
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={'width': 1200, 'height': 800})
        # El portapapeles de prueba: se guarda lo que la página quiso copiar.
        self.page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => { window.copiado = text; }}})")
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.jobs, self.version = [], 0
        self.requests = []
        self.page.on('request', lambda request: self.requests.append(request.url) if '/api/' in request.url else None)
        self.page.route('**/api/agents/v1/office*', lambda route: route.fulfill(json={
            'version': str(self.version), 'unchanged': False, 'jobs': self.jobs, 'totals': TOTALS, 'truncated': False,
            'workers': dict.fromkeys(('busca', 'imagen', 'video', 'publica'), True), 'upcoming': []}))
        self.posts, self.answer = [], {'json': {'job': {'id': NEW}}, 'status': 202}
        self.page.route('**/api/agents/v1/office/operations', lambda route: route.fulfill(json={'countries': ['Argentina', 'Italia'],
            'agents': [{'id': 'a1', 'name': 'Mi agente', 'limits': {'max_tool_calls': 4}, 'scraping': True, 'planning': True}], 'videos': [], 'tools': TOOLS}))
        self.page.route('**/api/agents/v1/skills', lambda route: route.fulfill(json={
            'builtin': [{'slug': 'commercial-search'}], 'items': [{'slug': 'mia', 'name': 'Mi skill', 'description': 'Prueba', 'enabled': True}]}))
        self.page.route('**/requests', self.receive)
        # La vista 2D alcanza para probar el movimiento y no necesita placa de video.
        self.page.route('**/escena.js', lambda route: route.abort())
        self.url = f'http://127.0.0.1:{server.server_port}/oficina'

    def open(self, *jobs):
        self.jobs = list(jobs)
        self.page.goto(self.url)
        self.page.locator('#badge', has_text='En vivo').wait_for()
        self.page.evaluate(WATCH)

    def update(self, *jobs):
        """Llegan datos nuevos con la oficina abierta."""
        self.jobs, self.version = list(jobs), self.version + 1
        with self.page.expect_response('**/api/agents/v1/office*'):
            self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")

    def receive(self, route):
        self.posts.append((route.request.headers.get('idempotency-key'), route.request.headers.get('x-dpia-action'), route.request.post_data_json))
        if self.answer['status'] == 202:
            self.jobs, self.version = [job(9, 'Harina 000', BASE)], self.version + 1
        route.fulfill(**self.answer)

    def choose(self, operation):
        self.page.click('#newTaskOpen')
        self.page.check(f'#newTask input[value={operation}]')
        self.page.click('#newTaskNext')

    def seen(self, label):
        return self.page.evaluate('label => seen[label] || []', label)

    def test_mobile_pause_preserves_versions_and_manual_focus(self):
        page = self.page
        page.set_viewport_size({'width': 390, 'height': 844})
        self.open(job(1, 'Inspección', BASE[:1]))
        page.locator('.of-camera strong', has_text='Recepción').wait_for()
        page.click('.of-inspect')
        self.assertIn('Pedido recibido', page.inner_text('#pcView'))
        page.click('#pcClose')
        self.assertEqual(page.inner_text('#followPause'), 'Continuar')
        for n in (2, 2, 3):
            self.update(job(1, 'Inspección', BASE[:n]))
        self.assertEqual(page.locator('#feed li').count(), 1)
        page.click('.of-map [title="Video"]')
        page.locator('.of-camera strong', has_text='Video').wait_for()
        page.click('.of-auto')
        page.locator('.of-camera strong', has_text='Recepción').wait_for()
        page.click('#followPause')
        page.locator('#feed li').nth(2).wait_for(timeout=16000)
        self.assertEqual(self.seen('Inspección'), [
            'Recepción', 'Va a Dispatcher', 'Dispatcher', 'Va a Manager', 'Manager'])
        self.assertEqual(page.locator('.of-map .visited').count(), 3)
        self.assertEqual(page.locator('.of-map [aria-current=true]').get_attribute('title'), 'Manager')
        self.assertFalse(self.posts)
        self.assertEqual(self.errors, [])

    def test_mobile_camera_leaves_a_task_that_only_waits(self):
        self.page.set_viewport_size({'width': 390, 'height': 844})
        hold = {'who': 'nobody', 'title': 'Sin entrega automática', 'text': 'Guardada.'}
        self.open(job(1, 'En marcha', BASE), job(2, 'Quieta', BASE[:2], 'REVIEWING', hold))
        self.page.locator('#followName', has_text='En marcha').wait_for()
        self.update(job(1, 'En marcha', BASE[:3], 'REVIEWING', hold), job(3, 'Nueva', BASE[:2]))
        self.page.locator('#followName', has_text='Nueva').wait_for(timeout=30000)
        self.assertEqual(self.errors, [])

    def test_a_task_that_arrives_walks_from_reception_until_it_catches_up(self):
        old = job(1, 'Ya estaba', BASE)
        self.open(old)
        self.assertEqual(self.seen('Ya estaba'), [WORKER])  # La que ya estaba no sale a caminar.
        self.update(old, job(2, 'Desde afuera', BASE))
        self.page.locator('#arrivalText', has_text='Desde afuera').wait_for()
        self.assertEqual(self.seen('Desde afuera'), ['Recepción'])
        self.page.click('#arrivalFollow')
        self.assertIn('La tarea real va 6 pasos adelante', self.page.inner_text('#followLag'))
        self.page.select_option('#followSpeed', '5')
        self.page.locator('#followLag', has_text='Al día con Agents').wait_for(timeout=20000)  # La alcanza y espera con ella.
        self.assertEqual(self.seen('Desde afuera')[-1], WORKER)
        self.page.wait_for_timeout(1500)
        self.assertEqual(self.seen('Desde afuera')[-1], WORKER)
        self.update(old, job(2, 'Desde afuera', BASE + [('taskbox', 'Recibe el resultado'), ('manager', 'Resultado aceptado')]))  # Se reanuda.
        self.page.locator('#followText', has_text='En Manager: Resultado aceptado').wait_for(timeout=20000)
        self.assertEqual(self.seen('Desde afuera')[-4:], ['Va a TaskBox', 'TaskBox', 'Va a Manager', 'Manager'])
        self.assertEqual(self.seen('Ya estaba'), [WORKER])
        self.assertEqual(self.errors, [])

    def test_a_task_can_be_followed_without_moving_the_camera(self):
        self.open(job(1, 'Quieta', BASE))
        self.page.select_option('#officeSpeed', '5')  # Sin seguir ninguna.
        self.assertEqual(self.page.input_value('#followSpeed'), '5')
        self.page.locator('#tasks button', has_text='Quieta').click()
        self.page.click('#followZoom')
        self.assertEqual(self.page.inner_text('#followZoom'), 'Acercar')
        spots = []
        while self.page.inner_text('#followText') != 'En ' + WORKER + ': Paso 1 de 1':
            spots.append(self.page.evaluate(FIGURE))
            self.page.wait_for_timeout(60)
        spots = [spot for spot in spots if spot]
        # Con la cámara quieta es el muñeco el que cruza la pantalla.
        self.assertGreater(max(x for x, _ in spots) - min(x for x, _ in spots), 200)
        self.assertTrue(self.page.locator('#follow').is_visible())
        self.page.click('#followZoom')
        self.assertEqual(self.page.inner_text('#followZoom'), 'Ver toda la oficina')
        self.assertEqual(self.errors, [])

    def test_an_older_task_that_enters_the_list_appears_in_its_last_room(self):
        old = job(3, 'Ya estaba', BASE)
        self.open(old)
        self.assertEqual(self.seen('Ya estaba'), [WORKER])
        self.update(old, job(2, 'Apareció después', BASE + [('manager', 'Evalúa el resultado del paso')]))
        self.page.locator('#tasks button', has_text='Apareció después').wait_for()
        self.page.wait_for_timeout(4000)  # Con el error anterior ya habría salido de Recepción.
        self.assertEqual(self.seen('Apareció después'), ['Manager'])
        self.assertEqual(self.seen('Ya estaba'), [WORKER])
        # Lo anterior no se pierde: está en la computadora de la sala, con su horario.
        self.page.locator('#tasks button', has_text='Apareció después').click()
        self.assertIn('Apareció después', self.page.inner_text('#follow'))
        self.page.click('#followRoute')
        self.assertEqual(self.page.locator('.pc-view details[open] li').count(), 8)
        self.assertEqual(self.errors, [])

    def test_following_replays_the_whole_route_from_reception_and_the_camera_goes_along(self):
        route = BASE + [('taskbox', 'Recibe el resultado'), ('manager', 'Resultado aceptado'), ('dispatcher', 'Guardó el resultado final'),
                        ('revision', 'Comprueba si se puede entregar'), ('dispatcher', 'Autorizó la entrega directa')]
        self.open(job(1, 'Completa', route))
        self.assertEqual(self.seen('Completa'), ['Dispatcher'])
        self.page.locator('#tasks button', has_text='Completa').click()
        middle = self.page.evaluate("() => { const r = document.querySelector('#officeCanvas').getBoundingClientRect(), f = document.querySelector('#follow').offsetHeight; return [r.x + r.width / 2, r.y + (r.height - f) / 2, r.width, r.height]; }")
        found = []
        for _ in range(1200):
            spot = self.page.evaluate(FIGURE)
            if spot:
                found.append(max(abs(spot[0] - middle[0]) / middle[2], abs(spot[1] - middle[1]) / middle[3]))
            if self.page.inner_text('#followText') == 'En Dispatcher: Autorizó la entrega directa':
                break
            self.page.wait_for_timeout(100)
        walk = [place for name in ('Recepción', 'Dispatcher', 'Manager', 'Dispatcher', 'Cola', 'TaskBox', WORKER, 'TaskBox', 'Manager', 'Dispatcher', 'Revisión', 'Dispatcher')
                for place in ('Va a ' + name, name)][1:]
        self.assertEqual(self.seen('Completa'), ['Dispatcher'] + walk)  # Con las visitas repetidas, en orden.
        self.assertGreater(len(found), 40)
        self.assertLess(sorted(found)[int(len(found) * .9)], .22)  # El muñeco va siempre cerca del centro.
        self.page.click('#followReplay')
        self.page.locator('#followText', has_text='En Recepción').wait_for()
        self.assertEqual(self.errors, [])

    def test_waiting_for_a_review_is_not_the_same_as_finished(self):
        end = BASE + [('revision', 'Espera tu revisión')]
        hold = {'who': 'person', 'title': 'Espera tu revisión', 'text': 'Falta información. Si lo aceptás, el Dispatcher lo entrega.'}
        waiting, done = job(1, 'Por revisar', end, 'REVIEWING', hold), job(2, 'Lista', BASE + [('entregas', 'Tarea entregada')], 'DELIVERED')
        waiting['stops'][-1]['result'], done['stops'][-1]['result'] = 'waiting', 'done'
        self.open(waiting, done)
        self.assertEqual(self.page.inner_text('#mReview'), '2')
        self.assertEqual(self.page.locator('#tasks button').count(), 1)  # La entregada ya no está en curso.
        self.assertIn('Espera tu revisión', self.page.inner_text('#tasks'))
        self.page.locator('#tasks button').click()
        self.assertTrue(self.page.locator('#followHold').is_hidden())  # Todavía está recorriendo.
        self.page.click('#followPause')
        while not self.page.locator('#followNext').is_disabled():
            self.page.click('#followNext')
        self.assertIn('Si lo aceptás, el Dispatcher lo entrega', self.page.inner_text('#followHold'))
        self.assertEqual(self.page.get_attribute('#followReview', 'href'), '/executions?agent=a')
        # Una tarea terminada también se puede volver a recorrer.
        self.page.click('#followRoute')
        card = self.page.locator('.pc-view details', has_text='Lista')
        card.locator('summary').click()
        self.assertIn('Entregada', card.locator('summary').inner_text())
        card.locator('button', has_text='Ver desde Recepción').click()
        self.assertIn('Lista', self.page.inner_text('#followName'))
        self.assertEqual(self.page.inner_text('#followText'), 'En Recepción: Pedido recibido')
        self.assertEqual(self.errors, [])

    def test_a_task_that_changes_room_while_open_walks_every_new_step(self):
        self.open(job(1, 'En marcha', BASE))
        self.assertEqual(self.seen('En marcha'), [WORKER])
        self.update(job(1, 'En marcha', BASE + [('manager', 'Resultado aceptado'), ('revision', 'Se revisa el resultado')], 'REVIEWING'))
        self.page.locator('#tasks em').get_by_text('Revisión', exact=True).wait_for(timeout=20000)
        self.assertEqual(self.seen('En marcha'), [WORKER, 'Va a Manager', 'Manager', 'Va a Revisión', 'Revisión'])
        self.assertEqual(self.errors, [])

    def test_demo_is_opened_by_hand_and_never_mixes_with_real_tasks(self):
        self.open(job(1, 'Tarea real', BASE))
        self.assertTrue(self.page.locator('#demoBanner').is_hidden())
        self.page.click('#demoToggle')
        self.page.locator('#demoBanner').wait_for()
        self.assertEqual(self.page.inner_text('#badge'), 'Demostración')
        self.page.locator('#tasks button').first.wait_for()
        self.assertNotIn('Tarea real', self.page.inner_text('.of-panel'))
        self.page.locator('#tasks em').get_by_text('Va a').first.wait_for(timeout=20000)  # Hay movimiento.
        asked = len(self.requests)
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.page.wait_for_timeout(6000)
        self.assertEqual(len(self.requests), asked)  # La demo no consulta a Agents.
        self.page.locator('#tasks button').first.click()
        self.page.click('#followRoute')
        self.assertEqual(self.page.locator('.pc-view a:visible').count(), 0)
        self.page.click('#pcClose')
        self.page.click('#demoToggle')
        self.page.locator('#badge', has_text='En vivo').wait_for()
        self.assertTrue(self.page.locator('#demoBanner').is_hidden())
        self.assertEqual(self.page.locator('#tasks button').count(), 1)
        self.assertIn('Tarea real', self.page.inner_text('#tasks'))
        self.assertNotIn('demo', self.page.inner_text('.of-panel').lower())
        self.assertEqual(self.errors, [])

    def test_a_task_started_here_asks_first_and_is_followed_from_reception(self):
        self.open()
        self.choose('scraping')
        self.assertIn('Scraping', self.page.inner_text('#newTaskTitle'))
        self.assertIn('Harina', self.page.get_attribute('#newTask input', 'placeholder'))
        self.page.click('#newTaskNext')
        self.assertIn('Completá', self.page.inner_text('#newTaskError'))
        self.page.fill('#newTask input', 'Harina 000')
        self.page.click('#newTaskNext')
        self.assertIn('tarea real', self.page.inner_text('.new-warn'))
        self.assertEqual(self.posts, [])  # Nada se envía sin confirmar.
        self.answer = {'json': {'error': 'agent_paused'}, 'status': 409}
        self.page.click('#newTaskNext')
        self.page.locator('#newTaskError', has_text='en pausa').wait_for()
        self.answer = {'json': {'job': {'id': NEW}}, 'status': 202}
        self.page.click('#newTaskNext')
        self.page.locator('#tasks button', has_text='Harina 000').wait_for()
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.posts[0], self.posts[1])  # Misma clave: reintentar no duplica la tarea.
        self.assertEqual(self.posts[1][1:], ('manage-agents', {'instructions': 'Buscar productos: Harina 000', 'limits': {'max_tool_calls': 4},
            'pipeline': [{'tool': 'dpia.amazon.search', 'parameters': {'query': 'Harina 000', 'country': 'Argentina'}}]}))
        self.page.locator('#tasks em').get_by_text(WORKER, exact=True).wait_for(timeout=40000)
        self.assertEqual(self.seen('Harina 000'), ['Recepción', 'Va a Dispatcher', 'Dispatcher', 'Va a Manager', 'Manager', 'Va a Dispatcher',
            'Dispatcher', 'Va a Cola', 'Cola', 'Va a TaskBox', 'TaskBox', 'Va a ' + WORKER, WORKER])
        self.assertEqual(self.errors, [])

    def test_skills_reach_the_planner_and_missing_operations_say_why(self):
        self.open()
        self.page.click('#newTaskOpen')
        for operation in ('imagen', 'publicacion', 'video'):
            self.assertTrue(self.page.locator(f'#newTask input[value={operation}]').is_disabled())
        self.assertIn('al armar un negocio', self.page.inner_text('#newTaskBody'))
        self.page.click('#newTaskBack')
        self.choose('busqueda')
        self.page.fill('#newTask textarea', 'Harina 000')
        self.page.locator('#newTask select').first.select_option('mia')
        self.page.click('#newTaskNext')
        self.page.click('#newTaskNext')
        self.page.locator('#tasks button', has_text='Harina 000').wait_for()
        self.assertEqual(self.posts[0][2], {'objective': 'Harina 000', 'limits': {'max_tool_calls': 4}, 'skill': True, 'skill_id': 'mia'})
        self.page.locator('#officeCanvas').focus()
        for _ in range(12):  # Hasta la sala del Planner con el teclado.
            self.page.keyboard.press('ArrowRight')
            self.page.keyboard.press('Enter')
            if self.page.inner_text('#pcTitle') == 'Planner':
                break
            self.page.click('#pcClose')
            self.page.locator('#officeCanvas').focus()
        self.assertIn('Mi skill: Prueba', self.page.inner_text('#pcView'))
        self.assertEqual(self.errors, [])

    def test_demo_runs_every_operation_without_calling_agents(self):
        self.open()
        self.page.click('#demoToggle')
        asked = len(self.requests)
        for operation in ('scraping', 'busqueda', 'imagen', 'video', 'publicacion'):
            self.choose(operation)
            self.page.fill('#newTask :is(input, textarea)', 'Prueba ' + operation)
            self.page.click('#newTaskNext')
            self.assertIn('demostración', self.page.inner_text('.new-warn'))
            self.page.click('#newTaskNext')
            self.page.locator('#tasks button', has_text='Prueba ' + operation).wait_for()
            self.assertEqual(self.seen('Prueba ' + operation)[0], 'Recepción')
            # La que se acaba de iniciar queda seguida y primera en la lista.
            self.assertIn('Prueba ' + operation, self.page.inner_text('#followName'))
            self.assertIn('Prueba ' + operation, self.page.locator('#tasks button').first.inner_text())
            self.assertEqual(self.page.locator('#tasks button[aria-pressed=true]').count(), 1)
        self.page.locator('#followText', has_text='Va a').wait_for(timeout=20000)
        self.page.click('#followPause')
        still = self.page.inner_text('#feed') + self.page.inner_text('#tasks')
        self.page.wait_for_timeout(5000)
        self.assertEqual(self.page.inner_text('#feed') + self.page.inner_text('#tasks'), still)  # La demo entera espera.
        self.page.click('#followStop')
        self.assertTrue(self.page.locator('#follow').is_hidden())
        self.assertEqual(self.page.locator('#tasks button[aria-pressed=true]').count(), 0)
        self.assertEqual((len(self.requests), self.posts), (asked, []))
        self.assertEqual(self.errors, [])

    def test_pausing_stops_everything_and_allows_checking_step_by_step(self):
        self.open(job(1, 'Examinar', BASE))
        self.page.locator('#tasks button', has_text='Examinar').click()
        self.page.locator('#followText', has_text='En ' + WORKER).wait_for(timeout=40000)
        self.update(job(1, 'Examinar', BASE + [('taskbox', 'Recibe el resultado'), ('manager', 'Resultado aceptado')]))
        self.page.locator('#followText', has_text='Va a TaskBox').wait_for(timeout=15000)
        self.page.mouse.click(*self.page.evaluate(FIGURE))  # Se toca el muñeco sobre el dibujo.
        self.assertEqual(self.page.inner_text('#followPause'), 'Continuar')
        note = self.page.inner_text('#followNote')
        self.assertIn('paso 8 de 9', note)
        self.assertIn('Agents sigue trabajando', note)
        self.page.wait_for_timeout(4000)
        self.assertEqual(self.page.inner_text('#followText'), 'Va a TaskBox')  # No se movió.
        self.page.mouse.click(*self.page.evaluate(FIGURE))  # Tocarlo otra vez lo deja seguir.
        self.assertEqual(self.page.inner_text('#followPause'), 'Pausar')
        self.page.click('#followPause')
        self.page.click('#followNext')
        self.assertEqual(self.page.inner_text('#followText'), 'En TaskBox: Recibe el resultado')
        self.page.click('#followNext')
        self.assertEqual(self.page.inner_text('#followText'), 'En Manager: Resultado aceptado')
        self.assertTrue(self.page.locator('#followNext').is_disabled())
        for _ in range(8):
            self.page.click('#followPrev')
        self.assertEqual(self.page.inner_text('#followText'), 'En Recepción: Pedido recibido')
        self.assertTrue(self.page.locator('#followPrev').is_disabled())
        self.page.click('#followPause')
        for _ in range(60):  # Sigue desde ahí, paso por paso.
            if self.seen('Examinar')[-3:] == ['Recepción', 'Va a Dispatcher', 'Dispatcher']:
                break
            self.page.wait_for_timeout(200)
        else:
            self.fail(self.seen('Examinar'))
        self.assertTrue(self.page.locator('#followNote').is_hidden())
        self.assertEqual(self.errors, [])

    def test_a_route_can_be_copied_as_json_and_the_selection_survives_updates(self):
        failed = BASE[:-1] + [('busca', 'Paso 1 de 1'), ('incidencias', 'Tarea fallida')]
        first, second = job(1, 'Primera', failed, 'FAILED'), job(2, 'Segunda', BASE)
        first['stops'][-1].update(result='error', reason='JOB_DEADLINE_EXCEEDED')
        self.open(first, second)
        self.page.locator('#tasks button', has_text='Segunda').click()
        self.page.click('#followCopy')
        data = json.loads(self.page.evaluate('window.copiado'))
        self.assertEqual((data['modo'], [t['id'] for t in data['tareas']]), ('en_vivo', [second['id']]))
        self.assertEqual(len(data['tareas'][0]['recorrido']), len(BASE))
        self.assertEqual(self.page.inner_text('#followCopy'), 'Copiado')
        self.page.click('#followRoute')
        self.assertIn('Segunda', self.page.locator('.pc-view details').first.inner_text())  # La que se sigue va primera.
        self.page.locator('.pc-view .copy', has_text='Copiar todas (2)').click()
        data = json.loads(self.page.evaluate('window.copiado'))
        self.assertEqual((data['sala'], len(data['tareas'])), ('recepcion', 2))
        broken = next(t for t in data['tareas'] if t['estado'] == 'FAILED')
        self.assertEqual(broken['recorrido'][-1]['motivo'], 'JOB_DEADLINE_EXCEEDED')
        # Lo que se está seleccionando no se borra cuando llegan datos nuevos.
        self.page.evaluate("getSelection().selectAllChildren(document.querySelector('.pc-view details[open] ol'))")
        self.update(first, second, job(3, 'Tercera', BASE))
        self.page.locator('#tasks button', has_text='Tercera').wait_for(state='attached')
        self.assertIn('Recepción: Pedido recibido', self.page.evaluate('getSelection().toString()'))
        self.page.evaluate('getSelection().removeAllRanges()')
        self.assertEqual(self.errors, [])

    def test_a_worker_room_shows_every_alternative_and_starts_one(self):
        running = job(1, 'En curso', BASE)
        running['stops'][-1]['tool'] = 'dpia.amazon.search'
        self.open(running)
        self.page.locator('#tasks button', has_text='En curso').click()
        self.page.click('#followStop')
        self.page.locator('#officeCanvas').focus()
        for _ in range(13):
            self.page.keyboard.press('ArrowRight')
            self.page.keyboard.press('Enter')
            if self.page.inner_text('#pcTitle') == WORKER:
                break
            self.page.click('#pcClose')
            self.page.locator('#officeCanvas').focus()
        cards = self.page.locator('.tool')
        self.assertEqual(cards.count(), 2)  # Solo las de esta sala.
        self.assertIn('En uso por #0000', cards.nth(0).inner_text())
        self.assertIn('Conexión desactivada', cards.nth(1).inner_text())
        cards.nth(0).get_by_role('button').click()
        self.page.locator('#newTask input[value=scraping]').wait_for()
        self.assertTrue(self.page.is_checked('#newTask input[value=scraping]'))
        self.assertEqual(self.errors, [])

    def test_demo_plays_what_the_engine_recorded(self):
        self.open()
        self.page.click('#demoToggle')
        self.choose('imagen')
        self.page.fill('#newTask input', 'Imagen con falla')
        self.assertEqual(self.page.locator('#newTask option').all_inner_texts(), ['Sale bien', 'Falla una vez', 'Falla siempre'])
        self.page.locator('#newTask select').select_option('reintento')
        self.page.click('#newTaskNext')
        self.assertIn('Falla una vez', self.page.inner_text('.new-sum'))
        self.page.click('#newTaskNext')
        self.page.locator('#followText', has_text='Imagen').wait_for(timeout=60000)
        self.page.click('#followCopy')
        copied = self.page.evaluate('window.copiado')
        steps = [s for s in json.loads(copied)['tareas'][0]['recorrido'] if s['sala'] == 'imagen']
        self.assertEqual((steps[0]['herramienta'], steps[0]['texto']), ('dpia.business.image', 'Paso 1 de 3 · Generación de imagen'))
        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
