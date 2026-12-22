"""La demo de la oficina tiene que coincidir con lo que hace el motor de este repositorio."""
import json
import unittest

from office_recorder import FILE, record


class DemoMatchesTheEngine(unittest.TestCase):
    maxDiff = 4000

    @classmethod
    def setUpClass(cls):
        cls.engine, cls.demo = record(), json.loads(FILE.read_text(encoding='utf-8'))

    def test_recorded_routes_are_what_the_engine_does_today(self):
        fix = 'La demo quedó vieja. Actualizala con: PYTHONPATH=src python tests/office_recorder.py --write'
        for now, saved in zip(self.engine['recorridos'], self.demo['recorridos'], strict=True):
            with self.subTest(operacion=now['operacion'], resultado=now['resultado']):
                self.assertEqual(saved, now, fix)
        self.assertEqual(self.demo['herramientas'], self.engine['herramientas'], fix)

    def test_known_behaviour_of_each_operation(self):
        routes = {(x['operacion'], x['resultado']): x for x in self.engine['recorridos']}
        used = {key: [s['herramienta'] for s in x['recorrido'] if s['herramienta']] for key, x in routes.items()}
        names = {x['id']: x['name'] for x in self.engine['herramientas']}
        self.assertEqual([names[t] for t in used['busqueda', 'bien']], ['Búsqueda web', 'Análisis con IA'])
        self.assertEqual(used['scraping', 'bien'], ['dpia.amazon.search'])
        self.assertEqual(used['video', 'bien'], ['dpia.video.script', 'dpia.video.produce'])
        self.assertEqual(used['imagen', 'bien'], ['dpia.business.image'] * 3)
        planned = {key[0] for key, x in routes.items() if any(s['sala'] == 'planner' for s in x['recorrido'])}
        self.assertEqual(planned, {'busqueda'})
        self.assertEqual({key[0]: x['estado'] for key, x in routes.items() if key[1] == 'bien'},
                         {'scraping': 'DELIVERED', 'busqueda': 'DELIVERED', 'video': 'DELIVERED', 'imagen': 'DELIVERED', 'publicacion': 'DELIVERED'})
        for operation in ('imagen', 'publicacion'):
            self.assertEqual([s['texto'] for s in routes[operation, 'bien']['recorrido'][-2:]], ['Autorizó la entrega directa', 'Entregada a DPIA B2B'])

    def test_every_way_out_of_the_review_was_recorded(self):
        routes = {x['resultado']: x for x in self.engine['recorridos'] if x['operacion'] == 'busqueda'}
        last = {key: [s['sala'] for s in x['recorrido']][-3:] for key, x in routes.items()}
        self.assertEqual(last['bien'], ['revision', 'dispatcher', 'entregas'])
        self.assertEqual(last['aceptada'], ['revision', 'dispatcher', 'entregas'])
        self.assertEqual({key: (routes[key]['estado'], routes[key]['espera']['who']) for key in ('rechazo', 'rechazada', 'correccion')},
                         {'rechazo': ('REVIEWING', 'person'), 'rechazada': ('REVIEWING', 'nobody'), 'correccion': ('CORRECTION_REQUIRED', 'person')})


if __name__ == '__main__':
    unittest.main()
