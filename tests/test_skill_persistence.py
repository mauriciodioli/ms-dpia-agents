import unittest
from unittest.mock import Mock, patch
from agent_engine.skills import resolve
from agent_engine.errors import EngineError


class SkillPersistenceTests(unittest.TestCase):
    def test_legacy_does_not_query(self):
        conn = Mock()
        self.assertIsNone(resolve({}, conn, 42))
        conn.execute.assert_not_called()

    @patch.dict('os.environ', {'DPIA_SKILLS_ENABLED': 'true'})
    @patch('agent_engine.skill_repository.SkillRepository')
    def test_private_skill(self, repository):
        repository.return_value.get.return_value = {
            'slug': 'private-search', 'enabled': 1,
            'current_version': 2, 'instructions': 'Compare offers'}
        conn = Mock()
        skill = resolve({'skill': True, 'skill_id': 'private-search'}, conn, 42)
        repository.assert_called_once_with(conn, 42)
        self.assertEqual(skill.version, '2')
        repository.return_value.get.return_value = None
        with self.assertRaises(EngineError):
            resolve({'skill': True, 'skill_id': 'private-search'}, conn, 43)
