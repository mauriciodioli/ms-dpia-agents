"""Movimiento de los muñecos en la página real de la oficina.

Usa Chromium con las respuestas del servidor controladas. Sin Chromium instalado, se omite.
"""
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
TOTALS = {'active': 1, 'waiting': 0, 'delivered': 0, 'failed': 0, 'cancelled': 0}
BASE = [('recepcion', 'Pedido recibido'), ('planner', 'Plan listo: 1 paso'), ('dispatcher', 'Tarea autorizada'),
        ('cola', 'Espera un worker libre'), ('busca', 'Paso 1 de 1')]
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


def job(number, label, route, state='RUNNING'):
    return {'id': f'{number:08d}-0000-4000-8000-000000000000', 'agent_id': 'a', 'state': state, 'label': label,
            'stops': [{'room': room, 'at': f'2026-12-22T10:{i:02d}:00.000000Z', 'text': text, 'reason': None,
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
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        self.jobs, self.version = [], 0
        self.requests = []
        self.page.on('request', lambda request: self.requests.append(request.url) if '/api/' in request.url else None)
        self.page.route('**/api/agents/v1/office*', lambda route: route.fulfill(json={
            'version': str(self.version), 'unchanged': False, 'jobs': self.jobs, 'totals': TOTALS, 'truncated': False,
            'workers': dict.fromkeys(('busca', 'imagen', 'video', 'publica'), True), 'upcoming': []}))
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

    def seen(self, label):
        return self.page.evaluate('label => seen[label] || []', label)

    def test_a_task_seen_for_the_first_time_appears_in_its_last_room(self):
        old = job(1, 'Ya estaba', BASE)
        self.open(old)
        self.assertEqual(self.seen('Ya estaba'), ['Búsqueda'])
        self.update(old, job(2, 'Apareció después', BASE + [('manager', 'Evalúa el resultado del paso')]))
        self.page.locator('#tasks button', has_text='Apareció después').wait_for()
        self.page.wait_for_timeout(4000)  # Con el error anterior ya habría salido de Recepción.
        self.assertEqual(self.seen('Apareció después'), ['Manager'])
        self.assertEqual(self.seen('Ya estaba'), ['Búsqueda'])
        # Lo anterior no se pierde: está en la computadora de la sala, con su horario.
        self.page.locator('#tasks button', has_text='Apareció después').click()
        self.page.click('#openPc')
        self.page.click('.pc-view summary')
        self.assertEqual(self.page.locator('.pc-view li').count(), 6)
        self.assertEqual(self.errors, [])

    def test_a_task_that_changes_room_while_open_walks_every_new_step(self):
        self.open()
        self.update(job(1, 'En marcha', BASE))
        self.page.locator('#tasks button', has_text='En marcha').wait_for()
        self.assertEqual(self.seen('En marcha'), ['Búsqueda'])
        self.update(job(1, 'En marcha', BASE + [('manager', 'Resultado aceptado'), ('revision', 'Se revisa el resultado')], 'REVIEWING'))
        self.page.locator('#tasks em').get_by_text('Revisión', exact=True).wait_for(timeout=20000)
        self.assertEqual(self.seen('En marcha'), ['Búsqueda', 'Va a Manager', 'Manager', 'Va a Revisión', 'Revisión'])
        self.assertEqual(self.errors, [])

    def test_demo_is_opened_by_hand_and_never_mixes_with_real_tasks(self):
        self.open(job(1, 'Tarea real', BASE))
        self.assertTrue(self.page.locator('#demoBanner').is_hidden())
        self.page.click('#demoToggle')
        self.assertTrue(self.page.locator('#demoBanner').is_visible())
        self.assertEqual(self.page.inner_text('#badge'), 'Demostración')
        self.page.locator('#tasks button').first.wait_for()
        self.assertNotIn('Tarea real', self.page.inner_text('.of-panel'))
        self.page.locator('#tasks em').get_by_text('Va a').first.wait_for(timeout=20000)  # Hay movimiento.
        asked = len(self.requests)
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.page.wait_for_timeout(6000)
        self.assertEqual(len(self.requests), asked)  # La demo no consulta a Agents.
        self.page.locator('#tasks button').first.click()
        self.page.click('#openPc')
        self.page.click('.pc-view summary')
        self.assertEqual(self.page.locator('.pc-view a:visible').count(), 0)
        self.page.click('#pcClose')
        self.page.click('#demoToggle')
        self.page.locator('#badge', has_text='En vivo').wait_for()
        self.assertTrue(self.page.locator('#demoBanner').is_hidden())
        self.assertEqual(self.page.locator('#tasks button').count(), 1)
        self.assertIn('Tarea real', self.page.inner_text('#tasks'))
        self.assertNotIn('demo', self.page.inner_text('.of-panel').lower())
        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
