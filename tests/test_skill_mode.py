import unittest
from unittest.mock import patch

from agent_engine.contracts import REQUEST_CREATE, validate
from agent_engine.errors import EngineError
from agent_engine.skills import resolve, planning_instructions


class SkillModeTests(unittest.TestCase):
    def setUp(self):
        self.body = {
            'objective': 'Find tools',
            'limits': {'max_tool_calls': 4, 'max_output_tokens': 1000,
                       'max_duration_seconds': 300, 'max_corrections': 0},
        }

    def test_legacy_and_false(self):
        for body in (self.body, {**self.body, 'skill': False}):
            validate(REQUEST_CREATE, body)
            self.assertIsNone(resolve(body))
            self.assertEqual(planning_instructions(body), '')

    def test_opt_in_without_an_id_allows_planner_selection(self):
        body = {**self.body, 'skill': True}
        validate(REQUEST_CREATE, body)
        with patch.dict('os.environ', {'DPIA_SKILLS_ENABLED': 'true'}):
            self.assertIsNone(resolve(body))

    def test_explicit_skill(self):
        body = {**self.body, 'skill': True, 'skill_id': 'commercial-search'}
        validate(REQUEST_CREATE, body)
        with patch.dict('os.environ', {'DPIA_SKILLS_ENABLED': 'true'}):
            self.assertIn('commercial-search@1', planning_instructions(body))

    def test_invalid_contract(self):
        for fields in ({'skill': 'true'},
                       {'skill_id': 'commercial-search'},
                       {'skill': False, 'skill_id': 'commercial-search'}):
            with self.assertRaises(EngineError):
                validate(REQUEST_CREATE, {**self.body, **fields})

    def test_unknown_and_disabled(self):
        with patch.dict('os.environ', {'DPIA_SKILLS_ENABLED': 'true'}):
            with self.assertRaises(EngineError):
                resolve({'skill': True, 'skill_id': 'unknown'})
        with patch.dict('os.environ', {'DPIA_SKILLS_ENABLED': 'false'}):
            with self.assertRaises(EngineError):
                resolve({'skill': True, 'skill_id': 'commercial-search'})
            self.assertIsNone(resolve(self.body))
